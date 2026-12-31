"""Manager-private patch verification. No Studio operation may select a directory or an executable."""
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import contextmanager
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import re
import secrets
import shutil
import tempfile
import threading
import time

from luo import selfupdate
from platforms import native
from . import package
from .sandbox import AppContainer
from .supervisor import grant_read
from .workshop_job import bounded


# Whole platform or host-only groups. Keep mixed suites, including service and selfupdate.
EXCLUDED = {
    'test_capability_check.py': 'checks scripts/, which is not shipped',
    'test_fence.py': 'Seatbelt profiles and SCM_RIGHTS',
    'test_file_read.py': 'macOS file broker and sandbox-exec',
    'test_install_fallback.py': 'POSIX fcntl and macOS launcher',
    'test_links_config.py': 'macOS links, process identities and Unix sockets',
    'test_manager_start.py': 'macOS manager, caffeinate and sandbox-exec',
    'test_onboarding.py': 'macOS setup and links port rules',
    'test_orphan_gateway.py': 'macOS process inspection and signals',
    'test_phones.py': 'real TCP listener lifecycle, port conflicts and per-peer limits',
    'test_setup.py': 'POSIX fcntl and Setup.command',
    'test_ui_preview.py': 'starts two preview processes to check real TCP port conflicts',
    'test_windows_phone.py': 'real TCP client addresses through the phone relay and host PowerShell',
    'test_windows_sandbox.py': 'unrestricted supervisor must create children and real TCP control listeners',
    'test_dev_gateway.mjs': 'development gateway needs the POSIX plan.mjs serve entry point',
    'test_model_providers.mjs': 'provider routing reads owner-only POSIX credentials in plan.mjs serve',
    'test_plan_controls.mjs': 'plan.mjs serve checks POSIX ownership of control files',
    'test_plan_socket_gateway.mjs': 'subscription socket fixture starts POSIX plan.mjs serve',
    'test_usage_gateway.mjs': 'usage fixture starts POSIX plan.mjs serve',
    'test_profile_gateway.mjs': 'real TCP upstream and POSIX private profile credentials',
}
CATALOG = 'runtime/acceptance/'
_PYTHON = """
import os, sys, unittest
from pathlib import Path
from zoneinfo import reset_tzpath
tree = Path(sys.argv[1])
sys.path[:0] = [str(tree), str(tree/'tests')]
from platforms import native
if not native.fenced() or (tree/'.git').exists():
    raise PermissionError()
native.private_folders()
native.set_sandbox_roots(tree, Path.cwd())
reset_tzpath([str(tree/'runtime/tzdb')])
os.environ.update(NODE_OPTIONS='--preserve-symlinks --preserve-symlinks-main', TEMP=os.getcwd(), TMP=os.getcwd(), HOME=os.getcwd(), USERPROFILE=os.getcwd(), ALUO_ROOT=str(Path.cwd()/'ALuo'),
                  PATH=str(tree/'runtime/node')+os.pathsep+os.environ['PATH'])
os.chdir(tree)
from pair_transport import install_windows_pairs
install_windows_pairs(sys.stdout.buffer, sys.stdin.buffer)
sys.stdout = sys.stderr
import ctypes, sqlite3
ctypes.WinDLL('winmm').timeBeginPeriod(1)
symlink = os.symlink
def link(*args, **options):
    try:
        symlink(*args, **options)
    except OSError as error:
        if error.winerror != 1314:
            raise
        raise unittest.SkipTest('this account may not make symbolic links')
os.symlink = link
connect = sqlite3.connect
class Quick(sqlite3.Connection):  # thousands of throwaway databases need no flush to the disk
    def execute(self, sql, *values):
        return super().execute('PRAGMA synchronous=OFF' if sql == 'PRAGMA synchronous=FULL' else sql, *values)
def quick(*args, **options):
    db = connect(*args, **dict(factory=Quick) | options)
    try:
        db.execute('PRAGMA synchronous=OFF')
    except sqlite3.Error:
        pass  # a broken file is for the test itself
    return db
sqlite3.connect = quick
suite = unittest.defaultTestLoader.loadTestsFromNames(sys.argv[2:])
result = unittest.TextTestRunner().run(suite)
if not result.wasSuccessful() or result.testsRun <= len(result.skipped):
    raise SystemExit(1)
print('passed', result.testsRun - len(result.skipped))
"""


