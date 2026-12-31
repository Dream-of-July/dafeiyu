"""Per-user, local-only ALuo release manager. No login agents or PID files."""
from __future__ import annotations

import argparse
from collections import deque
from contextlib import contextmanager
import fcntl
import hashlib
import http.client
import importlib.util
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import signal
import socket
import sqlite3
import ssl
import stat
import subprocess
import sys
import tempfile
import time
import webbrowser
from types import SimpleNamespace
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


SOURCE = Path(__file__).resolve().parents[1]


def _mac(name):
    spec = importlib.util.spec_from_file_location('aluo_' + name, SOURCE / 'mac' / (name + '.py'))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


fence = _mac('fence')
broker = _mac('broker')
links = _mac('links')
VERSION = '1.0'
PORT = 18765
START_TIMEOUT = 40
WARM_TIMEOUT = 120
RESTART_TIMEOUT = 15
END_GRACE = links.GATEWAY_GRACE + 6  # Studio closes the gateway before it exits.
STOP_GRACE = END_GRACE + 1
ROOT = Path.home() / 'Library' / 'Application Support' / 'ALuo'
RELEASES = ROOT / 'releases'
HOME = ROOT / ('data-live' if VERSION == '1.0' else 'data')
STATE = ROOT / 'releases.json'
LIVE = ROOT / 'server.json'
MARKER = ROOT / '.aluo-managed'
PENDING = ROOT / 'pending_update.json'
RESTART = ROOT / 'restart.request'
RESULT = HOME / 'selfupdate-result.json'
UNHEALTHY = HOME / 'selfupdate-unhealthy.json'
NAME = re.compile(r'(?:0\.[345]|1\.0)-[0-9a-f]{20}')
COMMANDS = {'Install.command', 'Open.command', 'Rollback.command', 'Stop.command'}
TYPES = {'web': {'.html', '.css', '.js', '.mjs', '.svg', '.png', '.jpg', '.webp',
                 '.ico', '.json', '.woff', '.woff2', '.ttf', '.webmanifest'},
         'examples': {'.json', '.jsonl'}, 'benchmark': {'.json', '.jsonl'},
         'luo': {'.py', '.json'}, 'tests': {'.py', '.json', '.mjs', '.cjs'},
         'mac': {'.py', '.sh'}, 'platforms': {'.py'}, 'windows': {'.py'}}


class Failure(Exception):
    def __init__(self, message, reason='failure', *, pending_stop=None):
        super().__init__(message)
        self.reason = reason
        self.pending_stop = pending_stop


START_ERRORS = (Failure, OSError, ValueError, SyntaxError, subprocess.SubprocessError)


def set_root(path):
    """Point every control path at another install root (tests, ALUO_ROOT)."""
    global ROOT, RELEASES, HOME, STATE, LIVE, MARKER, PENDING, RESTART, RESULT, UNHEALTHY
    ROOT = Path(path)
    RELEASES = ROOT / 'releases'
    HOME = ROOT / ('data-live' if VERSION == '1.0' else 'data')
    STATE = ROOT / 'releases.json'
    LIVE = ROOT / 'server.json'
    MARKER = ROOT / '.aluo-managed'
    PENDING = ROOT / 'pending_update.json'
    RESTART = ROOT / 'restart.request'
    RESULT = HOME / 'selfupdate-result.json'
    UNHEALTHY = HOME / 'selfupdate-unhealthy.json'


def require(ok, message, reason='failure'):
    if not ok:
        raise Failure(message, reason)


def contents(base, version=VERSION):
    """Return only distribution files. Never copy hidden files, runtime state or logs."""
    files = []
    for folder, dirs, names in os.walk(base):
        root = Path(folder)
        dirs[:] = [n for n in dirs if not n.startswith('.') and n != '__pycache__'
                   and (root != base or n in TYPES)
                   and not (version in {'0.3', '0.4', '0.5'} and root == base and n in {'platforms', 'windows'})
                   and not (version == '1.0' and root == base and n in {'examples', 'benchmark'})]
        for d in dirs:
            require(not (root / d).is_symlink(), '安装材料中存在目录链接，请检查原始压缩包。')
        for name in names:
            if name.startswith('.'):
                continue
            # Configuration belongs to the private per-user data directory.
            # The 0.3 digest must continue to include its original file list.
            if version != '0.3' and name.lower() in {'connection.json', 'receipts.json', 'preferences.json'}:
                continue
            f = root / name
            p = f.relative_to(base)
            if version == '1.0':
                if name.lower() in {'links.json','live.json','liveconfig.json','config.json','runtime.json'}:
                    continue
                if p.parts[0] == 'luo' and f.suffix.lower() == '.json' and p.as_posix() != 'luo/_sdk_local.json':
                    continue
                if p.as_posix() in {'web/compare.js','web/compare.css','web/replay.js',
                                    'Dafeiyu-Compare.html','Dafeiyu-Review.html',
                                    'Dafeiyu-Replay.html','Dafeiyu-Terra-Claude.html'}:
                    continue
            if root == base:
                if name not in COMMANDS | {'Setup.command'} and f.suffix not in {'.py', '.md', '.html'}:
                    continue
            elif f.suffix not in TYPES[p.parts[0]]:
                continue
            require(f.is_file() and not f.is_symlink(), '安装材料中存在异常文件。')
            files.append(p)
    return sorted(files)


def public_version(tree):
    """Read a single literal assignment without importing the release."""
    path = tree / 'luo/__init__.py'
    try:
        if path.parent.is_symlink() or path.is_symlink() or not path.is_file():
            return ''
        with path.open('rb') as source:
            body = source.read(65537)
        if len(body) <= 65536:
            matches = re.findall(rb"""^__version__[ \t]*=[ \t]*(['"])([0-9]{1,9}\.[0-9]{1,9}\.[0-9]{1,9}(?:-beta\.[1-9][0-9]{0,2})?)\1[ \t]*(?:#[^\n]*)?\r?$""",
                                 body, re.M)
            if len(matches) == 1:
                return matches[0][1].decode('ascii')
    except OSError:
        pass
    return ''


def version_order(version):
    numbers, _, beta = version.partition('-beta.')
    return *map(int, numbers.split('.')), int(beta or 1000)  # A beta comes before its release.


