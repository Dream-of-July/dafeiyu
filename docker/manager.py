"""Volume multi-version releases for the Docker runtime.

Mirrors ``mac/manager.py`` state files but rooted at ``/data`` and owned by
the supervisor (root). ``contents``/``fingerprint`` are always loaded from
the trusted base image copy of ``mac/manager.py`` — never from candidate code.
"""
import compileall
import hashlib
import importlib.util
import json
import os
import re
import shutil
import stat
import tempfile
import time
from pathlib import Path

NAME = re.compile(r'(?:0\.[345]|1\.0)-[0-9a-f]{20}')
LIMITS = dict(probation_seconds=600, health_seconds=60, ready_seconds=120)
TRUSTED_BASE = Path(__file__).resolve().parents[1]


class Failure(Exception):
    pass


def _load_mac_manager(base):
    path = Path(base) / 'mac/manager.py'
    spec = importlib.util.spec_from_file_location('dafeiyu_mac_manager', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _chmod_tree(root, *, dir_mode=0o755, file_mode=0o644, uid=None, gid=None):
    for current, dirs, files in os.walk(root):
        current_path = Path(current)
        if uid is not None and gid is not None and os.geteuid() == 0:
            os.chown(current_path, uid, gid)
        os.chmod(current_path, dir_mode)
        for name in files:
            item = current_path / name
            if item.is_symlink():
                continue
            if uid is not None and gid is not None and os.geteuid() == 0:
                os.chown(item, uid, gid)
            mode = 0o755 if item.suffix == '.sh' else file_mode
            os.chmod(item, mode)


class Manager:
    def __init__(self, data, base=None):
        self.ROOT = Path(data)
        self.BASE = Path(base) if base is not None else TRUSTED_BASE
        self.RELEASES = self.ROOT / 'releases'
        self.HOME = self.ROOT / 'data-live'
        self.STATE = self.ROOT / 'releases.json'
        self.LIVE = self.ROOT / 'server.json'
        self.MARKER = self.ROOT / '.aluo-managed'
        self.PENDING = self.ROOT / 'pending_update.json'
        self.RESULT = self.HOME / 'selfupdate-result.json'
        self.UNHEALTHY = self.HOME / 'selfupdate-unhealthy.json'
        self.BASE_RECORD = self.ROOT / 'base_release.json'
        self.mac = _load_mac_manager(self.BASE)
        # A Mac never runs these files, so there they do not count as part of the release.
        self.mac.TYPES['docker'] = {'.py', '.yml', '.md', '.mjs'}

    # -- tiny 0600 JSON state (supervisor is the only writer) ----------------
    def write(self, path, value):
        path = Path(path)
        if path.is_symlink():
            raise Failure('控制文件异常，已中止。')
        body = json.dumps(value, ensure_ascii=False).encode('utf-8')
        fd, name = tempfile.mkstemp(dir=str(path.parent), prefix='.state-')
        try:
            if path.parent == self.HOME and os.geteuid() == 0:
                os.fchown(fd, 10001, 10001)
            os.fchmod(fd, 0o600)
            view = memoryview(body)
            while view:
                view = view[os.write(fd, view):]
            os.fsync(fd)
        finally:
            os.close(fd)
        os.replace(name, path)

    def read(self, path):
        path = Path(path)
        if path.is_symlink() or not path.is_file():
            raise Failure('找不到有效的本机状态，请先安装。')
        return json.loads(path.read_text(encoding='utf8'))

    def read_or(self, path, default):
        try:
            return self.read(path)
        except Exception:
            return default

    def stack(self):
        value = self.read_or(self.STATE, [])
        return value if isinstance(value, list) and all(isinstance(x, str) for x in value) else []

    def save_stack(self, stack):
        self.write(self.STATE, stack)

    def restack(self, top, drop=None):
        """Move ``top`` to the top of ``releases.json`` (optionally popping ``drop``)."""
        stack = self.stack()
        if drop and stack and stack[-1] == drop:
            stack.pop()
        if top in stack:
            stack.remove(top)
        stack.append(top)
        self.save_stack(stack)
        return stack

    # -- releases ------------------------------------------------------------
    def contents(self, source):
        return self.mac.contents(Path(source), version='1.0')

    def fingerprint(self, source):
        return self.mac.fingerprint(Path(source), version='1.0')

    def release_path(self, name):
        if not NAME.fullmatch(name or ''):
            raise Failure('无效的版本记录。')
        target = self.RELEASES / name
        if target.is_symlink():
            raise Failure('版本路径不能使用链接。')
        return target

    def stage(self, source, sdk_local=None):
        """Copy distribution files into a fresh release dir (0755/0644 root:root).

        ``self.RELEASES`` itself is ``0750 root:dafeiyu``, so only ``dafeiyu``
        (10001) can read releases; ``workshop`` (10002) and ``media`` (10003)
        cannot enter the directory at all.
        """
        self.RELEASES.mkdir(mode=0o750, exist_ok=True)
        if os.geteuid() == 0:
            os.chown(self.RELEASES, 0, 10001)
            os.chmod(self.RELEASES, 0o750)
        with tempfile.TemporaryDirectory(dir=self.RELEASES) as folder:
            temp = Path(folder) / 'files'
            temp.mkdir(mode=0o755)
            for rel in self.contents(source):
                dest = temp / rel
                dest.parent.mkdir(parents=True, exist_ok=True)
                with dest.open('xb') as f:
                    f.write((Path(source) / rel).read_bytes())
                    f.flush()
                    os.fsync(f.fileno())
            if sdk_local:
                src = Path(sdk_local)
                if src.is_file() and not src.is_symlink():
                    dest = temp / 'luo/_sdk_local.json'
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    dest.write_bytes(src.read_bytes())
            name = self.fingerprint(temp)
            target = self.RELEASES / name
            if target.exists() and not self.intact(name):
                # A power cut can leave a file of it empty. This source is the same version, intact.
                target.rename(Path(folder) / 'damaged')
            if not target.exists():
                # Precompile luo/ bytecode only; mac/platforms/windows/docker must
                # stay .pyc-free so broker.protected() matches clean snapshots.
                luo_dir = temp / 'luo'
                if luo_dir.is_dir():
                    compileall.compile_dir(
                        str(luo_dir), quiet=2,
                        stripdir=str(temp), prependdir=str(target),
                    )
                _chmod_tree(temp, dir_mode=0o755, file_mode=0o644, uid=0, gid=0)
                os.replace(temp, target)
            return name, target

    def intact(self, name):
        try:
            return self.fingerprint(self.release_path(name)) == name
        except (Failure, OSError, ValueError, SyntaxError, self.mac.Failure):
            return False

    def install_tree(self, source, note='', *, sdk_local=None, push=True, cancelled=None):
        name, _target = self.stage(source, sdk_local=sdk_local)
        if push:
            self.restack(name)
        return name

    def sync_base(self, source, *, sdk_local=None, pin=False):
        """Sync BASE into volume releases, skipping disk copy when unchanged."""
        current = self.current_release()
        current_ok = bool(current and NAME.fullmatch(current) and (self.RELEASES / current).is_dir())
        if pin and current_ok:
            return current, False
        base_fp = self.fingerprint(source)
        sdk_hash = ''
        if sdk_local:
            src = Path(sdk_local)
            if src.is_file() and not src.is_symlink():
                sdk_hash = hashlib.sha256(src.read_bytes()).hexdigest()
        rec = self.read_or(self.BASE_RECORD, {})
        recorded = rec.get('release') if isinstance(rec, dict) else None
        recorded_ok = bool(isinstance(recorded, str) and NAME.fullmatch(recorded)
                           and (self.RELEASES / recorded).is_dir())
        if (current_ok and recorded_ok
                and rec.get('base') == base_fp
                and rec.get('sdk_sha256', '') == sdk_hash):
            return current, False
        if not current_ok:
            name = self.install_tree(source, sdk_local=sdk_local, push=True)
            self.write(self.BASE_RECORD, {'release': name, 'base': base_fp, 'sdk_sha256': sdk_hash})
            return name, True
        staged_name, _target = self.stage(source, sdk_local=sdk_local)
        switched = False
        if staged_name != recorded:
            trial = self.pending()
            if trial:
                self.settle(trial, 'aborted', '镜像升级取代试用中的自更新')
            self.restack(staged_name)
            switched = True
        self.write(self.BASE_RECORD, {'release': staged_name, 'base': base_fp, 'sdk_sha256': sdk_hash})
        return self.current_release(), switched

    def prune_releases(self, keep_stack=2):
        """Remove unreferenced old releases while preserving active/rollback/base/trial."""
        if not self.RELEASES.is_dir():
            return []
        keep = set(self.stack()[-max(1, int(keep_stack)):])
        rec = self.read_or(self.BASE_RECORD, {})
        if isinstance(rec, dict) and isinstance(rec.get('release'), str):
            keep.add(rec['release'])
        trial = self.pending()
        if trial:
            keep.add(trial['from_release'])
            keep.add(trial['to_release'])
        removed = []
        for entry in sorted(self.RELEASES.iterdir()):
            if entry.is_symlink() or not entry.is_dir():
                continue
            if not NAME.fullmatch(entry.name) or entry.name in keep:
                continue
            shutil.rmtree(entry, ignore_errors=True)
            if not entry.exists():
                removed.append(entry.name)
        return removed

    def stage_gateway(self, release_path, gateway_dir):
        """Materialize ``web/*.mjs`` in a 0700 dafeiyu-owned dir for ``plan.mjs``."""
        web_src = Path(release_path) / 'web'
        gw = Path(gateway_dir)
        gw.mkdir(parents=True, mode=0o700, exist_ok=True)
        if os.geteuid() == 0:
            os.chown(gw, 10001, 10001)
        os.chmod(gw, 0o700)
        is_root = os.geteuid() == 0
        keep = set()
        for src in sorted(web_src.glob('*.mjs')):
            if src.is_symlink() or not src.is_file():
                continue
            keep.add(src.name)
            dest = gw / src.name
            data = src.read_bytes()
            try:
                st = os.lstat(dest)
                if (stat.S_ISREG(st.st_mode) and st.st_nlink == 1
                        and (st.st_mode & 0o777) == 0o600
                        and (not is_root or (st.st_uid == 10001 and st.st_gid == 10001))
                        and st.st_size == len(data)
                        and dest.read_bytes() == data):
                    continue
            except OSError:
                pass
            tmp = gw / ('.' + src.name + '.tmp')
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
            try:
                if is_root:
                    os.fchown(fd, 10001, 10001)
                os.fchmod(fd, 0o600)
                view = memoryview(data)
                while view:
                    view = view[os.write(fd, view):]
                os.fsync(fd)
            finally:
                os.close(fd)
            os.replace(tmp, dest)
        for existing in list(gw.iterdir()):
            if existing.name not in keep and existing.is_file() and not existing.is_symlink():
                try:
                    existing.unlink()
                except OSError:
                    pass
        return gw

    def current_release(self):
        stack = self.stack()
        return stack[-1] if stack else None

    def pending(self):
        try:
            if self.PENDING.is_symlink():
                return None
            value = json.loads(self.PENDING.read_text(encoding='utf8'))
        except (OSError, ValueError):
            return None
        names = [value.get(k) for k in ('from_release', 'to_release')] if isinstance(value, dict) else []
        if len(names) != 2 or names[0] == names[1]:
            return None
        if not all(isinstance(n, str) and NAME.fullmatch(n) for n in names):
            return None
        return value

    def record_rollback(self, trial, reason):
        """Persist rolled_back state into selfupdate.json before returning to old release."""
        path = self.HOME / 'selfupdate.json'
        try:
            data = self.read(path)
            record = data['patches'][trial['patch_id']]
            if (record.get('state') == 'restarting'
                    and record.get('release') == trial['to_release']
                    and record.get('from_release') == trial['from_release']):
                record.update(state='rolled_back', reason=reason, updated=time.time())
                self.write(path, data)
        except Exception:
            pass

    def settle(self, trial, outcome, reason):
        try:
            self.write(self.RESULT, dict(patch_id=trial.get('patch_id'), outcome=outcome,
                                         reason=reason, at=time.time(),
                                         from_release=trial['from_release'],
                                         to_release=trial['to_release']))
        except Exception:
            pass
        for path in (self.PENDING, self.UNHEALTHY):
            try:
                path.unlink()
            except OSError:
                pass

    def complaint(self, trial):
        try:
            if self.UNHEALTHY.is_symlink():
                return ''
            value = json.loads(self.UNHEALTHY.read_text(encoding='utf8'))
        except (OSError, ValueError):
            return ''
        if isinstance(value, dict) and value.get('patch_id') == trial.get('patch_id'):
            reason = value.get('reason')
            return '新版本自报异常：' + (reason[:300] if isinstance(reason, str) else '')
        return ''
