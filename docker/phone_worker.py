"""Phone pairing for Docker: host-network and bridge modes, zero studio changes.

Reuses ``luo.phones`` pairing/HMAC/ALLOWED routing unchanged. In bridge mode
the listener binds 0.0.0.0:18768 but advertises the configured LAN address,
and only the advertised subnet or the container gateway may connect;
loopback and the container's own address are refused.
"""
import hashlib
import ipaddress
import socket
import socketserver
import struct
import time

from luo.phones import PhoneHandler, Phones, _Listener
from platforms import linux as native_linux


def _gateway():
    try:
        with open('/proc/net/route', encoding='ascii') as handle:
            lines = handle.read().splitlines()[1:]
        for line in lines:
            fields = line.split()
            if len(fields) >= 8 and fields[1] == '00000000' and fields[7] == '00000000':
                if int(fields[3], 16) & 0x2:
                    return str(ipaddress.IPv4Address(struct.pack('<I', int(fields[2], 16))))
    except Exception:
        pass
    return None


def _own_addresses():
    found = set()
    try:
        for _iface, ip, _prefix in native_linux._iface_addresses():
            found.add(ip)
    except Exception:
        pass
    try:
        found.add(socket.gethostbyname(socket.gethostname()))
    except OSError:
        pass
    return found


class DockerPhones(Phones):
    desktop = 'Linux'

    def __init__(self, home, port, *, advertise=None, observed=None):
        super().__init__(home, port)
        self.advertise = advertise  # (ip, port) in bridge mode, else None
        self.observed = observed    # callable -> (ip, prefix, identity) | None

    def _look(self, epoch):
        if self.observed is not None:
            try:
                return self.observed()
            except Exception:
                return None
        return super()._look(epoch)

    def _absent(self):
        return '还没有设置局域网地址，请先按 Docker 安装说明里的“手机访问”操作' if self.observed else super()._absent()

    def _apply(self, observed):
        if not self.on or not observed:
            self._disconnect()
            self._publish('offline' if self.on else 'off')
            return
        if self.listener is not None and getattr(self.listener, 'network', None) == observed:
            # Already listening for this exact network; avoid the 10 s reconnect loop.
            return
        if self.advertise:
            self._disconnect()
            ip, prefix, identity = observed
            if not identity or identity != self.trusted:
                self._publish('away' if identity else 'offline')
                return
            try:
                server = self._listen(ip, prefix, identity)
                server.start()
            except (OSError, OverflowError, RuntimeError, ValueError):
                self._publish('busy')
                return
            self.listener = server
            self._publish('open')
            return
        super()._apply(observed)

    def _listen(self, ip, prefix, identity):
        if self.advertise:
            return DockerListener((ip, prefix, identity), self, advertise=self.advertise)
        return DockerHostListener((ip, prefix, identity), self)


class DockerHostListener(_Listener):
    def __init__(self, network, phones):
        self.network = network
        super().__init__((network[0], phones.port), phones, network[1])


class DockerListener(_Listener):
    def __init__(self, network, phones, *, advertise):
        self.network = network
        advertise_ip, advertise_port = advertise
        # Configure subnet and PhoneHandler host from the advertised LAN address,
        # while binding 0.0.0.0 so Docker bridge port forwarding reaches us.
        self._configure((advertise_ip, advertise_port), phones, network[1])
        socketserver.TCPServer.__init__(self, ('0.0.0.0', advertise_port), PhoneHandler)
        self.host = f'{advertise_ip}:{advertise_port}'
        self.gateway = _gateway()
        self.own = _own_addresses()

    def verify_request(self, request, client_address):
        ip = client_address[0]
        try:
            address = ipaddress.IPv4Address(ip)
        except ValueError:
            return False
        if address.is_loopback or ip in self.own:
            return False
        if address not in self.subnet and ip != self.gateway:
            return False
        if address in self.subnet:
            return super().verify_request(request, (ip, client_address[1]))
        return self._gate(request, client_address)

    def _gate(self, request, client_address):
        deadline = time.monotonic() + 20
        with self.gate:
            peers = [peer for _, peer in self.clients.values()]
            if len(peers) >= 32 or peers.count(client_address[0]) >= 12:
                return False
            self.clients[request] = deadline, client_address[0]
            return True


def bridge_observed(ip, prefix):
    identity = hashlib.sha256(f'docker-lan {ip}/{prefix}'.encode()).hexdigest()[:32]
    return ip, prefix, identity
