"""Official releases only. Loaded by the supervisor from its own protected tree."""
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import threading
import unicodedata
import zipfile

# The isolated manager cannot use sys.path, nor trust luo/ in a self-edited release.
_spec = importlib.util.spec_from_file_location(
    'aluo_official_release', Path(__file__).resolve().parents[1] / 'platforms/official_release.py')
feed = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(feed)

FILES = 8192
EXPANDED = 256 << 20
SDK_LIMIT = 4 << 20
ACTIVE = ('checking', 'downloading', 'installing')
INVALID = '安装包内容异常，已停止更新。'
CANCELLED = '更新已取消。'


def require(ok, reason=INVALID):
    if not ok:
        raise feed.Invalid(reason)


def unpack(archive, destination, cancelled):
    with zipfile.ZipFile(archive) as z:
        items = z.infolist()
        require(0 < len(items) <= FILES and sum(i.file_size for i in items) <= EXPANDED)
        root, seen = None, set()
        for item in items:
            require(not cancelled(), CANCELLED)
            name = item.orig_filename
            require(name == item.filename and '\\' not in name and not item.flag_bits & 1)
            parts = name.removesuffix('/').split('/')
            require(0 < len(parts) <= 32 and all(p not in ('', '.', '..') and ':' not in p for p in parts))
            root = root or parts[0]
            require(parts[0] == root and (len(parts) > 1 or item.is_dir()))
            key = unicodedata.normalize('NFD', '/'.join(parts)).casefold()
            require(key not in seen)
            seen.add(key)
            kind = stat.S_IFMT(item.external_attr >> 16)
            require(kind in (0, stat.S_IFDIR if item.is_dir() else stat.S_IFREG))
            require(item.compress_type in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED))
            path = destination.joinpath(*parts)
            if item.is_dir():
                require(not item.file_size)
                path.mkdir(mode=0o700, parents=True, exist_ok=True)
                continue
            path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            with z.open(item) as source, path.open('xb') as target:
                while chunk := source.read(65536):
                    require(not cancelled(), CANCELLED)
                    target.write(chunk)
                require(target.tell() == item.file_size)
        return destination / root


def carry_sdk(old, tree):
    name = 'luo/_sdk_local.json'
    source, target = old / name, tree / name
    if target.exists():
        require(target.is_file())
        return
    if not source.exists():
        return
    require(not source.parent.is_symlink())
    fd = os.open(source, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, 'rb') as f:
        info = os.fstat(fd)
        require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_size <= SDK_LIMIT)
        body = f.read(SDK_LIMIT + 1)
        require(len(body) == info.st_size)
    with target.open('xb') as out:
        out.write(body)


def download(info, path, certificates, cancelled, progress):
    received, digest = 0, hashlib.sha256()
    with path.open('xb') as target:
        for chunk in feed.chunks(info['download'], certificates, cancelled, 900):
            received += len(chunk)
            require(received <= info['size'] <= feed.LIMIT, '安装包大小不符，请重新下载。')
            digest.update(chunk)
            target.write(chunk)
            progress(received)
    require(received == info['size'], '下载不完整，请重试。')
    require('sha256:' + digest.hexdigest() == info['digest'], '安装包校验失败，请重新下载。')


