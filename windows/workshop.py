"""Manager-side workshop boundaries. The tool pipe never speaks the Studio broker protocol."""
import base64
import ctypes
import hashlib
import http.client
import ipaddress
import json
import os
from pathlib import Path
import re
import socket
import ssl
import stat
import threading
import time
from urllib.parse import urljoin, urlsplit

from luo.public_reader import _public_ip, valid_host
from platforms import native
from platforms.base import atomic_write
from .credentials import plain
from .package import RESERVED


MAX_FILE = 512 << 10
MAX_DISK = 20 << 20
MAX_OUTPUT = 64 << 10
_WRITE = threading.Lock()


def _local_networks():
    """Include virtual adapters, public on-link ranges and the host's own addresses."""
    table = ctypes.WinDLL('iphlpapi').GetIpAddrTable
    size = ctypes.c_ulong()
    if table(None, ctypes.byref(size), False) != 122 or not 4 <= size.value <= 1 << 20:
        raise OSError('no IPv4 interface inventory')
    data = ctypes.create_string_buffer(size.value)
    if table(data, ctypes.byref(size), False):
        raise OSError('interface inventory changed')
    count = int.from_bytes(data[:4], 'little')
    if not count or 4 + count * 24 > len(data):
        raise ValueError('invalid IPv4 interface inventory')
    for offset in range(4, 4 + count * 24, 24):  # MIB_IPADDRROW
        yield socket.inet_ntoa(data[offset:offset+4]) + '/' + socket.inet_ntoa(data[offset+8:offset+12])


def _resolve(host, port):
    rows = socket.getaddrinfo(host + '.', port, socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP)
    if not rows or any(row[:3] != (socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP) for row in rows):
        raise ValueError('invalid address family')
    return {ipaddress.IPv4Address(row[4][0]) for row in rows}


def _get(host, address, port, path, end):
    # No URL opener, environment proxy, caller headers or second hostname lookup.
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP) as raw:
        raw.settimeout(max(.001, end - time.monotonic()))
        raw.connect((address, port))
        peer = ssl.create_default_context().wrap_socket(raw, server_hostname=host) if port == 443 else raw
        with peer:
            peer.sendall(f'GET {path} HTTP/1.1\r\nHost: {host}\r\nConnection: close\r\n\r\n'.encode('ascii'))
            with http.client.HTTPResponse(peer) as response:
                response.begin()
                body = response.read(MAX_OUTPUT+1)
                if len(body) > MAX_OUTPUT:
                    raise ValueError('response too large')
                return response.status, response.getheader('Location'), body


class Proxy:
    """Only exact hostnames selected by the manager may ever reach the resolver."""
    def __init__(self, hosts, routes):
        self.hosts = frozenset(hosts)
        self.routes = tuple(routes.values())

    def fetch(self, url):
        end = time.monotonic() + 8
        for _ in range(5):
            if (type(url) is not str or not re.fullmatch(r'[!-~]{1,2048}', url)
                    or '\\' in url or time.monotonic() >= end):
                raise ValueError('invalid request')
            parts = urlsplit(url)
            port = {'http': 80, 'https': 443}.get(parts.scheme)
            host = parts.hostname
            if (not port or host not in self.hosts or not valid_host(host) or parts.fragment
                    or parts.netloc not in (host, f'{host}:{port}') or parts.path.startswith('//')):
                raise ValueError('unapproved URL')
            blocked = set()
            for other, service_port in self.routes:
                if other == host or service_port == port and other == '127.0.0.1':
                    raise ValueError('reserved service')
                try:
                    blocked.add(ipaddress.IPv4Address(other))
                except ValueError:
                    if not valid_host(other):
                        raise ValueError('unknown service')
                    blocked.update(_resolve(other, service_port))
            ips = _resolve(host, port)
            local = [ipaddress.IPv4Network(value, strict=False) for value in _local_networks()]
            if (not local or ips & blocked or time.monotonic() >= end
                    or any(not _public_ip(ip) or any(ip in subnet for subnet in local) for ip in ips)):
                raise ValueError('non-public or reserved destination')
            path = (parts.path or '/') + ('?' + parts.query if parts.query else '')
            status, location, body = _get(host, str(min(ips)), port, path, end)
            if status in (301, 302, 303, 307, 308) and location:
                url = urljoin(url, location)
                continue
            if status == 200 and time.monotonic() < end:
                return body
            raise ValueError('unexpected response')
        raise ValueError('too many redirects')


def serve(requests, responses, proxy):
    """Bound the entire stream. No shared socket or manager handles enter the child."""
    left = MAX_OUTPUT
    for _ in range(40):
        line = requests.readline(left + 1)
        if not line:
            return
        left -= len(line)
        if left < 0 or not line.endswith(b'\n'):
            raise ValueError('tool output limit')
        message = json.loads(line)
        if (type(message) is not dict or message.keys() != {'op', 'url'}
                or message['op'] != 'get' or proxy is None):
            raise ValueError('unsupported tool operation')
        responses.write(base64.b64encode(proxy.fetch(message['url'])) + b'\n')
        responses.flush()
    if requests.read(1):
        raise ValueError('too many requests')


class State:
    """Manager-owned flat state directory. The digest is kept by the manager, never the tool."""
    def __init__(self, root):
        self.root = Path(root)

    @staticmethod
    def _read(parent, name):
        if (type(name) is not str or not re.fullmatch(r'[a-z0-9][a-z0-9._-]{0,119}', name)
                or name.endswith('.') or RESERVED.fullmatch(name.partition('.')[0])):
            raise ValueError('invalid state name')
        try:
            fd = native.open_file(name, parent=parent)
        except FileNotFoundError:
            return None, b''
        with os.fdopen(fd, 'rb') as stream:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > MAX_FILE:
                raise ValueError('invalid state file')
            body = stream.read(MAX_FILE+1)
            if len(body) != info.st_size:
                raise ValueError('unstable state file')
            return hashlib.sha256(body).digest(), body

    def read(self, name):
        with _WRITE, native.directory(self.root) as parent:
            return self._read(parent, name)

    def write(self, name, expected, body):
        if type(body) is not bytes or len(body) > MAX_FILE:
            raise ValueError('state file limit')
        with _WRITE, native.directory(self.root) as parent:
            def check():
                digest, old = self._read(parent, name)
                if digest != expected:
                    raise FileExistsError('workshop state changed')
                return len(old)

            size = len(body) - check()
            for count, entry in enumerate(self.root.iterdir(), 1):
                plain(entry, directory=False)
                size += entry.stat().st_size
                if count + (expected is None) > 2000 or size > MAX_DISK:
                    raise ValueError('state directory limit')
            atomic_write(native, name, body, parent=parent, before_replace=check)
