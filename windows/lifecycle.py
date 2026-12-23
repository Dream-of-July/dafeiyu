"""Per-user installation and version management for the Windows workbench."""
from contextlib import ExitStack, contextmanager
from getpass import getpass
from pathlib import Path
import argparse
import base64
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import uuid
import webbrowser
import zipfile

from . import package, supervisor
from .credentials import CredentialVault, MAX_SECRET, NAMES, atomic_write, plain
from platforms import native


OWNER = b'Dafeiyu Windows installation v1\n'
MANAGER = 'Manage-Dafeiyu.cmd'
SHORTCUTS = ('Dafeiyu.lnk', 'Uninstall-Dafeiyu.lnk')
BOOTSTRAP = (
    'windows/lifecycle.py', 'windows/package.py', 'windows/credentials.py',
    'windows/sandbox.py', 'windows/socket_broker.py', 'windows/supervisor.py',
    'platforms/__init__.py', 'platforms/windows.py', 'platforms/base.py',
)
ENTRY = (b'from pathlib import Path\nimport sys\nsys.path.insert(0, str(Path(__file__).resolve().parent))\n'
         b'from windows.lifecycle import command_line\nraise SystemExit(command_line())\n')


def bootstrap_files(source):
    return (*BOOTSTRAP, *(file.relative_to(source).as_posix()
                         for file in sorted((source / 'luo').glob('*.py'))))


@contextmanager
def locked(path):
    fd = native.open_file(path, os.O_RDWR | os.O_CREAT)
    with os.fdopen(fd, 'r+b'):
        try:
            native.lock_exclusive(fd)
        except OSError:
            raise OSError('Dafeiyu is running or another maintenance operation is in progress') from None
        yield


