"""Broker compatible with ``luo/outside.py`` (ALUO_BROKER_FD) plus the media channel.

Runs inside the supervisor (root).
- ``tool`` stages ``data-live/workshop`` into an isolated box dir so
  ``data-live`` remains ``0700 dafeiyu:dafeiyu`` (required by ``web/plan.mjs``
  and ``workshop.py``), runs as UID ``workshop`` (10002) with RLIMITs,
  NO_NEW_PRIVS, memory watchdog, and optional ``bwrap``, then syncs back only
  safe changed regular files via ``dir_fd`` + ``O_NOFOLLOW``.
- ``test`` runs Python and Node tests in fresh copies under UID ``10002``.
- Media decoding uses per-request ``SCM_RIGHTS`` socketpairs on
  ``ALUO_MEDIA_FD`` (zero cross-request desync) and runs ``media_helper.py``
  from ``/opt/dafeiyu-media`` as zero-access UID ``10003``.
"""
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import select
import shutil
import socket
import stat
import struct
import subprocess
import sys
import tempfile
import threading
import time

from . import fence as fence_mod
from .manager import Failure
from .media_helper import OP_CODES

MAX_MESSAGE = 65536
MAX_CALLS = 8
TEST_SECONDS = 600
TOOL_SECONDS = 900
SYNC_FILE_LIMIT = 32 * 1024 * 1024  # RLIMIT_FSIZE of the tools
SYNC_TOTAL_LIMIT = 64 * 1024 * 1024
GENERIC = '隔离服务拒绝了请求。'
# Tools and update tests run code that group members can shape. Until a run has its own user,
# no way to ports other than 80 and 443, and none to this container's own services, the app
# may not start one. Only docker/tests turns this on.
OFF = 'Docker 版暂不支持工具工坊和自我更新。'
MEDIA_LIMIT = 48 * 1024 * 1024  # the video limit in luo/qq_clips.py
CODE_OPS = {v: k for k, v in OP_CODES.items()}

# Tests that depend on macOS Seatbelt / Setup.command / Windows AppContainer.
LINUX_SKIP_TESTS = frozenset({
    'test_fence', 'test_manager_start', 'test_install_fallback',
    'test_orphan_gateway', 'test_film', 'test_phones', 'test_setup',
    'test_devagent', 'test_workshop', 'test_workshop_tools', 'test_selfupdate',
    'test_local_connection',
})


class Refused(ValueError):
    pass


def require(condition, message=GENERIC):
    if not condition:
        raise Refused(message)


def send(sock, **value):
    data = json.dumps(value, ensure_ascii=False).encode()
    require(len(data) <= MAX_MESSAGE)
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


def protected(tree, *, commands=True):
    """Bytes of the install-only trees; releases must match to roll back."""
    tree = Path(tree)
    files = {}
    for name in ('mac', 'platforms', 'windows', 'docker'):
        folder = tree / name
        require(not folder.is_symlink())
        if not folder.is_dir():
            continue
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


def copy_request(tmp, source, dest, cancelled):
    tmp = Path(tmp).resolve()
    require(type(source) is str and len(source) <= 4096 and '\0' not in source)
    parts = Path(source).relative_to(tmp).parts
    require(0 < len(parts) <= 8 and '..' not in parts)
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    count = [4096]
    remaining = [64 * 1024 * 1024]

    def take():
        count[0] -= 1
        require(count[0] >= 0 and not cancelled())

    def copy(directory, out, depth):
        require(depth <= 24)
        out.mkdir(mode=0o700)
        with os.scandir(directory) as entries:
            for entry in entries:
                take()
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
                            and info.st_uid in (os.getuid(), 10001)
                            and info.st_size <= remaining[0])
                    with (out / name).open('xb') as target:
                        while chunk := os.read(fd, 65536):
                            remaining[0] -= len(chunk)
                            require(remaining[0] >= 0 and not cancelled())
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


# -- safe dir_fd workspace staging & sync-back (zero symlink TOCTOU) ---------

_O_SAFE = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK


def _mkdir_owned(path, mode, uid, gid):
    path.mkdir(mode=mode, parents=True, exist_ok=True)
    if os.geteuid() == 0:
        os.chown(path, uid, gid)
    os.chmod(path, mode)


