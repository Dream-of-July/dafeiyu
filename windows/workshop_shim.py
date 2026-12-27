"""Disposable Python entry point. Its socket knows only this job's RPC and public relay."""
import base64
import importlib.util
import io
import os
from pathlib import Path
import socket
import ssl
import sys
import threading
import urllib.request


def main():
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from platforms import native
    from socket_broker import LocalSocket, LocalTLS
    from workshop_wire import receive, send
    sys.path.pop(0)
    if not native.fenced():
        raise PermissionError()
    native.private_folders()
    root = Path.cwd()
    os.environ.update(HOME=str(root), TMP=str(root/'state/tmp'), TEMP=str(root/'state/tmp'))
    control = socket.fromshare(base64.b64decode(sys.stdin.buffer.readline(8192), validate=False))
    control.settimeout(920)
    send(control, dict(op='ready'))
    request = receive(control)
    sys.stdin = io.TextIOWrapper(io.BytesIO(request['stdin'].encode()), encoding='utf8')
    lock = threading.Lock()
    ssl.SSLContext.sslsocket_class = LocalTLS

    def connect(address, timeout=socket._GLOBAL_DEFAULT_TIMEOUT, source_address=None, **kwargs):
        if source_address:
            raise PermissionError
        host, port = address
        with lock:
            send(control, dict(op='dial', host=host, port=port), 512)
            result = receive(control, 8192)
            if not result:
                raise PermissionError
            shared = socket.fromshare(base64.b64decode(result))
            send(control, dict(op='ack'))
        stream = LocalSocket(shared.family, shared.type, shared.proto, shared.detach())
        stream.set_inheritable(False)
        stream.settimeout(None if timeout is socket._GLOBAL_DEFAULT_TIMEOUT else timeout)
        return stream

    socket.create_connection = connect
    # Ignore the account's WinINet proxy. Each redirected destination must get a fresh dial.
    urllib.request.install_opener(urllib.request.build_opener(urllib.request.ProxyHandler({})))
    path = root/'.runtime/workshop_stub.py'
    spec = importlib.util.spec_from_file_location('workshop_stub', path)
    stub = importlib.util.module_from_spec(spec)
    sys.modules['workshop_stub'] = stub
    spec.loader.exec_module(stub)

    class Channel(stub.Channel):
        def __init__(self, *_):
            self._lock = lock
            self._next_id = 0
            self._in = self

        def read_job(self):
            return request['job']

        def readline(self):
            import json
            return json.dumps(receive(control)).encode()

        def send(self, message):
            send(control, message)

    stub.Channel = Channel
    sys.argv = [str(path), '0', '0']
    return stub.main()


if __name__ == '__main__':
    raise SystemExit(main())
