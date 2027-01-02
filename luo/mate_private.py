"""One private mate turn, on the inbox's existing single-consumer thread."""
from concurrent.futures import Future
from contextlib import closing
from dataclasses import dataclass, field, replace
from hashlib import sha256
import json
import queue
import random
import re
import threading
from types import SimpleNamespace

from . import character, fatigue, musing, other_ai
from . import storage, emoji_library, mate_live, owner as owner_info
from . import bili_card, cards, chat_style, extensions, limits, localtime, mate, mate_thread, model, names, onebot, pacing, preview_image, rhythm, scene, self_voice, selfupdate, timeline, turns, video, voice, voice_text
from . import private_inbox as base
from .quote import refuses_quote, request_quote

_QUERIES = threading.BoundedSemaphore(2)


def _drain(box, waiting):
    while True:
        try:
            waiting.append(box._q.get_nowait())
        except queue.Empty:
            return


def _due(first, last):
    fragment = len(last.text) <= 3 or last.text.endswith(('，', '、', '：', ',', ':', '…', '...'))
    delay = 2 if last.notice else 6 if fragment else 3
    return min(first.queued + 12, last.queued + delay)


def init(box):
    with box._sql, box.db:
        box.db.execute("""CREATE TABLE IF NOT EXISTS inbox_receipts(
            uid TEXT,mid TEXT,receipt TEXT,PRIMARY KEY(uid,receipt))""")
        box.db.execute('CREATE INDEX IF NOT EXISTS inbox_receipts_mid ON inbox_receipts(uid,mid)')
        # Apart, so that an older release can still insert its three receipt columns.
        box.db.execute("""CREATE TABLE IF NOT EXISTS inbox_receipt_times(
            uid TEXT,receipt TEXT,ts INTEGER,PRIMARY KEY(uid,receipt))""")
        box.db.execute("""DELETE FROM inbox_receipts AS r WHERE NOT EXISTS
            (SELECT 1 FROM inbox i WHERE i.uid=r.uid AND i.mid=r.mid AND i.ts>=?)""",
            (base._now()-14*86400,))
        box.db.execute('DELETE FROM inbox_receipt_times WHERE ts<?', (base._now()-14*86400,))
        box._receipts_ready = True
        box._receipts_pruned = base._now()


def _owe_video(box, j, need, tickets):
    with box._sql, box.db:
        if (getattr(j,'video_resume',()) or j.ts <= box._cutoff(j.uid) or box._recalled(j.uid, j.mid)
                or j.epoch != box._epoch[j.uid]):
            return
        box.db.execute("""CREATE TABLE IF NOT EXISTS inbox_video(
            uid TEXT,mid TEXT,stamp INTEGER,quoted TEXT,need TEXT,tickets TEXT,PRIMARY KEY(uid,mid))""")
        box.db.execute('''INSERT INTO inbox_video VALUES(?,?,?,?,?,?)
            ON CONFLICT(uid,mid) DO UPDATE SET tickets=excluded.tickets''',
                       (j.uid, j.mid, base._now(), j.quoted, need, json.dumps(tickets)))
        box.backlog.paid(j)
        box.video_epochs[j.uid,j.mid] = j.epoch
        box.video_waiting = True


def resume_videos(box):
    """The inbox thread claims the original line, with its existing bubble receipts."""
    from . import bili_text
    app, now = box.studio, base._now()
    wire = app.transport
    with box._sql, box._lock, box.db:
        rows = box.db.execute('''SELECT v.uid,v.mid,v.stamp,v.quoted,v.need,v.tickets,
            i.ts,i.text,i.answer,i.receipt,i.sent_at FROM inbox_video v LEFT JOIN inbox i USING(uid,mid)
            ORDER BY v.stamp''').fetchall()
        box.video_waiting = bool(rows)
        box.video_epochs = {(u,m):box.video_epochs.get((u,m),box._epoch.get(u)) for u,m,*_ in rows}
        for uid,mid,stamp,quoted,need,raw,ts,text,answer,receipt,sent in rows:
            if (not bili_text.enabled(app) or not app.controls.get('mate') or app.controls.get('lookup')!='adaptive'
                    or not box._accepting or not ts or ts<=box._cutoff(uid) or stamp+900<now
                    or box.video_epochs[uid,mid] != box._epoch.get(uid)
                    or uid not in box.contacts or box._key(uid) in box._refusals or not box.choices.allowed(uid)
                    or box._recalled(uid,mid) or box._recalled(uid,quoted) or getattr(app,'paused',False)
                    or box.db.execute('SELECT 1 FROM inbox_ai WHERE uid=? AND mid=?',(uid,mid)).fetchone()):
                box.db.execute('DELETE FROM inbox_video WHERE uid=? AND mid=?',(uid,mid))
                continue
            if not wire.connected or box._q.full() or any(peer==uid for peer,_ in box._pending):
                continue
            tickets = tuple(json.loads(raw))
            reason = bili_text.completed(app,tickets)
            if reason is None or fatigue.meter(app).blocked(now):
                continue
            packet = dict(message=[dict(type='text',data=dict(text=text or ' '.join(bili_text.links(tickets))))])
            j = box._job(packet,uid,mid,ts,box._epoch[uid],wire.generation,wire)
            j.packet,j.quoted,j.pace_plain = None,quoted,False
            j.recovery,j.need,j.ack = True,need,(answer,receipt,sent)
            j.video_resume,j.video_until,j.video_error = tickets,stamp+900,reason
            if not box._allowed(j) or not box._under_limit(uid):
                box.db.execute('DELETE FROM inbox_video WHERE uid=? AND mid=?',(uid,mid))
                continue
            box._pending.add((uid,mid))
            box._q.put_nowait(j)


def _receipts(box, uid, mid, db=None):
    with box._sql:
        return [r[0] for r in (db or box.db).execute(
            'SELECT receipt FROM inbox_receipts WHERE uid=? AND mid=? ORDER BY rowid', (uid, mid))]


def _bubbles(box, uid, mid, receipt, answer, db=None):
    return [bubble for _, *bubble in _placed(box, uid, mid, receipt, answer, db)]


def _placed(box, uid, mid, receipt, answer, db=None):
    # Each keeps its place in the reply when an earlier one is withdrawn.
    if not receipt or not answer:
        return []
    ids = _receipts(box, uid, mid, db)
    parts = answer.split('\n') if ids else [answer]
    return [(i, rid, text) for i, (rid, text) in enumerate(zip(ids or [receipt], parts), 1)
            if not box._recalled(uid, rid)]


def visible(box, uid, mid, receipt, answer, *, db=None):
    bubbles = _bubbles(box, uid, mid, receipt, answer, db)
    return (bubbles[0][0] if bubbles else receipt, '\n'.join(text for _, text in bubbles))


def quoted(box, j, matches):
    # Legacy rows have only inbox.receipt. Reject ambiguous incoming/outgoing ids.
    with box._sql:
        row = box.db.execute("""SELECT i.mid,i.receipt,i.answer FROM inbox_receipts r
            JOIN inbox i USING(uid,mid) LEFT JOIN inbox_receipt_times s USING(uid,receipt)
            WHERE r.uid=? AND r.receipt=? AND i.mid<>?
            AND i.ts BETWEEN ? AND ? AND coalesce(s.ts,i.sent_at)<=?""",
            (j.uid, j.quoted, j.mid, max(j.ts-14*86400, box._cutoff(j.uid)+1), j.ts, j.ts)).fetchone()
    if row is None:
        return matches
    mid, first, answer = row
    if any(m[0] == j.quoted or m[0] != mid for m in matches):
        return []
    bubble = dict(_bubbles(box, j.uid, mid, first, answer)).get(j.quoted)
    return [(mid, j.quoted, '', bubble)] if bubble else []


def _clean(text):
    return scene._IMAGE.sub('[图]', scene._clean(text)).replace('[图片]', '[图]')