def _copy_safe_tree(src_root, dst_root, *, dir_mode, file_mode, uid, gid,
                    writable_dirs=(), skip_rel=(), record_writable=None):
    """Copy a workspace using dir_fd + O_NOFOLLOW; never follows symlinks."""
    _mkdir_owned(dst_root, dir_mode, uid, gid)
    budget = [SYNC_TOTAL_LIMIT]

    def walk(src_fd, dst_path, rel_parts, cur_dir_mode, cur_file_mode, cur_uid, cur_gid, depth):
        if depth > 24:
            return
        with os.scandir(src_fd) as entries:
            for entry in entries:
                name = entry.name
                rel = '/'.join((*rel_parts, name))
                if rel in skip_rel:
                    continue
                try:
                    info = os.stat(name, dir_fd=src_fd, follow_symlinks=False)
                except OSError:
                    continue
                if stat.S_ISLNK(info.st_mode):
                    continue
                if stat.S_ISDIR(info.st_mode):
                    if depth == 0 and name in writable_dirs:
                        sub_dm, sub_fm, sub_u, sub_g = 0o700, 0o600, 10002, 10002
                    else:
                        sub_dm, sub_fm, sub_u, sub_g = cur_dir_mode, cur_file_mode, cur_uid, cur_gid
                    child_dst = dst_path / name
                    try:
                        child_fd = os.open(name, _O_SAFE | os.O_DIRECTORY, dir_fd=src_fd)
                    except OSError:
                        continue
                    try:
                        _mkdir_owned(child_dst, sub_dm, sub_u, sub_g)
                        walk(child_fd, child_dst, (*rel_parts, name), sub_dm, sub_fm, sub_u, sub_g, depth + 1)
                    finally:
                        os.close(child_fd)
                elif stat.S_ISREG(info.st_mode) and info.st_nlink == 1:
                    if info.st_size > budget[0]:
                        continue
                    try:
                        fd = os.open(name, _O_SAFE, dir_fd=src_fd)
                    except OSError:
                        continue
                    try:
                        st = os.fstat(fd)
                        if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
                            continue
                        track = (record_writable is not None and bool(rel_parts)
                                 and rel_parts[0] in writable_dirs and depth <= 20
                                 and rel != 'state/tmp' and not rel.startswith('state/tmp/'))
                        digest = hashlib.sha256() if (track and st.st_size <= SYNC_FILE_LIMIT) else None
                        written = 0
                        out_path = dst_path / name
                        out_fd = os.open(out_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, cur_file_mode)
                        try:
                            if os.geteuid() == 0:
                                os.fchown(out_fd, cur_uid, cur_gid)
                            os.fchmod(out_fd, cur_file_mode)
                            while chunk := os.read(fd, 65536):
                                budget[0] -= len(chunk)
                                if budget[0] < 0:
                                    raise Refused('工作区文件总量超过限制。')
                                if digest is not None:
                                    digest.update(chunk)
                                written += len(chunk)
                                view = memoryview(chunk)
                                while view:
                                    view = view[os.write(out_fd, view):]
                        finally:
                            os.close(out_fd)
                        if track:
                            record_writable[rel] = (
                                written,
                                digest.hexdigest() if (digest is not None and written <= SYNC_FILE_LIMIT) else None,
                            )
                    finally:
                        os.close(fd)

    src_fd = os.open(src_root, _O_SAFE | os.O_DIRECTORY)
    try:
        walk(src_fd, dst_root, (), dir_mode, file_mode, uid, gid, 0)
    finally:
        os.close(src_fd)


def _hash_fd(fd):
    digest = hashlib.sha256()
    os.lseek(fd, 0, os.SEEK_SET)
    while chunk := os.read(fd, 65536):
        digest.update(chunk)
    return digest.hexdigest()


