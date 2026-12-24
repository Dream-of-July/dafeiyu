"""Container PID 1: directories, config import, releases, bridges, workers.

Tier selection:
- root + bwrap probe passes      -> docker-bwrap
- root without bwrap             -> docker-uid (UID drop + RLIMITs)
- non-root (cannot drop 3 UIDs)  -> refuse, unless DAFEIYU_ALLOW_SINGLE_USER=1
                                    (docker-single-user: no workshop/selfupdate)

CLI helper subcommands (setup, status, show-token, rollback, smoke) are also
dispatched here so ``docker compose run --rm dafeiyu setup`` works directly.
"""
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
from docker.broker import Broker, MediaServer
from docker.console_proxy import Facade, serve as serve_facade
from docker.manager import Manager
from docker.netbridge import start_bridges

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


def _secret_from_env(*names):
    for name in names:
        file_value = os.environ.get(name + '_FILE')
        if file_value:
            try:
                return Path(file_value).read_text().strip()
            except OSError:
                pass
        if os.environ.get(name):
            return os.environ[name]
    return ''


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


def _chown(path, uid, gid, mode=None):
    if os.geteuid() != 0:
        return
    try:
        os.chown(path, uid, gid)
        if mode is not None:
            os.chmod(path, mode)
    except OSError:
        pass


def init_dirs(manager):
    DATA.mkdir(parents=True, exist_ok=True)
    _chown(DATA, 0, 0, 0o711)
    (DATA / 'staging').mkdir(mode=0o711, exist_ok=True)
    _chown(DATA / 'staging', 0, 0, 0o711)
    (DATA / 'releases').mkdir(mode=0o750, exist_ok=True)
    _chown(DATA / 'releases', 0, 10001, 0o750)
    (DATA / 'run').mkdir(mode=0o711, exist_ok=True)
    _chown(DATA / 'run', 0, 0, 0o711)
    run_tmp = DATA / 'run/tmp'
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
    home = manager.HOME
    sdk = None
    if CONFIG.is_dir():
        for source in sorted(CONFIG.iterdir()):
            if source.name == '_sdk_local.json':
                sdk = source
                continue
            if source.name == 'live.json' or source.name.endswith('.secret'):
                if source.is_file() and not source.is_symlink() and source.stat().st_size <= 65536:
                    try:
                        doc = source.read_bytes()
                        if source.name == 'live.json':
                            json.loads(doc)
                        _atomic_private(home / source.name, doc)
                    except (OSError, ValueError):
                        log(f'配置导入失败：{source.name}，已跳过。')
    if (home / 'live.json').exists():
        return sdk
    bot = os.environ.get('DAFEIYU_BOT_QQ', '').strip()
    owner = os.environ.get('DAFEIYU_OWNER_QQ', '').strip()
    rooms = [r.strip() for r in os.environ.get('DAFEIYU_ROOMS', '').split(',') if r.strip()]
    if not bot or not owner or not rooms:
        log('尚未配置：请挂载 /config、运行 setup，或设置 DAFEIYU_ 环境变量。')
        return sdk
    lane = os.environ.get('DAFEIYU_MODEL_LANE') or 'local'
    models = {'terra': 'gpt-6.1-terra', 'claude': 'claude-sonnet-5-5'}
    model_key = _secret_from_env('DAFEIYU_MODEL_KEY')
    if lane in models and not model_key:
        log(f'线路 {lane} 需要 DAFEIYU_MODEL_KEY 或 DAFEIYU_MODEL_KEY_FILE，未生成配置。')
        return sdk
    if lane == 'local':
        provider = {'lane': 'local', 'model': os.environ.get('DAFEIYU_MODEL_NAME') or 'local',
                    'base': f"http://127.0.0.1:{_env_port('DAFEIYU_MODEL_LOCAL_PORT', 11434)}/v1",
                    'consent': True}
    else:
        provider = {'lane': lane, 'model': os.environ.get('DAFEIYU_MODEL_NAME') or models.get(lane, lane),
                    'consent': True}
    if model_key:
        provider['key'] = {'file': 'model.secret'}
        _atomic_private(home / 'model.secret', (model_key.strip() + '\n').encode())
    access = _secret_from_env('DAFEIYU_ONEBOT_TOKEN')
    doc = {'enabled': True, 'send': True, 'old_sender_stopped': True,
           'bot': bot, 'owner': owner, 'rooms': rooms,
           'url': f"ws://127.0.0.1:{_env_port('DAFEIYU_ONEBOT_LOCAL_PORT', 3001)}/",
           'provider': provider}
    if os.environ.get('DAFEIYU_OWNER_NAME'):
        doc['owner_name'] = os.environ['DAFEIYU_OWNER_NAME']
    if os.environ.get('DAFEIYU_OWNER_PRONOUN'):
        doc['owner_pronoun'] = os.environ['DAFEIYU_OWNER_PRONOUN']
    if access:
        doc['access'] = {'file': 'snowluma.secret'}
        _atomic_private(home / 'snowluma.secret', (access.strip() + '\n').encode())
    _atomic_private(home / 'live.json', json.dumps(doc, ensure_ascii=False).encode())
    log('已从环境变量生成配置。')
    return sdk