def cases(snapshot):
    tests = snapshot / CATALOG / 'tests'
    python = sorted(p.stem for p in tests.glob('test_*.py') if p.is_file() and p.name not in EXCLUDED)
    node = sorted(p.name for p in tests.glob('test_*.mjs') if p.is_file() and p.name not in EXCLUDED)
    if not python or not node:
        raise ValueError('missing Windows acceptance suite')
    return python, node


@contextmanager
def trial_copy(snapshot, *, end=None, cancelled=lambda: False, omit=()):
    class _CopyStopped(Exception):
        pass

    def copy(source, target):
        if end is not None and (time.monotonic() >= end or cancelled()):
            # copytree collects OSErrors and would keep copying after a TimeoutError.
            raise _CopyStopped()
        return shutil.copy2(source, target)

    with tempfile.TemporaryDirectory() as tmp:
        tree = Path(tmp).resolve()/'run'
        try:
            shutil.copytree(snapshot, tree, copy_function=copy)
            shutil.copytree(snapshot/CATALOG, tree, dirs_exist_ok=True, copy_function=copy)
            for name in omit:
                (tree/'tests'/name).unlink(missing_ok=True)
                (tree/CATALOG/'tests'/name).unlink(missing_ok=True)
        except _CopyStopped:
            raise TimeoutError() from None
        yield tree


def _serve_pairs(source, sink, pid):
    """The only request is for both ends of a fresh local stream. Never accept an address or PID."""
    from contextlib import closing
    from .relay import Relays
    from .workshop import MAX_OUTPUT
    command = source.read(1)
    if not command:
        return
    with closing(Relays()) as relays:
        remaining = MAX_OUTPUT
        while command:
            remaining -= 2  # one-byte request and acknowledgement
            if remaining < 0:
                raise ValueError('excessive test pair requests')
            if command != b'P':
                raise ValueError('invalid test pair request')
            left, right = relays.pair()
            with left, right:
                for peer in (left, right):
                    if peer.family != 1:
                        raise PermissionError('only local streams can be shared')
                    handle = peer.share(pid)
                    if not 0 < len(handle) <= 4096:
                        raise ValueError('invalid test pair')
                    sink.write(len(handle).to_bytes(2, 'big') + handle)
                sink.flush()
                if source.read(1) != b'A':
                    raise ConnectionError('incomplete test pair transfer')
            command = source.read(1)


GROUP_SECONDS = 180
SUITE_SECONDS = 1200  # every group gets a container and a copy of its own
_SLOTS = threading.BoundedSemaphore(3)


@dataclass(frozen=True)
class GroupResult:
    name: str
    passed: int
    seconds: float
    copied: float
    tail: str


def _tail(raw):
    """Which tests failed, then the end of the output."""
    failed = b'\n'.join(sorted(set(re.findall(rb'^(?:ERROR|FAIL): \w+', raw, re.M))))[:600]
    if failed:
        raw = failed + b'\n...\n' + raw[-(1490-len(failed)):]
    # A truncated code point or arbitrary binary output can expand on decoding.
    return raw[-1500:].decode('utf8', 'replace').encode()[-1500:].decode('utf8', 'ignore')


def _command(tree, name):
    python = name.endswith('.py')
    if python:
        exe = tree/'runtime/python.exe'
        args = ['-I', '-S', '-B', '-u', '-X', 'utf8', '-c', _PYTHON, str(tree), name[:-3]]
    else:
        exe = tree/'runtime/node/node.exe'
        # The container cannot read the parents needed to resolve a link.
        args = ['--preserve-symlinks', '--preserve-symlinks-main', '-e',
                'process.env.TEMP=process.env.TMP=process.env.USERPROFILE=process.env.HOME=process.cwd();'
                'process.env.ALUO_ROOT=require("node:path").join(process.cwd(),"ALuo");'
                'process.chdir(process.argv[1]);'
                'import(require("node:url").pathToFileURL(process.argv[2]).href)'
                '.catch(error=>{console.error(error);process.exitCode=1})', str(tree), str(tree/'tests'/name)]
    return exe, args, _serve_pairs if python else None


