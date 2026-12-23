"""Start and inspect the installed workbench with no unsandboxed execution path."""
from contextlib import contextmanager
from hashlib import sha256
from http.client import HTTPConnection, HTTPException
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
from urllib.parse import urlsplit

from luo import bridge, liveconfig
from platforms import native
from .sandbox import AppContainer
from .socket_broker import open_workbench, serve_sockets


class FailedStart(OSError):
    """A candidate exited or failed the health checks."""


class SlowStart(OSError):
    """A running candidate is still starting. Keep its version selected."""


def binding_routes(binding):
    if binding == {'enabled': False}:
        return {}
    if (binding.get('enabled') is not True or binding.get('send') is not True
            or binding.get('old_sender_stopped') is not True):
        raise ValueError('请确认已停止旧端的发送功能')
    model, qq = liveconfig._validate(binding, native_provider=True)
    if model not in ('model.secret', None) or qq not in ('snowluma.secret', None):
        raise ValueError('Windows 凭据必须保存在 Windows 凭据库中')
    endpoint = binding['provider']
    hosts = {'terra': ('api.openai.com', 443), 'claude': ('api.anthropic.com', 443)}
    if endpoint['lane'] in ('local', 'custom'):
        base = urlsplit(endpoint['base'])
        target = (base.hostname, base.port or 443)
    else:
        target = hosts[endpoint['lane']]
    qq_target = ('127.0.0.1', bridge.parse_url(binding['url'])[0])
    if any(host == '127.0.0.1' and port == 8000
           for host, port in (qq_target, target)):
        raise ValueError('OneBot 和本机模型请使用各自的服务端口')
    return {'qq': qq_target, 'model': target}


def grant_read(folder, sid):
    """Grant read and execute only to this installation's AppContainer."""
    system = Path(os.environ['SystemRoot']) / 'System32'
    result = subprocess.run(
        [str(system / 'icacls.exe'), str(folder), '/grant:r', f'*{sid}:(OI)(CI)RX', '/Q'],
        capture_output=True, timeout=30,
    )
    if result.returncode:
        raise OSError('Windows could not protect the installed application')


def network_http(operation, value, timeout):
    from luo import public_browse, public_reader, web_lookup

    if type(timeout) not in (int, float) or not 0 < timeout <= 12:
        raise ValueError('invalid network deadline')
    end = time.monotonic() + timeout
    if operation == 'page':
        return public_reader._request(value, end, lambda: True)
    if operation == 'browse':
        return public_browse._request(value, end)
    if operation == 'search':
        kind, query = value
        if kind not in ('summary', 'wiki', 'news', 'nasa', 'cna') or web_lookup.safe_query(query) != query:
            raise ValueError('invalid public search')
        result = (web_lookup._cna(query, lambda: True, end) if kind == 'cna'
                  else web_lookup._get(kind, query, end, lambda: True))
        return 200, 'application/json', json.dumps(result).encode('utf-8')
    raise ValueError('network operation is not approved')


def _fetch(port, path):
    client = HTTPConnection('127.0.0.1', port, timeout=.6)
    try:
        client.request('GET', path, headers={'X-ALuo-Probe': 'readiness'})
        response = client.getresponse()
        return response.status, response.read(2 * 1024 * 1024)
    finally:
        client.close()


def _ready(port, wait, *, offline):
    deadline = time.monotonic() + 24
    while time.monotonic() < deadline:
        try:
            code = wait(.05)
        except subprocess.TimeoutExpired:
            pass
        else:
            raise FailedStart(f'大肥鱼启动时退出（代码 {code}），请查看启动日志')
        try:
            status, body = _fetch(port, '/health')
            health = json.loads(body) if status == 200 else {}
            if health.get('starting'):
                continue
            if health.get('app') == 'ALuo' and health.get('fenced') is True:
                if offline and (health.get('wiring') != 'disabled' or health.get('connected')):
                    raise FailedStart('离线验收发现了网络配置')
                status, html = _fetch(port, '/')
                if status != 200 or b'/app.js' not in html:
                    raise FailedStart('无法打开真实工作台')
                return
        except (OSError, HTTPException, ValueError) as error:
            if isinstance(error, FailedStart):
                raise
        time.sleep(.15)
    raise SlowStart('大肥鱼启动超时。当前版本已保留，请查看启动日志并重试')


class Process:
    def __init__(self, wait):
        self._wait = wait

    def wait(self):
        while True:
            try:
                return self._wait(1)
            except subprocess.TimeoutExpired:
                pass


@contextmanager
def workbench(folder, installation, *, probe=False, port=8000, stop_requested=lambda: False):
    binding = {'enabled': False} if probe else installation.binding()
    routes = binding_routes(binding)
    credentials = {}
    if routes:
        model, qq = liveconfig._validate(binding, native_provider=True)
        for ref, name in ((model, 'model'), (qq, 'qq')):
            if ref is not None:
                credentials[name] = installation.vault().get(name)
    payload = json.dumps([binding, credentials, routes], ensure_ascii=False).encode('utf-8')
    media = ()
    if routes:
        from luo import qq_media

        media = tuple(qq_media._FRIEND)
    executable = folder / 'runtime' / 'python.exe'
    profile = sha256(os.fsencode(str(installation.root).casefold())).hexdigest()[:32]
    with AppContainer(profile) as container, open_workbench(0 if probe else port) as listener:
        port = listener.getsockname()[1]
        sid = container.sid_string()
        grant_read(folder, sid)
        errors = installation.root / ('probe.log' if probe else 'startup.log')
        if errors.exists():
            previous = errors.with_suffix('.previous.log')
            os.replace(errors, previous)
        error_fd = native.open_file(errors, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        with tempfile.TemporaryDirectory(prefix='.probe-', dir=installation.root) if probe else _persistent_home(installation) as location:
            home = Path(location) / 'data-live'
            native.private_mkdir(home, app_sid=sid)
            read_request, write_request = os.pipe()
            read_response, write_response = os.pipe()
            with (os.fdopen(read_request, 'rb') as requests,
                  os.fdopen(write_request, 'wb') as child_output,
                  os.fdopen(read_response, 'rb') as child_input,
                  os.fdopen(write_response, 'wb') as responses,
                  os.fdopen(error_fd, 'wb') as log,
                  native.directory(folder), native.directory(home)):
                flags = ['-I', '-S', '-B', '-X', 'utf8', str(folder / 'windows' / 'worker.py')]
                with container.start(executable, flags, directory=home, service=True,
                                     stdio=(child_input, child_output, log)) as (pid, wait):
                    child_input.close()
                    child_output.close()
                    stopping = threading.Event()

                    def broker():
                        try:
                            responses.write(len(payload).to_bytes(4, 'big') + payload)
                            responses.flush()
                            serve_sockets(requests, responses, pid, routes, listener=listener,
                                          stopping=lambda: stopping.is_set() or stop_requested(),
                                          http=network_http if routes else None, media=media)
                        except (OSError, KeyError):
                            pass

                    server = threading.Thread(target=broker, daemon=True)
                    server.start()
                    try:
                        _ready(port, wait, offline=probe)
                        yield Process(wait), f'http://127.0.0.1:{port}/'
                    finally:
                        stopping.set()
                        try:
                            wait(12)
                        except subprocess.TimeoutExpired:
                            print('正常停止超时。Windows 将关闭该隔离进程', file=sys.stderr)
                server.join(3)


@contextmanager
def _persistent_home(installation):
    yield installation.root
