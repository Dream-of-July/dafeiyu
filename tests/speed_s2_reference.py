"""Frozen speed-32 S2 reference functions. Only imports and method binding are adapted."""
import json
import sqlite3
import unicodedata
from collections import Counter
from dataclasses import replace
from types import SimpleNamespace

from luo import (biography, cards, controls, curiosity, directory, events, evolution, localtime,
                 memory, names, qq, recall, turns, voice)
from luo.cards import (Unavailable, SYSTEM, _IMAGE, _INSTRUCTIONS, _PERSON_FIELDS, _batch,
                       _cursor, _date, _dump, _failed, _finish_run, _id, _item_sources,
                       _lock_cursor, _nicknames, _person, _room_card, _tolerant, _validated,
                       _write, _write_diary, _write_room, cutoffs, hidden)
from luo.engine import Config, Model, quiet
from luo import attention, forwarded, learning, live, rhythm, scene, timeline as transcript, voice_text
from luo.mate_live import _OWED
from luo.cards import (_automatic_patch, _field_states, _save_fields, _upsert_person)
from luo.memory import _VISIBLE_NOTE, first, rows
from luo.names import _alias_key, fixes

def norm(s):
    return ''.join(x for x in unicodedata.normalize('NFKC',s).casefold() if x.isalnum())


def overlap(s):
    s = norm(s)[:800]
    return {s[i:i+2] for i in range(len(s)-1)}


def cleanup(db, room, now):
    prev = first(db,'SELECT ts FROM sweep WHERE room=?',room)
    if prev and 0 <= now - prev['ts'] < 3600:
        return
    db.execute('INSERT OR REPLACE INTO sweep VALUES(?,?)',(room,now))
    db.execute('DELETE FROM withdrawn WHERE room=? AND ts<?',(room,now-60*86400))
    db.execute('DELETE FROM turn_inputs WHERE room=? AND ts<?',(room,now-60*86400))
    db.execute('DELETE FROM drafts WHERE room=? AND ts<?',(room,now-86400))
    db.execute('DELETE FROM pause WHERE room=? AND until_ts<?',(room,now))
    for table, days, cap in [('lines',30,30000),('notes',60,4000)]:
        db.execute(f'DELETE FROM {table} WHERE room=? AND ts<? AND seq<(SELECT max(seq) FROM {table})',(room,now-days*86400))
        db.execute(f'''DELETE FROM {table} WHERE room=? AND seq IN (
           SELECT seq FROM {table} WHERE room=? ORDER BY ts DESC,seq DESC LIMIT -1 OFFSET ?)''',
           (room,room,cap))


def _recall(db,room,peer,query,now,visible):
    """Select evidence, then expand the best hit to adjacent turns on that topic."""
    words = overlap(query)
    if not words:
        return []
    hits, cards = [], []
    for row in rows(db,f'''SELECT n.topic,n.stance,n.point,n.revision,n.peer,n.ts,n.pending,n.strand,n.mid,
             l.body human,b.body own FROM notes n
             LEFT JOIN lines l ON n.room=l.room AND n.trigger=l.mid
             LEFT JOIN lines b ON n.room=b.room AND n.mid=b.mid
             WHERE n.room=? AND n.ts BETWEEN ? AND ?
             AND {_VISIBLE_NOTE}
             ORDER BY n.ts DESC,n.seq DESC LIMIT 500''',
             room,now-60*86400,now):
        if row['mid'] in visible:
            continue
        fields = ['topic','human','point','stance','own','pending']
        # Avoid scanning whole long quotes against each character of a long new message.
        content = ' '.join((row[k] or '')[:190] for k in fields)
        matched = words & overlap(content)
        score = len(matched) + 1.5*len(words & overlap(row['topic']))
        score += .3*(row['peer']==peer)
        item = {'then':row['ts'],'topic':row['topic'],'from':row['peer'],
                'their_words':(row['human'] or '')[:220], 'my_words':(row['own'] or row['point'])[:200],
                'stance':row['stance'],'revision':row['revision']}
        if matched:
            hits.append((score,len(cards)))
        cards.append((row['strand'],item))
    hits.sort(key=lambda x:x[0],reverse=True)
    if not hits:
        return []
    best = hits[0][1]
    strand, anchor = cards[best]
    chosen = [i for _,i in hits[:3]]
    # A counterexample often follows the relevant question without repeating its nouns.
    for pos in (best-1,best+1):
        if 0<=pos<len(cards) and pos not in chosen:
            scope, near = cards[pos]
            if (anchor['topic'] and scope==strand and anchor['topic']==near['topic']
                    and near['from']==anchor['from'] and abs(anchor['then']-near['then'])<=600):
                chosen.append(pos)
    return [cards[i][1] for i in chosen[:5]]


