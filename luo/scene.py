"""Build the local, chronological transcript for one room."""

import json
import re
import unicodedata
from dataclasses import dataclass, replace
from hashlib import sha256
from itertools import count, pairwise

from . import character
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
    # Preserve resolved identities even when fitting drops a numbered reference.
    at_codes: tuple = ()
    quote_source: tuple = ()


@dataclass(frozen=True)
class Scene:
    room: str
    lines: tuple[Line, ...]
    text: str
    names: dict
    images: tuple
    last_self: Line | None
    settled: tuple[str, ...] = ()
    recent: str = ''
    deferred: tuple[int, ...] = ()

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


# Clearing a person leaves the room log intact. Apply the same cutoff to
# external quote lookups, including those resolved through the legacy timeline.
_VISIBLE = """ AND NOT EXISTS (SELECT 1 FROM withdrawn w WHERE w.room=l.room AND w.mid=l.mid)
    AND NOT EXISTS (SELECT 1 FROM handles h JOIN person_cutoff c ON h.user=c.uid
        WHERE h.room=l.room AND h.id=CAST(substr(l.speaker,2) AS INTEGER)
        AND 'p'||h.id=l.speaker AND l.ts<=c.ts)"""
_VISIBLE_WINDOW = _WINDOW.replace(' ORDER BY', _VISIBLE + ' ORDER BY')
_BLOCK = 8


_UNREAD = re.compile(r'\[图片未读取\](?:（[^）]{0,40}）)?')
_VIDEO = re.compile(r'\[视频：(?:图[A-D]){1,3}\]')


def body_digest(body):
    # Only attachment placeholders vary. Keep the complete original prose,
    # including text beyond either display limit and explicit sticker labels.
    body = _IMAGE.sub('[图]', _UNREAD.sub('[图]', body))
    return sha256(_VIDEO.sub('[视频]', body).encode()).digest()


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
    text = _VIDEO.sub('[视频]', text)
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


def quote_start(text):
    """The start of a quoted message. A video cut off by the length still shows that it is there."""
    left = text.count('[视频]') - text[:24].count('[视频]')
    return text[:24] + '[视频]' * min(left, 4)


def _window(db, room, now, limit, floor, window, withdrawn, through=None):
    fields = ('seq', 'mid', 'speaker', 'ts', 'body', 'linked', 'reply_to', 'at', 'kind')
    fresh = []
    if limit <= 0:
        return fresh
    cursor = db.execute(_VISIBLE_WINDOW, (room, now-window, now))
    try:
        for row in cursor:
            if not withdrawn(row[1]):
                fresh.append(dict(zip(fields, row)))
                if len(fresh) == 1000 or (len(fresh) >= limit and (through is None or through(fresh[-1]))):
                    break
    finally:
        cursor.close()
    needed = min(floor, limit) - len(fresh)
    if needed > 0 and window < 86400:
        sql = _VISIBLE_WINDOW.replace('BETWEEN ? AND ?', '>= ? AND l.ts < ?')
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


