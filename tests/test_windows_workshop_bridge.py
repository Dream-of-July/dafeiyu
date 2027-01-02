import socket
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from platforms import capabilities, native
from windows import workshop, workshop_job


class Bridge(unittest.TestCase):
    def test_proof_gates_workshop_independently(self):
        with patch.object(workshop_job, 'probe', side_effect=[None, PermissionError()]):
            self.assertTrue(workshop_job.available(workshop_job.startup_checks('release')))
            self.assertFalse(workshop_job.available(workshop_job.startup_checks('release')))
        broker = SimpleNamespace(workshop_channel=lambda: None)
        app = SimpleNamespace(native_runtime=object(), phones=None)
        with patch.object(native, 'network_broker', create=True, return_value=broker):
            profile = capabilities.for_app(app)
            self.assertTrue(profile.workshop and profile.file_read)
            self.assertFalse(profile.self_update)
            self.assertNotIn('工具工坊', capabilities.limits(app)[1])
            self.assertIn('自我更新', capabilities.limits(app)[1])

    def test_nested_and_conflict_before_first_write(self):
        base = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        home, box = base/'workshop', base/'box'
        box.mkdir()
        (home/'state/sub').mkdir(parents=True)
        (home/'state/sub/z').write_bytes(b'old')
        (home/'state/remove').write_bytes(b'old')
        before = workshop.stage(home, box)
        (box/'state/sub/z').write_bytes(b'new')
        (box/'state/remove').unlink()
        (box/'notes/new').mkdir()
        (box/'notes/new/a').write_bytes(b'a')
        (home/'state/sub/z').write_bytes(b'conflict')
        self.assertRaises(FileExistsError, workshop.sync_back, box, home, before)
        self.assertFalse((home/'notes').exists())
        self.assertTrue((home/'state/remove').exists())
        (home/'state/sub/z').write_bytes(b'old')
        workshop.sync_back(box, home, before)
        self.assertEqual((home/'notes/new/a').read_bytes(), b'a')
        self.assertEqual((home/'state/sub/z').read_bytes(), b'new')
        self.assertFalse((home/'state/remove').exists())

    def test_oversized_changed_output_fails_before_copying(self):
        base = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        home, box = base/'workshop', base/'box'
        box.mkdir()
        (home/'state').mkdir(parents=True)
        (home/'state/big').write_bytes(b'existing large file')
        (home/'state/small').write_bytes(b'old')
        with patch.object(workshop, '_SYNC_FILE', 8):
            before = workshop.stage(home, box)
            (box/'state/small').write_bytes(b'new')
            workshop.sync_back(box, home, before)
            self.assertEqual((home/'state/small').read_bytes(), b'new')
            for name in ('big', 'created', 'small'):
                before = {**before, ('state', 'small'): workshop._stamp(b'new')}
                output = box/'state'/name
                old = output.read_bytes() if output.exists() else None
                output.write_bytes(b'oversized update')
                unrelated = box/'state/another'
                unrelated.write_bytes(b'new')
                with self.subTest(name=name), self.assertRaises(ValueError):
                    workshop.sync_back(box, home, before)
                self.assertEqual((home/'state/small').read_bytes(), b'new')
                self.assertEqual((home/'state/big').read_bytes(), b'existing large file')
                self.assertFalse((home/'state/created').exists())
                self.assertFalse((home/'state/another').exists())
                unrelated.unlink()
                if old is None:
                    output.unlink()
                else:
                    output.write_bytes(old)

    def test_pinned_dial(self):
        proxy = workshop.Proxy(None, {'qq': ('127.0.0.1', 3001), 'model': ('9.9.9.9', 443)})
        rows = [(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, '', ('8.8.8.8', 443))]
        with patch.object(workshop, '_local_networks', return_value=['11.22.33.0/24']), \
                patch.object(socket, 'getaddrinfo', return_value=rows) as dns:
            self.assertEqual(proxy.target('different.example.com', 443), ('8.8.8.8', 443))
            dns.assert_called_once()
            for address in [('9.9.9.9', 443), ('11.22.33.44', 80), ('10.0.0.1', 80),
                            ('169.254.169.254', 80), ('8.8.8.8', 8000), ('::1', 443)]:
                self.assertRaises(PermissionError, proxy.target, *address)


