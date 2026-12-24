"""Docker runtime unit tests. Runnable on macOS or Linux without root.

Synthetic only: a dummy internal HTTP server stands in for the workbench.
Live three-user isolation, bwrap, media, netbridge, plan.mjs, phone pairing,
OneBot E2E, and self-update rollback live in ``test_container_integration.py``.
"""
import http.client
import io
import ipaddress
import json
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import unittest
from contextlib import redirect_stdout
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from docker import broker as docker_broker
from docker import fence as docker_fence
from docker import setup, supervisor
from docker.broker import Broker, Refused, protected
from docker.console_proxy import Facade, serve
from docker.manager import Manager
from docker.netbridge import parse_upstream, start_bridges
from docker.phone_worker import DockerHostListener, DockerListener, DockerPhones, bridge_observed
from docker.supervisor import _parse_advertise
from luo import __version__, liveconfig, selfupdate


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


if __name__ == '__main__':
    unittest.main()
