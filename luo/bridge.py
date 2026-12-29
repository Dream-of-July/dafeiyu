"""Loopback OneBot 11 handshake, bounded frame reader and group event validation."""
from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import socket
import time

LIMIT = 512 * 1024
MAX_PENDING = 16
DISCARD_LIMIT = 64 * 1024 * 1024
_WS_GUID = '258EAFA5-E914-47DA-95CA-C5AB0DC85B11'


def _account(x):
    if type(x) not in (int, str) or not re.fullmatch('[1-9][0-9]{0,19}', str(x)):
        raise ValueError('account')
    return str(x)


def _scope(bot, rooms):
    if not isinstance(rooms, (list, tuple, set, frozenset)) or not rooms:
        raise ValueError('rooms')
    return _account(bot), frozenset(_account(r) for r in rooms)


def _token(token, *, optional=False):
    if not (optional and token == '') and (
        not isinstance(token, str) or not re.fullmatch('[!-~]{1,4096}', token)
    ):
        raise ValueError('credential')
    return token


def parse_url(url):
    """Only a numeric IPv4 loopback. No redirects, DNS, query keys or headers."""
    m = re.fullmatch(r'ws://127\.0\.0\.1:([1-9][0-9]{0,4})(/[a-zA-Z0-9_./~-]{0,160})?',
                     url if isinstance(url, str) else '')
    if not m or int(m[1]) > 65535 or '..' in url or (m[2] or '').startswith('//'):
        raise ValueError('url')
    return int(m[1]), m[2] or '/'


def validate(url, access_token, bot, rooms):
    parse_url(url)
    _token(access_token, optional=True)
    _scope(bot, rooms)


def _encode(event):
    return json.dumps(event, ensure_ascii=False, allow_nan=False,
                      separators=(',', ':')).encode('utf-8')


def bot_mark(raw, sender):
    return raw.get('_bot') is True or any(
        any(source.get(k) not in (None, False, 0, '0') for k in ('is_bot', 'is_robot'))
        or any(str(source.get(k,'')).casefold() in ('bot', 'robot') for k in ('role', 'type', 'user_type', 'sender_type'))
        for source in (raw, sender))


def invalid_sender(packet, sender, *, history=False):
    flags = ('is_self', 'is_system')
    if not history:
        flags += ('is_history', 'is_offline', 'is_replay', 'is_sync')
    return any(
        any(source.get(k) not in (None, False, 0, '0') for k in flags)
        or any(str(source.get(k,'')).casefold() in ('system','service','anonymous')
               for k in ('sender_type','role','type','user_type'))
        for source in (packet, sender))


def normalize(raw, bot, rooms):
    """Return an event-scoped envelope or None. Retain ordered segment arrays."""
    if (not isinstance(raw, dict) or raw.get('post_type') != 'message'
            or raw.get('message_type') != 'group' or 'echo' in raw
            or raw.get('sub_type') not in (None, 'normal')
            or raw.get('anonymous') is not None or 'action' in raw or 'retcode' in raw):
        return None
    try:
        own, allowed = _scope(bot, rooms)
        room = _account(raw.get('group_id'))
        sender = raw.get('sender', {})
        if not isinstance(sender, dict) or invalid_sender(raw,sender):
            return None
        uid = _account(raw.get('user_id', sender.get('user_id')))
        if (room not in allowed or own != _account(raw.get('self_id')) or own == uid
                or ('user_id' in sender and _account(sender['user_id']) != uid)):
            return None
        mid = raw.get('message_id')
        if type(mid) not in (str, int) or not re.fullmatch(r'[A-Za-z0-9_.-]{1,96}', str(mid)):
            return None
        body = raw.get('message', raw.get('raw_message'))
        if not isinstance(body, (list, str)) or not body:
            return None
        out = dict(post_type=raw['post_type'], message_type='group', self_id=own,
                   group_id=room, user_id=uid, message_id=str(mid), message=body)
        out['_bot'] = bot_mark(raw,sender)
        display = sender.get('card') or sender.get('nickname')
        if isinstance(display, str) and display.strip():
            out['_display'] = display[:80]
        role = sender.get('role') or raw.get('_role')
        if role in ('owner', 'admin', 'member'):
            out['_role'] = role
        if type(raw.get('time')) is int and 0 < raw['time'] <= 2**40:
            out['time'] = raw['time']
        return out if len(_encode(out)) <= LIMIT else None
    except (ValueError, TypeError, RecursionError):
        return None


def _json(data):
    def unique(pairs):
        result = {}
        for k, v in pairs:
            if k in result:
                raise ValueError('duplicate field')
            result[k] = v
        return result
    try:
        value = json.loads(data.decode('utf-8'), object_pairs_hook=unique)
        if b'\\ud' in data.lower():
            # Half an emoji in a name or card cannot be stored or sent on. A whole one stays as it is.
            value = json.loads(json.dumps(value, ensure_ascii=False).encode('utf-8', 'replace'))
        return value
    except (ValueError, RecursionError):
        return None


