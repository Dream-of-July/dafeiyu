"""Only the installation owner reads GitHub and selects files for an upgrade."""
from hashlib import sha256
import os
from pathlib import Path
import stat
import tempfile
import threading
import time
import zipfile

from platforms import official_release as feed
from . import package


ROLLED_BACK = '新版未能启动，已恢复原版本。'


class Updates:
    channels = True

    def __init__(self, client):
        self.client = client

    def check(self, beta=False):
        return self.client.manage('update', 'check', dict(beta=beta))

    def install(self, version, beta=False):
        result = self.client.manage('update', 'install', dict(version=version, beta=beta))
        if result['phase'] == 'failed':
            raise feed.Invalid(result['reason'])
        return result

    def state(self):
        return self.client.manage('update', 'state')


def _download(info, folder, progress, cancelled):
    archive = folder / 'download.zip'
    digest = sha256()
    received = 0
    with archive.open('xb') as stream:
        for block in feed.chunks(info['download'], (), cancelled, 180):
            received += len(block)
            if received > info['size']:
                raise feed.Invalid('安装包大小不符。')
            stream.write(block)
            digest.update(block)
            progress(received)
        stream.flush()
        os.fsync(stream.fileno())
    if received != info['size'] or 'sha256:' + digest.hexdigest() != info['digest']:
        raise feed.Invalid('安装包大小或校验信息不符。')
    return archive, digest.hexdigest()


def _package(archive, digest):
    # Official installer bundles contain another ZIP. Never unpack or run the outer scripts.
    with zipfile.ZipFile(archive) as bundle:
        if package.MANIFEST in bundle.namelist():
            return archive, digest
        items = [i for i in bundle.infolist() if i.filename.split('/')[-1] == 'release.zip']
        if len(items) != 1:
            raise ValueError()
        item = items[0]
        if (not 0 < item.file_size <= package.MAX_TOTAL or item.orig_filename != item.filename
                or stat.S_ISLNK(item.external_attr >> 16) or '\\' in item.filename
                or any(p in ('', '.', '..') or ':' in p for p in item.filename.split('/'))):
            raise ValueError()
        inner = archive.with_name('release.zip')
        checksum = sha256()
        with bundle.open(item) as source, inner.open('xb') as output:
            while block := source.read(65536):
                output.write(block)
                checksum.update(block)
        if inner.stat().st_size != item.file_size:
            raise ValueError()
        return inner, checksum.hexdigest()


