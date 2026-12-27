"""Container PID 1: directories, config import, releases, bridges, workers.

Tier selection:
- root                           -> docker-uid (UID drop + RLIMITs)
- root, DAFEIYU_BWRAP=1 and the
  bwrap probe passes             -> docker-bwrap
- non-root (cannot drop 3 UIDs)  -> refuse, unless DAFEIYU_ALLOW_SINGLE_USER=1
                                    (docker-single-user: pictures are decoded in the app)

CLI helper subcommands (setup, status, show-token, rollback, smoke) are also
dispatched here so ``docker compose run --rm dafeiyu setup`` works directly.
"""
import hashlib
import http.client
import http.server
import ipaddress
import json
import os
import secrets
import shutil
import signal
import struct
import subprocess
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from docker import fence as fence_mod
from docker.broker import Broker, MediaServer, Refused
from docker.console_proxy import Facade, serve as serve_facade
from docker.manager import Manager
from docker.netbridge import start_bridges
from docker.setup_service import DEFAULT_BRIDGE
from docker.setup import EXAMPLE, UPSTREAMS, binding, environment, subscription_files

DATA = Path(os.environ.get('DAFEIYU_DATA') or '/data')
BASE = Path(os.environ.get('DAFEIYU_BASE') or '/opt/dafeiyu-base')
CONFIG = Path(os.environ.get('DAFEIYU_CONFIG') or '/config')
STOP = threading.Event()
RESTART = threading.Event()
WORKER = {'proc': None}


def log(message):
    print(f'dafeiyu: {message}', flush=True)


def _env_port(name, default):
    try:
        value = int(os.environ.get(name) or default)
    except ValueError:
        return default
    return value if 1 <= value <= 65535 else default


def _atomic_private(path, data, uid=10001, gid=10001):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    tmp = path.with_name('.' + path.name + '.' + secrets.token_hex(4))
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        view = memoryview(data)
        while view:
            view = view[os.write(fd, view):]
        os.fsync(fd)
    finally:
        os.close(fd)
    if os.geteuid() == 0:
        os.chown(tmp, uid, gid)
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


def _chown(path, uid, gid, mode):
    if os.geteuid() != 0:
        return
    if path.is_symlink():
        # Root would hand over whatever the link points to.
        raise SystemExit(f'dafeiyu: {path} 是一个链接，已停止启动。请把它换回普通文件夹。')
    try:
        os.chown(path, uid, gid)
        os.chmod(path, mode)
    except OSError:
        pass


def bind_address():
    """With host networking there is no port mapping to keep the login page off the local network."""
    host = os.environ.get('DAFEIYU_NETWORK_MODE') == 'host'
    return os.environ.get('DAFEIYU_BIND') or ('127.0.0.1' if host else '0.0.0.0')


def init_dirs(manager):
    DATA.mkdir(parents=True, exist_ok=True)
    _chown(DATA, 0, 0, 0o711)
    staging = DATA / 'staging'
    if staging.exists() and not staging.is_symlink():
        shutil.rmtree(staging, ignore_errors=True)
    staging.mkdir(mode=0o711, exist_ok=True)
    _chown(staging, 0, 0, 0o711)
    (DATA / 'releases').mkdir(mode=0o750, exist_ok=True)
    _chown(DATA / 'releases', 0, 10001, 0o750)
    (DATA / 'run').mkdir(mode=0o711, exist_ok=True)
    _chown(DATA / 'run', 0, 0, 0o711)
    run_tmp = DATA / 'run/tmp'
    shutil.rmtree(run_tmp, ignore_errors=True)  # what the last run left
    run_tmp.mkdir(parents=True, mode=0o700, exist_ok=True)
    _chown(run_tmp, 10001, 10001, 0o700)
    gateway = DATA / 'run/gateway'
    gateway.mkdir(parents=True, mode=0o700, exist_ok=True)
    _chown(gateway, 10001, 10001, 0o700)
    boxes = DATA / 'run/workshop-box'
    if boxes.exists() and not boxes.is_symlink():
        shutil.rmtree(boxes, ignore_errors=True)
    boxes.mkdir(parents=True, mode=0o711, exist_ok=True)
    _chown(boxes, 0, 0, 0o711)
    # data-live stays 0700 dafeiyu:dafeiyu so web/plan.mjs and workshop.py
    # pass natively; workshop runs inside staged boxes with zero access here.
    home = manager.HOME
    home.mkdir(mode=0o700, parents=True, exist_ok=True)
    _chown(home, 10001, 10001, 0o700)
    workshop = home / 'workshop'
    workshop.mkdir(mode=0o700, exist_ok=True)
    _chown(workshop, 10001, 10001, 0o700)
    if not manager.MARKER.exists():
        manager.MARKER.touch(mode=0o600)
    _chown(manager.MARKER, 0, 0, 0o600)


