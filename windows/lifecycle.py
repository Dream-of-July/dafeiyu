"""Per-user installation and version management for the Windows workbench."""
from contextlib import ExitStack, contextmanager, suppress
from getpass import getpass
from hashlib import sha256
from http.client import HTTPException
from io import BytesIO
from pathlib import Path
import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time
import uuid
import webbrowser
import zipfile


def complete(manager):
    """Bring the files of this manager that are missing. Versions before 1.1 only copy those that they know."""
    last = manager / 'windows/tray.py'
    icon = manager / 'windows/dafeiyu.ico'
    if manager.parent.name != 'bootstrap' or (last.exists() and icon.exists()):
        return
    for manifest in (manager.parent.parent / 'releases').glob('*/release.json'):
        # The folder of a manager has the name of the release that it belongs to.
        if (not re.fullmatch(r'[0-9]+\.[0-9]+\.[0-9]+', manifest.parent.name)
                or sha256(manifest.read_bytes()).hexdigest() != manager.name.partition('-')[0]):
            continue
        release = manifest.parent
        from .package import ICON
        if not icon.exists() and (release / ICON).is_file():
            shutil.copyfile(release / ICON, icon)
        if last.exists():
            return
        files = {file.relative_to(release) for folder in ('windows', 'platforms', 'luo')
                 for file in (release / folder).glob('*.py')}
        for name in sorted(files, key=lambda name: manager / name == last):
            if not (manager / name).exists() or manager / name == last:
                shutil.copyfile(release / name, manager / name)


complete(Path(__file__).resolve().parent.parent)
from . import desktop, package, patch_state, supervisor, tray
from .credentials import CredentialVault, MAX_SECRET, NAMES, atomic_write, plain
from platforms import native
from platforms.base import patiently


OWNER = b'Dafeiyu Windows installation v1\n'
MANAGER = 'Manage-Dafeiyu.cmd'
STARTUP = 45  # Seconds, more than supervisor._ready allows.
SHORTCUTS = ('Dafeiyu.lnk', 'Uninstall-Dafeiyu.lnk')
CHOICES = {'rooms', 'aliases', 'owner', 'owner_name', 'owner_pronoun'}
PATIENCE = 10  # seconds for a virus scanner to finish with new files
PROBATION = 30
ENTRY = (b'from pathlib import Path\nimport sys\nsys.path.insert(0, str(Path(__file__).resolve().parent))\n'
         b'from windows.lifecycle import command_line\nraise SystemExit(command_line())\n')


def bootstrap_files(source):
    """Only the official installer supplies the manager's private Python packages."""
    if source.name.startswith('patch-'):
        raise PermissionError('worker snapshot cannot supply a manager')
    files = tuple(file.relative_to(source).as_posix()
                  for folder in ('windows', 'platforms', 'luo') for file in sorted((source / folder).glob('*.py')))
    return files + (('windows/dafeiyu.ico',) if (source / 'windows/dafeiyu.ico').is_file() else ())


class TrialFailed(OSError):
    """The live candidate lost health or never recovered its QQ connection."""


class Busy(OSError):
    """Another process holds the lock."""


@contextmanager
def locked(path):
    fd = native.open_file(path, os.O_RDWR | os.O_CREAT)
    with os.fdopen(fd, 'r+b'):
        try:
            native.lock_exclusive(fd)
        except OSError:
            raise Busy('大肥鱼正在运行，或另一项维护操作尚未完成。请先停止大肥鱼') from None
        yield


@contextmanager
def scratch(folder, prefix):
    """A temporary folder with the permissions of its parent.

    TemporaryDirectory only admits administrators and the creator, and a rename keeps that. After an
    installation by an administrator the user could not open the program.
    """
    path = folder / (prefix + uuid.uuid4().hex)
    path.mkdir()
    try:
        yield path
    finally:
        shutil.rmtree(path, ignore_errors=True)  # What a scanner still holds is removed after a later update.


def rest(seconds, stopping):
    """Wait, and report whether to go on."""
    until = time.monotonic() + seconds
    while not stopping():
        if time.monotonic() >= until:
            return True
        time.sleep(.2)
    return False


