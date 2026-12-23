"""Replay a standalone, checkpointed chat.sqlite snapshot and print aggregate counts."""
import argparse
from collections import Counter, defaultdict
from contextlib import closing
from datetime import date, timedelta
from itertools import groupby
import json
from pathlib import Path
import random
import re
import sqlite3
import sys
from zoneinfo import ZoneInfo

# Also support direct execution without PYTHONPATH.
if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from luo import localtime
from luo.attention import Attention, Heard


_IMAGE = re.compile(r'\[(?:图[A-Z]\]|图片(?:未读取)?\]|原图[^\]]*\])', re.I)
_CARD = re.compile(r'\[(?:卡片|分享|应用卡片)')


def _day_start(day, zone=localtime.DEFAULT):
    return localtime.day_start(day, zone)


def replay(db, *, room=None, day=None, zone=localtime.DEFAULT):
    filters = ["l.side IN ('human','self')", 'l.ts IS NOT NULL']
    values = []
    start = end = None
    if room is not None:
        filters.append('l.room = ?')
        values.append(room)
    if day is not None:
        start = _day_start(day, zone)
        end = _day_start(day + timedelta(days=1), zone)
        filters.append('l.ts < ?')
        values.append(end)
    where = ' AND '.join(filters)
    rooms = [row[0] for row in db.execute(f'SELECT DISTINCT l.room FROM lines l WHERE {where} ORDER BY l.room',
                                         values)]
    policy = Attention(rooms, rng=random.Random(42), zone=zone)
    reasons, hours = Counter(), Counter()
    hour_reasons = defaultdict(Counter)

    has_links = db.execute("SELECT 1 FROM sqlite_master WHERE name='line_links' AND type='table'").fetchone()
    if has_links:
        metadata = "x.at, q.side, (SELECT bot FROM owner WHERE id=1)"
        joins = """LEFT JOIN line_links x ON (x.room,x.mid)=(l.room,l.mid)
                   LEFT JOIN lines q ON (q.room,q.mid)=(l.room,x.reply_to)"""
    else:
        metadata = 'NULL, NULL, NULL'
        joins = ''
    records = db.execute(f"""
        WITH replay_notes AS MATERIALIZED (SELECT room,mid,peer FROM notes)
        SELECT l.room,l.mid,l.seq,l.speaker,l.ts,l.body,l.side,l.kind,n.peer,{metadata}
        FROM lines l LEFT JOIN replay_notes n ON (n.room,n.mid)=(l.room,l.mid) AND l.side='self'
        {joins} WHERE {where} ORDER BY l.ts,l.seq
    """, values)

    def poll(at):
        for look in policy.due(at):
            if start is None or start <= at < end:
                hour = f'{localtime.local(at, zone).hour:02}'
                reasons[look.reason] += 1
                hours[hour] += 1
                hour_reasons[hour][look.reason] += 1
            # Historical self lines inform the policy independently. The
            # counterfactual look itself has no generated response.
            policy.looked(look.room, at, 'pass', look=look)

    def advance(until):
        at = policy.next_at()
        while at is not None and at < until:
            poll(at)
            at = policy.next_at()

    last_at = None
    for at, batch in groupby(records, key=lambda record: record[4]):
        advance(at)
        for name, mid, seq, who, _, body, side, kind, peer, mentions, reply_side, bot in batch:
            body = body or ''
            if side == 'self':
                policy.spoke(name, at, (peer,) if peer else (),
                             question=body.rstrip().endswith(('?', '？')),
                             unprompted=kind in ('join', 'share'))
                continue
            if kind == 'stop':
                policy.stop(name, who, at + 1800)
                continue
            targets = json.loads(mentions) if mentions else ()
            addressed = kind in ('direct', 'poke') or reply_side == 'self' or str(bot) in targets
            policy.heard(Heard(
                name, mid, seq, who, at, body, addressed=addressed,
                other_target=not addressed and (kind in ('other_target', 'other_name')
                                                  or bool(targets) or reply_side == 'human'),
                image=bool(_IMAGE.search(body)), card=bool(_CARD.search(body)),
                notice=kind if kind in ('poke', 'recall') else '',
                ignorable=kind in ('paused', 'command', 'bot'),
            ))
        poll(at)
        last_at = at

    if last_at is not None:
        # Let the final burst settle. Longer periods of silence require
        # observed coverage, or the end of an explicitly selected day.
        advance(end if end is not None else last_at + 40.01)
    return {'reasons': dict(reasons), 'hours': dict(hours),
            'hour_reasons': {hour: dict(counts) for hour, counts in hour_reasons.items()}}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('snapshot', type=Path)
    parser.add_argument('--room')
    parser.add_argument('--day', type=date.fromisoformat)
    parser.add_argument('--zone', default=localtime.DEFAULT)
    args = parser.parse_args()
    try:
        ZoneInfo(args.zone)
    except (KeyError, ValueError, OSError):
        parser.error(f'unknown time zone: {args.zone}')
    try:
        uri = args.snapshot.resolve().as_uri() + '?mode=ro&immutable=1'
        with closing(sqlite3.connect(uri, uri=True)) as db:
            db.execute('BEGIN')
            counts = replay(db, room=args.room, day=args.day, zone=args.zone)
    except (sqlite3.Error, OSError, ValueError, TypeError, OverflowError):
        print(json.dumps({'errors': 1}))
        return 1
    print(json.dumps(counts, sort_keys=True))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
