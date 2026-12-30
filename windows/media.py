"""Bounded Windows Imaging Component and Media Foundation decoder service."""
from contextlib import contextmanager
from pathlib import Path
import subprocess
import tempfile
import time

from .sandbox import AppContainer
from .socket_broker import _read

INPUT_LIMIT = 48 * 1024 * 1024  # As in media.cpp, and as long a clip as luo.qq_clips accepts.
MEMORY = 1024  # MiB, for the reference frames of a 4K clip and the input held twice.
JPEG_LIMIT = 1024 * 1024
OUTPUT_LIMIT = 8 + 6 * (8 + JPEG_LIMIT)
OPERATIONS = ('still', 'video', 'short', 'film', 'grid', 'look')
MOVIES = ('video', 'film')
VIDEO_SECONDS = 24  # Shared by film and its fallback, including the supervisor round trips.
VIDEO_PROCESS_SECONDS = 18
VIDEO_REPLY_WAIT = VIDEO_SECONDS + 1
# Leave room for transferring the answer and the sandbox's termination/reap wait.
VIDEO_CLEANUP_SECONDS = 6


def video_budget_available():
    from platforms import native

    broker = getattr(native, 'network_broker', lambda: None)()
    return bool(getattr(broker, 'video_budget', False))


def convert(container, executable, operation, data, timeout=None, *, read_ms=None, deadline=None):
    if operation not in OPERATIONS or not 24 <= len(data) <= INPUT_LIMIT:
        return b''
    if operation not in MOVIES:
        from luo.preview_image import kind

        allowed = len(data) <= 32 << 20 and kind(data)
    else:
        from luo.qq_clips import _mime

        allowed = _mime('video', data) in ('video/mp4', 'video/quicktime', 'video/3gpp', 'video/3gpp2')
    if not allowed:
        return b''
    movie = operation in MOVIES
    cap = VIDEO_PROCESS_SECONDS if movie else 8
    timeout = cap if timeout is None else min(cap, timeout)
    if deadline is not None:
        timeout = min(timeout, deadline - time.monotonic())
    if timeout < 1:
        return b''
    with (tempfile.TemporaryFile() as source, tempfile.TemporaryFile() as output,
          tempfile.TemporaryFile() as errors):
        source.write(data)
        source.seek(0)
        if deadline is not None:
            timeout = min(timeout, deadline - time.monotonic())
            if timeout < 1:
                return b''
        args = [operation]
        if movie:
            # Reserve up to four seconds for drawing the sheets, writing and shutting down.
            budget = int((timeout - min(4, timeout * .4)) * 1000)
            args.extend((str(budget if read_ms is None else max(0, min(budget, read_ms))),
                         str(int((timeout - min(1, timeout * .1)) * 1000))))
        try:
            status = container.run(executable, args, directory=executable.parent,
                                   timeout=timeout, stdio=(source, output, errors),
                                   service=True, memory=MEMORY)
        except (OSError, subprocess.TimeoutExpired):
            return b''
        if status:
            return b''
        output.seek(0)
        limit = {'film': OUTPUT_LIMIT, 'video': 4+3*(4+JPEG_LIMIT), 'look': 824}.get(operation, JPEG_LIMIT+8)
        result = output.read(limit + 1)
        return result if len(result) <= limit else b''


def _remaining(deadline):
    left = deadline - time.monotonic()
    if left <= 0:
        raise TimeoutError('decoder deadline')
    return left


def _receive(peer, length, deadline, cap=None):
    data = bytearray()
    while len(data) < length:
        left = _remaining(deadline)
        peer.settimeout(min(left, cap) if cap is not None else left)
        block = peer.recv(min(65536, length-len(data)))
        if not block:
            raise ConnectionError('the decoder channel closed')
        data.extend(block)
    return bytes(data)


def video_request(broker, operation, data, seconds):
    deadline = time.monotonic() + min(seconds, VIDEO_SECONDS)
    try:
        with broker.connect('decode', f'{operation}:{int(_remaining(deadline)*1000)}') as peer:
            peer.settimeout(_remaining(deadline))
            peer.sendall(len(data).to_bytes(4, 'big'))
            peer.settimeout(_remaining(deadline))
            peer.sendall(data)
            size = int.from_bytes(_receive(peer, 4, deadline), 'big')
            return _receive(peer, size, deadline) if 0 < size <= OUTPUT_LIMIT else b''
    except OSError:
        return b''


@contextmanager
def serve(folder, profile, grant_read):
    executable = Path(folder) / 'runtime' / 'media' / 'decode.exe'
    with AppContainer(profile + '-media') as container:
        grant_read(folder, container.sid_string())

        def decode(operation, connection, seconds=None):
            if seconds is not None:
                deadline = time.monotonic() + min(seconds, VIDEO_SECONDS)
                length = int.from_bytes(_receive(connection, 4, deadline, 5), 'big')
                if not 24 <= length <= INPUT_LIMIT:
                    raise ValueError('invalid decoder input')
                data = _receive(connection, length, deadline, 5)
                result = convert(container, executable, operation, data,
                                 deadline=deadline - VIDEO_CLEANUP_SECONDS)
                connection.settimeout(min(5, _remaining(deadline)))
                connection.sendall(len(result).to_bytes(4, 'big') + result)
                return
            connection.settimeout(5)
            with connection.makefile('rb') as request:
                length = int.from_bytes(_read(request, 4), 'big')
                if length < 24 or length > INPUT_LIMIT:
                    raise ValueError('invalid decoder input')
                data = _read(request, length)
            result = convert(container, executable, operation, data, timeout=8)
            connection.sendall(len(result).to_bytes(4, 'big') + result)

        yield decode


def sheets(result, alternatives=None):
    """A complete set, largest first, with a separate full-span selection per page budget."""
    from luo.preview_image import _FILM_MARK, _marked

    def number():
        nonlocal pos
        if pos+4 > len(result):
            raise ValueError()
        pos += 4
        return int.from_bytes(result[pos-4:pos], 'big')

    pos = 0
    try:
        duration, pages = number(), number()
        limit = 6 if duration < 5 else 9 if duration < 15 else 18 if duration < 60 else 27 if duration < 180 else 36
        # The decoder rounds duration. The next tier is possible within half a second of a boundary.
        if not 1 <= duration <= 3600 or not 1 <= pages <= 3:
            return []
        plans = {}
        for size in range(pages, 0, -1):
            pictures = plans[size] = []
            cells = 0
            for page in range(1, size+1):
                count, length = number(), number()
                if not 1 <= count <= 12 or not 24 <= length <= JPEG_LIMIT or pos+length > len(result):
                    return []
                data = result[pos:pos+length]
                pos += length
                cells += count
                if not data.startswith(b'\xff\xd8\xff') or not data.endswith(b'\xff\xd9'):
                    return []
                note = _FILM_MARK + f'{count}:{duration}:{page}:{size}'.encode()
                pictures.append(_marked(data, note))
            if (cells <= (size-1)*12 or size < pages and cells != size*12
                    or cells > limit):
                return []
        if pos != len(result):
            return []
        if alternatives is not None:
            alternatives.update(plans)
        return plans[pages]
    except (IndexError, ValueError, TypeError):
        return []


def signature(result):
    import base64

    w = int.from_bytes(result[:4], 'big')
    h = int.from_bytes(result[4:8], 'big')
    if not 0 < w*h <= 32_000_000 or max(w, h) > 30000 or len(result)-8 not in (272, 816):
        raise ValueError()
    return w, h, [base64.b64encode(result[i:i+272]) for i in range(8, len(result), 272)]
