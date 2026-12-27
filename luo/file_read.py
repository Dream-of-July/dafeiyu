"""The application never opens a document decoder. Only the supervisor can start one."""
import json
import os
from pathlib import Path
import select
import stat

from platforms import capabilities
from . import outside


class Cancelled(Exception):
    pass


def _check(cancelled):
    if cancelled is not None and (cancelled() if callable(cancelled) else cancelled.is_set()):
        raise Cancelled()


def _request(action, source, folder, name, index, cancelled):
    try:
        _check(cancelled)
        if not capabilities.host().file_read:
            return dict(ok=False, code='unsupported', message='请在 Mac 上启动大肥鱼再传文件。')
        if capabilities.windows_host():
            from windows.workshop_client import file_request
            return file_request(action, source, folder, name, index, lambda: _check(cancelled))
        with outside.channel('file', action=action, source=str(source), folder=str(folder),
                             name=name, index=index) as sock:
            while not select.select([sock], [], [], .05)[0]:
                _check(cancelled)
            _check(cancelled)
            reply = outside._reply(sock)
        if action == 'render' or not reply.get('ok'):
            return reply
        # A many-page manifest need not fit the broker's 64 KiB message.
        fd = os.open(Path(folder) / 'manifest.json', os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, 'rb') as stream:
            info = os.fstat(fd)
            if stat.S_ISREG(info.st_mode) and info.st_size <= 4 << 20:
                result = json.loads(stream.read((4 << 20) + 1))
                if isinstance(result, dict):
                    return result
    except Cancelled:
        raise
    except Exception:
        _check(cancelled)
    return dict(ok=False, code='failed', message='没能读出这个文件，请再传一次。')


def convert(source: Path, folder: Path, name: str, *, cancelled=None) -> dict:
    return _request('convert', source, folder, name, 0, cancelled)


def render(source: Path, folder: Path, part: int, *, cancelled=None) -> list[str]:
    """PDF page numbers start at one."""
    return _request('render', source, folder, '', part, cancelled).get('images', [])


def member(source, folder, index):
    """Zero-based index in the listing, excluding directories. Return a new manifest."""
    return _request('member', source, folder, '', index, None)
