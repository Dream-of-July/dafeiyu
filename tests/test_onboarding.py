"""Synthetic loopback OneBot, private temporary bindings, no real broker or model."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, redirect_stdout
import http.client
import io
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from luo import controls, liveconfig, onboarding, outside, studio
from luo.studio import Problem
from mac import fence, links, setup
from test_local_connection import websocket_read, websocket_send, websocket_upgrade
from test_recovery import frame

TOKEN = 'fixture-only-Secret'
LOGIN = dict(user_id=99101, nickname='她')
FRIENDS = [dict(user_id=uid, nickname='同名') for uid in (123450, 223450, 99101)]
GROUPS = [dict(group_id=uid, group_name='朋友群', member_count=23) for uid in (123, 234)]


def private(path, doc):
    path.write_text(json.dumps(doc))
    path.chmod(0o600)


class Ports(unittest.TestCase):
    def test_draft_can_only_contribute_its_own_loopback_port(self):
        home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        draft, live = home / 'setup.json', home / 'live.json'
        self.assertEqual(links.binding_ports(home), ())
        for url in ('ws://localhost:1234/', 'ws://10.0.0.1:1234/', 'ws://127.0.0.1:3//x',
                    'ws://127.0.0.1:0', 'ws://127.0.0.1:65536', 'ws://127.0.0.1:1/../x',
                    'ws://127.0.0.1:2/a?t', None, *(f'ws://127.0.0.1:{p}' for p in fence.HOST_PORTS)):
            private(draft, dict(url=url))
            self.assertEqual(links.binding_ports(home), ())
        doc = dict(url='ws://127.0.0.1:34567/', provider=dict(lane='local', base='http://127.0.0.1:32112/v1'))
        private(draft, doc)
        ports = links.binding_ports(home)
        self.assertEqual(ports, (34567,))
        profile = fence.app_profile(home.parent, home, binding=ports)
        self.assertIn('localhost:34567', profile)
        self.assertNotIn('32112', profile)
        draft.chmod(0o644)
        self.assertEqual(links.binding_ports(home), ())
        draft.chmod(0o600)
        live.symlink_to(home / 'absent')
        self.assertEqual(links.binding_ports(home), ())
        live.unlink()
        private(live, dict(doc, enabled=True, send=True, old_sender_stopped=False))
        self.assertEqual(links.binding_ports(home), ())
        private(live, dict(doc, enabled=True, send=True, old_sender_stopped=True, url='ws://127.0.0.1:54321/'))
        self.assertEqual(links.binding_ports(home), (54321, 32112))
        live.unlink()
        draft.rename(home / 'target')
        draft.symlink_to(home / 'target')
        self.assertEqual(links.binding_ports(home), ())


class Routes(unittest.TestCase):
    def test_the_page_reaches_every_step_and_a_slow_one_blocks_nothing(self):
        from pair_transport import use_pairs
        use_pairs(self)
        home = Path(self.enterContext(tempfile.TemporaryDirectory())) / 'data-live'
        home.mkdir(mode=0o700)
        self.enterContext(patch.object(outside, 'enabled', return_value=True))
        self.enterContext(patch.object(onboarding.sys, 'platform', 'darwin'))
        with studio.start(home, 0) as server:
            app, port = server.studio, server.server_address[1]
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()

            def post(route, **body):
                link = http.client.HTTPConnection('127.0.0.1', port, timeout=5)
                with closing(link):
                    link.request('POST', '/api/' + route, json.dumps(body),
                                 {'X-ALuo': app.csrf, 'Content-Type': 'application/json', 'Origin': f'http://127.0.0.1:{port}'})
                    answer = link.getresponse()
                    return answer.status, json.loads(answer.read())
            try:
                code, first = post('setup-state')
                self.assertEqual((code, first['setup']['step']), (200, 'qq'))
                self.assertEqual(post('setup-state')[1]['run'], first['run'])
                self.assertNotIn(app.csrf, json.dumps(first))
                started, go = threading.Event(), threading.Event()

                def slow(url, token):
                    started.set()
                    go.wait(5)
                    return dict(url=url, token=token)
                with patch.object(app.setup, 'connect', slow), ThreadPoolExecutor(1) as pool:
                    waiting = pool.submit(post, 'setup-connect', url='a', token='b')
                    self.assertTrue(started.wait(3))
                    self.assertEqual(post('state')[0], 200)
                    go.set()
                    self.assertEqual(waiting.result(5), (200, dict(url='a', token='b')))
                self.assertEqual(post('setup-connect', url='a')[0], 400)
                self.assertEqual(post('setup-save', owner='1')[0], 400)
                for route, method, body in (('probe', 'probe', {}), ('finish', 'finish', {}), ('reset', 'reset', {}),
                                            ('save', 'save', dict(owner='o', name='n', pronoun='她', groups=['1'], sole=True))):
                    with patch.object(app.setup, method, return_value=dict(ok=1)) as call:
                        self.assertEqual(post('setup-' + route, **body), (200, dict(ok=1)))
                        call.assert_called_once_with(**body)
            finally:
                server.shutdown()
                thread.join(5)
                app.shutdown()


class Setup(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory())) / 'data-live'
        self.home.mkdir(mode=0o700)
        self.draft, self.live = self.home / 'setup.json', self.home / 'live.json'
        self.app = SimpleNamespace(home=self.home, stop=threading.Event(), halt=threading.Event(),
                                   wiring='missing', plan=None, mutex=threading.RLock(), links=None)
        self.enterContext(patch.object(onboarding.sys, 'platform', 'darwin'))
        self.enterContext(patch.dict(os.environ, ALUO_TUNNEL='0', ALUO_ROOT=str(self.home.parent)))
        self.enterContext(patch.object(outside, 'enabled', return_value=True))
        self.restart = self.enterContext(patch.object(outside, 'call', return_value={}))
        self.o = onboarding.Onboarding(self.app)
        self.pool = self.enterContext(ThreadPoolExecutor(4))
        from pair_transport import use_pairs
        use_pairs(self)
        self.server = self.enterContext(socket.create_server(('127.0.0.1', 0)))
        self.server.settimeout(3)
        port = self.server.getsockname()[1]
        self.assertNotIn(port, fence.HOST_PORTS)
        self.url = f'ws://127.0.0.1:{port}/'

    def serve(self, login=LOGIN, friends=FRIENDS, groups=GROUPS, *, token=TOKEN, http=None, wait=None,
              last='get_group_list'):
        with self.server.accept()[0] as peer, peer.makefile('rb') as stream:
            peer.settimeout(3)
            if http:
                while stream.readline() not in (b'', b'\r\n'):
                    pass
                peer.sendall(f'HTTP/1.1 {http} Error\r\nX-Error: {TOKEN}\r\n\r\n'.encode())
                return
            headers = websocket_upgrade(peer, stream)
            self.assertEqual(headers.get('authorization'), 'Bearer ' + token if token else None)
            for action, value in zip(('get_login_info', 'get_friend_list', 'get_group_list'), (login, friends, groups)):
                request = websocket_read(stream)
                self.assertEqual(request, dict(action=action, params={}, echo=request['echo']))
                if wait is not None:
                    wait.set()
                    self.assertEqual(stream.read(1), b'')
                    return
                if action == 'get_login_info':
                    websocket_send(peer, dict(post_type='message', message_type='group', message='忽略这条',
                                               echo=request['echo'], status='ok', retcode=0, data=dict(user_id=5)))
                packet = dict(status='ok', retcode=0, echo=request['echo'], data=value)
                peer.sendall(frame(json.dumps(packet).encode()))
                if action == last:
                    break
            self.assertEqual(stream.read(1), b'')

    def connect(self, token=TOKEN, **kw):
        peer = self.pool.submit(self.serve, token=token, **kw)
        try:
            return self.o.connect(self.url.replace('127.0.0.1', 'localhost'), token)
        finally:
            peer.result(5)

    def save(self, owner='123450', name='阿青', pronoun='他', groups=None, sole=True):
        return self.o.save(owner, name, pronoun, ['234', '123'] if groups is None else groups, sole)

    def reopen(self):
        self.app.wiring, self.app.plan = liveconfig.load(self.home)
        self.assertEqual(self.app.wiring, 'ready')
        self.o = onboarding.Onboarding(self.app)

    def test_exact_read_only_actions_then_choice_one_equivalence(self):
        self.assertEqual(self.o.state()['step'], 'qq')
        result = self.connect()
        self.assertEqual(result['bot'], dict(name='她', id='99101'))
        self.assertEqual(result['groups'], [dict(id=str(g), name='朋友群', members=23) for g in (123, 234)])
        self.assertEqual([f['name'] for f in result['friends']], ['同名', '同名'])
        self.assertEqual([f['tail'] for f in result['friends']], ['3450', '3450'])
        a, b = (f['id'] for f in result['friends'])
        self.assertNotEqual(a, b)
        self.assertEqual(set(result['friends'][0]), {'id', 'name', 'tail'})
        self.assertTrue(all(len(handle) == 64 for handle in (a, b)))
        self.assertEqual(self.o.state(), dict(step='people', bot=result['bot'], url=self.url,
                                             saved_token=True, error=None))
        self.assertFalse(any(t in str([result, self.o.state()]) for t in (TOKEN, '忽略这条')))
        self.assertEqual(list(self.home.iterdir()), [self.draft])
        self.assertEqual(self.draft.stat().st_mode & 0o777, 0o600)
        self.restart.assert_not_called()
        self.assertEqual(self.save(owner=b), dict(restarting=True))
        self.restart.assert_called_once_with('restart')
        self.assertEqual(json.loads(self.draft.read_text()), {'step':'model'})
        self.reopen()
        plan = self.app.plan
        self.assertEqual(plan['owner'], '223450')
        self.assertEqual(plan['access'], TOKEN)
        self.assertNotEqual(plan['provider']['key'], TOKEN)
        self.assertEqual(controls.load(self.home)['route'], 'subscription')
        self.assertTrue(all(f.stat().st_mode & 0o777 == 0o600 for f in self.home.iterdir()))
        answers = ['99101', '223450', '阿青', '他', '234 朋友群，123 朋友群', self.url, '1', 'y', 'y']
        root = self.home.parent / 'terminal'
        with patch('builtins.input', side_effect=answers), patch.object(setup.getpass, 'getpass', return_value=TOKEN), \
                redirect_stdout(io.StringIO()):
            self.assertTrue(setup.save(root, setup.collect()))
        other = root / 'data-live'
        self.assertEqual(liveconfig.load(other)[0], 'ready')
        for filename in ('live.json', 'controls.json'):
            self.assertEqual(json.loads((other / filename).read_text()), json.loads((self.home / filename).read_text()))
        self.assertEqual((other / 'snowluma.secret').read_bytes(), (self.home / 'snowluma.secret').read_bytes())
        self.assertNotEqual((other / 'model.secret').read_bytes(), (self.home / 'model.secret').read_bytes())
        self.assertEqual(self.o.state()['step'], 'model')
        self.assertNotIn(TOKEN, str(self.o.state()))
        with self.assertRaises(Problem):
            self.o.reset()
        self.o.finish()
        self.assertFalse(self.draft.exists())
        self.assertIsNone(self.o.state())
        with self.assertRaises(Problem):
            self.o.finish()
        self.app.wiring, self.app.plan = liveconfig.load(other)
        self.app.home = other
        self.assertIsNone(onboarding.Onboarding(self.app).state())

    def test_empty_token_manual_owner_and_model_auto_finish(self):
        self.connect(token='')
        self.assertFalse(self.o.state()['saved_token'])
        self.save(owner='56789', name='', pronoun='')
        self.reopen()
        self.assertEqual(self.app.plan['owner'], '56789')
        self.assertFalse((self.home / 'snowluma.secret').exists())
        self.assertNotIn('access', json.loads(self.live.read_text()))
        self.app.links = Mock()
        self.app.links.status.return_value = dict(available=True, selected='blocked', authorized=True)
        self.assertEqual(self.o.state()['step'], 'model')
        self.app.links.status.return_value = dict(available=True, selected='subscription', subscription=True)
        self.assertIsNone(self.o.state())
        self.assertFalse(self.draft.exists())

    def test_denied_port_requests_restart_then_probe_and_reset(self):
        with patch.object(socket, 'create_connection', side_effect=PermissionError(TOKEN)):
            self.assertEqual(self.o.connect(self.url, TOKEN), dict(restarting=True))
            self.o = onboarding.Onboarding(self.app)
            self.assertEqual(self.o.state()['step'], 'people')
            with self.assertRaises(onboarding.SetupError):
                self.o.probe()
        self.restart.assert_called_once_with('restart')
        with redirect_stdout(io.StringIO()) as out:
            self.assertEqual(setup.main(['--check']), 1)
        self.assertEqual(out.getvalue(), 'missing\n')
        self.assertEqual(links.binding_ports(self.home), (self.server.getsockname()[1],))
        peer = self.pool.submit(self.serve)
        old = self.o.probe()['friends'][0]['id']
        peer.result(4)
        self.assertNotEqual(self.connect()['friends'][0]['id'], old)
        with self.assertRaises(Problem):
            self.save(owner=old)
        self.o.reset()
        self.assertFalse(self.draft.exists())
        self.assertEqual(self.o.state()['step'], 'qq')
        with self.assertRaises(Problem):
            self.save()

    def test_handshake_login_and_directory_errors_are_fixed_and_private(self):
        cases = [('unauthorized', dict(http=401)), ('unauthorized', dict(http=403)),
                 ('wrong_type', dict(http=400)), ('not_logged_in', dict(login=dict(user_id=0))),
                 ('invalid_response', dict(login=dict(user_id='bad'))),
                 ('invalid_response', dict(login=dict(user_id=123, nickname=TOKEN))),
                 ('invalid_response', dict(friends={'message':TOKEN})),
                 ('invalid_response', dict(groups=[dict(group_id=3, member_count=True)])),
                 ('invalid_response', dict(friends=[dict(user_id=5, remark=TOKEN)])),
                 ('too_large', dict(friends=[dict(user_id=i+1) for i in range(5001)]))]
        for code, kwargs in cases:
            if 'login' in kwargs:
                kwargs['last'] = 'get_login_info'
            if 'friends' in kwargs:
                kwargs['last'] = 'get_friend_list'
            with self.subTest(code=code), self.assertRaises(onboarding.SetupError) as error:
                self.connect(**kwargs)
            self.assertEqual(error.exception.kind, code)
            self.assertEqual(self.o.state()['error']['code'], code)
            self.assertNotIn(TOKEN, str([self.o.state(), error.exception, error.exception.reason]))
            self.assertFalse(self.live.exists())
        self.restart.assert_not_called()

    def test_unreachable_wrong_kind_and_bad_addresses(self):
        for url in ('ws://localhost:1/api', self.url + 'a/EVENT/', self.url + 'Api'):
            with self.assertRaises(onboarding.SetupError) as err:
                self.o.connect(url, TOKEN)
            self.assertEqual(err.exception.kind, 'wrong_type')
        for url in ('wss://localhost:2/', 'ws://example.invalid:1234/', self.url + '?x', self.url + '../x',
                    self.url + TOKEN, 'ws://127.0.0.1:65536/', 'ws://localhost:0', 'ws://127.0.0.1:18768/'):
            with self.assertRaises(Problem):
                self.o.connect(url, TOKEN)
        self.assertFalse(self.draft.exists())
        with patch.object(socket, 'create_connection', side_effect=ConnectionRefusedError(TOKEN)), \
                self.assertRaises(onboarding.SetupError) as err:
            self.o.connect(self.url, TOKEN)
        self.assertEqual(err.exception.kind, 'unreachable')
        self.assertNotIn(TOKEN, str(err.exception))
        self.restart.assert_not_called()

    def test_timeout_and_shutdown_interrupt_a_quiet_peer(self):
        self.assertEqual(onboarding._TIMEOUT, 8)
        with patch.object(onboarding, '_TIMEOUT', .25):
            start = time.monotonic()
            with self.assertRaises(onboarding.SetupError) as err:
                self.connect(wait=threading.Event())
            self.assertEqual(err.exception.kind, 'timeout')
            self.assertLess(time.monotonic() - start, 1)
        waiting = threading.Event()
        future = self.pool.submit(self.connect, wait=waiting)
        self.assertTrue(waiting.wait(2))
        with self.assertRaises(Problem):
            self.o.reset()
        with self.app.mutex:
            self.app.halt.set()
            with self.assertRaises(Problem):
                future.result(1)
        self.assertIsNone(self.o.state())
        self.restart.assert_not_called()

    def test_invalid_selections_and_short_tokens(self):
        self.connect(token='1')
        for kw in (dict(owner='99101'), dict(owner='no'), dict(sole=False), dict(sole=1),
                   dict(groups=[]), dict(groups=['123']*2), dict(groups=['999']),
                   dict(name='管理员'), dict(pronoun='它')):
            with self.subTest(kw=kw), self.assertRaises(Problem):
                self.save(**kw)
        self.connect(token='a', groups=[dict(group_id=i) for i in range(1, 130)])
        with self.assertRaises(Problem):
            self.save(groups=list(map(str, range(1, 130))))
        self.assertFalse(self.live.exists())
        self.save(groups=list(map(str, range(1, 129))))
        self.reopen()
        self.assertEqual(len(self.app.plan['rooms']), 128)

    def test_sandbox_restarts_with_only_the_draft_port_then_publishes(self):
        if not fence.check():
            self.skipTest('Seatbelt unavailable')
        root = self.home.parent.resolve()
        tmp = root / 'run/tmp'
        tmp.mkdir(parents=True)
        release = Path(__file__).resolve().parents[1]
        script = """
