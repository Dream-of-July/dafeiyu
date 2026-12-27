"""Windows native smoke tests using only disposable files and processes."""
import base64
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import ctypes as C
from hashlib import sha1
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import os
import select
import shutil
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from platforms import native
from windows import relay
from windows.relay import Relays
from windows.sandbox import AppContainer
from windows.socket_broker import fetch_root, open_workbench, serve_sockets
from windows.supervisor import grant_read
from test_local_connection import FIXTURE_PNG, websocket_read, websocket_send, websocket_upgrade


# Discover the real listener, reset and host socket-directory cases on Windows
# alongside the other unrestricted probes, outside the nested acceptance job.
if sys.platform == 'win32':
    import test_windows_service as service

    class Relaying(service.Relaying, unittest.TestCase):
        pass

    class LocalPairs(service.LocalPairs, unittest.TestCase):
        pass

    class TcpChannel(service.TcpChannel, unittest.TestCase):
        pass

    class TcpAddresses(service.TcpAddresses, unittest.TestCase):
        pass


ROOT = Path(__file__).resolve().parents[1]
# A disposable machine of GitHub with the internet. Never a developer's own PC.
HOSTED = os.environ.get('RUNNER_ENVIRONMENT') == 'github-hosted'

# A certificate that nobody trusts. Its key was thrown away.
UNTRUSTED = base64.b64decode(
    'MIICGTCCAcACCQD18Reex1UY+TAKBggqhkjOPQQDAjAaMRgwFgYDVQQDDA9maXh0dXJlLmludmFsaWQwIBcNMjYxMjIzMTMzMzQx'
    'WhgPMjEyNjExMjkxMzMzNDFaMBoxGDAWBgNVBAMMD2ZpeHR1cmUuaW52YWxpZDCCAUswggEDBgcqhkjOPQIBMIH3AgEBMCwGByqG'
    'SM49AQECIQD/////AAAAAQAAAAAAAAAAAAAAAP///////////////zBbBCD/////AAAAAQAAAAAAAAAAAAAAAP//////////////'
    '/AQgWsY12Ko6k+ez671VdpiGvGUdBrDMU7D2O848PifSYEsDFQDEnTYIhucEk2pmeOETnSa3gZ9+kARBBGsX0fLhLEJH+Lzm5WOk'
    'QPJ3A32BLeszoPShOUXYmMKWT+NC4v4af5uO5+tKfA+eFivOM1drMV7Oy7ZAaDe/UfUCIQD/////AAAAAP//////////vOb6racX'
    'noTzucrC/GMlUQIBAQNCAARSoQwIQgM/OXD1+6jEGiVy7wccf9BnJW+/UzWcC+aqiZ1so5maQ/3UVx8tVjDcc7ZPqOMOsxjrxSHn'
    'QcixEEvNMAoGCCqGSM49BAMCA0cAMEQCIDy2pTQW+8SmL0qSe0Sd1uDIn84+Utz/ShqvlRdQ3p9eAiABXuy7n2C+XlZYVl6ODRcM'
    '6tDu/o5SEnGFJZX1Cr+Gqg=='
)

