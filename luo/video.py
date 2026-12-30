"""Short-lived silent video previews, shared by group and private mate turns."""
from collections import OrderedDict, deque
from dataclasses import dataclass, field, replace
import base64
from itertools import count
import logging
import re
import threading
import time

from platforms import capabilities
from . import preview_image, scene
from .timeline import VIDEO_MARKER, key

_LOG = logging.getLogger(__name__)
_WAIT = 15
_MISSING = '有段视频没加载出来，别猜视频里是什么。'
_MISSING_PHOTO = '有张图没加载出来，别猜图里是什么。'
_PHOTO = re.compile(r'\[图([A-D])\]')


def wait_seconds():
    if capabilities.media().supervisor_binding:
        from windows.media import VIDEO_REPLY_WAIT, video_budget_available

        if video_budget_available():
            return VIDEO_REPLY_WAIT
    return _WAIT


@dataclass(eq=False, repr=False)
class _Entry:
    stamp: float
    sent: int
    done: threading.Event = field(default_factory=threading.Event)
    films: tuple = ()
    size: int = 0
    positions: tuple = ()


class Previews:
    """Only this worker calls the blocking ClipStore.get. No SQLite or chat lock on that path."""
    def __init__(self, timeline):
        self.timeline = timeline
        self.lock = threading.Lock()
        self.items = OrderedDict()
        self.queue = deque()
        self.running = False

    def _remove(self, owner):
        entry = self.items.pop(owner)
        entry.films = ()
        entry.done.set()

    def drop(self, scope=None, mid=None, *, cutoff=None):
        with self.lock:
            for owner in list(self.items):
                if ((scope is None or owner[0] == scope) and (mid is None or owner[1] == mid)
                        and (cutoff is None or self.items[owner].sent <= cutoff)):
                    self._remove(owner)
            self.queue = deque(job for job in self.queue if not job[1].done.is_set())

    def _trim(self):
        paused = getattr(self.timeline.app,'manual',{}).get('mediaPaused')
        cutoff = time.monotonic() - 600
        while self.items:
            first = next(iter(self.items))
            if (not paused and self.items[first].stamp > cutoff and len(self.items) <= 24
                    and sum(item.size for item in self.items.values()) <= 24*1024**2):
                break
            self._remove(first)
        return not paused

    def trim(self):
        with self.lock:
            self._trim()

    def get(self, scope, mid):
        with self.lock:
            self._trim()
            return self.items.get((scope,mid))

    def submit(self, scope, mid, allowed):
        log = self.timeline
        owner, ref = (scope,mid), key(scope,mid)
        with log.lock:
            row = log.rows.get(ref,{})
            if row.get('deleted'):
                return
            urls, positions = [], []
            for i,part in enumerate(row.get('parts',())):
                if part['kind'] == 'video':
                    positions.append(len(urls)+part.get('typed_before',0))
                    urls.append(log.media.get((ref,i)))
        if not any(urls):
            _LOG.warning('视频画面未读取：没有可用片段')
            return
        with self.lock:
            if not self._trim() or owner in self.items:
                return
            if len(self.queue) >= 6:
                _LOG.warning('视频画面未读取：队列已满')
                return
            entry = self.items[owner] = _Entry(time.monotonic(),row['ts'],positions=tuple(positions))
            self._trim()
            self.queue.append((owner,entry,urls,allowed))
            if not self.running:
                self.running = True
                try:
                    threading.Thread(target=self._run, name='video-stills', daemon=True).start()
                except RuntimeError:
                    self.running = False
                    self.queue.pop()
                    self._remove(owner)
                    _LOG.warning('视频画面未读取：无法启动取帧')

    def _run(self):
        while True:
            with self.lock:
                if not self.queue:
                    self.running = False
                    return
                job = self.queue.popleft()
            self._prepare(*job)

    def _prepare(self, owner, entry, urls, allowed):
        def current():
            return self.get(*owner) is entry and allowed()
        try:
            for url in urls[:3]:
                if not current():
                    return
                clip = self.timeline.clips.get(url) if url else None
                if not current():
                    return
                variants = {}
                if clip and clip[1].startswith('video/'):
                    preview_image.film(clip[0], alternatives=variants)
                else:
                    _LOG.warning('视频画面未读取：片段不可用')
                film = {n:tuple('data:image/jpeg;base64,'+base64.b64encode(p).decode('ascii')
                                for p in pics) for n,pics in variants.items()}
                if not current():
                    return
                with self.lock:
                    if self.items.get(owner) is not entry:
                        return
                    entry.films += (film,)
                    entry.size += sum(len(pic) for pics in film.values() for pic in pics)
                    self._trim()
        except Exception:
            _LOG.warning('视频画面未读取：处理失败')
        finally:
            entry.done.set()