def fingerprint(base, version=VERSION):
    paths = contents(base, version)
    required = COMMANDS | {'mac/manager.py', 'mac/run.sh', 'luo/studio.py',
                           'luo/__init__.py', 'web/index.html', 'web/app.js',
                           'web/style.css'}
    if version == '1.0':
        required |= {'luo/live.py', 'luo/liveconfig.py', 'luo/onebot.py', 'web/sea.svg'}
    else:
        required.add('web/replay.js')
    if version in {'0.4', '0.5'}:
        required |= {'web/compare.js', 'web/compare.css', 'luo/comparison.py',
                     'luo/receipts.py', 'luo/autowire.py', 'luo/shadow.py'}
    if version == '0.5':
        required |= {'luo/coach.py', 'luo/coach_eval.py'}
    require(required <= {str(p) for p in paths}, '安装材料不完整，请先完整解压。')
    digest = hashlib.sha256()
    for p in paths:
        body = (base / p).read_bytes()
        if str(p) in required and str(p) != 'luo/__init__.py':
            require(body.strip(), '安装材料中存在空文件，请核对压缩包。')
        if p.suffix == '.py':
            compile(body, str(p), 'exec')
        digest.update(str(p).encode() + b'\0' + hashlib.sha256(body).digest())
    return version + '-' + digest.hexdigest()[:20]


DATA_LIMIT = 4 * 1024 * 1024


def private_json(path, limit=DATA_LIMIT):
    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
    with os.fdopen(fd, 'rb') as stream:
        st = os.fstat(fd)
        require(stat.S_ISREG(st.st_mode) and st.st_nlink == 1 and st.st_uid == os.getuid()
                and st.st_size <= limit, '控制文件异常，已中止。')
        raw = stream.read(limit + 1)
    require(len(raw) <= limit, '控制文件过大。')
    try:
        return json.loads(raw.decode('utf8'))
    except RecursionError:
        raise ValueError('控制文件层级过深。') from None


def extra_ports():
    try:
        config = private_json(ROOT / 'fence.json', 4096)
        if type(config) is dict and fence.valid_ports(config.get('ports')):
            return config['ports']
    except (Failure, OSError, ValueError):
        pass
    return []


def reset_tmp():
    run = ROOT / 'run'
    run.mkdir(mode=0o700, exist_ok=True)
    require(not run.is_symlink() and run.is_dir(), '临时目录异常。')
    tmp = run / 'tmp'
    # Move the old contents out of the grant before walking them.
    if tmp.is_symlink():
        tmp.unlink()
    elif tmp.exists():
        # What a broken release leaves here must not stop the way back to the old one.
        with broker.workdir(run) as old:
            tmp.rename(old / 'contents')
    tmp.mkdir(mode=0o700)
    return tmp.resolve()


def fence_mark(create=False):
    path = ROOT / 'fence.id'
    try:
        mark = private_json(path, 200)
        require(type(mark) is str and re.fullmatch(r'aluo\.fence\.[0-9a-f]{32}', mark), '控制文件异常，已中止。')
    except (Failure, OSError, ValueError):
        if not create:
            return None
        mark = fence.new_mark()
        write(path, mark)
    return mark


def clear_leftovers():
    """End what a former run started inside the sandbox and that got away. Only call it
    when nothing of ours should be running."""
    mark = fence_mark()
    if mark:
        fence.sweep(mark)


def require_fence():
    require(fence.check(), '隔离没有打开，所以没有启动。', 'fence_unavailable')


def write(path, value):
    require(not path.is_symlink(), '控制文件异常，已中止。')
    body = json.dumps(value)
    if path.parent == HOME:
        require(len(body) <= DATA_LIMIT, '控制文件过大。')
    # Create with O_EXCL|O_NOFOLLOW in trusted ROOT. Atomic replacement
    # never opens an app-controlled destination, even if it changes to a link.
    tmp = tempfile.NamedTemporaryFile(mode='w', dir=ROOT, delete=False, encoding='utf8')
    try:
        with tmp:
            tmp.write(body)
            tmp.flush()
            os.fsync(tmp.fileno())
        os.replace(tmp.name, path)
    finally:
        forget(Path(tmp.name))


def read(path):
    if path.parent == HOME:
        return private_json(path)
    require(path.is_file() and not path.is_symlink(), '找不到有效的本机状态，请先安装。')
    value = json.loads(path.read_text(encoding='utf8'))
    if path == LIVE:
        require(isinstance(value, dict) and type(value.get('port')) is int
                and 1024 <= value['port'] <= 65535, '本机运行记录异常。')
    return value


def unfinished(root, skip=()):
    """True if a first installation that was cut short can have left everything in here."""
    def left(p):
        if p.name in ('releases', 'data-live'):
            return p.is_dir() and not any(p.iterdir())
        if p.name == 'releases.json':
            return p.read_bytes() == b'[]'
        return p.is_file() and (p.name in ('links.json', '.DS_Store') or p.name.startswith('tmp'))
    return all(p.name in skip or not p.is_symlink() and left(p) for p in root.iterdir())


def initialize_empty(root):
    """Create only bookkeeping for an empty installation, without starting anything."""
    (root / 'releases').mkdir(mode=0o700, exist_ok=True)
    (root / 'data-live').mkdir(mode=0o700, exist_ok=True)
    if not (root / 'releases.json').exists():
        with tempfile.NamedTemporaryFile(dir=root, mode='w') as f:
            json.dump([], f)
            f.flush()
            os.fsync(f.fileno())
            os.link(f.name, root / 'releases.json')
    (root / '.aluo-managed').touch(mode=0o600, exist_ok=False)


