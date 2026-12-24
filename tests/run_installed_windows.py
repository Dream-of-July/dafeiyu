"""Verify an installed Windows release in a disposable, capability-free AppContainer."""
from pathlib import Path
import sys
import tempfile

if __name__ == '__main__':
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from platforms import native
from windows import lifecycle, package
from windows.sandbox import AppContainer
from windows.supervisor import grant_read


_VERIFY = """
from pathlib import Path
import sys
import unittest
from zoneinfo import reset_tzpath

root, tests = Path(sys.argv[1]), sys.argv[2:]
sys.path.insert(0, str(root))
from platforms import native
if not native.fenced() or (root / '.git').exists():
    raise PermissionError('the installed tests require AppContainer and a release without a checkout')
native.set_sandbox_roots(root, Path.cwd())
reset_tzpath([str(root / 'runtime' / 'tzdb')])
sys.path.insert(0, str(root / 'tests'))
suite = unittest.defaultTestLoader.loadTestsFromNames(tests)
result = unittest.TextTestRunner(verbosity=1).run(suite)
raise SystemExit(not result.wasSuccessful() or result.testsRun < len(tests))
"""


def verify_installation(installation):
    # Use the same selected and integrity-checked path as the real supervisor.
    with lifecycle.locked(installation.runtime):
        release = installation._release(installation._state()['active'])
        with (tempfile.TemporaryDirectory(prefix='dafeiyu-verify-') as folder,
              AppContainer() as container, tempfile.TemporaryFile() as log):
            sid = container.sid_string()
            grant_read(release, sid)
            scratch = Path(folder) / 'work'
            native.private_mkdir(scratch, app_sid=sid)
            with tempfile.TemporaryFile() as empty, native.directory(release), native.directory(scratch):
                code = container.run(release / 'runtime' / 'python.exe',
                                     ['-I', '-S', '-B', '-X', 'utf8', '-c', _VERIFY,
                                      str(release), *package.INSTALLED_TESTS],
                                     directory=scratch, timeout=30, stdio=(empty, log, log),
                                     service=True)  # The app's own limits. A tool may use only 2 seconds of CPU.
            log.seek(0)
            return code, log.read(65536).decode('utf-8', 'replace')


if __name__ == '__main__':
    if len(sys.argv) != 2:
        raise SystemExit('usage: run_installed_windows.py INSTALLATION_DIRECTORY')
    code, result = verify_installation(lifecycle.Installation(sys.argv[1]))
    print(result, end='')
    raise SystemExit(code != 0)
