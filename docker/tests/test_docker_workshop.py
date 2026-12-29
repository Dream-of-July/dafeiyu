"""Offline checks for the Docker workshop. No live host services."""
import os
from pathlib import Path
import socket
import subprocess
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from docker import broker, supervisor
from docker.manager import Manager


class Writeback(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.ws, self.box = root / 'ws', root / 'box'
        for folder in self.ws, self.box:
            (folder / 'state').mkdir(parents=True)
            (folder / 'state/data').write_bytes(b'old')
        self.before = broker._snapshot_writable(self.box)

    def test_conflict_edit_delete_and_create(self):
        for action in ('edit', 'delete', 'create'):
            with self.subTest(action):
                candidate = self.box / 'state/data'
                candidate.write_bytes(b'mine')
                if action == 'delete':
                    candidate.unlink()
                (self.ws / 'state/data').write_bytes(b'new')
                (self.box / 'state/extra').write_bytes(b'extra')
                with self.assertRaises(broker.Refused):
                    broker._sync_back(self.box, self.ws, {} if action == 'create' else self.before)
                self.assertEqual((self.ws / 'state/data').read_bytes(), b'new')
                self.assertFalse((self.ws / 'state/extra').exists())

    def test_link_is_not_deletion_or_destination(self):
        candidate = self.box / 'state/data'
        candidate.unlink()
        candidate.symlink_to('../outside')
        with self.assertRaises(broker.Refused):
            broker._sync_back(self.box, self.ws, self.before)
        live = self.ws / 'state/data'
        self.assertEqual(live.read_bytes(), b'old')
        candidate.unlink()
        candidate.write_bytes(b'change')
        for hard in (True, False):
            other = self.ws / 'other'
            live.rename(other)
            if hard:
                live.hardlink_to(other)
            else:
                live.symlink_to(other)
            with self.assertRaises(broker.Refused):
                broker._sync_back(self.box, self.ws, self.before)
            self.assertEqual(other.read_bytes(), b'old')
            live.unlink()
            other.rename(live)

    def test_parent_link_and_traversal(self):
        (self.box / 'state/data').write_bytes(b'change')
        (self.ws / 'state').rename(self.ws / 'other')
        (self.ws / 'state').symlink_to('other')
        with self.assertRaises(broker.Refused):
            broker._sync_back(self.box, self.ws, self.before)
        for name in ('../data', 'state/../data', '/tmp/data', 'published/data', 'state/tmp/a'):
            with self.assertRaises(broker.Refused):
                broker._sync_back(self.box, self.ws, {name: (3, 'digest')})
        self.assertEqual((self.ws / 'other/data').read_bytes(), b'old')


class Update(unittest.TestCase):
    def setUp(self):
        self.m = Manager(Path(self.enterContext(tempfile.TemporaryDirectory())).resolve())
        self.m.HOME.mkdir()
        self.old = '1.0-' + 'a' * 20
        self.new = '1.0-' + 'b' * 20
        self.m.save_stack([self.old])
        self.b = broker.Broker(self.m, self.m.release_path(self.old), workshop=True, self_update=True)
        self.addCleanup(self.b.close)
        self.m.stage = Mock(return_value=(self.new, None))
        self.m.fingerprint = Mock(return_value=self.new)

    def ticket(self):
        entry = tempfile.TemporaryDirectory()
        (Path(entry.name) / 'files').mkdir()
        self.b.release.mkdir(parents=True, exist_ok=True)
        entry.release = self.b.release
        entry.fingerprint = self.new
        self.b.tickets['x'] = entry

    def test_install_rejects_worker_baseline(self):
        with self.assertRaises(broker.Refused):
            self.b.dispatch(dict(op='install', ticket='x', patch_id='p', require_ready=False), [], lambda: False)

    def test_unknown_qq_never_switches(self):
        for data in (None, {}, {'app': 'ALuo'}, {'app': 'ALuo', 'connected': 0, 'wiring': 'ready'},
                     {'app': 'ALuo', 'starting': True, 'connected': False, 'wiring': 'ready'}):
            self.b.health = lambda: data
            self.ticket()
            with self.assertRaisesRegex(broker.Refused, 'QQ'):
                self.b.dispatch(dict(op='install', ticket='x', patch_id='p'), [], lambda: False)
            self.assertIsNone(self.m.pending())
            self.assertEqual(self.m.current_release(), self.old)

    def test_recheck_immediately_before_switch(self):
        self.ticket()
        self.b.health = lambda: dict(app='ALuo', wiring='ready', connected=True)
        self.b.install('x', 'p', lambda: False)
        self.b.health = lambda: dict(app='ALuo', wiring='ready', connected=False)
        supervisor.before_switch(self.m, self.b, self.old)
        self.assertFalse(self.m.pending()['require_ready'])
        self.b.health = lambda: None
        with patch.object(supervisor, 'log'):
            supervisor.before_switch(self.m, self.b, self.old)
        self.assertIsNone(self.m.pending())
        self.assertEqual(self.m.current_release(), self.old)
        self.assertEqual(self.m.read(self.m.RESULT)['outcome'], 'aborted')

    def test_qq_baseline_and_single_use(self):
        for online in (True, False):
            self.b.health = lambda: dict(app='ALuo', wiring='ready', connected=online)
            self.ticket()
            self.b.dispatch(dict(op='install', ticket='x', patch_id='p'), [], lambda: False)
            self.assertIs(self.m.pending()['require_ready'], online)
            self.m.PENDING.unlink()
            with self.assertRaises(broker.Refused):
                self.b.install('x', 'p', lambda: False)

    def test_snapshot_pinned_and_consumed(self):
        from docker import workshop_run
        import shutil
        release = self.b.release
        release.mkdir(parents=True)
        (release / 'docker').mkdir()
        (release / 'docker/guard.py').write_text('x = 1')
        source = self.m.ROOT / 'run/tmp/candidate'
        shutil.copytree(release, source)
        (source / 'NOTICE.md').write_text('tested')
        self.m.fingerprint = lambda path: (path / 'NOTICE.md').read_text()
        self.enterContext(patch.object(workshop_run, 'temporary', lambda: tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(broker, 'run_tests', return_value=(True, 1, 0, 'ok')))
        self.b.health = lambda: dict(app='ALuo', connected=False, wiring='ready')
        for action in ('changed', 'stale', 'valid'):
            token = self.b.test(str(source), lambda: False)['ticket']
            entry = self.b.tickets[token]
            if action == 'changed':
                (Path(entry.name) / 'files/NOTICE.md').write_text('untested')
            if action == 'stale':
                self.m.save_stack([self.new])
            if action == 'valid':
                (source / 'NOTICE.md').write_text('different')
                self.m.stage.side_effect = lambda folder: ((folder / 'NOTICE.md').read_text(), None)
                result = self.b.install(token, 'p', lambda: False)
                self.assertEqual(result['release'], 'tested')
            else:
                with self.assertRaises(broker.Refused):
                    self.b.install(token, 'p', lambda: False)
                self.m.stage.assert_not_called()
            self.assertNotIn(token, self.b.tickets)
            self.m.save_stack([self.old])

    def test_no_install_only_changes_or_extra_files(self):
        self.b.release.mkdir(parents=True)
        for name in ('mac/manager.py', 'docker/worker.py', 'platforms/linux.py',
                     'windows/worker.py', 'luo/tool_runtime.py', 'luo/_sdk_local.json',
                     'Install.command', 'luo/extra.secret'):
            source = self.m.ROOT / 'run/tmp' / name.replace('/', '-')
            dest = source / name
            dest.parent.mkdir(parents=True)
            dest.write_text('changed')
            with self.subTest(name=name), self.assertRaises(broker.Refused):
                self.b.test(str(source), lambda: False)
        self.assertFalse(self.b.tickets)

    def test_clean_python_and_node_discovery(self):
        from docker import workshop_run
        snapshot, work = self.m.ROOT / 'snapshot', self.m.ROOT / 'work'
        (snapshot / 'tests').mkdir(parents=True)
        work.mkdir()
        python = ['test_local_connection.py', 'test_selfupdate.py', 'test_workshop.py', 'test_future.py']
        javascript = ['test_a.mjs', 'test_b.mjs']
        for name in [*python, *javascript, *broker.TEST_EXCLUSIONS]:
            (snapshot / 'tests' / name).touch()
        seen = []
        barrier = threading.Barrier(3, timeout=5)

        def run(command, tree, env, deadline, cancelled, uid):
            self.assertFalse((tree / 'taint').exists())
            self.assertFalse(list(Path(env['HOME']).iterdir()))
            self.assertNotEqual(tree, snapshot)
            (tree / 'taint').touch()
            seen.append((command, tree, uid))
            barrier.wait()
            return 0, 'Ran 1 test in 1s'

        with patch.object(workshop_run, 'members', return_value=[]), \
                patch.object(broker, '_drain_stream', side_effect=run), \
                patch.object(broker.shutil, 'which', return_value='/usr/bin/node'):
            self.assertEqual(broker.run_tests(snapshot, work)[:3], (True, 6, 0))
        self.assertCountEqual([cmd[-5:] for cmd, _, _ in seen if cmd[-1].endswith('.py')],
                              [['discover', '-s', 'tests', '-p', name] for name in python])
        self.assertCountEqual([cmd[-1] for cmd, _, _ in seen if cmd[-1].endswith('.mjs')],
                              ['tests/' + name for name in javascript])
        self.assertEqual(len({tree for _, tree, _ in seen}), 6)
        self.assertEqual(len({uid for _, _, uid in seen}), 6)
        self.assertFalse(list(work.iterdir()))

    def test_new_test_modules_are_absent_from_baseline_group(self):
        from docker import workshop_run
        release, snapshot, work = (self.m.ROOT / n for n in ('baseline', 'candidate', 'trial'))
        for root in (release, snapshot):
            (root / 'tests').mkdir(parents=True)
            (root / 'tests/test_existing.py').write_text('original')
        (snapshot / 'tests/test_added.py').write_text('added')
        work.mkdir()
        def run(command, tree, env, deadline, cancelled, uid):
            if command[-1] == 'test_existing.py':
                self.assertFalse((tree / 'tests/test_added.py').exists())
                self.assertEqual((tree / 'tests/test_existing.py').read_text(), 'original')
                return 1, 'Ran 1 test in 1s\nFAILED (failures=1)'
            self.assertTrue((tree / 'tests/test_added.py').is_file())
            return 0, 'Ran 2 tests in 1s'
        with patch.object(workshop_run, 'members', return_value=[]), \
                patch.object(broker, '_drain_stream', side_effect=run):
            result = broker.run_tests(snapshot, work, baseline=release)
        self.assertEqual(result[:3], (False, 2, 1), result)

    def test_exclusions_are_exact_and_current(self):
        root = Path(__file__).resolve().parents[2]
        files = {p.name for p in (root / 'tests').iterdir()
                 if p.is_file() and p.name.startswith('test_') and p.suffix in ('.py', '.mjs')}
        self.assertLessEqual(set(broker.TEST_EXCLUSIONS), files)
        for reason in broker.TEST_EXCLUSIONS.values():
            self.assertRegex(reason, 'macOS|本机 TCP')
        self.assertCountEqual(broker.test_groups(root), files - broker.TEST_EXCLUSIONS.keys())

    def test_timeout_names_the_group_and_never_passes(self):
        from docker import workshop_run
        root = self.m.ROOT
        (root / 'tests').mkdir()
        (root / 'tests/test_stuck.py').touch()
        with tempfile.TemporaryDirectory() as work, patch.object(workshop_run, 'members', return_value=[]), \
                patch.object(broker, '_drain_stream', side_effect=subprocess.TimeoutExpired('python', 90)):
            ok, good, bad, output = broker.run_tests(root, Path(work))
        self.assertEqual((ok, good, bad), (False, 0, 1))
        self.assertIn('test_stuck.py', output)
        self.assertIn('超时', output)

    def test_nested_runner_failure_is_counted_once(self):
        from docker import workshop_run
        root = self.m.ROOT
        (root / 'tests').mkdir()
        (root / 'tests/test_nested.py').touch()
        text = 'Ran 3 tests in 0s\nFAILED (failures=2)\nRan 4 tests in 1s\nFAILED (errors=1)'
        with tempfile.TemporaryDirectory() as work, patch.object(workshop_run, 'members', return_value=[]), \
                patch.object(broker, '_drain_stream', return_value=(1, text)):
            result = broker.run_tests(root, Path(work))
        self.assertEqual(result[:3], (False, 3, 1))
        self.assertIn('test_nested.py', result[3])

    def test_start_failure_or_repeated_crash_restores_old(self):
        for reason in ('启动失败', '观察期退出', '观察期退出'):
            trial = dict(from_release=self.old, to_release=self.new, patch_id='p')
            self.m.write(self.m.PENDING, trial)
            self.m.restack(self.new)
            supervisor.rollback_trial(self.m, trial, reason)
            self.assertEqual(self.m.current_release(), self.old)
            self.assertIsNone(self.m.pending())
            self.assertEqual(self.m.read(self.m.RESULT)['outcome'], 'rolled_back')

    def test_watch_start_health_timeout_crash_and_qq(self):
        offline = dict(app='ALuo', wiring='ready', connected=False)
        for data, needed, exit_code, expected in (
                (None, False, None, 'health'), (dict(starting=True), False, None, '启动'),
                (offline, True, None, 'QQ'), (offline, False, 2, '退出'),
                (offline, False, None, 'kept'), (dict(offline, connected=True), True, None, 'kept')):
            with self.subTest(data=data, needed=needed, exit=exit_code), \
                    patch.object(supervisor, 'STOP') as stop, patch.object(supervisor, 'RESTART') as restart, \
                    patch.object(supervisor, 'probe_internal', return_value=data), \
                    patch.object(supervisor.time, 'monotonic', side_effect=range(100)), \
                    patch.object(supervisor, 'log'):
                proc, manager = Mock(), Mock()
                proc.poll.return_value = exit_code
                manager.complaint.return_value = ''
                stop.is_set.return_value = False
                restart.is_set.side_effect = lambda: manager.settle.called
                trial = dict(require_ready=needed, ready_seconds=3, health_seconds=2, probation_seconds=5)
                why, reason = supervisor.watch(proc, 1, 'secret', manager, trial, Mock())
                if expected == 'kept':
                    self.assertEqual(why, 'restart')
                    self.assertEqual(manager.settle.call_args.args[1], 'kept')
                else:
                    self.assertEqual(why, 'failed')
                    self.assertIn(expected, reason)


class Network(unittest.TestCase):
    def test_ports_private_metadata_ipv6_dns_smuggling(self):
        from docker import workshop_net as net
        with patch.object(socket, 'getaddrinfo') as lookup:
            for host in ('127.0.0.1', '0.0.0.0', '172.17.0.2', '10.0.0.2', '192.168.1.1',
                         '169.254.169.254', '100.100.100.200', '168.63.129.16', '224.0.0.1',
                         'localhost', 'qq', 'model', 'host.docker.internal', 'gateway.docker.internal',
                         '::1', '::ffff:8.8.8.8', '[2606:4700::1111]', 'fe80::a%eth0',
                         '127.1', '0177.0.0.1', '0x7f000001', '2130706433', 'name.tld.',
                         'example.org\x00.private', 'x@fake.net', 'bad..net', 'x\r\n.net'):
                with self.subTest(host=host), self.assertRaises(PermissionError):
                    net.target(host, 443)
            for port in (53, 3001, 11434, *range(18765, 18771), 8080, -1, 0, '80', True):
                with self.subTest(port=port), self.assertRaises(PermissionError):
                    net.target('example.org', port)
            lookup.assert_not_called()

    def test_all_answers_pinned_rebinding_and_bridge_alias(self):
        from docker import workshop_net as net
        def row(ip):
            return (socket.AF_INET, socket.SOCK_STREAM, 6, '', (ip, 443))
        public, private = row('8.8.8.8'), row('172.17.0.2')
        with patch.object(socket, 'getaddrinfo', side_effect=[[public], [private], [public, private], [public]]) as dns, \
                patch.object(net, 'exclusions', return_value=set()), \
                patch.object(net, 'directly_attached', return_value=False), \
                patch.object(socket, 'socket') as tcp:
            peer = tcp.return_value
            peer.getpeername.return_value = ('8.8.8.8', 443)
            peer.getsockname.return_value = ('172.18.0.3', 44222)
            self.assertIs(net.dial('example.org', 443), peer)
            peer.connect.assert_called_once_with(('8.8.8.8', 443))
            for _ in range(2):
                with self.assertRaises(PermissionError):
                    net.dial('example.org', 443)
            with self.assertRaises(PermissionError):
                net.target('model.example.org', 443, {'8.8.8.8'})
            self.assertEqual(dns.call_count, 4)
            self.assertEqual(dns.call_args.args, ('model.example.org.', 443, socket.AF_INET,
                                                 socket.SOCK_STREAM, socket.IPPROTO_TCP))
            self.assertEqual(tcp.call_count, 1)

    def test_redirect_rechecked_over_relay(self):
        import urllib.request
        from docker import workshop_net as net
        manager, client = socket.socketpair()
        upstream, synthetic = socket.socketpair()
        stop = threading.Event()
        calls = []
        def dial(host, port):
            calls.append((host, port))
            net.target(host, port)
            return upstream
        def reply():
            with synthetic:
                synthetic.settimeout(4)
                synthetic.recv(2048)
                synthetic.sendall(b'HTTP/1.1 302 Found\r\nLocation: http://169.254.169.254/\r\n'
                                  b'Content-Length: 0\r\nConnection: close\r\n\r\n')
        with patch.object(net, 'dial', side_effect=dial), patch.object(socket, 'create_connection'):
            threading.Thread(target=reply, daemon=True).start()
            thread = threading.Thread(target=net.serve, args=(manager, stop), daemon=True)
            thread.start()
            try:
                self.enterContext(net.install(client.detach()))
                opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
                with self.assertRaises(urllib.error.URLError):
                    opener.open('http://8.8.8.8/', timeout=3)
                self.assertEqual(calls, [('8.8.8.8', 80), ('169.254.169.254', 80)])
            finally:
                stop.set()
                thread.join(2)


class Startup(unittest.TestCase):
    def test_no_partial_enablement_or_stale_declarations(self):
        from docker import file_service, workshop_run
        from platforms import capabilities
        from luo import forge
        self.enterContext(patch.object(capabilities, 'DOCKER', capabilities.DOCKER))
        app = SimpleNamespace(edition=('Docker', []))
        for single, kernel, files, verified in ((False, True, True, True), (False, False, True, True),
                                                (False, True, False, True), (True, True, True, True),
                                                (False, True, True, False)):
            service = SimpleNamespace(single_user=single, base=None, m=None)
            with patch.object(workshop_run, 'available', return_value=kernel) as check, \
                    patch.object(file_service, 'available', return_value=files), \
                    patch.object(workshop_run, 'WORKSHOP_VERIFIED', verified), \
                    patch.object(workshop_run, 'SELF_UPDATE_VERIFIED', True):
                supervisor.check_workshop(service)
                self.assertEqual(check.call_count, int(not single))
            capabilities.activate_docker(None, not single, service.files, workshop=service.workshop,
                                         self_update=service.self_update)
            enabled = not single and kernel and files and verified
            profile = capabilities.for_app(app)
            self.assertEqual((profile.workshop, profile.file_read, profile.self_update), (enabled,) * 3)
            self.assertEqual(forge.port(app), '' if enabled else 'Docker')
            self.assertEqual(capabilities.limits(app)[1], [] if enabled else ['工具工坊', '自我更新'])

    def test_workshop_alone_cannot_issue_or_use_tickets(self):
        from docker import file_service, workshop_run
        from platforms import capabilities
        self.enterContext(patch.object(capabilities, 'DOCKER', capabilities.DOCKER))
        service = broker.Broker(Manager(Path('.')), Path('.'))
        self.addCleanup(service.close)
        with patch.object(workshop_run, 'available', return_value=True), \
                patch.object(file_service, 'available', return_value=True), \
                patch.object(workshop_run, 'SELF_UPDATE_VERIFIED', False):
            supervisor.check_workshop(service)
        self.assertTrue(service.workshop and service.files)
        self.assertFalse(service.self_update)
        capabilities.activate_docker(None, True, service.files, workshop=service.workshop,
                                     self_update=service.self_update)
        app = SimpleNamespace(edition=('Docker', ['工具工坊', '自我更新']))
        self.assertEqual(capabilities.limits(app), ('Docker', ['自我更新']))
        for op in ('test', 'install', 'rollback'):
            with self.assertRaisesRegex(broker.Refused, '暂不支持自我更新'):
                service.dispatch(dict(op=op), [], lambda: False)
        self.assertFalse(service.tickets)

    def test_chat_file_recording_and_prompt_follow_gate(self):
        import sys
        from luo import devagent, studio
        from platforms import capabilities
        self.enterContext(patch.object(capabilities, 'DOCKER', capabilities.DOCKER))
        self.enterContext(patch.object(sys, 'platform', 'linux'))
        app = studio.Studio.__new__(studio.Studio)
        app.edition = ('Docker', [])
        app.stop, app.mutex = threading.Event(), threading.Lock()
        app.dev, app.workshop = Mock(), Mock()
        handler = studio.Handler.__new__(studio.Handler)
        handler._upload = Mock(return_value='upload')
        app.dev.chats.page.return_value = 'chat'
        for route in ('ws-chat', 'ws-upload', 'ws-hear'):
            with self.assertRaisesRegex(studio.Problem, 'Docker'):
                app.action(route, {})
        capabilities.activate_docker(None, True, True, workshop=True)
        self.assertEqual(app.action('ws-chat', {}), 'chat')
        self.assertEqual(app.action('ws-upload', {'upload': handler}), 'upload')
        handler._upload.assert_called_once_with(app.dev.chats.uploads)
        with patch.object(studio.hearing, 'picked', return_value=None), self.assertRaises(studio.Problem):
            app.action('ws-hear', {'sound': b'RIFF'})
        with patch.object(studio.hearing, 'picked', return_value='synthetic'), \
                patch.object(studio.hearing, 'transcribe', return_value='hello') as transcribe:
            self.assertEqual(app.action('ws-hear', {'sound': b'RIFF'}), {'text': 'hello'})
            transcribe.assert_called_once_with(app, 'synthetic', b'RIFF', 60, 'wav')
        self.assertIn('TCP 80、443', devagent.system_prompt(5))
        self.assertIn('暂不支持自我更新', devagent.system_prompt(5))
        self.assertNotIn('propose_patch', devagent.system_prompt(5))
        with self.assertRaisesRegex(devagent.DevError, '暂不支持自我更新'):
            devagent.DevAgent._tool_propose_patch(None, None, {})
        with patch.object(sys, 'platform', 'darwin'):
            self.assertNotIn('管理进程代理', devagent.system_prompt(5))

    def test_failed_sweep_quarantines_identity(self):
        from docker import workshop_run
        with patch.object(workshop_run, '_BUSY', set()), patch.object(workshop_run, '_POOL', (20001, 20002)), \
                patch.object(workshop_run, 'members', return_value=[]), \
                patch.object(workshop_run, 'drain', side_effect=[OSError, None]):
            with self.assertRaises(OSError), workshop_run.lease() as first:
                self.assertEqual(first, 20001)
            with workshop_run.lease() as second:
                self.assertEqual(second, 20002)
            self.assertEqual(workshop_run._BUSY, {20001})

    def test_disk_count_and_timeout_fail_closed(self):
        from docker import workshop_run
        with tempfile.TemporaryDirectory() as tmp, patch.object(workshop_run, 'MAX_ENTRIES', 1):
            root = Path(tmp)
            (root / 'one').touch()
            (root / 'two').touch()
            self.assertFalse(workshop_run.disk_ok(root))
            proc = Mock()
            proc.poll.return_value = None
            self.assertEqual(workshop_run.watch(proc, 0, root, 1, lambda: False, 0), (False, False))