def import_config(manager):
    """Copy new or changed files from /config. An unchanged one must not undo what the workbench saved."""
    home = manager.HOME
    record = manager.ROOT / 'imported.json'
    seen = manager.read_or(record, {})
    sdk = None
    for source in sorted(CONFIG.iterdir()) if CONFIG.is_dir() else ():
        if source.name == '_sdk_local.json':
            sdk = source
            continue
        if source.name != 'live.json' and not source.name.endswith('.secret'):
            continue
        try:
            if source.is_symlink() or not source.is_file() or source.stat().st_size > 65536:
                raise ValueError('not a small regular file')
            doc = source.read_bytes()
            digest = hashlib.sha256(doc).hexdigest()
            if seen.get(source.name) == digest and (home / source.name).exists():
                continue
            if source.name == 'live.json':
                json.loads(doc)
            _atomic_private(home / source.name, doc)
            if source.name == 'live.json':
                (home / 'setup.json').unlink(missing_ok=True)
                (home / DEFAULT_BRIDGE).unlink(missing_ok=True)
            seen[source.name] = digest
            log(f'已导入 {source.name}。')
        except (OSError, ValueError):
            log(f'配置导入失败：{source.name}，已跳过。')
    if seen:
        manager.write(record, seen)
    if (home / 'live.json').exists():
        return sdk
    answers = dict(bot=os.environ.get('DAFEIYU_BOT_QQ', ''), owner=os.environ.get('DAFEIYU_OWNER_QQ', ''),
                   rooms=os.environ.get('DAFEIYU_ROOMS', ''))
    if not all(answers.values()):
        log('尚未配置。请运行 docker compose run --rm dafeiyu setup。')
        return sdk
    try:
        lane = os.environ.get('DAFEIYU_MODEL_LANE', '')
        files = binding(lane=lane,
                        key=environment('DAFEIYU_MODEL_KEY'), access=environment('DAFEIYU_ONEBOT_TOKEN'),
                        model=os.environ.get('DAFEIYU_MODEL_NAME', ''),
                        owner_name=os.environ.get('DAFEIYU_OWNER_NAME', ''),
                        owner_pronoun=os.environ.get('DAFEIYU_OWNER_PRONOUN', ''), **answers)
        if lane == 'subscription':
            files = subscription_files(home, files)
    except (ValueError, OSError) as error:
        log(f'环境变量里的配置有误，未生成配置：{error}')
        return sdk
    for name, data in files.items():
        _atomic_private(home / name, data)
    (home / 'setup.json').unlink(missing_ok=True)
    (home / DEFAULT_BRIDGE).unlink(missing_ok=True)
    log('已从环境变量生成配置。')
    return sdk


def console_token():
    value = environment('DAFEIYU_CONSOLE_TOKEN')
    if value:
        return value
    path = DATA / '.console.token'
    if path.is_file() and not path.is_symlink():
        try:
            stored = path.read_text().strip()
            if stored:
                return stored
        except OSError:
            pass
    token = secrets.token_hex(32)
    _atomic_private(path, (token + '\n').encode(), uid=0, gid=0)
    log('已生成工作台口令。查看：docker compose exec dafeiyu python3 docker/setup.py show-token')
    return token


