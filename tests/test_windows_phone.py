"""Synthetic native network observations and pairing over a brokered connection."""
from contextlib import closing, suppress
from http.client import HTTPConnection
from ipaddress import IPv4Network
import json
import socket
import sys
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from luo import phones, studio
from windows import phone, phone_worker
from test_windows_service import channel

LAN = ('192.168.10.6', 24, 'e' * 32)


class Access(unittest.TestCase):
    """The real supervisor side and the real worker side, with the wire between them and no network."""

    def setUp(self):
        self.now, self.sockets = 1000, []
        self.enterContext(patch.object(phone, 'time', SimpleNamespace(monotonic=lambda: self.now)))
        self.enterContext(patch.object(phone.socket, 'socket', self.listen))
        self.enterContext(patch.object(phone.socket, 'SO_EXCLUSIVEADDRUSE', -5, create=True))
        self.survey = Mock(return_value=[LAN])
        self.coordinator = phone.Coordinator(self.survey)
        self.refused = ()
        self.manager = phone_worker.WindowsPhones(self.enterContext(tempfile.TemporaryDirectory()), self)
        self.manager.app = None
        self.addCleanup(self.manager.close)

    def listen(self, *_):
        listener = Mock(**{'accept.side_effect': TimeoutError})
        listener.close.side_effect = lambda: self.sockets.remove(listener) if listener in self.sockets else None
        self.sockets.append(listener)
        return listener

    def phone(self, operation, value=None):
        try:
            if operation in self.refused:
                raise ValueError('unknown LAN request')
            return json.loads(json.dumps(self.coordinator.command(*json.loads(json.dumps([operation, value])))))
        except (OSError, TypeError, ValueError):
            raise ConnectionError('the supervisor refused the Wi-Fi request') from None

    def accept(self, _route):
        self.coordinator.accept()
        threading.Event().wait(.01)
        raise ConnectionError('the supervisor refused the route')

    def switch_on(self):
        self.assertEqual(self.manager.mac('phone-switch', {'on': True})['state'], 'open')
        self.assertEqual(len(self.sockets), 1)

    def state(self):
        return self.manager.summary()['state'], len(self.sockets)

    def test_the_port_opens_again_after_the_pc_slept(self):
        self.switch_on()
        self.now += 3600
        self.assertIsNone(self.coordinator.accept())
        self.assertEqual(self.sockets, [])
        self.manager.refresh()
        self.assertEqual(self.state(), ('open', 1))

    def test_a_slow_survey_keeps_access_until_the_lease_ends(self):
        self.switch_on()
        listener = self.sockets[0]
        self.survey.return_value = None
        self.now += phone.LEASE - 1
        self.manager.refresh()
        self.assertIsNone(self.coordinator.accept())
        self.assertEqual(self.state(), ('open', 1))
        self.now += 2
        self.assertIsNone(self.coordinator.accept())
        self.manager.refresh()
        self.assertEqual(self.state(), ('unknown', 0))
        self.survey.return_value = [LAN]
        self.manager.refresh()
        self.assertEqual(self.state(), ('open', 1))
        self.assertIsNot(self.sockets[0], listener)

    def test_a_survey_without_an_answer_is_not_a_lost_wifi(self):
        self.enterContext(patch.dict('os.environ', SystemRoot='C:\\Windows'))
        for outcome in (phone.subprocess.TimeoutExpired('powershell', 5), OSError()):
            with patch.object(phone.subprocess, 'run', side_effect=outcome):
                self.assertIsNone(phone.survey())
        with patch.object(phone.subprocess, 'run', return_value=SimpleNamespace(stdout=b'[]')):
            self.assertEqual(phone.survey(), [])

    def test_a_look_at_the_same_network_leaves_the_listener_alone(self):
        self.switch_on()
        listener = self.sockets[0]
        for _ in range(5):
            self.now += phone_worker.WindowsPhones.poll
            self.manager.refresh()
        self.assertEqual(self.sockets, [listener])
        listener.close.assert_not_called()
        self.survey.return_value = []
        self.manager.refresh()
        self.assertEqual(self.state(), ('offline', 0))

    def test_a_dead_listener_is_replaced(self):
        self.switch_on()
        listener = self.sockets[0]
        listener.accept.side_effect = ConnectionResetError
        self.assertIsNone(self.coordinator.accept())
        self.assertEqual(self.sockets, [listener])
        listener.accept.side_effect = OSError(10050, 'the network is down')
        with suppress(OSError):  # The worker's own thread may be the one that meets it.
            self.coordinator.accept()
        self.assertEqual(self.sockets, [])
        self.manager.refresh()
        self.assertEqual(self.state(), ('open', 1))
        self.assertIsNot(self.sockets[0], listener)

    def test_a_survey_starts_every_half_minute_and_two_may_fail(self):
        self.assertEqual(phone_worker.WindowsPhones.poll, 30)
        self.assertGreater(phone.LEASE, 3 * phone_worker.WindowsPhones.poll)
        waited = []
        self.manager.stop = Mock(**{'is_set.side_effect': [False, True], 'wait.side_effect': waited.append})
        self.manager._watch()
        self.assertEqual(waited, [30])
        self.manager.stop = threading.Event()
        self.assertIsNone(phones.Phones.poll)

    def test_a_public_wifi_says_what_to_change(self):
        self.survey.return_value = phone.parse_survey('[{"public":true}]')
        with self.assertRaisesRegex(studio.Problem, '请先在 Windows 设置中将此 Wi-Fi 设为专用网络'):
            self.manager.mac('phone-switch', {'on': True})
        self.assertEqual(self.state(), ('off', 0))
        self.survey.return_value = [LAN, phone.PUBLIC]
        self.switch_on()
        self.survey.return_value = [phone.PUBLIC]
        self.manager.refresh()
        self.assertEqual(self.state(), ('public', 0))
        self.survey.return_value = [LAN]
        self.manager.refresh()
        self.assertEqual(self.state(), ('open', 1))

    def test_no_wifi_and_no_answer_are_told_apart(self):
        self.survey.return_value = []
        with self.assertRaisesRegex(studio.Problem, '这台 Windows 未连接 Wi-Fi'):
            self.manager.mac('phone-switch', {'on': True})
        self.refused = 'public',  # A supervisor of the release before does not know the question.
        with self.assertRaisesRegex(studio.Problem, '这台 Windows 未连接 Wi-Fi'):
            self.manager.mac('phone-switch', {'on': True})
        self.survey.return_value = None
        with self.assertRaisesRegex(studio.Problem, '无法识别当前 Wi-Fi'):
            self.manager.mac('phone-switch', {'on': True})


