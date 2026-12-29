"""In-memory room attention policy driven by the caller's clock."""
from collections import Counter, OrderedDict, deque
from dataclasses import dataclass, field
from datetime import datetime, time, timedelta
from itertools import accumulate
from math import ceil, floor
import random
import re
import unicodedata

from . import character
from . import localtime
from .turns import norm


_REASONS = ('addressed', 'talk', 'mention', 'missed', 'chain', 'glance', 'lull')
_PRIORITY = {reason: index for index, reason in enumerate(_REASONS)}
_DAILY = {'自然': 140, '更主动': 220, '少主动': 50}
_WEIGHTS = (
    .02, .005, .005, .005, .005, .005, .005, .02, .03, .09, .09, .09,
    .04, .04, .065, .065, .065, .065, .07, .07, .05, .05, .05, .05,
)
_HOUR_AREAS = tuple(accumulate(_WEIGHTS, initial=0))
_PEOPLE_LIMIT = 512
_CHAIN_LIMIT = 512
_HISTORY_LIMIT = 8192
_CAPS = {'addressed': 12, 'talk': 15, 'mention': 15, 'chain': 8, 'glance': 40}
_COMPLAINT = re.compile('唉|哎|累|烦|😭|呜呜|难受|不行了|完蛋|要死|困|倒霉|哭|噩梦|焦虑')
_GAME = re.compile('来不来|来玩|能来|开黑|联机|组队|邀请|语音|加速器|上线|来一把|来两把')
_CRUDE = re.compile('拉屎|痔|黄片|色情|屁股|变态')
_FACE = re.compile(r'\[CQ:(?:face|mface|market_face)[^\]]*\]|\[(?:商城|QQ)?表情(?: *[·:：][^\]]*)?\]', re.I)
_KEYCAP = re.compile(r'[0-9#*]\ufe0f?\u20e3')
_IMAGE = re.compile(r'\[(?:图[A-Z]|图片(?:未读取)?|原图[^\]]*)\](?:（[^）]*）)?', re.I)


@dataclass(frozen=True)
class Heard:
    room: str
    mid: str
    seq: int
    peer: str
    at: float
    text: str
    addressed: bool = False
    other_target: bool = False
    image: bool = False
    card: bool = False
    notice: str = ''
    ignorable: bool = False
    crisis: bool = False
    quoting: bool = False  # somebody else's message is quoted, not merely named
    ai: bool = False


@dataclass(frozen=True)
class Look:
    room: str
    reason: str
    mid: str
    peers: tuple
    due: float
    optional: bool
    since: float
    asks: tuple = ()  # (peer, mid) of everybody who called her, oldest first
    dialogue: bool = False
    called: bool = False
    covered: tuple = ()  # settled mentions and dialogue lines


def taste_words(tastes):
    words = set()
    for item in tastes:
        words.update(character.topic_words(item.get('topic', '')))
        words.update(word.lower() if word.isascii() else word for word in item.get('also', ()))
    return frozenset(words)


def _taste_pattern(tastes):
    alternatives = []
    for word in sorted(taste_words(tastes), key=lambda word: (-len(word), word)):
        pattern = re.escape(word)
        if word.isascii():
            pattern = rf'(?<![a-z0-9_]){pattern}(?![a-z0-9_])'
        alternatives.append(pattern)
    return re.compile('|'.join(alternatives), re.I | re.ASCII) if alternatives else None


def _area(stamp, zone=localtime.DEFAULT):
    local = localtime.local(stamp, zone)
    seconds = local.minute * 60 + local.second + local.microsecond / 1_000_000
    area = _HOUR_AREAS[local.hour] + _WEIGHTS[local.hour] * seconds / 3600
    return local.toordinal(), area / _HOUR_AREAS[-1]


def mentioned(text):
    profile = character.snapshot()
    return any(not profile.original_calls or match.start() == 0 or text[match.start() - 1] not in '摸钓飞炸烤'
               for match in profile.calls.finditer(text))


