"""Windows native smoke tests using only disposable files and processes."""
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from windows.sandbox import AppContainer
from windows.socket_broker import open_workbench, serve_sockets
from windows.supervisor import grant_read
from test_local_connection import websocket_read, websocket_send, websocket_upgrade


ROOT = Path(__file__).resolve().parents[1]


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

    def _python(self):
        # Copy the interpreter to the granted directory. Leave the runner's
        # Python installation and its ACLs untouched.
        python = self.work / 'runtime'
        source = Path(sys.executable).parent
        shutil.copytree(source / 'DLLs', python / 'DLLs')
        shutil.copytree(source / 'Lib', python / 'Lib', ignore=shutil.ignore_patterns('site-packages', '__pycache__'))
        for path in source.iterdir():
            if path.suffix.lower() == '.dll' or path.name == 'python.exe':
                shutil.copy2(path, python / path.name)
        return python / 'python.exe'

    def test_supervisor_streams_work_without_loopback_access(self):
        executable = self._python()
        with socket.socket() as listener:
            listener.bind(('127.0.0.1', 0))
            listener.listen()
            port = listener.getsockname()[1]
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

        # Give the child a named route over its private streams, without an
        # address or a way to open an arbitrary socket.
        shutil.copy2(ROOT / 'windows' / 'socket_broker.py', self.work)
        probe = (
            'from concurrent.futures import ThreadPoolExecutor\n'
            'import runpy, sys\n'
            'from time import sleep\n'
            'client = runpy.run_path("socket_broker.py")["SocketClient"](sys.stdout.buffer, sys.stdin.buffer)\n'
            'try:\n'
            '    client.connect("model")\n'
            'except ConnectionError:\n'
            '    pass\n'
            'else:\n'
            '    sys.exit(1)\n'
            'try:\n'
            '    client.connect("media", "127.0.0.1")\n'
            'except ConnectionError:\n'
            '    pass\n'
            'else:\n'
            '    sys.exit(2)\n'
            'with ThreadPoolExecutor(max_workers=1) as tasks:\n'
            '    http = tasks.submit(client.fetch, "page", "fixture", 4)\n'
            '    sleep(.2)\n'
            '    with client.connect("qq") as peer:\n'
            '        peer.settimeout(2)\n'
            '        peer.sendall(b"fixture request")\n'
            '        with peer.makefile("rb") as reply:\n'
            '            assert reply.read(13) == b"fixture reply"\n'
            '    assert http.result(4) == (200, "text/plain", b"approved HTTP fixture")\n'
        )
        qq_answered = threading.Event()

        def mock_http(operation, target, _timeout):
            if (operation, target) != ('page', 'fixture') or not qq_answered.wait(3):
                raise ValueError('The independent QQ route did not complete')
            return 200, 'text/plain', b'approved HTTP fixture'

        read_request, write_request = os.pipe()
        read_response, write_response = os.pipe()
        with (
            socket.create_server(('127.0.0.1', 0)) as listener,
            ThreadPoolExecutor(max_workers=1) as workers,
            os.fdopen(read_request, 'rb') as requests,
            os.fdopen(write_request, 'wb') as child_output,
            os.fdopen(read_response, 'rb') as child_input,
            os.fdopen(write_response, 'wb') as responses,
            tempfile.TemporaryFile() as errors,
        ):
            listener.settimeout(8)
            with self.container.start(
                executable, ['-I', '-S', '-B', '-c', probe], directory=self.work,
                stdio=(child_input, child_output, errors),
            ) as (pid, wait):
                child_input.close()
                child_output.close()
                broker = workers.submit(serve_sockets, requests, responses, pid, {'qq': listener.getsockname()},
                                        http=mock_http)
                with listener.accept()[0] as peer, peer.makefile('rb') as incoming:
                    peer.settimeout(4)
                    self.assertEqual(incoming.read(15), b'fixture request')
                    peer.sendall(b'fixture reply')
                    qq_answered.set()
                code = wait(5)
            broker.result(timeout=5)
            errors.seek(0)
            self.assertEqual(code, 0, errors.read().decode('utf-8', errors='replace'))

    def test_qq_model_and_workbench_use_supervisor_sockets(self):
        class Endpoint(BaseHTTPRequestHandler):
            def do_POST(self):
                if self.path != '/v1/chat/completions' or self.headers['Authorization'] != 'Bearer fixture':
                    self.send_error(400)
                    return
                self.rfile.read(int(self.headers['Content-Length']))
                answer = {'move': 'answer', 'text': 'Windows fixture'}
                wire = json.dumps({'choices': [{'message': {'content': json.dumps(answer)}}]}).encode()
                self.send_response(200)
                self.send_header('Content-Length', str(len(wire)))
                self.end_headers()
                self.wfile.write(wire)

            def log_message(self, *args):
                pass

        executable = self._python()
        shutil.copytree(ROOT / 'luo', self.work / 'luo', ignore=shutil.ignore_patterns('__pycache__'))
        shutil.copytree(ROOT / 'platforms', self.work / 'platforms', ignore=shutil.ignore_patterns('__pycache__'))
        shutil.copy2(ROOT / 'windows' / 'socket_broker.py', self.work)
        code = (
            'from http.server import BaseHTTPRequestHandler\n'
            'from queue import Queue\n'
            'import runpy, sqlite3, sys, threading, time\n'
            'sys.path.insert(0, ".")\n'
            'from pathlib import Path\n'
            'from platforms import native\n'
            'native.set_sandbox_roots(Path.cwd())\n'
            'from luo import model, onebot\n'
            'from luo.loopback import ThreadingHTTPServer\n'
            'client = runpy.run_path("socket_broker.py")["SocketClient"](sys.stdout.buffer, sys.stdin.buffer)\n'
            'env = {"LUO_BASE_URL": sys.argv[1], "LUO_MODEL": "fixture", "LUO_API_KEY": "fixture"}\n'
            'events, halt = Queue(), threading.Event()\n'
            'qq = onebot.OneBot(sys.argv[2], "fixture-qq", "900", {"10"}, events.put, halt, lambda _: None, '
            'connect=client.connector("qq"))\n'
            'qq._refresh_qq_faces = lambda: None\n'
            'thread = threading.Thread(target=qq.run, daemon=True)\n'
            'thread.start()\n'
            'try:\n'
            '    event = events.get(timeout=5)\n'
            '    with sqlite3.connect(":memory:") as db:\n'
            '        planner = model.Model(db, env=env, connect=client.connector("model"))\n'
            '        answer = planner.generate("fixture", {"text": event["message"]}, [], int(time.time()))\n'
            '    assert qq.send(event["group_id"], answer["text"], lambda: True) == ("sent", "56")\n'
            'finally:\n'
            '    halt.set()\n'
            '    thread.join(2)\n'
            'class Handler(BaseHTTPRequestHandler):\n'
            '    def do_GET(self):\n'
            '        self.send_response(200)\n'
            '        self.end_headers()\n'
            '        self.wfile.write(b"Windows workbench fixture")\n'
            'with ThreadingHTTPServer.from_listener(client.connect("workbench"), Handler) as workbench:\n'
            '    workbench.daemon_threads = False\n'
            '    workbench.timeout = 5\n'
            '    workbench.handle_request()\n'
        )
        read_request, write_request = os.pipe()
        read_response, write_response = os.pipe()
        with (
            ThreadingHTTPServer(('127.0.0.1', 0), Endpoint) as endpoint,
            socket.create_server(('127.0.0.1', 0)) as qq,
            open_workbench(0) as workbench,
            ThreadPoolExecutor(max_workers=2) as workers,
            os.fdopen(read_request, 'rb') as requests,
            os.fdopen(write_request, 'wb') as child_output,
            os.fdopen(read_response, 'rb') as child_input,
            os.fdopen(write_response, 'wb') as responses,
            tempfile.TemporaryFile() as errors,
        ):
            endpoint_worker = workers.submit(endpoint.serve_forever)
            try:
                base = f'http://127.0.0.1:{endpoint.server_port}/v1'
                qq.settimeout(8)
                address = f'ws://127.0.0.1:{qq.getsockname()[1]}/'
                workbench_address = workbench.getsockname()
                with socket.socket() as duplicate:
                    duplicate.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                    with self.assertRaises(OSError):
                        duplicate.bind(workbench_address)
                with self.container.start(
                    executable, ['-I', '-S', '-B', '-c', code, base, address], directory=self.work,
                    stdio=(child_input, child_output, errors),
                ) as (pid, wait):
                    child_input.close()
                    child_output.close()
                    broker = workers.submit(serve_sockets, requests, responses, pid,
                                            {'model': endpoint.server_address, 'qq': qq.getsockname()},
                                            listener=workbench)
                    with qq.accept()[0] as peer, peer.makefile('rb') as stream:
                        peer.settimeout(8)
                        self.assertEqual(websocket_upgrade(peer, stream)['authorization'], 'Bearer fixture-qq')
                        login = websocket_read(stream)
                        self.assertEqual(login['action'], 'get_login_info')
                        websocket_send(peer, dict(status='ok', retcode=0, echo=login['echo'], data={'user_id': 900}))
                        websocket_send(peer, dict(
                            post_type='message', message_type='group', self_id=900, group_id=10,
                            user_id=101, message_id=55, time=int(time.time()), message='Windows fixture',
                        ))
                        sent = websocket_read(stream)
                        self.assertEqual(sent['action'], 'send_group_msg')
                        self.assertEqual(sent['params']['message'], [{'type': 'text', 'data': {'text': 'Windows fixture'}}])
                        websocket_send(peer, dict(status='ok', retcode=0, echo=sent['echo'], data={'message_id': 56}))
                    console = HTTPConnection(*workbench_address, timeout=6)
                    try:
                        console.request('GET', '/')
                        response = console.getresponse()
                        self.assertEqual(response.status, 200)
                        self.assertEqual(response.read(), b'Windows workbench fixture')
                    finally:
                        console.close()
                    result = wait(8)
                broker.result(timeout=5)
                errors.seek(0)
                self.assertEqual(result, 0, errors.read().decode('utf-8', errors='replace'))
            finally:
                endpoint.shutdown()
                endpoint_worker.result(timeout=5)

    def test_service_job_blocks_file_writes_extra_processes_and_network(self):
        executable = self._python()
        program = self.root / 'release'
        program.mkdir()
        immutable = program / 'immutable.txt'
        immutable.write_text('unchanged', encoding='ascii')
        grant_read(program, self.container.sid_string())
        user_file = self.root / 'unshared.txt'
        user_file.write_text('private fixture', encoding='ascii')
        code = (
            'from pathlib import Path\n'
            'import socket, subprocess, sys\n'
            'private, immutable, port = sys.argv[1:]\n'
            'def denied(action):\n'
            '    try:\n'
            '        action()\n'
            '    except OSError:\n'
            '        return\n'
            '    raise AssertionError("a denied action succeeded")\n'
            'assert Path(immutable).read_text() == "unchanged"\n'
            'denied(lambda: Path(immutable).write_text("changed"))\n'
            'denied(Path(private).read_bytes)\n'
            'denied(lambda: socket.create_connection(("127.0.0.1", int(port)), timeout=.3))\n'
            'denied(lambda: socket.create_connection(("198.51.100.7", 443), timeout=.3))\n'
            'denied(lambda: subprocess.run([sys.executable, "-I", "-c", "pass"], check=True))\n'
            'try:\n'
            '    bytearray(540 * 1024 * 1024)\n'
            'except MemoryError:\n'
            '    pass\n'
            'else:\n'
            '    raise AssertionError("the service job exceeded its memory limit")\n'
        )
        with socket.create_server(('127.0.0.1', 0)) as forbidden, tempfile.TemporaryFile() as errors:
            with (open(os.devnull, 'rb') as source, open(os.devnull, 'wb') as target,
                  self.container.start(
                      executable, ['-I', '-S', '-B', '-c', code, str(user_file), str(immutable),
                                   str(forbidden.getsockname()[1])],
                      directory=self.work, stdio=(source, target, errors), service=True,
                  ) as (_, wait)):
                result = wait(8)
            errors.seek(0)
            self.assertEqual(result, 0, errors.read().decode('utf-8', errors='replace'))
        self.assertEqual(immutable.read_text('ascii'), 'unchanged')

    def test_supervisor_death_closes_the_service_job(self):
        import ctypes as C
        from ctypes import wintypes as W

        executable = self._python()
        script = (
            'from pathlib import Path\n'
            'import sys\n'
            'from windows.sandbox import AppContainer\n'
            'executable, work, profile = sys.argv[1:]\n'
            'with AppContainer(profile) as service, service.start(Path(executable), '
            '["-I", "-S", "-B", "-c", "import time; time.sleep(90)"], '
            'directory=Path(work), service=True) as (pid, wait):\n'
            '    print(pid, flush=True)\n'
            '    wait(90)\n'
        )
        manager = subprocess.Popen(
            [sys.executable, '-B', '-c', script, str(executable), str(self.work),
             self.container.name.removeprefix('Dafeiyu.')],
            cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )
        try:
            with ThreadPoolExecutor(max_workers=1) as workers:
                line = workers.submit(manager.stdout.readline)
                try:
                    pid = int(line.result(timeout=10))
                except BaseException:
                    manager.kill()
                    raise
            kernel = C.WinDLL('kernel32', use_last_error=True)
            kernel.OpenProcess.argtypes = [W.DWORD, W.BOOL, W.DWORD]
            kernel.OpenProcess.restype = W.HANDLE
            kernel.WaitForSingleObject.argtypes = [W.HANDLE, W.DWORD]
            kernel.WaitForSingleObject.restype = W.DWORD
            kernel.CloseHandle.argtypes = [W.HANDLE]
            process = kernel.OpenProcess(0x00100000, False, pid)  # SYNCHRONIZE
            self.assertTrue(process)
            try:
                self.assertEqual(kernel.WaitForSingleObject(process, 0), 0x102)
                manager.kill()
                manager.wait(timeout=5)
                self.assertEqual(kernel.WaitForSingleObject(process, 5000), 0)
            finally:
                kernel.CloseHandle(process)
        finally:
            if manager.poll() is None:
                manager.kill()
            manager.communicate(timeout=5)