def _group(snapshot, name, deadline, cancelled, *, omit=()):
    started = time.monotonic()
    end = min(deadline, started + GROUP_SECONDS)
    copied = 0
    output = b''
    try:
        with trial_copy(snapshot, end=end, cancelled=cancelled, omit=omit) as tree:
            copied = time.monotonic() - started
            if cancelled() or time.monotonic() >= end:
                raise TimeoutError()
            with AppContainer() as container:
                sid = container.sid_string()
                work = tree.parent/'scratch'
                native.private_mkdir(work, app_sid=sid)
                grant_read(tree, sid)
                exe, args, server = _command(tree, name)
                with native.directory(tree), native.directory(work):
                    code, output = bounded(container, exe, args, work, end, cancelled=cancelled,
                                           pair_server=server, processes=16, links=True)
        if cancelled() or time.monotonic() >= end:
            raise TimeoutError()
        if code:
            raise ValueError(f'exit {code}')
        count = 1
        if name.endswith('.py'):
            match = re.search(rb'(?:^|\n)passed ([1-9][0-9]*)\s*\Z', output)
            if not match:
                raise ValueError('no Python test result')
            count = int(match[1])
        return GroupResult(name, count, time.monotonic()-started, copied, '')
    except Exception as exc:
        if isinstance(exc, TimeoutError):
            reason = 'cancelled' if cancelled() else ('suite timeout' if end == deadline else 'group timeout')
        else:
            reason = f'{type(exc).__name__}: {exc}'
        detail = getattr(exc, 'output', output) or b''
        if isinstance(detail, str):
            detail = detail.encode()
        tail = _tail((detail + b'\n' if detail else b'') + reason.encode('utf8', 'replace'))
        return GroupResult(name, 0, time.monotonic()-started, copied, tail)


def run_suite(snapshot, cancelled, *, report=None, baseline=None):
    deadline = time.monotonic() + SUITE_SECONDS
    python, node = cases(snapshot)
    names = sorted([*(case+'.py' for case in python), *node])
    added = set()
    if baseline is not None:
        old = baseline / CATALOG / 'tests'
        added = {p.name for p in (snapshot / CATALOG / 'tests').glob('test_*')
                 if p.is_file() and not (old / p.name).is_file()}

    def guarded(name):
        while not cancelled() and time.monotonic() < deadline:
            if _SLOTS.acquire(timeout=.1):
                try:
                    if not cancelled() and time.monotonic() < deadline:
                        return _group(snapshot, name, deadline, cancelled, omit=() if name in added else added)
                finally:
                    _SLOTS.release()
        return GroupResult(name, 0, 0, 0, 'cancelled' if cancelled() else 'suite timeout')

    count, errors = 0, []
    with ThreadPoolExecutor(max_workers=3) as pool:
        for future in as_completed([pool.submit(guarded, name) for name in names]):
            result = future.result()
            if report is not None:
                report(result)
            count += result.passed
            if not result.passed:
                errors.append(f'{result.name}\n{result.tail}')
    if cancelled() or time.monotonic() >= deadline:
        raise TimeoutError('acceptance cancelled or timed out\n' + '\n'.join(errors))
    if errors:
        raise ValueError('failed acceptance: ' + '\n'.join(errors))
    return count


def digest(files):
    """Same byte order as luo.selfupdate.load_patch. Approval is for one precise proposal."""
    value = hashlib.sha256()
    for name, text in files.items():
        value.update(repr(name).encode() + b'\0' + hashlib.sha256(text.encode()).digest())
    return value.hexdigest()