def _live_window(db, room, now, limit, floor, window, withdrawn, windows, seen_seq, unlisted):
    # Store only sequence numbers. Resume at the same position even when many
    # messages have the same timestamp, or the first one has been withdrawn.
    start = windows.get(room)
    anchor = db.execute('SELECT ts,seq FROM lines WHERE room=? AND seq=?',
                        (room, start)).fetchone() if start is not None else None
    span = max(window, now-anchor[0]) if anchor else window

    # Arrival order can differ from transcript order, especially after catch-up.
    scan_after = min(seen_seq, min(unlisted)-1) if unlisted else seen_seq
    unread_start = db.execute("""SELECT ts,seq FROM lines l WHERE room=? AND ts BETWEEN ? AND ?
        AND seq>? AND kind<>'history'""" + _VISIBLE + ' ORDER BY ts,seq LIMIT 1',
        (room, now-window, now, scan_after)).fetchone()

    def reached_start(row):
        position = row['ts'], row['seq']
        return (not unread_start or position <= unread_start) and (not anchor or position <= anchor)

    rows = _window(db, room, now, limit, floor, span, withdrawn, reached_start)
    if not rows:
        windows.pop(room, None)
        return []
    # The usual time window (including its floor) is the minimum to keep.
    ordinary = next((i for i, r in enumerate(rows) if r['ts'] >= now-window), len(rows))
    if window < 86400:
        ordinary = min(ordinary, max(0, len(rows)-floor))
        while ordinary < len(rows) and rows[ordinary]['ts'] < now-86400:
            ordinary += 1
    first = max(ordinary, len(rows)-limit)
    if anchor:
        held = next((i for i,r in enumerate(rows) if (r['ts'], r['seq']) >= anchor), len(rows))
        # Only a pause she has not looked past yet releases the start. The older
        # lines kept for context after a quiet spell are often hours apart, and
        # would otherwise move it with every new message.
        idle = (any(b['ts']-a['ts'] > window and (b['seq'] > seen_seq or b['seq'] in unlisted)
                    for a,b in pairwise(rows[held:])) or now-rows[-1]['ts'] > window)
        if not idle and held < len(rows):
            # A character cut can leave fewer than 45 lines. Do not refill
            # behind it, except for history newly fetched during catch-up.
            first = min(first, held) if any(r['kind'] == 'history' for r in rows[first:held]) else held
    unread = next((i for i,r in enumerate(rows) if i >= ordinary and (r['seq'] > seen_seq or r['seq'] in unlisted)
                   and r['kind'] != 'history'), len(rows))
    return rows[min(first, unread):]


def _include(db, room, rows, now, mids, withdrawn, trigger=''):
    # A delayed turn can still need a message outside the held window. The one she is about to
    # answer stays even when its sender was cleared while it waited.
    missing = mids - {r['mid'] for r in rows}
    if missing:
        for query, wanted in ((_VISIBLE_WINDOW, missing-{trigger}), (_WINDOW, missing&{trigger})):
            if wanted:
                slots = ','.join('?' for _ in wanted)
                sql = query.replace('l.ts BETWEEN ? AND ?', f'l.ts<=? AND l.mid IN ({slots})')
                rows.extend(r for r in memory.rows(db, sql, room, now, *wanted)
                            if not memory.withdrawn(db, room, r['mid']) and not withdrawn(r['mid']))
        rows.sort(key=lambda r: (r['ts'], r['seq']))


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
        sql = 'SELECT mid,speaker,body FROM lines l WHERE room=? AND ts<=?' + _VISIBLE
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


def _numbers(rows, prior=None):
    # A room's sequence numbers can skip by 1000 across intervening rooms.
    fixed = {}
    if prior:
        fixed = {mid: stamp.line.n for mid, stamp in (*prior.stamps.items(), *prior.gone.items())}
        # If the three-digit namespace is exhausted, let prepare rebuild.
        if len(fixed.keys() | {r['mid'] for r in rows}) > 1000:
            fixed = {}
    reserved = {row['seq'] % 1000 for row in rows if row['mid'] not in fixed} | set(fixed.values())
    unused = iter(n for n in range(1000) if n not in reserved)
    numbers, used = {}, set(fixed.values())
    for row in reversed(rows):
        n = row['seq'] % 1000
        mid = row['mid']
        if mid in fixed:
            numbers[mid] = fixed[mid]
        else:
            numbers[mid] = next(unused) if n in used else n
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


def _render_rows(lines, zone):
    previous = None
    boundary = None
    away = [i for i, line in enumerate(lines) if line.away]
    back = away[-1] if away else -1
    if any(not line.new for line in lines):
        boundary = next((i for i, line in enumerate(lines) if line.new and i > back), None)
    for i, line in enumerate(lines):
        output = []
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
        yield '\n'.join(output)


def _render(lines, zone=localtime.DEFAULT):
    return '\n'.join(_render_rows(lines, zone))


def _recent_start(lines, trigger, protected):
    quoted = next((line.quote_mid for line in lines if line.mid == trigger), '')
    return next((i for i, line in enumerate(lines) if i >= len(lines)-12 or line.new
                 or line.mid in protected or line.mid in (trigger, quoted)), len(lines))


