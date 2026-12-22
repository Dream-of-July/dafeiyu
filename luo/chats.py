"""Owner-only workbench choices. QQ directories and their opaque handles stay in memory."""
import json
import logging
import os
import re
import secrets
import threading
import time

from . import bridge, emoji_library, liveconfig, onebot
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
    check(len(data) <= limit, '名单太大，无法保存')
    tmp = '.' + name + '.' + secrets.token_hex(8)
    out = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=fd)
    try:
        with os.fdopen(out, 'wb') as stream:
            os.fchmod(stream.fileno(), 0o600)
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        check(guard(), '配置已变化，请重新打开再选', 409)
        os.replace(tmp, name, src_dir_fd=fd, dst_dir_fd=fd)
    except BaseException:
        os.unlink(tmp, dir_fd=fd)
        raise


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
        with box._lock:
            old = self.read()
            if uid is None:
                doc = dict(old, others=on)
            else:
                check(uid != self.owner or on, '你自己不能关掉')
                doc = dict(old, people={**old['people'], uid:on})
            if doc == old:
                return
            try:
                with liveconfig._directory(box.studio.home) as (fd, _):
                    _replace(fd, _CHOICES, doc, _LIMIT, lambda: guard() and self._stamp == _stamp(fd))
            except (OSError, ValueError):
                raise Problem('私聊名单保存失败，请检查配置', 409) from None
            if not on:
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
        check(a.transport.connected, 'QQ 没连上，读不到名单', 409)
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
                check(rows is not None, '没读到群列表，请稍后再试', 409)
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
            check(rows is not None or a.inbox.contacts, '没读到好友列表，请稍后再试', 409)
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
            avatar = contact.get('avatar') or a.directory.avatar(a.rooms[0], 'u:'+uid)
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
            check(chosen, '至少要留一个群')
            check(len(chosen) <= liveconfig.MAX_ROOMS
                  and all(type(r) is str and re.fullmatch('[1-9][0-9]{0,19}', r) for r in chosen)
                  and len(chosen) == len(set(chosen)))
            added = [r for r in chosen if r not in a.rooms]
            check(not added or time.monotonic() < self.until and all(r in self.groups for r in added),
                  _EXPIRED, 409)
            if set(chosen) == set(a.rooms):
                return dict(restarting=False)
            restart = getattr(getattr(a, 'updates', None), 'restart_now', None)
            check(callable(restart), '暂时无法重启，请稍后再试', 409)
            # The supervisor does not restart a release it is still watching, and a changed list stops her until then.
            check(not a.updates.on_probation(), '她刚换上新版本，还在观察，过 10 分钟再来换群', 409)
            try:
                with liveconfig._directory(a.home) as (fd, _):
                    doc = _read(fd, liveconfig._CONFIG, liveconfig._LIMIT)
                    doc['rooms'] = [r for r in a.rooms if r in chosen] + added
                    aliases = {r:name for r, name in doc.get('aliases', {}).items() if r in chosen}
                    for r in added:
                        name = self.groups[r]['name']
                        if name and name.isprintable() and name.strip() == name and len(name) <= 48:
                            aliases[r] = name
                    doc['aliases'] = aliases
                    liveconfig._validate(doc)
                    _replace(fd, liveconfig._CONFIG, doc, liveconfig._LIMIT, self._current)
            except (OSError, ValueError, KeyError, TypeError, RecursionError):
                raise Problem('群聊名单保存失败，请检查配置', 409) from None
            self._tell_older_releases(doc['rooms'])
            # The old plan is now invalid. Discard every outstanding turn before restarting.
            a.forge.invalidate()
            a.inbox.revoke()
            a.moderator.revoke()
            a.live.revoke()
            try:
                restart()
            except (OSError, ValueError, RuntimeError):
                raise Problem('群聊名单已保存，请手动重启', 409) from None
            return dict(restarting=True)

    def _tell_older_releases(self, rooms):
        """Releases before this one only accept these two files with the exact list of groups."""
        home = self.app.home
        for path in (home/'directory'/'relationships.json', home/'moderation-policy.json'):
            try:
                doc = emoji_library._load(path)
                if doc['bot'] == self.app.bot and type(doc['rooms']) is list:
                    emoji_library._write(path, raw(dict(doc, rooms=rooms)))
            except FileNotFoundError:
                pass
            except (OSError, ValueError, KeyError, TypeError, RecursionError) as exc:
                logging.getLogger(__name__).warning('旧版本用的群名单没有更新：%s', type(exc).__name__)
