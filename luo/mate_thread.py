"""Append-only group prompts. A prepared thread stays private until its caller publishes it."""
from dataclasses import dataclass, field, replace
from hashlib import sha256
from math import isqrt
import json
import re

from . import cards, localtime, mate, memory, model, model_facts, names, scene


_MEDIA = re.compile(r'\[图[A-D]\]|\[视频：(?:图[A-D]){1,3}\]')
_REMINDER = '只看这一次，上面的「现在」和「这次」都过去了。'


def _plain(text):
    return _MEDIA.sub(lambda m: '[视频]' if '视频' in m[0] else '[图]', text)


@dataclass(frozen=True)
class _Stamp:
    line: scene.Line
    body: bytes
    # The scene compares resolved mention and quote identities. Keep native IDs for
    # checking rows that have since left the scene.
    at: tuple | None = field(compare=False)
    reply: str = field(compare=False)
    history: bool


def _mentions(at):
    return tuple(dict.fromkeys(json.loads(at))) if at is not None else None


def _snapshot(db, view, trigger, previous):
    # Compare the source even beyond a clipped suffix. Keep only its digest.
    # The scene already resolved legacy links, display names and timeline withdrawals.
    rows = {}
    for start in range(0, len(view.lines), 500):
        batch = view.lines[start:start+500]
        slots = ','.join('?' for _ in batch)
        sql = f"""SELECT l.mid,l.body,k.at,k.reply_to,l.kind FROM lines l
            LEFT JOIN line_links k USING(room,mid)
            WHERE l.room=? AND l.seq IN ({slots})""" + scene._VISIBLE
        for mid, body, at, reply, kind in db.execute(sql, (view.room, *(x.seq for x in batch))):
            rows[mid] = body, at, reply, kind
    stamps, clipped = {}, {}
    for line in view.lines:
        if line.mid not in rows:
            # Scene allows a queued, as-yet-unseen question through a cutoff.
            # Answer that one in isolation and never carry it to a later request.
            if line.mid == trigger and trigger not in previous and not memory.withdrawn(db, view.room, trigger):
                uid = memory.first(db, 'SELECT user FROM handles WHERE room=? AND id=?',
                                   view.room, line.who[1:]).get('user')
                if uid and cards.cleared(db, uid, line.ts):
                    continue
            raise model.ModelError('interrupted', unsent=True)
        body, at, reply, kind = rows[line.mid]
        # A quote can change from #n to a short hint, or lose its rendering
        # entirely in fit(). Compare the resolved source in all three cases.
        target = line.quote_source[0] if line.quote_source else line.quote_mid
        identity = replace(line, text='', new=False, reply=None, quote_mid=target,
                           reply_hint='' if line.quote_source else _plain(line.reply_hint))
        stamps[line.mid] = _Stamp(identity, scene.body_digest(body), _mentions(at),
                                  reply or '', kind == 'history')
        if line.text.endswith('…'):
            full = scene._IMAGE.sub('[图]', scene._clean(body))
            prefix = _plain(line.text[:-1])
            if full.startswith(prefix) and full != _plain(line.text):
                clipped[line.mid] = line.text[:-1] + full[len(prefix):]
    return stamps, clipped


def _unlinked(stamp, gone):
    """A line that answered a withdrawn message no longer shows what it answered."""
    if stamp.line.quote_mid not in gone:
        return stamp
    return replace(stamp, line=replace(stamp.line, reply=None, reply_hint='', quote_mid='', quote_source=()))


def withdrawn_note(stamps):
    return '（'+'、'.join(f'#{x.line.n}' for x in stamps)+' 撤回了，别把内容说出来）' if stamps else ''


def _cleared(db, room, line):
    if line.who == 'self':
        return False
    uid = memory.first(db, 'SELECT user FROM handles WHERE room=? AND id=?', room, line.who[1:]).get('user')
    return bool(uid and cards.cleared(db, uid, line.ts))


def _identities(db, view, codes, previous):
    result = {}
    for code in codes:
        row = db.execute("""SELECT h.user,c.ts FROM handles h LEFT JOIN person_cutoff c ON c.uid=h.user
            WHERE h.room=? AND h.id=?""", (view.room, code[1:])).fetchone()
        if row:
            label = view.names.get(code, previous.get(code, (None,))[0])
            result[code] = (label, *row, cards.hidden(db, row[0]), names.call(db, view.room, row[0]))
    return result