def known(db, uid) -> list:
    """The names this person goes by, the one in use first. Group cards are not among them."""
    wrong, right = fixes(db).get(uid, (set(), ''))
    rows = db.execute("SELECT alias,preferred FROM aliases WHERE uid=? ORDER BY updated DESC,rowid", (uid,)).fetchall()
    found = {}
    for word in [right, *(p for _, p in rows), *(a for a, _ in rows)]:
        if word and _alias_key(word) not in wrong:
            found.setdefault(_alias_key(word), word)
    return list(found.values())


def _payload(db, room, lines, now, owner="", zone=localtime.DEFAULT):
    roster = Counter(line["speaker"] for line in lines if line["uid"] is not None)
    labels = names.table(db, room, list(roster), owner=owner)
    uids = {line["speaker"]: line["uid"] for line in lines}
    current = {}
    for who, _ in roster.most_common(14):
        card = _person(db, room, uids[who])
        current[who] = {"name": labels.get(who, "")}
        if more := [n for n in names.known(db, uids[who]) if n != labels.get(who)]:
            current[who]["names"] = more[:8]
        if card and not hidden(db, uids[who]):
            current[who].update({field: card[field] for field in _PERSON_FIELDS
                                 if card[field] and (field != "now" or card["now_until"] > now)})
    days = {}
    for n, line in enumerate(lines, 1):
        if line["text"]:
            days.setdefault(_date(line["ts"], zone).isoformat(), []).append(
                {"n": n, "who": line["speaker"], "text": line["text"]})
    return _dump({"lines": [{"day": day, "lines": said} for day, said in days.items()],
                  "people": current, "room": _room_card(db, room, now)})


