"""Owner-only workbench choices. QQ directories and their opaque handles stay in memory."""
import json
import logging
import re
import threading
import time

from platforms import capabilities, native
from platforms.base import atomic_write
from . import bridge, character, emoji_library, liveconfig, onebot, outside
from . import owner as owner_info
from .studio import Problem, check, raw

_CHOICES = 'private-choices.json'
_LIMIT = 1024 * 1024
_INVALID = '私聊名单无法读取，请检查配置'
_EXPIRED = '名单过期了，请重新打开再选'


def _read(fd, name, limit):
    data = liveconfig.private._private_file(fd, name, limit)
    return json.loads(data.decode('utf8'), object_pairs_hook=liveconfig.private._unique)


def _replace(fd, name, doc, limit, guard):
    """Stage beside the checked file. Recheck the binding just before publishing."""
    data = raw(doc)
    check(len(data) <= limit, '名单过大，无法保存')
    def recheck():
        check(guard(), '配置已更改，请重新打开后再选择', 409)
    atomic_write(native, name, data, parent=fd, before_replace=recheck)


def _stamp(fd):
    try:
        return liveconfig._stamp(fd, _CHOICES)
    except FileNotFoundError:
        return None


class PrivateChoices:
    def __init__(self, inbox):
        self.box = inbox
        self.owner = str(getattr(inbox.studio, 'july', ''))
        self.others_epoch = 0
        self._stamp = None
        self._doc = self._default()

    def _default(self):
        return dict(version=1, bot=self.box.bot, others=True, people={})

    def _load(self, fd):
        stamp = _stamp(fd)
        if stamp != self._stamp:
            doc = self._default() if stamp is None else _read(fd, _CHOICES, _LIMIT)
            check(type(doc) is dict and doc.keys() == self._default().keys()
                  and type(doc['version']) is int and doc['version'] == 1 and doc['bot'] == self.box.bot
                  and type(doc['others']) is bool and type(doc['people']) is dict
                  and all(bridge._account(uid) == uid and type(on) is bool for uid, on in doc['people'].items())
                  and stamp == _stamp(fd), _INVALID, 409)
            self._stamp, self._doc = stamp, doc
        return self._doc

    def read(self):
        try:
            with self.box._lock, liveconfig._directory(self.box.studio.home) as (fd, _):
                return self._load(fd)
        except (ValueError, OSError, RecursionError):
            raise Problem(_INVALID, 409) from None

    def allowed(self, uid, *, explicit=False):
        if uid == self.owner:
            return True
        try:
            doc = self.read()
        except Problem:
            return False
        return doc['people'].get(uid, not explicit and doc['others'])

    def summary(self):
        doc = self.read()
        return dict(others=doc['others'], off=sum(not on and uid != self.owner for uid, on in doc['people'].items()))

    def change(self, uid, on, guard):
        box = self.box
        with box._sql, box._lock:
            old = self.read()
            if uid is None:
                doc = dict(old, others=on)
            else:
                check(uid != self.owner or on, '无法关闭主人的私聊')
                doc = dict(old, people={**old['people'], uid:on})
            if doc == old:
                return
            try:
                with liveconfig._directory(box.studio.home) as (fd, _):
                    _replace(fd, _CHOICES, doc, _LIMIT, lambda: guard() and self._stamp == _stamp(fd))
            except (OSError, ValueError):
                raise Problem('无法保存私聊名单，请检查配置', 409) from None
            if uid is None:
                box.backlog.reset([p for p in box.contacts if p != self.owner and p not in doc['people']])
            elif not on or not old['people'].get(uid,old['others']) or uid not in box.contacts:
                box.backlog.reset([uid])
            if not on:
                with box.db:
                    for peer in ([uid] if uid else [u for u in box.contacts if u!=self.owner and u not in doc['people']]):
                        box.visits.errands.drop(peer)
                # Also invalidate a first message still being parsed before _add.
                if uid is not None:
                    box._epoch.setdefault(uid, 0)
                    box.revoke(uid)
                else:
                    self.others_epoch += 1
                    for peer in box.contacts:
                        if peer != self.owner and peer not in doc['people']:
                            box.revoke(peer)