def prepare(install=False,stopping=False):
    require(ROOT.is_absolute() and not ROOT.is_symlink(), '安装路径无效或指向链接。')
    if install and not ROOT.exists():
        ROOT.mkdir(parents=True, mode=0o700)
    if (install and ROOT.is_dir() and not MARKER.exists() and not MARKER.is_symlink()
            and ROOT.stat().st_uid == os.getuid() and not ROOT.stat().st_mode & 0o022 and unfinished(ROOT)):
        initialize_empty(ROOT)
    require(ROOT.is_dir() and MARKER.is_file() and not MARKER.is_symlink(),
            '尚未安装，或目标目录已有非受管内容。请检查安装路径，原文件已保留。')
    for d in (ROOT, RELEASES):
        require(d.is_dir() and not d.is_symlink() and d.stat().st_uid == os.getuid()
                and not d.stat().st_mode & 0o022, '安装目录的所有者、链接或写入权限有异常。')
    if stopping:
        # A damaged configuration path must not prevent emergency disconnection.
        return
    # Across the 0.x boundary, never reuse credentials or reconnect on the
    # strength of an old *read-only* authorization.
    if install and not HOME.exists() and not HOME.is_symlink():
        HOME.mkdir(mode=0o700)
    if install or HOME.exists() or HOME.is_symlink():
        require(HOME.is_dir() and not HOME.is_symlink() and HOME.stat().st_uid==os.getuid()
                and not HOME.stat().st_mode & 0o077, '数据目录须为本人专用目录，不能使用链接。')


