"""One clock for the studio. Only the meter and hashes of public titles go on disk."""
from hashlib import sha256
import json
import math
from pathlib import Path
import threading

from . import emoji_library, engine, localtime, mate, mate_text, rhythm

# Fixed point: 0.2 points, 1/60 and 3.5/60 are all exact.
POINT = 600
TOP, LOW = 100*POINT, 30*POINT
# What one reply costs. The more she is asked to talk, the longer she lasts.
REPLY = {'少主动': 5*POINT, '自然': 4*POINT, '更主动': 5*POINT//2}
_creation = threading.Lock()


def meter(app):
    with _creation:
        if not hasattr(app, '_fatigue'):
            app._fatigue = Meter(app)
        return app._fatigue


def awake(app, now):
    settings = getattr(app, 'settings', {})
    return rhythm.effective_phase(settings.get('schedule'), now, settings.get('timezone',localtime.DEFAULT),
                                  getattr(app,'online_until',0)) != 'sleep'


def cost(app):
    return REPLY[engine.initiative_level(getattr(app,'settings',{}).get('join',12)/100)]


class Meter:
    def __init__(self, app):
        self.app = app
        self.lock = threading.RLock()
        self.path = None
        self.active = 0
        self.serial = 0
        data = {}
        if getattr(app,'home',None):
            self.path = Path(app.home)/('fatigue-'+str(getattr(app,'bot',''))+'.json')
            try:
                if self.path.exists():
                    data = emoji_library._load(self.path)
                self._read(data)
                return
            except Exception:
                data = {}  # A damaged meter must never keep her from starting.
        self._read(data)

    def _read(self, data):
        self.pending = bool(data.get('pending',False))
        self.at = self.saved = int(data.get('at',0))
        self.points = max(0,min(TOP,int(data.get('points',0))))
        self.until = float(data.get('until',0))
        self.back = bool(data.get('back',False))
        self.previous = [str(x) for x in data.get('previous',[])][:3]

    def _save(self):
        if self.path:
            data = dict(at=self.at,pending=self.pending,points=self.points,until=self.until,back=self.back,previous=self.previous)
            emoji_library._write(self.path,json.dumps(data).encode())
            self.saved = self.at

    def _keep(self):
        """It changes every second. Once a minute on disk is enough."""
        if self.points and self.at-self.saved >= 60:
            self._save()

    def _start(self):
        if self.active:
            self.pending = True
            return
        self.pending = False
        if self.points <= LOW:
            return
        self.until = self.at + (self.points-LOW)/35
        feed = getattr(self.app,'browse',None)
        if feed and feed.active:
            feed.refresh()

    def _clear(self, now):
        if self.active:  # A turn on its way out must not send her to rest again.
            self.serial += 1
        if self.points or self.until or self.back or self.pending:
            self.points = self.until = 0
            self.pending = self.back = False
            self.at = now
            self._save()

    def reset(self, now):
        with self.lock:
            if self._tick(now):
                self._clear(self.at)

    def _tick(self, now):
        now = int(now)
        if now < self.at-900:  # The clock was put back: keep the points and what is left of the rest.
            if self.until:
                self.until -= self.at-now
            self.at = now
        now = max(self.at, now)
        on = getattr(self.app,'controls',{}).get('fatigue',True)
        if not on:
            self._clear(now)
            return False
        sleeping = not awake(self.app,now)
        online = now < getattr(self.app,'online_until',0)
        elapsed = now-self.at
        old = self.until, self.back, self.pending
        if self.pending and not self.active and not online:  # restarted during a turn
            self._start()
        if self.until:
            # There are at most twenty minute boundaries before the rest ends.
            # A night starting in a gap between polls takes over at that boundary.
            stop = min(now,self.until)
            night = next((t for t in range(self.at-self.at%60+60, int(stop)+1, 60)
                          if not awake(self.app,t)),None)
            rest = (night or stop)-self.at
            self.points = max(LOW,round(self.points-35*rest))
            elapsed -= rest
            if night or sleeping or online or now >= self.until:
                self.until = 0
                self.back = not (night or sleeping)
        self.points = max(0,round(self.points-10*elapsed))
        self.at = now
        if sleeping or online:
            self.pending = False
            if sleeping:
                self.back = False
        elif not self.until and not self.pending and self.points >= TOP:
            self._start()
        if old != (self.until,self.back,self.pending):
            self._save()
        return True

    def blocked(self, now):
        with self.lock:
            self._tick(now)
            return bool(self.until or self.pending)

    def state(self, now):
        with self.lock:
            on = self._tick(now)
            self._keep()
            return dict(on=on,value=round(self.points/POINT),resting=bool(self.until),until=math.ceil(self.until))

    def heard(self, now):
        with self.lock:
            if not self._tick(now) or self.until or not awake(self.app,now):
                return
            self.points = min(TOP,self.points+POINT//5)
            if self.points == TOP and self.at >= getattr(self.app,'online_until',0):
                self._start()
                self._save()
            self._keep()

    def begin(self, now, *, owner=False, urgent=False, normal=True):
        with self.lock:
            on = self._tick(now)
            if (self.until or self.pending) and not (owner or urgent):
                return None
            regular = on and not (self.until or self.pending)
            hint = ''
            if self.until and owner and not urgent:
                hint = mate_text.CALLED
            elif regular and normal and self.at >= getattr(self.app,'online_until',0):
                if self.points >= TOP-cost(self.app):  # this reply fills it
                    hint = mate_text.LAST
                elif self.points >= 70*POINT:
                    hint = mate_text.TIRED
            if regular:
                self.active += 1
            return Turn(self,regular,normal,hint)

    def _return(self):
        feed = getattr(self.app,'browse',None)
        items = feed.status()['items'] if feed else ()
        sources, titles, hashes = set(), [], []
        for distinct in (True, False):
            for row in items:
                source = row['source']
                title = ' '.join(mate._neutralise(row['title']).split())[:120]
                digest = sha256(title.encode()).hexdigest()
                if (not title or digest in self.previous or digest in hashes
                        or distinct and source in sources):
                    continue
                sources.add(source)
                hashes.append(digest)
                titles.append('「'+title+'」')
                if len(titles)==3:
                    break
            if len(titles)==3:
                break
        self.previous = hashes
        self.back = False
        self._save()
        return mate_text.BACK.format(titles='、'.join(titles)) if titles else mate_text.BACK_SHORT


class Turn:
    """Keep the same admission through retries, media waits, tools and every receipt."""
    def __init__(self, clock, regular, normal, hint):
        self.clock, self.regular, self.normal, self.hint = clock, regular, normal, hint
        self.serial = clock.serial
        self.requested = self.offered = self.answered = False
        self.back = None

    def tail(self, who):
        with self.clock.lock:
            if self.serial != self.clock.serial:
                return ''
            if self.back is None:
                self.back = self.clock._return() if self.regular and self.normal and self.clock.back else ''
            self.offered = self.hint == mate_text.TIRED
            return ''.join('\n\n'+s for s in (self.back,self.hint.format(who=who)) if s)

    def extract(self, raw):
        if isinstance(raw,dict):
            self.answered = True
            value = raw.pop('rest',None)
            self.requested |= self.offered and value is True

    def finish(self, now, sent):
        m = self.clock
        with m.lock:
            if not self.regular:
                return
            self.regular = False
            on = m._tick(now)
            m.active -= 1
            if not on or self.serial != m.serial:
                return
            if sent:
                m.points = min(TOP,m.points+cost(m.app))
            if (m.pending or self.requested or m.points == TOP or (sent or self.answered) and self.hint == mate_text.LAST
                    ) and awake(m.app,m.at) and m.at >= getattr(m.app,'online_until',0):
                m._start()
            if sent or m.until or m.pending:
                m._save()
