"""Trusted, per-child operations. Never import a module from the candidate tree."""
from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
import re
import secrets
import select
import shutil
import signal
import socket
import stat
import struct
import subprocess
import sys
import tempfile
import threading
import time

MAX_MESSAGE = 65536
MAX_CALLS = 8
TEST_SECONDS = 600
TOOL_SECONDS = 900
LIMITS = dict(probation_seconds=600, health_seconds=60, ready_seconds=120)
ROLLBACK_ERROR = '上一个版本的隔离和现在不一样，要退回去请在 Mac 上双击 Rollback.command。'
GENERIC = '隔离服务拒绝了请求。'


class Refused(ValueError):
    pass


def require(condition, message=GENERIC):
    if not condition:
        raise Refused(message)


def close_fds(fds):
    while fds:
        os.close(fds.pop())


def send(sock, *, limit=MAX_MESSAGE, **value):
    data = json.dumps(value, ensure_ascii=False).encode()
    require(len(data) <= limit)
    sock.sendall(struct.pack('!I', len(data)) + data)


def receive(sock, fds):
    header, rights, flags, _ = socket.recv_fds(sock, 4, 5)
    fds.extend(rights)
    require(not flags & socket.MSG_CTRUNC and len(fds) <= 5)
    for fd in fds:
        os.set_inheritable(fd, False)
    deadline = time.monotonic() + 5

    def fill(data, n):
        while len(data) < n:
            require(time.monotonic() < deadline)
            chunk = sock.recv(n - len(data))
            require(chunk)
            data += chunk
        return data

    size, = struct.unpack('!I', fill(header, 4))
    require(0 < size <= MAX_MESSAGE)
    def unique(pairs):
        value = dict(pairs)
        require(len(value) == len(pairs))
        return value

    request = json.loads(fill(b'', size), object_pairs_hook=unique)
    require(isinstance(request, dict) and type(request.get('op')) is str)
    return request


def kill_group(child):
    try:
        os.killpg(child.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):  # macOS says the second while the last of the group is still ending.
        pass
    child.wait()


@contextmanager
def workdir(parent=None):
    """A folder untrusted code may fill. Whatever it leaves there, clearing it neither fails nor hangs us."""
    folder = tempfile.mkdtemp(prefix='aluo-trial-', dir=parent)
    try:
        yield Path(folder)
    finally:
        try:
            subprocess.run(['/bin/rm', '-rf', folder], timeout=20, stdin=subprocess.DEVNULL,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except (OSError, subprocess.SubprocessError):
            pass


def run_group(command, cwd, env, timeout, cancelled, capture=False):
    """Drain a bounded tail. Neither timeout nor cancellation leaves pipe holders."""
    deadline = time.monotonic() + timeout
    require(not cancelled())
    child = subprocess.Popen(command, cwd=cwd, env=env, start_new_session=True,
                             stdin=subprocess.DEVNULL, umask=0o077,
                             stdout=subprocess.PIPE if capture else subprocess.DEVNULL,
                             stderr=subprocess.STDOUT)
    tail = bytearray()
    try:
        if capture:
            os.set_blocking(child.stdout.fileno(), False)
        while True:
            require(not cancelled())
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise subprocess.TimeoutExpired(command[0], timeout)
            if capture:
                chunk = child.stdout.read(65536)
                if chunk:
                    tail.extend(chunk)
                    del tail[:-32768]
                    continue
            if child.poll() is not None:
                break
            if capture and chunk is None:
                select.select([child.stdout], [], [], min(remaining, .05))
            else:
                time.sleep(min(remaining, .02))
    finally:
        kill_group(child)
        if capture:
            tail.extend(child.stdout.read(65536) or b'')
            child.stdout.close()
    return child.returncode, tail[-32768:].decode('utf8', 'replace')


def copy_request(tmp, source, dest, cancelled):
    """Walk from a pinned directory, never from a client-resolved pathname."""
    require(type(source) is str and len(source) <= 4096 and '\0' not in source)
    parts = Path(source).relative_to(tmp).parts
    require(0 < len(parts) <= 8 and '..' not in parts)
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    count, remaining = 4096, 64 * 1024 * 1024

    def copy(directory, out, depth):
        nonlocal count, remaining
        require(depth <= 24)
        out.mkdir(mode=0o700)
        with os.scandir(directory) as entries:
            for entry in entries:
                count -= 1
                require(count >= 0 and not cancelled())
                name = entry.name
                info = os.stat(name, dir_fd=directory, follow_symlinks=False)
                require(stat.S_ISREG(info.st_mode) or stat.S_ISDIR(info.st_mode))
                fd = os.open(name, flags, dir_fd=directory)
                try:
                    info = os.fstat(fd)
                    if stat.S_ISDIR(info.st_mode):
                        copy(fd, out / name, depth + 1)
                        continue
                    require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1
                            and info.st_uid == os.getuid() and info.st_size <= remaining)
                    with (out / name).open('xb') as target:
                        while chunk := os.read(fd, 65536):
                            remaining -= len(chunk)
                            require(remaining >= 0 and not cancelled())
                            target.write(chunk)
                finally:
                    os.close(fd)

    directory = os.open(tmp, flags | os.O_DIRECTORY)
    try:
        for part in parts:
            child = os.open(part, flags | os.O_DIRECTORY, dir_fd=directory)
            os.close(directory)
            directory = child
        copy(directory, dest, 0)
    finally:
        os.close(directory)


