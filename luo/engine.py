"""Account-bound dialogue. Transport owns every send and its acknowledgement."""
from __future__ import annotations

import base64
import json
import re
import sqlite3
import uuid
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
from types import SimpleNamespace
from zoneinfo import ZoneInfo

from . import character, other_ai
from . import voice_lines, threads, limits, workshop_tools, research, controls, recall, chat_style, biography, evolution, public_feed, cards, emoji_library, directory, room_context, group_memory, events, memory, qq, rhythm, turns, tone, voice, learning, curiosity
from .memory import first
from . import agent_loop, bili_card, mate, preview_image, writer
from .model import Model, ModelError
from . import billing


@dataclass(frozen=True)
class Config:
    bot: str
    rooms: frozenset[str]
    name: str = field(default_factory=lambda: character.name)
    persona: str = field(default_factory=lambda: voice.DEFAULT)
    timezone: str = 'Asia/Shanghai'
    bridge_rate: float = .22  # accepted for older workspaces, no turn lottery
    join_rate: float = .12
    follow_seconds: int = 360
    public_daily: int = 3
    adapt: bool = True
    curiosity: bool = True
    july: str = ""
    direct_only: bool = False
    relationship: str = ""
    reply_length: str | int = "auto"
    tastes: tuple | list = ()

    def __post_init__(self):
        ZoneInfo(self.timezone)
        if not (self.bot and isinstance(self.bot,str) and self.rooms and self.name and
                all(isinstance(r,str) and r for r in self.rooms) and
                0 <= self.bridge_rate <= 1 and 0 <= self.join_rate <= 1 and
                0 <= self.public_daily <= 100 and 0 < self.follow_seconds <= 1800):
            raise ValueError('invalid group configuration')


# 主动程度 only sets how often she looks at a room nobody addressed her in.
LOOK_SECONDS = {'少主动': 600, '自然': 180, '更主动': 75}


def initiative_level(rate):
    return '少主动' if rate<=.07 else '更主动' if rate>=.20 else '自然'


def room_facts(db, room, peer, hist, now):
    """Plain facts for her own judgement of whether and how to take part."""
    own = [x for x in hist if x['side']=='self']
    humans = [x for x in hist if x['side']=='human' and now-x['ts']<300]
    facts = dict(
        seconds_since_you_spoke=(now-max(x['ts'] for x in own)) if own else None,
        people_talking_5min=len({x['speaker'] for x in humans}|{peer}),
        messages_5min=len(humans)+1,
    )
    # How her unprompted remarks here landed in the last day: replied to in the
    # same thread within five minutes, or left alone.
    rows = db.execute("""SELECT s.ts, s.strand FROM lines s JOIN lines h
            ON h.room=s.room AND h.mid=s.strand AND h.side='human' AND h.kind IN ('join','recall')
            WHERE s.room=? AND s.side='self' AND s.ts>? ORDER BY s.ts DESC LIMIT 20""",
            (room, now-86400)).fetchall()
    answered = 0
    for ts, strand in rows:
        if db.execute("""SELECT 1 FROM lines WHERE room=? AND side='human' AND strand=? AND ts>? AND ts<=?""",
                      (room, strand, ts, ts+300)).fetchone():
            answered += 1
    facts['unprompted_24h'] = dict(said=len(rows), answered=answered)
    return facts


def quiet(why):
    return dict(status='silent',reason=why)


@contextmanager
def _outside_turn_transaction(db):
    # Standalone model metering and live preview receipts can also write here
    # between tool calls. Never hold those writes across the next model call.
    db.commit()
    previous = db.isolation_level
    db.isolation_level = None
    try:
        yield
    finally:
        db.isolation_level = previous


_ingesting = ContextVar('ingesting', default=None)


def ingest_engine(worker, room):
    """Keep the app's settings and model factory live. Only DDL can be reused."""
    token = _ingesting.set(worker)
    try:
        return worker.app.engine(room, worker.db)
    finally:
        _ingesting.reset(token)


