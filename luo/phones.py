"""Opt-in IPv4 workbench access. Only the local console can trust a network."""
import base64
import hashlib
import hmac
import io
import ipaddress
import json
import os
from pathlib import Path
import re
import secrets
import socket
import socketserver
import stat
import subprocess
import threading
import time

from .studio import Handler, Problem, atomic, check, raw

_ENV = {'PATH': '/usr/bin:/bin:/usr/sbin:/sbin', 'LC_ALL': 'C'}
_PRIVATE = tuple(map(ipaddress.ip_network, ('10.0.0.0/8', '172.16.0.0/12', '192.168.0.0/16')))
_LIMIT = 10
_LIFETIME = 90 * 86400
_NAMES = ('iPhone', 'iPad', '安卓手机', '浏览器')
_EXPIRED = '这个码过期了，请在 Mac 上换一个'
_FULL = '最多配对 10 台，请先移除一台'
_MAC_ONLY = '这一步要在 Mac 上操作'
_READ_TIMEOUT = 12
_REQUEST_TIMEOUT = 20
_PER_PEER = 12  # A browser opens six. One device cannot take every place.
_POLL = 10


def _run(*args, data=b'', seconds=3):
    return subprocess.run(args, input=data, capture_output=True, timeout=seconds, check=True,
                          env=_ENV).stdout.decode('utf8')


_SCUTIL = '/usr/sbin/scutil'
_SERVICE = r'State:/Network/Service/[\w.-]+/IPv4'


def network(*, cancelled=lambda: False, rank=lambda ip, identity: ()):
    """(address, prefix length, identity of the network), or None without a usable one.

    The router's hardware address tells one network from another. macOS hides the neighbour
    table (arp, netstat) from programs without the Local Network permission and answers as if it
    were empty, but the network signature it keeps for itself can be read."""
    try:
        if cancelled():
            return None
        index = _run(_SCUTIL, data=b'show State:/Network/Global/IPv4\nlist State:/Network/Service/[^/]+/IPv4\nquit\n')
        names = re.findall(rf'^\s*subKey \[\d+\] = ({_SERVICE})$', index, re.M)
        primary = re.search(r'^  PrimaryInterface : (\S+)$', index, re.M)
        if not names or cancelled():
            return None
        shown = _run(_SCUTIL, data=''.join(f'show {n}\n' for n in names).encode()+b'quit\n')
        found = []
        for block in re.findall(r'^<dictionary> \{\n(.*?)^\}', shown, re.M | re.S):
            value = lambda key: (re.search(rf'^  {key} : (?:<array> \{{\n    0 : )?(\S+)$', block, re.M) or ('', ''))[1]
            port = value('InterfaceName')
            if not re.fullmatch('en[0-9]+', port):
                continue  # A tunnel is not the Wi-Fi, even when everything is sent through it.
            try:
                ip, gateway = ipaddress.IPv4Address(value('Addresses')), ipaddress.IPv4Address(value('Router'))
                subnet = ipaddress.IPv4Network((ip, value('SubnetMasks')), strict=False)
            except ValueError:
                continue
            if any(ip in block for block in _PRIVATE):
                mac, identity = value('ARPResolvedHardwareAddress').lower(), ''
                if (re.fullmatch('(?:[0-9a-f]{1,2}:){5}[0-9a-f]{1,2}', mac)
                        and value('ARPResolvedIPAddress') == str(gateway)):
                    canonical = ':'.join(part.zfill(2) for part in mac.split(':'))
                    identity = hashlib.sha256(f'{gateway} {canonical}'.encode()).hexdigest()[:32]
                found.append((rank(str(ip), identity), not primary or port != primary[1], int(port[2:]),
                              str(ip), subnet.prefixlen, identity))
        return min(found)[3:] if found else None
    except Exception:
        return None


