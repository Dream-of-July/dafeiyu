"""Start and inspect the installed workbench with no unsandboxed execution path."""
from contextlib import ExitStack, closing, contextmanager, suppress
from http.client import HTTPConnection, HTTPException
import json
import os
from pathlib import Path
import secrets
import ssl
import subprocess
import sys
import tempfile
import threading
import time
from urllib.parse import urlsplit

from luo import bridge, liveconfig
from platforms import native
from platforms.base import patiently
from . import gateway
from .credentials import reread
from .relay import Relays
from .sandbox import AppContainer
from .socket_broker import fetch_root, keep_roots, open_workbench, serve_sockets


SELF_UPDATE = True
PORT = 8000
ADDRESS = f'http://127.0.0.1:{PORT}/'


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
    if model not in ('model.secret', 'gateway.secret', None) or qq not in ('snowluma.secret', None):
        raise ValueError('Windows 凭据必须保存在 Windows 凭据库中')
    endpoint = binding['provider']
    hosts = {'terra': ('api.openai.com', 443), 'claude': ('api.anthropic.com', 443)}
    if endpoint['lane'] == 'subscription':
        target = ('127.0.0.1', gateway.PORT)
    elif endpoint['lane'] in ('local', 'custom'):
        base = urlsplit(endpoint['base'])
        target = (base.hostname, base.port or 443)
    else:
        target = hosts[endpoint['lane']]
    qq_target = ('127.0.0.1', bridge.parse_url(binding['url'])[0])
    if any(host == '127.0.0.1' and port == PORT
           for host, port in (qq_target, target)):
        raise ValueError('OneBot 和本机模型请使用各自的服务端口')
    if endpoint['lane'] == 'subscription' and qq_target == target:
        raise ValueError('OneBot 端口与订阅网关冲突')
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
    from luo.public_reader import _public_ip

    if type(timeout) not in (int, float) or not 0 < timeout <= 12:
        raise ValueError('invalid network deadline')
    end = time.monotonic() + timeout
    try:
        return _network_http(operation, value, end)
    except ssl.SSLCertVerificationError:
        if operation == 'bili':
            host = urlsplit(value[1]).hostname
        elif operation == 'search':  # Wikinews shares the certificate of Wikipedia.
            host = {'cna': 'www.cna.com.tw', 'nasa': 'images-api.nasa.gov'}.get(value[0], 'zh.wikipedia.org')
        else:
            host = urlsplit(value).hostname
        if not fetch_root((host, 443), _public_ip):
            raise
        return _network_http(operation, value, end)


def _network_http(operation, value, end):
    from luo import events, public_browse, public_reader, web_lookup

    if operation == 'bili':
        from luo import bili_text
        return bili_text.broker_fetch(value, end)
    if operation == 'page':
        return public_reader._request(value, end, lambda: True)
    if operation == 'feed':
        # Chosen by the owner, so the rules for links pasted in a chat do not apply.
        address = events._url(value)
        address = address._replace(path=address.path or '/')
        target = address.path + ('?' + address.query if address.query else '')
        return public_reader._send(address, target, end, lambda: True)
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


def _fetch(port, path, *, readiness=True):
    client = HTTPConnection('127.0.0.1', port, timeout=.6)
    try:
        client.request('GET', path, headers={'X-ALuo-Probe': 'readiness'} if readiness else {})
        response = client.getresponse()
        return response.status, response.read(2 * 1024 * 1024)
    finally:
        client.close()


def health(port):
    """Readiness deliberately reports connected=False. Never use it to decide a rollback."""
    try:
        status, raw = _fetch(port, '/health', readiness=False)
        if status == 200:
            return json.loads(raw)
    except (OSError, HTTPException, ValueError, RecursionError):
        pass
    return None


def connection(data):
    if (not isinstance(data, dict) or data.get('app') != 'ALuo' or data.get('fenced') is not True
            or data.get('starting') or type(data.get('connected')) is not bool):
        return None
    if data.get('wiring') == 'ready':
        return data['connected']
    if data.get('wiring') in ('disabled', 'missing') and not data['connected']:
        return False
    return None


