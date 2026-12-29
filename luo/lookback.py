"""The words of one day long ago: what is still on this Mac, or else asked from QQ again."""
from datetime import date, timedelta
from itertools import islice
import re
import sqlite3

from platforms import native
from . import cards, localtime, memory, qq, storage


RECORDED = 200  # from this many messages on, one day counts as recorded on this Mac


def parse_day(value, now, zone):
    """'2026-11-03', '11-03' or '2026-11' as a stretch of time. Without a year it is the latest one that has been."""
    found = re.fullmatch(r'(?:(\d{4})-)?(\d{1,2})(?:-(\d{1,2}))?', value.strip()) if type(value) is str else None
    if not found:
        raise ValueError('day')
    year, month, day = (int(x) if x else None for x in found.groups())
    if year is None and day is None:
        raise ValueError('day')
    today = localtime.day(now, zone)
    if year is None:
        year = today.year if (month, day) <= (today.month, today.day) else today.year-1
    first = date(year, month, day or 1)
    last = first+timedelta(days=1) if day else (first+timedelta(days=32)).replace(day=1)
    return first, last


def archive(path, bot):
    """The messages brought along from the old version. A closed file that nobody writes."""
    try:
        if (not native.private_path(path) or path.parent.is_symlink()
                or any(path.with_name(path.name+s).exists() for s in ('-wal', '-shm', '-journal'))):
            return None
        db = storage.connect(path.as_uri()+'?mode=ro&immutable=1', uri=True)
        db.execute('PRAGMA trusted_schema=OFF')
        db.execute('PRAGMA query_only=ON')
        if db.execute('SELECT bot FROM source LIMIT 2').fetchall() == [(bot,)]:
            return db
        db.close()
    except (OSError, sqlite3.Error, ValueError):
        pass
    return None


def stored(db, old, room, start, end, bot):
    """What is still on this Mac from one stretch of time, oldest first."""
    rows = {}
    if old:
        rows.update((str(mid), dict(mid=str(mid), uid=str(uid), ts=ts, body=body or '')) for mid, uid, ts, body in old.execute(
            'SELECT mid,uid,ts,body FROM archive WHERE room=? AND ts>=? AND ts<?', (room, start, end)))
    rows.update((mid, dict(mid=mid, uid=uid, ts=ts, body=body or '')) for mid, uid, ts, body in db.execute(
        """SELECT l.mid,CASE WHEN l.side='self' THEN ? ELSE h.user END,l.ts,l.body FROM lines l
           LEFT JOIN handles h ON h.id=CAST(substr(l.speaker,2) AS INTEGER)
               AND h.room=l.room AND l.speaker='p'||h.id
           WHERE l.room=? AND l.ts>=? AND l.ts<? ORDER BY l.ts,l.seq""", (bot, room, start, end)))
    return sorted((r for r in rows.values() if r['uid']), key=lambda r: r['ts'])


def _plain(message):
    parts = []
    if isinstance(message, str):
        message = list(islice(qq._cq(message), qq._MAX_SEGMENTS))
    for p in message if isinstance(message, list) else ():
        data = p.get('data') if isinstance(p, dict) and isinstance(p.get('data'), dict) else {}
        kind = p.get('type') if isinstance(p, dict) else ''
        if kind == 'text' and isinstance(data.get('text'), str):
            parts.append(data['text'])
        elif kind in ('image', 'video', 'record', 'forward'):
            parts.append(dict(image='[图片]', video='[视频]', record='[语音]', forward='[转发的聊天记录]')[kind])
    return ' '.join(''.join(parts).split())


def _marks(db, old, room, start, end):
    """Known messages to start from: one inside the stretch or the nearest, then some further off."""
    found = set()
    for source, table in ((db, 'lines'), (old, 'archive'), (db, 'diary_marks')):
        for days in (0, 2, 5, 10, 20) if source else ():
            for order, at in (('>=? ORDER BY ts', start+days*86400), ('<? ORDER BY ts DESC', start-days*86400)):
                found.update(source.execute(f'SELECT ts,mid FROM {table} WHERE room=? AND ts{order} LIMIT 1', (room, at)))
    return sorted(found, key=lambda m: (max(start-m[0], m[0]-end+1, 0), m[0]))


def from_qq(db, old, room, start, end, page, alive, pages=30):
    """Asks QQ for one stretch. ``page(mid, older)`` gives one page, oldest first. Returns the rows and whether that is all.

    QQ can neither search nor jump to a date, it only knows what came before or after a message.
    So it starts at the nearest message known here, and goes both ways from one in the middle.
    QQ forgets the numbers of very old messages. Then the next nearest is tried."""
    rows = {}

    def walk(mid, older):
        nonlocal pages
        mid = str(mid)
        while pages and alive():
            pages -= 1
            got = page(mid, older)
            rows.update((r['message_id'], r) for r in got if start <= r['time'] < end and r['group_id'] == room)
            edge = (got[0] if older else got[-1]) if got else None
            if edge is None or edge['message_id'] == mid:
                return False  # QQ has nothing further. It may have been cleared there.
            mid = edge['message_id']
            if edge['time'] < start if older else edge['time'] >= end:
                return True
        return False

    whole = False
    for ts, mid in _marks(db, old, room, start, end)[:3]:
        left, ways = pages, (True, False) if start <= ts < end else (ts >= end,)
        try:
            whole = all([walk(mid, older) for older in ways])
        except (OSError, ValueError):
            whole = False
        if rows or whole or left-pages > len(ways) or not alive():
            break
    return [dict(mid=r['message_id'], uid=r['user_id'], ts=r['time'], body=_plain(r['message']))
            for r in sorted(rows.values(), key=lambda r: (r['time'], r['order']))], whole


def allowed(db, room, rows, withdrawn=None):
    """Without what was recalled, and without what a person said before the owner cleared them."""
    cut = cards.cutoffs(db)
    return [r for r in rows if r['ts'] > cut.get(r['uid'], -1) and not memory.withdrawn(db, room, r['mid'])
            and not (withdrawn and withdrawn(r['mid']))]
