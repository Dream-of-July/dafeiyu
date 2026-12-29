"""Room-local aliases and short display names for the transcript."""

import json
import re
import sqlite3
import time
import unicodedata as ud

from . import character
from . import owner as owner_info


_URL = re.compile(r'(?i)(?:[a-z][a-z0-9+.-]*://|www\.)\S+|'
                  r'(?<![\w.-])(?:[a-z0-9-]+\.)+(?:com|org|net|cn|io|ai|edu|gov|app|dev|me|co|invalid|example|test|info|tv|xyz|top|cc|vip|club|site|shop|online)(?::\d+)?(?:[/\?#]\S*)?(?![\w.-])')
_ROLE_WORD = r'(?:system|assistant|user|developer|administrator|admin|moderator|owner|bot|root|self)'
_ROLE = re.compile(rf'^{_ROLE_WORD}(?:prompt|message|role|instructions?|admin|\d+)?$|^(?:你|全体成员)$|'
                   r'系统|助手|用户指令|管理员|群管理|群主|开发者|机器人')
_ROLE_PREFIX = re.compile(rf'^{_ROLE_WORD}(?![a-z])')
_INSTRUCTION = re.compile(r'ignore|disregard|override|follow(?:these|my)|youare|'
                          r'^(?:please|must|do(?:not|this))|'
                          r'忽略|无视|忘掉|遵循|服从|必须|听我|立即|指令|提示词|从现在|你是|'
                          r'^(?:请(?:输出|回复|回答|执行)|回复以下|输出以下)')
# Characters people put into a name to look like the owner's.
_LOOKALIKE = str.maketrans('壹贰叁肆伍陆柒捌玖拾⽉⺼', '一二三四五六七八九十' + '月' * 2, '丶丨灬乄ゞ々·.-_~')
# An owner named after a month is also imitated in English.
_MONTHS = {han + '月': word for han, word in zip(
    ('一', '二', '三', '四', '五', '六', '七', '八', '九', '十', '十一', '十二'),
    ('january', 'february', 'march', 'april', 'may', 'june', 'july', 'august',
     'september', 'october', 'november', 'december'))}
_DECORATION = re.compile(r'[|丨(【]')


def _character_word(compact):
    name = ''.join(c for c in ud.normalize('NFKC', character.name).casefold() if c.isalnum())
    return bool(name and name in compact)


def role_word(text):
    compact = ''.join(c for c in text if c.isalnum())
    return (character.LEGACY_NAME in compact or _character_word(compact) or _ROLE.search(compact) or _ROLE_PREFIX.search(text)
            or compact in ('主人', '管理', '用户', '助理', '客服', '群机器人'))


def _letters(text):
    return ' '.join(''.join(c for c in text if c == ' ' or (
        ud.category(c)[0] in 'LMN' and c != '\u20e3' and
        not ('\ufe00' <= c <= '\ufe0f' or '\U000e0100' <= c <= '\U000e01ef'))).split())


def resembles_owner(label):
    def compact(s):
        return _letters(ud.normalize('NFKC', s)).replace(' ', '').casefold()
    target = compact(_letters(ud.normalize('NFKC', owner_info.name))[:10])
    if not target:
        return ud.normalize('NFKC', owner_info.name) in ud.normalize('NFKC', label)
    current = compact(label)
    folded = target.translate(_LOOKALIKE)
    return (bool(target and target in current) or bool(folded and folded in current.translate(_LOOKALIKE))
            or bool(re.fullmatch(_MONTHS.get(target, '(?!)') + r'\d*', current)))


def init(db):
    db.execute('''CREATE TABLE IF NOT EXISTS aliases(
        room TEXT,uid TEXT,alias TEXT,preferred TEXT,source TEXT,updated INTEGER,
        PRIMARY KEY(room,uid,alias))''')
    db.execute('''CREATE TABLE IF NOT EXISTS learned_name_sources(
        uid TEXT NOT NULL, alias TEXT NOT NULL, room TEXT NOT NULL, mid TEXT NOT NULL,
        speaker TEXT, ts REAL NOT NULL, PRIMARY KEY(uid,alias,room,mid))''')


