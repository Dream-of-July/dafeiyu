"""What QQ hears in a voice message, written into the message it came with.

QQ turns the voice into text itself. The text joins the transcript only: it never counts as typed
text, so it cannot approve a permission, stop her or start a command."""
from collections import OrderedDict, deque
from contextlib import closing
from dataclasses import dataclass, field
import logging
import re
import sqlite3
import threading
import time
import unicodedata

from . import memory, storage

_LOG = logging.getLogger(__name__)
RETRY = 1, 2, 4, 8, 15  # QQ refuses a voice for a moment after it arrives, then takes the same request.
WAIT = 22  # SnowLuma waits 20 seconds for QQ's own recognition.
KINDS = frozenset(('record', 'audio', 'voice'))
PLAIN = '[语音]'
UNHEARD = re.compile(r'\[语音\]')
HEARD = re.compile(r'\[语音，转成文字：([^\]]*)\]')
MISSING = '有条语音没转成文字，别猜里面说了什么。'
NOTE = '语音里的字是 QQ 自动转的，可能有错字，读着不通就按音近的猜，还是不懂就问。'


def spoken(message):
    """Only a real top-level voice segment. A forwarded one has another message id."""
    return type(message) is list and any(type(p) is dict and p.get('type') in KINDS for p in message)


def clean(text):
    if not isinstance(text, str):
        return ''
    text = ''.join(' ' if c.isspace() else c for c in text if c.isspace() or unicodedata.category(c)[0] != 'C')
    text = ' '.join(text.translate(str.maketrans('[]【】', '（）（）')).split())
    return text if len(text) <= 600 else text[:599] + '…'


def typed(body):
    """The stored line without what was only spoken."""
    return HEARD.sub(PLAIN, body)


def fill(body, text):
    return UNHEARD.sub(lambda _: f'[语音，转成文字：{text}]', body, count=1)


@dataclass(eq=False, repr=False)
class _Entry:
    stamp: float
    sent: int
    done: threading.Event = field(default_factory=threading.Event)
    text: str = ''


class Transcripts:
    """Two workers ask QQ. No chat lock is held while they wait."""
    def __init__(self, timeline):
        self.timeline = timeline
        self.lock = threading.Lock()
        self.items = OrderedDict()
        self.queue = deque()
        self.workers = 0

    def _remove(self, owner):
        entry = self.items.pop(owner)
        entry.text = ''
        entry.done.set()

    def drop(self, scope=None, mid=None, *, cutoff=None):
        with self.lock:
            for owner in list(self.items):
                if ((scope is None or owner[0] == scope) and (mid is None or owner[1] == mid)
                        and (cutoff is None or self.items[owner].sent <= cutoff)):
                    self._remove(owner)
            self.queue = deque(job for job in self.queue if not job[1].done.is_set())

    def get(self, scope, mid):
        with self.lock:
            return self.items.get((scope, mid))

    def submit(self, room, uid, mid, sent, allowed):
        from .timeline import channel
        uid = str(uid)
        owner = channel(room, None if room else uid), mid
        with self.lock:
            while self.items and (len(self.items) >= 48 or
                                  next(iter(self.items.values())).stamp < time.monotonic() - 600):
                self._remove(next(iter(self.items)))
            self.queue = deque(job for job in self.queue if not job[1].done.is_set())
            if owner in self.items or len(self.queue) >= 8:
                return
            entry = self.items[owner] = _Entry(time.monotonic(), sent)
            self.queue.append((owner, entry, room, uid, allowed))
            if self.workers < 2:
                self.workers += 1
                try:
                    threading.Thread(target=self._run, name='voice-text', daemon=True).start()
                except RuntimeError:
                    self.workers -= 1
                    self.queue.pop()
                    self._remove(owner)

    def _run(self):
        while True:
            with self.lock:
                if not self.queue:
                    self.workers -= 1
                    return
                job = self.queue.popleft()
            self._hear(*job)

    def _hear(self, owner, entry, room, uid, allowed):
        from . import onebot
        log = self.timeline

        def current():
            return self.get(*owner) is entry and allowed() and not log.withdrawn(room, uid, owner[1])
        try:
            if not current():
                return
            for pause in (*RETRY, None):
                try:
                    text = clean(log.app.transport.voice_text(room, uid, owner[1], current))
                    break
                except onebot.Rejected:
                    # QQ often refuses a short voice that has only just arrived.
                    if pause is None or entry.done.wait(pause) or not current():
                        raise
            if text and current() and self._save(room, uid, owner[1], entry.sent, text):
                with self.lock:
                    if self.items.get(owner) is entry:
                        entry.text = text
        except Exception as exc:
            _LOG.warning('语音没转成文字：%s', type(exc).__name__)
        finally:
            entry.done.set()

    def _save(self, room, uid, mid, sent, text):
        app = self.timeline.app
        if not room:
            return app.inbox.heard(uid, mid, text)
        for attempt in range(3):
            try:
                with closing(storage.connect(app.path, timeout=2)) as db, db:
                    db.execute('BEGIN IMMEDIATE')
                    row = db.execute("""SELECT l.body,h.user FROM lines l LEFT JOIN handles h
                        ON h.room=l.room AND l.speaker='p'||h.id
                        WHERE l.room=? AND l.mid=? AND l.side='human'""", (room, mid)).fetchone()
                    from . import cards
                    if (row is None or row[1] != uid or not UNHEARD.search(row[0])
                            or memory.withdrawn(db, room, mid) or cards.cleared(db, uid, sent)):
                        return False
                    db.execute('UPDATE lines SET body=? WHERE room=? AND mid=?', (fill(row[0], text), room, mid))
                    return True
            except sqlite3.OperationalError:
                if attempt == 2:
                    raise
                time.sleep(.3)


def relevant(view, trigger):
    """The voice she is asked about: the trigger, what it quotes and what the same person just said."""
    asker = next((line.who for line in view.lines if line.mid == trigger), None)
    quoted = next((line.quote_mid for line in view.lines if line.mid == trigger), '')
    return {line.mid: line.text for line in view.lines if line.who != 'self' and
            (line.mid in (trigger, quoted) or line.new and line.who == asker)}


def unheard(view, trigger):
    return {mid for mid, text in relevant(view, trigger).items() if UNHEARD.search(text)}


def hint(view, trigger):
    texts = relevant(view, trigger).values()
    return '\n'.join(filter(None, (MISSING if any(map(UNHEARD.search, texts)) else '',
                                   NOTE if any(map(HEARD.search, texts)) else '')))
