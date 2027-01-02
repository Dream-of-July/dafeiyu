"""Portraits for the owner and chats. Only explicit edits write across rooms."""
from collections import defaultdict
from functools import lru_cache
import json
import re
import time
import unicodedata

from . import other_ai, cards, curiosity, emoji_library, localtime, memory, musing, names, owner as owner_info, rhythm, turns
from .directory import _closeness_score, clean


_SHARED_OUT = re.compile(
    r'病|症|疼|痛|疗|医|药|癌|孕|胎|失眠|减肥|瘦身|戒[烟酒]|康复|体检|护理|残|心理|情绪|自闭|多动|月经|整容|'
    r'恋|爱情|感情|婚|单身|脱单|相亲|前任|前[男女]友|对象|表白|告白|暧昧|约会|暗恋|老[公婆]|[男女]友|情侣|伴侣|同性|百合|耽美|出柜|跨性别|性[向取]|'
    r'公司|单位|集团|企业|工厂|银行|事务所|研究[所院]|律所|机关|体制内|编制|部门|同事|老板|上司|领导|客户|甲方|工位|工号|职[场位]|岗位|就职|任职|在职|入职|离职|辞职|跳槽|裁员|失业|求职|面试|实习|上班|加班|打工|工作|'
    r'宗教|信教|基督|天主|伊斯兰|佛教|党员|政治|'
    r'\b(?:ill|sick|disease|therapy|depress\w*|dating|crush|divorce\w*|married|single|company|employer|boss|coworkers?|colleagues?|office|job|work|lgbt\w*)\b', re.I)


@lru_cache(maxsize=32768)
def _name_forms(text):
    return {turns.norm(text), turns.norm(names.clean(text, owner=True))}


def _key(text):
    return cards._digest(text, '')


def _items(card, field):
    value = card.get(field)
    return value if isinstance(value, list) else [value] if value else []