class Installation:
    def __init__(self, root, *, create=False):
        # The name of the sandbox belongs to the path as given, and existing data admits only that sandbox.
        # So everything that starts her later must give the same path.
        self.given = Path(root).absolute()
        self.profile = sha256(os.fsencode(str(self.given).casefold())).hexdigest()[:32]
        if create:
            self.given.mkdir(parents=True, exist_ok=True)
        # The user folder may be on another drive behind a junction. Below it none is accepted.
        self.root = self.given.resolve()
        self.marker = self.root / '.dafeiyu'
        self.releases = self.root / 'releases'
        self.data = self.root / 'data'
        self.state_path = self.root / 'active.json'
        self.operation = self.root / 'maintenance.lock'
        self.runtime = self.root / 'runtime.lock'
        self.running_id = self.root / 'running.id'
        self.stop_signal = self.root / 'stop.id'
        self.confirmed = self.root / 'confirmed.id'
        plain(self.root, directory=True)
        try:
            plain(self.marker, directory=False)
        except FileNotFoundError:
            if not create or any(self.root.iterdir()):
                raise ValueError(f'{self.root} 不是大肥鱼的安装目录') from None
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
            if (not isinstance(entry, dict) or entry.keys() not in (
                    {'version', 'manifest'}, {'version', 'manifest', 'patch', 'at'})
                    or not isinstance(entry['manifest'], str) or not package.DIGEST.fullmatch(entry['manifest'])):
                raise ValueError('Invalid release reference')
            package.version_parts(entry['version'])
            if 'patch' in entry and (not isinstance(entry['patch'], str)
                    or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,79}', entry['patch'])
                    or type(entry['at']) not in (float, int)):
                raise ValueError('invalid worker reference')
        if state['previous'] == state['active']:
            raise ValueError('Invalid rollback reference')
        return state

    def _adopt_official(self):
        """An older updater may have installed this manager without writing official.json."""
        manager = Path(__file__).resolve().parents[1]
        if manager.parent != self.root/'bootstrap' or patch_state.official(self):
            return
        for ref in self._state().values():
            if ref and 'patch' not in ref and ref['manifest'] == manager.name.partition('-')[0]:
                self._release(ref)
                atomic_write(self.root/'official.json', json.dumps(ref).encode())
                return

    def _trial_record(self):
        path = self.root / 'probation.json'
        plain(path, directory=False)
        with path.open('rb') as stream:
            trial = json.loads(stream.read(4097))
        if not isinstance(trial, dict) or type(trial.get('connected')) is not bool:
            raise ValueError('invalid baseline')
        return trial

    def _baseline(self, state):
        # Keep active.json compatible with managers from earlier releases.
        try:
            try:
                trial = self._trial_record()
            except FileNotFoundError:
                try:
                    plain(self.confirmed, directory=False)
                except FileNotFoundError:
                    return None
                with self.confirmed.open('rb') as stream:
                    if stream.read(80) == b'pending:' + state['active']['manifest'].encode('ascii'):
                        raise ValueError('missing baseline')
                return None
            if trial.get('state') == state:
                return trial['connected']
            if self.confirmed.read_bytes() == b'pending:' + state['active']['manifest'].encode('ascii'):
                raise ValueError('mismatched baseline')
        except (OSError, ValueError, RecursionError) as error:
            raise TrialFailed('无法核实更新前的 QQ 连接状态') from error
        return None

    def _activate(self, active, previous, *, before=None):
        if before is not None:
            trial = dict(state=dict(active=active, previous=previous), connected=before)
            atomic_write(self.root / 'probation.json', json.dumps(trial).encode())
            atomic_write(self.confirmed, b'pending:' + active['manifest'].encode('ascii'))
        document = json.dumps({'active': active, 'previous': previous}, separators=(',', ':'))
        atomic_write(self.state_path, document.encode('utf-8'))

    def _release(self, reference):
        if reference is None:
            raise ValueError('还没有安装大肥鱼')
        plain(self.releases, directory=True)
        folder = self.releases / patch_state.name(reference)
        package.verify(folder, reference)
        return folder

    def _bootstrap(self, folder, reference):
        """Only verified official packages at their canonical version path may supply code."""
        if 'patch' in reference or folder != self.releases / reference['version']:
            raise PermissionError('invalid manager source')
        package.verify(folder, reference)
        bootstrap = self.root / 'bootstrap'
        bootstrap.mkdir(exist_ok=True)
        plain(bootstrap, directory=True)
        manifest = package.read_manifest((folder / package.MANIFEST).read_bytes())['files']
        runtime = {name: manifest[name]['sha256'] for name in sorted(manifest) if name.startswith('runtime/')
                   and not name.startswith(('runtime/node/', 'runtime/media/', 'runtime/tzdb/', 'runtime/acceptance/'))}
        # Firewall rules name the full path of python.exe, so it only changes together with Python itself.
        python = 'python-' + sha256(json.dumps(runtime).encode('ascii')).hexdigest()[:16]
        python = self._place(bootstrap, python, {name.removeprefix('runtime/'): folder / name for name in runtime})
        files = {name: folder / name for name in bootstrap_files(folder)}
        if package.ICON in manifest:
            files['windows/dafeiyu.ico'] = folder / package.ICON
        generation = self._place(bootstrap, reference['manifest'], {'run.py': ENTRY, **files})
        entry = (f'"%~dp0bootstrap/{python}/python.exe" -I -S -B -X utf8 '
                 f'"%~dp0bootstrap/{generation}/run.py" --root "%~dp0."')
        # cmd.exe reads a script line by line, and a rollback replaces this one while it runs. So the
        # line that starts the manager also ends the script, and nothing is read after it.
        script = (
            '@echo off\r\nsetlocal DisableDelayedExpansion\r\nchcp 65001 >nul\r\n'
            'if /i "%~1"=="--no-pause" if /i "%~2"=="uninstall" goto remove\r\n'
            'if /i not "%~1"=="uninstall" goto run\r\n'
            ':remove\r\n'
            f'{entry} uninstall --launcher-cleanup\r\n'
            'if errorlevel 3 goto broken\r\n'
            'if not errorlevel 0 goto broken\r\n'
            'if errorlevel 1 exit /b 1\r\n'
            # A scanner may still hold one of the files.
            'for /l %%i in (1,1,10) do if exist "%~dp0bootstrap" '
            '(rd /s /q "%~dp0bootstrap" 2>nul & if exist "%~dp0bootstrap" ping -n 2 127.0.0.1 >nul)\r\n'
            'if exist "%~dp0bootstrap" exit /b 1\r\n'
            'exit /b 0\r\n'
            ':run\r\n'
            # The codes are written out because "cmd /c" may report 0 after a bare "exit /b" in such a line.
            f'{entry} %* & if errorlevel 3 (goto broken) else if errorlevel 2 (exit /b 2) '
            'else if errorlevel 1 (exit /b 1) else if errorlevel 0 exit /b 0\r\n'
            ':broken\r\n'
            'if %errorlevel% equ -1073741510 exit /b 1\r\n'  # Ended by Ctrl+C
            'echo 大肥鱼的管理程序无法运行，请重新运行安装包里的 Install-Dafeiyu.cmd。& pause & exit /b 1\r\n'
        )
        atomic_write(self.root / MANAGER, script.encode('utf-8'))
        try:
            self._shortcuts(bootstrap / generation / 'windows')
        except (OSError, ValueError) as error:
            print(f'没有创建快捷方式：{error}\n要打开大肥鱼，请运行 "{self.given / MANAGER}" start', file=sys.stderr)
        return {python, generation}

    def _place(self, bootstrap, name, files):
        """Put files into a folder of this name, or of a similar one if a damaged folder has the name."""
        if (bootstrap / name).exists():
            if self._intact(bootstrap / name, files):
                return name
            name += '-' + uuid.uuid4().hex[:12]
        with scratch(bootstrap, '.manager-') as temporary:
            stage = temporary / 'manager'
            for target, source in files.items():
                (stage / target).parent.mkdir(parents=True, exist_ok=True)
                with (BytesIO(source) if isinstance(source, bytes) else source.open('rb')) as read, \
                        (stage / target).open('xb') as write:
                    shutil.copyfileobj(read, write)
                    # Nothing checks these files at start, so a power cut must not leave an empty one.
                    write.flush()
                    os.fsync(write.fileno())
            patiently(stage.rename, bootstrap / name, seconds=PATIENCE)
        return name

    @staticmethod
    def _intact(folder, files):
        try:
            plain(folder, directory=True)
            if {file.relative_to(folder).as_posix() for file in folder.rglob('*') if file.is_file()} != set(files):
                return False
            for name, source in files.items():
                plain(folder / name, directory=False)
                expected = sha256(source).hexdigest() if isinstance(source, bytes) else package.digest_file(source)
                if package.digest_file(folder / name) != expected:
                    return False
            return True
        except (OSError, ValueError):
            return False

    def _tidy(self, used):
        """Remove versions and managers that neither a start nor a rollback can use. Both locks are held."""
        versions = {patch_state.name(entry) for entry in self._state().values() if entry}
        if official := patch_state.official(self):
            versions.add(official['version'])
        # This program still loads parts of itself, and Windows keeps a running python.exe.
        mine = Path(__file__).resolve(), Path(sys.executable).resolve()
        for folder in (*self.releases.iterdir(), *(self.root / 'bootstrap').iterdir(), *self.root.glob('.probe-*')):
            if (folder.name not in versions | used
                    and not any(path.is_relative_to(folder.resolve()) for path in mine)):
                shutil.rmtree(folder, ignore_errors=True)

    @staticmethod
    def _start_menu():
        """Every user has this folder. A policy may have removed it."""
        folder = Path(os.environ.get('APPDATA', '')) / 'Microsoft/Windows/Start Menu/Programs'
        return folder if folder.is_absolute() and folder.is_dir() else None

    def _shortcuts(self, manager):
        system = Path(os.environ['SystemRoot']) / 'System32'
        # Windows cuts the arguments of a link after 259 characters.
        cleanup = (f'& ./{MANAGER} uninstall; $c = $LASTEXITCODE; if ($c -eq 0) {{ del ./{MANAGER} }}; '
                   "if (![Console]::IsInputRedirected) { [void](Read-Host '按回车键关闭窗口') }; exit $c")
        for name in SHORTCUTS:
            with suppress(FileNotFoundError):
                plain(self.root / name, directory=False)
        # A rollback to an old manager must still use its original command.
        options = {'icon': manager / 'dafeiyu.ico'} if (manager / 'tray.py').is_file() else {}
        action = 'start --tray' if options else 'start'
        start = system / 'cmd.exe', f'/d /s /c ""{self.given / MANAGER}" {action}"', self.given
        desktop.shortcut(self.root / SHORTCUTS[0], *start, **options)
        desktop.shortcut(self.root / SHORTCUTS[1], system / 'WindowsPowerShell/v1.0/powershell.exe',
                         f'-NoLogo -NoProfile -Command "{cleanup}"', self.given)
        if (menu := self._start_menu()) is not None:
            desktop.shortcut(menu / SHORTCUTS[0], *start, **options)

    def _renew_shortcuts(self):
        """The updaters before 2.2 write links that keep a console window open. Links that are gone stay gone."""
        manager = Path(__file__).resolve().parent
        try:
            if (manager.parents[1] == self.root / 'bootstrap' and (manager / 'dafeiyu.ico').is_file()
                    and '--tray'.encode('utf-16-le') not in (self.root / SHORTCUTS[0]).read_bytes()):
                self._shortcuts(manager)
        except (OSError, ValueError):
            pass  # The old link still starts her.

    def _trial(self, folder):
        with supervisor.workbench(folder, self, probe=True) as (process, _):
            try:
                code = process.wait(1)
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
        document = supervisor.liveconfig.with_own_model(document)
        supervisor.binding_routes(document)
        return document

    def _store(self, doc):
        atomic_write(self.root / 'binding.json', json.dumps(doc, ensure_ascii=False).encode('utf-8'))

    def choose(self, fields):
        """Store what was chosen in the workbench. It runs in the sandbox, so it may change nothing else here."""
        if not isinstance(fields, dict) or fields.keys() - CHOICES:
            raise ValueError('无效的 Windows 配置')
        doc = {name: value for name, value in self.binding().items() if name not in CHOICES} | fields
        supervisor.binding_routes(doc)
        self._store(doc)

    def configure(self, doc, secrets):
        if not isinstance(doc, dict) or not isinstance(secrets, dict) or secrets.keys() - set(NAMES):
            raise ValueError('无效的 Windows 配置')
        for value in secrets.values():
            CredentialVault.validate(value)
        with locked(self.operation), locked(self.runtime):
            self._configure(doc, secrets)

    def _binding_files(self, names):
        return {'binding.json': self.root/'binding.json', **{
            name + '.dpapi': self.data/'credentials'/(name + '.dpapi') for name in names}}

    def _prepare_binding(self, secrets, journal):
        """Publish the rollback record before disabling the current binding."""
        from platforms.base import atomic_write as write_private

        stage = self.root/('.binding-' + uuid.uuid4().hex)
        native.private_mkdir(stage)
        try:
            present = {}
            for name, path in self._binding_files(secrets).items():
                try:
                    plain(path, directory=False)
                except FileNotFoundError:
                    present[name] = False
                    continue
                if name.endswith('.dpapi'):
                    native.enforce_private_path(path)
                write_private(native, stage/name, path.read_bytes())
                present[name] = True
            write_private(native, stage/'manifest.json', json.dumps(present).encode())
            stage.rename(journal)
        finally:
            shutil.rmtree(stage, ignore_errors=True)

    def _recover_binding(self):
        """Called with the runtime lock held. An uncommitted setup is rolled back."""
        journal = self.root/'.binding-rollback'
        try:
            plain(journal, directory=True)
        except FileNotFoundError:
            return
        if not native.private_directory(journal):
            raise PermissionError('Invalid binding recovery directory')
        manifest = journal/'manifest.json'
        try:
            plain(manifest, directory=False)
        except FileNotFoundError:
            # The transaction committed, or rollback had already completed.
            shutil.rmtree(journal, ignore_errors=True)
            return
        present = json.loads(manifest.read_bytes())
        files = self._binding_files(NAMES)
        if (not isinstance(present, dict) or 'binding.json' not in present or present.keys() - files.keys()
                or any(type(value) is not bool for value in present.values())):
            raise ValueError('Invalid binding recovery record')

        def restore(name):
            path, backup = files[name], journal/name
            if not present[name]:
                path.unlink(missing_ok=True)
            elif backup.exists():
                # Keeping a backup until its atomic replacement succeeds permits retry after interruption.
                plain(backup, directory=False)
                native.replace(backup, path)

        # Binding is restored last. If its backup has already been moved, recovery finished.
        if not present['binding.json'] or (journal/'binding.json').exists():
            binding = files['binding.json']
            if binding.exists() and binding.read_bytes() != b'{"enabled": false}':
                self._store({'enabled': False})
            for name in present.keys() - {'binding.json'}:
                restore(name)
            restore('binding.json')
        manifest.unlink()
        shutil.rmtree(journal, ignore_errors=True)

    def _configure(self, doc, secrets):
        self._recover_binding()
        supervisor.binding_routes(doc)
        if not secrets:
            self._store(doc)
            return
        vault = self.vault(create=True)
        journal = self.root/'.binding-rollback'
        self._prepare_binding(secrets, journal)
        try:
            # An interruption must not leave a new key paired with the old provider.
            self._store({'enabled': False})
            for name, value in secrets.items():
                vault.set(name, value)
            self._store(doc)
            (journal/'manifest.json').unlink()  # Commit the complete binding and credentials.
        except BaseException:
            self._recover_binding()
            raise
        shutil.rmtree(journal, ignore_errors=True)

    def install(self, archive, checksum, *, upgrade=False):
        with locked(self.operation), locked(self.runtime):
            return self._install_locked(archive, checksum, upgrade=upgrade)

    def _install_locked(self, archive, checksum, *, upgrade, expected=None, cancelled=lambda: False):
        # The live manager already owns runtime.lock. Both paths also hold maintenance.lock.
        state = self._state()
        old = state['active']
        if upgrade and old is None:
            raise ValueError('还没有安装大肥鱼，请运行 Install-Dafeiyu.cmd')
        self.releases.mkdir(exist_ok=True)
        plain(self.releases, directory=True)
        with scratch(self.releases, '.stage-') as temporary:
            stage = temporary / 'release'
            stage.mkdir()
            reference = package.extract(archive, checksum, stage)
            if expected is not None and reference['version'] != expected:
                raise ValueError('Unexpected package version')
            package.verify(stage, reference)
            installed = patch_state.official(self)
            repairing = bool(old and 'patch' in old and reference == installed)
            same_release = old == reference or repairing
            if old is not None and not upgrade and not same_release:
                raise ValueError(f"已经安装了版本 {old['version']}。要更新到 {reference['version']}，"
                                 '请运行 Upgrade-Dafeiyu.cmd')
            if old is not None and upgrade and not same_release and (
                package.version_parts(reference['version']) <= package.version_parts(old['version'])
            ):
                raise ValueError(f"已安装的版本 {old['version']} 不比 {reference['version']} 旧。"
                                 f'要回到之前的版本，请运行 {MANAGER} rollback')
            destination = self.releases / reference['version']
            self._trial(stage)
            if cancelled():
                raise OSError('update cancelled')
            if not destination.exists():
                patiently(stage.rename, destination, seconds=PATIENCE)
            elif not self._whole(destination, stage, reference):
                self._repair(stage, destination)
            before = self.updates.baseline() if expected is not None and not same_release else None
            if cancelled():
                raise OSError('update cancelled')
            used = self._bootstrap(destination, reference)
            # Legacy packages did not have worker snapshots and used a per-version launcher.
            if (destination/'windows/patch_state.py').is_file():
                atomic_write(self.root/'official.json', json.dumps(reference).encode())
            if not same_release:
                self._activate(reference, old, before=before)
        try:
            self._tidy(used)
        except OSError:
            if expected is None:
                raise
            # The live upgrade has already switched. Cleanup can wait for the next upgrade.
        return reference['version']

    @staticmethod
    def _whole(folder, stage, reference):
        try:
            package.verify(folder, reference)
        except (OSError, ValueError):
            return False
        return all((folder / name).exists() or not (stage / name).exists() for name in package.OPTIONAL)

    @staticmethod
    def _repair(stage, destination):
        plain(destination, directory=True)
        quarantine = stage.with_name('damaged')
        patiently(destination.rename, quarantine, seconds=PATIENCE)
        try:
            patiently(stage.rename, destination, seconds=PATIENCE)
        except OSError:
            patiently(quarantine.rename, destination, seconds=PATIENCE)
            raise

    @staticmethod
    def _older(state):
        """Whether an automatic return leads back. After a manual rollback it would lead to the version just left."""
        active, previous = state['active'], state['previous']
        return (active is not None and previous is not None and
                ('patch' in active or package.version_parts(previous['version']) < package.version_parts(active['version'])))

    def _on_trial(self, state):
        """Whether the selected version may still give way by itself: it never ran for long and an older one exists."""
        try:
            confirmed = self.confirmed.read_bytes()
        except OSError:
            confirmed = b''
        return self._older(state) and confirmed != state['active']['manifest'].encode('ascii')

    def _go_back(self, state):
        """Select the version before. The one just left stays, so that the next rollback leads forward again."""
        previous = state['previous']
        if 'patch' in state['active']:
            with suppress(OSError, ValueError):  # A broken worker ledger must not prevent recovery.
                patch_state.report(self, state, 'rolled_back')
        self._activate(previous, state['active'])
        if 'patch' in previous:
            atomic_write(self.confirmed, previous['manifest'].encode('ascii'))
        if hasattr(self, 'updates') and 'patch' not in state['active']:
            self.updates.rollback(state['active']['version'])
        if patch_state.official(self) or 'patch' in previous or 'patch' in state['active']:
            return
        try:
            return self._bootstrap(self.releases / previous['version'], previous)
        except (OSError, ValueError) as error:  # The present manager can start it too.
            print(f"版本 {previous['version']} 已启用，但管理程序没有一起更换：{error}", file=sys.stderr)

    def rollback(self):
        with locked(self.operation), locked(self.runtime):
            self._adopt_official()
            state = self._state()
            if state['previous'] is None:
                raise ValueError('没有可以恢复的旧版本')
            self._trial(self._release(state['previous']))
            if used := self._go_back(state):
                self._tidy(used)
            return state['previous']['version']

    def _stop_requested(self, run_id):
        try:
            plain(self.stop_signal, directory=False)
            return self.stop_signal.read_bytes() == run_id
        except OSError:  # Missing, or held by another program. The next look is soon.
            return False

    @contextmanager
    def _session(self, *, probe=False):
        """Hold the installation for one run. The stop command finds it by its id, also between two workers."""
        # Keep startup selection and lock acquisition atomic relative to an upgrade.
        with locked(self.runtime):
            self._recover_binding()
            self._adopt_official()
            run_id = uuid.uuid4().hex.encode('ascii')
            if not probe:
                atomic_write(self.running_id, run_id)
            try:
                yield lambda: self._stop_requested(run_id)
            finally:
                if not probe:
                    with suppress(OSError):
                        self.running_id.unlink()

    @contextmanager
    def _serve(self, stopping, *, probe=False):
        """Open the selected version. One that is still on trial gives way to the version before it."""
        state = self._state()
        if state['active'] is None:
            raise ValueError('还没有安装大肥鱼')
        with ExitStack() as service:
            def enter(reference):
                try:
                    folder = self._release(reference)
                except (OSError, ValueError) as error:
                    raise supervisor.FailedStart('当前安装不完整，请重新运行安装包') from error
                ready = service.enter_context(supervisor.workbench(folder, self, probe=probe, stop_requested=stopping))
                ready[0].reference = reference
                return ready

            try:
                try:
                    ready = enter(state['active'])
                except supervisor.FailedStart:
                    # Another program may have held one of the files for a moment.
                    if not rest(2, stopping):
                        raise
                    ready = enter(state['active'])
            except (supervisor.FailedStart, supervisor.SlowStart):
                if stopping() or not self._on_trial(state):
                    raise
                print('当前版本无法启动，正在恢复上一版本', file=sys.stderr, flush=True)
                ready = enter(state['previous'])
                self._go_back(state)
            yield ready

    @contextmanager
    def running(self, *, probe=False):
        with self._session(probe=probe) as stopping, self._serve(stopping, probe=probe) as ready:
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

    def _follow(self, process, stopping):
        """Wait for the worker to end, or for a reason to end it. Report its exit code in the first case."""
        state = self._state()
        running = getattr(process, 'reference', state['active'])
        selected = running == state['active']
        required = self._baseline(state) if selected and self._on_trial(state) else None
        began = time.monotonic()
        until = began + (600 if required is not None else PROBATION) if selected else None
        if required is not None and 'patch' not in running and hasattr(self, 'updates'):
            self.updates.watch()
        silent = None
        connected = False
        reported = False
        while not stopping() and not process.restarting():
            now = time.monotonic()
            if until and required is not None:
                if 'patch' in running and patch_state.unhealthy(self, running):
                    raise TrialFailed('unhealthy worker')
                current = supervisor.connection(process.health())
                if current is None:
                    silent = now if silent is None else silent
                    if now - silent >= 60:
                        raise TrialFailed('新版本健康检查超时')
                else:
                    silent = None
                    connected |= current
                    if not reported and 'patch' not in running and hasattr(self, 'updates'):
                        with suppress(OSError, ValueError):
                            if self._state() == state:
                                self.updates.confirm(running['version'])
                                reported = True
                if required and not connected and now - began >= 120:
                    raise TrialFailed('新版本未恢复 QQ 连接')
            if until and now >= until and silent is None:
                with suppress(OSError), locked(self.operation):
                    if self._state() == state:
                        if 'patch' in running and required is not None:
                            patch_state.report(self, state, 'kept')
                        atomic_write(self.confirmed, running['manifest'].encode('ascii'))
                        if not reported and hasattr(self, 'updates'):
                            self.updates.confirm(running['version'])
                    until = None
            try:
                return process.wait(1)
            except subprocess.TimeoutExpired:
                pass
        return None

    def start(self, *, browser, icon=None):
        """Keep her running until somebody stops her, like the supervisor on macOS."""
        if icon and not workbench_open() and not tray.precheck(self, icon.closed):
            return 0
        # Acquire the lock before showing an icon. Release it before answering Windows at shutdown.
        with desktop.awake(), ExitStack() as events, self._session() as stop_requested:
            closed = events.enter_context(icon.run() if icon else desktop.closing())
            self._renew_shortcuts()

            def stopping():
                return closed.is_set() or stop_requested()

            served = crashed = False
            tries = 0
            while True:
                began = time.monotonic()
                try:
                    with self._serve(stopping) as (process, url):
                        began = time.monotonic()
                        if icon:
                            icon.ready(process, supervisor.binding_routes(self.binding()).get('qq'))
                        if not served:
                            if not icon:
                                print(f'大肥鱼已启动：{url}\n请保持此窗口打开。关闭窗口会停止大肥鱼。', flush=True)
                            if browser:
                                webbrowser.open(url)
                        served = True
                        reason = f'代码 {self._follow(process, stopping)}'
                        if icon:
                            icon.leaving(tray.STARTING if process.restarting() or stopping() else tray.CRASH)
                    if process.restarting() and not stopping():
                        crashed = False
                        continue
                    state = self._state()
                    failed = time.monotonic() - began < PROBATION or (
                        self._on_trial(state) and self._baseline(state) is not None)
                except TrialFailed as error:
                    if stopping():
                        return 0
                    if icon:
                        icon.leaving(tray.STARTING)
                    state = self._state()
                    if self._on_trial(state) and state['active'] == getattr(process, 'reference', state['active']):
                        print(f'{error}，正在恢复上一版本', file=sys.stderr, flush=True)
                        self._go_back(state)
                    crashed = False
                    continue
                except (OSError, ValueError) as error:
                    if not served and not stopping():
                        raise
                    reason, failed = error, False  # For example another program on the port
                if stopping():
                    return 0
                if icon:
                    icon.leaving(tray.CRASH)
                print(f'大肥鱼意外退出（{reason}），正在重新启动。详情见启动日志', file=sys.stderr, flush=True)
                state = self._state()
                if failed and self._on_trial(state):
                    if crashed:
                        print(f"新版本反复退出，正在恢复版本 {state['previous']['version']}", file=sys.stderr, flush=True)
                        self._go_back(state)
                    crashed = not crashed
                tries = 1 if time.monotonic() - began > 600 else tries + 1
                interrupted = (lambda: stopping() or icon.retry.is_set()) if icon else stopping
                if not rest(min(60, 2 ** tries), interrupted) and (not icon or stopping()):
                    return 0
                if icon:
                    icon.retry.clear()

    def setup(self, *, from_stdin=False):
        if from_stdin:
            doc, credentials = json.loads(sys.stdin.read(65537))
            self.configure(doc, credentials)
        else:
            # A refusal must come before the questions, not after the last one.
            with locked(self.operation), locked(self.runtime):
                self._recover_binding()
                answers = questions()
                if answers is None:
                    return False
                self._configure(*answers)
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

    def uninstall(self, *, launcher_cleanup=False):
        with locked(self.operation), locked(self.runtime):
            self._state()
            for file in (self.state_path, self.confirmed, self.root / 'probation.json', self.root / 'official.json'):
                patiently(lambda: file.unlink(missing_ok=True), seconds=PATIENCE)
            # A profile's data and vault deliberately stay available for a reinstall.
            bootstrap = self.root / 'bootstrap'
            bundled = launcher_cleanup or Path(sys.executable).resolve().is_relative_to(bootstrap.resolve())
            for folder in (self.releases,) if bundled else (self.releases, bootstrap):
                try:
                    plain(folder, directory=True)
                except FileNotFoundError:
                    continue
                patiently(shutil.rmtree, folder, seconds=PATIENCE)
            for folder in self.root.glob('.probe-*'):
                shutil.rmtree(folder, ignore_errors=True)
            # Last, so that the link can be used again if something above is still held.
            for name in SHORTCUTS if bundled else (MANAGER, *SHORTCUTS):
                (self.root / name).unlink(missing_ok=True)
            if (menu := self._start_menu()) is not None:
                with suppress(OSError):
                    link = menu / SHORTCUTS[0]
                    # Without regard to case: Windows may spell the same path in several ways.
                    if str(self.given / MANAGER).encode('utf-16-le').lower() in link.read_bytes().lower():
                        link.unlink()


