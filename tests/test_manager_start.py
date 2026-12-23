"""Exercise the real release and CLI using only a fresh, offline home."""
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

from test_selfupdate import APP, SLOW, fence, STUB, fake_tree, free_port, load_manager


@unittest.skipUnless(fence.check() and (APP / 'mac/aluoctl').is_file(),
                     'needs a source checkout, caffeinate and ps')
class KeepAwake(unittest.TestCase):
    """The functions of aluoctl with a fast clock and a workbench that is only a file."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.control = self.base / 'Library/Application Support/ALuo-control'
        self.control.mkdir(parents=True)
        self.pid = self.control / 'keep-awake.pid'
        self.up = self.base / 'up'
        self.up.touch()
        tools = self.base / 'bin'
        tools.mkdir()
        for name, body in (('curl', f'echo x >> "{self.base}/asked"; [ -e "{self.up}" ]'), ('sleep', '/bin/sleep .1')):
            (tools / name).write_text('#!/bin/sh\n' + body + '\n')
            (tools / name).chmod(0o700)
        text = (APP / 'mac/aluoctl').read_text()
        self.functions = text[text.index('\nawake_on() {'):text.index('\ncase "')]
        self.env = dict(HOME=str(self.base), AWAKE=str(self.pid), URL='http://127.0.0.1:18765/',
                        PATH=f'{tools}:/usr/bin:/bin')

    def ask(self, command):
        return subprocess.run(['/bin/zsh', '-c', self.functions + '\n' + command], env=self.env, timeout=10 * SLOW,
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0

    def checks(self, more):
        asked = self.base / 'asked'
        count = lambda: len(asked.read_text().splitlines()) if asked.exists() else 0
        goal, until = count() + more, time.monotonic() + 10 * SLOW
        while count() < goal and time.monotonic() < until:
            time.sleep(.02)
        return count() >= goal

    def start(self):
        self.assertTrue(self.ask('keep_awake'))
        pid = int(self.pid.read_text())
        def end():
            try:
                os.kill(pid, 15)
            except ProcessLookupError:
                pass
        self.addCleanup(end)
        self.assertTrue(self.checks(1))
        return pid

    def test_a_restart_does_not_end_it(self):
        pid = self.start()
        self.assertTrue(self.ask('awake_on'))
        self.assertTrue(self.ask('keep_awake'))
        self.assertEqual(int(self.pid.read_text()), pid)     # one is enough
        self.up.unlink()
        self.assertTrue(self.checks(3))
        self.up.touch()
        self.assertTrue(self.checks(3))
        self.assertTrue(self.ask('awake_on'))
        self.up.unlink()
        until = time.monotonic() + 15 * SLOW
        while self.ask('awake_on') and time.monotonic() < until:
            time.sleep(.1)
        self.assertFalse(self.ask('awake_on'))

    def test_the_number_of_another_program_is_not_hers(self):
        with subprocess.Popen(['/bin/sleep', '60']) as other:
            try:
                self.pid.write_text(f'{other.pid}\n')
                done = subprocess.run(['/bin/zsh', str(APP / 'mac/aluoctl'), 'stop'], env=dict(HOME=str(self.base)),
                                      capture_output=True, text=True, timeout=15 * SLOW)
                self.assertEqual(done.returncode, 0, done.stderr)
                self.assertFalse(self.pid.exists())
                self.pid.write_text(f'{other.pid}\n')
                self.assertNotEqual(self.start(), other.pid)
                self.assertTrue(self.ask('awake_on'))
                self.assertIsNone(other.poll())
            finally:
                other.kill()


@unittest.skipUnless(fence.check(), 'sandbox-exec cannot apply a deny profile')
class ManagerStart(unittest.TestCase):
    def open_release(self, slow=False, standin=False):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name).resolve()
        m = load_manager(base / 'root')
        mask = os.umask(0o077)
        try:
            m.prepare(install=True)
        finally:
            os.umask(mask)
        source = APP
        if standin:
            source = fake_tree(base / 'source')
            (source / 'luo/studio.py').write_text("""
import os, stat
assert os.getsid(0) == os.getsid(os.getppid())
assert os.getpgrp() == os.getpgid(os.getppid())
assert all(os.path.samestat(os.fstat(fd), os.stat(os.devnull)) for fd in (0, 1))
assert stat.S_ISREG(os.fstat(2).st_mode)
import sys
from pathlib import Path
assert 'ALUO_ROOT' not in os.environ
root = Path(sys.argv[sys.argv.index('--home') + 1]).parent
assert os.path.samestat(os.fstat(2), os.stat(root / 'serve-stderr.log'))
""" + STUB % 'good')
        if slow:
            source = base / 'source'
            for rel in m.contents(APP):
                (source / rel).parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(APP / rel, source / rel)
            path = source / 'luo/studio.py'
            # Keep the real constructor and HTTP handler. Simulate slow disk
            # work during construction and on each workshop inventory read.
            path.write_text(path.read_text().replace('            self._open()\n', '''            time.sleep(1)
            self._open()
            class SlowWorkshop:
                def list_tools(self):
                    time.sleep(.8)
                    return []
            self.workshop = SlowWorkshop()
''', 1))
        name = m.fingerprint(source)
        release = m.stage(name, source)
        m.write(m.STATE, [name])
        port = free_port()
        args = [sys.executable, '-IB', str(release / 'mac/manager.py')]
        opts = dict(cwd=release, env=dict(HOME=str(base), ALUO_ROOT=str(m.ROOT),
                    PATH=os.environ['PATH']), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.addCleanup(subprocess.run, args + ['stop'], timeout=15 * SLOW, check=True, **opts)
        began = time.monotonic()
        with subprocess.Popen(args + ['open', '--no-open', '--port', str(port)], **opts) as cli:
            try:
                if slow:
                    while time.monotonic() - began < 6 * SLOW:
                        if (m.health(port) or {}).get('starting') is True:
                            break
                        time.sleep(.05)
                    else:
                        self.fail('missing early health response')
                    self.assertEqual(m.read(m.LIVE)['phase'], 'starting')
                    self.assertIsNone(cli.poll())
                self.assertEqual(cli.wait(timeout=max(0, 8 * SLOW - (time.monotonic() - began))), 0)
            finally:
                if cli.poll() is None:
                    cli.terminate()
        self.assertEqual(m.read(m.LIVE)['phase'], 'ready')
        self.assertTrue(m.healthy(port))

    def test_open_inherits_supervisor_session_and_stdio(self):
        self.open_release(standin=True)

    def test_real_open(self):
        self.open_release()

    def test_slow_constructor_and_workshop(self):
        self.open_release(slow=True)
