"""Docker runtime unit tests. Runnable on macOS or Linux without root.

Synthetic only: a dummy internal HTTP server stands in for the workbench.
Live three-user isolation, bwrap, media, netbridge, plan.mjs, phone pairing,
OneBot E2E, and self-update rollback live in ``test_container_integration.py``.
"""
import http.client
import ipaddress
import json
import socket
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from docker import fence as docker_fence
from docker.broker import Broker, Refused, protected
from docker.console_proxy import Facade, serve
from docker.manager import Manager
from docker.netbridge import parse_upstream
from docker.phone_worker import DockerHostListener, DockerListener, DockerPhones, bridge_observed
from docker.supervisor import _parse_advertise
from luo import selfupdate


class _Dummy(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        body = ('internal:' + ('yes' if self.headers.get('X-Dafeiyu-Internal') else 'no')).encode()
        self.send_response(200)
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def _free_port():
    sock = socket.socket()
    sock.bind(('127.0.0.1', 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


class TestNetbridge(unittest.TestCase):
    def test_valid(self):
        self.assertEqual(parse_upstream('napcat:3001', 3001), ('napcat', 3001))

    def test_reserved_and_bad(self):
        for args in (('napcat:3001', 18765), ('napcat:3001', 18769),
                     ('bad host:3001', 3001), ('napcat', 3001), ('napcat:0', 3001),
                     ('127.0.0.1:3001', 3001)):
            with self.assertRaises(ValueError, msg=str(args)):
                parse_upstream(*args)


class TestConsoleProxy(unittest.TestCase):
    def setUp(self):
        self.internal = ThreadingHTTPServer(('127.0.0.1', 0), _Dummy)
        self.internal_port = self.internal.server_port
        threading.Thread(target=self.internal.serve_forever, daemon=True).start()
        self.port = _free_port()
        self.facade = Facade('test-token-123', self.internal_port, 'docker-uid')
        self.server = serve(self.facade, self.port, 'unit-secret')
        self.addCleanup(self._close)

    def _close(self):
        self.server.shutdown()
        self.server.server_close()
        self.internal.shutdown()
        self.internal.server_close()

    def _request(self, method, path, body=None, headers=None):
        conn = http.client.HTTPConnection('127.0.0.1', self.port, timeout=5)
        conn.request(method, path, body=body, headers=headers if headers is not None else {'Host': f'127.0.0.1:{self.port}'})
        response = conn.getresponse()
        data = response.read()
        conn.close()
        return response, data

    def _login(self):
        response, _ = self._request(
            'POST', '/__login__', body='token=test-token-123',
            headers={'Host': f'127.0.0.1:{self.port}',
                     'Content-Type': 'application/x-www-form-urlencoded'},
        )
        self.assertEqual(response.status, 303)
        cookie = response.getheader('Set-Cookie')
        self.assertIn('HttpOnly', cookie)
        self.assertIn('SameSite=Strict', cookie)
        return cookie.split(';')[0]

    def test_healthz_tracks_worker_readiness(self):
        response, body = self._request('GET', '/healthz', headers={'Host': f'127.0.0.1:{self.port}'})
        self.assertEqual(response.status, 200)
        self.assertEqual(json.loads(body), {'ok': True, 'tier': 'docker-uid'})
        self.facade.set_worker('', False)
        response, body = self._request('GET', '/healthz', headers={'Host': f'127.0.0.1:{self.port}'})
        self.assertEqual(response.status, 503)
        self.assertEqual(json.loads(body), {'ok': False, 'tier': 'docker-uid'})

    def test_login_page_has_security_headers(self):
        response, body = self._request('GET', '/')
        self.assertEqual(response.status, 200)
        self.assertIn(b'__login__', body)
        self.assertNotIn(b'internal:', body)
        self.assertEqual(response.getheader('X-Frame-Options'), 'DENY')
        self.assertEqual(response.getheader('X-Content-Type-Options'), 'nosniff')
        self.assertEqual(response.getheader('Cache-Control'), 'no-store')

    def test_login_rejects_cross_origin_csrf(self):
        response, _ = self._request(
            'POST', '/__login__', body='token=test-token-123',
            headers={'Host': f'127.0.0.1:{self.port}',
                     'Origin': 'https://evil.example',
                     'Content-Type': 'application/x-www-form-urlencoded'},
        )
        self.assertEqual(response.status, 403)
        response, _ = self._request(
            'PUT', '/__login__', body='token=test-token-123',
            headers={'Host': f'127.0.0.1:{self.port}'},
        )
        self.assertEqual(response.status, 405)

    def test_bad_token_rejected(self):
        response, _ = self._request(
            'POST', '/__login__', body='token=wrong',
            headers={'Host': f'127.0.0.1:{self.port}',
                     'Content-Type': 'application/x-www-form-urlencoded'},
        )
        self.assertEqual(response.status, 401)

    def test_good_token_proxies_and_subscription_return(self):
        cookie = self._login()
        response, body = self._request('GET', '/', headers={'Host': f'127.0.0.1:{self.port}', 'Cookie': cookie})
        self.assertEqual(body, b'internal:yes')
        # Worker secret updates dynamically without rebinding port 18765.
        self.facade.set_worker('rotated-secret', True)
        response, body = self._request('GET', '/subscription-return', headers={'Host': f'127.0.0.1:{self.port}', 'Cookie': cookie})
        self.assertEqual(response.status, 200)
        self.assertIn(b'/#connection', body)

    def test_bad_host_and_origin_smuggling_rejected(self):
        for headers in (
            {'Host': 'evil.example'},
            {'Host': f'127.0.0.1:{self.port}', 'Origin': f'http://127.0.0.1:{self.port}/evil'},
            {'Host': f'127.0.0.1:{self.port}', 'Origin': f'http://http://127.0.0.1:{self.port}'},
        ):
            response, _ = self._request('GET', '/', headers=headers)
            self.assertEqual(response.status, 403)

    def test_negative_content_length_and_transfer_encoding_rejected(self):
        cookie = self._login()
        for hdrs, expected in (
            ({'Host': f'127.0.0.1:{self.port}', 'Cookie': cookie, 'Content-Length': '-1'}, 400),
            ({'Host': f'127.0.0.1:{self.port}', 'Cookie': cookie, 'Content-Length': 'abc'}, 400),
            ({'Host': f'127.0.0.1:{self.port}', 'Cookie': cookie, 'Transfer-Encoding': 'chunked'}, 411),
        ):
            # Raw HTTP because http.client may adjust Content-Length/TE.
            sock = socket.create_connection(('127.0.0.1', self.port), timeout=3)
            try:
                lines = ['POST /api/state HTTP/1.1'] + [f'{k}: {v}' for k, v in hdrs.items()] + ['Connection: close', '', '']
                sock.sendall('\r\n'.join(lines).encode())
                first = sock.recv(4096).split(b'\r\n', 1)[0]
                self.assertIn(str(expected).encode(), first, first)
            finally:
                sock.close()


class TestPhoneVerify(unittest.TestCase):
    def _listener(self):
        listener = object.__new__(DockerListener)
        listener.subnet = ipaddress.IPv4Network('192.168.1.0/24')
        listener.gateway = '172.17.0.1'
        listener.own = {'172.17.0.2'}
        listener.clients = {}
        listener.gate = threading.Lock()
        return listener

    def test_rejects_loopback_and_own(self):
        listener = self._listener()
        self.assertFalse(listener.verify_request(object(), ('127.0.0.1', 40000)))
        self.assertFalse(listener.verify_request(object(), ('172.17.0.2', 40000)))

    def test_accepts_subnet_and_gateway(self):
        listener = self._listener()
        self.assertTrue(listener.verify_request(object(), ('192.168.1.77', 40000)))
        self.assertTrue(listener.verify_request(object(), ('172.17.0.1', 40000)))

    def test_rejects_other(self):
        listener = self._listener()
        self.assertFalse(listener.verify_request(object(), ('10.0.0.9', 40000)))

    def test_bridge_observed_identity_and_advertise_validation(self):
        a = bridge_observed('192.168.1.50', 24)
        b = bridge_observed('192.168.1.50', 24)
        self.assertEqual(a, b)
        self.assertEqual(len(a[2]), 32)
        self.assertEqual(_parse_advertise('192.168.50.1/24'), ['192.168.50.1', 24])
        self.assertIsNone(_parse_advertise('127.0.0.1/8'))
        self.assertIsNone(_parse_advertise('8.8.8.8/24'))
        self.assertIsNone(_parse_advertise('192.168.1.50/0'))
        self.assertIsNone(_parse_advertise('not-an-ip/24'))

    def test_real_bridge_listener_and_no_reconnect_loop(self):
        with tempfile.TemporaryDirectory() as folder:
            port = _free_port()
            obs = bridge_observed('192.168.50.1', 24)
            phones = DockerPhones(folder, port, advertise=('192.168.50.1', port), observed=lambda: obs)
            phones.app = object()
            phones.on = True
            phones.trusted = obs[2]
            try:
                phones._apply(obs)
                first = phones.listener
                self.assertIsNotNone(first)
                self.assertEqual(first.host, f'192.168.50.1:{port}')
                # Second identical observation must keep the exact same listener.
                phones._apply(obs)
                self.assertIs(phones.listener, first)
            finally:
                phones.close()
        self.assertTrue(issubclass(DockerHostListener, DockerListener.__bases__[0]))


class TestProtectedAndSingleUser(unittest.TestCase):
    def test_docker_tree_protected(self):
        self.assertTrue(selfupdate.is_protected('docker/broker.py'))
        self.assertEqual(selfupdate.refusal('docker/broker.py', 'x', '.'), '隔离用的文件只能随安装包更新。')
        root = Path(__file__).resolve().parents[2]
        files = protected(root, commands=False)
        self.assertIn(Path('docker/broker.py'), files)

    def test_single_user_refuses_work(self):
        with tempfile.TemporaryDirectory() as folder:
            manager = Manager(Path(folder))
            broker = Broker(manager, Path(folder), single_user=True)
            try:
                for op in ('tool', 'test', 'install', 'restart', 'rollback'):
                    with self.assertRaises(Refused, msg=op):
                        broker.dispatch({'op': op}, [], lambda: False)
                state = broker.dispatch({'op': 'state'}, [], lambda: False)
                self.assertIn('previous', state)
            finally:
                broker.close()

    def test_bwrap_probe_returns_bool(self):
        self.assertIsInstance(docker_fence.check_bwrap(), bool)


class TestManagerStage(unittest.TestCase):
    def test_stage_repo_and_restack_and_gateway(self):
        root = Path(__file__).resolve().parents[2]
        with tempfile.TemporaryDirectory() as folder:
            manager = Manager(Path(folder))
            name = manager.install_tree(root)
            self.assertRegex(name, r'^1\.0-[0-9a-f]{20}$')
            release = manager.RELEASES / name
            self.assertTrue((release / 'docker/broker.py').is_file())
            self.assertTrue((release / 'platforms/linux.py').is_file())
            self.assertEqual(release.stat().st_mode & 0o777, 0o755)
            self.assertEqual((release / 'docker/worker.py').stat().st_mode & 0o777, 0o644)
            self.assertEqual(manager.current_release(), name)
            # Restack moves an existing release back to the top (tag rollback).
            manager.save_stack([name, '1.0-' + '0' * 20])
            manager.restack(name)
            self.assertEqual(manager.current_release(), name)
            # Gateway staging copies web/*.mjs into a 0700 directory.
            gw = manager.stage_gateway(release, Path(folder) / 'gateway')
            self.assertEqual(gw.stat().st_mode & 0o777, 0o700)
            self.assertTrue((gw / 'plan.mjs').is_file())
            self.assertTrue((gw / 'profile_gateway.mjs').is_file())
            self.assertEqual((gw / 'plan.mjs').stat().st_mode & 0o777, 0o600)


if __name__ == '__main__':
    unittest.main()
