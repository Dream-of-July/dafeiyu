"""Only loopback, fake network observations and temporary workbench data."""
import ast
from http.client import HTTPConnection, HTTPException
import hashlib
import inspect
import json
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import textwrap
import threading
import time
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch

from private_permissions import assert_private_file
from luo import phones, studio


def routes():
    found = set()
    for method in (studio.Studio.action, studio.Studio._workshop_action):
        tree = ast.parse(textwrap.dedent(inspect.getsource(method)))
        parents = {child: n for n in ast.walk(tree) for child in ast.iter_child_nodes(n)}
        for var in ast.walk(tree):
            if not isinstance(var, ast.Name) or var.id != 'route':
                continue
            node = parents[var]
            if isinstance(node, ast.Compare) and node.left is var and len(node.ops) == 1:
                value = ast.literal_eval(node.comparators[0])
                if isinstance(node.ops[0], ast.Eq):
                    found.add(value)
                    continue
                if isinstance(node.ops[0], ast.In):
                    found.update(value)
                    continue
            if isinstance(node, ast.Call) and ast.unparse(node.func) in ('self._workshop_action', 'self.characters.action'):
                continue
            if isinstance(node, ast.Attribute) and ast.unparse(parents[node]) in (
                    "route.startswith('ws-')", "route.startswith('forge-')", "route.startswith('browse')"):
                continue
            raise AssertionError('Review new route dispatch before allowing phones: '+ast.unparse(node))
    return found


class Lifecycle(unittest.TestCase):
    def test_start_off(self):
        with tempfile.TemporaryDirectory() as home, studio.start(home, 0) as server:
            app = server.studio
            try:
                self.assertEqual(app.state('')['phones'], dict(on=False, state='off', count=0))
                self.assertNotIn('phones', app.health())
                self.assertEqual(app.phones.port, 0)
            finally:
                app.shutdown()

    def test_bound_port_state_and_fast_shutdown(self):
        with tempfile.TemporaryDirectory() as home, studio.start(home, 0) as server:
            app = server.studio
            self.addCleanup(app.shutdown)
            manager = app.phones
            manager.look = Mock(return_value=LAN)
            manager.mac('phone-switch', {'on': True})
            with patch.object(manager, 'lock', Forbidden()):
                self.assertEqual(app.state('')['phones'], dict(on=True, state='open', count=0))
            self.assertEqual(manager.look.call_count, 1)
            listener = manager.listener
            with socket.create_connection(listener.server_address, timeout=2) as idle:
                eventually(lambda: len(listener.clients) == 1)
                start = time.monotonic()
                app.shutdown()
                self.assertLess(time.monotonic()-start, 1)
                self.assertFalse(manager.monitor.is_alive() or listener.worker.is_alive())
                self.assertEqual(idle.recv(1), b'')

    def test_phone_failure_does_not_prevent_start_and_port_offset(self):
        with tempfile.TemporaryDirectory() as home, socket.socket() as sock:
            sock.bind(('127.0.0.1', 0))
            port = sock.getsockname()[1]
            sock.close()
            with patch.object(phones, 'Phones', side_effect=OSError) as create, studio.start(home, port) as srv:
                try:
                    create.assert_called_once_with(home, port+3)
                    self.assertNotIn('phones', srv.studio.health())
                    self.assertEqual(srv.studio.state('')['phones'], dict(on=False, state='off', count=0))
                finally:
                    srv.studio.shutdown()

    def test_workbench_page_and_real_state_over_loopback(self):
        with tempfile.TemporaryDirectory() as home, studio.start(home, 0) as server:
            manager = server.studio.phones
            manager.look = lambda: LAN
            try:
                manager.mac('phone-switch', {'on': True})
                with patch.object(phones, 'qr', return_value=[]):
                    code = manager.mac('phone-pair', {})['pairing']['code']
                conn = HTTPConnection(*manager.listener.server_address, timeout=3)
                self.addCleanup(conn.close)
                headers = {'Origin': 'http://'+manager.host, 'Content-Type': 'application/json'}
                conn.request('POST', '/pair', studio.raw({'code': code}), headers)
                response = conn.getresponse()
                self.assertEqual(response.status, 200)
                headers['Cookie'] = response.getheader('Set-Cookie').split(';')[0]
                response.read()
                conn.request('GET', '/', headers=headers)
                response = conn.getresponse()
                self.assertEqual(response.status, 200)
                page = response.read()
                csrf = manager.csrf(manager.devices[0])
                self.assertTrue(csrf.encode() in page and server.studio.csrf.encode() not in page)
                headers['X-ALuo'] = csrf
                conn.request('POST', '/api/state', b'{}', headers)
                response = conn.getresponse()
                self.assertEqual(response.status, 200)
                self.assertEqual(json.loads(response.read())['phones'], dict(on=True, state='open', count=1))
            finally:
                server.studio.shutdown()


_DECODE = r"""
ObjC.import('CoreImage'); ObjC.import('CoreGraphics');
function run() {
    const data = $.NSFileHandle.fileHandleWithStandardInput.readDataToEndOfFile;
    const w = Math.sqrt(data.length);
    const image = $.CIImage.imageWithBitmapDataBytesPerRowSizeFormatColorSpace(
        data, w, $.CGSizeMake(w, w), $.kCIFormatL8, $.CGColorSpaceCreateDeviceGray());
    const detector = $.CIDetector.detectorOfTypeContextOptions($.CIDetectorTypeQRCode, $(), $());
    const codes = detector.featuresInImage(image);
    return codes.count ? ObjC.unwrap(codes.objectAtIndex(0).messageString) : '';
}
"""

