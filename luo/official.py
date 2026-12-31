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
        self.cache_key = None
        self.generation = object()
        self.expires = 0

    @property
    def managed(self):
        return self._update is not None

    @managed.setter
    def managed(self, enabled):
        # Preserve the existing explicit broker override for embedded callers.
        self._update = capabilities.BROKER_UPDATE if enabled else None

    @property
    def channels(self):
        return self.managed and self._update.channels

    def invalidate(self):
        # Settings changes must not wait for an in-flight network request.
        self.generation = object()

    def check(self, force=False, beta=False):
        beta = beta and self.channels
        key = (beta, self.generation)
        with self.lock:
            if not force and self.cached and self.cache_key == key and time.monotonic() < self.expires:
                return self.cached.copy()
            result = dict(available=False, installable=self.managed, current=__version__, version='',
                          title='', notes='', published_at='', url='', size=0, modified=False, error='',
                          beta=False, channels=self.channels)
            try:
                info = (self._update.check(beta=beta) if self.managed
                        else feed.public(feed.latest(__version__)))
                result.update(info)
                result['available'] = result.pop('newer')
            except ValueError as exc:
                result['error'] = str(exc) if self.managed or isinstance(exc, feed.Invalid) else feed.NETWORK
            except (OSError, TypeError, KeyError, RecursionError):
                result['error'] = feed.NETWORK
            result['checked_at'] = time.time()
            self.cached = result
            self.cache_key = key
            self.expires = time.monotonic() + (300 if result['error'] else 12 * 3600)
            return result.copy()

    def start(self, version, beta=False):
        if not self.managed:
            raise ValueError('当前安装方式不支持一键更新。')
        feed.version_key(version)
        return self._update.install(version, beta=beta and self.channels)

    def state(self):
        if self.managed:
            return self._update.state()
        return dict(phase='idle', version='', received=0, total=0, reason='')