def _face_only(text):
    plain = _KEYCAP.sub('', _FACE.sub('', text))
    return bool(text) and all(
        char.isspace() or char in '\u200d\u20e3\ufe0e\ufe0f'
        or '\U000e0020' <= char <= '\U000e007f'
        or unicodedata.category(char) in ('So', 'Sk')
        or '\U0001f000' <= char <= '\U0001faff' for char in plain
    )


@dataclass
class _Burst:
    since: float
    size: int = 0
    long_lines: int = 0
    taste: bool = False
    complaint: bool = False
    crude: bool = False
    targeted: bool = False
    image: bool = False
    card: bool = False
    covered: bool = False
    chain_texts: deque = field(default_factory=lambda: deque(maxlen=64))

    def add(self, text, chain_text, ev, taste):
        length = len(text)
        self.size += length
        self.long_lines += length >= 12
        self.taste |= bool(taste and taste.search(text))
        self.complaint |= bool(_COMPLAINT.search(text))
        self.crude |= bool(_CRUDE.search(text))
        self.targeted |= ev.other_target
        self.image |= ev.image
        self.card |= ev.card
        if chain_text:
            self.chain_texts.append(chain_text)


@dataclass
class _Person:
    last: float = float('-inf')
    turns: deque = field(default_factory=lambda: deque(maxlen=4))
    question: bool = False
    answered_at: float = float('-inf')
    called: float = float('-inf')
    closed: bool = False
    addressed_during: int = -1
    stopped: float = float('-inf')
    burst: _Burst | None = None
    chains: set = field(default_factory=set)


@dataclass
class _Pending:
    reason: str
    mid: str
    peer: str
    at: float
    seq: int
    due: float
    since: float
    optional: bool = False
    chain_text: str = ''
    burst: _Burst | None = None
    retry_peers: tuple | None = None
    dialogue: bool = False
    called: bool = False
    crisis: bool = False
    line_number: int = 0

    @property
    def order(self):
        return self.at, self.seq


