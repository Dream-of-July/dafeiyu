"""Requests live in the inbox. Only its consumer can reserve a private delivery."""
from collections import Counter
from concurrent.futures import Future, wait
import json
import random
import secrets
import threading
import time
from typing import NamedTuple

from . import cards, character, localtime, mate, model, names, other_ai, owner, rhythm, voice
from . import private_inbox as base, visits

PICK = """你是{character}。{persona}
{asker}托你去私聊几个人：{about}。下面是你能私聊到的人，后面是你们熟不熟、你记得他什么。挑你自己喜欢的、这会儿真想跟他说一句的，最多 {count} 个，不用凑满。
只输出一个 JSON：{{"pick":["p1","p3"]}}"""
SAY = """这次没人找你，是{asker}托你来跟他说：{about}。
照你记得的他来说：你们聊过什么、他最近在忙什么，挑一件自然带上，让他看得出这句是专门说给他的。记得的不多就简单说一句，别编。送祝福、问候就当是你自己想说的，不用交代谁让你来的；替人带话就说清楚是谁让你带的。只提他自己说过的，或者他在场时聊过的，别说是从哪儿记下来的。
别用「在吗」起头，头一句就说到正事，一两条就够。实在不合适就空着。"""
REPORT = """你刚才替他跑腿去说：{about}。结果：{results}。跟他说一声，随口讲给谁说了、谁没说成和为什么，别像报表。结果里没写的别编。"""
DAILY, PER_PERSON, PER_ASKER, BATCH = 10, 2, 2, 5
LIMIT = '今天跑腿的次数用完了'
LOOK = 3  # seconds between two looks while an errand is under way
GAP = 8, 25  # seconds between two people, about what typing to the next one takes
TALKING = 120  # somebody who is chatting with her right now is left for later
STATUS = '你正在替他跑腿去说：{about}。{parts}。他问起就照这个说清楚，这里没写的别编；没问就不用报。'


class Order(NamedTuple):
    id: str
    asker: str
    name: str
    room: str
    mid: str
    ts: int
    refs: str
    made: int
    about: str
    pick: int
    state: str


def _key(label):
    return label.strip().lstrip('@＠').strip().casefold()


