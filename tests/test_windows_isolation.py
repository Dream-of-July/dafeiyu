import io
from pathlib import Path
import socket
import tempfile
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from luo import forge
from platforms import capabilities, native
from windows import workshop as ws


def answers(*ips):
    return [(socket.AF_INET6 if ':' in ip else socket.AF_INET, socket.SOCK_STREAM,
             socket.IPPROTO_TCP, '', (ip, 443)) for ip in ips]


class Proxy(unittest.TestCase):
    def setUp(self):
        self.dns = self.enterContext(patch.object(socket, 'getaddrinfo', return_value=answers('8.8.8.8')))
        self.send = self.enterContext(patch.object(ws, '_get', return_value=(200, None, b'page')))
        self.enterContext(patch.object(ws, '_local_networks', return_value=['11.22.33.0/24']))
        self.proxy = ws.Proxy({'example.org', 'example.com'}, {'model': ('9.8.7.6', 443),
                                                               'qq': ('127.0.0.1', 3001)})

    def test_dns_smuggling_and_reserved_ports(self):
        for host in ('a.example.org', 'example.org.', 'example.org@evil.org', 'host.docker.internal',
                     'metadata.google.internal', '127.0.0.1', '[::1]', '2130706433', '0x7f000001',
                     'example.org:3001', 'example.org:8000', 'example.org:18766', 'example.org:80',
                     'example.org:0', 'example.org:53', 'example.org%00', 'example.org\\@example.com'):
            with self.subTest(host), self.assertRaises(ValueError):
                self.proxy.fetch('https://' + host + '/')
        self.dns.assert_not_called()
        self.send.assert_not_called()

    def test_mixed_answers_ipv6_model_metadata_and_host(self):
        for ip in ('127.0.0.1', '0.0.0.0', '169.254.169.254', '168.63.129.16', '192.168.1.2',
                   '10.0.0.1', '172.17.0.3', '100.64.0.4', '224.0.0.1', '11.22.33.44', '9.8.7.6',
                   '::1', '::ffff:127.0.0.1', '64:ff9b::7f00:1', '2606:4700:4700::1111'):
            self.dns.return_value = answers('8.8.8.8', ip)
            with self.subTest(ip), self.assertRaises(ValueError):
                self.proxy.fetch('https://example.org/')
        self.send.assert_not_called()

    def test_redirect_and_rebinding(self):
        for location in ('/again', 'https://example.com/'):
            self.dns.side_effect = [answers('8.8.8.8'), answers('10.0.0.1')]
            self.send.return_value = (302, location, b'')
            with self.assertRaises(ValueError):
                self.proxy.fetch('https://example.org/')
            self.send.assert_called_once()
            self.send.reset_mock()
        self.dns.side_effect = None
        self.send.return_value = (307, 'http://127.0.0.1:8000/', b'')
        self.assertRaises(ValueError, self.proxy.fetch, 'http://example.org/')
        self.send.assert_called_once()

    def test_only_numeric_tcp_peer_and_no_proxy_environment(self):
        self.send.side_effect = [(301, 'https://example.com/next', b''), (200, None, b'ok')]
        self.assertEqual(self.proxy.fetch('http://example.org/'), b'ok')
        self.assertEqual([call.args[:3] for call in self.send.call_args_list],
                         [('example.org', '8.8.8.8', 80), ('example.com', '8.8.8.8', 443)])

    def test_pipe_rejects_other_services_and_excess(self):
        for raw in (b'{"op":"model"}\n', b'{"op":"qq"}\n', b'{"op":"install"}\n', b'a'*65537):
            with self.assertRaises(ValueError):
                ws.serve(io.BytesIO(raw), io.BytesIO(), self.proxy)
        self.send.assert_not_called()