def _middle(text, size):
    if len(text) <= size:
        return text
    marker = '……（中间省略）……'
    keep = size - len(marker)
    return text[:keep-keep//2] + marker + text[-(keep//2):]


def _links(box, uid, lines):
    log = getattr(box.studio, 'timeline', None)
    if not hasattr(log, 'rows'):
        return {}
    scope = timeline.channel(None, uid)
    refs = {timeline.key(scope, line.mid): line.mid for line in lines}
    with log.lock:
        return {mid: refs[part['ref']] for ref, mid in refs.items()
                for part in log.rows.get(ref, {}).get('parts', ())
                if part.get('kind') == 'reply' and part.get('ref') in refs}


@dataclass(frozen=True)
class _Stamp:
    line: scene.Line
    source: bytes
    shown: int = field(compare=False)
    clipped: bool = field(compare=False)


@dataclass(frozen=True)
class _View(scene.Scene):
    stamps: dict = field(default_factory=dict)
    high: int = 0
    held: bool = False


def _numbers(lines, previous):
    numbers = scene._numbers([vars(line) for line in lines])
    if previous:
        # A later row can have the same seq % 1000. Only the newcomer moves.
        fixed = {x.mid: previous[x.mid].line.n for x in lines
                 if x.mid in previous and previous[x.mid].line.seq == x.seq}
        used = set(fixed.values())
        reserved = used | set(numbers.values())
        free = (n for n in range(1000) if n not in reserved)
        for mid, n in numbers.items():
            if mid in fixed:
                numbers[mid] = fixed[mid]
            elif n in used:
                numbers[mid] = next(free)
    return numbers


def _scene(box, burst, name, pictures, now, zone=localtime.DEFAULT, opened=(), start=None, *, prior=None):
    uid = burst[-1].uid
    current = {j.mid: j for j in burst}
    with box._sql:
        cutoff = box._cutoff(uid)
        since = now-86400
        if start is not None:
            # A held window may straddle the ordinary 24-hour scan boundary.
            row = box.db.execute('SELECT ts FROM inbox WHERE uid=? AND rowid=?', (uid, start//8)).fetchone()
            if row:
                since = min(since, row[0])
        rows = box.db.execute("""SELECT rowid,mid,ts,text,answer,sent_at,receipt,status
            FROM inbox WHERE uid=? AND ts BETWEEN ? AND ? ORDER BY ts,rowid""",
            (uid, since, now+15)).fetchall()
        times = dict(box.db.execute('SELECT receipt,ts FROM inbox_receipt_times WHERE uid=? AND ts>=?', (uid, since)))
    lines, own, photos, sources = [], [], [], {}
    for seq, mid, ts, text, answer, sent, receipt, status in rows:
        job = current.get(mid)
        if ts <= cutoff and (not job or job.video or getattr(job,'voice',False) or getattr(job,'chat','')):
            continue
        if not mid.startswith(base.VISIT_PREFIX) and not box._recalled(uid, mid) and (job or status not in ('thinking','stopped','resumed')):
            body = _clean(voice_text.fill(job.text, job.heard, bool(getattr(job,'chat',''))) if getattr(job,'heard','') else job.text if job else text)
            labels = {}
            for i in pictures.get(mid, {}):
                label = chr(65+len(photos))
                photos.append((label, mid, i+1))
                labels[i] = f'[图{label}]'
            if job and job.images:
                body += ''.join(labels.get(i, '[图]')+mark for i, (_, _, mark) in enumerate(job.images))
            elif labels:
                # Recovered turns already have placeholders. Keep each label on
                # its own slot even when an earlier picture is missing.
                slots = body.split('[图]') if mid not in opened else [body]
                body = slots[0]+''.join(labels.pop(i, '[图]')+part for i, part in enumerate(slots[1:]))
                body += ''.join(labels.values())
            elif not job and voice_text.FORWARD.search(body):
                body = re.sub('（图[1-3]）', '（图片）', body)  # Its pictures were shown in that turn only.
            sources[seq*8] = text
            lines.append(scene.Line(0, seq*8, mid, 'p1', name, ts, body, (), None, '', bool(job)))
        for i, rid, bubble in _placed(box, uid, mid, receipt, answer):
            sources[seq*8+i] = bubble
            lines.append(scene.Line(0, seq*8+i, rid, 'self', '你', times.get(rid, sent), _clean(bubble), (), None, '', False))
            if sent >= now-7200 and len(bubble) > 4 and not re.fullmatch(r'[哈啊呵嘿嘻笑]+', turns.norm(bubble)):
                own.append(bubble)

    lines.sort(key=lambda line: (line.ts, line.seq))
    targets = {line.mid: line for line in lines}
    anchor = next((i for i, x in enumerate(lines) if x.seq == start), None)
    if anchor is None and prior:
        # The first line was withdrawn. The window still opens where it did.
        first = next((s.line for s in (*prior.stamps.values(), *prior.gone.values()) if s.line.seq == start), None)
        if first and box._recalled(uid, first.mid):
            anchor = next((i for i, x in enumerate(lines) if (x.ts, x.seq) > (first.ts, first.seq)), None)
    if anchor is not None and (len(lines)-anchor > 60 or any(
            x.new or prior and x.seq > prior.high for x in lines[:anchor])):
        anchor = None
    if anchor is None and since < now-86400:
        return _scene(box, burst, name, pictures, now, zone, opened, prior=prior)
    links = _links(box, uid, lines[-30:] if anchor is None else lines[anchor:])
    hints = {}
    for j in burst:
        if j.quoted:
            quote = box._quoted(j)
            if quote:
                j.used_quote = links[j.mid] = j.quoted
                hints[j.mid] = ('你' if quote['side']=='self' else name) + '：' + scene.quote_start(_clean(quote['text']))
    previous = prior.stamps if prior and anchor is not None else {}
    if anchor is not None:
        held = lines[anchor:]
        numbers = _numbers(held, previous)
        rendered = _render(held, numbers, links, targets, hints, opened, 3000, previous)
        text = scene._render(rendered, zone)
        if len(text) > 7000:
            return _scene(box, burst, name, pictures, now, zone, opened, prior=prior)
    else:
        rendered, text = _recent(lines, links, targets, hints, opened, zone)
    photos = tuple((tag, mid, idx) for tag, mid, idx in photos
                   if any(line.mid == mid and f'[图{tag}]' in line.text for line in rendered))
    last = next((line for line in reversed(rendered) if line.who=='self'), None)
    args = ('', tuple(rendered), text, {'p1': name}, photos, last)
    if prior is None:
        return scene.Scene(*args), own
    stamps = {}
    for x in rendered:
        # The stored body includes even the suffix beyond a display limit. Labels
        # and shortening are presentation details, not edits to that body.
        source = scene._IMAGE.sub('[图]', sources[x.seq]).replace('[图片]', '[图]')
        identity = replace(x, new=False, text='', reply_hint=mate_thread._plain(x.reply_hint))
        stamps[x.mid] = _Stamp(identity, sha256(source.encode()).digest(), len(x.text),
                               x.text != targets[x.mid].text)
    return _View(*args, stamps=stamps, high=max(sources, default=0), held=anchor is not None), own


def _render(lines, numbers, links, targets, hints, opened, size, previous=None):
    answering = {links.get(x.mid) for x in lines if x.new}
    rendered = []
    for i, line in enumerate(lines):
        target = links.get(line.mid)
        hint = ''
        if target and target not in numbers:
            old = targets.get(target)
            hint = f'{old.name}：{scene.quote_start(old.text)}' if old else hints.get(line.mid, '')
        most = 1600 if line.mid in opened and len(opened) < 2 else 1100 if line.mid in opened else 600 if i >= len(lines)-3 else 160
        if previous:
            old = previous.get(line.mid)
            if old:
                most = max(most, old.shown)
            if line.mid in opened or mate_thread._MEDIA.search(line.text) or (
                    old and old.clipped and line.mid in answering):
                most = len(line.text)
        rendered.append(replace(line, n=numbers[line.mid], reply=numbers.get(target),
                                reply_hint=hint, quote_mid=target or '',
                                text=_middle(line.text, size) if line.new else scene._short(line.text, most)))
    return rendered


def _recent(lines, links, targets, hints, opened, zone):
    lines = [line for line in lines[:-30] if line.new] + lines[-30:]
    while len(lines) > 30:
        lines.pop(next(i for i, line in enumerate(lines) if not line.new))
    numbers = scene._numbers([vars(line) for line in lines])
    size = 3000
    while True:
        rendered = _render(lines, numbers, links, targets, hints, opened, size)
        text = scene._render(rendered, zone)
        if len(text) <= 3500:
            break
        old = next((i for i, line in enumerate(lines) if not line.new and line.mid not in opened), None)
        if old is not None:
            numbers.pop(lines.pop(old).mid, None)
        else:
            # Share the remaining budget among long new lines, keeping short ones intact.
            lengths = sorted(len(line.text) for line in rendered if line.new)
            if not lengths:
                break
            budget = 3500 - len(text) + sum(lengths)
            tried = size
            for i, length in enumerate(lengths):
                size = budget // (len(lengths)-i)
                if length > size:
                    break
                budget -= length
            size = max(40, size)
            if size >= tried:  # Quotes alone can fill the page. Shortening the lines no longer helps.
                break
    return rendered, text


def _person(box, uid, name, relationship, now, shared=None):
    return _card(box, uid, name, relationship, now, shared)[0]


def _card(box, uid, name, relationship, now, shared):
    owner = uid == str(box.studio.july)
    if owner:
        relation = owner_info.verified() + relationship
    else:
        familiar = box._closeness(uid, now) or 0
        relation = '很熟' if familiar >= rhythm.CLOSE else '常聊' if familiar >= rhythm.KNOWN else ''
    prefs = box._preferences(uid)
    address = '要你叫他'+prefs['address'][0] if 'address' in prefs else ''
    if not address and shared:
        address = shared['ways']
    style = {'简短':'要你说短点', '不调侃':'别开他玩笑'}.get(prefs.get('style', ('',))[0], '')
    details = '，'.join(filter(None, (relation, address, style)))
    if shared:
        details = '；'.join(filter(None, (details, cards.impression(shared['into'], shared['notes']))))
    return (name+'：'+details if details else name,
            bool(relationship if owner else relation), address)


@dataclass(frozen=True)
class _Thread:
    start: int | None = None
    high: int = 0
    stamps: dict = field(default_factory=dict)
    gone: dict = field(default_factory=dict)  # sent, then withdrawn; stays where it was
    parts: tuple = ()
    system: str = ''
    zone: str = ''
    used: int = 0
    epoch: int = 0
    contact: object = None
    people: tuple = ()
    relation: bool = False
    address: str = ''
    notes: tuple = ()
    media: tuple = ()  # per part, as in a group thread

    @property
    def images(self):
        return [uri for batch in self.media for _, _, uri in batch]

    @property
    def payload(self):
        payload = model.TextPayload(''.join(self.parts), parts=self.parts, task='私聊')
        payload.image_counts = tuple(map(len, self.media))
        return payload

    def _delta(self, view, people, opened, fresh=(), extra='', added=(), refs=(), **tail):
        repeat = set(opened) | {mid for mid, _, _ in added}
        for x in view.lines:
            if x.new:
                for mid in (x.mid, x.quote_mid):
                    if mid in self.stamps and self.stamps[mid].clipped:
                        repeat.add(mid)
        rows = scene._render_rows(view.lines, self.zone)
        chat = '\n'.join(row for x, row in zip(view.lines, rows)
                         if x.mid not in self.stamps or x.mid in repeat)
        head = mate._sections(('你们的聊天', '（接着上面，这些是新的）\n'+chat if chat else ''),
                              ('', mate_thread.withdrawn_note(fresh)), ('', '\n'.join(refs)))
        end = mate.user(replace(view, text=''), private=True,
                        people=people if people != self.people else (),
                        extra=mate._sections(('', extra), ('', mate_thread._REMINDER)), **tail)
        return '\n\n'+mate._sections(('', head), ('', end))

    def prepare(self, view, system, now, *, zone, epoch, contact, people, notes=(), relation=False,
                address='', opened=(), images=(), recalled=lambda mid: False, cutoff=-1, reserve=0, **tail):
        gone = {**self.gone, **{mid: s for mid, s in self.stamps.items()
                                if mid not in view.stamps and recalled(mid)}}
        fresh = [s for mid, s in gone.items() if mid not in self.gone]
        # Withdrawing the first line leaves the window open at the same place.
        start = self.start if view.held else view.lines[0].seq if view.lines else None
        last = max(((s.line.ts, s.line.seq) for s in self.stamps.values()), default=None)
        restart = (not self.parts or not view.held
                   or any(s.line.ts <= cutoff for s in gone.values())
                   or self.system != system or self.zone != zone
                   or self.epoch != epoch or contact is None or self.contact is not contact
                   or now-self.used > 3300 or len(self.parts) >= 30
                   or self.relation and not relation or self.address and self.address != address
                   or not set(self.notes).issubset(notes)
                   or len(view.stamps) != len(view.lines)
                   or any(view.stamps.get(mid) != mate_thread._unlinked(old, gone)
                          for mid, old in self.stamps.items() if mid not in gone)
                   or last is not None and any(x.mid not in self.stamps and (x.ts, x.seq) < last
                                               for x in view.lines))
        current = mate_thread._media(view, images)
        added, refs = mate_thread.fresh_media(self.media, current, view.stamps)
        sent = self.images + [uri for _, _, uri in added]
        restart = restart or self.images and added and (len(sent) > 4 or sum(map(mate_thread._image_bytes, sent)) > 8*1024**2)
        if not restart:
            part = self._delta(view, people, opened, fresh, added=added, refs=refs, **tail)
            text = ''.join(self.parts)+part
            restart = len(text) > 11000 or len(system.encode())+len(model._with_note(text.encode(), sent))+reserve > 65536
        if restart:
            part, added = mate.user(view, private=True, people=people, **tail), current
        parts = () if restart else self.parts
        retained = () if restart else self.notes
        return _Thread(start=start, high=view.high, stamps=view.stamps, gone={} if restart else gone,
                       parts=parts+(part,), media=(() if restart else self.media)+(tuple(added),),
                       system=system, zone=zone, used=now, epoch=epoch, contact=contact,
                       people=people, relation=relation, address=address,
                       notes=tuple(dict.fromkeys((*retained, *notes))))


def _jobs(dev, uid, now, cutoff=-1):
    if dev is None:
        return
    try:
        snapshot = dev.snapshot(())
        jobs = snapshot['jobs']
        proposals = {p['job_id']: p['id'] for p in snapshot.get('patches', ()) if p.get('job_id')}
    except (AttributeError, OSError, KeyError, TypeError):
        return
    for job in reversed(jobs):
        origin = job.get('origin') or {}
        created = job.get('created_at', 0)
        if (origin.get('kind') != 'private' or str(origin.get('peer')) != uid or
                created <= cutoff or not now-7*86400 <= created <= now):
            continue
        state = job.get('state')
        label = {'queued':'排队中','running':'在写','published':'已上线','waiting_grant':f'等{owner_info.name}授权',
                 'cancelled':'已取消','done':'已结束','ready':f'写好了，等{owner_info.name}装'}.get(state)
        updates = getattr(dev, 'updates', None)
        if state == 'done' and updates and job.get('id') in proposals:
            try:
                patch = updates.status(proposals[job['id']]).get('state')
                label = f'等{owner_info.name}授权' if patch == 'waiting_owner' else selfupdate.label(patch) or label
            except (OSError, ValueError):
                pass
        if state == 'failed':
            reason = timeline.safe(job.get('summary'), 28)
            label = '没写成'+('：'+reason if reason else '')
        goal = timeline.safe(job.get('goal'), 24)
        if label and goal:
            yield goal+'：'+label


def _diary(box, first, now):
    with box._sql:
        cutoff = box._cutoff(first.uid)
        rows = box.db.execute("""SELECT i.mid,i.status,i.answer,i.ts,t.summary FROM inbox i
            LEFT JOIN inbox_tools t USING(uid,mid,ts) WHERE i.uid=? AND i.ts>? AND
            NOT EXISTS (SELECT 1 FROM inbox_ai a WHERE a.uid=i.uid AND a.mid=i.mid) AND
            (? OR i.rowid<(SELECT rowid FROM inbox WHERE uid=? AND mid=?)) ORDER BY i.ts DESC,i.rowid DESC""",
            (first.uid, cutoff, first.mid.startswith(base.VISIT_PREFIX), first.uid, first.mid)).fetchall()
    result, tool = [], ''
    previous = True
    for mid, status, answer, ts, summary in rows:
        if box._recalled(first.uid, mid):
            continue
        trace = json.loads(summary or '[]')
        if previous:
            previous = False
            reason = ''
            if '已应声，等待查询结果' in trace:
                result.append('刚才说去查，没查完')
            elif not answer and status != 'unknown':
                if status == 'skipped':
                    reason = '中途断了'
                elif status == 'limit' or '模型失败：budget' in trace:
                    reason = '额度用完了'
                elif '模型失败：asleep' in trace or '模型失败：sleep' in trace:
                    reason = '你在睡觉'
                elif status == 'failed' and any(s.startswith('模型失败：') for s in trace):
                    reason = '模型没连上'
            if reason:
                result.append('刚才那条没回上：'+reason)
        if now-3600 <= ts <= now:
            tool = next((s for s in trace if s.startswith('刚才用了')), '')
        if tool or ts < now-3600:
            break
    if tool:
        result.append(tool)
    for job in _jobs(getattr(box.studio, 'dev', None), first.uid, now, cutoff):
        result.append(job)
        if len(result) == 4:
            break
    return '\n'.join(result)


def _farewell(box, uid):
    """She learns before the last reply that today is nearly over, so she can say goodbye herself."""
    left = box._left(uid)
    limit = box.studio.settings.get('privatePerPersonDaily', base._LIMIT)
    if left is None or not 0 < left <= min(5, max(1, limit//4)):
        return ''
    if left == 1:
        return ('这是你今天能回对方的最后一次，下次要到明天。对方说的先接住，结尾一定留一句明天再聊之类的话；'
                '之前已经道过别也要再带一句，换个说法，短一点。别提次数和额度。')
    return (f'算上这次，你今天只能再回对方 {left} 次，然后要到明天。别等到突然没声：看聊到哪了，用你自己的口气找个合适的由头收尾，'
            '比如要去忙或者困了，说明天再来找对方，道个别。手头的话先答完再收。已经道过别就别重复，对方还在说就简短应一句。别提次数和额度。')


_MARKER = re.compile(r'【(?:你|这|在场的人|群聊|刚查到的|表情|现在|怎么|心里有数|输出)|下面是你没看过的|你有一阵不在，下面是|你回来了，从这里起|'
                     r'(?<![a-z0-9_])p\d+(?![a-z0-9_])|[#＃]\d+|\[图[A-Z]\]|<\s*/?\s*(?:analysis|reasoning|think)|\[CQ:|'
                     r'\bsk-[\w-]{10,}|\bBearer\s+\S+', re.I)
_QUESTION = re.compile(r'[?？]|怎么|什么|谁|哪|为啥|几时|几点|多少|能不能|有没有|是不是|[吗呢嘛][。！! ]*$')
_ERRORS = dict(**mate.ERRAND_ERRORS, forward=mate_live._ERRORS['forward'], keep=mate_live._ERRORS['keep'], had=mate_live._ERRORS['had'],
               sticker=mate_live._ERRORS['sticker'], unsaved=mate_live._ERRORS['unsaved'], note='刚才那句说了不该说的，换一句。', shape='请用约定的格式回答。', code='别写说话人代号。', marker='别写图片编号。',
               text='只写能直接发出去的文字。', long='短一点。', link='只发查到的一个链接。',
               repeat='这句你刚说过，换一句。', need='这次查不了，别说去查，按你知道的说。',
               unsupported='别编没试过的理由。', empty='直接告诉对方结果，没查到也说一声。')
_FACE = {'赞':'76','爱心':'66','笑哭':'182','吃瓜':'271','捂脸':'264','问号':'32',
         '流泪':'5','惊讶':'0','嘿哈':'129'}


class Turn:
    def __init__(self, box, jobs, waiting, *, opening=None):
        self.opening = opening
        self.delivered = False
        self.encounter = None
        self.final_visit = self.visit_epoch = None
        self.box, self.app = box, box.studio
        self.zone = self.app.settings.get('timezone', localtime.DEFAULT)
        self.jobs, self.waiting = jobs, waiting
        self.uid = jobs[0].uid
        self.place = 'private:'+self.uid
        self.saves = ()
        self.burst, self.sent, self.trace = [], [], []
        self.mused = musing.Trail()
        self.pictures = {}
        self.films = getattr(getattr(self.app,'timeline',None),'films',None)
        self.voices = getattr(getattr(self.app,'timeline',None),'voices',None)
        self.scope = timeline.channel(None,self.uid)
        self.used_films = {}
        self.video_until = 0
        self.listened = set()
        self.opened = set()  # forwarded chats she chose to read
        self.relay = ()  # what to pass on, and what it is called afterwards
        self.relayed = False
        self.earlier = {}  # pictures of those from earlier turns
        self.unsupported = False
        self.session = self.request = None
        self.refreshed = False
        self.lookup = None
        self.promising = None

    @property
    def last(self):
        return self.burst[-1]

    def _current(self):
        # Once she has gone to look something up, the wait no longer expires the answer.
        waited = self.lookup is not None
        return (self.app.controls.get('mate') and self.box._allowed(self.last, ignore_age=waited)
                and (not self.opening or self.opening.current() and (
                    not hasattr(self, 'prior') or self._same_thread()))
                and all(entry.sent > self.box._cutoff(self.uid) for entry in self.used_films.values())
                and all(not (j.video or getattr(j,'voice',False) or getattr(j,'chat','')) or j.ts > self.box._cutoff(self.uid) for j in self.burst)
                and all(not self.box._recalled(self.uid, getattr(j, 'used_quote', ''))
                        for j in self.burst[:-1]))

    def _allowed(self):
        return self._current() and self.box._under_limit(self.uid)

    def _saved_answer(self, mid, parts):
        if self.last.ts <= self.box._cutoff(self.uid):
            return ''
        ids = _receipts(self.box, self.uid, mid)
        return '\n'.join('' if self.box._recalled(self.uid, rid) else text for rid, text in zip(ids, parts))

    def _move(self, old, new, status):
        # Receipts belong to the last surviving message, even after an acknowledgement.
        box = self.box
        with box._sql, box.db:
            box.db.execute("""UPDATE inbox SET status=?,answer='',receipt=NULL,sent_at=0
                WHERE uid=? AND mid=?""", (status, self.uid, old.mid))
            if self.sent:
                box.db.execute("""UPDATE inbox SET status='sending',answer=?,receipt=?,sent_at=?
                    WHERE uid=? AND mid=?""", (self._saved_answer(old.mid, self.sent), self.first_id, self.sent_at, self.uid, new.mid))
                box.db.execute('UPDATE inbox_receipts SET mid=? WHERE uid=? AND mid=?',
                               (new.mid, self.uid, old.mid))
            elif status == 'skipped':
                box.db.execute("UPDATE inbox SET status='thinking' WHERE uid=? AND mid=?", (self.uid, new.mid))

    def _prune(self):
        remaining = [j for j in self.burst if not self.box._recalled(self.uid, j.mid)]
        if not remaining or len(remaining) == len(self.burst):
            return False  # The regular guard blocks an entirely withdrawn burst.
        if remaining[-1] is not self.last:
            self._move(self.last, remaining[-1], 'skipped')
        self.burst = remaining
        self.pictures = {j.mid: self.pictures[j.mid] for j in remaining if j.mid in self.pictures}
        return not self.sent

    def guard(self):
        if self.encounter and not self.sent:
            with other_ai.private(self.box) as db:
                if not self.encounter.allowed(db):
                    return False
        if not self._allowed():
            return False
        if self.lookup is not None:
            if self.app.controls.get('lookup','off') != self.lookup:
                return False
            check = getattr(self.session, 'allowed', None)
            if check and not check():
                return False
        return True

    def _add(self, jobs):
        box = self.box
        for j in jobs:
            if getattr(j,'defer',False):continue
            j.raw = getattr(j, 'packet', None)  # _admit hands it to the timeline and drops it
            rows = box._admit(j)
            if rows is None:
                if (not j.stop and box._key(j.uid) not in box._refusals
                        and (base._now()-j.ts > box._age() or base.time.monotonic()-j.queued > box._age())
                        and box._allowed(j, ignore_age=True)):
                    with box._sql, box._lock, box.db:
                        if not box._can_store(j) or j.ts <= box._cutoff(j.uid):
                            continue
                        if box.db.execute("""INSERT OR IGNORE INTO inbox(uid,mid,ts,text,status)
                                VALUES(?,?,?,?,'skipped')""", (j.uid,j.mid,j.ts,base._saved_text(j))).rowcount:
                            box._observe(j)
                        box._keep_person(j)
                continue
            if self.burst:
                self._move(self.last, j, 'silent')
            self.burst.append(j)
            j.rows = rows
            request = box._remember_pacing(j)
            if request is not None:
                self.request = request

    def _take_new(self, started):
        if self.opening or getattr(self.last, 'recovery', False):
            return False
        _drain(self.box, self.waiting)
        more = [j for j in self.waiting if j.uid == self.uid and j.epoch == self.last.epoch and not j.stop]
        if not more or more[0].queued < started:
            return False
        self.jobs.extend(more)
        self.waiting[:] = [j for j in self.waiting if j not in more]
        count = len(self.burst)
        self._add(more)
        return len(self.burst) > count

    def _images(self):
        # A question about an earlier picture holds that picture without having its own.
        jobs = [j for j in reversed(self.burst) if j.images or j.mid in self.pictures]
        jobs.sort(key=lambda j: (j is not self.last, j.mid != self.last.quoted))
        pictures = {}
        capacity = 3
        for j in jobs:
            if not capacity:
                break
            if j.mid in self.pictures:
                pictures[j.mid] = dict(list(self.pictures[j.mid].items())[:capacity])
                capacity -= len(pictures[j.mid])
                continue
            loaded = []
            result = self.box._pictures(j, j.rows, self.trace, loaded=loaded, capacity=capacity, remember=False)
            if result is None:
                return
            imgs = result[0]
            if imgs:
                pictures[j.mid] = dict(zip(loaded, imgs))
                capacity -= len(imgs)
        # What a message quotes, then what they sent in the last five minutes, as in groups.
        box, mids = self.box, [j.quoted for j in reversed(self.burst) if j.quoted]
        with box._sql:
            mids += [mid for mid, in box.db.execute(
                'SELECT DISTINCT mid FROM inbox_media WHERE uid=? AND ts>=? ORDER BY ts DESC',
                (self.uid, self.last.ts-300))]
        for mid in dict.fromkeys(mids):
            if capacity and mid not in {j.mid for j in self.burst}:
                kept = dict(list(box.stored(self.uid, mid).items())[:capacity])
                if kept:
                    pictures[mid] = kept
                    capacity -= len(kept)
        self.pictures = pictures

    def _hear(self):
        # Kept apart from j.text: spoken words are no typed request, quote or permission.
        news = False
        for j in self.burst:
            item = self.voices.get(self.scope,j.mid) if self.voices and (getattr(j,'voice',False) or getattr(j,'chat','')) else None
            if item and item.text and not getattr(j,'heard',''):
                j.heard, news = item.text, True
                j.images.extend((dict(url=uri),'','') for uri in item.pictures)
                self.pictures.pop(j.mid, None)  # Its own pictures are read again together with these.
        for mid in self.opened - self.earlier.keys() - {j.mid for j in self.burst}:
            item = self.voices.get(self.scope,mid)
            if item and item.pictures:
                self.earlier[mid], news = dict(enumerate(item.pictures)), True
        return news

    def _attached(self, view, images):
        # Letters include movie sheets. Only directly received photos may be kept.
        jobs = {j.mid:j for j in self.burst}
        result = {}
        for tag, mid, _ in view.images:
            j = jobs.get(mid)
            pos = ord(tag)-65
            line = next((x for x in view.lines if x.mid == mid), None)
            if (mid in self.opened or getattr(j,'chat','') or voice_text.FORWARD.search(j.text if j else line.text if line else '')
                    or not 0 <= pos < len(images)):
                continue
            result['图'+tag] = (getattr(j,'prior_mid','') or mid, images[pos])
            if line:
                result.setdefault(f'#{line.n}', result['图'+tag])
        return result

    def _parse(self, raw, view, own, sources, allow, question, retry, *, available=False, attached=()):
        if not allow and isinstance(raw, dict) and str(raw.get('need') or '').strip():
            return None, 'need'
        options = dict(stickers_on=available, attached=attached, sources=f'{sources} {self.rules}',
                       allow_need=allow, max_chars=limits.get(self.app.home, 'reply_chars'))
        reply, reason = mate.parse(raw, view, own=own, **options)
        if reply and not reply.say and not reply.need and own:
            original, _ = mate.parse(raw, view, **options)
            if original.say:
                if not (retry and question):
                    return None, 'repeat'
                reply = original
        if reply:
            if mate.leaks(reply, self.shared_notes, self.rules):
                return None, 'note'
            if mate.echo(reply, view):
                reply = replace(reply, quote=False)
            if any(_MARKER.search(s) for s in reply.say):
                return None, 'marker'
        return reply, reason

    def _fallback(self, facts, view, own, sources):
        if not facts.startswith('没查成：'):
            first = re.split(r'[。！？!?\n]|\.(?=\s|$)', facts, maxsplit=1)[0].strip()
            text = first[:limits.get(self.app.home, 'reply_chars')]
            reply, _ = self._parse(dict(say=[text]), view, own, sources, False, False, False)
            if reply and reply.say:
                return reply
        return mate.Reply(('没查成',), None, False, '', '', False, '', '', '')

    def _name(self):
        return (owner_info.name if self.uid == str(self.app.july) else
                names.clean((self.contact or {}).get('name')) or '对方')

    def _same_thread(self):
        return (self.box._private_threads.get(self.uid) is self.prior
                and self.box.contacts.get(self.uid) is self.contact and self.name == self._name()
                and self.box._epoch.get(self.uid) == self.last.epoch)

    def _scene(self, now):
        # An empty reservation also lets forget/withdraw invalidate a first
        # request while the model is running. Never store a pending prompt.
        with self.box._lock:
            self.prior = self.box._private_threads.setdefault(self.uid, _Thread())
            self.contact = self.box.contacts.get(self.uid)
            self.name = self._name()
        view, own = built = _scene(self.box, self.burst, self.name, self.pictures, now, self.zone,
                                   self.opened, self.prior.start, prior=self.prior)
        # A quoted picture from further back than this chat reaches goes with the line that quotes it.
        for j in self.burst:
            if (j.quoted in self.pictures and j.mid not in self.pictures
                    and j.quoted not in {x.mid for x in view.lines}):
                self.pictures[j.mid], j.prior_mid = self.pictures.pop(j.quoted), j.quoted
                return self._scene(now)
        return built

    def _publish(self, candidate, view):
        # IDs shared by both sides cannot be validated unambiguously next time.
        if not self.guard():
            return
        with self.box._sql, self.box._lock:
            if not self._same_thread():
                return
            if len(candidate.stamps) != len(view.lines) or self.last.ts <= self.box._cutoff(self.uid):
                self.box._private_threads.pop(self.uid, None)
            else:
                self.box._private_threads[self.uid] = candidate

    def _generate(self, facts='', sources=''):
        try:
            return (yield from self._attempts(facts, sources))
        finally:
            with self.box._lock:
                threads = self.box._private_threads
                if not self.opening and (self.uid not in self.box.contacts or (self.uid in threads and not threads[self.uid].parts)):
                    threads.pop(self.uid, None)

    def _attempts(self, facts, sources):
        extra = ''
        failures = 0
        while self.guard():
            self._hear()
            if not self.opening:
                self._images()
            self.pictures.update(self.earlier)
            now = base._now()
            view, own = self._scene(now)
            watched = self.films and video.pending(self.films,self.scope,video.relevant(view,self.last.mid)) or {}
            hearing = self.voices and video.pending(self.voices,self.scope,voice_text.unheard(view,self.last.mid)|self.opened) or {}
            if not watched and not hearing and self._hear():
                continue
            if watched or hearing:
                if not self.video_until or hearing.keys()-self.listened:
                    self.video_until = max(self.video_until,base.time.monotonic()+max(
                        video.wait_seconds() if watched else 0,voice_text.WAIT if hearing else 0))
                self.listened.update(hearing)
                burst = self.burst
                while (video.waiting(self.films,self.scope,watched) or
                       video.waiting(self.voices,self.scope,hearing)):
                    remaining = self.video_until-base.time.monotonic()
                    if remaining <= 0:
                        break
                    yield min(.1,remaining)
                    self._prune()
                    if not self.guard():
                        return
                self._prune()
                if not self.guard():
                    return
                if self.burst is not burst:
                    continue  # A recalled message may have held slots or hidden an earlier picture.
                if self._hear():
                    continue  # Its pictures take their slots first.
                now = base._now()
                view, own = self._scene(now)
            photos = [self.pictures[mid][idx-1] for _,mid,idx in view.images]
            view,images,used,unseen = video.attach(view,photos,self.films,self.scope,self.last.mid,self.zone,self.opened)
            self.used_films.update(used)
            if (all(j.display_only for j in self.burst) and not any(
                    j.mid in used or getattr(j,'heard','') or getattr(j,'voice',False) for j in self.burst)):
                self.unsupported = True
                return
            diary = _diary(self.box, self.burst[0], now)
            question = any(_QUESTION.search(j.text) for j in self.burst)
            required = getattr(self.opening,'report',False) or not self.opening and bool(facts)
            allow = (not getattr(self.opening,'errand',False) and self.lookup is None
                     and not facts and self.app.controls.get('lookup','off') != 'off')
            mixed = (names.hint('\n'.join(j.text for j in self.burst))
                     if allow and self.uid == str(self.app.july) else '')
            shared = self.box._shared(self.uid, now)
            person, relation, address = _card(self.box, self.uid, self.name, self.relationship, now, shared)
            album = getattr(self.app,'album',None)
            mode = self.app.controls.get('stickers','off')
            stickers_on = mode != 'off' and isinstance(album,emoji_library.Library)
            collect = self.app.controls.get('collect',False) and isinstance(album,emoji_library.Library)
            with self.box._sql:
                available = (stickers_on and extra != _ERRORS['sticker']
                             and album.available(self.box.db,self.place,now,mode))
            attached = self._attached(view,images)
            inputs = dict(clock=localtime.now_line(now, self.zone),
                why=(f"对方{self.last.text.strip('[]') or '戳了戳你'}。" if self.last.notice else
                     f'你刚才不在，对方 {localtime.local(self.last.ts,self.zone):%H:%M} 发来的，你现在才看到。'
                     if getattr(self.last,'recovery',False) or getattr(self.last,'rested',False)
                     else '对方刚发来最后几条。'),
                people=(person,
                        *([names.CHOOSING] if '也可以叫' in person else []),
                        *self.box._name_notes(self.uid, view.text)),
                diary=diary, facts=facts, extra='\n'.join(filter(None,(extra, _farewell(self.box, self.uid),
                    '这次没有表情包可发。' if stickers_on and not available else '', extensions.poke_hint(
                    extensions.poke_known(self.app, ''), extensions.mate_poke(self.app, '', self.last.text)),mixed,voice_text.hint(view,self.last.mid),
                    voice_text.chats(view,self.voices,self.scope,self.opened),video._MISSING if unseen else '',
                    video._MISSING_PHOTO if len(view.images)<len(photos) else ''))))
            if not self.opening and self.app.controls.get('visit', False):
                inputs['extra'] = '\n'.join(filter(None,(self.box.visits.errands.status(self.uid),inputs['extra'])))
            if self.opening:
                inputs['why'] = self.opening.prompt(now, self.zone)
                inputs['extra'] = mate._sections(('', inputs['extra']), ('', self.opening.extra))
            self.attached = tuple(images)
            self.view = view
            if not self.guard():
                return
            started = base.time.monotonic()
            error = ''
            try:
                visit_on = self.app.controls.get('visit', False)
                self.visit_epoch = self.box.visits.epoch if visit_on else None
                system = mate.system(character.name, self.persona, self.tastes, private=True, rules=self.rules,
                                     stickers_on=stickers_on, collect=collect, visit=visit_on,
                                     errand=self.app.controls.get('errand','owner'),watch=self.app.controls.get('watch',False),
                                     poke=extensions.poke_known(self.app, ''),
                                     grown=self_voice.current(self.app, self.persona))
                tail = mate.ai_tail(self.encounter,self.name) + self.energy.tail(self.name)
                if available and self._open_to_sticker():
                    tail += mate.sticker_tail(view.lines)
                candidate = self.prior.prepare(view, system, now, zone=self.zone, epoch=self.last.epoch,
                    reserve=len(tail.encode()),
                    contact=self.contact, notes=shared['notes'], relation=relation, address=address,
                    opened=self.opened, images=images, cutoff=self.box._cutoff(self.uid),
                    recalled=lambda mid: self.box._recalled(self.uid, mid), **inputs)
                self.shared_notes = candidate.notes
                with self.box._lock:
                    if not self._same_thread():
                        continue
                payload = candidate.payload if self.opening else mate.request(candidate,tail)
                if extra:
                    payload.kind = 'correction'
                elif facts:
                    payload.kind = 'after_lookup'
                elif self.refreshed or self.opened:
                    payload.kind = 'second_look'
                elif self.opening:
                    payload.kind = 'main'
                if self.opening:
                    raw = yield from _wait_for_model(self, system, payload, candidate.images, now)
                else:
                    if not self.guard():
                        return
                    raw = self.pool.generate(system, payload, candidate.images, now)
                    self.encounter.extract(raw)
                self.energy.extract(raw)
                self.mused.think(now, raw, view.names, len(view.lines))
            except model.ModelError as exc:
                error = exc.code if re.fullmatch('[a-z][a-z0-9_]{0,39}', exc.code) else 'model_error'
            elapsed = round((base.time.monotonic()-started)*1000)
            self.trace.append(f'使用 {len(view.lines)} 行，模型 {elapsed} 毫秒')
            if self._prune():
                facts, sources = '', ''
                continue
            if not self.guard():
                return
            if not self.refreshed and self._take_new(started):
                self.refreshed = True
                if not error:
                    continue
            if error:
                reason = error
            elif mid := voice_text.wanted(raw, view, self.voices, self.scope, self.opened):
                self.opened.add(mid)
                self.voices.open(None, self.scope, mid, lambda: self._current())
                self.trace.append('打开了一段转发')
                continue
            else:
                reply, reason = self._parse(raw, view, own, sources, allow, question, extra == _ERRORS['repeat'],
                                            available=available, attached=attached if collect else ())
                if reply and self.opening:
                    reply = replace(reply, forward='', poke=False, react='', quote=False, to=None, cites=(),
                                    say=() if reply.need else reply.say, sticker=reply.sticker if reply.say else '')
                if isinstance(raw,dict) and raw.get('keep') and collect and not (reply and reply.keep):
                    self.trace.append('想存表情包，但没说清是哪张')
                saves = []
                if reply and reply.keep:
                    with self.box._sql:
                        reply = replace(reply,keep=tuple(item for item in reply.keep if not self.box.db.execute(
                            'SELECT 1 FROM inbox_ai WHERE uid=? AND mid=?',(self.uid,attached[item[0]][0])).fetchone()))
                    kept,wrong = mate_live.check_keep(reply,attached,album,self.place,self.trace,failures)
                    if wrong:
                        reply,reason = None,wrong
                    else:
                        saves = [(attached[tag][0],data,note) for tag,note,data in kept]
                self.relay = ()
                if reply and reply.forward and not reply.need and not self.relayed:
                    self.relay = self._relay(reply.forward,view,attached)
                    if self.relay:
                        reply = replace(reply,sticker='')  # The same request, not a second picture.
                    elif not failures:
                        reply,reason = None,'forward'
                    else:
                        self.trace.append('想转发，没转成')
                self.picked = ()
                if reply and reply.sticker and not reply.need:
                    self.picked,wrong,saved = self._pick(reply,album,mode,attached,collect)
                    if saved:
                        self.trace.append('存了一张表情包')
                        saves = [x for x in saves if x[0]!=attached[mate_live.shown(reply.sticker)][0]]
                    if wrong and not failures:
                        reply,reason = None,wrong  # Otherwise she says 喏 and nothing follows.
                    elif wrong:
                        self.trace.append('想发表情包，没翻到合适的')
                if (reply and not self.opening and visit_on and type(raw) is dict and raw.get('errand')
                        and not (required and not reply.say)):
                    reason = 'errand_shape' if reply.need else self.box.visits.errands.accept(
                        reply.errand,self.uid,self.name,self.last.mid,self.burst[0].ts,
                        refs=[j.mid for j in self.burst],epoch=self.visit_epoch,
                        mentions=[m for j in self.burst for m in getattr(j,'mentions',())])
                    if reason:
                        reply = None
                    else:
                        self.trace.insert(0,'托你：'+reply.errand.get('about','不用去了'))
                if reply:
                    if required and not reply.say and not reply.need and not reply.sticker and not self.relay:
                        reason = 'empty'
                    else:
                        # Tool requests, opening a forward and retries all replace
                        # this tentative suffix with the final answer's request.
                        if not reply.need and not self.opening:
                            self._publish(candidate, view)
                        self.saves = (self.saves+tuple(saves))[:2]
                        return reply
            failures += 1
            self.trace.append(('模型失败：' if error else '回复无效：') + reason)
            if self.opening and (error or failures >= 2):
                return
            if failures >= 2:
                if facts:
                    return self._fallback(facts, view, own, sources)
                return
            extra = '上次没回成，请重新回答。' if error else _ERRORS[reason]
            if error:
                yield 3

    def _social(self, reply):
        if not (reply.react or reply.poke):
            return
        target = self.view.by_n(reply.to)
        if target and target.who == 'self':
            return
        mid = target.mid if target else self.last.mid
        ctx = dict(kind='private', room='', peer=self.uid, message=mid, bot=self.box.bot)
        actions = []
        if reply.react and not mid.startswith('notice.'):
            actions.append(('set_msg_emoji_like', dict(message_id=mid, emoji_id=_FACE[reply.react], set=True)))
        if reply.poke and extensions.mate_poke(self.app, '', self.last.text, trace=self.trace):
            actions.append(('friend_poke', dict(user_id=self.uid)))
        for action, params in actions:
            try:
                if self.guard() and not self.box._recalled(self.uid, mid):
                    guard = self.guard
                    if action == 'friend_poke':
                        guard = lambda: self.guard() and extensions.mate_poke(self.app, '', self.last.text)
                    result = self.app._broker().execute(action, params, ctx, guard=guard)
                    self.delivered |= isinstance(result,dict) and result.get('status') == 'ok'
            except Exception:
                pass

    def _quote(self, reply, text=''):
        if refuses_quote(self.last.text):
            return ''
        cited = self.view.by_n(dict(reply.cites).get(text))
        if cited and not cited.mid.startswith('notice.') and not self.box._recalled(self.uid, cited.mid):
            return cited.mid
        if self.sent or self.last.notice:
            return ''
        if request_quote(self.last.text):
            return self.last.mid
        target = self.view.by_n(reply.to)
        if target and target.who != 'self' and target.mid != self.last.mid and not target.mid.startswith('notice.'):
            return target.mid
        return ''

    def _confirmed(self, message, rid, *, sticker=None):
        # A native card can have a separately receipted text prefix. Persist
        # each acknowledgement before the next send, including across crashes.
        if not rid:
            # QQ accepted the card without a usable ID. Keep one bubble per receipt.
            self.sent[-1] = message
            with self.box._sql, self.box.db:
                self.box.db.execute('UPDATE inbox SET answer=? WHERE uid=? AND mid=?',
                                    (self._saved_answer(self.last.mid, self.sent), self.uid, self.last.mid))
            return
        if not isinstance(message, str):
            message = self.card_url
        if not self.sent:
            self.first_id = rid
        self.sent_at = base._now()
        with self.box._sql, self.box.db:
            self.box.db.execute('INSERT INTO inbox_receipts VALUES(?,?,?)', (self.uid, self.last.mid, rid))
            self.box.db.execute('INSERT OR REPLACE INTO inbox_receipt_times VALUES(?,?,?)', (self.uid, rid, self.sent_at))
            self.box.db.execute("""UPDATE inbox SET answer=?,sent_at=?,receipt=? WHERE uid=? AND mid=?""",
                                (self._saved_answer(self.last.mid, self.sent+[message]), self.sent_at, self.first_id, self.uid, self.last.mid))
            if self.promising and not self.opening:
                self.box.backlog.promise(self.last,self.promising)
            if sticker:
                album,key = sticker
                album.used(self.box.db,self.place,key,self.sent_at)
        self.sent.append(message)
        self.delivered = True

    def _send(self, reply):
        box = self.box
        timing = box._timing(self.uid)
        quoted = set()
        for text in reply.say[:1] if reply.need else reply.say:
            onebot._segments(text, self.uid)
            if timing or self.request == 0:
                delay = pacing.resolve(text, {}, preference=timing[0] if timing else 0)/1000
            else:
                delay = mate.pause_seconds(text, random)
                if not self.sent:
                    delay -= base.time.monotonic()-self.burst[0].queued
            if delay > 0:
                yield delay
            if self._prune():
                return 'refresh'
            j = self.last
            quote = '' if self.opening else self._quote(reply, text)
            if quote in quoted:
                quote = ''  # The bubble before already hangs on it.
            quoted.add(quote)
            def guard():
                return self.guard() and not box._recalled(self.uid, quote)
            if not guard():
                return 'skipped'
            if self.opening:
                if not self.opening.reserve():
                    return 'skipped'
            else:
                with box._sql, box.db:
                    self.promising = reply.need
                    if not reply.need:
                        box.backlog.paid(j)
                    box.db.execute("UPDATE inbox SET status='sending',sent_at=? WHERE uid=? AND mid=?",
                                   (base._now(), self.uid, j.mid))
            target = SimpleNamespace(uid=self.uid, mid=quote, wire=j.wire) if quote else j
            self.card_url = (bili_card.video_link(text) or (text,))[0]
            status, rid, quoted_id, note = box._deliver(target, text, guard, bool(quote),
                                                        self.session, self._confirmed)
            if note:
                self.trace.append(note)
            if status != 'sent' or not onebot._mid(rid):
                return 'failed' if status == 'failed' and not rid else 'unknown'
            if not reply.need and '已应声，等待查询结果' in self.trace:
                self.trace.remove('已应声，等待查询结果')
            if quote:
                try:
                    self.app.timeline.quoted(None, self.uid, str(quoted_id), quote)
                except Exception:
                    pass

    def _save_images(self):
        for mid,data,note in self.saves:
            if not self.app.controls.get('collect') or not self.guard():
                break
            if self.box._recalled(self.uid,mid):
                continue
            try:
                saved = self.app.album.keep(self.place,data,note,base._now())
                self.trace.append('存了一张表情包' if saved else '想存一张表情包，没存成')
            except (ValueError,OSError,AttributeError):
                continue

    def _open_to_sticker(self,signal='neutral'):
        state = dict(tone=self.box._preferences(self.uid).get('style',('',))[0])
        return chat_style.open_to_sticker(signal,state)

    def _pick(self,reply,album,mode,attached,collect):
        if not self._open_to_sticker(reply.signal or 'neutral'):
            return (),'sticker',False
        if tag := mate_live.shown(reply.sticker):
            if tag in attached and self.box._recalled(self.uid,attached[tag][0]):
                return (),'sticker',False
            try:
                picked,wrong,saved = mate_live.resend(tag,reply,attached,album,self.place,base._now())
            except (ValueError,OSError):
                picked,wrong,saved = None,'sticker',False
            return picked or (),'sticker' if wrong and not collect else wrong,saved
        def search():
            with self.box._sql:
                return album.search(self.box.db,self.place,reply.sticker,base._now(),mode)
        picked = mate_live.pick_sticker(reply,self.view,search,self.pool,self.guard,base._now)
        return picked or (),'sticker' if picked is None else '',False

    def _relay(self,words,view,attached):
        """What passes that message on as it is, or nothing. She must know before she speaks."""
        tag = mate_live.shown(words)
        line = view.by_n(int(tag[1:])) if tag.startswith('#') else None
        mid = attached[tag][0] if tag in attached else line.mid if line else next(
            (m for letter,m,_ in view.images if tag == '图'+letter),'')
        # The line may only point at an earlier picture. Then the picture is meant, not the line.
        shown = tag in attached and (not line or mid != line.mid)
        tag = tag if tag in attached else next((k for k,(m,_) in attached.items() if m == mid),tag)
        if self.box._recalled(self.uid,mid) or not mid.lstrip('-').isdigit():
            return ()
        info, part = {}, None
        try:
            if not shown:
                info = self.last.wire._admin_call('get_msg',None,dict(message_id=int(mid)),self.guard,private_peer=self.uid,extension=True)
                part = onebot.relay(info,'',mid)
                shown = [p.get('type') for p in info['message'] if p.get('type')!='reply']==['image']
        except (AttributeError,ValueError,TypeError,OSError):
            shown = tag in attached
            if not shown:
                return ()
        if shown and tag in attached:
            data = mate_live._pixels(attached[tag][1])
            if not preview_image.moments(data):
                return onebot.PrivateRelay(mid,picture=data),'[转发的图片]'
        if part and part['type']=='file':
            return onebot.PrivateRelay(mid,file=tuple(part['data'].items())),'[转发的文件]'
        return onebot.PrivateRelay(mid),'[转发的图片]' if shown else '[转发的消息]'

    def _forward(self):
        """Before her words: if QQ refuses, 「喏」 must not stand there alone."""
        box, (message, label) = self.box, self.relay
        def guard():
            return self.guard() and not box._recalled(self.uid,message.mid)
        if not guard():
            return 'skipped'
        with box._sql,box.db:
            box.db.execute("UPDATE inbox SET status='sending',sent_at=? WHERE uid=? AND mid=?",
                           (base._now(),self.uid,self.last.mid))
        status,rid,_,_ = box._deliver(self.last,message,guard,False,self.session,
                                      lambda _,rid:self._confirmed(label,rid))
        self.relay, self.relayed = (), True
        if status!='sent' or not onebot._mid(rid):
            self.trace.append('转发没成功')
            return 'failed' if status=='failed' and not rid else 'unknown'
        self.trace.append('转发了一条：'+label.strip('[]'))

    def _sticker(self,reply):
        box,album = self.box,getattr(self.app,'album',None)
        if not self.picked or not isinstance(album,emoji_library.Library):
            return
        mode = self.app.controls.get('stickers','off')
        def current():
            return (self.guard() and self.app.album is album and mode!='off'
                    and self.app.controls.get('stickers')==mode)
        if not current():
            return
        key,label = self.picked
        again = bool(mate_live.shown(reply.sticker))  # Asked for by picture, not found again by chance.
        def guard():
            if not current():
                return False
            with box._sql:
                return (album.available(box.db,self.place,base._now(),mode,None if again else key)
                        and bool(album.resolve(key)))
        if not guard():
            return
        def confirmed(message,rid):
            self._confirmed('[表情：'+' '.join(label.splitlines())+']',rid,sticker=(album,key))
        with box._sql,box.db:
            box.db.execute("UPDATE inbox SET status='sending',sent_at=? WHERE uid=? AND mid=?",
                           (base._now(),self.uid,self.last.mid))
        status,rid,_,_ = box._deliver(self.last,onebot.PrivateSticker(key),guard,False,self.session,confirmed)
        if status!='sent' or not onebot._mid(rid):
            return 'failed' if status=='failed' and not rid else 'unknown'

    def _search(self, j, q):
        path = self.app.home / ('private-'+self.box.bot+'.sqlite')
        with closing(storage.connect(path.as_uri()+'?mode=ro', uri=True, timeout=1)) as db:
            return self.box._search(j, q, db=db, zone=self.zone)

    def _collect(self, need):
        from . import mate_tools
        j = self.last
        recent = tuple(dict(who=line.name, said=line.text) for line in self.view.lines
                       if not line.new or voice_text.HEARD.search(line.text))
        # 「查查这个」 often points at a shared card, a picture or a quoted line.
        raw = next((job.raw for job in reversed(self.burst) if job.raw), None)
        quote_id, quote = next(((job.quoted, q) for job in reversed(self.burst)
                                if job.quoted and (q := self.box._quoted(job))), (j.quoted, None))
        pictures = self.pictures.get(quote_id) or self.earlier.get(quote_id)
        if quote_id and quote_id == getattr(j, 'prior_mid', None):
            pictures = self.pictures.get(j.mid)
        quote_images = len(pictures) if pictures else None
        if quote:
            quote = dict(who='你' if quote['side'] == 'self' else self.name, said=quote['text'])
        images = self.attached
        ask = mate_tools.Ask(room='', uid=self.uid, mid=j.mid, name=self.name, speaker='',
            text='\n'.join(job.text for job in self.burst), need=need, recent=recent, quote=quote,
            video_resume=getattr(j,'video_resume',()), on_watching=lambda db,tickets: _owe_video(self.box,j,need,tickets),
            opening=bool(self.opening),
            quote_id=quote_id, quote_images=quote_images, images=images, raw=raw, private=lambda q: self._search(j, q), zone=self.zone)
        self.lookup = self.app.controls.get('lookup','off')
        if self.lookup == 'off':
            return '没查成：查询已关闭', ''
        result = Future()
        cancelled = threading.Event()
        requested = tuple(self.burst)

        def current():
            return (not cancelled.is_set() and self._current()
                    and (result.done() or not any(self.box._recalled(self.uid, job.mid) for job in requested))
                    and self.lookup == self.app.controls.get('lookup','off'))

        def query():
            try:
                found = mate_tools.collect(self.app, None, self.pool, ask, now=base._now(), guard=current)
                recheck = getattr(found.session, 'recheck', None)
                result.set_result(found if not recheck or recheck() else None)
            except Exception as exc:
                result.set_exception(exc)
            finally:
                _QUERIES.release()

        self.pool.guard = current
        started = False
        while True:
            self._prune()
            if not self.guard():
                cancelled.set()
                return
            if len(self.burst) != len(requested):
                cancelled.set()
                return ('没查成：中断了', '') if self.sent else ('', '')
            if result.done():
                break
            if not started and _QUERIES.acquire(blocking=False):
                try:
                    threading.Thread(target=character.worker(query), name='private-lookup', daemon=True).start()
                except RuntimeError:
                    _QUERIES.release()
                    raise
                started = True
            yield .2
        found = result.result()
        if found is None:
            return
        self.session = found.session
        self.mused.found(need, found)
        # Keep host operation names and outcomes, never the queries or result text.
        titles = []
        for entry in found.trace:
            title, _, detail = entry.partition(' · ')
            if re.fullmatch(r'[一-龥a-zA-Z_]{1,16}', title) and detail:
                titles.append(title)
                self.trace.append(title+' · '+(detail if detail in ('已核对','暂时无法核验','失败','成功') else '已调用'))
        self.trace.insert(0, '刚才用了'+(titles[-1] if titles else '工具')+('，没查成' if found.error else ''))
        return ('没查成：'+found.error if found.error else found.text or '没查成：没有结果',
                found.urls if isinstance(found.urls, str) else '\n'.join(found.urls))

    def run(self):
        if not self.opening and all(j.stop or getattr(j,'defer',False) for j in self.jobs):
            self._add(self.jobs)
            return
        urgent = any(mate_live._CRISIS.search(turns.norm(j.text)) for j in self.jobs)
        self.energy = fatigue.meter(self.app).begin(base._now(),owner=not self.opening and self.uid==str(self.app.july),
                                                    urgent=urgent or getattr(self.opening,'errand',False),normal=not self.opening)
        if not self.energy:
            if not self.opening:
                for j in self.jobs:
                    if not getattr(j,'defer',False):
                        j.defer = True
                        self.box._admit(j)
            return
        try:
            yield from self._run()
        finally:
            try:
                if any(getattr(j,'rested',False) for j in self.burst) and self.box._allowed(self.last):
                    with self.box._sql,self.box.db:
                        self.box.db.execute('DELETE FROM inbox_rest WHERE uid=?',(self.uid,))
            finally:
                self.energy.finish(base._now(),self.delivered)

    def _run(self):
        if self.opening:
            self.burst = self.jobs
        else:
            self._add(self.jobs)
        if not self.burst:
            return
        if not self.box._under_limit(self.uid):
            return self.box._update(self.last, 'limit')
        if not self.opening:
            with other_ai.private(self.box) as db, db:
                self.encounter = other_ai.begin(db,self.place,self.uid,self.app.july,self.last.ts,
                                                missed=getattr(self.last,'recovery',False) or getattr(self.last,'rested',False),
                                                mid=self.last.mid)
            if not self.encounter:
                return self.box._update(self.last,'silent')
        settings = character.settings(self.app)
        self.persona = voice.visible_persona(settings.get('persona') or voice.CHARACTER)
        self.tastes = settings.get('tastes', ())
        self.relationship = settings.get('relationship') or ''
        self.rules = mate.overlay(self.app)
        self.pool = self.opening.pool if self.opening else self.box.pool()
        self.pool.guard = self.guard
        if getattr(self.last, 'recovery', False) or getattr(self.last,'rested',False):
            j = self.last
            self.pictures[j.mid] = self.box.stored(self.uid,j.mid)
        if getattr(self.last, 'need', ''):
            answer,self.first_id,self.sent_at = self.last.ack
            if answer and self.first_id:
                self.sent = answer.split('\n')
            self._images()
            self.view,_ = self._scene(base._now())
            self.attached = tuple(self.pictures[mid][idx-1] for _,mid,idx in self.view.images)
            if getattr(j,'video_error',''):
                reply = yield from self._generate('没看成：'+j.video_error)
            else:
                reply = yield from self._research(self.last.need)
        else:
            reply = yield from self._generate()
        while True:
            if not self.guard():
                return self.finish('skipped')
            if reply is None:
                return self.finish('unsupported' if self.unsupported else 'failed')
            if not self.opening:
                if not reply.need and self.visit_epoch is not None:
                    self.final_visit = reply.visit
                self._social(reply)
            if self.relay:
                status = self._forward()
                if status:
                    return self.finish(status)
            status = yield from self._send(reply)
            if status == 'refresh':
                self.final_visit = self.visit_epoch = None
                reply = yield from self._generate()
                continue
            if status:
                return self.finish(status)
            if not reply.need:
                if reply.sticker:
                    status = self._sticker(reply)
                    if status:
                        return self.finish(status)
                if self.sent:
                    self._save_images()
                return self.finish('sent' if self.sent else 'silent')
            if self.sent:
                self.trace.insert(0, '已应声，等待查询结果')
                self.box._trace(self.last, self.trace)
            if not self.guard():
                return self.finish('skipped')
            if not self.sent and not self.opening:
                with self.box._sql,self.box.db:
                    self.box.backlog.promise(self.last,reply.need)
            reply = yield from self._research(reply.need)

    def _research(self, need):
        started = base.time.monotonic()
        try:
            outcome = yield from self._collect(need)
            if outcome is None:
                return
            facts, sources = outcome
        except (ImportError, model.ModelError, OSError):
            facts, sources = '没查成：工具暂时不可用', ''
            self.trace.append('工具暂时不可用')
        if not self.guard():
            return
        self._take_new(started)
        self.pool.guard = self.guard
        return (yield from self._generate(facts, sources))

    def finish(self, status):
        if self.sent and status != 'sent':
            self.trace.append('后续消息中止：'+status)
            status = 'sent'
        if self.opening:
            self.opening.finish(status)
            if self.sent:
                label = '托你：' if getattr(self.opening,'errand',False) else '想起：'
                self.box._trace(self.last, [label+self.opening.why]+self.trace)
                self.box._muse(self.last, self.mused)
            return
        self.box._update(self.last, status)
        trace = self.trace if len(self.trace)<=13 else self.trace[:6]+self.trace[-7:]
        self.box._trace(self.last, [f'已发 {len(self.sent)} 条']+trace)
        self.box._muse(self.last, self.mused)
        if self.encounter:
            with other_ai.private(self.box) as db, db:
                self.encounter.finish(db,base._now(),bool(self.sent))
        if self.final_visit and self.encounter and not self.encounter.ai and (status != 'skipped' or self.final_visit.get('stop') is True):
            self.box.visits.private(self.burst, self.final_visit, self.zone, self.visit_epoch)


def _wait_for_model(turn, *args):
    # Only the blocking provider request leaves the consumer, as for _collect.
    # A late result has no path to publish a thread, grant a send or write history.
    result = Future()
    def request():
        try:
            result.set_result(turn.pool.generate(*args))
        except Exception as exc:
            result.set_exception(exc)
    threading.Thread(target=character.worker(request), name='private-visit-request', daemon=True).start()
    while not result.done():
        if turn.box._pending or not turn.box.visits.enabled() or turn.box._halt():
            turn.opening.cancelled = True
            return
        yield .1
    return result.result()


def visit(box, regular=True):
    opening = box.visits.errands.next() or (box.visits.next() if regular else None)
    if not opening:
        return
    init(box)
    turn = Turn(box, [opening.job], [], opening=opening)
    work = character.cooperative(turn.run())
    try:
        for delay in work:
            until = base.time.monotonic()+delay
            while (remaining := until-base.time.monotonic()) > 0:
                if box._pending or box._halt() or not box.visits.enabled():
                    break
                base.time.sleep(min(.1, remaining))
    except Exception:
        # An exception after reservation may have crossed the wire.
        turn.finish('unknown' if opening.reserved else 'failed')
    finally:
        with box._lock:
            prior = box._private_threads.get(turn.uid)
            if prior and not prior.parts:
                box._private_threads.pop(turn.uid, None)


def process(box, first):
    """Cooperate on waits only. Claims, model calls and database writes stay on the inbox thread."""
    waiting, active = [first], {}
    while waiting or active:
        _drain(box, waiting)
        enabled = box.studio.controls.get('mate')
        now = base.time.monotonic()
        groups = {}
        for j in waiting:
            if j.uid in active:
                continue
            group = groups.setdefault(j.uid, [])
            if not group or (enabled and not j.stop and not group[0].stop
                             and not getattr(j,'recovery',False) and not getattr(group[0],'recovery',False)
                             and j.epoch == group[0].epoch and j.queued <= _due(group[0], group[-1])):
                group.append(j)
        due = {uid: entry[0] for uid, entry in active.items()}
        for uid, group in groups.items():
            immediate = group[0].stop or any(getattr(j,'interrupt',False) or getattr(j,'rested',False)
                                             or getattr(j,'defer',False) for j in group)
            due[uid] = 0 if immediate else _due(group[0], group[-1])
        for uid in due:
            first_job = active[uid][1][0] if uid in active else groups[uid][0]
            if not enabled or box._halt() or box._epoch[uid] != first_job.epoch:
                due[uid] = 0
        uid = min(due, key=due.get)
        if due[uid] > now:
            base.time.sleep(min(.1, due[uid]-now))
            continue
        if uid in active:
            _, jobs, work = active.pop(uid)
        else:
            jobs, work = groups[uid], None
            waiting[:] = [j for j in waiting if j not in jobs]
        try:
            if work is None:
                if not enabled:
                    box._process(jobs[0])
                    continue
                if base._now()-getattr(box, '_receipts_pruned', 0) > 3600:
                    init(box)
                work = character.cooperative(Turn(box, jobs, waiting).run())
            delay = next(work, None)
            if delay is not None:
                active[uid] = (base.time.monotonic()+delay, jobs, work)
        except Exception:
            box._failed(jobs)
        finally:
            if uid not in active:
                try:
                    box._keep_rest(jobs)
                finally:
                    box._done(jobs)