def compose(db, room, now, ask, *, owner="", withdrawn=None, enabled=None, zone=localtime.DEFAULT, visits=None):
    """Summarize one batch and commit its updates together with the room cursor."""
    cursor = _cursor(db, _id(room))
    with _write(db):
        db.execute("INSERT OR IGNORE INTO room_cards(room,cursor) VALUES(?,?)", (room, cursor))
    lines = _batch(db, room, cursor, now)
    if not lines:
        return {"status": "empty", "cursor": cursor}
    batch_end = lines[-1]["seq"]
    # Both kinds of excluded evidence still count towards the room cursor.
    before = cutoffs(db)
    lines = [line for line in lines
             if (line["uid"] not in before or line["ts"] > before[line["uid"]])
             and not memory.withdrawn(db, room, line["mid"])
             and not (withdrawn and withdrawn(line["mid"]))]
    if not lines:
        with _write(db):
            db.execute("UPDATE room_cards SET cursor=max(cursor,?) WHERE room=?", (batch_end, room))
        return {"status": "ok", "cursor": batch_end, "people": 0}

    roster = [uid for uid, in db.execute("SELECT user FROM handles WHERE room=?", (room,))]
    def roster_names():
        return {uid: (names.call(db, room, uid, owner=owner), names.known(db, uid)) for uid in roster}

    before_names = roster_names()
    before_room = _room_card(db, room, now)

    def recheck():
        # The payload also contained the old room card. Don't write it back
        # after an erasure, even if the member didn't speak in this batch.
        if ((enabled and not enabled()) or cutoffs(db) != before or
                any(memory.withdrawn(db, room, line["mid"]) or (withdrawn and withdrawn(line["mid"]))
                    for line in lines)):
            raise Unavailable()
        return roster_names() != before_names or _room_card(db, room, now) != before_room

    try:
        from luo import voice_text
        for line in lines:
            body = voice_text.own(line["body"] or "")
            cleaned = " ".join(_IMAGE.sub("", body).split())
            line["instruction"] = bool(_INSTRUCTIONS.search(unicodedata.normalize("NFKC", cleaned)))
            line["text"] = cleaned[:120]
        payload = _payload(db, room, lines, now, owner, zone)
        system = SYSTEM
        visit_epoch = None
        if visits is not None and visits.enabled():
            from luo.visits import NOTE
            visit_epoch = visits.epoch
            system += "\n\n" + NOTE.replace("{now}", localtime.now_line(now, zone))
        answer = ask(system, payload)
        updates, room_update, diary_update = _validated(_tolerant(answer, visit=visit_epoch is not None), lines, now)
        room_sources = _item_sources(answer.get("room"), *room_update, lines)
        diary_sources = _item_sources(answer.get("me"), *diary_update, lines, diary=True, zone=zone)
        nicknames = _nicknames(answer, lines)
    except Unavailable:
        return {"status": "unavailable", "cursor": cursor}
    except Exception:
        return _failed(db, room, now, cursor, batch_end, recheck)
    try:
        with _write(db):
            current = _lock_cursor(db, room)
            if current != cursor:
                return {"status": "stale", "cursor": current}
            if recheck():
                return {"status": "stale", "cursor": cursor}
            count = sum(_write_composed_person(db, room, *update, now) for update in updates)
            for uid, name, cited in nicknames:
                if uid != owner and not hidden(db, uid) and (name in names.known(db, uid) or len(names.known(db, uid)) < 8):
                    names.learn(db, room, uid, name, cited)
            _write_room(db, room, *room_update, now, batch_end, sources=room_sources)
            _write_diary(db, room, *diary_update, now, zone, sources=diary_sources)
            _finish_run(db, room, now)
    except Unavailable:
        return {"status": "unavailable", "cursor": cursor}
    except sqlite3.Error:
        return _failed(db, room, now, cursor, batch_end, recheck)
    if visit_epoch is not None and answer.get("visit"):
        try:
            visits.group(room, lines, answer["visit"], zone, visit_epoch)
        except Exception:
            pass  # The cards and cursor are already committed. Never redo the batch.
    return {"status": "ok", "cursor": batch_end, "people": count}


def engine_init(self, db: sqlite3.Connection, cfg: Config, model=None, *, album=None, resolve_image=None, resolve_quote=None):
    self.db, self.cfg = db, cfg
    self.controls=controls.DEFAULTS.copy()
    self.management=None
    self.moderator=None
    self.online_until=0
    self.album, self.resolve_image = album, resolve_image
    self.resolve_quote = resolve_quote
    self.system = voice.prompt(cfg.name,cfg.persona,curiosity=cfg.curiosity)
    with db:
        memory.init(db,cfg.bot)
        biography.init(db)
        evolution.init(db)
        db.execute("""CREATE TABLE IF NOT EXISTS direct_attack(
          room TEXT, peer TEXT, mid TEXT, ts INTEGER, PRIMARY KEY(room,peer))""")
        self.model = model if model is not None else Model(db)