class BridgeError(Exception):
    """Only fixed codes leave the transport boundary."""


class _Read:
    def __init__(self, sock, stop):
        self.sock = sock
        self.stop = stop
        self.buffer = bytearray()

    def take(self, count, deadline=None):
        while len(self.buffer) < count:
            if self.stop.is_set():
                raise InterruptedError
            if deadline is not None and time.monotonic() > deadline:
                raise TimeoutError
            try:
                part = self.sock.recv(16384)
            except socket.timeout:
                continue
            if not part:
                raise EOFError
            self.buffer.extend(part)
        value = bytes(self.buffer[:count])
        del self.buffer[:count]
        return value


def _handshake(reader, port, path, access_token):
    key = base64.b64encode(os.urandom(16)).decode('ascii')
    req = [f'GET {path} HTTP/1.1', f'Host: 127.0.0.1:{port}', 'Upgrade: websocket',
           'Connection: Upgrade', 'Sec-WebSocket-Key: ' + key, 'Sec-WebSocket-Version: 13']
    if access_token:
        req.append('Authorization: Bearer ' + access_token)
    reader.sock.sendall(('\r\n'.join(req)+'\r\n\r\n').encode('ascii'))
    header = bytearray()
    deadline = time.monotonic()+5
    while not header.endswith(b'\r\n\r\n'):
        header.extend(reader.take(1, deadline))
        if len(header) > 16384:
            raise BridgeError('invalid_handshake')
    lines = header.decode('latin-1').split('\r\n')
    status = lines[0].split()[:2]
    if status[-1:] in (['401'], ['403']):
        raise BridgeError('unauthorized')
    values = {}
    for line in lines[1:-2]:
        name, sep, val = line.partition(':')
        if not sep or name.lower() in values:
            raise BridgeError('invalid_handshake')
        values[name.lower()] = val.strip()
    # Standard RFC 6455 Upgrade proof. No extensions were offered.
    accept = base64.b64encode(hashlib.sha1((key + _WS_GUID).encode()).digest()).decode()
    if (status != ['HTTP/1.1', '101'] or values.get('upgrade','').lower() != 'websocket'
            or 'upgrade' not in [t.strip().lower() for t in values.get('connection','').split(',')]
            or values.get('sec-websocket-accept') != accept
            or 'sec-websocket-extensions' in values or 'sec-websocket-protocol' in values):
        raise BridgeError('invalid_handshake')


def _control(sock, opcode, payload):
    if opcode not in (8, 10) or len(payload) > 125:
        raise ValueError('control')
    mask = os.urandom(4)
    data = bytes(x ^ mask[i % 4] for i, x in enumerate(payload))
    sock.sendall(bytes((0x80 | opcode, 0x80 | len(data))) + mask + data)


def _events(reader, *, envelope_limit=LIMIT):
    partial = bytearray()
    open_frame = skipping = False
    while not reader.stop.is_set():
        a, b = reader.take(2)
        op, final = a & 15, bool(a & 128)
        size = b & 127
        if a & 112 or b & 128 or op not in (0, 1, 2, 8, 9, 10) or (op >= 8 and (not final or size > 125)):
            raise BridgeError('invalid_frame')
        if size == 126:
            size = int.from_bytes(reader.take(2), 'big')
            if size < 126:
                raise BridgeError('invalid_frame')
        elif size == 127:
            size = int.from_bytes(reader.take(8), 'big')
            if size < 65536 or size >= 2**63:
                raise BridgeError('invalid_frame')
        if op >= 8:
            payload = reader.take(size)
            if op == 8:
                _control(reader.sock, 8, b'')
                return
            if op == 9:
                _control(reader.sock, 10, payload)
            continue
        if open_frame != (op == 0):
            raise BridgeError('invalid_frame')
        open_frame = not final
        if skipping or size > envelope_limit - len(partial):
            # Lose this one message, not the connection and everything else in flight.
            skipped = (skipped if skipping else len(partial)) + size
            if skipped > DISCARD_LIMIT:
                raise BridgeError('overflow')
            partial.clear()
            while size:
                size -= len(reader.take(min(size,65536)))
            skipping = not final
            continue
        partial.extend(reader.take(size))
        if final:
            value = _json(partial)
            oversized = len(partial)>LIMIT
            partial.clear()
            # The higher ceiling is solely for inline get_image receipts.
            if oversized and (not isinstance(value,dict) or 'echo' not in value
                              or 'post_type' in value or 'message_type' in value):
                continue
            yield value