def hidden(prompt):
    """Read a key without showing it. The classic console hands Ctrl+V over as a character here."""
    value = getpass(prompt)
    if '\x16' in value:
        value = value.replace('\x16', desktop.clipboard())
    value = value.strip()
    print(f'已收到 {len(value)} 个字符。')
    return value


def questions():
    """Ask for the first configuration. Each answer is checked at once, with the rules that apply at start."""
    # Fillers that pass those rules stand in for the answers still to come.
    doc = dict(enabled=True, send=True, old_sender_stopped=True, owner='1', bot='2', rooms=['3'],
               url='ws://127.0.0.1:1', provider=dict(lane='local', consent=True, model='model',
                                                     base='http://127.0.0.1:2/v1'))

    def ask(prompt, form, change):
        nonlocal doc
        while True:
            try:
                candidate = dict(doc, **change(input(prompt).strip()))
                supervisor.binding_routes(candidate)
                doc = candidate
                return
            except (KeyError, ValueError) as error:
                # The checks of this program explain themselves in Chinese.
                print(form if str(error).isascii() or isinstance(error, KeyError) else error)

    def numeric(address):
        return re.sub(r'(?i)^(ws|http)://localhost(?=[:/])', r'\1://127.0.0.1', address)

    def provider(**fields):
        return dict(provider=dict(doc['provider'], **fields))

    def secret(prompt, optional):
        while True:
            value = hidden(prompt)
            if not value and optional:
                return value
            try:
                CredentialVault.validate(value)
                return value
            except ValueError:
                print('密钥只能包含英文字母、数字和符号，中间不能有空格。请单击鼠标右键粘贴，再按回车键。')

    print('大肥鱼首次设置。请先启动 OneBot 11，并停止旧端的发送功能。')
    ask('你的 QQ 号：', '请只输入 QQ 号的数字，如 123456789。', lambda text: dict(owner=text))
    ask('机器人 QQ 号：', '请只输入数字，且不能与你的 QQ 号相同。', lambda text: dict(bot=text))
    ask('要授权的群号（多个群用逗号分开）：', '请只输入群号的数字，多个群用逗号分开，如 12345678,23456789。',
        lambda text: dict(rooms=[room.strip() for room in text.replace('，', ',').split(',')]))
    ask('OneBot WebSocket 地址（ws://127.0.0.1:端口）：', '请输入本机地址，如 ws://127.0.0.1:3001。',
        lambda text: dict(url=numeric(text)))
    key = {'file': 'model.secret'}
    lanes = {
        '1': dict(lane='terra', model=supervisor.liveconfig.MODELS['terra'], consent=True, key=key),
        '2': dict(lane='claude', model=supervisor.liveconfig.MODELS['claude'], consent=True, key=key),
        '3': doc['provider'],
        '4': dict(lane='custom', model='model', consent=True, key=key, style='chat', base='https://example.com/v1'),
        '5': dict(lane='subscription', model=supervisor.liveconfig.MODELS['terra'], consent=True),
    }
    ask('模型服务 [1 OpenAI / 2 Anthropic / 3 本机 / 4 其他 HTTPS 服务 / 5 ChatGPT 订阅]：',
        '请输入 1、2、3、4 或 5。', lambda text: dict(provider=lanes[text]))
    lane = doc['provider']['lane']
    if lane == 'local':
        ask('本机模型地址（http://127.0.0.1:端口/v1）：', '请输入本机地址，如 http://127.0.0.1:1234/v1。',
            lambda text: provider(base=numeric(text)))
        ask('本机模型名称：', '请输入模型服务中显示的名称，只能包含英文字母、数字和 _ . : / -。',
            lambda text: provider(model=text))
    elif lane == 'custom':
        from luo.api_profiles import base_url

        formats = {'1': 'chat', '2': 'responses', '3': 'messages'}
        ask('接口格式 [1 Chat Completions / 2 Responses / 3 Messages]：', '请输入 1、2 或 3。',
            lambda text: provider(style=formats[text]))
        ask('模型服务 HTTPS 地址：', '请输入完整地址，如 https://api.example.com/v1。',
            lambda text: provider(base=base_url(text)))
        ask('模型名称：', '请输入模型服务提供的模型名称。', lambda text: provider(model=text))
    credentials = {}
    if lane != 'subscription' and (value := secret('模型密钥（本机服务无需密钥时可留空）：', lane == 'local')):
        credentials['model'] = value
        doc.update(provider(key=key))
    if value := secret('OneBot 访问令牌（未设置时可留空）：', True):
        credentials['qq'] = value
        doc['access'] = {'file': 'snowluma.secret'}
    if input('已停用旧端发送，并授权使用上述模型？[y/N]：').strip().lower() != 'y':
        return None
    return doc, credentials


