"""Optional private openings. Only the inbox consumer can claim a send."""
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime
import json
import secrets
import threading
from types import SimpleNamespace
from zoneinfo import ZoneInfo

from . import character
from . import bridge, cards, localtime, mate, mate_live, memory, rhythm, storage, voice_text
from . import private_inbox as base, fatigue, other_ai

_NOTE = """再多想一步：这批话里，有没有哪件事值得{character}过阵子单独私聊谁说一句。多数时候没有，没有就不写。
值得的像这些：{pronoun}答应过他、还没办的；他说过的大事到日子了，考试、面试、搬家；他问过{pronoun}、当时没答上来的；只适合跟他本人说的，比如玩笑开过头了去道个歉。想找人聊天、好久没说话、群里正聊着的事都不算。
有就在 JSON 里加一项 "visit":[{"who":"p3","why":"他周三面试，问问怎么样","at":"2026-12-30 20:00","ev":[18]}]。why 是写给到时候的{pronoun}看的，40 字以内，说清是什么事。at 写到时候找他合适的时间。ev 只填他自己说的和 self 说的。
{now}"""

def note(now):
    return character.render(_NOTE.replace('{now}', now))


__getattr__ = character.on_configure(lambda: dict(NOTE=note('{now}')))


OPENING = """这次没人找你，是你自己想起一件事：{why}。这是你{when}记下的。
先想想现在还要不要去说。他已经讲过结果了、你们聊过了、这会儿说不合适，或者你觉得没必要，say 就空着。
要说就像平时那样随口开口，头一句就让他知道你为什么来，别用「在吗」起头，一两条就够。只提他自己说过的，或者他在场时聊过的，别说是从哪儿记下来的。"""

DAILY = 2
PER_PERSON = 3
BATCH = 3
FRIEND_TTL = 600
IDLE = 600
LIFETIME = 86400
RETRY = 1800
ATTEMPTS = 2
INTERVAL = 60


@dataclass(frozen=True)
class Thought:
    id: str
    uid: str
    why: str
    due: int
    made: int
    evidence: str
    tries: int


def _withdrawn(app, db, room, mid):
    check = getattr(getattr(app, 'timeline', None), 'withdrawn', None)
    return memory.withdrawn(db, room, mid) or bool(check and check(room, None, mid))


_REPLY_SOURCE = """LEFT JOIN line_links k ON k.room=l.room AND k.mid=l.mid
        LEFT JOIN notes n ON l.side='self' AND n.room=l.room AND n.ts=l.ts AND n.mid=l.mid
        LEFT JOIN lines src ON src.room=l.room AND src.mid=coalesce(nullif(k.reply_to,''),n.trigger)"""


def _recent(app, db, uid, since, now, cutoff):
    rooms = tuple(app.rooms)
    if not rooms:
        return '', ()
    rows = db.execute(f"""SELECT l.room,l.mid,l.side,l.body,src.mid,src.ts
        FROM lines l JOIN handles h ON h.room=l.room AND h.user=?
        {_REPLY_SOURCE}
        WHERE l.room IN ({','.join('?' for _ in rooms)}) AND l.ts BETWEEN ? AND ?
          AND NOT EXISTS (SELECT 1 FROM lines_ai a WHERE a.room=l.room AND a.mid=l.mid)
          AND ((l.side='human' AND l.speaker='p'||h.id)
            OR (l.side='self' AND src.side='human' AND src.speaker='p'||h.id))
        ORDER BY l.ts DESC,l.seq DESC""", (uid, *rooms, max(since, cutoff+1), now))
    lines, refs, left = [], [], 600
    for room, mid, side, body, target, ts in rows:
        if _withdrawn(app, db, room, mid):
            continue
        if side == 'self':
            if ts <= cutoff or _withdrawn(app, db, room, target):
                continue
        text = ' '.join(voice_text.own(body or '').split())
        if not text:
            continue
        if side == 'self':
            refs.append((room, target))
        line = ('你：' if side == 'self' else '他：') + mate._neutralise(text)
        lines.append(line[:left])
        refs.append((room, mid))
        left -= len(line)+1
        if len(lines) >= 12 or left <= 2:
            break
    return ('【他最近在群里说的】\n'+'\n'.join(reversed(lines)) if lines else ''), tuple(refs)