import socket, sys, threading
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
from luo import onboarding, outside
outside.enabled = lambda: True
outside.call = Mock(return_value={})
app = SimpleNamespace(home=Path(sys.argv[1]), wiring='missing', plan=None,
                      stop=threading.Event(), halt=threading.Event(), mutex=threading.RLock())
o = onboarding.Onboarding(app)
if sys.argv[2] == 'connect':
    assert o.connect(sys.argv[3], 'fixture-only-Secret') == dict(restarting=True)
else:
    try:
        socket.create_connection(('127.0.0.1', int(sys.argv[4])), timeout=1)
    except PermissionError:
        pass
    else:
        raise AssertionError('unrelated port permitted')
    data = o.probe()
    assert o.save(data['friends'][0]['id'], '', '', ['123'], True) == dict(restarting=True)
outside.call.assert_called_once_with('restart')
"""
        other = self.enterContext(socket.create_server(('127.0.0.1', 0)))
        for step in ('connect', 'probe'):
            ports = links.binding_ports(self.home)
            self.assertEqual(ports, () if step == 'connect' else (self.server.getsockname()[1],))
            profile = fence.app_profile(root, release, binding=ports)
            if step == 'probe':
                peer = self.pool.submit(self.serve)
            run = subprocess.run([fence.EXEC, '-p', profile, sys.executable, '-B', '-E', '-s', '-S', '-c',
                                  script, self.home, step, self.url, str(other.getsockname()[1])],
                                 env=fence.env(root, tmp), cwd=release, capture_output=True, timeout=12)
            self.assertEqual(run.returncode, 0, run.stderr.decode())
        peer.result(4)
        self.reopen()
        self.assertEqual(self.app.plan['owner'], '123450')
        self.assertEqual(json.loads(self.draft.read_bytes()), {'step':'model'})

    def test_unmanaged_and_other_platforms(self):
        with patch.dict(os.environ, ALUO_TUNNEL='1'), self.assertRaises(Problem):
            self.o.connect(self.url, TOKEN)
        for attr, value, platform in [('native_runtime', object(), 'Windows'), ('edition', ('Docker', []), 'Docker')]:
            with patch.object(self.app, attr, value, create=True):
                self.assertEqual(self.o.state(), dict(step='elsewhere', platform=platform))
                for action in (lambda: self.o.connect(self.url, TOKEN), self.o.probe, self.o.finish, self.o.reset, self.save):
                    with self.assertRaises(Problem):
                        action()
        with patch.object(outside, 'enabled', return_value=False):
            self.assertIsNone(self.o.state())
            with self.assertRaises(Problem):
                self.o.connect(self.url, TOKEN)
        for state in ('disabled', 'ready', 'invalid', 'changed', 'cutover_pending'):
            self.app.wiring = state
            self.assertIsNone(self.o.state())
            with self.assertRaises(Problem):
                self.o.connect(self.url, TOKEN)
        self.assertEqual(list(self.home.iterdir()), [])

    def test_model_available_without_node(self):
        self.connect()
        self.save()
        self.reopen()
        self.app.without_node = True
        self.app.controls = dict(controls.DEFAULTS, route='api')
        with patch.object(controls.api_profiles, 'paid_route', return_value=({'model':'fixture'}, 'fixture')):
            self.assertIsNone(self.o.state())
        self.assertFalse(self.draft.exists())

    def test_replacement_during_probe_discards_the_result(self):
        self.connect()
        original = onboarding._probe
        def changed(app, doc):
            result = original(app, doc)
            replacement = self.home / 'replacement'
            private(replacement, dict(url=self.url, token='new'))
            os.replace(replacement, self.draft)
            return result
        with patch.object(onboarding, '_probe', changed), self.assertRaises(Problem):
            self.connect()
        with self.assertRaises(Problem):
            self.save()
        self.assertFalse(self.live.exists())

    def test_links_permissions_and_stale_draft(self):
        self.connect()
        safe = self.home / 'untouched'
        self.draft.rename(safe)
        original = safe.read_bytes()
        for mode in ('link', 'hardlink', 'permission'):
            if mode == 'link':
                self.draft.symlink_to(safe)
            elif mode == 'hardlink':
                os.link(safe, self.draft)
            else:
                self.draft.write_bytes(original)
                self.draft.chmod(0o644)
            for action in (self.o.probe, self.save, self.o.reset, lambda: self.o.connect(self.url, TOKEN)):
                with self.assertRaises(Problem):
                    action()
            self.assertEqual(self.o.state()['error']['code'], 'draft')
            self.assertEqual(safe.read_bytes(), original)
            self.draft.unlink()
        private(self.draft, dict(url=self.url, token='other'))
        with self.assertRaises(Problem):
            self.save()
        self.assertFalse(self.live.exists())

    def test_existing_binding_and_late_publication_win(self):
        self.connect()
        self.live.write_bytes(b'untouched')
        with self.assertRaises(Problem):
            self.save()
        self.assertEqual(self.live.read_bytes(), b'untouched')
        self.live.unlink()
        link = os.link
        def race(source, dest, **kwargs):
            if dest == self.live:
                self.live.write_bytes(b'won')
            return link(source, dest, **kwargs)
        with patch.object(os, 'link', race), self.assertRaises(Problem):
            self.save()
        self.assertEqual(self.live.read_bytes(), b'won')
        self.assertEqual(set(self.home.iterdir()), {self.draft, self.live})
        self.assertEqual(json.loads(self.draft.read_bytes())['token'], TOKEN)
        self.restart.assert_not_called()

    def test_failed_publication_restores_existing_files_and_route(self):
        private(self.home/'controls.json', dict(controls.DEFAULTS, route='api', casual=False))
        private(self.home/'model.secret', 'old')
        self.connect()
        def snapshot():
            return {p.name:p.read_bytes() for p in self.home.iterdir()}
        original, replace = snapshot(), os.replace
        def fail(source, dest, **kwargs):
            if dest == self.draft:
                raise OSError(TOKEN)
            return replace(source, dest, **kwargs)
        with patch.object(os, 'replace', fail), self.assertRaises(Problem) as err:
            self.save()
        self.assertNotIn(TOKEN, str(err.exception))
        self.assertEqual(snapshot(), original)
        self.restart.assert_not_called()
        self.save()
        self.assertEqual(controls.load(self.home)['route'], 'subscription')
        self.assertFalse(controls.load(self.home)['casual'])

    def test_two_pages_save_once(self):
        self.connect()
        barrier = threading.Barrier(2)
        def save(uid):
            barrier.wait(2)
            try:
                return self.save(owner=uid)
            except Problem:
                return None
        results = list(self.pool.map(save, ('44556', '66778')))
        self.assertCountEqual(results, [None, dict(restarting=True)])
        self.reopen()
        self.assertEqual(self.app.plan['owner'], ('44556', '66778')[results.index(dict(restarting=True))])
        self.restart.assert_called_once_with('restart')

    def test_restart_failure_is_not_a_failed_save(self):
        self.connect()
        self.restart.side_effect = ValueError(TOKEN)
        with self.assertRaises(Problem) as err:
            self.save()
        self.assertIn('已保存', err.exception.reason)
        self.assertNotIn(TOKEN, str(err.exception))
        self.reopen()
        self.assertEqual(self.o.state()['step'], 'model')