class Installation:
    def __init__(self, root, *, create=False):
        self.root = Path(root).absolute()
        self.marker = self.root / '.dafeiyu'
        self.releases = self.root / 'releases'
        self.data = self.root / 'data'
        self.state_path = self.root / 'active.json'
        self.operation = self.root / 'maintenance.lock'
        self.runtime = self.root / 'runtime.lock'
        self.running_id = self.root / 'running.id'
        self.stop_signal = self.root / 'stop.id'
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

    def _bootstrap(self, folder, reference):
        bootstrap = self.root / 'bootstrap'
        bootstrap.mkdir(exist_ok=True)
        plain(bootstrap, directory=True)
        generation = reference['manifest']
        destination = bootstrap / generation
        if destination.exists() and not self._manager_matches(folder, destination):
            generation += '-' + uuid.uuid4().hex[:12]
            destination = bootstrap / generation
        if not destination.exists():
            with tempfile.TemporaryDirectory(prefix='.manager-', dir=bootstrap) as temporary:
                stage = Path(temporary) / 'manager'
                shutil.copytree(folder / 'runtime', stage / 'python')
                for name in bootstrap_files(folder):
                    target = stage / name
                    target.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(folder / name, target)
                (stage / 'run.py').write_bytes(ENTRY)
                stage.rename(destination)
        script = (
            '@echo off\r\nsetlocal DisableDelayedExpansion\r\nchcp 65001 >nul\r\n'
            f'"%~dp0bootstrap/{generation}/python/python.exe" -I -S -B -X utf8 '
            f'"%~dp0bootstrap/{generation}/run.py" --root "%~dp0." %*\r\n'
            'set "DAFEIYU_EXIT=%errorlevel%"\r\n'
            'if not "%DAFEIYU_EXIT%"=="0" exit /b %DAFEIYU_EXIT%\r\n'
            'if /i "%~1"=="uninstall" (\r\n'
            '  rd /s /q "%~dp0bootstrap"\r\n'
            '  del /q "%~f0"\r\n'
            '  exit /b 0\r\n'
            ')\r\n'
            'exit /b 0\r\n'
        )
        atomic_write(self.root / MANAGER, script.encode('ascii'))
        self._shortcuts(destination)

    @staticmethod
    def _manager_matches(folder, destination):
        try:
            plain(destination, directory=True)
            entry = destination / 'run.py'
            plain(entry, directory=False)
            if entry.read_bytes() != ENTRY:
                return False
            paths = [(folder / name, destination / name) for name in bootstrap_files(folder)]
            paths.extend((file, destination / 'python' / file.relative_to(folder / 'runtime'))
                         for file in (folder / 'runtime').rglob('*') if file.is_file())
            for expected, target in paths:
                plain(target, directory=False)
                if package.digest_file(target) != package.digest_file(expected):
                    return False
            return True
        except (OSError, ValueError):
            return False

    def _shortcuts(self, destination):
        system = Path(os.environ['SystemRoot']) / 'System32'
        powershell = system / 'WindowsPowerShell/v1.0/powershell.exe'
        def quoted(path):
            return "'" + str(path).replace("'", "''") + "'"

        runtime = quoted(destination / 'python/python.exe')
        entry = quoted(destination / 'run.py')
        root = quoted(self.root)
        start = f"& {runtime} -I -S -B -X utf8 {entry} --root {root} start; exit $LASTEXITCODE"
        uninstall = (
            f"& {runtime} -I -S -B -X utf8 {entry} --root {root} uninstall; "
            "if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }; "
            f"Remove-Item -LiteralPath (Join-Path {root} 'bootstrap') -Force -Recurse -ErrorAction Stop; "
            f"Remove-Item -LiteralPath (Join-Path {root} '{MANAGER}') -Force -ErrorAction Stop; "
            "exit 0"
        )
        def encoded(command):
            # PowerShell's UTF-16 command argument preserves apostrophes and
            # non-ASCII characters in Windows account and installation paths.
            return base64.b64encode(command.encode('utf-16-le')).decode('ascii')

        script = (
            "$ErrorActionPreference = 'Stop'; "
            "$shell = New-Object -ComObject WScript.Shell; "
            "foreach ($name in @('Dafeiyu.lnk', 'Uninstall-Dafeiyu.lnk')) { "
            "$command = if ($name -eq 'Dafeiyu.lnk') { $env:DAFEIYU_LINK_START } else { $env:DAFEIYU_LINK_UNINSTALL }; "
            "$link = $shell.CreateShortcut((Join-Path $env:DAFEIYU_LINK_ROOT $name)); "
            "$link.TargetPath = $env:DAFEIYU_LINK_POWERSHELL; "
            "$link.Arguments = '-NoLogo -NoProfile -EncodedCommand ' + $command; "
            "$link.WorkingDirectory = $env:DAFEIYU_LINK_ROOT; $link.Save() }"
        )
        for name in SHORTCUTS:
            try:
                plain(self.root / name, directory=False)
            except FileNotFoundError:
                pass
        result = subprocess.run(
            [str(powershell), '-NoLogo', '-NoProfile', '-NonInteractive', '-Command', script],
            env={**os.environ, 'DAFEIYU_LINK_ROOT': str(self.root),
                 'DAFEIYU_LINK_POWERSHELL': str(powershell), 'DAFEIYU_LINK_START': encoded(start),
                 'DAFEIYU_LINK_UNINSTALL': encoded(uninstall)},
            capture_output=True, timeout=15,
        )
        if result.returncode:
            raise OSError('Windows could not create the Dafeiyu shortcuts')

    def _trial(self, folder):
        with supervisor.workbench(folder, self, probe=True) as (process, _):
            try:
                code = process._wait(1)
            except subprocess.TimeoutExpired:
                return
            raise supervisor.FailedStart(f'试运行期间退出（代码 {code}），请查看试运行日志')

    def binding(self):
        file = self.root / 'binding.json'
        try:
            plain(file, directory=False)
        except FileNotFoundError:
            return {'enabled': False}
        with file.open('rb') as stream:
            document = json.loads(stream.read(65537))
        if not isinstance(document, dict):
            raise ValueError('无效的 Windows 配置')
        supervisor.binding_routes(document)
        return document

    def configure(self, doc, secrets):
        if not isinstance(doc, dict) or not isinstance(secrets, dict) or secrets.keys() - set(NAMES):
            raise ValueError('无效的 Windows 配置')
        for value in secrets.values():
            CredentialVault.validate(value)
        with locked(self.operation), locked(self.runtime):
            supervisor.binding_routes(doc)
            if secrets:
                vault = self.vault(create=True)
                for name, value in secrets.items():
                    vault.set(name, value)
            atomic_write(self.root / 'binding.json', json.dumps(doc, ensure_ascii=False).encode('utf-8'))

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
                same_release = old == reference
                if old is not None and not upgrade and not same_release:
                    raise ValueError('Use upgrade to install a different release')
                if old is not None and upgrade and not same_release and (
                    package.version_parts(reference['version']) <= package.version_parts(old['version'])
                ):
                    raise ValueError('Upgrade requires a newer version; use rollback for an earlier version')
                destination = self.releases / reference['version']
                self._trial(stage)
                try:
                    package.verify(destination, reference)
                except FileNotFoundError:
                    if not destination.exists():
                        stage.rename(destination)
                    else:
                        self._repair(stage, destination)
                except (ValueError, OSError):
                    self._repair(stage, destination)
                self._bootstrap(destination, reference)
                if not same_release:
                    self._activate(reference, old)
            return reference['version']

    @staticmethod
    def _repair(stage, destination):
        plain(destination, directory=True)
        quarantine = stage.with_name('damaged')
        destination.rename(quarantine)
        try:
            stage.rename(destination)
        except OSError:
            quarantine.rename(destination)
            raise

    def rollback(self, *, failed=None):
        with locked(self.operation), locked(self.runtime):
            state = self._state()
            previous = state['previous']
            if failed is not None and (failed != state['active'] or previous is None):
                return None
            if previous is None:
                raise ValueError('No earlier release to restore')
            folder = self._release(previous)
            self._trial(folder)
            self._bootstrap(folder, previous)
            self._activate(previous, state['active'] if failed is None else None)
            return previous['version']

    def _stop_requested(self, run_id):
        try:
            plain(self.stop_signal, directory=False)
            return self.stop_signal.read_bytes() == run_id
        except FileNotFoundError:
            return False

    @contextmanager
    def running(self, *, probe=False):
        # Keep startup selection and lock acquisition atomic relative to an upgrade.
        with locked(self.runtime), ExitStack() as service:
            run_id = uuid.uuid4().hex.encode('ascii')
            if not probe:
                atomic_write(self.running_id, run_id)
                service.callback(self.running_id.unlink, missing_ok=True)
            options = dict(probe=probe, stop_requested=lambda: self._stop_requested(run_id))
            state = self._state()
            try:
                try:
                    folder = self._release(state['active'])
                except (OSError, ValueError) as error:
                    raise supervisor.FailedStart('当前安装不完整，请尝试修复') from error
                ready = service.enter_context(supervisor.workbench(folder, self, **options))
            except supervisor.FailedStart:
                previous = state['previous']
                if previous is None:
                    raise
                folder = self._release(previous)
                print('当前版本无法启动，正在恢复上一版本', file=sys.stderr, flush=True)
                ready = service.enter_context(supervisor.workbench(folder, self, **options))
                self._bootstrap(folder, previous)
                self._activate(previous, None)
            yield ready

    def stop(self):
        try:
            plain(self.running_id, directory=False)
            run_id = self.running_id.read_bytes()
        except FileNotFoundError:
            return
        atomic_write(self.stop_signal, run_id)
        deadline = time.monotonic() + 18
        while time.monotonic() < deadline:
            try:
                with locked(self.runtime):
                    return
            except OSError:
                time.sleep(.2)
        raise OSError('大肥鱼仍在收尾，请稍后重试')

    def start(self, *, browser):
        with self.running() as (process, url):
            version = self._state()['active']
            probation = time.monotonic() + 30
            print(url, flush=True)
            if browser:
                webbrowser.open(url)
            code = process.wait()
        if code:
            print(f'大肥鱼意外退出（代码 {code}），请查看启动日志', file=sys.stderr)
            if time.monotonic() < probation:
                restored = self.rollback(failed=version)
                if restored is not None:
                    print(f'试运行期间意外退出，已恢复版本 {restored}', file=sys.stderr, flush=True)
                    return self.start(browser=browser)
        return code

    def setup(self, *, from_stdin=False):
        if from_stdin:
            doc, credentials = json.loads(sys.stdin.read(65537))
        else:
            print('大肥鱼首次设置。请先启动 OneBot 11，并停止旧端的发送功能。')
            owner = input('你的 QQ 号：').strip()
            bot = input('机器人 QQ 号：').strip()
            rooms = input('要授权的群号（多个群用逗号分开）：').replace('，', ',')
            address = input('OneBot WebSocket 地址（ws://127.0.0.1:端口）：').strip()
            lane = input('模型服务 [1 OpenAI / 2 Anthropic / 3 本机 / 4 其他 HTTPS 服务]：').strip()
            provider = {'consent': True}
            if lane in ('1', '2'):
                provider['lane'] = {'1': 'terra', '2': 'claude'}[lane]
                provider['model'] = supervisor.liveconfig.MODELS[provider['lane']]
            elif lane == '3':
                provider.update(lane='local', base=input('本机模型地址（http://127.0.0.1:端口/v1）：').strip(),
                                model=input('本机模型名称：').strip())
            elif lane == '4':
                from luo.api_profiles import base_url

                formats = {'1': 'chat', '2': 'responses', '3': 'messages'}
                style = input('接口格式 [1 Chat Completions / 2 Responses / 3 Messages]：').strip()
                if style not in formats:
                    raise ValueError('请选择接口格式 1、2 或 3')
                provider.update(lane='custom', style=formats[style],
                                base=base_url(input('模型服务 HTTPS 地址：').strip()),
                                model=input('模型名称：').strip())
            else:
                raise ValueError('请选择模型服务 1、2、3 或 4')
            doc = dict(enabled=True, send=True, old_sender_stopped=True, owner=owner, bot=bot,
                       rooms=[room.strip() for room in rooms.split(',')], url=address, provider=provider)
            credentials = {}
            model = getpass('模型密钥（本机服务无需密钥时可留空）：')
            qq = getpass('OneBot 访问令牌（未设置时可留空）：')
            if model:
                provider['key'] = {'file': 'model.secret'}
                credentials['model'] = model
            if qq:
                doc['access'] = {'file': 'snowluma.secret'}
                credentials['qq'] = qq
            if input('已停用旧端发送，并授权使用上述模型？[y/N]：').strip().lower() != 'y':
                return False
        self.configure(doc, credentials)
        print('设置已保存。', flush=True)
        return True

    def vault(self, *, create=False):
        if create:
            native.private_mkdir(self.data)
        plain(self.data, directory=True)
        folder = self.data / 'credentials'
        if create:
            native.private_mkdir(folder)
        return CredentialVault(folder)

    def uninstall(self):
        with locked(self.operation), locked(self.runtime):
            self._state()
            self.state_path.unlink(missing_ok=True)
            # A profile's data and vault deliberately stay available for a reinstall.
            bootstrap = self.root / 'bootstrap'
            bundled = Path(sys.executable).resolve().is_relative_to(bootstrap.resolve())
            for name in SHORTCUTS if bundled else (MANAGER, *SHORTCUTS):
                (self.root / name).unlink(missing_ok=True)
            for folder in (self.releases,) if bundled else (self.releases, bootstrap):
                try:
                    plain(folder, directory=True)
                except FileNotFoundError:
                    continue
                shutil.rmtree(folder)