class Queue:
    def __init__(self, store):
        self.store, self.app, self.box = store, store.app, store.box
        self.db = self.box.db
        self.ready = bool(self.db.execute("SELECT 1 FROM sqlite_master WHERE name='errands'").fetchone())
        self.busy, self.look = self.ready, 0
        if self.ready:
            with self.db:
                self.db.execute("""UPDATE errand_people SET status=CASE WHEN EXISTS(
                    SELECT 1 FROM inbox i WHERE i.uid=errand_people.uid AND i.mid=errand_people.mid
                    AND i.receipt IS NOT NULL) THEN 'sent' ELSE 'unknown' END WHERE status='sending'""")
                for key, in self.db.execute("SELECT id FROM errands WHERE state='reporting'").fetchall():
                    self._delete(key)
                if not store.enabled():
                    self.clear()
                elif self.app.controls.get('errand','owner') == 'owner':
                    self.restrict()

    def _init(self):
        if self.ready:
            return
        self.store._init()
        self.db.execute("""CREATE TABLE IF NOT EXISTS errands(
            id TEXT PRIMARY KEY,asker TEXT UNIQUE,name TEXT,room TEXT,mid TEXT,ts INTEGER,
            refs TEXT,made INTEGER,about TEXT,pick INTEGER,state TEXT)""")
        self.db.execute("""CREATE TABLE IF NOT EXISTS errand_people(
            ticket TEXT,uid TEXT,name TEXT,status TEXT,reason TEXT,mid TEXT DEFAULT '')""")
        # Keep only a fingerprint for daily admission limits after completion or cancellation.
        self.db.execute("""CREATE TABLE IF NOT EXISTS errand_counts(
            peer TEXT,source TEXT PRIMARY KEY,ts INTEGER)""")
        self.db.execute("CREATE TABLE IF NOT EXISTS errand_delay(id INTEGER PRIMARY KEY,due INTEGER)")
        self.ready = True

    def _orders(self):
        with self.box._sql:
            return [Order(*r) for r in self.db.execute('SELECT * FROM errands ORDER BY rowid')] if self.ready else []

    def _delete(self, key):
        self.db.execute('DELETE FROM errand_people WHERE ticket=?', (key,))
        self.db.execute('DELETE FROM errands WHERE id=?', (key,))

    def clear(self):
        if self.ready:
            self.db.execute('DELETE FROM errand_people')
            self.db.execute('DELETE FROM errands')

    def drop(self, uid, mid=None, cutoff=None):
        for o in self._orders():
            if o.asker == uid and (mid is None or not o.room and mid in json.loads(o.refs)):
                if cutoff is None or o.ts <= cutoff:
                    self._delete(o.id)
            elif mid is None and (cutoff is None or o.made <= cutoff):
                self.db.execute("""UPDATE errand_people SET status='failed',reason='现在不能私聊',
                    uid='',name='这位好友' WHERE ticket=? AND uid=? AND status='pending'""", (o.id,uid))

    def restrict(self):
        if not self.ready:
            return
        mode = self.app.controls.get('errand', 'owner')
        if mode == 'all':
            return
        friends = self._friends() if mode == 'friends' else {}
        if friends is None:
            return  # Sending still requires a fresh list. Reconcile when connected.
        with self.box._sql, self.db:
            for o in self._orders():
                if o.asker != str(self.app.july) and o.asker not in friends:
                    self._delete(o.id)

    def _friends(self, age=0):
        try:
            friends = self.store._friends(age=age)
            return friends if friends or self.store.friends and friends is self.store.friends[3] else None
        except (AttributeError, ValueError, OSError, RuntimeError):
            return None

    def _permitted(self, db, uid, friends):
        mode = self.app.controls.get('errand','owner')
        return (uid and uid != self.box.bot and not other_ai.detail(db,uid)['is']
                and (uid == str(self.app.july) or mode == 'all' or mode == 'friends' and uid in friends))

    def _source(self, db, o):
        if (not self.store.enabled() or cards.hidden(db,o.asker)
                or o.ts <= max(self.box._cutoff(o.asker),cards.cutoffs(db,o.asker).get(o.asker,-1))):
            return False
        if o.room:
            return o.room in self.app.rooms and not visits._withdrawn(self.app,db,o.room,o.mid)
        # A pause or disconnection only suspends delivery. Check durable revocations here.
        return (self.box.choices.allowed(o.asker) and self.box._key(o.asker) not in self.box._refusals
                and not any(self.box._recalled(o.asker,m) for m in json.loads(o.refs)))

    def _eligible(self, db, o, uid):
        return (uid != o.asker and not cards.hidden(db,uid) and not other_ai.detail(db,uid)['is']
                and self.box._cutoff(uid)<0 and uid not in cards.cutoffs(db,uid)
                and self.store._eligible(uid))

    def _day(self, now):
        zone = self.app.settings.get('timezone',localtime.DEFAULT)
        start = base._day(now,zone)
        return start, localtime.midnight_from(start+1,zone)

    def _usage(self, now, pending=False):
        used = Counter(uid for uid, in self.db.execute("""SELECT uid FROM inbox WHERE mid LIKE 'visit:errand:%'
            AND status IN ('sending','unknown','sent') AND sent_at>=? AND sent_at<?""", self._day(now)))
        if pending and self.ready:
            used.update(uid for uid, in self.db.execute("SELECT uid FROM errand_people WHERE status='pending'"))
            used[''] += self.db.execute("SELECT coalesce(sum(pick),0) FROM errands WHERE state='pick'").fetchone()[0]
        return used

    def _labels(self, db, friends, room):
        labels = {u: [nick,self.box.contacts.get(u,{}).get('name','')] for u,nick in friends.items()}
        for r in dict.fromkeys([room,*self.app.rooms]):
            for uid,(card,aliases) in names.roster_names(db,r,list(friends),str(self.app.july)).items():
                labels[uid].extend([card,*aliases])
        for uid in labels:
            if uid == str(self.app.july):
                labels[uid].insert(0,owner.name)
            if uid in self.box.contacts:
                labels[uid].append(self.box._preferences(uid).get('address',('',))[0])
        return labels

    def _resolve(self, db, o, who, friends, mentions):
        labels = self._labels(db,friends,o.room)
        found, rows = set(), []
        for word in who:
            matches = {u for u,values in labels.items() if any(v and _key(v)==_key(word) for v in values)}
            tagged = {u for u,label in mentions if type(label) is str and _key(label)==_key(word)}
            matches = tagged or matches.intersection(u for u,_ in mentions) or matches
            if len(matches) != 1:
                rows.append(('',word,'failed','重名，分不清是哪个' if matches else '好友里没找到'))
                continue
            uid = matches.pop()
            if uid in found:
                continue
            found.add(uid)
            if uid not in friends or not self._eligible(db,o,uid):
                rows.append(('',word,'failed','好友里没找到'))
            else:
                rows.append((uid,word,'pending',''))
        return rows

    def accept(self, item, uid, name, mid, ts, *, room='', refs=(), mentions=(), epoch=None):
        if not self.store.enabled() or not uid or not mid:
            return 'errand_denied'
        if item == {'stop':True}:
            with self.box._sql, self.db:
                for o in self._orders():
                    if o.asker == uid:
                        self._delete(o.id)
            return ''
        if type(item) is not dict or set(item)-{'who','pick','about'}:
            return 'errand_shape'
        who, about = item.get('who',[]), item.get('about')
        count = item.get('pick',0 if who else 3)
        if (type(who) is not list or type(count) is not int or type(about) is not str or not about.strip()
                or any(type(w) is not str or not _key(w) for w in who)
                or (count != 0 if who else not 1 <= count <= BATCH) or len(who)>BATCH):
            return 'errand_shape'
        now = base._now()
        o = Order(secrets.token_hex(16),uid,owner.name if uid==str(self.app.july) else name,
                  room,mid,ts,json.dumps(refs or [mid]),now,about.strip(),count,'pick' if count else 'run')
        if epoch is None:
            epoch = self.store.epoch
        with self.store._group_db() as db:
            if (not self._source(db,o) or other_ai.detail(db,uid)['is']
                    or uid != str(self.app.july) and self.app.controls.get('errand','owner')=='owner'):
                return 'errand_denied'
            friends = self._friends()
            if friends is None:
                return 'errand_list'
            if not self._permitted(db,uid,friends):
                return 'errand_denied'
            rows = self._resolve(db,o,who,friends,mentions) if who else []
            with self.box._sql, self.db:
                if epoch != self.store.epoch or not self._source(db,o) or not self._permitted(db,uid,friends):
                    return 'errand_denied'
                self._init()
                self.db.execute('DELETE FROM errand_counts WHERE ts<?',(now-2*visits.LIFETIME,))
                peer = self.box._key(uid)
                source = self.box._key('|'.join((uid,room,mid)))
                if self.db.execute('SELECT 1 FROM errand_counts WHERE source=?',(source,)).fetchone():
                    return ''
                used = self._usage(now,True)
                orders = self.db.execute('SELECT count(*) FROM errand_counts WHERE peer=? AND ts>=? AND ts<?',
                                         (peer,*self._day(now))).fetchone()[0]
                running = next((x for x in self._orders() if x.asker == uid),None)
                if running:
                    # He wrote again while she was answering. That is the same request.
                    same = running.room == room and not room and set(json.loads(running.refs)) & set(refs)
                    return '' if same else 'errand_busy'
                if (uid!=str(self.app.july) and orders>=PER_ASKER
                        or used.total() + (count or sum(bool(u) for u,*_ in rows)) > DAILY
                        or any(u and used[u]>=PER_PERSON for u,*_ in rows)):
                    return 'errand_limit'
                self.db.execute('INSERT INTO errand_counts VALUES(?,?,?)',(peer,source,now))
                self.db.execute('INSERT INTO errands VALUES(?,?,?,?,?,?,?,?,?,?,?)',o)
                self._add(o,rows)
        self.busy, self.look = True, 0
        return ''

    def _add(self,o,rows):
        self.db.executemany('INSERT INTO errand_people(ticket,uid,name,status,reason) VALUES(?,?,?,?,?)',
                            [(o.id,*r) for r in rows])

    def _choose(self,db,o,friends,pool,now):
        scores = self.box._closeness_many(now)
        labels = self._labels(db,friends,o.room)
        table, lines = {}, []
        with self.box._sql:
            used = self._usage(now,True)
        for uid in sorted(friends,key=lambda u:scores.get(u,0),reverse=True):
            if used[uid]>=PER_PERSON or not self._eligible(db,o,uid):
                continue
            code = 'p'+str(len(table)+1)
            label = next((names.clean(v,owner=uid==str(self.app.july)) for v in labels[uid]
                          if v and names.clean(v,owner=uid==str(self.app.july))), '好友')
            table[code] = uid,label
            relation = rhythm.closeness_label(scores.get(uid)) or '初次接触'
            memories = [m for r in self.app.rooms for m in cards.people(db,r,[uid],now)]
            line = f"{code} {label} {relation} {'；'.join(memories[:2])}"
            lines.append(' '.join(line.split())[:165])
            if len(table)==15:
                break
        if not table:
            return [],'好友里没找到'
        persona = voice.visible_persona(character.settings(self.app).get('persona') or voice.CHARACTER)
        system = PICK.format(character=character.name,persona=persona,asker=o.name,about=o.about,count=o.pick)
        payload = model.TextPayload('\n'.join(lines),task='私聊')
        def valid():
            return self.store._awake(base._now()) and o in self._orders()
        pool.guard = valid
        for _ in range(2):
            if not valid():
                return None,''
            future = Future()
            def call():
                try:
                    future.set_result(pool.generate(system,payload,[],base._now()))
                except Exception as exc:
                    future.set_exception(exc)
            threading.Thread(target=character.worker(call),name='errand-pick',daemon=True).start()
            while not future.done():
                if not valid():
                    return None,''
                wait([future],timeout=.05)
            if future.exception():
                continue
            raw = future.result()
            if type(raw) is dict and type(raw.get('pick')) is list:
                codes = dict.fromkeys(c for c in raw['pick'] if type(c) is str and c in table)
                return [(*table[c],'pending','') for c in list(codes)[:o.pick]],'没挑到合适的人'
        return [],'挑人时没能得到结果'

    def _people(self,o):
        return self.db.execute('SELECT uid,name,status,reason FROM errand_people WHERE ticket=? ORDER BY rowid',
                               (o.id,)).fetchall()

    def _report(self,o):
        rows = self._people(o)
        def result(status,reason):
            return {'sent':'已发','unknown':'结果不明'}.get(status,'没发成（'+reason+'）')
        if o.pick and o.asker!=str(self.app.july):
            counts = Counter(result(s,r) for u,_,s,r in rows if u)
            results = '挑了%d个人'%counts.total()
            results += ''.join(f'，{s}{n}人' for s,n in counts.items())
            results += ''.join('，'+result(s,r) for u,_,s,r in rows if not u)
        else:
            results = '；'.join(name+('：' if name else '')+result(s,r) for _,name,s,r in rows)
        return REPORT.format(about=o.about,results=results)

    def reports(self):
        with self.box._sql:
            return {(o.room,o.mid):(o,self._report(o)) for o in self._orders()
                    if o.room and o.state=='report' and self.store.enabled()}

    def valid(self,db,o):
        if not self._source(db,o) or o not in self._orders():
            return False
        return self._permitted(db,o.asker,self.store._friends(False))

    def claim_report(self,o):
        with self.box._sql,self.db:
            return self.db.execute("UPDATE errands SET state='reporting' WHERE id=? AND state='report'",
                                   (o.id,)).rowcount

    def complete(self,o):
        with self.box._sql,self.db:
            self._delete(o.id)

    def _idle(self,uid,now):
        with self.box._sql:
            return (not self.db.execute('SELECT 1 FROM errand_delay WHERE due>?',(now,)).fetchone()
                    and not self.db.execute('SELECT 1 FROM inbox WHERE uid=? AND (ts>? OR sent_at>?) LIMIT 1',
                                            (uid,now-TALKING,now-TALKING)).fetchone())

    def _previous(self,db,o):
        from . import mate_private
        with self.box._sql:
            rows = self.db.execute("""SELECT i.uid,i.mid,i.receipt,i.answer FROM errand_people p
                JOIN inbox i USING(uid,mid) WHERE p.ticket=? AND p.status='sent' AND i.receipt IS NOT NULL
                ORDER BY i.sent_at""",(o.id,)).fetchall()
            labels = {name for _,name,_,_ in self._people(o) if name}
        friends = self.store._friends(False)
        people = self._labels(db,{u:friends.get(u,'') for u,*_ in rows},o.room)
        labels.update(v for values in people.values() for v in values if v)
        text = ' / '.join(mate_private.visible(self.box,*r)[1] for r in rows)
        for label in sorted(labels,key=len,reverse=True):
            text = text.replace(label,'')
        return ('你刚跟别人说过这几句，别重样：'+text)[:400] if text else ''

    def _opening(self,db,o,uid,pool,now,report=False):
        cutoff = max(self.box._cutoff(uid), cards.cutoffs(db,uid).get(uid,-1))
        recent,refs = visits._recent(self.app,db,uid,now-visits.LIFETIME,now,cutoff)
        with self.box._sql:
            if o not in self._orders():
                return
            prompt = self._report(o) if report else SAY.format(asker=o.name,about=o.about)
            if not report:
                recent = mate._sections(('',recent),('',self._previous(db,o)))
        return Opening(self,o,pool,uid,now,recent,refs,cutoff,prompt,report)

    def due(self):
        return self.busy and self.store.enabled() and time.monotonic() >= self.look

    def wait(self, seconds):
        self.look = time.monotonic()+seconds

    def status(self, uid, room=''):
        """How far his errand has come, for the turn that answers him. A group hears only of its own."""
        with self.box._sql:
            o = next((x for x in self._orders() if x.asker == uid and (not room or x.room == room)),None)
            rows = self._people(o) if o else []
        if not o:
            return ''
        zone = self.app.settings.get('timezone',localtime.DEFAULT)
        late = not '09:00' <= localtime.local(base._now(),zone).strftime('%H:%M') <= '22:30'
        private = o.pick and uid != str(self.app.july)
        def who(*states):
            found = [(name+(f'（{why}）' if why else '')) for _,name,s,why in rows if s in states]
            return (f'{len(found)}个人' if private else '、'.join(found)) if found else ''
        parts = ['还在想找谁' if o.state == 'pick' else '',
                 *(label+names_ for label,names_ in (
                     ('已经发给：',who('sent')),('正在发给：',who('sending')),('接下来要发给：',who('pending')),
                     ('没发成：',who('failed')),('发了但不确定到没到：',who('unknown'))) if names_),
                 '现在太晚，早上九点以后再去' if late and (o.state == 'pick' or who('pending')) else '']
        return STATUS.format(about=o.about,parts='；'.join(filter(None,parts)))

    def next(self):
        self.busy = False
        orders = self._orders()
        if not orders:
            return
        self.busy = True
        now = base._now()
        awake = self.store._awake(now)
        friends = self._friends(60) if awake else None
        pool = self.box.pool() if awake else None
        if pool:
            pool.background = True
        with self.store._group_db() as db:
            for o in orders:
                if not self._source(db,o) or friends is not None and not self._permitted(db,o.asker,friends):
                    self.complete(o)
                    continue
                expired = now-o.made >= visits.LIFETIME
                if o.state == 'pick':
                    if expired:
                        rows,reason = [],'超过24小时'
                    elif friends is None:
                        continue
                    else:
                        rows,reason = self._choose(db,o,friends,pool,now)
                        if rows is None:
                            return
                    with self.box._sql,self.db:
                        if o not in self._orders():
                            continue
                        self._add(o,rows or [('','','failed',reason)])
                        self.db.execute("UPDATE errands SET state='run' WHERE id=?",(o.id,))
                        o = o._replace(state='run')
                with self.box._sql:
                    rows = self._people(o)
                    used = self._usage(now)
                for uid,_,status,_ in rows:
                    if status!='pending':
                        continue
                    if expired:
                        reason = '超过24小时'
                    elif friends is None:
                        continue
                    elif not self._eligible(db,o,uid):
                        reason = '现在不能私聊'
                    elif used.total()>=DAILY or used[uid]>=PER_PERSON or not self.box._under_limit(uid):
                        reason = LIMIT
                    elif self._idle(uid,now):
                        return self._opening(db,o,uid,pool,now)
                    else:
                        continue
                    with self.box._sql,self.db:
                        self.db.execute("""UPDATE errand_people SET status='failed',reason=?
                            WHERE ticket=? AND uid=? AND status='pending'""",(reason,o.id,uid))
                with self.box._sql,self.db:
                    if o.state=='run' and not any(s in ('sending','pending') for _,_,s,_ in self._people(o)):
                        self.db.execute("UPDATE errands SET state='report' WHERE id=?",(o.id,))
                        o = o._replace(state='report')
                if (o.state=='report' and not o.room and friends is not None
                        and self.app.private_allowed(o.asker) and self.box._under_limit(o.asker)):
                    return self._opening(db,o,o.asker,pool,now,True)