def _ready(port, wait, *, offline, stopping=lambda: False):
    began, patience = time.monotonic(), 40
    while time.monotonic() - began < patience and not stopping():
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
                patience = 120  # It works on it. A large database or a slow disk takes this long.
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


@contextmanager
def keep_open(gateway, *, stopping=lambda: False):
    """Open the gateway and try again until it works. Without it the page still opens and says what is missing."""
    finished, tried = threading.Event(), threading.Event()

    def keep():
        while not finished.is_set():
            try:
                with gateway():
                    tried.set()
                    finished.wait()
            except Exception as error:
                if not tried.is_set():
                    print(f'ChatGPT 订阅网关没有启动：{error}。她暂时无法回复，之后会自动重试', file=sys.stderr, flush=True)
                tried.set()
                finished.wait(60)

    keeper = threading.Thread(target=keep, daemon=True)
    keeper.start()
    try:
        while not tried.wait(.2):  # A wait without a limit would hold back Ctrl+C.
            if stopping():
                raise SlowStart('启动已取消')
        yield
    finally:
        finished.set()
        keeper.join(12)


class Process:
    """The running worker."""

    def __init__(self, wait):
        self.wait = wait
        self._restart = None

    def ask_restart(self):
        self._restart = time.monotonic() + .75  # The page still gets its answer.

    def restarting(self):
        return self._restart is not None and time.monotonic() >= self._restart


def patch_manager(installation, folder, process, updates):
    from .patches import Manager

    class WithOfficialTrial(Manager):
        def command(self, request, cancelled):
            result = super().command(request, cancelled)
            if request == {'op': 'state'} and result['marker'] is None:
                # The existing restart/probation controls also describe official releases.
                result['marker'] = updates.probation()
            return result

    return WithOfficialTrial(installation, folder, process)


