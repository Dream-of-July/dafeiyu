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
