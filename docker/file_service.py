"""Only the manager touches dev/. A single dropped-UID decoder gets a private copy."""
from contextlib import contextmanager
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import threading
import time

from . import fence

LIMIT = 256 << 20
UID = 10004
READ = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
LOCK = threading.Lock()


def require(ok):
    if not ok:
        raise ValueError


@contextmanager
def directory(root, parts, owner):
    fd = os.open(root, READ | os.O_DIRECTORY)
    try:
        for name in parts:
            child = os.open(name, READ | os.O_DIRECTORY, dir_fd=fd)
            os.close(fd)
            fd = child
            require(os.fstat(fd).st_uid == owner)
        yield fd
    finally:
        os.close(fd)


@contextmanager
def regular(fd, name, owner, limit):
    with os.fdopen(os.open(name, READ, dir_fd=fd), 'rb') as stream:
        info = os.fstat(stream.fileno())
        require(stat.S_ISREG(info.st_mode) and info.st_uid == owner and info.st_nlink == 1
                and info.st_size <= limit)
        yield stream


def paths(home, source, folder, action, name, index):
    require(action in ('convert', 'member', 'render') and type(index) is int and 0 <= index <= 9999
            and (action != 'render' or index > 0) and (action != 'convert' or index == 0))
    require(type(name) is str and len(name) <= 1024 and not name.casefold().endswith('.secret'))
    require(all(type(p) is str and len(p) <= 4096 and '\0' not in p for p in (source, folder)))
    parts = Path(source).relative_to(home / 'dev').parts
    require(0 < len(parts) <= 24 and all(p != '..' and not p.casefold().endswith('.secret') for p in parts))
    require(parts[-1] == 'source')
    dest = Path(source).parent / 'converted'
    if action == 'member':
        dest /= f'item-{index+1}'
    require(dest == Path(folder))
    return ('dev', *parts[:-1]), dest.relative_to(home).parts


def copy(stream, dest, limit, check):
    total = 0
    while chunk := stream.read(65536):
        check()
        total += len(chunk)
        require(total <= limit)
        dest.write(chunk)
    return total


def publish(target, out, action, index, check, *, owner=UID, recipient=10001):
    files, created = [], []
    with directory(out, (), owner) as fd:
        if action == 'render':
            files.append(f'{index:04d}-1.jpg')
        else:
            with regular(fd, 'manifest.json', owner, 4 << 20) as stream:
                manifest = json.load(stream)
            require(type(manifest) is dict and type(manifest.get('ok')) is bool)
            if manifest['ok']:
                parts = manifest['parts']
                require(type(parts) is list and len(parts) <= 9999)
                for i, part in enumerate(parts, 1):
                    if part['text'] is not None:
                        require(part['text'] == f'{i:04d}.txt')
                        files.append(part['text'])
                    require(type(part['images']) is list)
                    for j, image in enumerate(part['images'], 1):
                        require(image == f'{i:04d}-{j}.jpg' and len(files) < 20000)
                        files.append(image)
            files.append('manifest.json')
        remaining = LIMIT
        try:
            for name in files:
                check()
                limit = min(remaining, (4 if name == 'manifest.json' else 16) << 20)
                with regular(fd, name, owner, limit) as stream:
                    if name.endswith('.jpg'):
                        require(stream.read(3) == b'\xff\xd8\xff')
                        stream.seek(0)
                    dest = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=target)
                    created.append(name)
                    with os.fdopen(dest, 'wb') as output:
                        remaining -= copy(stream, output, limit, check)
                        if os.geteuid() == 0:
                            os.fchown(dest, recipient, recipient)
        except BaseException:
            for name in reversed(created):
                os.unlink(name, dir_fd=target)
            raise
    return dict(ok=True, images=files) if action == 'render' else dict(ok=True)


@contextmanager
def stage(root):
    with tempfile.TemporaryDirectory(dir=root / 'run', prefix='file-') as tmp:
        base = Path(tmp)
        base.chmod(0o711)
        out = base / 'out'
        out.mkdir(mode=0o700)
        os.chown(out, UID, UID)
        yield base / 'input', out


def run(base, source, out, action, index, name, check):
    os.chmod(source, 0o400)
    os.chown(source, UID, UID)
    cmd = [sys.executable, '-I', '-S', '-B', str(base / 'docker/file_worker.py'),
           str(source), str(out), action, str(index), Path(name).suffix[:20]]
    child = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, cwd=out, start_new_session=True,
                             env=dict(PATH='/usr/bin:/bin', HOME=str(out), TMPDIR=str(out), LANG='C.UTF-8', MALLOC_ARENA_MAX='2'),
                             preexec_fn=fence.preexec_for('document', media_limits=True))
    try:
        while child.poll() is None:
            check()
            require(fence.group_rss(child.pid) <= 1 << 30)
            total = 0
            with os.scandir(out) as entries:
                for i, entry in enumerate(entries):
                    try:
                        total += entry.stat(follow_symlinks=False).st_size
                    except FileNotFoundError:
                        continue
                    require(i < 32000 and total <= LIMIT)
            time.sleep(.05)
        require(child.returncode == 0)
    finally:
        fence.kill_group(child)


def available(manager):
    if os.geteuid() != 0 or not sys.platform.startswith('linux'):
        return False
    try:
        with LOCK, stage(manager.ROOT) as (source, out):
            source.write_bytes(b'probe')
            end = time.monotonic() + 5
            run(manager.BASE, source, out, 'probe', 0, '', lambda: require(time.monotonic() < end))
            return True
    except (OSError, ValueError, subprocess.SubprocessError):
        return False


def convert(manager, cancelled, *, source, folder, action, name, index):
    home = manager.HOME
    src, dst = paths(home, source, folder, action, name, index)
    end = time.monotonic() + 120

    def check():
        require(not cancelled() and time.monotonic() < end)

    while not LOCK.acquire(timeout=.05):
        check()
    try:
        check()
        with directory(home, src, 10001) as parent, directory(home, dst, 10001) as target:
            if action == 'render':
                image = f'{index:04d}-1.jpg'
                try:
                    with regular(target, image, 10001, 16 << 20) as cached:
                        require(cached.read(3) == b'\xff\xd8\xff')
                    return dict(ok=True, images=[image])
                except FileNotFoundError:
                    pass
            else:
                with os.scandir(target) as entries:
                    require(next(entries, None) is None)
            with stage(manager.ROOT) as (input_path, out):
                with regular(parent, 'source', 10001, LIMIT) as original, input_path.open('xb') as dest:
                    copy(original, dest, LIMIT, check)
                run(manager.BASE, input_path, out, action, index, name, check)
                check()
                return publish(target, out, action, index, check)
    finally:
        LOCK.release()