@dataclass
class _Room:
    owner: str = ''
    people: OrderedDict = field(default_factory=OrderedDict)
    pending: dict = field(default_factory=dict)
    missed: dict = field(default_factory=dict)
    gaps: deque = field(default_factory=lambda: deque(maxlen=60))
    chains: OrderedDict = field(default_factory=OrderedDict)
    chain_looks: OrderedDict = field(default_factory=OrderedDict)
    triples: OrderedDict = field(default_factory=OrderedDict)
    recent_people: OrderedDict = field(default_factory=OrderedDict)
    recent_lines: deque = field(default_factory=lambda: deque(maxlen=6))
    human_tail: deque = field(default_factory=lambda: deque(maxlen=15))
    volume: deque = field(default_factory=lambda: deque(maxlen=_HISTORY_LIMIT))
    human_count: int = 0
    line_number: int = 0
    own_count: int = 0
    bucket: float = 8
    day: int = 0
    counts: Counter = field(default_factory=Counter)
    stopped: float = float('-inf')
    last_spoke: float = float('-inf')
    uncalled: int = 0  # her turns in a row that nobody called for
    unanswered: float = float('-inf')
    last_optional: float = float('-inf')
    last_pass: float = float('-inf')
    last_at: float | None = None
    last_reason: str | None = None
    last_outcome: str | None = None
    active: Look | None = None
    active_trigger: _Pending | None = None
    look_number: int = 0
    retries: OrderedDict = field(default_factory=OrderedDict)
    busy_until: float = 0
    lull: _Pending | None = None
    asked_room: float = float('-inf')

    def person(self, peer):
        person = self.people.get(peer)
        if person is None:
            if len(self.people) == _PEOPLE_LIMIT:
                oldest = next(iter(self.people))
                self.discard_peer(oldest)
                del self.people[oldest]
            person = self.people[peer] = _Person()
        else:
            self.people.move_to_end(peer)
        return person

    def discard_peer(self, peer):
        for reason in ('addressed', 'talk', 'mention', 'glance'):
            self.pending.pop((reason, peer), None)
        for text in self.people[peer].chains:
            self.pending.pop(('chain', text), None)
        self.people[peer].chains.clear()
        self.pending.pop(('missed', peer), None)
        self.missed.pop(peer, None)

    def count_line(self, at, own=False):
        self.prune_volume(at)
        if self.volume and self.volume[-1][0] == at:
            _, humans, owns = self.volume.pop()
        else:
            if len(self.volume) == _HISTORY_LIMIT:
                _, humans, owns = self.volume.popleft()
                self.human_count -= humans
                self.own_count -= owns
            humans = owns = 0
        self.volume.append((at, humans + (not own), owns + own))
        self.human_count += not own
        self.own_count += own

    def prune_volume(self, now):
        while self.volume and self.volume[0][0] < now - 1800:
            _, humans, owns = self.volume.popleft()
            self.human_count -= humans
            self.own_count -= owns

    def settle(self):
        if not self.gaps:
            return 12
        gap = sorted(self.gaps)[ceil(len(self.gaps) * .75) - 1]
        return max(8, min(18, gap))

    def arm(self, reason, ev, wait, *, optional=False, chain_text='', burst=None,
            dialogue=False, called=False, crisis=False):
        key = reason, chain_text if reason == 'chain' else ev.peer
        timer = self.pending.get(key)
        if timer and timer.crisis and not crisis:
            return
        if reason == 'glance':
            since = burst.since
        else:
            since = timer.since if timer is not None else ev.at
        if reason == 'chain':
            if timer is not None:
                self.people[timer.peer].chains.discard(chain_text)
            self.people[ev.peer].chains.add(chain_text)
        stamp = min(ev.at + wait, since + _CAPS[reason])
        self.pending[key] = _Pending(reason, ev.mid, ev.peer, ev.at, ev.seq, stamp,
                                     since, optional, chain_text, burst, dialogue=dialogue,
                                     called=called, crisis=crisis, line_number=self.line_number)


def _conversation(person, at):
    # A line sent while she was still typing carries a slightly earlier time.
    return bool(person.turns and not person.closed
                and (-10 <= at - person.turns[-1] <= (300 if person.question else 180)
                     or 0 <= at - person.answered_at <= 180))


def _lull_time(stamp, zone=localtime.DEFAULT):
    local = localtime.local(stamp, zone)
    minute = local.hour * 60 + local.minute
    if 600 <= minute < 1410 or minute == 1410 and not (local.second or local.microsecond):
        return stamp
    day = local.date() if minute < 600 else local.date() + timedelta(days=1)
    return datetime.combine(day, time(10), local.tzinfo).timestamp()