class Opening(visits.Opening):
    """Share the generated turn, send grant and receipt recorder with regular visits."""
    errand = True

    def __init__(self,queue,order,pool,uid,now,recent,refs,cutoff,prompt,report):
        super().__init__(queue.store,pool,uid,[],now,recent,refs,cutoff)
        self.queue, self.order, self.report = queue,order,report
        self.why, self.text = order.about,prompt
        self.job.mid = base.VISIT_PREFIX+('report:' if report else 'errand:')+secrets.token_hex(16)

    def prompt(self,now,zone):
        return self.text

    def current(self):
        now,uid,q,o = base._now(),self.uid,self.queue,self.order
        if self.cancelled or not self.store._awake(now) or not self.box._under_limit(uid):
            return False
        with self.store._group_db() as db:
            if (not q.valid(db,o) or cards.hidden(db,uid)
                    or max(self.box._cutoff(uid),cards.cutoffs(db,uid).get(uid,-1)) != self.cutoff
                    or any(r not in q.app.rooms or visits._withdrawn(q.app,db,r,m) for r,m in self.refs)):
                return False
            if self.report:
                return True
            if now-o.made>=visits.LIFETIME or not q._eligible(db,o,uid):
                return False
        with self.box._sql:
            state = 'sending' if self.reserved else 'pending'
            if not q.db.execute('SELECT 1 FROM errand_people WHERE ticket=? AND uid=? AND status=?',
                                (o.id,uid,state)).fetchone():
                return False
            used = q._usage(now)
            return self.reserved or used.total()<DAILY and used[uid]<PER_PERSON and q._idle(uid,now)

    def reserve(self):
        box,j,q,o = self.box,self.job,self.queue,self.order
        if self.reserved:
            return self.current()
        if not self.current():
            return False
        with box._sql,box._lock,box.db:
            if box._pending or o not in q._orders():
                return False
            j.ts = base._now()
            if self.report:
                box.db.execute("UPDATE errands SET state='reporting' WHERE id=?",(o.id,))
                self.order = o._replace(state='reporting')
            else:
                if not box.db.execute("""UPDATE errand_people SET status='sending',mid=?
                        WHERE ticket=? AND uid=? AND status='pending'""",(j.mid,o.id,j.uid)).rowcount:
                    return False
                box.db.execute('INSERT OR REPLACE INTO errand_delay VALUES(1,?)',(j.ts+random.randint(*GAP),))
            box.db.execute("INSERT INTO inbox VALUES(?,?,?,'','sending','',?,NULL)",(j.uid,j.mid,j.ts,j.ts))
            box._keep_person(j)
        self.reserved = True
        return True

    def finish(self,status):
        box,j,q,o = self.box,self.job,self.queue,self.order
        self.cancelled = True
        if status not in ('sent','unknown','silent'):
            q.wait(5 if status=='skipped' else 60)  # Each new attempt may ask the model again.
        with box._sql,box.db:
            if self.reserved:
                if status in ('sent','unknown'):
                    box.db.execute('UPDATE inbox SET status=? WHERE uid=? AND mid=?',(status,j.uid,j.mid))
                    if not self.report:
                        box.db.execute('UPDATE errand_delay SET due=due+?',(max(0,base._now()-j.ts),))
                else:
                    box.db.execute('DELETE FROM inbox WHERE uid=? AND mid=?',(j.uid,j.mid))
            if o not in q._orders():
                return
            if status=='skipped' or self.report and not self.reserved and status=='failed':
                if self.report:
                    box.db.execute("UPDATE errands SET state='report' WHERE id=?",(o.id,))
                else:
                    box.db.execute("UPDATE errand_people SET status='pending' WHERE ticket=? AND uid=? AND status='sending'",
                                   (o.id,j.uid))
            elif self.report:
                q._delete(o.id)
            else:
                reason = '' if status in ('sent','unknown') else '没想到合适的话' if status=='silent' else '发送失败'
                box.db.execute("""UPDATE errand_people SET status=?,reason=? WHERE ticket=? AND uid=?
                    AND status IN ('pending','sending')""",('failed' if reason else status,reason,o.id,j.uid))
                if not any(s in ('pending','sending') for _,_,s,_ in q._people(o)):
                    box.db.execute("UPDATE errands SET state='report' WHERE id=?",(o.id,))