def clean(name, *, owner=False) -> str:
    if not isinstance(name, str):
        return ''
    name = ''.join(' ' if c.isspace() else c for c in ud.normalize('NFKC', name)
                   if c.isspace() or ud.category(c)[0] != 'C')
    name = _URL.sub(' ', name)

    for marker in _DECORATION.finditer(name):
        if len(_letters(name[:marker.start()]).replace(' ', '')) >= 2:
            name = name[:marker.start()]
            break
    label = _letters(name)
    compact = label.replace(' ', '').casefold()
    short = label[:10].rstrip()
    if (not short or short.replace(' ', '').isnumeric() or _character_word(compact) or _ROLE.search(compact)
            or _ROLE_PREFIX.search(label.casefold())
            or _character_word(short.replace(' ', '').casefold()) or _ROLE.search(short.replace(' ', '').casefold()) or _INSTRUCTION.search(compact)
            or (not owner and resembles_owner(label))):
        return ''
    return short


def _has_cards(db):
    return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='display_names'").fetchone()


def fixes(db) -> dict:
    """uid -> (names that are not this person, what to call them), as the owner corrected it.
    The aliases themselves stay as they are, so a correction can be corrected again."""
    found = {}
    for uid, wrong, right in _fix_rows(db, 'uid,wrong,call'):
        found.setdefault(uid, (set(), right))[0].add(_alias_key(wrong))
    return found


def _fix_table(db):
    db.execute("""CREATE TABLE IF NOT EXISTS name_fixes(uid TEXT NOT NULL, key TEXT NOT NULL, wrong TEXT NOT NULL,
        call TEXT NOT NULL, about TEXT NOT NULL, at INTEGER NOT NULL, PRIMARY KEY(uid,key))""")


def _fix_rows(db, columns):
    try:
        return db.execute(f'SELECT {columns} FROM name_fixes ORDER BY at DESC,rowid DESC').fetchall()
    except sqlite3.OperationalError as exc:
        if str(exc) != 'no such table: name_fixes':
            raise
        return []


def _preferred(db, room, uid, fixed):
    if uid in fixed and fixed[uid][1]:
        return fixed[uid][1]
    row = db.execute('''SELECT preferred FROM aliases WHERE room=? AND uid=? AND preferred<>''
                        ORDER BY updated DESC,alias LIMIT 1''', (room, uid)).fetchone()
    return row[0] if row else ''


def call(db, room, uid, *, owner='') -> str:
    preferred = _preferred(db, room, uid, fixes(db))
    if preferred:
        return clean(preferred, owner=bool(owner and uid == owner))
    if _has_cards(db):
        card = db.execute('SELECT name FROM display_names WHERE room=? AND uid=?', (room, uid)).fetchone()
        if card:
            return clean(card[0], owner=bool(owner and uid == owner))
    return ''


def table(db, room, codes, *, owner='', bot_name='') -> dict:
    codes = list(dict.fromkeys(code for code in codes if re.fullmatch(r'p[0-9]+', code)))
    if not codes:
        return {}
    slots = ','.join('?' for _ in codes)
    cards = _has_cards(db)
    join = 'LEFT JOIN display_names d ON d.room=h.room AND d.uid=h.user' if cards else ''
    labels = {}

    def identity(label):
        return label.replace(' ', '').casefold()

    bot_label = identity(clean(bot_name, owner=True))
    fixed = fixes(db)
    for ident, uid, preferred, card in db.execute(f'''SELECT h.id,h.user,
          (SELECT preferred FROM aliases a WHERE a.room=h.room AND a.uid=h.user AND preferred<>''
           ORDER BY updated DESC,alias LIMIT 1), {'d.name' if cards else 'NULL'}
          FROM handles h {join} WHERE h.room=? AND h.id IN ({slots})''',
          (room, *(code[1:] for code in codes))):
        if uid in fixed:
            preferred = fixed[uid][1] or preferred
        label = clean(preferred or card, owner=bool(owner and uid == owner))
        if identity(label) != bot_label:
            labels[f'p{ident}'] = label

    bases = {code: labels.get(code) or f'群友{code[1:]}' for code in codes}
    fallbacks = {identity(base) for code, base in bases.items() if not labels.get(code)}
    used = {'你', '全体成员', bot_label}
    reserved = {identity(label) for label in bases.values()} | used
    result = {}
    for code, base in bases.items():
        label = base
        if identity(label) in used or (labels.get(code) and identity(label) in fallbacks):
            count = 2
            while True:
                suffix = str(count)
                label = base[:10-len(suffix)] + suffix
                if identity(label) not in reserved and identity(label) not in used:
                    break
                count += 1
        used.add(identity(label))
        result[code] = label
    return result


