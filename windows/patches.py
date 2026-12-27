"""Manager-private patch verification. No Studio operation may select a directory or an executable."""
from contextlib import contextmanager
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


# Only whole modules which depend on another platform. Keep mixed suites, including selfupdate.
EXCLUDED = {
    'test_fence.py': 'Seatbelt profiles and SCM_RIGHTS',
    'test_file_read.py': 'macOS file broker and sandbox-exec',
    'test_install_fallback.py': 'POSIX fcntl and macOS launcher',
    'test_links_config.py': 'macOS links, process identities and Unix sockets',
    'test_manager_start.py': 'macOS manager, caffeinate and sandbox-exec',
    'test_onboarding.py': 'macOS setup and links port rules',
    'test_orphan_gateway.py': 'macOS process inspection and signals',
    'test_setup.py': 'POSIX fcntl and Setup.command',
    'test_dev_gateway.mjs': 'plan.mjs with POSIX private gateway credentials',
    'test_model_providers.mjs': 'plan.mjs with POSIX provider credentials',
    'test_plan_controls.mjs': 'plan.mjs with POSIX control files',
    'test_plan_socket_gateway.mjs': 'POSIX plan socket and private credentials',
    'test_profile_gateway.mjs': 'POSIX private profile credentials',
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
native.set_sandbox_roots(tree, Path.cwd())
reset_tzpath([str(tree/'runtime/tzdb')])
os.environ.update(TEMP=os.getcwd(), TMP=os.getcwd(), HOME=os.getcwd(), USERPROFILE=os.getcwd(), ALUO_ROOT=str(Path.cwd()/'ALuo'))
os.chdir(tree)
suite = unittest.defaultTestLoader.loadTestsFromNames(sys.argv[2:])
result = unittest.TextTestRunner().run(suite)
if not result.wasSuccessful() or result.testsRun <= len(result.skipped):
    raise SystemExit(1)
print('passed', result.testsRun - len(result.skipped))
"""


def cases(snapshot):
    tests = snapshot / CATALOG / 'tests'
    python = sorted(p.stem for p in tests.glob('test_*.py') if p.name not in EXCLUDED)
    node = sorted(p.name for p in tests.glob('test_*.mjs') if p.name not in EXCLUDED)
    if not python or not node:
        raise ValueError('missing Windows acceptance suite')
    return python, node


@contextmanager
def trial_copy(snapshot):
    with tempfile.TemporaryDirectory() as tmp:
        tree = Path(tmp).resolve()/'run'
        shutil.copytree(snapshot, tree)
        shutil.copytree(snapshot/CATALOG, tree, dirs_exist_ok=True)
        yield tree


def run_suite(snapshot, cancelled):
    python, node = cases(snapshot)
    end = time.monotonic() + selfupdate.TEST_SECONDS
    count = 0
    for case in [None, *node]:
        if cancelled() or time.monotonic() >= end:
            raise TimeoutError()
        with trial_copy(snapshot) as tree, AppContainer() as container:
            sid = container.sid_string()
            work = tree.parent/'scratch'
            native.private_mkdir(work, app_sid=sid)
            grant_read(tree, sid)
            if case is None:
                exe = tree/'runtime/python.exe'
                args = ['-I', '-S', '-B', '-X', 'utf8', '-c', _PYTHON, str(tree), *python]
            else:
                exe = tree/'runtime/node/node.exe'
                # The container cannot read the parents of its folder, which resolving a link would need.
                args = ['--preserve-symlinks', '--preserve-symlinks-main', '-e',
                        'process.env.TEMP=process.env.TMP=process.env.USERPROFILE=process.env.HOME=process.cwd();'
                        'process.env.ALUO_ROOT=require("node:path").join(process.cwd(),"ALuo");'
                        'process.chdir(process.argv[1]);'
                        'import(require("node:url").pathToFileURL(process.argv[2]).href)'
                        '.catch(error=>{console.error(error);process.exitCode=1})', str(tree), str(tree/'tests'/case)]
            with native.directory(tree), native.directory(work):
                code, output = bounded(container, exe, args, work, end, cancelled=cancelled)
            if code:
                raise ValueError(f'failed acceptance: {case or "unittest"}\n' + output[-1500:].decode('utf8', 'replace'))
            if case is None:
                match = re.search(rb'(?:^|\n)passed ([1-9][0-9]*)\s*\Z', output)
                if not match:
                    raise ValueError('no Python test result')
                count += int(match[1])
            else:
                count += 1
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

    def test(self, patch_id, files, *, approved=None, ask=False, cancelled=lambda: False):
        if type(patch_id) is not str or not selfupdate.PATCH_ID.fullmatch(patch_id):
            raise ValueError('invalid patch id')
        files = files.copy()
        with self.lock:
            folder = tempfile.TemporaryDirectory()
            tree = Path(folder.name).resolve()/'snapshot'
            try:
                tested = _snapshot(self.release, self.reference, tree, files, approved, ask)
                self.passed = run_suite(tree, cancelled)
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
