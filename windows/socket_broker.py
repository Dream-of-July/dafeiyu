"""Pass only sockets opened for routes approved by the Windows supervisor."""
from contextlib import contextmanager
from http.client import HTTPException
from io import FileIO
import json
from ipaddress import ip_address, ip_network
from itertools import zip_longest
from queue import Empty, Queue
import selectors
import socket
import ssl
import sys
import threading
import time


_ROUTES = {'qq': b'Q', 'model': b'M', 'workbench': b'W', 'media': b'I', 'decode': b'D', 'phone': b'P'}
_MAX_SHARE = 4096
_MAX_REPLY = 2 * 1024 * 1024
_MAX_REQUEST = 4096
_MAX_MODEL = 4
_MAX_MEDIA = 8
_MAX_DECODES = 8
_DECODE_WAIT = 10  # One clip may keep the decoder for 8 seconds.


def open_workbench(port):
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        listener.bind(('127.0.0.1', port))
        listener.listen()
    except OSError as error:
        listener.close()
        raise OSError(f'端口 {port} 无法使用（{error.strerror}）。它可能被其他程序占用，或被 Windows 保留。'
                      f'可运行 netstat -ano | findstr :{port} 查看占用它的程序，关闭后再试') from error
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

    def choose(self, fields=None):
        """Have the supervisor store the chosen groups or owner. Without fields it restarts this process."""
        argument = b'' if fields is None else json.dumps(fields, ensure_ascii=False).encode('utf-8')
        with self._request(b'C', argument, 8) as (_, payload):
            if payload != b'1':
                raise OSError('the supervisor refused the choice')

    def phone(self, operation, value=None):
        request = json.dumps([operation, value], ensure_ascii=True).encode('ascii')
        with self._request(b'F', request, 7) as (_, payload):
            if not payload:
                raise ConnectionError('the supervisor refused the Wi-Fi request')
            return json.loads(payload)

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


# RFC 2544 sets this range aside for benchmarks, so no home network or service uses it. Proxies with a
# TUN adapter (Clash, mihomo, sing-box) answer every name from it and turn the address back into the name.
_PROXY_NET = ip_network('198.18.0.0/15')
_NAT64 = ip_network('64:ff9b::/96')


def _approved_ip(ip):
    """Where an approved host name may lead: public addresses and what a TUN proxy or NAT64 makes of them.

    This PC and the home network stay out of reach even with a wrong DNS answer, and TLS proves the host."""
    from luo.public_reader import _public_ip

    if ip in _NAT64:
        return _public_ip(ip_address(ip.packed[-4:]))
    return _public_ip(ip) or ip in _PROXY_NET


def _race(rows, seconds):
    """Connect to the first address that answers. A silent one delays the next by .3 s, not by its timeout."""
    families = [[row for row in rows if row[0] == family] for family in dict.fromkeys(row[0] for row in rows)]
    waiting = [row for group in zip_longest(*families) for row in group if row]
    end = time.monotonic() + seconds
    following = 0
    with selectors.DefaultSelector() as trying:
        try:
            while waiting or trying.get_map():
                now = time.monotonic()
                if now >= end:
                    break
                if waiting and (now >= following or not trying.get_map()):
                    family, kind, proto, _, target = waiting.pop(0)
                    following = now + .3
                    try:
                        peer = socket.socket(family, kind, proto)
                    except OSError:
                        continue
                    try:
                        peer.setblocking(False)
                        peer.connect(target)
                    except BlockingIOError:
                        pass
                    except OSError:
                        peer.close()
                        continue
                    trying.register(peer, selectors.EVENT_WRITE)
                    continue
                for key, _ in trying.select((min(end, following) if waiting else end) - now):
                    peer = key.fileobj
                    trying.unregister(peer)
                    if not peer.getsockopt(socket.SOL_SOCKET, socket.SO_ERROR):
                        peer.settimeout(3)
                        return peer
                    peer.close()
                    following = 0
        finally:
            for key in list(trying.get_map().values()):
                key.fileobj.close()
    raise ConnectionError('no approved address accepted the connection')


def _connect(address, seconds=8, approved=_approved_ip):
    host, port = address
    if host == '127.0.0.1':
        return socket.create_connection(address, timeout=3)
    # Only checked numeric addresses are dialed, so one unusable answer does not spoil the others.
    rows = [row for row in socket.getaddrinfo(host + '.', port, type=socket.SOCK_STREAM)
            if approved(ip_address(row[4][0]))]
    if not rows:
        raise ConnectionError('the approved address did not resolve publicly')
    return _race(rows, seconds)


