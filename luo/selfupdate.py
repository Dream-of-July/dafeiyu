"""She changes her own harness: patch -> tests -> new release -> probation.

The dev agent leaves a patch under <home>/dev/patches/<id>/ (meta.json, files/).
This module decides whether the owner has to look at it, applies it to a copy
of the running release, runs the tests there, hands the tree to mac/manager.py
as a new release and asks the supervisor to restart into it. The supervisor
(old manager code, already in memory) watches the new release and goes back to
the previous one when it does not come up healthy.

Managed runs send privileged requests over the inherited supervisor channel.
Standalone runs retain the injected manager and test runner.
"""
from __future__ import annotations

import difflib
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time

from platforms import native
from . import owner as owner_info
from . import dev_check, outside


def _broker():
    client = getattr(native, 'network_broker', lambda: None)()
    return getattr(client, 'patch_service', None) or outside


# The platform implementations and tool process limits are install-only.
_INSTALL_DIRS = ('mac/', 'platforms/', 'windows/', 'docker/')
_INSTALL_FILES = {'luo/tool_runtime.py'}
PROTECTED = ('mac/**', 'platforms/**', 'windows/**', 'docker/**', 'luo/tool_runtime.py', '*.command', 'luo/selfupdate.py', 'luo/qq_policy.py',
             'luo/workshop.py', 'luo/workshop_stub.py', 'luo/liveconfig.py', 'luo/owner.py',
             'luo/api_profiles.py', 'luo/controls.py', 'luo/macos_link.py',
             'luo/phones.py', 'web/profile_gateway.mjs', 'web/plan_socket.mjs')
# Everything outside these is protected as well (tests, launchers, new top-level files).
OPEN = ('luo/', 'web/', 'README.md')
STALE = '补丁基于旧版本'      # start of the reason; the job then makes the patch again
MAX_FILES = 60
MAX_BYTES = 1024 * 1024
PROBATION_SECONDS = 600
TEST_SECONDS = 600
TAIL = 6000
PATCH_ID = re.compile(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,79}')


def is_protected(path, exists=True):
    """True when a change to this release-relative path needs the owner.

    A brand-new tests/test_*.py is free: adding a test cannot weaken the
    suite. Changing or deleting an existing test still needs the owner."""
    low = path.casefold()        # the release lives on a case-insensitive disk
    if not exists and re.fullmatch(r'tests/test_[a-z0-9_]+\.py', low):
        return False
    if low.startswith(_INSTALL_DIRS) or low in _INSTALL_FILES or low.endswith('.command') or low == 'luo/_sdk_local.json':
        return True
    if low in {p.casefold() for p in PROTECTED}:
        return True
    return not (low == 'readme.md' or low.startswith(('luo/', 'web/')))


def refusal(path, text, release_root):
    """Why this file can never be applied, or None."""
    if not isinstance(path, str) or not path or '\0' in path or '\\' in path:
        return '路径无效'
    low = path.casefold()
    if low.startswith('mac/') or low.endswith('.command'):
        return '隔离用的文件只能在 Mac 上安装。'
    if low.startswith(_INSTALL_DIRS) or low in _INSTALL_FILES:
        return '隔离用的文件只能随安装包更新。'
    if (path.casefold() + '/').startswith('luo/_sdk_local.json/'):
        return '本机接口目录只能随安装包更新。'
    parts = path.split('/')
    if path.startswith('/') or os.path.isabs(path) or '..' in parts or '.' in parts or '' in parts:
        return '路径必须是版本目录内的相对路径：' + path
    if any(p.startswith('.') or p == '__pycache__' for p in parts):
        return '不能写隐藏文件：' + path
    if parts[-1].casefold().endswith('.secret'):
        return '不能写密钥文件：' + path
    if text is not None and not isinstance(text, str):
        return '文件内容必须是文本：' + path
    if text is not None and len(text.encode('utf8', 'surrogatepass')) > MAX_BYTES:
        return '文件超过 1 MB：' + path
    spot = Path(release_root)
    for part in parts:
        spot = spot / part
        if spot.is_symlink():
            return '路径经过链接：' + path
    if spot.is_dir():
        return '路径是一个目录：' + path
    return None


