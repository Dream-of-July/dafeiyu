"""Loopback listener, credential storage and outbound transport for the isolated plan worker."""
from concurrent.futures import Future, InvalidStateError
from contextlib import contextmanager, suppress
import base64
from hashlib import sha256
from http.client import HTTPConnection, HTTPSConnection, HTTPException
from http.server import BaseHTTPRequestHandler
import json
import os
import re
import secrets
import subprocess
import sys
import threading
import time
from urllib.parse import urlsplit

from luo.loopback import ThreadingHTTPServer
from .credentials import reread
from .sandbox import AppContainer
from .socket_broker import _connect, open_workbench


PORT = 18766
HOST = '127.0.0.1:18766'
BODY_LIMIT = 12 * 1024 * 1024
RESULT_LIMIT = 2 * 1024 * 1024
# Member cards, room cards and the diary. Keep these in sync with devOutput and its limits in web/plan.mjs.
LONG_OUTPUT = 8000
LONG_RESULT_LIMIT = 8 * 1024 * 1024
FRAME_LIMIT = 18 * 1024 * 1024
CALLBACK = '/auth/callback'
TOKEN = '/api/accounts/oauth/token'
RECORDS = ('subscription.json', 'subscription-host.json')
ENDPOINTS = {
    ('auth.openai.com', TOKEN): ('POST', 'application/x-www-form-urlencoded'),
    ('auth.openai.com', '/.well-known/jwks.json'): ('GET', None),
    ('api.openai.com', '/v1/models'): ('GET', None),
    ('api.openai.com', '/v1/responses'): ('POST', 'application/json'),
}


def upstream(payload):
    method, raw, supplied, body = (payload[k] for k in ('method', 'url', 'headers', 'body'))
    url = urlsplit(raw)
    if (url.scheme != 'https' or url.netloc not in ('auth.openai.com', 'api.openai.com')
            or url.query or url.fragment or not isinstance(body, str)):
        raise ValueError('invalid upstream request')
    expected, content_type = ENDPOINTS[url.hostname, url.path]
    long = payload.get('long') is True and url.path == '/v1/responses'
    timeout = 175 if long else {'/v1/responses': 40, TOKEN: 30}.get(url.path, 8)
    limit = LONG_RESULT_LIMIT if long else RESULT_LIMIT
    data = body.encode('utf-8')
    if method != expected or len(data) > BODY_LIMIT or method == 'GET' and data:
        raise ValueError('invalid upstream request')
    headers = {'Accept-Encoding': 'identity'}
    if content_type:
        headers['Content-Type'] = content_type
    if url.hostname == 'api.openai.com':
        token = supplied['Authorization']
        if not re.fullmatch(r'Bearer [!-~]{1,16384}', token):
            raise ValueError('invalid authorization')
        headers['Authorization'] = token
    end = time.monotonic() + timeout

    def left(needed=0):
        seconds = end - time.monotonic()
        if seconds <= needed:
            raise TimeoutError()
        return seconds

    def dial(address, _seconds, _source):
        peer = _connect(address, min(8, left()))
        peer.settimeout(max(.1, end - time.monotonic()))
        return peer

    connection = HTTPSConnection(url.hostname, timeout=timeout)
    connection._create_connection = dial
    try:
        connection.connect()
        sock = connection.sock  # getresponse() lets go of it on "Connection: close"
        # The provider spends the old refresh token when it reads this request. Keep time for the new one.
        sock.settimeout(left(5 if url.path == TOKEN else 0))
        connection.request(method, url.path, body=data or None, headers=headers)
        sock.settimeout(left())
        with connection.getresponse() as response:
            if 300 <= response.status < 400 or response.getheader('Content-Encoding', 'identity') != 'identity':
                raise ValueError('unsupported upstream response')
            chunks = bytearray()
            while len(chunks) <= limit:
                seconds = left()
                if not response.isclosed():  # a finished body has closed the socket
                    sock.settimeout(seconds)
                part = response.read1(min(65536, limit+1-len(chunks)))
                if not part:
                    return dict(status=response.status, body=base64.b64encode(chunks).decode('ascii'))
                chunks.extend(part)
    finally:
        connection.close()
    raise ValueError('oversized upstream response')


