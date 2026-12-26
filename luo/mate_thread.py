"""Append-only group prompts. A prepared thread stays private until its caller publishes it."""
from dataclasses import dataclass, field, replace
from hashlib import sha256
import re

from . import cards, localtime, mate, memory, model, scene


_MEDIA = re.compile(r'\[图[A-D]\]|\[视频：(?:图[A-D]){1,3}\]')
_REMINDER = '只看这一次，上面的「现在」和「这次」都过去了。'


def _plain(text):
    return _MEDIA.sub(lambda m: '[视频]' if '视频' in m[0] else '[图]', text)


@dataclass(frozen=True)
class _Stamp:
    line: scene.Line
    body: bytes
    at: str | None
    reply: str | None
    kind: str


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
        identity = replace(line, text='', new=False, reply_hint=_plain(line.reply_hint))
        stamps[line.mid] = _Stamp(identity, sha256(_plain(body).encode()).digest(), at, reply, kind)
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
    return replace(stamp, line=replace(stamp.line, reply=None, reply_hint='', quote_mid=''))


def withdrawn_note(stamps):
    return '（'+'、'.join(f'#{x.line.n}' for x in stamps)+' 撤回了，别把内容说出来）' if stamps else ''


def _cleared(db, room, line):
    if line.who == 'self':
        return False
    uid = memory.first(db, 'SELECT user FROM handles WHERE room=? AND id=?', room, line.who[1:]).get('user')
    return bool(uid and cards.cleared(db, uid, line.ts))


def _identities(db, view, codes):
    result = {}
    for code in codes:
        row = db.execute("""SELECT h.user,c.ts FROM handles h LEFT JOIN person_cutoff c ON c.uid=h.user
            WHERE h.room=? AND h.id=?""", (view.room, code[1:])).fetchone()
        if row:
            result[code] = (view.names.get(code), *row, cards.hidden(db, row[0]))
    return result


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

    @property
    def payload(self):
        return model.TextPayload(''.join(self.parts), parts=self.parts, task='群聊')

    def _delta(self, view, trigger, whole, clipped, people, card, diary, tail, fresh=()):
        repeat = set(whole) | {mid for _,mid,_ in view.images}
        if trigger in self.clipped:
            repeat.add(trigger)
        repeat.update(x.mid for x in view.lines if _MEDIA.search(x.text) or _MEDIA.search(x.reply_hint))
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
            ('在场的人', mate._people_lines(changed)),
            ('这个群', mate._neutralise(card) if card != self.card else ''),
            ('你自己', mate._neutralise(diary) if diary != self.diary else ''))
        tail_args = dict(tail, extra=mate._sections(('',tail.get('extra','')), ('',_REMINDER)))
        end = mate.user(replace(view, text='', settled=()), live=True, **tail_args)
        return '\n\n'+mate._sections(('',head), ('',end)), selected, expanded

    def prepare(self, db, view, system, now, *, start, people, notes=(), speaker_code='',
                zone=localtime.DEFAULT, trigger='', whole=(), images=(), card='', diary='', first=None,
                withdrawn=lambda mid: False, **tail):
        stamps, clipped = _snapshot(db, view, trigger, self.stamps)
        codes = set(people)
        if speaker_code and tail.get('speaker'):
            codes.add(speaker_code)
        identities = _identities(db, view, codes | self.identities.keys())
        last = max(((s.line.ts,s.line.seq) for s in self.stamps.values()), default=None)
        # A withdrawal leaves the sent text alone, so that many of them do not
        # cost the cache. Clearing someone's memory still starts over.
        gone = {**self.gone, **{mid:s for mid,s in self.stamps.items() if mid not in stamps
                                and (withdrawn(mid) or memory.withdrawn(db, view.room, mid))}}
        fresh = [s for mid,s in gone.items() if mid not in self.gone]
        slid = self.start != start and not (fresh and self.start is not None and start is not None and start > self.start)
        restart = (not self.parts or self.room != view.room or self.system != system or self.zone != zone
                   or len(stamps) != len(view.lines)
                   or now-self.used > 3300 or len(self.parts) >= 30 or slid
                   or any(_cleared(db, view.room, s.line) for s in gone.values())
                   or any(stamps.get(mid) != _unlinked(stamp, gone)
                          for mid,stamp in self.stamps.items() if mid not in gone)
                   or any(identities.get(code) != old for code,old in self.identities.items())
                   or last is not None and any(x.mid not in self.stamps and (x.ts,x.seq) < last
                                               and stamps[x.mid].kind == 'history' for x in view.lines))
        if not restart:
            part, selected, expanded = self._delta(view, trigger, whole, clipped, people, card, diary, tail, fresh)
            text = ''.join(self.parts)+part
            restart = (len(text) > 11000 or len(system.encode())+len(model._with_note(text.encode(),images)) > 65536)
        if restart:
            selected = view.lines
            part = first if first is not None else mate.user(
                view, live=True, people=people.values(), card=card, diary=diary, **tail)
            expanded = set()
        base = Thread() if restart else self
        shown = tuple((x.mid,x.n) for x in selected)
        return Thread(room=view.room, system=system, zone=zone, used=now, start=start, parts=base.parts+(part,),
                      rows=base.rows+(shown,), stamps=stamps, gone={} if restart else gone,
                      clipped=(base.clipped - {x.mid for x in selected}) | frozenset(
                          x.mid for x in selected if x.mid in clipped and x.mid not in expanded),
                      people={**base.people, **people}, card=card, diary=diary,
                      identities={k:v for k,v in identities.items() if k in codes or k in base.identities},
                      notes=tuple(dict.fromkeys((*base.notes,*notes))))