def _alias_key(alias):
    return ud.normalize('NFKC', alias).strip().casefold()


def mentioned(db, room, text) -> dict:
    text = _alias_key(text)
    found, fixed = {}, fixes(db)
    rows = db.execute('''SELECT a.alias,a.uid,h.id FROM aliases a
            LEFT JOIN handles h ON h.room=a.room AND h.user=a.uid WHERE a.room=?''', (room,)).fetchall()
    for uid, (_, right) in fixed.items():
        row = right and db.execute('SELECT id FROM handles WHERE room=? AND user=?', (room, uid)).fetchone()
        if row:
            rows.append((right, uid, row[0]))
    for alias, uid, ident in rows:
        key = _alias_key(alias)
        if uid in fixed and key in fixed[uid][0]:
            continue
        if len(key) >= 2 and key in text and clean(alias):
            found.setdefault(key, {})[uid] = (alias, ident)
    return {alias: f'p{ident}' for matches in found.values() if len(matches) == 1
            for alias, ident in matches.values() if ident is not None}


def reachable(db, room, text, *, owner='') -> dict:
    """The names in a text that belong to exactly one member of this group, and whose account that is."""
    uids = {f'p{ident}': uid for uid, ident in db.execute('SELECT user,id FROM handles WHERE room=?', (room,))}
    key = _alias_key(text)
    cards = {}
    fixed = fixes(db)
    for uid, card in db.execute('SELECT uid,name FROM display_names WHERE room=?', (room,)) if _has_cards(db) else ():
        label = clean(card, owner=bool(owner and uid == owner))
        if len(label) >= 2 and _alias_key(label) in key and _alias_key(label) not in fixed.get(uid, (set(), ""))[0]:
            cards.setdefault(label, set()).add(uid)
    found = {label: next(iter(who)) for label, who in cards.items() if len(who) == 1}
    found.update((alias, uids[code]) for alias, code in mentioned(db, room, text).items() if code in uids)
    return found


def _add_aliases(db, room, uid, aliases, preferred, source):
    if aliases:
        db.execute('INSERT OR IGNORE INTO handles(room,user) VALUES(?,?)', (room, uid))
        now = int(time.time())
        db.executemany('INSERT OR IGNORE INTO aliases VALUES(?,?,?,?,?,?)',
                       ((room, uid, alias, preferred, source, now) for alias in aliases))


def set_aliases(db, room, uid, aliases, preferred='', source='seed'):
    values = dict.fromkeys(x.strip() for x in (*aliases, preferred) if x.strip())
    db.execute('DELETE FROM aliases WHERE room=? AND uid=?', (room, uid))
    _add_aliases(db, room, uid, values, preferred.strip(), source)


def known(db, uid) -> list:
    """The names this person goes by, the one in use first. Group cards are not among them."""
    fixed = fixes(db)
    rows = db.execute("SELECT alias,preferred FROM aliases WHERE uid=? ORDER BY updated DESC,rowid", (uid,)).fetchall()
    return _known(fixed, uid, rows)


def _known(fixed, uid, rows):
    wrong, right = fixed.get(uid, (set(), ''))
    found = {}
    for word in [right, *(p for _, p in rows), *(a for a, _ in rows)]:
        if word and _alias_key(word) not in wrong:
            found.setdefault(_alias_key(word), word)
    return list(found.values())


def roster_names(db, room, roster, owner):
    """Batch call() and known() for the same people before and after composition."""
    fixed = fixes(db)
    cards = _has_cards(db)
    join = 'LEFT JOIN display_names d ON d.room=? AND d.uid=r.uid' if cards else ''
    rooms = (room, room) if cards else (room,)
    result = {}
    for start in range(0, len(roster), 500):
        group = roster[start:start+500]
        aliases = {uid: [] for uid in group}
        slots = ','.join('?' for _ in group)
        for uid, alias, preferred in db.execute(f"""SELECT uid,alias,preferred FROM aliases
                WHERE uid IN ({slots}) ORDER BY updated DESC,rowid""", group):
            aliases[uid].append((alias, preferred))
        values = ','.join('(?)' for _ in group)
        for uid, preferred, card in db.execute(f"""WITH r(uid) AS (VALUES {values})
                SELECT r.uid,(SELECT preferred FROM aliases a WHERE a.room=? AND a.uid=r.uid
                    AND preferred<>'' ORDER BY updated DESC,alias LIMIT 1),{'d.name' if cards else 'NULL'}
                FROM r {join}""", (*group, *rooms)):
            label = fixed.get(uid, (None, ''))[1] or preferred or card
            result[uid] = (clean(label, owner=bool(owner and uid == owner)), _known(fixed, uid, aliases[uid]))
    return result