def _same_links(db, room, stamp, at, reply):
    mentions = _mentions(at)
    if stamp.at is None and mentions is not None:
        # Legacy timeline links can be materialized after a window cut.
        # Match the resolved codes without allocating any new handles.
        if (reply or '') != stamp.line.quote_mid or len(mentions) != len(stamp.line.at_codes):
            return False
        for uid, code in zip(mentions, stamp.line.at_codes):
            if code == 'self':
                target = db.execute('SELECT bot FROM owner').fetchone()
            elif code == 'all':
                target = ('all',)
            else:
                target = db.execute('SELECT user FROM handles WHERE room=? AND id=?',
                                    (room, code[1:])).fetchone()
            if not target or target[0] != uid:
                return False
        return True
    return (mentions or (), reply or '') == (stamp.at or (), stamp.reply)


def _retained(db, room, old, stamps, withdrawn):
    """A window cut can drop presentation rows, never their visibility checks."""
    missing = [mid for mid in old if mid not in stamps]
    kept, gone = {}, {}
    for start in range(0, len(missing), 500):
        batch = missing[start:start+500]
        slots = ','.join('?' for _ in batch)
        sql = f"""SELECT l.mid,l.seq,l.speaker,l.ts,l.body,k.at,k.reply_to,l.kind FROM lines l
            LEFT JOIN line_links k USING(room,mid)
            WHERE l.room=? AND l.mid IN ({slots})""" + scene._VISIBLE
        for mid, seq, who, ts, body, at, reply, kind in db.execute(sql, (room, *batch)):
            stamp = old[mid]
            line = stamp.line
            if ((seq, who, ts) == (line.seq, line.who, line.ts)
                    and (kind == 'history') == stamp.history and _same_links(db, room, stamp, at, reply)
                    and scene.body_digest(body) == stamp.body):
                kept[mid] = stamp
        for mid in batch:
            if withdrawn(mid) or mid not in kept and memory.withdrawn(db, room, mid):
                gone[mid] = old[mid]
                kept.pop(mid, None)
    return kept, gone


def _media(view, images):
    # Video sheets occupy letters too, but only photos have a view.images entry.
    owners = {tag: mid for tag, mid, _ in view.images}
    for line in view.lines:
        for mid, text in ((line.mid, line.text), (line.quote_mid, line.reply_hint)):
            for marker in _MEDIA.findall(text):
                for tag in re.findall(r'图([A-D])', marker):
                    owners.setdefault(tag, mid)
    return tuple((owners.get(chr(65+i)), chr(65+i), uri) for i, uri in enumerate(images))


def fresh_media(sent, current, stamps):
    """Pictures this thread does not hold yet, and one line for each that it does."""
    before = {(mid, uri): tag for batch in sent for mid, tag, uri in batch}
    added, refs = [], []
    for mid, tag, uri in current:
        previous = before.get((mid, uri))
        if previous and mid in stamps:
            refs.append(f'（图{tag}见上面 #{stamps[mid].line.n} 的图{previous}）')
        else:
            added.append((mid, tag, uri))
    return added, refs


def _image_bytes(uri):
    # The provider encoder validates the signature and the decoded size.
    data = uri.partition(',')[2]
    return len(data)//4*3 - (2 if data.endswith('==') else int(data.endswith('=')))


def fit_media(view, images, zone):
    """The scene already ranks trigger, quote and recent media, in that order."""
    size = 0
    for count, uri in enumerate(images):
        size += _image_bytes(uri)
        if count >= 4 or size > 8*1024**2:
            break
    else:
        return view, len(images)

    def marker(match):
        tags = ''.join('图'+t for t in re.findall(r'图([A-D])', match[0]) if ord(t)-65 < count)
        if '视频' in match[0]:
            return '[视频：'+tags+']' if tags else '[视频]'
        return match[0] if tags else '[图]'

    lines = tuple(replace(x, text=_MEDIA.sub(marker, x.text), reply_hint=_MEDIA.sub(marker, x.reply_hint))
                  for x in view.lines)
    photos = tuple(item for item in view.images if ord(item[0])-65 < count)
    text = scene._render(lines, zone)
    return replace(view, lines=lines, images=photos, text=text, recent=text, settled=()), count


def compact(view, trigger, whole, zone):
    """At a paid rebuild keep the scene floor, all unread lines, media and linked context."""
    pinned = {trigger, *whole}
    cut = max(0, len(view.lines) - 15)
    for i, line in reversed(list(enumerate(view.lines))):
        if i >= cut or line.new or line.away or line.mid in pinned or _MEDIA.search(line.text+line.reply_hint):
            cut = i
            if line.quote_mid:
                pinned.add(line.quote_mid)
    if not cut:
        return view
    lines = view.lines[cut:]
    text = scene._render(lines, zone)
    return replace(view, lines=lines, text=text, recent=text, settled=(),
                   last_self=next((x for x in reversed(lines) if x.who=='self'), None))


