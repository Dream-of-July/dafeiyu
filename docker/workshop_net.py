"""One private control socket per run. Only the supervisor creates TCP sockets."""
import ipaddress
import json
import os
import re
import select
import socket
import threading
import time

_LABEL = re.compile(r'[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?')
_SPECIAL = tuple(map(ipaddress.ip_network, (
    '0.0.0.0/8', '100.64.0.0/10', '192.0.0.0/24', '192.88.99.0/24',
    '168.63.129.16/32', '224.0.0.0/3')))
_SLOTS = threading.BoundedSemaphore(32)


def target(host, port, blocked=()):
    if type(port) is not int or port not in (80, 443) or type(host) is not str:
        raise PermissionError
    host = host.lower()
    if not 1 <= len(host) <= 253 or host in blocked:
        raise PermissionError
    try:
        addresses = [ipaddress.IPv4Address(host)]
    except ValueError:
        labels = host.split('.')
        if (len(labels) < 2 or not labels[-1].isalpha()
                or not all(_LABEL.fullmatch(x) for x in labels)
                or labels[-1] in ('local', 'localhost', 'internal', 'lan', 'home', 'arpa', 'onion')):
            raise PermissionError
        # Absolute lookup only. Never accept user-supplied family, flags, service,
        # resolver, or a second lookup by the TCP client.
        rows = socket.getaddrinfo(host + '.', port, socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP)
        addresses = [ipaddress.IPv4Address(row[4][0]) for row in rows]
    if not addresses or any(not ip.is_global or ip.is_multicast or ip.is_reserved
                            or str(ip) in blocked or any(ip in net for net in _SPECIAL)
                            for ip in addresses):
        raise PermissionError
    return str(addresses[0]), port


def exclusions():
    # Also reject public aliases of configured bridges and locally routed peers.
    denied = {'host.docker.internal', 'gateway.docker.internal'}
    for key in ('DAFEIYU_ONEBOT_UPSTREAM', 'DAFEIYU_MODEL_UPSTREAM'):
        value = os.environ.get(key)
        if value:
            host = value.partition(':')[0].lower().rstrip('.')
            denied.add(host)
            denied.update(row[4][0] for row in socket.getaddrinfo(host, None, socket.AF_INET))
    return denied


def directly_attached(address):
    ip = int(ipaddress.IPv4Address(address))
    with open('/proc/net/route', encoding='ascii') as routes:
        next(routes)
        for line in routes:
            fields = line.split()
            mask = int.from_bytes(bytes.fromhex(fields[7]), 'little')
            net = int.from_bytes(bytes.fromhex(fields[1]), 'little')
            if mask and ip & mask == net:
                return True
    return False


def dial(host, port):
    address = target(host, port, exclusions())
    if directly_attached(address[0]):
        raise PermissionError
    peer = socket.socket(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP)
    try:
        peer.settimeout(5)
        peer.connect(address)
        if peer.getpeername() != address or peer.getsockname()[0] == address[0]:
            raise PermissionError
        return peer
    except BaseException:
        peer.close()
        raise


def _relay(local, remote, stop):
    with local, remote:
        try:
            remote.settimeout(2)
            local.settimeout(2)
            remaining = 32 << 20
            end = time.monotonic() + 60
            while remaining and not stop.is_set() and time.monotonic() < end:
                for source in select.select([local, remote], [], [], .2)[0]:
                    data = source.recv(min(65536, remaining))
                    if not data:
                        return
                    remaining -= len(data)
                    (remote if source is local else local).sendall(data)
        except OSError:
            pass
        finally:
            _SLOTS.release()


def serve(control, stop):
    # SOCK_SEQPACKET keeps even malformed requests separate. recv discards
    # ancillary rights from the child. It can never nominate a relay FD.
    with control:
        control.settimeout(1)
        for _ in range(40):
            try:
                while not stop.is_set() and not select.select([control], [], [], .2)[0]:
                    pass
                if stop.is_set():
                    return
                data = control.recv(513)
                if not data or len(data) > 512:
                    return
                if not _SLOTS.acquire(False):
                    control.send(b'-')
                    continue
                remote = local = None
                try:
                    host, port = json.loads(data)
                    remote = dial(host, port)
                    local, client = socket.socketpair()
                    with client:
                        socket.send_fds(control, [b'+'], [client.fileno()])
                    threading.Thread(target=_relay, args=(local, remote, stop), daemon=True).start()
                except (OSError, ValueError, TypeError, RuntimeError):
                    for sock in (remote, local):
                        if sock is not None:
                            sock.close()
                    _SLOTS.release()
                    control.send(b'-')
            except OSError:
                return


class _Stream(socket.socket):
    def setsockopt(self, level, option, *args):
        # http.client requests TCP_NODELAY. This endpoint is a Unix stream.
        if level == socket.IPPROTO_TCP and option == socket.TCP_NODELAY:
            return
        return super().setsockopt(level, option, *args)


def install(fd):
    # Convenience for Python HTTP(S), including urllib redirects. The kernel
    # enforces the boundary even if a tool replaces this function completely.
    control = socket.socket(fileno=fd)
    control.set_inheritable(False)
    control.settimeout(10)
    lock = threading.Lock()

    def connect(address, timeout=socket._GLOBAL_DEFAULT_TIMEOUT, source_address=None, **kwargs):
        if source_address:
            raise PermissionError
        with lock:
            control.send(json.dumps(address).encode())
            tag, fds, flags, _ = socket.recv_fds(control, 1, 1)
        if tag != b'+' or len(fds) != 1 or flags & socket.MSG_CTRUNC:
            for received in fds:
                os.close(received)
            raise PermissionError
        result = _Stream(fileno=fds[0])
        result.set_inheritable(False)
        result.settimeout(None if timeout is socket._GLOBAL_DEFAULT_TIMEOUT else timeout)
        return result

    socket.create_connection = connect
    return control
