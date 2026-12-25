"""Explicit loopback TCP bridges. Core loopback rules stay untouched.

``luo/bridge.py`` only accepts ``ws://127.0.0.1:<port>`` and the local model
lane only ``http://127.0.0.1:<port>/v1``. The bridge listens on exactly those
loopback ports inside the container and forwards bytes to the one configured
upstream. No other destination can be reached through it.
"""
import ipaddress
import re
import socket
import threading

RESERVED = set(range(18765, 18770))
MAX_CONNECTIONS = 64
_HOST = re.compile(r'[A-Za-z0-9_.-]+')


def _tune_socket(sock):
    """Reduce small-packet latency and detect dead half-open peers."""
    for level, opt in ((socket.IPPROTO_TCP, socket.TCP_NODELAY),
                       (socket.SOL_SOCKET, socket.SO_KEEPALIVE)):
        try:
            sock.setsockopt(level, opt, 1)
        except OSError:
            pass


def parse_upstream(value, local_port):
    """Validate ``<host>:<port>`` and the local port; returns (host, port)."""
    if type(local_port) is not int or not 1 <= local_port <= 65535 or local_port in RESERVED:
        raise ValueError('bridge local port is invalid or reserved')
    if not isinstance(value, str) or value.count(':') != 1:
        raise ValueError('upstream must be <host>:<port>')
    host, _, port = value.partition(':')
    if not host or not _HOST.fullmatch(host) or '..' in host or host.startswith(('-', '.')):
        raise ValueError('upstream host is invalid')
    try:
        ipaddress.ip_address(host)
    except ValueError:
        labels = host.split('.')
        if any(not label or len(label) > 63 for label in labels):
            raise ValueError('upstream host is invalid')
    if not port.isdigit() or not 1 <= int(port) <= 65535:
        raise ValueError('upstream port is invalid')
    if int(port) == local_port and host in ('127.0.0.1', 'localhost'):
        raise ValueError('upstream must not point back at the bridge itself')
    return host, int(port)


class Bridge:
    def __init__(self, upstream, local_port, *, max_connections=MAX_CONNECTIONS):
        self.host, self.port = parse_upstream(upstream, local_port)
        self.local_port = local_port
        self.slots = threading.BoundedSemaphore(max(1, int(max_connections)))
        self.server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.server.bind(('127.0.0.1', local_port))
        self.server.listen(32)
        self.server.settimeout(.5)
        self.closed = threading.Event()
        self.thread = threading.Thread(target=self._serve, daemon=True)

    def start(self):
        self.thread.start()
        return self

    def close(self):
        self.closed.set()
        try:
            self.server.close()
        except OSError:
            pass

    def _serve(self):
        while not self.closed.is_set():
            try:
                client, _ = self.server.accept()
            except socket.timeout:
                continue
            except OSError:
                return
            if not self.slots.acquire(blocking=False):
                try:
                    client.close()
                except OSError:
                    pass
                continue
            try:
                threading.Thread(target=self._pump, args=(client,), daemon=True).start()
            except (RuntimeError, OSError):
                try:
                    client.close()
                except OSError:
                    pass
                finally:
                    self.slots.release()

    def _pump(self, client):
        upstream = None
        try:
            _tune_socket(client)
            try:
                upstream = socket.create_connection((self.host, self.port), timeout=10)
                # Clear the connect timeout so idle OneBot WebSockets and slow LLM
                # generations are never cut off at 10 seconds.
                upstream.settimeout(None)
                client.settimeout(None)
                _tune_socket(upstream)
            except OSError:
                client.close()
                return
            pair = threading.Thread(target=_forward, args=(client, upstream), daemon=True)
            pair.start()
            _forward(upstream, client)
            pair.join(timeout=2)
        finally:
            for sock in (client, upstream):
                if sock is None:
                    continue
                try:
                    sock.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
                try:
                    sock.close()
                except OSError:
                    pass
            self.slots.release()


def _forward(source, dest):
    try:
        while chunk := source.recv(65536):
            dest.sendall(chunk)
    except OSError:
        pass
    finally:
        try:
            dest.shutdown(socket.SHUT_WR)
        except OSError:
            pass


def start_bridges(specs, failed=None):
    """specs: iterable of (upstream, local_port); returns started bridges.

    With ``failed`` a wrong one is reported to it as (upstream, local_port, error) and the others still start."""
    bridges = []
    for upstream, local_port in specs:
        if upstream:
            try:
                bridges.append(Bridge(upstream, local_port).start())
            except (ValueError, OSError) as error:
                if failed is None:
                    raise
                failed(upstream, local_port, error)
    return bridges