_QR_TEXT = 'http://192.168.10.6:12345/pair#' + 'fixture_' * 12
# Fingerprints of the complete images checked by Core Image in the ordinary
# macOS suite, including the quiet zone, format and error-correction modules.
_QR_IMAGES = {
    14: 'c23a4f6cafc51e79be3fc1d9e5ef7b53f088e1799eec9c51b6a989c676f80e93',
    26: '92ffe6f3562207c088b48ffaa67a706880e4c1a642f321110a2a6050605b1a3c',
    42: 'ebae70d70ff60c8f0b4969343111bf35874c5f941e12a2e4bd4e8e2c07a7fe17',
    62: '17a3e019a2cc4bcc9a00f5be7f3ffd24506ce28d0e9c5eede65f14f242a0558d',
    84: 'f915e5c7803a1bcfe1468ccc4ded7d601cfc52fa9b586c323192fbf55db375ba',
    106: '849b2fd45c01d64cb0d98345260aca21a95d3af0c87ca1582e690625260674fc',
}


class Code(unittest.TestCase):
    def test_drawn_without_any_other_program(self):
        with patch.object(subprocess, 'run', side_effect=AssertionError):
            self.assertEqual([len(phones.qr('x'*n)) for n in (0, 14, 15, 26, 42, 62, 84, 106, 107)], [21, 21, 25, 25, 29, 33, 37, 41, 0])

    @unittest.skipUnless(sys.platform == 'darwin', 'Decodes the pairing code with the macOS image tool')
    def test_macos_reads_every_size(self):
        for n in _QR_IMAGES:
            with self.subTest(length=n):
                text = _QR_TEXT[:n]
                pixels, decoded = self.reference_image(text)
                if not studio.fenced():
                    decoded = phones._run('/usr/bin/osascript', '-l', 'JavaScript', '-e', _DECODE,
                                          data=pixels, seconds=20).strip()
                self.assertEqual(decoded, text)

    def test_images_match_the_decoded_references(self):
        for n in _QR_IMAGES:
            with self.subTest(length=n):
                self.assertEqual(self.reference_image(_QR_TEXT[:n])[1], _QR_TEXT[:n])

    def reference_image(self, text):
        matrix = phones.qr(text)
        n = len(matrix)
        self.assertGreaterEqual(n, 21)
        self.assertEqual((n-21) % 4, 0)
        self.assertTrue(all(len(row) == n and set(row) <= {'0', '1'} for row in matrix))
        self.assertTrue(all(row.startswith('1111111') for row in (matrix[0], matrix[-7], matrix[-1])))
        white = '0' * (n+8)
        rows = [white]*4 + ['0000'+row+'0000' for row in matrix] + [white]*4
        pixels = b''.join(b''.join((b'\0' if bit == '1' else b'\xff')*8 for bit in row)*8 for row in rows)
        fingerprint = hashlib.sha256(pixels).hexdigest()
        decoded = {_QR_IMAGES[n]: _QR_TEXT[:n] for n in _QR_IMAGES}.get(fingerprint)
        return pixels, decoded

LAN = ('127.0.0.1', 8, 'a'*32)
OTHER = ('127.0.0.1', 8, 'b'*32)
MAC_ONLY = {'character-delete', 'character-restore', 'ws-hear', 'authorize', 'chat-owner', 'api-profile', 'profile-models', 'profile-test',
            'ws-update-request', 'ws-update-deploy',
            'setup-state', 'setup-connect', 'setup-probe', 'setup-save', 'setup-finish', 'setup-reset'}
NEW = {'phone-state', 'phone-pair', 'phone-remove', 'phone-switch', 'phone-leave'}
REAL_WEB = studio.ROOT/'web'


def service(port, ip, mask='255.255.255.0', router='192.168.1.1', mac='0:2:f:A:4:b'):
    """One answer of `scutil show`, as macOS 27 prints it."""
    arp = f'  ARPResolvedHardwareAddress : {mac}\n  ARPResolvedIPAddress : {router}\n' if mac else ''
    return (f'<dictionary> {{\n{arp}  AdditionalRoutes : <array> {{\n    0 : <dictionary> {{\n      DestinationAddress : {ip}\n'
            f'      SubnetMask : 255.255.255.255\n    }}\n  }}\n  Addresses : <array> {{\n    0 : {ip}\n  }}\n'
            f'  ConfirmedInterfaceName : {port}\n  InterfaceName : {port}\n' + (f'  Router : {router}\n' if router else '') +
            f'  SubnetMasks : <array> {{\n    0 : {mask}\n  }}\n}}\n')