# Takes a connected socket from stdin and tries to point it at another port or socket file of this computer.
# Exit code 0: it worked. 3: Windows refused it, with the reason on stderr.
RECONNECT = r"""
import ctypes as C, socket, struct, sys, uuid
from ctypes import wintypes as W

SOCKET = C.c_size_t
class Overlapped(C.Structure):
    _fields_ = [('internal', C.c_size_t), ('high', C.c_size_t), ('offset', W.DWORD), ('offset_high', W.DWORD),
                ('event', W.HANDLE)]

def failed(step, code):
    print(step, code, file=sys.stderr)

ws2 = C.WinDLL('ws2_32', use_last_error=True)
kernel = C.WinDLL('kernel32', use_last_error=True)
ws2.WSAIoctl.argtypes = [SOCKET, W.DWORD, C.c_void_p, W.DWORD, C.c_void_p, W.DWORD, C.POINTER(W.DWORD),
                         C.c_void_p, C.c_void_p]
ws2.WSAGetOverlappedResult.argtypes = [SOCKET, C.POINTER(Overlapped), C.POINTER(W.DWORD), W.BOOL,
                                       C.POINTER(W.DWORD)]
kernel.CreateEventW.argtypes = [C.c_void_p, W.BOOL, W.BOOL, W.LPCWSTR]
kernel.CreateEventW.restype = W.HANDLE
kernel.WaitForSingleObject.argtypes = [W.HANDLE, W.DWORD]
ws2.connect.argtypes = [SOCKET, C.c_void_p, C.c_int]

stdin = sys.stdin.buffer
if len(sys.argv) == 2:
    peer = socket.fromshare(stdin.read(int.from_bytes(stdin.read(4), 'big')))
else:
    import runpy
    route, host = sys.argv[2:]
    client = runpy.run_path('socket_broker.py')['SocketClient'](sys.stdout.buffer, stdin)
    peer = client.accept(route)[0] if route in ('workbench', 'phone') else client.connect(route, host)
handle = peer.fileno()
own = socket.socket()  # Any program may ask its own socket where these functions are.

def extension(name, *args):
    guid = C.create_string_buffer(uuid.UUID(name).bytes_le, 16)
    pointer, count = C.c_void_p(), W.DWORD()
    if all(ws2.WSAIoctl(asked, 0xC8000006, guid, 16, C.byref(pointer), C.sizeof(pointer), C.byref(count), None, None)
           for asked in (handle, own.fileno())):
        raise C.WinError(C.get_last_error())
    return C.WINFUNCTYPE(W.BOOL, *args, use_last_error=True)(pointer.value)

disconnect = extension('7fda2e11-8630-436f-a031-f536a6eec157', SOCKET, C.c_void_p, W.DWORD, W.DWORD)
connect = extension('25a207b9-ddf3-4660-8ee9-76e58c74063e', SOCKET, C.c_void_p, C.c_int, C.c_void_p, W.DWORD,
                    C.c_void_p, C.POINTER(Overlapped))
assert peer.recv(1) == b''  # The other side closes first, so nothing lingers here.
if sys.argv[1].isdigit():
    target = C.create_string_buffer(struct.pack('<H', socket.AF_INET) + struct.pack('>H', int(sys.argv[1]))
                                    + socket.inet_aton('127.0.0.1') + bytes(8), 16)
else:
    target = C.create_string_buffer(struct.pack('<H', 1) + sys.argv[1].encode('ascii'), 110)
state = Overlapped(event=kernel.CreateEventW(None, True, False, None))

def reconnected():
    if not disconnect(handle, None, 2, 0):  # TF_REUSE_SOCKET
        failed('DisconnectEx', C.get_last_error())  # The next step may work all the same.
    if connect(handle, target, len(target), None, 0, None, C.byref(state)):
        return True
    if C.get_last_error() != 997:  # ERROR_IO_PENDING
        return failed('ConnectEx', C.get_last_error())
    if kernel.WaitForSingleObject(state.event, 5000):
        return failed('ConnectEx', 'timeout')
    moved, flags = W.DWORD(), W.DWORD()
    if ws2.WSAGetOverlappedResult(handle, C.byref(state), C.byref(moved), False, C.byref(flags)):
        return True
    return failed('ConnectEx', C.get_last_error())

peer.setblocking(True)
if not reconnected() and ws2.connect(handle, target, len(target)):
    failed('connect', C.get_last_error())
    sys.exit(3)
peer.setsockopt(socket.SOL_SOCKET, 0x7010, b'')  # SO_UPDATE_CONNECT_CONTEXT
peer.sendall(b'reconnected')
"""

