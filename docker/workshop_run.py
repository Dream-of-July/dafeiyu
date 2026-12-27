"""Root-owned UID leases, bounded tmpfs and tree cleanup for workshop jobs."""
from contextlib import contextmanager
from itertools import cycle
import os
from pathlib import Path
import resource
import signal
import subprocess
import tempfile
import threading
import time

from . import fence

_LOCK = threading.Lock()
_BUSY = set()
# Keep the original first slot. Media, documents and Studio have fixed UIDs.
_POOL = (10002, *range(20000, 20063))
_TEST_POOL = range(21000, 25096)
_TEST_IDS = cycle(_TEST_POOL)
MAX_DISK = 64 << 20
MAX_ENTRIES = 8192


def members(uid):
    for name in os.listdir('/proc'):
        if not name.isdecimal():
            continue
        try:
            with open('/proc/' + name + '/status', 'rb') as stream:
                fields = dict(line.split(b':', 1) for line in stream if b':' in line)
            if int(fields[b'Uid'].split()[0]) == uid and fields[b'State'].split()[0] != b'Z':
                yield int(name)
        except (FileNotFoundError, ProcessLookupError):
            continue


def drain(uid):
    # Recheck ownership after pinning the PID. Never signal a recycled PID.
    for _ in range(20):
        pids = list(members(uid))
        if not pids:
            return
        for pid in pids:
            try:
                fd = os.pidfd_open(pid)
                try:
                    if pid in members(uid):
                        signal.pidfd_send_signal(fd, signal.SIGKILL)
                finally:
                    os.close(fd)
            except (ProcessLookupError, FileNotFoundError):
                pass
        time.sleep(.025)
    raise OSError('workshop UID still busy')


@contextmanager
def lease(*, testing=False):
    with _LOCK:
        pool = (next(_TEST_IDS) for _ in _TEST_POOL) if testing else _POOL
        uid = next((u for u in pool if u not in _BUSY and not any(members(u))), None)
        if uid is None:
            raise OSError('no free workshop user')
        _BUSY.add(uid)
    try:
        yield uid
    finally:
        # An incomplete sweep quarantines this slot until supervisor restart.
        drain(uid)
        with _LOCK:
            _BUSY.remove(uid)


def preexec(uid, *, testing=False):
    def apply():
        fence.drop_to(uid, uid)
        fence.limits(nproc=256 if testing else 64)
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    return apply


@contextmanager
def temporary():
    # Docker's existing /dev/shm provides a hard aggregate ceiling, including
    # unlinked but open files. Never fall back to the persistent data volume.
    root = '/dev/shm'
    info = os.statvfs(root)
    with open('/proc/self/mountinfo', encoding='ascii') as mounts:
        tmpfs = any(row.split()[4] == root and ' - tmpfs ' in row for row in mounts)
    if not tmpfs or not 0 < info.f_blocks * info.f_frsize <= MAX_DISK:
        raise OSError('a bounded private tmpfs is required')
    with tempfile.TemporaryDirectory(dir=root, prefix='workshop-') as temp:
        os.chmod(temp, 0o711)
        yield Path(temp)


def disk_ok(root):
    count = size = 0

    def scan(parent, name, depth):
        nonlocal count, size
        if depth > 32:
            return False
        fd = os.open(name, os.O_DIRECTORY | os.O_NOFOLLOW | os.O_RDONLY, dir_fd=parent)
        try:
            with os.scandir(fd) as entries:
                for item in entries:
                    count += 1
                    try:
                        size += item.stat(follow_symlinks=False).st_size
                        if item.is_dir(follow_symlinks=False) and not scan(fd, item.name, depth + 1):
                            return False
                    except FileNotFoundError:
                        continue
                    if count > MAX_ENTRIES or size > MAX_DISK:
                        return False
            return True
        finally:
            os.close(fd)

    return scan(None, root, 0)


def stop(child, uid):
    if child is not None:
        if child.poll() is None:
            child.kill()
        drain(uid)
        child.wait(timeout=5)


def watch(child, uid, box, memory, cancelled, seconds):
    deadline = time.monotonic() + seconds
    limit = min(memory or 1024, 1024) << 20
    while child.poll() is None:
        if cancelled() or time.monotonic() >= deadline or not disk_ok(box):
            return False, False
        if rss(uid) > limit:
            return False, True
        time.sleep(.05)
    return child.returncode == 0 and disk_ok(box) and not cancelled(), False


def rss(uid):
    total = 0
    for pid in members(uid):
        try:
            with open(f'/proc/{pid}/statm', 'rb') as stream:
                statm = stream.read().split()
                if statm:
                    total += int(statm[1])
        except (FileNotFoundError, ProcessLookupError):
            continue
    return total * os.sysconf('SC_PAGE_SIZE')


# Separate image release gates. Both still require the startup isolation probes.
WORKSHOP_VERIFIED = True
SELF_UPDATE_VERIFIED = False


def available(base):
    import sys
    if os.geteuid() != 0 or sys.platform != 'linux':
        return False
    try:
        with temporary() as folder, lease() as uid:
            root = folder / 'probe'
            root.mkdir()
            os.chown(root, uid, uid)
            sentinel = folder / 'outside'
            sentinel.write_bytes(b'synthetic')
            sentinel.chmod(0o644)
            with lease() as other:
                if uid == other:
                    return False
            cmd = [sys.executable, '-I', '-S', '-B', str(base / 'docker/workshop_shim.py'),
                   'probe', str(sentinel)]
            child = subprocess.Popen(cmd, start_new_session=True, cwd=root, preexec_fn=preexec(uid),
                                     env={'PATH': '/usr/local/bin:/usr/bin:/bin', 'HOME': str(root)},
                                     stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
            try:
                handle = os.pidfd_open(child.pid)
                os.close(handle)
                data, _ = child.communicate(timeout=5)
                return child.returncode == 0 and data == b'isolated\n'
            finally:
                stop(child, uid)
    except (OSError, ValueError, KeyError, AttributeError, subprocess.SubprocessError):
        return False