def probe_internal(port, secret, *, readiness=True):
    conn = http.client.HTTPConnection('127.0.0.1', port, timeout=2)
    try:
        headers = {'X-Dafeiyu-Internal': secret, 'Host': f'127.0.0.1:{port}'}
        if readiness:
            headers['X-ALuo-Probe'] = 'readiness'
        conn.request('GET', '/health', headers=headers)
        response = conn.getresponse()
        if response.status != 200:
            return None
        data = json.loads(response.read(16384))
        return data if isinstance(data, dict) else None
    except Exception:
        return None
    finally:
        conn.close()


def _parse_advertise(raw):
    if not raw:
        return None
    ip_text, _, prefix_text = raw.partition('/')
    try:
        addr = ipaddress.IPv4Address(ip_text.strip())
        prefix = int(prefix_text.strip() or 24)
    except ValueError:
        return None
    if not (addr.is_private and not addr.is_loopback and not addr.is_unspecified and 0 < prefix <= 32):
        return None
    return [str(addr), prefix]


def phone_mode():
    raw = os.environ.get('DAFEIYU_LAN_ADVERTISE_IP', '').strip()
    if raw:
        parsed = _parse_advertise(raw)
        if parsed:
            return 'bridge', parsed
        log('DAFEIYU_LAN_ADVERTISE_IP 须为局域网 IPv4/前缀（如 192.168.1.50/24），已忽略。')
    if os.environ.get('DAFEIYU_NETWORK_MODE') == 'host':
        return 'host', None
    if Path('/.dockerenv').exists():
        # Bridge without an advertised LAN address: never expose container eth0.
        return 'bridge', None
    return 'host', None


def spawn_worker(manager, release, tier, broker, media, internal_port):
    home = manager.HOME
    gateway_dir = manager.stage_gateway(release, DATA / 'run/gateway')
    secret = secrets.token_hex(32)
    mode, advertise = phone_mode()
    if mode == 'bridge' and not advertise:
        log('手机扫码：bridge 模式未设置 DAFEIYU_LAN_ADVERTISE_IP，扫码不可用。')
    node_path = shutil.which('node') or ''
    packet = {
        'internal_secret': secret,
        'internal_port': internal_port,
        'home': str(home),
        'gateway_dir': str(gateway_dir),
        'phone_port': _env_port('DAFEIYU_PHONE_PORT', 18768),
        'tier': tier,
        'advertise': advertise,
        'phone_mode': mode,
        'media_fd': media.client.fileno(),
        'setup_port': broker.setup_port,
        'files': broker.files and broker.workshop,
        'workshop': broker.workshop,
        'self_update': broker.self_update,
    }
    env = {
        'PATH': '/usr/local/bin:/usr/bin:/bin',
        'HOME': str(home),
        'TMPDIR': str(DATA / 'run/tmp'),
        'LANG': 'en_US.UTF-8',
        'PYTHONDONTWRITEBYTECODE': '1',
        'ALUO_BROKER_FD': str(broker.client.fileno()),
        'ALUO_MEDIA_FD': str(media.client.fileno()),
        'ALUO_NODE': node_path,
        'ALUO_TUNNEL': '0',
    }
    proc = subprocess.Popen(
        [sys.executable, '-I', '-B', str(Path(release) / 'docker/worker.py')],
        stdin=subprocess.PIPE, stdout=None, stderr=None, cwd=str(home), env=env,
        start_new_session=True, pass_fds=(broker.client.fileno(), media.client.fileno()),
        preexec_fn=None if tier == 'docker-single-user' else fence_mod.preexec_for('dafeiyu', with_limits=False),
    )
    body = json.dumps(packet).encode()
    try:
        with proc.stdin:
            proc.stdin.write(struct.pack('!I', len(body)) + body)
            proc.stdin.flush()
    except OSError:
        stop_worker(proc, grace=0)
        raise
    broker.health = lambda: probe_internal(internal_port, secret, readiness=False)
    WORKER['proc'] = proc
    return proc, secret


def stop_worker(proc, grace=45):
    """End the worker and its model gateway, also when the worker itself has already crashed."""
    if proc is None:
        return
    for sign, seconds in ((signal.SIGTERM, grace), (signal.SIGKILL, 5)):
        try:
            os.killpg(proc.pid, sign)
        except (ProcessLookupError, PermissionError):
            pass
        try:
            proc.wait(timeout=seconds)
        except subprocess.TimeoutExpired:
            pass


