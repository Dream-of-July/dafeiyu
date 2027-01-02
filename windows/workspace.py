"""No reparse points, NT device names, alternate streams or short-name aliases."""
from contextlib import ExitStack, contextmanager
import os
from pathlib import Path
import re
import stat

from platforms import native
from platforms.base import patiently
from .package import RESERVED

SIZE = 64 << 20
COUNT = 8192
WRITABLE = ('tools', 'tests', 'hooks', 'notes', 'state')


def component(name):
    if (not name or name.endswith((' ', '.')) or re.search(r'[<>:"/\\|?*~\x00-\x1f]', name)
            or RESERVED.fullmatch(name.partition('.')[0].rstrip())):
        raise ValueError('invalid workspace entry')
    return name


@contextmanager
def parent(root, parts, create=False):
    path = Path(root)
    with ExitStack() as held:
        directory = held.enter_context(native.directory(path))
        for part in parts:
            path = path / component(part)
            if create:
                path.mkdir(exist_ok=True)
            directory = held.enter_context(native.directory(path))
        yield directory


def read(root, parts, limit):
    with parent(root, parts[:-1]) as directory:
        fd = native.open_file(component(parts[-1]), parent=directory)
        with os.fdopen(fd, 'rb') as stream:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > limit:
                raise ValueError('invalid or oversized file')
            data = stream.read(info.st_size + 1)
            if len(data) != info.st_size:
                raise ValueError('unstable file')
            return data


def entries(root, parts=(), *, skip=lambda parts: False):
    """Hold each ancestor during enumeration. Never recurse through a reparse point."""
    if len(parts) > 32:
        raise ValueError('workspace too deep')
    path = root.joinpath(*parts)
    with native.directory(path), os.scandir(path) as children:
        for child in children:
            rel = (*parts, child.name)
            if skip(rel):
                continue
            component(child.name)
            try:
                info = child.stat(follow_symlinks=False)
            except FileNotFoundError:
                continue
            if getattr(info, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                raise ValueError('reparse point')
            if stat.S_ISDIR(info.st_mode):
                yield rel, None
                yield from entries(root, rel, skip=skip)
            elif stat.S_ISREG(info.st_mode):
                yield rel, info.st_size
            else:
                raise ValueError('invalid workspace entry')


def disk_check(work, *, links=False):
    """Measure a box while its program works in it. Holding a folder open would stop the program from deleting it.
    The shipped tests make links to see them refused. With `links` those are passed over, and never followed."""
    total = count = 0
    folders = [(Path(work), 0)]
    while folders:
        path, depth = folders.pop()
        if depth > 32:
            raise ValueError('workspace too deep')
        try:
            # Windows refuses a folder that is being deleted until the last handle to it closes.
            with patiently(os.scandir, path, seconds=2) as children:
                for child in children:
                    try:
                        info = child.stat(follow_symlinks=False)
                    except (FileNotFoundError, PermissionError):
                        continue  # deleted just now
                    if getattr(info, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                        if links:
                            continue
                        raise ValueError('reparse point')
                    count += 1
                    total += info.st_size if stat.S_ISREG(info.st_mode) else 0
                    if total > SIZE or count > COUNT:
                        raise ValueError('workshop disk limit')
                    if stat.S_ISDIR(info.st_mode):
                        folders.append((Path(child.path), depth+1))
        except (FileNotFoundError, NotADirectoryError):
            continue