def _snapshot_writable(root):
    """Map relative file path -> (size, sha256) for writable subdirs (excl. state/tmp).

    A file that cannot be synced has no digest, so it never looks deleted."""
    snap = {}

    def walk(dir_fd, parts, depth):
        if depth > 20:
            return
        with os.scandir(dir_fd) as entries:
            for entry in entries:
                name = entry.name
                rel = '/'.join((*parts, name))
                if rel == 'state/tmp' or rel.startswith('state/tmp/'):
                    continue
                try:
                    info = os.stat(name, dir_fd=dir_fd, follow_symlinks=False)
                except OSError:
                    continue
                if stat.S_ISDIR(info.st_mode):
                    try:
                        child = os.open(name, _O_SAFE | os.O_DIRECTORY, dir_fd=dir_fd)
                    except OSError:
                        continue
                    try:
                        walk(child, (*parts, name), depth + 1)
                    finally:
                        os.close(child)
                elif stat.S_ISREG(info.st_mode):
                    snap[rel] = (info.st_size, None)
                    if info.st_nlink != 1 or info.st_size > SYNC_FILE_LIMIT:
                        continue
                    try:
                        fd = os.open(name, _O_SAFE, dir_fd=dir_fd)
                    except OSError:
                        continue
                    try:
                        st = os.fstat(fd)
                        if stat.S_ISREG(st.st_mode) and st.st_nlink == 1 and st.st_size <= SYNC_FILE_LIMIT:
                            snap[rel] = (st.st_size, _hash_fd(fd))
                    finally:
                        os.close(fd)

    for top in fence_mod.WRITABLE_DIRS:
        target = root / top
        if target.is_symlink() or not target.is_dir():
            continue
        try:
            fd = os.open(target, _O_SAFE | os.O_DIRECTORY)
        except OSError:
            continue
        try:
            walk(fd, (top,), 1)
        finally:
            os.close(fd)
    return snap


def _open_parent_safe(root, rel_parts, *, create=False):
    fd = os.open(root, _O_SAFE | os.O_DIRECTORY)
    try:
        for part in rel_parts:
            if not part or part in ('.', '..') or '/' in part or '\0' in part:
                raise Refused(GENERIC)
            try:
                child = os.open(part, _O_SAFE | os.O_DIRECTORY, dir_fd=fd)
            except FileNotFoundError:
                if not create:
                    raise
                os.mkdir(part, 0o700, dir_fd=fd)
                if os.geteuid() == 0:
                    os.chown(part, 10001, 10001, dir_fd=fd, follow_symlinks=False)
                child = os.open(part, _O_SAFE | os.O_DIRECTORY, dir_fd=fd)
            os.close(fd)
            fd = child
        return fd
    except BaseException:
        os.close(fd)
        raise


def _sync_back(box, workspace, before):
    """Sync only files changed/created/deleted by this tool run back to data-live/workshop."""
    after = _snapshot_writable(box)
    removed = [rel for rel in before if rel not in after]
    changed = [rel for rel, stamp in after.items() if before.get(rel) != stamp]
    if not removed and not changed:
        return
    for rel in removed:
        parts = rel.split('/')
        try:
            parent = _open_parent_safe(workspace, parts[:-1], create=False)
        except (OSError, Refused):
            continue
        try:
            info = os.stat(parts[-1], dir_fd=parent, follow_symlinks=False)
            if stat.S_ISREG(info.st_mode):
                os.unlink(parts[-1], dir_fd=parent)
        except OSError:
            pass
        finally:
            os.close(parent)
    budget = SYNC_TOTAL_LIMIT
    for rel in changed:
        if budget <= 0:
            break
        parts = rel.split('/')
        try:
            src_parent = _open_parent_safe(box, parts[:-1], create=False)
        except (OSError, Refused):
            continue
        try:
            src_fd = os.open(parts[-1], _O_SAFE, dir_fd=src_parent)
        except OSError:
            os.close(src_parent)
            continue
        try:
            info = os.fstat(src_fd)
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > SYNC_FILE_LIMIT:
                continue
            budget -= info.st_size
            dst_parent = _open_parent_safe(workspace, parts[:-1], create=True)
            try:
                tmp_name = '.sync-' + secrets.token_hex(6)
                dst_fd = os.open(tmp_name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600,
                                 dir_fd=dst_parent)
                try:
                    if os.geteuid() == 0:
                        os.fchown(dst_fd, 10001, 10001)
                    os.fchmod(dst_fd, 0o600)
                    os.lseek(src_fd, 0, os.SEEK_SET)
                    while chunk := os.read(src_fd, 65536):
                        view = memoryview(chunk)
                        while view:
                            view = view[os.write(dst_fd, view):]
                    os.fsync(dst_fd)
                except BaseException:
                    os.close(dst_fd)
                    os.unlink(tmp_name, dir_fd=dst_parent)
                    raise
                os.close(dst_fd)
                os.replace(tmp_name, parts[-1], src_dir_fd=dst_parent, dst_dir_fd=dst_parent)
            finally:
                os.close(dst_parent)
        except (OSError, Refused):
            continue
        finally:
            os.close(src_fd)
            os.close(src_parent)