def _snapshot(release, reference, target, files, approved, ask):
    package.verify(release, reference)
    manifest = package.read_manifest((release/package.MANIFEST).read_bytes())
    names = {name.casefold(): name for name in manifest['files']}
    requires_owner = ask
    replacements = {}
    if not 0 < len(files) <= selfupdate.MAX_FILES:
        raise ValueError('invalid patch size')
    for name, text in files.items():
        if (type(name) is not str or type(text) is not str or '~' in name or '\\' in name
                or not name.startswith(('luo/', 'web/', 'tests/'))):
            raise ValueError('invalid patch entry')
        # mac.manager.contents also omits local settings and comparison-only pages.
        if (Path(name).name.casefold() in {'connection.json', 'receipts.json', 'preferences.json',
                                           'links.json', 'live.json', 'liveconfig.json', 'config.json', 'runtime.json'}
                or name.casefold() in {'web/compare.js', 'web/compare.css', 'web/replay.js'}):
            raise ValueError('not a release file')
        dest = name
        if name.startswith('tests/'):
            dest = CATALOG + name
            if not re.fullmatch(r'tests/test_[a-z0-9_]+\.py', name) or dest.casefold() in names:
                raise ValueError('only additional test modules are allowed')
        elif name.startswith('luo/') and not name.endswith('.py'):
            raise ValueError('invalid application file')
        elif name.startswith('web/') and Path(name).suffix not in {
            '.html', '.css', '.js', '.mjs', '.svg', '.png', '.jpg', '.webp', '.ico', '.json',
            '.woff', '.woff2', '.ttf', '.webmanifest'
        }:
            raise ValueError('invalid web file')
        package.safe_name(dest)
        key = dest.casefold()
        if (names.get(key, dest) != dest or key in replacements
                or selfupdate.refusal(name, text, release)):
            raise ValueError('protected or ambiguous path')
        requires_owner |= selfupdate.is_protected(name, exists=key in names)
        replacements[key] = dest, text.encode()
    if requires_owner and approved != digest(files):
        raise PermissionError('owner approval required')
    shutil.copytree(release, target)
    for dest, data in replacements.values():
        path = target/dest
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        manifest['files'][dest] = package.record(data)
    raw = json.dumps(manifest, sort_keys=True).encode()
    (target/package.MANIFEST).write_bytes(raw)
    tested = dict(version=reference['version'], manifest=hashlib.sha256(raw).hexdigest())
    package.verify(target, tested)
    return tested


class Tickets:
    """For use under the manager's maintenance lock. Approval must come from the owner ledger."""
    def __init__(self, release, reference):
        self.release, self.reference = release, reference.copy()
        self.pending = {}
        self.lock = threading.Lock()

    def test(self, patch_id, files, *, approved=None, ask=False, cancelled=lambda: False, report=None):
        if type(patch_id) is not str or not selfupdate.PATCH_ID.fullmatch(patch_id):
            raise ValueError('invalid patch id')
        files = files.copy()
        with self.lock:
            folder = tempfile.TemporaryDirectory()
            tree = Path(folder.name).resolve()/'snapshot'
            try:
                tested = _snapshot(self.release, self.reference, tree, files, approved, ask)
                options = {} if report is None else {'report': report}
                if any(name.startswith('tests/') for name in files):
                    options['baseline'] = self.release
                self.passed = run_suite(tree, cancelled, **options)
                if self.passed <= 0 or cancelled():
                    raise ValueError('incomplete acceptance')
                package.verify(tree, tested)
                ticket = secrets.token_hex(32)
                if len(self.pending) >= 8:
                    self.pending.pop(next(iter(self.pending)))[0].cleanup()
                self.pending[ticket] = folder, patch_id, digest(files), tested
                return ticket
            except BaseException:
                folder.cleanup()
                raise

    @contextmanager
    def consume(self, ticket, patch_id, expected):
        with self.lock:
            item = self.pending.pop(ticket, None)
            if item is None:
                raise ValueError('unknown or spent ticket')
            folder, name, value, tested = item
            with folder:
                if (name, value) != (patch_id, expected):
                    raise ValueError('stale approval')
                package.verify(self.release, self.reference)
                tree = Path(folder.name).resolve()/'snapshot'
                package.verify(tree, tested)
                yield tree

    def close(self):
        with self.lock:
            while self.pending:
                self.pending.popitem()[1][0].cleanup()