def _store(self, raw, now, backfill, *, parsed=None, flow=(), member=None, track_images=False):
    db,cfg = self.db,self.cfg
    self.management=self.review=self.research=None
    if not isinstance(raw,dict) or str(raw.get('group_id','')) not in cfg.rooms:
        return quiet('room')
    raw = dict(raw)
    if 'user_id' not in raw and isinstance(raw.get('sender'),dict):
        raw['user_id'] = raw['sender'].get('user_id')
    room,uid,mid = (str(raw.get(k,'')) for k in ('group_id','user_id','message_id'))
    if uid == cfg.bot:
        return quiet('self')
    if first(db,'SELECT 1 FROM lines WHERE room=? AND mid=?',room,mid):
        return quiet('duplicate')
    try:
        m = parsed if parsed is not None else qq.parse(raw,cfg.bot,db,resolve_image=None if backfill else self.resolve_image,
                                                    track_images=track_images)
    except (TypeError,ValueError,RecursionError):
        return quiet('invalid')
    memory.cleanup(db,room,now)
    peer = memory.handle(db,room,uid)
    # handle() has acquired the writer lock. Recheck delivery and recall under it.
    if first(db,'SELECT 1 FROM lines WHERE room=? AND mid=?',room,mid):
        return quiet('duplicate')
    if any(memory.withdrawn(db, room, row['id']) for row in flow or (m,)):
        return quiet('interrupted')
    if backfill and cards.cleared(db,uid,now):
        return quiet('interrupted')
    history = memory.recent(db,room,now)
    quote = first(db,'SELECT * FROM lines WHERE room=? AND mid=? AND ts<=?',room,m['reply_to'],now)
    timeline=getattr(getattr(self,'studio',None),'timeline',None)
    if timeline:
        if any(timeline.withdrawn(room,None,row['id']) for row in flow or (m,)):
            return quiet('interrupted')
        history=[x for x in history if not timeline.withdrawn(room,None,x['mid'])]
        if quote and timeline.withdrawn(room,None,m['reply_to']):quote={}
    notice = ''
    writing = self.controls.get('writer',True)
    stamp = now
    if member is not None:
        from luo.mate_live import classify
        self._expire(room,now)
        notice = raw.get('_notice','')
        stamp = min(raw['time'],now) if type(raw.get('time')) is int else now
        heard, route = classify(self, m, peer, quote, notice, stamp, now, **member)
        strand = mid if route in ('direct','follow','poke') else ''
        if cfg.curiosity and route=='stop' and not member.get('passive'):
            curiosity.discard(db,room,peer)
    elif backfill:
        strand,route = '', 'history'
    else:
        self._expire(room,now)
        notice = raw.get('_notice') if raw.get('_notice') in ('poke','recall') else ''
        named = writing and any(turns.called(row['direct_text'],cfg.name) for row in flow)
        strand,route = self._notice_route(notice,m,peer,now) if notice else self._route(m,peer,quote,history,now,named=named)
        if cfg.curiosity and route=='stop':
            curiosity.discard(db,room,peer)
        db.execute("""DELETE FROM drafts WHERE room=? AND stage='ready'
            AND (route IN ('join','share') OR (peer=? AND ? IN ('direct','follow','stop')))""",
            (room,peer,route))
        if writing and turns.burst_peer(db,room,peer,now,route,m['direct_text'],grouped=len(flow)>1):
            strand,route = '', 'burst_peer'
            self._trace(room,mid,now,['writer · 未运行 · burst_peer'])
    for row in flow or (m,):
        seq = db.execute('INSERT INTO lines VALUES(NULL,?,?,?,?,?,?,?,?)',
                   (room,row['id'],peer,row['text'][:2400],stamp,strand or mid,'human',
                    route if row['id']==mid else 'grouped')).lastrowid
        if row['id'] != mid:
            db.execute('INSERT OR REPLACE INTO turn_inputs VALUES(?,?,?,?)', (room,row['id'],mid,stamp))
        if member is not None or row['reply_to'] or row['mentions']:
            db.execute('INSERT OR REPLACE INTO line_links(room,mid,reply_to,at) VALUES(?,?,?,?)',
                       (room,row['id'],row['reply_to'],json.dumps(row['mentions'])))
    if backfill:
        if getattr(self,'local_media',False):
            directory.remember(db,room,mid,stamp,(),uid,raw.get('_display',''))
        return quiet(route)
    if getattr(self,'local_media',False):
        directory.remember(db,room,mid,stamp,m['images'],uid,raw.get('_display',''))
    if self.controls['background'] and not cards.cleared(db,uid,stamp):
        for row in flow or (m,):
            biography.observe(db,room,uid,row['id'],row['direct_text'],now)
    manage=False
    text=m['direct_text']
    stamp=raw.get('time')
    if (self.moderator and not notice and uid!=cfg.july and not flow and not m['missing'] and text.strip()
            and type(stamp) is int and 0<=now-stamp<=30 and 1<=len(text)<=320
            and recall.plain(raw.get('message',raw.get('raw_message')),cfg.bot)==text):
        manage=self.moderator.status(room)['available']
    repeat=0
    if manage:
        repeat=db.execute("""SELECT count(*) FROM lines WHERE room=? AND speaker=? AND side='human'
            AND ts BETWEEN ? AND ? AND body=? AND kind<>'history'""",(room,peer,now-30,now,text)).fetchone()[0]
        if (not strand and route in ('listen','other_target','other_name') and self.controls['moderateRecall']
                and recall.candidate(text,repeat)):
            self.review=(room,uid,mid,stamp,text,repeat)
    mentions = events.observe(db,room,m['text'],now)
    if member is not None:
        return dict(heard=replace(heard, seq=seq), message=m, quote=quote, route=route,
                    manage=(room,uid,mid,stamp,text,repeat) if manage else None)
    return SimpleNamespace(seq=seq, timeline=timeline, m=m, raw=raw, peer=peer, history=history, quote=quote, notice=notice,
                           writing=writing, strand=strand, route=route, manage=manage,
                           repeat=repeat, mentions=mentions, stamp=stamp)


