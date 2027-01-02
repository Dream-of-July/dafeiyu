"""Single-owner, live QQ inbox and receipt ledger for one account.

The socket reader only admits events. A serial worker owns the conversation
engine and outbound claims. The dashboard has a separate, read-only WAL view,
so a slow model never holds its lock or blocks pause and disconnect controls.
"""
from __future__ import annotations

from collections import OrderedDict, deque
from contextlib import closing
from dataclasses import dataclass
from itertools import islice
import json
import re
import sqlite3
import threading
import time

from . import character, fatigue
from . import storage, bili_card, commands, conversation_flow, member_details, bridge, curiosity, events, learning, limits, localtime, media_repair, memory, onebot, pacing, qq, qq_media, rhythm, turns
from .model import ModelError
from . import billing
from .engine import Config


_MAX_PENDING = 1000
_ROOM_PENDING = 300
_CONTROLS = 64
_LIFETIME = limits.DEFAULTS['message_age_seconds']  # default; the live value comes from limits.json
_IDLE_CHECK = 60
_SHARE_GAP = 12 * 3600
_PREVIEW_WINDOW = 600
_REFRESH_BUDGET = 6.0
BROKEN = "coalesce(reason,'') IN ('worker_error','interrupted')"  # taken in, but never finished
_MODEL_IMAGES = 4  # Both vision providers include sticker candidates in this limit.
_SILENT = frozenset((
    'seen', 'other_target', 'unclear_target', 'other_name', 'stop', 'paused', 'closed',
    'listen', 'cooldown', 'in_flight', 'away', 'empty', 'unreadable', 'pass',
    'invalid', 'duplicate', 'room', 'self', 'history', 'give_space', 'nothing_new', 'stale', 'burst',
))


_FAILURES = frozenset((
    'bad_config', 'bad_endpoint', 'bad_input', 'bad_response', 'budget', 'images_too_large',
    'incomplete', 'input_too_large', 'interrupted', 'invalid_clock', 'invalid_image',
    'invalid_output', 'not_configured', 'output_limit', 'remote_disabled', 'response_too_large',
    'rejected', 'text_only', 'timeout', 'transport', 'unexpected_link',
))


def _now():
    return int(time.time())


def outdated(newer):
    return newer>6


def _safe_reason(code):
    if isinstance(code, str) and (code in _SILENT or code in _FAILURES or re.fullmatch('http_[0-9]{3}', code)):
        return code
    return 'model_error'


def _stop_request(event, bot):
    """Cancel a pending answer to a speaker who just asked us to stop."""
    body = event['message']
    if isinstance(body, str) and len(body) > 1000:
        return False
    parts = []
    for i, seg in enumerate(qq._cq(body) if isinstance(body, str) else body):
        if i >= 16 or not isinstance(seg, dict) or not isinstance(seg.get('data'), dict):
            return False
        data = seg['data']
        if seg.get('type') == 'text':
            text = data.get('text')
            if not isinstance(text, str) or len(text) > 256:
                return False
            parts.append(text)
        elif seg.get('type') == 'at' and str(data.get('qq')) != bot:
            return False
    return turns.stopping(''.join(parts), character.name)


@dataclass
class _Turn:
    event: dict
    history: bool
    received: int
    queued: float
    epoch: int
    wire: object
    generation: int
    cancel: str = ''
    model: str = ''
    sending: bool = False
    share: dict | None = None
    mate_guard: object = None
    away: bool = False
    sequence: int = 0
    loading: bool | None = None  # None until its pictures were asked for
    parsed: dict | None = None

    @property
    def key(self):
        return self.event['group_id'], self.event['message_id']


class _TurnImages:
    """One deadline and one verified message refresh for all top-level images."""
    def __init__(self, job, resolver, blocked, release=lambda: None):
        self.job, self.resolver, self.blocked, self.release = job, resolver, blocked, release
        self.until = time.monotonic() + onebot.IMAGE_BUDGET
        self.refresh_until = self.until
        self.cache = {}
        self.refs = None

    def __call__(self, group, key):
        if group != self.job.key[0] or self.blocked(self.job):
            return b''
        if key not in self.cache:
            # Count failed lookups too, including stale IDs in forwarded messages.
            if len(self.cache) >= qq._MAX_IMAGES:
                raise qq._ImageMiss('over_image_limit')
            if time.monotonic() >= self.until:
                qq_media.miss(group, 'budget_exhausted')
                return b''
            self.cache[key] = b''
            self.release()  # never hold the write lock during a download
            if isinstance(self.job.wire, onebot.OneBot):
                self.cache[key] = self.resolver(group, key, until=self.until)
            else:
                self.cache[key] = self.resolver(group, key)
        return self.cache[key]

    def recover_image(self, index):
        job = self.job
        room, mid = job.key
        if time.monotonic() >= self.until or self.blocked(job):
            return b''
        self.release()  # a picture without an ID comes here first
        if self.refs is None:
            self.refs = []
            body = job.event['message']
            if isinstance(body, str):
                body = list(islice(qq._cq(body), qq._MAX_SEGMENTS + 1))
            if len(body) > qq._MAX_SEGMENTS:
                return b''
            count = sum(isinstance(p, dict) and p.get('type') in ('image','sticker','mface','market_face')
                        and isinstance(p.get('data', {}), dict) for p in body)
            read = getattr(job.wire, 'thumbnail_message', None)
            if not read or not count:
                return b''
            item = (room, mid, job.event['user_id'], job.event.get('time', job.received), count)
            self.refresh_until = min(self.until, time.monotonic() + _REFRESH_BUDGET)
            if isinstance(job.wire, onebot.OneBot):
                data = read(room, mid, until=self.refresh_until)
            else:
                data = read(room, mid)
            self.refs = media_repair.references(data, job.event['self_id'], item)
        if index >= len(self.refs) or time.monotonic() >= self.refresh_until or self.blocked(job):
            return b''
        data = qq_media.load(self.refs[index], self.refresh_until, room=room)
        return data if time.monotonic() <= self.refresh_until and not self.blocked(job) else b''