def _name(value):
    text = onebot._directory_name(value)
    return '' if re.search(r'\d{5}|https?://', text, re.I) else text


class Chats:
    def __init__(self, app):
        self.app = app
        self.reading = threading.Lock()
        self.groups = {}
        self.until = 0
        self.friends = {}
        self.ids = {}
        self.partial = True

    def _current(self):
        a = self.app
        return bool(a.live and not a.halt.is_set() and not a.stop.is_set()
                    and liveconfig.exists_unchanged(a.home, a.plan))

    def _check(self):
        check(self._current(), '请先检查接入', 409)

    def choices(self, p):
        self._check()
        check(set(p) == {'kind'} and p['kind'] in ('groups', 'friends'))
        a, kind = self.app, p['kind']
        check(a.transport.connected, '未连接 QQ。请连接后重试。', 409)
        if kind == 'friends':
            a.inbox.choices.read()
        try:
            with self.reading:  # QQ takes one such question at a time.
                rows = a.transport.directory(kind, self._current)
        except (OSError, ValueError):
            rows = None
        # Only snapshot and presentation use the workbench lock, never the QQ wait.
        with a.mutex:
            self._check()
            if kind == 'groups':
                check(rows is not None, '无法载入群聊列表，请稍后重试', 409)
                self.groups = {r['id']:r for r in rows}
                self.until = time.monotonic() + 600
                result = []
                selected = set(a.rooms)
                for room in selected | self.groups.keys():
                    info = (a.directory.group(room, a.aliases.get(room, '')) if room in selected
                            else dict(alias='群名未同步', avatar=''))
                    row = self.groups.get(room, {})
                    result.append(dict(id=room, name=row.get('name') or onebot._directory_name(info['alias']),
                                       members=row.get('members', 0), on=room in selected,
                                       gone=not row, avatar=info['avatar']))
                result.sort(key=lambda r:(not r['on'], r['name'], r['id']))
                return dict(groups=result, max=liveconfig.MAX_ROOMS)
            check(rows is not None or a.inbox.contacts, '无法载入好友列表，请稍后重试', 409)
            self.partial = rows is None
            self.friends = {r['id']:r for r in rows or () if r['id'] != a.bot}
            return self._friends()

    def _friends(self):
        a = self.app
        box = a.inbox
        doc = box.choices.read()
        contacts = box.contacts
        ids, result = {}, []
        # Whoever was chosen by hand stays in sight, or a choice could never be taken back.
        for uid in (contacts.keys() | self.friends.keys() | doc['people'].keys()) - {a.bot}:
            contact, row = contacts.get(uid, {}), self.friends.get(uid, {})
            remark, nick = _name(row.get('remark')), _name(row.get('nickname'))
            name = remark or nick or _name(contact.get('name')) or '好友'
            owner = uid == str(a.july)
            # Directory uses a process-local HMAC key. Keep these separate from media IDs.
            opaque = a.directory._hash('chat-friend', uid)
            ids[opaque] = uid
            avatar = a.directory.avatar(a.rooms[0], 'u:'+uid)
            on = owner or doc['people'].get(uid, doc['others'] and not box.legacy_refused(uid))
            result.append(dict(id=opaque, name=name, nick=nick if remark and remark != nick else '',
                               tail=uid[-4:] if len(uid)>4 else '', on=on, owner=owner,
                               avatar=avatar if re.fullmatch(r'/media/[a-f0-9]{64}', avatar) else ''))
        self.ids = ids
        result.sort(key=lambda r:(not r['owner'], not r['on'], r['name'], r['id']))
        return dict(friends=result, others=doc['others'], partial=self.partial, accepting=bool(box._accepting))

    def friend(self, p):
        with self.app.mutex:
            self._check()
            if set(p) == {'others'}:
                check(type(p['others']) is bool)
                uid, on = None, p['others']
            else:
                check(set(p) == {'id','on'} and type(p['id']) is str and type(p['on']) is bool)
                check(p['id'] in self.ids, _EXPIRED, 409)
                uid, on = self.ids[p['id']], p['on']
            self.app.inbox.choices.change(uid, on, self._current)
            return self._friends()

    def choose_groups(self, p):
        a = self.app
        with a.mutex:
            self._check()
            check(set(p) == {'chosen'} and type(p['chosen']) is list)
            chosen = p['chosen']
            check(chosen, '至少选择一个群聊')
            check(len(chosen) <= liveconfig.MAX_ROOMS
                  and all(type(r) is str and re.fullmatch('[1-9][0-9]{0,19}', r) for r in chosen)
                  and len(chosen) == len(set(chosen)))
            added = [r for r in chosen if r not in a.rooms]
            check(not added or time.monotonic() < self.until and all(r in self.groups for r in added),
                  _EXPIRED, 409)
            if set(chosen) == set(a.rooms):
                return dict(restarting=False)
            def edit(doc):
                doc['rooms'] = [r for r in a.rooms if r in chosen] + added
                aliases = {r:name for r, name in doc.get('aliases', {}).items() if r in chosen}
                for r in added:
                    name = self.groups[r]['name']
                    if name and name.isprintable() and name.strip() == name and len(name) <= 48:
                        aliases[r] = name
                doc['aliases'] = aliases
            restart = self._restarter('更改群聊')
            doc, _ = self._bind(edit, '群聊名单')
            # Only releases before this one need the exact list, so a failure is no reason to stop.
            self._tell_bound_files(rooms=doc['rooms'])
            return self._leave(restart, '群聊名单')

    def _restarter(self, what):
        runtime = capabilities.runtime(self.app)
        if runtime is not None:
            return runtime.choose
        if not capabilities.for_app(self.app).self_update:  # No self-update to ask, and none on probation.
            return lambda: outside.call('restart')
        updates = getattr(self.app, 'updates', None)
        restart = getattr(updates, 'restart_now', None)
        check(callable(restart), '暂时无法重新启动，请稍后重试', 409)
        # The supervisor does not restart a release it is still watching, and a changed binding stops her until then.
        check(not updates.on_probation(), f'正在检查新版本的运行情况，请在 10 分钟后再{what}', 409)
        return restart

    def _bind(self, edit, what):
        """Publish an edited live.json and return it with the one it replaced. The running plan is invalid from here on."""
        given = None
        def ready():
            nonlocal given
            try:
                if self._current() and self._hand_over(doc):
                    given = old
            except TimeoutError:  # It may have been stored all the same.
                given = old
                raise
            return given is not None
        try:
            with liveconfig._directory(self.app.home) as (fd, _):
                old = _read(fd, liveconfig._CONFIG, liveconfig._LIMIT)
                doc = dict(old)
                edit(doc)
                liveconfig._validate(doc, native_provider=capabilities.for_app(self.app).supervisor_binding)
                _replace(fd, liveconfig._CONFIG, doc, liveconfig._LIMIT, ready)
            return doc, old
        except (OSError, ValueError, KeyError, TypeError, RecursionError):
            try:
                if given is not None:  # Or the next start would apply what is reported as not saved.
                    self._hand_over(given)
            except (OSError, ValueError):
                raise Problem(f'无法保存{what}，但重新启动后可能会生效。请在重新启动后核对', 409) from None
            raise Problem(f'无法保存{what}，请检查配置', 409) from None

    def _hand_over(self, doc):
        """The Windows supervisor keeps the binding outside the sandbox and copies it in at every start."""
        runtime = capabilities.runtime(self.app)
        if runtime is not None:
            runtime.choose({k:doc[k] for k in ('rooms','aliases','owner','owner_name','owner_pronoun') if k in doc})
        return True

    def _leave(self, restart, what):
        a = self.app
        # Discard every outstanding turn before restarting.
        a.forge.invalidate()
        a.inbox.revoke()
        a.moderator.revoke()
        a.live.revoke()
        try:
            restart()
        except (OSError, ValueError, RuntimeError):
            raise Problem(f'{what}已保存，请手动重新启动', 409) from None
        return dict(restarting=True)

    def owner(self, p):
        """Change who she takes orders from, and what she calls them. The phone gate refuses this route."""
        a = self.app
        with a.mutex:
            self._check()
            check(set(p) in ({'name','pronoun'}, {'id','name','pronoun'}))
            name, pronoun = p['name'], p['pronoun']
            try:
                owner_info.validate(name, pronoun)
            except ValueError:
                raise Problem('称呼不能超过 12 个字，且不能包含括号、引号或“管理员”等身份词') from None
            profiles = [a.settings]
            if hasattr(a, 'characters'):
                profiles.extend(a.characters.items.values())
            # Settings with the owner's name in the persona are refused at startup.
            check(all(item['persona'] in character.SHIPPED_PERSONAS or name not in item['persona'] for item in profiles),
                  f'“性格”中包含“{name}”，请先修改“性格”再使用此称呼')
            uid = a.july
            if 'id' in p:
                check(type(p['id']) is str and p['id'] in self.ids, _EXPIRED, 409)
                uid = self.ids[p['id']]
            bound = self._bound_owners()
            if (uid, name, pronoun) == (a.july, owner_info.name, owner_info.pronoun) and bound <= {uid}:
                return dict(restarting=False)
            restart = self._restarter('更换主人')
            _, old = self._bind(lambda doc: doc.update(owner=uid, owner_name=name, owner_pronoun=pronoun), '主人')
            if not self._tell_bound_files(owner=uid):
                # Contacts and moderation stay shut while they name somebody else, so nothing may change by halves.
                back = self._tell_bound_files(owner=old['owner'])
                try:
                    with liveconfig._directory(a.home) as (fd, _):
                        _replace(fd, liveconfig._CONFIG, old, liveconfig._LIMIT, lambda: self._hand_over(old))
                except (OSError, ValueError):
                    back = False
                self._leave(restart, '原来的设置')
                check(back, '无法更换主人，且原设置未完全恢复。请在重新启动后再次选择主人', 409)
                raise Problem('无法更换主人，当前主人未更改。正在重新启动，请在 30 秒后重试', 409)
            return self._leave(restart, '主人')

    def _bound_owners(self):
        """Who the other two files name. One that cannot be read is found here, before anything changes."""
        found = set()
        for path in self._bound_files():
            try:
                doc = emoji_library._load(path)
                if doc['bot'] == self.app.bot:
                    found.add(doc['owner'])
            except FileNotFoundError:
                pass
            except (OSError, ValueError, KeyError, TypeError, RecursionError):
                raise Problem(f'无法读取 {path.name}，请修复后再更换主人', 409) from None
        return found

    def _bound_files(self):
        home = self.app.home
        return home/'directory'/'relationships.json', home/'moderation-policy.json'

    def owner_summary(self):
        a = self.app
        uid = str(a.july)
        if not uid or not a.live:
            return None
        avatar = a.directory.avatar(a.rooms[0], 'u:'+uid) if a.rooms else ''
        return dict(tail=uid[-4:] if len(uid) > 4 else '',
                    avatar=avatar if re.fullmatch(r'/media/[a-f0-9]{64}', avatar) else '')

    def _tell_bound_files(self, **fields):
        """Two more files name the owner, and for older releases the exact list of groups."""
        done = True
        for path in self._bound_files():
            try:
                doc = emoji_library._load(path)
                if doc['bot'] == self.app.bot and ('rooms' not in fields or type(doc['rooms']) is list):
                    emoji_library._write(path, raw(dict(doc, **fields)))
            except FileNotFoundError:
                pass
            except (OSError, ValueError, KeyError, TypeError, RecursionError) as exc:
                done = False
                logging.getLogger(__name__).warning('绑定文件没有更新：%s', type(exc).__name__)
        return done
