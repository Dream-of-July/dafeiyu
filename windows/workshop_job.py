"""One-shot Windows jobs. Only trusted probes run at startup, never a submitted program."""
from contextlib import contextmanager
import os
from pathlib import Path
import select
import shutil
import socket
import subprocess
import tempfile
import threading
import time

from platforms import native
from .file_service import python_runtime
from .sandbox import AppContainer
from .supervisor import grant_read
from .workshop import MAX_OUTPUT, serve


@contextmanager
def disposable(release, *, tool=False):
    with tempfile.TemporaryDirectory() as tmp, AppContainer() as container:
        root = Path(tmp).resolve()
        code, work = root/'code', root/'work'
        sid = container.sid_string()
        code.mkdir()
        python_runtime(release, code)
        if tool:
            for name in ('workshop_shim.py', 'workshop_wire.py', 'socket_broker.py'):
                shutil.copyfile(Path(__file__).with_name(name), code/name)
        grant_read(code, sid)
        native.private_mkdir(work, app_sid=sid)
        with native.directory(work), native.directory(code):
            yield container, code/'python.exe', work


def bounded(container, executable, args, work, end, *, proxy=None, memory=512, cancelled=lambda: False):
    """Limit stdout + stderr at the pipe, including programs which never exit or read a reply."""
    request, stdout = os.pipe()
    stdin, response = os.pipe()
    output = bytearray()
    failed = threading.Event()

    def drain():
        try:
            with os.fdopen(request, 'rb') as source, os.fdopen(response, 'wb') as sink:
                if proxy is not None:
                    serve(source, sink, proxy)
                else:
                    sink.close()
                    output.extend(source.read(MAX_OUTPUT+1))
                    if len(output) > MAX_OUTPUT:
                        failed.set()
        except Exception:
            failed.set()

    reader = threading.Thread(target=drain, daemon=True)
    with os.fdopen(stdin, 'rb') as child_in, os.fdopen(stdout, 'wb') as child_out:
        reader.start()
        if cancelled() or time.monotonic() >= end:
            raise TimeoutError()
        with container.start(executable, args, directory=work, memory=memory, service=True,
                             stdio=(child_in, child_out, child_out)) as (_, wait):
            child_in.close()
            child_out.close()
            code = watch(wait, work, end, cancelled, failed)
    reader.join(1)
    if reader.is_alive() or failed.is_set():
        raise ValueError('incomplete or excessive output')
    return code, bytes(output)


def watch(wait, work, end, cancelled, failed):
    from .workspace import disk_check
    while not failed.is_set():
        began = time.monotonic()
        disk_check(work)
        remaining = min(end, began+.1) - time.monotonic()
        if time.monotonic() >= end or cancelled():
            raise TimeoutError()
        try:
            code = wait(max(.001, remaining))
        except subprocess.TimeoutExpired:
            continue
        disk_check(work)
        if cancelled() or time.monotonic() >= end:
            raise TimeoutError()
        return code
    raise ValueError('invalid or excessive output')


_PROBE = r"""
import ctypes, os, socket, subprocess, sys
from pathlib import Path
sys.path.insert(0, str(Path(sys.executable).parent))
from platforms import native
assert native.fenced()
def denied(action):
    try:
        action()
    except OSError:
        return
    raise AssertionError('isolation check failed')
# Windows itself may point TEMP into the folder of this container's own profile.
temp = Path(os.environ['TEMP'])
assert temp == Path.cwd() or 'Packages' in temp.parts and temp.parts[-2:] == ('AC', 'Temp'), temp
assert 'DAFEIYU_PRIVATE_PROBE' not in os.environ
for path in sys.argv[3:]:
    denied(Path(path).read_bytes)
denied(lambda: Path(sys.executable).with_name('change').write_bytes(b'x'))
denied(lambda: subprocess.run([sys.executable, '-I', '-c', 'pass']))
kernel = ctypes.WinDLL('kernel32', use_last_error=True)
kernel.OpenProcess.restype = ctypes.c_void_p
assert not kernel.OpenProcess(0x10, False, int(sys.argv[1]))  # PROCESS_VM_READ
assert ctypes.get_last_error() == 5
with socket.socket() as direct:
    direct.settimeout(1)
    denied(lambda: direct.connect(('127.0.0.1', int(sys.argv[2]))))
print('isolated')
"""


def probe(release, private=()):
    with disposable(release) as (container, python, work), socket.create_server(('127.0.0.1', 0)) as trap:
        args = ['-I', '-S', '-B', '-X', 'utf8', '-c', _PROBE, str(os.getpid()),
                str(trap.getsockname()[1]), *map(str, private)]
        code, output = bounded(container, python, args, work, time.monotonic()+10)
        if code or output.strip() != b'isolated':
            raise PermissionError('workshop isolation probe failed: ' + output[-800:].decode('utf8', 'replace'))
        # Windows drops the attempt or refuses it. Either way nothing may arrive here.
        if select.select([trap], [], [], .2)[0]:
            raise PermissionError('workshop reached a local service')


def startup_checks(release):
    """Report unproven properties separately from the mandatory AppContainer probe."""
    missing = ['profile_disk_quota', 'system_dns_isolation']
    try:
        probe(release)
    except Exception:
        missing.append('appcontainer_probe')
    return tuple(missing)


def available(findings):
    return not set(findings).difference({'profile_disk_quota', 'system_dns_isolation'})