class _Records:
    """One snapshot for either a single person or the entire list."""

    def __init__(self, db, rooms, labels, uid=None, *, all_names=False, index=None):
        self.rooms = rooms = tuple(rooms)
        self.cards = defaultdict(dict)
        self.hidden = set()
        self.owned = defaultdict(set)
        self.deleted = defaultdict(set)
        self.held = set()
        self.display = {}
        self.aliases = defaultdict(list)
        self.names = defaultdict(lambda: defaultdict(set))
        self.longest = {}
        marks = ','.join('?' for _ in rooms)
        where, args = (' WHERE uid=?', (uid,)) if uid is not None else ('', ())
        for row in memory.rows(db, 'SELECT * FROM people_cards' + where, *args):
            user, room = row['uid'], row['room']
            if row['hidden']:
                self.hidden.add(user)
            self.cards[user][room] = cards._decode(row, cards._PERSON_LISTS)

        # Fetch only the timestamps of the cited messages, never their bodies.
        evidence = {}
        mids = set()
        for room, user, field, owned, raw in db.execute(
                'SELECT room,uid,field,owned,evidence FROM card_field_state' + where, args):
            if owned:
                self.owned[user, field].add(room)
            elif field == 'into' and room in rooms:
                for text, ids in json.loads(raw).items():
                    evidence[room, user, text] = ids
                    mids.update((room, mid) for mid in ids)
        stamps = {}
        if mids:
            stamps = {(r, mid): ts for r, mid, ts in db.execute("""
                SELECT l.room,l.mid,l.ts FROM json_each(?) m JOIN lines l
                ON l.room=json_extract(m.value,'$[0]') AND l.mid=json_extract(m.value,'$[1]')""",
                (cards._dump(list(mids)),))}
        self.recent = {key: max((stamps.get((key[0], mid), -1) for mid in ids), default=-1)
                       for key, ids in evidence.items()}

        for user, field, digest in db.execute('SELECT uid,field,digest FROM person_forgotten' + where, args):
            self.deleted[user, field].add(digest)
        for user, field, digest in db.execute('SELECT uid,field,digest FROM card_tombstones' + where, args):
            if field == 'into' and digest not in self.deleted[user, field]:
                self.held.add(user)
            self.deleted[user, field].add(digest)

        if index:
            self.display, self.aliases, self.names = index
            return
        for room in labels if all_names else rooms:
            for user, words in labels.get(room, {}).items():
                self._add_names(room, user, words)
        scope, params = ('', ()) if all_names else (f' WHERE room IN ({marks})', rooms)
        if names._has_cards(db):
            for room, user, text in db.execute('SELECT room,uid,name FROM display_names' + scope, params):
                self.display[room, user] = text
                self._add_names(room, user, [text])
        for room, user, alias, preferred in db.execute(
                'SELECT room,uid,alias,preferred FROM aliases' + scope, params):
            self.aliases[room, user].extend((alias, preferred))
            self._add_names(room, user, [alias, preferred])
        if index is not None:
            index.extend((self.display, self.aliases, self.names))

    def _add_names(self, room, user, words):
        for text in words:
            for name in _name_forms(text or ''):
                if len(name) >= 2:
                    self.names[room][name].add(user)

    def _allowed(self, room, uid, text):
        if _SHARED_OUT.search(unicodedata.normalize('NFKC', text)):
            return False
        term = turns.norm(text)
        return not any(self._somebody_else(r, uid, term) for r in (tuple(self.names) if room is None else (room,)))

    def _somebody_else(self, room, uid, term):
        known = self.names[room]
        if room not in self.longest:
            self.longest[room] = max(map(len, known), default=0)
        longest = self.longest[room]
        if len(term) * longest >= len(known):
            return any(name in term and users != {uid} for name, users in known.items())
        # A short text has far fewer pieces than a big group has names.
        pieces = {term[i:j] for i in range(len(term)) for j in range(i + 2, min(len(term), i + longest) + 1)}
        return any(known[piece] != {uid} for piece in pieces if piece in known)

    def layers(self, uid):
        by_room = self.cards[uid]
        owned = self.owned[uid, 'into']
        sources = owned.intersection(self.rooms)
        required = [{_key(x) for x in by_room.get(r, {}).get('into', [])} for r in owned]
        no_notes = any(not by_room.get(r, {}).get('note') for r in self.owned[uid, 'note'])
        held = uid in self.held
        candidates, draft, notes = [], {}, {}
        origins = defaultdict(list)
        for room in self.rooms:
            card = by_room.get(room, {})
            for text in card.get('into', []):
                key = _key(text)
                if key in self.deleted[uid, 'into'] or not self._allowed(room, uid, text):
                    continue
                draft.setdefault(key, text)
                if held or (sources and room not in sources) or any(key not in items for items in required):
                    continue
                stamp = self.recent.get((room, uid, text), -1)
                candidates.append((stamp, key, text))
                if room not in origins[key]:
                    origins[key].append(room)
            note = card.get('note')
            if (note and not no_notes and _key(note) not in self.deleted[uid, 'note']
                    and self._allowed(room, uid, note)):
                notes.setdefault(note, []).append(room)
        if not sources:
            candidates.sort(key=lambda item: -item[0])
        hobbies = {}
        for _, key, text in candidates:
            hobbies.setdefault(key, text)
            if len(hobbies) == 3:
                break
        values = dict(into=list(hobbies.values()), notes=tuple(notes), owned=bool(sources), held=held)
        return values, origins, notes, list(draft.values())[:3] if held else values['into']


def shared(db, uid, rooms, labels):
    records = _Records(db, rooms, labels, uid)
    values = records.layers(uid)[0]
    return dict(values, into=[], notes=()) if uid in records.hidden else values