class Manager:
    """Only IDs cross the broker. Read proposals and approvals from the fixed Studio ledger."""
    def __init__(self, app, release, process):
        self.app, self.release, self.process = app, release, process
        self.home = app.root/'data-live'
        self.tickets = None
        self.closed = threading.Event()

    def close(self):
        self.closed.set()
        if self.tickets:
            self.tickets.close()

    def _proposal(self, patch_id, *, installing=False):
        from .workspace import component, read
        if type(patch_id) is not str or not selfupdate.PATCH_ID.fullmatch(patch_id):
            raise ValueError()
        folder = ('dev', 'patches', component(patch_id))
        meta = json.loads(read(self.home, (*folder, 'meta.json'), selfupdate.MAX_BYTES))
        if meta['id'] != patch_id or not 0 < len(meta['files']) <= selfupdate.MAX_FILES:
            raise ValueError()
        files = {}
        for entry in meta['files']:
            name = entry['path']
            if name in files or not name.startswith(('luo/', 'web/', 'tests/')):
                raise ValueError()
            parts = tuple(component(part) for part in name.split('/'))
            text = read(self.home, (*folder, 'files', *parts), selfupdate.MAX_BYTES).decode('utf8')
            if 'base_sha256' in entry:
                try:
                    old = self.release.joinpath(*parts).read_bytes()
                    base = hashlib.sha256(old).hexdigest()
                except FileNotFoundError:
                    old, base = None, ''
                if old != text.encode() and entry['base_sha256'] != base:
                    raise ValueError('stale proposal')
            files[name] = text
        try:
            ledger = json.loads(read(self.home, ('selfupdate.json',), 16 << 20))
            record = ledger['patches'].get(patch_id, {})
        except FileNotFoundError:
            record = {}
        value = digest(files)
        if record.get('state') in ('cancelled', 'rejected'):
            raise PermissionError()
        ask = bool(record.get('ask') or record.get('needs_owner'))
        if installing:
            if (record.get('state') != 'ready' or record.get('digest') != value
                    or not selfupdate.SelfUpdate._checked(record) or record.get('chat_hold')):
                raise PermissionError()
            if ask or any(selfupdate.is_protected(path, (self.release/path).exists()) for path in files):
                if record.get('approved') != value:
                    raise PermissionError()
        return files, record.get('approved'), ask

    def command(self, request, cancelled):
        from . import lifecycle, patch_state
        if type(request) is not dict or self.closed.is_set() or cancelled():
            raise PermissionError()
        op = request.get('op')
        state = self.app._state()
        if request == {'op': 'state'}:
            previous = state['previous']
            return dict(previous=patch_state.name(previous) if previous else None,
                        marker=patch_state.marker(self.app, state), ports=[])
        if request == {'op': 'restart'}:
            self.process.ask_restart()
            return {}
        with lifecycle.locked(self.app.operation):
            state = self.app._state()
            current = state['active']
            if self.release != self.app.releases/patch_state.name(current) or not patch_state.official(self.app):
                raise PermissionError()
            if request == {'op': 'rollback'} and state['previous']:
                self.app._release(state['previous'])
                mode = 'probation' if self.app._on_trial(state) else 'stack'
                self.app._go_back(state)
                self.process.ask_restart()
                return dict(mode=mode, to=patch_state.name(state['previous']))
            if self.app._on_trial(state):
                return dict(busy=True)
            if op not in ('test', 'install') or request.keys() != (
                    {'op', 'patch_id'} if op == 'test' else {'op', 'patch_id', 'ticket'}):
                raise ValueError()
            patch_id = request['patch_id']
            files, approved, ask = self._proposal(patch_id, installing=op == 'install')
            if self.tickets is None:
                self.tickets = Tickets(self.release, current)

            def stopped():
                return self.closed.is_set() or cancelled()

            if op == 'test':
                ticket = self.tickets.test(patch_id, files, approved=approved, ask=ask, cancelled=stopped)
                return dict(ticket=ticket, ok=True, passed=self.tickets.passed, failed=0, output_tail='')
            with self.tickets.consume(request['ticket'], patch_id, digest(files)) as tree:
                raw = (tree/package.MANIFEST).read_bytes()
                ref = dict(version=current['version'], manifest=hashlib.sha256(raw).hexdigest(),
                           patch=patch_id, at=time.time())
                if ref['manifest'] == current['manifest']:
                    return dict(release=self.release.name)
                dest = self.app.releases/patch_state.name(ref)
                with lifecycle.scratch(self.app.releases, '.stage-') as tmp:
                    candidate = tmp/'worker'
                    shutil.copytree(tree, candidate)
                    package.verify(candidate, ref)
                    self.app._trial(candidate)
                    package.verify(candidate, ref)
                    before = self.app.updates.baseline()
                    if stopped() or self.app._state() != state or self._proposal(patch_id, installing=True)[0] != files:
                        raise PermissionError()
                    if dest.exists():
                        package.verify(dest, ref)
                    else:
                        candidate.rename(dest)
                    self.app._activate(ref, current, before=before)
                return dict(release=dest.name)
