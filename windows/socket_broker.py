"""Connect the sandbox only to routes approved by the Windows supervisor."""
from contextlib import contextmanager, suppress
from functools import partial
from http.client import HTTPException
from io import FileIO
import json
from ipaddress import ip_address, ip_network
from itertools import zip_longest
from queue import Empty, Queue
import select
import selectors
import socket
import ssl
import sys
import threading
import time


# 'W' once handed out the listener itself. Nothing answers to it any more.
_ROUTES = {'probe': b'T', 'qq': b'Q', 'model': b'M', 'workbench': b'B', 'media': b'I', 'decode': b'D', 'phone': b'P',
           'workshop': b'J'}
_MAX_SHARE = 4096
_LONG = 20 * 86400  # Python cannot wait longer on every system.
_MAX_REPLY = 2 * 1024 * 1024
_MAX_REQUEST = 4096
_MAX_MODEL = 4
_MAX_MEDIA = 8
_MAX_DECODES = 8
_DECODE_WAIT = 10  # One still may keep the picture decoder for 8 seconds.
_VIDEO_DECODE_WAIT = .5  # Allow the previous response to close before admitting the fallback.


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


class _Local:
    """What Python lacks for AF_UNIX on Windows. TCP options belong to the real socket in the supervisor."""

    def getpeername(self):
        return '' if self.family == 1 else super().getpeername()  # ssl asks for it and expects an answer.

    def setsockopt(self, level, *option):
        if self.family != 1 or level != socket.IPPROTO_TCP:
            super().setsockopt(level, *option)

    def settimeout(self, seconds):
        # Windows can forget to end a plain recv() of this family when the other side closes at that moment.
        super().settimeout(_LONG if seconds is None and self.family == 1 else seconds)

    @property
    def _ended(self):
        return self.__dict__.setdefault('_ended_ways', set())

    def _wait(self, writing=False):
        """False once this side was shut down. Windows leaves whoever already waits on this family waiting."""
        seconds = self.gettimeout()
        if self.family != 1 or not seconds:
            return True
        end = time.monotonic() + seconds
        while writing not in self._ended:
            left = end - time.monotonic()
            if left <= 0:
                raise TimeoutError('timed out')
            ways = ([], [self]) if writing else ([self], [])
            if any(select.select(*ways, [], min(.1, left))):
                return True
        return False

    def shutdown(self, how):
        self._ended.update({socket.SHUT_RD: {False}, socket.SHUT_WR: {True}}.get(how, {False, True}))
        super().shutdown(how)

    def close(self):
        if self.family == 1 and self._ended == {True} and self.fileno() >= 0:
            # So the server classes end a request. Windows can drop the answer when a part of the request is unread.
            with suppress(OSError):
                self.settimeout(0)
                self.recv(65536)
        super().close()


class LocalSocket(_Local, socket.socket):
    def dup(self):
        copy = super().dup()
        copy.__dict__['_ended_ways'] = self._ended  # Both names are one connection.
        return copy

    def recv(self, *args):
        return super().recv(*args) if self._wait() else b''

    def recv_into(self, *args):
        return super().recv_into(*args) if self._wait() else 0

    def send(self, *args):
        if not self._wait(writing=True):
            raise BrokenPipeError('the connection was shut down')
        return super().send(*args)

    def sendall(self, data, *flags):
        seconds = self.gettimeout()
        if self.family != 1 or not seconds:
            return super().sendall(data, *flags)
        end = time.monotonic() + seconds
        with memoryview(data) as view, view.cast('B') as rest:
            sent = 0
            while sent < len(rest):
                if time.monotonic() >= end:
                    raise TimeoutError('timed out')
                sent += self.send(rest[sent:], *flags)


class LocalTLS(_Local, ssl.SSLSocket):
    def read(self, len=1024, buffer=None):
        if self._sslobj is not None and not self.pending() and not self._wait():
            return b'' if buffer is None else 0
        return super().read(len, buffer)


class SocketClient:
    def __init__(self, requests, responses):
        ssl.SSLContext.sslsocket_class = LocalTLS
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

    def _open(self, route, host=''):
        with self._request(_ROUTES[route], host.encode('ascii')) as (number, payload):
            if not payload:
                raise ConnectionError('the supervisor refused the route')
            connection = None
            try:
                size = int.from_bytes(payload[:2], 'big')
                caller = json.loads(payload[2:2+size])
                shared = socket.fromshare(payload[2+size:])
                connection = LocalSocket(shared.family, shared.type, shared.proto, shared.detach())
                connection.set_inheritable(False)
                connection.settimeout(None)
                return connection, caller
            except OSError:
                if connection is not None:
                    connection.close()
                raise
            finally:
                with self.lock:
                    self.requests.write(b'A' + number + b'\0\0')
                    self.requests.flush()

    def connect(self, route, host=''):
        return self._open(route, host)[0]

    def accept(self, route):
        """Wait for the next browser or phone. The supervisor tells its address."""
        connection, (address, port) = self._open(route)
        return connection, (address, port)

    def stopping(self):
        with self._request(b'S') as (_, payload):
            return payload == b'1'

    def manage(self, service, action, value=None):
        data = json.dumps([service, action, value], ensure_ascii=False).encode()
        if len(data) > 65535:
            raise ValueError()
        with self._request(b'R', data, 18) as (_, payload):
            if not payload:
                raise ConnectionError('the supervisor refused the request')
            result = json.loads(payload)
            if 'error' in result:
                raise ValueError(result['error'])
            return result['value']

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