def group(db, room, uid, rooms, labels, index=None):
    """``index``: an empty list that keeps the names of these rooms for the other people of one prompt."""
    records = _Records(db, rooms, labels, uid, index=index)
    if uid in records.hidden:
        return dict(into=[], notes=())
    common, origins, _, _ = records.layers(uid)
    local = records.cards[uid].get(room, {})
    notes = _items(local, 'note')
    if notes or room not in records.owned[uid, 'note']:
        notes.extend(note for note in common['notes'] if note not in notes)

    own, extra = local.get('into', []), common['into']
    if room in records.owned[uid, 'into'] or {_key(t) for t in extra} <= {_key(t) for t in own}:
        return dict(into=own, notes=tuple(notes))
    if common['owned']:
        ordered = extra + own
    else:
        # Include the unfiltered local items in the same stable evidence order.
        candidates = [(records.recent.get((r, uid, text), -1), text)
                      for r in records.rooms for text in records.cards[uid].get(r, {}).get('into', [])
                      if r == room or text in extra and r in origins[_key(text)]]
        candidates.sort(key=lambda pair: -pair[0])
        ordered = [text for _, text in candidates]
    merged = {}
    for text in ordered:
        merged.setdefault(_key(text), text)
    return dict(into=list(merged.values())[:3], notes=tuple(notes))


def call(db, uid):
    row = db.execute("SELECT value FROM person_shared WHERE uid=? AND field='call'", (uid,)).fetchone()
    return (row[0] if row else names.chosen(db, uid)) if not cards.hidden(db, uid) else ''


def _rooms_of(db, uid):
    return [r for r, in db.execute("""SELECT room FROM people_cards WHERE uid=?
                                     UNION SELECT room FROM handles WHERE user=?""", (uid, uid))]


def _room_names(directory, uid):
    """Keep the member's names separate from other people's in each room."""
    labels, others = defaultdict(set), defaultdict(set)
    if directory is None:
        return labels, others
    for room, members in directory.labels().items():
        for user, words in members.items():
            if user:
                (labels if user == uid else others)[room].update(words)
    # Directory filters its roster to selected rooms. A former room can still
    # have diary entries and hashed preferences even without a current handle.
    try:
        roster = emoji_library._load(directory.base/'roster.json')
    except FileNotFoundError:
        return labels, others
    if roster.get('bot') == directory.bot:
        for room, info in roster['rooms'].items():
            for user, member in info.get('members', {}).items():
                (labels if user == uid else others)[room].update(
                    (clean(member.get('name')), clean(member.get('nickname'))))
    return labels, others


def _mentions(words, others, code):
    local = {word for word in words if len(word) >= 2}
    numbered = f'群友{code}' if code is not None else ''
    fallback = re.compile(rf'{numbered}(?!\d)') if numbered else None
    targets = local | {numbered} if numbered else local
    # Mask full peer names first, without joining the text on either side.
    longer = {name for word in others for name in (word, names.clean(word, owner=True))
              if name not in targets and any(short in name for short in targets)}
    mask = re.compile('|'.join(map(re.escape, sorted(longer, key=len, reverse=True)))) if longer else None

    def mentions(item):
        values = item.values() if isinstance(item, dict) else (item,)
        for value in values:
            if isinstance(value, str):
                text = mask.sub('\0', value) if mask else value
                if any(word in text for word in local) or fallback and fallback.search(text):
                    return True
        return False
    return mentions