def _worth_reset(parts, full, images, provider, now, reused=0):
    # Over N turns, a rebuild costs R once and the growing cached suffix
    # costs read * delta * N²/2. Minimize cost/turn at delta*N=sqrt(2R*delta/read).
    # Automatic caches write at input price. Claude charges for one hour.
    # UTF-8 bytes / 3 approximate text tokens, as in Model._estimate.
    sizes = [len(part.encode()) for part in parts]
    # A rebuild pays for pictures referenced from the prefix again.
    # Sheets uploaded either way cancel out of the comparison.
    rebuild = len(full.encode()) + 2400*reused
    growth = sum(sizes[1:])
    delta = growth // (len(parts)-1)
    excess = sum(sizes) - rebuild + 2400*images
    # A single attachment should not evict a short conversation immediately.
    if max(growth, sizes[0]-rebuild) <= 2400 or excess <= 0:
        return False
    read = model_facts.micro_cost(provider, 1, 1, 0, 0, start=now)
    write = model_facts.micro_cost(provider, 1, 0, int(provider.startswith('claude-')), 0, start=now, ttl='1h')
    premium = max(0, write/read-1) if read and write else 19
    return excess > isqrt(int(2 * premium * rebuild * delta))


@dataclass(frozen=True)
class Thread:
    room: str = ''
    system: str = ''
    zone: str = ''
    used: int = 0
    start: int | None = None
    parts: tuple = ()
    rows: tuple = ()  # (mid, #number) pairs per part, including repeated attachments
    stamps: dict[str, _Stamp] = field(default_factory=dict)
    gone: dict[str, _Stamp] = field(default_factory=dict)  # sent, then withdrawn; stays where it was
    clipped: frozenset = frozenset()
    people: dict = field(default_factory=dict)
    identities: dict = field(default_factory=dict)
    notes: tuple = ()
    card: str = ''
    diary: str = ''
    reason: str = ''
    reusable: bool = True
    media: tuple = ()  # per part, (source mid, letter in that part, model-ready URI)
    quoted: frozenset = frozenset()  # reply lines whose link or hint was actually shown
    opened: frozenset = frozenset()
    facts: frozenset = frozenset()

    @property
    def images(self):
        return [uri for batch in self.media for _, _, uri in batch]

    @property
    def payload(self):
        payload = model.TextPayload(''.join(self.parts), parts=self.parts, task='群聊')
        payload.image_counts = tuple(map(len, self.media))
        payload.restart = self.reason
        return payload

    def _delta(self, view, trigger, whole, clipped, people, card, diary, tail, fresh, added, refs):
        # Asked for again in a later turn, it is shown again. A retry of this one is not.
        repeat = {mid for mid in whole if (trigger, mid) not in self.opened} | {mid for mid, _, _ in added}
        # If only a hint was sent, show the numbered link alongside the
        # newly loaded original. Once both are known a window slide is silent.
        repeat.update(x.mid for x in view.lines if x.mid in self.stamps and (
            (x.reply is not None or x.reply_hint) and x.mid not in self.quoted
            or x.reply is not None and x.quote_mid not in self.stamps))
        if trigger in self.clipped:
            repeat.add(trigger)
        repeat.update(x.mid for x in view.lines if x.quote_mid in repeat and _MEDIA.search(x.reply_hint))
        selected = [x for x in view.lines if x.mid not in self.stamps or x.mid in repeat]
        wanted = {x.mid for x in selected}
        expanded = (repeat | {trigger}) & wanted & clipped.keys()
        # Render in context so the preceding line still supplies the date and gap.
        lines = [replace(x, text=clipped[x.mid]) if x.mid in expanded else x for x in view.lines]
        chat = '\n'.join(row for x,row in zip(lines, scene._render_rows(lines,self.zone)) if x.mid in wanted)
        changed = [text for code,text in people.items() if self.people.get(code) != text]
        head = mate._sections(
            ('群聊', '（接着上面，这些是新的）\n'+chat if chat else ''),
            ('', withdrawn_note(fresh)),
            ('', '\n'.join(refs)),
            ('在场的人', mate._people_lines(changed)),
            ('这个群', mate._neutralise(card) if card != self.card else ''),
            ('你自己', mate._neutralise(diary) if diary != self.diary else ''))
        tail_args = dict(tail, extra=mate._sections(('',tail.get('extra','')), ('',_REMINDER)))
        end = mate.user(replace(view, text='', settled=()), live=True, **tail_args)
        return '\n\n'+mate._sections(('',head), ('',end)), selected, expanded

    def prepare(self, db, view, system, now, *, start, people, notes=(), speaker_code='',
                zone=localtime.DEFAULT, trigger='', whole=(), images=(), card='', diary='', first=None,
                withdrawn=lambda mid: False, provider='', reserve=0, **tail):
        stamps, clipped = _snapshot(db, view, trigger, self.stamps)
        codes = dict.fromkeys((*view.names, *people))
        if speaker_code and tail.get('speaker'):
            codes[speaker_code] = None
        identities = _identities(db, view, self.identities | codes, self.identities)
        last = max(((s.line.ts,s.line.seq) for s in self.stamps.values()), default=None)
        kept, removed = _retained(db, view.room, self.stamps, stamps, withdrawn)
        gone = {**self.gone, **removed}
        fresh = removed.values()
        reusable = len(stamps) == len(view.lines)
        occupied = {s.line.n for s in (*kept.values(), *gone.values())}
        if not self.parts:
            reason = 'cold'
        elif self.room != view.room:
            reason = 'room'
        elif self.system != system:
            reason = 'system'
        elif self.zone != zone:
            reason = 'zone'
        elif not reusable or not self.reusable:
            reason = 'cutoff'
        elif now-self.used > 3300:
            reason = 'idle'
        elif provider.startswith('gpt-') and now-self.used >= 600 and any(self.media) and not images:
            # After an inactive automatic cache, paying full price again for
            # old images costs more than rebuilding the visible text window.
            reason = 'expired'
        elif any(_cleared(db, view.room, s.line) for s in gone.values()):
            reason = 'cleared'
        elif any(s.line.who in self.people and s.line.who not in view.names for s in fresh):
            # The last visible mention was retracted. Its card must go too.
            reason = 'identity'
        elif any(identities.get(code) != old for code,old in self.identities.items()):
            reason = 'identity'
        elif any(stamps.get(mid) != _unlinked(stamp, gone)
                 for mid,stamp in self.stamps.items() if mid not in gone and mid not in kept):
            reason = 'changed'
        elif any(s.line.n in occupied or mid in gone for mid, s in stamps.items()):
            reason = 'number'
        elif last is not None and any(x.mid not in self.stamps and (x.ts,x.seq) < last
                                      and stamps[x.mid].history for x in view.lines):
            reason = 'history'
        elif len(self.parts) >= model.MAX_TEXT_PARTS:
            reason = 'parts'
        else:
            reason = ''

        current = _media(view, images)
        added, refs = fresh_media(self.media, current, stamps)
        if not reason and self.images and added:
            combined = self.images + [uri for _, _, uri in added]
            if len(combined) > 4 or sum(_image_bytes(uri) for uri in combined) > 8*1024**2:
                reason = 'images'

        full = first if first is not None else mate.user(
            view, live=True, people=people.values(), card=card, diary=diary, **tail)
        facts = tail.get('facts')
        key = (trigger, sha256(facts.encode()).digest()) if facts else None
        if not reason:
            if key in self.facts:
                tail = dict(tail, facts='')
            part, selected, expanded = self._delta(view, trigger, whole, clipped, people, card, diary,
                                                    tail, fresh, added, refs)
            parts = self.parts + (part,)
            batches = self.media + (tuple(added),)
            size = sum(len(model._with_note(p.encode(), [uri for _, _, uri in batch]))
                       for p, batch in zip(parts, batches))
            if len(system.encode()) + size + reserve > 65536:
                reason = 'bytes'
            elif _worth_reset(parts, full, len(self.images), provider, now, len(refs)):
                reason = 'cost'
        if reason:
            selected, part, expanded, added = view.lines, full, set(), current
        else:
            stamps.update((mid, _unlinked(stamp, gone)) for mid, stamp in kept.items())
        base = Thread() if reason else self
        shown = tuple((x.mid,x.n) for x in selected)
        return Thread(room=view.room, system=system, zone=zone, used=now, start=start, parts=base.parts+(part,),
                      reason=reason, reusable=reusable, media=base.media+(tuple(added),),
                      quoted=base.quoted.union(x.mid for x in selected if x.reply is not None or x.reply_hint),
                      opened=base.opened.union((trigger, mid) for mid in whole if trigger), facts=base.facts.union([key] if key else []),
                      rows=base.rows+(shown,), stamps=stamps, gone={} if reason else gone,
                      clipped=(base.clipped - {x.mid for x in selected}) | frozenset(
                          x.mid for x in selected if x.mid in clipped and x.mid not in expanded),
                      people={**base.people, **people}, card=card, diary=diary,
                      identities={k:v for k,v in identities.items() if k in codes or k in base.identities},
                      notes=tuple(dict.fromkeys((*base.notes,*notes))))
