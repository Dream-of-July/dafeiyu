"""Owner-page account changes. No model dispatch, persistence or replay on reconnect."""
from copy import deepcopy
import hashlib
import threading
import time

from . import avatars, character_pictures as pictures, liveconfig, onebot, sdk_shapes

CARD_INTERVAL = 2.0


def unavailable(app):
    if (app.halt.is_set() or app.stop.is_set() or app.wiring == 'changed'
            or app.plan and not liveconfig.exists_unchanged(app.home, app.plan)):
        return '正在重新启动，请稍后再试'
    if app.paused:
        return '已暂停接入，请先恢复'
    if not app.transport or not app.transport.connected or not app.rooms:
        return '尚未连接 QQ'
    return ''


def _state(phase='idle', total=0):
    return dict(phase=phase, avatar='', nickname='', cards=dict(total=total, done=0, failed=0), error='')


def _avatar_params(text):
    # Extended catalogs may name the media field differently. Never probe by resending.
    inputs = sdk_shapes.SHAPES.get('set_qq_avatar', ({}, {}))[0]
    fields = {key.rstrip('?') for key in inputs}
    key = 'avatar' if 'avatar' in fields and 'file' not in fields else 'file'
    return {key: 'base64://'+text}


class Sync:
    """Studio's mutex protects publication and snapshots, never network calls or waits."""
    def __init__(self, app):
        self.app = app
        self.state = _state()
        self.current = None
        self.next_card = 0

    def snapshot(self):
        return deepcopy(self.state)

    def submit(self, payload):
        source, store = payload.get('from'), self.app.characters
        # Without a picture only the names follow, as after a new name.
        if (not payload.keys() <= {'avatar', 'from', 'id', 'anyway'} or 'avatar' not in payload and payload.keys() - {'id'}
                or 'from' in payload and (type(source) is not str or source not in store.items)
                or payload.get('id', store.active) != store.active  # Drawn for somebody else, who was in use until now.
                or payload.get('anyway', True) is not True):
            raise ValueError()
        text = payload.get('avatar')
        data = pictures.decode(text, for_qq=True) if 'avatar' in payload else b''
        job = _Job(self, source, text, hashlib.sha256(data).digest(), 'anyway' in payload)
        previous = self.current
        if previous and text is None and previous.key == job.key:
            if previous.avatar_write is not None:
                # The single worker finishes this receipt before it runs the new job.
                job.avatar_write = previous.avatar_write
                job.state['avatar'] = job.avatar_write['avatar']
            elif not previous.state['avatar']:
                job.source, job.text, job.digest, job.anyway = previous.source, previous.text, previous.digest, previous.anyway
        if previous:
            previous.cancel.set()
        self.current, self.state = job, job.state
        if not previous:
            try:
                threading.Thread(target=self._run, args=(job,), name='character-qq', daemon=True).start()
            except RuntimeError:
                self.current = None
                self.state.update(phase='done', error='暂时无法开始同步')
        return self.snapshot()

    def _run(self, job):
        while True:
            try:
                job.run()
            except Exception:
                job.state['error'] = '同步中断，请检查连接'
            with self.app.mutex:
                if job is self.current:
                    job.state['phase'] = 'done'
                    self.current = None
                    return
                job = self.current
                if job.avatar_write is not None:
                    job.state['avatar'] = job.avatar_write['avatar']


