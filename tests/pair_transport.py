"""In-process transport for HTTP/WebSocket fixtures in the offline Docker and Windows suites.

Keep the actual server loop, handlers, bytes, timeouts and shutdown. Each
connection is a new Unix stream pair. No OS endpoint is bound or dialled.
Other test environments continue to use TCP.
"""
from collections import deque
from itertools import count
import os
import socket
from unittest.mock import patch


def install_windows_pairs(requests, responses):
    """Install before loading any tests, including users of asyncio's wakeup pair."""
    from contextlib import ExitStack
    from threading import Lock
    from windows.socket_broker import LocalSocket, _read

    lock = Lock()

    def pair(family=None, type=socket.SOCK_STREAM, proto=0):
        if family not in (None, 1, socket.AF_INET) or type != socket.SOCK_STREAM or proto:
            raise ValueError('only local test streams are available')
        with lock, ExitStack() as pending:
            requests.write(b'P')
            requests.flush()
            ends = []
            for _ in range(2):
                size = int.from_bytes(_read(responses, 2), 'big')
                if not 0 < size <= 4096:
                    raise ConnectionError('invalid test pair')
                shared = pending.enter_context(socket.fromshare(_read(responses, size)))
                if shared.family != 1 or shared.type != socket.SOCK_STREAM:
                    raise PermissionError('only local test streams are available')
                # socket.fromshare may construct the currently patched Stream itself.
                cls = socket.socket if issubclass(socket.socket, LocalSocket) else LocalSocket
                end = pending.enter_context(cls(1, socket.SOCK_STREAM, 0, fileno=shared.detach()))
                end.set_inheritable(False)
                end.settimeout(socket.getdefaulttimeout())
                ends.append(end)
            requests.write(b'A')
            requests.flush()
            pending.pop_all()
            return tuple(ends)

    socket.socketpair = pair
    os.environ['DAFEIYU_TEST_PAIRS'] = '1'


def use_pairs(case):
    if os.environ.get('DAFEIYU_TEST_PAIRS') != '1':
        return
    listeners = {}
    ports = count(40000)

    if os.name == 'nt':
        from windows.socket_broker import LocalSocket as Base
    else:
        Base = socket.socket

    class Stream(Base):
        address = None
        peer = None
        accepted = False

        def __init__(self, family=-1, type=-1, proto=-1, fileno=None):
            if fileno is not None or family not in (-1, socket.AF_INET) or type not in (-1, socket.SOCK_STREAM):
                super().__init__(family, type, proto, fileno)
                return
            # For a listener, the pair notifies the selector of queued peers.
            # For a client, hand off the other endpoint on connect.
            local, self.peer = socket.socketpair()
            if os.name == 'nt':
                super().__init__(1, socket.SOCK_STREAM, 0, fileno=local.detach())
                self.settimeout(socket.getdefaulttimeout())
                return
            super().__init__(fileno=local.detach())
            self.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 131072)
            self.peer.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 131072)

        def setsockopt(self, level, option, *args):
            if os.name == 'nt' and level == socket.SOL_SOCKET and option in (socket.SO_REUSEADDR, socket.SO_EXCLUSIVEADDRUSE):
                return  # The virtual listener has no Windows port to reserve.
            # HTTPConnection enables TCP_NODELAY even for a Unix transport.
            if (level, option) != (socket.IPPROTO_TCP, socket.TCP_NODELAY):
                return super().setsockopt(level, option, *args)

        def bind(self, address):
            host, port = address
            if not host.startswith('127.') or port:
                raise PermissionError(address)
            self.address = host, next(ports)
            self.pending = deque()

        def listen(self, backlog=0):
            listeners[self.address] = self

        def getsockname(self):
            return self.address or super().getsockname()

        def connect(self, address):
            server = listeners.get(address)
            if server is None:
                raise ConnectionRefusedError(address)
            server.pending.append(self.peer)
            self.peer = None
            server.peer.sendall(b'+')

        def accept(self):
            if not self.recv(1):
                raise ConnectionAbortedError
            peer = self.pending.popleft()
            peer.accepted = True
            return peer, ('127.0.0.1', next(ports))

        def close(self):
            if self.accepted and self.fileno() >= 0:
                # A handler can reject headers before the client sends its
                # body. Preserve the response when closing a Unix stream.
                try:
                    self.shutdown(socket.SHUT_WR)
                    self.settimeout(.1)
                    while self.recv(65536):
                        pass
                except OSError:
                    pass
            if self.address:
                listeners.pop(self.address, None)
            if self.peer is not None:
                self.peer.close()
            super().close()

    case.enterContext(patch.object(socket, 'socket', Stream))