class Pipe:
    def __init__(self, source, target, vault, files):
        self.source = source
        self.target = target
        self.vault = vault
        self.files = files
        self.write_lock = threading.Lock()
        self.state = threading.Lock()
        self.next = 0
        self.calls = {}
        self.operations = threading.BoundedSemaphore(5)  # two chat calls, a long call, the model list, a login
        self.started = Future()
        self.closed = False

    def send(self, message):
        frame = json.dumps(message, ensure_ascii=True, separators=(',', ':')).encode('ascii')
        if len(frame) + 1 > FRAME_LIMIT:
            raise ValueError('oversized gateway frame')
        with self.write_lock:
            self.target.write(frame + b'\n')
            self.target.flush()

    def read(self):
        try:
            while line := self.source.readline(FRAME_LIMIT+1):
                if not line.endswith(b'\n') or len(line) > FRAME_LIMIT:
                    raise ValueError('oversized gateway frame')
                message = json.loads(line)
                if message == {'kind': 'ready'} and not self.started.done():
                    self.started.set_result(True)
                    continue
                request_id = message['id']
                if type(request_id) is not int or not 0 < request_id < 2**53:
                    raise ValueError('invalid gateway frame')
                kind = message['kind']
                if kind == 'request':
                    if self.operations.acquire(False):
                        threading.Thread(target=self.request, args=(message,), daemon=True).start()
                    else:
                        self.send(dict(kind='failed', id=request_id))
                elif kind in ('reply','failed'):
                    with self.state:
                        future = self.calls.get(request_id)
                    if future:
                        with suppress(InvalidStateError):
                            future.set_result(message)
                elif kind != 'cancel':
                    raise ValueError('invalid gateway frame')
        except (OSError, ValueError, TypeError, KeyError, RecursionError):
            pass
        finally:
            if not self.started.done():
                self.started.set_result(False)
            with self.state:
                self.closed = True
                for future in self.calls.values():
                    with suppress(InvalidStateError):
                        future.set_exception(ConnectionError('gateway closed'))

    def request(self, message):
        reply = dict(id=message['id'], kind='failed')
        try:
            operation, payload = message['op'], message['payload']
            if operation == 'fetch':
                value = upstream(payload)
            elif operation == 'store':
                if payload['key'] not in RECORDS:
                    raise ValueError('unknown gateway record')
                # A new worker must get the latest login even if the disk refuses it now.
                self.files[payload['key']] = payload['value']
                self.vault.set_document(payload['key'], payload['value'])
                value = None
            else:
                raise ValueError('unknown gateway operation')
            reply.update(kind='reply', value=value)
        except (OSError, ValueError, TypeError, KeyError, HTTPException, RecursionError):
            pass
        finally:
            with suppress(OSError, ValueError):
                self.send(reply)
            self.operations.release()

    def call(self, method, path, headers, body, timeout=47):
        with self.state:
            if self.closed or len(self.calls) >= 8:
                raise ConnectionError('gateway unavailable')
            self.next += 1
            number = self.next
            future = self.calls[number] = Future()
        try:
            self.send(dict(kind='call', id=number, method=method, path=path, headers=headers,
                           body=base64.b64encode(body).decode('ascii')))
            return future.result(timeout=timeout)
        except TimeoutError:
            with suppress(OSError, ValueError):
                self.send(dict(kind='cancel', id=number))
            raise
        finally:
            with self.state:
                del self.calls[number]