def load_patch(home, patch_id):
    """Read one proposal of the dev agent. Returns (patch, digest); raises ValueError.

    Layout (luo/devagent.py): <home>/dev/patches/<id>/meta.json lists the files,
    files/<path> holds each complete new text. patch = {id, reason, job,
    files: {path: text}}; text None would mean "delete" (the agent cannot ask for
    that today). The agent's own diff and needs_owner hint are not used.
    """
    if not isinstance(patch_id, str) or not PATCH_ID.fullmatch(patch_id):
        raise ValueError('补丁编号无效')
    folder = Path(home) / 'dev' / 'patches' / patch_id
    source = folder / 'meta.json'
    if folder.is_symlink() or source.is_symlink() or not source.is_file():
        raise ValueError('找不到这个补丁')
    try:
        meta = json.loads(source.read_bytes()[:MAX_BYTES].decode('utf8'))
        listed = [item['path'] for item in meta['files']]
        base = {item['path']: item['base_sha256'] for item in meta['files'] if type(item.get('base_sha256')) is str}
    except (ValueError, TypeError, KeyError, AttributeError):
        raise ValueError('补丁文件无法解析') from None
    if not listed or meta.get('id') != patch_id:
        raise ValueError('补丁里没有文件')
    files, digest = {}, hashlib.sha256()
    for path in listed[:MAX_FILES + 1]:
        text = ''
        # Only read what is certainly inside the patch folder; evaluate() refuses the rest by path.
        if isinstance(path, str) and refusal(path, '', folder / 'files') is None:
            body = folder / 'files' / path
            if not body.is_file() or body.stat().st_size > MAX_BYTES + 1:
                raise ValueError('补丁缺少文件内容或文件过大：' + path)
            try:
                text = body.read_bytes().decode('utf8')
            except ValueError:
                raise ValueError('补丁里的文件不是文本：' + path) from None
        files[path if isinstance(path, str) else repr(path)] = text
        digest.update(repr(path).encode() + b'\0' + hashlib.sha256(text.encode('utf8')).digest())
    if len(listed) > MAX_FILES:
        files.update({'#%d' % n: '' for n in range(len(listed) - len(files))})
    return dict(id=patch_id, reason=meta.get('reason'), job=meta.get('job_id'), files=files, base=base), \
        digest.hexdigest()


def tree_digest(base):
    digest = hashlib.sha256()
    for path in walk(base):
        digest.update(path.encode() + b'\0' + hashlib.sha256((Path(base) / path).read_bytes()).digest())
    return digest.hexdigest()


def label(state):
    """What became of a finished job that changed her own code, in words; None when unknown."""
    return dict(waiting_owner=f'写好了，等{owner_info.name}装', ready=f'写好了，等{owner_info.name}装',
                restarting='已装好，等重启', kept='已上线', rolled_back='已回滚',
                tests_failed='没写成：测试没通过', check_failed='没装：检查没通过', rejected=f'没装：{owner_info.name}没有同意',
                refused='没装上', install_failed='没装上', aborted='没装上').get(state)


def walk(base):
    """Release-relative paths of the regular files below base."""
    found = []
    for folder, dirs, names in os.walk(base):
        dirs[:] = sorted(d for d in dirs if not d.startswith('.') and d != '__pycache__'
                         and not (Path(folder) / d).is_symlink())
        for name in names:
            path = Path(folder) / name
            if not name.startswith('.') and path.is_file() and not path.is_symlink():
                found.append(path.relative_to(base).as_posix())
    return sorted(found)


def copy_tree(source, target):
    for rel in walk(source):
        dest = Path(target) / rel
        dest.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        shutil.copyfile(Path(source) / rel, dest)
        if dest.suffix in {'.command', '.sh'}:
            dest.chmod(0o700)


def unittest_runner(staging_dir, timeout=TEST_SECONDS, tests_dir=None, *, names=None):
    """Run the release's own tests/ against a tree. Returns (ok, passed, failed, output).

    The subprocess gets a throwaway HOME and ALUO_ROOT, so nothing it does can
    reach the live data directory.
    """
    staging_dir = Path(staging_dir)
    tests = Path(tests_dir) if tests_dir else staging_dir / 'tests'
    if not any(tests.glob('test_*.py')):
        return False, 0, 0, '这个版本里没有 tests/，无法验证补丁。'
    command = (['discover', '-s', str(tests), '-p', 'test_*.py'] if names is None else
               [Path(name).stem for name in names])
    with tempfile.TemporaryDirectory(prefix='aluo-selftest-') as scratch:
        env = dict(PATH=os.environ.get('PATH', '/usr/bin:/bin'), HOME=scratch,
                   TMPDIR=os.environ.get('TMPDIR') or tempfile.gettempdir(),
                   ALUO_ROOT=str(Path(scratch) / 'ALuo'), LANG='en_US.UTF-8',
                   PYTHONPATH=os.pathsep.join([str(staging_dir), str(tests)]),
                   PYTHONDONTWRITEBYTECODE='1')
        process = subprocess.Popen(
            [sys.executable, '-B', '-m', 'unittest', *command],
            cwd=staging_dir, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT, start_new_session=True)
        try:
            raw, _ = process.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            try:
                native.terminate_group(process, signal.SIGKILL)
            except OSError:
                process.kill()
            raw, _ = process.communicate()
            return False, 0, 0, raw.decode('utf8', 'replace') + '\n测试超过 %d 秒，已中止。' % timeout
    output = raw.decode('utf8', 'replace')
    counts = re.findall(r'^Ran (\d+) tests? in', output, re.M)
    total = int(counts[-1]) if counts else 0
    summaries = re.findall(r'^FAILED \((.*)\)\s*$', output, re.M)
    failed = sum(int(n) for k, n in re.findall(r'(failures|errors|unexpected successes)=(\d+)',
                                                 summaries[-1])) if summaries else 0
    ok = process.returncode == 0 and total > 0
    if not ok and not failed:
        failed = 1
    return ok, max(total - failed, 0), failed, output


