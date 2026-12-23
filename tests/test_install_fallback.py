"""Install through the CLI against temporary releases and loopback ports only."""
import json
import os
from pathlib import Path
import signal
import socket
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from test_selfupdate import APP, SLOW, fence, STUB, fake_tree, free_port, load_manager, studio_script


# Run the real installer with a short deadline. Only the staged _serve in the
# orphan test is a stand-in, so it can die without running a finally block.
INSTALL = """
import sys
from pathlib import Path
sys.path.insert(0, sys.argv.pop(1))
import manager
manager.SOURCE = Path.cwd()
manager.START_TIMEOUT = %s
manager.STOP_GRACE = 0.3
""" % (1.5 * SLOW)

OLD = """
from pathlib import Path
home = Path(args.home)
attempts = home / 'attempts'
count = int(attempts.read_text()) + 1 if attempts.exists() else 1
attempts.write_text(str(count))
if (home / 'fail').exists() and count <= int((home / 'fail').read_text()):
    sys.exit(7)
"""

ORPHAN = """
import fcntl, json, os, subprocess, sys, time
from pathlib import Path
root = Path(os.environ['ALUO_ROOT'])
def arg(key):
    return sys.argv[sys.argv.index(key) + 1]
port = int(arg('--port'))
with (root / 'server.lock').open('a') as lock:
    fcntl.flock(lock, fcntl.LOCK_EX)
    info = dict(release=arg('--release'), nonce=arg('--nonce'), port=port, phase='starting')
    (root / 'starting').write_text(json.dumps(info))
    (root / 'starting').replace(root / 'server.json')
    subprocess.Popen([sys.executable, '-I', '-B', '-c', %r, str(port)], pass_fds=(lock.fileno(),))
    time.sleep(12)
""" % """
import os, signal, socket, sys, time
from pathlib import Path
signal.signal(signal.SIGTERM, signal.SIG_IGN)
s = socket.socket()
s.bind(('127.0.0.1', int(sys.argv[1])))
s.listen()
(Path(os.environ['ALUO_ROOT']) / 'child').write_text(str(os.getpid()))
time.sleep(12)
"""