_QR = r"""
ObjC.import('CoreImage'); ObjC.import('CoreGraphics');
function run() {
    const f = $.CIFilter.filterWithName('CIQRCodeGenerator');
    f.setValueForKey($.NSFileHandle.fileHandleWithStandardInput.readDataToEndOfFile, 'inputMessage');
    f.setValueForKey('M', 'inputCorrectionLevel');
    const image = f.outputImage, n = image.extent.size.width;
    const ctx = $.CIContext.contextWithOptions($({software_renderer:true}));
    const data = $.NSMutableData.dataWithLength(n*n);
    ctx.renderToBitmapRowBytesBoundsFormatColorSpace(image, data.mutableBytes, n,
        image.extent, $.kCIFormatL8, $.CGColorSpaceCreateDeviceGray());
    return ObjC.unwrap(data.base64EncodedStringWithOptions(0));
}
"""


def qr(text):
    try:
        pixels = base64.b64decode(_run('/usr/bin/osascript', '-l', 'JavaScript', '-e', _QR,
                                       data=text.encode('utf8'), seconds=20).strip(), validate=True)
        n = int(len(pixels)**.5)
        if n*n != len(pixels) or not 21 <= n <= 200:
            return []
        bits = pixels.translate(b'1'*128 + b'0'*128).decode('ascii')
        # CoreImage includes a white border. Find it before sending modules to the UI.
        pad = bits.index('1') // n
        width = n - 2*pad
        if not 21 <= width <= 177 or (width-21) % 4:
            return []
        rows = [bits[y*n+pad:(y+1)*n-pad] for y in range(pad, n-pad)]
        finder = ['1111111', '1000001', '1011101', '1011101', '1011101', '1000001', '1111111']
        if [r[-7:] for r in rows[:7]] != finder:
            rows.reverse()
        if ([r[:7] for r in rows[:7]] == [r[:7] for r in rows[-7:]]
                == [r[-7:] for r in rows[:7]] == finder):
            return rows
    except Exception:
        pass
    return []


def _unique(items):
    obj = dict(items)
    check(len(obj) == len(items))
    return obj


def _name(agent):
    if 'iPad' in agent:
        return 'iPad'
    if 'iPhone' in agent:
        return 'iPhone'
    return '安卓手机' if 'Android' in agent else '浏览器'


def _valid_device(d):
    if type(d) is not dict or set(d) != {'id', 'name', 'hash', 'host', 'added', 'seen'}:
        return False
    ip, _, port = d['host'].partition(':')
    return (re.fullmatch('[0-9a-f]{32}', d['id']) and re.fullmatch('[0-9a-f]{64}', d['hash'])
            and d['name'] in _NAMES and str(ipaddress.IPv4Address(ip)) == ip
            and port.isdecimal() and 0 < int(port) <= 65535
            and type(d['added']) is type(d['seen']) is int and 0 <= d['added'] <= d['seen'])