def forget(db, uid, bot, owner, cutoff, *, directory=None):
    """Commit the chat-side erasure and its inclusive timestamp as a unit."""
    if not uid or uid == bot or type(cutoff) is not int or cutoff <= 0:
        raise ValueError('invalid forget request')
    labels, others = _room_names(directory, uid)
    with cards._write(db):
        if db.execute('SELECT bot FROM owner WHERE id=1').fetchone() != (bot,):
            raise ValueError('wrong chat store')
        db.execute("""INSERT INTO person_cutoff VALUES(?,?) ON CONFLICT(uid) DO UPDATE
                      SET ts=max(ts,excluded.ts)""", (uid, cutoff))
        rooms = set(_rooms_of(db, uid))
        has_cards = names._has_cards(db)
        if has_cards:
            for room, name in db.execute('SELECT room,name FROM display_names WHERE uid=?', (uid,)):
                labels[room].add(clean(name))
        for room, alias, preferred in db.execute('SELECT room,alias,preferred FROM aliases WHERE uid=?', (uid,)):
            labels[room].update((clean(alias), clean(preferred)))
        codes = dict(db.execute('SELECT room,id FROM handles WHERE user=?', (uid,)))
        fixed = names.fixes(db).get(uid)
        for room in codes:
            labels.setdefault(room, set()).update({fixed[1]} if fixed else ())
        if fixed:  # The name itself stays, like the aliases. Who the other one is does not.
            db.execute("UPDATE name_fixes SET about='' WHERE uid=?", (uid,))
        for words in labels.values():
            words.update({names.clean(word, owner=uid == owner) for word in words})
        rooms.update(labels)
        db.execute("""UPDATE people_cards SET "into"='[]', jokes='[]', with_her='', now='',
                      now_until=0, evidence='[]', note='' WHERE uid=?""", (uid,))
        db.execute('DELETE FROM card_field_state WHERE uid=?', (uid,))
        db.execute("DELETE FROM person_shared WHERE uid=? AND field='call'", (uid,))
        rhythm._schema(db)
        rooms.update(r for r, in db.execute('SELECT room FROM rhythm_person WHERE member=?', (uid,)))
        db.execute("""UPDATE rhythm_person SET stamp=NULL, familiar=0, joy=0, heat=0, signal='', address=''
                      WHERE member=?""", (uid,))
        db.execute('DELETE FROM person_closeness WHERE uid=?', (uid,))
        db.execute("""CREATE TABLE IF NOT EXISTS closeness_carry(
            bot TEXT NOT NULL, owner TEXT NOT NULL, member TEXT NOT NULL, PRIMARY KEY(bot,owner,member))""")
        db.execute('INSERT OR IGNORE INTO closeness_carry VALUES(?,?,?)', (bot, owner, uid))
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='biography'").fetchone():
            rooms.update(r for r, in db.execute('SELECT room FROM biography WHERE uid=?', (uid,)))
            db.execute("UPDATE biography SET hidden=1, source='', summary='' WHERE uid=?", (uid,))
        for room, code in codes.items():
            peer = f'p{code}'
            curiosity.discard(db, room, peer)
            db.execute("""UPDATE notes SET topic='',point='',stance='',revision='',pending='',bridge='',move=''
                          WHERE room=? AND peer=?""", (room, peer))
        for room, words in labels.items():
            if room not in codes and not any(len(word) >= 2 for word in words):
                continue
            peers = others[room]
            if has_cards:
                peers.update(clean(name) for name, in db.execute(
                    'SELECT name FROM display_names WHERE room=? AND uid<>?', (room, uid)))
            for alias, preferred in db.execute('SELECT alias,preferred FROM aliases WHERE room=? AND uid<>?', (room, uid)):
                peers.update((clean(alias), clean(preferred)))
            cards._redact_room(db, room, _mentions(words, peers, codes.get(room)))
    return sorted(rooms)


def forget_all(app, db, uid, cutoff):
    """The owner clears a person on the page. Nothing said in a chat may ever reach this.

    No chat write lock may be held while entering the private database."""
    directory = getattr(app, 'directory', None)
    with db:
        db.execute('BEGIN IMMEDIATE')
        rooms = forget(db, uid, app.bot, app.july, cutoff, directory=directory)
        cutoff = db.execute('SELECT ts FROM person_cutoff WHERE uid=?', (uid,)).fetchone()[0]
        for room in rooms:
            musing.erase(db, room)
    from . import workshop_runs
    workshop_runs.erase(app, sender=uid)
    inbox = app.inbox
    try:
        # A model call can finish during the private writes. Cancel prepared
        # turns now, preserving room epochs so queued messages are still read.
        own = {room: f'p{code}' for room, code in db.execute('SELECT room,id FROM handles WHERE user=?', (uid,))}
        with app.live._cv:
            for turn in app.live.mate._items() if app.live.mate else ():
                if turn.room in rooms:
                    # The prepared text may hold their data. Somebody else's question is asked again without it.
                    turn.again = (turn.again or not turn.cancel) and own.get(turn.room) != turn.peer
                    turn.cancel = turn.cancel or 'revoked'
        if directory:
            directory.relations.forget(uid, rooms)
        if inbox:
            inbox.forget(uid, cutoff)
    finally:
        if inbox:
            inbox.revoke(uid)


