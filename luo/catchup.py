"""What was said in her groups while she was not connected.

QQ keeps it. After every new connection the part between the last message she took in and the new
connection is read once and stored as history. She knows what happened, and nothing in it makes her answer."""
from contextlib import closing
import logging
import sqlite3
import threading
import time

from . import bridge, live, storage

_LOG = logging.getLogger(__name__)
HOURS = 12
KEEP = 200     # messages for each group
PAGES = 40     # requests for each group and try
MARGIN = 120   # the last moments before a line drops are often lost as well
HOLD = 15      # an answer waits this long for the background, no longer
STORE = 120
AGAIN = 0, 5, 30, 120, 600  # QQ may still be getting ready
FRESH = 1800   # for this long she sees more of it than usual


class Catchup:
    def __init__(self, app):
        self.app = app
        self.lock = threading.Lock()
        self.turn = threading.Lock()
        self.reading, self.back = {}, {}

    def start(self, wire):
        """Called on the reader thread, before the first new message goes on."""
        since = wire.since
        backlog = getattr(getattr(self.app, 'inbox', None), 'backlog', None)
        if backlog is not None:
            try:
                backlog.start(wire)
            except Exception:
                pass  # A missing or invalid private configuration must not stop group history.
        rooms = [room for room in self.app.transport.rooms if self.app.live_allowed(room)]
        with self.lock:
            self.reading = dict.fromkeys(rooms, time.monotonic())
        try:
            for room in rooms:
                self._gap(room, since)
        except sqlite3.OperationalError:
            pass  # Locked just now. It is asked again before the reading.
        try:
            threading.Thread(target=self._run, args=(wire, since, rooms), name='catch-up', daemon=True).start()
        except RuntimeError:
            with self.lock:
                self.reading.clear()

    def _gap(self, room, since):
        """Where the gap begins. Kept on disk until it is filled, whatever drops or restarts in between."""
        with closing(storage.connect(self.app.path, timeout=2)) as db, db:
            db.execute('CREATE TABLE IF NOT EXISTS away(room TEXT PRIMARY KEY, start INTEGER)')
            known = max((row[0] or 0 for row in db.execute(
                """SELECT max(ts) FROM lines WHERE room=? AND ts<? UNION ALL
                   SELECT max(ts) FROM live_turns WHERE room=? AND ts<?""", (room, since, room, since))), default=0)
            if not known:
                return None  # A group she has only just joined. What was said before is not hers.
            db.execute('INSERT OR IGNORE INTO away VALUES(?,?)', (room, known-MARGIN))
            return max(db.execute('SELECT start FROM away WHERE room=?', (room,)).fetchone()[0], since-HOURS*3600)

    def holding(self):
        now = time.monotonic()
        with self.lock:
            return {room for room, begun in self.reading.items() if now-begun < HOLD}

    def view(self, room, now):
        """A longer look back for the first while, so that the time she missed fits in."""
        with self.lock:
            first, until = self.back.get(room, (0, 0))
        if time.monotonic() >= until:
            return {}
        return dict(window=min(86399, max(2400, int(now)-first+1)), limit=120, chars=7500)

    def _run(self, wire, since, rooms):
        transport = self.app.transport

        def current():
            return transport._current is wire and transport.connected
        with self.turn:
            for pause in AGAIN:
                until = time.monotonic()+pause
                while current() and time.monotonic() < until:
                    transport.halt.wait(1)
                for room in rooms[:]:
                    def valid():
                        return current() and self.app.live_allowed(room)
                    try:
                        if valid() and self._room(room, since, valid):
                            rooms.remove(room)
                    except Exception as exc:
                        _LOG.warning('错过的群消息这次没补上：%s', type(exc).__name__)
                    with self.lock:
                        if transport._current is wire:
                            self.reading.pop(room, None)
                if not rooms or not current():
                    return

    def _new(self, room, rows):
        with closing(storage.connect(self.app.path, timeout=5)) as db:
            return [row for row in rows if not db.execute(
                """SELECT 1 FROM lines WHERE room=? AND mid=? UNION ALL
                   SELECT 1 FROM live_turns WHERE room=? AND mid=? AND NOT """ + live.BROKEN, (room, row['message_id'])*2).fetchone()]

    def _room(self, room, since, valid):
        """True when nothing is left to read."""
        start = self._gap(room, since)
        if start is None:
            return True
        found, whole = self._read(room, start, since, valid)
        found = self._new(room, found[-KEEP:])
        if not valid():
            return False
        worker = self.app.live
        dropped = worker._dropped
        taken = [row for row in found if worker.submit(row, history=True)]
        whole &= worker._dropped == dropped
        if taken:
            with self.lock:
                self.back[room] = taken[0]['time'], time.monotonic()+FRESH
            left, until = {(room, row['message_id']) for row in taken}, time.monotonic()+STORE
            while valid() and time.monotonic() < until:
                with worker._cv:
                    if left.isdisjoint(worker._pending):
                        break
                time.sleep(.05)
            missing = len(self._new(room, taken))
            whole &= not missing
            _LOG.info('补看了 %d 条错过的群消息', len(taken)-missing)
        if whole:
            with closing(storage.connect(self.app.path, timeout=5)) as db, db:
                db.execute('DELETE FROM away WHERE room=?', (room,))
        return whole

    def _read(self, room, start, since, valid):
        """What was said in between, oldest first, and whether that is all of it."""
        def fetch(mid, older):
            return [row for row in map(self._event, self.app.transport.history(room, valid, mid, older)) if row]
        rows, whole = self.pages(fetch, start, since, valid)
        own = self.app.transport.bot
        return [row for row in rows if row['time'] <= since and row['group_id'] == room
                and row['user_id'] != own], whole

    @staticmethod
    def pages(fetch, start, since, valid, *, quiet=False):
        rows, pages, whole = {}, PAGES, True

        def page(mid='', older=True):
            nonlocal pages, whole
            if not valid() or not pages:
                raise OSError('unfinished')
            pages -= 1
            got = fetch(mid, older)
            for row in got:
                first = rows.setdefault(row['message_id'], row)
                if first['time'] != row['time']:
                    whole = False
            return got

        newest = page()
        if not newest:
            return [], False
        newest = newest[-1]
        try:
            # QQ itself may have been closed too. The rest then comes after its newest message.
            while newest['time'] <= since:
                later = page(newest['message_id'], older=False)
                if not later or later[-1]['message_id'] == newest['message_id']:
                    break
                newest = later[-1]
            # Keep the cached messages, but only count the backward scan towards the limit.
            edge, scanned, floor = newest, {newest['message_id']}, start
            while edge['time'] > start and sum(rows[mid]['time'] <= since for mid in scanned) <= KEEP+50:
                earlier = page(edge['message_id'])
                scanned.update(row['message_id'] for row in earlier)
                if not earlier or earlier[0]['message_id'] == edge['message_id']:
                    break
                edge = earlier[0]
            else:
                floor = max(start, edge['time'])  # Earlier rows can be outside the paging limit.
            if any(rows[mid]['time'] >= floor for mid in rows.keys() - scanned):
                whole = False
        except Exception as exc:
            if not quiet:
                _LOG.warning('错过的群消息只补到一部分：%s', type(exc).__name__)
            whole = False
        return sorted((row for row in rows.values() if start <= row['time']),
                      key=lambda row: (row['time'], row['order'])), whole

    def _event(self, raw):
        """The shape of a live message. Her own lines stay in here, the paging needs them."""
        try:
            sender = raw.get('sender') if type(raw.get('sender')) is dict else {}
            mid, stamp, order = str(raw['message_id']), raw['time'], raw.get('message_seq')
            if not mid.lstrip('-').isdigit() or type(stamp) is not int or stamp <= 0:
                return None
            name = sender.get('card') or sender.get('nickname')
            uid = bridge._account(raw.get('user_id', sender.get('user_id')))
            if 'user_id' in sender and bridge._account(sender['user_id']) != uid:
                return None
            return dict(post_type='message', message_type='group', sub_type=raw.get('sub_type'),
                        anonymous=raw.get('anonymous'), self_id=self.app.transport.bot,
                        group_id=bridge._account(raw.get('group_id')), user_id=uid, _bot=bridge.bot_mark(raw,sender),
                        message_id=mid, time=stamp, message=raw.get('message'), order=order if type(order) is int else 0,
                        _display=name[:80] if isinstance(name, str) else '')
        except (AttributeError, KeyError, TypeError, ValueError):
            return None
