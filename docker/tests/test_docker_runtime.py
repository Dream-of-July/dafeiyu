"""Docker runtime unit tests. Runnable on macOS or Linux without root.

Synthetic only: a dummy internal HTTP server stands in for the workbench.
Live three-user isolation, bwrap, media, netbridge, plan.mjs, phone pairing,
OneBot E2E, and self-update rollback live in ``test_container_integration.py``.
"""
import http.client
import io
import ipaddress
import json
import marshal
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import unittest
from contextlib import redirect_stdout
from email.message import Message
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from docker import broker as docker_broker
from docker import fence as docker_fence
from docker import setup, supervisor
from docker.broker import Broker, Refused, _copy_safe_tree, _snapshot_writable, protected
from docker.console_proxy import Facade, make_handler, serve
from docker.manager import Manager
from docker.netbridge import Bridge, _tune_socket, parse_upstream, start_bridges
from docker.phone_worker import DockerHostListener, DockerListener, DockerPhones, bridge_observed
from docker.supervisor import _parse_advertise
from luo import __version__, liveconfig, selfupdate


class _Dummy(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        if self.path == '/large':
            body = b'0123456789abcdef' * (32 * 1024)  # 512 KiB
            self.send_response(200)
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if self.path == '/nocl':
            body = b'no-content-length-body'
            self.send_response(200)
            self.send_header('Connection', 'close')
            self.end_headers()
            self.wfile.write(body)
            self.close_connection = True
            return
        body = ('internal:' + ('yes' if self.headers.get('X-Dafeiyu-Internal') else 'no')).encode()
        self.send_response(200)
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_HEAD(self):
        body = b'internal:yes'
        self.send_response(200)
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()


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

    def test_thread_start_failure_closes_client_and_accepts_next(self):
        bridge = object.__new__(Bridge)
        bridge.closed = threading.Event()
        bridge.slots = threading.BoundedSemaphore(1)
        bridge.server = Mock()
        first, second = Mock(), Mock()
        bridge.server.accept.side_effect = [(first, None), (second, None), OSError()]
        failed, started = Mock(), Mock()
        failed.start.side_effect = RuntimeError("can't start new thread")
        with patch('docker.netbridge.threading.Thread', side_effect=[failed, started]):
            bridge._serve()
        first.close.assert_called_once_with()
        second.close.assert_not_called()
        started.start.assert_called_once_with()

    def test_bridge_sets_nodelay_keepalive_and_caps_connections(self):
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            _tune_socket(s)
            self.assertNotEqual(s.getsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY), 0)
            self.assertNotEqual(s.getsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE), 0)
        finally:
            s.close()

        upstream = socket.create_server(('127.0.0.1', 0))
        up_port = upstream.getsockname()[1]
        local_port = _free_port()
        stop = threading.Event()
        accepted = []

        def accept_loop():
            upstream.settimeout(0.2)
            while not stop.is_set():
                try:
                    conn, _ = upstream.accept()
                except socket.timeout:
                    continue
                except OSError:
                    break
                accepted.append(conn)
                def echo(c):
                    try:
                        while chunk := c.recv(4096):
                            c.sendall(chunk)
                    except OSError:
                        pass
                    finally:
                        c.close()
                threading.Thread(target=echo, args=(conn,), daemon=True).start()

        t = threading.Thread(target=accept_loop, daemon=True)
        t.start()
        bridge = Bridge(f'127.0.0.1:{up_port}', local_port, max_connections=2).start()
        try:
            c1 = socket.create_connection(('127.0.0.1', local_port), timeout=3)
            c2 = socket.create_connection(('127.0.0.1', local_port), timeout=3)
            try:
                c1.sendall(b'one')
                c2.sendall(b'two')
                self.assertEqual(c1.recv(16), b'one')
                self.assertEqual(c2.recv(16), b'two')
                # 3rd concurrent connection exceeds max_connections=2 and is closed immediately.
                c3 = socket.create_connection(('127.0.0.1', local_port), timeout=3)
                try:
                    c3.settimeout(2)
                    self.assertEqual(c3.recv(16), b'')
                finally:
                    c3.close()
            finally:
                c1.close()
                c2.close()
            # After releasing slots, a new connection succeeds.
            for _ in range(20):
                try:
                    with socket.create_connection(('127.0.0.1', local_port), timeout=2) as c4:
                        c4.sendall(b'ok')
                        if c4.recv(16) == b'ok':
                            break
                except OSError:
                    pass
                import time
                time.sleep(0.05)
            else:
                self.fail('bridge did not accept new connection after slots freed')
        finally:
            stop.set()
            bridge.close()
            upstream.close()
            for conn in accepted:
                try:
                    conn.close()
                except OSError:
                    pass
            t.join(timeout=2)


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
        response, body = self._request(
            'POST', '/__login__', body='token=wrong',
            headers={'Host': f'127.0.0.1:{self.port}',
                     'Content-Type': 'application/x-www-form-urlencoded'},
        )
        self.assertEqual(response.status, 401)
        self.assertIn('口令不正确'.encode(), body)
        self.assertIn(b'name="token"', body)

    def test_good_token_proxies_and_subscription_return(self):
        cookie = self._login()
        response, body = self._request('GET', '/', headers={'Host': f'127.0.0.1:{self.port}', 'Cookie': cookie})
        self.assertEqual(body, b'internal:yes')
        # Worker secret updates dynamically without rebinding port 18765.
        self.facade.set_worker('rotated-secret', True)
        # The browser comes from the sign-in site and sends no cookie along.
        response, body = self._request('GET', '/subscription-return')
        self.assertEqual(response.status, 200)
        self.assertIn(b'/#connection', body)

    def test_an_expired_login_is_told_apart_from_a_refusal(self):
        response, body = self._request('POST', '/api/state', body='{}')
        self.assertEqual(response.status, 401)
        self.assertEqual(json.loads(body), {'error': '登录已过期，请重新登录。'})
        self.assertIn('登录已过期，请重新登录。', (Path(__file__).resolve().parents[2] / 'web/ui-api.mjs').read_text())

    def test_docker_may_publish_another_port(self):
        self.assertTrue(all(map(self.facade.allowed_host, ('127.0.0.1:9000', 'localhost:80', '[::1]:9000'))))
        self.assertFalse(any(map(self.facade.allowed_host, ('127.0.0.1.evil.example:9000', '10.0.0.1:18765', ''))))

    def test_strangers_cannot_lock_the_owner_out(self):
        def enter(token):
            return self._request('POST', '/__login__', body='token=' + token,
                                 headers={'Host': f'127.0.0.1:{self.port}'})[0].status
        self.assertEqual([enter('wrong') for _ in range(6)], [401] * 5 + [429])
        self.assertEqual(enter('test-token-123'), 429)  # short enough to guess
        self.facade.token = b'0123456789abcdef' * 4
        self.assertEqual(enter('wrong'), 429)
        self.assertEqual(enter('0123456789abcdef' * 4), 303)

    def test_a_refused_body_is_never_taken_for_the_next_request(self):
        hidden = 'POST /api/ws-rollback HTTP/1.1\r\nX-Pad: '
        with socket.create_connection(('127.0.0.1', self.port), timeout=3) as sock:
            sock.sendall((f'POST /x HTTP/1.1\r\nHost: 127.0.0.1:{self.port}\r\nConnection: keep-alive\r\n'
                          f'Content-Length: {len(hidden)}\r\n\r\n{hidden}').encode())
            answer = b''
            try:
                while part := sock.recv(4096):
                    answer += part
            except ConnectionResetError:
                pass
        self.assertEqual(answer.count(b'HTTP/1.'), 1)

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

    def test_head_healthz_returns_status_without_body(self):
        response, body = self._request('HEAD', '/healthz', headers={'Host': f'127.0.0.1:{self.port}'})
        self.assertEqual(response.status, 200)
        self.assertEqual(body, b'')
        self.assertGreater(int(response.getheader('Content-Length') or '0'), 0)
        self.facade.set_worker('', False)
        response, body = self._request('HEAD', '/healthz', headers={'Host': f'127.0.0.1:{self.port}'})
        self.assertEqual(response.status, 503)
        self.assertEqual(body, b'')

    def test_proxy_streams_large_content_length_and_handles_no_cl(self):
        cookie = self._login()
        hdrs = {'Host': f'127.0.0.1:{self.port}', 'Cookie': cookie}
        response, body = self._request('GET', '/large', headers=hdrs)
        self.assertEqual(response.status, 200)
        self.assertEqual(len(body), 512 * 1024)
        self.assertEqual(body, b'0123456789abcdef' * (32 * 1024))
        response, body = self._request('GET', '/nocl', headers=hdrs)
        self.assertEqual(response.status, 200)
        self.assertEqual(body, b'no-content-length-body')

    def test_proxy_streaming_post_header_error_te_cl_and_204(self):
        # Raw TCP upstream to craft truncated, conflicting TE+CL, and 204 responses.
        raw_srv = socket.create_server(('127.0.0.1', 0))
        raw_port = raw_srv.getsockname()[1]
        stop = threading.Event()
        raw_srv.settimeout(0.2)

        def serve_raw():
            while not stop.is_set():
                try:
                    conn, _ = raw_srv.accept()
                except socket.timeout:
                    continue
                except OSError:
                    break
                with conn:
                    req = conn.recv(4096)
                    first = req.split(b'\r\n', 1)[0]
                    if b' /truncated ' in first:
                        conn.sendall(b'HTTP/1.1 200 OK\r\nContent-Length: 100\r\n\r\nhello')
                    elif b' /te-cl ' in first:
                        body = b'0123456789abcdefghij'
                        conn.sendall(
                            b'HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\nContent-Length: 5\r\n\r\n'
                            + f'{len(body):x}\r\n'.encode() + body + b'\r\n0\r\n\r\n'
                        )
                    elif b' /nocontent ' in first:
                        conn.sendall(b'HTTP/1.1 204 No Content\r\n\r\n')

        t = threading.Thread(target=serve_raw, daemon=True)
        t.start()
        p = _free_port()
        fac = Facade('tok', raw_port, 'docker-uid')
        srv = serve(fac, p, 'sec')
        try:
            c = http.client.HTTPConnection('127.0.0.1', p, timeout=5)
            c.request('POST', '/__login__', body='token=tok',
                      headers={'Host': f'127.0.0.1:{p}', 'Content-Type': 'application/x-www-form-urlencoded'})
            r = c.getresponse()
            r.read()
            cookie = r.getheader('Set-Cookie').split(';')[0]
            c.close()

            # 1. Conflicting TE+CL must not emit Content-Length: 5 followed by 20 bytes.
            c = http.client.HTTPConnection('127.0.0.1', p, timeout=5)
            c.request('GET', '/te-cl', headers={'Host': f'127.0.0.1:{p}', 'Cookie': cookie})
            r = c.getresponse()
            data = r.read()
            c.close()
            self.assertEqual(r.status, 200)
            self.assertEqual(r.getheader('Content-Length'), '20')
            self.assertEqual(data, b'0123456789abcdefghij')

            # 2. 204 No Content must not add a Content-Length header.
            c = http.client.HTTPConnection('127.0.0.1', p, timeout=5)
            c.request('GET', '/nocontent', headers={'Host': f'127.0.0.1:{p}', 'Cookie': cookie})
            r = c.getresponse()
            data = r.read()
            c.close()
            self.assertEqual(r.status, 204)
            self.assertIsNone(r.getheader('Content-Length'))
            self.assertEqual(data, b'')

            # 3. Post-header upstream truncation must never inject a raw 503 response into the body.
            with socket.create_connection(('127.0.0.1', p), timeout=5) as s:
                s.settimeout(3)
                s.sendall(f'GET /truncated HTTP/1.1\r\nHost: 127.0.0.1:{p}\r\nCookie: {cookie}\r\nConnection: close\r\n\r\n'.encode())
                raw = bytearray()
                while chunk := s.recv(4096):
                    raw.extend(chunk)
            self.assertNotIn(b'503 Service Unavailable', raw)
        finally:
            stop.set()
            srv.shutdown()
            srv.server_close()
            raw_srv.close()
            t.join(timeout=2)