class _Job:
    def __init__(self, sync, source, text, digest, anyway):
        self.sync, self.app = sync, sync.app
        self.source, self.text, self.digest, self.anyway = source, text, digest, anyway
        self.wire = self.app.transport
        self.generation = getattr(self.wire, 'generation', None)
        self.bot = self.app.bot
        self.key = self.app.characters.active
        self.name = self.app.characters.items[self.key]['name']
        self.rooms = tuple(self.app.rooms)
        self.cancel = threading.Event()
        self.worn = None
        self.avatar_write = None
        self.state = _state('running', len(self.rooms))

    def allowed(self):
        app = self.app
        return (not self.cancel.is_set() and app.transport is self.wire and app.bot == self.bot
                and self.generation == getattr(self.wire, 'generation', None)
                and app.characters.active == self.key and app.characters.items[self.key]['name'] == self.name
                and not unavailable(app))

    def call(self, action, params, room=None):
        # OneBot binds even account-level requests to a selected room internally.
        # Only the member actions carry group_id on the wire.
        scope = room or self.rooms[0]
        def guard():
            current = self.sync.current
            # OneBot checks again after waiting for a free slot. A rename can
            # keep this write alive, but never across accounts or connections.
            if action == 'set_qq_avatar' and current and current.avatar_write is self.state:
                return (current.wire is self.wire and current.generation == self.generation
                        and current.bot == self.bot and current.allowed() and scope in self.app.rooms)
            return self.allowed() and scope in self.app.rooms
        if not guard():
            raise ValueError('cancelled')
        return self.wire._admin_call(action, scope, params, guard, extension=True)

    def read(self, action, params, room=None):
        try:
            data = self.call(action, params, room)
            if (isinstance(data, dict) and str(data.get('user_id', self.bot)) == self.bot
                    and (not room or str(data.get('group_id', room)) == room)):
                return data
        except Exception:
            pass
        return {}

    def write(self, action, params, room=None):
        try:
            self.call(action, params, room)
            return 'done'  # _admin_call only returns after an authenticated OK receipt, even for null data.
        except (onebot.Rejected, ValueError):
            return 'failed'
        except OSError:
            return 'unknown'
        except Exception:
            return 'failed'

    def archive(self, store):
        """Keep the picture from before the first change. QQ gives nobody the old one back."""
        def allowed():
            return self.allowed() and not self.app.manual['mediaPaused']
        if not allowed():
            return
        old = avatars._fetch('u:'+self.bot, allowed, large=True)
        if not old or not allowed():
            return
        with self.app.mutex:
            if allowed():
                store.remember_qq(self.source, old, self.bot)
        self.worn = hashlib.sha256(old).digest()

    def avatar(self):
        store = self.app.characters
        if self.avatar_write is not None:
            return self.avatar_write['avatar']
        if self.text is None:
            return ''
        if store.qq != self.bot and self.bot not in store.before:
            try:
                self.archive(store)
            except Exception:
                pass
            if self.bot not in store.before and not self.anyway:
                return 'kept'
            if self.worn == self.digest:
                return 'same'
        with self.app.mutex:
            if not self.allowed():
                return 'failed'
            self.avatar_write = self.state
        result = self.write('set_qq_avatar', _avatar_params(self.text))
        if result == 'done':
            if worker := getattr(self.app, 'avatar_worker', None):
                worker.request_self()
        if result != 'failed':
            try:
                with self.app.mutex:
                    store.changed_qq(self.bot)
            except Exception:
                pass  # The picture from before is safe by now, or was given up.
        return result

    def nickname(self):
        if self.read('get_login_info', {}).get('nickname') == self.name:
            return 'same'
        # Never supply empty defaults for signatures, gender or any other profile fields.
        inputs = sdk_shapes.SHAPES.get('set_qq_profile', ({}, {}))[0]
        if any(key != 'nickname' and not key.endswith('?') for key in inputs):
            return 'failed'
        return self.write('set_qq_profile', dict(nickname=self.name))

    def card(self, room):
        member = dict(group_id=int(room), user_id=int(self.bot))
        current = self.read('get_group_member_info', dict(member, no_cache=True), room)
        if current.get('card') == self.name:
            return 'same'
        delay = self.sync.next_card - time.monotonic()
        if delay > 0 and self.cancel.wait(delay):
            return 'failed'
        result = self.write('set_group_card', dict(member, card=self.name), room)
        self.sync.next_card = time.monotonic()+CARD_INTERVAL
        return result

    def run(self):
        for part, target in [('avatar', None), ('nickname', None), *(('cards', r) for r in self.rooms)]:
            if not self.allowed():
                self.state['error'] = unavailable(self.app) or '同步已停止'
                return
            try:
                result = self.card(target) if target else getattr(self, part)()
            except Exception:
                result = 'failed'
            with self.app.mutex:
                if part != 'cards':
                    self.state[part] = result
                elif result != 'unknown':
                    self.state['cards']['failed' if result == 'failed' else 'done'] += 1
                if result == 'kept':
                    self.state['error'] = '无法保存原来的头像，因此没有更换'
                elif result == 'unknown':
                    self.state['error'] = '部分操作回执不明，请核对资料'
                elif result == 'failed' and not self.state['error']:
                    self.state['error'] = '部分操作失败，请核对资料'
