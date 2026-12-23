"""Short-lived QQ media for the local workbench. Nothing is written to disk."""
from __future__ import annotations

import base64
import hashlib
import http.client
import ipaddress
import re
import secrets
import socket
import ssl
import threading
import time
import weakref
from collections import OrderedDict
from dataclasses import dataclass

from platforms import native
from . import qq_media
from .public_reader import _public_ip

_MIB = 1024 * 1024
_LIMIT = {'audio': 8 * _MIB, 'video': 24 * _MIB}
_HOSTS = {'multimedia.nt.qq.com', 'multimedia.nt.qq.com.cn'}
# The provider can deliver a 10 MiB clip at less than 1 MiB/s.
# Allow time for the body while keeping DNS/connect/header stalls bounded.
_DEADLINE = 45
_WORKERS = threading.BoundedSemaphore(2)


def byte_range(header, length):
    """Return one inclusive byte interval. Invalid/unsatisfiable requests are 416."""
    if header is None:
        return None
    if type(header) is not str or len(header) > 96 or type(length) is not int or length <= 0:
        raise ValueError('无效播放范围')
    match = re.fullmatch(r'bytes=([0-9]*)-([0-9]*)', header.strip(' \t'), re.I | re.ASCII)
    if match:
        first, last = match.groups()
        if first:
            lo = int(first)
            hi = min(int(last), length-1) if last else length-1
            if lo <= hi:
                return lo, hi
        elif last and int(last):
            return max(0, length-int(last)), length-1
    raise ValueError('无效播放范围')


def _target(value):
    target = qq_media.target(value, private=True)
    if not target or target[0] not in _HOSTS or not target[1].startswith('/download?'):
        return None
    if re.search(r'%(?![0-9a-f]{2})|%(?:00|0a|0d|5c)|://', target[1], re.I):
        return None
    return target


def _mime(kind, data):
    """Require a recognized container. Never serve caller-specified types or playlists."""
    if not 12 <= len(data) <= _LIMIT[kind]:
        return ''
    if data[4:8] == b'ftyp' and 16 <= int.from_bytes(data[:4], 'big') <= len(data):
        brand = data[8:12]
        if brand in (b'M4A ', b'M4B '):
            return 'audio/mp4' if kind == 'audio' else ''
        if brand in (b'M4V ', b'avc1', b'dash', b'mp41', b'mp42', b'isom') or re.fullmatch(b'iso[2-9]', brand):
            if kind == 'audio':
                if b'hdlr' not in data or b'soun' not in data or b'vide' in data:
                    return ''
            return kind + '/mp4'
    if data.startswith(b'\x1aE\xdf\xa3') and b'webm' in data[:128]:
        return kind + '/webm'
    if kind != 'audio':
        return ''
    if data[:4] == b'RIFF' and data[8:16] == b'WAVEfmt ' and len(data) >= 44 and (
            int.from_bytes(data[4:8], 'little') == len(data)-8 and b'data' in data[36:4096]):
        return 'audio/wav'
    if data.startswith(b'OggS\x00') and any(tag in data[:256] for tag in (b'OpusHead', b'\x01vorbis')):
        return 'audio/ogg'
    offset = 0
    if data[:3] == b'ID3':
        if data[3] not in (2, 3, 4) or max(data[6:10]) > 127:
            return ''
        for part in data[6:10]:
            offset = offset * 128 + part
        offset += 10
    frame = data[offset:offset+7]
    if len(frame) == 7 and frame[0] == 255:
        if frame[1] & 0xf6 == 0xf0 and (frame[2] >> 2) & 15 < 13:
            return 'audio/aac'
        if frame[1] & 0xe6 == 0xe2 and frame[1] & 0x18 != 8 and frame[2] & 0x0c != 0x0c and 0 < frame[2] >> 4 < 15:
            return 'audio/mpeg'
    return ''