def _trim_blocks(lines, rendered, stop, limit, chars):
    size = sum(map(len, rendered)) + len(lines)-1
    if len(lines) < max(90, limit) and size < max(8400, chars):
        return 0
    # Tomorrow's 160-character lines can be much shorter than today's last
    # three. Keep enough context even after those and the unread marker shrink.
    size -= sum(max(0, len(line.text)-160) for line in lines)
    size -= len(_NEW)+1 if any(line.new for line in lines) else 0
    cut = 0
    while cut+_BLOCK <= stop:
        rest = size - sum(len(s)+1 for s in rendered[cut:cut+_BLOCK])
        if len(lines)-cut-_BLOCK < limit and rest < chars:
            break
        cut += _BLOCK
        size = rest
    return cut


def _partition(rows, stop):
    # Render in one pass so day, gap, away and unread markers stay on the
    # correct side of a block boundary, including after media relabelling.
    stop = stop // _BLOCK * _BLOCK
    settled = tuple('\n'.join(rows[i:i+_BLOCK]) for i in range(0, stop, _BLOCK))
    return dict(text='\n'.join(rows), settled=settled, recent='\n'.join(rows[stop:]))


def fit(view, budget, zone, trigger='', whole=()):
    """Fit an oversized transcript only. Keep numbers and attached media stable."""
    lines = list(view.lines)
    quote = next((x.quote_mid for x in lines if x.mid == trigger), '')
    pinned = {trigger, quote, *whole}
    media = re.compile(r'\[图[A-D]\]|\[视频：(?:图[A-D]){1,3}\]')
    candidates = [i for i,x in enumerate(lines)
                  if x.mid not in pinned and not media.search(x.text + x.reply_hint)]
    omitted = set()

    def notice():
        n = len(view.deferred) + len(omitted)
        return f'前面还有 {n} 条没列出\n' if n else ''

    def render():
        kept = tuple(replace(x,reply=None,quote_mid='') if x.reply in omitted else x
                     for x in lines if x.n not in omitted)
        text = notice() + _render(kept,zone)
        return replace(view,lines=kept,text=text,settled=(),recent=text,
                       last_self=next((x for x in reversed(kept) if x.who=='self'),None))

    # Give the most recent context the same preference as the ordinary window.
    size = len(view.text.encode()) + len(notice().encode())
    for recent in (False, True):
        group = [i for i in candidates if (i >= len(lines)-12) == recent]
        for i in group:
            if size <= budget:
                break
            line = lines[i]
            short = _short(line.text,24)
            size -= len(line.text.encode()) - len(short.encode())
            lines[i] = replace(line,text=short)
        if size <= budget:
            return render()
        # Drop already read context before unread lines. Recompute markers and
        # quote links at the cut, including the bytes of the omission notice.
        for i in sorted(group,key=lambda i: lines[i].new):
            line = lines[i]
            omitted.add(line.n)
            size -= len(_render([line],zone).encode())+1
            if size <= budget:
                result = render()
                size = len(result.text.encode())
                if size <= budget:
                    return result
        size = len(render().text.encode())
    return render()


