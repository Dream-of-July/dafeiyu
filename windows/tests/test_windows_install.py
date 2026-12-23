"""Exercise the Windows installer and version manager in disposable profiles."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
from select import select
import socket
import sqlite3
import stat
import subprocess
import sys
import tempfile
import time
import unittest
import zipfile

from windows import distribution, lifecycle, package
from test_local_connection import websocket_read, websocket_send, websocket_upgrade


ROOT = Path(__file__).resolve().parents[2]


def fixture_package(source, output, version, *, broken_entry=False):
    with zipfile.ZipFile(source) as original:
        manifest = json.loads(original.read(package.MANIFEST))
        manifest['version'] = version
        with zipfile.ZipFile(output, 'x', compression=zipfile.ZIP_DEFLATED) as archive:
            for name in manifest['files']:
                data = original.read(name)
                if broken_entry and name == 'windows/worker.py':
                    data = b"raise SystemExit(17)\n"
                manifest['files'][name] = package.record(data)
                archive.writestr(name, data)
            archive.writestr(package.MANIFEST, json.dumps(manifest))
    return package.digest_file(output)


class Package(unittest.TestCase):
    def test_build_extract_and_recheck(self):
        with tempfile.TemporaryDirectory() as temporary:
            folder = Path(temporary)
            archive = folder / 'source.zip'
            expected = package.build(ROOT, '1.0.0', archive)
            extracted = folder / 'release'
            extracted.mkdir()
            result = package.extract(archive, expected.upper(), extracted)
            package.verify(extracted, result)
            (extracted / 'luo' / 'json.py').write_bytes(b'')
            with self.assertRaisesRegex(ValueError, 'Unexpected files'):
                package.verify(extracted, result)
            with self.assertRaisesRegex(ValueError, 'checksum'):
                package.extract(archive, '0' * 64, extracted)

    def test_windows_special_paths_are_rejected(self):
        for name in ('web/../escape.js', 'web/cat:stream', 'web/CON.txt', 'web/hello. ',
                     'web/a\\escape.js', 'web//empty', 'web/NUL', 'web/com¹.py'):
            with self.subTest(name=name), self.assertRaises(ValueError):
                package.safe_name(name)

    def test_archive_rejects_link_even_with_a_matching_digest(self):
        with tempfile.TemporaryDirectory() as temporary:
            folder = Path(temporary)
            archive = folder / 'link.zip'
            payload = b'fixture'
            files = {name: package.record(payload) for name in package.REQUIRED}
            with zipfile.ZipFile(archive, 'x') as bundle:
                bundle.writestr(package.MANIFEST, json.dumps({'version': '1.0.0', 'files': files}))
                for name in files:
                    member = zipfile.ZipInfo(name)
                    if name == 'web/index.html':
                        member.create_system = 3
                        member.external_attr = (stat.S_IFLNK | 0o777) << 16
                    bundle.writestr(member, payload)
            output = folder / 'output'
            output.mkdir()
            with self.assertRaisesRegex(ValueError, 'archive member'):
                package.extract(archive, package.digest_file(archive), output)


@unittest.skipUnless(sys.platform == 'win32', 'requires Windows DPAPI and file locking')
class NativeInstallation(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        folder = tempfile.TemporaryDirectory()
        cls.addClassCleanup(folder.cleanup)
        root = Path(folder.name)
        cls.bundle = root / 'installer files'
        distribution.build(ROOT, '1.0.0', cls.bundle)
        cls.initial = cls.bundle / 'release.zip'
        cls.checksum = package.digest_file(cls.initial)
        cls.bad = root / 'bad.zip'
        cls.bad_digest = fixture_package(cls.initial, cls.bad, '1.0.1', broken_entry=True)
        cls.upgrade_bundle = root / 'upgrade files'
        distribution.build(ROOT, '1.0.2', cls.upgrade_bundle)
        cls.next = cls.upgrade_bundle / 'release.zip'
        cls.next_digest = package.digest_file(cls.next)

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name) / 'Dafeiyu test'

    def cli(self, *args, expected=0, stdin=None):
        result = subprocess.run(
            [sys.executable, '-B', '-m', 'windows.lifecycle', '--root', str(self.root), *map(str, args)],
            cwd=ROOT, input=stdin, capture_output=True, encoding='utf-8', errors='replace', timeout=60,
        )
        self.assertEqual(result.returncode, expected, result.stdout + result.stderr + self.logs())
        return result

    def logs(self):
        return '\n'.join(path.read_text('utf-8', errors='replace')
                         for path in self.root.glob('*.log'))

    def batch_command(self, file, *args):
        # cmd.exe needs the initial pair of quotes around the whole command.
        command = f'""{self.root / file}" {subprocess.list2cmdline(args)}"'
        system = Path(os.environ['SystemRoot']) / 'System32'
        return dict(args=f'cmd.exe /d /s /c {command}', executable=str(system / 'cmd.exe'),
                    cwd=self.root.parent, env={**os.environ, 'PATH': str(system), 'PYTHONPATH': ''},
                    encoding='utf-8', errors='replace')

    def batch(self, file, *args, stdin=None):
        result = subprocess.run(
            **self.batch_command(file, *args), input=stdin, capture_output=True, timeout=60,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr + self.logs())
        return result.stdout.strip()

    def state(self, active, previous=None):
        self.assertEqual(json.loads(self.cli('status').stdout), {'active': active, 'previous': previous})

    def shortcut(self, name):
        powershell = (Path(os.environ['SystemRoot']) /
                      'System32/WindowsPowerShell/v1.0/powershell.exe')
        result = subprocess.run(
            [str(powershell), '-NoLogo', '-NoProfile', '-NonInteractive', '-Command',
             '$shell = New-Object -ComObject WScript.Shell; '
             'exit $shell.Run(([string][char]34 + $env:DAFEIYU_TEST_LINK + [string][char]34), 0, $true)'],
            env={**os.environ, 'DAFEIYU_TEST_LINK': str(self.root / name)},
            capture_output=True, encoding='utf-8', errors='replace', timeout=35,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_user_install_upgrade_rollback_and_default_uninstall(self):
        self.batch(self.bundle / 'Install-Dafeiyu.cmd', '--root', str(self.root))
        self.batch(self.bundle / 'Install-Dafeiyu.cmd', '--root', str(self.root))
        self.assertEqual(json.loads(self.batch('Manage-Dafeiyu.cmd', 'status'))['active'], '1.0.0')
        self.assertIn('http://127.0.0.1:', self.batch('Manage-Dafeiyu.cmd', 'smoke'))
        token = 'synthetic-qq-access-token'
        output = self.cli('credential-set', 'qq', '--stdin', stdin=token + '\n')
        self.assertNotIn(token, output.stdout + output.stderr)
        self.assertEqual(self.cli('credential-status', 'qq').stdout.strip(), 'configured')
        installation = lifecycle.Installation(self.root)
        self.assertEqual(installation.vault().get('qq'), token)
        (self.root / 'data' / 'kept.txt').write_bytes(b'keep me')

        self.cli('upgrade', self.bad, '--sha256', self.bad_digest, expected=1)
        self.assertFalse((self.root / 'releases' / '1.0.1').exists())
        self.state('1.0.0')
        with installation.running():
            self.cli('upgrade', self.next, '--sha256', self.next_digest, expected=1)
            self.cli('uninstall', expected=1)
        self.state('1.0.0')

        self.batch(self.upgrade_bundle / 'Upgrade-Dafeiyu.cmd', '--root', str(self.root))
        self.state('1.0.2', '1.0.0')
        self.cli('rollback')
        self.state('1.0.0', '1.0.2')
        self.cli('rollback')
        self.state('1.0.2', '1.0.0')
        (self.root / 'releases' / '1.0.2' / 'web' / 'index.html').write_text('tampered', encoding='ascii')
        self.cli('smoke')
        self.state('1.0.0')
        self.assertEqual(installation.vault().get('qq'), token)
        self.shortcut('Uninstall-Dafeiyu.lnk')
        self.assertFalse((self.root / 'bootstrap').exists())
        self.assertFalse((self.root / 'releases').exists())
        self.assertFalse((self.root / 'Dafeiyu.lnk').exists())
        self.assertFalse((self.root / 'Uninstall-Dafeiyu.lnk').exists())
        self.assertFalse((self.root / lifecycle.MANAGER).exists())
        self.assertEqual((self.root / 'data' / 'kept.txt').read_bytes(), b'keep me')
        self.assertEqual(installation.vault().get('qq'), token)
        self.cli('install', self.initial, '--sha256', self.checksum)
        self.state('1.0.0')

    def test_dpapi_rejects_swapped_and_corrupt_values(self):
        vault = lifecycle.Installation(self.root, create=True).vault(create=True)
        token = 'synthetic-model-key'
        vault.set('qq', token)
        blob = (vault.folder / 'qq.dpapi').read_bytes()
        self.assertNotIn(token.encode('ascii'), blob)
        self.assertEqual(vault.get('qq'), token)
        (vault.folder / 'model.dpapi').write_bytes(blob)
        with self.assertRaises(OSError):
            vault.get('model')
        (vault.folder / 'qq.dpapi').write_bytes(b'invalid')
        with self.assertRaises(OSError):
            vault.get('qq')
        self.cli('credential-delete', 'qq')
        self.assertEqual(self.cli('credential-status', 'qq').stdout.strip(), 'missing')

    def test_retry_after_release_files_were_promoted(self):
        self.cli('install', self.initial, '--sha256', self.checksum)
        staged = self.root / 'releases' / '1.0.2'
        staged.mkdir()
        package.extract(self.next, self.next_digest, staged)
        self.state('1.0.0')
        self.cli('upgrade', self.next, '--sha256', self.next_digest)
        self.state('1.0.2', '1.0.0')
        (staged / 'web' / 'index.html').unlink()
        self.batch(self.upgrade_bundle / 'Install-Dafeiyu.cmd', '--root', str(self.root))
        installation = lifecycle.Installation(self.root)
        self.assertTrue((installation._release(installation._state()['active']) / 'web' / 'index.html').is_file())
        self.state('1.0.2', '1.0.0')

    def test_foreign_directory_keeps_its_contents(self):
        self.root.mkdir()
        file = self.root / 'existing.txt'
        file.write_bytes(b'foreign')
        self.cli('install', self.initial, '--sha256', self.checksum, expected=1)
        self.assertEqual(list(self.root.iterdir()), [file])
        self.assertEqual(file.read_bytes(), b'foreign')

    def test_installed_workbench_replies_and_completes_the_lifecycle(self):
        class ModelEndpoint(BaseHTTPRequestHandler):
            def do_POST(endpoint):
                body = json.loads(endpoint.rfile.read(int(endpoint.headers['Content-Length'])))
                if (endpoint.path != '/v1/chat/completions'
                        or endpoint.headers.get('Authorization') != 'Bearer synthetic-model'
                        or body['model'] != 'fixture-native'):
                    endpoint.send_error(400)
                    return
                answer = json.dumps({'say': ['它刚好落在了窗边']})
                result = json.dumps({'choices': [{'message': {'content': answer}}]}).encode('utf-8')
                endpoint.send_response(200)
                endpoint.send_header('Content-Length', str(len(result)))
                endpoint.end_headers()
                endpoint.wfile.write(result)

            def log_message(self, *args):
                pass

        self.batch(self.bundle / 'Install-Dafeiyu.cmd', '--root', str(self.root))
        manager = 'Manage-Dafeiyu.cmd'
        with (ThreadingHTTPServer(('127.0.0.1', 0), ModelEndpoint) as model,
              socket.create_server(('127.0.0.1', 0)) as onebot,
              ThreadPoolExecutor(max_workers=1) as threads):
            model_thread = threads.submit(model.serve_forever)
            onebot.settimeout(30)
            try:
                configuration = {
                    'enabled': True, 'send': True, 'old_sender_stopped': True,
                    'owner': '101', 'bot': '900', 'rooms': ['10'],
                    'url': f'ws://127.0.0.1:{onebot.getsockname()[1]}/',
                    'access': {'file': 'snowluma.secret'},
                    'provider': {'lane': 'local', 'model': 'fixture-native', 'consent': True,
                                 'base': f'http://127.0.0.1:{model.server_port}/v1',
                                 'key': {'file': 'model.secret'}},
                }
                self.batch(manager, 'setup', '--stdin', stdin=json.dumps(
                    [configuration, {'model': 'synthetic-model', 'qq': 'synthetic-qq'}],
                ))
                self.assertIn('http://127.0.0.1:', self.batch(manager, 'smoke'))
                self.assertFalse((self.root / 'data-live').exists())
                self.assertFalse(select([onebot], [], [], 0)[0])
                with subprocess.Popen(**self.batch_command(manager, 'start', '--no-browser'),
                                      stdout=subprocess.PIPE, stderr=subprocess.PIPE) as running:
                    try:
                        with onebot.accept()[0] as peer, peer.makefile('rb') as stream:
                            peer.settimeout(20)
                            headers = websocket_upgrade(peer, stream)
                            self.assertEqual(headers.get('authorization'), 'Bearer synthetic-qq')
                            login = websocket_read(stream)
                            self.assertEqual(login['action'], 'get_login_info')
                            websocket_send(peer, dict(status='ok', retcode=0, echo=login['echo'],
                                                      data={'user_id': 900}))
                            websocket_send(peer, dict(
                                post_type='message', message_type='group', self_id=900, group_id=10,
                                user_id=101, message_id=55, time=int(time.time()),
                                message='大肥鱼，你看见纸飞机飞到哪里了吗？',
                            ))
                            while True:
                                sent = websocket_read(stream)
                                if sent['action'] == 'send_group_msg':
                                    break
                                websocket_send(peer, dict(status='ok', retcode=0, echo=sent['echo'], data={}))
                            self.assertEqual(sent['params']['group_id'], 10)
                            self.assertIn('它刚好落在了窗边', [part['data'].get('text') for part in sent['params']['message']])
                            websocket_send(peer, dict(status='ok', retcode=0, echo=sent['echo'],
                                                      data={'message_id': 56}))
                            database = self.root / 'data-live' / 'chat-900.sqlite'
                            deadline = time.monotonic() + 5
                            with closing(sqlite3.connect(database, timeout=2)) as db:
                                row = None
                                while time.monotonic() < deadline:
                                    row = db.execute("SELECT status,out_id FROM live_turns WHERE mid='55'").fetchone()
                                    if row == ('sent', '56'):
                                        break
                                    time.sleep(.05)
                                self.assertEqual(row, ('sent', '56'))
                            with closing(HTTPConnection('127.0.0.1', 8000, timeout=4)) as console:
                                console.request('GET', '/health')
                                state = json.loads(console.getresponse().read())
                            self.assertTrue(state['fenced'])
                            self.assertEqual(state['wiring'], 'ready')
                    finally:
                        self.batch(manager, 'stop')
                        stdout, stderr = running.communicate(timeout=25)
                    self.assertEqual(running.returncode, 0, stdout + stderr + self.logs())

                with subprocess.Popen(**self.batch_command(manager, 'restart', '--no-browser'),
                                      stdout=subprocess.PIPE, stderr=subprocess.PIPE) as restarted:
                    try:
                        with onebot.accept()[0] as peer, peer.makefile('rb') as stream:
                            peer.settimeout(10)
                            self.assertEqual(websocket_upgrade(peer, stream)['authorization'], 'Bearer synthetic-qq')
                    finally:
                        self.batch(manager, 'stop')
                        stdout, stderr = restarted.communicate(timeout=25)
                    self.assertEqual(restarted.returncode, 0, stdout + stderr + self.logs())
                self.batch(self.upgrade_bundle / 'Upgrade-Dafeiyu.cmd', '--root', str(self.root))
                self.state('1.0.2', '1.0.0')
                self.batch(manager, 'rollback')
                self.state('1.0.0', '1.0.2')
                self.batch(manager, 'uninstall')
                self.assertFalse((self.root / 'releases').exists())
                self.assertFalse((self.root / 'bootstrap').exists())
            finally:
                model.shutdown()
                model_thread.result(timeout=5)