class ManagerIsolation(unittest.TestCase):
    def setUp(self):
        import json
        from windows import lifecycle, patches
        from test_windows_service import bundle
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.app = lifecycle.Installation(self.folder/'app', create=True)
        self.enterContext(patch.object(self.app, '_shortcuts'))
        self.enterContext(patch.object(self.app, '_trial'))
        self.enterContext(patch.object(patches, 'run_suite', return_value=3))
        self.app.updates = SimpleNamespace(baseline=lambda: True, rollback=lambda version: None)
        self.app.install(*bundle(self.folder, '1.0.0'))
        self.assertFalse((self.app.root/'official.json').exists())
        self.install('1.1.0')
        self.official = self.app._state()['active']
        self.app.confirmed.write_bytes(self.official['manifest'].encode())
        self.home = self.app.root/'data-live'
        self.files = {'luo/qq_policy.py': 'raise AssertionError()', 'web/index.html': 'changed'}
        self.digest = patches.digest(self.files)
        proposal = self.home/'dev/patches/p1'
        for name, text in self.files.items():
            dest = proposal/'files'/name
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(text)
        (proposal/'meta.json').write_text(json.dumps(dict(id='p1', files=[dict(path=n) for n in self.files])))
        self.service = patches.Manager(self.app, self.app._release(self.official), SimpleNamespace())
        self.addCleanup(self.service.close)

    def install(self, version):
        from test_windows_service import bundle
        data = {name: f'VERSION = "{version}"'.encode() for name in (
            'windows__patch_state.py', 'windows__lifecycle.py', 'luo__qq_policy.py', 'platforms__windows.py')}
        self.app.install(*bundle(self.folder, version, **data), upgrade=True)

    def ledger(self, approved, state='ready'):
        import json
        row = dict(id='p1', state=state, digest=self.digest, approved=approved,
                   check_digest=self.digest, check={'pass': True})
        (self.home/'selfupdate.json').write_text(json.dumps(dict(patches=dict(p1=row))))

    def call(self, op, **kw):
        return self.service.command(dict(op=op, **kw), lambda: False)

    def assert_manager(self, ref):
        import subprocess
        import sys
        from windows import lifecycle, patch_state
        script = (self.app.root/lifecycle.MANAGER).read_text()
        selected = self.app.releases/patch_state.name(self.app._state()['active'])
        self.assertEqual(patch_state.helpers(self.app, selected), self.app.releases/ref['version'])
        self.assertIn('bootstrap/'+ref['manifest']+'/run.py', script)
        root = self.app.root/'bootstrap'/ref['manifest']
        self.assertFalse((root/'web').exists())
        check = ('import sys; sys.path.insert(0,sys.argv[1]); import luo.qq_policy, platforms.windows; '
                 'assert luo.qq_policy.VERSION == platforms.windows.VERSION == sys.argv[2]; '
                 'import importlib.util; assert importlib.util.find_spec("web") is None')
        subprocess.run([sys.executable, '-I', '-S', '-B', '-c', check, str(root), ref['version']],
                       check=True, cwd=self.app.root)

    def deploy(self):
        self.assertRaises(PermissionError, self.call, 'test', patch_id='p1')
        self.ledger(self.digest, 'waiting_owner')
        result = self.call('test', patch_id='p1')
        self.assertEqual(result['passed'], 3)
        self.ledger(None)
        self.assertRaises(PermissionError, self.call, 'install', patch_id='p1', ticket=result['ticket'])
        self.ledger(self.digest)
        name = self.call('install', patch_id='p1', ticket=result['ticket'])['release']
        state = self.app._state()
        self.assertTrue(self.app._on_trial(state))
        self.assertTrue(self.app._baseline(state))
        self.assertEqual(self.app._release(state['active']).name, name)
        self.assertEqual(self.call('state')['marker']['patch_id'], 'p1')
        return state

    def test_new_legacy_upgrade_repair_rollback_and_worker_only_imports(self):
        from windows import package
        state = self.deploy()
        worker = self.app._release(state['active'])
        self.assertRaises(PermissionError, self.app._bootstrap, worker, state['active'])
        (worker/'platforms/windows.py').write_bytes(b'raise AssertionError()')
        self.assertRaises(ValueError, self.app._release, state['active'])
        self.assert_manager(self.official)
        self.app._go_back(state)
        self.assert_manager(self.official)
        self.assertEqual(self.app._state()['active'], self.official)
        self.assertIn('rolled_back', (self.home/'selfupdate-result.json').read_text())
        archive = self.folder/'1.1.0.zip'
        (self.app.releases/'1.1.0/luo/qq_policy.py').write_bytes(b'raise AssertionError()')
        self.app.install(archive, package.digest_file(archive))
        self.assert_manager(self.official)
        self.install('1.2.0')
        latest = self.app._state()['active']
        self.app.rollback()
        self.assert_manager(latest)

    def test_bootstrap_from_legacy_updater_adopts_verified_official_reference(self):
        from windows import lifecycle, patch_state
        (self.app.root/'official.json').unlink()
        entry = self.app.root/'bootstrap'/self.official['manifest']/'windows/lifecycle.py'
        with patch.object(lifecycle, '__file__', str(entry)), self.app._session(probe=True):
            self.assertEqual(patch_state.official(self.app), self.official)
        self.app.rollback()
        self.assert_manager(self.official)

    def test_studio_approval_ticket_install_and_restart(self):
        from luo import selfupdate
        from test_windows_service import channel
        from windows.workshop_client import PatchClient
        from windows.workshop_service import Service
        restart = []
        self.service.process.ask_restart = lambda: restart.append(True)
        service = Service(self.service.release, self.home, {}, self.service)
        client, _ = self.enterContext(channel(routes={}, workshop=service))
        client.workshop_channel = lambda action: client.connect('workshop', action)
        client.patch_service = PatchClient(client)
        with patch.object(native, 'network_broker', create=True, return_value=client):
            updates = selfupdate.SelfUpdate(self.home, self.service.release,
                                            check=lambda *_: {'pass': True, 'problems': []})
            self.assertEqual(updates.request('p1')['state'], 'waiting_owner')
            ready = updates.approve('p1', True, digest=self.digest)
            self.assertEqual(ready['state'], 'ready', ready)
            result = updates.deploy('p1')
            self.assertEqual(result['state'], 'restarting', result)
            self.assertEqual(restart, [True])
            self.assertEqual(updates.restart_info()['probation']['patch_id'], 'p1')
            self.assert_manager(self.official)

    def test_health_complaint_rolls_back_same_version(self):
        import json
        import time
        from windows import lifecycle
        state = self.deploy()
        (self.home/'selfupdate-unhealthy.json').write_text(json.dumps(dict(patch_id='p1', at=time.time())))
        process = SimpleNamespace(restarting=lambda: False)
        with self.assertRaises(lifecycle.TrialFailed):
            self.app._follow(process, lambda: False)
        self.app._go_back(state)
        self.assert_manager(self.official)
        self.assertEqual(self.app._state()['active'], self.official)

    def test_repair_during_patch_and_upgrade_back_to_patch(self):
        from windows import package
        state = self.deploy()
        archive = self.folder/'1.1.0.zip'
        self.app.install(archive, package.digest_file(archive))
        self.assertEqual(self.app._state(), state)
        self.assert_manager(self.official)
        self.install('1.2.0')
        latest = self.app._state()['active']
        self.app.rollback()
        self.assertEqual(self.app._state()['active'], state['active'])
        self.assert_manager(latest)