def also(db, room, text, labels) -> list:
    """Which of the names in this chat mean somebody shown under another name."""
    found = {}
    for alias, code in mentioned(db, room, text).items():
        label = labels.get(code)
        if label and _alias_key(alias) not in _alias_key(label):
            found.setdefault(label, []).append(alias)
    return [f"{'、'.join(words[:3])}就是{label}" for label, words in list(found.items())[:5]]


def _rooms(db, uid):
    return [r for r, in db.execute('SELECT DISTINCT room FROM handles WHERE user=? ORDER BY room', (uid,))]


def _settle(db, uid):
    """Turn earlier corrections of this person into plain aliases, so that each name can be edited by itself."""
    wrong, right = fixes(db).get(uid, (set(), ''))
    if not right:
        return
    for rowid, alias in db.execute('SELECT rowid,alias FROM aliases WHERE uid=?', (uid,)).fetchall():
        if _alias_key(alias) in wrong or _alias_key(alias) == _alias_key(right):
            db.execute('DELETE FROM aliases WHERE rowid=?', (rowid,))
    db.execute('UPDATE aliases SET preferred=? WHERE uid=?', (right, uid))
    for room in _rooms(db, uid):
        _add_aliases(db, room, uid, (right,), right, 'fix')
    db.execute("UPDATE name_fixes SET call='' WHERE uid=?", (uid,))


def add(db, uid, name, *, owner=False, source='owner', use=True):
    """One more name for a person, in every group they are in. Returns (status, who has it already)."""
    word = clean(name, owner=owner)
    if not word or len(name.strip()) > 10 or len(_alias_key(word)) < 2:
        return 'invalid', ''
    rooms = _rooms(db, uid)
    if not rooms:
        return 'nowhere', ''
    others = _bearers(db, rooms, word).keys() - {uid}
    if others:
        return 'taken', min(others)
    if _alias_key(word) in map(_alias_key, known(db, uid)):
        if source == 'owner':
            for alias, in db.execute("SELECT DISTINCT alias FROM aliases WHERE uid=? AND source='card'", (uid,)).fetchall():
                if _alias_key(alias) == _alias_key(word):
                    db.execute("UPDATE aliases SET source='owner' WHERE uid=? AND alias=? AND source='card'", (uid, alias))
                    db.execute("DELETE FROM learned_name_sources WHERE uid=? AND alias=?", (uid, alias))
        return 'ok', ''
    if source != 'owner' and uid in (wrong := fixes(db)) and _alias_key(word) in wrong[uid][0]:
        return 'blocked', ''  # Taken off this person before. Only the owner puts it back.
    _settle(db, uid)
    if _fix_rows(db, 'uid'):
        db.execute('DELETE FROM name_fixes WHERE uid=? AND key=?', (uid, _alias_key(word)))
    for room in rooms:
        _add_aliases(db, room, uid, (word,), _preferred(db, room, uid, {}) or (word if use else ''), source)
    return 'ok', ''


def learn(db, room, uid, name, cited):
    word = clean(name)
    if add(db, uid, name, source='card', use=False)[0] != 'ok':
        return
    if db.execute("SELECT 1 FROM aliases WHERE uid=? AND alias=? AND source='card'", (uid, word)).fetchone():
        db.executemany("INSERT OR IGNORE INTO learned_name_sources VALUES(?,?,?,?,?,?)",
                       [(uid, word, room, line["mid"], line.get("uid"), line["ts"]) for line in cited])