def workbench_open():
    """Whether the copy that holds the lock already answers in the browser."""
    try:
        status, body = supervisor._fetch(supervisor.PORT, '/health')
        health = json.loads(body) if status == 200 else {}
        return health.get('app') == 'ALuo' and health.get('fenced') is True
    except (OSError, HTTPException, ValueError):
        return False


def launch(installation, *, browser, icon=None):
    try:
        return installation.start(browser=browser, icon=icon)
    except Busy:
        if (not browser and not icon) or not workbench_open():
            # Nothing is on the screen while she starts, so people open the link again.
            if not icon or rest(STARTUP, workbench_open):
                raise
        if browser:
            webbrowser.open(supervisor.ADDRESS)
        return 0


def run(args):
    root = args.root or Path(os.environ['LOCALAPPDATA']) / 'Dafeiyu'
    if args.command == 'start' and args.tray:
        tray.detach(root, not args.no_browser)
        return 0
    installation = Installation(root, create=args.command == 'install')
    if args.command in ('install', 'upgrade'):
        version = installation.install(args.package, args.sha256, upgrade=args.command == 'upgrade')
        print(f'已安装版本 {version}。请在开始菜单中打开 Dafeiyu，或双击 {installation.given / SHORTCUTS[0]}')
    elif args.command == 'rollback':
        print(f'已恢复版本 {installation.rollback()}')
    elif args.command == 'status':
        state = installation._state()
        print(json.dumps({key: value['version'] if value else None for key, value in state.items()}))
    elif args.command == 'smoke':
        with installation.running(probe=True) as (_, url):
            print(url)
    elif args.command in ('start', 'restart'):
        if args.command == 'restart':
            installation.stop()
        return launch(installation, browser=not args.no_browser,
                      icon=tray.Tray() if args.command == 'start' and args.tray_child else None)
    elif args.command == 'stop':
        installation.stop()
    elif args.command == 'setup':
        installation.setup(from_stdin=args.stdin)
    elif args.command == 'uninstall':
        if desktop.interactive() and input(
                '将删除大肥鱼的所有版本。聊天数据、设置和凭据会保留。确认卸载？[y/N]：').strip().lower() != 'y':
            print('已取消')
            return 1
        installation.uninstall(launcher_cleanup=args.launcher_cleanup)
        print(f'已卸载。聊天数据、设置和凭据保留在 {installation.given}')
    else:
        with locked(installation.operation), locked(installation.runtime):
            installation._recover_binding()
            try:
                vault = installation.vault(create=args.command == 'credential-set')
            except FileNotFoundError:
                vault = None
            if args.command == 'credential-set':
                if not args.stdin and not desktop.interactive():
                    raise ValueError('Use --stdin for non-interactive credential input')
                value = (sys.stdin.readline(MAX_SECRET + 2).rstrip('\r\n') if args.stdin
                         else hidden('访问令牌或密钥：'))
                vault.set(args.name, value)
            elif args.command == 'credential-status':
                print('configured' if vault is not None and vault.contains(args.name) else 'missing')
            elif vault is not None:
                vault.delete(args.name)
    return 0