class Streams(unittest.TestCase):
    def setUp(self):
        from test_windows_service import channel
        from windows.workshop_service import Service
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.service = Service(self.home/'runtime', self.home, {})
        client, _ = self.enterContext(channel(routes={}, workshop=self.service))
        self.client = client
        self.enterContext(patch.object(native, 'network_broker', create=True, return_value=SimpleNamespace(
            workshop_channel=lambda action='tool': client.connect('workshop', action))))

    def test_private_channel_rpc_and_file_outputs(self):
        from luo.workshop import Workshop
        from windows.workshop_client import WindowsFiles, file_request
        from windows.workshop_wire import receive, send
        from windows.workshop_service import Files

        if issubclass(Workshop, WindowsFiles):
            shop = Workshop(self.home)
        else:
            class Shop(WindowsFiles, Workshop):
                pass
            shop = Shop(self.home)
        shop.write_file('tools/input.py', 'pass')

        def tool(release, home, peer, routes, cancelled):
            request = receive(peer)
            self.assertEqual(request['job']['mode'], 'tool')
            send(peer, dict(op='call', service='ask_model', id=3, payload=dict(prompt='test')))
            reply = receive(peer)
            send(peer, dict(op='result', stdout='', stderr='', exit=0, done=dict(ok=True, result=reply['result'])))

        with patch('windows.workshop_service.run', tool):
            result = shop.call('input', {}, None, {'ask_model': lambda text, limit: text+'!'}, preview=True)
        self.assertEqual(result['result'], 'test!', result)
        source = self.home/'source'
        source.write_bytes(b'input')
        for action, key in (('render', '0001-1.jpg'), ('convert', '0001.txt')):
            with patch.object(Files, 'request', return_value=({'ok': True}, {key: b'output'})) as convert:
                reply = file_request(action, source, self.home, 'fixture', int(action == 'render'), lambda: None)
                self.assertEqual(convert.call_args.kwargs['data'], b'input')
                self.assertEqual(reply, {'ok': True})
                self.assertEqual((self.home/key).read_bytes(), b'output')
        self.assertTrue((self.home/'manifest.json').exists())

    def test_only_fixed_services(self):
        from windows.workshop_service import _prepare
        for action in ('model', 'qq', 'choose', 'install', 'restart', 'patch'):
            with self.assertRaises(ConnectionError):
                self.client.connect('workshop', action)
        for field in ('cwd', 'exe', 'account', 'route', 'user', 'path'):
            request = dict(job={'mode': 'python', 'memory_mb': 128, field: str(self.home/'other')}, stdin='')
            self.assertRaises(ValueError, _prepare, request, self.home/'workshop', self.home/'work')