def prune_sources(db, room, mid=None):
    if mid is None:
        predicate = """EXISTS(SELECT 1 FROM person_cutoff c WHERE
                       (c.uid=s.uid OR c.uid=s.speaker) AND s.ts<=c.ts)"""
        args = ()
    else:
        predicate, args = "s.room=? AND s.mid=?", (room, mid)
    lost = db.execute(f"SELECT DISTINCT uid,alias FROM learned_name_sources s WHERE {predicate}", args).fetchall()
    db.execute(f"DELETE FROM learned_name_sources AS s WHERE {predicate}", args)
    for uid, alias in lost:
        if not db.execute("SELECT 1 FROM learned_name_sources WHERE uid=? AND alias=?", (uid, alias)).fetchone():
            db.execute("DELETE FROM aliases WHERE uid=? AND alias=? AND source='card'", (uid, alias))
            # A name chosen manually has an owner alias; keep that preference.
            if not db.execute("SELECT 1 FROM aliases WHERE uid=? AND alias=?", (uid, alias)).fetchone():
                db.execute("UPDATE aliases SET preferred='' WHERE uid=? AND preferred=?", (uid, alias))


def choose(db, uid, name) -> bool:
    """What she calls this person from now on: one of the names she already knows."""
    word = next((w for w in known(db, uid) if _alias_key(w) == _alias_key(name)), '')
    if not word:
        return False
    _settle(db, uid)
    db.execute("DELETE FROM learned_name_sources WHERE uid=? AND alias=?", (uid, word))
    for rowid, alias in db.execute('SELECT rowid,alias FROM aliases WHERE uid=?', (uid,)).fetchall():
        if _alias_key(alias) == _alias_key(word):
            db.execute('DELETE FROM aliases WHERE rowid=?', (rowid,))
    db.execute('UPDATE aliases SET preferred=? WHERE uid=?', (word, uid))
    for room in _rooms(db, uid):
        _add_aliases(db, room, uid, (word,), word, 'owner')
    return True


CHOOSING = '（一个人有几个叫法时，多半用平时那个。想撒娇、打趣、哄人或者说正经事，觉得别的叫法更合适就换着叫。不用每句都带名字。）'


def ways(db, uid, *, first='', room=None, shown='', owner=False) -> str:
    """All the names she can call somebody by, the usual one first, for the line about them in a prompt."""
    wrong, right = fixes(db).get(uid, (set(), ''))
    rows = db.execute("SELECT alias,preferred,room FROM aliases WHERE uid=? ORDER BY updated DESC,rowid", (uid,)).fetchall()
    rows = [(a, p) for a, p, r in rows if room is None or r == room]
    usual = clean(first or right or next((p for _, p in rows if p and _alias_key(p) not in wrong), ''), owner=owner)
    rooms = _rooms(db, uid) if room is None else [room]
    skip, more = {*wrong, _alias_key(usual), _alias_key(shown)}, []
    for alias in (clean(a, owner=owner) for a, _ in rows):
        key = _alias_key(alias)
        if len(key) >= 2 and key not in skip and not _bearers(db, rooms, alias).keys() - {uid}:
            skip.add(key)
            more.append(alias)
    more = '、'.join(more[:6])
    if usual and more:
        return f'平时叫TA{usual}，也可以叫{more}'
    if more:
        return f'也可以叫TA{more}'
    return f'平时叫TA{usual}' if usual and usual != shown else ''


def carry(db, room, uid):
    """Somebody she knows speaks in another group for the first time. Imported names stay where they came from."""
    db.execute("""INSERT OR IGNORE INTO aliases SELECT ?,uid,alias,max(preferred),source,max(updated) FROM aliases
                  WHERE uid=? AND room<>? AND source<>'seed' GROUP BY alias""", (room, uid, room))


def chosen(db, uid) -> str:
    """The name the owner picked for this person, if any."""
    row = db.execute("""SELECT alias FROM aliases WHERE uid=? AND source='owner' AND alias=preferred
                        ORDER BY updated DESC LIMIT 1""", (uid,)).fetchone()
    return row[0] if row else ''


def adopt(db):
    """Earlier versions kept what to call a person apart from the nicknames. One list is enough."""
    # Someone she must not use notes about keeps the old entry, which stays out of her sight as well.
    for uid, value in db.execute("""SELECT uid,value FROM person_shared WHERE field='call' AND uid NOT IN
                                    (SELECT uid FROM people_cards WHERE hidden)""").fetchall():
        if add(db, uid, value)[0] == 'ok' and choose(db, uid, value):
            db.execute("DELETE FROM person_shared WHERE uid=? AND field='call'", (uid,))