class Attention:
    def __init__(self, rooms, *, level='自然', tastes=(), rng=None, zone=localtime.DEFAULT):
        self._zone = zone
        self._rooms = {room: _Room() for room in rooms}
        self._rng = rng if rng is not None else random.Random()
        self._level = level
        self._taste = _taste_pattern(tuple(tastes))
        self._awake = True
        self._optional_ok = True
        self._clock = None
        self._last_poll = None
        self._last_area = None
        self._day = 0

    def _move(self, zone):
        """Change clocks without earning attention or restarting the day's counts."""
        if self._clock is not None:
            self._update_clock(self._clock, self._awake)
        previous, self._zone = self._day, zone
        if self._clock is None:
            return
        self._last_area = _area(self._last_poll, zone)
        self._day = self._last_area[0]
        for room in self._rooms.values():
            if room.day == previous:
                room.day = self._day

    def configure(self, *, level=None, tastes=None, zone=None):
        if zone is not None and self._zone != zone:
            self._move(zone)
        if level is not None:
            if self._clock is not None and self._clock > self._last_poll:
                self._update_clock(self._clock, self._awake)
            self._level = level
        if tastes is not None:
            self._taste = _taste_pattern(tuple(tastes))

    def _observe(self, at):
        if self._clock is None or at > self._clock:
            self._clock = at
        if self._last_poll is None:
            self._last_poll = at
            self._last_area = _area(at, self._zone)

    def heard(self, ev: Heard):
        room = self._rooms.get(ev.room)
        if room is None or ev.ignorable or ev.notice == 'recall' or ev.peer == 'self':
            return
        if ev.ai:
            if self._awake and ev.addressed:
                room.arm('addressed', ev, 2 if ev.notice == 'poke' else 3)
            return
        self._observe(ev.at)
        text = (_IMAGE.sub('', ev.text) if ev.image else ev.text).strip()
        person = room.person(ev.peer)
        if ev.addressed:
            person.closed = False
            person.called = ev.at
            room.uncalled = 0
            if room.active is not None:
                person.addressed_during = room.look_number
        stopped = ev.at < max(room.stopped, person.stopped)
        if stopped and not ev.addressed:
            return

        gap = ev.at - person.last
        if 0 <= gap <= 40:
            room.gaps.append(gap)
        if person.burst is None or gap > 30 or gap < 0:
            person.burst = _Burst(ev.at)
        person.last = ev.at
        burst = person.burst
        chain_text = norm(_FACE.sub('', text))
        burst.add(text, chain_text, ev, self._taste)
        room.count_line(ev.at)
        room.human_tail.append(ev.at)
        room.line_number += 1
        # She asked which one, and they point at it. That is an answer to her.
        other = ev.other_target and not (ev.quoting and person.question and _conversation(person, ev.at))
        if other:
            person.question = False
            person.answered_at = float('-inf')
        called = ev.at - person.called <= 180
        answering = (not other and not person.closed and
                     (person.question and _conversation(person, ev.at) or 0 <= ev.at - person.answered_at <= 180))
        follow = (ev.at - room.last_spoke <= 45 and room.uncalled < 2
                  and any(peer == 'self' for peer, _, _ in list(room.recent_lines)[-3:]))
        room.recent_lines.append((ev.peer, ev.other_target and not ev.addressed, bool(_GAME.search(text))))
        room.recent_people[ev.peer] = ev.at
        room.recent_people.move_to_end(ev.peer)
        if len(room.recent_people) > 3:
            room.recent_people.popitem(last=False)

        fragment = len(text) <= 3 or text.endswith(('，', '、', '：', ',', ':', '…', '⋯', '...'))
        if not self._awake and ev.addressed:
            prior = room.missed.get(ev.peer)
            since = prior.since if prior is not None and ev.at - prior.at <= 30 else ev.at
            room.missed[ev.peer] = _Pending('missed', ev.mid, ev.peer, ev.at, ev.seq, ev.at, since)
        elif not ev.crisis and (ev.addressed or not ev.other_target and ('addressed', ev.peer) in room.pending):
            wait = 2 if ev.notice == 'poke' else 6 if fragment else 3
            room.arm('addressed', ev, wait)

        in_conversation = not other and _conversation(person, ev.at)
        talk = answering or (in_conversation and (called or follow)
                             and (ev.image or len(text) > 1 and not _face_only(text)))
        answers_room = not ev.other_target and 0 <= ev.at - room.asked_room <= 300
        if answers_room or answering:
            person.question = False
            person.answered_at = ev.at
            person.closed = False
        if answers_room or ev.addressed:
            room.asked_room = float('-inf')
        if ev.addressed or talk or answers_room:
            room.unanswered = float('-inf')
        if stopped:
            room.lull = None
            return
        if self._awake:
            if ev.crisis:
                room.pending.pop(('addressed', ev.peer), None)
                room.arm('talk', ev, 0, burst=burst, crisis=True, called=called)
            elif answers_room or (talk and not ev.addressed) or (in_conversation and ('talk', ev.peer) in room.pending):
                optional = (not (answering or answers_room) and len(person.turns) == 4
                            and ev.at - person.turns[0] <= 240)
                room.arm('talk', ev, 6 if fragment else 4, optional=optional, burst=burst,
                         dialogue=called or answering or answers_room, called=called)
            if (not ev.addressed and mentioned(text)) or ('mention', ev.peer) in room.pending:
                room.arm('mention', ev, 5)
        self._chain(room, ev, chain_text)
        if self._awake and not burst.covered:
            room.arm('glance', ev, room.settle(), optional=True, burst=burst)
        room.lull = _Pending('lull', ev.mid, ev.peer, ev.at, ev.seq,
                             _lull_time(ev.at + self._rng.uniform(1500, 4800), self._zone), ev.at, True)

    def _chain(self, room, ev, text):
        qualifying = False
        if text:
            recent = room.chains.pop(text, {})
            recent = {peer: at for peer, at in recent.items()
                      if at >= ev.at - 120 and peer != ev.peer}
            recent[ev.peer] = ev.at
            if len(recent) > 3:
                del recent[next(iter(recent))]
            room.chains[text] = recent
            if len(room.chains) > _CHAIN_LIMIT:
                oldest, _ = room.chains.popitem(last=False)
                key = 'chain', oldest
                timer = room.pending.get(key)
                if timer is not None:
                    self._clear(room, key, timer)
            if len(recent) >= 3:
                room.triples[text] = ev.at
                room.triples.move_to_end(text)
                if len(room.triples) > _CHAIN_LIMIT:
                    room.triples.popitem(last=False)
            qualifying = len(recent) >= 3 and text not in room.chain_looks
        if not self._awake:
            return
        if qualifying:
            room.arm('chain', ev, self._rng.uniform(3, 6), optional=True, chain_text=text)

    def spoke(self, room, at, peers, *, question=False, unprompted=False, renew=None):
        state = self._rooms.get(room)
        if state is None:
            return
        self._observe(at)
        state.uncalled = state.uncalled + 1 if at - state.last_spoke <= 300 else 1
        state.last_spoke = at
        state.unanswered = at if unprompted else float('-inf')
        state.asked_room = at if unprompted and question else float('-inf')
        state.lull = None
        state.recent_lines.append(('self', False, False))
        state.count_line(at, own=True)
        for peer in dict.fromkeys(peers):
            person = state.person(peer)
            if renew is None:
                look = state.active
                replying = look and (look.reason in ('addressed', 'missed') or look.called)
                extend = not unprompted and (at - person.called <= 180 or replying)
            else:
                extend = renew
            if extend:
                person.called = at
            if extend or question:
                person.closed = False
            if question:
                person.answered_at = float('-inf')
            person.turns.append(at)
            person.question = question
            state.missed.pop(peer, None)
            state.pending.pop(('missed', peer), None)

    def looked(self, room, at, outcome, *, look=None, seen=0, answered=(), held=False, lost=()):
        """Finish a look. `seen` is the newest line the model saw, `answered` whom she dealt with."""
        state = self._rooms.get(room)
        if state is None or state.active is None or look is not None and look != state.active:
            return
        self._observe(at)
        current = state.active
        trigger = state.active_trigger
        state.active = state.active_trigger = None
        state.last_outcome = outcome
        if outcome == 'pass':
            state.last_pass = at
            if current.reason == 'talk':
                for peer in current.peers:
                    person = state.people.get(peer)
                    if person is not None and not current.dialogue and person.turns and trigger.at <= person.turns[-1] + 3:
                        continue  # typed before her line arrived, says nothing about interest
                    if person is not None and person.addressed_during != state.look_number:
                        person.closed = True
                        person.question = False
                        person.answered_at = float('-inf')
                        pending = state.pending.get(('talk', peer))
                        if pending and not pending.crisis:
                            state.pending.pop(('talk', peer))
                        for key, retry in tuple(state.retries.items()):
                            if retry.reason == 'talk' and retry.peer == peer:
                                del state.retries[key]
        if outcome != 'failed':
            for table in (state.pending, state.retries):
                for key, pending in tuple(table.items()):
                    if pending.crisis or held and pending.reason == 'mention':
                        continue
                    if pending.seq <= seen and (pending.reason not in ('addressed', 'missed')
                                                or pending.peer in answered):
                        self._clear(state, key, pending)
        if lost and trigger.retry_peers is None and current.reason in ('addressed', 'missed'):
            for peer, mid in lost:
                state.retries[current.reason, mid, peer] = _Pending(
                    current.reason, mid, peer, trigger.at, trigger.seq, at + 25, current.since,
                    retry_peers=(peer,), called=current.called)
        elif outcome == 'failed' and not current.optional and trigger.retry_peers is None:
            person = state.people.get(trigger.peer)
            if current.reason != 'addressed' and (at < state.stopped or person and at < person.stopped):
                return
            key = current.reason, current.mid, trigger.peer
            state.retries[key] = _Pending(current.reason, current.mid, trigger.peer, trigger.at,
                                         trigger.seq, at + 25, current.since, retry_peers=current.peers,
                                         dialogue=current.dialogue, called=current.called, crisis=trigger.crisis)
            if len(state.retries) > _PEOPLE_LIMIT:
                state.retries.popitem(last=False)

    def stop(self, room, peer='', until=0):
        state = self._rooms.get(room)
        if state is None:
            return
        if peer:
            state.person(peer).stopped = until
            state.discard_peer(peer)
        else:
            state.stopped = until
            state.pending.clear()
            state.missed.clear()
            for person in state.people.values():
                person.chains.clear()
        if not peer or state.lull is not None and state.lull.peer == peer:
            state.lull = None
        for key, retry in tuple(state.retries.items()):
            if not peer or peer == retry.peer:
                del state.retries[key]
            elif peer in retry.retry_peers:
                retry.retry_peers = tuple(p for p in retry.retry_peers if p != peer)

    def _update_clock(self, now, awake):
        self._observe(now)
        area = _area(now, self._zone)
        if self._awake and awake:
            day, fraction = self._last_area
            elapsed = area[0] - day + area[1] - fraction
            credit = max(0, elapsed) * _DAILY[self._level]
            for room in self._rooms.values():
                room.bucket = min(14, room.bucket + credit)
        self._last_poll = now
        self._last_area = area
        self._day = area[0]
        if awake and not self._awake:
            for room in self._rooms.values():
                for peer, pending in room.missed.items():
                    if now - pending.at <= 36000:
                        pending.reason = 'missed'
                        pending.due = now + self._rng.uniform(60, 900)
                        room.pending['missed', peer] = pending
                room.missed.clear()
        self._awake = awake

    def _score(self, room, pending, now):
        burst = pending.burst
        while room.triples and next(iter(room.triples.values())) < now - 120:
            room.triples.popitem(last=False)
        another_chain = any(text not in burst.chain_texts for text in room.triples)
        # Heard carries a target flag, so the exchange can only be inferred
        # from the two distinct senders of targeted lines in this window.
        targets = {peer for peer, targeted, _ in room.recent_lines if targeted}
        dyad = len(targets) == 2
        busy_room = len(room.recent_people) == 3 and next(iter(room.recent_people.values())) >= now - 300
        return (
            1.5 * burst.taste + 1.2 * another_chain + .7 * (burst.long_lines >= 2)
            + .4 * (8 <= burst.size <= 60) + .5 * burst.complaint + .3 * busy_room
            - 1.6 * burst.targeted - 1.0 * (burst.image and burst.size == 0)
            - 1.0 * (burst.size <= 4) - .5 * burst.card
            - .8 * any(game for _, _, game in list(room.recent_lines)[-5:])
            - .5 * dyad - .8 * burst.crude - .6 * (now - room.last_spoke <= 180)
        )

    def _qualifies(self, room, pending, now):
        reason = pending.reason
        if reason == 'lull':
            return len(room.human_tail) == 15 and room.human_tail[0] >= now - 21600
        if reason == 'chain':
            return (pending.chain_text not in room.chain_looks and now - pending.at <= 20
                    and room.line_number - pending.line_number < 3)
        if reason == 'talk':
            return self._score(room, pending, now) >= 1.0 - 1e-9
        threshold = .5 if room.bucket > 9.8 else 1.5 if room.bucket < 2.8 else .7
        threshold += .6 * (now - room.unanswered <= 180)
        threshold += .8 * (6 * room.own_count > room.human_count)
        return self._score(room, pending, now) >= threshold - 1e-9

    @staticmethod
    def _optional_after(room, pending):
        gap = 20 if pending.reason == 'chain' else 45
        at = max(pending.due, room.last_spoke + 75, room.last_pass + gap)
        return max(at, room.last_optional + gap) if pending.reason == 'chain' else at

    def _within_daily_limit(self, room, reason):
        if room.day != self._day:
            return True
        if reason == 'chain':
            return room.counts[reason] < 4
        if reason == 'lull':
            return room.counts[reason] < 2
        return True

    def _limit(self, room, mode):
        """Forget what a restricted room must not act on: 'direct' keeps calls to her, 'off' nothing.

        'calm' is a member's wish for quiet. She stays out of it, but does not drop those she is talking with."""
        for table in (room.pending, room.retries):
            for key, pending in tuple(table.items()):
                if mode == 'off' or (not pending.crisis and pending.reason not in ('addressed', 'missed')
                                     and not (mode == 'calm' and pending.reason == 'talk' and pending.dialogue)):
                    self._clear(room, key, pending)
        room.lull = None
        if mode == 'off':
            room.missed.clear()

    def due(self, now, *, awake=True, optional_ok=True, modes=None, held=(), resting=False) -> list[Look]:
        self._update_clock(now, awake)
        self._optional_ok = optional_ok
        for name, mode in (modes or {}).items():
            if name in self._rooms and mode in ('direct', 'calm', 'off'):
                self._limit(self._rooms[name], mode)
        if not awake:
            return []
        looks = []
        for name, room in self._rooms.items():
            if name in held:
                continue
            if room.active is not None:
                if now < room.busy_until:
                    continue
                room.active = room.active_trigger = None
            room.prune_volume(now)
            settled = [(key, pending) for key, pending in room.pending.items() if pending.due <= now]
            settled.extend((key, retry) for key, retry in room.retries.items() if retry.due <= now)
            if resting:
                settled = [(k,p) for k,p in settled if p.crisis or p.reason == 'addressed' and p.peer == room.owner]
            elif room.lull is not None and room.lull.due <= now:
                opening = _lull_time(now, self._zone)
                if opening > now:
                    room.lull.due = opening
                else:
                    settled.append((None, room.lull))
            ready = []
            for key, pending in settled:
                if not pending.optional:
                    ready.append(pending)
                elif not self._qualifies(room, pending, now) or not self._within_daily_limit(room, pending.reason):
                    self._clear(room, key, pending)
                elif optional_ok and room.bucket >= 1 and self._optional_after(room, pending) <= now:
                    ready.append(pending)
            if not ready:
                continue
            winner = min(ready, key=lambda item: (not item.crisis, _PRIORITY[item.reason], -item.at, -item.seq))
            if winner.reason == 'missed' or any(pending.reason == 'missed' for pending in ready):
                # One look covers everybody who called her during the night.
                known = {id(pending) for _, pending in settled}
                settled.extend((key, pending) for key, pending in room.pending.items()
                               if pending.reason == 'missed' and id(pending) not in known)
            peers, asks, covered = {}, {}, []
            for key, pending in sorted(settled, key=lambda pair: pair[1].order):
                if pending is not winner and (pending.crisis or winner.crisis and pending.reason in ('addressed','missed')):
                    continue
                if pending.reason == 'mention' or pending.dialogue:
                    covered.append(pending.seq)
                if pending.reason in ('addressed', 'missed'):
                    asks.pop(pending.peer, None)
                    asks[pending.peer] = pending.mid
                if pending.reason in ('addressed', 'talk', 'mention', 'missed'):
                    for peer in pending.retry_peers if pending.retry_peers is not None else (pending.peer,):
                        peers.pop(peer, None)
                        peers[peer] = None
                if pending.reason == 'glance':
                    pending.burst.covered = True
                self._clear(room, key, pending)
            look = Look(name, winner.reason, winner.mid, tuple(peers), winner.due,
                        winner.optional, winner.since, tuple(asks.items()),
                        winner.dialogue, winner.called, tuple(covered))
            self._dispatch(room, winner, look, now)
            looks.append(look)
        return looks

    @staticmethod
    def _clear(room, key, pending):
        if pending.retry_peers is not None:
            room.retries.pop(key, None)
        elif key is None:
            room.lull = None
        else:
            room.pending.pop(key, None)
            if pending.reason == 'chain':
                room.people[pending.peer].chains.discard(pending.chain_text)

    def _dispatch(self, room, winner, look, now):
        if room.day != self._day:
            room.day = self._day
            room.counts.clear()
        room.counts[look.reason] += 1
        if look.optional:
            room.bucket -= 1
            room.last_optional = now
        if look.reason == 'chain':
            room.chain_looks[winner.chain_text] = None
            if len(room.chain_looks) > _CHAIN_LIMIT:
                room.chain_looks.popitem(last=False)
        room.last_at = now
        room.last_reason = look.reason
        room.last_outcome = None
        room.active = look
        room.active_trigger = winner
        room.look_number += 1
        room.busy_until = now + 120

    def _token_at(self, room, now):
        if room.bucket >= 1:
            return now
        day, fraction = self._last_area
        required = (1 - room.bucket) / _DAILY[self._level]
        low, high = now, now + 86400
        # Return the upper bound so a caller never polls just before refill.
        while high - low > .01:
            middle = (low + high) / 2
            mid_day, mid_fraction = _area(middle, self._zone)
            if mid_day - day + mid_fraction - fraction >= required:
                high = middle
            else:
                low = middle
        return high

    def next_at(self, held=()) -> float | None:
        if not self._awake or self._clock is None:
            return None
        now = self._clock
        times = []
        for name, room in self._rooms.items():
            if name in held:
                continue
            candidates = list(room.pending.values())
            candidates.extend(room.retries.values())
            if room.lull is not None:
                candidates.append(room.lull)
            token_at = None
            for pending in candidates:
                at = pending.due
                if pending.optional:
                    if not self._optional_ok:
                        continue
                    if token_at is None:
                        token_at = self._token_at(room, self._last_poll)
                    at = max(token_at, self._optional_after(room, pending))
                    if pending.reason == 'lull':
                        at = _lull_time(at, self._zone)
                if room.active is not None:
                    at = max(at, room.busy_until)
                times.append(max(now, at))
        return min(times, default=None)

    def snapshot(self, room) -> dict:
        state = self._rooms[room]
        now = self._clock if self._clock is not None else 0
        day = _area(now, self._zone)[0] if self._clock is not None else self._day
        return dict(bucket=state.bucket, last_at=state.last_at, last_reason=state.last_reason,
                    last_outcome=state.last_outcome,
                    conversations=sum(_conversation(person, now) for person in state.people.values()),
                    counts={reason: state.counts[reason] if state.day == day else 0 for reason in _REASONS})
