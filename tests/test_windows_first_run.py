"""Exercise the actual broker frames with a synthetic OneBot and a fake DPAPI."""
import json
from pathlib import Path
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from luo import controls, liveconfig, onboarding, studio
from platforms import capabilities, native
from platforms.base import atomic_write
from windows import credentials, first_run, lifecycle
from test_windows_service import channel
from test_local_connection import websocket_read, websocket_send, websocket_upgrade


TOKEN = 'synthetic-onebot-token'


def serve(server):
    with server.accept()[0] as peer, peer.makefile('rb') as stream:
        peer.settimeout(5)
        headers = websocket_upgrade(peer, stream)
        if headers.get('authorization') != 'Bearer ' + TOKEN:
            raise AssertionError('missing OneBot authorization')
        for action, result in [('get_login_info', dict(user_id=99101, nickname='她')),
                               ('get_friend_list', [dict(user_id=123450, nickname='朋友')]),
                               ('get_group_list', [dict(group_id=123, group_name='朋友群')])]:
            message = websocket_read(stream)
            if message['action'] != action:
                raise AssertionError('unexpected OneBot operation')
            websocket_send(peer, dict(status='ok', retcode=0, echo=message['echo'], data=result))


class FirstRun(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.install = lifecycle.Installation(self.root, create=True)
        self.restart = Mock()
        self.manager = first_run.Manager(self.install, self.restart)
        self.enterContext(patch.object(credentials, '_dpapi', lambda data, name, **kw: data[::-1]))
        self.url = 'ws://127.0.0.1:3311/'

    def test_no_arbitrary_peer_no_replay_and_no_existing_config_overwrite(self):
        for address in ['ws://example.com:33/', 'ws://[::1]:33/', self.url+'?bad',
                        'ws://127.0.0.1:8000', 'ws://127.0.0.1:8003', 'ws://127.0.0.1:18766']:
            with self.assertRaises(ValueError):
                self.manager.command('draft', dict(url=address, token='secret'))
        ref = self.manager.command('draft', dict(url=self.url, token='secret'))['reference']
        self.manager.command('read', ref)
        self.assertRaises(ValueError, self.manager.address, '3312')
        self.assertEqual(self.manager.address(ref), ('127.0.0.1', 3311))
        self.assertRaises(ValueError, self.manager.address, ref)
        self.manager.command('read', ref)
        self.install._store(dict(enabled=False))
        self.assertRaises(ValueError, self.manager.address, ref)
        self.assertRaises(ValueError, self.manager.command, 'draft', dict(url=self.url, token=''))
        self.assertEqual(self.install.binding(), dict(enabled=False))

    def test_reset_revokes_the_port_and_failed_bind_leaves_a_retryable_draft(self):
        ref = self.manager.command('draft', dict(url=self.url, token=TOKEN))['reference']
        self.manager.command('read', ref)
        self.manager.command('reset', None)
        self.assertRaises(ValueError, self.manager.address, ref)
        ref = self.manager.command('draft', dict(url=self.url, token=TOKEN))['reference']
        live = dict(enabled=True, send=True, old_sender_stopped=True, owner='101', bot='900', rooms=['123'],
                    url=self.url, access={'file':'snowluma.secret'})
        with patch.object(self.install, '_store', side_effect=OSError(28, 'disk full')):
            self.assertRaises(OSError, self.manager.command, 'bind', dict(reference=ref, live=live))
        self.assertTrue(self.manager.missing())
        self.assertEqual(self.manager.command('read', ref)['url'], self.url)
        self.manager.command('bind', dict(reference=ref, live=live))
        self.assertTrue(self.manager.pending())
        for base in ('http://127.0.0.1:8000/v1', 'https://a.local/v1', 'https://example.com:444/v1'):
            row = dict(id='1'*32, slot='2'*32, format='openai', style='chat', model='demo', base=base, name='demo')
            self.assertRaises(ValueError, self.manager.command, 'stage', dict(row=row, key='synthetic-api'))
        self.assertFalse(self.install.vault().contains('model'))

    def test_web_binding_and_model_confirmation(self):
        import socket
        from pair_transport import use_pairs
        use_pairs(self)
        self.server = self.enterContext(socket.create_server(('127.0.0.1', 0)))
        self.server.settimeout(4)
        self.url = f'ws://127.0.0.1:{self.server.getsockname()[1]}/'
        client, pool = self.enterContext(channel({}, setup=self.manager))
        client.setup = service = first_run.Setup(client)
        self.enterContext(patch.object(native, 'network_broker', lambda: client, create=True))
        self.enterContext(patch.object(capabilities, 'host', capabilities._windows))
        home = self.root / 'data-live'
        home.mkdir(mode=0o700)
        app = SimpleNamespace(home=home, native_runtime=object(), stop=threading.Event(), halt=threading.Event(),
                              wiring='missing', plan=None, mutex=threading.RLock(), links=None)
        app.setup = onboarding.Onboarding(app)
        self.assertEqual(app.setup.state()['step'], 'qq')
        peer = pool.submit(serve, self.server)
        result = app.setup.connect(self.url, TOKEN)
        peer.result(5)
        self.assertNotIn(TOKEN, str([result, app.setup.state()]))
        self.assertRaises(studio.Problem, app.setup.save, '11', '', '', ['123'], False)
        app.setup.save(result['friends'][0]['id'], '', '', ['123'], True)
        self.restart.assert_called_once()
        binding = self.install.binding()
        self.assertEqual((binding['owner'], binding['rooms']), ('123450', ['123']))
        self.assertEqual(self.install.vault().get('qq'), TOKEN)
        atomic_write(native, home / 'live.json', json.dumps(binding).encode())
        app.wiring, app.plan = liveconfig.load(home, secret_reader=lambda fd, key: str(key))
        self.assertEqual(app.setup.state()['step'], 'model')
        app.controls = controls.load(home)
        key = 'sk-' + '0123456789abcdef'
        def send(patch, keys, version):
            return studio.Studio.action(app, 'controls', dict(controls=patch, credentials=keys, version=version))
        old = controls.version(app.controls)
        staged = send(dict(apiModel='gpt-4o'), dict(openai=key), old)
        self.assertRaises(studio.Problem, send, dict(route='api'), {}, old)
        self.assertEqual(self.install.binding(), binding)
        send(dict(route='api'), {}, staged['version'])
        self.assertEqual(self.install.binding()['provider']['model'], 'gpt-4o')
        self.assertEqual(self.install.vault().get('model'), key)
        self.assertEqual(self.restart.call_count, 2)
        for path in self.root.rglob('*'):
            if path.is_file():
                for value in (key, TOKEN):
                    self.assertNotIn(value.encode(), path.read_bytes())
        self.assertRaises(ValueError, self.manager.command, 'apply', service.choice[0]['id'])
        self.assertTrue(app.setup.finish()['finished'])
        self.assertFalse(self.manager.pending())
