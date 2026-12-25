"""Build the local, chronological transcript for one room."""

import json
import re
import unicodedata
from dataclasses import dataclass
from itertools import count

from . import localtime, memory, names
from .timeline import channel, key


@dataclass(frozen=True)
class Line:
    n: int
    seq: int
    mid: str
    who: str
    name: str
    ts: int
    text: str
    at: tuple
    reply: int | None
    reply_hint: str
    new: bool
    quote_mid: str = ''
    away: bool = False


@dataclass(frozen=True)
class Scene:
    room: str
    lines: tuple[Line, ...]
    text: str
    names: dict
    images: tuple
    last_self: Line | None

    def by_n(self, n) -> Line | None:
        return next((line for line in self.lines if line.n == n), None)


_NEW = '—— 下面是你没看过的 ——'
_AWAY = '—— 你有一阵不在，下面是回来后补看的，早就过去了。心里有数就行，别回头去接 ——'
_BACK = '—— 你回来了，从这里起是现在的 ——'
_BREAK = re.compile(r'\r\n|[\n\r\v\f\x85\u2028\u2029]')
_HEADER = re.compile(r'[#＃]\s*(?=[0-9]{1,3}\s+[0-9]{1,2}[:：][0-9]{2}(?![0-9]))')
_MARKER = re.compile(r'——\s*(?:下面是你没看过的|你有一阵不在[^—]{0,60}|你回来了，从这里起是现在的)\s*——|（(?:隔了\d+分钟|\d+月\d+日)）')
_IMAGE = re.compile(r'\[原图([1-9][0-9]{0,2})(?: · 商城表情 [^\]]*)?\]|\[图[A-D]\]')
_WINDOW = '''SELECT l.seq,l.mid,l.speaker,l.ts,l.body,k.mid AS linked,k.reply_to,k.at,l.kind
    FROM lines l LEFT JOIN line_links k USING(room,mid)
    WHERE l.room=? AND l.ts BETWEEN ? AND ? ORDER BY l.ts DESC,l.seq DESC'''


_UNREAD = re.compile(r'\[图片未读取\](?:（[^）]{0,40}）)?')
_PLACEHOLDERS = (
    (_UNREAD, '[图]'),
    (re.compile(r'\[QQ表情 · ([^\]\s]{1,12})\]'), r'[\1]'),
    (re.compile(r'\[转发未展开\]'), '[转发]'),
    (re.compile(r'\[Markdown\].*', re.S), '[机器人卡片]'),
    (re.compile(r'\[(?:卡片|分享) · (?:\[[^\]]{1,8}\])?([^\[\]]*?)(?: · [^\[\]]*)?\]'), r'[分享：\1]'),
)


def _clean(text):
    text = ''.join(c for c in _BREAK.sub(' ', text) if unicodedata.category(c)[0] != 'C' or '\U0001f000' <= c <= '\U0001faff').strip()
    for pattern, short in _PLACEHOLDERS:
        text = pattern.sub(short, text)
    text = re.sub(r'\[视频：(?:图[A-D]){1,3}\]', '[视频]', text)
    text = _HEADER.sub('＃ ', text)
    return _MARKER.sub(lambda m: '〔' + m[0].strip('—（） ') + '〕', text)


def _recovered(text):
    """Pictures fetched after the line had arrived take the places it kept for them."""
    if '[原图' in text:
        return text
    number = count(1)
    return _UNREAD.sub(lambda _: f'[原图{next(number)}]', text)


def _short(text, size):
    return text if len(text) <= size else text[:size-1] + '…'


def _window(db, room, now, limit, floor, window, withdrawn):
    fields = ('seq', 'mid', 'speaker', 'ts', 'body', 'linked', 'reply_to', 'at', 'kind')
    fresh = []
    if limit <= 0:
        return fresh
    cursor = db.execute(_WINDOW, (room, now-window, now))
    try:
        for row in cursor:
            if not withdrawn(row[1]):
                fresh.append(dict(zip(fields, row)))
                if len(fresh) == limit:
                    break
    finally:
        cursor.close()
    needed = min(floor, limit) - len(fresh)
    if needed > 0 and window < 86400:
        sql = _WINDOW.replace('BETWEEN ? AND ?', '>= ? AND l.ts < ?')
        cursor = db.execute(sql, (room, now-86400, now-window))
        try:
            for row in cursor:
                if not withdrawn(row[1]):
                    fresh.append(dict(zip(fields, row)))
                    needed -= 1
                    if needed == 0:
                        break
        finally:
            cursor.close()
    return fresh[::-1]


