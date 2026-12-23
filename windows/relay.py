"""Keep every network socket in the supervisor and give the sandbox a local one instead.

Windows applies its network rules to the process that created a socket. DisconnectEx and ConnectEx can point a
connected TCP socket at any other address, so a worker that holds one can leave its sandbox. It therefore gets
one end of an AF_UNIX pair, which cannot reach a network address, and two threads here copy the bytes."""
from contextlib import ExitStack, suppress
import ctypes as C
import os
from pathlib import Path
import secrets
import select
import socket
import sys
import tempfile
import threading
import time

from platforms import native
from .sandbox import _api


_BLOCK = 65536
_TICK = 1  # How soon a quiet thread notices that its connection has ended.
_STALLED = 120  # Seconds in which a peer takes nothing of what waits for it. Silence alone never counts.
_LAST_WORDS = 2
_MAX_LIVE = 128  # For each route. A crowd at the phone port must not take the places of QQ and the model.
_PREFIX = 'dafeiyu-link-'


class _Address(C.Structure):
    """sockaddr_un. Winsock has known it since Windows 10 1803, Python on Windows does not."""
    _fields_ = [('family', C.c_ushort), ('path', C.c_char * 108)]


def _local_pair(folder):
    """What socketpair() does elsewhere, through a file that only this account can open and that is gone at once."""
    winsock = C.WinDLL('ws2_32', use_last_error=True)
    handle_type = C.c_size_t
    bind, connect = (_api(winsock, name, C.c_int, handle_type, C.c_void_p, C.c_int) for name in ('bind', 'connect'))
    accept = _api(winsock, 'accept', handle_type, handle_type, C.c_void_p, C.c_void_p)

    def check(succeeded):
        if not succeeded:
            raise C.WinError(C.get_last_error())

    path = folder / secrets.token_hex(4)
    address = _Address(1, str(path).encode('ascii'))
    size = C.sizeof(address)
    with ExitStack() as ends:
        near = ends.enter_context(socket.socket(1, socket.SOCK_STREAM))
        try:
            with socket.socket(1, socket.SOCK_STREAM) as listener:
                check(bind(listener.fileno(), C.byref(address), size) == 0)
                listener.listen()
                check(connect(near.fileno(), C.byref(address), size) == 0)
                if not select.select([listener], [], [], 2)[0]:
                    raise TimeoutError('the local connection did not arrive')
                handle = accept(listener.fileno(), None, None)
                check(handle != handle_type(-1).value)
                far = ends.enter_context(socket.socket(1, socket.SOCK_STREAM, 0, fileno=handle))
        finally:
            with suppress(OSError):
                os.unlink(path)
        far.set_inheritable(False)
        # Another program of this account could have connected first.
        token = secrets.token_bytes(32)
        near.settimeout(2)
        far.settimeout(2)
        near.sendall(token)
        received = b''
        while len(received) < len(token) and (block := far.recv(len(token) - len(received))):
            received += block
        if received != token:
            raise ConnectionError('another program answered on the local connection')
        ends.pop_all()
        return near, far


class _Link:
    """Copy both ways between a network socket and the supervisor's end of a pair."""

    def __init__(self, route, remote, local, finished):
        self.route, self.remote, self.local, self.finished = route, remote, local, finished
        self.ended = threading.Event()
        self.thread = threading.Thread(target=self._run, daemon=True)

    def _read(self, source):
        while not self.ended.is_set():
            try:
                return source.recv(_BLOCK)
            except TimeoutError:
                continue
            except OSError:
                self.ended.set()
        return b''

    def _write(self, target, block, patience=None):
        rest, since = memoryview(block), time.monotonic()
        while rest and not self.ended.is_set():
            try:
                rest = rest[target.send(rest):]
                since = time.monotonic()
            except TimeoutError:
                if patience is not None and time.monotonic() - since > patience:
                    raise

    def _inward(self):
        # The worker may have closed its end. The other direction still passes on what it said before.
        with suppress(OSError):
            while block := self._read(self.remote):
                self._write(self.local, block)
        with suppress(OSError):
            self.local.shutdown(socket.SHUT_WR)

    def _outward(self):
        with suppress(OSError):
            while block := self._read(self.local):
                self._write(self.remote, block, _STALLED)
            self.remote.shutdown(socket.SHUT_WR)

    def _run(self):
        try:
            inward = threading.Thread(target=self._inward, daemon=True)
            inward.start()
            try:
                self._outward()
            finally:
                # Nothing in the worker reads on after it stopped sending, so this is the end of both ways.
                self.ended.set()
                inward.join()
        finally:
            self.remote.close()
            self.local.close()
            self.finished(self)


class Relays:
    """The local pairs and running copies of one service."""

    def __init__(self):
        self.gate = threading.Lock()
        self.live = set()
        self.closed = False
        self.files = ExitStack()
        self.folder = self._place() if sys.platform == 'win32' else None

    def _place(self):
        """A private folder where Windows can connect a pair. Not every drive holds socket files."""
        problem = None
        for parent in (tempfile.gettempdir(), os.environ.get('ProgramData', '')):
            # An address has room for 108 bytes. A plain path leaves no doubt about their encoding.
            if not parent.isascii() or not 0 < len(parent) <= 60:
                continue
            for old in Path(parent).glob(_PREFIX + '*'):
                with suppress(OSError):  # Left by a service that was killed. A folder in use is held open.
                    old.rmdir()
            folder = Path(parent) / (_PREFIX + secrets.token_hex(4))
            with ExitStack() as files:
                try:
                    files.callback(self._remove, folder)
                    native.private_mkdir(folder)
                    files.enter_context(native.directory(folder))
                    for end in _local_pair(folder):
                        end.close()
                except (OSError, ValueError) as error:
                    problem = error
                    continue
                self.files = files.pop_all()
                return folder
        raise OSError('Windows 无法建立本地连接。请检查临时文件夹和安全软件后再试') from problem

    @staticmethod
    def _remove(folder):
        with suppress(OSError):
            folder.rmdir()

    def pair(self):
        """Two connected sockets. Only the second one may leave this process."""
        return socket.socketpair() if self.folder is None else _local_pair(self.folder)

    def open(self, route, remote):
        """The worker's end for a network socket, which belongs to the relay from now on."""
        with ExitStack() as opened:
            opened.enter_context(remote)
            local, worker = map(opened.enter_context, self.pair())
            for end in (remote, local):
                end.settimeout(_TICK)
            with suppress(OSError):
                remote.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            link = _Link(route, remote, local, self._finished)
            with self.gate:
                if self.closed or sum(other.route == route for other in self.live) >= _MAX_LIVE:
                    raise ConnectionError('no further connection is possible')
                link.thread.start()
                self.live.add(link)
            opened.pop_all()
            return worker

    def _finished(self, link):
        with self.gate:
            self.live.discard(link)

    def close(self):
        with self.gate:
            self.closed = True
            live = list(self.live)
        until = time.monotonic() + _LAST_WORDS
        for link in live:
            link.thread.join(max(0, until - time.monotonic()))
        for link in live:
            link.ended.set()
        for link in live:
            link.thread.join(2 * _TICK)
        self.files.close()
