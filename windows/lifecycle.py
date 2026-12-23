"""Per-user installation and version management for the Windows workbench."""
from contextlib import ExitStack, contextmanager
from getpass import getpass
from http.client import HTTPConnection, HTTPException
from pathlib import Path
from queue import Empty, Queue
import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import webbrowser
import zipfile

from . import package
from .credentials import CredentialVault, MAX_SECRET, NAMES, atomic_write, plain


OWNER = b'Dafeiyu Windows installation v1\n'
MANAGER = 'Manage-Dafeiyu.cmd'
SHORTCUTS = ('Dafeiyu.lnk', 'Uninstall-Dafeiyu.lnk')
BOOTSTRAP = ('lifecycle.py', 'package.py', 'credentials.py')


@contextmanager
def locked(path):
    import msvcrt

    try:
        plain(path, directory=False)
    except FileNotFoundError:
        pass
    with path.open('a+b') as stream:
        stream.seek(0)
        try:
            msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            raise OSError('Dafeiyu is running or another maintenance operation is in progress') from None
        try:
            yield
        finally:
            stream.seek(0)
            msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)


@contextmanager
def workbench(folder):
    """Start the installed entry point and verify both the HTML and demo data."""
    command = [sys.executable, '-E', '-s', '-B', str(folder / 'scripts' / 'ui_preview.py'),
               '--port', '0', '--scenario', 'live']
    with subprocess.Popen(command, cwd=folder, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL, encoding='utf-8', errors='replace') as process:
        try:
            output = Queue()
            threading.Thread(target=lambda: output.put(process.stdout.readline()), daemon=True).start()
            try:
                line = output.get(timeout=15)
            except Empty:
                raise OSError('The candidate workbench did not start') from None
            ready = re.fullmatch(r'合成预览  http://127\.0\.0\.1:(\d+)/\s*', line)
            if ready is None or process.poll() is not None:
                raise OSError('The candidate workbench did not start')
            port = int(ready[1])
            client = HTTPConnection('127.0.0.1', port, timeout=4)
            try:
                for path, expected in (
                    ('/', b'<script src="/local-view.js">'),
                    ('/local-view.js', b'window.localView = '),
                ):
                    client.request('GET', path)
                    response = client.getresponse()
                    if response.status != 200 or expected not in response.read(2 * 1024 * 1024):
                        raise OSError('The candidate workbench failed its readiness check')
            except HTTPException:
                raise OSError('The candidate workbench failed its HTTP check') from None
            finally:
                client.close()
            if process.poll() is not None:
                raise OSError('The candidate workbench exited during its readiness check')
            yield process, f'http://127.0.0.1:{port}/'
        finally:
            if process.poll() is None:
                process.terminate()
                process.wait(timeout=5)


