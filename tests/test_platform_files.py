"""The same data guards around real files on each native platform."""
import ctypes
import importlib
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

from luo import selfupdate, studio
from platforms import native
from platforms.base import atomic_write, patiently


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

    def test_settings_reach_the_disk_before_they_replace_the_old_ones(self):
        did, sync, replace = [], os.fsync, native.replace
        with tempfile.TemporaryDirectory() as folder, \
                patch.object(os, 'fsync', side_effect=lambda fd: (did.append('sync'), sync(fd))), \
                patch.object(native, 'replace', side_effect=lambda *a, **kw: (did.append('replace'), replace(*a, **kw))):
            path = Path(folder) / 'preferences.json'
            studio.atomic(path, b'{}')
            self.assertEqual(path.read_bytes(), b'{}')
        self.assertEqual(did[:2], ['sync', 'replace'])

    def test_installer_only_paths(self):
        with tempfile.TemporaryDirectory() as folder:
            for path in ('platforms/windows.py', 'Windows/sandbox.py', 'luo/tool_runtime.py'):
                self.assertTrue(selfupdate.is_protected(path, exists=False))
                self.assertTrue(selfupdate.refusal(path, 'fixture', folder))

    @unittest.skipIf(sys.platform == 'win32', 'the native module is loaded there and has its own tests')
    def test_windows_rules_for_a_held_file_and_an_administrator(self):
        with patch.dict(sys.modules, msvcrt=Mock()), patch.object(ctypes, 'WinDLL', Mock(), create=True), \
                patch.object(ctypes, 'WINFUNCTYPE', ctypes.CFUNCTYPE, create=True):
            sys.modules.pop('platforms.windows', None)
            windows = importlib.import_module('platforms.windows')
            self.addCleanup(sys.modules.pop, 'platforms.windows', None)
        held, moved = [PermissionError(13, 'held')]*3, []

        def replace(source, target):
            if held:
                raise held.pop()
            moved.append((source, target))

        with patch.object(windows.os, 'replace', replace):
            windows.replace('new', 'old')
        self.assertEqual(moved, [('new', 'old')])

        owner = 'S-1-5-21-1'
        def security(handle, kind, what, owner, group, dacl, sacl, descriptor):
            owner._obj.value = 1
            dacl._obj.value = ctypes.addressof(empty)
            return 0

        empty = windows._Acl()
        for name, value in (('_security', security), ('_sid', lambda pointer: owner),
                            ('_identities', lambda: ('S-1-5-21-1', {'S-1-5-21-1'})), ('_local_free', Mock())):
            self.enterContext(patch.object(windows, name, value))
        self.assertTrue(windows._private_acl(0))
        owner = 'S-1-5-32-544'
        self.assertTrue(windows._private_acl(0))
        owner = 'S-1-5-21-2'
        self.assertFalse(windows._private_acl(0))

    def test_a_change_that_stays_refused_is_reported(self):
        for error, tries in ((PermissionError(13, 'held'), 2), (FileNotFoundError(2, 'gone'), 1)):
            action = Mock(side_effect=error)
            with self.assertRaises(type(error)):
                patiently(action, seconds=.05)
            self.assertEqual(action.call_count, tries)

    @unittest.skipUnless(sys.platform == 'win32', 'requires Windows share modes')
    def test_windows_replaces_a_file_as_soon_as_a_scanner_lets_go(self):
        with tempfile.TemporaryDirectory() as temporary:
            file = Path(temporary) / 'fixture'
            atomic_write(native, file, b'old')
            scanner = file.open('rb')
            release = threading.Timer(.5, scanner.close)
            release.start()
            atomic_write(native, file, b'new')
            release.join()
            self.assertEqual(file.read_bytes(), b'new')

    @unittest.skipUnless(sys.platform == 'win32', 'requires native Windows ACLs')
    def test_windows_accepts_a_file_that_belongs_to_the_administrators(self):
        with tempfile.TemporaryDirectory() as temporary:
            folder = Path(temporary) / 'private'
            native.private_mkdir(folder)
            file = folder / 'fixture'
            atomic_write(native, file, b'fixture')
            system = Path(os.environ['SystemRoot']) / 'System32'
            changed = subprocess.run([str(system / 'icacls.exe'), str(file), '/setowner', '*S-1-5-32-544'],
                                     capture_output=True)
            if changed.returncode:
                self.skipTest('this account may not hand a file to the administrators')
            self.assertTrue(native.private_path(file))

    @unittest.skipUnless(sys.platform == 'win32', 'requires Windows share modes')
    def test_windows_keeps_a_held_directory_in_place(self):
        with tempfile.TemporaryDirectory() as temporary:
            folder, moved = Path(temporary) / 'private', Path(temporary) / 'moved'
            native.private_mkdir(folder)
            with native.directory(folder) as parent:
                with self.assertRaises(PermissionError):
                    os.rename(folder, moved)
                atomic_write(native, 'fixture', b'fixture', parent=parent)
            os.rename(folder, moved)
            self.assertEqual((moved / 'fixture').read_bytes(), b'fixture')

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