def init(db: sqlite3.Connection, bot: str):
    for stmt in [
        'CREATE TABLE IF NOT EXISTS owner(id INTEGER PRIMARY KEY CHECK (id=1),bot TEXT NOT NULL)',
        '''CREATE TABLE IF NOT EXISTS lines(
            seq INTEGER PRIMARY KEY, room TEXT, mid TEXT, speaker TEXT, body TEXT,
            ts INTEGER, strand TEXT, side TEXT, kind TEXT, UNIQUE(room,mid))''',
        'CREATE INDEX IF NOT EXISTS ix_time ON lines(room,ts DESC,seq DESC)',
        "CREATE INDEX IF NOT EXISTS ix_direct_peer ON lines(room,speaker,seq DESC) WHERE kind IN ('direct','poke')",
        'CREATE INDEX IF NOT EXISTS ix_flow ON lines(room,strand,seq DESC)',
        '''CREATE TABLE IF NOT EXISTS line_links(
            room TEXT,mid TEXT,reply_to TEXT,at TEXT,PRIMARY KEY(room,mid))''',
        '''CREATE TRIGGER IF NOT EXISTS delete_line_links AFTER DELETE ON lines BEGIN
            DELETE FROM line_links WHERE room=OLD.room AND mid=OLD.mid;
        END''',
        '''CREATE TABLE IF NOT EXISTS notes(
            seq INTEGER PRIMARY KEY,room TEXT,strand TEXT,peer TEXT,ts INTEGER,mid TEXT,
            trigger TEXT,topic TEXT,point TEXT,stance TEXT,revision TEXT,pending TEXT,bridge TEXT,move TEXT)''',
        '''CREATE TABLE IF NOT EXISTS withdrawn(
            room TEXT,mid TEXT,ts INTEGER,PRIMARY KEY(room,mid))''',
        '''CREATE TABLE IF NOT EXISTS turn_inputs(
            room TEXT,mid TEXT,head TEXT,ts INTEGER,PRIMARY KEY(room,mid))''',
        'CREATE INDEX IF NOT EXISTS ix_turn_inputs ON turn_inputs(room,head)',
        'CREATE INDEX IF NOT EXISTS ix_notes ON notes(room,strand,seq DESC)',
        'CREATE INDEX IF NOT EXISTS ix_notes_time ON notes(room,ts DESC,seq DESC)',
        'CREATE INDEX IF NOT EXISTS ix_peer ON notes(room,peer,ts DESC)',
        '''CREATE TABLE IF NOT EXISTS pause(
             room TEXT,peer TEXT,until_ts INTEGER,PRIMARY KEY(room,peer))''',
        '''CREATE TABLE IF NOT EXISTS drafts(
             token TEXT PRIMARY KEY,room TEXT,peer TEXT,ts INTEGER,strand TEXT,trigger TEXT,
             route TEXT,payload TEXT,stage TEXT)''',
        '''CREATE TABLE IF NOT EXISTS handles(
            id INTEGER PRIMARY KEY,room TEXT,user TEXT,UNIQUE(room,user))''',
        'CREATE TABLE IF NOT EXISTS sweep(room TEXT PRIMARY KEY,ts INTEGER)',
        'CREATE TABLE IF NOT EXISTS idle(room TEXT,kind TEXT,until_ts INTEGER,PRIMARY KEY(room,kind))',
    ]:
        db.execute(stmt)
    names.init(db)
    from luo import cards  # cards reads this module, so it cannot be imported above
    cards.init(db)
    names.adopt(db)
    db.execute('INSERT OR IGNORE INTO owner VALUES(1,?)',(bot,))
    if db.execute('SELECT bot FROM owner').fetchone()[0] != bot:
        raise ValueError('use a separate store for each account')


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
    # After a crash, the durable note is proof of settlement. An interrupted
    # send without that note is indeterminate and never goes back in the queue.
    now = live._now()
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


