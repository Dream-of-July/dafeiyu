"""Verify native access controls while preserving POSIX permission assertions."""
import os
from pathlib import Path
import stat
import subprocess
import sys

from platforms import native


def assert_private_file(test, path):
    path = Path(path)
    if sys.platform == 'win32':
        test.assertTrue(native.private_path(path), f'{path.name} is not owner-only')
    else:
        test.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)


def set_shared_read(path, shared):
    if sys.platform == 'win32':
        command = Path(os.environ['SystemRoot']) / 'System32/icacls.exe'
        args = ['/grant', '*S-1-1-0:(R)'] if shared else ['/remove:g', '*S-1-1-0']
        subprocess.run([str(command), str(path), *args], check=True, capture_output=True)
    else:
        path.chmod(0o644 if shared else 0o600)