# Tries to open the socket file whose path comes as the argument.
OPEN_LOCAL = r"""
import ctypes as C, socket, struct, sys

ws2 = C.WinDLL('ws2_32', use_last_error=True)
ws2.connect.argtypes = [C.c_size_t, C.c_void_p, C.c_int]
target = C.create_string_buffer(struct.pack('<H', 1) + sys.argv[1].encode('ascii'), 110)
try:
    peer = socket.socket(1, socket.SOCK_STREAM)
except OSError as error:
    print(error, file=sys.stderr)
    sys.exit(3)
if ws2.connect(peer.fileno(), target, 110):
    print(C.get_last_error(), file=sys.stderr)
    sys.exit(3)
"""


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
        if python.exists():
            return python / 'python.exe'
        shutil.copytree(source / 'DLLs', python / 'DLLs')
        shutil.copytree(source / 'Lib', python / 'Lib', ignore=shutil.ignore_patterns('site-packages', '__pycache__'))
        for path in source.iterdir():
            if path.suffix.lower() == '.dll' or path.name == 'python.exe':
                shutil.copy2(path, python / path.name)
        return python / 'python.exe'

    def test_a_decoder_may_use_more_than_a_small_tool(self):
        from windows.media import MEMORY

        executable = self._python()
        # Windows counts only user time, and compares it with the limit just every few seconds.
        busy = 'from time import monotonic\nend = monotonic() + {}\nwhile monotonic() < end: sum(range(99999))'
        for decoder, tool in (('block = bytearray(600 << 20)',) * 2, (busy.format(12), busy.format(60))):
            with self.subTest(decoder):
                self.assertEqual(self.container.run(executable, ['-I', '-S', '-B', '-c', decoder], directory=self.work,
                                                    timeout=30, service=True, memory=MEMORY), 0)
                self.assertNotEqual(self.container.run(executable, ['-I', '-S', '-B', '-c', tool],
                                                       directory=self.work, timeout=40), 0)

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
            closing(Relays()) as relays,
        ):
            listener.settimeout(8)
            with self.container.start(
                executable, ['-I', '-S', '-B', '-c', probe], directory=self.work,
                stdio=(child_input, child_output, errors),
            ) as (pid, wait):
                child_input.close()
                child_output.close()
                broker = workers.submit(serve_sockets, requests, responses, pid, {'qq': listener.getsockname()},
                                        relays, http=mock_http)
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
        for name in ('socket_broker.py', 'browser.py'):
            shutil.copy2(ROOT / 'windows' / name, self.work)
        code = (
            'from http.server import BaseHTTPRequestHandler\n'
            'from queue import Queue\n'
            'import base64, runpy, sqlite3, sys, threading, time\n'
            'from types import SimpleNamespace\n'
            'sys.path.insert(0, ".")\n'
            'from pathlib import Path\n'
            'from platforms import native\n'
            'native.set_sandbox_roots(Path.cwd())\n'
            'from luo import model, onebot\n'
            'from browser import BrowserServer\n'
            'client = runpy.run_path("socket_broker.py")["SocketClient"](sys.stdout.buffer, sys.stdin.buffer)\n'
            'env = {"LUO_BASE_URL": sys.argv[1], "LUO_MODEL": "fixture", "LUO_API_KEY": "fixture"}\n'
            'events, halt = Queue(), threading.Event()\n'
            'qq = onebot.OneBot(sys.argv[2], "fixture-qq", "900", {"10"}, events.put, halt, lambda _: None, '
            'connect=client.connector("qq"))\n'
            'qq._refresh_qq_faces = lambda: None\n'
            'uploads = Queue()\n'
            'qq.timeline = SimpleNamespace(capture=lambda event: None, notice=uploads.put)\n'
            'thread = threading.Thread(target=qq.run, daemon=True)\n'
            'thread.start()\n'
            'try:\n'
            '    event = events.get(timeout=5)\n'
            '    with sqlite3.connect(":memory:") as db:\n'
            '        planner = model.Model(db, env=env, connect=client.connector("model"))\n'
            '        answer = planner.generate("fixture", {"text": event["message"]}, [], int(time.time()))\n'
            '    assert qq.send(event["group_id"], answer["text"], lambda: True) == ("sent", "56")\n'
            f'    image = [{{"type": "image", "data": {{"file": "base64://{FIXTURE_PNG}"}}}}]\n'
            '    assert qq.send(event["group_id"], image, lambda: True) == ("sent", "57")\n'
            '    upload = uploads.get(timeout=5)\n'
            '    assert upload["notice_type"] == "group_upload" and upload["group_id"] == 10\n'
            '    args = dict(group_id=10, file_id=upload["file"]["id"])\n'
            '    receipt = qq._admin_call("get_group_file_url", "10", args, lambda: True, extension=True)\n'
            '    assert receipt == {"url": "https://example.invalid/fixture.txt"}\n'
            '    contents = qq._admin_call("get_file", "10", {"file": args["file_id"]}, lambda: True, extension=True)\n'
            '    assert base64.b64decode(contents["base64"], validate=True) == b"fixture received\\n"\n'
            '    args = dict(group_id=10, file="base64://Zml4dHVyZQo=", name="fixture.txt")\n'
            '    assert qq._admin_call("upload_group_file", "10", args, lambda: True, extension=True) == {"file_id": "fixture-sent"}\n'
            'finally:\n'
            '    halt.set()\n'
            '    thread.join(2)\n'
            'class Handler(BaseHTTPRequestHandler):\n'
            '    def do_GET(self):\n'
            '        self.send_response(200)\n'
            '        self.end_headers()\n'
            '        self.wfile.write(b"Windows workbench fixture")\n'
            '        threading.Thread(target=self.server.shutdown).start()\n'
            'with BrowserServer(client, int(sys.argv[3]), Handler) as workbench:\n'
            '    workbench.daemon_threads = False\n'
            '    workbench.serve_forever(.2)\n'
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
            closing(Relays()) as relays,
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
                    executable, ['-I', '-S', '-B', '-c', code, base, address, str(workbench_address[1])],
                    directory=self.work,
                    stdio=(child_input, child_output, errors),
                ) as (pid, wait):
                    child_input.close()
                    child_output.close()
                    broker = workers.submit(serve_sockets, requests, responses, pid,
                                            {'model': endpoint.server_address, 'qq': qq.getsockname()}, relays,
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
                        image = websocket_read(stream)
                        self.assertEqual(image['action'], 'send_group_msg')
                        self.assertEqual(image['params']['group_id'], 10)
                        self.assertEqual(image['params']['message'],
                                         [{'type': 'image', 'data': {'file': f'base64://{FIXTURE_PNG}'}}])
                        websocket_send(peer, dict(status='ok', retcode=0, echo=image['echo'], data={'message_id': 57}))
                        websocket_send(peer, dict(post_type='notice', notice_type='group_upload',
                                                  self_id=900, group_id=10, user_id=101, time=int(time.time()),
                                                  file={'id': 'fixture-received', 'name': 'fixture.txt', 'size': 8}))
                        download = websocket_read(stream)
                        self.assertEqual(download['action'], 'get_group_file_url')
                        self.assertEqual(download['params'], {'group_id': 10, 'file_id': 'fixture-received'})
                        websocket_send(peer, dict(status='ok', retcode=0, echo=download['echo'],
                                                  data={'url': 'https://example.invalid/fixture.txt'}))
                        contents = websocket_read(stream)
                        self.assertEqual(contents['action'], 'get_file')
                        self.assertEqual(contents['params'], {'file': 'fixture-received'})
                        websocket_send(peer, dict(status='ok', retcode=0, echo=contents['echo'],
                                                  data={'base64': 'Zml4dHVyZSByZWNlaXZlZAo='}))
                        upload = websocket_read(stream)
                        self.assertEqual(upload['action'], 'upload_group_file')
                        self.assertEqual(upload['params'], {'group_id': 10, 'file': 'base64://Zml4dHVyZQo=',
                                                            'name': 'fixture.txt'})
                        websocket_send(peer, dict(status='ok', retcode=0, echo=upload['echo'],
                                                  data={'file_id': 'fixture-sent'}))
                        # The receiver must still see the same connection when accepting the final receipt.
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

    def _brokered(self, args, routes={}, during=lambda: None, **options):
        """Run Python in the sandbox with the broker as its channel. Returns its exit code and errors."""
        shutil.copy2(ROOT / 'windows' / 'socket_broker.py', self.work)
        read_request, write_request = os.pipe()
        read_response, write_response = os.pipe()
        with (os.fdopen(read_request, 'rb') as requests, os.fdopen(write_request, 'wb') as child_output,
              os.fdopen(read_response, 'rb') as child_input, os.fdopen(write_response, 'wb') as responses,
              tempfile.TemporaryFile() as errors, closing(Relays()) as relays,
              ThreadPoolExecutor(max_workers=1) as workers):
            # With the limits of the real worker. A runner has hundreds of roots to load.
            with self.container.start(self._python(), ['-I', '-S', '-B', *args], directory=self.work,
                                      stdio=(child_input, child_output, errors), service=True) as (pid, wait):
                child_input.close()
                child_output.close()
                broker = workers.submit(serve_sockets, requests, responses, pid, routes, relays, **options)
                during()
                code = wait(30)
            broker.result(timeout=5)
            errors.seek(0)
            return code, errors.read().decode('utf-8', errors='replace')

    def test_a_shared_socket_cannot_be_pointed_at_another_address(self):
        executable = self._python()
        (self.work / 'reconnect.py').write_text(RECONNECT, encoding='ascii')
        with (socket.create_server(('127.0.0.1', 0)) as approved, socket.create_server(('127.0.0.1', 0)) as other,
              open_workbench(0) as workbench, socket.create_server(('127.0.0.1', 0)) as lan):
            args = ['reconnect.py', str(other.getsockname()[1])]

            def unrestricted():
                read, write = os.pipe()
                with (os.fdopen(read, 'rb') as source, os.fdopen(write, 'wb') as sender,
                      open(os.devnull, 'wb') as output, tempfile.TemporaryFile() as errors,
                      socket.create_connection(approved.getsockname()) as shared):
                    accepted = approved.accept()[0]
                    with subprocess.Popen([str(executable), '-I', '-S', '-B', *args], cwd=self.work, stdin=source,
                                          stdout=output, stderr=errors) as process:
                        data = shared.share(process.pid)
                        sender.write(len(data).to_bytes(4, 'big') + data)
                        sender.flush()
                        accepted.close()
                        code = process.wait(15)
                    errors.seek(0)
                    return code, errors.read().decode('utf-8', errors='replace')

            # The same steps work on a network socket, so a refusal below means something.
            other.settimeout(5)
            code, reason = unrestricted()
            self.assertEqual(code, 0, reason)
            with other.accept()[0] as peer:
                peer.settimeout(5)
                self.assertEqual(peer.recv(11), b'reconnected')
            address = approved.getsockname()
            approved.settimeout(15)

            def leave(listener):
                socket.create_connection(listener.getsockname(), timeout=5).close()

            for route, host, during in (
                ('qq', '', lambda: approved.accept()[0].close()),
                ('model', '', lambda: approved.accept()[0].close()),
                ('decode', 'still', lambda: None),
                ('workbench', '', lambda: leave(workbench)),
                ('phone', '', lambda: leave(lan)),
            ):
                with self.subTest(route=route):
                    code, reason = self._brokered(
                        [*args, route, host], dict(qq=address, model=address), during, listener=workbench,
                        decode=lambda *_: None, phones=SimpleNamespace(accept=lambda: lan.accept()[0]))
                    self.assertEqual(code, 3, 'The worker left its approved connection. ' + reason)
                    self.assertIn('ConnectEx', reason)
            other.settimeout(.5)
            with self.assertRaises(TimeoutError):
                other.accept()

    def test_the_sandbox_cannot_open_the_socket_files_of_the_supervisor(self):
        (self.work / 'open.py').write_text(OPEN_LOCAL, encoding='ascii')
        (self.work / 'reconnect.py').write_text(RECONNECT, encoding='ascii')
        winsock = C.WinDLL('ws2_32', use_last_error=True)
        winsock.bind.argtypes = [C.c_size_t, C.c_void_p, C.c_int]
        with (closing(Relays()) as relays, socket.socket(1, socket.SOCK_STREAM) as listener,
              socket.create_server(('127.0.0.1', 0)) as qq):
            path = relays.folder / 'fixture'
            address = relay._Address(1, str(path).encode('ascii'))
            self.assertEqual(winsock.bind(listener.fileno(), C.byref(address), C.sizeof(address)), 0,
                             C.get_last_error())
            self.addCleanup(path.unlink, missing_ok=True)
            listener.listen()
            qq.settimeout(15)
            # Neither a socket of its own gets there, nor the one that the supervisor made.
            for args, during in ((['open.py', str(path)], lambda: None),
                                 (['reconnect.py', str(path), 'qq', ''], lambda: qq.accept()[0].close())):
                with self.subTest(script=args[0]):
                    code, reason = self._brokered(args, {'qq': qq.getsockname()}, during)
                    self.assertEqual(code, 3, reason)
                    self.assertEqual(select.select([listener], [], [], .5)[0], [])
            outside = subprocess.run([self._python(), '-I', '-S', '-B', 'open.py', str(path)], cwd=self.work,
                                     capture_output=True, timeout=15)
            self.assertEqual(outside.returncode, 0, outside.stderr)
            self.assertEqual(select.select([listener], [], [], 5)[0], [listener])
            path.unlink()

    def test_a_quiet_connection_stays_and_a_closed_one_ends(self):
        finished = threading.Event()
        probe = (
            'import runpy, sys, time\n'
            'client = runpy.run_path("socket_broker.py")["SocketClient"](sys.stdout.buffer, sys.stdin.buffer)\n'
            'peer = client.connect("qq")\n'
            'assert peer.recv(100) == b"hello"\n'
            'assert peer.recv(100) == b"still here"\n'
            'peer.sendall(b"x" * 3000000)\n'
            'peer.close()\n'
            'while not client.stopping():\n'
            '    time.sleep(.1)\n'
        )
        with socket.create_server(('127.0.0.1', 0)) as qq:
            qq.settimeout(15)

            def talk():
                try:
                    with qq.accept()[0] as peer:
                        peer.settimeout(10)
                        peer.sendall(b'hello')
                        time.sleep(12)
                        peer.sendall(b'still here')
                        with peer.makefile('rb') as stream:  # It ends while the worker lives on.
                            self.assertEqual(stream.read(), b'x' * 3000000)
                finally:
                    finished.set()

            code, reason = self._brokered(['-c', probe], {'qq': qq.getsockname()}, talk, stopping=finished.is_set)
        self.assertEqual(code, 0, reason)

    def _secure(self, host, probe):
        """Run code in the sandbox that can reach this host through the broker as client."""
        code, reason = self._brokered(['-c', (
            'import http.client, runpy, ssl, sys\n'
            'client = runpy.run_path("socket_broker.py")["SocketClient"](sys.stdout.buffer, sys.stdin.buffer)\n'
            + probe)], media=(host,))
        self.assertEqual(code, 0, reason)

    def test_windows_judges_a_certificate_chain(self):
        roots = [data for data, kind, _ in ssl.enum_certificates('ROOT') if kind == 'x509_asn']
        self.assertTrue(any(native.trusted_chain([root]) for root in roots))
        self.assertFalse(native.trusted_chain([UNTRUSTED]))
        self.assertFalse(native.trusted_chain([UNTRUSTED, roots[0]]))
        self.assertFalse(native.trusted_chain([]))

    def test_the_sandbox_sees_the_roots_that_windows_trusts(self):
        self._secure('github.com', 'assert ssl.create_default_context().cert_store_stats()["x509_ca"] > 0\n')

    @unittest.skipUnless(HOSTED, 'opens a real connection')
    def test_the_sandbox_verifies_a_real_host(self):
        self._secure('github.com', (
            'context = ssl.create_default_context()\n'
            'with client.connect("media", "github.com") as raw:\n'
            '    raw.settimeout(10)\n'
            '    with context.wrap_socket(raw, server_hostname="github.com") as peer:\n'
            '        assert peer.getpeercert()\n'
            'with client.connect("media", "github.com") as raw:\n'
            '    raw.settimeout(10)\n'
            '    try:\n'
            '        context.wrap_socket(raw, server_hostname="example.com")\n'
            '    except ssl.SSLCertVerificationError:\n'
            '        pass\n'
            '    else:\n'
            '        sys.exit(1)\n'
            'page = http.client.HTTPSConnection("github.com", timeout=10, context=context)\n'
            'page._create_connection = client.connector("media", ("github.com", 443))\n'
            'page.request("GET", "/robots.txt")\n'
            'answer = page.getresponse()\n'
            'assert answer.status and answer.read()\n'
        ))

    @unittest.skipUnless(HOSTED, 'removes a trusted root certificate for a moment')
    def test_windows_fetches_a_root_that_python_lacks(self):
        import _ssl

        address = 'github.com', 443

        def verified():
            with socket.create_connection(address, timeout=10) as raw, \
                    ssl.create_default_context().wrap_socket(raw, server_hostname=address[0]) as peer:
                return peer._sslobj.get_verified_chain()[-1].public_bytes(_ssl.ENCODING_DER)

        def certutil(*args):
            subprocess.run([str(self.system32 / 'certutil.exe'), *args], capture_output=True, timeout=60)

        root = verified()
        saved = self.root / 'root.cer'
        saved.write_bytes(root)
        self.addCleanup(certutil, '-addstore', 'Root', str(saved))
        for store in ('Root', 'AuthRoot'):
            certutil('-delstore', store, sha1(root).hexdigest())
        try:
            verified()
        except ssl.SSLCertVerificationError:
            pass
        else:
            self.skipTest('Python still trusts this host without that root')
        self.assertTrue(fetch_root(address))
        until = time.monotonic() + 20
        while True:
            try:
                verified()
                break
            except ssl.SSLCertVerificationError:
                if time.monotonic() > until:
                    raise
                time.sleep(1)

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
