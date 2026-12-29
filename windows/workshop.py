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
import secrets
import socket
import ssl
import stat
import threading
import time
from urllib.parse import urljoin, urlsplit

from luo.public_reader import valid_host
from platforms import native, workshop_net
from platforms.base import atomic_write
from . import workspace as tree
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
        address = socket.inet_ntoa(data[offset:offset+4])
        mask = socket.inet_ntoa(data[offset+8:offset+12])
        if address != '0.0.0.0':
            yield address + '/' + ('32' if mask == '0.0.0.0' else mask)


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
    """TCP for tools. The legacy GET probe can still restrict its own host list."""
    def __init__(self, hosts, routes):
        self.hosts = None if hosts is None else frozenset(hosts)
        self.routes = tuple(routes.values())

    def target(self, host, port):
        blocked = set()
        for other, service_port in self.routes:
            other = other.lower().rstrip('.')
            blocked.add(other)
            try:
                ipaddress.ip_address(other)
            except ValueError:
                if not valid_host(other):
                    raise PermissionError
                blocked.update(map(str, _resolve(other, service_port)))
        local = tuple(ipaddress.IPv4Network(value, strict=False) for value in _local_networks())
        if not local:
            raise PermissionError
        return workshop_net.target(host, port, blocked, local=local)

    def dial(self, host, port):
        address = self.target(host, port)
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

    def fetch(self, url):
        end = time.monotonic() + 8
        for _ in range(5):
            if (type(url) is not str or not re.fullmatch(r'[!-~]{1,2048}', url)
                    or '\\' in url or time.monotonic() >= end):
                raise ValueError('invalid request')
            parts = urlsplit(url)
            port = {'http': 80, 'https': 443}.get(parts.scheme)
            host = parts.hostname
            if (not port or (self.hosts is not None and host not in self.hosts) or not valid_host(host) or parts.fragment
                    or parts.netloc not in (host, f'{host}:{port}') or parts.path.startswith('//')):
                raise ValueError('unapproved URL')
            try:
                address, _ = self.target(host, port)
            except PermissionError:
                raise ValueError('non-public or reserved destination') from None
            path = (parts.path or '/') + ('?' + parts.query if parts.query else '')
            status, location, body = _get(host, address, port, path, end)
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


_SYNC_FILE = 32 << 20


def _skip(parts):
    key = '/'.join(parts).casefold()
    return key in ('.git', 'incidents.jsonl', 'state/tmp') or key.endswith(('.secret', '.token', '.dpapi'))


def _stamp(body):
    return len(body), hashlib.sha256(body).digest()


def stage(workspace, box):
    before = {}
    remaining = tree.SIZE
    with _WRITE:
        for count, (parts, size) in enumerate(tree.entries(workspace, skip=_skip), 1):
            if count > tree.COUNT:
                raise ValueError('workspace too large')
            dest = box.joinpath(*parts)
            if size is None:
                dest.mkdir()
                continue
            body = tree.read(workspace, parts, remaining)
            remaining -= len(body)
            with dest.open('xb') as stream:
                stream.write(body)
            if len(parts) > 1 and parts[0] in tree.WRITABLE:
                before[parts] = _stamp(body)
        for name in (*tree.WRITABLE, 'state/tmp'):
            (box/name).mkdir(exist_ok=True)
    return before


def _current(root, parts):
    try:
        return _stamp(tree.read(root, parts, tree.SIZE))
    except FileNotFoundError:
        return None


def sync_back(box, workspace, before, cancelled=lambda: False):
    """The Job is gone. Validate all creates, changes and deletes before any mutation."""
    with _WRITE:
        tree.disk_check(box)
        after = {}
        for parts, size in tree.entries(box, skip=lambda p: p[0] not in tree.WRITABLE or '/'.join(p).casefold() == 'state/tmp'):
            if size is None:
                continue
            if len(parts) < 2 or _skip(parts) or any(_skip((p,)) for p in parts):
                raise ValueError('protected output')
            stamp = _stamp(tree.read(box, parts, tree.SIZE if size > _SYNC_FILE else _SYNC_FILE))
            if size > _SYNC_FILE and stamp != before.get(parts):
                raise ValueError('workshop output file limit')
            after[parts] = stamp
        changes = []
        seen = set()
        for parts in sorted(before.keys() | after.keys()):
            key = '/'.join(parts).casefold()
            if key in seen:
                raise ValueError('ambiguous output')
            seen.add(key)
            original, stamp = before.get(parts), after.get(parts)
            if original == stamp:
                continue
            if any(parts[:i] in after for i in range(1, len(parts))):
                raise ValueError('directory replaced')
            if _current(workspace, parts) != original:
                raise FileExistsError('workspace changed')
            changes.append((parts, original, stamp))
        if cancelled():
            raise TimeoutError
        for parts, original, stamp in changes:
            with tree.parent(workspace, parts[:-1], create=bool(stamp)) as parent:
                if _current(workspace, parts) != original:
                    raise FileExistsError('workspace changed')
                if not stamp:
                    native.unlink(parts[-1], parent=parent)
                    continue
                # Inherit the Studio SID and low integrity label from the pinned directory.
                pending = '.sync-' + secrets.token_hex(12)
                path = workspace.joinpath(*parts[:-1], pending)
                stream = path.open('xb')
                try:
                    with stream:
                        stream.write(tree.read(box, parts, _SYNC_FILE))
                        stream.flush()
                        os.fsync(stream.fileno())
                    native.replace(pending, parts[-1], parent=parent)
                finally:
                    path.unlink(missing_ok=True)