@unittest.skipIf(sys.platform == 'win32', 'Tests the macOS scutil network identity')
class Network(unittest.TestCase):
    def observe(self, *services, primary='utun2', **more):
        index = (f'<dictionary> {{\n  PrimaryInterface : {primary}\n  PrimaryService : S0\n}}\n' +
                 ''.join(f'  subKey [{i}] = State:/Network/Service/S-{i}/IPv4\n' for i in range(len(services))))
        with patch.object(subprocess, 'run', side_effect=[NS(stdout=index.encode()), NS(stdout=''.join(services).encode())]) as run:
            result = phones.network(**more)
        for call in run.call_args_list:
            self.assertEqual(call.args[0], ('/usr/sbin/scutil',))
            self.assertEqual(call.kwargs['timeout'], 3)
            self.assertEqual(set(call.kwargs['env']), {'PATH', 'LC_ALL'})
        self.assertEqual(run.call_args_list[1].kwargs['input'],
                         b''.join(b'show State:/Network/Service/S-%d/IPv4\n' % i for i in range(len(services)))+b'quit\n')
        return result

    def test_address_mask_and_identity_of_the_network(self):
        ip, prefix, identity = self.observe(service('en12', '192.168.1.23'))
        self.assertEqual((ip, prefix), ('192.168.1.23', 24))
        self.assertRegex(identity, '^[0-9a-f]{32}$')
        self.assertEqual(self.observe(service('en0', '10.1.1.2', '255.255.252.0', mac='00:02:0f:0a:04:0b')),
                         ('10.1.1.2', 22, identity))
        self.assertNotEqual(self.observe(service('en0', '192.168.1.23', router='192.168.1.2'))[2], identity)
        self.assertNotEqual(self.observe(service('en0', '192.168.1.23', mac='0:2:f:A:4:c'))[2], identity)
        for unknown in ('', '(incomplete)', '<redacted>'):
            self.assertEqual(self.observe(service('en0', '172.31.0.2', mac=unknown)), ('172.31.0.2', 24, ''))
        for ip in ('0.0.0.0', '127.0.0.1', '172.15.1.2', '172.32.1.2', '192.169.1.2', '100.64.1.1', '169.254.1.1'):
            self.assertIsNone(self.observe(service('en0', ip)))
        self.assertIsNone(self.observe(service('en0', '192.168.1.23', '255.0.255.0')))
        self.assertIsNone(self.observe(service('en0', '192.168.1.23', router='')))

    def test_tunnels_are_not_the_wifi_and_the_main_connection_wins(self):
        wifi, cable, tunnel = service('en0', '192.168.1.23'), service('en7', '192.168.1.24'), service('utun2', '10.0.0.9')
        self.assertIsNone(self.observe(tunnel))
        self.assertIsNone(self.observe(service('en0.1', '10.0.0.9')))
        self.assertEqual(self.observe(tunnel, cable, wifi)[0], '192.168.1.23')
        self.assertEqual(self.observe(wifi, cable, primary='en7')[0], '192.168.1.24')

    def test_a_second_connection_does_not_move_the_phones_address(self):
        wifi, cable = service('en0', '192.168.1.23'), service('en7', '192.168.1.24')
        other = service('en8', '172.20.10.2', router='172.20.10.1')
        trusted = self.observe(wifi)[2]
        with tempfile.TemporaryDirectory() as home:
            manager = phones.Phones(home, 0)
            manager.trusted = trusted
            manager.devices = [dict(host='192.168.1.23:18768', seen=5)]
            choose = lambda *args, **more: self.observe(*args, rank=manager._rank, **more)[0]
            self.assertEqual(choose(cable, wifi, primary='en7'), '192.168.1.23')
            self.assertEqual(choose(other, wifi, primary='en8'), '192.168.1.23')
            self.assertEqual(choose(other, cable, primary='en8'), '192.168.1.24')
            self.assertEqual(choose(other, primary='en8'), '172.20.10.2')
            manager.devices = []
            self.assertEqual(choose(cable, wifi, primary='en7'), '192.168.1.24')

    def test_what_this_mac_says_can_be_read(self):
        # Without a connection there is nothing to read, but the tool and its format are real.
        seen = phones.network()
        if seen is None or 'ARPResolvedHardwareAddress' not in phones._run('/usr/sbin/scutil', data=(
                b'show State:/Network/Service/[^/]+/IPv4 pattern\nquit\n')):
            self.skipTest('not connected')
        self.assertRegex(seen[2], '^[0-9a-f]{32}$', 'the network has no identity: is it hidden from this program?')

    def test_tool_failures(self):
        for exc in (OSError(), subprocess.TimeoutExpired('fixture', 3)):
            with patch.object(subprocess, 'run', side_effect=exc):
                self.assertIsNone(phones.network())
        with patch.object(phones, '_run', return_value='  No such key\n') as run:
            self.assertIsNone(phones.network())
            self.assertEqual(run.call_count, 1)
        with patch.object(phones, '_run', return_value='  subKey [0] = State:/Network/Service/A/IPv4\n') as run:
            self.assertIsNone(phones.network(cancelled=Mock(side_effect=[False, True])))
            self.assertEqual(run.call_count, 1)


class Forbidden:
    def __enter__(self):
        raise AssertionError('unexpected Studio lock')

    def __exit__(self, *args):
        pass


class App:
    mutex = meter_gate = Forbidden()

    @property
    def live(self):
        raise AssertionError('unexpected live access')


def eventually(predicate):
    end = time.monotonic() + 2
    while not predicate():
        if time.monotonic() >= end:
            raise AssertionError('condition did not become true')
        time.sleep(.005)