@contextmanager
def workbench(folder, installation, *, probe=False, port=PORT, stop_requested=lambda: False):
    binding = {'enabled': False} if probe else installation.binding()
    routes = binding_routes(binding)
    credentials = {}
    if routes:
        model, qq = liveconfig._validate(binding, native_provider=True)
        for ref, name in ((model, 'model'), (qq, 'qq')):
            if ref is not None and ref != 'gateway.secret':
                try:
                    credentials[name] = reread(installation.vault().get, name)
                except (OSError, ValueError) as error:
                    label = {'model': '模型密钥', 'qq': 'OneBot 访问令牌'}[name]
                    raise OSError(f'读不出已保存的{label}，请运行 Manage-Dafeiyu.cmd setup 重新填写') from error
    media = ()
    if routes:
        from luo import avatars, qq_media

        media = (*qq_media._FRIEND, *avatars.HOSTS)
    executable = folder / 'runtime' / 'python.exe'
    from . import patch_state
    helpers = folder if probe else patch_state.helpers(installation, folder)
    profile = installation.profile
    with ExitStack() as services, AppContainer(profile) as container, open_workbench(0 if probe else port) as listener:
        port = listener.getsockname()[1]
        sid = container.sid_string()
        grant_read(folder, sid)
        relays = services.enter_context(closing(Relays()))
        phones = None
        if routes:
            from .phone import Coordinator

            phones = services.enter_context(closing(Coordinator()))
        decode = None
        if not probe and (helpers / 'runtime' / 'media' / 'decode.exe').is_file():
            from . import media as native_media

            decode = services.enter_context(native_media.serve(helpers, profile, grant_read))
        if routes:
            hosts = [(host, 443) for host in media]
            if binding['provider']['lane'] == 'subscription':
                hosts = [(host, 443) for host, _ in gateway.ENDPOINTS] + hosts
            elif routes['model'][0] != '127.0.0.1':
                hosts.insert(0, routes['model'])
            finished = threading.Event()
            services.callback(finished.set)
            threading.Thread(target=keep_roots, args=(dict.fromkeys(hosts), finished), daemon=True).start()
        if routes and binding['provider']['lane'] == 'subscription':
            node = helpers / 'runtime' / 'node' / 'node.exe'
            if not node.is_file():
                raise FailedStart('此安装包缺少订阅网关运行时，请重新安装')
            log = services.enter_context(tempfile.TemporaryFile())
            key = credentials['gateway'] = secrets.token_urlsafe(32)
            services.enter_context(keep_open(lambda: gateway.serve(
                node, helpers, helpers, profile, installation.vault(create=True), log, grant_read=grant_read, key=key),
                stopping=stop_requested))
        from .first_run import Manager as FirstRun
        features = [] if probe else ['updates']
        if routes and not probe:
            features.append('bili-text')
        workshop = None
        if not probe:
            from .workshop_job import available, startup_checks
            installation.workshop_limits = startup_checks(helpers)
            if available(installation.workshop_limits):
                features.append('workshop')
                if SELF_UPDATE:
                    features.append('patches')
        if decode is not None:
            features.extend(('sheets', 'video-budget'))
        if not probe and not routes and not os.path.lexists(installation.root / 'binding.json'):
            features.append('first')
        if not probe and routes:
            with suppress(OSError, ValueError):
                if FirstRun(installation, None).pending():
                    features.append('model')
        payload = json.dumps([binding, credentials, routes, port, features], ensure_ascii=False).encode('utf-8')
        errors = installation.root / ('probe.log' if probe else 'startup.log')
        if errors.exists():
            previous = errors.with_suffix('.previous.log')
            patiently(os.replace, errors, previous, seconds=10)
        error_fd = native.open_file(errors, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        with (tempfile.TemporaryDirectory(prefix='.probe-', dir=installation.root, ignore_cleanup_errors=True)
              if probe else _persistent_home(installation)) as location:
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
                with container.start(executable, flags, directory=home, service=True, processes=4,  # small tools run in children
                                     stdio=(child_input, child_output, log)) as (pid, wait):
                    child_input.close()
                    child_output.close()
                    stopping = threading.Event()
                    process = Process(wait)
                    process.health = lambda: health(port)
                    setup = (FirstRun(installation, process.ask_restart)
                             if 'first' in features or 'model' in features else None)
                    updates = None
                    if not probe:
                        from .updater import Manager as UpdateManager
                        if not hasattr(installation, 'updates'):
                            installation.updates = UpdateManager(installation)
                        updates = installation.updates
                        updates.attach(process.ask_restart, health=process.health)

                    if 'workshop' in features:
                        from .workshop_service import Service
                        patches = None
                        if 'patches' in features:
                            patches = services.enter_context(closing(patch_manager(installation, folder, process, updates)))
                        denied = dict(routes)
                        if 'gateway' in credentials:
                            denied.update({host: (host, 443) for host, _ in gateway.ENDPOINTS})
                        workshop = Service(helpers, home, denied, patches)

                    def choose(argument):
                        """Groups or the owner from the workbench. Without them it asks for the restart."""
                        try:
                            if argument:
                                installation.choose(json.loads(argument))
                            else:
                                process.ask_restart()
                            return True
                        except (OSError, KeyError, TypeError, ValueError, RecursionError):
                            return False

                    def broker():
                        try:
                            responses.write(len(payload).to_bytes(4, 'big') + payload)
                            responses.flush()
                            serve_sockets(requests, responses, pid, routes, relays, listener=listener,
                                          stopping=lambda: (stopping.is_set() or process.restarting()
                                                            or stop_requested()),
                                          choose=choose if routes else None,
                                          http=network_http if routes else None, media=media, decode=decode,
                                          phones=phones, setup=setup, updates=updates, workshop=workshop)
                        except (OSError, KeyError):
                            pass
                        finally:
                            # A closed channel ends the service. Silence would leave it waiting.
                            with suppress(OSError):
                                responses.close()

                    server = threading.Thread(target=broker, daemon=True)
                    server.start()
                    try:
                        _ready(port, wait, offline=probe, stopping=stop_requested)
                        yield process, f'http://127.0.0.1:{port}/'
                    finally:
                        stopping.set()
                        if updates is not None:
                            updates.close()
                        try:
                            wait(12)
                        except subprocess.TimeoutExpired:
                            print('正常停止超时。Windows 将关闭该隔离进程', file=sys.stderr)
                server.join(3)


@contextmanager
def _persistent_home(installation):
    yield installation.root