@unittest.skipUnless(fence.check(), 'sandbox-exec cannot apply a deny profile')
class InstallFallback(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.temp = Path(tmp.name).resolve()
        self.root = self.temp / 'ALuo'
        self.port = free_port()
        self.manager = load_manager(self.root)
        self.source = fake_tree(self.temp / 'source', 'old')
        self.studio = self.source / 'luo/studio.py'
        self.studio.write_text(studio_script(
            (STUB % 'old').replace("if MODE == 'exit':", OLD + "\nif MODE == 'exit':")))
        self.addCleanup(self.cli, 'stop')
        done = self.cli('install')
        self.assertEqual(done.returncode, 0, done.stderr)
        self.old = self.manager.current_release()
        self.stack = self.manager.STATE.read_bytes()
        self.studio.write_text(studio_script(STUB % 'exit'))

    def cli(self, action, port=None, setup=''):
        driver = INSTALL + setup + '\nmanager.main()'
        return subprocess.run([sys.executable, '-I', '-B', '-c', driver, str(APP / 'mac'),
                               action, '--no-open', '--port', str(port or self.port)],
                              cwd=self.source, env=dict(os.environ, ALUO_ROOT=str(self.root)),
                              capture_output=True, text=True, timeout=20 * SLOW)

    def check_log(self, result, reason):
        log = self.root / 'install.log'
        self.assertEqual(stat.S_IMODE(log.stat().st_mode), 0o600)
        first, last = [json.loads(line) for line in log.read_text().splitlines()]
        self.assertEqual((first['old'], first['new'], first['result']), (None, self.old, 'ok'))
        self.assertTrue(first['time'] and last['time'])
        self.assertEqual((last['old'], last['new']), (self.old, self.manager.fingerprint(self.source)))
        self.assertEqual((last['result'], last['reason']), (result, reason))
        self.assertNotIn(str(self.temp), log.read_text())
        self.assertNotIn('nonce', log.read_text())
        return last

    def check_restored(self, done):
        self.assertEqual(done.returncode, 1)
        self.assertEqual(self.manager.STATE.read_bytes(), self.stack)
        live = self.manager.read(self.manager.LIVE)
        self.assertEqual((live['release'], live['port'], live['phase']), (self.old, self.port, 'ready'))
        self.assertTrue(self.manager.running())
        self.assertEqual(self.manager.health(self.port)['mode'], 'old')
        self.assertIn('已退回并启动原版本 ' + self.old, done.stderr)

    def test_timeout_restores_on_same_port(self):
        self.studio.write_text(studio_script(
            (STUB % 'waiting').replace("app='ALuo'", "app='waiting'")))
        done = self.cli('install')
        self.check_restored(done)
        self.assertIn(f'{1.5 * SLOW} 秒', done.stderr)
        self.check_log('fell_back', 'timeout')

    def test_power_cut_leaves_nothing_to_repair_by_hand(self):
        group = int(subprocess.run(['pgrep', '-f', str(self.root) + '/releases/.*manager.py _serve'],
                                   capture_output=True, text=True, check=True).stdout.split()[0])
        os.killpg(os.getpgid(group), signal.SIGKILL)
        until = time.monotonic() + 5 * SLOW
        while self.manager.running() and time.monotonic() < until:
            time.sleep(.05)
        self.assertEqual(self.manager.read(self.manager.LIVE)['phase'], 'ready')
        half = self.root / 'aluo-trial-half'         # a warm-up that ran at that moment
        half.mkdir()
        done = self.cli('open')
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(self.manager.health(self.port)['mode'], 'old')
        self.assertFalse(half.exists())
        half.mkdir()
        self.assertEqual(self.cli('open').returncode, 0)
        self.assertTrue(half.exists(), 'nothing is cleared beside a running service')

    def test_open_waits_for_the_way_back_and_lets_it_be_recorded(self):
        # Power went while a new version was on trial. That version never answers, or ends at once.
        supervisor = self.source / 'mac/manager.py'
        wait = 'time.monotonic() + 10\n    while True:'         # for manage.lock, which Open holds
        text = supervisor.read_text()
        self.assertEqual(text.count(wait), 1)
        supervisor.write_text(text.replace(wait, wait.replace('10', str(3 * SLOW))))
        for mode in ('waiting', 'exit'):
            with self.subTest(mode):
                self.studio.write_text(studio_script((STUB % mode).replace("app='ALuo'", "app='waiting'")))
                new = self.manager.install_tree(self.source)
                self.assertEqual(self.cli('stop').returncode, 0)
                self.manager.write(self.manager.STATE, [self.old, new])
                self.manager.write(self.manager.PENDING, dict(from_release=self.old, to_release=new, patch_id=mode,
                                                              health_seconds=2 * SLOW, ready_seconds=2 * SLOW))
                done = self.cli('open')
                self.assertEqual(done.returncode, 0, done.stderr)
                self.assertEqual(self.manager.health(self.port)['mode'], 'old')
                until = time.monotonic() + 5 * SLOW
                while self.manager.PENDING.exists() and time.monotonic() < until:
                    time.sleep(.05)
                self.assertIsNone(self.manager.pending())
                self.assertEqual(self.manager.read(self.manager.STATE), [self.old])
                live, result = self.manager.read(self.manager.LIVE), self.manager.read(self.manager.RESULT)
                self.assertEqual((live['release'], live['phase']), (self.old, 'ready'))
                self.assertEqual((result['patch_id'], result['outcome']), (mode, 'rolled_back'))

    def test_warmup_runs_before_stop_and_is_logged(self):
        self.studio.write_text(studio_script(STUB % 'new'))
        done = self.cli('install', setup='''
events = []
warm_release = getattr(manager, 'warm_release', None)
def checked_warm(*args):
    warm_release(*args)
    events.append('warm')
manager.warm_release = checked_warm
stop = manager.stop
def checked_stop():
    assert events == ['warm']
    stop()
manager.stop = checked_stop
''')
        self.assertEqual(done.returncode, 0, done.stderr)
        entry = self.check_log('ok', None)
        self.assertGreaterEqual(entry['warm_ms'], 0)

    def test_import_error_never_stops_old_service(self):
        self.studio.write_text("raise ImportError('synthetic failure')\n")
        done = self.cli('install', setup='''
def unexpected_stop():
    raise AssertionError('old service stopped')
manager.stop = unexpected_stop
''')
        self.assertEqual(done.returncode, 1, done.stderr)
        self.assertIn('预热导入', done.stderr)
        self.assertEqual(self.manager.health(self.port)['mode'], 'old')
        self.assertEqual(self.manager.STATE.read_bytes(), self.stack)
        self.assertGreaterEqual(self.check_log('fell_back', 'warm_import')['warm_ms'], 0)

    def check_orphan(self, supervisor, reason, setup=''):
        (self.source / 'mac/manager.py').write_text(supervisor)
        port = free_port()
        done = self.cli('install', port, setup)
        pid = int((self.root / 'child').read_text())
        self.check_restored(done)
        self.manager.available(port)
        until = time.monotonic() + SLOW
        while time.monotonic() < until:
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                break
            time.sleep(0.02)
        else:
            self.fail('failed launch left a child alive')
        self.check_log('fell_back', reason)

    def test_timeout_reaps_child_and_repairs_starting_record(self):
        self.check_orphan(ORPHAN, 'timeout')

    def test_exited_supervisor_and_delayed_lock_release(self):
        # The group leader is already dead. Simulate a lock that only becomes
        # available after the first cleanup deadline, with LIVE still starting.
        supervisor = ORPHAN.replace('    time.sleep(12)', '''
    while not (root / 'child').exists():
        time.sleep(0.01)
    sys.exit(9)''')
        self.check_orphan(supervisor, 'worker_exit_9', '''
wait_free = manager.wait_free
def delayed(*args):
    manager.wait_free = wait_free
    raise manager.Failure('busy', 'lock_held')
manager.wait_free = delayed
''')

    def test_failed_first_restore_retries_once(self):
        (self.manager.HOME / 'fail').write_text('2')
        done = self.cli('install')
        self.check_restored(done)
        self.assertEqual((self.manager.HOME / 'attempts').read_text(), '3')
        entry = self.check_log('fell_back', 'worker_exit_3')
        self.assertEqual(entry['fallback'], ['worker_exit_7'])

    def test_install_with_previous_release_already_stopped(self):
        self.assertEqual(self.cli('stop').returncode, 0)
        self.check_restored(self.cli('install'))
        self.check_log('fell_back', 'worker_exit_3')

    def test_both_restore_attempts_fail(self):
        (self.manager.HOME / 'fail').write_text('10')
        done = self.cli('install')
        self.assertEqual(done.returncode, 1)
        self.assertIn('原版本也没能启动', done.stderr)
        self.assertIn('服务目前停止', done.stderr)
        self.assertIn('Open.command', done.stderr)
        self.assertEqual((self.manager.HOME / 'attempts').read_text(), '3')
        self.assertEqual(self.manager.STATE.read_bytes(), self.stack)
        self.assertFalse(self.manager.running())
        self.manager.available(self.port)
        self.assertEqual(self.manager.read(self.manager.LIVE)['phase'], 'stopped')
        entry = self.check_log('down', 'worker_exit_3')
        self.assertEqual(entry['fallback'], ['worker_exit_7', 'worker_exit_7'])

    def test_busy_new_port_preserves_running_service(self):
        with socket.socket() as other:
            other.bind(('127.0.0.1', 0))
            other.listen()
            done = self.cli('install', other.getsockname()[1])
            self.assertEqual(done.returncode, 1)
            self.assertIn('占用', done.stderr)
            self.assertEqual(self.manager.health(self.port)['mode'], 'old')
            self.assertEqual((self.manager.HOME / 'attempts').read_text(), '1')
            self.assertEqual(self.manager.STATE.read_bytes(), self.stack)
            self.check_log('fell_back', 'port_busy')

    def test_closing_the_window_does_not_stop_a_change_of_version(self):
        # Every signal comes in the middle: the old version has stopped, the new one has not been recorded.
        closed = '''
import os, signal
start, first = manager.start, []
def closing(*args, **kwargs):
    if not first:
        first.append(1)
        os.kill(os.getpid(), signal.SIGHUP)
        os.kill(os.getpid(), signal.SIGINT)
    return start(*args, **kwargs)
manager.start = closing
def opened(url, show):
    recorded = manager.read(manager.STATE)[-1] == manager.read(manager.LIVE)['release']
    if show:
        with (manager.HOME / 'opened').open('a') as log:
            log.write(str(recorded))
manager.maybe_open = opened
sys.argv.remove('--no-open')
'''
        self.check_restored(self.cli('install', setup=closed))
        self.studio.write_text(studio_script(STUB % 'new'))
        done = self.cli('install', setup=closed)
        self.assertEqual(done.returncode, 0, done.stderr)
        new = self.manager.current_release()
        self.assertEqual(self.manager.read(self.manager.STATE), [self.old, new])
        self.assertEqual(self.manager.health(self.port)['mode'], 'new')
        self.assertEqual((self.manager.HOME / 'opened').read_text(), 'True')

    def test_going_back_to_a_version_that_does_not_start(self):
        self.assertEqual(self.cli('install').returncode, 1)
        self.studio.write_text(studio_script(STUB % 'new'))
        self.assertEqual(self.cli('install').returncode, 0)
        new = self.manager.current_release()
        # The version that never ran is gone. The two that can still be used are there.
        self.assertEqual({p.name for p in self.manager.RELEASES.iterdir()}, {self.old, new})
        (self.manager.HOME / 'fail').write_text('99')
        done = self.cli('rollback')
        self.assertEqual(done.returncode, 1)
        self.assertIn('上一版本没有启动，已重新启动当前版本 ' + new, done.stderr)
        self.assertEqual(self.manager.health(self.port)['mode'], 'new')
        self.assertEqual(self.manager.read(self.manager.STATE), [self.old, new])
        (self.manager.HOME / 'fail').unlink()
        self.assertEqual(self.cli('rollback').returncode, 0)
        self.assertEqual(self.manager.read(self.manager.STATE), [self.old])
        self.assertTrue((self.manager.RELEASES / new).is_dir(), 'going back deletes nothing')

    def test_management_lock_does_not_report_running_service_as_down(self):
        with self.manager.lock('manage.lock') as acquired:
            self.assertIsNotNone(acquired)
            done = self.cli('install')
        self.assertEqual(done.returncode, 1)
        self.assertEqual(self.manager.health(self.port)['mode'], 'old')
        self.check_log('fell_back', 'lock_held')


class Files(unittest.TestCase):
    """The installation folder itself. Nothing is started here."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.temp = Path(tmp.name).resolve()
        self.m = load_manager(self.temp / 'ALuo')
        self.addCleanup(os.umask, os.umask(0o077))

    def test_a_first_install_that_was_cut_short_is_finished(self):
        m = self.m
        with patch.object(m.os, 'fsync', side_effect=OSError(28, 'full')):
            self.assertRaises(OSError, m.prepare, True)
        self.assertFalse(m.MARKER.exists())
        (m.ROOT / 'tmpcut').write_text('[')              # a kill leaves the file it was writing
        m.prepare(True)
        self.assertEqual((m.read(m.STATE), m.MARKER.is_file()), ([], True))
        m.set_root(self.temp / 'empty')
        m.ROOT.mkdir()
        m.prepare(True)
        self.assertTrue(m.MARKER.is_file())

    def test_a_folder_with_anything_else_in_it_is_left_alone(self):
        m = self.m
        for n, (name, text) in enumerate((('photo.png', 'x'), ('releases/other', 'x'), ('data-live/live.json', '{}'),
                                          ('releases.json', '["1.0-x"]'), ('tmpfolder/x', 'x'))):
            m.set_root(self.temp / str(n))
            path = m.ROOT / name
            path.parent.mkdir(parents=True)
            path.write_text(text)
            before = sorted(m.ROOT.rglob('*'))
            with self.subTest(name), self.assertRaisesRegex(m.Failure, '非受管内容'):
                m.prepare(True)
            self.assertEqual((sorted(m.ROOT.rglob('*')), path.read_text()), (before, text))

    def test_a_damaged_copy_is_replaced_unless_it_runs(self):
        m, source = self.m, fake_tree(self.temp / 'source')
        m.prepare(True)
        name = m.fingerprint(source)
        with patch.object(m.os, 'fsync', wraps=os.fsync) as sync:
            release = m.stage(name, source)
        self.assertGreaterEqual(sync.call_count, len(m.contents(source)))
        for damage in (b'', bytes(20)):
            (release / 'luo/live.py').write_bytes(damage)
            m.stage(name, source)
            self.assertEqual((release / 'luo/live.py').read_text(), 'VALUE = 1\n')
        self.assertEqual([p.name for p in m.RELEASES.iterdir()], [name])
        (release / 'luo/live.py').write_bytes(b'')
        m.write(m.LIVE, dict(release=name, port=2000))
        with m.lock('server.lock'):
            self.assertRaises(m.Failure, m.stage, name, source)
        self.assertEqual((release / 'luo/live.py').read_bytes(), b'')

    def test_only_versions_no_record_names_are_removed(self):
        m = self.m
        m.prepare(True)
        first, second, live, waiting, supervisor, unused = ('1.0-' + c * 20 for c in 'abcdef')
        legacy = '0.5-' + 'a' * 20
        everything = {first, second, live, waiting, supervisor, unused, legacy, 'tmpcut', 'notes'}
        for name in everything:
            (m.RELEASES / name / 'luo').mkdir(parents=True)
        (m.ROOT / 'aluo-trial-cut/tree').mkdir(parents=True)
        self.enterContext(patch.object(m, 'SOURCE', m.RELEASES / supervisor))
        names = lambda: {p.name for p in m.RELEASES.iterdir()}
        m.write(m.LIVE, dict(release=live, port=2000))
        m.write(m.STATE, [first, second])
        for path, text in ((m.PENDING, '{'), (m.STATE, '{'), (m.LIVE, '{')):   # in doubt, nothing goes
            before = path.read_bytes() if path.exists() else None
            path.write_text(text)
            m.prune()
            self.assertEqual(names(), everything)
            path.unlink() if before is None else path.write_bytes(before)
        m.write(m.PENDING, dict(from_release=second, to_release=waiting))
        m.prune(unused)
        self.assertEqual(names(), everything - {'tmpcut'})
        m.prune()
        self.assertEqual(names(), everything - {'tmpcut', unused})
        self.assertFalse(list(m.ROOT.glob('aluo-trial-*')))

    def test_a_way_back_that_was_not_recorded_is_kept_open(self):
        m = self.m
        m.prepare(True)
        old, new = '1.0-' + 'a' * 20, '1.0-' + 'b' * 20
        trial = dict(from_release=old, to_release=new, patch_id='p1')
        m.write(m.STATE, [old, new])
        m.write(m.PENDING, trial)
        info = dict(release=new, port=2000)
        with m.lock('manage.lock'):
            m.retreat(info, trial, 'fixture', lambda: True)
        self.assertEqual((info['release'], m.read(m.STATE), m.pending()), (old, [old, new], trial))
        m.retreat(info, trial, 'fixture', lambda: False)
        self.assertEqual((m.read(m.STATE), m.pending(), m.read(m.RESULT)['outcome']), ([old], None, 'rolled_back'))