class TestConsoleProxyMethods(unittest.TestCase):
    def setUp(self):
        self.facade = Facade('tok', 1, 'docker-uid')
        self.handler = make_handler(self.facade, 18765, 'sec')

    def request(self, method, path, *, authenticated=True):
        handler = object.__new__(self.handler)
        handler.command = method
        handler.path = path
        handler.request_version = 'HTTP/1.0'
        handler.requestline = f'{method} {path} HTTP/1.0'
        handler.headers = Message()
        handler.headers['Host'] = '127.0.0.1:18765'
        if authenticated:
            handler.headers['Cookie'] = 'dafeiyu_console=' + self.facade.cookie_value(4102444800)
        handler.wfile = io.BytesIO()
        return handler

    def test_parallel_logins_respect_the_limit_and_keep_long_token_access(self):
        for secret, final in (('1234', 429), ('x'*32, 303)):
            with self.subTest(secret_length=len(secret)):
                facade = Facade(secret, 1, 'docker-uid')
                handler = make_handler(facade, 0)
                count = 11
                barrier = threading.Barrier(count)
                done = threading.Event()
                replies = []
                lock = threading.Lock()

                def request(correct):
                    class Body:
                        def read(self, length):
                            barrier.wait(timeout=5)
                            if correct and not done.wait(5):
                                raise TimeoutError
                            return ('token=' + (secret if correct else 'wrong')).encode()

                    h = object.__new__(handler)
                    h.client_address = ('192.0.2.10', 0)
                    h.headers = Message()
                    h.headers['Content-Length'] = str(len(secret) + 6)
                    h.rfile = Body()

                    def reply(code, *args, **kwargs):
                        with lock:
                            replies.append(code)
                            if len(replies) == count - 1:
                                done.set()
                    h._reply = reply
                    h._login()

                threads = [threading.Thread(target=request, args=(i == count-1,)) for i in range(count)]
                for thread in threads:
                    thread.start()
                for thread in threads:
                    thread.join(6)
                self.assertFalse(any(t.is_alive() for t in threads))
                self.assertEqual((sorted(replies[:-1]), replies[-1:]), ([401]*5 + [429]*5, [final]))
                self.assertTrue(facade.throttled('192.0.2.10'))

    def test_head_only_serves_health_and_login(self):
        with patch('docker.console_proxy.http.client.HTTPConnection') as connect:
            for path, authenticated, expected in (
                ('/healthz', True, 200), ('/', False, 200),
                ('/', True, 405), ('/large', True, 405),
                ('/subscription-return', False, 405),
                ('/subscription-return', True, 405),
            ):
                with self.subTest(path=path, authenticated=authenticated):
                    handler = self.request('HEAD', path, authenticated=authenticated)
                    handler.do_HEAD()
                    head, body = handler.wfile.getvalue().split(b'\r\n\r\n', 1)
                    self.assertIn(f' {expected} '.encode(), head)
                    self.assertEqual(body, b'')
            connect.assert_not_called()

    def test_an_upload_keeps_its_file_name(self):
        backend = Mock(status=200, headers=Message())
        backend.getheaders.return_value = []
        backend.read.return_value = b'{}'
        with patch('docker.console_proxy.http.client.HTTPConnection') as connect:
            connect.return_value.getresponse.return_value = backend
            handler = self.request('POST', '/api/ws-upload')
            handler.headers['X-File-Name'] = 'note.txt'
            handler.headers['Content-Length'] = '3'
            handler.rfile = io.BytesIO(b'one')
            handler.do_POST()
        sent = connect.return_value.request.call_args.kwargs
        self.assertEqual((sent['headers']['X-File-Name'], sent['body']), ('note.txt', b'one'))

    def test_no_body_statuses_do_not_stream(self):
        for status in (101, 204, 304):
            with self.subTest(status=status):
                headers = Message()
                headers['Content-Length'] = '12'
                backend = Mock(status=status, headers=headers)
                backend.getheaders.return_value = list(headers.items())
                conn = Mock()
                conn.getresponse.return_value = backend
                handler = self.request('GET', '/')
                send_response = handler.send_response

                def after_close(code):
                    conn.close.assert_called_once_with()
                    send_response(code)

                handler.send_response = after_close
                with patch('docker.console_proxy.http.client.HTTPConnection', return_value=conn):
                    handler.do_GET()
                head, body = handler.wfile.getvalue().split(b'\r\n\r\n', 1)
                self.assertIn(f' {status} '.encode(), head)
                if status == 304:
                    self.assertIn(b'Content-Length: 12', head)
                else:
                    self.assertNotIn(b'Content-Length:', head)
                self.assertEqual(body, b'')
                backend.read.assert_not_called()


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