def _chown_tree(path, uid, gid, dir_mode=0o755, file_mode=0o644):
    for current, dirs, files in os.walk(path):
        cp = Path(current)
        if os.geteuid() == 0:
            os.chown(cp, uid, gid)
        os.chmod(cp, dir_mode)
        for name in files:
            item = cp / name
            if item.is_symlink():
                continue
            if os.geteuid() == 0:
                os.chown(item, uid, gid)
            os.chmod(item, file_mode)


class Broker:
    def __init__(self, manager, release, *, workshop=False, single_user=False, use_bwrap=False,
                 on_restart=None, qq_status=None, base=None, setup_port=None, default_bridge=False):
        self.m = manager
        self.base = Path(base) if base is not None else manager.BASE
        self.release = Path(release)
        self.single_user = single_user
        self.files = False
        self.setup_port = setup_port
        self.default_bridge = default_bridge
        self.workshop = workshop and not single_user
        self.use_bwrap = use_bwrap and not single_user
        self.bwrap = shutil.which('bwrap') if self.use_bwrap else None
        self.on_restart = on_restart or (lambda: None)
        self.qq_status = qq_status or (lambda: dict(running=False, valid=True))
        self.control, self.client = socket.socketpair()
        self.done = threading.Event()
        self.slots = threading.BoundedSemaphore(MAX_CALLS)
        self.update = threading.Lock()
        self.sync_lock = threading.Lock()
        self.tickets = {}
        self.active = 0
        self.active_lock = threading.Lock()
        self.thread = threading.Thread(target=self.serve, daemon=True, name='dafeiyu-broker')

    def start(self):
        self.thread.start()

    def close(self):
        self.done.set()
        for sock in (self.client, self.control):
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                sock.close()
            except OSError:
                pass
        if self.thread.ident is not None:
            self.thread.join(2)
        # Drain in-flight handlers before removing ticket directories.
        acquired = 0
        deadline = time.monotonic() + 3
        while acquired < MAX_CALLS and time.monotonic() < deadline:
            if self.slots.acquire(timeout=.1):
                acquired += 1
        for folder in list(self.tickets.values()):
            try:
                folder.cleanup()
            except OSError:
                pass
        self.tickets.clear()
        for _ in range(acquired):
            self.slots.release()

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
                    sock.settimeout(5)
                    if not self.slots.acquire(False):
                        send(sock, error='隔离服务正忙。')
                        continue
                    threading.Thread(target=self.handle, args=(sock,), daemon=True).start()
                    sock = None
                finally:
                    if sock is not None:
                        sock.close()
            except Exception:
                if self.done.is_set():
                    return
            finally:
                for fd in fds:
                    try:
                        os.close(fd)
                    except OSError:
                        pass

    def handle(self, sock):
        fds = []
        try:
            with sock:
                try:
                    send(sock, ready=True)
                    req = receive(sock, fds)

                    def cancelled():
                        return self.done.is_set() or bool(select.select([sock], [], [], 0)[0])

                    send(sock, **self.dispatch(req, fds, cancelled))
                except Exception as exc:
                    try:
                        send(sock, error=str(exc)[:500] if isinstance(exc, (Refused, Failure)) else GENERIC)
                    except OSError:
                        pass
        finally:
            for fd in fds:
                try:
                    os.close(fd)
                except OSError:
                    pass
            self.slots.release()

    def dispatch(self, req, fds, cancelled):
        op = req.pop('op')
        if op in ('tool', 'test', 'install', 'rollback') and not self.workshop:
            raise Refused(OFF)
        if op == 'tool':
            require(set(req) == {'memory_mb'} and len(fds) in (4, 5))
            return self.tool(fds, req['memory_mb'], cancelled)
        require(not fds)
        if op == 'test':
            require(set(req) == {'folder'})
            return self.test(req['folder'], cancelled)
        if op == 'file':
            from . import file_service
            require(self.files and not self.single_user and set(req) == {'source', 'folder', 'action', 'index', 'name'})
            return file_service.convert(self.m, cancelled, **req)
        if op == 'qq':
            require(set(req) == {'action'})
            return self.qq(req['action'])
        if op == 'state':
            require(not req)
            stack = self.m.stack()
            return dict(previous=stack[-2] if len(stack) > 1 else None,
                        marker=self.m.pending(), ports=())
        with self.update:
            require(not cancelled())
            if op == 'setup':
                require(self.setup_port and not self.m.pending())
                command = [sys.executable, '-I', '-B', str(self.base / 'docker/setup_service.py'),
                           str(self.m.HOME), str(self.setup_port), str(int(self.default_bridge))]
                result = subprocess.run(command, input=json.dumps(req).encode(), timeout=10,
                                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                        env={'PATH': '/usr/local/bin:/usr/bin:/bin'}, umask=0o077,
                                        preexec_fn=None if self.single_user else fence_mod.preexec_for('dafeiyu', with_limits=False))
                require(result.returncode == 0)
                return dict(ok=True)
            if op == 'install':
                require(set(req) == {'ticket', 'patch_id'} or set(req) == {'ticket', 'patch_id', 'require_ready'})
                return self.install(req['ticket'], req['patch_id'], cancelled,
                                    require_ready=req.get('require_ready', True))
            if op == 'rollback':
                display = req.pop('owner_name', '机主')
                require(not req and type(display) is str and 1 <= len(display) <= 12 and display.isprintable())
                return self.rollback(cancelled, display)
            require(not req)
            if op == 'restart':
                self.on_restart()
                return {}
        raise Refused(GENERIC)

    def _note(self, delta):
        with self.active_lock:
            self.active += delta
            left = self.active
        if left == 0 and delta < 0 and not self.single_user:
            fence_mod.sweep_uid(10002)

    def tool(self, fds, memory, cancelled):
        import fcntl
        require(type(memory) is int and 0 <= memory <= 65536)
        for fd, access in zip(fds, (1, 1, 1, 0, 0)):
            require(stat.S_ISFIFO(os.fstat(fd).st_mode)
                    and fcntl.fcntl(fd, fcntl.F_GETFL) & os.O_ACCMODE == access)
        out, err, rpc_out, rpc_in, *stdin = fds
        workspace = (self.m.HOME / 'workshop').resolve()
        box_root = self.m.ROOT / 'run/workshop-box'
        _mkdir_owned(box_root, 0o711, 0, 0)
        box = box_root / ('box-' + secrets.token_hex(8))
        shim = self.base / 'docker/workshop_shim.py'
        require(shim.is_file() and not shim.is_symlink())
        child = None
        over = False
        self._note(1)
        try:
            before = {}
            _copy_safe_tree(
                workspace, box,
                dir_mode=0o750, file_mode=0o640, uid=0, gid=10002,
                writable_dirs=fence_mod.WRITABLE_DIRS,
                skip_rel=('state/tmp', '.git'),
                record_writable=before,
            )
            _mkdir_owned(box / '.git', 0o750, 0, 0)
            for name in fence_mod.WRITABLE_DIRS:
                target = box / name
                if not target.exists():
                    _mkdir_owned(target, 0o700, 10002, 10002)
            _mkdir_owned(box / 'state/tmp', 0o700, 10002, 10002)
            box_stub = box / '.runtime/workshop_stub.py'
            require(box_stub.is_file() and not box_stub.is_symlink())
            command = [sys.executable, '-I', '-B', str(shim),
                       str(rpc_out), str(rpc_in), str(box_stub),
                       str(workspace), str(box)]
            if self.bwrap:
                command = fence_mod.bwrap_wrap(
                    self.bwrap, workspace=box,
                    writable_subdirs=fence_mod.WRITABLE_DIRS,
                    extra_ro_binds=(shim,),
                ) + command
            env = {'PATH': '/usr/local/bin:/usr/bin:/bin', 'HOME': str(box),
                   'TMPDIR': str(box / 'state/tmp'), 'LANG': 'en_US.UTF-8',
                   'PYTHONDONTWRITEBYTECODE': '1'}
            require(not cancelled())
            child = subprocess.Popen(
                command, cwd=box, env=env, start_new_session=True,
                pass_fds=(rpc_out, rpc_in),
                stdin=stdin[0] if stdin else subprocess.DEVNULL,
                stdout=out, stderr=err,
                preexec_fn=fence_mod.preexec_for('workshop'),
            )
            # Parent closes its copies of the child FDs immediately after fork.
            for fd in fds:
                try:
                    os.close(fd)
                except OSError:
                    pass
            fds.clear()  # The caller closes what is left in this list. By then the numbers belong to others.
            over = fence_mod.watch_memory(child, memory, cancelled, TOOL_SECONDS)
            fence_mod.kill_group(child)
            with self.sync_lock:
                _sync_back(box, workspace, before)
            return dict(exit=child.returncode, over_memory=over)
        finally:
            for fd in fds:
                try:
                    os.close(fd)
                except OSError:
                    pass
            if child is not None:
                fence_mod.kill_group(child)
            self._note(-1)
            shutil.rmtree(box, ignore_errors=True)

    def test(self, source, cancelled):
        tmp_root = (self.m.ROOT / 'run/tmp').resolve()
        tmp_root.mkdir(mode=0o700, parents=True, exist_ok=True)
        staging = self.m.ROOT / 'staging'
        staging.mkdir(mode=0o711, exist_ok=True)
        if os.geteuid() == 0:
            os.chmod(staging, 0o711)
        folder = tempfile.TemporaryDirectory(dir=staging)
        try:
            base = Path(folder.name)
            os.chmod(base, 0o700)
            snapshot = base / 'files'
            copy_request(tmp_root, source, snapshot, cancelled)
            require(protected(snapshot) == protected(self.release),
                    '隔离用的文件只能随安装包更新。')
            extra = {p.relative_to(snapshot) for p in snapshot.rglob('*') if p.is_file()} \
                - set(self.m.contents(snapshot))
            require(not extra, '这个文件不会被安装：' + str(min(extra, default=''))[:200])
            with tempfile.TemporaryDirectory(dir=staging) as work_name:
                work = Path(work_name)
                os.chmod(work, 0o711)
                self._note(1)
                try:
                    ok, passed, failed, output = run_tests(snapshot, work, cancelled,
                                                           use_bwrap=bool(self.bwrap))
                except subprocess.TimeoutExpired:
                    ok, passed, failed, output = False, 0, 1, '测试超过 600 秒，已中止。'
                finally:
                    self._note(-1)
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

    def install(self, ticket, patch_id, cancelled, *, require_ready=True):
        require(type(ticket) is str and ticket in self.tickets and type(patch_id) is str
                and re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,79}', patch_id))
        if self.m.PENDING.exists():
            return dict(busy=True)
        with self.tickets.pop(ticket) as folder:
            name, _target = self.m.stage(Path(folder) / 'files')
        if name != self.release.name:
            # Do NOT push to releases.json here; supervisor.advance() pushes it on restart.
            self.m.write(self.m.PENDING, dict(
                from_release=self.release.name, to_release=name, patch_id=patch_id,
                at=time.time(), require_ready=bool(require_ready),
                probation_seconds=600, health_seconds=60, ready_seconds=120))
        return dict(release=name)

    def rollback(self, cancelled, display):
        trial = self.m.pending()
        probation = trial and trial['to_release'] == self.release.name
        stack = self.m.stack()
        previous = trial['from_release'] if probation else stack[-2] if len(stack) > 1 else None
        require(previous, '没有更早的版本可以回退')
        tree = self.m.release_path(previous)
        require(previous.startswith('1.0-')
                and (tree / 'docker/broker.py').is_file()
                and self.m.fingerprint(tree) == previous
                and protected(tree, commands=False) == protected(self.release, commands=False),
                '上一个版本和现在不一样，要退回去请换回旧镜像。')
        require(not cancelled())
        if probation:
            self.m.write(self.m.UNHEALTHY, dict(patch_id=trial['patch_id'],
                                                reason=display + '手动回滚', at=time.time()))
            self.on_restart()
            return dict(mode='probation', to=previous)
        self.m.save_stack(stack[:-1])
        self.on_restart()
        return dict(mode='stack', to=previous)

    def qq(self, action):
        require(action in ('ensure', 'status', 'close'))
        return self.qq_status()


