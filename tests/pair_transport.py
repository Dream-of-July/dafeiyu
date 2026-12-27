"""In-process transport for HTTP/WebSocket fixtures in the offline Docker suite.

Keep the actual server loop, handlers, bytes, timeouts and shutdown. Each
connection is a new Unix stream pair. No OS endpoint is bound or dialled.
Other test environments continue to use TCP.
"""
from collections import deque
from itertools import count
import os
import socket
from unittest.mock import patch


def use_pairs(case):
    if os.environ.get('DAFEIYU_TEST_PAIRS') != '1':
        return
    listeners = {}
    ports = count(40000)

    class Stream(socket.socket):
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
            super().__init__(fileno=local.detach())
            self.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 131072)
            self.peer.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 131072)

        def setsockopt(self, level, option, *args):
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