class Engine:
    """Use one instance per account and serialise ingest, claim and settle calls."""

    def _sticker_place(self,room):
        return 'group:'+room if isinstance(self.album,emoji_library.Library) else room

    def __init__(self, db: sqlite3.Connection, cfg: Config, model=None, *, album=None, resolve_image=None, resolve_quote=None):
        self.db, self.cfg = db, cfg
        self.controls=controls.DEFAULTS.copy()
        self.management=None
        self.moderator=None
        self.online_until=0
        self.album, self.resolve_image = album, resolve_image
        self.resolve_quote = resolve_quote
        self.system = voice.prompt(cfg.name,cfg.persona,curiosity=cfg.curiosity)
        with db:
            worker = _ingesting.get()
            if worker is not None and worker.db is db and worker.engine_schema == db.execute(
                    'PRAGMA schema_version').fetchone()[0]:
                memory.bind(db, cfg.bot)
            else:
                memory.init(db,cfg.bot)
                biography.init(db)
                evolution.init(db)
                db.execute("""CREATE TABLE IF NOT EXISTS direct_attack(
                  room TEXT, peer TEXT, mid TEXT, ts INTEGER, PRIMARY KEY(room,peer))""")
                if worker is not None and worker.db is db:
                    worker.engine_schema = db.execute('PRAGMA schema_version').fetchone()[0]
                    self._initialized_for = worker
            self.model = model if model is not None else Model(db)

    def _join_budget(self,now):
        """Do not spend the final fifth of the shared ledger on optional participation."""
        usage=getattr(self.model,'usage',None)
        if not callable(usage):return True
        gate=getattr(getattr(self,'studio',None),'meter_gate',None)
        if gate and not gate.acquire(blocking=False):return False
        try:
            used=usage(now)
            return billing.share(used) < .8
        finally:
            if gate:gate.release()

    def _target(self, m, quote, named=False):
        cfg, text = self.cfg, m['direct_text'].strip()
        at = cfg.bot in m['mentions']
        named = named or turns.called(text,cfg.name)
        if not at and (m['mentions'] or (m['reply_to'] and quote.get('side')!='self' and not named)):
            return 'other_target'
        if any(x in m['missing'] for x in ['at','reply','overflow','malformed']):
            return 'unclear_target'
        if not at and re.match(r'^(?:[＠@]\S+|(?:小|老|阿)[\u4e00-\u9fff]{1,2})[，、,:：\s]',text) and not named:
            return 'other_name'
        direct = bool(at or named or quote.get('side')=='self')
        if not direct and re.match(r'^[一-龥]{2,3}(?:，|,|：|:|\s)?你(?:几时|什么时|几点|明天|在哪|来不来)',text):
            return 'other_name'
        return ''

    def _route(self,m,peer,quote,hist,now,*,named=False):
        cfg, db = self.cfg, self.db
        room, text = m['room'], m['direct_text'].strip()
        named = named or turns.called(text,cfg.name)
        other = self._target(m, quote, named)
        if other:
            return '', other
        at = cfg.bot in m['mentions']
        active = first(db,'''SELECT * FROM notes WHERE room=? AND peer=? AND ts BETWEEN ? AND ?
                             ORDER BY ts DESC,seq DESC LIMIT 1''', room,peer,now-cfg.follow_seconds,now)
        # My own farewell ends the previous point. It does not mute someone who
        # comes back with a substantive thought. A person's stop still wins below.
        closed = active.get('move')=='close'
        strand = quote.get('strand') or active.get('strand') or m['id']
        direct = bool(at or named or quote.get('side')=='self')
        anchor = next((i for i,x in enumerate(hist) if x['side']=='self' and
                       x['mid']==active.get('mid')),None)
        follow = anchor is not None and sum(x['speaker']!=peer for x in hist[:anchor])<=3
        pending = first(db,"SELECT 1 FROM drafts WHERE room=? AND peer=? AND stage='ready'",room,peer)
        if turns.stop_request(text,cfg.name):
            if not (direct or follow or pending):return '', 'listen'
            db.execute('INSERT OR REPLACE INTO pause VALUES(?,?,?)',(room,peer,now+1800))
            return '', 'stop'
        if closed and follow and not direct:
            follow = (now-active['ts']<=90 and len(turns.norm(text))>=7 and anchor==0
                      and not re.search(r'晚安|拜拜|下次聊|改天聊|先睡了|再见',text))
            if not follow:
                return '', 'closed'
        if first(db,'SELECT 1 FROM pause WHERE room=? AND peer=? AND until_ts>?',room,peer,now):
            if not direct:
                return '', 'paused'
            db.execute('DELETE FROM pause WHERE room=? AND peer=?',(room,peer))
            if not quote:
                strand = m['id']
        if direct:
            return strand, 'direct'
        if cfg.direct_only:
            return '', 'listen'
        if follow or (pending and text and not m['mentions']):
            return strand, 'follow'
        # A third person can pick up the argument without an @. Require a concrete link.
        anchor = next((x for x in hist[:4] if x['side']=='self' and now-x['ts']<=90),None)
        if anchor and text:
            previous = first(db,'SELECT * FROM notes WHERE room=? AND mid=?',room,anchor['mid'])
            if previous and previous['peer']!=peer and previous['move']!='close':
                evidence = ' '.join([previous['topic'],previous['point'],previous['pending'],anchor['body']])
                shared = events.topic_terms(text) & events.topic_terms(evidence)
                if len(shared)>=2 and not turns.stopping(text,cfg.name):
                    return previous['strand'],'group_follow'
        # These checks admit a conversation for one model decision. A legacy
        # zero remains opt-out. No draw decides whether to speak.
        # Only other people's explicit wishes and privacy stop a look here. Whether
        # joining fits (length, mood, who is talking, her own last line) is her call.
        if not cfg.join_rate or not turns.norm(text) or curiosity.avoid_join(text):
            return '', 'listen'
        if first(db,"SELECT 1 FROM pause WHERE room=? AND until_ts>?",room,now):
            return '', 'paused'
        if first(db,"SELECT 1 FROM idle WHERE room=? AND kind='join' AND until_ts>?",room,now):
            return '', 'cooldown'
        if not self._join_budget(now):return '', 'give_space'
        return m['id'], 'join'

    def _notice_route(self,kind,m,peer,now):
        """A poke at her counts as being addressed. A recall is like an unaddressed remark:
        it needs the same room for joining in. Later gates (in flight, burst, schedule) still apply."""
        cfg, db = self.cfg, self.db
        room = m['room']
        if first(db,'SELECT 1 FROM pause WHERE room=? AND peer=? AND until_ts>?',room,peer,now):
            return '', 'paused'
        if kind=='poke':
            return m['id'], 'poke'
        if cfg.direct_only or not cfg.join_rate:
            return '', 'listen'
        if first(db,"SELECT 1 FROM pause WHERE room=? AND until_ts>?",room,now):
            return '', 'paused'
        if first(db,"SELECT 1 FROM idle WHERE room=? AND kind='join' AND until_ts>?",room,now):
            return '', 'cooldown'
        if not self._join_budget(now):return '', 'give_space'
        return m['id'], 'recall'

    def hear(self, raw: dict, now: int, *, backfill=False):
        with self.db:
            return self._hear(raw,now,backfill)

    def ingest(self, raw, now, *, parsed=None, track_images=False, **context):
        """Commit a live line without invoking the conversation model."""
        with self.db:
            return self._store(raw, now, False, parsed=parsed, member=context, track_images=track_images)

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
        history = memory.recent(db,room,now) if member is None and not backfill else []
        quote = first(db,'SELECT * FROM lines WHERE room=? AND mid=? AND ts<=?',room,m['reply_to'],now)
        timeline=getattr(getattr(self,'studio',None),'timeline',None)
        if timeline:
            if any(timeline.withdrawn(room,None,row['id']) for row in flow or (m,)):
                return quiet('interrupted')
            history=[x for x in history if not timeline.withdrawn(room,None,x['mid'])]
            if quote and timeline.withdrawn(room,None,m['reply_to']):quote={}
        if raw.get('_bot') or member and member.get('bot'):
            other_ai.mark(db,uid,cfg.july,now)
        ai = other_ai.detail(db,uid,cfg.july)
        notice = ''
        writing = self.controls.get('writer',True)
        stamp = now
        if member is not None:
            from .mate_live import classify
            self._expire(room,now)
            notice = raw.get('_notice','')
            stamp = min(raw['time'],now) if type(raw.get('time')) is int else now
            member['bot'] = ai['by']=='qq' or (uid==cfg.july and (raw.get('_bot') or member.get('bot',False)))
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
        if member is not None or backfill:
            targets = list(m['mentions'])
            if quote.get('side')=='human':
                target = first(db,'SELECT user FROM handles WHERE room=? AND id=?',room,quote['speaker'][1:])
                if target:
                    targets.append(target['user'])
            joins = quote.get('side')=='self' or cfg.bot in targets or any(
                other_ai.detail(db,u,cfg.july)['is'] for u in targets)
            direct = (cfg.bot in m['mentions'] or quote.get('side')=='self'
                      or not self._target(m,quote) and (turns.called(m['direct_text'],cfg.name)
                          or member and member.get('talking')))
            other_ai.incoming(db,room,uid,cfg.july,mid,stamp,direct=direct and not notice,
                              joins=joins and not notice,history=backfill,info=ai)
            if ai['is']:
                db.execute('INSERT OR IGNORE INTO lines_ai VALUES(?,?)',(room,mid))
                if member is not None:
                    used = db.execute('SELECT used FROM ai_rounds WHERE chat=?',(room,)).fetchone()[0]
                    heard = replace(heard,ai=True,ignorable=heard.ignorable or bool(used))
        if backfill:
            if getattr(self,'local_media',False):
                directory.remember(db,room,mid,stamp,(),uid,raw.get('_display',''))
            return quiet(route)
        if getattr(self,'local_media',False):
            directory.remember(db,room,mid,stamp,m['images'],uid,raw.get('_display',''))
        if not ai['is'] and self.controls['background'] and not cards.cleared(db,uid,stamp):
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
        # The first observation can create its own tables. Only accept that
        # change while holding the writer lock, starting from our known schema.
        worker = getattr(self, '_initialized_for', None)
        initialized = worker is not None and worker.engine_schema == db.execute('PRAGMA schema_version').fetchone()[0]
        mentions = [] if ai['is'] else events.observe(db,room,m['text'],now)
        if initialized:
            worker.engine_schema = db.execute('PRAGMA schema_version').fetchone()[0]
        if member is not None:
            return dict(heard=replace(heard, seq=seq), message=m, quote=quote, route=route,
                        manage=(room,uid,mid,stamp,text,repeat) if manage else None)
        return SimpleNamespace(seq=seq, timeline=timeline, m=m, raw=raw, peer=peer, history=history, quote=quote, notice=notice,
                               writing=writing, strand=strand, route=route, manage=manage,
                               repeat=repeat, mentions=mentions, stamp=stamp)

    def _admission(self, room, now):
        db = self.db
        if first(db,"SELECT 1 FROM drafts WHERE room=? AND stage='claimed'",room):
            return quiet('in_flight')
        sent=memory.rows(db,"SELECT ts,side FROM lines WHERE room=? AND side='self' AND ts>? AND kind!='history' LIMIT 8",room,now-120)
        if turns.busy_room(sent,now):
            return quiet('burst')

    def _hear(self, raw, now, backfill, *, parsed=None, flow=()):
        line = self._store(raw, now, backfill, parsed=parsed, flow=flow)
        if isinstance(line, dict):
            return line
        db,cfg = self.db,self.cfg
        timeline,m,raw,peer,history,quote = line.timeline,line.m,line.raw,line.peer,line.history,line.quote
        room,uid,mid,text = m['room'],m['user'],m['id'],m['direct_text']
        notice,writing,strand,route = line.notice,line.writing,line.strand,line.route
        manage,repeat,mentions,stamp = line.manage,line.repeat,line.mentions,line.stamp
        if not strand:
            return quiet(route)
        blocked = self._admission(room, now)
        if blocked:
            return blocked
        # The line (and any grouped receipts) survives a failed or interrupted model turn.
        db.commit()
        state = rhythm.state(db,room,uid,now,cfg.timezone,self.online_until)
        if getattr(self,'relations',None):
            self.relations.tone(room,uid,state)
        if cfg.july and uid==cfg.july and state['available']:
            state['tone']=state['tone'].replace('还不熟，别自来熟。','跟熟悉的人说话，可以自然地亲近一点。')
        if not state['available']:
            return quiet('away')
        if not m['text'].strip() and not m['images']:
            return quiet('empty')
        if not m['images'] and m['missing'] and not m['direct_text'].strip() and '未' in m['text']:
            return quiet('unreadable')
        if mentions and route!='join':
            with _outside_turn_transaction(db):
                self._reflect(mentions[0],now)
        if timeline:
            history=[x for x in history if not timeline.withdrawn(room,None,x['mid'])]
            if quote and timeline.withdrawn(room,None,m['reply_to']):quote={}
        retry_recalls=getattr(timeline,'retry_recalls',None)
        if retry_recalls:retry_recalls(db)
        mem = memory.context(db,room,peer,strand,m['text'],now,history)
        # She decides whether and when to drift to a neighbouring topic. The host only
        # withholds it when there is nothing of hers to link from or the content is unseen.
        may_bridge = (route in ('direct','follow','group_follow','join') and bool(mem['own_recent'] or history)
                      and not m['missing'] and not m['images'])
        images = list(m['images'])
        quote_images = 0
        if quote and re.search(r'\[原图\d+\]',quote['body']):
            if len(images)<3 and self.resolve_quote:
                try:
                    pixels = self.resolve_quote(room,m['reply_to'])
                    images.append(qq._image_uri({'file_id':'quote'},room,lambda *_:pixels))
                    quote_images = 1
                except Exception:
                    pass
            if not quote_images or quote['body'].count('[原图')>1:
                m['missing'].append('quoted_image')
        if isinstance(self.album,emoji_library.Library):
            state['sticker']=chat_style.intent(state,text)
        if self.controls['stickers']=='off':state['sticker']=''
        choices=[]
        if getattr(self,'public',None) and route in ('direct','follow','group_follow'):
            choices=self.public.choices(m['direct_text'])
        options = self.album.offer(db,self._sticker_place(room),state['sticker'],now) if self.album and state['sticker'] and len(images)<4 else []
        ctx = dict(task='群聊',is_july=bool(cfg.july and uid==cfg.july),route=route,now=now,speaker=peer,text=m['text'][:3000],
                   direct_text=m['direct_text'][:1600],quote=memory.projection(quote),
                   quoted_but_missing=bool(m['reply_to'] and not quote),
                   missing=m['missing'],original_count=len(m['images']),quote_images=quote_images,
                   state={k:v for k,v in state.items() if k!='familiarity'}, # Her words come from the tone, never from the number.
                   public_events=mentions[:2],may_bridge=may_bridge and not quote_images and
                   not m['missing'] and not (m['reply_to'] and not quote),
                   initiative=initiative_level(cfg.join_rate),
                   room_facts=room_facts(db,room,peer,history,now),
                   stickers=[dict(id=x['id'],image_index=i+1+len(images)) for i,x in enumerate(options)],**mem)
        if isinstance(self.album,emoji_library.Library) and self.controls['stickers']!='off':
            ctx['sticker_moods']=self.album.moods(db,self._sticker_place(room),now)
        if manage and route in ('direct','follow'):
            allowed=[]
            if self.controls['moderateMute']:allowed.append('mute')
            if self.controls['moderateRelease']:allowed.append('release')
            if self.controls['moderateRecall'] and recall.candidate(text,repeat):allowed.append('recall')
            if allowed:ctx['moderation_choices']=allowed
        if choices:ctx['public_choices']=[dict(index=i+1,source=x['source'],title=x['title'],summary=x['summary']) for i,x in enumerate(choices)]
        ctx['room_context']=room_context.context(db,room,peer,now,cfg.timezone)
        if route in ('direct','follow'):
            facts=group_memory.context(db,room,peer,now,zone=cfg.timezone)
            if facts:ctx['member_history']=facts
            if self.controls['background']:
                background=biography.context(db,room,uid,now,zone=cfg.timezone)
                if background:ctx['speaker_background']=background
        images.extend(x['uri'] for x in options)
        decision = None
        tool=''
        if cfg.adapt and route in ('direct','follow'):
            label=learning.observe(db,room,peer,m['direct_text'],m['reply_to'],now)
            if self.controls['recipes']:
                evolution.feedback(db,room,peer,m['reply_to'],now,label)
                tool=evolution.prepare(db,room,peer,mid,ctx,now)
            decision = learning.plan(db,room,peer,mid,now,context=ctx)
            if decision and decision['hint']:
                ctx['local_style'] = decision['hint']
        idea={}
        if cfg.curiosity:
            idea=curiosity.prepare(db,room,peer,mid,strand,cfg.name,ctx,decision)
            if decision and decision['hint'] and 'local_style' not in ctx:
                decision=None
        if self.controls.get('oldvoice',True):
            # Studio can create a fresh Engine for each turn.
            host = getattr(self,'studio',None) or self
            cache = vars(host).setdefault('_voice_lines_cache',{})
            ctx.update(voice_lines.context(db,room,now,cfg.timezone,getattr(host,'home',None),cache))
        if cfg.reply_length != 'auto':
            ctx['length_hint'] = cfg.reply_length
        if self.controls.get('threads',True):
            ctx.update(threads.context(db,room,now,m,peer,cfg.bot,cfg.name,timeline))
        if writing:
            if flow:
                ctx['recent'] = (ctx['recent'] + [dict(who=peer,said=row['text']) for row in flow[:-1]])[-8:]
            ctx['tastes'] = writer.match(cfg.tastes,ctx)
        if notice:
            ctx['notice']=dict(kind=route,who=peer,note='对方在群里戳了戳你，不是文字消息。可以回一句、戳回去，也可以不理（move 用 pass）。' if route=='poke'
                else '有人撤回了消息，内容你已经看不到，也不要猜或复述。多数时候不用理（move 用 pass），想接一句也行。')
        if route in ('join','recall'):
            db.execute("INSERT OR REPLACE INTO idle VALUES(?,'join',?)",(room,now+LOOK_SECONDS[ctx['initiative']]))
        if (getattr(self,'studio',None) and route in ('direct','follow','join','group_follow','poke','recall') and self.controls['lookup']!='off'):
            client=getattr(self.model,'delegate',self.model)
            guard=lambda:self.studio.live_allowed(room) and (not getattr(client,'guard',None) or client.guard())
            self.research=research.Tools(self.studio,uid,now,mid,guard,room=room,db=db,merged=len(flow)>1,zone=cfg.timezone)
            if flow:self.research.search_request='\n'.join(row['direct_text'] for row in flow)
            self.research.observing=route not in ('direct','follow','poke')
            self.research.card_sources=[item for row in flow or (m,) for item in row.get('sources',[])][:2]
            body = m['text'] if writing and flow else raw.get('message',raw.get('raw_message'))
            workshop_tools.describe(self.research,body=body,quote=quote.get('body') if quote else '')
            workshop_tools.bind_chat(self.research,m['reply_to'],quote_images if quote else None)
        trace = self.research.trace if self.research else []
        if not writing and self.controls['tone'] and tone.burst(db,room,strand,ctx):
            ctx['burst_brake']=True
        with _outside_turn_transaction(db):
            packet,err = self._generate(ctx,images,retry=route in ('direct','follow','poke'),trace=trace,room=room)
            if self.research and not self.research.recheck():return quiet('interrupted')
        if not writing or not packet or packet['move']=='pass':
            self._trace(room,mid,now,trace)
        if not packet:
            return quiet(err)
        if route in ('direct','follow') and (packet['move']!='pass' or packet.get('signal') in ('insult','boundary','apology')):
            rhythm.interact(db,room,uid,now,packet['signal'])
        if manage:
            self._moderate((room,uid,mid,stamp,text,repeat),peer,route,packet,ctx.get('moderation_choices',[]),now)
        if 'tool_need' in ctx and 'build' in packet:
            evolution.propose(db,room,ctx['tool_need'],packet.pop('build'),now)
        if packet['move']=='pass':
            return quiet('pass')
        if self.controls['casual']:packet['text']=chat_style.finish(packet['text'])
        rewrite=getattr(self.research,'after_reply',None)
        if callable(rewrite):
            # Her own after_reply hook: may rewrite the text or decide to stay silent.
            with _outside_turn_transaction(db):
                revised=rewrite(packet['text'])
            if not self.research.allowed():return quiet('interrupted')
            if revised is None:
                if writing:self._trace(room,mid,now,trace)
                return quiet('pass')
            if tone.unsupported(revised,dict(ctx,tool_attempts=self.research.attempted)):
                trace.append('语气 · 已拦截 · '+tone.EXCUSE)
                self._trace(room,mid,now,trace)
                return quiet('pass')
            packet['text']=revised
        # Repeat admission after the unlocked interval, under the draft writer lock.
        if not db.in_transaction:
            db.execute('BEGIN IMMEDIATE')
        blocked = self._admission(room, now)
        if blocked:
            return blocked
        if (any(memory.withdrawn(db,room,row['id']) or timeline and timeline.withdrawn(room,None,row['id'])
                for row in flow or (m,))
                or first(db, 'SELECT 1 FROM pause WHERE room=? AND peer=? AND until_ts>?',room,peer,now)
                or first(db, "SELECT 1 FROM lines WHERE room=? AND speaker=? AND seq>? AND kind IN ('direct','follow','stop')",
                         room,peer,line.seq)
                or first(db, 'SELECT 1 FROM drafts WHERE room=? AND trigger=?',room,mid)
                or first(db, 'SELECT 1 FROM notes WHERE room=? AND trigger=?',room,mid)):
            return quiet('interrupted')
        if not (1<=packet.get('public_index',0)<=len(choices)):packet.pop('public_index',None)
        reason='没有匹配的表情情绪'
        mode=self.controls['stickers']
        if mode=='off':
            packet['sticker']=''
            reason='已关闭表情'
        elif isinstance(self.album,emoji_library.Library):
            after=chat_style.intent({**state,'sticker':''},packet['text'])
            mood=packet.pop('_mood',None)
            if mood=='不用':
                state['sticker']=''
                packet['sticker']=''
                options=[]
                reason='这句不配图'
            elif mood:
                if mood!=state['sticker']:
                    state['sticker']=mood
                    packet['sticker']=''
                    options=self.album.offer(db,self._sticker_place(room),mood,now)
            elif after and after!=state['sticker'] and not packet.get('sticker'):
                state['sticker']=after
                options=self.album.offer(db,self._sticker_place(room),after,now)
            packet['sticker']=chat_style.choose(packet,state,text,options,mode,selected=mood)
            if packet['sticker']:packet['_label']=state['sticker']
            if options:reason='语境或频率不适合'
            elif state['sticker']:reason='本群无可用图或还在冷却'
        from .quote import request_quote
        requested=request_quote(m['direct_text'])
        if notice:packet.pop('_native_quote',None)  # there is no real message to quote
        elif len(flow)<=1 and (requested is True or (requested is None and packet.pop('_native_quote',False))):
            packet['_reply_current']=True
        packet['_audit']=dict(reason=reason,tool=tool,background=bool(ctx.get('speaker_background')))
        self.bili_items=choices
        videos=bili_card.known_items(getattr(self,'studio',None),self.research,choices) if self.controls.get('bili_card',True) else ()
        try:public_feed.attach(packet,choices,videos=videos)
        except ValueError:
            if writing:self._trace(room,mid,now,trace)
            return quiet('unexpected_link')
        if writing:
            if self.controls['tone']:
                audit_ctx=dict(ctx,tool_attempts=getattr(self.research,'attempted',()))
                trace.append('语气 · 未重写 · '+('、'.join(tone.check(packet['text'],audit_ctx)) or '无'))
            self._trace(room,mid,now,trace)
            if self.research is None and packet.get('_typing_ms'):
                # Live pacing replaces lookup_log from the current session's trace.
                self.research=SimpleNamespace(trace=trace)
        if cfg.curiosity:
            curiosity.annotate(packet,idea)
        if decision:
            packet['_style'] = {'version':decision['version']}
        return self._stage(room,peer,now,strand,mid,route,packet)

    def _moderate(self, admitted, peer, route, packet, choices, now):
        db,cfg = self.db,self.cfg
        room,uid,mid,stamp,text,repeat = admitted
        prior=False
        if 'mute' in choices:
            from .moderation import is_attack
            db.execute("DELETE FROM direct_attack WHERE ts<?",(now-600,))
            if packet['signal']=='apology':
                db.execute("DELETE FROM direct_attack WHERE room=? AND peer=?",(room,peer))
            elif packet['signal']=='insult' and is_attack(text):
                prior=bool(db.execute("""SELECT 1 FROM direct_attack WHERE room=? AND peer=? AND mid<>?
                    AND ts BETWEEN ? AND ?""",(room,peer,mid,now-600,stamp)).fetchone())
                db.execute("INSERT OR REPLACE INTO direct_attack VALUES(?,?,?,?)",(room,peer,mid,stamp))
        if (packet.get('moderation') in choices
                and (packet['moderation']!='mute' or prior)):
            current=rhythm.state(db,room,uid,now,cfg.timezone,self.online_until)
            self.management=(room,uid,mid,stamp,text,route,dict(packet,_single=True,_repeat=repeat),current)

    def _trace(self,room,mid,now,trace):
        if trace:
            self.db.execute("INSERT OR REPLACE INTO lookup_log VALUES(?,?,?,?)",
                (room,mid,now,json.dumps(trace,ensure_ascii=False)))
            self.db.execute("DELETE FROM lookup_log WHERE ts<?",(now-14*86400,))

    def _generate(self,ctx,images,*,retry=False,share=False,trace=None,room=''):
        if trace is None:trace=[]
        group = ctx.get('task')=='群聊' and not share
        writing = group and self.controls.get('writer',True)
        review = tone.Review(trace) if self.controls['tone'] and group and not writing else None
        for attempt in range(2 if retry or review else 1):
            try:
                system=voice.for_turn(self.system,ctx,self.cfg.relationship)
                if ctx.get('task')=='群聊' and self.controls.get('oldvoice',True):
                    system=voice.old_style(system,tastes=writing)
                else:
                    if not group or not self.controls['tone']:
                        system=system.replace(voice.DIALOGUE,voice.DIALOGUE.removeprefix(voice.TONE_RULES))
                    if writing:system+='\n'+voice.TASTES_RULE
                if ctx.get('task')=='群聊':
                    system+='\n'+turns.MISSING_IMAGE_GUIDE
                    if 'threads' in ctx:
                        system+='\n'+turns.THREAD_GUIDE
                if not share and getattr(self,'research',None) and not attempt:
                    raw=self.research.generate(self.model,system,ctx,images,ctx['now'])
                    if type(raw) is dict and (self.research.steps or getattr(self.research,'external_read',False)):
                        raw=dict(raw)
                        raw.pop('moderation',None)
                        ctx={**ctx,'tool_results':self.research.events,'tool_attempts':sorted(self.research.attempted)}
                else:
                    if not share:system+=workshop_tools.overlay_text(getattr(self,'studio',None))
                    if not share and ctx.get('task') in ('群聊','私聊'):
                        raw=agent_loop.plain(self.model,system,ctx,images,ctx['now'],trace)
                    else:raw=self.model.generate(system,ctx,images,ctx['now'])
            except ModelError as e:
                if writing:trace.append('writer · 未运行')
                return review.fallback(ctx,e.code) if review else (None,e.code)
            packet, reason = turns.validate(raw,ctx,share=share,reply_chars=self._limit('reply_chars'))
            if packet is not None:
                reason=curiosity.validate(packet,ctx) if self.cfg.curiosity else ''
                if not reason:
                    if not share and ctx.get('task')=='群聊':
                        if raw.get('quote') is True:packet['_native_quote']=True
                        delay=raw.get('typing_ms')
                        if type(delay) in (int,float) and 0<=delay<=3000:packet['_typing_ms']=round(delay)
                        if 'sticker_moods' in ctx and 'sticker_mood' in raw:
                            label=raw.get('sticker_mood')
                            packet['_mood']=label if label in ctx['sticker_moods'] else '不用'
                        if 'tool_results' not in ctx and raw.get('moderation') in ('mute','release','recall'):
                            packet['moderation']=raw['moderation']
                            if raw.get('category') in ('abuse','spam','harassment'):packet['category']=raw['category']
                        if ctx.get('tool_need') and evolution.valid(ctx['tool_need'],raw.get('build')):packet['build']=raw['build']
                    if writing:
                        host=getattr(self,'studio',None) or self
                        packet=writer.write(self.model,self.cfg,ctx,packet,getattr(host,'home',None),
                                            room,self._limit('reply_chars'),trace,
                                            seconds=getattr(host,'settings',{}).get('writerSeconds',writer.TIMEOUT))
                    if review:
                        packet=review.assess(packet,ctx,attempt)
                        if packet is None:
                            ctx={**ctx,'rewrite_hint':'自然重写这一轮，避免'+'、'.join(review.reasons)}
                            continue
                    return packet,''
            if not retry:break
            ctx = {**ctx,'repair':reason,'rejected':str(raw.get('text',''))[:200] if isinstance(raw,dict) else ''}
        if writing:trace.append('writer · 未运行')
        return review.fallback(ctx,'rejected') if review else (None,'rejected')

    def _limit(self,name):
        return limits.get(getattr(getattr(self,'studio',None),'home',None),name)

    def _stage(self,room,peer,now,strand,mid,route,packet):
        token = uuid.uuid4().hex
        if character.id != character.DEFAULT:
            packet = dict(packet, _character=character.id)
        self.db.execute("INSERT INTO drafts VALUES(?,?,?,?,?,?,?,?,'ready')",
             (token,room,peer,now,strand,mid,route,json.dumps(packet,ensure_ascii=False)))
        return dict(status='draft',room=room,token=token,text=packet['text'],route=route,
                    move=packet['move'],sticker=packet['sticker'],
                    **({'typing_ms':packet['_typing_ms']} if '_typing_ms' in packet else {}))

    def _expire(self,room,now):
        # Leave late receipts reconcilable without retrying the original send.
        self.db.execute("""UPDATE drafts SET stage='uncertain' WHERE room=? AND
                      stage='claimed' AND ts<?""", (room,now-120))
        self.db.execute("DELETE FROM drafts WHERE room=? AND stage='ready' AND ts<?",(room,now-self._limit('message_age_seconds')))

    def claim(self,token,now):
        """Return at most one gated adapter request. Does not itself send anything."""
        with self.db:
            draft = first(self.db,"SELECT * FROM drafts WHERE token=? AND stage='ready'",token)
            if not draft or draft['room'] not in self.cfg.rooms or not 0<=now-draft['ts']<=self._limit('message_age_seconds'):
                return None
            self._expire(draft['room'],now)
            if self.db.execute("""UPDATE drafts SET stage='claimed',ts=? WHERE token=? AND stage='ready'
                         AND NOT EXISTS (SELECT 1 FROM drafts WHERE room=? AND stage='claimed')""",
                               (now,token,draft['room'])).rowcount!=1:
                return None
            out = json.loads(draft['payload'])
            segments = mate.spoken(out)
            if out.get('_sticker_only'):
                segments = []
            elif out.get('_relay'):
                segments = [out['_relay']]
            elif out.get('_picture'):
                blob = first(self.db,'SELECT body FROM display_media WHERE room=? AND mid=? AND idx=?',
                             draft['room'],*out['_picture']).get('body')
                blob = blob and preview_image.original(bytes(blob))
                if blob and preview_image.moments(blob):
                    blob = b''  # Only the grid made for the model is left, not the animation.
                segments = [dict(type='image',data=dict(file='base64://'+base64.b64encode(blob).decode()))] if blob else []
            elif out.get('_quote_mid'):
                if out.get('_to'):
                    if segments[0]['type']=='text':
                        segments[0]['data']['text'] = ' '+segments[0]['data']['text']
                    segments.insert(0,dict(type='at',data=dict(qq=out['_to'])))
                segments.insert(0,dict(type='reply',data=dict(id=out['_quote_mid'])))
            elif out.get('_reply_current') and draft['trigger'] and draft['route']!='share':
                segments.insert(0,dict(type='reply',data=dict(id=draft['trigger'])))
            if self.album and out['sticker']:
                room,key=draft['room'],out['sticker']
                scoped=isinstance(self.album,emoji_library.Library)
                uri=self.album.resolve(key)
                if uri and out.get('_sticker_only'):
                    # One she named by its picture may go out again the same day.
                    if not self.album.available(self.db,self._sticker_place(room),now,self.controls['stickers'],None if out.get('_again') else key):
                        uri=''
                elif uri and scoped:
                    candidates=self.album.offer(self.db,self._sticker_place(room),out.get('_label',''),now)
                    if not any(item['id']==key for item in candidates):
                        uri=''
                        if '_audit' in out:out['_audit']['reason']='授权或冷却发生变化'
                if uri:
                    segments.append(dict(type='image',data=dict(file='base64://'+uri.split(',',1)[1],
                                                                sub_type=1,summary='[动画表情]')))
                else:
                    out['sticker']=''
                    self.db.execute('UPDATE drafts SET payload=? WHERE token=?',(json.dumps(out),token))
            if not segments:
                self.db.execute('DELETE FROM drafts WHERE token=?',(token,))
                return None
            return {'action':'send_group_msg','params':{
                    'message_type':'group','group_id':draft['room'],'message':segments}}

    def settle(self,token,mid,now):
        """Use the real outgoing message id on confirmation. None means a definite rejection."""
        with self.db:
            d = first(self.db,"SELECT * FROM drafts WHERE token=? AND stage IN ('claimed','uncertain')",token)
            if not d or d['room'] not in self.cfg.rooms:
                return False
            if mid is not None and (not isinstance(mid,(str,int)) or isinstance(mid,bool)
                                    or not str(mid) or first(self.db,'SELECT 1 FROM lines WHERE room=? AND mid=?',
                                                             d['room'],str(mid))):
                return False
            if self.db.execute("DELETE FROM drafts WHERE token=? AND stage IN ('claimed','uncertain')", (token,)).rowcount!=1:
                return False
            if mid is None:
                return False
            memory.note(self.db,d,str(mid),d['ts'] if d['stage']=='uncertain' else now)
            if memory.withdrawn(self.db,d['room'],str(mid)):
                return True
            out = json.loads(d['payload'])
            if 'thread' in out:
                # Output id keeps this basis separate from the trigger's lookup and pacing log.
                summary = ['群聊主线 · '+out['thread']+' · '+out['about']]
                self.db.execute('INSERT OR IGNORE INTO lookup_log VALUES(?,?,?,?)',
                                (d['room'],str(mid),now,json.dumps(summary,ensure_ascii=False)))
                self.db.execute('DELETE FROM lookup_log WHERE ts<?',(now-14*86400,))
            evolution.delivered(self.db,d['room'],str(mid),d['peer'],now,out)
            if self.cfg.curiosity:
                curiosity.delivered(self.db,d,str(mid),out,d['ts'] if d['stage']=='uncertain' else now)
            if self.cfg.adapt and d['stage']=='claimed' and now-d['ts']<=120:
                learning.delivered(self.db,d['room'],d['peer'],str(mid),now,out.get('_style'))
            if self.album and out['sticker']:
                self.album.used(self.db,self._sticker_place(d['room']),out['sticker'],now)
                if getattr(self,'local_media',False) and hasattr(self.album,'preview'):
                    try:
                        image=self.album.preview(out['sticker'])
                        if image:directory.remember(self.db,d['room'],str(mid),now,[image])
                    except (OSError,KeyError,ValueError):
                        pass
            if out.get('_picture') and getattr(self,'local_media',False):
                self.db.execute('INSERT OR REPLACE INTO display_media SELECT room,?,0,?,body FROM display_media WHERE room=? AND mid=? AND idx=?',
                                (str(mid),now,d['room'],*out['_picture']))
            if d['route']=='share':
                events.mark_shared(self.db,d['room'],out['key'],now,revision=out['revision_id'])
            return True

    def opinion(self,key,now):
        """Only public data can enter a reusable opinion. No room, user or history input."""
        with self.db:
            return self._public_opinion(key,now)

    def _public_opinion(self,key,now):
        def create(data):
            answer = self.model.generate(voice.prompt(self.cfg.name,self.cfg.persona,public=True),data,[],now)
            return answer.get('opinion')
        try:
            return events.generate_public_opinion(self.db,key,now,create)
        except (ModelError,ValueError):
            return None

    def _reflect(self,event,now):
        if event.get('opinion') or not self.cfg.public_daily:
            return
        # One attempt per revision per UTC day. Leave capacity for ordinary replies.
        if isinstance(self.model,Model):
            used = self.model.usage(now)
            if billing.low(used, 2):
                return
        self.db.execute("""CREATE TABLE IF NOT EXISTS reflections(
                      day INTEGER,event TEXT,revision INTEGER,PRIMARY KEY(day,event,revision))""")
        day = now//86400
        if self.db.execute("""INSERT OR IGNORE INTO reflections
               SELECT ?,?,? WHERE (SELECT count(*) FROM reflections WHERE day=?)<?""",
               (day,event['key'],event['revision'],day,self.cfg.public_daily)).rowcount==1:
            opinion = self._public_opinion(event['key'],now)
            if opinion:
                event.update(opinion=opinion,opinion_at=now)

    def propose(self,room,now):
        with self.db:
            db = self.db
            if room not in self.cfg.rooms:
                return quiet('room')
            if not self.cfg.public_daily:
                return quiet('give_space')
            memory.cleanup(db,room,now)
            self._expire(room,now)
            state = rhythm.state(db,room,'',now,self.cfg.timezone,self.online_until)
            if not state['available'] or state['activity'] not in ('闲聊','休息'):
                return quiet('away')
            last = first(db,'SELECT * FROM lines WHERE room=? AND ts<=? ORDER BY ts DESC, seq DESC LIMIT 1',
                         room,now)
            if (not last or last['side']=='self' or not 600<=now-last['ts']<=6*3600
                or last['kind']=='history' or first(db,'SELECT 1 FROM pause WHERE room=? AND until_ts>?',room,now)
                or first(db,"SELECT 1 FROM idle WHERE room=? AND kind='share' AND until_ts>?",room,now)
                or first(db,"SELECT 1 FROM drafts WHERE room=? AND (stage='claimed' OR ts>=?)",room,now-60)):
                return quiet('give_space')
            event = events.suggest(db,room,now)
            if not event:
                return quiet('nothing_new')
            db.execute("INSERT OR REPLACE INTO idle VALUES(?,'share',?)",(room,now+1800))
            if self.controls.get('mate'):
                from .mate_live import share
                db.commit()  # never hold the write lock across a model call
                packet,err = share(self,room,event,now)
            else:
                self._reflect(event,now)
                packet,err = self._generate(dict(task='主动分享',now=now,state=state,public_events=[event],
                           own_recent=[],used_points=[],may_bridge=False),[],share=True)
            if not packet or packet['move']=='pass':
                return quiet(err or 'pass')
            if re.search(r'https?://',packet['text'],re.I):
                return quiet('unexpected_link')
            if self.controls['casual'] and not self.controls.get('mate'):packet['text']=chat_style.finish(packet['text'])
            packet.update(key=event['key'],revision_id=event['revision'],text=packet['text']+' '+event['url'])
            return self._stage(room,'',now,'share-'+uuid.uuid4().hex,'','share',packet)