NAMED = {'install': '安装', 'upgrade': '升级', 'rollback': '回退', 'uninstall': '卸载', 'setup': '设置',
         'start': '启动', 'restart': '启动', 'stop': '停止'}


def command_line(argv=None):
    parser = argparse.ArgumentParser(description='大肥鱼 Windows 安装和后台管理')
    parser.add_argument('--root', type=Path)
    parser.add_argument('--no-pause', action='store_true', help='结束时不等待按键')
    commands = parser.add_subparsers(dest='command', required=True)
    for action in ('install', 'upgrade'):
        sub = commands.add_parser(action)
        sub.add_argument('package', type=Path)
        sub.add_argument('--sha256', required=True)
    for action in ('start', 'restart'):
        sub = commands.add_parser(action)
        sub.add_argument('--no-browser', action='store_true')
        if action == 'start':
            mode = sub.add_mutually_exclusive_group()
            mode.add_argument('--tray', action='store_true', help=argparse.SUPPRESS)
            mode.add_argument('--tray-child', action='store_true', help=argparse.SUPPRESS)
    commands.add_parser('setup').add_argument('--stdin', action='store_true')
    commands.add_parser('uninstall').add_argument('--launcher-cleanup', action='store_true', help=argparse.SUPPRESS)
    for action in ('rollback', 'status', 'smoke', 'stop'):
        commands.add_parser(action)
    for action in ('credential-set', 'credential-status', 'credential-delete'):
        sub = commands.add_parser(action)
        sub.add_argument('name', choices=NAMES)
        if action == 'credential-set':
            sub.add_argument('--stdin', action='store_true')
    args = parser.parse_args(argv)
    if sys.platform != 'win32':
        parser.error('Use this entry point on Windows')
    try:
        code = run(args)
    except (OSError, ValueError, EOFError, subprocess.TimeoutExpired, zipfile.BadZipFile) as error:
        action = NAMED.get(args.command)
        message = f'{action}没有完成：{error}' if action else str(error)
        if args.command == 'start' and (args.tray or args.tray_child):
            tray.error(message)
            return 1
        print(message, file=sys.stderr, flush=True)
        code = 1
    except KeyboardInterrupt:
        return int(args.command == 'uninstall')  # After 0 the script removes the manager.
    # A double click opens a window that closes together with this program. The uninstall link waits by itself.
    if (code or args.command in ('install', 'upgrade')) and args.command != 'uninstall' and not args.no_pause:
        if desktop.interactive():
            with suppress(EOFError, KeyboardInterrupt):
                input('按回车键关闭窗口。')
    return code


if __name__ == '__main__':
    raise SystemExit(command_line())