def _drain_stream(command, cwd, env, deadline, cancelled, use_bwrap=False, bwrap=None, scratch=None):
    if use_bwrap and bwrap:
        command = fence_mod.bwrap_wrap(
            bwrap, workspace=cwd, network=False,
            extra_binds=(scratch,) if scratch else (),
        ) + command
    child = subprocess.Popen(
        command, cwd=cwd, env=env, start_new_session=True,
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        stdin=subprocess.DEVNULL,
        preexec_fn=fence_mod.preexec_for('workshop'),
    )
    os.set_blocking(child.stdout.fileno(), False)
    output = bytearray()
    try:
        while True:
            require(not cancelled())
            left = deadline - time.monotonic()
            if left <= 0:
                raise subprocess.TimeoutExpired(command[0], TEST_SECONDS)
            ready, _, _ = select.select([child.stdout], [], [], min(.1, left))
            if ready:
                try:
                    chunk = os.read(child.stdout.fileno(), 65536)
                except BlockingIOError:
                    chunk = b''
                if chunk:
                    output.extend(chunk)
                    if len(output) > 65536:
                        del output[:-65536]
                elif child.poll() is not None:
                    break
            elif child.poll() is not None:
                # Drain any remaining bytes after exit.
                try:
                    while chunk := os.read(child.stdout.fileno(), 65536):
                        output.extend(chunk)
                        if len(output) > 65536:
                            del output[:-65536]
                except (BlockingIOError, OSError):
                    pass
                break
    finally:
        fence_mod.kill_group(child)
        try:
            child.stdout.close()
        except OSError:
            pass
    return child.returncode, output.decode('utf8', 'replace')


