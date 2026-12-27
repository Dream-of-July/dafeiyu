"""One private reply stream per supervisor request. No filesystem socket."""
import json
import os
import socket
import struct
import subprocess
import threading
import time

BUSY = '隔离服务正忙。'
_fd = os.environ.pop('ALUO_BROKER_FD', None)
_control = None
_handoff = threading.Lock()
if _fd is not None:
    _control = socket.socket(fileno=int(_fd))
    _control.set_inheritable(False)
    os.register_at_fork(after_in_child=_control.close)


def enabled():
    return _control is not None


def _read(sock, count):
    data = bytearray()
    while len(data) < count:
        chunk = sock.recv(count - len(data))
        if not chunk:
            raise OSError('隔离服务已断开。')
        data.extend(chunk)
    return data


def _reply(sock, limit=65536):
    size, = struct.unpack('!I', _read(sock, 4))
    if not 0 < size <= limit:
        raise OSError('隔离服务响应过长。')
    value = json.loads(_read(sock, size))
    if 'error' in value:
        raise ValueError(value['error'])
    return value


def channel(op, fds=(), **fields):
    until = time.monotonic() + 5
    while True:
        try:
            return _channel(op, fds, fields)
        except ValueError as error:
            # All places taken, by tools or tests of her own. That passes.
            if str(error) != BUSY or time.monotonic() > until:
                raise
        time.sleep(.05)


def _channel(op, fds, fields):
    client, server = socket.socketpair()
    try:
        client.settimeout(5)
        # Serialize only descriptor handoff, never work or responses.
        with server, _handoff:
            socket.send_fds(_control, [b'+'], [server.fileno()])
            _reply(client)  # admission precedes any request data or pipe ends
            body = json.dumps(dict(op=op, **fields), ensure_ascii=False).encode()
            if len(body) > 65536:
                raise ValueError('隔离服务请求过长。')
            packet = struct.pack('!I', len(body)) + body
            sent = socket.send_fds(client, [packet], list(fds)) if fds else client.send(packet)
            client.sendall(packet[sent:])
        client.settimeout(750 if op in ('test', 'tool') else 150)
        return client
    except BaseException:
        client.close()
        raise


def call(op, **fields):
    with channel(op, **fields) as sock:
        return _reply(sock, 131072 if op == 'update_check' else 65536)


class Tool:
    """The subset of Popen the workshop watchdog uses."""
    returncode = None
    over_memory = False
    stdin = None

    def __init__(self, rpc_out, rpc_in, stdin, memory_mb):
        readers = []
        ends = []
        try:
            for _ in range(2):
                read, write = os.pipe()
                ends.append(write)
                readers.append(os.fdopen(read, 'rb'))
            self.stdout, self.stderr = readers
            fds = [*ends, rpc_out, rpc_in]
            if stdin:
                read, write = os.pipe()
                ends.append(read)
                self.stdin = os.fdopen(write, 'wb')
                fds.append(read)
            self.sock = channel('tool', fds, memory_mb=memory_mb)
        except BaseException:
            for stream in readers + ([self.stdin] if self.stdin else []):
                stream.close()
            raise
        finally:
            for fd in ends:
                os.close(fd)

    def wait(self, timeout):
        if self.returncode is None:
            import select
            if not select.select([self.sock], [], [], timeout)[0]:
                raise subprocess.TimeoutExpired('tool', timeout)
            try:
                reply = _reply(self.sock)
                self.returncode = reply['exit']
                self.over_memory = reply['over_memory']
            except (OSError, ValueError):
                self.returncode = -9
            finally:
                self.sock.close()
        return self.returncode

    def kill(self):
        if self.returncode is None:
            try:
                self.sock.shutdown(socket.SHUT_WR)
            except OSError:
                pass