class Store:
    def __init__(self, box):
        self.box, self.app = box, box.studio
        self.friends = None
        self.epoch = 0
        self.ready = bool(box.db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='visits'").fetchone())
        from . import errands
        self.errands = errands.Queue(self)
        if self.ready:
            # The inbox has already converted interrupted sends to unknown.
            with box.db:
                box.db.execute("DELETE FROM visits WHERE status='sending'")
                if not self.enabled():
                    self.clear()

    def enabled(self):
        return bool(getattr(self.app, 'controls', {}).get('visit'))

    def _init(self):
        if not self.ready:
            self.box.db.execute("""CREATE TABLE IF NOT EXISTS visits(
                id TEXT PRIMARY KEY,uid TEXT,why TEXT,due INTEGER,made INTEGER,evidence TEXT,
                tries INTEGER DEFAULT 0,retry INTEGER DEFAULT 0,status TEXT DEFAULT 'pending')""")
            self.box.db.execute('CREATE INDEX IF NOT EXISTS visits_uid ON visits(uid,due)')
            self.box.db.execute('CREATE TABLE IF NOT EXISTS visit_blocks(peer TEXT PRIMARY KEY)')
            # A fingerprint survives the 14-day history window without retaining the message.
            self.box.db.execute('CREATE TABLE IF NOT EXISTS visit_wait(peer TEXT PRIMARY KEY,ts INTEGER)')
            self.ready = True

    def clear(self):
        with self.box._sql, self.box.db:
            self.epoch += 1
            self.friends = None
            self.errands.clear()
            if self.ready:
                self.box.db.execute('DELETE FROM visits')

    def allowed(self, uid):
        with self.box._sql:
            return not self.ready or not self.box.db.execute(
                'SELECT 1 FROM visit_blocks WHERE peer=?', (self.box._key(uid),)).fetchone()

    def switch(self, uid, on):
        with self.box._sql, self.box.db:
            self._init()
            peer = self.box._key(uid)
            if on:
                self.box.db.execute('DELETE FROM visit_blocks WHERE peer=?', (peer,))
            else:
                self.box.db.execute('INSERT OR IGNORE INTO visit_blocks VALUES(?)', (peer,))
                self.drop(uid)

    def drop(self, uid, mid=None, cutoff=None):
        # Called inside the inbox's existing forget, stop or recall transaction.
        self.errands.drop(uid,mid,cutoff)
        if not self.ready:
            return
        if mid is None and cutoff is None:
            self.box.db.execute('DELETE FROM visits WHERE uid=?', (uid,))
        else:
            for key, ev in self.box.db.execute('SELECT id,evidence FROM visits WHERE uid=?', (uid,)).fetchall():
                if any((not room and mid == ref) or (cutoff is not None and ts <= cutoff)
                       for room, ref, ts in json.loads(ev)):
                    self.box.db.execute('DELETE FROM visits WHERE id=?', (key,))

    def received(self, job):
        if self.ready and not getattr(job, 'notice', ''):
            self.box.db.execute('DELETE FROM visit_wait WHERE peer=? AND ts<=?',
                                (self.box._key(job.uid), job.ts))

    def _group_db(self):
        return closing(storage.connect(self.app.path.as_uri()+'?mode=ro', uri=True, timeout=1))

    def _friends(self, refresh=True, *, fresh=False):
        wire = self.app.transport
        generation, epoch, now = wire.generation, self.epoch, base._now()
        def current():
            return (self.enabled() and epoch == self.epoch and self.box._accepting and not self.box._halt()
                    and wire is self.app.transport and wire.connected and generation == wire.generation)
        if not current():
            return {}
        cached = self.friends
        if not fresh and cached and cached[0] is wire and cached[1] == generation and 0 <= now-cached[2] < FRIEND_TTL:
            return cached[3]
        if not refresh:
            return {}
        if threading.current_thread() is self.box._thread:
            # Only the wire wait can outlive this idle interval. A late list
            # cannot admit a contact or commit a thought.
            done = threading.Event()
            answer = []
            def read():
                try:
                    answer.append(wire.directory('friends', current))
                except Exception:
                    pass
                finally:
                    done.set()
            threading.Thread(target=read, name='visit-friends', daemon=True).start()
            while not done.wait(.05):
                if not self.box._q.empty() or not current():
                    return {}
            if not answer:
                return {}
            rows = answer[0]
        else:
            rows = wire.directory('friends', current)
        try:
            friends = {r['id']: r.get('nickname', '') for r in rows}
        except (OSError, ValueError, TypeError, KeyError):
            return {}
        if not current() or base._now()-now >= FRIEND_TTL:
            return {}
        self.friends = wire, generation, now, friends
        return friends

    def _eligible(self, uid, refresh=False):
        box = self.box
        if (not self.enabled() or not box._accepting or uid == box.bot or box._key(uid) in box._refusals
                or not self.allowed(uid) or not box.choices.allowed(uid)):
            return False
        with other_ai.private(box) as db:
            if other_ai.detail(db,uid,self.app.july)['is']:
                return False
        friends = self._friends(refresh)
        if uid not in friends:
            return False
        if uid not in box.contacts:
            # A group friend may never have written privately. Apply the same
            # admission policy as a first incoming DM, including removed pins.
            with box._lock:
                if (not self.app.private_ready() or bridge._account(uid) != uid or
                        not box.choices.allowed(uid, explicit=box._key(uid) in box._legacy)):
                    return False
                box._add(uid, friends[uid])
        return self.app.private_allowed(uid)

    def _valid(self, db, uid, evidence):
        cutoff = max(self.box._cutoff(uid), cards.cutoffs(db).get(uid, -1))
        for room, mid, ts in evidence:
            if room and room not in self.app.rooms:
                return False
            if not mid or ts <= cutoff or (
                    _withdrawn(self.app, db, room, mid) if room else self.box._recalled(uid, mid)):
                return False
            if room and db.execute(f"""SELECT 1 FROM lines l
                JOIN handles h ON h.room=l.room AND h.user=?
                {_REPLY_SOURCE}
                WHERE l.room=? AND l.mid=? AND l.side='self' AND src.side='human'
                  AND src.speaker!='p'||h.id""", (uid, room, mid)).fetchone():
                return False
        return True

    def _remember(self, uid, item, evidence, zone, epoch):
        why = cards._text(item.get('why'), 40)
        stamp = item.get('at')
        if not why or not isinstance(stamp, str) or not evidence:
            return False
        fmt = '%Y-%m-%d %H:%M'
        due = int(datetime.strptime(stamp, fmt).replace(tzinfo=ZoneInfo(zone)).timestamp())
        now = base._now()
        if not now < due <= now+30*86400 or localtime.local(due, zone).strftime(fmt) != stamp:
            return False
        with self._group_db() as db:
            if cards.hidden(db, uid) or not self._valid(db, uid, evidence):
                return False
        if not self._eligible(uid, refresh=True):
            return False
        box = self.box
        with self._group_db() as db, box._sql, box.db:
            if (epoch != self.epoch or not self._eligible(uid) or cards.hidden(db, uid)
                    or not self._valid(db, uid, evidence) or due <= base._now()):
                return False
            self._init()
            box.db.execute('DELETE FROM visits WHERE uid=? AND due<?', (uid, now-LIFETIME))
            box.db.execute('INSERT INTO visits(id,uid,why,due,made,evidence) VALUES(?,?,?,?,?,?)',
                           (secrets.token_hex(16), uid, why, due, now, json.dumps(evidence)))
            box.db.execute("""DELETE FROM visits WHERE id IN (SELECT id FROM visits WHERE uid=?
                ORDER BY due,rowid LIMIT -1 OFFSET ?)""", (uid, PER_PERSON))
            return True

    def group(self, room, lines, entries, zone, epoch):
        if not self.enabled() or not isinstance(entries, list):
            return
        users = {line['speaker']:line['uid'] for line in lines if line['uid']}
        saved = set()
        for item in entries:
            if len(saved) >= BATCH:
                break
            try:
                if type(item) is not dict or set(item) != {'who','at','why','ev'}:
                    continue
                uid = users.get(item['who'])
                if not uid or uid in saved:
                    continue
                cited = cards._evidence(item, lines)
                if not cited or len(cited) != len(set(item['ev'])) or any(
                        line['speaker'] not in (item['who'], 'self') for line in cited):
                    continue
                ev = [(room, line['mid'], line['ts']) for line in cited]
                if self._remember(uid, item, ev, zone, epoch):
                    saved.add(uid)
            except Exception:
                continue  # Malformed or unwritable entries are independent of each other and of cards.

    def private(self, burst, item, zone, epoch):
        if not item or not self.enabled() or epoch != self.epoch:
            return
        uid = burst[-1].uid
        ev = [('', j.mid, j.ts) for j in burst]
        try:
            if set(item) == {'stop'} and type(item['stop']) is bool:
                with self.box._sql:
                    if (self.enabled() and epoch == self.epoch and any(not j.notice and (j.direct_text or
                            getattr(j, 'heard', '') and not getattr(j, 'chat', '')) for j in burst)
                            and all(j.ts > self.box._cutoff(uid) and not self.box._recalled(uid, j.mid) for j in burst)):
                        self.switch(uid, not item['stop'])
            elif set(item) == {'why','at'}:
                self._remember(uid, item, ev, zone, epoch)
        except Exception:
            pass  # Never change the outcome of a private reply.

    def _awake(self, now):
        app, box = self.app, self.box
        if (not self.enabled() or not app.controls.get('mate') or not box._accepting or box._closed
                or box._halt() or not app.transport.connected or getattr(app, 'paused', False)
                or not app.settings.get('auto') or box._pending):
            return False
        zone = app.settings.get('timezone', localtime.DEFAULT)
        clock = localtime.local(now, zone).strftime('%H:%M')
        return ('09:00' <= clock <= '22:30' and rhythm.effective_phase(
            app.settings.get('schedule'), now, zone, getattr(app, 'online_until', 0)) != 'sleep')

    def _room_left(self, uid, now, mid=''):
        box = self.box
        with box._sql:
            if not box._under_limit(uid):
                return False
            zone = self.app.settings.get('timezone', localtime.DEFAULT)
            start = base._day(now, zone)
            end = localtime.midnight_from(start+1, zone)
            sent = box.db.execute("""SELECT uid FROM inbox WHERE mid LIKE ? AND mid NOT LIKE 'visit:%:%' AND mid<>?
                AND sent_at>=? AND sent_at<? AND status IN ('sending','unknown','sent')""",
                (base.VISIT_PREFIX+'%', mid, start, end)).fetchall()
            if len(sent) >= DAILY or (uid,) in sent:
                return False
            if not mid and box.db.execute('SELECT 1 FROM visit_wait WHERE peer=?', (box._key(uid),)).fetchone():
                return False
            return not box.db.execute("""SELECT 1 FROM inbox WHERE uid=? AND mid<>?
                AND (ts>? OR sent_at>?) LIMIT 1""", (uid, mid, now-IDLE, now-IDLE)).fetchone()

    def _valid_thoughts(self, db, thoughts, now):
        valid = []
        for thought in thoughts:
            if thought.due+LIFETIME < now or not self._valid(db, thought.uid, json.loads(thought.evidence)):
                if threading.current_thread() is self.box._thread:
                    with self.box._sql, self.box.db:
                        self.box.db.execute('DELETE FROM visits WHERE id=?', (thought.id,))
            else:
                valid.append(thought)
        return valid

    def next(self):
        if not self.enabled() or not self.ready:
            return
        now = base._now()
        with self.box._sql, self.box.db:
            self.box.db.execute('DELETE FROM visits WHERE due<?', (now-LIFETIME,))
            rows = self.box.db.execute("""SELECT id,uid,why,due,made,evidence,tries FROM visits
                WHERE status='pending' AND due<=? AND retry<=? ORDER BY due,rowid""", (now, now)).fetchall()
        if not rows or not self._awake(now) or fatigue.meter(self.app).blocked(now):
            return
        pool = self.box.pool()
        pool.background = True
        if mate_live.quiet(pool.usage(now)):
            return
        groups = {}
        for row in rows:
            groups.setdefault(row[1], []).append(Thought(*row))
        refreshed = False
        for uid, thoughts in groups.items():
            with self._group_db() as db:
                thoughts = self._valid_thoughts(db, thoughts, now)
                if not thoughts or not self._room_left(uid, now) or cards.hidden(db, uid):
                    continue
                cutoff = max(self.box._cutoff(uid), cards.cutoffs(db).get(uid, -1))
                recent, refs = _recent(self.app, db, uid, min(t.made for t in thoughts), now, cutoff)
            if not refreshed:
                if not self._friends():
                    return
                refreshed = True
            if self._eligible(uid):
                return Opening(self, pool, uid, thoughts, now, recent, refs, cutoff)


class Opening:
    """A tentative turn has no inbox row. Reservation and retry exclusion commit together."""
    def __init__(self, store, pool, uid, thoughts, now, recent, refs, cutoff):
        self.store, self.box, self.pool = store, store.box, pool
        self.uid, self.thoughts, self.refs, self.cutoff = uid, thoughts, refs, cutoff
        self.why = '；'.join(t.why for t in thoughts)
        self.extra = recent
        wire = store.app.transport
        self.job = SimpleNamespace(uid=uid, mid=base.VISIT_PREFIX+secrets.token_hex(16), ts=now,
            queued=base.time.monotonic(), wire=wire, generation=wire.generation,
            epoch=self.box._epoch[uid], text='', quoted='', notice='', images=[], video=False,
            raw=None, display_only=False, rows=[])
        self.reserved = self.cancelled = False

    def prompt(self, now, zone):
        day = localtime.day(min(t.made for t in self.thoughts), zone)
        when = {0:'今天', 1:'昨天', 2:'前天'}.get((localtime.day(now, zone)-day).days,
                                              f'{day.month}月{day.day}日')
        return OPENING.format(why=self.why, when=when)

    def current(self):
        store, uid, now = self.store, self.uid, base._now()
        if (self.cancelled or any(t.due > now for t in self.thoughts)
                or not store._awake(now) or not store._eligible(uid) or mate_live.quiet(self.pool.usage(now))
                or not store._room_left(uid, now, self.job.mid if self.reserved else '')):
            return False
        with store._group_db() as db:
            if (cards.hidden(db, uid) or max(self.box._cutoff(uid), cards.cutoffs(db).get(uid, -1)) != self.cutoff
                    or store._valid_thoughts(db, self.thoughts, now) != self.thoughts
                    or any(room not in store.app.rooms or _withdrawn(store.app, db, room, mid)
                           for room, mid in self.refs)):
                return False
        with self.box._sql:
            return all(self.box.db.execute('SELECT 1 FROM visits WHERE id=?', (t.id,)).fetchone()
                       for t in self.thoughts)

    def reserve(self):
        box, j = self.box, self.job
        with box._sql, box._lock, box.db:
            if box._pending or not self.store.enabled():
                return False
            if self.reserved:
                return True
            if not all(box.db.execute("SELECT 1 FROM visits WHERE id=? AND status='pending'",
                                      (t.id,)).fetchone() for t in self.thoughts):
                return False
            j.ts = base._now()
            box.db.executemany("UPDATE visits SET status='sending' WHERE id=?", [(t.id,) for t in self.thoughts])
            box.db.execute("INSERT INTO inbox VALUES(?,?,?,'','sending','',?,NULL)", (j.uid,j.mid,j.ts,j.ts))
            box.db.execute('INSERT OR REPLACE INTO visit_wait VALUES(?,?)', (box._key(j.uid), j.ts))
            box._keep_person(j)
            box.db.execute('INSERT INTO inbox_tools VALUES(?,?,?,?)',
                           (j.uid, j.mid, j.ts, json.dumps(['想起：'+self.why])))
        self.reserved = True
        return True

    def finish(self, status):
        box, j = self.box, self.job
        now = base._now()
        self.cancelled = True
        if not self.reserved and status == 'skipped' and (
                not j.wire.connected or j.wire.generation != j.generation):
            status = 'failed'
        with box._sql, box.db:
            if self.reserved:
                if status in ('sent', 'unknown'):
                    box.db.execute('UPDATE inbox SET status=? WHERE uid=? AND mid=?', (status,j.uid,j.mid))
                else:
                    # A definite refusal before delivery. An exception or a missing
                    # receipt never enters this branch.
                    box.db.execute('DELETE FROM inbox WHERE uid=? AND mid=?', (j.uid,j.mid))
                    box.db.execute('DELETE FROM inbox_tools WHERE uid=? AND mid=?', (j.uid,j.mid))
                    box.db.execute('DELETE FROM visit_wait WHERE peer=?', (box._key(j.uid),))
                    if box._pending:
                        status = 'skipped'
            for t in self.thoughts:
                if status == 'skipped':
                    box.db.execute("UPDATE visits SET status='pending' WHERE id=?", (t.id,))
                elif status == 'failed' and t.tries+1 < ATTEMPTS:
                    box.db.execute("UPDATE visits SET status='pending',tries=tries+1,retry=? WHERE id=?",
                                   (now+RETRY,t.id))
                else:
                    box.db.execute('DELETE FROM visits WHERE id=?', (t.id,))