def _source(kind, data):
    if isinstance(data, bytes):
        data = {'data': data}
    if type(data) is not dict:
        return None
    limit = _LIMIT[kind]
    for key in ('bytes', 'base64', 'data', 'file', 'url'):
        value = data.get(key)
        if type(value) in (bytes, bytearray):
            if len(value) > limit:
                continue
            raw = bytes(value)
        elif type(value) is str and len(value) <= 4*((limit+2)//3) + 64:
            if value.startswith('base64://'):
                value = value[9:]
            elif value.startswith('data:'):
                if not re.match(r'data:' + kind + r'/[a-zA-Z0-9.+-]{1,32};base64,', value):
                    continue
                value = value.partition(',')[2]
            elif key not in ('base64', 'data'):
                continue
            try:
                raw = base64.b64decode(value, validate=True)
            except ValueError:
                continue
        else:
            continue
        mime = _mime(kind, raw)
        if mime:
            return raw, mime
    for key in ('url', 'file', 'src', 'data'):
        value = data.get(key)
        if _target(value):
            return value, ''
    return None


def _fetch(url, limit, active):
    """One GET to the exact pinned QQ endpoint. No proxy, cookies or redirect."""
    target = _target(url)
    if not target or not active():
        return b''
    host, path = target
    deadline = time.monotonic() + _DEADLINE

    def remaining():
        seconds = deadline - time.monotonic()
        if seconds <= 0 or not active():
            raise TimeoutError
        return seconds

    broker = getattr(native, 'network_broker', lambda: None)()
    if broker is not None:
        raw = broker.connect('media', host)
    else:
        answers = socket.getaddrinfo(host+'.', 443, type=socket.SOCK_STREAM, proto=socket.IPPROTO_TCP)
        ips = [ipaddress.ip_address(row[4][0]) for row in answers]
        if not ips or not all(_public_ip(ip) for ip in ips):
            return b''
        ip = min(ips, key=lambda x: x.version)
        raw = socket.socket(socket.AF_INET if ip.version == 4 else socket.AF_INET6, socket.SOCK_STREAM)
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.load_default_certs()
    with raw as raw:
        raw.settimeout(min(10,remaining()))
        if broker is None:
            raw.connect((str(ip), 443))
        raw.settimeout(min(10,remaining()))
        with ctx.wrap_socket(raw, server_hostname=host) as tls:
            tls.settimeout(min(12,remaining()))
            tls.sendall(('GET ' + path + ' HTTP/1.1\r\nHost: ' + host +
                         '\r\nAccept-Encoding: identity\r\nConnection: close\r\n\r\n').encode('ascii'))
            with http.client.HTTPResponse(tls) as response:
                response.begin()
                if response.status != 200 or response.getheader('Content-Encoding', 'identity').lower() != 'identity':
                    return b''
                size = response.getheader('Content-Length')
                if size is not None and (not re.fullmatch('[0-9]{1,8}', size) or int(size) > limit or response.chunked):
                    return b''
                result = bytearray()
                while len(result) <= limit:
                    tls.settimeout(min(12,remaining()))
                    block = response.read1(min(65536, limit+1-len(result)))
                    if not block:
                        if size is not None and int(size) != len(result):
                            return b''
                        return bytes(result)
                    result.extend(block)
    return b''


@dataclass(repr=False)
class _Resource:
    kind: str
    source: bytes | str
    mime: str
    count: int = 0
    pending: threading.Event | None = None
    retry: float = 0


def _token(value):
    if type(value) is str and len(value) <= 70:
        token = value.removeprefix('/clip/')
        if re.fullmatch('[0-9a-f]{64}', token):
            return token
    return ''


class ClipStore:
    """Tokens belong to messages. Distinct messages may share a single resource."""
    def __init__(self, *, ttl=1800, max_bytes=72*_MIB, max_items=256):
        self._ttl = ttl
        self._max_bytes = max_bytes
        self._max_items = max_items
        self._lock = threading.Lock()
        self._entries = OrderedDict()
        self._resources = {}
        self._size = 0
        self._expiry = None

    def _delete(self, token):
        entry = self._entries.pop(token, None)
        if entry:
            _, key, _ = entry
            clip = self._resources[key]
            clip.count -= 1
            if not clip.count:
                self._size -= len(clip.source)
                del self._resources[key]

    def _trim(self):
        now = time.monotonic()
        for token, (_, _, expires) in list(self._entries.items()):
            if now >= expires:
                self._delete(token)
        while self._entries and (len(self._entries) > self._max_items or self._size > self._max_bytes):
            self._delete(next(iter(self._entries)))
        if self._entries and self._expiry is None:
            # Ensure even an idle workbench discards signed links and media.
            ref = weakref.ref(self)
            def sweep():
                store = ref()
                if store is not None:
                    with store._lock:
                        if store._expiry is timer:
                            store._expiry = None
                            store._trim()
            timer = threading.Timer(max(.01, min(x[2] for x in self._entries.values()) - now), sweep)
            timer.daemon = True
            try:
                timer.start()
                self._expiry = timer
            except RuntimeError:
                self._entries.clear()
                self._resources.clear()
                self._size = 0

    def add(self, kind, data, message=None):
        if type(kind) is not str or kind not in _LIMIT:
            return ''
        source = _source(kind, data)
        if not source or len(source[0]) > self._max_bytes:
            return ''
        value, mime = source
        key = kind, hashlib.sha256(value if mime else value.encode('ascii')).digest()
        with self._lock:
            self._trim()
            for token, (owner, existing, _) in self._entries.items():
                if message == owner and key == existing:
                    return '/clip/' + token
            if key not in self._resources:
                self._resources[key] = _Resource(kind, value, mime)
                self._size += len(value)
            self._resources[key].count += 1
            token = secrets.token_hex(32)
            self._entries[token] = message, key, time.monotonic()+self._ttl
            self._trim()
            return '/clip/' + token if token in self._entries else ''

    def present(self, token):
        with self._lock:
            value=self._entries.get(_token(token))
            return bool(value and value[2]>time.monotonic())

    def remove(self, token):
        with self._lock:
            self._delete(_token(token))

    def drop(self, message):
        with self._lock:
            for token, (owner, _, _) in list(self._entries.items()):
                if owner == message:
                    self._delete(token)

    def clear(self):
        with self._lock:
            if self._expiry:
                self._expiry.cancel()
                self._expiry = None
            self._entries.clear()
            self._resources.clear()
            self._size = 0

    def _load(self, token, key, clip, pending, deadline):
        def active():
            with self._lock:
                entry = self._entries.get(token)
                return bool(entry and min(deadline, entry[2]) > time.monotonic() and self._resources.get(key) is clip)

        try:
            data = _fetch(clip.source, min(_LIMIT[clip.kind], self._max_bytes), active)
            mime = _mime(clip.kind, data)
            with self._lock:
                self._trim()
                if mime and time.monotonic() < deadline and token in self._entries and self._resources.get(key) is clip:
                    self._size += len(data)-len(clip.source)
                    clip.source, clip.mime = data, mime
                    self._entries.move_to_end(token)
                    self._trim()
        except Exception:
            # Never log signed targets or remote error bodies.
            pass
        finally:
            with self._lock:
                clip.pending = None
                clip.retry = time.monotonic()+3
                pending.set()
            _WORKERS.release()

    def get(self, token):
        token = _token(token)
        if not token:
            return None
        with self._lock:
            self._trim()
            if token not in self._entries:
                return None
            self._entries.move_to_end(token)
            _, key, _ = self._entries[token]
            clip = self._resources[key]
            if clip.mime:
                return clip.source, clip.mime
            if clip.pending is None:
                if clip.retry > time.monotonic() or not _WORKERS.acquire(blocking=False):
                    return None
                clip.pending = threading.Event()
                try:
                    args = (token, key, clip, clip.pending, time.monotonic()+_DEADLINE)
                    threading.Thread(target=self._load, args=args, daemon=True).start()
                except RuntimeError:
                    _WORKERS.release()
                    clip.pending = None
                    return None
            pending = clip.pending
        if not pending.wait(_DEADLINE):
            return None
        with self._lock:
            self._trim()
            if token in self._entries and clip.mime and self._resources.get(key) is clip:
                return clip.source, clip.mime
            return None