def _resume(self,room):
    """Look again at what she promised to look up and lost on the way."""
    now = live._now()
    for mid,peer,ts,seq in self.db.execute('''SELECT l.mid,l.speaker,l.ts,l.seq FROM owed o JOIN lines l USING(room,mid)
            WHERE o.room=? AND o.ts>=? AND NOT EXISTS(SELECT 1 FROM pause p WHERE p.room=l.room
            AND p.peer=l.speaker AND p.until_ts>?)''' + scene._VISIBLE + ' ORDER BY l.seq',(room,now-_OWED,now)).fetchall():
        busy = any(not t.cancel and t.room==room and mid in (t.mid,t.target) for t in self._items())
        if not busy and not self._withdrawn(room)(mid):
            self.owed.add((room,mid))
            self.attention._rooms[room].pending['missed',peer] = attention._Pending('missed',mid,peer,ts,seq,now,ts)


def ingest(self,job,blocked):
    room,mid = job.key
    raw, now = job.event, live._now()
    if blocked in ('paused','revoked') or job.epoch != self.live._epoch[room] or not self.app.live_allowed(room):
        self.live._record(self.db,job,'skipped',blocked or 'revoked')
        return
    engine = self.app.engine(room,self.db)
    self.model = engine.model
    self.names[room] = engine.cfg.name
    if engine.cfg.direct_only:
        self.direct.add(room)
    else:
        self.direct.discard(room)
    uid = raw['user_id']
    peer = self.peers.get((room,uid))
    if not peer:
        handle = memory.first(self.db,'SELECT id FROM handles WHERE room=? AND user=?',room,uid)
        if handle:
            peer = 'p'+str(handle['id'])
            previous = self.db.execute("""SELECT max(ts) FROM lines WHERE room=? AND speaker=?
                AND kind IN ('direct','poke') AND ts BETWEEN ? AND ?""",(room,peer,now-180,now)).fetchone()[0]
            if previous:
                self.called[room,peer] = previous
    state = self.attention._rooms[room]
    member = state.people.get(peer)
    talking = bool(member and attention._conversation(member,now))
    engine.resolve_image = None  # never download here, one worker serves every group
    listeners = getattr(self.app, 'listeners', None)
    track_images = bool(listeners and listeners.shop.listener_groups.get(room))
    result = engine.ingest(raw,now,parsed=job.parsed,track_images=track_images,active=self._active(room,peer,now), talking=talking,
                           recent=bool(member and member.turns and now-member.turns[-1]<=600),
                           marked=self._marked(room,peer),accepted=raw.get('_accepted_stop',False),
                           bot=raw.get('_bot',False), passive=bool(blocked))
    if 'heard' not in result:
        self.live._record(self.db,job,'silent',result['reason'])
        return
    self.live._record(self.db,job,'silent',blocked if blocked in ('expired','disconnected') else 'seen')
    ev, message = result['heard'], result['message']
    peer = ev.peer
    self.peers[room,uid] = peer
    self.metadata[room,mid] = (raw,result['manage'],message['direct_text'],message['missing'],
                               tuple(message.get('sources',())),tuple(message.get('forwarded_images',())))
    while len(self.metadata) > 512:
        self.metadata.popitem(last=False)
    if message['images']:
        self.pictures[room,mid] = now,tuple(message['images'])
    self._trim(now)
    if blocked or self.live._blocked(job):
        return
    if track_images:
        listeners.submit(self.live, job, engine, result)
    if self.films and set(message['missing']).intersection(('video','short_video')):
        epoch, connection = job.epoch, self.connection
        self.films.submit(transcript.channel(room,None),mid,
            lambda: not self.live._stopped and self.live._epoch[room] == epoch and self.live._member()
            and self._connection() == connection and self.app.live_allowed(room))
    if self.voices and (chat := forwarded.number(raw.get('message'))):
        self.voices.fold(room,uid,mid,ev.at,chat)
    if self.voices and voice_text.spoken(raw.get('message')):
        epoch, connection = job.epoch, self.connection
        self.voices.submit(room,uid,mid,ev.at,
            lambda: not self.live._stopped and self.live._epoch[room] == epoch and self.live._member()
            and self._connection() == connection and self.app.live_allowed(room),
            sound=voice_text.recording(raw.get('message')))
    if engine.review:
        self.app.review.add(engine.review,lambda:not self.live._blocked(job))
    with self.live._cv:
        if job.epoch != self.live._epoch[room] or self.live._stopped:
            return
        self._configure()
        awake = self._awake(now)
        if awake != self.attention._awake:
            self.attention._update_clock(now,awake)
        if result['route'] == 'stop':
            self.attention.stop(room,peer,now+1800)
            for t in self._items():
                if t.room == room and peer in (t.peer,t.speaker):
                    t.cancel = 'stop'
            return
        if ev.addressed and not ev.ignorable:
            self.called[room,peer] = ev.at
            if member and member.stopped > now:
                self.attention.stop(room,peer,0)
        if not ev.ignorable and ev.crisis and (ev.addressed or talking):
            self.crisis[room,peer] = now+900  # said to her, not just said out loud
        self.attention.heard(ev)
        t = self.outbox.get(room)
        if (t and t.row and t.speaker == peer and not self._marked(room,peer)
                and any(p.mid == mid and p.reason in ('addressed','talk') for p in state.pending.values())):
            t.cancel = 'newer'