def drop(db, uid, field, value):
    """Mirror the permanent deletion into all known rooms for older readers."""
    if field not in ('into', 'note') or type(value) is not str or not value:
        raise ValueError('invalid card item')
    key = _key(value)
    affected, digests = [], {key}
    with cards._write(db):
        rooms = _rooms_of(db, uid)
        for room in rooms:
            card = cards._person(db, room, uid)
            items = _items(card, field)
            matches = [i for i, item in enumerate(items) if _key(item) == key]
            if not matches:
                continue
            state = cards._field_states(db, room, uid).get(field)
            evidence = json.loads(state['evidence']) if state else None
            for i in reversed(matches):
                mids = evidence.get(items[i], []) if state else card['evidence']
                digests.update(cards._digest(items[i], mid) for mid in mids)
                cards.forget(db, room, uid, field, i)
            if field == 'note':
                db.execute("DELETE FROM card_field_state WHERE room=? AND uid=? AND field='note'", (room, uid))
            affected.append(room)
        if affected:
            now = time.time()
            db.executemany('INSERT OR IGNORE INTO person_forgotten VALUES(?,?,?,?)',
                           ((uid, field, digest, now) for digest in digests))
            db.executemany('INSERT OR IGNORE INTO card_tombstones VALUES(?,?,?,?,?)',
                           ((r, uid, field, key, now) for r in rooms))
    return affected


def restore(db, uid, field, text):
    """An explicit owner edit cancels only the text ban, never an evidence receipt."""
    args = uid, field, _key(text)
    db.execute('DELETE FROM person_forgotten WHERE uid=? AND field=? AND digest=?', args)
    db.execute('DELETE FROM card_tombstones WHERE uid=? AND field=? AND digest=?', args)


def use(db, uid, enabled, *, room=None):
    with cards._write(db):
        rooms = _rooms_of(db, uid)
        if room and room not in rooms:  # A card opened directly from the roster.
            rooms.append(room)
        if not rooms and not enabled:
            # No membership to attach the switch to. QQ room ids are numeric, so
            # this empty card cannot appear in a group or imply membership there.
            cards.hide(db, 'private', uid)
        for target in rooms:
            cards.hide(db, target, uid, not enabled)
    return rooms


def _name(value):
    text = clean(value)
    return '' if text.isdigit() or re.search(r'\d{5,}', text) else text


class EditError(ValueError):
    """A well-formed edit the owner needs to change before saving."""


_FIELDS = dict(into='爱好', note='备注', name='备注名', call='称呼')


def _validated(records, uid, patch, now, owner, known):
    cards._object(patch, _FIELDS)
    if not patch or any(type(v) is not str for k, v in patch.items() if k != 'into'):
        raise ValueError('invalid card')
    cleaned = cards._person_patch({k: v for k, v in patch.items() if k in ('into', 'note')}, now, owner=True)
    lost = []
    for field, raw in patch.items():
        if field == 'into':
            valid = cleaned.get(field) == [item.strip() for item in raw]
        elif field == 'note':
            valid = cleaned.get(field) == raw.strip()
        elif field == 'name':
            text = cleaned[field] = clean(raw)
            valid = (len(text) <= 24 and _name(text) == text
                     and not cards._PRIVATE.search(unicodedata.normalize('NFKC', text)))
        else:
            text = cleaned[field] = names.clean(raw)
            valid = uid != owner and (not raw.strip() or (
                len(raw.strip()) <= 16 and re.fullmatch(r'[\w·-]{1,16}', text)
                and not re.search(r'\d{5,}', raw) and not re.search(r'\d{5,}', text)
                and not names.resembles_owner(text) and not names.role_word(text)
                and not cards._PRIVATE.search(text)))
        values = _items(cleaned if valid else patch, field)
        if field != 'name' and any(not records._allowed(None, uid, item) for item in values
                                   if field != 'into' or _key(item) not in known):
            raise EditError(f'“{_FIELDS[field]}”里有健康、感情、工作单位一类的内容，或别的群友和群的名字，不能用在所有聊天里。可以只写在某个群的资料里')
        if not valid:
            lost.append(_FIELDS[field])
    if lost:
        raise EditError('无法保存“' + '、'.join(lost) + '”。内容过长、过多，或包含账号、住址、病情等不宜记录的信息')
    return cleaned


