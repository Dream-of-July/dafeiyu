"""Windows native smoke tests using only disposable files and processes."""
from pathlib import Path
import os
import base64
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

    def test_supervisor_streams_work_without_loopback_access(self):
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

        # Only the three declared handles cross the boundary. The worker writes
        # a response to the supervisor without receiving socket capabilities.
        read_request, write_request = os.pipe()
        read_response, write_response = os.pipe()
        with os.fdopen(write_request, 'wb') as sender:
            sender.write(b'fixture request\n')
        with (
            os.fdopen(read_request, 'rb') as request,
            os.fdopen(read_response, 'rb') as receiver,
            tempfile.TemporaryFile() as errors,
        ):
            with os.fdopen(write_response, 'wb') as response:
                code = self.container.run(
                    executable, ['-I', '-S', '-B', '-c',
                                 'import sys; sys.stdout.buffer.write(sys.stdin.buffer.readline().upper())'],
                    directory=self.work, stdio=(request, response, errors),
                )
            errors.seek(0)
            self.assertEqual(code, 0, errors.read().decode('utf-8', errors='replace'))
            self.assertEqual(receiver.read(), b'FIXTURE REQUEST\n')

        with self.assertRaises(subprocess.TimeoutExpired):
            self.container.run(executable, ['-I', '-S', '-B', '-c', 'import time; time.sleep(30)'],
                               directory=self.work, timeout=2)

        # The host can hand off one already connected socket. The sandbox
        # still cannot create a direct connection to the loopback listener.
        probe = (
            'import base64, socket, sys\n'
            'with socket.fromshare(base64.b64decode(sys.stdin.buffer.readline())) as peer:\n'
            '    peer.settimeout(2)\n'
            '    peer.sendall(b"fixture request")\n'
            '    sys.stdout.buffer.write(peer.recv(64))\n'
        )
        read_shared, write_shared = os.pipe()
        with (
            socket.create_server(('127.0.0.1', 0)) as listener,
            socket.create_connection(listener.getsockname(), timeout=3) as approved,
            listener.accept()[0] as peer,
            os.fdopen(read_shared, 'rb') as request,
            os.fdopen(write_shared, 'wb') as sender,
            tempfile.TemporaryFile() as response,
            tempfile.TemporaryFile() as errors,
        ):
            peer.settimeout(4)
            with self.container.start(
                executable, ['-I', '-S', '-B', '-c', probe], directory=self.work,
                stdio=(request, response, errors),
            ) as (pid, wait):
                sender.write(base64.b64encode(approved.share(pid)) + b'\n')
                sender.flush()
                self.assertEqual(peer.makefile('rb', buffering=0).read(15), b'fixture request')
                peer.sendall(b'fixture reply')
                code = wait(5)
            errors.seek(0)
            self.assertEqual(code, 0, errors.read().decode('utf-8', errors='replace'))
            response.seek(0)
            self.assertEqual(response.read(), b'fixture reply')