@contextmanager
def lock(name):
    fd = os.open(ROOT / name, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield None
        else:
            yield fd
    finally:
        os.close(fd)


def running():
    with lock('server.lock') as acquired:
        return acquired is None


def release(name, verify=True):
    require(isinstance(name, str) and NAME.fullmatch(name), '无效的版本记录。')
    target = RELEASES / name
    require(not target.is_symlink(), '版本路径不能使用链接。')
    if verify:
        require(target.is_dir() and fingerprint(target, name.partition('-')[0]) == name,
                '已安装的文件发生变化，已保留现有版本。')
    return target


def stage(name, source=None):
    source = SOURCE if source is None else source
    target = release(name, verify=False)
    if target.exists():
        try:
            return release(name)
        except (Failure, OSError, ValueError, SyntaxError):
            if running() and current_release() == name:
                raise
        # A power cut can leave a file of it empty. This source is the same version, intact.
        with tempfile.TemporaryDirectory(dir=RELEASES) as folder:
            target.rename(Path(folder) / 'damaged')
    if not target.exists():
        with tempfile.TemporaryDirectory(dir=RELEASES) as folder:
            temp = Path(folder) / 'files'
            for rel in contents(source):
                dest = temp / rel
                dest.parent.mkdir(parents=True, exist_ok=True)
                with dest.open('xb') as f:
                    f.write((source / rel).read_bytes())
                    f.flush()
                    os.fsync(f.fileno())
                if rel.suffix in {'.command', '.sh'}:
                    dest.chmod(0o700)
            require(fingerprint(temp) == name, '安装材料在复制时发生了变化。')
            temp.rename(target)
    return release(name)


def prune(*keep):
    """Remove releases that no record names, and what a killed warm-up left. Needs manage.lock."""
    try:
        stack, trial = read(STATE), pending()
        require(isinstance(stack, list) and (trial or not PENDING.exists()), '本机版本记录异常。')
        # A supervisor stays in the release it was started from, also after its child has moved on.
        used = {*stack, *keep, SOURCE.name}
        if LIVE.exists():
            used.add(current_release())
        if trial:
            used |= {trial['from_release'], trial['to_release']}
        old = [p for p in RELEASES.iterdir() if p.name.startswith('tmp')
               or p.name.startswith(VERSION + '-') and NAME.fullmatch(p.name) and p.name not in used]
    except (Failure, OSError, ValueError, TypeError):
        return  # In doubt keep everything.
    for path in [*old, *ROOT.glob('aluo-trial-*')]:
        shutil.rmtree(path, ignore_errors=True)


def warm_release(folder, entry, *, cancelled=lambda: False):
    """Read and check the staged distribution under one shared deadline."""
    started, mark = time.monotonic(), None
    node = links.NODE
    python = [sys.executable, '-B', '-E', '-s', '-S']

    def check(command, message, reason):
        remaining = WARM_TIMEOUT - (time.monotonic() - started)
        require(remaining > 0, '新版本预热超时，安装已中止。', 'warm_timeout')
        try:
            code, _ = broker.run_group([fence.EXEC, '-p', profile, *command], tree, env,
                                       remaining, cancelled)
            require(code == 0, message, reason)
        except subprocess.TimeoutExpired as e:
            raise Failure('新版本预热超时，安装已中止。', 'warm_timeout') from e
        except (OSError, subprocess.CalledProcessError) as e:
            raise Failure(message, reason) from e

    try:
        require_fence()
        with broker.workdir(ROOT) as work:
            scratch = work / 'scratch'
            scratch.mkdir()
            tree = shutil.copytree(folder, work / 'tree', symlinks=True)
            mark = fence.new_mark()
            profile = fence.test_profile(tree, scratch, marks=(mark,), node=node)
            env = fence.env(scratch, scratch, ALUO_ROOT=str(scratch / 'ALuo'))
            files = contents(folder)
            check([*python, '-c', 'from pathlib import Path; import sys\n'
                   'for name in sys.argv[1:]: Path(name).read_bytes()',
                   *(str(rel) for rel in files)],
                  '新版本预热读取文件失败，安装已中止。', 'warm_read')
            check([*python, '-c', 'import luo.studio'],
                  '新版本预热导入失败，安装已中止。请检查安装包和 Python。', 'warm_import')
            if not node:
                print(links.NODE_MISSING)
                return
            for rel in files:
                if rel.parent == Path('web') and rel.suffix in {'.mjs', '.js'}:
                    check([node, '--check', str(rel)],
                          f'新版本预热检查 {rel} 失败，安装已中止。', 'warm_node')
    finally:
        if mark:
            fence.sweep(mark)
        entry['warm_ms'] = round((time.monotonic() - started) * 1000)


def health(port):
    """The /health document of the local workbench, or None."""
    conn = http.client.HTTPConnection('127.0.0.1', port, timeout=0.6)
    try:
        conn.request('GET', '/health', headers={'X-ALuo-Probe': 'readiness'})
        response = conn.getresponse()
        if response.status != 200:
            return None
        data = json.loads(response.read(16384))
        return data if isinstance(data, dict) else None
    except (ValueError, OSError, RecursionError, http.client.HTTPException):
        return None
    finally:
        conn.close()


def is_ready(data, version):
    return (bool(data) and data.get('starting') is not True
            and data.get('app') == 'ALuo' and data.get('version') == version)


def healthy(port, version=VERSION):
    return is_ready(health(port), version)


def reap_leftovers():
    # The fixed Colima tunnel is shared by the default installation only.
    # Isolated -I managers cannot import luo via the working directory.
    if ROOT == Path.home() / 'Library/Application Support/ALuo':
        links.reap_leftovers()


def end(child):
    if child.poll() is None:
        child.terminate()
        try:
            child.wait(timeout=END_GRACE)
        except subprocess.TimeoutExpired:
            child.kill()
    child.wait()
    clear_leftovers()
    reap_leftovers()


STDERR_LIMIT = 1024 * 1024


def open_stderr():
    flags = os.O_RDWR | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW | os.O_NONBLOCK
    log = os.fdopen(os.open(ROOT / 'serve-stderr.log', flags, 0o600), 'a+b')
    try:
        st = os.fstat(log.fileno())
        if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1 or st.st_uid != os.getuid():
            raise OSError('unsafe stderr log')
        os.fchmod(log.fileno(), 0o600)
        log.truncate(0)
        return log
    except BaseException:
        log.close()
        raise


def collect_stderr(log, tail):
    fd = log.fileno()
    size = os.fstat(fd).st_size
    start = max(0, size - STDERR_LIMIT)
    data = os.pread(fd, size - start, start)
    if start:
        data = data.partition(b'\n')[2]  # Drop a possibly partial sensitive line.
    tail.extend(line for line in data.splitlines(True)
                if len(line) <= 2048 and not re.search(rb'key|token|secret|sk-', line, re.I))


def crash_log(name, code, tail):
    path = ROOT / 'serve-crash.log'
    body = f'{time.strftime("%Y-%m-%d %H:%M:%S")} {name} exit={code}\n'.encode() + b''.join(tail)
    flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW | os.O_NONBLOCK
    try:
        for _ in range(2):
            with os.fdopen(os.open(path, flags, 0o600), 'ab') as log:
                st = os.fstat(log.fileno())
                if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1 or st.st_uid != os.getuid():
                    return
                os.fchmod(log.fileno(), 0o600)
                if st.st_size + len(body) <= 65536:
                    log.write(body)
                    return
                path.replace(path.with_suffix('.log.1'))
    except OSError:
        pass  # Diagnostics must never prevent rollback.


def forget(path):
    try:
        path.unlink()
    except OSError:
        pass


def pending():
    """The pending self-update registered by the broker, or None."""
    try:
        if PENDING.is_symlink():
            return None
        value = json.loads(PENDING.read_text(encoding='utf8'))
    except (OSError, ValueError):
        return None
    names = [value.get(k) for k in ('from_release', 'to_release')] if isinstance(value, dict) else []
    if len(names) != 2 or names[0] == names[1]:
        return None
    if not all(isinstance(n, str) and NAME.fullmatch(n) for n in names):
        return None
    return value


def limit(trial, key, default):
    value = trial.get(key)
    return float(value) if type(value) in (int, float) and 0 < value <= 86400 else float(default)


def complaint(trial):
    """The new release's own report that it cannot work (model or sending fails)."""
    try:
        value = private_json(UNHEALTHY, 16384)
    except (Failure, OSError, ValueError):
        return ''
    if isinstance(value, dict) and value.get('patch_id') == trial.get('patch_id'):
        reason = value.get('reason')
        return '新版本自报异常：' + (reason[:300] if isinstance(reason, str) else '')
    return ''


def settle(trial, outcome, reason):
    """Close a self-update: leave the result for the app and remove the marker."""
    try:
        write(RESULT, dict(patch_id=trial.get('patch_id'), outcome=outcome, reason=reason,
                           at=time.time(), from_release=trial['from_release'],
                           to_release=trial['to_release']))
    except (Failure, OSError):
        return False
    forget(PENDING)
    forget(UNHEALTHY)
    return True


def restack(top, drop, live, stopping):
    """Make `top` the newest record (removing `drop` from the top) together with server.json."""
    until = time.monotonic() + 10
    while True:
        with lock('manage.lock') as acquired:
            if acquired is not None:
                stack = read(STATE)
                require(isinstance(stack, list) and all(isinstance(x, str) for x in stack),
                        '本机版本记录异常。')
                if drop and stack and stack[-1] == drop:
                    stack.pop()
                if not stack or stack[-1] != top:
                    stack.append(top)
                write(STATE, stack)
                write(LIVE, live)
                return True
        if stopping() or time.monotonic() > until:
            return False
        time.sleep(0.1)


def watch(child, port, version, trial, stopping, note, probe=health,
          clock=time.monotonic, pause=time.sleep, asked=None, startup_timeout=RESTART_TIMEOUT):
    """Follow one child until something has to change.

    Returns (why, reason). why is 'stop' (owner or signal), 'exit' (the child
    is gone or never answered), 'restart' (the app asked for one) or 'failed'
    (only on probation). note('ready') and note('kept') report progress.
    Without a trial this is the behaviour from before self-updates.
    """
    asked = asked or RESTART.exists
    began = clock()
    ready = wired = False
    saving_kept = False
    silent = None
    while True:
        if stopping():
            return 'stop', ''
        if saving_kept and note('kept') is not False:
            trial = None
            saving_kept = False
        if child.poll() is not None:
            return ('failed', '新版本进程在观察期内退出') if trial and not saving_kept else ('exit', '')
        elapsed = clock() - began
        if (trial and not saving_kept) or not ready:
            data = probe(port)
            up = is_ready(data, version)
            if up and not ready and child.poll() is None:
                ready = True
                note('ready')
        if trial and not saving_kept:
            patience = limit(trial, 'health_seconds', 60)
            starting = not ready and data and data.get('starting') is True
            silent = None if up or starting else clock() if silent is None else silent
            wired = wired or bool(up and data.get('wiring') == 'ready' and data.get('connected') is True)
            needed = trial.get('require_ready', True) is not False
            reason = complaint(trial)
            if reason:
                return 'failed', reason
            if not ready and silent is not None and clock() - silent > patience:
                return 'failed', '新版本启动后 %d 秒内 health 没有响应' % patience
            if ready and silent is not None and clock() - silent > patience:
                return 'failed', '新版本的 health 连续 %d 秒没有响应' % patience
            if not ready and elapsed > limit(trial, 'ready_seconds', 120):
                return 'failed', '新版本没有在限时内完成启动'
            if needed and not wired and elapsed > limit(trial, 'ready_seconds', 120):
                return 'failed', '新版本没有在限时内恢复配置就绪和 QQ 连接'
            if elapsed >= limit(trial, 'probation_seconds', 600) and up and (wired or not needed):
                saving_kept = note('kept') is False
                if not saving_kept:
                    trial = None
        elif ready:
            if not saving_kept and asked():
                return 'restart', ''
        elif elapsed > (120 if data and data.get('starting') is True else startup_timeout):
            return 'exit', ''
        pause(0.75 if ready else 0.1)


def advance(info, stopping):
    """Honour restart.request; move to the waiting self-update if there is one."""
    forget(RESTART)
    trial = pending()
    if not trial or trial['from_release'] != info['release']:
        return
    new = trial['to_release']
    try:
        require(new.partition('-')[0] == info['release'].partition('-')[0],
                '新旧版本号不同，不能自动切换。')
        release(new)
        forget(UNHEALTHY)
        require(restack(new, None, dict(info, release=new, phase='starting'), stopping),
                '另一项本机操作正在进行，本次更新没有启用。')
    except (Failure, OSError, ValueError, SyntaxError) as e:
        return settle(trial, 'aborted', str(e) or type(e).__name__)
    info['release'] = new


def retreat(info, trial, reason, stopping):
    """Probation failed: the previous release becomes current again."""
    old = trial['from_release']
    try:
        done = restack(old, trial['to_release'], dict(info, release=old, phase='starting'), stopping)
    except (Failure, OSError, ValueError):
        done = False
    info['release'] = old
    # Neither studio is running here. Persist the verdict even if the old
    # studio crashes before collect_result() can add history and notify the owner.
    path = HOME / 'selfupdate.json'
    try:
        data = read(path)
        record = data['patches'][trial['patch_id']]
        if (record.get('state') == 'restarting' and record.get('release') == trial['to_release']
                and record.get('from_release') == old):
            record.update(state='rolled_back', reason=reason, updated=time.time())
            write(path, data)
    except (Failure, OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError):
        pass
    return done and settle(trial, 'rolled_back', reason)


def supervise(name, nonce, port, probe=health):
    require_fence()
    # A durable lock identifies our own process, even if only the child survives.
    # This process keeps running the manager code it was started with, also after it
    # moves its child to a newer release: a broken update cannot break its own rollback.
    require(re.fullmatch('[0-9a-f]{32}', nonce), '无效的启动请求。')
    with lock('server.lock') as acquired:
        require(acquired is not None, '服务已经在运行。')
        target = release(name)
        require(SOURCE == target, '必须从已安装的版本启动。')
        # From here on a shared lock is enough: nobody else gets the exclusive one, and
        # the app holds one of its own that it can only give up for itself.
        fcntl.flock(acquired, fcntl.LOCK_SH)
        mark = fence_mark(create=True)
        fence.sweep(mark)
        reap_leftovers()
        shutil.rmtree(ROOT / 'staging', ignore_errors=True)  # Left by a supervisor that died.
        request = ROOT / ('stop-' + nonce)
        halted = False

        def halt(*_):
            nonlocal halted
            halted = True

        def stopping():
            return halted or request.exists()

        def rest(tries):
            until = time.monotonic() + min(60, 2 ** tries)
            while not stopping() and time.monotonic() < until:
                time.sleep(.2)
            return not stopping()

        def launch(folder):
            args = [sys.executable, '-B', '-E', '-s', '-S', '-m', 'luo.studio',
                    '--home', str(HOME), '--port', str(port)]
            # The initiating command opens the browser once the health check succeeds.
            # The child retains the advisory lock if its supervisor disappears.
            # Never start a second sender just because the supervisor died.
            tmp = reset_tmp()
            if links.NODE and not os.path.exists(links.NODE):
                links.NODE = links.find_node()
            profile = fence.app_profile(ROOT, folder, service.ports, port, (mark,),
                                        node=links.NODE, binding=links.binding_ports(HOME))
            fd = service.client.fileno()
            env = fence.env(Path.home(), tmp, ALUO_BROKER_FD=str(fd),
                            ALUO_NODE=links.NODE or '', ALUO_TUNNEL='1' if links.REPO else '0')
            service.start()
            held = os.open(ROOT / 'server.lock', os.O_RDONLY | os.O_NOFOLLOW)
            try:
                fcntl.flock(held, fcntl.LOCK_SH)
                return subprocess.Popen([fence.EXEC, '-p', profile, *args], cwd=folder, env=env,
                                        pass_fds=(held, fd), stderr=log)
            finally:
                os.close(held)
                service.client.close()

        for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
            signal.signal(sig, halt)
        info = dict(release=name, nonce=nonce, port=port)
        first, served, tries, owed = True, False, 0, None
        try:
            while True:
                current = info['release']
                trial = pending()
                if trial and current not in (trial['from_release'], trial['to_release']):
                    # The owner installed or rolled back by hand in the meantime.
                    settle(trial, 'aborted', '版本已被手动更换，这次更新作废。')
                    trial = None
                if trial and not (trial['to_release'] == current
                                  and release(trial['from_release'], verify=False).is_dir()):
                    trial = None
                write(LIVE, dict(info, phase='starting'))
                log = None
                service = broker.Broker(SimpleNamespace(**globals()), RELEASES / current, port, extra_ports(), mark)
                try:
                    log = open_stderr()
                    child = launch(RELEASES / current)
                except BaseException as error:
                    service.close()
                    if log:
                        log.close()
                    if not isinstance(error, OSError) or not (trial or served):
                        raise
                    if trial:
                        reason = f'新版本启动失败 (errno={error.errno})'
                        owed = None if retreat(info, trial, reason, stopping) else (trial, reason)
                    else:
                        tries += 1
                        if not rest(tries):
                            break
                    continue

                began = time.monotonic()
                ready_child = False
                retry_owed_at = 0

                def retry_owed():
                    nonlocal owed, retry_owed_at
                    retry_owed_at = time.monotonic() + 5
                    # An Open that waited for this held manage.lock all the while. Now it lets go.
                    try:
                        if restack(info['release'], owed[0]['to_release'], dict(info, phase='ready'), stopping):
                            if settle(owed[0], 'rolled_back', owed[1]):
                                owed = None
                    except (Failure, OSError, ValueError):
                        pass

                def note(event, trial=trial):
                    nonlocal served, ready_child
                    if event == 'ready':
                        served = ready_child = True
                        write(LIVE, dict(info, phase='ready'))
                        if owed:
                            retry_owed()
                    elif event == 'kept':
                        return settle(trial, 'kept', '')

                tail = deque(maxlen=20)

                def check_stop():
                    if ready_child and owed and not stopping() and time.monotonic() >= retry_owed_at:
                        retry_owed()
                    # O_APPEND keeps the next write at EOF after truncation.
                    try:
                        if os.fstat(log.fileno()).st_size > STDERR_LIMIT and child.poll() is None:
                            collect_stderr(log, tail)
                            log.truncate(0)
                    except OSError:
                        pass
                    return stopping()

                try:
                    why, reason = watch(child, port, current.partition('-')[0], trial,
                                        check_stop, note, probe,
                                        startup_timeout=START_TIMEOUT if first else RESTART_TIMEOUT)
                    if first and why == 'exit' and not trial:
                        # _serve itself normally exits zero, even if studio crashed.
                        info['worker_exit'] = child.poll()
                    first = False
                finally:
                    code = child.poll()
                    with log:
                        try:
                            end(child)
                        finally:
                            service.close()
                        try:
                            if code and not stopping():
                                collect_stderr(log, tail)
                                crash_log(current, code, tail)
                            log.truncate(0)
                        except OSError:
                            pass  # Diagnostics must never prevent rollback.
                if why == 'restart':
                    owed = None  # A marker that is still there starts its trial again.
                    advance(info, stopping)
                elif why == 'failed':
                    owed = None if retreat(info, trial, reason, stopping) else (trial, reason)
                elif why == 'exit' and served:
                    tries = 1 if time.monotonic() - began > 600 else tries + 1
                    write(LIVE, dict(info, phase='starting'))
                    if not rest(tries):
                        break
                else:
                    break
        finally:
            write(LIVE, dict(info, phase='stopped'))
            if request.exists() and not request.is_symlink():
                request.unlink()


def install_tree(source_dir, note='', *, cancelled=None):
    """Register a prepared tree as a release. Nothing is started or switched."""
    prepare()
    source = Path(source_dir).resolve()
    require(source.is_dir(), '找不到待安装的文件。')
    name = fingerprint(source)
    with lock('manage.lock') as acquired, install_attempt(name, success='staged') as entry:
        require(acquired is not None, '另一项本机操作尚未完成。')
        prune(name)
        folder = stage(name, source)
        if cancelled is None:
            warm_release(folder, entry)
        else:
            warm_release(folder, entry, cancelled=cancelled)
        notes = ROOT / 'release-notes.json'
        try:
            known = json.loads(notes.read_text(encoding='utf8'))
        except (OSError, ValueError):
            known = {}
        if isinstance(known, dict) and not notes.is_symlink():
            known[name] = dict(note=str(note)[:500], at=time.time())
            write(notes, known)
    return name


def current_release():
    return read(LIVE).get('release')


def confirm_stopped(nonce=None):
    require(not running(), '工作台进程仍持有服务锁，未启动其他版本。', 'lock_held')
    if not LIVE.exists() and not LIVE.is_symlink() and nonce is None:
        return
    info = read(LIVE)
    # Supervisor and child both hold server.lock. It is free, so whatever phase was left behind is history.
    require(nonce is None or info.get('nonce')==nonce,
            '无法确认上一个工作台已退出。请先检查服务和 server.json，再切换版本。')
    version = str(info.get('release','')).partition('-')[0]
    require(not healthy(info['port'],version),'旧工作台仍在响应，请先安全停止该实例。')


def stop():
    if not running():
        return confirm_stopped()
    info = read(LIVE)
    require(isinstance(info, dict) and re.fullmatch('[0-9a-f]{32}', str(info.get('nonce'))),
            '本机服务状态异常。')
    request = ROOT / ('stop-' + info['nonce'])
    require(not request.is_symlink(), '停止请求路径异常。')
    request.touch(exist_ok=True)
    until = time.monotonic() + STOP_GRACE
    while running() and time.monotonic() < until:
        time.sleep(0.1)
    if running():
        clear_leftovers()
        until = time.monotonic() + 6
        while running() and time.monotonic() < until:
            time.sleep(0.1)
    require(not running(), '服务仍在处理停止请求，稍后重试。', 'lock_held')
    confirm_stopped(info['nonce'])


def available(port):
    with socket.socket() as probe:
        probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            probe.bind(('127.0.0.1', port))
        except OSError:
            raise Failure(f'本机端口 {port} 已被占用，其他程序未改动。', 'port_busy') from None


def wait_free(port, nonce=None):
    """Repair only our failed launch, under the same lock that studio inherits."""
    deadline = time.monotonic() + 2
    while True:
        try:
            with lock('server.lock') as acquired:
                require(acquired is not None, '工作台进程仍持有服务锁。', 'lock_held')
                available(port)
                if nonce and LIVE.exists():
                    info = read(LIVE)
                    if info.get('nonce') == nonce and info['port'] == port:
                        if info.get('phase') != 'stopped':
                            write(LIVE, dict(info, phase='stopped'))
                        return info
                return {}
        except Failure as error:
            if error.reason not in ('port_busy', 'lock_held') or time.monotonic() >= deadline:
                raise
        time.sleep(0.05)


def cleanup_start(worker, port, nonce):
    # The new session belongs to this Popen. Its child can outlive the leader
    # with both the listening socket and the inherited server.lock descriptor.
    try:
        os.killpg(worker.pid, signal.SIGTERM)
        deadline = time.monotonic() + STOP_GRACE
        while time.monotonic() < deadline:
            worker.poll()  # Reap the leader before checking for surviving children.
            os.killpg(worker.pid, 0)
            time.sleep(0.05)
        os.killpg(worker.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):  # macOS says the second while the last of the group is still ending.
        pass
    worker.wait(timeout=2)
    clear_leftovers()
    return wait_free(port, nonce)


def exit_reason(code):
    return f'worker_exit_{code}' if type(code) is int else 'timeout'


def maybe_open(url, show):
    if show:
        try:
            webbrowser.open(url)
        except (webbrowser.Error, OSError):
            # Keep a healthy local server usable even without a GUI.
            print('浏览器未自动打开，请复制本机地址。')


def start(name, port, show, *, manual_rollback=False):
    target = release(name)
    if not manual_rollback:
        require((target / 'mac/fence.py').is_file(), '隔离没有打开，所以没有启动。', 'fence_unavailable')
    version = name.partition('-')[0]
    require(version==VERSION, '请使用该版本对应的启动器。旧版不会由 1.0 自动连接。')
    require(HOME.is_dir() and not HOME.is_symlink(), '数据目录缺失，请使用对应版本的安装器。')
    url = f'http://127.0.0.1:{port}/' + ('#compare' if version in {'0.4', '0.5'} else '')
    if running() and read(LIVE).get('phase') == 'stopped':
        clear_leftovers()  # The supervisor is gone; something of hers still holds the lock.
    if running():
        info = read(LIVE)
        require(info.get('release') == name and info.get('port') == port and
                info.get('phase') == 'ready' and healthy(port, version),
                '本机服务状态异常或正在启动，请稍后重试，必要时双击 Stop.command。', 'lock_held')
        maybe_open(url, show)
        return url
    require_fence()
    confirm_stopped()
    clear_leftovers()
    available(port)
    nonce = secrets.token_hex(16)
    args = [sys.executable, '-I', '-B', str(target / 'mac' / 'manager.py'),
            '_serve', '--release', name, '--nonce', nonce, '--port', str(port)]
    worker = subprocess.Popen(args + ['--no-open'], cwd=target,
                              start_new_session=True, stdin=subprocess.DEVNULL,
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    deadline = time.monotonic() + START_TIMEOUT
    trial = pending()
    if trial and trial['to_release'] == name:
        # Its supervisor gives this version up later than that, and then starts the one before it.
        deadline += max(limit(trial, 'health_seconds', 60), limit(trial, 'ready_seconds', 120)) + 20
    failure = None
    try:
        while worker.poll() is None and time.monotonic() < deadline:
            if LIVE.exists():
                info = read(LIVE)
                if (info.get('nonce') == nonce and info.get('phase') == 'ready'
                        and healthy(port, version) and worker.poll() is None):
                    maybe_open(url, show)
                    return url
            time.sleep(0.1)
    except START_ERRORS as error:
        failure = error
    code = worker.returncode  # Capture before cleanup sends signals.
    try:
        info = cleanup_start(worker, port, nonce)
    except START_ERRORS as cleanup_error:
        # A late lock release must not strand our own 'starting' record.
        reason = failure_reason(failure) if failure else exit_reason(code)
        raise Failure('无法确认工作台已退出。', reason, pending_stop=(port, nonce)) from cleanup_error
    if failure:
        raise failure
    if code is not None:
        code = info.get('worker_exit', code)
    raise Failure('服务未通过启动检查。请核对 Python、时区数据和本机端口。', exit_reason(code))


def failure_reason(error):
    return error.reason if isinstance(error, Failure) else type(error).__name__


def append_install_log(entry):
    # Never copy exception text, arguments or paths into the log.
    try:
        flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW | os.O_NONBLOCK
        with os.fdopen(os.open(ROOT / 'install.log', flags, 0o600), 'a', encoding='utf8') as log:
            st = os.fstat(log.fileno())
            if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1 or st.st_uid != os.getuid():
                raise OSError
            os.fchmod(log.fileno(), 0o600)
            log.write(json.dumps(entry, separators=(',', ':')) + '\n')
    except OSError:
        print('无法写入安装日志。', file=sys.stderr)


@contextmanager
def install_attempt(new, *, success='ok'):
    if new is None:
        yield None
        return
    entry = dict(time=time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()),
                 old=None, new=new, result='down', reason=None)
    try:
        yield entry
    except START_ERRORS as error:
        entry['reason'] = failure_reason(error)
        if 'fallback' not in entry:
            # A preflight refusal (e.g. busy port or manage.lock) may have
            # left the original service untouched.
            try:
                live = read(LIVE)
                name = live.get('release')
                if (isinstance(name, str) and NAME.fullmatch(name)
                        and entry['old'] in (None, name) and live.get('phase') == 'ready'
                        and running() and healthy(live['port'], name.partition('-')[0])):
                    entry.update(old=name, result='fell_back')
            except START_ERRORS:
                pass
        raise
    else:
        entry['result'] = success
    finally:
        append_install_log(entry)


def restore(old, port, error, entry, *, back=False):
    reason = failure_reason(error)
    message = '上一版本' if back else '新版本'
    message += f'没有在 {START_TIMEOUT} 秒内启动' if reason == 'timeout' else '没有启动'
    entry['fallback'] = []
    pending_stop = getattr(error, 'pending_stop', None)
    for _ in range(2):
        try:
            if pending_stop:
                wait_free(*pending_stop)
                pending_stop = None
            else:
                wait_free(port)
            confirm_stopped()
            # The release that ran until a moment ago, also when it is older than the fence.
            start(old, port, False, manual_rollback=True)
        except START_ERRORS as retry_error:
            pending_stop = pending_stop or getattr(retry_error, 'pending_stop', None)
            entry['fallback'].append(failure_reason(retry_error))
        else:
            entry['result'] = 'fell_back'
            done = '已重新启动当前版本' if back else '已退回并启动原版本'
            raise Failure(f'{message}，{done} {old}。', reason) from error
    raise Failure(f'{message}，{"当前" if back else "原"}版本也没能启动，服务目前停止。请双击 Open.command 重试。', reason) from error


@contextmanager
def uninterrupted():
    """A closed Terminal window must not leave her between two versions."""
    # Handlers, not SIG_IGN: the supervisor and the browser must not inherit it.
    old = {s: signal.signal(s, lambda *_: None) for s in (signal.SIGHUP, signal.SIGINT)}
    try:
        yield
    finally:
        for s, handler in old.items():
            signal.signal(s, handler)


def run(args):
    fresh = None
    if args.action == 'install':
        ZoneInfo('Asia/Shanghai')
        ZoneInfo('Europe/London')
        fresh = fingerprint(SOURCE)
        if args.check:
            print('安装前检查通过，未写入安装目录。', fresh)
            return
    if args.action == 'stop' and not ROOT.exists():
        print('服务未运行。')
        return
    if args.action != 'stop':
        try:
            links.configure(ROOT)
        except ValueError as error:
            raise Failure(str(error), 'links_invalid') from None
    prepare(args.action == 'install',args.action == 'stop')
    if args.action == '_serve':
        return supervise(args.release, args.nonce, args.port)
    with lock('manage.lock') as acquired, install_attempt(fresh) as entry:
        require(acquired is not None, '另一项本机操作尚未完成。', 'lock_held')
        if args.action == 'stop':
            stop()
            print('本机服务已停止，保留数据。')
            return
        stack = read(STATE)
        require(isinstance(stack, list) and all(isinstance(x, str) for x in stack),
                '本机版本记录异常。')
        old = stack[-1] if stack else None
        if args.action == 'install' and old and NAME.fullmatch(old):
            installed = public_version(release(old, verify=False))
            local = public_version(SOURCE)
            if installed and local and version_order(installed) > version_order(local):
                print(f'这台 Mac 上已是 {installed}，比这个文件夹里的 {local} 新')
                entry.update(old=old, new=old)
                args.action = 'open'
        if args.action == 'install':
            entry['old'] = old if old and NAME.fullmatch(old) else None
            warm_release(stage(fresh), entry)
            if fresh != old:
                stack.append(fresh)
        else:
            require(old, '当前未启用任何版本，请双击 Install.command。')
            if args.action == 'rollback':
                if args.expected:
                    require(len(stack) >= 2 and stack[-2:] == [args.expected, SOURCE.name],
                            '版本已更换，本次回退作废。')
                stack.pop()
        new = stack[-1] if stack else None
        # Leaving a version on trial by hand also ends its trial. Otherwise the
        # next restart takes the marker for a waiting update and goes back to it.
        trial = pending() if args.action == 'rollback' else None
        left = trial if trial and trial['to_release'] == old else None
        if new:
            release(new)
        with uninterrupted():
            was_running = running()
            old_port = args.port
            if old != new and was_running:
                current = read(LIVE)
                require(current.get('release') == old, '服务与本机版本记录不一致，请先停止服务。')
                old_port = current['port']
                if new and args.port != old_port:
                    available(args.port)
                stop()
            if old!=new and not was_running:
                confirm_stopped()
            if left:
                settle(left, 'rolled_back', '手动回滚')
            if not new:
                write(STATE, stack)
                print('没有更早的安装记录。本机服务已停用，已保留所有版本和数据。')
                return
            if args.action=='rollback' and new.partition('-')[0]!=VERSION:
                # The old manager could auto-load its credentials. Do not start
                # a legacy process, even after a successful handover.
                confirm_stopped()
                write(STATE,stack)
                print('已恢复之前的版本记录，未启动旧版。需要时，请核对旧版连接后使用对应版本的 Open.command。')
                return
            try:
                url = start(new, args.port, False,
                            manual_rollback=args.action == 'rollback' and not args.expected)
            except START_ERRORS as error:
                # A repeat install may already be offline after an earlier failure.
                if (args.action == 'install' and old and old != new
                        and old.partition('-')[0] == VERSION):
                    restore(old, old_port, error, entry)
                if args.action == 'rollback' and was_running and old.partition('-')[0] == VERSION:
                    restore(old, old_port, error, {}, back=True)
                raise
            if old != new:
                write(STATE, stack)
        maybe_open(url, not args.no_open)
        print('本机工作台已运行。', url)
        print('数据目录', HOME)
        print('关闭网页不会停止服务。双击 Stop.command 可停止。')
        if args.action != 'rollback' and (old != new or not was_running):
            prune()  # Not beside a service that ran before: it may just have staged an update.


def main():
    os.umask(0o077)
    # ALUO_ROOT moves the whole installation (tests, rehearsals). It is read
    # before the provider settings below are dropped and handed on to _serve.
    root = os.environ.get('ALUO_ROOT')
    # Only the UI or the explicit local config selects a model. Keep terminal provider settings
    # out of the long-lived service and any browser started by this launcher.
    for key in tuple(os.environ):
        if key.startswith(('LUO_', 'ALUO_', 'DAFEIYU_', 'SNOWLUMA_', 'OPENAI_', 'ANTHROPIC_')):
            os.environ.pop(key, None)
    if root:
        if not os.path.isabs(root):
            sys.exit('ALUO_ROOT 必须是绝对路径。')
        set_root(root)
        os.environ['ALUO_ROOT'] = root
    parser = argparse.ArgumentParser(description='大肥鱼本地安装助手')
    parser.add_argument('action', choices=['install', 'open', 'stop', 'rollback', '_serve'])
    parser.add_argument('--no-open', action='store_true')
    parser.add_argument('--check', action='store_true')
    parser.add_argument('--port', type=int, default=PORT)
    parser.add_argument('--release', default='', help=argparse.SUPPRESS)
    parser.add_argument('--nonce', default='', help=argparse.SUPPRESS)
    parser.add_argument('--expected', default='', help=argparse.SUPPRESS)
    options = parser.parse_args()
    if not 1024 <= options.port <= 65535 or options.check and options.action != 'install':
        parser.error('请检查参数。')
    try:
        run(options)
    except Failure as e:
        parser.exit(1, str(e) + '\n')
    except (OSError, ValueError, TypeError, SyntaxError, ZoneInfoNotFoundError,
            subprocess.SubprocessError) as e:
        parser.exit(1, '本机操作中止，请检查路径、权限、可用空间、Python 版本和时区数据。'
                    + ' (' + type(e).__name__ + ')\n')


if __name__ == '__main__':
    main()