class TestWords(unittest.TestCase):
    @unittest.skipUnless(shutil.which('node'), 'needs Node.js')
    def test_the_page_shows_why_phones_cannot_be_turned_on(self):
        # The page replaces sentences that look like an error of a program.
        hint = DockerPhones._absent(type('Phones', (), {'observed': True})())
        page = Path(__file__).resolve().parents[2] / 'web/ui-api.mjs'
        code = f'import {{words}} from {json.dumps(page.as_uri())}; process.stdout.write(words({json.dumps(hint)}, 409))'
        done = subprocess.run(['node', '--input-type=module', '-e', code], capture_output=True, timeout=30, check=True)
        self.assertEqual(done.stdout.decode(), hint)

    def test_status_names_the_version_people_know(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(setup, 'DATA', Path(folder)), \
                patch.object(setup, 'HOME', Path(folder) / 'data-live'), \
                patch.object(setup, '_probe_healthz', return_value=(200, {})):
            for names, more in (([], ''), (['1.0-' + 'a'*20], '（安装编号 ' + 'a'*20 + '）')):
                (Path(folder) / 'releases.json').write_text(json.dumps(names))
                with redirect_stdout(io.StringIO()) as said:
                    setup.cmd_status()
                self.assertIn(f'版本：{__version__}{more}\n', said.getvalue())


class TestProtectedAndSingleUser(unittest.TestCase):
    def test_docker_tree_protected(self):
        self.assertTrue(selfupdate.is_protected('docker/broker.py'))
        self.assertEqual(selfupdate.refusal('docker/broker.py', 'x', '.'), '隔离用的文件只能随安装包更新。')
        root = Path(__file__).resolve().parents[2]
        files = protected(root, commands=False)
        self.assertIn(Path('docker/broker.py'), files)

    def test_no_code_of_hers_runs_here_yet(self):
        with tempfile.TemporaryDirectory() as folder:
            manager = Manager(Path(folder))
            asked = []
            broker = Broker(manager, Path(folder), on_restart=lambda: asked.append(1))
            try:
                for op in ('tool', 'test', 'install', 'rollback'):
                    with self.assertRaises(Refused, msg=op):
                        broker.dispatch({'op': op}, [], lambda: False)
                # Other groups or another owner take effect with a restart, which installs nothing.
                self.assertEqual((broker.dispatch({'op': 'restart'}, [], lambda: False), asked), ({}, [1]))
                state = broker.dispatch({'op': 'state'}, [], lambda: False)
                self.assertIn('previous', state)
            finally:
                broker.close()

    def test_bwrap_probe_returns_bool(self):
        self.assertIsInstance(docker_fence.check_bwrap(), bool)


class TestToolFiles(unittest.TestCase):
    def test_only_a_deleted_file_is_removed(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            workspace, box = root / 'workspace', root / 'box'
            for tree in (workspace, box):
                (tree / 'state').mkdir(parents=True)
                for name in ('grown', 'linked', 'changed', 'deleted'):
                    (tree / 'state' / name).write_text('old')
            before = docker_broker._snapshot_writable(box)
            with (box / 'state/grown').open('wb') as out:
                out.truncate(docker_broker.SYNC_FILE_LIMIT + 1)
            (box / 'state/second').hardlink_to(box / 'state/linked')
            (box / 'state/changed').write_text('new')
            (box / 'state/deleted').unlink()
            docker_broker._sync_back(box, workspace, before)
            self.assertEqual({p.name: p.read_text() for p in (workspace / 'state').iterdir()},
                             {'grown': 'old', 'linked': 'old', 'changed': 'new'})


class TestConfiguration(unittest.TestCase):
    WHO = dict(bot='100001', owner='100002', rooms='200001，200002')

    def test_every_line_the_wizard_offers_is_accepted_by_the_app(self):
        for lane, key in (('subscription', ''), ('local', ''), ('terra', 'k-1'), ('claude', 'k-1')):
            with self.subTest(lane):
                files = setup.binding(lane=lane, key=key, access='qq-1', model='my-model', **self.WHO)
                doc = json.loads(files['live.json'])
                liveconfig._validate(doc)
                self.assertEqual(list(files)[-1], 'live.json')
                self.assertEqual(doc['rooms'], ['200001', '200002'])
                # Without this file the model gateway ends at once.
                self.assertEqual(doc['provider'].get('key'), {'file': 'model.secret'} if lane != 'local' else None)
                self.assertEqual('model.secret' in files, lane != 'local')

    def test_a_wrong_answer_is_refused_before_anything_is_written(self):
        for change in (dict(bot='abc'), dict(rooms=''), dict(owner='100001'), dict(rooms='200001,200001'),
                       dict(lane='gpt'), dict(lane=''), dict(lane='terra'), dict(model=''), dict(model='两个 词'),
                       dict(access='口令'), dict(lane='terra', key='same', access='same')):
            with self.subTest(change), self.assertRaises(ValueError) as caught:
                setup.binding(**{**self.WHO, 'lane': 'local', 'model': 'm', **change})
            self.assertRegex(str(caught.exception), '[一-龥]')

    def wizard(self, home, said, secrets=(), env=None):
        """Run setup with these answers; returns (exit code, live.json, what it asked)."""
        said, secrets, asked = iter(said), iter(secrets), []

        def answer(source):
            return lambda prompt='': (asked.append(prompt), next(source))[1]
        with patch.object(setup, 'HOME', home), patch.dict('os.environ', env or {}, clear=True), \
                patch('builtins.input', answer(said)), patch.object(setup.getpass, 'getpass', answer(secrets)), \
                patch('builtins.print'):
            code = setup.cmd_setup()
        self.assertEqual((list(said), list(secrets)), ([], []))
        live = home / 'live.json'
        return code, json.loads(live.read_text()) if live.exists() else None, asked

    def test_changing_the_model_keeps_everything_else(self):
        with tempfile.TemporaryDirectory() as folder:
            home = Path(folder) / 'data-live'
            code, doc, _ = self.wizard(home, ['100001', '100002', '200001', 'terra'], ['k-1', 'qq-1'])
            self.assertEqual((code, doc['provider']['lane']), (0, 'terra'))
            saved = {**doc, 'rooms': ['200001', '200002'], 'aliases': {'200001': '小鱼塘', '200002': '厨房'},
                     'owner_name': '小七', 'owner_pronoun': '她'}
            (home / 'live.json').write_text(json.dumps(saved))
            code, doc, asked = self.wizard(home, ['', '', '', 'local', 'qwen3:8b'], ['', ''])
            self.assertEqual((code, doc['provider']['model']), (0, 'qwen3:8b'))
            self.assertIn('200001,200002', asked[2])
            for name in ('bot', 'owner', 'rooms', 'aliases', 'owner_name', 'owner_pronoun', 'access'):
                self.assertEqual(doc[name], saved[name], name)
            # The key of another line is not offered or kept, and no key is ever shown.
            self.assertNotIn('key', doc['provider'])
            self.assertNotRegex(''.join(asked), 'k-1|qq-1')
            self.assertEqual((home / 'snowluma.secret').read_text(), 'qq-1\n')
            self.assertEqual(json.loads((home / 'live.json.bak').read_text()), saved)
            # The same line again: an empty answer keeps its model, 无 drops the password.
            code, doc, _ = self.wizard(home, ['', '', '200002', '', ''], ['', '无'])
            self.assertEqual((code, doc['provider']['model'], doc['aliases']), (0, 'qwen3:8b', {'200002': '厨房'}))
            self.assertNotIn('access', doc)
            # Another owner does not get the last one's name.
            self.assertNotIn('owner_name', self.wizard(home, ['', '100003', '', '', ''], ['', ''])[1])

    def test_failed_reconfiguration_keeps_original_files(self):
        import errno
        with tempfile.TemporaryDirectory() as folder:
            home = Path(folder) / 'data-live'
            self.wizard(home, ['100001', '100002', '200001', 'terra'], ['k-1', 'qq-1'])
            self.wizard(home, ['', '', '', 'terra'], ['k-2', 'qq-2'])
            before = {p.name: p.read_bytes() for p in home.iterdir()}
            replace = os.replace

            def fail_live(source, destination, *args, **kwargs):
                if Path(destination) == home / 'live.json':
                    raise OSError(errno.ENOSPC, 'synthetic disk full')
                return replace(source, destination, *args, **kwargs)

            with patch.object(setup.os, 'replace', side_effect=fail_live), self.assertRaises(OSError):
                self.wizard(home, ['', '', '', 'claude'], ['k-new', 'qq-new'])
            self.assertEqual({p.name: p.read_bytes() for p in home.iterdir()}, before)
            with patch.object(setup, 'HOME', home):
                self.assertEqual(setup._saved()[1:], ('k-2', 'qq-2'))

    def test_subscription_setup_preserves_paid_settings_but_selects_subscription(self):
        from luo import controls
        with tempfile.TemporaryDirectory() as folder:
            home = Path(folder) / 'data-live'
            self.wizard(home, ['100001', '100002', '200001', 'terra'], ['k-1', 'qq-1'])
            profile = dict(id='c'*32, slot='d'*32, name='synthetic', format='openai', style='chat',
                           base='https://fixture.example/v1', model='custom')
            options = dict(controls.DEFAULTS, route='api', apiModel='gpt-5-mini',
                           apiProvider='anthropic', openaiSlot='a'*32, anthropicSlot='b'*32,
                           apiProfiles=[profile], apiProfile=profile['id'])
            setup._private(home / 'controls.json', json.dumps(options).encode())
            setup._private(home / 'openai.secret', b'synthetic-paid-key')
            setup._private(home / 'anthropic.secret', b'synthetic-other-key')
            slot = home / ('profile-' + profile['slot'] + '.secret')
            setup._private(slot, b'synthetic-custom-key')
            self.assertEqual(self.wizard(home, ['', '', '', 'subscription'], [''])[0], 0)
            if os.geteuid() == 0:
                # Setup hands the folder to the worker account; these settings only open for their owner.
                for item in (home, *home.iterdir()):
                    os.chown(item, 0, 0)
            self.assertEqual(controls.load(home), dict(options, route='subscription'))
            self.assertEqual((home / 'openai.secret').read_bytes(), b'synthetic-paid-key')
            self.assertEqual((home / 'anthropic.secret').read_bytes(), b'synthetic-other-key')
            self.assertEqual(slot.read_bytes(), b'synthetic-custom-key')

    def test_a_refused_answer_changes_nothing(self):
        with tempfile.TemporaryDirectory() as folder:
            home = Path(folder) / 'data-live'
            self.assertEqual(self.wizard(home, ['100001', '100002', '200001', 'local', ''], ['', ''])[:2], (2, None))

    def test_the_environment_answers_only_when_nothing_is_typed(self):
        with tempfile.TemporaryDirectory() as folder:
            home, key = Path(folder) / 'data-live', Path(folder) / 'key'
            key.write_text('k-2\n')
            env = {'DAFEIYU_MODEL_LANE': 'terra', 'DAFEIYU_MODEL_KEY_FILE': str(key), 'DAFEIYU_BOT_QQ': '100001'}
            code, doc, _ = self.wizard(home, ['', '100002', '200001', ''], ['', ''], env)
            self.assertEqual((code, doc['bot'], doc['provider']['lane']), (0, '100001', 'terra'))
            self.assertEqual((home / 'model.secret').read_text(), 'k-2\n')
            code, doc, _ = self.wizard(home, ['', '', '', 'subscription'], [''], env)
            self.assertEqual((code, doc['provider']['base']), (0, setup.GATEWAY))

    def test_a_mistyped_address_does_not_stop_the_others(self):
        free, failed = _free_port(), []
        bridges = start_bridges([('ws://napcat:3001', 3001), ('', 3002), ('napcat:3001', free)],
                                lambda *what: failed.append(what))
        try:
            self.assertEqual([b.local_port for b in bridges], [free])
            self.assertEqual([what[:2] for what in failed], [('ws://napcat:3001', 3001)])
            self.assertIsInstance(failed[0][2], ValueError)
        finally:
            for bridge in bridges:
                bridge.close()

    def test_a_restart_keeps_what_the_workbench_saved(self):
        with tempfile.TemporaryDirectory() as folder:
            config, manager = Path(folder) / 'config', Manager(Path(folder) / 'data')
            config.mkdir()
            manager.HOME.mkdir(parents=True)
            source, live = config / 'live.json', manager.HOME / 'live.json'
            with patch.object(supervisor, 'CONFIG', config), patch.object(supervisor, 'log'):
                for written, wanted in (('{"a": 1}', '{"a": 1}'), (None, '{"saved": 1}'), ('{"a": 2}', '{"a": 2}')):
                    if written:
                        source.write_text(written)
                    else:
                        live.write_text('{"saved": 1}')
                    supervisor.import_config(manager)
                    self.assertEqual(live.read_text(), wanted)

    def test_host_networking_keeps_the_login_page_on_this_computer(self):
        for env, wanted in (({}, '0.0.0.0'), ({'DAFEIYU_NETWORK_MODE': 'host'}, '127.0.0.1'),
                            ({'DAFEIYU_NETWORK_MODE': 'host', 'DAFEIYU_BIND': '0.0.0.0'}, '0.0.0.0')):
            with patch.dict('os.environ', env, clear=True):
                self.assertEqual(supervisor.bind_address(), wanted)

    def test_root_never_hands_over_what_a_link_points_to(self):
        with tempfile.TemporaryDirectory() as folder:
            link = Path(folder) / 'workshop'
            link.symlink_to(folder)
            with patch('os.geteuid', return_value=0), patch('os.chown') as chown, self.assertRaises(SystemExit):
                supervisor._chown(link, 10001, 10001, 0o700)
            chown.assert_not_called()


class TestSupervisorHealth(unittest.TestCase):
    def test_stop_allows_a_31_second_renewal_to_finish(self):
        proc = Mock(pid=12345)
        def wait(timeout):
            if timeout < 31:
                raise subprocess.TimeoutExpired('worker', timeout)
            return 0
        proc.wait.side_effect = wait
        with patch.object(supervisor.os, 'killpg') as kill:
            supervisor.stop_worker(proc)
        self.assertGreaterEqual(proc.wait.call_args_list[0].kwargs['timeout'], 35)
        self.assertEqual(kill.call_args_list[0].args[1], supervisor.signal.SIGTERM)

    def test_steady_worker_recovers_brief_timeouts_then_exits_on_sustained_loss(self):
        proc, manager, facade = Mock(), Mock(), Mock()
        proc.poll.return_value = None
        good = {'app': 'ALuo'}
        readings = iter([good, None, None, good, None, None, None])
        clock = [0.0]
        def wait(seconds):
            clock[0] += seconds
        with patch.object(supervisor, 'probe_internal', side_effect=lambda *_: next(readings)) as probe, \
                patch.object(supervisor, 'STOP') as stop, patch.object(supervisor, 'RESTART') as restart, \
                patch.object(supervisor.time, 'monotonic', side_effect=lambda: clock[0]):
            stop.is_set.side_effect = lambda: clock[0] > 90
            stop.wait.side_effect = wait
            restart.is_set.return_value = False
            outcome, _ = supervisor.watch(proc, 1, 'secret', manager, None, facade)
        self.assertEqual(outcome, 'exit')
        self.assertEqual(probe.call_count, 7)
        facade.set_worker.assert_called_with('secret', False)


class TestManagerStage(unittest.TestCase):
    def test_a_release_damaged_by_a_power_cut_is_replaced(self):
        root = Path(__file__).resolve().parents[2]
        with tempfile.TemporaryDirectory() as folder:
            manager = Manager(Path(folder))
            name, target = manager.stage(root)
            (target / 'luo/studio.py').write_bytes(b'')
            self.assertEqual(manager.stage(root), (name, target))
            self.assertEqual((target / 'luo/studio.py').read_bytes(), (root / 'luo/studio.py').read_bytes())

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


class TestManagerPerformance(unittest.TestCase):
    def test_sync_base_skips_stage_when_unchanged_and_re_stages_on_sdk_change(self):
        root = Path(__file__).resolve().parents[2]
        with tempfile.TemporaryDirectory() as folder:
            data = Path(folder)
            src = data / 'base-src'
            for rel in Manager(data, base=root).contents(root):
                dst = src / rel
                dst.parent.mkdir(parents=True, exist_ok=True)
                dst.write_bytes((root / rel).read_bytes())
            manager = Manager(data, base=root)
            name, changed = manager.sync_base(src)
            self.assertTrue(changed)
            release = manager.release_path(name)
            pycs = list((release / 'luo/__pycache__').glob('*.pyc'))
            self.assertTrue(pycs)
            code = marshal.loads(pycs[0].read_bytes()[16:])
            self.assertTrue(code.co_filename.startswith(str(release / 'luo')), code.co_filename)
            self.assertFalse((release / 'docker/__pycache__').exists())
            self.assertFalse((release / 'platforms/__pycache__').exists())
            self.assertEqual(manager.fingerprint(release), name)
            rel_protected = protected(release, commands=False)
            self.assertFalse(any('__pycache__' in p.parts for p in rel_protected))
            self.assertIn(Path('docker/broker.py'), rel_protected)

            with patch.object(manager, 'stage', side_effect=AssertionError('must not re-stage')):
                again, changed_again = manager.sync_base(src)
            self.assertEqual(again, name)
            self.assertFalse(changed_again)

            manager.write(manager.BASE_RECORD, {'release': name})
            refreshed, _ = manager.sync_base(src)
            self.assertEqual(refreshed, name)
            self.assertEqual(manager.read(manager.BASE_RECORD).get('base'), name)

            sdk = data / '_sdk_local.json'
            sdk.write_text('{"synthetic": true}\n', encoding='utf8')
            sdk_name, sdk_changed = manager.sync_base(src, sdk_local=sdk)
            self.assertTrue(sdk_changed)
            self.assertNotEqual(sdk_name, name)
            with patch.object(manager, 'stage', side_effect=AssertionError('must not re-stage same sdk')):
                sdk_again, sdk_changed_again = manager.sync_base(src, sdk_local=sdk)
            self.assertEqual(sdk_again, sdk_name)
            self.assertFalse(sdk_changed_again)

            sdk.write_text('{"synthetic": 2}\n', encoding='utf8')
            pinned_name, pinned_changed = manager.sync_base(src, sdk_local=sdk, pin=True)
            self.assertEqual(pinned_name, sdk_name)
            self.assertFalse(pinned_changed)
            self.assertEqual(manager.read(manager.BASE_RECORD).get('release'), sdk_name)
            unpinned_name, unpinned_changed = manager.sync_base(src, sdk_local=sdk, pin=False)
            self.assertTrue(unpinned_changed)
            self.assertNotEqual(unpinned_name, sdk_name)

    def test_sync_base_repairs_damaged_current_or_recorded_release_even_when_pinned(self):
        root = Path(__file__).resolve().parents[2]
        for pin in (False, True):
            for damaged in ('current', 'recorded'):
                with self.subTest(pin=pin, damaged=damaged), tempfile.TemporaryDirectory() as folder:
                    manager = Manager(Path(folder))
                    base_name, _ = manager.sync_base(root)
                    sdk = Path(folder) / 'sdk.json'
                    sdk.write_text('{"synthetic": true}')
                    current = manager.install_tree(root, sdk_local=sdk)
                    broken = current if damaged == 'current' else base_name
                    (manager.release_path(broken) / 'luo/studio.py').write_bytes(b'')
                    result, _ = manager.sync_base(root, pin=pin)
                    self.assertTrue(manager.intact(result))
                    self.assertTrue(manager.intact(base_name))
                    self.assertEqual(result, base_name if damaged == 'current' else current)

    def test_a_damaged_base_record_does_not_move_a_pinned_version(self):
        root = Path(__file__).resolve().parents[2]
        with tempfile.TemporaryDirectory() as folder:
            manager = Manager(Path(folder))
            base_name, _ = manager.sync_base(root)
            sdk = Path(folder) / 'sdk.json'
            sdk.write_text('{"synthetic": true}')
            current = manager.install_tree(root, sdk_local=sdk)
            manager.write(manager.BASE_RECORD, {})
            self.assertEqual(manager.sync_base(root, pin=True), (current, False))
            self.assertEqual(manager.current_release(), current)

    def test_sync_base_repairs_dangling_release_link_even_when_pinned(self):
        root = Path(__file__).resolve().parents[2]
        with tempfile.TemporaryDirectory() as folder:
            manager = Manager(Path(folder))
            name, _ = manager.sync_base(root)
            target = manager.release_path(name)
            target.rename(Path(folder) / 'old-files')
            target.symlink_to(Path(folder) / 'missing', target_is_directory=True)
            repaired, _ = manager.sync_base(root, pin=True)
            self.assertEqual(repaired, name)
            self.assertFalse(target.is_symlink())
            self.assertTrue(manager.intact(name))

    def test_gateway_uses_one_safe_descriptor_and_bounded_read(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            manager = Manager(root)
            source = root / 'release/web'
            source.mkdir(parents=True)
            (source / 'plan.mjs').write_bytes(b'abc')
            gw = manager.stage_gateway(source.parent, root / 'gateway')
            plan = gw / 'plan.mjs'
            initial = plan.stat().st_ino
            real_open, real_fstat, real_read = os.open, os.fstat, os.read
            opened = []
            def check_open(path, flags, *args, **kwargs):
                fd = real_open(path, flags, *args, **kwargs)
                if Path(path) == plan:
                    self.assertTrue(flags & os.O_NOFOLLOW)
                    self.assertTrue(flags & os.O_NONBLOCK)
                    opened.append(fd)
                return fd
            with patch('docker.manager.os.open', side_effect=check_open), \
                    patch('docker.manager.os.fstat', wraps=real_fstat) as fstat, \
                    patch('docker.manager.os.read', wraps=real_read) as read:
                manager.stage_gateway(source.parent, gw)
            self.assertEqual(len(opened), 1)
            fstat.assert_any_call(opened[0])
            read.assert_any_call(opened[0], 4)
            self.assertEqual(plan.stat().st_ino, initial)
            plan.unlink()
            os.mkfifo(plan, 0o600)
            manager.stage_gateway(source.parent, gw)
            self.assertEqual(plan.read_bytes(), b'abc')

    def test_stage_gateway_skips_unchanged_files_and_repairs_drift(self):
        root = Path(__file__).resolve().parents[2]
        with tempfile.TemporaryDirectory() as folder:
            manager = Manager(Path(folder), base=root)
            name = manager.install_tree(root)
            release = manager.release_path(name)
            gw = Path(folder) / 'gateway'
            manager.stage_gateway(release, gw)
            plan = gw / 'plan.mjs'
            first_ino = plan.stat().st_ino

            manager.stage_gateway(release, gw)
            self.assertEqual(plan.stat().st_ino, first_ino)

            stray = gw / 'stray.mjs'
            stray.write_text('stale', encoding='utf8')
            os.chmod(plan, 0o644)
            manager.stage_gateway(release, gw)
            self.assertEqual(plan.stat().st_mode & 0o777, 0o600)
            self.assertFalse(stray.exists())

            plan.write_bytes(b'corrupted')
            os.chmod(plan, 0o600)
            manager.stage_gateway(release, gw)
            self.assertEqual(plan.read_bytes(), (release / 'web/plan.mjs').read_bytes())

    def test_settled_trial_preserves_two_successive_rollbacks(self):
        root = Path(__file__).resolve().parents[2]
        with tempfile.TemporaryDirectory() as folder:
            manager = Manager(Path(folder))
            manager.HOME.mkdir()
            sdk = Path(folder) / 'sdk.json'
            names = []
            for i in range(4):
                sdk.write_text(json.dumps({'synthetic': i}))
                names.append(manager.install_tree(root, sdk_local=sdk))
            manager.write(manager.BASE_RECORD, {'release': names[0]})
            trial = {'from_release': names[-2], 'to_release': names[-1], 'patch_id': 'p1',
                     'require_ready': False, 'probation_seconds': 1}
            manager.write(manager.PENDING, trial)
            facade = Mock()
            proc = Mock()
            proc.poll.return_value = None
            with patch.object(supervisor, 'probe_internal', return_value={'app': 'ALuo'}), \
                    patch.object(supervisor, 'RESTART') as restart, \
                    patch.object(supervisor, 'STOP') as stop, \
                    patch.object(supervisor.time, 'monotonic', side_effect=[0, 2]), \
                    patch.object(supervisor, 'log'):
                restart.is_set.return_value = True
                stop.is_set.return_value = False
                self.assertEqual(supervisor.watch(proc, 1, 'secret', manager, trial, facade),
                                 ('restart', ''))
            with patch.object(setup, 'DATA', manager.ROOT), redirect_stdout(io.StringIO()):
                self.assertEqual(setup.cmd_rollback(), 0)
                self.assertEqual(setup.cmd_rollback(), 0)
            self.assertEqual(manager.current_release(), names[1])


class TestWorkshopStaging(unittest.TestCase):
    def test_copy_safe_tree_skips_git_and_records_same_snapshot(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            ws = root / 'workshop'
            box = root / 'box'
            for rel, body in (
                ('.git/objects/pack.bin', b'git-history' * 100),
                ('tools/hello.py', b'print("hi")\n'),
                ('state/data.json', b'{"ok": true}\n'),
                ('state/tmp/scratch.txt', b'ephemeral\n'),
                ('published/p.py', b'x = 1\n'),
                ('active.json', b'{}'),
            ):
                p = ws / rel
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_bytes(body)
            recorded = {}
            _copy_safe_tree(
                ws, box,
                dir_mode=0o750, file_mode=0o640, uid=os.getuid(), gid=os.getgid(),
                writable_dirs=docker_fence.WRITABLE_DIRS,
                skip_rel=('state/tmp', '.git'),
                record_writable=recorded,
            )
            self.assertFalse((box / '.git').exists())
            self.assertFalse((box / 'state/tmp').exists())
            self.assertTrue((box / 'published/p.py').is_file())
            self.assertEqual(recorded, _snapshot_writable(box))
            self.assertEqual(set(recorded), {'tools/hello.py', 'state/data.json'})


if __name__ == '__main__':
    unittest.main()
