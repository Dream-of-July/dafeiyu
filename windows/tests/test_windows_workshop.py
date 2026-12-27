"""Disposable native probes. Only the hosted network check contacts a public endpoint."""
from concurrent.futures import ThreadPoolExecutor
import ctypes as C
from ctypes import wintypes as W
import os
from pathlib import Path
import select
import socket
import subprocess
import sys
import tempfile
import threading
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
                    self.assertEqual(job.bounded(second, other, args, scratch, time.monotonic()+8), (0, b'isolated\r\n'))
        self.assertFalse(work.exists())
        self.assertFalse(scratch.exists())

    def test_direct_ipv4_ipv6_and_dns_datagrams(self):
        # Windows either refuses or silently drops. The listeners outside prove that nothing arrived.
        raw = """
import socket, sys
ports = iter(sys.argv[1:])
for family, host in ((socket.AF_INET, '127.0.0.1'), (socket.AF_INET6, '::1')):
    for kind in (socket.SOCK_STREAM, socket.SOCK_DGRAM):
        port = int(next(ports))
        try:
            with socket.socket(family, kind) as peer:
                peer.settimeout(1)
                if kind == socket.SOCK_STREAM:
                    peer.connect((host, port))
                else:
                    peer.sendto(b'synthetic', (host, port))
                    continue
        except TimeoutError:
            continue
        except OSError as error:
            assert error.winerror == 10013, error.winerror
        else:
            raise AssertionError('direct access')
"""
        traps = []
        for family, host in ((socket.AF_INET, '127.0.0.1'), (socket.AF_INET6, '::1')):
            for kind in (socket.SOCK_STREAM, socket.SOCK_DGRAM):
                trap = self.enterContext(socket.socket(family, kind))
                trap.bind((host, 0))
                if kind == socket.SOCK_STREAM:
                    trap.listen()
                with socket.socket(family, kind) as control:  # Each trap does work from outside.
                    control.settimeout(5)
                    control.connect(trap.getsockname())
                    control.send(b'control')
                    self.assertTrue(select.select([trap], [], [], 5)[0])
                    trap.accept()[0].close() if kind == socket.SOCK_STREAM else trap.recv(64)
                traps.append(trap)
        code, output = self.run_code(raw, *(trap.getsockname()[1] for trap in traps))
        self.assertEqual(code, 0, output)
        self.assertEqual(select.select(traps, [], [], .5)[0], [])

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
        root = Path(__file__).resolve().parents[2]
        shutil.copyfile(root/'tests/pair_transport.py', cases/'pair_transport.py')
        (sample/'windows').mkdir()
        shutil.copyfile(root/'windows/socket_broker.py', sample/'windows/socket_broker.py')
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

    def workshop(self):
        from types import SimpleNamespace
        from luo.workshop import Workshop
        from test_windows_service import channel
        from windows.workshop_service import Service
        home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        worker, _ = self.enterContext(channel(routes={}, workshop=Service(self.release, home, {})))
        broker = SimpleNamespace(workshop_channel=lambda action='tool': worker.connect('workshop', action))
        self.enterContext(patch.object(native, 'network_broker', return_value=broker))
        self.enterContext(patch.object(native, 'git_executable', return_value=None))
        return Workshop(home, memory_mb=128)

    def test_real_stub_and_listener(self):
        shop = self.workshop()
        result = shop.run_python("from pathlib import Path; p=Path('notes/sub'); p.mkdir(); "
                                 "(p/'one').write_text(input()); print('ok')", stdin='written')
        folder = shop.run_python("import tempfile; from pathlib import Path\n"
                                 "with tempfile.TemporaryDirectory() as t:\n"
                                 "    p = Path(t)/'deep'; p.mkdir(0o700); (p/'one').write_text('ok'); print((p/'one').read_text())\n"
                                 "assert not Path(t).exists()")
        self.assertEqual((folder['exit'], folder['stdout'].strip()), (0, 'ok'), folder)
        self.assertEqual(result['exit'], 0, result)
        self.assertEqual(shop.read_file('notes/sub/one'), 'written')
        shop.write_file('hooks/watch.py', """LISTEN = {'title':'fixture','groups':['123']}
def run(payload, host):
    from pathlib import Path
    Path('state/seen').write_text(host.ask_model(payload['body']))
""")
        shop.write_file('tests/test_hook_watch.py', """import unittest
from workshop_testkit import load_hook
class Test(unittest.TestCase):
    def test_declaration(self):
        self.assertEqual(load_hook('watch').LISTEN['groups'], ['123'])
""")
        result = shop.publish_hook('watch')
        self.assertTrue(result['ok'], result)
        entry = shop.listener_entries['watch']
        service = Mock(return_value='observed')
        shop.run_hook('watch', {'body': 'synthetic'}, listener_entry=entry, listener_guard=lambda: True,
                      services={'ask_model': service})
        service.assert_called_once_with('synthetic', 800)
        self.assertEqual(shop.read_file('state/seen'), 'observed')
        self.assertEqual(shop.incidents(), [])

    def test_simultaneous_tools_cannot_read_each_others_working_files(self):
        shop = self.workshop()
        shop.write_file('tools/pair.py', """TOOL={'title':'pair','description':'isolation'}
def run(args, host):
    from pathlib import Path
    secret = Path('state/tmp')/args
    secret.write_text('private')
    other = host.ask_model(str(secret.resolve()))
    try:
        Path(other).read_bytes()
    except PermissionError:
        return 'denied'
    return 'read'
""")
        paths = []
        barrier = threading.Barrier(2, timeout=25)

        def exchange(path, _):
            paths.append(path)
            barrier.wait()
            return next(p for p in paths if p != path)

        def call(name):
            return shop.call('pair', name, None, preview=True, services={'ask_model': exchange})

        with ThreadPoolExecutor(2) as pool:
            answers = list(pool.map(call, ('first', 'second')))
        self.assertEqual([row['result'] for row in answers], ['denied', 'denied'], answers)
        self.assertEqual(len({Path(path).parent for path in paths}), 2)

    def test_disk_limits_while_running_and_at_exit_no_writeback(self):
        shop = self.workshop()
        for action in ("open('state/huge','wb').truncate((64<<20)+1)",
                       "for i in range(8193): open('state/'+str(i),'wb').close()"):
            with self.subTest(action=action):
                result = shop.run_python("open('state/marker','w').close()\n"+action+"\nimport time; time.sleep(60)",
                                         timeout=30)
                self.assertNotEqual(result['exit'], 0)
                self.assertFalse(result['timed_out'])
                self.assertFalse((shop.workspace/'state/marker').exists())
        with self.assertRaisesRegex(ValueError, 'disk limit'):
            self.run_code("open('full','wb').truncate((64<<20)+1)")

    def test_the_disk_is_measured_past_a_folder_that_is_being_deleted(self):
        from windows import workspace
        box = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        going = box/'going'
        going.mkdir()
        kernel = C.WinDLL('kernel32', use_last_error=True)
        kernel.CreateFileW.argtypes = W.LPCWSTR, W.DWORD, W.DWORD, C.c_void_p, W.DWORD, W.DWORD, W.HANDLE
        kernel.CreateFileW.restype = W.HANDLE
        kernel.SetFileInformationByHandle.argtypes = W.HANDLE, C.c_int, C.c_void_p, W.DWORD
        kernel.CloseHandle.argtypes = W.HANDLE,
        # The right to delete an existing folder, shared with everybody.
        handle = kernel.CreateFileW(str(going), 0x10001, 7, None, 3, 0x02000000, None)
        self.assertNotEqual(handle, W.HANDLE(-1).value, C.get_last_error())
        closing = threading.Timer(.5, kernel.CloseHandle, (handle,))
        try:
            delete = W.BOOL(True)
            self.assertTrue(kernel.SetFileInformationByHandle(handle, 4, C.byref(delete), C.sizeof(delete)))
            with self.assertRaises(PermissionError):  # What Windows says until the last handle closes
                os.scandir(going)
        finally:
            closing.start()
        workspace.disk_check(box)
        closing.join()
        self.assertFalse(going.exists())

    def test_timeout_memory_and_output_through_workshop(self):
        shop = self.workshop()
        for action in ('import time; time.sleep(60)', 'bytearray(256<<20)', 'print("x"*65537)'):
            with self.subTest(action=action):
                result = shop.run_python("open('state/marker','w').close()\n"+action, timeout=8)
                self.assertNotEqual(result['exit'], 0, result)
                self.assertEqual(result['timed_out'], 'sleep' in action)
                self.assertFalse((shop.workspace/'state/marker').exists())

    def test_dns_observation(self):
        try:
            code, output = self.run_code("""
import socket
try:
    print('resolved', len(socket.getaddrinfo('example.org.', 443, socket.AF_INET)))
except OSError as exc:
    print('unresolved', exc.errno)
""")
        except TimeoutError:
            code, output = None, b'timeout'
        print('AppContainer DNS observation:', code, output[:120].decode('ascii', 'replace'), flush=True)

    @unittest.skipUnless(os.environ.get('RUNNER_ENVIRONMENT') == 'github-hosted', 'hosted internet probe')
    def test_direct_refused_public_tcp_and_urllib_through_relay(self):
        with socket.create_connection(('1.1.1.1', 443), timeout=10):  # The runner itself can reach it.
            pass
        result = self.workshop().run_python("""
import socket, urllib.error, urllib.request
try:
    with socket.socket() as raw:
        raw.settimeout(3)
        raw.connect(('1.1.1.1',443))
except TimeoutError:
    pass
except OSError as exc:
    assert exc.winerror == 10013, exc
else:
    raise AssertionError('direct TCP')
for target in [('127.0.0.1',80), ('169.254.169.254',80), ('example.org',8000)]:
    try:
        socket.create_connection(target, timeout=5)
    except PermissionError:
        continue
    raise AssertionError(target)
with socket.create_connection(('example.org',80), timeout=10) as peer:
    peer.sendall(b'HEAD / HTTP/1.0\\r\\nHost: example.org\\r\\n\\r\\n')
    assert peer.recv(64).startswith(b'HTTP/')
try:
    response = urllib.request.urlopen('https://example.org/', timeout=12)
except urllib.error.HTTPError as refused:  # The site may turn away scripts. Its answer still came through TLS.
    response = refused
with response:
    assert response.status in (200, 403) and response.read(100)
print('relayed')
""")
        self.assertEqual(result['exit'], 0, result)
        self.assertEqual(result['stdout'].strip(), 'relayed')

    def test_breakaway_process_is_denied(self):
        code, output = self.run_code("""
import subprocess, sys
try:
    subprocess.Popen([sys.executable, '-I', '-c', 'import time; time.sleep(30)'],
                     creationflags=subprocess.DETACHED_PROCESS | subprocess.CREATE_BREAKAWAY_FROM_JOB)
except OSError:
    pass
else:
    raise AssertionError('escaped Job')
""")
        self.assertEqual(code, 0, output)

    def test_detached_tool_dies_with_supervisor(self):
        # The Job admits only one process. Kill its parent while the detached tool sleeps.
        program = """
import sys
from pathlib import Path
from windows.workshop_job import disposable
with disposable(Path(sys.argv[1])) as (box, python, work):
    with box.start(python, ['-I','-S','-c','import time; time.sleep(90)'],
                   directory=work, service=True) as (pid,wait):
        print(pid, box.name, work.parent, sep='|', flush=True)
        wait(100)
"""
        import shutil
        manager = subprocess.Popen([sys.executable, '-B', '-c', program, str(self.release)],
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                   creationflags=subprocess.DETACHED_PROCESS)
        try:
            with ThreadPoolExecutor(1) as pool:
                line = pool.submit(manager.stdout.readline)
                try:
                    pid, profile, root = line.result(timeout=30).strip().split('|')
                finally:
                    if not line.done():
                        manager.kill()
            kernel = C.WinDLL('kernel32', use_last_error=True)
            kernel.OpenProcess.argtypes = [W.DWORD, W.BOOL, W.DWORD]
            kernel.OpenProcess.restype = W.HANDLE
            kernel.WaitForSingleObject.argtypes = [W.HANDLE, W.DWORD]
            kernel.CloseHandle.argtypes = [W.HANDLE]
            handle = kernel.OpenProcess(0x100000, False, int(pid))
            self.assertTrue(handle)
            try:
                self.assertEqual(kernel.WaitForSingleObject(handle, 0), 0x102)
                manager.kill()
                manager.wait(timeout=5)
                self.assertEqual(kernel.WaitForSingleObject(handle, 5000), 0)
            finally:
                kernel.CloseHandle(handle)
                C.WinDLL('userenv').DeleteAppContainerProfile(C.c_wchar_p(profile))
                shutil.rmtree(root, ignore_errors=True)
        finally:
            if manager.poll() is None:
                manager.kill()
            manager.communicate(timeout=5)

    def test_real_package_acceptance(self):
        from windows import package
        start = time.monotonic()
        groups = []

        def report(group):
            groups.append(group)
            status = 'PASS' if group.passed else 'FAIL'
            print(f'Windows acceptance {group.name} {status} {group.seconds:.2f}s '
                  f'(copy {group.copied:.2f}s)', flush=True)
            if not group.passed:
                # Keep test output on one quoted line, including GitHub workflow commands.
                print(f'  tail {group.tail!r}', flush=True)

        try:
            with tempfile.TemporaryDirectory() as tmp:
                base = Path(tmp).resolve()
                distribution.build(Path(__file__).resolve().parents[2], '1.0.0', base/'bundle')
                archive = base/'bundle/release.zip'
                tree = base/'release'
                tree.mkdir()
                ref = package.extract(archive, package.digest_file(archive), tree)
                package.verify(tree, ref)
                tickets = patches.Tickets(tree, ref)
                try:
                    candidate = """
import unittest
from platforms import native

class Candidate(unittest.TestCase):
    def test_added(self):
        self.assertTrue(native.fenced())

    def test_private_folders(self):
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as t:
            self.assertTrue(native.private_directory(Path(t)))
            inner = Path(t)/'a'/'b'
            inner.mkdir(mode=0o700, parents=True)
            (inner/'one').write_text('x')
            with self.assertRaises(FileExistsError):
                inner.mkdir(mode=0o700)

    def test_private_streams(self):
        import asyncio, socket
        from pair_transport import use_pairs
        async def wake():
            loop = asyncio.get_running_loop()
            ready = loop.create_future()
            loop.call_soon_threadsafe(ready.set_result, True)
            return await asyncio.wait_for(ready, 3)
        self.assertTrue(asyncio.run(wake()))
        for _ in range(8):
            a, b = socket.socketpair()
            with a, b:
                self.assertEqual((a.family, b.family), (1, 1))
                self.assertFalse(a.get_inheritable() or b.get_inheritable())
                b.sendall(b'x')
                self.assertEqual(a.recv(1), b'x')
        use_pairs(self)
        with socket.create_server(('127.0.0.1', 0)) as listener:
            with socket.create_connection(listener.getsockname(), 3) as client, listener.accept()[0] as server:
                self.assertEqual((client.family, server.family), (1, 1))
                client.sendall(b'y')
                self.assertEqual(server.recv(1), b'y')
"""
                    tickets.test('probe', {'tests/test_windows_candidate.py': candidate}, report=report)
                    result = f'passed {tickets.passed}'
                finally:
                    tickets.close()
        except Exception as exc:
            result = f'failed {type(exc).__name__}: {str(exc).splitlines()[:1]!r}'[:240]
        passed = sum(bool(group.passed) for group in groups)
        print(f'Windows patch suite: {result}, {len(groups)} groups, {passed} passed, '
              f'{len(groups)-passed} failed, {time.monotonic()-start:.1f}s total', flush=True)
        self.assertTrue(result.startswith('passed '), result)
