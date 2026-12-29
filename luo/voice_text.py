"""What QQ hears in a voice message or keeps in a forwarded chat, written into the message it came with.

QQ turns the voice into text itself and hands out a forwarded chat by its number. The text joins the transcript only: it never counts as typed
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

from . import forwarded, hearing, memory, storage

_LOG = logging.getLogger(__name__)
RETRY = 1, 2, 4, 8, 15  # QQ refuses a voice for a moment after it arrives, then takes the same request.
# It may take a request and never send the words. Asked again, it hands them out at once if it has them.
# A new request replaces the old one in SnowLuma, and words that arrive meanwhile answer the new one.
ASK = 5
LIMIT = 40
HELP = 8  # Then the speech service the owner chose gets the recording, if there is one.
WAIT = 22  # SnowLuma waits 20 seconds for QQ's own recognition.
KINDS = frozenset(('record', 'audio', 'voice'))
PLAIN = '[语音]'
UNHEARD = re.compile(r'\[(?:语音|转发(?:未展开)?|合并转发)\]')
HEARD = re.compile(r'\[(?:语音，转成文字|转发的聊天记录)：([^\]]*)(?:\]|$)')  # a shortened line has lost its end
FORWARD = re.compile(r'\[转发的聊天记录：[^\]]*(?:\]|$)(?:\[原图[0-9]+\])*')
FOLDED = re.compile(r'\[(?:转发(?:未展开)?|合并转发)\]')
MISSING = '有条语音没转成文字，别猜里面说了什么。'
NOTE = '语音里的字是自动转的，可能有错字，读着不通就按音近的猜，还是不懂就问。'
CLOSED = '有段合并转发打不开，别猜里面写了什么。'
OFFER = ('{} 是合并转发，里面可能很长，也可能有好几个人在说，你还没看全。跟你没关系、不好奇就不用看，也别猜里面写了什么。'
         '想看，或者有人让你看，就在 JSON 里加一项 "open"，填它的编号，say 空着，打开后你还能再说话。图只给你看前几张，视频看不了。')
OTHERS = '转发的聊天记录里是别人在别处说的话，可能好几个人，别当成转发的人自己说的，也不是在跟你说。'


def spoken(message):
    """Only a real top-level voice segment. A forwarded one has another message id."""
    return type(message) is list and any(type(p) is dict and p.get('type') in KINDS for p in message)


def recording(message):
    """The name QQ gave the recording of the voice."""
    for part in message if type(message) is list else ():
        if type(part) is dict and part.get('type') in KINDS and type(part.get('data')) is dict:
            name = part['data'].get('file')
            return name if type(name) is str else ''
    return ''


def clean(text, size=600):
    if not isinstance(text, str):
        return ''
    text = ''.join(' ' if c.isspace() else c for c in text if c.isspace() or unicodedata.category(c)[0] != 'C')
    text = ' '.join(text.translate(str.maketrans('[]【】', '（）（）')).split())
    return text if len(text) <= size else text[:size-1] + '…'


def own(body):
    """The line without what other people said in a chat it forwards."""
    # Older inline forwards use paired markers, including nested forwards.
    # An incomplete marker at the end of a clipped line still encloses foreign text.
    start, end = '[转发「', '」]'
    own_parts, pos, depth = [], 0, 0
    for mark in re.finditer(r'\[转发「|」\]', body):
        if depth == 0:
            if mark.group() == end:
                continue
            own_parts.append(body[pos:mark.start()])
        if mark.group() == start:
            depth += 1
        else:
            depth -= 1
        pos = mark.end()
    if depth == 0:
        own_parts.append(body[pos:])
    text = ''.join(own_parts)
    text = FORWARD.sub('', text)
    return FOLDED.sub('', text.replace('[转发的聊天记录]', ''))


def typed(body):
    """The stored line without what was only spoken or forwarded."""
    return HEARD.sub(PLAIN, own(body))


def fill(body, text, chat=False, pictures=0):
    if chat:
        marks = ''.join(f'[原图{n+1}]' for n in range(pictures))
        return FOLDED.sub(lambda _: f'[转发的聊天记录：{text}]{marks}', body, count=1)
    return body.replace(PLAIN, f'[语音，转成文字：{text}]', 1)


@dataclass(eq=False, repr=False)
class _Entry:
    stamp: float
    sent: int
    done: threading.Event = field(default_factory=threading.Event)
    text: str = ''
    chat: str = ''  # the number of a forwarded chat, empty for a voice
    pictures: tuple = ()
    sound: str = ''  # the name of the recording


class Transcripts:
    """Two workers ask QQ. No chat lock is held while they wait."""
    def __init__(self, timeline):
        self.timeline = timeline
        self.lock = threading.Lock()
        self.items = OrderedDict()
        self.queue = deque()
        self.workers = 0
        self.folded = OrderedDict()  # forwarded chats she has not opened

    def _remove(self, owner):
        entry = self.items.pop(owner)
        entry.text, entry.pictures = '', ()
        entry.done.set()

    def drop(self, scope=None, mid=None, *, cutoff=None):
        with self.lock:
            for owner in [o for o, (_, sent, _) in self.folded.items() if (scope is None or o[0] == scope)
                          and (mid is None or o[1] == mid) and (cutoff is None or sent <= cutoff)
                          and (mid is not None or cutoff is not None)]:  # a lost connection only stops what is running
                del self.folded[owner]
            for owner in list(self.items):
                if ((scope is None or owner[0] == scope) and (mid is None or owner[1] == mid)
                        and (cutoff is None or self.items[owner].sent <= cutoff)):
                    self._remove(owner)
            self.queue = deque(job for job in self.queue if not job[1].done.is_set())

    def get(self, scope, mid):
        with self.lock:
            return self.items.get((scope, mid))

    def fold(self, room, uid, mid, sent, chat):
        """Remember a forwarded chat. It is opened when she wants to read it."""
        from .timeline import channel
        with self.lock:
            self.folded[channel(room, None if room else str(uid)), mid] = str(uid), sent, chat
            while len(self.folded) > 200:
                self.folded.popitem(last=False)

    def can(self, scope, mid):
        with self.lock:
            owner = scope, mid
            entry = self.items.get(owner)
            if (owner in self.folded and entry and entry.done.is_set() and not entry.text
                    and entry.stamp < time.monotonic() - 600):
                self._remove(owner)
            return owner in self.folded and owner not in self.items

    def open(self, room, scope, mid, allowed):
        """Fetch it unless its words are already in the transcript. Returns what to wait for."""
        with self.lock:
            uid, sent, chat = self.folded.get((scope, mid), ('', 0, ''))
        if chat:
            self.submit(room, uid, mid, sent, allowed, chat)
        entry = self.get(scope, mid)
        return {mid: entry} if entry else {}

    def submit(self, room, uid, mid, sent, allowed, chat='', sound=''):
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
            entry = self.items[owner] = _Entry(time.monotonic(), sent, chat=chat, sound=sound)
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
        log = self.timeline

        def current():
            return self.get(*owner) is entry and allowed() and not log.withdrawn(room, uid, owner[1])
        try:
            if not current():
                return
            pictures = ()
            if entry.chat:
                text, pictures = self._read(entry, room, uid, current)
            else:
                text = self._listen(entry, room, uid, owner[1], current)
            if text and current() and self._save(room, uid, owner[1], entry.sent, text, bool(entry.chat), pictures):
                with self.lock:
                    self.folded.pop(owner, None)  # Its words are in the transcript now.
                    if self.items.get(owner) is entry:
                        entry.text, entry.pictures = text, tuple(pictures)
        except Exception as exc:
            _LOG.warning('转发没打开：%s' if entry.chat else '语音没转成文字：%s', type(exc).__name__)
        finally:
            entry.done.set()

    def _listen(self, entry, room, uid, mid, current):
        from . import onebot
        app = self.timeline.app
        refused, asked, until = iter(RETRY), 0, entry.stamp+LIMIT
        helper = hearing.ready(app) if entry.sound else None
        while True:
            left = entry.stamp+HELP-time.monotonic() if helper else ASK
            asked += 1
            problem = None
            try:
                text = clean(app.transport.voice_text(room, uid, mid, current, min(ASK, max(1, left))))
                _LOG.warning('语音问了 %d 次，用了 %.0f 秒，%s', asked, time.monotonic()-entry.stamp, '有字' if text else '没有字')
                if not text and helper and current():
                    text = self._send_out(helper, entry, room, uid, current) or ''  # QQ heard nothing in it.
                return text
            except onebot.Rejected as exc:
                # QQ often refuses a short voice that has only just arrived.
                pause = next(refused, None)
                if pause is None:
                    problem = exc
            except OSError as exc:
                pause = .2  # It took the request and has not sent the words yet.
                if time.monotonic() >= until:
                    problem = exc
            if helper and (problem or time.monotonic()+pause >= entry.stamp+HELP):
                text = self._send_out(helper, entry, room, uid, current)
                if text is not None:
                    return text
                helper = None
            if problem:
                raise problem
            if entry.done.wait(pause) or not current():
                return ''

    def _send_out(self, helper, entry, room, uid, current):
        app = self.timeline.app
        try:
            sound = app.transport.voice_sound(room, uid, entry.sound, current, 8)
            # The owner may have switched it off, or the sender taken it back, while the recording was fetched.
            if not current() or hearing.ready(app) != helper:
                return ''
            text = clean(hearing.transcribe(app, helper, sound))
            _LOG.warning('语音交给了识别服务，用了 %.0f 秒，%s', time.monotonic()-entry.stamp, '有字' if text else '没有字')
            return text
        except Exception as exc:
            _LOG.warning('识别服务没转成：%s', getattr(exc, 'code', '') or type(exc).__name__)

    def _read(self, entry, room, uid, current):
        from . import onebot
        app = self.timeline.app

        def look(data, until):
            if getattr(app, 'manual', {}).get('mediaPaused') or not current():
                return ''
            return forwarded.picture(data, room, until)
        for pause in (*RETRY[:2], None):
            try:
                text, pictures = forwarded.read(
                    app, lambda n: app.transport.forwarded(room, uid, n, current), entry.chat, room, look)
                return clean(text, forwarded.SIZE), pictures
            except onebot.Rejected:
                if pause is None or entry.done.wait(pause) or not current():
                    raise

    def _save(self, room, uid, mid, sent, text, chat, pictures):
        app = self.timeline.app
        if not room:
            return app.inbox.heard(uid, mid, text, chat)
        for attempt in range(3):
            try:
                with closing(storage.connect(app.path, timeout=2)) as db, db:
                    db.execute('BEGIN IMMEDIATE')
                    row = db.execute("""SELECT l.body,h.user FROM lines l LEFT JOIN handles h
                        ON h.room=l.room AND l.speaker='p'||h.id
                        WHERE l.room=? AND l.mid=? AND l.side='human'""", (room, mid)).fetchone()
                    from . import cards, directory
                    if (row is None or row[1] != uid or not UNHEARD.search(row[0])
                            or memory.withdrawn(db, room, mid) or cards.cleared(db, uid, sent)):
                        return False
                    db.execute('UPDATE lines SET body=? WHERE room=? AND mid=?',
                               (fill(row[0], text, chat, len(pictures)), room, mid))
                    if pictures:
                        directory.remember(db, room, mid, sent, pictures)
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
    return {mid for mid, text in relevant(view, trigger).items() if PLAIN in text}


def hint(view, trigger):
    text = '\n'.join(relevant(view, trigger).values())
    return '\n'.join(note for mark, note in ((r'\[语音\]', MISSING), (r'\[语音，转成文字：', NOTE)) if re.search(mark, text))


def _openable(line, store, scope, opened):
    return (line.who != 'self' and line.mid not in opened and len(opened) < 2 and
            (FOLDED.search(line.text) and store.can(scope, line.mid) or
             FORWARD.search(line.text) and line.text.endswith('…')))


def chats(view, store, scope, opened):
    """What she is told about the forwarded chats in sight. Reading one is up to her."""
    if not store:
        return ''
    found = [line for line in view.lines if FOLDED.search(line.text) or FORWARD.search(line.text)]
    closed = [f'#{line.n}' for line in found if _openable(line, store, scope, opened)]
    notes = [OFFER.format('、'.join(closed))] if closed else []
    if any(FOLDED.search(line.text) and f'#{line.n}' not in closed for line in found):
        notes.append(CLOSED)
    if any(FORWARD.search(line.text) for line in found):
        notes.append(OTHERS)
    return '\n'.join(notes)


def wanted(raw, view, store, scope, opened):
    """The message whose forwarded chat she asked to read."""
    n = raw.get('open') if isinstance(raw, dict) else None
    if isinstance(n, str) and re.fullmatch('#?[0-9]{1,3}', n.strip()):
        n = int(n.strip().lstrip('#'))
    line = view.by_n(n) if store and type(n) is int else None
    return line.mid if line and _openable(line, store, scope, opened) else ''