def _links(db, room, rows, bot, timeline, now, withdrawn):
    scope = channel(room, None)
    by_mid = {row['mid']: row for row in rows}
    refs = {key(scope, mid): mid for mid in by_mid}
    legacy = {}
    if timeline is not None and hasattr(timeline, 'rows'):
        with timeline.lock:
            legacy = {mid: tuple(timeline.rows.get(key(scope, mid), {}).get('parts', ()))
                      for mid, row in by_mid.items() if row['linked'] is None}
    legacy_users = {part.get('who') for parts in legacy.values() for part in parts if part['kind'] == 'at'}
    users = {bot: 'self', 'all': 'all'}
    hashed_users = {key(scope, uid): uid for uid in users}
    if legacy_users - hashed_users.keys():
        for uid, ident in db.execute('SELECT user,id FROM handles WHERE room=?', (room,)):
            users.setdefault(uid, f'p{ident}')
            hashed_users[key(scope, uid)] = uid

    missing = set()
    for row in rows:
        row['targets'] = json.loads(row['at']) if row['linked'] is not None else []
        for part in legacy.get(row['mid'], ()):
            if part['kind'] == 'reply':
                ref = part.get('ref')
                row['reply_to'] = refs.get(ref)
                row['reply_ref'] = ref
                if ref and ref not in refs:
                    missing.add(ref)
            elif part['kind'] == 'at' and part.get('who') in hashed_users:
                row['targets'].append(hashed_users[part['who']])

    external = {row['reply_to'] for row in rows if row['reply_to'] and row['reply_to'] not in by_mid}
    if external or missing:
        # Native links can use the room/mid index. Old timeline references contain
        # only hashes, so a scoped scan is needed when one points outside the window.
        sql = 'SELECT mid,speaker,body FROM lines WHERE room=? AND ts<=?'
        args = (room, now)
        if not missing:
            sql += ' AND mid IN (' + ','.join('?' for _ in external) + ')'
            args += tuple(external)
        cursor = db.execute(sql, args)
        try:
            for mid, speaker, body in cursor:
                ref = key(scope, mid) if missing else None
                if mid in external or ref in missing:
                    if not withdrawn(mid):
                        by_mid[mid] = dict(speaker=speaker, body=body)
                    if ref in missing:
                        refs[ref] = mid
                        missing.remove(ref)
                    external.discard(mid)
                    if not external and not missing:
                        break
        finally:
            cursor.close()

    unresolved = {uid for row in rows for uid in row['targets']} - users.keys()
    if unresolved:
        slots = ','.join('?' for _ in unresolved)
        for uid, ident in db.execute(f'SELECT user,id FROM handles WHERE room=? AND user IN ({slots})',
                                     (room, *unresolved)):
            users[uid] = f'p{ident}'
    for row in rows:
        if not row['reply_to']:
            row['reply_to'] = refs.get(row.get('reply_ref'))
        for uid in row['targets']:
            if uid not in users:
                users[uid] = memory.handle(db, room, uid)
        row['at_codes'] = tuple(dict.fromkeys(users[uid] for uid in row['targets']))
    return by_mid


def _numbers(rows):
    # A room's sequence numbers can skip by 1000 across intervening rooms.
    reserved = {row['seq'] % 1000 for row in rows}
    unused = iter(n for n in range(1000) if n not in reserved)
    numbers, used = {}, set()
    for row in reversed(rows):
        n = row['seq'] % 1000
        numbers[row['mid']] = next(unused) if n in used else n
        used.add(n)
    return numbers


def _texts(rows, image_mids, trigger='', whole=()):
    images, texts = [], {}
    ordered = list(enumerate(reversed(rows)))
    if trigger and (ask := next((row for row in rows if row['mid'] == trigger),None)):
        # Allocate preliminary labels in the same order as the three final media slots.
        ordered.sort(key=lambda pair: (pair[1]['mid'] not in whole, pair[1]['mid'] != trigger, pair[1]['mid'] != ask['reply_to'],
                                       pair[1]['speaker'] != ask['speaker']))
    for i, row in ordered:
        mid, max_chars = row['mid'], 600 if i < 3 else 160
        if mid in whole:  # a forwarded chat she opened
            max_chars = 1600
        labels = {}

        def image(match):
            if not match[1] or mid not in image_mids:
                return '[图]'
            idx = int(match[1])
            if idx not in labels and len(images) + len(labels) < 4:
                labels[idx] = chr(ord('A') + len(images) + len(labels))
            return f'[图{labels[idx]}]' if idx in labels else '[图]'

        text = _short(_IMAGE.sub(image, row['clean']), max_chars)
        texts[mid] = re.sub(r'\[图[A-D]?(?=…$)', '', text)
        images.extend((label, mid, idx) for idx, label in labels.items() if f'[图{label}]' in texts[mid])
    return texts, tuple(images)