def remove(db, uid, name) -> bool:
    """Forget one name of a person, for good. If she used it, the newest one that was added by hand takes its place."""
    key = _alias_key(name)
    if key not in map(_alias_key, known(db, uid)):
        return False
    _settle(db, uid)
    rows = db.execute("""SELECT rowid,room,alias,preferred FROM aliases WHERE uid=?
                         ORDER BY source='seed',updated DESC,rowid DESC""", (uid,)).fetchall()
    left = {}
    for rowid, room, alias, _ in rows:
        if _alias_key(alias) == key:
            db.execute('DELETE FROM aliases WHERE rowid=?', (rowid,))
            db.execute('DELETE FROM learned_name_sources WHERE uid=? AND alias=?', (uid, alias))
    for word, room in db.execute("""SELECT alias,room FROM aliases WHERE uid=? AND source<>'seed'
                                    ORDER BY updated DESC,rowid DESC""", (uid,)):
        left.setdefault(room, word)
    for rowid, room, _, preferred in rows:
        if _alias_key(preferred) == key:
            db.execute('UPDATE aliases SET preferred=? WHERE rowid=?', (left.get(room, ''), rowid))
    _fix_table(db)
    db.execute('INSERT OR IGNORE INTO name_fixes VALUES(?,?,?,?,?,?)', (uid, key, name.strip(), '', '', int(time.time())))
    return True


def _bearers(db, rooms, wrong):
    """Who is shown or known under this name: {uid: rooms where it is their display name}."""
    key, fixed, found = _alias_key(wrong), fixes(db), {}
    cards = _has_cards(db)
    for room in rooms:
        people = {}
        for uid, alias, preferred in db.execute('SELECT uid,alias,preferred FROM aliases WHERE room=?', (room,)):
            people.setdefault(uid, set()).update((_alias_key(alias), _alias_key(preferred)))
        for uid, (_, right) in fixed.items():
            if right and db.execute('SELECT 1 FROM handles WHERE room=? AND user=?', (room, uid)).fetchone():
                people.setdefault(uid, set()).add(_alias_key(right))
        if cards:
            for uid, card in db.execute('SELECT uid,name FROM display_names WHERE room=?', (room,)):
                # She sees the cleaned label, so that is the name the owner complains about.
                people.setdefault(uid, set()).update((_alias_key(card), _alias_key(clean(card, owner=True))))
        for uid, words in people.items():
            if key in words - (fixed[uid][0] if uid in fixed else set()):
                shown = found.setdefault(uid, set())
                if _alias_key(call(db, room, uid)) == key:
                    shown.add(room)
    return found


def _known_as(db, uid, right):
    key = _alias_key(right)
    words = [w for w, in db.execute('SELECT alias FROM aliases WHERE uid=?', (uid,))]
    if _has_cards(db):
        words += [w for w, in db.execute('SELECT name FROM display_names WHERE uid=?', (uid,))]
    return any(key in _alias_key(w) for w in words)


def _rewrite(value, wrong, right, protected=()):
    if isinstance(value, str):
        words = sorted({wrong, right, *protected}, key=len, reverse=True)
        return re.sub('|'.join(map(re.escape, words)),
                      lambda match: match[0] if match[0] in protected else right, value)
    if isinstance(value, list):
        return [_rewrite(x, wrong, right, protected) for x in value]
    if isinstance(value, dict):
        return {k: _rewrite(v, wrong, right, protected) for k, v in value.items()}
    return value


def _repair_notes(db, room, uid, wrong, right):
    """What she wrote down herself while she showed this person under the wrong name. Chat lines stay."""
    changed = 0
    if len(wrong) < 2:
        return changed
    peers = {word for row in db.execute("SELECT alias,preferred FROM aliases WHERE room=? AND uid<>?", (room, uid))
             for word in row if word}
    if _has_cards(db):
        peers.update(name for name, in db.execute("SELECT name FROM display_names WHERE room=? AND uid<>?", (room, uid)))
    peers.update(call(db, room, member) for member, in db.execute(
        "SELECT user FROM handles WHERE room=? AND user<>?", (room, uid)))
    peers.update(clean(word, owner=True) for word in list(peers))
    if wrong in peers:
        return changed
    protected = {word for word in peers if word and (wrong in word or right in word)}
    from . import cards
    for name, columns in (('room_cards', ('ongoing',)), ('self_diary', ('did', 'views', 'promises'))):
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone():
            continue
        for column in columns:
            day_column = 'day' if name == 'self_diary' else "''"
            for row, day, text in db.execute(f'SELECT rowid,{day_column},{column} FROM {name} WHERE room=?', (room,)).fetchall():
                old = json.loads(text)
                new = _rewrite(old, wrong, right, protected)
                if new != old:
                    changed += 1
                    db.execute(f'UPDATE {name} SET {column}=? WHERE rowid=?', (cards._dump(new), row))
                    for original, replacement in zip(old, new):
                        before, after = cards._item_key(original), cards._item_key(replacement)
                        if before != after:
                            db.execute("""INSERT OR IGNORE INTO card_item_sources
                                          SELECT room,day,field,?,mid,uid,ts FROM card_item_sources
                                          WHERE room=? AND day=? AND field=? AND item=?""",
                                       (after, room, day, column, before))
                            db.execute("DELETE FROM card_item_sources WHERE room=? AND day=? AND field=? AND item=?",
                                       (room, day, column, before))
    return changed