def nickname(db, uid, value, op, *, owner=None):
    """The owner adds, removes or picks one name on the page. Returns the groups it is used in."""
    with cards._write(db):
        if op != 'add':
            if not (names.remove if op == 'drop' else names.choose)(db, uid, value):
                raise EditError('这个昵称已经变了，请重新打开看看')
        else:
            status, other = names.add(db, uid, value, owner=uid == owner)
            if status == 'taken':
                name = next((n for r in _rooms_of(db, other) if (n := names.call(db, r, other, owner=owner))), '另一位群友')
                raise EditError(f'“{value.strip()}”已经是“{name}”的名字。如果不对，请先在 TA 的资料中删除')
            if status == 'nowhere':
                raise EditError('TA 还没有在群聊中发过言，暂时不能添加昵称')
            if status != 'ok':
                raise EditError('无法添加此昵称。请输入 2 到 10 个字，且不要使用“管理员”一类的称呼或与主人相似的名字')
        return _rooms_of(db, uid)


def edit(db, uid, patch, now, labels, *, rooms=None, owner=None):
    """Validate against all rooms, but remove only items in the selected-room draft."""
    with cards._write(db):
        targets = _rooms_of(db, uid)
        selected = rooms if rooms is not None else (tuple(labels) or targets)
        records = _Records(db, selected, labels, uid, all_names=True)
        draft = records.layers(uid)[3]
        patch = _validated(records, uid, patch, now, owner, {_key(x) for x in draft})
        # A private-only switch row is not a source for shared card content.
        if (patch.get('into') or patch.get('note')) and not set(targets) - {'private'}:
            raise EditError('TA 还没有在群聊中发过言，暂时不能在这里填写爱好和备注。可以在下方群聊的资料里填写')
        for field in ('name', 'call'):
            if field not in patch:
                continue
            if patch[field]:
                db.execute('INSERT OR REPLACE INTO person_shared VALUES(?,?,?,?)',
                           (uid, field, patch[field], now))
            else:
                db.execute('DELETE FROM person_shared WHERE uid=? AND field=?', (uid, field))
        if 'into' in patch:
            keep = {_key(text) for text in patch['into']}
            for old in draft:
                if _key(old) not in keep:
                    drop(db, uid, 'into', old)
            for text in patch['into']:
                restore(db, uid, 'into', text)
        if patch.get('note'):
            restore(db, uid, 'note', patch['note'])

        for room in targets:
            local = {}
            if 'into' in patch:
                current = cards._person(db, room, uid).get('into', [])
                blocked = [t for t in current if _key(t) not in keep and not records._allowed(room, uid, t)]
                local['into'] = (patch['into'] + blocked)[:3]
            if 'note' in patch:
                current = records.cards[uid].get(room, {}).get('note', '')
                if not patch['note'] or records._allowed(room, uid, current):
                    local['note'] = patch['note']
            if local:
                cards.edit(db, room, uid, local, now=now)
        if 'into' in patch:
            db.execute("""INSERT OR IGNORE INTO person_forgotten
                          SELECT uid,field,digest,at FROM card_tombstones WHERE uid=? AND field='into'""", (uid,))
    return targets


def _current(card, now):
    return card['now'] if card.get('now_until', 0) > now else ''