class Limits(unittest.TestCase):
    def test_a_folder_on_its_way_out_is_not_a_failure_but_a_locked_one_is(self):
        import os
        from windows import workspace
        base = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        (base/'going').mkdir()
        scan = os.scandir
        answers = [PermissionError(13, 'going'), FileNotFoundError(2, 'gone')]
        # Other threads read folders too, and must not use up an answer.
        with patch.object(workspace.os, 'scandir', side_effect=lambda path: self.fail_with(answers) if path == base/'going' else scan(path)):
            workspace.disk_check(base)
        self.assertEqual(answers, [])
        with patch.object(workspace.os, 'scandir', side_effect=PermissionError(13, 'locked')):
            self.assertRaises(PermissionError, workspace.disk_check, base)

    def test_only_the_shipped_tests_may_make_links_and_nothing_follows_them(self):
        import stat
        import threading
        import time
        from windows import workshop_job, workspace
        base = Path('C:/box')
        link = Mock(path=str(base/'link'), stat=Mock(return_value=Mock(
            st_file_attributes=stat.FILE_ATTRIBUTE_REPARSE_POINT, st_mode=stat.S_IFDIR, st_size=0)))
        with patch.object(workspace.os, 'scandir') as scan:
            scan.return_value.__enter__.return_value = [link]
            self.assertRaisesRegex(ValueError, 'reparse point', workspace.disk_check, base)
            scan.reset_mock()
            workspace.disk_check(base, links=True)
            scan.assert_called_once_with(base)
            run = lambda **k: workshop_job.watch(lambda _: 0, base, time.monotonic()+5, lambda: False, threading.Event(), **k)
            self.assertRaisesRegex(ValueError, 'reparse point', run)
            self.assertEqual(run(links=True), 0)

    @staticmethod
    def fail_with(answers):
        raise answers.pop(0)

    def test_polling_and_final_size_and_count(self):
        import subprocess
        import threading
        import time
        from windows import workspace
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        waits = []

        def wait(delay):
            waits.append(delay)
            (root/'output').write_bytes(b'12345')
            raise subprocess.TimeoutExpired('tool', delay)

        with patch.object(workspace, 'SIZE', 4):
            with self.assertRaisesRegex(ValueError, 'disk limit'):
                workshop_job.watch(wait, root, time.monotonic()+5, lambda: False, threading.Event())
        self.assertEqual(len(waits), 1)
        self.assertLessEqual(waits[0], .101)
        with patch.object(workspace, 'COUNT', 1):
            with self.assertRaisesRegex(ValueError, 'disk limit'):
                workshop_job.watch(lambda delay: (root/'two').touch() or 0, root, time.monotonic()+5,
                                   lambda: False, threading.Event())