def relevant(view, trigger):
    """New lines, the trigger and their quotes, including quotes outside the window."""
    mids = set()
    for line in view.lines:
        if line.who != 'self' and (line.new or line.mid == trigger):
            if VIDEO_MARKER.search(line.text):
                mids.add(line.mid)
            if line.quote_mid:
                mids.add(line.quote_mid)
    return mids


def pending(store, scope, mids):
    return {mid:item for mid in mids if (item := store.get(scope,mid)) and not item.done.is_set()}


def waiting(store, scope, watched):
    return any(store.get(scope,mid) is item and not item.done.is_set() for mid,item in watched.items())


def attach(view, photos, store, scope, trigger, zone, first=()):
    """Allocate three slots, relabel the transcript and return the entries used for revocation."""
    if store:
        store.trim()
    focus = relevant(view, trigger)
    by_mid = {line.mid:line.text for line in view.lines if line.who != 'self'}
    for line in view.lines:
        if line.reply_hint and line.quote_mid:
            by_mid.setdefault(line.quote_mid,line.reply_hint)
    asker = next((line.who for line in view.lines if line.mid == trigger),None)
    priority = [*first, trigger, *(line.quote_mid for line in view.lines if line.mid == trigger and line.quote_mid),
                *(line.mid for line in reversed(view.lines) if line.who == asker and line.new),
                *(mid for mid in reversed(by_mid) if mid in focus), *reversed(by_mid)]
    images, labels, used, pictures = [], {}, {}, []
    missing = False
    for mid in dict.fromkeys(priority):
        text = by_mid.get(mid,'')
        for (old,owner,index), pic in zip(view.images,photos):
            if owner == mid and len(images) < 3 and pic:
                tag = chr(65+len(images))
                images.append(pic)
                pictures.append((tag,mid,index))
                labels[mid,old] = f'[图{tag}]'
        markers = len(VIDEO_MARKER.findall(text))
        if not markers:
            continue
        entry = store.get(scope,mid) if store else None
        films = entry.films if entry else ()
        # Only structured segments consume a preview. Typed [视频] remains plain text.
        positions = entry.positions if entry and entry.positions else range(markers)
        for i,position in enumerate(positions):
            if position >= markers:
                break
            film = films[i] if i<len(films) else {}
            capacity = max((n for n in film if n <= 3-len(images)),default=0)
            if not capacity:
                missing |= mid in focus or entry is not None
                continue
            tags = ''.join('图'+chr(65+len(images)+j) for j in range(len(film[capacity])))
            labels[mid,position] = f'[视频：{tags}]'
            images.extend(film[capacity])
            used[mid] = entry

    def render(mid, text):
        text = _PHOTO.sub(lambda m: labels.get((mid,m[1]),'[图]'),text)
        slots = count()
        return VIDEO_MARKER.sub(lambda _: labels.get((mid,next(slots)),'[视频]'),text)

    lines = tuple(replace(line,text=render(line.mid,line.text),
                          reply_hint=render(line.quote_mid,line.reply_hint)) for line in view.lines)
    stop = len(view.settled)*scene._BLOCK
    if used and stop:
        stop = next((i for i,line in enumerate(lines[:stop])
                     if line.mid in used or line.quote_mid in used), stop)
    view = replace(view,lines=lines,images=tuple(pictures),
                   **scene._partition(list(scene._render_rows(lines,zone)), stop))
    return view, images, used, missing