def node_test_runner(trial, *, names=None, timeout=TEST_SECONDS):
    tests = (sorted((trial / 'tests').glob('test_*.mjs')) if names is None else
             [trial / 'tests' / name for name in names])
    if not tests:
        return 0, 0, ''
    path = os.pathsep.join([*os.get_exec_path(), '/opt/homebrew/bin', '/usr/local/bin'])
    node = shutil.which('node', path=path)
    if not node:
        return 0, 1, f'{tests[0].relative_to(trial)} 未运行：找不到 Node.js。'
    deadline = time.monotonic() + timeout
    passed, errors = 0, []
    with tempfile.TemporaryDirectory(prefix='aluo-selftest-') as scratch:
        env = dict(PATH=path, HOME=scratch, ALUO_ROOT=str(Path(scratch) / 'ALuo'))
        for test in tests:
            rel = test.relative_to(trial)
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                errors.append(f'{rel} 未运行：前端测试超时。')
                break
            try:
                subprocess.run([node, str(rel)], cwd=trial, env=env, umask=0o077,
                               timeout=remaining, check=True, stdin=subprocess.DEVNULL,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            except subprocess.CalledProcessError as e:
                errors.append(f'{rel} 失败（退出码 {e.returncode}）。')
            except subprocess.TimeoutExpired:
                errors.append(f'{rel} 超时。')
                break
            except OSError:
                errors.append(f'{rel} 无法运行。')
                break
            else:
                passed += 1
    if errors:
        return passed, len(errors), '\n'.join(errors)
    return passed, 0, f'{passed} 个前端测试文件通过。'


def _detached(args, log):
    with open(log, 'ab') as out:
        subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT,
                         start_new_session=True, close_fds=True, cwd='/')