def _patience(path, body):
    """A little longer than the worker allows itself for the same call."""
    if path.startswith(CALLBACK):
        return 50
    request = json.loads(body) if body else None
    return 180 if isinstance(request, dict) and request.get('max_tokens') == LONG_OUTPUT else 47


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_GET(self):
        self.forward()

    def do_POST(self):
        self.forward()

    def forward(self):
        if self.headers.get_all('Host') != [HOST] or self.headers.get_all('Transfer-Encoding'):
            self.send_error(400)
            return
        path = self.path
        if self.command == 'GET' and path.startswith(CALLBACK+'?'):
            if len(path) > 4096 or self.headers.get('Origin') not in (None, 'https://auth.openai.com'):
                self.send_error(400)
                return
        else:
            if not ((self.command == 'GET' and path == '/health')
                    or (self.command == 'POST' and path in ('/authorize','/model-options','/v1/chat/completions'))):
                self.send_error(404)
                return
            auth = self.headers.get_all('Authorization') or []
            if (len(auth) != 1 or not auth[0].isascii() or self.headers.get('Origin') is not None
                    or not secrets.compare_digest(auth[0], 'Bearer '+self.server.key)):
                self.send_error(403)
                return
        length = self.headers.get_all('Content-Length') or ['0']
        types = self.headers.get_all('Content-Type') or []
        if len(length) != 1 or not re.fullmatch(r'[0-9]{1,8}', length[0]) or len(types)>1:
            self.send_error(400)
            return
        count = int(length[0])
        if (count > BODY_LIMIT or path != '/v1/chat/completions' and count
                or path == '/v1/chat/completions' and (not count or types != ['application/json'])):
            self.send_error(400)
            return
        if not self.server.slots.acquire(False):
            self.send_error(503)
            return
        try:
            self.connection.settimeout(8)
            body = self.rfile.read(count)
            headers = {'host': HOST, 'content-length': length[0]}
            if path == '/v1/chat/completions':
                headers['content-type'] = types[0]
            if not path.startswith(CALLBACK+'?'):
                headers['authorization'] = 'Bearer '+self.server.key
            reply = self.server.pipe.call(self.command, path, headers, body, _patience(path, body))
            status = reply['status']
            payload = reply['body'].encode('utf-8')
            if reply['kind'] != 'reply' or type(status) is not int or not 200 <= status < 600 or len(payload)>RESULT_LIMIT:
                raise ValueError('gateway refused')
        except (OSError, ValueError, KeyError, TypeError):
            self.send_error(502)
            return
        finally:
            self.server.slots.release()
        self.send_response(status)
        if status == 303 and path.startswith(CALLBACK+'?'):
            self.send_header('Location','http://127.0.0.1:8000/subscription-return')
        self.send_header('Content-Type', ('text/plain' if path.startswith(CALLBACK+'?') else 'application/json')+'; charset=utf-8')
        self.send_header('Content-Length',str(len(payload)))
        self.send_header('Cache-Control','no-store')
        if (reply.get('headers') or {}).get('x-not-sent'):
            self.send_header('X-Not-Sent', '1')
        self.send_header('Referrer-Policy','no-referrer')
        self.end_headers()
        self.wfile.write(payload)


class GatewayServer(ThreadingHTTPServer):
    def handle_error(self, *_):
        pass  # Callback URLs and request bodies must never appear in logs.


def _saved(vault):
    """The stored login. A record that cannot be read must not keep the workbench closed."""
    found = {}
    for name in RECORDS:
        try:
            value = reread(vault.get_document, name)
        except (OSError, ValueError):
            if name == 'subscription.json':
                print('读不出已保存的 ChatGPT 登录，请在工作台重新登录', file=sys.stderr, flush=True)
            continue
        if value is not None:
            found[name] = value
    return found


@contextmanager
def _ending(stream):
    """Close a pipe to a process that may have ended. What it never read must not hide its exit code."""
    try:
        yield stream
    finally:
        with suppress(OSError):
            stream.close()


@contextmanager
def _worker(container, node, args, home, log, vault, files, stopping):
    """One life of the gateway process, ready to answer."""
    read_calls, write_calls = os.pipe()
    read_replies, write_replies = os.pipe()
    with (os.fdopen(read_calls, 'rb') as calls, _ending(os.fdopen(write_calls, 'wb')) as target,
          os.fdopen(read_replies, 'rb') as source, os.fdopen(write_replies, 'wb') as replies):
        pipe = Pipe(source, target, vault, files)
        reader = threading.Thread(target=pipe.read, daemon=True)

        def begin():
            with suppress(OSError, ValueError):  # An early exit is reported below with its code.
                pipe.send(dict(kind='start', files=dict(files)))

        with container.start(node, args, directory=home, service=True, stdio=(calls, replies, log)) as (_, wait):
            calls.close()
            replies.close()
            reader.start()
            # A login can be larger than the pipe, and then this waits until the process reads it.
            threading.Thread(target=begin, daemon=True).start()
            # As long as the workbench gets. An exit closes the pipe and ends this at once.
            until = time.monotonic() + 24
            while not pipe.started.done() and time.monotonic() < until and not stopping.wait(.05):
                pass
            if not (pipe.started.done() and pipe.started.result()):
                try:
                    code = f'0x{wait(1) & 0xffffffff:08X}'
                except subprocess.TimeoutExpired:
                    code = '等待就绪超时'
                raise OSError(f'订阅网关未能启动（{code}）')
            yield pipe
        reader.join(2)