def _render(lines, zone=localtime.DEFAULT):
    output, previous = [], None
    boundary = None
    away = [i for i, line in enumerate(lines) if line.away]
    back = away[-1] if away else -1
    if any(not line.new for line in lines):
        boundary = next((i for i, line in enumerate(lines) if line.new and i > back), None)
    for i, line in enumerate(lines):
        stamp = localtime.local(line.ts, zone)
        if previous is not None:
            if stamp.date() != localtime.day(previous, zone):
                output.append(f'（{stamp.month}月{stamp.day}日）')
            if line.ts - previous >= 600:
                output.append(f'（隔了{int((line.ts-previous)//60)}分钟）')
        if away and i == away[0]:
            output.append(_AWAY)
        elif away and i == back+1:
            output.append(_BACK)
        if i == boundary:
            output.append(_NEW)
        quote = f'（回#{line.reply}）' if line.reply is not None else ''
        if line.reply_hint:
            quote = f'（回「{line.reply_hint}」）'
        mentions = '（' + ' '.join('@'+name for name in line.at) + '）' if line.at else ''
        output.append(f'#{line.n} {stamp:%H:%M} {line.name}{quote}{mentions}：{line.text}')
        previous = line.ts
    return '\n'.join(output)


def build(db, room, now, *, bot, name='大肥鱼', seen_seq=0, timeline=None,
          limit=45, floor=15, window=2400, chars=4200, image_mids=(), owner='', zone=localtime.DEFAULT, trigger='', whole=()) -> Scene:
    def withdrawn(mid):
        return timeline is not None and timeline.withdrawn(room, None, mid)

    rows = _window(db, room, now, min(limit, 1000), floor, window, withdrawn)
    if not rows:
        return Scene(room, (), '', {}, (), None)
    targets = _links(db, room, rows, bot, timeline, now, withdrawn)
    image_mids = set(image_mids)
    for row in rows:
        row['clean'] = _clean(_recovered(row['body']) if row['mid'] in image_mids else row['body'])
    mentioned = names.mentioned(db, room, '\n'.join(row['clean'] for row in rows))
    called = {row['mid']: [code for alias, code in mentioned.items()
                          if names._alias_key(alias) in names._alias_key(row['clean'])] for row in rows}
    numbers = _numbers(rows)
    while True:
        codes = []
        for row in rows:
            codes.extend((row['speaker'], *row['at_codes'], *called[row['mid']]))
            target = targets.get(row['reply_to'])
            if target:
                codes.append(target['speaker'])
        labels = names.table(db, room, codes, owner=owner, bot_name=name)
        labels_with_roles = dict(labels, self='你', all='全体成员')
        texts, images = _texts(rows, image_mids, trigger, whole)
        visible = texts.keys()
        lines = []
        for row in rows:
            mid, who, reply_to = row['mid'], row['speaker'], row['reply_to']
            target = targets.get(reply_to)
            reply = numbers[reply_to] if reply_to in visible else None
            hint = ''
            if target and reply is None:
                quoted = _IMAGE.sub('[图]', _clean(target['body']))[:24]
                hint = f"{labels_with_roles[target['speaker']]}：{quoted}"
            lines.append(Line(numbers[mid], row['seq'], mid, who, labels_with_roles[who], row['ts'],
                              texts[mid], tuple(labels_with_roles[code] for code in row['at_codes']),
                              reply, hint, row['seq'] > seen_seq and row['kind'] != 'history',
                              reply_to if target else '', row['kind'] == 'history' and who != 'self'))
        text = _render(lines, zone)
        if len(text) <= chars or len(lines) <= 12:
            last_self = next((line for line in reversed(lines) if line.who == 'self'), None)
            return Scene(room, tuple(lines), text, labels, images, last_self)
        # The oldest goes first, but not a chat she has just opened.
        rows.pop(next(i for i, row in enumerate(rows) if row['mid'] not in whole))
