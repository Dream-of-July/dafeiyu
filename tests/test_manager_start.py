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