@contextmanager
def serve(node, folder, home, profile, vault, log, *, grant_read, key=None):
    from platforms import native

    key = key or secrets.token_urlsafe(32)
    with AppContainer(profile+'-plan') as container, open_workbench(PORT) as listener:
        grant_read(folder, container.sid_string())
        with GatewayServer.from_listener(listener, Handler) as server, native.directory(folder):
            server.key, server.pipe = key, None
            server.slots = threading.BoundedSemaphore(8)
            # The verified release is held open, and no reparse points are allowed in it.
            # Node's default realpath walks up to the inaccessible drive root.
            args = ['--jitless', '--preserve-symlinks', '--preserve-symlinks-main',
                    str(folder / 'windows' / 'plan-worker.mjs')]
            files = {'model.secret': key, **_saved(vault)}
            first, stopping = Future(), threading.Event()

            def keep():
                # The listener and its key outlive a worker, so the workbench finds the next one by itself.
                pause = 1
                while True:
                    began, ran = time.monotonic(), False
                    try:
                        with _worker(container, node, args, home, log, vault, files, stopping) as pipe:
                            server.pipe, ran = pipe, True
                            if not first.done():
                                first.set_result(None)
                            while not pipe.closed and not stopping.wait(.25):
                                pass
                    except Exception as error:
                        if not first.done():
                            first.set_exception(error)
                            return
                    if stopping.is_set():
                        return
                    if ran:
                        print('ChatGPT 网关意外退出，正在重新启动', file=sys.stderr, flush=True)
                    pause = 1 if time.monotonic() - began > 60 else min(pause * 2, 60)
                    if stopping.wait(pause):
                        return

            keeper = threading.Thread(target=keep, daemon=True)
            keeper.start()
            try:
                first.result()
                server_thread = threading.Thread(target=server.serve_forever, daemon=True)
                server_thread.start()
                try:
                    yield key
                finally:
                    server.shutdown()
                    server_thread.join(2)
            finally:
                stopping.set()
                keeper.join(8)


class Link:
    """A workbench connection using only the supervisor's approved model socket."""
    def __init__(self, connect, key):
        self.connect = connect
        self.key = key

    def handover_valid(self):
        return True  # Windows OneBot is explicitly configured, with no tunnel handover.

    def ensure(self, live):
        if not self.status().get('available'):
            raise ConnectionError('gateway unavailable')

    def close(self):
        pass  # The supervisor owns the gateway lifetime.

    def rpc(self, route='health'):
        connection = HTTPConnection('127.0.0.1', PORT, timeout=12)
        connection._create_connection = self.connect
        try:
            connection.request('GET' if route == 'health' else 'POST', '/'+route,
                               headers={'Authorization':'Bearer '+self.key})
            response = connection.getresponse()
            if response.status != 200:
                raise ConnectionError('gateway unavailable')
            return json.loads(response.read(65536))
        finally:
            connection.close()

    def status(self):
        try:
            result = self.rpc()
            if result.pop('service') != 'DafeiyuModel':
                raise ValueError()
            return dict(available=True, subscriptionOnly=True, subscription=result['subscription'],
                        authorized=result['authorized'], status=result['status'], last=result['last'],
                        issue=result['issue'], route=result['route'], selected=result['selected'],
                        activeModel=result['activeModel'])
        except (OSError, HTTPException, ValueError, KeyError):
            return dict(available=False, subscriptionOnly=True)