@unittest.skipIf(sys.platform == 'win32', 'The Windows workbench does not enable phone pairing or LAN access')
class Workbench(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.now = 1000000000
        self.look = Mock(return_value=LAN)
        self.app = App()
        self.app.action = Mock(return_value={'ok': True})
        self.app.csrf = 'mac-fixture'
        self.manager = self.app.phones = phones.Phones(self.home, 0, look=self.look, clock=lambda: self.now)
        self.manager.start(self.app)
        self.addCleanup(self.manager.close)
        self.enterContext(patch.object(phones, 'qr', return_value=['1']))
        self.enterContext(patch.object(studio, 'ROOT', self.home))
        web = self.home/'web'
        web.mkdir()
        for name in ('ui-pair.mjs', 'ui-pair.css', 'ui-face.webp', 'ui-icon.png', 'ui-private.mjs',
                     'pair.html', 'app.js', 'style.css', 'sea.svg'):
            (web/name).write_bytes(name.encode())
        (web/'index.html').write_bytes(b'__VIEWER__ __CSRF__ <!--SEA-->')
        self.local = studio.ThreadingHTTPServer(('127.0.0.1', 0), studio.Handler)
        self.local.studio = self.app
        thread = threading.Thread(target=self.local.serve_forever, args=(.02,), daemon=True)
        thread.start()
        self.addCleanup(self.local.server_close)
        self.addCleanup(self.local.shutdown)
        self.mac_host = '%s:%d' % self.local.server_address
        self.assertEqual(self.mac('phone-state'), dict(viewer='mac', on=False, state='off', address='',
                                                       limit=10, phones=[], pairing=None))
        self.look.assert_not_called()
        opened = self.mac('phone-switch', {'on': True})
        self.assertEqual(opened['state'], 'open')
        self.host = self.manager.host
        self.assertEqual(opened['address'], 'http://'+self.host)
        self.address = self.manager.listener.server_address
        self.assertEqual(self.address[0], LAN[0])

    def request(self, path, status, data=None, *, local=False, host=None, origin=True,
                cookie=None, csrf=None, extra=(), agent='fixture', kind='application/json'):
        address = self.local.server_address if local else self.address
        expected = self.mac_host if local else self.host
        conn = HTTPConnection(*address, timeout=3)
        try:
            conn.putrequest('GET' if data is None else 'POST', path, skip_host=True)
            if host is not False:
                conn.putheader('Host', host if host is not None else expected)
            if origin is True and data is not None:
                conn.putheader('Origin', 'http://'+expected)
            elif type(origin) is str:
                conn.putheader('Origin', origin)
            if cookie is not None:
                conn.putheader('Cookie', cookie)
            if csrf is not None:
                conn.putheader('X-ALuo', csrf)
            if data is not None:
                if type(data) is not bytes:
                    data = studio.raw(data)
                conn.putheader('Content-Length', str(len(data)))
                conn.putheader('Content-Type', kind)
            conn.putheader('User-Agent', agent)
            for key, value in extra:
                conn.putheader(key, value)
            conn.endheaders(data)
            response = conn.getresponse()
            body = response.read()
            self.assertEqual(response.status, status, path)
            if not local:
                self.assertNotRegex(response.getheader('Server', ''), r'Dafeiyu|Python|[0-9]')
            if response.getheader('Content-Type', '').startswith('application/json'):
                body = json.loads(body)
            return response, body
        finally:
            conn.close()

    def mac(self, route, p=None, status=200):
        return self.request('/api/'+route, status, p or {}, local=True, csrf=self.app.csrf)[1]

    def begin(self):
        pair = self.mac('phone-pair')['pairing']
        self.assertEqual(set(pair), {'url', 'code', 'expires', 'codeDead', 'qr'})
        self.assertEqual(pair['expires'], self.now+300)
        self.assertTrue(pair['url'].startswith('http://'+self.host+'/pair#'))
        self.assertTrue(len(pair['url'].split('#')[1]) == 43)
        self.assertTrue(len(pair['code']) == 6 and pair['code'].isdigit())
        self.assertFalse(pair['codeDead'])
        self.assertEqual(pair['qr'], ['1'])
        return pair

    def redeem(self, payload, agent='fixture'):
        resp, body = self.request('/pair', 200, payload, agent=agent)
        self.assertEqual(body, {'ok': True})
        header = resp.getheader('Set-Cookie')
        cookie, attrs = header.split('; ', 1)
        self.assertEqual(attrs, 'HttpOnly; SameSite=Strict; Path=/; Max-Age=7776000')
        self.assertTrue(cookie.startswith('aluo_phone=') and len(cookie.split('=')[1]) == 43)
        return cookie

    def login(self, agent='fixture'):
        cookie = self.redeem({'code': self.begin()['code']}, agent)
        resp, page = self.request('/', 200, cookie=cookie)
        self.assertTrue(resp.getheader('Set-Cookie').startswith(cookie+'; '))
        viewer, csrf, sea = page.decode().split()
        self.assertEqual((viewer, sea), ('phone', 'sea.svg'))
        return dict(cookie=cookie, csrf=csrf)

    def test_unpaired_paths_and_routes_disclose_nothing(self):
        paths = {'/health', '/subscription-return', '/media/'+'a'*64, '/clip/'+'f'*64,
                 '/missing', '/pair/', '/pair?code=fixture', '/ui-private.mjs', '/index.html'}
        paths.update('/'+p.name for p in REAL_WEB.iterdir())
        paths.update('/api/'+r for r in routes() | NEW)
        paths.difference_update(('/ui-pair.mjs', '/ui-pair.css', '/ui-face.webp', '/ui-icon.png'))
        for path in sorted(paths):
            self.assertEqual(self.request(path, 401)[1], {'error': '请重新配对'}, path)
        for path in ['/api/'+r for r in routes() | NEW] + ['/', '/missing', '/health', '/ui-face.webp']:
            self.assertEqual(self.request(path, 401, {})[1], {'error': '请重新配对'}, path)
        self.app.action.assert_not_called()
        self.assertEqual(self.request('/', 303)[0].getheader('Location'), '/pair')
        for path in ('/pair', '/ui-pair.mjs', '/ui-pair.css', '/ui-face.webp', '/ui-icon.png'):
            self.assertEqual(self.request(path, 200)[1], ('pair.html' if path == '/pair' else path[1:]).encode())
        self.assertEqual(self.request('/ui-icon.png', 200)[0].getheader('Content-Type'), 'image/png')
        self.assertEqual(self.request('/pair', 410, {'code': '123456'})[1],
                         {'error': '配对码已过期，请在 Mac 上更新'})

    def test_host_origin_duplicates_and_mac_isolation(self):
        auth = self.login()
        for bad in (False, self.mac_host, 'localhost', self.host+'.', self.host+'@localhost', self.host+', '+self.host):
            self.request('/', 403, host=bad, **auth)
        for bad in ('', 'null', 'http://'+self.mac_host, 'http://'+self.host+'/', 'https://'+self.host):
            self.request('/pair', 403, origin=bad)
            self.request('/api/phone-state', 403, {}, origin=bad, **auth)
        self.request('/pair', 403, {'code': '123456'}, origin=False)
        self.request('/api/phone-state', 403, {}, origin=False, **auth)
        self.request('/api/phone-state', 403, {}, extra=[('Sec-Fetch-Site', 'cross-site')], **auth)
        for name in ('Host', 'Origin', 'X-ALuo', 'Cookie', 'Content-Type', 'Content-Length',
                     'Sec-Fetch-Site', 'Authorization'):
            extra = [(name, 'none')] * (2 if name in ('Sec-Fetch-Site', 'Authorization') else 1)
            self.request('/api/phone-state', 403, {}, extra=extra, **auth)
        self.request('/api/phone-state', 401, {}, cookie=auth['cookie']+'; '+auth['cookie'], csrf=auth['csrf'])
        self.request('/api/phone-state', 401, {}, cookie='aluo_phone='+'x'*43)
        self.request('/api/phone-state', 403, {}, cookie=auth['cookie'], csrf=self.app.csrf)
        self.request('/api/phone-state', 403, {}, cookie=auth['cookie'])
        self.request('/', 403, local=True, host=self.host)
        self.request('/api/phone-state', 403, {}, local=True, **auth)
        self.assertEqual(self.request('/', 200, local=True)[1], b'mac mac-fixture sea.svg')

    def test_pairing_expiration_replacement_and_single_use(self):
        old = self.begin()['url'].split('#')[1]
        current = self.begin()
        self.assertEqual(self.request('/pair', 403, {'secret': old})[1], {'error': '配对码不正确，请重新输入'})
        self.now += 300
        self.request('/pair', 410, {'code': current['code']})
        self.assertIsNone(self.mac('phone-state')['pairing'])
        payload = {'secret': self.begin()['url'].split('#')[1]}
        cookie = self.redeem(payload)
        self.request('/pair', 410, payload)
        self.assertEqual(self.request('/pair', 303, cookie=cookie)[0].getheader('Location'), '/')

    def test_wrong_codes_and_invalid_bodies(self):
        pair = self.begin()
        for bad in ({}, [], {'code': 123456}, {'code': '12345'}, {'code': '１２３４５６'},
                    {'code': '123456', 'secret': 'x'}, {'secret': 'x', 'more': 1}, {'secret': False},
                    b'{"secret":"x","secret":"y"}', b'{'):
            self.request('/pair', 400, bad)
        self.request('/pair', 413, b' '*513)
        self.request('/pair', 415, {}, kind='text/plain')
        self.request('/pair', 400, {}, extra=[('Transfer-Encoding', 'chunked')])
        for _ in range(5):
            self.request('/pair', 403, {'secret': 'wrong'})
        wrong = '%06d' % ((int(pair['code'])+1) % 1000000)
        for _ in range(5):
            self.assertEqual(self.request('/pair', 403, {'code': wrong})[1], {'error': '配对码不正确，请重新输入'})
        self.assertTrue(self.mac('phone-state')['pairing']['codeDead'])
        self.assertEqual(self.request('/pair', 429, {'code': pair['code']})[1],
                         {'error': '输入错误次数过多，请在 Mac 上更新配对码'})
        self.redeem({'secret': pair['url'].split('#')[1]})

    def test_character_qq_requires_paired_origin_and_csrf(self):
        auth = self.login()
        self.app.mutex = threading.RLock()
        for route, body in [('character-to-qq', {'avatar': 'A'*40000}), ('character-qq-state', {})]:
            path = '/api/'+route
            self.request(path, 401, body)
            self.request(path, 403, body, origin='https://foreign.invalid', **auth)
            self.request(path, 403, body, **dict(auth, csrf='bad'))
            self.app.action.assert_not_called()
            self.request(path, 200, body, **auth)
            self.app.action.assert_called_once_with(route, body)
            self.app.action.reset_mock()

    def test_each_route_decided_and_permissions_checked_before_dispatch(self):
        self.assertEqual(routes(), (phones.ALLOWED-NEW) | MAC_ONLY)
        self.assertFalse(phones.ALLOWED & MAC_ONLY)
        self.assertEqual(phones.ALLOWED & NEW, {'phone-state', 'phone-leave'})
        auth = self.login()
        for route in MAC_ONLY | (NEW-{'phone-state', 'phone-leave'}) | {'unknown', 'ws-new', 'forge-new'}:
            self.assertEqual(self.request('/api/'+route, 403, {}, **auth)[1], {'error': '请在 Mac 上完成此操作'})
        for p in ({}, {'allow': True}, {'allow': 0}, {'allow': None}):
            self.request('/api/ws-update-approve', 403, p, **auth)
        self.request('/api/controls', 403, {'credentials': {'provider': ''}}, **auth)
        with patch.object(self.manager, 'desktop', 'Windows'):
            for route, p in (('authorize', {}), ('ws-update-approve', {}), ('controls', {'credentials': {'provider': ''}})):
                self.assertEqual(self.request('/api/'+route, 403, p, **auth)[1], {'error': '请在 Windows 上完成此操作'})
        for path in ('/health', '/subscription-return'):
            self.request(path, 404, **auth)
        self.app.action.assert_not_called()
        self.app.mutex = threading.RLock()
        for route in (routes()-MAC_ONLY):
            p = {'allow': False} if route == 'ws-update-approve' else {}
            self.request('/api/'+route, 200, p, **auth)
            self.app.action.assert_called_with(route, {'viewer': 'phone'} if route == 'ws-submit' else p)
        self.request('/api/controls', 200, {'credentials': {}}, **auth)
        for path in ('/app.js', '/style.css', '/ui-private.mjs'):
            self.request(path, 200, **auth)

    def test_chat_queue_is_available_from_phone(self):
        auth = self.login()
        self.app.mutex = threading.RLock()
        data = {'id': 'abc', 'n': 2, 'op': 'now'}
        self.request('/api/ws-chat-queue', 200, data, **auth)
        self.app.action.assert_called_with('ws-chat-queue', data)

    def test_chat_and_retry_always_mark_a_phone(self):
        auth = self.login()
        self.app.mutex = threading.RLock()
        for route, data in (('ws-chat-send', {'text': '测试'}), ('ws-retry', {'id': 'abc'})):
            for viewer in ('mac', 'phone', None):
                self.request('/api/'+route, 200, dict(data, viewer=viewer), **auth)
                self.assertIs(self.app.action.call_args.args[1]['viewer'], phones.PHONE_VIEWER)

    def test_two_devices_removal_and_leave(self):
        first = self.login('Safari iPhone')
        self.now += 2
        second = self.login('Android')
        self.assertTrue(first['csrf'] != second['csrf'] != self.app.csrf)
        self.request('/api/phone-state', 403, {}, cookie=first['cookie'], csrf=second['csrf'])
        state = self.mac('phone-state')
        self.assertIsNone(state['pairing'])
        self.assertEqual(set(state), {'viewer', 'state', 'on', 'address', 'limit', 'phones', 'pairing'})
        self.assertEqual([d['name'] for d in state['phones']], ['安卓手机', 'iPhone'])
        for d in state['phones']:
            self.assertEqual(set(d), {'id', 'name', 'added', 'seen', 'stale'})
            self.assertFalse(d['stale'])
        self.assertEqual(self.request('/api/phone-state', 200, {}, **second)[1],
                         dict(viewer='phone', name='安卓手机', added=self.now, address=state['address']))
        self.mac('phone-remove', {'id': state['phones'][1]['id']})
        self.request('/api/phone-state', 401, {}, **first)
        resp, result = self.request('/api/phone-leave', 200, {}, **second)
        self.assertEqual(result, {'ok': True})
        self.assertIn('Max-Age=0', resp.getheader('Set-Cookie'))
        self.request('/api/phone-state', 401, {}, **second)
        self.assertEqual(self.mac('phone-state')['phones'], [])

    def test_limit_and_seen_persistence(self):
        auth = self.login('iPad')
        path = self.home/'phones.json'
        assert_private_file(self, path)
        initial = path.read_bytes()
        saved = json.loads(initial)
        self.assertEqual(set(saved), {'on', 'network', 'phones'})
        self.assertEqual(saved['network'], LAN[2])
        self.assertEqual(saved['phones'][0]['name'], 'iPad')
        self.assertEqual(set(saved['phones'][0]), {'id', 'name', 'hash', 'host', 'added', 'seen'})
        value = auth['cookie'].split('=')[1].encode()
        self.assertTrue(value not in initial and auth['csrf'].encode() not in initial)
        self.assertTrue(saved['phones'][0]['hash'] == hashlib.sha256(value).hexdigest())
        with patch.object(phones, 'atomic', wraps=phones.atomic) as write:
            self.now += 599
            self.request('/', 200, **auth)
            self.assertEqual(self.mac('phone-state')['phones'][0]['seen'], self.now)
            write.assert_not_called()
            self.now += 1
            self.request('/', 200, **auth)
            self.request('/', 200, **auth)
            self.assertEqual(write.call_count, 1)
        self.assertEqual(json.loads(path.read_bytes())['phones'][0]['seen'], self.now)
        self.now += 90*86400
        self.request('/api/phone-state', 401, {}, **auth)
        self.assertTrue(self.mac('phone-state')['phones'][0]['stale'])
        for _ in range(9):
            self.login()
        self.assertEqual(self.mac('phone-pair', status=409), {'error': '最多配对 10 台，请先移除一台'})
        self.assertIsNone(self.mac('phone-state')['pairing'])

    def test_switch_off_offline_away_and_trust_again(self):
        auth = self.login()
        self.begin()
        self.look.return_value = (*LAN[:2], '')
        self.manager.refresh()
        self.assertEqual(self.mac('phone-state')['state'], 'open')
        self.request('/', 200, **auth)
        self.look.return_value = OTHER
        self.manager.refresh()
        away = self.mac('phone-state')
        self.assertEqual((away['state'], away['address'], away['pairing']), ('away', '', None))
        self.assertTrue(away['on'])
        self.assertClosed()
        self.assertEqual(self.mac('phone-pair', status=409), {'error': '手机访问未打开'})
        self.look.return_value = (*LAN[:2], '')
        self.manager.refresh()
        self.assertIsNone(self.manager.listener)
        self.look.return_value = None
        self.manager.refresh()
        self.assertEqual(self.mac('phone-state')['state'], 'offline')
        self.assertEqual(self.mac('phone-switch', {'on': True}, 409), {'error': '这台 Mac 未连接 Wi-Fi'})
        self.look.return_value = OTHER
        reopened = self.mac('phone-switch', {'on': True})
        self.assertEqual(reopened['state'], 'open')
        self.assertEqual(json.loads(self.manager.path.read_bytes())['network'], OTHER[2])
        self.address = self.manager.listener.server_address
        self.host = self.manager.host
        self.login()
        self.begin()
        idle = self.connect()
        listener = self.manager.listener
        eventually(lambda: len(listener.clients) == 1)
        off = self.mac('phone-switch', {'on': False})
        self.assertEqual((off['on'], off['state'], off['pairing']), (False, 'off', None))
        self.assertClosed()
        self.assertDropped(idle)
        self.look.reset_mock()
        self.manager.refresh()
        self.look.assert_not_called()
        self.look.return_value = (*LAN[:2], '')
        self.mac('phone-switch', {'on': True}, 409)
        self.assertFalse(self.manager.summary()['on'])

    def test_retrust_same_ip_ends_pairing_and_rejects_old_listener(self):
        auth = self.login()
        self.begin()
        old = self.manager.listener
        self.look.return_value = OTHER
        self.assertIsNone(self.mac('phone-switch', {'on': True})['pairing'])
        self.assertIsNot(old, self.manager.listener)
        self.assertIsNone(self.manager.authenticate(old, auth['cookie'].split('=')[1]))

    def test_address_change_rebind_and_busy_retry(self):
        auth = self.login()
        self.begin()
        old = self.manager.listener
        # Only 127.0.0.1 is guaranteed to be assigned. Inspect the new bind
        # arguments without adding a second address to the Mac.
        self.look.return_value = ('127.0.0.2', 8, LAN[2])
        with patch.object(phones, '_Listener') as bind:
            replacement = bind.return_value
            replacement.host = '127.0.0.2:'+str(self.address[1])
            replacement.server_address = ('127.0.0.2', self.address[1])
            self.manager.refresh()
            bind.assert_called_once_with(('127.0.0.2', 0), self.manager, 8)
            replacement.start.assert_called_once()
            self.assertFalse(old.worker.is_alive())
            state = self.mac('phone-state')
            self.assertTrue(state['phones'][0]['stale'])
            self.assertIsNone(state['pairing'])
            self.assertIsNone(self.manager.authenticate(replacement, auth['cookie'].split('=')[1]))
        self.assertClosed()
        self.look.return_value = LAN
        with socket.socket() as busy:
            busy.bind(('127.0.0.1', 0))
            busy.listen()
            self.manager.port = busy.getsockname()[1]
            self.manager.refresh()
            self.assertEqual(self.mac('phone-state')['state'], 'busy')
            self.assertIsNone(self.manager.listener)
        self.manager.refresh()
        self.assertEqual(self.mac('phone-state')['state'], 'open')

    def test_phones_that_only_wait_for_the_mac_are_not_called_stale(self):
        self.login()
        self.manager.port = self.address[1]
        for change in (lambda: self.mac('phone-switch', {'on': False}),
                       lambda: (self.mac('phone-switch', {'on': True}), setattr(self.look, 'return_value', None), self.manager.refresh()),
                       lambda: (setattr(self.look, 'return_value', OTHER), self.manager.refresh())):
            change()
            state = self.mac('phone-state')
            self.assertNotEqual(state['state'], 'open')
            self.assertFalse(state['phones'][0]['stale'], state['state'])
        self.look.return_value = LAN
        self.manager.refresh()
        self.assertEqual(self.manager.summary(), dict(on=True, state='open', count=1))
        self.manager.devices = [dict(self.manager.devices[0], host='192.168.1.9:1')]
        self.manager._publish('open')
        self.assertEqual(self.manager.summary()['count'], 0)  # Another address: it has to scan again.

    def test_one_slow_answer_does_not_disconnect(self):
        self.begin()
        self.look.side_effect = [None, LAN]
        self.manager.refresh()
        self.assertTrue(self.mac('phone-state')['pairing'])
        self.look.side_effect = [None, None]
        self.manager.refresh()
        self.assertEqual(self.mac('phone-state')['state'], 'offline')

    def test_a_full_disk_does_not_lock_the_phone_out(self):
        auth = self.login()
        with patch.object(studio.os, 'replace', side_effect=OSError) as moved:
            self.now += 700
            for _ in range(3):
                self.request('/', 200, **auth)
            self.assertEqual(moved.call_count, 1)
            self.assertEqual(list(self.home.glob('.phones*')), [])
        self.now += 700
        self.request('/', 200, **auth)
        self.assertEqual(json.loads(self.manager.path.read_bytes())['phones'][0]['seen'], self.now)

    def test_a_removed_phone_loses_what_it_had_waiting(self):
        for shut in (lambda ident: self.mac('phone-remove', {'id': ident}), lambda ident: self.mac('phone-switch', {'on': False})):
            auth = self.login()
            ident, answers = self.mac('phone-state')['phones'][0]['id'], []
            waiting, free = threading.Event(), threading.Event()

            class Busy:
                def __enter__(self):
                    waiting.set()
                    free.wait(3)

                def __exit__(self, *args):
                    pass
            self.app.mutex = Busy()

            def send():
                try:
                    self.request('/api/ws-overlay', 401, {'text': 'late'}, **auth)
                    answers.append('refused')
                except (OSError, HTTPException):
                    answers.append('cut')
            worker = threading.Thread(target=send)
            worker.start()
            self.assertTrue(waiting.wait(2))
            shut(ident)
            free.set()
            worker.join(3)
            self.assertIn(answers, (['refused'], ['cut']))
            self.app.action.assert_not_called()

    def test_a_phone_removed_during_a_slow_reconnect_gets_no_state(self):
        auth = self.login()
        ident = self.mac('phone-state')['phones'][0]['id']
        self.app.action.side_effect = lambda route, p: self.manager.mac('phone-remove', {'id': ident}) and {'rooms': ['late']}
        try:
            body = self.request('/api/reconnect', 401, {}, **auth)[1]
        except (OSError, HTTPException):
            body = {}  # Removing a phone may also cut its connection.
        self.app.action.assert_called_once()
        self.assertNotIn('rooms', body)

    def test_persisted_devices_reload_and_pairing_does_not(self):
        auth = self.login()
        self.begin()
        self.manager.close()
        manager = phones.Phones(self.home, self.address[1], look=self.look, clock=lambda: self.now)
        self.addCleanup(manager.close)
        self.app.phones = manager
        manager.start(self.app)
        eventually(lambda: manager.summary()['state'] == 'open')
        self.assertIsNone(self.mac('phone-state')['pairing'])
        self.request('/', 200, **auth)
        self.request('/api/phone-state', 403, {}, **auth)  # New process key.

    def test_corrupt_file_and_symlink_fail_closed(self):
        self.login()
        self.manager.close()
        path = self.manager.path
        saved = json.loads(path.read_bytes())
        for invalid in (b'{', studio.raw(dict(saved, network='')), studio.raw(dict(saved, on=1)),
                        studio.raw(dict(saved, phones=[{}])), studio.raw(dict(saved, phones=saved['phones']*2)),
                        studio.raw(dict(saved, phones=[dict(saved['phones'][0], hash='')])),
                        studio.raw(dict(saved, phones=[dict(saved['phones'][0], seen='yesterday')]))):
            path.write_bytes(invalid)
            disabled = phones.Phones(self.home, 0, look=self.look)
            self.assertEqual(disabled.summary(), dict(on=False, state='off', count=0))
        path.write_bytes(studio.raw(saved))
        target = self.home/'target'
        path.rename(target)
        path.symlink_to(target)
        disabled = phones.Phones(self.home, 0, look=self.look)
        self.assertFalse(disabled.summary()['on'])
        with self.assertRaises(studio.Problem):
            disabled.mac('phone-switch', {'on': True})
        self.assertTrue(path.is_symlink())
        self.assertTrue(target.read_bytes() == studio.raw(saved))

    def test_monitor_stops_while_probe_is_blocked(self):
        self.manager.close()
        entered, release = threading.Event(), threading.Event()

        def look():
            entered.set()
            release.wait(3)
            return LAN

        restored = phones.Phones(self.home, 0, look=look)
        self.addCleanup(release.set)
        self.addCleanup(restored.close)
        restored.start(self.app)
        self.assertTrue(entered.wait(1))
        start = time.monotonic()
        restored.close()
        self.assertLess(time.monotonic()-start, 1)
        self.assertFalse(restored.monitor.is_alive())
        release.set()
        self.assertIsNone(restored.listener)

    def test_periodic_watch_pauses_while_off(self):
        self.manager.close()
        self.assertEqual(phones._POLL, 10)
        self.enterContext(patch.object(phones, '_POLL', .03))
        restored = phones.Phones(self.home, 0, look=self.look)
        self.addCleanup(restored.close)
        restored.start(self.app)
        eventually(lambda: restored.summary()['state'] == 'open')
        self.look.return_value = OTHER
        eventually(lambda: restored.summary()['state'] == 'away')
        self.look.return_value = LAN
        eventually(lambda: restored.summary()['state'] == 'open')
        restored.mac('phone-switch', {'on': False})
        self.look.reset_mock()
        time.sleep(.1)
        self.look.assert_not_called()

    def test_failed_writes_cannot_leave_access_open(self):
        auth = self.login()
        ident = self.mac('phone-state')['phones'][0]['id']
        with patch.object(phones, 'atomic', side_effect=OSError):
            self.mac('phone-remove', {'id': ident}, 500)
            self.request('/api/phone-state', 401, {}, **auth)
            self.mac('phone-switch', {'on': False}, 500)
        self.assertClosed()
        self.assertFalse(self.manager.summary()['on'])

    def test_switch_off_wins_over_inflight_trust(self):
        began, release = threading.Event(), threading.Event()
        errors = []

        def look():
            began.set()
            release.wait(3)
            return LAN

        def trust():
            try:
                self.manager.mac('phone-switch', {'on': True})
            except studio.Problem as error:
                errors.append(error.code)

        self.manager.look = look
        worker = threading.Thread(target=trust, daemon=True)
        worker.start()
        self.assertTrue(began.wait(1))
        self.mac('phone-switch', {'on': False})
        release.set()
        worker.join(1)
        self.assertEqual(errors, [409])
        self.assertEqual(self.manager.summary()['state'], 'off')
        self.assertClosed()

    def connect(self):
        sock = socket.create_connection(self.address, timeout=2)
        self.addCleanup(sock.close)
        return sock

    def assertClosed(self):
        with self.assertRaises(ConnectionRefusedError):
            self.connect()

    def assertDropped(self, conn):
        try:
            self.assertEqual(conn.recv(1), b'')
        except ConnectionResetError:
            pass

    def test_peers_and_connection_limit(self):
        listener = self.manager.listener
        with patch.object(phones, 'PhoneHandler', wraps=phones.PhoneHandler) as handler:
            self.assertFalse(listener.verify_request(None, ('10.0.0.1', 0)))
            handler.assert_not_called()
        # One device fills only its own places; the rest stay free for the others.
        sockets = [self.connect() for _ in range(phones._PER_PEER)]
        eventually(lambda: len(listener.clients) == phones._PER_PEER)
        self.assertDropped(self.connect())
        other = Mock()
        self.assertTrue(listener.verify_request(other, ('127.0.0.2', 0)))
        listener.close_request(other)
        self.enterContext(patch.object(phones, '_PER_PEER', 32))
        sockets += [self.connect() for _ in range(32-len(sockets))]
        eventually(lambda: len(listener.clients) == 32)
        self.assertDropped(self.connect())
        self.assertEqual(len(listener.clients), 32)
        sockets[0].close()
        eventually(lambda: len(listener.clients) == 31)
        self.request('/pair', 200)
        for sock in sockets:
            sock.close()
        eventually(lambda: not listener.clients)

    def test_header_idle_and_drip_feeding_line_headers_and_body(self):
        self.assertEqual((phones._READ_TIMEOUT, phones._REQUEST_TIMEOUT), (12, 20))
        self.assertEqual(phones.PhoneHandler.timeout, 12)
        with patch.object(phones, '_READ_TIMEOUT', .22), patch.object(phones, '_REQUEST_TIMEOUT', .55):
            idle = self.connect()
            partial = self.connect()
            partial.sendall(b'GET / HTTP/1.1\r\nHost: ')
            self.assertDropped(idle)
            self.assertDropped(partial)
            line, header, body = self.connect(), self.connect(), self.connect()
            line.sendall(b'GET /')
            header.sendall(b'GET / HTTP/1.1\r\nHost: ')
            body.sendall((f'POST /pair HTTP/1.1\r\nHost: {self.host}\r\nOrigin: http://{self.host}\r\n'
                          'Content-Type: application/json\r\nContent-Length: 512\r\n\r\n').encode())
            start = time.monotonic()
            while time.monotonic()-start < .72:
                for sock in (line, header, body):
                    try:
                        sock.sendall(b'x')
                    except (BrokenPipeError, ConnectionResetError):
                        pass
                time.sleep(.04)
            self.assertFalse(self.manager.listener.clients)
            for sock in (line, header, body):
                self.assertDropped(sock)
