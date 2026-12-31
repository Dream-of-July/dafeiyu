"""Exercise the Windows installer and version manager in disposable profiles."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager, suppress
from http.client import HTTPConnection, HTTPException
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import ctypes as C
from ctypes import wintypes as W
import json
import os
from pathlib import Path
import re
from select import select
import socket
import sqlite3
import stat
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
import zipfile
import zlib

from windows import desktop, distribution, first_run, lifecycle, media, package, supervisor, tray
from windows.sandbox import _api
from run_installed_windows import verify_installation
from test_local_connection import FIXTURE_PNG, websocket_read, websocket_send, websocket_upgrade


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


def _jp2_tlm_sot_mismatch(sample):
    """Build a JP2 whose main-header TLM announces 1 tile-part while SOT delivers tile-part indices 0..12."""
    box = sample.index(b'jp2c') - 4
    stream = sample[box + 8:]
    sot = stream.index(b'\xff\x90')
    sod = stream.index(b'\xff\x93', sot)
    eoc = stream.rindex(b'\xff\xd9')
    data = stream[sod + 2:eoc]
    if data[13:] != b'\x80' * 12:
        raise ValueError('unexpected JP2 sample packet layout')
    parts = [data[:13]] + [data[i:i + 1] for i in range(13, len(data))]
    tiles = [struct.pack('>HHHIBB', 0xFF90, 10, 0, 14 + len(part), index, 0) + b'\xff\x93' + part
             for index, part in enumerate(parts)]
    # TLM: Ztlm=0, Stlm=0x10 (1-byte Ttlm, 2-byte Ptlm), announcing only 1 tile-part for tile 0.
    tlm = struct.pack('>HHBBBH', 0xFF55, 7, 0, 0x10, 0, len(tiles[0]))
    rebuilt = stream[:sot] + tlm + b''.join(tiles) + b'\xff\xd9'
    return sample[:box] + struct.pack('>I4s', 8 + len(rebuilt), b'jp2c') + rebuilt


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
            self.assertEqual((extracted / 'windows/tray.py').read_bytes(), (ROOT / 'windows/tray.py').read_bytes())
            self.assertEqual((extracted / package.ICON).read_bytes(), (ROOT / 'windows/dafeiyu.ico').read_bytes())
            (extracted / 'luo' / 'json.py').write_bytes(b'')
            with self.assertRaisesRegex(ValueError, 'Unexpected files'):
                package.verify(extracted, result)
            with self.assertRaisesRegex(ValueError, 'checksum'):
                package.extract(archive, '0' * 64, extracted)

    def test_a_script_started_inside_the_zip_says_what_to_do(self):
        def copy(target):
            target.mkdir(parents=True)
            (target / 'python.exe').write_bytes(b'fixture')

        with (tempfile.TemporaryDirectory() as temporary, patch.object(distribution, 'copy_runtime', copy),
              patch.object(distribution, 'copy_node', lambda target: None),
              patch.object(distribution, 'build_decoder', lambda *_: None)):
            distribution.build(ROOT, '1.0.0', Path(temporary) / 'bundle')
            for name in ('Install', 'Upgrade'):
                lines = (Path(temporary) / 'bundle' / f'{name}-Dafeiyu.cmd').read_bytes().decode('utf-8').split('\r\n')
                check = next(i for i, line in enumerate(lines) if line.startswith('if not exist') and 'goto' in line)
                self.assertLess(check, next(i for i, line in enumerate(lines) if '-I -S -B' in line))
                self.assertIn('解压', lines[lines.index(':incomplete') + 1])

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


@unittest.skipUnless(sys.platform == 'win32', 'requires the Windows desktop')
class Desktop(unittest.TestCase):
    system = Path(os.environ.get('SystemRoot', '')) / 'System32'

    def test_the_null_device_is_nobody_to_ask(self):
        ask = 'from windows import desktop; raise SystemExit(desktop.interactive())'
        self.assertEqual(subprocess.run([sys.executable, '-c', ask], cwd=ROOT, stdin=subprocess.DEVNULL).returncode, 0)
        self.assertEqual(subprocess.run([sys.executable, '-c', ask], cwd=ROOT, input=b'').returncode, 0)

    def test_text_on_the_clipboard(self):
        if subprocess.run([str(self.system / 'clip.exe')], input=b'synthetic-key').returncode:
            self.skipTest('this session has no clipboard')
        self.assertEqual(desktop.clipboard().strip(), 'synthetic-key')

    def test_the_pc_stays_awake_only_meanwhile(self):
        def requests():
            result = subprocess.run([str(self.system / 'powercfg.exe'), '/requests'], capture_output=True)
            if result.returncode:
                self.skipTest('only administrators may list power requests')
            return result.stdout.lower()

        with desktop.awake():
            self.assertIn(b'python', requests())
        self.assertNotIn(b'python', requests())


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

    def test_the_licences_of_the_runtime_come_along(self):
        for name in ('LICENSE.txt', 'node/LICENSE', 'tzdb/LICENSE'):
            self.assertTrue((self.bundle / 'python' / name).stat().st_size, name)

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        folder = Path(temporary.name).resolve()  # TEMP may name it in the short form, which cmd.exe writes out.
        self.root = folder / 'Dafeiyu 小鱼 test'
        self.menu = folder / 'Roaming' / 'Microsoft/Windows/Start Menu/Programs'
        self.menu.mkdir(parents=True)
        self.enterContext(patch.dict(os.environ, APPDATA=str(folder / 'Roaming')))

    def cli(self, *args, expected=0, stdin=None):
        result = subprocess.run(
            [sys.executable, '-B', '-m', 'windows.lifecycle', '--root', str(self.root), *map(str, args)],
            cwd=ROOT, input=stdin or '', capture_output=True, encoding='utf-8', errors='replace', timeout=120,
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

    def batch(self, file, *args, stdin=None, expected=0):
        result = subprocess.run(
            **self.batch_command(file, *args), input=stdin or '', capture_output=True, timeout=120,
        )
        self.assertEqual(result.returncode, expected, result.stdout + result.stderr + self.logs())
        return (result.stderr if expected else result.stdout).strip()

    def state(self, active, previous=None):
        self.assertEqual(json.loads(self.cli('status').stdout), {'active': active, 'previous': previous})

    def shortcut(self, link):
        """Run what the shell reads from a link."""
        powershell = Path(os.environ['SystemRoot']) / 'System32/WindowsPowerShell/v1.0/powershell.exe'
        link = Path(link).resolve()
        found = subprocess.run(
            [str(powershell), '-NoLogo', '-NoProfile', '-NonInteractive', '-Command',
             '[Console]::OutputEncoding = [Text.Encoding]::UTF8; '
             '$link = (New-Object -ComObject Shell.Application).NameSpace($env:DAFEIYU_TEST_FOLDER)'
             '.ParseName($env:DAFEIYU_TEST_LINK).GetLink; '
             'ConvertTo-Json @($link.Path, $link.Arguments, $link.WorkingDirectory)'],
            env={**os.environ, 'DAFEIYU_TEST_FOLDER': str(link.parent), 'DAFEIYU_TEST_LINK': link.name},
            input='', capture_output=True, encoding='utf-8', errors='replace', timeout=35,
        )
        self.assertEqual(found.returncode, 0, found.stderr)
        target, arguments, folder = json.loads(found.stdout.lstrip('\ufeff'))
        self.assertEqual(Path(folder), self.root)
        return dict(args=f'"{target}" {arguments}', executable=target, cwd=folder, encoding='utf-8', errors='replace')

    @contextmanager
    def started(self, command):
        """Start her in the background and stop her at the end."""
        with subprocess.Popen(**command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE) as running:
            said = []
            try:
                yield said
            finally:
                self.batch('Manage-Dafeiyu.cmd', 'stop')
                said.extend(running.communicate(timeout=25))
            self.assertEqual(running.returncode, 0, ''.join(said) + self.logs())

    def page(self, method='GET', path='/health', body=None, **headers):
        with closing(HTTPConnection('127.0.0.1', 8000, timeout=8)) as console:
            console.request(method, path, body, headers)
            return console.getresponse().read()

    def press(self, route, **fields):
        """Use a control of the workbench as its page does."""
        token = re.search(r'name="token" content="([^"]+)"', self.page(path='/').decode('utf-8'))[1]
        return json.loads(self.page('POST', '/api/' + route, json.dumps(fields).encode(), **{
            'Origin': 'http://127.0.0.1:8000', 'X-ALuo': token, 'Content-Type': 'application/json'}))

    def health(self, seconds=60):
        """Her answer once she runs."""
        until = time.monotonic() + seconds
        while True:
            try:
                state = json.loads(self.page())
                if not state.get('starting'):
                    return state
            except (OSError, HTTPException):
                pass
            self.assertLess(time.monotonic(), until, self.logs())
            time.sleep(.2)

    def test_user_install_upgrade_rollback_and_default_uninstall(self):
        icacls = Path(os.environ['SystemRoot']) / 'System32/icacls.exe'
        # Something that only the folder above says, and that a private temporary folder would not have.
        subprocess.run([str(icacls), str(self.root.parent), '/grant', '*S-1-5-32-545:(OI)(CI)(RX)'],
                       capture_output=True, check=True)
        self.batch(self.bundle / 'Install-Dafeiyu.cmd', '--root', str(self.root))
        self.batch(self.bundle / 'Install-Dafeiyu.cmd', '--root', str(self.root))
        self.assertEqual(json.loads(self.batch('Manage-Dafeiyu.cmd', 'status'))['active'], '1.0.0')
        self.assertIn('没有可以恢复的旧版本', self.batch('Manage-Dafeiyu.cmd', 'rollback', expected=1))
        for folder in ((self.root / 'releases' / '1.0.0'), *(self.root / 'bootstrap').iterdir()):
            # The permissions of the user reach the program from the folder above, whoever installed it.
            rules = subprocess.run([str(icacls), str(folder)], capture_output=True, check=True).stdout
            self.assertIn(b'\\Users:(OI)(CI)(RX)', rules.replace(b'(I)', b''))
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
        self.state('1.0.0', '1.0.2')
        self.assertEqual(installation.vault().get('qq'), token)
        self.assertTrue((self.menu / 'Dafeiyu.lnk').is_file())
        removed = subprocess.run(**self.shortcut(self.root / 'Uninstall-Dafeiyu.lnk'), input='', capture_output=True,
                                 timeout=60)
        self.assertEqual(removed.returncode, 0, removed.stdout + removed.stderr)
        self.assertFalse((self.menu / 'Dafeiyu.lnk').exists())
        self.assertFalse((self.root / 'bootstrap').exists())
        self.assertFalse((self.root / 'releases').exists())
        self.assertFalse((self.root / 'Dafeiyu.lnk').exists())
        self.assertFalse((self.root / 'Uninstall-Dafeiyu.lnk').exists())
        self.assertFalse((self.root / lifecycle.MANAGER).exists())
        self.assertEqual((self.root / 'data' / 'kept.txt').read_bytes(), b'keep me')
        self.assertEqual(installation.vault().get('qq'), token)
        self.cli('install', self.initial, '--sha256', self.checksum)
        self.state('1.0.0')

    def worker(self):
        """The processes that run the installed release."""
        powershell = Path(os.environ['SystemRoot']) / 'System32/WindowsPowerShell/v1.0/powershell.exe'
        found = subprocess.run(
            [str(powershell), '-NoLogo', '-NoProfile', '-NonInteractive', '-Command',
             "Get-CimInstance Win32_Process -Filter \"Name='python.exe'\" | "
             "Where-Object { $_.CommandLine -like '*worker.py*' } | ForEach-Object { $_.ProcessId }"],
            input='', capture_output=True, encoding='utf-8', errors='replace', check=True, timeout=35,
        )
        return [int(number) for number in found.stdout.split()]

    def test_manual_start_stays_in_the_console_across_a_crash(self):
        self.batch(self.bundle / 'Install-Dafeiyu.cmd', '--root', str(self.root))
        with self.started(self.batch_command(lifecycle.MANAGER, 'start', '--no-browser')) as said:
            self.assertTrue(self.health()['fenced'])
            first, = self.worker()
            os.kill(first, 9)
            until = time.monotonic() + 40
            while not (now := [number for number in self.worker() if number != first]):
                self.assertLess(time.monotonic(), until, self.logs())
            self.assertTrue(self.health()['fenced'])
        self.assertEqual(len(now), 1)
        self.assertIn('请保持此窗口打开', said[0])
        self.assertIn('大肥鱼意外退出', said[1])

    def open_link(self, folder):
        command = self.shortcut(folder / 'Dafeiyu.lnk')
        self.assertTrue(command['args'].endswith(' start --tray"'), command)
        command['args'] = command['args'][:-1] + ' --no-browser"'
        # A pipe inherited by the detached manager would keep communicate() waiting.
        result = subprocess.run(**command, input='', capture_output=True, timeout=35)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr + self.logs())

    def managers(self):
        powershell = Path(os.environ['SystemRoot']) / 'System32/WindowsPowerShell/v1.0/powershell.exe'
        found = subprocess.run(
            [str(powershell), '-NoLogo', '-NoProfile', '-NonInteractive', '-Command',
             "Get-CimInstance Win32_Process -Filter \"Name='python.exe'\" | "
             "Where-Object { $_.CommandLine -like '*--tray-child*' -and "
             "$_.ExecutablePath -and $_.ExecutablePath.StartsWith($env:TEST_BOOTSTRAP, "
             "[StringComparison]::OrdinalIgnoreCase) } | ForEach-Object { $_.ProcessId }"],
            env={**os.environ, 'TEST_BOOTSTRAP': str(self.root / 'bootstrap') + os.sep},
            input='', capture_output=True, encoding='utf-8', errors='replace', check=True, timeout=35,
        )
        return [int(number) for number in found.stdout.split()]

    def test_a_closed_local_port_is_recognised(self):
        with socket.socket() as free:
            free.bind(('127.0.0.1', 0))
            address = free.getsockname()
        self.assertIs(tray.listening(address), False)
        with socket.create_server(('127.0.0.1', 0)) as server:
            self.assertIs(tray.listening(server.getsockname()), True)

    @contextmanager
    def login_server(self):
        """A loopback OneBot WebSocket answering get_login_info. state['ready'] toggles QQ login."""
        stop = threading.Event()
        state = {'ready': True, 'user_id': 900}
        server = socket.create_server(('127.0.0.1', 0))
        server.settimeout(.2)
        url = f'ws://127.0.0.1:{server.getsockname()[1]}/'

        def serve():
            while not stop.is_set():
                try:
                    peer, _ = server.accept()
                except socket.timeout:
                    continue
                except OSError:
                    return
                with peer, peer.makefile('rb') as stream:
                    try:
                        peer.settimeout(.5)
                        websocket_upgrade(peer, stream)
                        while not stop.is_set():
                            request = websocket_read(stream)
                            reply = (dict(status='ok', retcode=0, data={'user_id': state['user_id']})
                                     if state['ready'] else dict(status='failed', retcode=1, data={}))
                            websocket_send(peer, dict(echo=request['echo'], **reply))
                    except Exception:
                        pass

        thread = threading.Thread(target=serve, daemon=True)
        thread.start()
        try:
            yield url, state
        finally:
            stop.set()
            server.close()
            thread.join(3)

    def test_tray_precheck_gates_workbench_until_logged_in(self):
        self.batch(self.bundle / 'Install-Dafeiyu.cmd', '--root', str(self.root))
        url, state = self.enterContext(self.login_server())
        state['ready'] = False
        first_run.Manager(lifecycle.Installation(self.root), None).command('draft', dict(url=url, token=''))
        user = C.WinDLL('user32', use_last_error=True)
        find = _api(user, 'FindWindowW', W.HWND, W.LPCWSTR, W.LPCWSTR)
        post = _api(user, 'PostMessageW', W.BOOL, W.HWND, W.UINT, W.WPARAM, W.LPARAM)
        prompt_class = 'Dafeiyu.OneBotPrecheck'

        def eventually(condition):
            until = time.monotonic() + 60
            while not condition():
                self.assertLess(time.monotonic(), until, self.logs())
                time.sleep(.2)

        self.open_link(self.root)  # The --tray parent detaches the manager and returns at once.
        try:
            eventually(lambda: bool(find(prompt_class, None)))
            self.assertFalse((self.root / 'running.id').exists())
            self.assertEqual(self.worker(), [])
            self.assertIsNone(find(tray.CLASS, '大肥鱼'))
            self.assertTrue(post(find(prompt_class, None), 0x111, 101, 0))  # Retry while still logged out.
            time.sleep(1.5)
            self.assertFalse((self.root / 'running.id').exists())
            self.assertEqual(self.worker(), [])
            state['ready'] = True
            eventually(lambda: post(find(prompt_class, None), 0x111, 101, 0))
            self.assertTrue(self.health()['fenced'])
        finally:
            hwnd = find(prompt_class, None)
            if hwnd:
                post(hwnd, 0x111, 103, 0)
            with suppress(Exception):
                self.batch(lifecycle.MANAGER, 'stop')
            for pid in self.managers():
                with suppress(OSError):
                    os.kill(pid, 9)
        self.assertFalse((self.root / 'running.id').exists())

    def test_installed_shortcuts_and_the_notification_area(self):
        self.root = self.root.with_name('大肥鱼 & tray test')
        self.batch(self.bundle / 'Install-Dafeiyu.cmd', '--root', str(self.root))
        onebot_url, _ = self.enterContext(self.login_server())
        first_run.Manager(lifecycle.Installation(self.root), None).command(
            'draft', dict(url=onebot_url, token=''))
        generation = json.loads((self.root / 'active.json').read_bytes())['active']['manifest']
        icon = self.root / 'bootstrap' / generation / 'windows/dafeiyu.ico'
        self.assertEqual(icon.read_bytes(), (ROOT / 'windows/dafeiyu.ico').read_bytes())
        user, shell = (C.WinDLL(name, use_last_error=True) for name in ('user32', 'shell32'))
        find = _api(user, 'FindWindowW', W.HWND, W.LPCWSTR, W.LPCWSTR)
        owner = _api(user, 'GetWindowThreadProcessId', W.DWORD, W.HWND, C.POINTER(W.DWORD))
        post = _api(user, 'PostMessageW', W.BOOL, W.HWND, W.UINT, W.WPARAM, W.LPARAM)

        class Identifier(C.Structure):
            _fields_ = [('size', W.DWORD), ('window', W.HWND), ('id', W.UINT), ('guid', W.BYTE * 16)]

        rect = _api(shell, 'Shell_NotifyIconGetRect', C.c_long, C.POINTER(Identifier), C.POINTER(W.RECT))

        def eventually(condition):
            until = time.monotonic() + 60
            while not condition():
                self.assertLess(time.monotonic(), until, self.logs())
                time.sleep(.25)

        def another_worker(old):
            pids = self.worker()
            return len(pids) == 1 and old not in pids

        console = """
