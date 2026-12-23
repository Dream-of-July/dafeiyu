"""The same data guards around real files on each native platform."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from luo import selfupdate
from platforms import native
from platforms.base import atomic_write


class PlatformFiles(unittest.TestCase):
    def test_checked_directory_and_binary_replacement(self):
        with tempfile.TemporaryDirectory() as temporary:
            folder = Path(temporary) / 'private'
            native.private_mkdir(folder)
            with native.directory(folder) as parent:
                self.assertTrue(native.private_directory(folder, handle=parent))
                atomic_write(native, 'fixture', b'\x00\x1a\r\n', parent=parent)
                fd = native.open_file('fixture', parent=parent)
                with os.fdopen(fd, 'rb') as file:
                    self.assertTrue(native.private_file(fd, exact=0o600))
                    self.assertEqual(file.read(), b'\x00\x1a\r\n')
                    self.assertEqual(native.private_stat(parent, 'fixture', exact=0o600).st_size, 4)
                def reject():
                    raise ValueError('stale binding')
                with self.assertRaisesRegex(ValueError, 'stale binding'):
                    atomic_write(native, 'fixture', b'replacement', parent=parent, before_replace=reject)
            self.assertEqual((folder / 'fixture').read_bytes(), b'\x00\x1a\r\n')
            self.assertEqual(list(folder.iterdir()), [folder / 'fixture'])

    def test_installer_only_paths(self):
        with tempfile.TemporaryDirectory() as folder:
            for path in ('platforms/windows.py', 'Windows/sandbox.py', 'luo/tool_runtime.py'):
                self.assertTrue(selfupdate.is_protected(path, exists=False))
                self.assertTrue(selfupdate.refusal(path, 'fixture', folder))

    @unittest.skipUnless(sys.platform == 'win32', 'requires native Windows ACLs and junctions')
    def test_windows_rejects_a_shared_acl_and_a_junction(self):
        with tempfile.TemporaryDirectory() as temporary:
            folder = Path(temporary) / 'private'
            native.private_mkdir(folder)
            file = folder / 'fixture'
            atomic_write(native, file, b'fixture')
            self.assertTrue(native.private_path(file))
            system = Path(os.environ['SystemRoot']) / 'System32'
            subprocess.run([str(system / 'icacls.exe'), str(file), '/grant', '*S-1-1-0:(R)'],
                           check=True, capture_output=True)
            self.assertFalse(native.private_path(file))
            target = folder / 'target'
            target.mkdir()
            link = folder / 'junction'
            subprocess.run([str(system / 'cmd.exe'), '/d', '/c', 'mklink', '/j', str(link), str(target)],
                           check=True, capture_output=True)
            try:
                with self.assertRaises(ValueError), native.directory(link):
                    self.fail('a junction was opened as a private directory')
                with self.assertRaises(ValueError):
                    native.open_file(link / 'anything')
            finally:
                link.rmdir()