def console_token():
    value = _secret_from_env('DAFEIYU_CONSOLE_TOKEN')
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
    log('已生成控制台口令，请用 show-token 查看。')
    return token


def probe_internal(port, secret):
    conn = http.client.HTTPConnection('127.0.0.1', port, timeout=2)
    try:
        conn.request('GET', '/health', headers={
            'X-Dafeiyu-Internal': secret, 'X-ALuo-Probe': 'readiness',
            'Host': f'127.0.0.1:{port}'})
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
        proc.stdin.write(struct.pack('!I', len(body)) + body)
        proc.stdin.flush()
    finally:
        proc.stdin.close()
    WORKER['proc'] = proc
    return proc, secret


def stop_worker(proc, grace=8):
    if proc is None or proc.poll() is not None:
        return
    try:
        os.killpg(proc.pid, signal.SIGTERM)
    except (ProcessLookupError, PermissionError):
        pass
    try:
        proc.wait(timeout=grace)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
        proc.wait(timeout=5)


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

    server = http.server.ThreadingHTTPServer(('0.0.0.0', port), OAuth)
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
    while True:
        if STOP.is_set():
            return 'stop', ''
        if proc.poll() is not None:
            return ('failed', '新版本进程在观察期内退出') if trial else ('exit', '')
        elapsed = time.monotonic() - began
        data = None
        up = False
        if trial or not ready:
            data = probe_internal(port, secret)
            up = _is_ready(data)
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
            if RESTART.is_set():
                return 'restart', ''
        elif elapsed > startup_timeout:
            return 'exit', '启动超时'
        if RESTART.is_set():
            return 'restart', ''
        STOP.wait(0.5 if ready else 0.25)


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
        bwrap_pref = os.environ.get('DAFEIYU_BWRAP')
        use_bwrap = False if bwrap_pref == '0' else fence_mod.check_bwrap()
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
    current = manager.current_release()
    if not current or not (manager.RELEASES / current).is_dir():
        name = manager.install_tree(BASE, sdk_local=sdk, push=True)
        manager.write(manager.BASE_RECORD, {'release': name})
        log(f'已装入基础版本 {name}。')
    else:
        staged_name, _target = manager.stage(BASE, sdk_local=sdk)
        recorded = (manager.read_or(manager.BASE_RECORD, {}) or {}).get('release')
        if staged_name != recorded and not pin:
            trial = manager.pending()
            if trial:
                manager.settle(trial, 'aborted', '镜像升级取代试用中的自更新')
                log('试用中的自更新已结算为 aborted。')
            manager.restack(staged_name)
            manager.write(manager.BASE_RECORD, {'release': staged_name})
            log(f'镜像基底已切换到 {staged_name}。')
    release_name = manager.current_release()
    release = manager.release_path(release_name)

    def on_restart():
        RESTART.set()

    def qq_status():
        return {'running': any(b.local_port == _env_port('DAFEIYU_ONEBOT_LOCAL_PORT', 3001)
                               for b in bridges), 'valid': True}

    bridges = start_bridges([
        (os.environ.get('DAFEIYU_ONEBOT_UPSTREAM', ''), _env_port('DAFEIYU_ONEBOT_LOCAL_PORT', 3001)),
        (os.environ.get('DAFEIYU_MODEL_UPSTREAM', ''), _env_port('DAFEIYU_MODEL_LOCAL_PORT', 11434)),
    ])
    broker = Broker(manager, release, single_user=single, use_bwrap=use_bwrap,
                    on_restart=on_restart, qq_status=qq_status, base=BASE)
    broker.start()
    media = MediaServer(release, single_user=single, use_bwrap=use_bwrap)
    media.start()

    internal_port = _env_port('DAFEIYU_INTERNAL_PORT', 18770)
    public_port = _env_port('DAFEIYU_PORT', 18765)
    token = console_token()
    facade = Facade(token, internal_port, tier,
                    allowed_hosts=[h.strip() for h in os.environ.get('DAFEIYU_ALLOWED_HOSTS', '').split(',') if h.strip()],
                    behind_https=os.environ.get('DAFEIYU_BEHIND_HTTPS') == '1')
    facade_server = serve_facade(facade, public_port)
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
            except OSError as error:
                if active_trial:
                    manager.record_rollback(active_trial, f'新版本启动失败 (errno={error.errno})')
                    manager.settle(active_trial, 'rolled_back', f'新版本启动失败 (errno={error.errno})')
                    manager.restack(active_trial['from_release'], drop=active_trial['to_release'])
                    log(f'新版本启动失败，已回滚到 {active_trial["from_release"]}。')
                    continue
                log(f'工作进程启动失败 (errno={error.errno})。')
                exit_code = 1
                break

            facade.set_worker(secret, False)
            why, reason = watch(proc, internal_port, secret, manager, active_trial, facade)
            facade.set_worker('', False)
            stop_worker(proc)
            proc = None

            if why == 'stop' or STOP.is_set():
                break
            if why == 'failed' and active_trial:
                manager.record_rollback(active_trial, reason)
                manager.settle(active_trial, 'rolled_back', reason)
                manager.restack(active_trial['from_release'], drop=active_trial['to_release'])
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
                        manager.record_rollback(trial, complaint)
                        manager.settle(trial, 'rolled_back', complaint)
                        manager.restack(trial['from_release'], drop=trial['to_release'])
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
