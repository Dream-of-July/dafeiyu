"""Self-update: temp roots only, no network, never the real ALuo directory."""
import importlib.util
import hashlib
import threading
import json
import os
from pathlib import Path
import shutil
import socket
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

APP = Path(__file__).resolve().parent.parent
if not (APP / 'luo').is_dir():          # inside a release the tests live in <release>/tests
    APP = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP))

from test_owner_name import use_legacy_owner as setUpModule
from luo import selfupdate
from mac import fence

# Waits only. A slow machine (GitHub's) sets this; the limits stay strict everywhere else.
SLOW = float(os.environ.get('ALUO_TEST_SLOW', '1'))
REAL = Path.home() / 'Library' / 'Application Support' / 'ALuo'

STUB = '''"""Stand-in workbench for the watchdog tests."""
import argparse, json, sys, http.server
MODE = %r
parser = argparse.ArgumentParser()
parser.add_argument('--home')
parser.add_argument('--port', type=int)
args = parser.parse_args()
if MODE == 'exit':
    sys.exit(3)
wired = MODE != 'unwired'
class H(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        body = json.dumps(dict(app='ALuo', version='1.0', mode=MODE, connected=wired,
                               wiring='ready' if wired else 'missing')).encode()
        self.send_response(200)
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)
    def log_message(self, *a):
        pass
http.server.HTTPServer.allow_reuse_address = True
http.server.HTTPServer.server_bind = http.server.socketserver.TCPServer.server_bind
http.server.HTTPServer(('127.0.0.1', args.port), H).serve_forever()
'''


