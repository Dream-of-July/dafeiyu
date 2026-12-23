"""Pass only sockets opened for routes approved by the Windows supervisor."""
from contextlib import contextmanager
from io import FileIO
import json
from ipaddress import ip_address
from queue import Empty, Queue
import socket
import threading


_ROUTES = {'qq': b'Q', 'model': b'M', 'workbench': b'W', 'media': b'I'}
_MAX_SHARE = 4096
_MAX_REPLY = 2 * 1024 * 1024
_MAX_REQUEST = 4096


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
    data = bytearray()
    while len(data) < count:
        block = stream.read(count - len(data))
        if not block:
            raise ConnectionError('the supervisor channel closed')
        data.extend(block)
    return bytes(data)


class SocketClient:
    def __init__(self, requests, responses):
        self.requests = requests
        # A daemon may be waiting in ReadFile while the service exits. Holding
        # the buffered standard stream's lock would make Python abort on exit.
        self.responses = FileIO(responses.fileno(), 'rb', closefd=False)
        self.lock = threading.Lock()
        self.pending = {}
        self.number = 0
        self.closed = False
        threading.Thread(target=self._receive, daemon=True).start()

    def _receive(self):
        try:
            while True:
                header = _read(self.responses, 8)
                number = header[:4]
                size = int.from_bytes(header[4:], 'big')
                if size > _MAX_REPLY:
                    raise ConnectionError('oversized supervisor response')
                payload = _read(self.responses, size)
                with self.lock:
                    reply = self.pending.get(number)
                    if reply is not None:
                        reply.put(payload)
        except OSError:
            with self.lock:
                self.closed = True
                for reply in self.pending.values():
                    reply.put(None)

    @contextmanager
    def _request(self, code, argument=b'', timeout=None):
        reply = Queue()
        with self.lock:
            if self.closed:
                raise ConnectionError('the supervisor channel closed')
            self.number += 1
            number = self.number.to_bytes(4, 'big')
            self.pending[number] = reply
            self.requests.write(code + number + len(argument).to_bytes(2, 'big') + argument)
            self.requests.flush()
        try:
            try:
                data = reply.get(timeout=timeout)
            except Empty:
                raise TimeoutError('the approved connection timed out') from None
            if data is None:
                raise ConnectionError('the supervisor channel closed')
            yield number, data
        finally:
            with self.lock:
                del self.pending[number]

    def connect(self, route, host=''):
        with self._request(_ROUTES[route], host.encode('ascii')) as (number, payload):
            if not 0 < len(payload) <= _MAX_SHARE:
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
                    self.requests.write(b'A' + number + b'\0\0')
                    self.requests.flush()

    def stopping(self):
        with self._request(b'S') as (_, payload):
            return payload == b'1'

    def fetch(self, operation, value, timeout):
        request = json.dumps([operation, value, timeout], ensure_ascii=True).encode('ascii')
        if len(request) > _MAX_REQUEST:
            raise ValueError('oversized network request')
        with self._request(b'H', request, timeout + .25) as (_, payload):
            if not payload:
                raise ConnectionError('the supervisor refused the HTTP request')
            size = int.from_bytes(payload[:2], 'big')
            header = json.loads(payload[2:2+size])
            return *header, payload[2+size:]

    def connector(self, route, expected=None):
        """Adapt an approved endpoint for http.client or the OneBot client."""
        def dial(address, timeout=None, source_address=None):
            if source_address is not None or expected is not None and address != expected:
                raise ConnectionError('the supervisor refused the address')
            connection = self.connect(route, address[0] if route == 'media' else '')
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
    from luo.public_reader import _public_ip

    resolved = socket.getaddrinfo(host + '.', port, type=socket.SOCK_STREAM)
    if any(not _public_ip(ip_address(row[4][0])) for row in resolved):
        raise ConnectionError('the approved address did not resolve publicly')
    for family, kind, proto, _, target in resolved:
        connection = socket.socket(family, kind, proto)
        try:
            connection.settimeout(3)
            connection.connect(target)
            return connection
        except OSError:
            connection.close()
    raise ConnectionError('no approved address accepted the connection')


def serve_sockets(requests, responses, pid, routes, *, listener=None, stopping=None, http=None, media=()):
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
            responses.write(number + len(payload).to_bytes(4, 'big') + payload)
            responses.flush()

    def connect(route, number, peer, address):
        shared = False
        try:
            if peer is None and address is not None:
                peer = _connect(address)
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

    def fetch(number, argument):
        try:
            result = http(*json.loads(argument))
            status, mime, body = result
            metadata = json.dumps([status, mime]).encode('ascii')
            packet = len(metadata).to_bytes(2, 'big') + metadata + body
            send(number, packet if len(packet) <= _MAX_REPLY else b'')
        except (OSError, TypeError, ValueError, OverflowError):
            send(number, b'')
        finally:
            with state:
                in_flight.discard(number)

    in_flight = set()
    # Daemon dialers cannot keep the process alive if a system DNS call stalls.
    try:
        while (code := requests.read(1)):
            number = _read(requests, 4)
            size = int.from_bytes(_read(requests, 2), 'big')
            if size > _MAX_REQUEST:
                raise ConnectionError('oversized supervisor request')
            argument = _read(requests, size)
            if code == b'A':
                with state:
                    route, peer = pending.pop(number)
                    peer.close()
                    active.discard(route)
                continue
            if code == b'S':
                send(number, b'1' if stopping is not None and stopping() else b'0')
                continue
            if code == b'H':
                with state:
                    allowed = http is not None and number not in in_flight and len(in_flight) < 4
                    if allowed:
                        in_flight.add(number)
                if allowed:
                    threading.Thread(target=fetch, args=(number, argument), daemon=True).start()
                else:
                    send(number, b'')
                continue
            host = argument.decode('ascii', errors='replace')
            address = (host, 443) if code == b'I' and host in media else addresses.get(code)
            route = (code, host) if code == b'I' else code
            with state:
                allowed = (address is not None or code == workbench) and route not in active and number not in pending
                if allowed:
                    active.add(route)
            if not allowed:
                send(number, b'')
                continue
            peer = None
            if code == workbench:
                peer, listener = listener, None
            threading.Thread(target=connect, args=(route, number, peer, address), daemon=True).start()
    finally:
        with state:
            closed = True
            for _, peer in pending.values():
                peer.close()