def serve_sockets(requests, responses, pid, routes, relays, *, listener=None, stopping=None, http=None,
                  media=(), decode=None, phones=None, choose=None, setup=None, updates=None, workshop=None):
    """Keep each route's connection attempts independent and bound pending sockets.

    Every socket that leaves here is the far end of a pair from relays, never one that knows an address."""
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
    movies = threading.BoundedSemaphore(1)
    movie_requests = threading.BoundedSemaphore(2)
    phone_commands = threading.BoundedSemaphore(4)  # Two slow looks must not stop an 'open'.

    def send(number, payload):
        with output:
            if closed:  # The wait for the next browser ends after the worker.
                return
            responses.write(number + len(payload).to_bytes(4, 'big') + payload)
            responses.flush()

    def connect(route, number, obtain):
        peer, shared = None, False
        try:
            peer, caller = obtain()
            if peer is None:
                send(number, b'')
                return
            handle = peer.share(pid)
            if not 0 < len(handle) <= _MAX_SHARE:
                raise ConnectionError('invalid supervisor socket')
            header = json.dumps(caller).encode('ascii')
            payload = len(header).to_bytes(2, 'big') + header + handle
            with state:
                if closed:
                    return
                pending[number] = (route, peer)
                shared = True
                peer = None
            send(number, payload)
        except (OSError, RuntimeError):  # Also when no further thread can start. The worker waits for an answer.
            send(number, b'')
        finally:
            if peer is not None:
                peer.close()
            if not shared:
                with state:
                    active.discard(route)

    def dialed(code, address):
        return relays.open(code, _connect(address)), None

    def accepted(code, accept):
        peer = accept()
        if peer is None:
            return None, None
        try:
            caller = peer.getpeername()
        except OSError:
            peer.close()
            raise
        return relays.open(code, peer), caller[:2]

    def browser():
        while not closed:
            try:
                return listener.accept()[0]
            except (TimeoutError, ConnectionError):
                continue
        return None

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

    jobs = threading.BoundedSemaphore(8)

    def workshop_job(number, action):
        route = b'J' + number
        try:
            try:
                local, peer = relays.pair()
            except OSError:
                with state:
                    active.discard(route)
                send(number, b'')
                return
            with local:
                connect(route, number, lambda: (peer, None))
                try:
                    workshop.serve(local, action, lambda: closed or bool(stopping and stopping()))
                finally:
                    with suppress(OSError):
                        local.shutdown(socket.SHUT_RDWR)
        except Exception:
            # Only the private stream fails. Never return filesystem or credential errors.
            pass
        finally:
            jobs.release()

    def decode_job(number, operation, movie, seconds):
        route = (b'V' if movie else _ROUTES['decode']) + number
        slot = movies if movie else decoders
        deadline = time.monotonic() + seconds if seconds is not None else None
        try:
            wait = _VIDEO_DECODE_WAIT if movie else _DECODE_WAIT
            if not slot.acquire(timeout=wait if deadline is None else min(wait, seconds)):
                with state:
                    active.discard(route)
                send(number, b'')
                return
            try:
                try:
                    local, peer = relays.pair()
                except OSError:
                    with state:
                        active.discard(route)
                    send(number, b'')
                    return
                with local:
                    connect(route, number, lambda: (peer, None))
                    if deadline is None:
                        decode(operation, local)
                    else:
                        left = deadline - time.monotonic()
                        if left > 0:
                            decode(operation, local, left)
            except (OSError, ValueError):
                pass
            finally:
                slot.release()
        finally:
            if movie:
                movie_requests.release()

    def phone_command(number, argument):
        try:
            result = phones.command(*json.loads(argument))
            send(number, json.dumps(result, ensure_ascii=True).encode('ascii'))
        except (OSError, TypeError, ValueError):
            send(number, b'')
        finally:
            phone_commands.release()

    checking = threading.BoundedSemaphore(1)

    def check_release(number, beta):
        try:
            send(number, json.dumps(dict(value=updates.check(beta=beta))).encode())
        except ValueError as error:
            send(number, json.dumps(dict(error=str(error))).encode())
        except Exception:
            send(number, b'')
        finally:
            checking.release()

    def manage(number, argument):
        try:
            service, action, value = json.loads(argument)
            if service == 'setup' and setup is not None:
                result = setup.command(action, value)
            elif service == 'update' and updates is not None:
                if action == 'check':
                    if value is None:
                        value = dict(beta=False)
                    if type(value) is not dict or set(value) != {'beta'} or type(value['beta']) is not bool:
                        raise ValueError()
                    if checking.acquire(False):
                        threading.Thread(target=check_release, args=(number, value['beta']), daemon=True).start()
                        return
                if action == 'state':
                    result = updates.state()
                elif action == 'install':
                    if type(value) is str:
                        value = dict(version=value, beta=False)
                    if (type(value) is not dict or set(value) != {'version', 'beta'}
                            or type(value['beta']) is not bool):
                        raise ValueError()
                    result = updates.install(value['version'], beta=value['beta'])
                else:
                    raise ValueError()
            else:
                raise ValueError()
            response = json.dumps(dict(value=result)).encode()
        except (OSError, ValueError, KeyError, IndexError, AttributeError, TypeError, RecursionError):
            response = b''
        send(number, response)

    accepting = {}
    if listener is not None:
        listener.settimeout(.5)
        accepting[workbench] = browser
    if phones is not None:
        accepting[_ROUTES['phone']] = phones.accept
    in_flight = set()
    # Daemon dialers cannot keep the process alive if a system DNS call stalls.
    try:
        while (code := requests.read(1)):
            number = _read(requests, 4)
            size = int.from_bytes(_read(requests, 2), 'big')
            if size > _MAX_REQUEST and code not in (b'C', b'R'):  # The names of 128 groups take more.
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
            if code == b'R':
                manage(number, argument)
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
            if code in accepting:
                with state:
                    allowed = not argument and code not in active and number not in pending
                    if allowed:
                        active.add(code)
                if allowed:
                    threading.Thread(target=connect, args=(code, number, partial(accepted, code, accepting[code])),
                                     daemon=True).start()
                else:
                    send(number, b'')
                continue
            host = argument.decode('ascii', errors='replace')
            if code == _ROUTES['workshop']:
                with state:
                    allowed = (workshop is not None and (host in ('tool', 'file')
                               or host == 'patch' and workshop.patches is not None)
                               and number not in pending and code + number not in active and jobs.acquire(False))
                    if allowed:
                        active.add(code + number)
                if allowed:
                    threading.Thread(target=workshop_job, args=(number, host), daemon=True).start()
                else:
                    send(number, b'')
                continue
            if code == _ROUTES['decode']:
                from .media import MOVIES, OPERATIONS, VIDEO_SECONDS
                operation, separator, budget = host.partition(':')
                movie = operation in MOVIES
                seconds = None
                valid = operation in OPERATIONS
                if separator:
                    valid = movie and budget.isascii() and budget.isdecimal() and len(budget) <= 5
                    if valid:
                        seconds = int(budget)/1000
                        valid = 0 < seconds <= VIDEO_SECONDS
                route = (b'V' if movie else code) + number
                with state:
                    allowed = (decode is not None and valid and number not in pending
                               and route not in active
                               and (movie_requests.acquire(False) if movie else
                                    sum(entry[:1] == code for entry in active) < _MAX_DECODES))
                    if allowed:
                        active.add(route)
                if allowed:
                    try:
                        threading.Thread(target=decode_job, args=(number, operation, movie, seconds), daemon=True).start()
                    except RuntimeError:
                        if movie:
                            movie_requests.release()
                        with state:
                            active.discard(route)
                        send(number, b'')
                else:
                    send(number, b'')
                continue
            address = (host, 443) if code == b'I' and host in media else addresses.get(code)
            if code == _ROUTES['probe'] and setup is not None:
                try:
                    address = setup.address(host)
                except (OSError, ValueError, KeyError, TypeError):
                    address = None
            # Several pictures and clips may load from one host at the same time. A status check or a
            # member card may reach the model while a chat turn is still dialing.
            limit = {b'I': _MAX_MEDIA, b'M': _MAX_MODEL}.get(code)
            route = (code, number) if limit else code
            with state:
                allowed = address is not None and route not in active and number not in pending
                if limit and sum(type(entry) is tuple and entry[0] == code for entry in active) >= limit:
                    allowed = False
                if allowed:
                    active.add(route)
            if not allowed:
                send(number, b'')
                continue
            threading.Thread(target=connect, args=(route, number, partial(dialed, code, address)), daemon=True).start()
    finally:
        with output, state:
            closed = True
            for _, peer in pending.values():
                peer.close()
