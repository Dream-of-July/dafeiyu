import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from luo import selfupdate
from windows import package, patches
from test_windows_service import bundle


class Patches(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.release = self.root/'release'
        self.release.mkdir()
        archive, digest = bundle(self.root, '1.5.0', **{
            'runtime__acceptance__tests__test_alpha.py': b'pass',
            'runtime__acceptance__tests__test_fence.py': b'pass',
            'runtime__acceptance__tests__test_beta.mjs': b'pass',
            'luo__qq_policy.py': b'original'})
        self.reference = package.extract(archive, digest, self.release)
        self.tickets = patches.Tickets(self.release, self.reference)
        self.addCleanup(self.tickets.close)
        self.run = self.enterContext(patch.object(patches, 'run_suite', return_value=4))

    def test_catalog_matches_tracked_tests_and_skips_only_platform_cases(self):
        files = ['tests/test_a.py', 'tests/test_b.mjs', 'tests/test_setup.py', 'tests/fixtures/0.svg',
                 'tests/private.dpapi', 'tests/private.secret', 'tests/.hidden.py']
        self.assertEqual([name for name in files if package.acceptance_file(name)], files[:4])
        python, node = patches.cases(self.release)
        self.assertEqual((python, node), (['test_alpha'], ['test_beta.mjs']))
        self.assertTrue(all(patches.EXCLUDED.values()))
        self.assertNotIn('test_windows_service.py', patches.EXCLUDED)
        self.assertNotIn('test_selfupdate.py', patches.EXCLUDED)

    def test_owner_approval_is_bound_to_exact_digest(self):
        files = {'luo/qq_policy.py': 'edited'}
        for approval in (None, 'wrong'):
            self.assertRaises(PermissionError, self.tickets.test, 'p1', files, approved=approval)
        self.run.assert_not_called()
        digest = patches.digest(files)
        ticket = self.tickets.test('p1', files, approved=digest)
        with self.tickets.consume(ticket, 'p1', digest) as tree:
            self.assertEqual((tree/'luo/qq_policy.py').read_bytes(), b'edited')
        self.assertFalse(tree.exists())
        with self.assertRaises(ValueError), self.tickets.consume(ticket, 'p1', digest):
            self.fail('ticket replay')

    def test_install_only_and_windows_aliases_even_with_approval(self):
        for name in ('windows/worker.py', 'platforms/windows.py', 'luo/tool_runtime.py', 'luo/_sdk_local.json',
                     'mac/fence.py', 'docker/manager.py', 'runtime/python.exe', 'web/evil:stream',
                     'luo/../web/a.py', 'luo/CON.py', 'luo/QQ_POL~1.py', 'luo/QQ_POLICY.py',
                     'tests/test_alpha.py', 'web/app.secret', 'luo/config.json', 'web/compare.js', 'web/config.json'):
            files = {name: 'tampered'}
            with self.subTest(name), self.assertRaises(ValueError):
                self.tickets.test('p1', files, approved=patches.digest(files))
        self.run.assert_not_called()

    def test_test_copy_is_disposable_and_manifest_is_bound(self):
        def run(snapshot, cancelled):
            with patches.trial_copy(snapshot) as run:
                self.assertFalse((run/'.git').exists())
                (run/'luo/studio.py').write_bytes(b'after')
                (run/'tests/test_beta.mjs').unlink()
            self.assertFalse(run.exists())
            self.assertTrue((snapshot/'runtime/acceptance/tests/test_beta.mjs').is_file())
            return 5
        self.run.side_effect = run
        files = {'luo/studio.py': 'before'}
        ticket = self.tickets.test('p1', files)
        with self.tickets.consume(ticket, 'p1', patches.digest(files)) as tree:
            self.assertEqual((tree/'luo/studio.py').read_bytes(), b'before')
        self.assertEqual((self.release/'luo/studio.py').read_bytes(), b'fixture')

    def test_changed_snapshot_wrong_id_or_digest_and_failed_tests_have_no_ticket(self):
        files = {'luo/studio.py': 'before'}
        digest = patches.digest(files)
        for name, expected in [('p2', digest), ('p1', 'changed'), ('p1', digest)]:
            ticket = self.tickets.test('p1', files)
            if (name, expected) == ('p1', digest):
                snapshot = self.run.call_args.args[0]
                (snapshot/'luo/studio.py').write_bytes(b'changed')
            with self.assertRaises(ValueError), self.tickets.consume(ticket, name, expected):
                self.fail('unverified tree')
        self.run.return_value = 0
        self.assertRaises(ValueError, self.tickets.test, 'p1', files)
        self.assertFalse(self.tickets.pending)

    def test_mac_digest_and_new_test_rule(self):
        files = {'tests/test_added.py': 'pass'}
        folder = self.root/'dev/patches/p1'
        (folder/'files/tests').mkdir(parents=True)
        (folder/'meta.json').write_text(json.dumps(dict(id='p1', files=[dict(path=next(iter(files)))])))
        (folder/'files/tests/test_added.py').write_text('pass')
        self.assertEqual(patches.digest(files), selfupdate.load_patch(self.root, 'p1')[1])
        self.tickets.test('p1', files)
        self.assertIn('test_added', patches.cases(self.run.call_args.args[0])[0])


class AcceptanceGroups(unittest.TestCase):
    def setUp(self):
        self.snapshot = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.tests = self.snapshot/patches.CATALOG/'tests'
        self.tests.mkdir(parents=True)

    def test_discovery_runs_every_nonexcluded_file_including_new_groups(self):
        folder = Path(__file__).resolve().parent
        files = {p.name for p in folder.iterdir()
                 if p.is_file() and p.name.startswith('test_') and p.suffix in ('.py', '.mjs')}
        self.assertLessEqual(patches.EXCLUDED.keys(), files)
        self.assertTrue(all(package.acceptance_file('tests/'+name) for name in files))
        self.assertTrue(package.acceptance_file('bench/scenes.json'))
        self.assertFalse(package.acceptance_file('bench/results/report.json'))
        for reason in patches.EXCLUDED.values():
            self.assertTrue(reason.strip())
        files.update(('test_future_group.py', 'test_future_group.mjs'))
        for name in files:
            (self.tests/name).touch()
        (self.tests/'test_directory.py').mkdir()
        python, node = patches.cases(self.snapshot)
        self.assertCountEqual([*(name+'.py' for name in python), *node], files - patches.EXCLUDED.keys())

    def test_new_test_modules_are_absent_from_baseline_group(self):
        from contextlib import nullcontext
        from unittest.mock import MagicMock
        (self.tests/'test_existing.py').touch()
        (self.tests/'test_added.py').touch()
        (self.tests/'test_existing.mjs').touch()
        baseline = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        old = baseline/patches.CATALOG/'tests'
        old.mkdir(parents=True)
        (old/'test_existing.py').touch()
        (old/'test_existing.mjs').touch()
        reports = []
        def run(container, executable, args, work, end, **options):
            tree = work.parent/'run'
            added = executable.name == 'python.exe' and args[-1] == 'test_added'
            self.assertEqual((tree/'tests/test_added.py').exists(), added)
            self.assertEqual((tree/patches.CATALOG/'tests/test_added.py').exists(), added)
            return 0, b'passed 2\n'
        with (patch.object(patches, 'AppContainer', side_effect=lambda: MagicMock()),
              patch.object(patches, 'grant_read'), patch.object(patches.native, 'private_mkdir'),
              patch.object(patches.native, 'directory', side_effect=lambda _: nullcontext()),
              patch.object(patches, 'bounded', run)):
            self.assertEqual(patches.run_suite(self.snapshot, lambda: False, report=reports.append,
                                               baseline=baseline), 5)
        self.assertCountEqual([r.name for r in reports], ['test_existing.py', 'test_existing.mjs', 'test_added.py'])

    def test_isolated_parallel_groups_collect_failures_and_timeouts(self):
        import threading
        import time
        from contextlib import nullcontext
        from unittest.mock import MagicMock
        names = ['test_a.py', 'test_b.py', 'test_c.py', 'test_d.py', 'test_e.mjs']
        for name in names:
            (self.tests/name).touch()
        self.assertEqual((patches.GROUP_SECONDS, patches.SUITE_SECONDS), (180, 1200))
        started = time.monotonic()
        barrier = threading.Barrier(3, timeout=5)
        lock = threading.Lock()
        seen, reports = {}, []

        def run(container, executable, args, work, end, **options):
            python = executable.name == 'python.exe'
            self.assertIs(options['pair_server'], patches._serve_pairs if python else None)
            name = args[-1]+'.py' if python else Path(args[-1]).name
            with lock:
                seen[name] = (container, work, end)
                first = len(seen) <= 3
            if first:
                barrier.wait()
            if name == 'test_a.py':
                return 1, ('x'*1600+'中文出错').encode()
            if name == 'test_b.py':
                raise TimeoutError()
            if name == 'test_c.py':
                return 0, b'no count'
            return 0, b'passed 4\r\n'

        with (patch.object(patches, 'AppContainer', side_effect=lambda: MagicMock()),
              patch.object(patches, 'grant_read'), patch.object(patches.native, 'private_mkdir'),
              patch.object(patches.native, 'directory', side_effect=lambda _: nullcontext()),
              patch.object(patches, 'bounded', run), self.assertRaises(ValueError) as failed):
            patches.run_suite(self.snapshot, lambda: False, report=reports.append)
        self.assertCountEqual(seen, names)
        self.assertEqual(len({id(container) for container, _, _ in seen.values()}), len(names))
        self.assertEqual(len({work for _, work, _ in seen.values()}), len(names))
        for _, work, end in seen.values():
            self.assertFalse(work.parent.exists())
            self.assertTrue(started+179 <= end <= time.monotonic()+180)
        self.assertCountEqual([r.name for r in reports], names)
        self.assertCountEqual([r.name for r in reports if r.passed], names[3:])
        for r in reports:
            self.assertGreaterEqual(r.seconds, 0)
            self.assertLessEqual(len(r.tail.encode()), 1500)
            if not r.passed:
                self.assertIn(r.name, str(failed.exception))
        self.assertIn('中文出错', str(failed.exception))
        self.assertIn('timeout', str(failed.exception))
        self.assertIn('no Python test result', str(failed.exception))

    def test_cancelled_and_expired_suites_do_not_start_or_issue_success(self):
        for name in ('test_next.py', 'test_last.mjs'):
            (self.tests/name).touch()
        for stopped, seconds in ((True, 600), (False, 0)):
            groups = []
            with (self.subTest(stopped=stopped), patch.object(patches, 'SUITE_SECONDS', seconds),
                  patch.object(patches, 'AppContainer') as start, self.assertRaises(TimeoutError) as error):
                patches.run_suite(self.snapshot, lambda: stopped, report=groups.append)
            start.assert_not_called()
            self.assertEqual(len(groups), 2)
            for group in groups:
                self.assertFalse(group.passed)
                self.assertIn(group.name, str(error.exception))

    def test_timeout_closes_job_and_keeps_last_output(self):
        from contextlib import contextmanager
        from types import SimpleNamespace
        import time

        closed = []

        @contextmanager
        def start(*args, stdio, **kwargs):
            stdio[2].write(b'last message before hang')
            stdio[2].flush()

            def wait(delay):
                raise TimeoutError()

            try:
                yield 123, wait
            finally:
                closed.append(True)

        with self.assertRaises(TimeoutError) as error:
            patches.bounded(SimpleNamespace(start=start), 'fixture', [], self.snapshot,
                            time.monotonic()+5, pair_server=patches._serve_pairs)
        self.assertEqual(closed, [True])
        self.assertEqual(error.exception.output, b'last message before hang')

    def test_pairs_accept_no_route_or_pid_and_wait_for_ack(self):
        from io import BytesIO
        from unittest.mock import MagicMock
        from windows import relay
        with patch.object(relay, 'Relays') as make:
            pairs = make.return_value
            a, b = MagicMock(family=1), MagicMock(family=1)
            a.share.return_value, b.share.return_value = b'left', b'right'
            pairs.pair.return_value = a, b
            with self.assertRaises(ValueError):
                patches._serve_pairs(BytesIO(b'Q127.0.0.1'), BytesIO(), 123)
            pairs.pair.assert_not_called()
            sink = BytesIO()
            patches._serve_pairs(BytesIO(b'PA'), sink, 123)
            self.assertEqual(sink.getvalue(), b'\0\4left\0\5right')
            for peer in (a, b):
                peer.share.assert_called_once_with(123)
                peer.__exit__.assert_called_once()
            with self.assertRaises(ConnectionError):
                patches._serve_pairs(BytesIO(b'P'), BytesIO(), 123)
            a.family = 2
            with self.assertRaises(PermissionError):
                patches._serve_pairs(BytesIO(b'PA'), BytesIO(), 123)