class Installation:
    def __init__(self, root, *, create=False):
        self.root = Path(root).absolute()
        self.marker = self.root / '.dafeiyu'
        self.releases = self.root / 'releases'
        self.data = self.root / 'data'
        self.state_path = self.root / 'active.json'
        self.operation = self.root / 'maintenance.lock'
        self.runtime = self.root / 'runtime.lock'
        if create:
            self.root.mkdir(parents=True, exist_ok=True)
        plain(self.root, directory=True)
        try:
            plain(self.marker, directory=False)
        except FileNotFoundError:
            if not create or any(self.root.iterdir()):
                raise ValueError('The directory is not a Dafeiyu installation') from None
            with self.marker.open('xb') as stream:
                stream.write(OWNER)
        with self.marker.open('rb') as stream:
            if stream.read(len(OWNER) + 1) != OWNER:
                raise ValueError('Foreign installation marker')

    def _state(self):
        try:
            plain(self.state_path, directory=False)
        except FileNotFoundError:
            return {'active': None, 'previous': None}
        with self.state_path.open('rb') as stream:
            state = json.loads(stream.read(4097))
        if not isinstance(state, dict) or state.keys() != {'active', 'previous'} or state['active'] is None:
            raise ValueError('Invalid or unsupported version state')
        for entry in state.values():
            if entry is None:
                continue
            if (not isinstance(entry, dict) or entry.keys() != {'version', 'manifest'}
                    or not isinstance(entry['manifest'], str) or not package.DIGEST.fullmatch(entry['manifest'])):
                raise ValueError('Invalid release reference')
            package.version_parts(entry['version'])
        if state['previous'] == state['active']:
            raise ValueError('Invalid rollback reference')
        return state

    def _activate(self, active, previous):
        document = json.dumps({'active': active, 'previous': previous}, separators=(',', ':'))
        atomic_write(self.state_path, document.encode('utf-8'))

    def _release(self, reference):
        if reference is None:
            raise ValueError('No installed active release')
        plain(self.releases, directory=True)
        folder = self.releases / reference['version']
        package.verify(folder, reference)
        return folder

    def _bootstrap(self):
        bootstrap = self.root / 'bootstrap'
        bootstrap.mkdir(exist_ok=True)
        plain(bootstrap, directory=True)
        module = bootstrap / 'windows'
        module.mkdir(exist_ok=True)
        plain(module, directory=True)
        for name in BOOTSTRAP:
            source = Path(__file__).with_name(name)
            destination = module / name
            if source.absolute() != destination:
                atomic_write(destination, source.read_bytes())
        atomic_write(bootstrap / 'run.py',
                     b'from windows.lifecycle import command_line\nraise SystemExit(command_line())\n')
        executable = sys.executable.replace('%', '%%')
        script = (
            '@echo off\r\nsetlocal DisableDelayedExpansion\r\n'
            'if /i "%~1"=="uninstall" (echo Open Uninstall-Dafeiyu.lnk to uninstall. & exit /b 1)\r\n'
            f'"{executable}" -E -s -B "%~dp0bootstrap/run.py" --root "%~dp0." %*\r\n'
            'exit /b %errorlevel%\r\n'
        )
        # cmd.exe uses the system code page for a batch file.
        atomic_write(self.root / MANAGER, script.encode('mbcs'))
        self._shortcuts(bootstrap / 'run.py')

    def _shortcuts(self, entry):
        # A shortcut is resolved before the target runs, so the uninstaller
        # can remove it without deleting a batch file still being interpreted.
        powershell = (Path(os.environ['SystemRoot']) /
                      'System32/WindowsPowerShell/v1.0/powershell.exe')
        script = (
            "$ErrorActionPreference = 'Stop'; "
            "$shell = New-Object -ComObject WScript.Shell; "
            "foreach ($name in @('Dafeiyu.lnk', 'Uninstall-Dafeiyu.lnk')) { "
            "$action = if ($name -eq 'Dafeiyu.lnk') { 'start' } else { 'uninstall' }; "
            "$link = $shell.CreateShortcut((Join-Path $env:DAFEIYU_LINK_ROOT $name)); "
            "$link.TargetPath = $env:DAFEIYU_LINK_PYTHON; "
            "$link.Arguments = $env:DAFEIYU_LINK_ARGS + ' ' + $action; "
            "$link.WorkingDirectory = $env:DAFEIYU_LINK_ROOT; $link.Save() }"
        )
        for name in SHORTCUTS:
            try:
                plain(self.root / name, directory=False)
            except FileNotFoundError:
                pass
        result = subprocess.run(
            [str(powershell), '-NoLogo', '-NoProfile', '-NonInteractive', '-Command', script],
            env={**os.environ, 'DAFEIYU_LINK_ROOT': str(self.root), 'DAFEIYU_LINK_PYTHON': sys.executable,
                 'DAFEIYU_LINK_ARGS': subprocess.list2cmdline(
                     ['-E', '-s', '-B', str(entry), '--root', str(self.root)]
                 )},
            capture_output=True, timeout=15,
        )
        if result.returncode:
            raise OSError('Windows could not create the Dafeiyu shortcuts')

    def install(self, archive, checksum, *, upgrade=False):
        with locked(self.operation), locked(self.runtime):
            state = self._state()
            old = state['active']
            if upgrade and old is None:
                raise ValueError('Install a release before upgrading')
            self.releases.mkdir(exist_ok=True)
            plain(self.releases, directory=True)
            with tempfile.TemporaryDirectory(prefix='.stage-', dir=self.releases) as temporary:
                stage = Path(temporary) / 'release'
                stage.mkdir()
                reference = package.extract(archive, checksum, stage)
                package.verify(stage, reference)
                if old is not None and not upgrade:
                    if old != reference:
                        raise ValueError('Use upgrade to install a different release')
                    with workbench(self._release(old)):
                        pass
                    self._bootstrap()
                    return old['version']
                if old is not None and package.version_parts(reference['version']) <= package.version_parts(old['version']):
                    raise ValueError('Upgrade requires a newer version; use rollback for an earlier version')
                destination = self.releases / reference['version']
                try:
                    plain(destination, directory=True)
                except FileNotFoundError:
                    already_staged = False
                else:
                    # Recover an interrupted promotion only for the same verified package.
                    package.verify(destination, reference)
                    already_staged = True
                with workbench(stage):
                    pass
                if not already_staged:
                    stage.rename(destination)
                if old is None:
                    self._bootstrap()
                self._activate(reference, old)
            return reference['version']

    def rollback(self):
        with locked(self.operation), locked(self.runtime):
            state = self._state()
            previous = state['previous']
            if previous is None:
                raise ValueError('No earlier release to restore')
            with workbench(self._release(previous)):
                pass
            self._activate(previous, state['active'])
            return previous['version']

    @contextmanager
    def running(self):
        # Keep startup selection and lock acquisition atomic relative to an upgrade.
        with locked(self.runtime), ExitStack() as service:
            state = self._state()
            try:
                folder = self._release(state['active'])
                ready = service.enter_context(workbench(folder))
            except (OSError, ValueError):
                previous = state['previous']
                if previous is None:
                    raise
                ready = service.enter_context(workbench(self._release(previous)))
                self._activate(previous, None)
            yield ready

    def start(self, *, browser):
        with self.running() as (process, url):
            print(url, flush=True)
            if browser:
                webbrowser.open(url)
            return process.wait()

    def vault(self, *, create=False):
        if create:
            self.data.mkdir(exist_ok=True)
        plain(self.data, directory=True)
        folder = self.data / 'credentials'
        if create:
            folder.mkdir(exist_ok=True)
        return CredentialVault(folder)

    def uninstall(self):
        with locked(self.operation), locked(self.runtime):
            self._state()
            self.state_path.unlink(missing_ok=True)
            # A profile's data and vault deliberately stay available for a reinstall.
            for name in (MANAGER, *SHORTCUTS):
                (self.root / name).unlink(missing_ok=True)
            for folder in (self.releases, self.root / 'bootstrap'):
                try:
                    plain(folder, directory=True)
                except FileNotFoundError:
                    continue
                shutil.rmtree(folder)


