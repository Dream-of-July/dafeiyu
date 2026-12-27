"""On-demand official release checks, independent of the workshop and QQ."""
import threading
import time

from platforms import capabilities, official_release as feed
from . import __version__


class Official:
    def __init__(self):
        self._update = capabilities.host().update
        self.lock = threading.Lock()
        self.cached = None
        self.expires = 0

    @property
    def managed(self):
        return self._update is not None

    @managed.setter
    def managed(self, enabled):
        # Preserve the existing explicit broker override for embedded callers.
        self._update = capabilities.BROKER_UPDATE if enabled else None

    def check(self, force=False):
        with self.lock:
            if not force and self.cached and time.monotonic() < self.expires:
                return self.cached.copy()
            result = dict(available=False, installable=self.managed, current=__version__, version='',
                          title='', notes='', published_at='', url='', size=0, modified=False, error='')
            try:
                info = (self._update.check() if self.managed
                        else feed.public(feed.latest(__version__)))
                result.update(info)
                result['available'] = result.pop('newer')
            except ValueError as exc:
                result['error'] = str(exc) if self.managed or isinstance(exc, feed.Invalid) else feed.NETWORK
            except (OSError, TypeError, KeyError, RecursionError):
                result['error'] = feed.NETWORK
            result['checked_at'] = time.time()
            self.cached = result
            self.expires = time.monotonic() + (300 if result['error'] else 12 * 3600)
            return result.copy()

    def start(self, version):
        if not self.managed:
            raise ValueError('只有通过 Mac 安装器启动的工作台可以一键更新。')
        feed.version_key(version)
        return self._update.install(version)

    def state(self):
        if self.managed:
            return self._update.state()
        return dict(phase='idle', version='', received=0, total=0, reason='')