def run_tests(snapshot, work, cancelled=lambda: False, use_bwrap=False):
    snapshot = Path(snapshot)
    work = Path(work)
    bwrap = shutil.which('bwrap') if use_bwrap else None
    tests = snapshot / 'tests'
    py_cases = sorted(p.stem for p in tests.glob('test_*.py') if p.stem not in LINUX_SKIP_TESTS)
    if not py_cases:
        return False, 0, 0, '这个版本里没有可在 Linux 运行的测试。'
    tree = work / 'py'
    shutil.copytree(snapshot, tree)
    scratch = work / 'scratch'
    scratch.mkdir(mode=0o700)
    _chown_tree(tree, 10002, 10002, dir_mode=0o755, file_mode=0o644)
    _chown_tree(scratch, 10002, 10002, dir_mode=0o700, file_mode=0o600)
    env = {'PATH': '/usr/local/bin:/usr/bin:/bin', 'HOME': str(scratch),
           'TMPDIR': str(scratch), 'ALUO_ROOT': str(scratch / 'ALuo'),
           'PYTHONDONTWRITEBYTECODE': '1', 'LANG': 'en_US.UTF-8',
           'PYTHONPATH': os.pathsep.join((str(tree), str(tree / 'tests')))}
    deadline = time.monotonic() + TEST_SECONDS
    command = [sys.executable, '-B', '-m', 'unittest', *py_cases]
    rc, text = _drain_stream(command, tree, env, deadline, cancelled,
                             use_bwrap=use_bwrap, bwrap=bwrap, scratch=scratch)
    match = re.search(r'^Ran (\d+) tests? in', text, re.M)
    total = int(match[1]) if match else 0
    if rc or not total:
        failed = sum(int(n) for n in re.findall(r'(?:failures|errors|unexpected successes)=(\d+)', text)) or 1
        return False, max(0, total - failed), failed, text

    node_cases = sorted((snapshot / 'tests').glob('test_*.mjs'))
    if node_cases:
        node = shutil.which('node')
        if not node:
            return False, total, 1, '找不到 Node.js，无法完成前端测试。'
        # Run Node tests in a fresh 0700 copy so plan.mjs passes its dir checks
        # and Python tests cannot taint them.
        node_tree = work / 'node'
        shutil.copytree(snapshot, node_tree)
        _chown_tree(node_tree, 10002, 10002, dir_mode=0o700, file_mode=0o600)
        node_scratch = work / 'node_scratch'
        node_scratch.mkdir(mode=0o700)
        _chown_tree(node_scratch, 10002, 10002, dir_mode=0o700, file_mode=0o600)
        node_env = {'PATH': '/usr/local/bin:/usr/bin:/bin', 'HOME': str(node_scratch),
                    'TMPDIR': str(node_scratch), 'LANG': 'en_US.UTF-8'}
        for test in node_cases:
            nrc, ntext = _drain_stream([node, str(test.relative_to(snapshot))],
                                       node_tree, node_env, deadline, cancelled,
                                       use_bwrap=use_bwrap, bwrap=bwrap, scratch=node_scratch)
            if nrc:
                return False, total, 1, text + '\n' + test.name + ' 失败\n' + ntext
            total += 1
    return True, total, 0, text