def command_line(argv=None):
    parser = argparse.ArgumentParser(description='Manage the per-user Windows Dafeiyu workbench')
    parser.add_argument('--root', type=Path)
    commands = parser.add_subparsers(dest='command', required=True)
    for action in ('install', 'upgrade'):
        sub = commands.add_parser(action)
        sub.add_argument('package', type=Path)
        sub.add_argument('--sha256', required=True)
    start = commands.add_parser('start')
    start.add_argument('--no-browser', action='store_true')
    for action in ('rollback', 'status', 'smoke', 'uninstall'):
        commands.add_parser(action)
    for action in ('credential-set', 'credential-status', 'credential-delete'):
        sub = commands.add_parser(action)
        sub.add_argument('name', choices=NAMES)
        if action == 'credential-set':
            sub.add_argument('--stdin', action='store_true')
    args = parser.parse_args(argv)
    if sys.platform != 'win32':
        parser.error('Use this entry point on Windows')
    if sys.version_info < (3, 11):
        parser.error('Install Python 3.11 or later before running the Windows installer')
    root = args.root or Path(os.environ['LOCALAPPDATA']) / 'Dafeiyu'
    try:
        installation = Installation(root, create=args.command == 'install')
        if args.command in ('install', 'upgrade'):
            print(installation.install(args.package, args.sha256, upgrade=args.command == 'upgrade'))
        elif args.command == 'rollback':
            print(installation.rollback())
        elif args.command == 'status':
            state = installation._state()
            print(json.dumps({key: value['version'] if value else None for key, value in state.items()}))
        elif args.command == 'smoke':
            with installation.running() as (_, url):
                print(url)
        elif args.command == 'start':
            return installation.start(browser=not args.no_browser)
        elif args.command == 'uninstall':
            installation.uninstall()
        else:
            with locked(installation.operation):
                try:
                    vault = installation.vault(create=args.command == 'credential-set')
                except FileNotFoundError:
                    vault = None
                if args.command == 'credential-set':
                    if not args.stdin and not sys.stdin.isatty():
                        raise ValueError('Use --stdin for non-interactive credential input')
                    value = (sys.stdin.readline(MAX_SECRET + 2).rstrip('\r\n') if args.stdin
                             else getpass('Access token: '))
                    vault.set(args.name, value)
                elif args.command == 'credential-status':
                    print('configured' if vault is not None and vault.contains(args.name) else 'missing')
                elif vault is not None:
                    vault.delete(args.name)
    except (OSError, ValueError, subprocess.TimeoutExpired, zipfile.BadZipFile) as error:
        parser.exit(1, f'{error}\n')
    except KeyboardInterrupt:
        return 0
    return 0


if __name__ == '__main__':
    raise SystemExit(command_line())
