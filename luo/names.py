"""Room-local aliases and short display names for the transcript."""

import re
import time
import unicodedata as ud

from . import owner as owner_info


_URL = re.compile(r'(?i)(?:[a-z][a-z0-9+.-]*://|www\.)\S+|'
                  r'(?<![\w.-])(?:[a-z0-9-]+\.)+(?:com|org|net|cn|io|ai|edu|gov|app|dev|me|co|invalid|example|test|info|tv|xyz|top|cc|vip|club|site|shop|online)(?::\d+)?(?:[/\?#]\S*)?(?![\w.-])')
_ROLE_WORD = r'(?:system|assistant|user|developer|administrator|admin|moderator|owner|bot|root|self)'
_ROLE = re.compile(rf'^{_ROLE_WORD}(?:prompt|message|role|instructions?|admin|\d+)?$|^(?:你|全体成员)$|'
                   r'系统|助手|用户指令|管理员|群管理|群主|开发者|机器人|大肥鱼')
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


def role_word(text):
    compact = ''.join(c for c in text if c.isalnum())
    return (_ROLE.search(compact) or _ROLE_PREFIX.search(text)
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
    if (not short or short.replace(' ', '').isnumeric() or _ROLE.search(compact)
            or _ROLE_PREFIX.search(label.casefold())
            or _ROLE.search(short.replace(' ', '').casefold()) or _INSTRUCTION.search(compact)
            or (not owner and resembles_owner(label))):
        return ''
    return short


def _has_cards(db):
    return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='display_names'").fetchone()


def call(db, room, uid, *, owner='') -> str:
    preferred = db.execute('''SELECT preferred FROM aliases WHERE room=? AND uid=? AND preferred<>''
                              ORDER BY updated DESC,alias LIMIT 1''', (room, uid)).fetchone()
    if preferred:
        return clean(preferred[0], owner=bool(owner and uid == owner))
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
    for ident, uid, preferred, card in db.execute(f'''SELECT h.id,h.user,
          (SELECT preferred FROM aliases a WHERE a.room=h.room AND a.uid=h.user AND preferred<>''
           ORDER BY updated DESC,alias LIMIT 1), {'d.name' if cards else 'NULL'}
          FROM handles h {join} WHERE h.room=? AND h.id IN ({slots})''',
          (room, *(code[1:] for code in codes))):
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
    found = {}
    for alias, uid, ident in db.execute('''SELECT a.alias,a.uid,h.id FROM aliases a
            LEFT JOIN handles h ON h.room=a.room AND h.user=a.uid WHERE a.room=?''', (room,)):
        key = _alias_key(alias)
        if len(key) >= 2 and key in text and clean(alias):
            found.setdefault(key, {})[uid] = (alias, ident)
    return {alias: f'p{ident}' for matches in found.values() if len(matches) == 1
            for alias, ident in matches.values() if ident is not None}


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