import ctypes, sys
from ctypes import wintypes as W
kernel, user = ctypes.WinDLL('kernel32'), ctypes.WinDLL('user32')
kernel.GetConsoleWindow.restype = W.HWND
user.IsWindowVisible.argtypes = [W.HWND]
kernel.FreeConsole()
if kernel.AttachConsole(int(sys.argv[1])):
    raise SystemExit(int(bool(user.IsWindowVisible(kernel.GetConsoleWindow()))))
"""
        for folder in (self.menu, self.root):
            with self.subTest(folder=folder):
                self.open_link(folder)
                try:
                    self.assertTrue(self.health()['fenced'])
                    pid, = self.managers()
                    hwnd = find(tray.CLASS, '大肥鱼')
                    actual = W.DWORD()
                    self.assertTrue(hwnd and owner(hwnd, C.byref(actual)))
                    self.assertEqual(actual.value, pid)
                    subprocess.run([sys.executable, '-c', console, str(pid)], check=True, timeout=25)
                    key = Identifier(C.sizeof(Identifier), hwnd, 1)

                    def registered():
                        return rect(C.byref(key), C.byref(W.RECT())) >= 0

                    # A service session may have no Explorer. Still exercise the window and all lifecycle paths.
                    if find('Shell_TrayWnd', None):
                        eventually(registered)
                    first, = self.worker()
                    run = (self.root / 'running.id').read_bytes()
                    if folder == self.menu:
                        self.open_link(self.root)
                        eventually(lambda: self.managers() == [pid])
                        self.assertEqual(self.worker(), [first])
                        os.kill(first, 9)
                        eventually(lambda: another_worker(first))
                        self.assertTrue(self.health()['fenced'])
                        self.batch(lifecycle.MANAGER, 'stop')
                    else:
                        self.assertTrue(post(hwnd, 0x111, tray.RESTART, 0))
                        eventually(lambda: another_worker(first))
                        self.assertTrue(self.health()['fenced'])
                        self.assertEqual((self.root / 'running.id').read_bytes(), run)
                        self.assertEqual(find(tray.CLASS, '大肥鱼'), hwnd)
                        self.assertTrue(post(hwnd, 0x111, tray.EXIT, 0))
                    eventually(lambda: not self.managers())
                    self.assertFalse((self.root / 'running.id').exists())
                    self.assertFalse(_api(user, 'IsWindow', W.BOOL, W.HWND)(hwnd))
                    eventually(lambda: not registered())
                    self.assertEqual(self.worker(), [])
                finally:
                    self.batch(lifecycle.MANAGER, 'stop')

    def test_closing_the_window_stops_her_cleanly(self):
        self.cli('install', self.initial, '--sha256', self.checksum)
        with subprocess.Popen([sys.executable, '-B', '-m', 'windows.lifecycle', '--root', str(self.root),
                               'start', '--no-browser'], cwd=ROOT, creationflags=subprocess.CREATE_NEW_CONSOLE) as running:
            try:
                self.health()
                self.assertTrue((self.root / 'running.id').exists())
                close = """
