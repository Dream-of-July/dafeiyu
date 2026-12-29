"""Refresh local workbench portraits without exposing references to chat or models."""
from contextlib import closing, contextmanager
import hashlib
import http.client
import json
import logging
import os
import re
import threading
import time

from platforms import capabilities, native
from platforms.base import atomic_write
from . import liveconfig, qq, storage

HOSTS = ('q1.qlogo.cn', 'p.qlogo.cn')
MAX_IMAGE = 1024 * 1024
DAY, RETRY, BREAK = 24 * 3600, 6 * 3600, 3600
STATE = 'avatar-checks.json'
_log = logging.getLogger(__name__)


def _key(who):
    return hashlib.sha256(who.encode()).hexdigest()


def _target(who, *, large=False):
    if not isinstance(who, str) or not re.fullmatch(r'[ug]:[1-9][0-9]{0,19}', who):
        raise ValueError('invalid avatar identity')
    kind, uid = who.split(':')
    if kind == 'u':
        return HOSTS[0], '/g?b=qq&nk=' + uid + ('&s=640' if large else '&s=100')
    return HOSTS[1], '/gh/' + uid + '/' + uid + '/100'


def _fetch(who, allowed, *, large=False):
    host, path = _target(who, large=large)
    if not allowed():
        return b''
    conn = http.client.HTTPSConnection(host, port=443, timeout=4)
    try:
        broker = getattr(native, 'network_broker', lambda: None)()
        if broker is not None:
            conn._create_connection = broker.connector('media', (host, 443))
        deadline = time.monotonic() + 15
        conn.connect()
        if not allowed() or time.monotonic() >= deadline:
            return b''
        conn.request('GET', path, headers={'Accept': 'image/*', 'Connection': 'close'})
        resp = conn.getresponse()
        if (resp.status != 200 or resp.getheader('X-ErrNo', '0').strip() != '0'
                or resp.getheader('Content-Encoding', 'identity') != 'identity'):
            return b''
        expected = resp.length
        if expected is not None and expected > MAX_IMAGE:
            return b''
        data = bytearray()
        while allowed() and time.monotonic() < deadline and len(data) <= MAX_IMAGE:
            chunk = resp.read1(min(65536, MAX_IMAGE + 1 - len(data)))
            if not chunk:
                if expected is not None and len(data) != expected:
                    return b''
                body = bytes(data)
                qq._image_uri({'file_id': 'avatar'}, '', lambda *_: body)
                return body
            data.extend(chunk)
        return b''
    except Exception:
        # Never include a request path or exception text in the logs.
        return b''
    finally:
        conn.close()