class Update:
    def __init__(self, broker):
        self.broker, self.m = broker, broker.m
        self.path = self.m.ROOT / 'official-update.json'
        self.log = self.m.ROOT / 'install.log'
        self.lock = threading.RLock()
        self.worker = self.installer = None
        self.status = dict(phase='idle', version='', received=0, total=0, reason='')
        if self.path.is_file():
            saved = self.m.private_json(self.path, 4096)
            # A manual rollback can leave a successful result from a later release.
            if saved['phase'] != 'done' or saved['version'] == self.m.public_version(broker.release):
                self.status.update(saved)

    def close(self):
        if self.worker and self.worker.ident is not None:
            self.worker.join()

    def latest(self, cancelled, beta=False):
        return feed.latest(self.m.public_version(self.broker.release), self.m.fence.CERTIFICATES, cancelled, beta=beta)

    def check(self, cancelled, beta=False):
        try:
            info = feed.public(self.latest(cancelled, beta=beta))
        except feed.Invalid as exc:
            raise self.m.broker.Refused(str(exc)) from None
        except (OSError, ValueError, TypeError, RecursionError):
            raise self.m.broker.Refused(feed.NETWORK) from None
        try:
            notes = self.m.private_json(self.m.ROOT / 'release-notes.json')
            modified = notes[self.broker.release.name]['note'].startswith('selfupdate ')
        except (OSError, ValueError, TypeError, KeyError, AttributeError, self.m.Failure):
            modified = False
        return dict(info, modified=modified)

    def save(self, phase, **fields):
        with self.lock:
            self.status.update(phase=phase, **fields)
            self.m.write(self.path, self.status)

    def _result(self):
        # Ignore earlier attempts at the same fingerprint, including install_tree's staged record.
        target = self.status.get('target')
        if not target:
            return None
        try:
            fd = os.open(self.log, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            with os.fdopen(fd, 'rb') as log:
                if not stat.S_ISREG(os.fstat(fd).st_mode):
                    return None
                log.seek(self.status['offset'])
                for line in log.read(65536).splitlines():
                    entry = json.loads(line)
                    if entry.get('new') == target and entry.get('result') != 'staged':
                        return entry.get('result')
        except (OSError, ValueError, AttributeError):
            pass
        return None

    def state(self):
        with self.lock:
            if self.status['phase'] in ACTIVE and not (self.worker and self.worker.is_alive()):
                self._settle()
            return {k: self.status[k] for k in ('phase', 'version', 'received', 'total', 'reason')}

    def _settle(self):
        if self.installer and self.installer.poll() is None:
            return
        # The replacement broker can answer before install has committed releases.json.
        with self.m.lock('manage.lock') as acquired:
            if acquired is None:
                return
            outcome = self._result()
            target = self.status.get('target')
            if (target == self.broker.release.name and outcome in ('ok', None)
                    and self.m.public_version(self.broker.release) == self.status['version']
                    and self.m.read(self.m.STATE)[-1:] == [target]):
                self.save('done')
            elif outcome == 'fell_back':
                self.save('failed', reason='新版未能安装，已恢复原版本。')
            else:
                self.save('failed', reason='更新未完成，请重新尝试。')

    def busy(self):
        return self.state()['phase'] in ACTIVE

    def start(self, version, beta=False):
        # Broker.update serializes admission with self-patch installation and rollback.
        m = self.m
        try:
            feed.version_key(version)
        except feed.Invalid as exc:
            raise m.broker.Refused(str(exc)) from None
        with self.lock:
            m.broker.require(not self.busy(), '正在更新，请稍后再试。')
            m.broker.require(not m.pending(), '自改补丁还在观察期，请稍后再更新。')
            with m.lock('manage.lock') as acquired:
                m.broker.require(acquired is not None, '正在安装其他版本，请稍后再试。')
            self.status = dict(version=version, received=0, total=0, reason='')
            self.save('checking')
            self.installer = None
            self.worker = threading.Thread(target=self._run, args=(version, beta), daemon=True, name='official-update')
            self.worker.start()
            return self.state()

    def _run(self, version, beta=False):
        cancelled = self.broker.done.is_set
        m = self.m
        try:
            info = self.latest(cancelled, beta=beta)
            require(info['version'] == version and info['newer'], '版本信息有变化，请重新检查更新。')
            staging = m.ROOT / 'staging'
            staging.mkdir(mode=0o700, exist_ok=True)
            require(not staging.is_symlink())
            with tempfile.TemporaryDirectory(dir=staging) as folder:
                base = Path(folder)
                self.save('downloading', total=info['size'])
                archive = base / 'package.zip'
                download(info, archive, m.fence.CERTIFICATES, cancelled, self._progress)
                self.save('checking')
                tree = unpack(archive, base / 'files', cancelled)
                require(m.public_version(tree) == version, '安装包中的版本号不符，请重新检查更新。')
                carry_sdk(self.broker.release, tree)
                require(not cancelled(), CANCELLED)
                self.save('installing')
                name = m.install_tree(tree, 'official ' + version, cancelled=cancelled)
            require(not cancelled(), CANCELLED)
            require(not m.pending(), '自改补丁还在观察期，请稍后再更新。')
            target = m.release(name)
            offset = self.log.stat().st_size if self.log.exists() else 0
            self.save('installing', target=name, offset=offset)
            args = [sys.executable, '-I', '-B', str(target / 'mac/manager.py'),
                    'install', '--no-open', '--port', str(self.broker.port)]
            require(not cancelled(), CANCELLED)
            self.installer = subprocess.Popen(args, start_new_session=True, cwd=target,
                                              env=dict(os.environ, ALUO_ROOT=str(m.ROOT)),
                                              stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                              stderr=subprocess.DEVNULL)
            return
        except feed.Invalid as exc:
            reason = str(exc)
        except (zipfile.BadZipFile, NotImplementedError):
            reason = INVALID
        except Exception:
            reason = '更新失败，请检查网络和磁盘空间后重试。'
        self.save('failed', reason=CANCELLED if cancelled() else reason)

    def _progress(self, received):
        with self.lock:
            self.status['received'] = received