def _recent_previews(db, room, timeline, slots, now):
    # Repair stores the original line timestamp, not the time of the download.
    rows = db.execute("""SELECT l.mid,l.speaker,l.ts,l.body FROM lines l
        JOIN live_turns t USING(room,mid)
        WHERE l.room=? AND l.ts BETWEEN ? AND ? AND l.side='human' AND l.kind!='history'
        AND t.status='sent' AND instr(l.body,?)>0
        AND NOT EXISTS(SELECT 1 FROM live_seen_previews s WHERE s.room=l.room AND s.mid=l.mid)
        AND EXISTS(SELECT 1 FROM display_media d WHERE d.room=l.room AND d.mid=l.mid AND d.idx>=10)
        ORDER BY l.ts DESC,l.seq DESC""", (room, now-_PREVIEW_WINDOW, now, media_repair.MARK))
    for mid, speaker, ts, body in rows:
        count = min(body.count(media_repair.MARK), qq._MAX_IMAGES)
        if count > min(slots, qq._MAX_IMAGES) or timeline and timeline.withdrawn(room, None, mid):
            continue
        blobs = db.execute("""SELECT idx,body FROM display_media
            WHERE room=? AND mid=? AND ts=? AND idx>=10 AND length(body) BETWEEN 24 AND ?
            ORDER BY idx LIMIT 4""", (room, mid, ts, qq._MAX_IMAGE)).fetchall()
        if [i for i, _ in blobs] != list(range(10, 10+count)):
            continue
        try:
            pictures = [qq._image_uri({'file_id':'preview'}, room, lambda *_: blob) for _, blob in blobs]
        except ValueError:
            continue
        yield mid, speaker, ts, pictures
        slots -= count
        if not slots:
            break


class _PreviewCall:
    """Add previews only when the live group turn actually reaches the model."""
    def __init__(self, generate, db, room, timeline):
        self.generate, self.db, self.room, self.timeline = generate, db, room, timeline
        self.previews = None

    def __call__(self, system, payload, images, now):
        if payload.get('task') != '群聊' or len(images) >= _MODEL_IMAGES:
            return self.generate(system, payload, images, now)
        # Tool continuations and validation retries belong to the same turn.
        first = self.previews is None
        stamp = _now()
        if first:
            self.previews = list(_recent_previews(self.db, self.room, self.timeline, _MODEL_IMAGES-len(images), stamp))
        else:
            self.previews = [row for row in self.previews if stamp-_PREVIEW_WINDOW <= row[2] <= stamp
                             and not (self.timeline and self.timeline.withdrawn(self.room, None, row[0]))]
        if not self.previews:
            return self.generate(system, payload, images, now)
        images = list(images)
        notes = []
        shown = []
        for mid, speaker, ts, pictures in self.previews:
            if len(images) + len(pictures) > _MODEL_IMAGES:
                continue
            shown.append((self.room, mid, ts))
            start = len(images)+1
            images.extend(pictures)
            notes.append(dict(speaker=speaker, image_indices=list(range(start, start+len(pictures))),
                              note='这位群友先前发送的图片现已加载，见对应编号的附件。'))
        if notes:
            system += '\n末尾附件中，recovered_images 标明的编号是先前未读到的群友图片，已可查看，不属于候选表情。'
            payload = dict(payload, recovered_images=notes)
        result = self.generate(system, payload, images, now)
        if first:
            self.db.executemany("INSERT OR IGNORE INTO live_seen_previews VALUES(?,?,?)", shown)
        return result


def _init(db, bot):
    memory.init(db, bot)
    # Older stores could restart their line numbers after a silent month.
    last = db.execute('SELECT coalesce(max(seq),0) FROM lines').fetchone()[0]
    db.execute('UPDATE room_cards SET cursor=? WHERE cursor>?', (last, last))
    learning.init(db)
    rhythm._schema(db)
    qq.gaps(db, '')
    db.execute("""CREATE TABLE IF NOT EXISTS live_turns(
        room TEXT, mid TEXT, ts INTEGER, status TEXT, reason TEXT DEFAULT '',
        out_id TEXT DEFAULT '', ms INTEGER DEFAULT 0, model TEXT DEFAULT '',
        done INTEGER DEFAULT 0, PRIMARY KEY(room,mid))""")
    db.execute("CREATE INDEX IF NOT EXISTS live_time ON live_turns(room,ts DESC)")
    db.execute("CREATE INDEX IF NOT EXISTS live_recent ON live_turns(ts DESC)")
    db.execute("CREATE INDEX IF NOT EXISTS live_shares ON live_turns(ts DESC) WHERE mid GLOB 'share:*'")
    db.execute("CREATE INDEX IF NOT EXISTS live_notes ON notes(room,mid)")
    db.execute("""CREATE TABLE IF NOT EXISTS live_seen_previews(
        room TEXT, mid TEXT, ts INTEGER, PRIMARY KEY(room,mid))""")
    db.execute("CREATE INDEX IF NOT EXISTS live_preview_time ON live_seen_previews(ts)")
    # After a crash, the durable note is proof of settlement. An interrupted
    # send without that note is indeterminate and never goes back in the queue.
    now = _now()
    for room, mid in db.execute("SELECT room,mid FROM live_turns WHERE status='sending'").fetchall():
        note = memory.first(db, 'SELECT mid,ts FROM notes WHERE room=? AND trigger=?', room, mid)
        if note:
            db.execute("""UPDATE live_turns SET status='sent',out_id=?,done=?,reason=''
                       WHERE room=? AND mid=?""", (note['mid'], note['ts'], room, mid))
        else:
            db.execute("""UPDATE live_turns SET status='unknown',done=?,reason='interrupted'
                       WHERE room=? AND mid=?""", (now, room, mid))
    db.execute("""UPDATE live_turns SET status='skipped',done=?,reason='interrupted'
                  WHERE status IN ('thinking','queued')""", (now,))
    db.execute("DELETE FROM drafts WHERE stage='ready'")
    db.execute("UPDATE drafts SET stage='uncertain' WHERE stage='claimed'")


