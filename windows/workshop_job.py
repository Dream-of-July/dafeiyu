"""One-shot Windows jobs. Only trusted probes run at startup, never a submitted program."""
from contextlib import ExitStack, contextmanager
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


def bounded(container, executable, args, work, end, *, proxy=None, memory=512, cancelled=lambda: False,
            pair_server=None, processes=1, links=False):
    """Limit stdout + stderr at the pipe, including programs which never exit or read a reply."""
    output = bytearray()
    failed = threading.Event()
    readers = []

    def collect(source):
        output.extend(source.read(MAX_OUTPUT+1))
        if len(output) > MAX_OUTPUT:
            failed.set()

    def read(action, *args):
        try:
            action(*args)
        except Exception:
            failed.set()

    def start(action, *args):
        reader = threading.Thread(target=read, args=(action, *args), daemon=True)
        reader.start()
        readers.append(reader)

    def join_readers():
        for reader in readers:
            reader.join(1)

    with ExitStack() as files:
        def pipe():
            r, w = os.pipe()
            return files.enter_context(os.fdopen(r, 'rb')), files.enter_context(os.fdopen(w, 'wb'))

        child_in, sink = pipe()
        source, child_out = pipe()
        if pair_server is not None:
            # Only the test bootstrap owns stdout. All ordinary prints and unittest go to stderr.
            errors, child_err = pipe()
        else:
            child_err = child_out
        if cancelled() or time.monotonic() >= end:
            raise TimeoutError()
        try:
            with ExitStack() as running:
                # Close the Job Object before joining readers, even when a test hangs.
                running.callback(join_readers)
                pid, wait = running.enter_context(container.start(
                    executable, args, directory=work, memory=memory, service=True, processes=processes,
                    stdio=(child_in, child_out, child_err)))
                child_in.close()
                child_out.close()
                if pair_server is not None:
                    child_err.close()
                    start(collect, errors)
                    start(pair_server, source, sink, pid)
                elif proxy is not None:
                    start(serve, source, sink, proxy)
                else:
                    sink.close()
                    start(collect, source)
                code = watch(wait, work, end, cancelled, failed, links)
            if any(reader.is_alive() for reader in readers) or failed.is_set():
                raise ValueError('incomplete or excessive output')
        except (OSError, ValueError) as error:
            error.output = bytes(output)
            raise
        return code, bytes(output)


def watch(wait, work, end, cancelled, failed, links=False):
    from .workspace import disk_check
    while not failed.is_set():
        began = time.monotonic()
        disk_check(work, links=links)
        remaining = min(end, began+.1) - time.monotonic()
        if time.monotonic() >= end or cancelled():
            raise TimeoutError()
        try:
            code = wait(max(.001, remaining))
        except subprocess.TimeoutExpired:
            continue
        disk_check(work, links=links)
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