def command_line(argv=None):
    parser = argparse.ArgumentParser(description='大肥鱼 Windows 安装和后台管理')
    parser.add_argument('--root', type=Path)
    commands = parser.add_subparsers(dest='command', required=True)
    for action in ('install', 'upgrade'):
        sub = commands.add_parser(action)
        sub.add_argument('package', type=Path)
        sub.add_argument('--sha256', required=True)
    for action in ('start', 'restart'):
        commands.add_parser(action).add_argument('--no-browser', action='store_true')
    commands.add_parser('setup').add_argument('--stdin', action='store_true')
    for action in ('rollback', 'status', 'smoke', 'stop', 'uninstall'):
        commands.add_parser(action)
    for action in ('credential-set', 'credential-status', 'credential-delete'):
        sub = commands.add_parser(action)
        sub.add_argument('name', choices=NAMES)
        if action == 'credential-set':
            sub.add_argument('--stdin', action='store_true')
    args = parser.parse_args(argv)
    if sys.platform != 'win32':
        parser.error('Use this entry point on Windows')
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
            with installation.running(probe=True) as (_, url):
                print(url)
        elif args.command in ('start', 'restart'):
            if args.command == 'restart':
                installation.stop()
            if not args.no_browser and sys.stdin.isatty() and not installation.binding()['enabled']:
                if not installation.setup():
                    return 0
            return installation.start(browser=not args.no_browser)
        elif args.command == 'stop':
            installation.stop()
        elif args.command == 'setup':
            installation.setup(from_stdin=args.stdin)
        elif args.command == 'uninstall':
            installation.uninstall()
        else:
            with locked(installation.operation), locked(installation.runtime):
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
    except (OSError, ValueError, EOFError, subprocess.TimeoutExpired, zipfile.BadZipFile) as error:
        parser.exit(1, f'{error}\n')
    except KeyboardInterrupt:
        return 0
    return 0


if __name__ == '__main__':
    raise SystemExit(command_line())
