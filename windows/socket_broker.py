"""Pass only sockets opened for routes approved by the Windows supervisor."""
from contextlib import contextmanager
import ipaddress
from queue import Queue
import socket
import threading


_ROUTES = {'qq': b'Q', 'model': b'M', 'workbench': b'W'}
_MAX_SHARE = 4096


def open_workbench(port):
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        listener.bind(('127.0.0.1', port))
        listener.listen()
    except OSError:
        listener.close()
        raise
    return listener


def _read(stream, count):
    data = stream.read(count)
    if len(data) != count:
        raise ConnectionError('the supervisor channel closed')
    return data


class SocketClient:
    def __init__(self, requests, responses):
        self.requests = requests
        self.responses = responses
        self.lock = threading.Lock()
        self.pending = {}
        self.number = 0
        self.closed = False
        threading.Thread(target=self._receive, daemon=True).start()

    def _receive(self):
        try:
            while True:
                header = _read(self.responses, 6)
                number = header[:4]
                size = int.from_bytes(header[4:], 'big')
                if size > _MAX_SHARE:
                    raise ConnectionError('invalid supervisor socket')
                payload = _read(self.responses, size)
                with self.lock:
                    self.pending[number].put(payload)
        except (OSError, KeyError):
            with self.lock:
                self.closed = True
                for reply in self.pending.values():
                    reply.put(None)

    @contextmanager
    def _request(self, code):
        reply = Queue()
        with self.lock:
            if self.closed:
                raise ConnectionError('the supervisor channel closed')
            self.number += 1
            number = self.number.to_bytes(4, 'big')
            self.pending[number] = reply
            self.requests.write(code + number)
            self.requests.flush()
        try:
            data = reply.get()
            if data is None:
                raise ConnectionError('the supervisor channel closed')
            yield number, data
        finally:
            with self.lock:
                del self.pending[number]

    def connect(self, route):
        with self._request(_ROUTES[route]) as (number, payload):
            if not payload:
                raise ConnectionError('the supervisor refused the route')
            connection = None
            try:
                connection = socket.fromshare(payload)
                connection.set_inheritable(False)
                return connection
            except OSError:
                if connection is not None:
                    connection.close()
                raise
            finally:
                with self.lock:
                    self.requests.write(b'A' + number)
                    self.requests.flush()

    def stopping(self):
        with self._request(b'S') as (_, payload):
            return payload == b'1'

    def connector(self, route, expected=None):
        """Adapt an approved endpoint for http.client or the OneBot client."""
        def dial(address, timeout=None, source_address=None):
            if source_address is not None or expected is not None and address != expected:
                raise ConnectionError('the supervisor refused the address')
            connection = self.connect(route)
            try:
                connection.settimeout(timeout)
                return connection
            except OSError:
                connection.close()
                raise
        return dial


def _connect(address):
    host, port = address
    if host == '127.0.0.1':
        return socket.create_connection(address, timeout=3)
    for family, kind, proto, _, target in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM):
        ip = ipaddress.ip_address(target[0])
        ip = getattr(ip, 'ipv4_mapped', None) or ip
        if not ip.is_global or ip.is_multicast:
            continue
        connection = socket.socket(family, kind, proto)
        try:
            connection.settimeout(3)
            connection.connect(target)
            return connection
        except OSError:
            connection.close()
    raise ConnectionError('no approved address accepted the connection')


def serve_sockets(requests, responses, pid, routes, *, listener=None, stopping=None):
    """Keep each route's connection attempts independent and bound pending sockets."""
    addresses = {_ROUTES[name]: address for name, address in routes.items()}
    workbench = _ROUTES['workbench']
    if workbench in addresses or (listener is not None and (
        listener.family != socket.AF_INET or listener.getsockname()[0] != '127.0.0.1'
        or not listener.getsockopt(socket.SOL_SOCKET, socket.SO_ACCEPTCONN)
    )):
        raise ValueError('the workbench requires a prebound IPv4 loopback listener')
    state = threading.Lock()
    output = threading.Lock()
    pending = {}
    active = set()
    closed = False

    def send(number, payload):
        with output:
            responses.write(number + len(payload).to_bytes(2, 'big') + payload)
            responses.flush()

    def connect(route, number, peer):
        shared = False
        try:
            if peer is None and route in addresses:
                peer = _connect(addresses[route])
            if peer is None:
                send(number, b'')
                return
            payload = peer.share(pid)
            if not 0 < len(payload) <= _MAX_SHARE:
                raise ConnectionError('invalid supervisor socket')
            with state:
                if closed:
                    return
                pending[number] = (route, peer)
                shared = True
                peer = None
            send(number, payload)
        except OSError:
            send(number, b'')
        finally:
            if peer is not None:
                peer.close()
            if not shared:
                with state:
                    active.discard(route)

    # Daemon dialers cannot keep the process alive if a system DNS call stalls.
    try:
        while (code := requests.read(1)):
            number = _read(requests, 4)
            if code == b'A':
                with state:
                    route, peer = pending.pop(number)
                    peer.close()
                    active.discard(route)
                continue
            if code == b'S':
                send(number, b'1' if stopping is not None and stopping() else b'0')
                continue
            with state:
                allowed = (code in addresses or code == workbench) and code not in active and number not in pending
                if allowed:
                    active.add(code)
            if not allowed:
                send(number, b'')
                continue
            peer = None
            if code == workbench:
                peer, listener = listener, None
            threading.Thread(target=connect, args=(code, number, peer), daemon=True).start()
    finally:
        with state:
            closed = True
            for _, peer in pending.values():
                peer.close()