def protected(tree, *, commands=True):
    files = {}
    for name in ('mac', 'platforms', 'windows'):
        folder = tree / name
        require(not folder.is_symlink())
        for path in folder.rglob('*'):
            require(not path.is_symlink())
            if path.is_file():
                files[path.relative_to(tree)] = path.read_bytes()
    limits = tree / 'luo/tool_runtime.py'
    require(not limits.is_symlink())
    if limits.exists():
        require(limits.is_file())
        files[limits.relative_to(tree)] = limits.read_bytes()
    if not commands:
        return files
    # Self-updates must test and ship the exact catalog of their base release.
    catalog = tree / 'luo/_sdk_local.json'
    require(not catalog.is_symlink())
    if catalog.exists():
        require(catalog.is_file())
        files[catalog.relative_to(tree)] = catalog.read_bytes()
    for path in tree.iterdir():
        if path.name.casefold().endswith('.command'):
            require(path.is_file() and not path.is_symlink())
            files[path.relative_to(tree)] = path.read_bytes()
    return files


def run_tests(fence, snapshot, work, cancelled, marks=(), *, node=None, baseline=None):
    mark = fence.new_mark()
    try:
        return _run_tests(fence, snapshot, work, cancelled, (mark, *marks), node, baseline)
    finally:
        fence.sweep(mark)


