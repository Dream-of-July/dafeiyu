"""POSIX file handling, also used by the macOS implementation."""
from contextlib import contextmanager
import errno
import os
from pathlib import Path
import secrets
import stat
import time


def patiently(action, *args, seconds):
    """Repeat a rename or removal while another program has one of the files open.

    Windows refuses it until the last handle is closed, and virus scanners open every new file.
    """
    until = time.monotonic() + seconds
    while True:
        try:
            return action(*args)
        except OSError as error:
            # A folder still holds what was just deleted from it until those handles close too.
            if error.errno not in (errno.EACCES, errno.EPERM, errno.ENOTEMPTY) or time.monotonic() >= until:
                raise
        time.sleep(.1)


@contextmanager
def directory(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        yield fd
    finally:
        os.close(fd)


def directory_info(handle):
    return os.fstat(handle)


def private_mkdir(path, *, parents=False):
    Path(path).mkdir(mode=0o700, parents=parents, exist_ok=True)


def prepare_database(path):
    pass


def open_file(path, flags=os.O_RDONLY, *, parent=None, mode=0o600, nonblocking=True):
    flags |= os.O_NOFOLLOW
    if nonblocking:
        flags |= os.O_NONBLOCK
    return os.open(path, flags, mode, dir_fd=parent)


def _mode(info, exact, mask):
    return (exact is None or stat.S_IMODE(info.st_mode) == exact) and not info.st_mode & mask


def _private_file(info, exact, mask):
    return (stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid()
            and info.st_nlink == 1 and _mode(info, exact, mask))


def private_file(fd, *, exact=None, mask=0o077):
    return _private_file(os.fstat(fd), exact, mask)


def private_path(path, *, exact=None, mask=0o077, info=None):
    return _private_file(os.lstat(path) if info is None else info, exact, mask)


def private_permissions(path):
    return not Path(path).stat().st_mode & 0o077


def private_stat(parent, name, *, exact=None, mask=0o077):
    info = os.stat(name, dir_fd=parent, follow_symlinks=False)
    if not _private_file(info, exact, mask):
        raise ValueError('invalid private file')
    return info


def private_directory(path, *, mask=0o077, handle=None):
    info = os.lstat(path) if handle is None else directory_info(handle)
    return stat.S_ISDIR(info.st_mode) and info.st_uid == os.getuid() and not info.st_mode & mask


def enforce_private(fd):
    os.fchmod(fd, 0o600)


def enforce_private_path(path):
    os.chmod(path, 0o600)


def lock_exclusive(fd):
    import fcntl

    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)


def replace(source, target, *, parent=None):
    if parent is None:
        os.replace(source, target)
    else:
        os.replace(source, target, src_dir_fd=parent, dst_dir_fd=parent)


def unlink(path, *, parent=None):
    if parent is None:
        os.unlink(path)
    else:
        os.unlink(path, dir_fd=parent)


def atomic_write(backend, path, data, *, parent=None, before_replace=None, sync=True):
    path = Path(path)
    pending = path.with_name('.' + path.name + '.' + secrets.token_hex(8))
    fd = backend.open_file(pending, os.O_WRONLY | os.O_CREAT | os.O_EXCL, parent=parent, nonblocking=False)
    try:
        with os.fdopen(fd, 'wb') as stream:
            backend.enforce_private(fd)
            stream.write(data)
            if sync:
                stream.flush()
                os.fsync(fd)
        if before_replace is not None:
            before_replace()
        backend.replace(pending, path, parent=parent)
    except BaseException:
        try:
            backend.unlink(pending, parent=parent)
        except FileNotFoundError:
            pass
        raise


def terminate_group(process, signal):
    try:
        os.killpg(process.pid, signal)
    except ProcessLookupError:
        pass