def fetch_root(address, approved=_approved_ip):
    """Have Windows judge a server's certificates, so that it downloads a root it lacks.

    Windows keeps part of its trusted roots in the store and fetches the others when its own verifier
    needs them. Python only reads the store, so a new PC would refuse hosts that a browser opens.
    Every real connection still verifies the host. This one carries no data."""
    import _ssl
    from platforms import native

    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    with _connect(address, approved=approved) as raw:
        raw.settimeout(8)
        with context.wrap_socket(raw, server_hostname=address[0]) as peer:
            chain = [item.public_bytes(_ssl.ENCODING_DER) for item in peer._sslobj.get_unverified_chain() or ()]
    return native.trusted_chain(chain)


def keep_roots(addresses, stopping):
    """Prepare the fixed hosts before the worker needs them, and again once a day."""
    waiting, told, pause = list(addresses), set(), 0
    while not stopping.wait(pause):
        failed = []
        for address in waiting:
            try:
                trusted = fetch_root(address)
            except OSError:  # Offline for now.
                failed.append(address)
                continue
            if not trusted:
                failed.append(address)
                if address not in told:
                    told.add(address)
                    print(f'Windows 不信任 {address[0]} 的证书。请检查系统时间，以及会替换证书的代理或安全软件',
                          file=sys.stderr, flush=True)
        pause = min(max(5, pause * 2), 3600) if failed else 86400
        waiting = failed or list(addresses)


def serve_sockets(requests, responses, pid, routes, *, listener=None, stopping=None, http=None,
                  media=(), decode=None, phones=None, choose=None):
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
    decoders = threading.BoundedSemaphore(1)
    phone_commands = threading.BoundedSemaphore(4)  # Two slow looks must not stop an 'open'.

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
        except (OSError, HTTPException, TypeError, ValueError, OverflowError):
            send(number, b'')
        finally:
            with state:
                in_flight.discard(number)

    def decode_job(number, operation):
        route = _ROUTES['decode'] + number
        peer = None
        if decoders.acquire(timeout=_DECODE_WAIT):
            try:
                local, peer = socket.socketpair()
            except OSError:
                decoders.release()
        if peer is None:
            with state:
                active.discard(route)
            send(number, b'')
            return
        try:
            with local:
                connect(route, number, peer, None)
                decode(operation, local)
        except (OSError, ValueError):
            pass
        finally:
            decoders.release()

    def phone_command(number, argument):
        try:
            result = phones.command(*json.loads(argument))
            send(number, json.dumps(result, ensure_ascii=True).encode('ascii'))
        except (OSError, TypeError, ValueError):
            send(number, b'')
        finally:
            phone_commands.release()

    def phone_accept(number):
        route = _ROUTES['phone']
        try:
            peer = phones.accept()
        except OSError:
            peer = None
        connect(route, number, peer, None)

    in_flight = set()
    # Daemon dialers cannot keep the process alive if a system DNS call stalls.
    try:
        while (code := requests.read(1)):
            number = _read(requests, 4)
            size = int.from_bytes(_read(requests, 2), 'big')
            if size > _MAX_REQUEST and code != b'C':  # The names of 128 groups take more.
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
            if code == b'C':
                send(number, b'1' if choose is not None and choose(argument) else b'')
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
            if code == b'F':
                if phones is not None and phone_commands.acquire(False):
                    threading.Thread(target=phone_command, args=(number, argument), daemon=True).start()
                else:
                    send(number, b'')
                continue
            if code == _ROUTES['phone']:
                with state:
                    allowed = (phones is not None and not argument and code not in active and number not in pending)
                    if allowed:
                        active.add(code)
                if allowed:
                    threading.Thread(target=phone_accept, args=(number,), daemon=True).start()
                else:
                    send(number, b'')
                continue
            host = argument.decode('ascii', errors='replace')
            if code == _ROUTES['decode']:
                with state:
                    allowed = (decode is not None and host in ('still', 'video') and number not in pending
                               and sum(entry[:1] == code for entry in active) < _MAX_DECODES)
                    if allowed:
                        active.add(code + number)
                if allowed:
                    threading.Thread(target=decode_job, args=(number, host), daemon=True).start()
                else:
                    send(number, b'')
                continue
            address = (host, 443) if code == b'I' and host in media else addresses.get(code)
            # Several pictures and clips may load from one host at the same time. A status check or a
            # member card may reach the model while a chat turn is still dialing.
            limit = {b'I': _MAX_MEDIA, b'M': _MAX_MODEL}.get(code)
            route = (code, number) if limit else code
            with state:
                allowed = (address is not None or code == workbench) and route not in active and number not in pending
                if limit and sum(type(entry) is tuple and entry[0] == code for entry in active) >= limit:
                    allowed = False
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