class WindowsPhone(unittest.TestCase):
    def test_only_observed_private_wifi_can_open_a_lan_listener(self):
        wifi = dict(address='192.168.10.6', prefix=24, gateway='192.168.10.1',
                    name='Fixture Wi-Fi', mac='04-12-34-56-78-9A')
        records = phone.parse_survey(json.dumps([wifi, dict(wifi, address='8.8.8.8'),
                                                 dict(wifi, address='127.0.0.1'),
                                                 dict(wifi, mac='FF-FF-FF-FF-FF-FF')]))
        self.assertEqual(len(records), 1)
        other = phone.parse_survey(json.dumps([dict(wifi, mac='04-12-34-56-78-9B')]))
        self.assertNotEqual(records[0][2], other[0][2])
        with closing(phone.Coordinator(Mock(side_effect=[records, other]))) as coordinator:
            with self.assertRaises(PermissionError):
                coordinator.command('open', list(records[0]))
            self.assertEqual(coordinator.command('look', None), records)
            with self.assertRaises(PermissionError):
                coordinator.command('open', list(other[0]))
            listener = Mock()
            with (patch.object(phone.socket, 'socket', return_value=listener),
                  patch.object(phone.socket, 'SO_EXCLUSIVEADDRUSE', -5, create=True)):
                self.assertTrue(coordinator.command('open', list(records[0])))
            listener.bind.assert_called_once_with(('192.168.10.6', phone.PORT))
            listener.setsockopt.assert_called_once_with(socket.SOL_SOCKET, -5, 1)
            out, inside = Mock(), Mock()
            listener.accept.side_effect = [(out, ('192.168.11.4', 5001)), (inside, ('192.168.10.4', 5002))]
            self.assertIsNone(coordinator.accept())
            out.close.assert_called_once()
            self.assertIs(coordinator.accept(), inside)
            self.assertEqual(coordinator.command('look', None), other)
            listener.close.assert_called_once()
            self.assertIsNone(coordinator.accept())

    def test_shared_pairing_handler_with_a_brokered_tcp_connection(self):
        fixture = ('127.0.0.2', 24, 'e' * 32)
        with (tempfile.TemporaryDirectory() as home, studio.start(home, 0) as server,
              socket.create_server(('127.0.0.1', 0)) as lan,
              channel(phones=SimpleNamespace(accept=lambda: lan.accept()[0])) as (client, _)):
            lan.settimeout(.25)
            broker = SimpleNamespace(
                phone=lambda action, value=None: [list(fixture)] if action == 'look' else True,
                accept=client.accept,
            )
            manager = phone_worker.WindowsPhones(home, broker)
            manager.app = server.studio
            server.studio.phones.close()
            server.studio.phones = manager
            try:
                self.assertEqual(manager.mac('phone-switch', {'on': True})['state'], 'open')
                manager.refresh()
                manager.listener.network = ('127.0.0.1', *fixture[1:])  # As if the PC opened its own address.
                with closing(HTTPConnection(*lan.getsockname(), timeout=3)) as own:
                    own.request('GET', '/pair', headers={'Host': manager.host})
                    self.assertEqual(own.getresponse().status, 200)
                self.assertIs(manager.mac('phone-state', {})['reached'], False)
                manager.listener.network = fixture
                verify = Mock(wraps=manager.listener.verify_request)
                with (patch.multiple(manager.listener, subnet=IPv4Network('192.168.10.0/24'), verify_request=verify),
                      closing(HTTPConnection(*lan.getsockname(), timeout=3)) as stranger):
                    stranger.connect()
                    own = stranger.sock.getsockname()
                    stranger.request('GET', '/pair', headers={'Host': manager.host})
                    with self.assertRaises(ConnectionError):
                        stranger.getresponse()
                    self.assertEqual(verify.call_args.args[1], own)
                pairing = manager.mac('phone-pair', {})['pairing']
                self.assertTrue(pairing['qr'])
                headers = {'Host': manager.host, 'Origin': 'http://' + manager.host,
                           'Content-Type': 'application/json'}
                with closing(HTTPConnection(*lan.getsockname(), timeout=3)) as mobile:
                    secret = pairing['url'].partition('#')[2]
                    mobile.request('POST', '/pair', studio.raw({'secret': secret}), headers)
                    response = mobile.getresponse()
                    self.assertEqual(response.status, 200)
                    headers.update(Cookie=response.getheader('Set-Cookie').split(';')[0])
                    response.read()
                    mobile.request('GET', '/', headers=headers)
                    response = mobile.getresponse()
                    self.assertEqual(response.status, 200)
                    self.assertNotIn(server.studio.csrf.encode(), response.read())
                    device = manager.devices[0]
                    headers['X-ALuo'] = manager.csrf(device)
                    mobile.request('POST', '/api/phone-state', b'{}', headers)
                    response = mobile.getresponse()
                    self.assertEqual(response.status, 200)
                    self.assertEqual(json.loads(response.read())['desktop'], 'Windows')
                    mobile.request('POST', '/api/authorize', b'{}', headers)
                    response = mobile.getresponse()
                    self.assertEqual(response.status, 403)
                    response.read()
                self.assertIs(manager.mac('phone-state', {})['reached'], True)
                manager.mac('phone-remove', {'id': device['id']})
                self.assertIsNone(manager.authenticate(manager.listener, headers['Cookie'].partition('=')[2]))
            finally:
                server.studio.shutdown()

    @unittest.skipUnless(sys.platform == 'win32', 'the survey is a PowerShell script')
    def test_the_survey_tells_a_public_wifi_from_a_private_one(self):
        cmdlets = r"""
function Get-NetAdapter { param([switch]$Physical) 7,8,9 | ForEach-Object { [pscustomobject]@{Status='Up'; NdisPhysicalMedium=9; ifIndex=$_} } }
function Get-NetIPConfiguration { param($InterfaceIndex) [pscustomobject]@{IPv4DefaultGateway=[pscustomobject]@{NextHop='192.168.10.1'}} }
function Get-NetConnectionProfile { param($InterfaceIndex) [pscustomobject]@{Name='家里的 Wi-Fi'; NetworkCategory=@{7='Public'; 8='Private'; 9='DomainAuthenticated'}[$InterfaceIndex]} }
function Get-NetNeighbor { [CmdletBinding()] param($InterfaceIndex, $IPAddress) [pscustomobject]@{State='Reachable'; LinkLayerAddress='04-12-34-56-78-9A'} }
function Get-NetIPAddress { param($InterfaceIndex, $AddressFamily, $AddressState) [pscustomobject]@{IPAddress='192.168.10.6'; PrefixLength=24} }
"""
        with patch.object(phone, '_SURVEY', cmdlets + phone._SURVEY):
            for _ in range(8):  # PowerShell can take over 5 s to start on a busy machine. Its speed is not tested here.
                rows = phone.survey()
                if rows is not None:
                    break
        self.assertEqual(rows[0], phone.PUBLIC)
        self.assertEqual([row[:2] for row in rows[1:]], [('192.168.10.6', 24)])