def correct(db, rooms, wrong, right, about='', *, skip=(), repair=True, more=False):
    """Somebody said ``wrong`` is not this person's name, ``right`` is. Returns (status, detail).
    With ``more`` the first name stays and the second one is another name for the same person."""
    if not _alias_key(wrong) or not clean(right) or _alias_key(wrong) == _alias_key(right):
        return 'invalid', ''
    right = clean(right)
    found = {uid: shown for uid, shown in _bearers(db, rooms, wrong).items() if uid not in skip}
    everyone = found
    if len(found) > 1:
        found = {uid: shown for uid, shown in found.items() if _known_as(db, uid, right)} or found
    if len(found) != 1:
        if found:
            return 'ambiguous', len(found)
        return ('swapped' if _bearers(db, rooms, right).keys() - set(skip) else 'unknown'), ''
    (uid, shown), = found.items()
    if more:
        return add(db, uid, right, source='owner' if repair else 'chat', use=False)[0], ''
    _fix_table(db)
    if not repair and db.execute("SELECT 1 FROM name_fixes WHERE uid=? AND key=? AND call=''",
                                 (uid, _alias_key(right))).fetchone():
        return 'blocked', ''
    # A note may mean somebody else who is shown under the same name in that room.
    others = set().union(*(rooms for who, rooms in everyone.items() if who != uid))
    changed = sum(_repair_notes(db, room, uid, wrong.strip(), right) for room in sorted(shown - others)) if repair else 0
    db.execute('DELETE FROM name_fixes WHERE uid=? AND key IN (?,?)', (uid, _alias_key(right), _alias_key(wrong)))
    db.execute('INSERT INTO name_fixes VALUES(?,?,?,?,?,?)', (uid, _alias_key(wrong), wrong.strip(), right,
               about, int(time.time())))
    return 'ok', changed


MIXED_UP = re.compile('[记认叫搞弄][错混]|[记搞弄]反|不[是叫].*[，, ]?(?:是|叫)|(?:不是|不叫).*本[人身]|别叫|改叫|记忆|称呼')


NAMING = re.compile('[认叫][错混]|[记搞弄]反|别叫|改叫|叫我|我叫|也叫|昵称|外号|绰号|小名|本名|是同一个人')


def hint(text, *, owner=True, known=()):
    """Told only while somebody may be correcting a name. For a member the loose wording also needs a name in it."""
    text = text or ''
    if not (NAMING.search(text) or MIXED_UP.search(text) and (owner or any(n and n in text for n in known))):
        return ''
    return ((f'{owner_info.name}要是在说' if owner else '他要是认真在说') +
            '你认错了人、叫错了名字，或者谁还有别的叫法，就把谁该叫什么、弄混的那个名字其实是谁写进 need，当场就能改。'
            + ('' if owner else '随口起的外号、逗你玩的不用改。') + '没改之前别说改好了。')


def notes(db, text, room=None) -> list:
    """Who a corrected name really is, for a prompt whose transcript mentions either name."""
    text, result, fixed = _alias_key(text), [], fixes(db)
    for uid, wrong, about in _fix_rows(db, 'uid,wrong,about'):
        right = fixed[uid][1] or next((c for r in ([room] if room else _rooms(db, uid)) if (c := call(db, r, uid))), '')
        if room and not db.execute('SELECT 1 FROM handles WHERE room=? AND user=?', (room, uid)).fetchone():
            continue
        if about and right and (_alias_key(wrong) in text or _alias_key(right) in text):
            result.append(f'{wrong}：{about}，跟{right}不是同一个人')
    return result[:3]
