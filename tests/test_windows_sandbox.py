"""Windows native smoke tests using only disposable files and processes."""
from pathlib import Path
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from windows.sandbox import AppContainer


@unittest.skipUnless(sys.platform == 'win32', 'requires native Windows AppContainer')
class NativeIsolation(unittest.TestCase):
    def setUp(self):
        stage = tempfile.TemporaryDirectory()
        self.addCleanup(stage.cleanup)
        self.root = Path(stage.name)
        self.work = self.root / 'work'
        self.work.mkdir()
        self.system32 = Path(os.environ['SystemRoot']) / 'System32'
        self.container = self.enterContext(AppContainer())
        sid = self.container.sid_string()
        subprocess.run(
            [str(self.system32 / 'icacls.exe'), str(self.work), '/grant', f'*{sid}:(OI)(CI)M'],
            capture_output=True, check=True,
        )

    def test_scoped_files_and_environment(self):
        private = self.root / 'private.txt'
        private.write_text('private fixture', encoding='ascii')
        (self.work / 'public.txt').write_text('shared fixture', encoding='ascii')
        cmd = self.system32 / 'cmd.exe'
        batch = self.work / 'probe.cmd'
        batch.write_text(
            '@echo off\n'
            'if defined DA_FEI_YU_PRIVATE_PROBE exit /b 1\n'
            'type public.txt > result.txt || exit /b 2\n'
            'type ..\\private.txt > leaked.txt 2>nul && exit /b 3\n'
            '(echo modified)>..\\private.txt 2>nul && exit /b 4\n'
            'exit /b 0\n',
            encoding='ascii',
        )
        with patch.dict(os.environ, {'DA_FEI_YU_PRIVATE_PROBE': 'private fixture'}):
            self.assertEqual(self.container.run(cmd, ['/d', '/c', 'probe.cmd'], directory=self.work), 0)
        self.assertEqual((self.work / 'result.txt').read_text(encoding='ascii'), 'shared fixture')
        self.assertEqual(private.read_text(encoding='ascii'), 'private fixture')

    def test_loopback_is_blocked(self):
        # Copy the interpreter to the granted directory. Leave the runner's
        # Python installation and its ACLs untouched.
        python = self.work / 'runtime'
        source = Path(sys.executable).parent
        shutil.copytree(source / 'DLLs', python / 'DLLs')
        shutil.copytree(source / 'Lib', python / 'Lib', ignore=shutil.ignore_patterns('site-packages', '__pycache__'))
        for path in source.iterdir():
            if path.suffix.lower() == '.dll' or path.name == 'python.exe':
                shutil.copy2(path, python / path.name)
        with socket.socket() as listener:
            listener.bind(('127.0.0.1', 0))
            listener.listen()
            port = listener.getsockname()[1]
            executable = python / 'python.exe'
            probe = (
                'import socket, sys\n'
                'try:\n'
                '    with socket.create_connection(("127.0.0.1", int(sys.argv[1])), timeout=2):\n'
                '        pass\n'
                'except OSError:\n'
                '    sys.exit(0)\n'
                'sys.exit(1)\n'
            )
            args = ['-I', '-S', '-B', '-c', probe, str(port)]
            # A real listener must be reachable from the unrestricted parent.
            self.assertEqual(subprocess.run([str(executable), *args], timeout=10).returncode, 1)
            self.assertEqual(self.container.run(executable, args, directory=self.work), 0)