def _run_tests(fence, snapshot, work, cancelled, marks, node, baseline):
    installed = (baseline or snapshot) / 'tests'
    if not any(installed.glob('test_*.py')):
        return False, 0, 0, '这个版本里没有 tests/，无法验证补丁。'
    deadline = time.monotonic() + TEST_SECONDS
    proposed = []
    if baseline is not None:
        for case in sorted((snapshot / 'tests').glob('test_*')):
            old = installed / case.name
            if case.suffix in ('.py', '.mjs') and case.is_file() and (
                    not old.is_file() or old.read_bytes() != case.read_bytes()):
                proposed.append(case.name)

    def group(folder, source, names=None):
        tree = shutil.copytree(snapshot, work / folder)
        if source != snapshot / 'tests':
            shutil.rmtree(tree / 'tests', ignore_errors=True)
            shutil.copytree(source, tree / 'tests')
        scratch = work / ('scratch' if folder == 'run' else folder + '-scratch')
        scratch.mkdir()
        ports = fence.free_ports()
        env = fence.env(scratch, scratch, ALUO_ROOT=str(scratch / 'ALuo'), PYTHONDONTWRITEBYTECODE='1',
                        **fence.port_helpers(scratch / 'ports', ports))
        env['PYTHONPATH'] = os.pathsep.join((env['PYTHONPATH'], str(tree), str(tree / 'tests')))
        prefix = [fence.EXEC, '-p', fence.test_profile(tree, scratch, ports, marks)]
        command = (['discover', '-s', 'tests', '-p', 'test_*.py'] if names is None else
                   [Path(name).stem for name in names if name.endswith('.py')])
        total = 0
        output = ''
        if command:
            code, output = run_group([*prefix, sys.executable, '-B', '-m', 'unittest', *command],
                                     tree, env, deadline - time.monotonic(), cancelled, True)
            counts = re.findall(r'^Ran (\d+) tests? in', output, re.M)
            total = int(counts[-1]) if counts else 0
            if code or not total:
                summaries = re.findall(r'^FAILED \((.*)\)\s*$', output, re.M)
                failed = sum(int(n) for n in re.findall(r'(?:failures|errors|unexpected successes)=(\d+)',
                                                       summaries[-1] if summaries else '')) or 1
                return False, max(0, total - failed), failed, output
        # Discover from the pinned source, never the Python-writable tree.
        cases = (sorted(source.glob('test_*.mjs')) if names is None else
                 [source / name for name in names if name.endswith('.mjs')])
        if cases:
            if not node:
                return False, total, 1, '找不到 Node.js，无法完成前端测试。'
            tree = shutil.copytree(snapshot, work / ('node' if folder == 'run' else folder + '-node'))
            if source != snapshot / 'tests':
                shutil.rmtree(tree / 'tests', ignore_errors=True)
                shutil.copytree(source, tree / 'tests')
            scratch = work / ('node-scratch' if folder == 'run' else folder + '-node-scratch')
            scratch.mkdir()
            ports = fence.free_ports()
            env = fence.env(scratch, scratch, ALUO_ROOT=str(scratch / 'ALuo'),
                            **fence.port_helpers(scratch / 'ports', ports))
            prefix = [fence.EXEC, '-p', fence.test_profile(tree, scratch, ports, marks, node=node)]
        for test in cases:
            code, text = run_group([*prefix, node, 'tests/' + test.name], tree, env,
                                   deadline - time.monotonic(), cancelled, True)
            if code:
                return False, total, 1, output + '\n' + test.name + ' 失败\n' + text
            total += 1
        return True, total, 0, output

    ok, passed, failed, output = group('run', installed)
    if proposed:
        good, n, bad, tail = group('proposed', snapshot / 'tests', proposed)
        ok &= good
        passed += n
        failed += bad
        output += '\n' + tail
    return ok, passed, failed, output


FILE_SECONDS = 120
FILE_LIMIT = 256 << 20
_FILE_LOCK = threading.Lock()
_READ = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK


@contextmanager
def _dev_entry(home, path, directory):
    # The data directory itself is replaceable. Start at its trusted parent.
    require(type(path) is str and len(path) <= 4096)
    parts = Path(path).relative_to(home / 'dev').parts
    require(0 < len(parts) <= 24 and all(p != '..' and not p.casefold().endswith('.secret') for p in parts))
    fd = os.open(home, _READ | os.O_DIRECTORY)
    try:
        for name in ('dev', *parts[:-1]):
            child = os.open(name, _READ | os.O_DIRECTORY, dir_fd=fd)
            os.close(fd)
            fd = child
        if directory:
            child = os.open(parts[-1], _READ | os.O_DIRECTORY, dir_fd=fd)
            os.close(fd)
            fd = child
            yield fd
        else:
            with _regular(fd, parts[-1], None) as stream:
                yield stream
    finally:
        os.close(fd)


@contextmanager
def _regular(directory, name, limit):
    fd = os.open(name, _READ, dir_fd=directory)
    try:
        info = os.fstat(fd)
        require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1
                and info.st_uid == os.getuid() and (limit is None or info.st_size <= limit))
        with os.fdopen(fd, 'rb', closefd=False) as stream:
            yield stream
    finally:
        os.close(fd)


def _watch_file(child, fence, mark, deadline, cancelled):
    try:
        while child.poll() is None:
            require(not cancelled())
            if time.monotonic() >= deadline:
                return 'timeout'
            if fence._group_footprint(child.pid) > 1 << 30:
                return 'too_large'
            time.sleep(.05)
        return 'failed' if child.returncode else None
    finally:
        kill_group(child)
        require(fence.sweep(mark))


