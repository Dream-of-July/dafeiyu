"""Disposable native probes. Never read a real installation or contact a public endpoint."""
import ctypes as C
from ctypes import wintypes as W
import os
from pathlib import Path
import socket
import sys
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

from platforms import native
from windows import distribution, lifecycle, patches, workshop_job as job
from windows.workshop import MAX_OUTPUT, Proxy


@unittest.skipUnless(sys.platform == 'win32', 'requires Windows AppContainer, DPAPI and Job Objects')
class NativeWorkshop(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.release = Path(cls.enterClassContext(tempfile.TemporaryDirectory())).resolve()
        distribution.copy_runtime(cls.release/'runtime')
        (cls.release/'platforms').mkdir()
        for name in ('__init__.py', 'base.py', 'windows.py'):
            rel = 'platforms/'+name
            (cls.release/rel).write_bytes((Path(__file__).resolve().parents[2]/rel).read_bytes())

    def run_code(self, source, *args, seconds=8):
        with job.disposable(self.release) as (container, python, work):
            return job.bounded(container, python, ['-I', '-S', '-B', '-c', source, *map(str, args)],
                               work, time.monotonic()+seconds, memory=128)

    def test_vault_login_chat_memory_direct_and_readonly_runtime(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        installation = lifecycle.Installation(root, create=True)
        vault = installation.vault(create=True)
        for key in ('model', 'qq'):
            vault.set(key, 'synthetic-fixture')
        vault.set_document('subscription.json', dict(access_token='synthetic-access'))
        vault.set_document('subscription-host.json', 'synthetic-host')
        chat = root/'data-live'/'chat-900.sqlite'
        studio = self.enterContext(job.AppContainer())
        native.private_mkdir(chat.parent, app_sid=studio.sid_string())
        chat.write_bytes(b'synthetic chat history')
        files = [chat, *vault.folder.glob('*.dpapi')]
        self.assertEqual(len(files), 5)
        with patch.dict(os.environ, DAFEIYU_PRIVATE_PROBE='synthetic'):
            job.probe(self.release, files)

    def test_disjoint_sid_directory_and_no_surviving_child(self):
        with job.disposable(self.release) as (first, python, work):
            sid = first.sid_string()
            secret = work/'other'
            secret.write_bytes(b'first')
            kernel = C.WinDLL('kernel32', use_last_error=True)
            kernel.OpenProcess.argtypes = [W.DWORD, W.BOOL, W.DWORD]
            kernel.OpenProcess.restype = W.HANDLE
            kernel.WaitForSingleObject.argtypes = [W.HANDLE, W.DWORD]
            kernel.WaitForSingleObject.restype = W.DWORD
            kernel.CloseHandle.argtypes = [W.HANDLE]
            with first.start(python, ['-I', '-S', '-B', '-c', 'import time; time.sleep(60)'],
                             directory=work, service=True) as (pid, wait):
                handle = kernel.OpenProcess(0x100000, False, pid)
                self.assertTrue(handle)
                self.addCleanup(kernel.CloseHandle, handle)
                self.assertEqual(kernel.WaitForSingleObject(handle, 0), 0x102)
            self.assertEqual(kernel.WaitForSingleObject(handle, 5000), 0)
            with job.disposable(self.release) as (second, other, scratch):
                self.assertNotEqual(sid, second.sid_string())
                self.assertNotEqual(work, scratch)
                args = ['-I', '-B', '-c', job._PROBE]
                with socket.create_server(('127.0.0.1', 0)) as trap:
                    args += [str(os.getpid()), str(trap.getsockname()[1]), str(secret)]
                    self.assertEqual(job.bounded(second, other, args, scratch, time.monotonic()+8)[0], 0)
        self.assertFalse(work.exists())
        self.assertFalse(scratch.exists())

    def test_direct_ipv4_ipv6_and_dns_datagrams(self):
        # A timeout or a closed peer would prove nothing. Require Winsock access denied.
        raw = """
import socket, sys
for family, host in ((socket.AF_INET, '127.0.0.1'), (socket.AF_INET6, '::1')):
    for kind in (socket.SOCK_STREAM, socket.SOCK_DGRAM):
        try:
            with socket.socket(family, kind) as peer:
                peer.settimeout(1)
                if kind == socket.SOCK_STREAM:
                    peer.connect((host, int(sys.argv[1])))
                else:
                    peer.sendto(b'synthetic', (host, 53))
        except OSError as error:
            assert error.winerror == 10013, error.winerror
        else:
            raise AssertionError('direct access')
"""
        with socket.create_server(('127.0.0.1', 0)) as trap:
            code, output = self.run_code(raw, trap.getsockname()[1])
            self.assertEqual(code, 0, output)

    def test_job_time_memory_process_and_pipe_limits(self):
        with self.assertRaises(TimeoutError):
            self.run_code('import time; time.sleep(60)', seconds=1)
        with self.assertRaises(ValueError):
            self.run_code('import sys; sys.stderr.write("x"*%d)' % (MAX_OUTPUT+1))
        code, output = self.run_code("""
import subprocess, sys
try:
    bytearray(256 << 20)
except MemoryError:
    pass
else:
    raise AssertionError('memory')
try:
    subprocess.Popen([sys.executable, '-I', '-c', 'import time; time.sleep(20)'])
except OSError:
    pass
else:
    raise AssertionError('spawned another process')
""")
        self.assertEqual(code, 0, output)

    def test_blank_python_and_node_copies_and_failing_case(self):
        import shutil
        sample = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()/'sample'
        shutil.copytree(self.release, sample)
        distribution.copy_node(sample/'runtime/node')
        cases = sample/patches.CATALOG/'tests'
        cases.mkdir(parents=True)
        (cases/'test_probe.py').write_text("""
from pathlib import Path
import os, unittest
class Probe(unittest.TestCase):
    def test_empty(self):
        self.assertFalse(Path('.git').exists())
        self.assertFalse(Path(os.environ['ALUO_ROOT']).exists())
        Path(os.environ['ALUO_ROOT']).mkdir()
""")
        node = cases/'test_probe.mjs'
        node.write_text('import fs from "node:fs"; if(fs.existsSync(process.env.ALUO_ROOT)) process.exit(1)')
        self.assertEqual(patches.run_suite(sample, lambda: False), 2)
        node.write_text('process.exit(3)')
        with self.assertRaisesRegex(ValueError, 'test_probe.mjs'):
            patches.run_suite(sample, lambda: False)

    def test_pipe_only_get_and_no_studio_service(self):
        proxy = Proxy({'example.org'}, {})
        proxy.fetch = Mock(return_value=b'page')
        with job.disposable(self.release) as (container, python, work):
            program = """
import base64, json, sys
print(json.dumps(dict(op='get', url='https://example.org/')), flush=True)
assert base64.b64decode(sys.stdin.buffer.readline()) == b'page'
"""
            args = ['-I', '-S', '-B', '-c', program]
            result = job.bounded(container, python, args, work, time.monotonic()+10, proxy=proxy)
            self.assertEqual(result, (0, b''))
            proxy.fetch.assert_called_once_with('https://example.org/')
        with job.disposable(self.release) as (container, python, work):
            args = ['-I', '-S', '-B', '-c', """print('{"op":"model"}', flush=True)"""]
            with self.assertRaises(ValueError):
                job.bounded(container, python, args, work, time.monotonic()+10, proxy=proxy)
            proxy.fetch.assert_called_once()