class Manager:
    """Retained by Installation across worker restarts, including the probation period."""
    def __init__(self, installation):
        self.app = installation
        self.lock = threading.Lock()
        self.status = dict(phase='idle', version='', received=0, total=0, reason='')
        self.job = None
        self.cancel = threading.Event()
        self.watch()
        # The selected pair and its baseline survive a stop or a new manager.
        trial = self._trial()
        if trial:
            selected, phase = trial
            self.status.update(phase=phase, version=selected['active']['version'],
                               reason=ROLLED_BACK if phase == 'failed' else '')

    def _trial(self):
        """Recover the official update from the durable selection, including a completed return."""
        try:
            state = self.app._state()
            selected = self.app._trial_record()['state']
            returned = dict(active=state['previous'], previous=state['active'])
            if (selected not in (state, returned) or not selected['active']
                    or 'patch' in selected['active']):
                return None
            if selected == returned:
                return selected, 'failed'
            return selected, 'installing' if self.app._on_trial(state) else 'done'
        except (OSError, ValueError, KeyError, TypeError, RecursionError):
            return None

    def watch(self):
        self.started_at = time.time()

    def probation(self):
        from .patch_state import name
        trial = self._trial()
        if trial and trial[1] == 'installing':
            selected = trial[0]
            return dict(from_release=name(selected['previous']), to_release=name(selected['active']),
                        probation_seconds=600, health_seconds=60, ready_seconds=120, at=self.started_at)
        return None

    def attach(self, restart, *, health=None):
        self.health = health
        self.restart = restart
        self.cancel = threading.Event()
        self.watch()

    def baseline(self):
        from .supervisor import connection
        if self.health is None:
            # An unbound installation has no transport. Never infer offline for a live binding.
            if self.app.binding() == {'enabled': False}:
                return False
            value = None
        else:
            value = connection(self.health())
        if value is None:
            raise feed.Invalid('无法确认更新前的 QQ 连接状态，已保留原版本。')
        return value

    def close(self):
        self.cancel.set()
        if self.job:
            self.job.join()

    def state(self):
        with self.lock:
            trial = self._trial()
            if (trial and self.status['phase'] in ('installing', 'done')
                    and trial[0]['active']['version'] == self.status['version']):
                if trial[1] == 'failed' and self.status['phase'] == 'done':
                    self.status.update(phase='failed', reason=ROLLED_BACK)
                if trial[1] == 'installing':
                    return dict(self.status, probation=True)
            return self.status.copy()

    def _save(self, **values):
        with self.lock:
            self.status.update(values)

    def _latest(self, cancelled, beta=False):
        current = self.app._state()['active']['version']
        if current.startswith('1.0.'):
            raise feed.Invalid('没有找到正式发布的版本。')
        return feed.latest(current, cancelled=cancelled, windows=True, beta=beta)

    def check(self, beta=False):
        try:
            return feed.public(self._latest(self.cancel.is_set, beta=beta))
        except feed.Invalid:
            raise
        except Exception:
            raise feed.Invalid(feed.NETWORK) from None

    def install(self, version, beta=False):
        feed.version_key(version)
        with self.lock:
            if (self.cancel.is_set() or self.status['phase'] in ('checking', 'downloading', 'installing')
                    or self.job and self.job.is_alive() or version.startswith('1.0.')):
                raise ValueError()
            if self.app._on_trial(self.app._state()):
                # The broker can return a refusal without replacing the update being watched.
                return dict(phase='failed', version=version, received=0, total=0,
                            reason='正在更新，请稍后再试。')
            self.status.update(phase='checking', version=version, received=0, total=0, reason='')
            self.job = threading.Thread(target=self._run, args=(version, beta), daemon=True)
            self.job.start()
            return self.status.copy()

    def _run(self, version, beta=False):
        from .lifecycle import locked
        cancelled = self.cancel.is_set
        try:
            info = self._latest(cancelled, beta=beta)
            if not info['newer'] or info['version'] != version:
                raise feed.Invalid('版本信息有变化，请重新检查更新。')
            with locked(self.app.operation), tempfile.TemporaryDirectory(
                    dir=self.app.root, ignore_cleanup_errors=True) as temp:
                if self.app._on_trial(self.app._state()):
                    raise feed.Invalid('正在更新，请稍后再试。')
                self._save(phase='downloading', total=info['size'])
                archive, digest = _download(info, Path(temp), lambda n: self._save(received=n), cancelled)
                self._save(phase='checking')
                inner, checksum = _package(archive, digest)
                if cancelled():
                    raise feed.Invalid('更新已取消。')
                self._save(phase='installing')
                self.app._install_locked(inner, checksum, upgrade=True, expected=version, cancelled=cancelled)
                self.restart()
        except feed.Invalid as error:
            self._save(phase='failed', reason=str(error))
        except OSError:
            self._save(phase='failed', reason='更新未完成，请检查磁盘空间、权限和试运行日志。')
        except Exception:
            self._save(phase='failed', reason='安装包校验或试运行失败。')

    def confirm(self, version):
        """Report the running release to the page. The lifecycle owns confirmed.id."""
        with self.lock:
            if self.status['phase'] == 'installing' and self.status['version'] == version:
                active = self.app._state()['active']
                if active and 'patch' not in active and active['version'] == version:
                    self.status.update(phase='done')

    def rollback(self, version):
        with self.lock:
            if self.status['version'] == version and self.status['phase'] in ('installing', 'done'):
                self.status.update(phase='failed', reason=ROLLED_BACK)