def _recv_exact(sock, count):
    data = bytearray()
    while len(data) < count:
        chunk = sock.recv(count - len(data))
        if not chunk:
            raise OSError('media channel closed')
        data.extend(chunk)
    return bytes(data)


class MediaServer:
    """ALUO_MEDIA_FD dispatcher using per-request SCM_RIGHTS socketpairs.

    Each decode runs over its own private socketpair so a timeout or worker
    restart can never desynchronize framing for subsequent requests.
    """

    def __init__(self, release, *, single_user=False, use_bwrap=False, media_root=None):
        self.release = Path(release)
        self.single_user = single_user
        env_root = os.environ.get('DAFEIYU_MEDIA_ROOT')
        if media_root is not None:
            self.media_root = Path(media_root)
        elif env_root and (Path(env_root) / 'media_helper.py').is_file():
            self.media_root = Path(env_root)
        else:
            self.media_root = None
        self.helper = (self.media_root / 'media_helper.py' if self.media_root
                       else self.release / 'docker/media_helper.py')
        self.bwrap = shutil.which('bwrap') if use_bwrap and not single_user else None
        self.control, self.client = socket.socketpair()
        self.slots = threading.BoundedSemaphore(4)
        self.done = threading.Event()
        self.thread = threading.Thread(target=self._serve, daemon=True, name='dafeiyu-media')

    def start(self):
        self.thread.start()

    def close(self):
        self.done.set()
        for sock in (self.control, self.client):
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                sock.close()
            except OSError:
                pass
        if self.thread.ident is not None:
            self.thread.join(2)

    def _serve(self):
        while not self.done.is_set():
            fds = []
            try:
                tag, fds, flags, _ = socket.recv_fds(self.control, 1, 1)
                if not tag:
                    return
                if tag != b'M' or flags & socket.MSG_CTRUNC or len(fds) != 1:
                    continue
                if not stat.S_ISSOCK(os.fstat(fds[0]).st_mode):
                    continue
                sock = socket.socket(fileno=fds.pop())
                sock.set_inheritable(False)
                if not self.slots.acquire(timeout=.5):
                    sock.close()
                    continue
                threading.Thread(target=self._handle, args=(sock,), daemon=True).start()
            except Exception:
                if self.done.is_set():
                    return
            finally:
                for fd in fds:
                    try:
                        os.close(fd)
                    except OSError:
                        pass

    def _handle(self, sock):
        try:
            with sock:
                sock.settimeout(25)
                size = struct.unpack('!I', _recv_exact(sock, 4))[0]
                if not 1 < size <= MEDIA_LIMIT + 2:
                    return
                payload = _recv_exact(sock, size)
                extended = bool(payload[0] & 128)
                operation = CODE_OPS.get(payload[0] & 127)
                seconds = payload[1] if extended else 20
                result = self.decode(operation, payload[2 if extended else 1:], seconds)
                sock.sendall(struct.pack('!I', len(result)) + result)
        except (OSError, ValueError, struct.error):
            pass
        finally:
            self.slots.release()

    def decode(self, operation, data, seconds=20):
        if operation not in OP_CODES or not 1 <= seconds <= 20 or not 24 <= len(data) <= MEDIA_LIMIT:
            return b''
        if self.single_user:
            if operation in ('film', 'short', 'look'):
                return b''
            sys.path.insert(0, str(self.release))
            try:
                from platforms.linux import _local_decode
                return _local_decode(operation, data, seconds)
            except Exception:
                return b''
            finally:
                try:
                    sys.path.remove(str(self.release))
                except ValueError:
                    pass
        with tempfile.TemporaryDirectory(prefix='dfy-mrun-') as temp_dir:
            if os.geteuid() == 0:
                os.chown(temp_dir, 10003, 10003)
            os.chmod(temp_dir, 0o700)
            command = [sys.executable, '-I', '-B', str(self.helper), operation, str(seconds)]
            if self.bwrap:
                ro_root = self.media_root or self.helper.parent
                command = fence_mod.bwrap_wrap(
                    self.bwrap, network=False, media=True,
                    extra_ro_binds=(ro_root,),
                ) + command
            with tempfile.TemporaryFile() as output:
                return self._run_media(command, temp_dir, data, seconds, output)

    def _run_media(self, command, temp_dir, data, seconds, output):
        child = None
        try:
            child = subprocess.Popen(
                command, stdin=subprocess.PIPE, stdout=output, stderr=subprocess.DEVNULL,
                cwd=temp_dir, start_new_session=True,
                env={'PATH': '/usr/local/bin:/usr/bin:/bin', 'HOME': '/nonexistent',
                     'TMPDIR': temp_dir, 'LANG': 'C'},
                preexec_fn=fence_mod.preexec_for('media', with_limits=False, media_limits=True),
            )
            child.communicate(input=data, timeout=seconds+2)
            output.seek(0)
            out = output.read((16 << 20)+1)
            if child.returncode != 0 or len(out) > 16 * 1024 * 1024:
                return b''
            return out
        except (OSError, subprocess.SubprocessError):
            return b''
        finally:
            if child is not None:
                fence_mod.kill_group(child)