def oauth_proxy(port):
    class OAuth(http.server.BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def _reject(self, code=404):
            body = b'not found\n'
            self.send_response(code)
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            if self.path.split('?', 1)[0] != '/auth/callback':
                return self._reject(404)
            conn = http.client.HTTPConnection('127.0.0.1', 18766, timeout=15)
            try:
                conn.request('GET', self.path, headers={'Host': '127.0.0.1:18766'})
                response = conn.getresponse()
                data = response.read(65536)
                status = response.status
                headers = [(k, v) for k, v in response.getheaders()
                           if k.lower() not in ('transfer-encoding', 'connection', 'content-length')]
            except (OSError, http.client.HTTPException):
                body = b'bad gateway\n'
                self.send_response(502)
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            finally:
                conn.close()
            self.send_response(status)
            for key, value in headers:
                self.send_header(key, value)
            self.send_header('Content-Length', str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        do_POST = do_PUT = do_DELETE = do_PATCH = do_HEAD = _reject

    server = http.server.ThreadingHTTPServer((bind_address(), port), OAuth)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True, name='dafeiyu-oauth').start()
    return server


def _is_ready(data):
    return isinstance(data, dict) and data.get('starting') is not True and data.get('app') == 'ALuo'


def watch(proc, port, secret, manager, trial, facade, *, startup_timeout=120):
    """Mirror ``mac/manager.py:watch()`` using monotonic time exclusively."""
    began = time.monotonic()
    ready = wired = False
    silent = None
    next_probe = 0
    misses = 0
    while True:
        if STOP.is_set():
            return 'stop', ''
        if proc.poll() is not None:
            return ('failed', '新版本进程在观察期内退出') if trial else ('exit', '')
        elapsed = time.monotonic() - began
        data = None
        up = False
        probing = trial or not ready or elapsed >= next_probe
        if probing:
            data = probe_internal(port, secret, readiness=False) if trial else probe_internal(port, secret)
            up = _is_ready(data)
            next_probe = elapsed + 5
            if up and not ready and proc.poll() is None:
                ready = True
                facade.set_worker(secret, True)
                log('工作台已就绪。')
        if trial:
            patience = int(trial.get('health_seconds') or 60)
            ready_limit = int(trial.get('ready_seconds') or 120)
            probation = int(trial.get('probation_seconds') or 600)
            starting = not ready and bool(data) and data.get('starting') is True
            silent = None if up or starting else time.monotonic() if silent is None else silent
            wired = wired or bool(up and data.get('wiring') == 'ready' and data.get('connected') is True)
            needed = trial.get('require_ready', True) is not False
            reason = manager.complaint(trial)
            if reason:
                return 'failed', reason
            if not ready and silent is not None and time.monotonic() - silent > patience:
                return 'failed', f'新版本启动后 {patience} 秒内 health 没有响应'
            if ready and silent is not None and time.monotonic() - silent > patience:
                return 'failed', f'新版本的 health 连续 {patience} 秒没有响应'
            if not ready and elapsed > ready_limit:
                return 'failed', '新版本没有在限时内完成启动'
            if needed and not wired and elapsed > ready_limit:
                return 'failed', '新版本没有在限时内恢复配置就绪和 QQ 连接'
            if elapsed >= probation and up and (wired or not needed):
                manager.settle(trial, 'kept', '试用期通过')
                log('自更新试用期通过。')
                trial = None
        elif ready:
            if probing:
                misses = 0 if up else misses + 1
                if misses >= 3:
                    facade.set_worker(secret, False)
                    return 'exit', '工作台 health 连续无响应'
            if RESTART.is_set():
                return 'restart', ''
        elif elapsed > startup_timeout:
            return 'exit', '启动超时'
        if RESTART.is_set():
            return 'restart', ''
        STOP.wait(0.5 if ready else 0.25)


def bridge_specs(home):
    specs = [(os.environ.get(variable, ''), port) for _, variable, port in UPSTREAMS]
    host = os.environ.get('DAFEIYU_NETWORK_MODE') == 'host'
    # Never redirect an existing CLI/imported binding to a guessed destination.
    default = not host and not specs[0][0] and (
        not os.path.lexists(home / 'live.json') or (home / DEFAULT_BRIDGE).is_file())
    if default:
        specs[0] = ('host.docker.internal:3001', specs[0][1])
    return specs, default


def setup_port(specs, bridges):
    from docker.netbridge import RESERVED, parse_upstream
    upstream, port = specs[0]
    if port in RESERVED or port == specs[1][1] or port in (
            _env_port('DAFEIYU_PORT', 18765), _env_port('DAFEIYU_INTERNAL_PORT', 18770),
            _env_port('DAFEIYU_PHONE_PORT', 18768), _env_port('DAFEIYU_OAUTH_PROXY_PORT', 18769)):
        return None
    if not upstream:
        return port if os.environ.get('DAFEIYU_NETWORK_MODE') == 'host' else None
    try:
        target = parse_upstream(upstream, port)
    except ValueError:
        return None
    return port if any(b.local_port == port and (b.host, b.port) == target for b in bridges) else None


def check_workshop(broker):
    from docker import file_service, workshop_run
    broker.workshop = broker.files = broker.self_update = False
    if broker.single_user:
        return
    isolated = workshop_run.available(broker.base)
    documents = file_service.available(broker.m)
    if isolated and documents and workshop_run.WORKSHOP_VERIFIED:
        broker.workshop = broker.files = True
        broker.self_update = workshop_run.SELF_UPDATE_VERIFIED


def before_switch(manager, broker, current):
    trial = manager.pending()
    if trial and trial['from_release'] == current:
        try:
            trial['require_ready'] = broker.qq_baseline()
        except Refused as error:
            manager.settle(trial, 'aborted', str(error))
            log(str(error))
            return
        manager.write(manager.PENDING, trial)


def rollback_trial(manager, trial, reason):
    manager.record_rollback(trial, reason)
    manager.restack(trial['from_release'], drop=trial['to_release'])
    manager.settle(trial, 'rolled_back', reason)


def main():
    if len(sys.argv) >= 2 and sys.argv[1] in ('setup', 'status', 'show-token', 'rollback', 'smoke'):
        from docker import setup as cli
        return cli.main(sys.argv)

    os.umask(0o077)
    single_env = os.environ.get('DAFEIYU_ALLOW_SINGLE_USER') == '1'
    if os.geteuid() != 0 and not single_env:
        log('当前不是 root：无法建立三用户隔离，已拒绝启动。或显式设置 DAFEIYU_ALLOW_SINGLE_USER=1。')
        return 2
    if os.geteuid() == 0:
        use_bwrap = fence_mod.check_bwrap()
        tier = 'docker-bwrap' if use_bwrap else 'docker-uid'
    else:
        use_bwrap = False
        tier = 'docker-single-user'
    single = tier == 'docker-single-user'
    log(f'启动档位：{tier}')

    manager = Manager(DATA, base=BASE)
    init_dirs(manager)
    sdk = import_config(manager)

    # Base release sync / image upgrade settlement / image tag rollback.
    pin = os.environ.get('DAFEIYU_PIN_RELEASE') == '1'
    prev_release = manager.current_release()
    release_name, switched = manager.sync_base(BASE, sdk_local=sdk, pin=pin)
    if not prev_release:
        log(f'已装入基础版本 {release_name}。')
    elif switched:
        log(f'镜像基底已切换到 {release_name}。')
    release = manager.release_path(release_name)

    def on_restart():
        RESTART.set()

    def qq_status():
        return {'running': any(b.local_port == _env_port('DAFEIYU_ONEBOT_LOCAL_PORT', 3001)
                               for b in bridges), 'valid': True}

    def bridge_failed(upstream, port, error):
        name, variable = next(row[:2] for row in UPSTREAMS if row[2] == port)
        log(f'{name}没有接上：' + (f'{variable} 填错了。{EXAMPLE}' if isinstance(error, ValueError) else str(error)))

    specs, default = bridge_specs(manager.HOME)
    bridges = start_bridges(specs, bridge_failed)
    broker = Broker(manager, release, single_user=single, use_bwrap=use_bwrap,
                    on_restart=on_restart, qq_status=qq_status, base=BASE,
                    setup_port=setup_port(specs, bridges), default_bridge=default)
    check_workshop(broker)
    broker.start()
    media = MediaServer(release, single_user=single, use_bwrap=use_bwrap)
    media.start()

    internal_port = _env_port('DAFEIYU_INTERNAL_PORT', 18770)
    public_port = _env_port('DAFEIYU_PORT', 18765)
    token = console_token()
    facade = Facade(token, internal_port, tier,
                    allowed_hosts=[h.strip() for h in os.environ.get('DAFEIYU_ALLOWED_HOSTS', '').split(',') if h.strip()],
                    behind_https=os.environ.get('DAFEIYU_BEHIND_HTTPS') == '1')
    facade_server = serve_facade(facade, public_port, bind=bind_address())
    oauth_server = None
    if os.environ.get('DAFEIYU_OAUTH_CALLBACK_PROXY') == '1':
        oauth_server = oauth_proxy(_env_port('DAFEIYU_OAUTH_PROXY_PORT', 18769))

    def handle(signum, frame):
        STOP.set()
        RESTART.set()
    signal.signal(signal.SIGTERM, handle)
    signal.signal(signal.SIGINT, handle)

    exit_code = 0
    proc = None
    try:
        while not STOP.is_set():
            RESTART.clear()
            current = manager.current_release()
            trial = manager.pending()
            if trial and current not in (trial['from_release'], trial['to_release']):
                manager.settle(trial, 'aborted', '版本已被手动更换，这次更新作废。')
                trial = None
            active_trial = trial if (trial and trial['to_release'] == current) else None
            release = manager.release_path(current)
            broker.release = release
            media.release = release

            facade.set_worker('', False)
            try:
                proc, secret = spawn_worker(manager, release, tier, broker, media, internal_port)
            except (OSError, subprocess.SubprocessError) as error:
                if active_trial:
                    rollback_trial(manager, active_trial, f'新版本启动失败 (errno={getattr(error, "errno", None)})')
                    log(f'新版本启动失败，已回滚到 {active_trial["from_release"]}。')
                    continue
                log(f'工作进程启动失败 (errno={getattr(error, "errno", None)})。')
                exit_code = 1
                break

            facade.set_worker(secret, False)
            why, reason = watch(proc, internal_port, secret, manager, active_trial, facade)
            if why == 'restart' and not STOP.is_set():
                before_switch(manager, broker, current)
            facade.set_worker('', False)
            stop_worker(proc)
            proc = None

            if why == 'stop' or STOP.is_set():
                break
            if why == 'failed' and active_trial:
                rollback_trial(manager, active_trial, reason)
                log(f'已回滚到 {active_trial["from_release"]}：{reason}')
                continue
            if why == 'restart':
                # Advance if a staged self-update is waiting for current release.
                trial = manager.pending()
                if trial and trial['from_release'] == current:
                    target_name = trial['to_release']
                    try:
                        target_path = manager.release_path(target_name)
                        if manager.fingerprint(target_path) != target_name:
                            raise ValueError('fingerprint mismatch')
                        if manager.UNHEALTHY.exists():
                            manager.UNHEALTHY.unlink()
                        manager.restack(target_name)
                        log(f'切换到试用版本 {target_name}。')
                    except Exception:
                        manager.settle(trial, 'aborted', '待启用版本校验失败，已取消。')
                elif trial and trial['to_release'] == current:
                    complaint = manager.complaint(trial)
                    if complaint:
                        rollback_trial(manager, trial, complaint)
                        log(f'已回滚到 {trial["from_release"]}：{complaint}')
                continue
            # Non-probation exit/timeout: fail fast so Docker restart/alerting surfaces it.
            log(f'工作进程异常退出或启动超时：{reason or "exit"}')
            exit_code = 1
            break
    finally:
        facade.set_worker('', False)
        stop_worker(proc)
        media.close()
        broker.close()
        for bridge in bridges:
            bridge.close()
        facade_server.shutdown()
        facade_server.server_close()
        if oauth_server:
            oauth_server.shutdown()
            oauth_server.server_close()
    return exit_code


if __name__ == '__main__':
    raise SystemExit(main())
