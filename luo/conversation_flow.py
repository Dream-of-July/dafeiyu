"""Fold only already-admitted short continuations. No extra timer or sender."""
from itertools import islice
import re

from . import qq, turns

# Explicit addressing or a likely new addressee ends the continuation.
_ADDRESS = re.compile(r'[@＠]|\[CQ:|^(?:[一-龥A-Za-z0-9_]{1,10}[，、,:：\s]|(?:小|老|阿)[一-龥]{1,2}你|[一-龥]{2,3}你(?:几时|什么时|几点|明天|在哪|来不来))')


def _short(db, cfg, raw, first, now, *, waiting=False):
    body = raw.get('message')
    if isinstance(body, str):
        if len(body) > 512:
            return
        body = list(islice(qq._cq(body), 9))
    if not isinstance(body, list) or not 1 <= len(body) <= 8:
        return
    targets = set()
    for part in body:
        if not isinstance(part, dict) or not isinstance(part.get('data'), dict):
            return
        kind, data = part.get('type'), part['data']
        if kind == 'text':
            text = data.get('text')
            if not isinstance(text, str) or len(text) > 80 or '\n' in text or '\r' in text:
                return
        elif (first or waiting) and kind in ('at', 'reply') and kind not in targets:
            targets.add(kind)
            if kind == 'at' and str(data.get('qq')) != cfg.bot:
                return
            if kind == 'reply' and not qq._id(data.get('id')):
                return
            if kind == 'reply' and not db.execute(
                    "SELECT 1 FROM lines WHERE room=? AND mid=? AND side='self' AND ts<=?",
                    (raw['group_id'], str(data.get('id')), now)).fetchone():
                return
        else:
            return
    try:
        m = qq.parse(raw, cfg.bot, db)
    except (ValueError, TypeError, RecursionError):
        return
    text = m['direct_text'].strip()
    named = turns.called(text, cfg.name)
    visible = re.sub(r'^[＠@]' + re.escape(cfg.name), '', text) if first or waiting else text
    stop = turns.stop_request if waiting else turns.stopping
    if (m['missing'] or len(text) > 80 or stop(text, cfg.name)
            or re.search(r'[@＠]|\[CQ:', visible, re.I)):
        return
    if waiting:
        if not named and not targets and (not text or _ADDRESS.search(text)):
            return
    elif (first and not targets and not named) or (not first and (
            not turns.norm(text) or named or _ADDRESS.search(text))):
        return
    return m


def _prefix(live, db, engine, head, now):
    cfg = engine.cfg
    room = head.key[0]
    waiting = engine.controls.get('writer',True)
    with live._cv:
        pending = tuple(islice(live._queues.get(room, ()), None if waiting else 3))
    start = head.event.get('time')
    if not pending or type(start) is not int or head.history or head.share or head.cancel or (waiting and head.event.get('_notice')):
        return []
    first = _short(db, cfg, head.event, True, now, waiting=waiting)
    if not first:
        return []
    rows = [first]
    last_t, last_q = start, head.queued
    seen = {head.key}
    for job in pending:
        raw = job.event
        stamp = raw.get('time')
        if (job.history or job.share or job.cancel or job.key in seen or job.key[0] != room
                or job.epoch != head.epoch or job.wire is not head.wire or job.generation != head.generation
                or raw.get('user_id') != first['user'] or type(stamp) is not int
                or stamp < last_t or job.queued < last_q
                or (not waiting and (stamp > start+8 or job.queued > head.queued+8))
                or (waiting and raw.get('_notice'))
                or live._blocked(job) or db.execute(
                    'SELECT 1 FROM lines WHERE room=? AND mid=? UNION ALL '
                    'SELECT 1 FROM live_turns WHERE room=? AND mid=? LIMIT 1', job.key+job.key).fetchone()):
            break
        follow = _short(db, cfg, raw, False, now, waiting=waiting)
        if not follow:
            break
        rows.append(follow)
        seen.add(job.key)
        last_t, last_q = stamp, job.queued
    return rows if len(rows) > 1 else []


def _live_result(result):
    # Live's fixed reason list treats any new code as a model failure. The
    # precise reason remains on the input line and in the engine's lookup log.
    if result.get('reason') == 'burst_peer':
        return dict(result,reason='pass')
    return result


def hear(live, db, job, engine, now):
    if not hasattr(engine, '_hear') or not hasattr(engine, 'cfg'):
        return engine.hear(job.event, now)
    rows = _prefix(live, db, engine, job, now)
    if live._blocked(job):
        return dict(status='silent', reason='interrupted')
    if not rows:
        return _live_result(engine.hear(job.event, now))
    merged = dict(rows[0])
    if engine.controls.get('writer',True):
        # Keep the queue head as the receipt key. Earlier lines are context only.
        merged.update(text=rows[-1]['text'],direct_text=rows[-1]['direct_text'])
        for key in ('mentions','reply_to'):
            merged[key] = next((row[key] for row in reversed(rows) if row[key]),merged[key])
    else:
        for key in ('text', 'direct_text'):
            merged[key] = '\n'.join(row[key] for row in rows)
    # The queue is untouched. A committed tail will subsequently hit the
    # ordinary lines dedup check. On rollback it is still queued, in order.
    with db:
        for row in rows[1:]:
            db.execute("""INSERT INTO live_turns(room,mid,ts,status,reason,done)
                          VALUES(?,?,?,'silent','grouped',?)""", (row['room'], row['id'], now, now))
        return _live_result(engine._hear(job.event, now, False, parsed=merged, flow=rows))
