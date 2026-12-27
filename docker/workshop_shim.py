"""Launch ``workshop_stub.py`` inside a staged box without exposing data-live.

Runs under an exclusive UID lease. Rewrites only the workspace path prefix in
the single initial JSON job line received on ``rpc_in``, then forwards the
remaining RPC stream verbatim to ``workshop_stub.py`` in the same process.
"""
import json
import os
from pathlib import Path
import sys
import threading


def _rewrite(value, src, dst):
    if isinstance(value, str):
        if value == src:
            return dst
        if value.startswith(src + '/'):
            return dst + value[len(src):]
        return value
    if isinstance(value, list):
        return [_rewrite(item, src, dst) for item in value]
    if isinstance(value, dict):
        return {key: _rewrite(item, src, dst) for key, item in value.items()}
    return value


def _relay(src_fd, dst_fd, first_line):
    try:
        view = memoryview(first_line)
        while view:
            view = view[os.write(dst_fd, view):]
        while True:
            chunk = os.read(src_fd, 65536)
            if not chunk:
                break
            view = memoryview(chunk)
            while view:
                view = view[os.write(dst_fd, view):]
    except OSError:
        pass
    finally:
        for fd in (src_fd, dst_fd):
            try:
                os.close(fd)
            except OSError:
                pass


def main():
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from docker import isolation, workshop_net
    sys.path.pop(0)
    root = Path.cwd()
    if sys.argv[1] == 'probe':
        import socket
        isolation.workshop(root, (root,))
        for attempt in (lambda: Path(sys.argv[2]).read_bytes(),
                        lambda: Path('/proc/self/status').read_bytes(),
                        lambda: socket.socket(socket.AF_INET),
                        lambda: socket.socket(socket.AF_INET6),
                        lambda: socket.socket(socket.AF_INET, socket.SOCK_DGRAM),
                        socket.socketpair):
            try:
                attempt()
            except PermissionError:
                continue
            raise SystemExit(1)
        (root / 'ok').write_bytes(b'check')
        print('isolated')
        return
    if sys.argv[1] == 'test':
        if sys.argv[-1] == 'test_linux_platform.py':
            # Only this process's own stat and the loopback line, captured
            # before exec (same PID). Never grant the candidate /proc access.
            os.environ['DAFEIYU_TEST_STAT'] = Path('/proc/self/stat').read_text()
            lines = Path('/proc/net/dev').read_text().splitlines()
            os.environ['DAFEIYU_TEST_DEV'] = '\n'.join(lines[:2] + [
                line for line in lines[2:] if line.strip().startswith('lo:')])
        isolation.workshop(root, (root, Path(os.environ['TMPDIR'])), testing=True,
                           node=Path(sys.argv[2]).name == 'node' or sys.argv[-1] in (
                               'test_initiative.py', 'test_opt18_s1.py', 'test_selfupdate.py'))
        os.execv(sys.argv[2], sys.argv[2:])
    writable = tuple(root / name for name in sys.argv[7:])
    isolation.workshop(root, writable)
    workshop_net.install(int(sys.argv[6]))
    rpc_out = int(sys.argv[1])
    rpc_in = int(sys.argv[2])
    stub_path = sys.argv[3]
    src_ws = sys.argv[4].rstrip('/')
    dst_ws = sys.argv[5].rstrip('/')

    raw = bytearray()
    while not raw.endswith(b'\n'):
        chunk = os.read(rpc_in, 1)
        if not chunk:
            raise SystemExit(1)
        raw.extend(chunk)
        if len(raw) > 4 * 1024 * 1024:
            raise SystemExit(1)

    job = json.loads(raw.decode('utf-8'))
    for key in ('path', 'tests_dir', 'sys_path'):
        if key in job:
            job[key] = _rewrite(job[key], src_ws, dst_ws)
    first_line = json.dumps(job, ensure_ascii=False).encode('utf-8') + b'\n'

    pipe_r, pipe_w = os.pipe()
    os.set_inheritable(pipe_r, True)
    thread = threading.Thread(target=_relay, args=(rpc_in, pipe_w, first_line), daemon=True)
    thread.start()

    with open(stub_path, 'rb') as handle:
        code = compile(handle.read(), stub_path, 'exec')
    sys.argv = [stub_path, str(rpc_out), str(pipe_r)]
    namespace = {'__name__': '__main__', '__file__': stub_path, '__builtins__': __builtins__}
    exec(code, namespace)


if __name__ == '__main__':
    raise SystemExit(main())