def load_manager(release_root, home):
    """mac/manager.py of the running release, pointed at this installation."""
    spec = importlib.util.spec_from_file_location('aluo_release_manager',
                                                  Path(release_root) / 'mac' / 'manager.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.set_root(Path(home).parent)
    return module


class SelfUpdate:
    """State machine of her harness patches.

    States: refused, waiting_owner, rejected, tests_failed, check_failed, ready, restarting,
    kept, rolled_back, aborted, install_failed.
    manager needs: ROOT (Path), install_tree(source_dir, note) -> release name,
    and optionally current_release().
    run_tests(staging_dir) -> (ok, passed, failed, output).
    idle() -> bool tells whether a restart would interrupt a conversation.
    """

    def __init__(self, home, release_root, *, manager=None, run_tests=None, now=time.time,
                 idle=None, health=None, probation_seconds=PROBATION_SECONDS,
                 health_seconds=60, ready_seconds=120, check=None):
        self.check = check
        self.home = Path(home)
        self.release_root = Path(release_root).resolve()
        self._manager = manager
        self._tickets = {}  # never persisted in data-live
        self.run_tests = run_tests or unittest_runner
        self.now = now
        self.idle = idle
        self.health = health
        self.limits = dict(probation_seconds=probation_seconds, health_seconds=health_seconds,
                           ready_seconds=ready_seconds)
        self.path = self.home / 'selfupdate.json'
        self.lock = threading.RLock()
        self.work = threading.RLock()  # one patch is tested or installed at a time

    # ---- storage -------------------------------------------------------

    @property
    def manager(self):
        if self._manager is None:
            self._manager = load_manager(self.release_root, self.home)
        return self._manager

    def _load(self):
        try:
            data = json.loads(self.path.read_text(encoding='utf8'))
        except (OSError, ValueError):
            data = {}
        if not isinstance(data, dict):
            data = {}
        data.setdefault('patches', {})
        data.setdefault('history', [])
        return data

    def _write(self, path, value):
        path = Path(path)
        if path.is_symlink():
            raise OSError('control file is a link')
        with tempfile.NamedTemporaryFile('w', dir=path.parent, delete=False, encoding='utf8') as tmp:
            json.dump(value, tmp, ensure_ascii=False)
            tmp.flush()
            os.fsync(tmp.fileno())
        os.replace(tmp.name, path)

    def _set(self, patch_id, **fields):
        with self.lock:
            data = self._load()
            record = data['patches'].setdefault(patch_id, {'id': patch_id})
            record.update(fields, updated=self.now())
            if fields.get('state') == 'check_failed':
                data['history'].append(dict(patch_id=patch_id, outcome='check_failed',
                                            at=record['updated'], reason=record['reason']))
                del data['history'][:-200]
            self._write(self.path, data)
            return dict(record)

    def _record(self, patch_id):
        return dict(self._load()['patches'].get(patch_id) or {})

    def status(self, patch_id):
        """The stored record of a patch ({} when unknown)."""
        return self._record(patch_id)

    def all_records(self):
        """Every stored record by patch id, read once."""
        return self._load()['patches']

    # ---- judging a patch ------------------------------------------------

    def _diff(self, patch):
        lines = []
        for path, text in sorted(patch['files'].items()):
            old = self._current(path)
            lines += difflib.unified_diff((old or '').splitlines(), (text or '').splitlines(),
                                          'a/' + path if old is not None else '/dev/null',
                                          'b/' + path if text is not None else '/dev/null',
                                          lineterm='', n=3)
        return '\n'.join(lines)

    def _current(self, path):
        try:
            return (self.release_root / path).read_text(encoding='utf8')
        except (OSError, ValueError):
            return None

    def _stale(self, patch, path, text):
        base = patch.get('base', {}).get(path)
        if base is None:
            return False                    # stored before base hashes were recorded
        try:
            now = (self.release_root / path).read_bytes().decode('utf8', 'replace')
        except OSError:
            now = None
        return now != text and (hashlib.sha256(now.encode('utf8')).hexdigest() if now is not None else '') != base

    def evaluate(self, patch_id):
        """Classify a patch without touching anything."""
        try:
            patch, digest = load_patch(self.home, patch_id)
        except (ValueError, OSError) as e:
            return dict(id=patch_id, files=[], needs_owner=False, refused=str(e), digest='')
        refused = None
        if len(patch['files']) > MAX_FILES:
            refused = '一次补丁最多改 %d 个文件' % MAX_FILES
        files = []
        seen = set()
        for path, text in sorted(patch['files'].items(), key=lambda item: str(item[0])):
            why = refusal(path, text, self.release_root)
            if why is None and path.casefold() in seen:
                why = '同一个文件出现了两次：' + path
            if why:
                refused = refused or why
                files.append(dict(path=str(path), protected=True, added=0, removed=0))
                continue
            seen.add(path.casefold())
            current = self._current(path)
            old = (current or '').splitlines()
            new = (text or '').splitlines()
            if refused is None and self._stale(patch, path, text):
                refused = STALE + '，这个文件后来改过，需要对着现在的版本重新提：' + path
            ops = [op for op in difflib.SequenceMatcher(None, old, new).get_opcodes() if op[0] != 'equal']
            files.append(dict(path=path, protected=is_protected(path, current is not None),
                              added=sum(op[4] - op[3] for op in ops),
                              removed=sum(op[2] - op[1] for op in ops)))
        return dict(id=patch_id, files=files, refused=refused, digest=digest,
                    needs_owner=any(f['protected'] for f in files))

    # ---- building and testing -------------------------------------------

    def prepare(self, patch_id):
        """Apply the patch to a copy of the release and test the copy."""
        patch, digest = load_patch(self.home, patch_id)
        verdict = self.evaluate(patch_id)
        if verdict['refused'] or verdict['digest'] != digest:
            return dict(ok=False, staging_dir=None,
                        test=dict(ok=False, passed=0, failed=0, output_tail=verdict['refused'] or '补丁内容已变化'))
        base = Path(tempfile.mkdtemp(prefix='aluo-selfupdate-')).resolve()
        try:
            return self._build(patch, digest, base)
        except BaseException:           # a full disk, for one: advance() comes back every 30 s
            self._tickets.pop(str(base / 'files'), None)
            shutil.rmtree(base, ignore_errors=True)
            raise

    def _build(self, patch, digest, base):
        staging, trial = base / 'files', base / 'run'
        staging.mkdir(mode=0o700)
        copy_tree(self.release_root, staging)
        for path, text in patch['files'].items():
            target = staging / path
            if text is None:
                if target.exists():
                    target.unlink()
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text, encoding='utf8')
        problems = self._syntax(staging, patch['files'])
        if problems:
            ok, passed, failed, output = False, 0, 0, problems
        elif _broker().enabled():
            try:
                result = (outside.call('test', folder=str(staging)) if _broker() is outside
                          else _broker().call('test', patch_id=patch['id']))
                ok, passed, failed = result['ok'], result['passed'], result['failed']
                output = result['output_tail']
                if ok:
                    self._tickets[str(staging)] = result['ticket']
            except (OSError, ValueError) as e:
                ok, passed, failed, output = False, 0, 1, str(e)
        else:
            # Tests run in a second copy so that nothing they leave behind is released.
            trial.mkdir(mode=0o700)
            copy_tree(staging, trial)
            try:
                installed = self.release_root / 'tests'
                proposed = []
                for path in sorted((staging / 'tests').glob('test_*')):
                    original = installed / path.name
                    if path.suffix in ('.py', '.mjs') and path.is_file() and (
                            not original.is_file() or path.read_bytes() != original.read_bytes()):
                        proposed.append(path.name)
                # The baseline runs with the installed test files and helpers.
                # No proposed test module is present in its writable trial.
                shutil.rmtree(trial / 'tests', ignore_errors=True)
                if installed.is_dir():
                    copy_tree(installed, trial / 'tests')
                deadline = time.monotonic() + TEST_SECONDS
                if self.run_tests is unittest_runner:
                    ok, passed, failed, output = self.run_tests(trial, timeout=TEST_SECONDS)
                else:
                    ok, passed, failed, output = self.run_tests(trial)
                python_left = deadline - time.monotonic()
                node_left = TEST_SECONDS
                if ok:
                    started = time.monotonic()
                    js_passed, js_failed, js_output = node_test_runner(trial)
                    node_left -= time.monotonic() - started
                    ok = js_failed == 0
                    passed += js_passed
                    failed += js_failed
                    if js_output:
                        output = f'{output}\n{js_output}'
                if proposed:
                    extra = base / 'proposed'
                    extra.mkdir(mode=0o700)
                    copy_tree(staging, extra)
                    try:
                        python = [name for name in proposed if name.endswith('.py')]
                        node = [name for name in proposed if name.endswith('.mjs')]
                        if python:
                            good, n, bad, tail = unittest_runner(extra, timeout=max(0, python_left), names=python)
                            ok &= good
                            passed += n
                            failed += bad
                            output += '\n' + tail
                        if node:
                            n, bad, tail = node_test_runner(extra, names=node, timeout=node_left)
                            ok &= not bad
                            passed += n
                            failed += bad
                            output += '\n' + tail
                    finally:
                        shutil.rmtree(extra, ignore_errors=True)
            except Exception as e:                      # a broken runner is a failed test
                ok, passed, failed, output = False, 0, 0, '测试没有跑起来：%s' % e
            shutil.rmtree(trial, ignore_errors=True)
        test = dict(ok=bool(ok), passed=int(passed), failed=int(failed),
                    output_tail=str(output)[-TAIL:])
        if not ok:
            shutil.rmtree(base, ignore_errors=True)
            return dict(ok=False, staging_dir=None, test=test)
        return dict(ok=True, staging_dir=str(staging), test=test, digest=digest,
                    tree=tree_digest(staging))

    def _syntax(self, staging, changed):
        errors = []
        for rel in walk(staging):
            if rel.endswith('.py'):
                try:
                    compile((staging / rel).read_bytes(), rel, 'exec')
                except (SyntaxError, ValueError) as e:
                    errors.append('%s: %s' % (rel, e))
        node = shutil.which('node')
        for rel, text in changed.items():
            if node and text is not None and rel.endswith(('.js', '.mjs')):
                try:
                    done = subprocess.run([node, '--check', str(staging / rel)], capture_output=True,
                                          text=True, timeout=30, stdin=subprocess.DEVNULL)
                except (OSError, subprocess.SubprocessError) as e:
                    errors.append('%s: node --check 没有完成 (%s)' % (rel, type(e).__name__))
                    continue
                if done.returncode:
                    errors.append('%s: %s' % (rel, (done.stderr or done.stdout).strip()[-800:]))
        return '\n'.join(errors)

    # ---- the workflow ----------------------------------------------------

    def hold(self, patch_id, paused):
        """Share the final install lock, never the lock held during tests or review."""
        with self.lock:
            record = self._record(patch_id)
            if record.get('state') not in ('ready', 'waiting_owner'):
                return False
            if bool(record.get('chat_hold')) != paused:
                self._set(patch_id, chat_hold=paused)
            return True

    def cancel(self, patch_id):
        # deploy checks the same record under this lock. Never wait for a model
        # or a test run holding work, and never undo an installation.
        with self.lock:
            record = self._record(patch_id)
            if record.get('state') not in (None, 'waiting_owner', 'ready'):
                return
            if record.get('state') == 'ready' and (self._marker() or {}).get('patch_id') == patch_id:
                return
            self._set(patch_id, state='cancelled', staging_dir=None, check_retry=0, check_error='', chat_hold=False)
            self._drop_staging(record)
            return True

    def request(self, patch_id, ask=False):
        with self.work:
            record = self._record(patch_id)
            if record.get('state') == 'cancelled':
                return record
            record = self._request(patch_id, ask)
            if self.check is not None and record['state'] == 'ready':
                return self.check_ready(patch_id)
            return record

    def _request(self, patch_id, ask):
        """Take a proposed patch as far as it can go without the owner. Returns the record.
        With ask it waits for her whatever it touches: not even its tests run before that."""
        verdict = self.evaluate(patch_id)
        old = self._record(patch_id)
        if self.check is not None:
            ask = ask or old.get('ask', False)
        verdict['needs_owner'] = verdict['needs_owner'] or bool(ask)
        base = dict(files=verdict['files'], needs_owner=verdict['needs_owner'],
                    digest=verdict['digest'], reason='', test=None, staging_dir=None)
        if verdict['refused']:
            with self.lock:
                current = self._record(patch_id)
                if current.get('state') == 'cancelled':
                    return current
                self._drop_staging(current)
                return self._set(patch_id, state='refused', **dict(base, reason=verdict['refused']))
        if self.check is not None:
            base['ask'] = bool(ask)
            if old.get('digest') != verdict['digest']:
                base.update(check=None, check_digest=None, check_retry=0, check_error='')
            elif old.get('state') == 'check_failed':
                return old
            elif old.get('state') == 'ready' and old.get('check_retry', 0) > self.now() and not ask:
                return old
        approved = old.get('approved') == verdict['digest']      # approval covers one exact patch
        if verdict['needs_owner'] and not approved:
            with self.lock:
                current = self._record(patch_id)
                if current.get('state') == 'cancelled':
                    return current
                if self.check is not None:
                    self._drop_staging(old)
                return self._set(patch_id, state='waiting_owner', approved=None, **base)
        self._drop_staging(old)
        built = self.prepare(patch_id)
        with self.lock:
            now = self._record(patch_id)
            if now.get('state') == 'cancelled' or now.get('state') == 'rejected' != old.get('state'):
                self._drop_staging(built)
                return now
            if built['ok'] and built['digest'] != verdict['digest']:
                self._drop_staging(built)
                return self._set(patch_id, state='tests_failed', **dict(base, reason='补丁在测试期间变了，需要重新测试'))
            if not built['ok']:
                return self._set(patch_id, state='tests_failed',
                                 **dict(base, test=built['test'],
                                        reason=built['test']['output_tail'][-600:]))
            return self._set(patch_id, state='ready', **dict(
                base, test=built['test'], staging_dir=built['staging_dir'], tree=built['tree'],
                digest=built['digest']))

    def pending(self):
        """Patches waiting for the owner, with the diff computed here (not the agent's)."""
        waiting = []
        for patch_id, record in sorted(self._load()['patches'].items()):
            if record.get('state') != 'waiting_owner':
                continue
            try:
                patch, digest = load_patch(self.home, patch_id)
            except (ValueError, OSError):
                continue
            waiting.append(dict(id=patch_id, digest=digest, reason=str(patch.get('reason') or ''),
                                job=patch.get('job'), files=record.get('files', []),
                                changed=digest != record.get('digest'), diff=self._diff(patch)))
        return waiting

    def approve(self, patch_id, allow, by='workbench', *, digest=None):
        """The owner's answer. Approval is bound to the patch content she was shown.
        by='owner_request' means she started the job herself, which counts as her yes."""
        with self.lock:
            record = self._record(patch_id)
            if record.get('state') != 'waiting_owner':
                return record
            if not allow:
                return self._set(patch_id, state='rejected', approved=None, reason=f'{owner_info.name}没有同意')
        with self.work:
            with self.lock:
                record = self._record(patch_id)
                if record.get('state') != 'waiting_owner':
                    return record
                current = self.evaluate(patch_id)['digest']
                if digest is None and by == 'workbench':
                    digest = record.get('digest')
                if digest is not None and (not current or current != digest):
                    raise ValueError('请求内容已更改，请重新查看。')
                self._set(patch_id, approved=current, approved_by=str(by)[:40])
            return self.request(patch_id, ask=digest is not None)

    def _busy(self):
        if _broker().enabled():
            return self._marker() is not None
        return (Path(self.manager.ROOT) / 'pending_update.json').exists()

    def advance(self, owner_asked=None):
        if not self.work.acquire(blocking=False):
            return None
        try:
            return self._advance(owner_asked)
        finally:
            self.work.release()

    def _advance(self, owner_asked=None):
        """Move one left-behind patch forward; call from the periodic loop.

        A patch whose job the owner started is approved here (her ask is her yes),
        and a tested patch that could not be installed while another update was on
        probation is tested again on the current release and installed. Only one
        patch per call and never while an update is on probation, so each patch is
        rebuilt on top of the one before it. Returns the patch id handled, or None."""
        if self._busy():
            return None
        patches = self._load()['patches']
        if any(r.get('state') == 'restarting' for r in patches.values()):
            return None
        for patch_id, record in sorted(patches.items()):
            if record.get('chat_hold'):
                continue
            state = record.get('state')
            if state == 'waiting_owner':
                try:
                    job = load_patch(self.home, patch_id)[0].get('job')
                except (ValueError, OSError):
                    continue
                if not (owner_asked and owner_asked(job)):
                    continue
                record = self.approve(patch_id, True, by='owner_request')
            elif state == 'ready':
                if self.check is not None and record.get('check_retry', 0) > self.now():
                    continue
                if self.check is not None and record.get('staging_dir') and not self._checked(record):
                    # Ask for the missing verdict first: running every test again only pays once it can be installed.
                    if not self._checked(self.check_ready(patch_id)):
                        return patch_id
                record = self.request(patch_id)
            else:
                continue
            if record.get('state') == 'ready' and (self.check is None or self._checked(record)):
                self.deploy(patch_id)
            return patch_id
        return None

    @staticmethod
    def _checked(record):
        return bool(record.get('digest') and record.get('check_digest') == record['digest']
                    and (record.get('check') or {}).get('pass') is True)

    def check_ready(self, patch_id):
        """Serialize with builds, but never hold the status lock over a model call."""
        with self.work:
            record = self._record(patch_id)
            if self.check is None or record.get('state') != 'ready' or self._checked(record):
                return record
            if record.get('check_retry', 0) > self.now():
                return record
            digest = record['digest']
            if not record.get('staging_dir'):
                return self._set(patch_id, reason='需要重新测试和检查，暂不安装')
            error = 'invalid_output'
            try:
                result = dev_check.verdict(self.check(patch_id, dict(record)))
            except Exception as exc:
                error = getattr(exc, 'code', '') or type(exc).__name__
                result = None
            with self.lock:
                current = self._record(patch_id)
                if current.get('state') != 'ready' or current.get('digest') != digest:
                    return current
                try:
                    unchanged = load_patch(self.home, patch_id)[1] == digest
                except (ValueError, OSError):
                    unchanged = False
                if not unchanged:
                    self._drop_staging(current)
                    return self._set(patch_id, state='tests_failed', staging_dir=None,
                                     reason='补丁在检查期间变了，需要重新测试')
                if not result:
                    reason = dev_check.BUDGET if error == 'budget' else '检查暂时没有回应，稍后重试'
                    return self._set(patch_id, reason=reason, check_error=error, check_retry=self.now() + 300)
                fields = dict(check=result, check_digest=digest, check_retry=0, check_error='', reason='')
                if not result['pass']:
                    self._drop_staging(current)
                    fields.update(state='check_failed', staging_dir=None,
                                  reason='；'.join(result['problems']) or '检查没通过')
                return self._set(patch_id, **fields)

    def deploy(self, patch_id):
        """Install the tested tree as a release and ask for a restart into it."""
        with self.work, self.lock:
            record = self._record(patch_id)
            if record.get('state') != 'ready':
                return record or dict(id=patch_id, state='unknown')
            if record.get('chat_hold'):
                return dict(record, busy='等待本轮对话结束')
            if self.check is not None and not self._checked(record):
                return self._set(patch_id, reason=record.get('reason') or '这份补丁还没通过检查，暂不安装')
            if self._busy():
                return dict(record, busy='另一个更新还在观察期')
            staging = Path(record.get('staging_dir') or '')
            try:
                _, digest = load_patch(self.home, patch_id)
                fresh = digest == record.get('digest') and staging.is_dir() \
                    and tree_digest(staging) == record.get('tree')
            except (ValueError, OSError):
                fresh, digest = False, None
            if self.check is not None and digest and digest != record.get('digest'):
                self._drop_staging(record)
                return self._set(patch_id, check=None, check_digest=None, staging_dir=None,
                                 reason='补丁已变，需要重新测试和检查，暂不安装')
            if not fresh and digest == record.get('digest') and not staging.is_dir():
                # A restart cleared the tested copy. It stays ready: advance() tests it again.
                return dict(record, busy='刚重启过，正在重新测试')
            if not fresh:
                if self.check is not None:
                    self._drop_staging(record)
                return self._set(patch_id, state='tests_failed', staging_dir=None,
                                 reason='补丁在测试之后又变了，需要重新提交')
            try:
                if _broker().enabled():
                    current = self.release_root.name
                    result = _broker().call('install', ticket=self._tickets.get(str(staging)), patch_id=patch_id)
                    if result.get('busy'):
                        return dict(record, busy='另一个更新还在观察期')
                    name = result['release']
                else:
                    manager = self.manager
                    current = getattr(manager, 'current_release', lambda: None)() or self.release_root.name
                    name = manager.install_tree(staging, 'selfupdate ' + patch_id)
            except Exception as e:
                return self._set(patch_id, state='install_failed',
                                 reason=str(e) or type(e).__name__)
            if name == current:
                self._drop_staging(record)
                return self._set(patch_id, state='kept', staging_dir=None, release=name,
                                 reason='补丁没有改变任何发布文件')
            if not _broker().enabled():
                marker = Path(manager.ROOT) / 'pending_update.json'
                before = self.health() if self.health else None
                wired = not isinstance(before, dict) or (
                    before.get('wiring') == 'ready' and before.get('connected') is True)
                self._write(marker, dict(
                    from_release=current, to_release=name, patch_id=patch_id, at=self.now(),
                    # Only demand a QQ connection from the new release if the old one had it.
                    require_ready=bool(wired), **self.limits))
            self._drop_staging(record)
            result = self._set(patch_id, state='restarting', staging_dir=None, release=name,
                               from_release=current, asked=False)
        self.tick()
        return self._record(patch_id) or result

    def tick(self, force=False):
        """Ask for the restart once she is idle. Call this from a periodic loop."""
        with self.lock:
            patches = self._load()['patches']
            if any(record.get('state') == 'ready' for record in patches.values()):
                marker = self._marker() or {}
                patch_id = marker.get('patch_id')
                if marker.get('from_release') == self.release_root.name \
                        and patches.get(patch_id, {}).get('state') == 'ready':
                    # The app ended after the install and before it could write this down.
                    patches[patch_id] = self._set(patch_id, state='restarting', staging_dir=None, asked=False,
                                                  release=marker.get('to_release'), from_release=marker['from_release'])
            for patch_id, record in patches.items():
                if record.get('state') == 'restarting' and not record.get('asked'):
                    waited = self.now() - record.get('updated', 0)
                    if force or self.idle is None or self.idle() or waited > 900:
                        self.restart()
                        self._set(patch_id, asked=True, asked_at=self.now())
                        return True
        return False

    FORCE_AFTER = 900

    def restart_info(self):
        """What the owner should see about restarts: an installed update waiting for a
        quiet moment (and when it will restart anyway), and the probation now running."""
        waiting = None
        for patch_id, record in sorted(self._load()['patches'].items()):
            if record.get('state') == 'restarting' and not record.get('asked'):
                since = record.get('updated', 0)
                waiting = dict(patch_id=patch_id, release=record.get('release', ''),
                               since=since, force_at=since + self.FORCE_AFTER)
        marker = self._marker()
        probation = None
        if marker:
            asked = self._record(marker.get('patch_id', '')).get('asked_at')
            probation = dict(patch_id=marker.get('patch_id', ''), release=marker.get('to_release', ''),
                             installed_at=marker.get('at'), restarted_at=asked,
                             seconds=marker.get('probation_seconds'),
                             running=marker.get('to_release') == self.release_root.name)
        return dict(waiting=waiting, probation=probation, previous=self.previous_release())

    def previous_release(self):
        """The release a manual rollback would go back to, or None."""
        if _broker().enabled():
            return self._outside('previous')
        try:
            stack = json.loads((Path(self.manager.ROOT) / 'releases.json').read_text(encoding='utf8'))
        except (OSError, ValueError):
            return None
        if not isinstance(stack, list) or len(stack) < 2 or not all(type(x) is str for x in stack):
            return None
        return stack[-2]

    def rollback_now(self, launch=None):
        """The owner's rollback button. On probation the watchdog rolls back right away
        and records it; otherwise the installed Rollback action runs detached (it stops
        this process, so it must not be our child) and goes back one release."""
        if _broker().enabled():
            return _broker().call('rollback', owner_name=owner_info.name)
        if self.on_probation():
            self.report_unhealthy(f'{owner_info.name}手动回滚')
            return dict(mode='probation', to=(self._marker() or {}).get('from_release', ''))
        previous = self.previous_release()
        if not previous or not previous.startswith('1.0-'):
            raise ValueError('没有更早的 1.0 版本可以回退')
        script = self.release_root / 'mac' / 'run.sh'
        if not script.is_file():
            raise ValueError('这个版本里没有回退脚本')
        (launch or _detached)(['/bin/sh', str(script), 'rollback', '--no-open'],
                              Path(self.manager.ROOT) / 'rollback.log')
        return dict(mode='stack', to=previous)

    def restart_now(self):
        """The owner's restart button. Moves into a waiting update if there is one,
        otherwise just restarts the current release. Safe during probation: the
        supervisor keeps watching the same release."""
        if not self.tick(force=True):
            self.restart()
        return self.restart_info()

    def restart(self):
        """Ask the supervisor to restart the app (into a waiting update, if any)."""
        if _broker().enabled():
            _broker().call('restart')
        else:
            self._write(Path(self.manager.ROOT) / 'restart.request', dict(at=self.now()))

    # ---- after the restart -------------------------------------------------

    @staticmethod
    def _outside(key):
        try:
            return _broker().call('state')[key]
        except (OSError, ValueError):
            return None

    def _marker(self):
        if _broker().enabled():
            return self._outside('marker')
        try:
            value = json.loads((Path(self.manager.ROOT) / 'pending_update.json')
                               .read_text(encoding='utf8'))
        except (OSError, ValueError):
            return None
        return value if isinstance(value, dict) else None

    def on_probation(self):
        """The marker if this very release is being watched right now."""
        marker = self._marker()
        return marker if marker and marker.get('to_release') == self.release_root.name else None

    def report_unhealthy(self, reason):
        """Tell the supervisor this release cannot work. Only counts on probation."""
        marker = self.on_probation()
        if not marker:
            return False
        self._write(self.home / 'selfupdate-unhealthy.json',
                    dict(patch_id=marker.get('patch_id'), reason=str(reason)[:300], at=self.now()))
        return True

    def collect_result(self):
        """Pick up the supervisor's verdict on the last update (call at start and periodically)."""
        source = self.home / 'selfupdate-result.json'
        try:
            if source.is_symlink():
                return None
            result = json.loads(source.read_text(encoding='utf8'))
        except FileNotFoundError:
            self._recover_missing_result()
            return None
        except (OSError, ValueError):
            return None
        if not isinstance(result, dict) or result.get('outcome') not in ('kept', 'rolled_back', 'aborted'):
            return None
        with self.lock:
            data = self._load()
            entry = dict(patch_id=result.get('patch_id'), outcome=result['outcome'],
                         reason=str(result.get('reason') or ''), at=result.get('at'),
                         from_release=result.get('from_release'),
                         to_release=result.get('to_release'))
            data['history'].append(entry)
            del data['history'][:-200]
            record = data['patches'].get(entry['patch_id'])
            if record:
                record.update(state=result['outcome'], reason=entry['reason'], updated=self.now())
            self._write(self.path, data)
            source.unlink()
        return entry

    def _recover_missing_result(self):
        """A previous supervisor may have removed the marker without saving a verdict."""
        with self.lock:
            data = self._load()
            stranded = [(patch_id, record) for patch_id, record in data['patches'].items()
                        if record.get('state') == 'restarting']
            if not stranded:
                return
            if _broker().enabled():
                # A failed broker request is not evidence that the marker is absent.
                if _broker().call('state')['marker'] is not None:
                    return
            else:
                try:
                    (Path(self.manager.ROOT) / 'pending_update.json').lstat()
                    return
                except FileNotFoundError:
                    pass
            # The supervisor publishes the result before removing its marker.
            if (self.home / 'selfupdate-result.json').exists():
                return
            for patch_id, record in stranded:
                reason = '更新结果缺失'
                record.update(state='aborted', reason=reason, updated=self.now())
                data['history'].append(dict(patch_id=patch_id, outcome='aborted', reason=reason,
                                            at=self.now(), from_release=record.get('from_release'),
                                            to_release=record.get('release')))
            del data['history'][:-200]
            self._write(self.path, data)

    def history(self):
        """Applied, rolled back, aborted and review-rejected updates, oldest first."""
        return list(self._load()['history'])

    def _drop_staging(self, record):
        folder = record.get('staging_dir')
        self._tickets.pop(folder, None)
        if folder and Path(folder).name == 'files' and Path(folder).parent.name.startswith('aluo-selfupdate-'):
            shutil.rmtree(Path(folder).parent, ignore_errors=True)