def _publish(folder, out, action, index, cancelled):
    """Read only named results after all writers died. Link exclusively, manifest last."""
    files = []
    directory = os.open(out, _READ | os.O_DIRECTORY)
    try:
        if action == 'render':
            files.append(f'{index:04d}-1.jpg')
            result = dict(ok=True, images=files)
        else:
            with _regular(directory, 'manifest.json', 4 << 20) as stream:
                manifest = json.load(stream)
            require(type(manifest.get('ok')) is bool)
            if manifest['ok']:
                parts = manifest['parts']
                require(isinstance(parts, list) and len(parts) <= 9999)
                for i, part in enumerate(parts, 1):
                    if part['text'] is not None:
                        require(part['text'] == f'{i:04d}.txt')
                        files.append(part['text'])
                    for j, name in enumerate(part['images'], 1):
                        require(name == f'{i:04d}-{j}.jpg')
                        files.append(name)
                        require(len(files) <= 20000)
            files.append('manifest.json')
            result = dict(ok=True)
        remaining = FILE_LIMIT
        for name in files:
            require(not cancelled())
            limit = min(remaining, (4 if name == 'manifest.json' else 16) << 20)
            with _regular(directory, name, limit) as stream:
                remaining -= os.fstat(stream.fileno()).st_size
                if name.endswith('.jpg'):
                    require(stream.read(3) == b'\xff\xd8\xff')
        for name in files:
            require(not cancelled())
            os.link(name, name, src_dir_fd=directory, dst_dir_fd=folder, follow_symlinks=False)
        return result
    finally:
        os.close(directory)


def _file_error(folder, code, tmp):
    messages = {'timeout': '读这个文件花了太久，请拆成几份再传。',
                'too_large': '文件太大了，请拆成几份再传。',
                'failed': '没能读出这个文件，请再传一次。'}
    result = dict(ok=False, code=code, message=messages[code])
    path = tmp / 'error.json'
    path.write_text(json.dumps(result), encoding='utf8')
    os.link(path, 'manifest.json', dst_dir_fd=folder, follow_symlinks=False)
    return result