class Phones:
    def __init__(self, home, port, *, look=network, clock=time.time):
        self.path = Path(home) / 'phones.json'
        self.port, self.look, self.clock = port, look, clock
        self.lock = threading.Lock()
        self.stop = threading.Event()
        self.monitor = self.listener = self.pairing = None
        self.epoch = 0
        self.key = secrets.token_bytes(32)
        self.on, self.trusted, self.devices = self._load()
        self.written = {d['id']: d['seen'] for d in self.devices}
        self._publish('offline' if self.on else 'off')

    def _load(self):
        try:
            fd = os.open(self.path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            with os.fdopen(fd, 'rb') as f:
                info = os.fstat(fd)
                check(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_uid == os.getuid()
                      and not info.st_mode & 0o077 and info.st_size <= 16384)
                obj = json.loads(f.read(16385), object_pairs_hook=_unique)
            check(set(obj) == {'on', 'network', 'phones'} and type(obj['on']) is bool)
            devices, trusted = obj['phones'], obj['network']
            check(re.fullmatch('[0-9a-f]{32}', trusted) or (not obj['on'] and trusted == ''))
            check(type(devices) is list and len(devices) <= _LIMIT and all(map(_valid_device, devices)))
            for key in ('id', 'hash'):
                check(len({d[key] for d in devices}) == len(devices))
            return obj['on'], trusted, devices
        except Exception:
            return False, '', []

    def _save(self, on, trusted, devices):
        check(not self.path.is_symlink(), '数据路径无效')
        records = []
        for d in devices:
            last = self.written.get(d['id'], d['seen'])
            records.append(dict(d, seen=d['seen'] if d['seen']-last >= 600 else last))
        atomic(self.path, raw(dict(on=on, network=trusted, phones=records)))
        self.written = {d['id']: d['seen'] for d in records}
        self.on, self.trusted, self.devices = on, trusted, devices
        self._publish(self.state)

    def _publish(self, state):
        self.state = state
        # Studio.state may hold its own mutex. It never waits for I/O or the phone lock.
        self._summary = dict(on=self.on, state=state, count=sum(not self._stale(d) for d in self.devices))

    def summary(self):
        return self._summary.copy()

    def start(self, app):
        self.app = app
        self.monitor = threading.Thread(target=self._watch, daemon=True)
        self.monitor.start()

    def _watch(self):
        probe = None
        while not self.stop.is_set():
            # The monitor can stop even while an OS tool is timing out. Only one
            # observation may be outstanding, and it cannot reopen a closed server.
            if self.on and (not probe or not probe.is_alive()):
                probe = threading.Thread(target=self.refresh, daemon=True)
                probe.start()
            self.stop.wait(_POLL)

    def _look(self, epoch):
        try:
            if self.look is network:
                return network(cancelled=lambda: self.stop.is_set() or epoch != self.epoch, rank=self._rank)
            return self.look()
        except Exception:
            return None

    def _rank(self, ip, identity):
        """With two connections: the trusted network, there the address phones came in by, then the one in use."""
        listener = self.listener
        here = bool(listener) and listener.server_address[0] == ip
        used = max((d['seen'] for d in self.devices if d['host'].partition(':')[0] == ip), default=0)
        return not (identity == self.trusted if identity else here), -used, not here

    def refresh(self):
        with self.lock:
            if not self.on or self.stop.is_set():
                return
            epoch = self.epoch
        observed = self._look(epoch) or self._look(epoch)  # The tool may have been slow just once.
        with self.lock:
            if epoch == self.epoch and not self.stop.is_set():
                self._apply(observed)

    def _disconnect(self):
        self.pairing = None
        if self.listener:
            self.listener.close()
            self.listener = None

    def _apply(self, observed):
        if not self.on or not observed:
            self._disconnect()
            self._publish('offline' if self.on else 'off')
            return
        ip, prefix, identity = observed
        same = self.listener and self.listener.server_address[0] == ip
        if same and (not identity or identity == self.trusted):
            self.listener.subnet = ipaddress.IPv4Network((ip, prefix), strict=False)
            return
        self._disconnect()
        if not identity or identity != self.trusted:
            self._publish('away' if identity else 'offline')
            return
        try:
            server = _Listener((ip, self.port), self, prefix)
            server.start()
        except (OSError, OverflowError, RuntimeError, ValueError, Problem):
            self._publish('busy')
            return
        self.listener = server
        self._publish('open')

    def close(self):
        self.stop.set()
        with self.lock:
            self._disconnect()
            self._publish('off')
        if self.monitor:
            self.monitor.join(.3)

    @property
    def host(self):
        return self.listener.host if self.listener else ''

    def _stale(self, d):
        # Without a listener there is no address to compare: the old one works again once it is back.
        host = self.host
        return bool(host and d['host'] != host) or self.clock()-d['seen'] >= _LIFETIME

    def _current_pairing(self):
        if self.pairing and self.clock() >= self.pairing['expires']:
            self.pairing = None
        return self.pairing

    def _mac_state(self):
        host = self.host
        devices = [dict(id=d['id'], name=d['name'], added=d['added'], seen=d['seen'],
                        stale=self._stale(d)) for d in reversed(self.devices)]
        pair = self._current_pairing()
        return dict(viewer='mac', on=self.on, state=self.state, address='http://'+host if host else '',
                    limit=_LIMIT, phones=devices, pairing=None if not pair else dict(
                        expires=pair['expires'], url=pair['url'], code=pair['code'],
                        codeDead=pair['misses'] >= 5, qr=pair['qr']))

    def mac(self, route, p):
        check(type(p) is dict)
        if route == 'phone-switch':
            check(type(p.get('on')) is bool)
            with self.lock:
                epoch = self.epoch
            observed = self._look(epoch) if p['on'] else None
        with self.lock:
            check(not self.stop.is_set(), '服务已关闭', 409)
            if route == 'phone-switch':
                if p['on']:
                    check(epoch == self.epoch, '设置已被更新，请刷新后再改。', 409)
                    self.epoch += 1
                    if not observed or not observed[2]:
                        self._apply(observed)
                        raise Problem('还没认出现在这个 WiFi，过几秒再试一次' if observed else '这台 Mac 现在没有连上 WiFi', 409)
                    if self.on and observed[2] != self.trusted:
                        self._disconnect()
                        self._publish('away')
                    self._save(True, observed[2], self.devices)
                    self._apply(observed)
                else:
                    # Revocation is immediate even if persistence then fails.
                    self.epoch += 1
                    self.on = False
                    self._apply(None)
                    self._save(False, self.trusted, self.devices)
            elif route == 'phone-remove':
                check(type(p.get('id')) is str)
                self._remove(p['id'])
            elif route == 'phone-pair':
                check(self.listener, '手机访问还没有打开', 409)
                check(len(self.devices) < _LIMIT, _FULL, 409)
                url = 'http://'+self.host+'/pair#'+secrets.token_urlsafe(32)
                pair = self.pairing = dict(url=url, code=f'{secrets.randbelow(1000000):06d}',
                                           expires=int(self.clock())+300, misses=0, qr=[])
            if route != 'phone-pair':
                return self._mac_state()
        # CoreImage can be slow. No subprocess runs with either application lock held.
        matrix = qr(url)
        with self.lock:
            if self.pairing is pair:
                pair['qr'] = matrix
            return self._mac_state()

    def _remove(self, ident):
        self.devices = [d for d in self.devices if d['id'] != ident]
        self._publish(self.state)
        self._save(self.on, self.trusted, self.devices)

    def pair(self, listener, p, agent):
        check(type(p) is dict and set(p) in ({'code'}, {'secret'}))
        field, value = next(iter(p.items()))
        check(type(value) is str and (field == 'secret' or re.fullmatch('[0-9]{6}', value)))
        with self.lock:
            pair = self._current_pairing()
            check(pair and self.listener is listener, _EXPIRED, 410)
            if field == 'code':
                check(pair['misses'] < 5, '试错太多次了，请在 Mac 上换一个码', 429)
                expected = pair['code']
            else:
                expected = pair['url'].partition('#')[2]
            if not hmac.compare_digest(value.encode(), expected.encode()):
                if field == 'code':
                    pair['misses'] += 1
                raise Problem('码不对，请再看一眼', 403)
            check(len(self.devices) < _LIMIT, _FULL, 409)
            now, cookie = int(self.clock()), secrets.token_urlsafe(32)
            device = dict(id=secrets.token_hex(16), name=_name(agent), host=listener.host,
                          hash=hashlib.sha256(cookie.encode()).hexdigest(), added=now, seen=now)
            self._save(True, self.trusted, self.devices + [device])
            self.pairing = None
            return cookie

    def authenticate(self, listener, cookie):
        if not re.fullmatch('[a-zA-Z0-9_-]{43}', cookie):
            return None
        digest = hashlib.sha256(cookie.encode()).hexdigest()
        with self.lock:
            if self.listener is not listener or self.stop.is_set():
                return None
            now = int(self.clock())
            for d in self.devices:
                if (hmac.compare_digest(d['hash'], digest) and d['host'] == listener.host
                        and now-d['seen'] < _LIFETIME):
                    d['seen'] = max(now, d['seen'])
                    if d['seen']-self.written[d['id']] >= 600:
                        try:
                            self._save(self.on, self.trusted, self.devices)
                        except (OSError, Problem):
                            self.written[d['id']] = d['seen']  # Not worth refusing the phone. Again in 10 minutes.
                    return d.copy()
        return None

    def csrf(self, device):
        return hmac.digest(self.key, device['id'].encode(), 'sha256').hex()

    def leave(self, device):
        with self.lock:
            self._remove(device['id'])


# Deliberately exhaustive. New Studio actions remain Mac-only until reviewed.
ALLOWED = frozenset("""
    album amend bio-run bio-stop browse browse-refresh browse-toggle card controls
    cooldown-clear diary-clear failures-seen forget govern inbox learn lookup-check
    media-pause member member-prefs mode model-options online-override pause people
    private private-switch reconnect release-mute retire review-sticker search-history
    settings state usage-history
    forge-bonus forge-cancel forge-compile forge-config forge-design forge-detail
    forge-discover forge-docs forge-example forge-extend forge-grant forge-mend
    forge-now forge-poke-mode forge-qq forge-qq-confirm forge-qq-revoke forge-request
    forge-retest forge-revert forge-run forge-search
    ws-bonus ws-cancel ws-dev-config ws-file ws-grant ws-incident ws-limits ws-overlay
    ws-patch ws-repair ws-restart ws-retry ws-revert ws-revoke ws-rollback ws-state
    ws-submit ws-update-approve
    phone-state phone-leave
""".split())


class _Listener(socketserver.ThreadingMixIn, socketserver.TCPServer):
    # TCPServer avoids HTTPServer's reverse DNS lookup on the interface address.
    daemon_threads = True
    allow_reuse_address = True
    request_queue_size = 32

    def __init__(self, address, phones, prefix):
        ip = ipaddress.IPv4Address(address[0])
        check(not ip.is_unspecified)
        self.subnet = ipaddress.IPv4Network((ip, prefix), strict=False)
        self.phones, self.studio = phones, phones.app
        self.clients = {}
        self.gate = threading.Lock()
        super().__init__(address, PhoneHandler)
        self.host = '%s:%d' % self.server_address

    def start(self):
        self.worker = threading.Thread(target=self.serve_forever, args=(.05,), daemon=True)
        try:
            self.worker.start()
        except Exception:
            self.server_close()
            raise

    def verify_request(self, request, client_address):
        # Called immediately after accept, before the server creates a handler thread.
        deadline = time.monotonic() + _REQUEST_TIMEOUT
        if ipaddress.IPv4Address(client_address[0]) not in self.subnet:
            return False
        with self.gate:
            peers = [peer for _, peer in self.clients.values()]
            if len(peers) >= 32 or peers.count(client_address[0]) >= _PER_PEER:
                return False
            self.clients[request] = deadline, client_address[0]
            return True

    def close_request(self, request):
        with self.gate:
            self.clients.pop(request, None)
        super().close_request(request)

    def handle_error(self, request, client_address):
        # Never log a request, including its headers, from the network.
        pass

    def close(self):
        self.shutdown()
        self.server_close()
        with self.gate:
            for conn in self.clients:
                try:
                    conn.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
        self.worker.join(.2)


class _Reader(io.RawIOBase):
    """Recompute remaining time for *every* recv, including inside readline()."""
    def __init__(self, conn, deadline):
        self.conn, self.deadline = conn, deadline

    def readable(self):
        return True

    def readinto(self, buf):
        remaining = self.deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError()
        self.conn.settimeout(min(_READ_TIMEOUT, remaining))
        return self.conn.recv_into(buf)


class PhoneHandler(Handler):
    viewer = 'phone'
    timeout = _READ_TIMEOUT
    sensitive = Handler.sensitive + ('Cookie', 'Content-Length', 'Transfer-Encoding')
    public = ('/ui-pair.mjs', '/ui-pair.css', '/ui-face.webp', '/ui-icon.png')
    cookie_header = None

    def setup(self):
        super().setup()
        with self.server.gate:
            deadline, _ = self.server.clients[self.connection]
        self.rfile.close()
        self.rfile = io.BufferedReader(_Reader(self.connection, deadline))

    def version_string(self):
        return 'HTTP'

    def send_error(self, code, message=None, explain=None):
        # BaseHTTPRequestHandler's error pages normally expose server information.
        self.send({'error': '请重新配对'}, code=401)

    def end_headers(self):
        if self.cookie_header:
            self.send_header('Set-Cookie', self.cookie_header)
        super().end_headers()

    def _host(self):
        return self.server.host

    def _csrf(self):
        return self.server.phones.csrf(self.device)

    def _redirect(self, path):
        self.send_response(303)
        self.send_header('Location', path)
        self.send_header('Cache-Control', 'no-store')
        self.send_header('Content-Length', '0')
        self.end_headers()

    def _set_cookie(self, value):
        age = _LIFETIME if value else 0
        self.cookie_header = f'aluo_phone={value}; HttpOnly; SameSite=Strict; Path=/; Max-Age={age}'

    def handle_route(self, post):
        self._origin()
        if post or 'Origin' in self.headers:
            check(self.headers.get('Origin') == 'http://'+self._host(), '非法来源', 403)
        check('Transfer-Encoding' not in self.headers, '需要明确的长度')
        cookies = [item.strip().partition('=') for item in self.headers.get('Cookie', '').split(';')]
        values = [v for k, _, v in cookies if k.strip() == 'aluo_phone']
        self.cookie = values[0] if len(values) == 1 else ''
        phones = self.server.phones
        self.device = phones.authenticate(self.server, self.cookie)
        if not post and self.path == '/pair':
            if self.device:
                return self._redirect('/')
            return self._asset('pair.html', 'text/html')
        if not self.device:
            if post and self.path == '/pair':
                p = self._json(512, object_pairs_hook=_unique)
                self._set_cookie(phones.pair(self.server, p, self.headers.get('User-Agent', '')))
                return self.send({'ok': True})
            if not post and self.path == '/':
                return self._redirect('/pair')
            check(not post and self.path in self.public, '请重新配对', 401)
        if self.path in ('/health', '/subscription-return'):
            raise Problem('没有这个页面', 404)
        if post:
            check(self.path.startswith('/api/') and self.path[5:] in ALLOWED, _MAC_ONLY, 403)
        elif self.path == '/':
            self._set_cookie(self.cookie)
        return super().handle_route(post)

    def _still(self):
        # Studio's mutex is held here: only read, never wait for the phone lock.
        m = self.server.phones
        check(m.on and m.listener is self.server and any(d['id'] == self.device['id'] for d in m.devices),
              '请重新配对', 401)

    def _action(self, route, p):
        # A user can remove the device while the request body is still arriving.
        phones = self.server.phones
        d = phones.authenticate(self.server, self.cookie)
        check(d, '请重新配对', 401)
        check(type(p) is dict)
        if route == 'phone-state':
            return dict(viewer='phone', name=d['name'], added=d['added'], address='http://'+self._host())
        if route == 'phone-leave':
            phones.leave(d)
            self._set_cookie('')
            return {'ok': True}
        if route == 'ws-update-approve':
            check(p.get('allow') is False, _MAC_ONLY, 403)
        if route == 'ws-submit':
            p = dict(p, viewer='phone')
        if route == 'controls':
            check('credentials' not in p or p['credentials'] == {}, _MAC_ONLY, 403)
        return super()._action(route, p)
