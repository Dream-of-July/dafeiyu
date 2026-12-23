"""Bounded Windows Imaging Component and Media Foundation decoder service."""
from contextlib import contextmanager
from pathlib import Path
import subprocess
import tempfile

from .sandbox import AppContainer
from .socket_broker import _read

INPUT_LIMIT = 48 * 1024 * 1024  # As in media.cpp, and as long a clip as luo.qq_clips accepts.
MEMORY = 1024  # MiB, for the reference frames of a 4K clip and the input held twice.
JPEG_LIMIT = 1024 * 1024
OUTPUT_LIMIT = 4 + 3 * (4 + JPEG_LIMIT)
OPERATIONS = ('still', 'video')


def convert(container, executable, operation, data, timeout=8):
    if operation not in OPERATIONS or not 24 <= len(data) <= INPUT_LIMIT:
        return b''
    if operation == 'still':
        from luo.preview_image import kind

        allowed = kind(data)
    else:
        from luo.qq_clips import _mime

        allowed = _mime('video', data) in ('video/mp4', 'video/quicktime', 'video/3gpp', 'video/3gpp2')
    if not allowed:
        return b''
    with (tempfile.TemporaryFile() as source, tempfile.TemporaryFile() as output,
          tempfile.TemporaryFile() as errors):
        source.write(data)
        source.seek(0)
        try:
            status = container.run(executable, [operation], directory=executable.parent,
                                   timeout=timeout, stdio=(source, output, errors),
                                   service=True, memory=MEMORY)
        except (OSError, subprocess.TimeoutExpired):
            return b''
        if status:
            return b''
        output.seek(0)
        result = output.read(OUTPUT_LIMIT + 1)
        return result if len(result) <= OUTPUT_LIMIT else b''


@contextmanager
def serve(folder, profile, grant_read):
    executable = Path(folder) / 'runtime' / 'media' / 'decode.exe'
    with AppContainer(profile + '-media') as container:
        grant_read(folder, container.sid_string())

        def decode(operation, connection):
            connection.settimeout(5)
            with connection.makefile('rb') as request:
                length = int.from_bytes(_read(request, 4), 'big')
                if length < 24 or length > INPUT_LIMIT:
                    raise ValueError('invalid decoder input')
                data = _read(request, length)
            result = convert(container, executable, operation, data)
            connection.sendall(len(result).to_bytes(4, 'big') + result)

        yield decode