class Broker:
    def __init__(self, manager, release, port, ports, mark=None):
        self.mark = mark or manager.fence.new_mark()
        self.m = manager
        self.release = release
        self.port, self.ports = port, ports
        self.control, self.client = socket.socketpair()
        self.done = threading.Event()
        self.slots = threading.BoundedSemaphore(MAX_CALLS)
        self.update = threading.Lock()
        self.official = None
        self.official_lock = threading.Lock()
        self.tunnel_lock = threading.Lock()
        self.tunnel = None
        self.tickets = {}
        self.thread = threading.Thread(target=self.serve, daemon=True, name='aluo-broker')

    def start(self):
        self.thread.start()

    def close(self):
        self.done.set()
        self.client.close()
        try:
            self.control.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        if self.thread.ident is not None:
            self.thread.join()
        self.control.close()
        # No old call may publish a ticket, restart, or tunnel into a new child.
        for _ in range(MAX_CALLS):
            self.slots.acquire()
        if self.official:
            self.official.close()
        for folder in self.tickets.values():
            folder.cleanup()
        self.m.links.stop(self.tunnel)

    def serve(self):
        while not self.done.is_set():
            fds = []
            try:
                tag, fds, flags, _ = socket.recv_fds(self.control, 1, 1)
                if not tag:
                    return
                if tag != b'+' or flags & socket.MSG_CTRUNC or len(fds) != 1:
                    continue
                require(stat.S_ISSOCK(os.fstat(fds[0]).st_mode))
                sock = socket.socket(fileno=fds.pop())
                try:
                    sock.set_inheritable(False)
                    require(sock.family == socket.AF_UNIX and sock.type == socket.SOCK_STREAM
                            and not sock.getpeername() and not sock.getsockname())
                    sock.settimeout(5)  # as long as the caller allows itself, or a busy Mac loses the call
                    if not self.slots.acquire(False):
                        send(sock, error='隔离服务正忙。')
                        continue
                    try:
                        threading.Thread(target=self.handle, args=(sock,), daemon=True).start()
                    except BaseException:
                        self.slots.release()
                        raise
                    sock = None
                finally:
                    if sock is not None:
                        sock.close()
            except Exception:
                if self.done.is_set():
                    return
            finally:
                close_fds(fds)

    def handle(self, sock):
        fds = []
        try:
            with sock:
                try:
                    send(sock, ready=True)
                    req = receive(sock, fds)
                    def cancelled():
                        return self.done.is_set() or bool(select.select([sock], [], [], 0)[0])
                    limit = 131072 if req['op'] == 'update_check' else MAX_MESSAGE
                    result = self.dispatch(req, fds, cancelled)
                    send(sock, limit=limit, **result)
                except Exception as exc:
                    try:
                        send(sock, error=str(exc)[:500] if isinstance(exc, (Refused, self.m.Failure)) else GENERIC)
                    except OSError:
                        pass
        finally:
            close_fds(fds)
            self.slots.release()

    def dispatch(self, req, fds, cancelled):
        op = req.pop('op')
        if op == 'tool':
            require(set(req) == {'memory_mb'} and len(fds) in (4, 5))
            return self.tool(fds, req['memory_mb'], cancelled)
        require(not fds)
        if op in ('update_check', 'update_start', 'update_state'):
            beta = req.pop('beta', False) if op != 'update_state' else False
            require(type(beta) is bool and set(req) == ({'version'} if op == 'update_start' else set()))
            with self.official_lock:
                if self.official is None:
                    self.official = self.m._mac('updater').Update(self)
            if op == 'update_check':
                return self.official.check(cancelled, beta=beta)
            if op == 'update_state':
                return self.official.state()
            require(self.update.acquire(False), '正在安装其他版本，请稍后再试。')
            try:
                require(not cancelled())
                return self.official.start(req['version'], beta=beta)
            finally:
                self.update.release()
        if op == 'file':
            require(set(req) == {'source', 'folder', 'action', 'name', 'index'})
            return self.file(**req, cancelled=cancelled)
        if op == 'test':
            require(set(req) == {'folder'})
            return self.test(req['folder'], cancelled)
        if op == 'qq':
            require(set(req) == {'action'})
            return self.qq(req['action'], cancelled)
        if op == 'state':
            require(not req)
            stack = self.m.read(self.m.STATE)
            return dict(previous=stack[-2] if len(stack) > 1 else None,
                        marker=self.m.pending(), ports=self.ports)
        with self.update:
            require(not cancelled())
            if op == 'install':
                require(set(req) == {'ticket', 'patch_id'})
                return self.install(req['ticket'], req['patch_id'], cancelled)
            require(not self.official or not self.official.busy(), '正在更新官方版本，请稍后再试。')
            if op == 'rollback':
                display = req.pop('owner_name', '机主')
                require(not req and type(display) is str and 1 <= len(display) <= 12 and display.isprintable())
                return self.rollback(cancelled, display)
            require(not req)
            if op == 'restart':
                self.m.write(self.m.RESTART, dict(at=time.time()))
                return {}
        raise Refused(GENERIC)

    def file(self, source, folder, action, name, index, cancelled):
        require(action in ('convert', 'member', 'render') and type(name) is str and len(name) <= 1024
                and not name.casefold().endswith('.secret')
                and type(index) is int and 0 <= index <= 9999 and (action != 'render' or index > 0))
        while not _FILE_LOCK.acquire(timeout=.05):
            require(not cancelled())
        try:
            require(not cancelled())
            deadline = time.monotonic() + FILE_SECONDS
            home = self.m.HOME
            with _dev_entry(home, folder, True) as target, _dev_entry(home, source, False) as original:
                if action == 'render':
                    image = f'{index:04d}-1.jpg'
                    try:
                        with _regular(target, image, 16 << 20) as stream:
                            require(stream.read(3) == b'\xff\xd8\xff')
                        return dict(ok=True, images=[image])
                    except FileNotFoundError:
                        pass
                else:
                    with os.scandir(target) as entries:
                        require(next(entries, None) is None)
                with workdir(home.parent) as tmp:
                    src, out = tmp / 'input', tmp / 'out'
                    out.mkdir(mode=0o700)
                    def failed(reason):
                        if action == 'render':
                            return dict(ok=False, images=[])
                        return _file_error(target, reason, tmp)

                    if os.fstat(original.fileno()).st_size > FILE_LIMIT:
                        return failed('too_large')
                    with src.open('xb') as dest:
                        while chunk := original.read(65536):
                            require(not cancelled())
                            if time.monotonic() >= deadline:
                                return failed('timeout')
                            if dest.tell() + len(chunk) > FILE_LIMIT:
                                return failed('too_large')
                            dest.write(chunk)
                    fence = self.m.fence
                    mark = fence.new_mark()
                    converter = self.release / 'luo/file_formats.py'
                    policy = fence.file_profile(src, out, converter, (mark, self.mark))
                    # No release code executes until the trusted bootstrap enters Seatbelt.
                    args = [os.path.realpath(sys.executable), '-I', '-S', '-B',
                            str(Path(__file__).with_name('file_worker.py')), str(converter),
                            str(src), str(out), action, str(index), Path(name).suffix.lower()[:20]]
                    env = dict(PATH='/usr/bin', HOME=str(out), TMPDIR=str(out), LANG='en_US.UTF-8')
                    (tmp / 'policy').write_bytes(policy.encode())
                    with (tmp / 'policy').open('rb') as profile:
                        child = subprocess.Popen(args, cwd=out, env=env, start_new_session=True,
                                                 stdin=profile, stdout=subprocess.DEVNULL,
                                                 stderr=subprocess.DEVNULL, umask=0o077)
                        error = _watch_file(child, fence, mark, deadline, cancelled)
                    require(not cancelled())
                    if error:
                        return failed(error)
                    return _publish(target, out, action, index, cancelled)
        finally:
            _FILE_LOCK.release()

    def tool(self, fds, memory, cancelled):
        require(type(memory) is int and 0 <= memory <= 65536)
        for fd, access in zip(fds, (1, 1, 1, 0, 0)):
            require(stat.S_ISFIFO(os.fstat(fd).st_mode)
                    and fcntl.fcntl(fd, fcntl.F_GETFL) & os.O_ACCMODE == access)
        out, err, rpc_out, rpc_in, *stdin = fds
        fence = self.m.fence
        workspace = self.m.HOME.resolve() / 'workshop'
        mark = fence.new_mark()
        args = [fence.EXEC, '-p', fence.tool_profile(workspace, (mark, self.mark)), os.path.realpath(sys.executable),
                '-I', '-B', str(workspace / '.runtime/workshop_stub.py'), str(rpc_out), str(rpc_in)]
        env = fence.env(workspace, workspace / 'state/tmp')
        require(not cancelled())
        child = subprocess.Popen(args, cwd=workspace, env=env, start_new_session=True,
                                 pass_fds=(rpc_out, rpc_in), stdin=stdin[0] if stdin else subprocess.DEVNULL,
                                 stdout=out, stderr=err)
        over = False
        try:
            close_fds(fds)
            deadline = time.monotonic() + TOOL_SECONDS
            next_check = 0
            while child.poll() is None and not cancelled() and time.monotonic() < deadline:
                if memory and time.monotonic() >= next_check:
                    if fence._group_footprint(child.pid) > memory * 1024 * 1024:
                        over = True
                        break
                    next_check = time.monotonic() + .25
                time.sleep(.04)
        finally:
            kill_group(child)
            fence.sweep(mark)
        return dict(exit=child.returncode, over_memory=over)

    def test(self, source, cancelled):
        m = self.m
        staging = m.ROOT / 'staging'
        staging.mkdir(mode=0o700, exist_ok=True)
        require(not staging.is_symlink())
        folder = tempfile.TemporaryDirectory(dir=staging)
        try:
            base = Path(folder.name)
            snapshot = base / 'files'
            copy_request(m.ROOT.resolve() / 'run/tmp', source, snapshot, cancelled)
            require(protected(snapshot) == protected(self.release), '隔离用的文件只能在 Mac 上安装。')
            # Do not let non-distribution files shadow what is actually installed.
            extra = {p.relative_to(snapshot) for p in snapshot.rglob('*') if p.is_file()} - set(m.contents(snapshot))
            require(not extra, '这个文件不会被安装：' + str(min(extra, default=''))[:200])
            with workdir() as work:
                try:
                    ok, passed, failed, output = run_tests(m.fence, snapshot, work, cancelled, (self.mark,),
                                                         node=m.links.NODE, baseline=self.release)
                except subprocess.TimeoutExpired:
                    ok, passed, failed, output = False, 0, 1, '测试超过 600 秒，已中止。'
            result = dict(ok=ok, passed=passed, failed=failed, output_tail=output[-6000:])
            if ok:
                with self.update:
                    require(not cancelled())
                    if len(self.tickets) >= MAX_CALLS:
                        self.tickets.pop(next(iter(self.tickets))).cleanup()
                    ticket = secrets.token_hex(32)
                    self.tickets[ticket] = folder
                    folder = None
                    result['ticket'] = ticket
            return result
        finally:
            if folder:
                folder.cleanup()

    def install(self, ticket, patch_id, cancelled):
        m = self.m
        require(type(ticket) is str and ticket in self.tickets and type(patch_id) is str
                and re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,79}', patch_id))
        if m.PENDING.exists() or self.official and self.official.busy():
            return dict(busy=True)
        with self.tickets.pop(ticket) as folder:
            name = m.install_tree(Path(folder) / 'files', 'selfupdate ' + patch_id, cancelled=cancelled)
        if name != self.release.name:
            before = m.health(self.port)
            wired = not isinstance(before, dict) or (
                before.get('wiring') == 'ready' and before.get('connected') is True)
            require(not cancelled())
            m.write(m.PENDING, dict(from_release=self.release.name, to_release=name,
                                    patch_id=patch_id, at=time.time(), require_ready=wired, **LIMITS))
        return dict(release=name)

    def rollback(self, cancelled, display):
        m = self.m
        trial = m.pending()
        probation = trial and trial['to_release'] == self.release.name
        stack = m.read(m.STATE)
        previous = trial['from_release'] if probation else stack[-2] if len(stack) > 1 else None
        require(previous, '没有更早的 1.0 版本可以回退')
        tree = m.release(previous)
        require(previous.startswith('1.0-') and (tree / 'mac/fence.py').is_file()
                and protected(tree, commands=False) == protected(self.release, commands=False), ROLLBACK_ERROR)
        require(not cancelled())
        if probation:
            m.write(m.UNHEALTHY, dict(patch_id=trial['patch_id'], reason=display+'手动回滚', at=time.time()))
            return dict(mode='probation', to=previous)
        # Recheck the exact pair under manage.lock in the detached manager.
        args = [sys.executable, '-I', '-B', str(self.release / 'mac/manager.py'),
                'rollback', '--no-open', '--port', str(self.port), '--expected', previous]
        with (m.ROOT / 'rollback.log').open('ab') as log:
            subprocess.Popen(args, start_new_session=True, cwd='/', stdin=subprocess.DEVNULL,
                             stdout=log, stderr=subprocess.STDOUT)
        return dict(mode='stack', to=previous)

    def qq(self, action, cancelled):
        links = self.m.links
        require(self.m.ROOT == links.BASE and action in ('ensure', 'status', 'close'))
        if links.REPO is None:
            return dict(running=False, valid=True)
        def up():
            tunnel = self.tunnel
            return tunnel is not None and tunnel.poll() is None

        # Studio asks for the status before every send: never wait for docker here.
        if action != 'status':
            with self.tunnel_lock:
                require(not cancelled())
                if action == 'close':
                    links.stop(self.tunnel)
                    self.tunnel = None
                elif not up():
                    # Only a new tunnel needs the containers looked at. A slow
                    # docker must not cut a connection that works.
                    links.check_cutover(cancelled)
                    self.tunnel = links.tunnel(cancelled)
                    if cancelled():
                        links.stop(self.tunnel)
                        raise Refused(GENERIC)
        return dict(running=up(), valid=(links.REPO / 'runtime/supervisor.owner-stop').is_file())
