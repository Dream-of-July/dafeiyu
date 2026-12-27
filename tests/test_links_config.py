"""No real listeners, containers, SSH, QQ or model connections."""
import ipaddress
import json
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

from luo import emoji_library, liveconfig, macos_link, studio
from mac import fence, links, manager


class LinksConfig(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.home = self.root / 'data-live'
        self.home.mkdir(mode=0o700)
        self.file = self.root / 'links.json'
        self.config = dict(kind='compose-tunnel', repo=str(self.root / 'repo a'),
                           ssh_config=str(self.root / 'ssh.config'), docker_socket=str(self.root / 'docker.sock'),
                           docker=str(self.root / 'docker'))
        for module in (links, macos_link._local):
            self.enterContext(patch.dict(module.ENV))
            for attr in ('BASE', 'LIVE', 'REPO', 'SSH', 'DOCKER', 'NODE'):
                self.enterContext(patch.object(module, attr, getattr(module, attr)))
        for attr in ('NODE', 'LIVE'):
            self.enterContext(patch.object(macos_link, attr, getattr(macos_link, attr)))
        self.enterContext(patch.object(macos_link.outside, 'enabled', return_value=False))

    def write(self, doc):
        self.file.write_text(doc if isinstance(doc, str) else json.dumps(doc))
        self.file.chmod(0o600)

    @unittest.skipUnless(links.NODE and os.name == 'posix', 'requires Node and SIGTERM')
    def test_gateway_finishes_renewal_on_exit(self):
        import subprocess
        fixture = Path(__file__).parent / 'fixtures' / 'renew.mjs'
        for delay in ('idle', '7500'):
            with self.subTest(delay=delay), subprocess.Popen(
                    [links.NODE, fixture, self.home, delay], stdout=subprocess.PIPE, text=True) as child:
                self.assertEqual(child.stdout.readline().strip(), 'idle' if delay == 'idle' else 'accepted')
                started = time.monotonic()
                links.stop(child)
                self.assertEqual(child.returncode, 0)
                if delay == 'idle':
                    self.assertLess(time.monotonic()-started, 2)
                else:
                    saved = json.loads((self.home / 'subscription.json').read_bytes())
                    self.assertEqual(saved['refresh_token'], 'fixture-2')

    def test_supervisor_allows_gateway_renewal(self):
        self.assertGreater(manager.END_GRACE, 31)
        self.assertGreater(manager.STOP_GRACE, manager.END_GRACE)

    def test_absent_is_direct_only(self):
        links.configure(self.root)
        self.assertIsNone(links.REPO)
        self.assertNotIn('DOCKER_HOST', links.ENV)
        with patch.object(links, 'docker') as docker, patch.object(links, 'launch') as launch, \
                patch.object(links, 'stale_tunnel') as stale, patch.object(links, 'stale_gateway'):
            links.check_cutover()
            self.assertIsNone(links.tunnel())
            links.reap_leftovers()
            docker.assert_not_called()
            launch.assert_not_called()
            stale.assert_not_called()
        with patch.object(macos_link._local, 'find_node', return_value=None), \
                patch.object(macos_link._local, 'check_cutover') as guard, \
                patch.object(macos_link._local, 'tunnel') as tunnel:
            for session in ({'base': 'http://127.0.0.1:11434/v1'}, {'lane': 'terra'}, {'lane': 'claude'}):
                self.assertIsNone(macos_link.for_binding(self.home, session))
            line = macos_link.for_binding(self.home, dict(base='http://127.0.0.1:18766/v1'))
            line.ensure(True)
            self.assertTrue(line.handover_valid())
            self.assertFalse(line.status()['available'])
            self.assertIn('Node.js', line.status()['message'])
            guard.assert_not_called()
            tunnel.assert_not_called()

    def test_malformed_never_means_direct(self):
        for doc in ('{', '[]', '{}', '{"kind":"bad","kind":"compose-tunnel"}',
                    dict(self.config, extra=True), dict(self.config, kind='other'),
                    dict(self.config, node=None), dict(self.config, repo='relative'),
                    dict(self.config, docker='/bad\npath'), dict(self.config, ssh_config='/../file'),
                    {k:v for k,v in self.config.items() if k != 'docker_socket'}):
            self.write(doc)
            with self.assertRaisesRegex(ValueError, 'links.json'):
                links.configure(self.root)
            with self.assertRaisesRegex(ValueError, 'links.json'):
                macos_link.for_binding(self.home, {})
        self.write(self.config)
        with patch.object(links.os, 'getuid', return_value=os.getuid()+1):
            with self.assertRaises(ValueError):
                links.load(self.root)
        self.file.chmod(0o644)
        with self.assertRaises(ValueError):
            links.load(self.root)
        self.file.chmod(0o600)
        other = self.root / 'other'
        os.link(self.file, other)
        with self.assertRaises(ValueError):
            links.load(self.root)
        self.file.unlink()
        self.file.symlink_to(other)
        with self.assertRaises(ValueError):
            links.load(self.root)
        other.unlink()
        with self.assertRaises(ValueError):
            links.load(self.root)

    def test_compose_handover_and_command(self):
        self.write(self.config)
        links.configure(self.root)
        repo = Path(self.config['repo'])
        self.assertEqual(links.ENV['DOCKER_HOST'], 'unix://' + self.config['docker_socket'])
        runtime = repo / 'runtime'
        runtime.mkdir(parents=True)
        (runtime / 'supervisor.owner-stop').touch(mode=0)  # looked at, never opened
        labels = {'com.docker.compose.project.working_dir': str(repo), 'com.docker.compose.service': 'core'}
        inspect = ' '.join(json.dumps(x) for x in ('exited', labels, {}, 'no')).encode()
        with patch.object(links, '_query', side_effect=[b'a'*64, inspect]) as query:
            links.check_cutover()
            listing, detail = (call.args[0] for call in query.call_args_list)
            self.assertEqual(listing, [
                self.config['docker'], 'ps', '--all', '--quiet', '--no-trunc',
                '--filter', 'label=com.docker.compose.service=core',
                '--filter', f'label=com.docker.compose.project.working_dir={repo}'])
            self.assertEqual((detail[0], detail[-1]), (self.config['docker'], 'a'*64))
        with patch.object(links, '_query', side_effect=[b'a'*64 + b'\n' + b'b'*64, inspect]), self.assertRaises(RuntimeError):
            links.check_cutover()  # a second one left by "compose run"
        with patch.object(links, '_query', return_value=b''):
            links.check_cutover()  # A removed sender has stopped,
            with self.assertRaises(RuntimeError):
                links.tunnel()  # but QQ itself must be there,
        with patch.object(links, '_query', side_effect=OSError), self.assertRaises(OSError):
            links.check_cutover()  # and Docker must have answered.
        for state, restart in (('running', 'no'), ('exited', 'always')):
            other = ' '.join(json.dumps(x) for x in (state, labels, {}, restart)).encode()
            with patch.object(links, '_query', side_effect=[b'a'*64, other]), self.assertRaises(RuntimeError):
                links.check_cutover()
        address = ipaddress.IPv4Address('172.18.0.2')
        args = links.tunnel_args(address)
        self.assertEqual(args[2], self.config['ssh_config'])
        self.assertTrue(links.matches_tunnel(' '.join(args)))
        with patch.object(links, 'docker', return_value=('running', {'a':{'IPAddress':str(address)}}, '')), \
                patch.object(links, 'launch') as launch:
            links.tunnel()
            launch.assert_called_once_with(args, 18767, cancelled=None)
        (runtime / 'supervisor.owner-stop').unlink()
        with self.assertRaises(RuntimeError):
            links.check_cutover()

    def test_supervisor_separates_tunnel_from_model(self):
        with patch.object(macos_link.outside, 'enabled', return_value=True), \
                patch.dict(os.environ, ALUO_NODE='', ALUO_TUNNEL='1'), \
                patch.object(macos_link.outside, 'call', return_value={'valid': True}) as call, \
                patch.object(macos_link._local, 'load') as read, patch.object(macos_link, 'gateway') as gateway:
            line = macos_link.for_binding(self.home, dict(base='http://127.0.0.1:11434/v1'))
            line.ensure(True)
            call.assert_called_once_with('qq', action='ensure')
            self.assertTrue(line.handover_valid())
            line.close()
            gateway.assert_not_called()
            read.assert_not_called()

    def test_tunnel_is_renewed_only_when_it_can_come_back(self):
        with patch.object(macos_link.outside, 'enabled', return_value=True), \
                patch.object(macos_link.outside, 'call', side_effect=OSError) as call, \
                patch.object(macos_link, 'NODE', '/usr/bin/true'), \
                patch.object(macos_link, 'gateway', side_effect=RuntimeError) as gateway:
            line = macos_link.Links('fixture', compose=True)
            self.assertTrue(line.down())
            self.assertRaises(RuntimeError, line.renew)
            call.assert_not_called()                        # the tunnel in place was left alone
            gateway.side_effect, gateway.return_value.poll.return_value = None, None
            with patch.object(line, 'status', return_value=dict(available=True)):
                self.assertRaises(OSError, line.ensure, True)
                self.assertRaises(OSError, line.renew)
                self.assertFalse(line.cleared or line.down())
                call.side_effect, call.return_value = None, {'valid': True}
                call.reset_mock()
                line.renew()
            self.assertEqual([c.kwargs['action'] for c in call.call_args_list], ['close', 'ensure'])
            self.assertTrue(line.cleared)
            gateway.return_value.poll.return_value = 1
            self.assertTrue(line.down())
        self.assertFalse(macos_link.Links(None, compose=True).down())

    def test_only_a_lost_connection_rebuilds_the_tunnel(self):
        from types import SimpleNamespace as NS
        now, asked = [0], []

        class Halt:
            def wait(self, seconds):
                now[0] += seconds
                # QQ goes away for good after five minutes.
                app.transport.connected = now[0] < 300
                return now[0] > 1500

        app = NS(halt=Halt(), home=None, plan=None, transport=NS(connected=True), links=NS(
            compose=True, ensure=lambda live: None, handover_valid=lambda: True, renew=lambda: asked.append(now[0])))
        with patch.object(studio, 'time', NS(monotonic=lambda: now[0])), \
                patch.object(studio.liveconfig, 'exists_unchanged', return_value=True), \
                patch.object(studio.liveconfig, 'binding', return_value=True):
            studio.Studio._watch(app)
            self.assertTrue(300 < asked[0] <= 368, asked)
            self.assertTrue(300 <= asked[1] - asked[0] <= 308 and 600 <= asked[2] - asked[1] <= 608, asked)
            now[0], app.links.compose = 0, False
            asked.clear()
            studio.Studio._watch(app)
            self.assertEqual(asked, [])

    def test_a_file_that_windows_cannot_open_for_a_moment_does_not_silence_her(self):
        from types import SimpleNamespace as NS
        file = self.home / 'live.json'
        file.write_text('{}')
        file.chmod(0o600)
        with liveconfig._directory(self.home) as (fd, directory):
            plan = dict(_binding=(directory, [('live.json', liveconfig._stamp(fd, 'live.json'))]))
        stat = liveconfig.native.private_stat

        def watch(answers, runtime):
            """Whether she is still listening after these looks at the file, one a second."""
            answers, looks, halted = list(answers), [], []

            def look(*args, **options):
                looks.append(True)
                if (answer := answers.pop(0)) == 'gone':
                    raise FileNotFoundError(2, 'gone')
                if answer:
                    error = PermissionError(13, 'held')
                    error.winerror = answer
                    raise error
                return stat(*args, **options)

            app = NS(halt=NS(wait=lambda seconds: not answers, set=lambda: halted.append(True)), home=self.home, plan=plan,
                     transport=NS(connected=True), links=None, native_runtime=runtime, _bio_wake=NS(set=lambda: None),
                     live=NS(revoke=lambda: None), moderator=NS(revoke=lambda: None), inbox=NS(revoke=lambda: None),
                     _status=lambda *_: None, wiring='ready')
            with patch.object(liveconfig.native, 'private_stat', look):
                studio.Studio._watch(app)
            return not halted, len(looks)

        self.assertEqual(watch([5, 8, 32, 33, 1450, 1455, 0], object()), (True, 7))
        self.assertEqual(watch(['gone', 'gone', 0, 'gone', 'gone', 0], object()), (True, 6))
        self.assertEqual(watch(['gone', 'gone', 'gone', 0], object()), (False, 3))
        self.assertEqual(watch(['gone', 0], None), (False, 1))

    def test_reconnect_button_leaves_a_working_connection_alone(self):
        import threading
        from types import SimpleNamespace as NS
        did = []
        app = NS(stop=threading.Event(), halt=threading.Event(), mutex=threading.RLock(), wiring='ready', native_runtime=None,
                 transport=NS(connected=True), state=lambda room: 'state',
                 links=NS(compose=True, ensure=lambda live: did.append('ensure'), renew=lambda: did.append('renew')))
        for connected, compose in ((True, True), (False, True), (False, False)):
            app.transport.connected, app.links.compose = connected, compose
            self.assertEqual(studio.Studio.action(app, 'reconnect', {}), 'state')
        self.assertEqual(did, ['ensure', 'renew', 'ensure'])

    def test_reconnect_does_not_hold_up_the_other_buttons(self):
        import threading
        from types import SimpleNamespace as NS
        trying, free, order, lock = threading.Event(), threading.Event(), [], threading.RLock()

        def ensure(live):
            trying.set()
            free.wait(5)

        def state(room):
            held = []
            other = threading.Thread(target=lambda: held.append(not lock.acquire(blocking=False)))
            other.start()
            other.join()
            self.assertEqual(held, [True], 'the state is read under the lock')
            return 'state'

        app = NS(stop=threading.Event(), halt=threading.Event(), mutex=lock, wiring='ready', native_runtime=None, transport=NS(connected=True),
                 links=NS(compose=True, ensure=ensure), state=state)
        app.action = lambda route, p: 'paused' if route == 'pause' else studio.Studio.action(app, route, p)
        handler = studio.Handler.__new__(studio.Handler)
        handler.server = NS(studio=app)
        press = lambda route: order.append((route, handler._action(route, {})))
        slow = threading.Thread(target=press, args=('reconnect',), daemon=True)
        slow.start()
        self.assertTrue(trying.wait(5))
        quick = threading.Thread(target=press, args=('pause',), daemon=True)
        quick.start()
        quick.join(2)
        free.set()
        slow.join(5)
        self.assertEqual(order, [('pause', 'paused'), ('reconnect', 'state')])

    def test_only_a_changed_binding_stops_her(self):
        import errno
        import threading
        from types import SimpleNamespace as NS
        config = self.home / 'live.json'
        emoji_library._write(config, b'{}')
        with liveconfig._directory(self.home) as (fd, directory):
            plan = {'_binding': (directory, [('live.json', liveconfig._stamp(fd, 'live.json'))])}
        self.assertIs(liveconfig.binding(self.home, plan), True)

        def watch(turns):
            halt, left = threading.Event(), [turns]

            def wait(seconds):
                left[0] -= 1
                return halt.is_set() or left[0] < 0
            app = NS(home=self.home, plan=plan, links=None, live=NS(revoke=lambda: None), wiring='ready',
                     _bio_wake=threading.Event(), halt=NS(wait=wait, set=halt.set))
            studio.Studio._watch(app)
            return halt.is_set(), app.wiring

        for code in (errno.EMFILE, errno.ENFILE, errno.EIO):
            with patch.object(liveconfig.native, 'directory', side_effect=OSError(code, 'fixture')):
                self.assertIsNone(liveconfig.binding(self.home, plan))
                self.assertFalse(liveconfig.exists_unchanged(self.home, plan), 'nothing is sent meanwhile')
                self.assertEqual(watch(3), (False, 'ready'))
        self.assertEqual(watch(3), (False, 'ready'))
        config.unlink()
        self.assertIs(liveconfig.binding(self.home, plan), False)
        self.assertEqual(watch(3), (True, 'changed'))

    def test_qq_waits_until_the_old_sender_was_seen_stopped(self):
        from types import SimpleNamespace as NS
        from unittest.mock import Mock
        halt, transport = Mock(), Mock()
        app = NS(halt=halt, transport=transport, _status=Mock(), links=NS(compose=True, cleared=False))
        halt.wait.side_effect = [False, True]
        studio.Studio._listen(app)
        transport.run.assert_not_called()
        halt.wait.side_effect = lambda seconds: setattr(app.links, 'cleared', True)
        studio.Studio._listen(app)
        transport.run.assert_called_once()
        app.links = None
        studio.Studio._listen(app)
        self.assertEqual(transport.run.call_count, 2)

    def test_node_order_and_narrow_sandbox(self):
        with patch.object(links.shutil, 'which', side_effect=[None, None, None, '/path/node']) as which:
            self.assertEqual(links.find_node(), '/path/node')
            self.assertEqual([c.kwargs['path'] for c in which.call_args_list],
                             ['/opt/homebrew/bin','/usr/local/bin','/usr/bin',os.environ['PATH']])
        if studio.fenced():
            self.skipTest('the fence answers that no new program may be started')
        node = self.root / 'custom node'
        node.touch(mode=0o700)
        self.write(dict(self.config, node=str(node)))
        links.configure(self.root)
        self.assertEqual(links.NODE, str(node))
        profile = fence.app_profile(self.root, self.home, node=links.NODE)
        self.assertIn(f'(literal "{node}")', profile)
        self.assertNotIn(f'(subpath "{self.root}")', profile)
        self.assertNotIn('docker.sock', profile)
        self.assertNotIn('links.json', profile)
        node.unlink()
        links.configure(self.root)
        self.assertIsNone(links.NODE)

    def test_private_loopback_ports_only(self):
        doc = dict(enabled=True, send=True, old_sender_stopped=True, bot='98', owner='76',
                   rooms=['12'], url='ws://127.0.0.1:3001/', provider=dict(lane='local', model='mock',
                   base='http://127.0.0.1:11434/v1', consent=True))
        path = self.home / 'live.json'
        path.write_text(json.dumps(doc))
        path.chmod(0o600)
        ports = links.binding_ports(self.home)
        self.assertEqual(ports, (3001, 11434))
        profile = fence.app_profile(self.root, self.home, binding=ports)
        for port in ports:
            self.assertIn(f'(remote tcp "localhost:{port}")', profile)
            self.assertNotIn(f'(remote tcp "*:{port}")', profile)
            self.assertNotIn(f'localhost:{port}', fence.tool_profile(self.home))
        for value in ('ws://example.invalid:3001/', 'ws://0.0.0.0:3001/', 'ws://127.0.0.1:3001/?x=x'):
            path.write_text(json.dumps(dict(doc, url=value)))
            self.assertEqual(liveconfig.load(self.home), ('invalid', None))
            self.assertEqual(links.binding_ports(self.home), ())

    def test_installer_refuses_bad_links_before_launch(self):
        from types import SimpleNamespace
        self.write('{}')
        with patch.object(manager, 'ROOT', self.root), patch.object(manager, 'start') as start:
            with self.assertRaisesRegex(manager.Failure, 'links.json'):
                manager.run(SimpleNamespace(action='open'))
            start.assert_not_called()

    def test_missing_node_keeps_paid_routes_and_does_not_spend_on_subscription_only(self):
        import secrets
        import sqlite3
        import threading
        from types import SimpleNamespace as NS
        from luo import controls, model, studio

        meter = sqlite3.connect(':memory:')
        self.addCleanup(meter.close)
        meter.execute('CREATE TABLE ops(ts,lane,task,outcome,prompt,completion,charged)')
        app = NS(home=self.home, controls=dict(controls.DEFAULTS), without_node=True, meter=meter,
                 meter_gate=threading.Lock(), stop=threading.Event(), halt=threading.Event(),
                 settings=dict(studio.DEFAULTS), session=dict(lane='local', model=controls.BASE,
                    base='http://127.0.0.1:18766/v1', key=secrets.token_urlsafe()))
        pool = studio.Pool(app)
        chat = dict(choices=[dict(finish_reason='stop', message=dict(content='{}'))])
        messages = dict(type='message', role='assistant', stop_reason='end_turn', content=[dict(type='text', text='{}')])
        responses = dict(status='completed', output_text='{}')
        with patch.object(model, '_post') as post, patch.object(controls, '_credential', return_value=secrets.token_urlsafe()):
            app.controls['route'] = 'subscription'
            calls = pool.usage(time.time())['calls']
            with self.assertRaisesRegex(model.ModelError, 'not_configured'):
                pool.generate('s', {}, [], 1)
            post.assert_not_called()
            self.assertEqual(pool.usage(time.time())['calls'], calls)
            app.controls['route'] = 'api'
            for provider, style, response, suffix in (
                    ('openai','chat',chat,'chat/completions'), ('openai','responses',responses,'responses'),
                    ('anthropic','chat',messages,'messages')):
                app.controls.update(apiProvider=provider, apiStyle=style)
                post.return_value = response
                self.assertEqual(pool.generate('s', {}, [], 1), {})
                endpoint, key, *_ = post.call_args.args
                self.assertEqual(endpoint[1], 'api.' + provider + '.com')
                self.assertEqual(endpoint[-1], '/v1/' + suffix)
                self.assertTrue(key != app.session['key'])
            row = dict(id='a'*32, format='openai', style='chat', name='local', slot='b'*32,
                       base='http://127.0.0.1:11434/v1', model='fixture')
            app.controls.update(apiProfile=row['id'], apiProfiles=[row])
            post.return_value = chat
            with patch.object(controls.api_profiles, 'profile_key', return_value=secrets.token_urlsafe()):
                self.assertEqual(pool.generate('s', {}, [], 1), {})
                self.assertEqual(post.call_args.args[0], ('http', '127.0.0.1', 11434, '/v1/chat/completions'))
                self.assertEqual(model.complete(pool.client,'s','text')[0], '{}')
            with patch.object(controls.api_profiles, 'profile_key', return_value=''):
                with self.assertRaisesRegex(model.ModelError, 'not_configured'):
                    pool.generate('s', {}, [], 1)

    def test_paid_reply_requires_complete_assistant_text(self):
        from luo import api_profiles, model
        for fields in (dict(role='tool'), dict(tool_calls=[{}]), dict(refusal='refused')):
            with self.assertRaises(model.ModelError):
                api_profiles._paid_reply(dict(choices=[dict(finish_reason='stop',
                    message=dict(content='{}', **fields))]), 'chat')
        with self.assertRaises(model.ModelError):
            api_profiles._paid_reply(dict(choices=[dict(finish_reason='length', message=dict(content='{}'))]), 'chat')
        with self.assertRaises(model.ModelError):
            api_profiles._paid_reply(dict(status='completed', output_text='{}', output=[
                dict(type='message', content=[dict(type='refusal')])]), 'responses')

    def test_without_node_profile_probe_and_catalog_recheck_the_saved_slot(self):
        import hashlib
        import secrets
        from luo import api_profiles, controls, model
        row = dict(id='a'*32, format='openai', style='chat', name='local', slot='b'*32,
                   base='http://127.0.0.1:11434/v1', model='fixture')
        receipt = hashlib.sha256(row['slot'].encode()).hexdigest()[:24]
        key = secrets.token_hex()
        with patch.object(controls, 'load', return_value=dict(apiProfiles=[row])), \
                patch.object(api_profiles, 'profile_key', return_value=key), \
                patch.dict(api_profiles._last_test, clear=True), patch.object(model, '_post') as post:
            with self.assertRaises(api_profiles.Error):
                api_profiles.profile_models(self.home, row['id'], 'c'*24)
            post.assert_not_called()
            post.return_value = {'data':[{'id':'fixture'}, {'id':key}]}
            result = api_profiles.profile_models(self.home, row['id'], receipt)
            self.assertTrue(result == {'models':['fixture']})
            self.assertTrue(post.call_args.kwargs['catalog'])
            post.return_value = dict(choices=[dict(finish_reason='stop', message=dict(content='pong'))])
            result = api_profiles.run_test(None, row['id'], receipt, direct_home=self.home)
            self.assertTrue(result['ok'] and key not in str(result))
            self.assertEqual(post.call_args.args[0][-1], '/v1/chat/completions')
            self.assertEqual(json.loads(post.call_args.args[2])['max_tokens'], 16)

    def test_profile_dns_is_checked_before_connection(self):
        import socket
        from urllib.parse import urlsplit
        from luo import api_profiles
        conn = api_profiles._profile_connection(urlsplit('https://example.invalid/v1'), 5)
        with patch.object(socket, 'getaddrinfo', return_value=[(2,1,6,'',('127.0.0.1',443))]), \
                patch.object(socket, 'create_connection') as connect:
            with self.assertRaises(OSError):
                conn.connect()
            connect.assert_not_called()