@contextmanager
def _folder(base, parent):
    # On POSIX anchor the child to the already checked directory descriptor.
    # Windows pins its ancestors and rejects reparse points in native.directory.
    path = base / 'avatars'
    if capabilities.windows_host():
        native.private_mkdir(path)
        with native.directory(path) as folder:
            if not native.private_directory(path, handle=folder):
                raise ValueError('invalid avatar directory')
            yield folder
    else:
        try:
            os.mkdir('avatars', mode=0o700, dir_fd=parent)
        except FileExistsError:
            pass
        folder = os.open('avatars', os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
        try:
            if not native.private_directory(path, handle=folder):
                raise ValueError('invalid avatar directory')
            yield folder
        finally:
            os.close(folder)


def _present(folder, key):
    try:
        native.private_stat(folder, key, mask=0)
        return True
    except FileNotFoundError:
        return False


def _store(folder, key, data):
    try:
        with os.fdopen(native.open_file(key, parent=folder), 'rb') as stream:
            if not native.private_file(stream.fileno(), mask=0):
                raise ValueError('invalid avatar file')
            if stream.read(MAX_IMAGE + 1) == data:
                return
    except FileNotFoundError:
        pass
    atomic_write(native, key, data, parent=folder)


def _state(parent):
    try:
        with os.fdopen(native.open_file(STATE, parent=parent), 'rb') as stream:
            if not native.private_file(stream.fileno(), exact=0o600):
                raise ValueError('invalid avatar state')
            raw = stream.read(8 * MAX_IMAGE + 1)
            if len(raw) > 8 * MAX_IMAGE:
                raise ValueError('invalid avatar state size')
            doc = json.loads(raw)
    except FileNotFoundError:
        return {'due': {}, 'failures': 0, 'pause_until': 0}
    if (type(doc) is not dict or doc.keys() != {'due', 'failures', 'pause_until'}
            or type(doc['due']) is not dict or type(doc['failures']) is not int
            or not 0 <= doc['failures'] < 5 or type(doc['pause_until']) is not int
            or doc['pause_until'] < 0
            or not all(re.fullmatch('[0-9a-f]{64}', key) and type(stamp) is int and stamp >= 0
                       for key, stamp in doc['due'].items())):
        raise ValueError('invalid avatar state')
    return doc


def _targets(app):
    people = {app.july, app.bot, *app.inbox.contacts, *app.chats.friends,
              *app.inbox.choices.read()['people']}
    rooms = set(app.rooms)
    with closing(storage.connect(app.path.as_uri() + '?mode=ro', uri=True, timeout=.1)) as db:
        for room in rooms:
            people.update(app.directory.roster.get(room, {}).get('members', {}))
            people.update(uid for (uid,) in db.execute('SELECT user FROM handles WHERE room=?', (room,)))
    return {kind + ':' + uid for kind, ids in (('g', rooms), ('u', people))
            for uid in ids if isinstance(uid, str) and re.fullmatch(r'[1-9][0-9]{0,19}', uid)}


class Worker:
    def __init__(self, app, clock=time.time):
        self.app = app
        self.clock = clock
        self.halt = app.halt
        self.requested = threading.Event()

    def request_self(self):
        self.requested.set()

    def allowed(self):
        return (not self.halt.is_set() and self.app.transport.connected
                and not self.app.manual['mediaPaused']
                and liveconfig.exists_unchanged(self.app.home, self.app.plan))

    def download(self, who):
        # DNS and a broker's connect can block independently of socket timeouts.
        # Keep the scheduler interruptible; the single in-flight daemon may only
        # return bytes, and can never write after the scheduler has stopped.
        done = threading.Event()
        data = b''

        def request():
            nonlocal data
            try:
                data = _fetch(who, self.allowed)
            except Exception:
                pass
            finally:
                done.set()

        threading.Thread(target=request, daemon=True, name='avatar-request').start()
        while not done.is_set():
            if self.halt.wait(.05):
                return b''
        return data

    def refresh(self):
        if not self.allowed():
            return
        base = self.app.directory.base
        native.private_mkdir(base)
        with native.directory(base) as parent:
            if not native.private_directory(base, handle=parent):
                raise ValueError('invalid avatar directory')
            state = _state(parent)
            now = int(self.clock())
            if state['pause_until'] > now:
                return
            with _folder(base, parent) as folder:
                due = []
                targets = _targets(self.app)
                force = self.requested.is_set()
                if force:
                    self.requested.clear()
                for who in targets:
                    key = _key(who)
                    if force and who == 'u:' + self.app.bot:
                        due.append((-1, key, who))
                    elif state['due'].get(key, 0) <= now:
                        try:
                            present = _present(folder, key)
                        except (OSError, ValueError):
                            present = True
                        due.append((present, key, who))
                for _, key, who in sorted(due):
                    if not self.allowed():
                        return
                    data = self.download(who)
                    if not self.allowed():
                        return
                    if data:
                        try:
                            _store(folder, key, data)
                        except (OSError, ValueError):
                            data = b''
                    now = int(self.clock())
                    state['due'][key] = now + (DAY if data else RETRY)
                    state['failures'] = 0 if data else state['failures'] + 1
                    if not data:
                        _log.warning('avatar refresh failed')
                    stop_round = state['failures'] >= 5
                    if stop_round:
                        state['failures'] = 0
                        state['pause_until'] = now + BREAK
                    atomic_write(native, STATE, json.dumps(state, separators=(',', ':')).encode(), parent=parent)
                    if stop_round or self.halt.wait(1) or self.requested.is_set():
                        return

    def run(self):
        if self.halt.wait(10):
            return
        while not self.halt.is_set():
            pending = self.requested.is_set()
            try:
                self.refresh()
            except Exception:
                _log.warning('avatar refresh unavailable')
            # New requests cut the normal wait short. Keep the backoff if a
            # previous request could not run (paused media, offline, etc.).
            for _ in range(60):
                if self.halt.wait(1) or (not pending and self.requested.is_set()):
                    break


def worker(app):
    app.avatar_worker = Worker(app)
    app.avatar_worker.run()