def _write_composed_person(db, room, uid, patch, cited, receipts, spoken, now):
    current = _person(db, room, uid)
    if hidden(db, uid):
        return False
    mids = [line["mid"] for line in cited]
    patch = _automatic_patch(db, room, uid, patch, mids)
    if not patch:
        return False
    supported = {}
    if interests := patch.get("into"):
        own = [(line["mid"], norm(line["text"])) for line in spoken]
        for item in interests:
            term = norm(item)
            supported[item] = [mid for mid, text in own if term and term in text]
        kept = [item for item in interests if supported[item] or item in current.get("into", ())]
        if kept:
            patch["into"] = kept
        else:
            patch.pop("into")
    if not patch:
        return False

    states = _field_states(db, room, uid)
    evidence = {}
    for field, value in patch.items():
        if field not in _PERSON_FIELDS:
            continue
        state = states.get(field)
        previous = json.loads(state["evidence"]) if state else {}
        items = value if isinstance(value, list) else [value] if value else []
        fresh = supported if field == "into" and items else dict.fromkeys(items, mids)
        evidence[field] = {}
        for item in items:
            refs = list(dict.fromkeys([*previous.get(item, []), *fresh[item]]))
            if refs:
                stamps = {mid: (ts, seq) for mid, ts, seq in db.execute(
                    f"SELECT mid,ts,seq FROM lines WHERE room=? AND mid IN ({','.join('?' for _ in refs)})",
                    (room, *refs))}
                refs.sort(key=lambda mid: stamps.get(mid, (-1, -1)))
            evidence[field][item] = refs[-8:]
    _upsert_person(db, room, uid, {**patch, "updated": now, "source": "compose",
                                   "evidence": [line["mid"] for line in receipts]})
    _save_fields(db, room, uid, patch, evidence=evidence)
    return True


def cleared(db, uid, ts):
    """Was this said before the owner cleared the person? It may still have been waiting in a queue."""
    return ts <= cutoffs(db).get(uid, -1)