class _Page:
    def __init__(self, directory, inbox, db, rooms, now, uid=None):
        self.directory, self.db, self.rooms, self.now = directory, db, rooms, now
        self.records = _Records(db, rooms, directory.labels(), uid)
        self.saved, self.updated = defaultdict(dict), defaultdict(int)
        where, args = (' WHERE uid=?', (uid,)) if uid is not None else ('', ())
        for user, field, value, updated in db.execute('SELECT uid,field,value,updated FROM person_shared' + where, args):
            self.saved[user][field] = value
            self.updated[user] = max(self.updated[user], int(updated))
        self.highest, self.stamps = rhythm.closeness_by_person(db, now)
        self.private = inbox.portraits(now, uid) if inbox and inbox.binding_current() else {}
        self.spoken = None
        self.speakers, self.members, self.alias = {}, {}, {}
        for room in rooms:
            self.speakers[room], self.members[room] = directory._speakers(db, room)
            self.alias[room] = directory.group(room, directory.aliases.get(room, ''))['alias']

    def _room_order(self):
        # Keep the existing one-minute ordering of group nicknames across new
        # messages. Re-read activity and discard the order on identity or privacy changes.
        latest = self.directory.last_spoken(self.db, self.rooms, self.now)
        recalled = self.db.execute('SELECT max(rowid) FROM withdrawn').fetchone()[0]
        scope = (tuple(self.rooms), self.speakers, self.records.display, cards.cutoffs(self.db), recalled)
        previous = self.directory._room_order
        if previous and previous[0] == scope and 0 <= self.now - previous[1] < 60:
            if all(key in latest and (stamp is None or latest[key] is not None and latest[key] >= stamp)
                   for key, stamp in previous[2].items()):
                return previous[2]
        self.directory._room_order = scope, self.now, latest
        return latest

    def rooms_for(self, uid):
        rooms = [r for r in self.rooms if uid in self.speakers[r] or r in self.records.cards[uid]]
        if len(rooms) > 1:
            if self.spoken is None:
                self.spoken = self._room_order()
            def order(room):
                stamp = self.spoken.get((room, self.speakers[room].get(uid)))
                return (stamp is not None, stamp if stamp is not None else self.stamps.get((room, uid), -1))
            rooms.sort(key=order, reverse=True)
        return rooms

    def identity(self, uid, rooms):
        owner = uid == self.directory.owner
        fallback = owner_info.name if owner else '昵称未同步'
        groups, names = [], []
        chosen, nickname = '', ''

        def add(text, where, kind):
            text = _name(text)
            item = dict(name=text, where=where, kind=kind)
            if text and item not in names:
                names.append(item)
            return text

        for room in rooms:
            alias = self.alias[room]
            info = self.members[room].get(uid, {})
            display = add(self.records.display.get((room, uid)), alias, 'group')
            card = add(info.get('name'), alias, 'group')
            nick = add(info.get('nickname'), alias, 'nick')
            for value in self.records.aliases[room, uid]:
                add(value, alias, 'alias')
            if not groups:
                chosen = display or card
            nickname = nickname or nick
            groups.append(dict(room=room, alias=alias, speaker=self.speakers[room].get(uid),
                               name=display or card or nick or fallback))
        private = self.private.get(uid, {})
        contact = add(private.get('name'), '私聊', 'private')
        for item in private.get('items', []):
            if item['kind'] == 'address':
                add(item['text'], '私聊', 'private')
        name = _name(self.saved[uid].get('name')) or chosen or nickname or contact or fallback
        avatar = self.directory.avatar(rooms[0] if rooms else self.rooms[0], 'u:'+uid) if self.rooms else ''
        identity = dict(id=self.directory.person_id(uid), name=name, avatar=avatar or None,
                        is_owner=owner, use=uid not in self.records.hidden)
        return identity, groups, [item for item in names if item['name'] != name]

    def row(self, uid, term):
        rooms = self.rooms_for(uid)
        by_room = self.records.cards[uid]
        private = self.private.get(uid)
        selected = [by_room[r] for r in rooms if r in by_room]
        visible = any(c['into'] or c['note'] or c['jokes'] or c['with_her'] or _current(c, self.now)
                      for c in selected)
        if not (visible or (private and private['items']) or (term and selected and uid in self.records.hidden)):
            return None
        identity, groups, other_names = self.identity(uid, rooms)
        layer, _, _, _ = self.records.layers(uid)
        shared_keys = {_key(x) for x in layer['into']}
        local, jokes, relations, recent = [], [], [], None
        extra = [(n['name'], n['where']) for n in other_names]
        if self.saved[uid].get('call'):
            extra.append((self.saved[uid]['call'], '称呼'))
        for room in rooms:
            card = by_room.get(room, {})
            alias = self.alias[room]
            local.extend(dict(text=x, alias=alias) for x in card.get('into', []) if _key(x) not in shared_keys)
            jokes.extend(dict(text=x, alias=alias) for x in card.get('jokes', []))
            if card.get('with_her'):
                relations.append(dict(text=card['with_her'], alias=alias))
            current = _current(card, self.now)
            if current and (recent is None or card['updated'] > recent[0]):
                recent = card['updated'], dict(text=current, alias=alias)
            extra.extend((text, alias) for text in [*card.get('into', []), card.get('note', ''), current])
        value = self.highest.get(uid)
        updated = max([int(c['updated']) for c in selected] + [private['last'] if private else 0, self.updated[uid]])
        row = dict(identity, rooms=groups, private=bool(private), updated=updated,
                   affection=_closeness_score(value), label=rhythm.closeness_label(value),
                   into=layer['into'], note='；'.join(layer['notes']), into_local=local,
                   jokes=jokes, with_her=relations, now=recent and recent[1])
        if term:
            visible = [row['name'], *layer['into'], *layer['notes'], *(g['name'] for g in groups),
                       *(i['text'] for i in local+jokes+relations), recent[1]['text'] if recent else '']
            if not any(term in word.casefold() for word in visible):
                for text, where in extra:
                    if term in text.casefold():
                        row['match'] = dict(text=text, where=where)
                        break
                else:
                    return None
        return row