import ctypes, sys
from ctypes import wintypes
kernel, user = ctypes.WinDLL('kernel32'), ctypes.WinDLL('user32')
kernel.GetConsoleWindow.restype = wintypes.HWND
user.PostMessageW.argtypes = wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM
kernel.FreeConsole()
window = kernel.AttachConsole(int(sys.argv[1])) and kernel.GetConsoleWindow()
raise SystemExit(0 if window and user.PostMessageW(window, 0x10, 0, 0) else 3)
"""
                if subprocess.run([sys.executable, '-c', close, str(running.pid)], timeout=20).returncode:
                    self.skipTest('this session has no console window to close')
                try:
                    running.wait(10)
                except subprocess.TimeoutExpired:
                    # Windows ends a process 5 s after the close event, whatever its handler does.
                    self.skipTest('the window of this session does not pass on that it was closed')
            finally:
                if running.poll() is None:
                    running.kill()
                    running.wait()
                    until = time.monotonic() + 20
                    while self.worker() and time.monotonic() < until:  # It still holds files of the installation.
                        pass
        # Only the orderly end removes it.
        self.assertFalse((self.root / 'running.id').exists())
        self.assertEqual(self.worker(), [])

    def test_an_installation_on_a_drive_behind_a_junction(self):
        real, link = self.root.parent / 'moved', self.root.parent / 'user'
        real.mkdir()
        system = Path(os.environ['SystemRoot']) / 'System32'
        subprocess.run([str(system / 'cmd.exe'), '/d', '/c', 'mklink', '/j', str(link), str(real)],
                       check=True, capture_output=True)
        self.addCleanup(link.rmdir)
        self.root = link / 'Dafeiyu'
        self.batch(self.bundle / 'Install-Dafeiyu.cmd', '--root', str(self.root))
        self.assertIn('http://127.0.0.1:', self.batch('Manage-Dafeiyu.cmd', 'smoke'))
        self.assertTrue((real / 'Dafeiyu' / 'active.json').is_file())
        # The sandbox is named after the path as given, so the links must not lead around the junction.
        for file in (self.root / 'Dafeiyu.lnk', self.menu / 'Dafeiyu.lnk'):
            self.assertIn(f'"{self.root / lifecycle.MANAGER}" start', self.shortcut(file)['args'])

    def test_first_run_through_installed_page_and_current_user_vault(self):
        from test_windows_first_run import serve, TOKEN
        from windows.first_run import Manager
        self.batch(self.bundle / 'Install-Dafeiyu.cmd', '--root', str(self.root))
        installation = lifecycle.Installation(self.root)
        with socket.create_server(('127.0.0.1', 0)) as onebot, ThreadPoolExecutor(1) as pool:
            onebot.settimeout(15)
            url = f'ws://127.0.0.1:{onebot.getsockname()[1]}/'
            with installation.running():
                self.assertEqual(self.press('setup-state')['setup']['step'], 'qq')
                peer = pool.submit(serve, onebot)
                found = self.press('setup-connect', url=url, token=TOKEN)
                peer.result(10)
                self.assertNotIn(TOKEN, str([found, self.press('setup-state')]))
                self.assertNotIn(TOKEN.encode(), (self.root/'data-live/setup.json').read_bytes())
                self.assertTrue(self.press('setup-save', owner=found['friends'][0]['id'], name='', pronoun='',
                                           groups=['123'], sole=True)['restarting'])
        self.assertEqual(installation.binding()['rooms'], ['123'])
        self.assertEqual(installation.vault().get('qq'), TOKEN)
        manager = Manager(installation, lambda: None)
        key = 'synthetic-model-key'
        row = dict(id='a'*32, slot='b'*32, name='demo', base='https://example.com/v1', format='openai',
                   style='chat', model='sample')
        manager.command('stage', dict(row=row, key=key))
        manager.command('apply', row['id'])
        self.assertEqual(installation.vault().get('model'), key)
        for path in [self.root/'binding.json', *installation.vault().folder.glob('*.dpapi')]:
            for value in (TOKEN, key):
                self.assertNotIn(value.encode(), path.read_bytes())
                self.assertNotIn(value, self.logs())

    def test_manager_update_trials_the_inner_release_and_keeps_the_old_one(self):
        from platforms import official_release as feed
        from test_windows_updates import release
        installation = lifecycle.Installation(self.root, create=True)
        old, new = self.root.parent/'old.zip', self.root.parent/'new.zip'
        installation.install(old, fixture_package(self.initial, old, '1.5.0'))
        fixture_package(self.initial, new, '1.6.0')
        data = new.read_bytes()
        def chunks(url, *args):
            yield json.dumps(release(data)).encode() if url == feed.API else data

        with patch.object(feed, 'chunks', chunks), installation.running():
            self.assertTrue(self.press('update-check')['available'])
            self.assertEqual(self.press('update-start', version='1.6.0')['phase'], 'checking')
            installation.updates.job.join(120)
            self.assertEqual(installation.updates.state()['phase'], 'installing', installation.updates.state())
        self.state('1.6.0', '1.5.0')
        self.assertEqual(installation.rollback(), '1.5.0')

    def test_a_patch_is_tested_tried_installed_and_taken_back(self):
        from windows import patches
        self.cli('install', self.initial, '--sha256', self.checksum)
        installation = lifecycle.Installation(self.root)
        release = self.root/'releases'/'1.0.0'
        page = (release/'web/index.html').read_bytes().decode('utf-8')
        files = {'tests/test_added.py': 'import unittest\n\nclass Added(unittest.TestCase):\n'
                                        '    def test_added(self):\n        self.assertTrue(True)\n',
                 'web/index.html': page + '<!-- patched -->\n'}
        digest = patches.digest(files)
        home = self.root/'data-live'

        @contextmanager
        def serving(folder):
            with installation.running() as (process, _), closing(patches.Manager(installation, folder, process)) as service:
                self.assertTrue(self.health()['fenced'])
                yield process, lambda op, **fields: service.command(dict(op=op, **fields), lambda: False)

        with serving(release) as (process, call):
            proposal = home/'dev/patches/p1'
            for name, text in files.items():
                file = proposal/'files'/name
                file.parent.mkdir(parents=True, exist_ok=True)
                file.write_bytes(text.encode())
            (proposal/'meta.json').write_text(json.dumps(dict(id='p1', files=[dict(path=name) for name in files])))
            record = dict(id='p1', state='waiting_owner', digest=digest, approved=digest, check_digest=digest,
                          check={'pass': True}, check_retry=time.time() + 3600)
            (home/'selfupdate.json').write_text(json.dumps(dict(patches=dict(p1=record))))
            with patch.object(patches, 'cases', return_value=(['test_added'], [])):
                tested = call('test', patch_id='p1')
            self.assertEqual(tested['passed'], 1)
            with self.assertRaises(PermissionError):
                call('install', patch_id='p1', ticket=tested['ticket'])
            (home/'selfupdate.json').write_text(json.dumps(dict(patches=dict(p1=dict(record, state='ready')))))
            changed = call('install', patch_id='p1', ticket=tested['ticket'])['release']
            self.assertTrue(changed.startswith('patch-'))
            self.assertNotIn(b'<!-- patched -->', self.page(path='/'))
            call('restart')
            time.sleep(1)
            self.assertTrue(process.restarting())
        with serving(self.root/'releases'/changed) as (process, call):
            self.assertIn(b'<!-- patched -->', self.page(path='/'))
            self.assertEqual(call('state')['marker']['patch_id'], 'p1')
            self.assertEqual(call('rollback'), dict(mode='probation', to='1.0.0'))
        with serving(release):
            self.assertNotIn(b'<!-- patched -->', self.page(path='/'))

    def test_single_document_and_pdf_page_in_separate_jobs(self):
        from windows.file_service import Files
        from test_windows_files import package as archive, pdf_data
        release = self.root.parent / 'release'
        release.mkdir()
        package.extract(self.initial, self.checksum, release)
        files = Files(release)
        for action, data in [('convert', b'synthetic'), ('member', archive({'note.txt': 'synthetic'}))]:
            result, outputs = files.request(action, data, 'file.txt')
            self.assertTrue(result['ok'], result)
            self.assertEqual(outputs, {'0001.txt': b'synthetic'})
        result, _ = files.request('convert', pdf_data(), 'file.pdf')
        self.assertEqual(result['kind'], 'pdf')
        result, outputs = files.request('render', pdf_data(), index=1)
        self.assertEqual(result['images'], ['0001-1.jpg'])
        self.assertTrue(outputs['0001-1.jpg'].startswith(b'\xff\xd8\xff'))
        self.assertFalse(files.request('render', pdf_data(), index=2)[0]['ok'])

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

    def test_installed_suite_runs_without_network_or_a_checkout(self):
        self.batch(self.bundle / 'Install-Dafeiyu.cmd', '--root', str(self.root))
        code, result = verify_installation(lifecycle.Installation(self.root))
        self.assertEqual(code, 0, result)
        self.assertRegex(result, r'Ran \d+ tests?')

    def test_installed_decoder_reads_tiff_and_jp2_inside_appcontainer(self):
        from platforms.image_codecs import _SAMPLES
        from luo.preview_image import _windows_jpegs
        from windows.sandbox import AppContainer

        # Little-endian TIFF, one grayscale pixel, no metadata.
        tags = [(256, 4, 1), (257, 4, 1), (258, 3, 8), (259, 3, 1), (262, 3, 1),
                (273, 4, 122), (277, 3, 1), (278, 4, 1), (279, 4, 1)]
        tiff = (b'II*\0\x08\0\0\0' + struct.pack('<H', len(tags))
                + b''.join(struct.pack('<HHII', name, kind, 1, value) for name, kind, value in tags)
                + bytes(4) + b'\x7f')
        self.batch(self.bundle / 'Install-Dafeiyu.cmd', '--root', str(self.root))
        release = self.root / 'releases' / '1.0.0'
        decoder = release / 'runtime' / 'media' / 'decode.exe'
        with AppContainer() as container:
            supervisor.grant_read(release, container.sid_string())
            jp2 = _SAMPLES['jp2']
            self.assertEqual(len(_windows_jpegs(media.convert(container, decoder, 'still', jp2))), 1)
            self.assertEqual(media.convert(container, decoder, 'still', jp2[:40]), b'')
            mismatched = media.convert(container, decoder, 'still', _jp2_tlm_sot_mismatch(jp2))
            if mismatched:
                self.assertEqual(len(_windows_jpegs(mismatched)), 1)
            self.assertEqual(len(_windows_jpegs(media.convert(container, decoder, 'still', jp2))), 1)
            self.assertTrue((decoder.parent / 'OpenJPEG-LICENSE.txt').is_file())
            pictures = _windows_jpegs(media.convert(container, decoder, 'still', tiff))
            self.assertEqual(len(pictures), 1)
            self.assertEqual(media.convert(container, decoder, 'still', bytes(128)), b'')
            video = (Path(__file__).parent / 'fixtures' / 'synthetic.mp4').read_bytes()
            film = media.convert(container, decoder, 'video', video)
            if not film:
                self.fail(self.decoder_answer(container, decoder, 'video', video))
            self.assertEqual(int.from_bytes(film[:4], 'big'), 2)
            frames = _windows_jpegs(film[4:])
            self.assertEqual(len(frames), 3)
            self.assertGreater(len(set(frames)), 1)

    def decoder_answer(self, container, decoder, operation, data):
        """What the decoder itself says. The service only learns that there is no picture."""
        with (tempfile.TemporaryFile() as source, tempfile.TemporaryFile() as output,
              tempfile.TemporaryFile() as errors):
            source.write(data)
            source.seek(0)
            started = time.monotonic()
            code = container.run(decoder, [operation], directory=decoder.parent, timeout=60,
                                 stdio=(source, output, errors), service=True, memory=media.MEMORY)
            errors.seek(0)
            details = errors.read(2048).decode('ascii', 'replace').strip()
        return f'The decoder exited with 0x{code:08X} after {time.monotonic() - started:.1f} s\n{details}'

    def seen(self, picture):
        """Size of a JPEG and its colour near the left, right, upper and lower edge."""
        path = self.root.parent / 'picture.jpg'
        path.write_bytes(picture)
        powershell = Path(os.environ['SystemRoot']) / 'System32/WindowsPowerShell/v1.0/powershell.exe'
        result = subprocess.run(
            [str(powershell), '-NoLogo', '-NoProfile', '-NonInteractive', '-Command', '''
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Drawing
$p = New-Object System.Drawing.Bitmap $env:DAFEIYU_TEST_PICTURE
"$($p.Width) $($p.Height)"
foreach ($at in @((0.1, 0.5), (0.9, 0.5), (0.5, 0.1), (0.5, 0.9))) {
    $c = $p.GetPixel([int][Math]::Floor($p.Width * $at[0]), [int][Math]::Floor($p.Height * $at[1]))
    "$($c.R) $($c.G) $($c.B)"
}
$p.Dispose()
'''],
            env={**os.environ, 'DAFEIYU_TEST_PICTURE': str(path)},
            capture_output=True, encoding='utf-8', errors='replace', timeout=60,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        size, *points = [tuple(map(int, line.split())) for line in result.stdout.splitlines() if line]
        names = {'red': (255, 0, 0), 'green': (0, 255, 0), 'blue': (0, 0, 255), 'white': (255,) * 3, 'black': (0,) * 3}
        return size, [min(names, key=lambda n: sum(abs(a - b) for a, b in zip(names[n], point))) for point in points]

    def test_decoder_shows_pictures_and_clips_as_people_see_them(self):
        from luo.preview_image import _windows_jpegs
        from windows.sandbox import AppContainer

        def png(width, height, kind, row):
            part = lambda name, data: (struct.pack('>I', len(data)) + name + data
                                       + struct.pack('>I', zlib.crc32(name + data)))
            packer = zlib.compressobj(1)
            pixels = b''.join(packer.compress(b'\0' + row) for _ in range(height)) + packer.flush()
            return (b'\x89PNG\r\n\x1a\n' + part(b'IHDR', struct.pack('>IIBBBBB', width, height, 8, kind, 0, 0, 0))
                    + part(b'IDAT', pixels) + part(b'IEND', b''))

        red, blue = b'\xff\0\0', b'\0\0\xff'
        release = self.root.parent / 'release'
        release.mkdir()
        package.extract(self.initial, self.checksum, release)
        decoder = release / 'runtime' / 'media' / 'decode.exe'
        with AppContainer() as container:
            supervisor.grant_read(release, container.sid_string())

            def still(data):
                pictures = _windows_jpegs(media.convert(container, decoder, 'still', data))
                if len(pictures) != 1:
                    self.fail(self.decoder_answer(container, decoder, 'still', data))
                return pictures[0]

            def film(name):
                clip = (Path(__file__).parent / 'fixtures' / name).read_bytes()
                started = time.monotonic()
                frames = _windows_jpegs(media.convert(container, decoder, 'video', clip)[4:])
                print(f'{name}: {time.monotonic() - started:.1f} s', file=sys.stderr)
                if len(frames) != 3:
                    self.fail(self.decoder_answer(container, decoder, 'video', clip))
                return [self.seen(frame) for frame in frames]

            from test_moving_pictures import gif, RED, BLUE
            from luo import preview_image
            moving = gif([RED, BLUE]*5)
            grid = media.convert(container, decoder, 'grid', moving)
            self.assertEqual(int.from_bytes(grid[:4], 'big'), 9)
            self.assertEqual(len(_windows_jpegs(grid[4:])), 1)
            width, height, hashes = media.signature(media.convert(container, decoder, 'look', moving))
            self.assertEqual((width, height, len(hashes)), (48, 48, 3))
            long = png(1024, 4096, 2, red * 1024)
            short, = _windows_jpegs(media.convert(container, decoder, 'short', long))
            self.assertEqual(self.seen(short)[0], (768, 3072))
            movie = (Path(__file__).parent / 'fixtures/one-key-frame.mp4').read_bytes()
            pages = media.sheets(media.convert(container, decoder, 'film', movie))
            self.assertGreaterEqual(sum(map(preview_image.moments, pages)), 3)
            self.assertTrue(all(b'aluo-film:' in page[:30] for page in pages))

            # Zero scan budget still allows the first moment and then forces the
            # normal partial-output path, independent of the runner's speed.
            partial = media.sheets(media.convert(container, decoder, 'film', movie, read_ms=0))
            self.assertEqual(list(map(preview_image.moments, partial)), [1])
            self.assertTrue(self.seen(partial[0])[0][0] > 0)
            packet = media.convert(container, decoder, 'video', movie, read_ms=0)
            self.assertTrue(0 < int.from_bytes(packet[:4], 'big') <= 3600)
            frames = _windows_jpegs(packet[4:])
            self.assertEqual(len(frames), 1)
            self.assertIn(self.seen(frames[0])[1][0], ('red', 'green', 'blue'))

            plain = still(png(320, 160, 2, red * 160 + blue * 160))
            shown = self.seen(plain)
            self.assertEqual((shown[0], shown[1][:2]), ((320, 160), ['red', 'blue']))
            # A photo that a phone stored lying on its side, red end up.
            exif = b'Exif\0\0MM\0*\0\0\0\x08\0\x01\x01\x12\0\x03\0\0\0\x01\0%c\0\0\0\0\0\0'
            for orientation, size, colours in (
                (1, (320, 160), ('red', 'blue')), (3, (320, 160), ('blue', 'red')),
                (6, (160, 320), ('red', 'blue')), (8, (160, 320), ('blue', 'red')),
            ):
                with self.subTest(orientation=orientation):
                    tag = exif % orientation
                    photo = plain[:2] + b'\xff\xe1' + struct.pack('>H', len(tag) + 2) + tag + plain[2:]
                    shown, (left, right, upper, lower) = self.seen(still(photo))
                    self.assertEqual((shown, (left, right) if orientation < 5 else (upper, lower)), (size, colours))
            with self.subTest('transparent, with black stored underneath'):
                shown = self.seen(still(png(320, 160, 6, bytes(4) * 160 + b'\0\0\0\xff' * 160)))
                self.assertEqual(shown[1][:2], ['white', 'black'])
                shown = self.seen(still(png(2600, 1300, 6, bytes(4) * 1300 + b'\0\0\0\xff' * 1300)))
                self.assertEqual((shown[0], shown[1][:2]), ((1280, 640), ['white', 'black']))
            with self.subTest('50 megapixels'):
                photo = png(8160, 6120, 2, red * 4080 + blue * 4080)
                self.assertEqual(self.seen(still(photo))[0], (1280, 960))

            with self.subTest('portrait clip'):
                for size, (_, _, upper, lower) in film('portrait.mp4'):
                    self.assertEqual((size, upper, lower), ((180, 320), 'red', 'blue'))
            with self.subTest('4K clip'):
                for size, (left, right, _, _) in film('uhd.mp4'):
                    self.assertEqual((size, left, right), ((1280, 720), 'red', 'blue'))
            with self.subTest('one key frame'):
                self.assertEqual([colours[0] for _, colours in film('one-key-frame.mp4')], ['red', 'green', 'blue'])
            with self.subTest('half a minute of full HD'):
                self.assertEqual([size for size, _ in film('fullhd.mp4')], [(1280, 720)] * 3)

    def test_installed_workbench_replies_and_completes_the_lifecycle(self):
        saw_image = []

        class ModelEndpoint(BaseHTTPRequestHandler):
            def do_POST(endpoint):
                body = json.loads(endpoint.rfile.read(int(endpoint.headers['Content-Length'])))
                if (endpoint.path != '/v1/chat/completions'
                        or endpoint.headers.get('Authorization') != 'Bearer synthetic-model'
                        or body['model'] != 'fixture-native'):
                    endpoint.send_error(400)
                    return
                for message in body['messages']:
                    for part in message['content'] if isinstance(message['content'], list) else ():
                        if part.get('type') == 'image_url':
                            saw_image.append(part['image_url']['url'])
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
                with subprocess.Popen(**self.batch_command(manager, 'start', '--no-browser'), stdin=subprocess.DEVNULL,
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
                            # The clock is the real one. She would not answer while she sleeps.
                            self.health()
                            self.assertIn('rooms', self.press('online-override', room='10', hours=3))
                            websocket_send(peer, dict(
                                post_type='message', message_type='group', self_id=900, group_id=10,
                                user_id=101, message_id=55, time=int(time.time()),
                                message=[{'type': 'text', 'data': {'text': '大肥鱼，你看见纸飞机飞到哪里了吗？'}},
                                         {'type': 'image', 'data': {'file': 'fixture-plane.image'}}],
                            ))
                            while True:
                                sent = websocket_read(stream)
                                if sent['action'] == 'send_group_msg':
                                    break
                                if sent['action'] == 'get_image':
                                    self.assertEqual(sent['params'], {'file': 'fixture-plane.image'})
                                    data = {'base64': FIXTURE_PNG}
                                else:
                                    data = {}
                                websocket_send(peer, dict(status='ok', retcode=0, echo=sent['echo'], data=data))
                            self.assertEqual(sent['params']['group_id'], 10)
                            self.assertIn('它刚好落在了窗边', [part['data'].get('text') for part in sent['params']['message']])
                            self.assertIn(f'data:image/png;base64,{FIXTURE_PNG}', saw_image)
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
                            self.assertEqual(self.press('chat-owner', name='小满', pronoun='他'), dict(restarting=True))
                            # QQ stays connected until she leaves. After a lost connection the old process may
                            # come back once more before it ends.
                            with suppress(ConnectionError):
                                while stream.read1():
                                    pass
                        # She comes back by herself with the choice.
                        with onebot.accept()[0] as peer, peer.makefile('rb') as stream:
                            peer.settimeout(20)
                            self.assertEqual(websocket_upgrade(peer, stream)['authorization'], 'Bearer synthetic-qq')
                            self.health()
                        self.assertEqual(lifecycle.Installation(self.root).binding(),
                                         configuration | dict(owner_name='小满', owner_pronoun='他'))
                        live = json.loads((self.root / 'data-live' / 'live.json').read_text('utf-8'))
                        self.assertEqual(live['owner_name'], '小满')
                    finally:
                        self.batch(manager, 'stop')
                        stdout, stderr = running.communicate(timeout=25)
                    self.assertEqual(running.returncode, 0, stdout + stderr + self.logs())
                while select([onebot], [], [], 0)[0]:  # The same for the process that has just ended.
                    onebot.accept()[0].close()

                with subprocess.Popen(**self.batch_command(manager, 'restart', '--no-browser'), stdin=subprocess.DEVNULL,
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
                self.batch(manager, '--no-pause', 'uninstall')
                self.assertFalse((self.root / 'releases').exists())
                self.assertFalse((self.root / 'bootstrap').exists())
            finally:
                model.shutdown()
                model_thread.result(timeout=5)