class Live:
    _queue_sequence = 0

    def __init__(self, app, bot, rooms, db_path, transport=None):
        self.bot, self.rooms = bridge._scope(bot, rooms)
        self.app, self.path, self.transport = app, db_path, transport
        self._cv = threading.Condition()
        self._queues = OrderedDict()
        self._controls = deque()
        self._pending = {}
        self.last_received = time.monotonic()
        self._idle = {}
        self._epoch = dict.fromkeys(self.rooms, 0)
        self._running = self._stopped = False
        self._dropped = 0
        self._active, self._phase = '', 'idle'
        self._errors = {}
        self._sweep = 0
        self.mate = None
        self._inbox_count = 0
        self._thread = threading.Thread(target=self._worker, name='qq-inbox', daemon=True)
        with closing(storage.connect(db_path)) as db, db:
            if db.execute('PRAGMA journal_mode=WAL').fetchone()[0] != 'wal':
                raise ValueError('WAL file required')
            _init(db, self.bot)
        self.reader = storage.connect(db_path, check_same_thread=False, isolation_level=None,
                                      cached_statements=0)
        self.reader.execute('PRAGMA query_only=ON')
        # Admission must not use the dashboard's potentially pinned snapshot.
        self._stop_reader = storage.connect(db_path, check_same_thread=False, isolation_level=None,
                                           cached_statements=0)
        self._stop_reader.execute('PRAGMA query_only=ON')

    def busy(self):
        with self._cv:
            return bool(self._pending or getattr(self, 'mate', None) and self.mate.busy())

    def _member(self):
        return bool(getattr(self.app, 'controls', {}).get('mate'))

    def start(self):
        with self._cv:
            if self._stopped or self._running or self._thread.ident is not None:
                return False
            self._running = True
            self._thread.start()
            return True

    def stop(self):
        """Do not wait under the caller's UI lock for an outstanding receipt."""
        with self._cv:
            if self._stopped:
                return
            self._stopped = True
            self._queues.clear()
            self._controls.clear()
            self._pending.clear()
            self._idle.clear()
            if getattr(self, 'mate', None):
                self.mate.close()
            self._cv.notify_all()
            self._stop_reader.close()
        self.reader.close()

    def join(self, timeout=None):
        if self._thread.ident is not None:
            self._thread.join(timeout)
        return not self._thread.is_alive()

    def revoke(self, room=None):
        """Invalidate work permanently, even if the same room resumes immediately."""
        with self._cv:
            for r in self.rooms if room is None else (room,):
                if r in self._epoch:
                    self._epoch[r] += 1
                    self._idle.pop(r, None)
                    if getattr(self, 'mate', None):
                        self.mate.cancel(r)
            if getattr(self, 'mate', None) or self._member():
                self._cv.notify()

    def control(self, room, mode):
        if room not in self.rooms or mode not in ('off', 'auto', 'rollback', 'frozen', 'cooldown'):
            return False
        with self._cv:
            if self._stopped or not self._running or len(self._controls) >= _CONTROLS:
                return False
            self._controls.append((room, mode))
            self._cv.notify()
            return True

    def submit(self, event, history=False):
        raw = bridge.normalize(event, self.bot, self.rooms)
        if raw is None:
            return False
        room, uid = raw['group_id'], raw['user_id']
        if not event.get('_notice') and commands.blocked(self.app, raw.get('message'), group=True):
            if not history:
                with self._cv:
                    self._idle.pop(room, None)  # people are around, so it is no time to open a topic
                self.last_received = time.monotonic()
            return False
        if isinstance(event.get('_display'),str):
            raw['_display']=event['_display'][:80]
        if event.get('_notice') in ('poke','recall'):
            raw['_notice']=event['_notice']
        with self._cv:
            epoch = self._epoch[room]
            if self._stopped or not self._running:
                return False
        wire = self.transport
        job = _Turn(raw, bool(history), _now(), time.monotonic(), epoch,
                    wire, getattr(wire, 'generation', 0))
        if not history:
            job.cancel = self._blocked(job)
        stop = not history and not job.cancel and not self._member() and _stop_request(raw, self.bot)
        with self._cv:
            if self._stopped or job.key in self._pending:
                return False
            self._idle.pop(room, None)
            if self._member() and not history:
                if not job.cancel:
                    job.away = (not fatigue.awake(self.app,job.received)
                                or fatigue.meter(self.app).blocked(job.received))
                    if self.mate:
                        self.mate.submitted(job)
            elif stop and not self._stop_reader.execute(
                    'SELECT 1 FROM live_turns WHERE room=? AND mid=? UNION ALL '
                    'SELECT 1 FROM lines WHERE room=? AND mid=?', (*job.key, *job.key)).fetchone():
                for other in self._pending.values():
                    if other.key[0] == room and other.event['user_id'] == uid and not other.history:
                        other.cancel = 'stop'
            if len(self._pending) >= _MAX_PENDING or len(self._queues.get(room, ())) >= _ROOM_PENDING:
                self._dropped += 1
                return False
            # Several arrivals can share a monotonic clock tick, especially on Windows.
            self._queue_sequence += 1
            job.sequence = self._queue_sequence
            if not history and not job.cancel and getattr(self.app, 'settings', {}).get('share'):
                # Never retain the message body or sender in the idle timer.
                self._idle[room] = (job.wire, job.generation, job.epoch, job.key[1], job.queued)
            if not history:self.last_received=time.monotonic()
            self._pending[job.key] = job
            self._queues.setdefault(room, deque()).append(job)
            self._cv.notify()
            return True

    def _blocked(self, job, *, lifetime=None):
        room = job.key[0]
        timeline=getattr(self.app,'timeline',None)
        if timeline and timeline.withdrawn(room,None,job.key[1]):
            return 'revoked'
        if job.cancel:
            return job.cancel
        if job.mate_guard and not job.mate_guard():
            return 'revoked'
        if lifetime is None:
            lifetime = limits.get(getattr(self.app, 'home', None), 'message_age_seconds')
        if time.monotonic() - job.queued > lifetime or not -15 <= _now() - job.event.get('time', job.received) <= lifetime:
            return 'expired'
        try:
            if not self.app.live_allowed(room):
                return 'paused'
            if job.share:
                settings = self.app.settings
                if not settings.get('share') or not self.app.share_allowed(room):
                    return 'revoked'
                # The model can finish after a transition into work or sleep.
                phase = rhythm.effective_phase(settings.get('schedule'), _now(),
                                               settings.get('timezone', 'Asia/Shanghai'),
                                               getattr(self.app, 'online_until', 0))
                if phase not in ('chat', 'free'):
                    return 'away'
            if (job.wire is not self.transport or not job.wire.connected
                    or job.wire.generation != job.generation):
                return 'disconnected'
        except Exception:
            return 'unavailable'
        with self._cv:
            if self._stopped or job.epoch != self._epoch[room]:
                return 'revoked'
            if not job.mate_guard and not job.share and not job.history and job.model and outdated(sum(
                    x.sequence>job.sequence and not x.history and not x.cancel for x in self._queues.get(room,()))):
                return 'stale'
            if job.share and (self.busy() or self._controls):
                return 'give_space'
            return job.cancel

    def _share_job(self, db):
        """At most one optional public item after a live, uneventful quiet spell.

        Read-only history, a fresh connection and a newly enabled room never
        seed the timer. Every attempt, including a lost receipt, reserves its
        room and fingerprint in live_turns before any model or QQ operation.
        """
        if self.busy() or self._member() and fatigue.meter(self.app).blocked(_now()):
            return None
        settings = getattr(self.app, 'settings', {})
        feed=getattr(self.app,'browse',None)
        daily = settings.get('shareDaily', Config.public_daily)
        if not daily or not settings.get('share') or not (settings.get('sources') or (feed and feed.active)):
            return None
        with self._cv:
            seeds = list(self._idle.items())
        if not seeds:
            return None
        now, clock = _now(), time.monotonic()
        hosts = {events._url(x['url']).hostname for x in settings['sources']}
        recent = memory.rows(db, """SELECT room,ts FROM live_turns
            WHERE ts>? AND mid GLOB 'share:*' ORDER BY ts DESC LIMIT ?""", now-86400, daily)
        if len(recent) >= daily or (recent and recent[0]['ts'] > now-300):
            return None
        for room, (wire, gen, epoch, mid, since) in seeds:
            if (not 600 <= clock-since <= 6*3600 or self.transport is not wire
                    or not wire.connected or wire.generation != gen or not self.app.share_allowed(room)
                    or any(x['room'] == room and x['ts'] > now-_SHARE_GAP for x in recent)):
                continue
            last = memory.first(db, """SELECT l.mid,l.ts,l.side,l.kind,t.status FROM lines l
                 LEFT JOIN live_turns t ON t.room=l.room AND t.mid=l.mid
                 WHERE l.room=? ORDER BY l.ts DESC,l.seq DESC LIMIT 1""", room)
            if (last.get('mid') != mid or last['side'] != 'human' or last['kind'] != 'listen'
                    or last['status'] != 'silent' or not 600 <= now-last['ts'] <= 6*3600
                    or memory.first(db, 'SELECT 1 FROM pause WHERE room=? AND until_ts>?', room, now)):
                continue
            state = rhythm.state(db, room, '', now, settings.get('timezone', 'Asia/Shanghai'),
                                 getattr(self.app, 'online_until', 0))
            if not state['available'] or state['activity'] not in ('闲聊', '休息'):
                continue
            item = events.suggest(db, room, now)
            if not item or not ((feed and feed.available(item)) or (item['source'] in hosts and events._url(item['url']).hostname in hosts)):
                continue
            # The colon is outside OneBot's inbound message ID grammar.
            token = 'share:' + events._item(item, now)[-1]
            if memory.first(db, 'SELECT 1 FROM live_turns WHERE room=? AND mid=?', room, token):
                continue
            job = _Turn(dict(group_id=room, message_id=token), False, now, clock,
                        epoch, wire, gen, share=item)
            if not self._blocked(job):
                return job
        return None

    def _propose(self, db, job, engine):
        room, mid = job.key
        # Leave a margin for normal conversation even when a new opinion is
        # needed in addition to the short share itself.
        usage = engine.model.usage(_now())
        if billing.low(usage, 3):
            return dict(status='silent', reason='budget')
        with db:
            db.execute('BEGIN IMMEDIATE')
            now = _now()
            # A feed refresh must not substitute a different article between
            # admission and model input. Keep the engine's own gates in force.
            if self._blocked(job) or events.suggest(db, room, now) != job.share:
                return dict(status='silent', reason='interrupted')
            result = engine.propose(room, now)
            if result.get('status') == 'draft':
                # Engine.propose has no human trigger. Bind this synthetic one
                # before the claim so receipts and crash reconciliation agree.
                changed = db.execute("""UPDATE drafts SET trigger=? WHERE room=? AND token=?
                    AND route='share' AND stage='ready' AND trigger=''""",
                    (mid, room, result['token'])).rowcount
                if changed != 1:
                    raise ValueError('unbound public item')
            return result

    def _readable(self):
        """The first room with a message to take. A loading picture holds back only its own room."""
        return next((room for room, queue in self._queues.items() if not queue[0].loading), '')

    def _loading(self):
        return {room for room, queue in self._queues.items() if queue[0].loading}

    def _next(self, db=None):
        with self._cv:
            while not self._stopped:
                if self._member():
                    if self.mate is None:
                        from .mate_live import MateLive
                        self.mate = MateLive(self, db)
                    self.mate.sync()
                    if self._controls or self._readable() and self._inbox_count < 12:
                        break
                    self._inbox_count = 0
                    item, timeout = self.mate.pick()
                    if item:
                        item.yield_inbox = item.room in self._queues
                        self._active, self._phase = item.room, 'thinking'
                        return item.room, 'mate', item
                    if self._readable():
                        break
                    if timeout is None:
                        return '', 'share', None
                    self._cv.wait(timeout)
                else:
                    if getattr(self, 'mate', None):
                        self.mate.close()
                        self.mate = None
                        self._inbox_count = 0
                    if not self._cv.wait_for(lambda: self._stopped or self._queues or self._controls or self._member(),
                                             timeout=_IDLE_CHECK):
                        return '', 'share', None
                    if self._member():
                        continue
                    if self._queues or self._controls:
                        break
            if self._stopped:
                return None
            if self._controls:
                room, mode = self._controls.popleft()
                self._active, self._phase = room, 'learning'
                return room, mode, None
            # Round-robin between busy rooms without reordering any one chat.
            room = self._readable() or next(iter(self._queues))
            queue = self._queues.pop(room)
            job = queue.popleft()
            if getattr(self, 'mate', None):
                self._inbox_count += 1
            if queue:
                self._queues[room] = queue
            self._active, self._phase = room, 'thinking'
            return room, '', job

    def _worker(self):
        failed = False
        try:
            while not self._stopped:
                try:
                    with closing(storage.connect(self.path)) as db:
                        db.execute('PRAGMA synchronous=FULL')
                        if failed:
                            with db:
                                _init(db, self.bot)
                            failed = False
                        pause = 0
                        while True:
                            try:
                                item = self._next(db)
                                if item is None:
                                    return
                                self._process(db, *item)
                                pause = 0
                            except sqlite3.OperationalError:
                                # A full disk or a long lock. The connection and the waiting replies stay.
                                db.rollback()
                                if pause >= 30:
                                    raise
                                pause = pause*2 or 1
                                with self._cv:
                                    self._phase = 'error'
                                    self._cv.wait_for(lambda: self._stopped, pause)
                except Exception:
                    # Fail closed: unfinished replies are dropped, then the database is tried again.
                    failed = True
                    with self._cv:
                        self._phase = 'error'
                        if self.mate and not self._stopped:
                            self.mate.close()
                            self.mate = None
                        self._cv.wait_for(lambda: self._stopped, 5)
        finally:
            with self._cv:
                self._running = False
                self._cv.notify_all()

    def _process(self, db, room, mode, job):
        parked = False
        share_turn = None
        try:
            if mode == 'share':
                job = self._share_job(db)
                if not job:
                    return
                if self._member():
                    share_turn = fatigue.meter(self.app).begin(_now(),normal=False)
                    if not share_turn:
                        self._record(db,job,'skipped','away')
                        return
                room, mode = job.key[0], ''
                with self._cv:
                    self._active, self._phase = room, 'thinking'
            if mode == 'mate':
                self.mate.run(job)
            elif mode == 'cooldown':
                # The owner's "clear cooldowns": she may look and share again now.
                with db:
                    db.execute("DELETE FROM idle WHERE room=?", (room,))
            elif mode:
                with db:
                    learning.control(db, room, mode, _now())
            else:
                parked = self._run(db, job)
        except Exception:
            db.rollback()
            with self._cv:
                self._errors[room] = 'worker_error'
            row = job.row if mode == 'mate' else job
            try:
                if row:
                    with db:
                        self._interrupted(db, row)
            except sqlite3.OperationalError:
                db.rollback()  # No space or a lock: startup reconciles the row, the worker goes on.
            if mode == 'mate':
                self.mate.failed(job)
        finally:
            if share_turn:
                share_turn.finish(_now(),bool(getattr(job,'delivered',False)))
            with self._cv:
                if job and mode != 'mate' and not parked:
                    self._pending.pop(job.key, None)
                self._active, self._phase = '', 'idle'
                self._cv.notify_all()

    def _record(self, db, job, status, reason='', out_id=''):
        stamp = 0 if status == 'sending' else _now()
        elapsed = int((time.monotonic() - job.queued) * 1000)
        with db:
            db.execute("""UPDATE live_turns SET status=?,reason=?,out_id=?,ms=?,model=?,done=?
                       WHERE room=? AND mid=?""", (status, reason, out_id, elapsed, job.model, stamp, *job.key))

    def _interrupted(self, db, job):
        row = memory.first(db, 'SELECT status FROM live_turns WHERE room=? AND mid=?', *job.key)
        if row.get('status') not in ('thinking', 'sending'):
            return
        db.execute("""UPDATE drafts SET stage='uncertain' WHERE room=? AND trigger=?
                      AND stage='claimed'""", job.key)
        db.execute("DELETE FROM drafts WHERE room=? AND trigger=? AND stage='ready'", job.key)
        note = memory.first(db, 'SELECT mid FROM notes WHERE room=? AND trigger=?', *job.key)
        if note:
            self._record(db, job, 'sent', out_id=note['mid'])
        else:
            self._record(db, job, 'unknown' if job.sending else 'failed', 'worker_error')

    @character.pinned
    def _run(self, db, job):
        """True when the message went back to the head of its queue to wait for its pictures."""
        room, mid = job.key
        mate = getattr(self, 'mate', None) if not job.history and not job.share else None
        if mate and mate.fetch(job):
            return True
        if job.history and (job.epoch != self._epoch[room] or not self.app.live_allowed(room)):
            return  # Switched off while it waited. The gap stays open.
        with db:
            if abs(job.received - self._sweep) > 3600:
                db.execute('DELETE FROM live_turns WHERE ts<?', (job.received - 30*86400,))
                db.execute('DELETE FROM live_seen_previews WHERE ts<?', (job.received - _PREVIEW_WINDOW,))
                self._sweep = job.received
                for silent in self.rooms:
                    if silent != room:
                        memory.cleanup(db, silent, job.received)
            if memory.first(db, 'SELECT 1 FROM lines WHERE room=? AND mid=?', room, mid):
                return
            if job.history:  # Its line was never stored, so an attempt that broke off does not count.
                db.execute(f'DELETE FROM live_turns WHERE room=? AND mid=? AND {BROKEN}', (room, mid))
            if not db.execute("""INSERT OR IGNORE INTO live_turns(room,mid,ts,status)
                                 VALUES(?,?,?,'thinking')""", (room, mid, job.received)).rowcount:
                return
        with self._cv:
            self._errors.pop(room, None)
        blocked = '' if job.history else self._blocked(job)
        retry = getattr(getattr(self.app, 'timeline', None), 'retry_recalls', None)
        if retry:
            try:
                retry(db)
            except sqlite3.OperationalError:
                pass  # Still locked. The marker stays and the next message tries again.
        if mate:
            mate.ingest(job, blocked)
            return
        if blocked:
            self._record(db, job, 'skipped', blocked)
            return
        try:
            engine = self.app.engine(room, db)
            if job.history:
                result = engine.hear(job.event, min(job.event.get('time', job.received), job.received), backfill=True)
                self._record(db, job, 'history' if result.get('reason') == 'history' else 'skipped',
                             # Left out on purpose: withdrawn or cleared. Not an attempt that broke off.
                             'seen' if result.get('reason') == 'interrupted' else result.get('reason', 'invalid'))
                return
            client = getattr(engine.model, 'delegate', engine.model)
            job.model = str(getattr(client, 'model', ''))[:100]
            if job.share:
                client.background = True
            previous = getattr(client, 'guard', None)
            if hasattr(client, 'guard'):
                client.guard = lambda: not self._blocked(job) and (not previous or previous())
            resolver = getattr(engine, 'resolve_image', None)
            if resolver:
                engine.resolve_image = _TurnImages(job, resolver, self._blocked)
            generate = None
            if not job.share and getattr(engine, 'local_media', False):
                generate = engine.model.generate
                engine.model.generate = _PreviewCall(generate, db, room, getattr(self.app, 'timeline', None))
            try:
                self._respond(db, job, engine)
            finally:
                if generate is not None:
                    engine.model.generate = generate
                if resolver:
                    engine.resolve_image = resolver
                if hasattr(client, 'guard'):
                    client.guard = previous
        except ModelError as e:
            self._record(db, job, 'unknown' if job.sending else 'failed', _safe_reason(e.code))

    def _respond(self, db, job, engine):
        result = self._propose(db, job, engine) if job.share else conversation_flow.hear(self, db, job, engine, _now())
        if getattr(engine,'review',None) and not job.share and not job.history and not self._blocked(job):
            self.app.review.add(engine.review,lambda:not self._blocked(job))
        control=getattr(engine,'management',None)
        if control and not job.share and not job.history and not self._blocked(job):
            engine.management=None
            engine.moderator.submit(*control)
        if result.get('status') != 'draft':
            reason = _safe_reason(result.get('reason'))
            if reason=='interrupted' and self._blocked(job)=='stale':
                self._record(db,job,'skipped','stale')
                return
            status = 'silent' if reason in _SILENT else 'failed'
            self._record(db, job, 'skipped' if reason == 'interrupted' else status, reason)
            return
        blocked = self._blocked(job)
        if not blocked and not job.history and not job.share:
            session = getattr(engine,'research',None)
            ms = pacing.resolve(result.get('text',''), result, session)
            if ms:
                allowed = getattr(session,'allowed',None)
                def busy():
                    with self._cv:
                        return bool(self._queues or self._controls)
                elapsed = pacing.wait(ms, lambda:not self._blocked(job) and (not allowed or allowed()),
                                      busy, job.queued, _now()-job.event.get('time',job.received))
                blocked = self._blocked(job) or ('revoked' if elapsed is None else '')
                if not blocked and memory.first(db,"SELECT 1 FROM sqlite_master WHERE type='table' AND name='lookup_log'"):
                    trail = [pacing.note(elapsed), *getattr(session,'trace',())]
                    with db:
                        db.execute('INSERT OR REPLACE INTO lookup_log VALUES(?,?,?,?)',
                                   (*job.key,_now(),json.dumps(trail,ensure_ascii=False)))
                        db.execute('DELETE FROM lookup_log WHERE ts<?',(_now()-14*86400,))
        self._deliver(db, job, engine, result, blocked)

    def _deliver(self, db, job, engine, result, blocked, *, trace=None):
        room, token = job.key[0], result['token']
        claim = None if blocked else engine.claim(token, _now())
        if not claim:
            db.execute("DELETE FROM drafts WHERE token=? AND stage='ready'", (token,))
            self._record(db, job, 'skipped', blocked or 'expired')
            return
        params = claim['params']
        if (claim.get('action') != 'send_group_msg' or params.get('group_id') != room
                or params.get('message_type') != 'group'):
            engine.settle(token, None, _now())
            self._record(db, job, 'failed', 'invalid_target')
            return
        if job.share:
            # Only the exact approved article URL may be appended to a public
            # share. No other segment or model-supplied link can ride along.
            parts = params['message']
            body = parts[0]['data'].get('text', '')
            suffix = ' ' + job.share['url']
            if (len(parts) != 1 or parts[0]['type'] != 'text' or not body.endswith(suffix)
                    or re.search(r'://|www\.', body[:-len(suffix)], re.I)):
                engine.settle(token, None, _now())
                self._record(db, job, 'failed', 'unexpected_link')
                return
        # Commit before any wire write. Neither crash recovery nor reconnection
        # can make this input eligible for another call to send().
        self._record(db, job, 'sending')
        with self._cv:
            self._phase = 'sending'
        current=getattr(getattr(engine,'research',None),'tools_current',None)
        guard = lambda: not self._blocked(job) and (not current or current())
        if not guard():
            engine.settle(token, None, _now())
            self._record(db, job, 'skipped', self._blocked(job) or 'revoked')
            return
        job.sending = True
        try:
            status, out_id, quoted_id, card_note = bili_card.deliver(
                self.app, job.wire, params['message'], guard,
                lambda message, first: job.wire.send(room, message, guard), room=room,
                session=getattr(engine,'research',None),
                items=[job.share] if job.share else getattr(engine,'bili_items',()))
        except Exception:
            status, out_id, card_note = 'unknown', '', ''
        if card_note:
            if trace is not None and card_note.startswith('link_card: '):
                trace.append(card_note)  # The mate turn replaces the trigger log when it finishes.
            try:
                row=db.execute('SELECT summary FROM lookup_log WHERE room=? AND mid=?',job.key).fetchone()
                trail=json.loads(row[0]) if row else []
                with db:
                    db.execute('INSERT OR REPLACE INTO lookup_log VALUES(?,?,?,?)',
                               (*job.key,_now(),json.dumps([card_note,*trail],ensure_ascii=False)))
                    db.execute('DELETE FROM lookup_log WHERE ts<?',(_now()-14*86400,))
            except (sqlite3.Error,ValueError,TypeError):
                pass  # A diagnostic failure cannot invalidate a confirmed receipt.
        if status == 'failed' and not out_id:
            engine.settle(token, None, _now())
            blocked = self._blocked(job)
            self._record(db, job, 'skipped' if blocked else 'failed', blocked or 'send_failed')
        elif (status == 'sent' and type(out_id) is str and onebot._mid(out_id)
              and engine.settle(token, out_id, _now())):
            self._record(db, job, 'sent', result.get('route', ''), out_id)
            if job.share and self._member():
                job.delivered = True
                from .mate_live import _QUESTION
                with self._cv:
                    if self.mate and job.epoch == self._epoch[room]:
                        now = _now()
                        self.mate.attention.spoke(room, now, (), unprompted=True,
                                                  question=bool(_QUESTION.search(body[:-len(suffix)])))
                        self.mate.attention._rooms[room].asked_room = now
            if getattr(self.app,'timeline',None) and params['message'][0]['type']=='reply':
                try:self.app.timeline.quoted(room,None,quoted_id,params['message'][0]['data']['id'])
                except (OSError,ValueError):pass
            return True
        else:
            db.execute("UPDATE drafts SET stage='uncertain' WHERE token=?", (token,))
            self._record(db, job, 'unknown', 'receipt_unknown')

    def _failure_start(self, room, now):
        """First visible (timestamp, rowid), including turns in the same second as a success."""
        since = max(now-86400, getattr(self.app, 'failures_seen', {}).get(room, 0))
        return self.reader.execute("""SELECT ts,rowid+1 FROM live_turns
            WHERE room=? AND status='sent' AND ts>? AND ts<=?
            ORDER BY ts DESC,rowid DESC LIMIT 1""", (room, since, now)).fetchone() or (since+1, 0)

    def recent(self, now):
        # Filter before limiting, so cleared failures never crowd out visible receipts.
        items = []
        for room in self.rooms:
            start = self._failure_start(room, now)
            items.extend(memory.rows(self.reader, """SELECT rowid,room,mid,ts,status,reason,ms,done
                FROM live_turns WHERE room=? AND (status='sent' OR
                    (status IN ('failed','unknown') AND (ts,rowid)>=(?,?) AND ts<=?))
                ORDER BY ts DESC,rowid DESC LIMIT 8""", room, *start, now))
        items.sort(key=lambda x:(x['ts'],x['rowid']), reverse=True)
        for item in items[:8]:
            del item['rowid']
        return items[:8]

    def summary(self, room):
        if room not in self.rooms:
            raise ValueError('room')
        zone = getattr(self.app, 'settings', {}).get('timezone', localtime.DEFAULT)
        now = _now()
        today = localtime.day_start(localtime.day(now, zone), zone)
        totals = self.reader.execute("""SELECT status,count(*),sum(mid LIKE 'share:%'),sum(mid LIKE '%#%') FROM live_turns
            WHERE room=? AND ts>=? AND status<>'history' GROUP BY status""", (room, today)).fetchall()
        counts = {status:n for status,n,*_ in totals}
        start = self._failure_start(room, now)
        failures = dict(self.reader.execute("""SELECT status,count(*) FROM live_turns
            WHERE room=? AND (ts,rowid)>=(?,?) AND ts<=? AND status IN ('failed','unknown')
            GROUP BY status""", (room, *start, now)))
        received = sum(n-public-extra for _,n,public,extra in totals)
        shared = sum(public for status,_,public,_ in totals if status == 'sent')
        last = self.reader.execute("""SELECT max(ts) FROM live_turns
            WHERE room=? AND status<>'history' AND mid NOT LIKE 'share:%'""", (room,)).fetchone()[0]
        with self._cv:
            phase = self._phase if self._active == room or self._phase == 'error' else 'idle'
            return dict(room=room, queue=len(self._queues.get(room, ())),
                        queued=sum(map(len, self._queues.values())), running=self._running and not self._stopped,
                        dropped=self._dropped, phase=phase, error=self._errors.get(room, ''),
                        last=last or 0, received=received, sent=counts.get('sent', 0), shared=shared,
                        failed=failures.get('failed', 0), unknown=failures.get('unknown', 0),
                        image_misses=qq_media.misses(room))

    def snapshot(self, room):
        # The service serialises dashboard reads. Pin one view across receipt,
        # memory and learning lookups while the WAL writer keeps progressing.
        with self.reader:
            self.reader.execute('BEGIN')
            return self._snapshot(room)

    def _snapshot(self, room):
        data = self.summary(room)
        db, now = self.reader, _now()
        july = str(getattr(self.app, 'july', '') or '')
        peer = memory.first(db, 'SELECT id FROM handles WHERE room=? AND user=?', room, july)
        july_handle = 'p' + str(peer['id']) if july and peer else ''
        lines = memory.rows(db, """SELECT l.*,n.trigger,n.topic,n.move,n.point,n.stance,n.revision,n.pending,
                   t.status,t.reason,t.out_id,t.ms,t.model
            FROM lines l LEFT JOIN notes n ON n.room=l.room AND n.mid=l.mid AND l.side='self'
            LEFT JOIN live_turns t ON t.room=l.room AND t.mid=coalesce(n.trigger,l.mid)
            WHERE l.room=? ORDER BY l.ts DESC,l.seq DESC LIMIT 100""", room)
        for line in lines:
            if line['side']=='self':
                # Extra bubbles use synthetic receipt keys such as mid#1.
                line['cause'] = re.sub(r'#\d+$', '', line['trigger'] or '')
            line['is_july'] = bool(july_handle and line['speaker'] == july_handle)
            if not line['status']:
                line['status'] = 'history' if line['kind'] == 'history' else 'silent'
        state = learning.status(db, room)
        zone = getattr(self.app, 'settings', {}).get('timezone', 'Asia/Shanghai')
        last = next((x for x in lines if x['side'] == 'human' and x['kind'] != 'history'), {})
        speaker = last.get('speaker', '')
        user = memory.first(db, 'SELECT user FROM handles WHERE room=? AND id=?',
                            room, speaker[1:]).get('user', '') if speaker.startswith('p') else ''
        mood = rhythm.state(db, room, user, now, zone, getattr(self.app, 'online_until', 0))
        mood.update(speaker=speaker, is_july=last.get('is_july', False))
        data.update(lines=lines[::-1], looks=member_details.looks(db,room), learning=state, gaps=qq.gaps(db, room),
                    rhythm=mood, clues=curiosity.status(db, room, now),
                    views=memory.rows(db, """SELECT topic,stance,revision,point,ts FROM notes
                          WHERE room=? AND stance<>'' ORDER BY seq DESC LIMIT 22""", room),
                    deliveries=memory.rows(db, """SELECT * FROM live_turns WHERE room=?
                          AND NOT (status IN ('failed','unknown') AND ts<=?)
                          ORDER BY ts DESC,rowid DESC LIMIT 80""", room, getattr(self.app, 'failures_seen', {}).get(room, 0)))
        return member_details.annotate(db, room, data)