def listing(directory, inbox, db, rooms, term, now):
    if not rooms:
        return []
    page = _Page(directory, inbox, db, rooms, now)
    result = []
    for uid in dict.fromkeys([*page.records.cards, *page.private]):
        if uid == directory.bot or (not term and uid in page.records.hidden):
            continue
        row = page.row(uid, term.casefold())
        if row:
            result.append(row)
    return sorted(result, key=lambda row: -row['updated'])[:200]


def detail(directory, inbox, db, rooms, uid, now, zone=localtime.DEFAULT):
    page = _Page(directory, inbox, db, rooms, now, uid)
    identity, groups, other_names = page.identity(uid, page.rooms_for(uid))
    layer, origins, notes, draft = page.records.layers(uid)
    value = page.highest.get(uid)

    def source(text, rooms):
        return {'text': text, 'from': [page.alias[r] for r in rooms]}

    hobbies = [source(text, origins[_key(text)]) for text in layer['into']]
    common = dict(affinity=dict(score=_closeness_score(value), label=rhythm.closeness_label(value)),
                  into=dict(items=hobbies, owned=layer['owned'], held=layer['held'], draft=draft),
                  note=dict(value='；'.join(notes), sources=[source(s, rs) for s, rs in notes.items()]),
                  nicknames=names.known(db, uid) if groups else None,
                  called=names.call(db, groups[0]['room'], uid, owner=directory.owner) if groups else '',
                  call=page.saved[uid].get('call', ''), name=page.saved[uid].get('name', ''))
    cutoff = cards.cutoffs(db).get(uid)
    for group in groups:
        room = group['room']
        info = page.members[room].get(uid, {})
        group['role'] = owner_info.name if identity['is_owner'] else clean(info.get('role')) or '成员'
        group.update(directory.profile(db, room, group['speaker'], uid, now, zone=zone))
        if cutoff is not None:
            for field in ('topics', 'memories', 'recent'):
                group[field] = [item for item in group[field] if item['ts'] > cutoff]
            for field, items in group['biography'].items():
                group['biography'][field] = [item for item in items if item['ts'] > cutoff]
            group['stats'] = memory.first(db, """SELECT count(*) AS messages,coalesce(max(ts),0) AS last
                FROM lines WHERE room=? AND speaker=? AND side='human' AND ts>?""",
                room, group['speaker'], cutoff)
    if identity['is_owner']:
        identity['no_call'] = True
    result = dict(identity, in_chats=True, names=other_names, shared=common, groups=groups,
                  private=page.private.get(uid), can=['drop', 'hide', 'edit', 'forget'])
    if not identity['is_owner']:
        result['ai'] = other_ai.detail(db,uid,directory.owner)
        result['can'].append('ai')
    return result