def build(db, room, now, *, bot, name=None, seen_seq=0, timeline=None,
          limit=45, floor=15, window=2400, chars=4200, image_mids=(), owner='', zone=localtime.DEFAULT, trigger='', whole=(),
          windows=None, unlisted=(), prior=None) -> Scene:
    if name is None: name = character.name
    def withdrawn(mid):
        return timeline is not None and timeline.withdrawn(room, None, mid)

    live = windows is not None
    rows = (_live_window(db, room, now, limit, floor, window, withdrawn, windows, seen_seq, unlisted)
            if live else _window(db, room, now, min(limit, 1000), floor, window, withdrawn))
    image_mids = set(image_mids)
    protected = image_mids.union(whole)
    deferred = set()
    if live:
        ordinary = {r['seq'] for r in rows}
        wanted = protected | ({trigger} if trigger else set())
        if len(rows) == 1000:
            # Line numbers are limited to three digits. Track older unread IDs
            # without loading their bodies, then reuse slots from read context.
            older = [(seq,mid) for seq,mid in db.execute("""SELECT seq,mid FROM lines l
                WHERE room=? AND ts BETWEEN ? AND ? AND (ts,seq)<(?,?)
                AND side='human' AND kind<>'history'""" + _VISIBLE + ' ORDER BY ts DESC,seq DESC',
                (room,now-window,now,rows[0]['ts'],rows[0]['seq']))
                if (seq > seen_seq or seq in unlisted) and not withdrawn(mid)]
            deferred.update(seq for seq,_ in older)
            spare = sum(r['seq'] <= seen_seq and r['seq'] not in unlisted or r['kind']=='history'
                        for r in rows[:-12] if r['mid'] not in wanted)
            wanted.update(mid for _,mid in older[:spare])
        _include(db, room, rows, now, wanted, withdrawn, trigger)
    if not rows:
        return Scene(room, (), '', {}, (), None)
    targets = _links(db, room, rows, bot, timeline, now, withdrawn)
    if live and trigger in targets:
        quote = targets[trigger].get('reply_to')
        if quote in targets and 'seq' not in targets[quote]:
            _include(db, room, rows, now, {quote}, withdrawn)
            targets = _links(db, room, rows, bot, timeline, now, withdrawn)
    if len(rows) > 1000:  # All three-digit line numbers are taken.
        pinned = protected | {trigger, targets.get(trigger, {}).get('reply_to')}
        removable = sorted((r for r in rows[:-12] if r['mid'] not in pinned),
                           key=lambda r: r['kind'] != 'history' and (r['seq'] > seen_seq or r['seq'] in unlisted))
        drop = {r['seq'] for r in removable[:len(rows)-1000]}
        deferred.update(r['seq'] for r in rows if r['seq'] in drop and r['kind'] != 'history'
                        and (r['seq'] > seen_seq or r['seq'] in unlisted))
        rows = [r for r in rows if r['seq'] not in drop]
    deferred.difference_update(r['seq'] for r in rows)
    for row in rows:
        row['clean'] = _clean(_recovered(row['body']) if row['mid'] in image_mids else row['body'])
    mentioned = names.mentioned(db, room, '\n'.join(row['clean'] for row in rows))
    called = {row['mid']: [code for alias, code in mentioned.items()
                          if names._alias_key(alias) in names._alias_key(row['clean'])] for row in rows}
    numbers = _numbers(rows, prior)
    quotes = {mid: (mid, target['speaker'], body_digest(target['body']))
              for mid in {r['reply_to'] for r in rows} if (target := targets.get(mid))}
    while True:
        codes = []
        for row in rows:
            codes.extend((row['speaker'], *row['at_codes'], *called[row['mid']]))
            target = targets.get(row['reply_to'])
            if target:
                codes.append(target['speaker'])
        # Resolve collisions in first-seen order, including speakers that have
        # slid out. Still read current names, and expose only this scene's codes.
        previous = prior.identities if prior else ()
        table = names.table(db, room, [*previous, *codes], owner=owner, bot_name=name)
        labels = {code: table[code] for code in codes if code in table}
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
                quoted = quote_start(_IMAGE.sub('[图]', _clean(target['body'])))
                hint = f"{labels_with_roles[target['speaker']]}：{quoted}"
            lines.append(Line(numbers[mid], row['seq'], mid, who, labels_with_roles[who], row['ts'],
                              texts[mid], tuple(labels_with_roles[code] for code in row['at_codes']),
                              reply, hint, (row['seq'] > seen_seq or row['seq'] in unlisted) and row['kind'] != 'history',
                              reply_to if target else '', row['kind'] == 'history' and who != 'self',
                              row['at_codes'], quotes.get(reply_to, ())))
        if live:
            start = _recent_start(lines, trigger, protected)
            rendered = list(_render_rows(lines, zone))
            cut = _trim_blocks(lines, rendered, start, limit, chars)
            if cut:
                rows = rows[cut:]
                continue
            retained = next((line.seq for line in lines if line.seq in ordinary), None)
            if retained is not None:
                windows[room] = retained
            transcript = _partition(rendered, start)
        else:
            text = _render(lines, zone)
            if len(text) > chars and len(lines) > 12:
                # The oldest goes first, but not a chat she has just opened.
                rows.pop(next(i for i, row in enumerate(rows) if row['mid'] not in whole))
                continue
            transcript = dict(text=text, recent=text)
        last_self = next((line for line in reversed(lines) if line.who == 'self'), None)
        return Scene(room, tuple(lines), names=labels, images=images, last_self=last_self,
                     deferred=tuple(deferred), **transcript)