class Writeback(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.target = self.root/'state.json'
        self.target.write_bytes(b'base')
        self.state = ws.State(self.root)

    def test_concurrent_digest_check_and_absent_conflict(self):
        for name in ('state.json', 'new.json'):
            expected, _ = self.state.read(name)
            def save(body):
                try:
                    ws.State(self.root).write(name, expected, body)
                    return True
                except FileExistsError:
                    return False
            with ThreadPoolExecutor(2) as pool:
                self.assertCountEqual(pool.map(save, [b'one', b'two']), [True, False])

    def test_links_escape_stream_devices_and_disk_budget(self):
        for name in ('../secret', 'a/b', 'a\\b', 'a:x', 'C:foo', 'nul.txt', 'file.', '..', 'a~1'):
            self.assertRaises(ValueError, self.state.write, name, None, b'')
        self.assertRaises(ValueError, self.state.write, 'large', None, bytes(ws.MAX_FILE+1))
        (self.root/'link').hardlink_to(self.target)
        self.assertRaises((ValueError, OSError), self.state.read, 'link')
        self.assertRaises((ValueError, OSError), self.state.write, 'link', None, b'x')
        self.assertEqual(self.target.read_bytes(), b'base')

    def test_total_size_limited(self):
        with patch.object(ws, 'MAX_DISK', 6):
            self.state.write('two', None, b'12')
            self.assertRaises(ValueError, self.state.write, 'more', None, b'x')

    def test_unproven_gate(self):
        app = SimpleNamespace(native_runtime=object(), phones=None)
        broker = SimpleNamespace(workshop=True, file_read=True, self_update=True)
        with patch.object(native, 'network_broker', create=True, return_value=broker):
            self.assertEqual(forge.port(app), 'Windows')
            self.assertEqual(capabilities.limits(app)[1][:2], ['工具工坊', '自我更新'])
            profile = capabilities.for_app(app)
            self.assertFalse(profile.workshop or profile.file_read or profile.self_update)


class Startup(unittest.TestCase):
    def test_every_attempt_rechecks_and_never_opens_on_partial_proof(self):
        from windows import workshop_job
        with patch.object(workshop_job, 'probe', side_effect=[None, PermissionError()]) as probe:
            missing = workshop_job.startup_checks('fixture')
            self.assertIn('profile_disk_quota', missing)
            self.assertIn('system_dns_isolation', missing)
            self.assertIn('appcontainer_probe', workshop_job.startup_checks('fixture'))
            self.assertEqual(probe.call_count, 2)

    def test_proxy_pipe_round_trip(self):
        import base64
        message = io.BytesIO(b'{"op":"get","url":"https://example.org/"}\n')
        output = io.BytesIO()
        with patch.object(socket, 'getaddrinfo', return_value=answers('8.8.8.8')), \
                patch.object(ws, '_local_networks', return_value=['192.168.1.0/24']), \
                patch.object(ws, '_get', return_value=(200, None, b'ok')):
            ws.serve(message, output, ws.Proxy({'example.org'}, {}))
        self.assertEqual(base64.b64decode(output.getvalue()), b'ok')


class Boundaries(unittest.TestCase):
    def test_refuse_symlink_and_linked_root(self):
        import os
        if os.name == 'nt':
            if native.fenced():
                # The disk watcher outside looks every 0.1 s and stops any program that makes a link.
                self.skipTest('links are refused inside the sandbox; the shared Windows checks run this outside it')
            # No developer-mode privilege is needed for junctions.
            import subprocess
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            real = root/'real'
            real.mkdir()
            target = real/'data'
            target.write_bytes(b'synthetic')
            alias = root/'alias'
            if os.name == 'nt':
                subprocess.run(['cmd.exe', '/d', '/c', 'mklink', '/j', str(alias), str(real)],
                               check=True, capture_output=True)
            else:
                alias.symlink_to(real, target_is_directory=True)
                (root/'link').symlink_to(target)
                with self.assertRaises((OSError, ValueError)):
                    ws.State(root).write('link', None, b'changed')
            with self.assertRaises((OSError, ValueError)):
                ws.State(alias).read('data')
            self.assertEqual(target.read_bytes(), b'synthetic')

    def test_transport_dials_literal_address_without_a_second_lookup(self):
        with patch.object(socket, 'getaddrinfo', side_effect=AssertionError), \
                patch.object(socket, 'socket') as create, patch.object(ws.http.client, 'HTTPResponse') as reply:
            result = reply.return_value.__enter__.return_value
            result.status = 200
            result.read.return_value = b'ok'
            result.getheader.return_value = None
            self.assertEqual(ws._get('example.org', '8.8.8.8', 80, '/', ws.time.monotonic()+5), (200, None, b'ok'))
            create.assert_called_once_with(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP)
            create.return_value.__enter__.return_value.connect.assert_called_once_with(('8.8.8.8', 80))