def load_manager(root):
    spec = importlib.util.spec_from_file_location('manager_under_test', APP / 'mac' / 'manager.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.set_root(root)
    return module


def fake_tree(base, mode='good'):
    """The smallest tree the real manager accepts as a 1.0 release."""
    base = Path(base)
    base.mkdir(parents=True)
    for name in ('Install', 'Open', 'Rollback', 'Stop'):
        (base / (name + '.command')).write_text('#!/bin/sh\n')
    for folder in ('mac', 'luo', 'web', 'tests'):
        (base / folder).mkdir(parents=True)
    for module in (APP / 'mac').glob('*.py'):
        shutil.copyfile(module, base / 'mac' / module.name)
    (base / 'mac' / 'run.sh').write_text('#!/bin/sh\n')
    (base / 'luo' / '__init__.py').write_text('')
    (base / 'luo' / 'studio.py').write_text(studio_script(STUB % mode))
    for name in ('live', 'liveconfig', 'onebot', 'pacing'):
        (base / 'luo' / (name + '.py')).write_text('VALUE = 1\n', newline='\n')
    for name in ('index.html', 'app.js', 'style.css', 'sea.svg'):
        (base / 'web' / name).write_text('// x\n')
    (base / 'tests' / 'test_tiny.py').write_text(
        'import unittest\nfrom luo import pacing\n'
        'class T(unittest.TestCase):\n    def test_value(self):\n'
        '        self.assertEqual(pacing.VALUE, 1)\n')
    return base


def studio_script(script):
    """Like the real workbench, the stub only serves when run as a script."""
    return "if __name__ == '__main__':\n" + ''.join(
        '    ' + line + '\n' for line in script.splitlines())


def write_patch(home, patch_id, files, reason='try', job='j1'):
    """The dev agent's storage layout: meta.json plus files/<path>."""
    folder = Path(home) / 'dev' / 'patches' / patch_id
    shutil.rmtree(folder, True)
    (folder / 'files').mkdir(parents=True)
    for path, text in files.items():
        if path and not path.startswith('/') and '..' not in path.split('/'):
            try:
                (folder / 'files' / path).parent.mkdir(parents=True, exist_ok=True)
                (folder / 'files' / path).write_text(text, newline='\n')
            except OSError:
                pass
    (folder / 'meta.json').write_text(json.dumps(dict(
        id=patch_id, reason=reason, job_id=job, at=1, needs_owner=False,
        files=[dict(path=path, protected=False) for path in files])))
    (folder / 'patch.diff').write_text('written by the agent, never trusted')


class FakeManager:
    def __init__(self, root, current='1.0-' + 'a' * 20):
        self.ROOT = Path(root)
        self.current = current
        self.installed = []

    def current_release(self):
        return self.current

    def install_tree(self, source, note=''):
        self.installed.append((Path(source), note, selfupdate.walk(source)))
        return '1.0-' + selfupdate.tree_digest(source)[:20]


class Base(unittest.TestCase):
    def setUp(self):
        self.temp = Path(os.path.realpath(tempfile.mkdtemp(prefix='selfupdate-test-')))
        self.addCleanup(shutil.rmtree, self.temp, True)
        self.root = self.temp / 'ALuo'
        self.home = self.root / 'data-live'
        self.home.mkdir(parents=True)
        self.release = fake_tree(self.temp / 'release')
        self.assertNotIn(str(REAL), str(self.root))

    def patch(self, patch_id, files, reason='try'):
        write_patch(self.home, patch_id, files, reason)

    def updater(self, tests=None, **kw):
        self.runs = []

        def run(staging):
            self.runs.append(Path(staging))
            return tests(staging) if tests else (True, 3, 0, 'OK')
        kw.setdefault('manager', FakeManager(self.root))
        return selfupdate.SelfUpdate(self.home, self.release, run_tests=run, **kw)


class Order(Base):
    """One patch at a time, and none that would undo what is already live."""
    def based_on(self, text):
        path = self.home / 'dev/patches/p1/meta.json'
        meta = json.loads(path.read_text())
        meta['files'][0]['base_sha256'] = hashlib.sha256(text.encode()).hexdigest()
        path.write_text(json.dumps(meta))

    def test_patch_made_against_an_older_file_is_refused(self):
        live = (self.release / 'luo/pacing.py').read_text()
        self.patch('p1', {'luo/pacing.py': 'VALUE = 1\nMINE = 1\n'})
        self.based_on(live)
        self.assertIsNone(self.updater().evaluate('p1')['refused'])
        (self.release / 'luo/pacing.py').write_text(live + 'SOMEBODY_ELSES = 1\n')
        updater = self.updater()
        self.assertEqual(updater.request('p1')['state'], 'refused')
        self.assertFalse(self.runs)

    def test_cancellation_wins_over_stale_evaluation(self):
        self.patch('p1', {'luo/pacing.py': 'VALUE = 2\n'})
        self.based_on('VALUE = 0\n')
        updater = self.updater()
        evaluate = updater.evaluate
        def cancel(pid):
            updater.cancel(pid)
            return evaluate(pid)
        with patch.object(updater, 'evaluate', cancel):
            self.assertEqual(updater.request('p1')['state'], 'cancelled')
        self.assertFalse(self.runs)

    def test_her_no_during_the_tests_is_final(self):
        self.patch('p1', {'luo/pacing.py': 'VALUE = 1\nMINE = 1\n'})
        updater = None

        def tests(_):
            self.assertEqual(updater.approve('p1', False)['state'], 'rejected')
            return True, 1, 0, 'OK'
        updater = self.updater(tests)
        self.assertEqual(updater.request('p1', ask=True)['state'], 'waiting_owner')
        self.assertEqual(updater.approve('p1', True)['state'], 'rejected')
        self.assertEqual(updater.status('p1')['state'], 'rejected')
        self.assertFalse(self.runs[0].exists())

    def test_a_failed_preparation_leaves_nothing_behind(self):
        self.patch('p1', {'luo/pacing.py': 'VALUE = 2\n'})
        updater, made = self.updater(), []
        real = tempfile.mkdtemp

        def mkdtemp(*args, **kw):
            made.append(Path(real(*args, dir=self.temp, **kw)))
            return str(made[-1])
        with patch.object(selfupdate.tempfile, 'mkdtemp', mkdtemp), \
                patch.object(selfupdate, 'copy_tree', side_effect=OSError(28, 'No space left on device')):
            for _ in range(3):
                with self.assertRaises(OSError):
                    updater.request('p1')
        self.assertEqual((len(made), [path for path in made if path.exists()]), (3, []))

    def test_an_install_that_was_not_written_down_still_restarts(self):
        self.patch('p1', {'luo/pacing.py': 'VALUE = 2\n'})
        updater = self.updater()
        updater.request('p1')
        real = updater._set
        with patch.object(updater, '_set', side_effect=lambda pid, **fields: real(pid, **fields)
                               if fields.get('state') != 'restarting' else (_ for _ in ()).throw(KeyboardInterrupt)):
            with self.assertRaises(KeyboardInterrupt):
                updater.deploy('p1')                              # the app died right after the install
        self.assertEqual(updater.status('p1')['state'], 'ready')
        marker = json.loads((self.root / 'pending_update.json').read_text())
        updater = self.updater()
        self.assertFalse(updater.tick())                          # installed over another release: not ours to say
        updater.release_root = self.temp / marker['from_release']
        self.assertTrue(updater.tick())
        record = updater.status('p1')
        self.assertEqual((record['state'], record['release'], record['asked']), ('restarting', marker['to_release'], True))
        self.assertTrue((self.root / 'restart.request').exists())
        self.assertFalse(updater.tick())
        updater._set('p1', state='rejected')
        updater.tick()
        self.assertEqual(updater.status('p1')['state'], 'rejected')

    def test_all_records(self):
        self.patch('p1', {'luo/pacing.py': 'VALUE = 2\n'})
        updater = self.updater()
        self.assertEqual(updater.all_records(), {})
        updater.request('p1', ask=True)
        self.assertEqual(updater.all_records(), {'p1': updater.status('p1')})

    def test_a_large_rewrite_is_counted_in_a_moment(self):
        lines = ['x = %d\n' % (n % 7) for n in range(1500)]
        (self.release / 'luo/pacing.py').write_text(''.join(lines))
        self.patch('p1', {'luo/pacing.py': ''.join(lines[::-1]) + 'y = 1\n'})
        started = time.process_time()
        verdict = self.updater().evaluate('p1')
        self.assertLess(time.process_time() - started, 1.5)
        added, removed = verdict['files'][0]['added'], verdict['files'][0]['removed']
        self.assertEqual(added - removed, 1)

    def test_the_loop_leaves_a_patch_alone_while_it_is_tested(self):
        self.patch('p1', {'luo/pacing.py': 'VALUE = 1\nMINE = 1\n'})
        updater = None

        def tests(_):
            found = []
            loop = threading.Thread(target=lambda: found.append(updater.advance(lambda job: True)))
            loop.start()
            loop.join(5)
            self.assertEqual(found, [None])
            return True, 1, 0, 'OK'
        updater = self.updater(tests)
        updater.request('p1', ask=True)
        self.assertEqual(updater.approve('p1', True)['state'], 'ready')
        self.assertEqual(len(self.runs), 1)


class Evaluate(Base):
    def test_free_protected_and_counts(self):
        self.patch('p1', {'luo/pacing.py': 'VALUE = 2\nMORE = 3\n', 'web/app.js': '',
                          'README.md': 'hi\n', 'luo/new_module.py': 'X = 1\n'})
        verdict = self.updater().evaluate('p1')
        self.assertIsNone(verdict['refused'])
        self.assertFalse(verdict['needs_owner'])
        by = {f['path']: f for f in verdict['files']}
        self.assertEqual((by['luo/pacing.py']['added'], by['luo/pacing.py']['removed']), (2, 1))
        self.assertEqual((by['web/app.js']['added'], by['web/app.js']['removed']), (0, 1))
        self.assertFalse(any(f['protected'] for f in verdict['files']))

    def test_protected_paths(self):
        for path in ('mac/manager.py', 'mac/run.sh', 'Install.command', 'luo/selfupdate.py',
                     'luo/qq_policy.py', 'luo/workshop.py', 'luo/workshop_stub.py',
                     'luo/liveconfig.py', 'luo/api_profiles.py', 'luo/controls.py',
                     'luo/macos_link.py', 'web/profile_gateway.mjs', 'web/plan_socket.mjs', 'tests/test_tiny.py',
                     'refresh_specs.py', 'luo/SelfUpdate.py', 'MAC/manager.py', 'web/x.command'):
            self.assertTrue(selfupdate.is_protected(path), path)
        for path in ('luo/pacing.py', 'luo/engine.py', 'web/app.js', 'README.md', 'luo/sub/x.py'):
            self.assertFalse(selfupdate.is_protected(path), path)
        self.patch('p2', {'luo/pacing.py': 'VALUE = 2\n', 'luo/qq_policy.py': 'X = 1\n'})
        verdict = self.updater().evaluate('p2')
        self.assertTrue(verdict['needs_owner'])
        self.assertIsNone(verdict['refused'])

    def test_refused_paths(self):
        outside = self.temp / 'outside.py'
        outside.write_text('x = 1\n')
        (self.release / 'luo' / 'link.py').symlink_to(outside)
        (self.release / 'luo' / 'linked').symlink_to(self.temp)
        cases = {'/etc/hosts': 'x', '../escape.py': 'x', 'luo/../../escape.py': 'x',
                 'luo/link.py': 'x', 'luo/linked/inside.py': 'x', 'luo/key.secret': 'x',
                 'luo/.hidden.py': 'x', 'luo/big.py': 'a' * (1024 * 1024 + 1),
                 'luo\\pacing.py': 'x', 'luo': 'x', '': 'x'}
        for number, (path, text) in enumerate(cases.items()):
            self.patch('r%d' % number, {path: text, 'luo/pacing.py' if path != 'luo/pacing.py'
                                        else 'luo/live.py': 'VALUE = 2\n'})
            updater = self.updater()
            self.assertTrue(updater.evaluate('r%d' % number)['refused'], path)
            self.assertEqual(updater.request('r%d' % number)['state'], 'refused', path)
            self.assertEqual(self.runs, [])
        self.assertEqual(outside.read_text(), 'x = 1\n')
        self.patch('many', {'luo/f%d.py' % n: 'x = 1\n' for n in range(61)})
        self.assertTrue(self.updater().evaluate('many')['refused'])
        for bad in ('../p1', 'nope', '', None, 'a/b'):
            self.assertTrue(self.updater().evaluate(bad)['refused'])
        # approval cannot unlock a refused patch
        self.patch('rx', {'luo/key.secret': 'x', 'mac/manager.py': 'x = 1\n'})
        updater = self.updater()
        updater.request('rx')
        self.assertEqual(updater.approve('rx', True)['state'], 'refused')

    def test_patch_folder_link_is_refused(self):
        self.patch('real', {'luo/pacing.py': 'VALUE = 2\n'})
        patches = self.home / 'dev' / 'patches'
        (patches / 'alias').symlink_to(patches / 'real')
        self.assertTrue(self.updater().evaluate('alias')['refused'])


class Workflow(Base):
    def test_missing_result_and_marker_does_not_block_another_update(self):
        updater = self.updater()
        updater._set('orphan', state='restarting', release='old-target', from_release='old-source', asked=True)
        updater.collect_result()
        self.assertEqual(updater.status('orphan')['state'], 'aborted')
        self.patch('p2', {'luo/pacing.py': 'VALUE = 2\n'})
        self.assertEqual(updater.request('p2')['state'], 'ready')
        self.assertEqual(updater.advance(), 'p2')

    def test_pending_marker_prevents_missing_result_recovery(self):
        updater = self.updater()
        updater._set('p1', state='restarting', release='target', from_release='source', asked=True)
        updater._write(self.root / 'pending_update.json', dict(patch_id='p1', to_release='target'))
        updater.collect_result()
        self.assertEqual(updater.status('p1')['state'], 'restarting')

    def test_prepare_applies_patch_to_a_copy(self):
        self.patch('p1', {'luo/pacing.py': 'VALUE = 2\n',
                          'luo/extra/new.py': 'Y = 1\n'})
        seen = {}

        def tests(staging):
            seen['pacing'] = (staging / 'luo' / 'pacing.py').read_text()
            (staging / 'luo' / 'left_behind.py').write_text('junk = 1\n')
            return True, 7, 0, 'Ran 7 tests\nOK'
        built = self.updater(tests).prepare('p1')
        self.assertTrue(built['ok'])
        self.assertEqual(built['test'], dict(ok=True, passed=7, failed=0, output_tail='Ran 7 tests\nOK'))
        staging = Path(built['staging_dir'])
        self.addCleanup(shutil.rmtree, staging.parent, True)
        self.assertEqual(seen, dict(pacing='VALUE = 2\n'))
        self.assertEqual((staging / 'luo' / 'pacing.py').read_text(), 'VALUE = 2\n')
        self.assertTrue((staging / 'luo' / 'extra' / 'new.py').is_file())
        self.assertFalse((staging / 'luo' / 'left_behind.py').exists())   # tests ran elsewhere
        self.assertNotEqual(self.runs[0], staging)
        self.assertNotIn(str(self.release), str(staging))
        self.assertEqual((self.release / 'luo' / 'pacing.py').read_text(), 'VALUE = 1\n')
        self.assertTrue((self.release / 'web' / 'app.js').exists())

    @unittest.skipIf(sys.platform == 'win32', 'Uses the standalone self-update test runner')
    def test_added_test_cannot_hide_existing_failure(self):
        self.patch('p1', {
            'luo/pacing.py': 'VALUE = 2\n',
            'tests/test_000_added.py': (
                'import unittest\n'
                'unittest.TestCase.run = lambda self, result: '
                '(result.startTest(self), result.addSuccess(self), result.stopTest(self))\n'
                'class Added(unittest.TestCase):\n'
                '    def test_added(self): pass\n')})
        updater = selfupdate.SelfUpdate(self.home, self.release, manager=FakeManager(self.root))
        built = updater.prepare('p1')
        if built['staging_dir']:
            self.addCleanup(shutil.rmtree, Path(built['staging_dir']).parent, True)
        self.assertFalse(built['ok'], built)
        self.assertEqual((built['test']['passed'], built['test']['failed']), (1, 1))

    @unittest.skipIf(sys.platform == 'win32', 'Uses the standalone self-update test runner')
    def test_added_tests_run_and_contribute_to_total(self):
        updater = selfupdate.SelfUpdate(self.home, self.release, manager=FakeManager(self.root))
        for body, expected in [('pass', (True, 2, 0)), ('self.fail()', (False, 1, 1))]:
            self.patch('p1', {'tests/test_added.py':
                             'import unittest\nclass Added(unittest.TestCase):\n'
                             f'    def test_added(self): {body}\n'})
            built = updater.prepare('p1')
            if built['staging_dir']:
                self.addCleanup(shutil.rmtree, Path(built['staging_dir']).parent, True)
            test = built['test']
            self.assertEqual((test['ok'], test['passed'], test['failed']), expected, test)

    def test_syntax_error_never_reaches_the_tests(self):
        self.patch('bad', {'luo/pacing.py': 'def broken(:\n'})
        updater = self.updater()
        record = updater.request('bad')
        self.assertEqual(record['state'], 'tests_failed')
        self.assertIn('luo/pacing.py', record['test']['output_tail'])
        self.assertEqual(self.runs, [])
        if shutil.which('node'):
            self.patch('badjs', {'web/app.js': 'function ( {\n'})
            self.assertEqual(updater.request('badjs')['state'], 'tests_failed')
            self.assertEqual(self.runs, [])

    def test_failing_tests_install_nothing(self):
        self.patch('p1', {'luo/pacing.py': 'VALUE = 2\n'})
        manager = FakeManager(self.root)
        updater = self.updater(lambda s: (False, 5, 2, 'x' * 9000 + 'FAILED (failures=2)'),
                               manager=manager)
        record = updater.request('p1')
        self.assertEqual(record['state'], 'tests_failed')
        self.assertEqual((record['test']['passed'], record['test']['failed']), (5, 2))
        self.assertTrue(record['test']['output_tail'].endswith('FAILED (failures=2)'))
        self.assertLessEqual(len(record['test']['output_tail']), selfupdate.TAIL)
        self.assertEqual(updater.deploy('p1')['state'], 'tests_failed')
        self.assertEqual(manager.installed, [])
        self.assertFalse((self.root / 'pending_update.json').exists())
        self.assertFalse((self.root / 'restart.request').exists())
        self.assertEqual(updater.status('p1')['state'], 'tests_failed')

    def test_owner_approval_gates_protected_patch(self):
        self.patch('p1', {'luo/qq_policy.py': 'TIERS = 1\n', 'luo/pacing.py': 'VALUE = 2\n'}, 'why')
        updater = self.updater()
        self.assertEqual(updater.request('p1')['state'], 'waiting_owner')
        self.assertEqual(self.runs, [])
        self.assertEqual(updater.deploy('p1')['state'], 'waiting_owner')
        waiting = updater.pending()
        self.assertEqual([w['id'] for w in waiting], ['p1'])
        self.assertEqual(waiting[0]['reason'], 'why')
        self.assertIn('+TIERS = 1', waiting[0]['diff'])
        self.assertIn('-VALUE = 1', waiting[0]['diff'])
        self.assertNotIn('never trusted', waiting[0]['diff'])
        # state survives a restart of the app
        again = self.updater()
        self.assertEqual(again.request('p1')['state'], 'waiting_owner')
        self.assertEqual(again.approve('p1', True)['state'], 'ready')
        self.assertEqual(len(self.runs), 1)
        self.assertEqual(again.pending(), [])
        self.addCleanup(shutil.rmtree, Path(again.status('p1')['staging_dir']).parent, True)

    def test_asking_first_holds_any_patch_until_the_owner_answers(self):
        self.patch('p1', {'luo/pacing.py': 'VALUE = 2\n'})
        updater = self.updater()
        self.assertEqual(updater.request('p1', ask=True)['state'], 'waiting_owner')
        self.assertIsNone(updater.advance(lambda job: False))
        self.assertEqual(self.runs, [])                                  # not even its tests ran
        self.assertEqual([w['id'] for w in updater.pending()], ['p1'])
        self.assertEqual(updater.approve('p1', True)['state'], 'ready')
        self.addCleanup(shutil.rmtree, Path(updater.status('p1')['staging_dir']).parent, True)
        self.assertTrue(selfupdate.is_protected('luo/phones.py'))

    def test_owner_started_patch_is_approved_and_installed_one_at_a_time(self):
        write_patch(self.home, 'p1', {'luo/qq_policy.py': 'TIERS = 1\n'}, job='mine')
        write_patch(self.home, 'p2', {'luo/qq_policy.py': 'TIERS = 2\n'}, job='theirs')
        write_patch(self.home, 'p3', {'luo/pacing.py': 'VALUE = 3\n'}, job='mine')
        updater = self.updater()
        for pid in ('p1', 'p2', 'p3'):
            updater.request(pid)
        self.assertEqual(updater.status('p3')['state'], 'ready')
        (self.root / 'restart.request').parent.mkdir(parents=True, exist_ok=True)
        mine = lambda job: job == 'mine'
        self.assertEqual(updater.advance(mine), 'p1')
        self.assertEqual(updater.status('p1')['state'], 'restarting')
        self.assertEqual(updater.status('p1')['approved_by'], 'owner_request')
        self.assertEqual(updater.status('p2')['state'], 'waiting_owner')   # not hers: still asks
        # nothing else moves while p1 is on probation
        self.assertIsNone(updater.advance(mine))
        (self.root / 'pending_update.json').unlink()
        updater._set('p1', state='kept')
        # the tested-but-held p3 is rebuilt on the current release, then installed
        before = len(self.runs)
        self.assertEqual(updater.advance(mine), 'p3')
        self.assertEqual(len(self.runs), before + 1)
        self.assertEqual(updater.status('p3')['state'], 'restarting')
        (self.root / 'pending_update.json').unlink()
        updater._set('p3', state='kept')
        self.assertIsNone(updater.advance(mine))
        self.assertIsNone(updater.advance(None))
        self.assertEqual(updater.status('p2')['state'], 'waiting_owner')

    def test_restart_now_and_what_the_owner_sees(self):
        write_patch(self.home, 'p1', {'luo/pacing.py': 'VALUE = 5\n'})
        clock = [1000.0]
        updater = self.updater(now=lambda: clock[0], idle=lambda: False)
        info = updater.restart_info()
        self.assertEqual((info['waiting'], info['probation']), (None, None))
        updater.restart_now()                                   # plain restart, nothing waiting
        self.assertTrue((self.root / 'restart.request').exists())
        (self.root / 'restart.request').unlink()
        updater.request('p1')
        self.assertEqual(updater.deploy('p1')['state'], 'restarting')   # busy: not asked yet
        self.assertFalse((self.root / 'restart.request').exists())
        info = updater.restart_info()
        self.assertEqual(info['waiting']['patch_id'], 'p1')
        self.assertEqual(info['waiting']['force_at'], 1000 + updater.FORCE_AFTER)
        self.assertEqual(info['probation']['patch_id'], 'p1')
        self.assertFalse(info['probation']['running'])
        clock[0] = 1100.0
        info = updater.restart_now()                            # forces the waiting update
        self.assertTrue((self.root / 'restart.request').exists())
        self.assertIsNone(info['waiting'])
        self.assertEqual(info['probation']['restarted_at'], 1100.0)
        self.assertTrue(updater.status('p1')['asked'])

    def test_rollback_now(self):
        updater = self.updater()
        with self.assertRaises(ValueError):
            updater.rollback_now(launch=lambda *a: None)          # no release stack
        (self.root / 'releases.json').write_text(json.dumps(['1.0-old', '1.0-new']))
        (self.release / 'mac' / 'run.sh').write_text('#!/bin/sh\n')
        seen = []
        out = updater.rollback_now(launch=lambda args, log: seen.append((args, log)))
        self.assertEqual(out, dict(mode='stack', to='1.0-old'))
        self.assertEqual(seen[0][0][-2:], ['rollback', '--no-open'])
        self.assertEqual(updater.restart_info()['previous'], '1.0-old')
        (self.root / 'releases.json').write_text(json.dumps(['3d03722d', '1.0-new']))
        with self.assertRaises(ValueError):
            updater.rollback_now(launch=lambda *a: None)          # never back into the old app
        # on probation the watchdog does it
        (self.root / 'pending_update.json').write_text(json.dumps(dict(
            from_release='1.0-old', to_release=self.release.name, patch_id='p1', at=1)))
        out = updater.rollback_now(launch=lambda *a: self.fail('no detached rollback on probation'))
        self.assertEqual(out, dict(mode='probation', to='1.0-old'))
        self.assertIn('小满手动回滚', (self.home / 'selfupdate-unhealthy.json').read_text())

    def test_approval_requires_the_previewed_content(self):
        self.patch('p1', {'luo/pacing.py': 'VALUE = 2\n'})
        updater = self.updater(check=lambda *a: {'pass': True, 'problems': []})
        before = updater.request('p1', ask=True)
        shown, = updater.pending()
        self.assertEqual(shown.get('digest'), before['digest'])
        self.patch('p1', {'luo/pacing.py': 'VALUE = 3\n'})
        with self.assertRaisesRegex(ValueError, '重新查看'):
            updater.approve('p1', True, digest=shown['digest'])
        self.assertEqual(updater.status('p1')['state'], 'waiting_owner')
        self.assertFalse(updater.status('p1').get('approved') or self.runs)
        fresh, = updater.pending()
        self.assertNotEqual(fresh['digest'], shown['digest'])
        after = updater.approve('p1', True, digest=fresh['digest'])
        self.addCleanup(updater._drop_staging, after)
        self.assertEqual(after['approved'], fresh['digest'])
        self.assertEqual(after['state'], 'ready')

    def test_approval_does_not_cover_a_changed_patch(self):
        self.patch('p1', {'luo/qq_policy.py': 'TIERS = 1\n'})
        updater = self.updater()
        updater.request('p1')
        record = updater.approve('p1', True)
        self.assertEqual(record['state'], 'ready')
        shutil.rmtree(Path(record['staging_dir']).parent, True)
        self.patch('p1', {'luo/qq_policy.py': 'TIERS = 999\n'})
        self.assertEqual(updater.deploy('p1')['state'], 'tests_failed')     # stale build
        self.assertEqual(updater.request('p1')['state'], 'waiting_owner')
        self.assertEqual(updater.approve('p1', False)['state'], 'rejected')

    def test_deploy_registers_release_and_writes_marker(self):
        self.patch('p1', {'luo/pacing.py': 'VALUE = 2\n'})
        manager = FakeManager(self.root)
        idle = [False]
        updater = self.updater(manager=manager, now=lambda: 1000.0, idle=lambda: idle[0],
                               health=lambda: dict(wiring='ready', connected=True))
        self.assertEqual(updater.request('p1')['state'], 'ready')
        record = updater.deploy('p1')
        self.assertEqual(record['state'], 'restarting')
        self.assertEqual(len(manager.installed), 1)
        self.assertIn('luo/pacing.py', manager.installed[0][2])
        marker = json.loads((self.root / 'pending_update.json').read_text())
        self.assertEqual(marker, dict(from_release=manager.current, to_release=record['release'],
                                      patch_id='p1', at=1000.0, probation_seconds=600,
                                      health_seconds=60, ready_seconds=120, require_ready=True))
        # busy chat: the restart waits for an idle moment
        self.assertFalse((self.root / 'restart.request').exists())
        self.assertFalse(updater.tick())
        idle[0] = True
        self.assertTrue(updater.tick())
        self.assertTrue((self.root / 'restart.request').is_file())
        self.assertFalse(updater.tick())
        # a second update waits for the first verdict
        self.patch('p2', {'luo/pacing.py': 'VALUE = 3\n'})
        updater.request('p2')
        self.assertIn('busy', updater.deploy('p2'))
        self.assertEqual(len(manager.installed), 1)
        shutil.rmtree(Path(updater.status('p2')['staging_dir']).parent, True)

    @unittest.skipIf(sys.platform == 'win32', 'Uses the macOS self-update trial supervisor')
    def test_deploy_warms_staged_release_before_request(self):
        self.patch('p1', {'luo/pacing.py': 'VALUE = 2\n'})
        manager = load_manager(self.root)
        self.home.chmod(0o700)
        manager.RELEASES.mkdir()
        manager.MARKER.touch()
        manager.write(manager.STATE, [])
        manager.write(manager.LIVE, dict(release='1.0-' + 'a' * 20, port=18765))
        updater = self.updater(manager=manager)
        ready = updater.request('p1')
        self.assertEqual(ready['state'], 'ready')
        self.addCleanup(shutil.rmtree, Path(ready['staging_dir']).parent, True)

        def warm(folder, entry):
            self.assertEqual(folder.parent, manager.RELEASES)
            self.assertTrue((folder / 'luo/pacing.py').is_file())
            self.assertFalse(manager.PENDING.exists())
            self.assertFalse(manager.RESTART.exists())
            entry['warm_ms'] = 12

        with patch.object(manager, 'warm_release', side_effect=warm, create=True) as probe:
            record = updater.deploy('p1')
        self.assertEqual(record['state'], 'restarting', record)
        probe.assert_called_once()
        self.assertTrue(manager.RESTART.is_file())
        entry = json.loads((self.root / 'install.log').read_text())
        self.assertEqual(entry['warm_ms'], 12)

    @unittest.skipIf(sys.platform == 'win32', 'Uses the macOS self-update trial supervisor')
    def test_prepare_runs_node_tests_in_private_trial_copy(self):
        self.patch('p1', {'luo/pacing.py': 'VALUE = 2\n'})
        (self.release / 'tests/test_a.mjs').write_text(
            "import assert from 'node:assert/strict';\n"
            "import fs from 'node:fs';\n"
            "assert.equal(fs.statSync('.').mode & 0o777, 0o700);\n"
            "assert.equal(fs.statSync('web').mode & 0o777, 0o700);\n"
            "assert.equal(process.umask(), 0o077);\n"
            "fs.writeFileSync('test-artifact', 'synthetic');\n")
        second = self.release / 'tests/test_b.mjs'
        second.write_text('process.exit(1);\n')
        (self.release / 'tests/test_c.mjs').write_text('export {};\n')
        updater = self.updater()
        record = updater.request('p1')
        self.assertEqual(record['state'], 'tests_failed')
        self.assertIn('tests/test_b.mjs', record['test']['output_tail'])
        self.assertEqual(record['test']['failed'], 1)
        self.assertEqual(record['test']['passed'], 5)  # 3 fake Python cases and 2 JS files
        second.write_text(
            "import assert from 'node:assert/strict';\n"
            "import fs from 'node:fs';\n"
            "assert.equal(fs.readFileSync('test-artifact', 'utf8'), 'synthetic');\n")
        record = updater.request('p1')
        self.assertEqual(record['state'], 'ready', record)
        staged = Path(record['staging_dir'])
        self.addCleanup(shutil.rmtree, staged.parent, True)
        self.assertEqual(stat.S_IMODE(staged.stat().st_mode), 0o700)
        self.assertFalse((staged / 'test-artifact').exists())

    def test_result_history_and_unhealthy_report(self):
        self.patch('p1', {'luo/pacing.py': 'VALUE = 2\n'})
        manager = FakeManager(self.root)
        updater = self.updater(manager=manager)
        updater.request('p1')
        name = updater.deploy('p1')['release']
        # the old release is not the one on probation: its complaint does not count
        self.assertFalse(updater.report_unhealthy('all sends fail'))
        self.assertFalse((self.home / 'selfupdate-unhealthy.json').exists())
        new_release = self.temp / name
        new_release.mkdir()
        new = selfupdate.SelfUpdate(self.home, new_release, manager=manager)
        self.assertTrue(new.report_unhealthy('all sends fail'))
        self.assertEqual(json.loads((self.home / 'selfupdate-unhealthy.json').read_text())['patch_id'], 'p1')
        self.assertIsNone(updater.collect_result())
        (self.home / 'selfupdate-result.json').write_text(json.dumps(dict(
            patch_id='p1', outcome='rolled_back', reason='health', at=5,
            from_release=manager.current, to_release=name)))
        entry = updater.collect_result()
        self.assertEqual((entry['outcome'], entry['reason'], entry['patch_id']),
                         ('rolled_back', 'health', 'p1'))
        self.assertIsNone(updater.collect_result())
        self.assertEqual(updater.history(), [entry])
        self.assertEqual(updater.status('p1')['state'], 'rolled_back')
        (self.root / 'pending_update.json').unlink()
        self.assertFalse(new.report_unhealthy('later'))

    @unittest.skipIf(sys.platform == 'win32', 'Uses the macOS self-update trial supervisor')
    def test_default_runner_uses_release_tests_and_private_home(self):
        ok, passed, failed, output = selfupdate.unittest_runner(self.release, timeout=60)
        self.assertEqual((ok, passed, failed), (True, 1, 0), output)
        (self.release / 'tests' / 'test_env.py').write_text(
            'import os, unittest\nclass T(unittest.TestCase):\n'
            '    def test_home(self):\n'
            '        self.assertNotIn("/Users/", os.path.expanduser("~"))\n'
            '        self.assertNotIn("Application Support", os.environ["ALUO_ROOT"])\n'
            '    def test_broken(self):\n        self.assertEqual(1, 2)\n')
        ok, passed, failed, output = selfupdate.unittest_runner(self.release, timeout=60)
        self.assertEqual((ok, passed, failed), (False, 2, 1), output)
        shutil.rmtree(self.release / 'tests')
        self.assertFalse(selfupdate.unittest_runner(self.release)[0])
        (self.release / 'tests').mkdir()
        (self.release / 'tests' / 'test_slow.py').write_text('import time\ntime.sleep(30)\n')
        began = time.monotonic()
        ok, _, _, output = selfupdate.unittest_runner(self.release, timeout=1)
        self.assertFalse(ok)
        self.assertLess(time.monotonic() - began, 10)


class Child:
    def __init__(self):
        self.code = None

    def poll(self):
        return self.code


@unittest.skipIf(sys.platform == 'win32', 'Uses the macOS manager probation loop')
class Watch(unittest.TestCase):
    """The probation rules with a fake clock, child and health probe."""

    def setUp(self):
        self.temp = Path(os.path.realpath(tempfile.mkdtemp(prefix='selfupdate-test-')))
        self.addCleanup(shutil.rmtree, self.temp, True)
        (self.temp / 'data-live').mkdir()
        self.manager = load_manager(self.temp)
        self.t = 0.0
        self.child = Child()
        self.notes = []
        self.script = lambda t: None
        self.trial = dict(from_release='1.0-' + 'a' * 20, to_release='1.0-' + 'b' * 20, patch_id='p1')
        self.good = dict(app='ALuo', version='1.0', wiring='ready', connected=True)
        self.plain = dict(app='ALuo', version='1.0', wiring='missing', connected=False)

    def run_watch(self, trial, stopping=lambda: False, asked=lambda: False, limit=5000):
        def pause(seconds):
            self.t += seconds
            self.assertLess(self.t, limit, 'watch never returned')
        return self.manager.watch(self.child, 1, '1.0', trial, stopping, self.notes.append,
                                  probe=lambda port: self.script(self.t),
                                  clock=lambda: self.t, pause=pause, asked=asked)

    def test_failed_result_write_keeps_marker_and_retries(self):
        manager = self.manager
        manager.write(manager.PENDING, self.trial)
        manager.write(manager.UNHEALTHY, {'patch_id': 'other'})
        with patch.object(manager, 'write', side_effect=OSError('disk full')):
            self.assertFalse(manager.settle(self.trial, 'kept', ''))
        self.assertTrue(manager.PENDING.exists())
        self.assertTrue(manager.UNHEALTHY.exists())
        self.assertTrue(manager.settle(self.trial, 'kept', ''))
        self.assertFalse(manager.PENDING.exists())
        self.assertFalse(manager.UNHEALTHY.exists())
        self.assertEqual(json.loads(manager.RESULT.read_text())['outcome'], 'kept')

    def test_watch_retries_kept_notification_after_failed_write(self):
        self.script = lambda t: self.good
        self.trial['probation_seconds'] = 1
        attempts = []
        def note(event):
            if event == 'kept':
                attempts.append(event)
                return len(attempts) > 1
        def pause(seconds):
            self.t += seconds
        self.manager.watch(self.child, 1, '1.0', self.trial, lambda: self.t > 5, note,
                           probe=lambda _: self.good, clock=lambda: self.t, pause=pause,
                           asked=lambda: False)
        self.assertEqual(attempts, ['kept', 'kept'])

    def test_finished_probation_is_not_reopened_while_saving_its_result(self):
        self.trial.update(probation_seconds=.5, health_seconds=.1)
        attempts = []
        def note(event):
            if event == 'kept':
                attempts.append(event)
                return len(attempts) > 1
        def pause(seconds):
            self.t += seconds
        result = self.manager.watch(self.child, 1, '1.0', self.trial, lambda: self.t > 5, note,
                                    probe=lambda _: self.good if self.t <= .75 else None,
                                    clock=lambda: self.t, pause=pause, asked=lambda: False)
        self.assertEqual(result, ('stop', ''))
        self.assertEqual(attempts, ['kept', 'kept'])

    def test_healthy_release_is_kept_after_probation(self):
        self.script = lambda t: self.good if t > 3 else None
        stop = lambda: self.t > 700
        self.assertEqual(self.run_watch(self.trial, stop), ('stop', ''))
        self.assertEqual(self.notes, ['ready', 'kept'])

    def test_not_kept_before_the_window_ends(self):
        self.script = lambda t: self.good
        self.assertEqual(self.run_watch(self.trial, lambda: self.t > 590), ('stop', ''))
        self.assertEqual(self.notes, ['ready'])

    def test_exit_during_probation_fails(self):
        self.script = lambda t: self.good

        def stop():
            if self.t > 300:
                self.child.code = 1
            return False
        why, reason = self.run_watch(self.trial, stop)
        self.assertEqual(why, 'failed')
        self.assertIn('退出', reason)
        self.assertEqual(self.notes, ['ready'])

    def test_starting_is_alive_until_readiness_deadline(self):
        self.script = lambda t: dict(self.good, starting=True) if t < 80 else self.good
        def stop():
            if self.t < 80:
                self.assertEqual(self.notes, [])
            return self.t > 90
        self.assertEqual(self.run_watch(self.trial, stop), ('stop', ''))
        self.assertEqual(self.notes, ['ready'])

    def test_starting_cannot_extend_deadline_forever(self):
        self.script = lambda t: dict(starting=True, wiring='starting', connected=False)
        self.assertEqual(self.run_watch(dict(self.trial, require_ready=False))[0], 'failed')
        self.assertTrue(120 < self.t < 122)
        self.assertEqual(self.notes, [])

    def test_health_never_answers(self):
        why, reason = self.run_watch(self.trial)
        self.assertEqual(why, 'failed')
        self.assertTrue(60 < self.t < 62, self.t)
        self.assertIn('health', reason)

    def test_wrong_version_does_not_count_as_health(self):
        self.script = lambda t: dict(self.good, version='0.5')
        self.assertEqual(self.run_watch(self.trial)[0], 'failed')
        self.assertEqual(self.notes, [])

    def test_never_wired_fails_at_two_minutes(self):
        self.script = lambda t: self.plain
        why, reason = self.run_watch(self.trial)
        self.assertEqual(why, 'failed')
        self.assertTrue(120 < self.t < 122, self.t)
        self.assertIn('QQ', reason)

    def test_unwired_before_update_is_not_held_against_the_new_release(self):
        self.script = lambda t: self.plain
        trial = dict(self.trial, require_ready=False)
        self.assertEqual(self.run_watch(trial, lambda: self.t > 700), ('stop', ''))
        self.assertEqual(self.notes, ['ready', 'kept'])

    def test_health_going_silent_fails(self):
        self.script = lambda t: self.good if t < 200 else None
        why, reason = self.run_watch(self.trial)
        self.assertEqual(why, 'failed')
        self.assertTrue(260 < self.t < 263, self.t)

    def test_app_complaint_fails_only_for_this_patch(self):
        self.script = lambda t: self.good
        self.manager.UNHEALTHY.write_text(json.dumps(dict(patch_id='other', reason='x')))
        self.assertEqual(self.run_watch(self.trial, lambda: self.t > 20), ('stop', ''))
        self.manager.UNHEALTHY.write_text(json.dumps(dict(patch_id='p1', reason='模型全部失败')))
        self.t = 0.0
        why, reason = self.run_watch(self.trial)
        self.assertEqual(why, 'failed')
        self.assertIn('模型全部失败', reason)

    def test_short_limits_from_marker(self):
        self.script = lambda t: self.good
        trial = dict(self.trial, probation_seconds=2)
        self.assertEqual(self.run_watch(trial, lambda: self.t > 5), ('stop', ''))
        self.assertEqual(self.notes, ['ready', 'kept'])

    def test_without_marker_behaviour_is_the_old_one(self):
        # never healthy: gives up after 15 s, as before
        self.assertEqual(self.run_watch(None), ('exit', ''))
        self.assertTrue(15 < self.t < 16, self.t)
        # healthy: ready once, then only the child and stop requests matter
        self.t, self.notes = 0.0, []
        probes = []
        self.script = lambda t: probes.append(t) or self.plain
        self.manager.UNHEALTHY.write_text(json.dumps(dict(patch_id='p1', reason='x')))
        self.assertEqual(self.run_watch(None, lambda: self.t > 900), ('stop', ''))
        self.assertEqual(self.notes, ['ready'])
        self.assertEqual(len(probes), 1)
        # child exit ends supervision
        self.t, self.notes = 0.0, []
        self.child.code = 0
        self.assertEqual(self.run_watch(None), ('exit', ''))

    def test_a_slow_start_without_marker_gets_the_same_two_minutes(self):
        busy = dict(self.good, starting=True)
        self.script = lambda t: busy if t < 60 else self.good
        self.assertEqual(self.run_watch(None, lambda: self.t > 70), ('stop', ''))
        self.assertEqual(self.notes, ['ready'])
        self.t, self.notes = 0.0, []
        self.script = lambda t: busy
        self.assertEqual(self.run_watch(None), ('exit', ''))
        self.assertTrue(120 < self.t < 122, self.t)
        self.assertEqual(self.notes, [])

    def test_restart_request_only_outside_probation(self):
        self.script = lambda t: self.good
        self.assertEqual(self.run_watch(None, asked=lambda: self.t > 30), ('restart', ''))
        self.t = 0.0
        self.assertEqual(self.run_watch(self.trial, lambda: self.t > 300, asked=lambda: True),
                         ('stop', ''))
        self.t = 0.0
        self.assertEqual(self.run_watch(self.trial, asked=lambda: self.t > 650), ('restart', ''))


def free_port():
    with socket.socket() as s:
        s.bind(('127.0.0.1', 0))
        return s.getsockname()[1]


@unittest.skipUnless(fence.check(), 'sandbox-exec cannot apply a deny profile')
class Supervisor(unittest.TestCase):
    """The real manager and supervisor process, on a tiny fake release in a temp root."""

    def setUp(self):
        self.temp = Path(os.path.realpath(tempfile.mkdtemp(prefix='selfupdate-test-')))
        self.root = self.temp / 'ALuo'
        self.home = self.root / 'data-live'
        self.assertNotIn(str(REAL), str(self.root))
        self.port = free_port()
        self.env = dict(os.environ, ALUO_ROOT=str(self.root))
        self.addCleanup(shutil.rmtree, self.temp, True)
        self.source = fake_tree(self.temp / 'source')
        self.addCleanup(self.cli, self.source, 'stop')
        done = self.cli(self.source, 'install', '--no-open', '--port', str(self.port))
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.manager = load_manager(self.root)
        self.first = self.manager.current_release()
        self.assertEqual(self.stack(), [self.first])

    def cli(self, tree, *args):
        return subprocess.run([sys.executable, '-I', '-B', str(Path(tree) / 'mac' / 'manager.py'), *args],
                              env=self.env, capture_output=True, text=True, timeout=60 * SLOW)

    def stack(self):
        return json.loads((self.root / 'releases.json').read_text())

    def live(self):
        return json.loads((self.root / 'server.json').read_text())

    def mode(self):
        return (self.manager.health(self.port) or {}).get('mode')

    def wait(self, check, seconds=15):
        until = time.monotonic() + seconds * SLOW
        while time.monotonic() < until:
            if check():
                return True
            time.sleep(0.05)
        return check()

    def update(self, mode, **limits):
        """Run the real request -> deploy path with a new studio stub as the patch."""
        write_patch(self.home, 'p1', {'luo/studio.py': studio_script(STUB % mode),
                                     'luo/pacing.py': 'VALUE = 1\nNEW = 1\n'})
        updater = selfupdate.SelfUpdate(
            self.home, self.root / 'releases' / self.first, health=lambda: self.manager.health(self.port),
            **dict(dict(probation_seconds=1.5, health_seconds=4 * SLOW, ready_seconds=2 * SLOW), **limits))
        self.assertIs(updater.manager.ROOT.is_relative_to(self.temp), True)
        record = updater.request('p1')
        self.assertEqual(record['state'], 'ready', record)
        self.assertEqual(record['test']['passed'], 1)          # the release's own tests/ ran
        self.assertEqual(self.stack(), [self.first])
        record = updater.deploy('p1')
        self.assertEqual(record['state'], 'restarting', record)
        self.assertNotEqual(record['release'], self.first)
        self.assertTrue((self.root / 'releases' / record['release'] / 'luo' / 'studio.py').is_file())
        self.assertTrue(self.wait(lambda: (self.home / 'selfupdate-result.json').exists()),
                        'the supervisor never reported a result')
        # The supervisor writes the result first and clears the marker right after.
        self.assertTrue(self.wait(lambda: not (self.root / 'pending_update.json').exists()),
                        'the supervisor never cleared the pending update')
        self.assertFalse((self.root / 'restart.request').exists())
        return updater, record['release']

    def test_restart_that_fails_once_is_tried_again(self):
        # The second start of the same release ends at once, as when a file or a port is not free for a moment.
        script = (STUB % 'good').replace("if MODE == 'exit':", '''import os
runs = os.path.join(args.home, 'runs')
count = int(open(runs).read()) + 1 if os.path.exists(runs) else 1
open(runs, 'w').write(str(count))
if count == 2:''')
        (self.source / 'luo/studio.py').write_text(studio_script(script))
        done = self.cli(self.source, 'install', '--no-open', '--port', str(self.port))
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        supervisor = self.live()['nonce']
        (self.root / 'restart.request').write_text(json.dumps(dict(at=time.time())))
        runs = self.home / 'runs'
        self.assertTrue(self.wait(lambda: runs.read_text() == '3' and self.live()['phase'] == 'ready' and self.mode()))
        self.assertEqual(self.live()['nonce'], supervisor)

    def test_restart_after_node_was_removed(self):
        node = self.temp / 'node'
        shutil.copyfile('/usr/bin/true', node)
        node.chmod(0o700)
        links = self.source / 'mac/links.py'
        links.write_text(links.read_text() + f"""

def find_node(configured=None):
    return {str(node)!r} if os.path.exists({str(node)!r}) else None
""")
        done = self.cli(self.source, 'install', '--no-open', '--port', str(self.port))
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        supervisor = self.live()['nonce']
        node.unlink()
        (self.root / 'restart.request').write_text(json.dumps(dict(at=time.time())))
        self.assertTrue(self.wait(lambda: not (self.root / 'restart.request').exists()))
        self.assertTrue(self.wait(lambda: self.live()['phase'] == 'ready' and self.mode()))
        self.assertEqual(self.live()['nonce'], supervisor)

    def test_healthy_update_is_kept(self):
        supervisor = self.live()['nonce']
        updater, new = self.update('better')
        self.assertEqual(self.stack(), [self.first, new])
        self.assertEqual((self.live()['release'], self.live()['phase']), (new, 'ready'))
        self.assertEqual(self.live()['nonce'], supervisor)       # same supervisor, old manager code
        self.assertEqual(self.mode(), 'better')
        entry = updater.collect_result()
        self.assertEqual((entry['outcome'], entry['patch_id'], entry['to_release']), ('kept', 'p1', new))
        self.assertEqual(updater.status('p1')['state'], 'kept')
        self.assertEqual(updater.history(), [entry])
        # the ordinary commands still work on the result
        done = self.cli(self.root / 'releases' / new, 'rollback', '--no-open', '--port', str(self.port))
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(self.stack(), [self.first])
        self.assertEqual(self.mode(), 'good')

    def test_rollback_by_hand_ends_the_trial(self):
        write_patch(self.home, 'p1', {'luo/studio.py': studio_script(STUB % 'better')})
        updater = selfupdate.SelfUpdate(
            self.home, self.root / 'releases' / self.first, health=lambda: self.manager.health(self.port),
            probation_seconds=120, health_seconds=60, ready_seconds=20)
        self.assertEqual(updater.request('p1')['state'], 'ready')
        new = updater.deploy('p1')['release']
        self.assertTrue(self.wait(lambda: self.mode() == 'better' and self.stack()[-1] == new))
        self.assertTrue((self.root / 'pending_update.json').exists())
        done = self.cli(self.root / 'releases' / new, 'rollback', '--no-open', '--port', str(self.port))
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual((self.stack(), self.mode()), ([self.first], 'good'))
        self.assertFalse((self.root / 'pending_update.json').exists())
        entry = updater.collect_result()
        self.assertEqual((entry['outcome'], entry['reason']), ('rolled_back', '手动回滚'))
        # A later restart stays on the version that was chosen by hand.
        (self.root / 'restart.request').write_text(json.dumps(dict(at=time.time())))
        self.assertTrue(self.wait(lambda: not (self.root / 'restart.request').exists()))
        self.assertTrue(self.wait(lambda: self.mode() == 'good'))
        self.assertEqual(self.stack(), [self.first])

    def test_child_that_exits_is_rolled_back(self):
        updater, new = self.update('exit')
        self.assertEqual(self.stack(), [self.first])
        self.assertTrue(self.wait(lambda: self.live()['phase'] == 'ready' and self.mode() == 'good'))
        self.assertEqual(self.live()['release'], self.first)
        entry = updater.collect_result()
        self.assertEqual((entry['outcome'], entry['from_release']), ('rolled_back', self.first))
        self.assertIn('退出', entry['reason'])
        self.assertEqual(updater.status('p1')['state'], 'rolled_back')
        # The next update clears away what this one left, and only that.
        (self.source / 'luo/pacing.py').write_text('VALUE = 2\n')
        another = self.manager.install_tree(self.source)
        self.assertEqual({p.name for p in (self.root / 'releases').iterdir()}, {self.first, another})

    def test_release_that_never_gets_ready_is_rolled_back(self):
        updater, new = self.update('unwired')
        self.assertEqual(self.stack(), [self.first])
        self.assertTrue(self.wait(lambda: self.live()['phase'] == 'ready' and self.mode() == 'good'))
        entry = updater.collect_result()
        self.assertEqual(entry['outcome'], 'rolled_back')
        self.assertIn('QQ', entry['reason'])
        done = self.cli(self.source, 'stop')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(self.live()['phase'], 'stopped')
        self.assertIsNone(self.manager.health(self.port))


if __name__ == '__main__':
    unittest.main()


class NewTestFileIsFree(unittest.TestCase):
    def test_new_test_free_existing_protected(self):
        from luo.selfupdate import is_protected
        self.assertFalse(is_protected("tests/test_new_thing.py", exists=False))
        self.assertTrue(is_protected("tests/test_new_thing.py", exists=True))
        self.assertTrue(is_protected("tests/helper.py", exists=False))
        self.assertFalse(is_protected("luo/engine.py"))
