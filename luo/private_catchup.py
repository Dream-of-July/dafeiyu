"""Reconnect only. All history is scoped by the host, never by a chat tool."""
import re
import threading
import time

from . import catchup, localtime, onebot, private_inbox as base, rhythm, turns

_LOOKUP = 15*60
_REPLY = 30*60


class Backlog:
    def __init__(self, box):
        self.box = box
        self.turn = threading.Lock()
        with box.db:
            box.db.execute('CREATE TABLE IF NOT EXISTS inbox_away(uid TEXT PRIMARY KEY,start INTEGER)')
            box.db.execute('CREATE TABLE IF NOT EXISTS inbox_since(peer TEXT PRIMARY KEY,start INTEGER)')
            # Empty need is a newly recovered question. No provider output or raw packet.
            box.db.execute('''CREATE TABLE IF NOT EXISTS inbox_owed(
                uid TEXT PRIMARY KEY,mid TEXT,ts INTEGER,need TEXT,quoted TEXT)''')
            box.db.execute('DELETE FROM inbox_owed WHERE ts<? OR (need<>? AND ts<?)',
                           (base._now()-_REPLY,'',base._now()-_LOOKUP))

    def reset(self, peers):
        box = self.box
        with box._sql,box.db:
            for uid in peers:
                box.db.execute('INSERT OR REPLACE INTO inbox_since VALUES(?,?)',(box._key(uid),base._now()+1))
                box.db.execute('DELETE FROM inbox_away WHERE uid=?',(uid,))
                box.db.execute('DELETE FROM inbox_rest WHERE uid=?',(uid,))
                box.db.execute('DELETE FROM inbox_owed WHERE uid=?',(uid,))

    def _valid(self, wire, uid, epoch):
        box = self.box
        transport = box.studio.transport
        return (not box._closed and box._accepting and not box._halt() and box._since is not None
                and transport._current is wire and transport.connected and uid in box.contacts
                and box._epoch[uid]==epoch and box.studio.private_allowed(uid) and box.choices.allowed(uid))

    def prepare(self, wire):
        box = self.box
        if not callable(getattr(box.studio.transport,'friend_history',None)):
            return {}
        with box._lock:
            if box._closed or not box._accepting or box._halt():return {}
            # A friend explicitly enabled by the owner may not have written
            # while we were online yet. Do not enumerate the whole address book.
            if box.binding_current() and box.studio.private_ready():
                for uid,on in box.choices.read()['people'].items():
                    if on and uid!=box.bot:
                        box._add(uid,'')
            peers = dict(box._epoch)
        # Record the gap before later live traffic can advance the high-water mark.
        with box._sql,box.db:
            for uid,epoch in list(peers.items()):
                if not self._valid(wire,uid,epoch):
                    del peers[uid]
                    continue
                box.db.execute('''INSERT OR IGNORE INTO inbox_away SELECT ?,coalesce(max(ts)-?,?)
                    FROM inbox WHERE uid=? AND ts<?''',
                    (uid,catchup.MARGIN,wire.since-3600*catchup.HOURS,uid,wire.since))
            owed = {r[0] for r in box.db.execute('SELECT uid FROM inbox_owed')}
        return dict(sorted(peers.items(),key=lambda item:item[0] not in owed))

    def start(self, wire):
        peers = self.prepare(wire)
        if peers:
            threading.Thread(target=self.run,args=(wire,peers),name='friend-catch-up',daemon=True).start()

    def run(self, wire, peers):
        transport = self.box.studio.transport
        with self.turn:
            for pause in catchup.AGAIN:
                until = time.monotonic()+pause
                while time.monotonic()<until and transport._current is wire and transport.connected:
                    if transport.halt.wait(min(1,max(0,until-time.monotonic()))):return
                for uid,epoch in list(peers.items()):
                    if transport._current is not wire or not transport.connected:
                        return
                    try:
                        if not self._valid(wire,uid,epoch) or self.read(wire,uid,epoch):
                            del peers[uid]
                    except onebot.Rejected:
                        return  # This adapter has no friend history.
                    except Exception:
                        pass  # Leave the gap, never log private data.
                if not peers:
                    break

    def _event(self, uid, row):
        box = self.box
        if type(row) is not dict or type(row.get('sender')) is not dict:
            return
        who = str(row['sender'].get('user_id'))
        mid,ts = onebot._mid(row.get('message_id')),row.get('time')
        if (not re.fullmatch('-?[0-9]+',mid) or type(ts) is not int or ts<=0
                or row.get('post_type','message') not in ('message','message_sent')
                or who==uid and row.get('post_type')=='message_sent'
                or row.get('message_type','private')!='private' or row.get('sub_type','friend') not in ('friend','other')
                or str(row.get('self_id',box.bot))!=box.bot or str(row.get('peer_id',uid))!=uid
                or row.get('group_id') not in (None,0,'0') or row.get('group_code') not in (None,0,'0')
                or row.get('anonymous') is not None or row.get('temp_source') not in (None,-1,'-1')
                or any(k in row for k in ('action','retcode','echo','group','notice_type','request_type','_notice'))
                or who not in (uid,box.bot)):
            return
        target = uid if who==box.bot else box.bot
        user = str(row.get('user_id',who))
        if str(row.get('target_id',target))!=target or user not in (uid,who):
            return
        # A self-sent row is only a reason to withhold a reply. Its contents
        # are never stored or passed to the model, even on a scoped page.
        seq = row.get('message_seq')
        return dict(row,message_type='private',post_type='message',self_id=box.bot,user_id=who,
                    message_id=mid,order=seq if type(seq) is int else 0)

    def read(self, wire, uid, epoch):
        box = self.box
        transport = box.studio.transport
        def valid():
            return self._valid(wire,uid,epoch)
        order = {}
        def fetch(mid,older):
            raw = transport.friend_history(uid,valid,mid,older)
            if not isinstance(raw,list):raise ValueError('history')
            page = [event for row in raw if (event:=self._event(uid,row))]
            # On adapters with second-resolution timestamps only, place each
            # overlapping page relative to its anchor, still oldest first.
            offset = next((order[r['message_id']]-i for i,r in enumerate(page)
                           if r['message_id'] in order), min(order.values(),default=0)-len(page)
                           if older else max(order.values(),default=0)+1)
            for i,r in enumerate(page):
                pos = order.setdefault(r['message_id'],offset+i)
                if type(r.get('message_seq')) is not int:r['order']=pos
            return page
        with box._sql:
            gap = box.db.execute('SELECT start FROM inbox_away WHERE uid=?',(uid,)).fetchone()
            floor = box.db.execute('SELECT start FROM inbox_since WHERE peer=?',(box._key(uid),)).fetchone()
            if not gap:return True
            start = max(gap[0],floor[0] if floor else 0,box._cutoff(uid)+1,wire.since-catchup.HOURS*3600)
        rows,whole = catchup.Catchup.pages(fetch,start,wire.since,valid,quiet=True)
        if not whole or not valid():return False
        visible = []
        for r in rows:
            if any(r.get(k) in (True,'1') for k in ('recalled','is_recalled','deleted','is_deleted','is_revoke')):
                box.withdraw(uid,r['message_id'])
            elif not box._recalled(uid,r['message_id']):
                visible.append(r)
        rows = visible
        last = rows[-1] if rows else None
        incoming = [r for r in rows if r['time']<=wire.since and r['user_id']==uid][-catchup.KEEP:]
        for row in incoming:
            if not valid():return False
            mid,ts = row['message_id'],row['time']
            if not box._sender(row,uid,history=True):continue
            try:
                j = box._job(row,uid,mid,ts,epoch,transport.generation,transport)
            except (ValueError,KeyError,TypeError,AttributeError):
                continue
            j.recovery,j.archive = True,True
            with box._sql,box._lock,box.db:
                if not valid():return False
                if ts<=box._cutoff(uid) or not box._can_store(j) or (uid,mid) in box._pending:continue
                peer = box._key(uid)
                if peer in box._refusals and j.boundary!='resume':continue
                saved = j.text+'[图片]'*len(j.images)
                existing = box.db.execute('SELECT ts,text FROM inbox WHERE uid=? AND mid=?',(uid,mid)).fetchone()
                if existing:
                    if not j.images or existing!=(ts,saved):continue
                else:
                    status = 'resumed' if j.boundary=='resume' else 'stopped' if j.stop else 'silent'
                    box.db.execute('INSERT INTO inbox(uid,mid,ts,text,status) VALUES(?,?,?,?,?)',
                                   (uid,mid,ts,saved,status))
                    box._keep_person(j)
                    ai = box._observe(j)
                    box.visits.received(j)
                    if j.stop:box.db.execute('DELETE FROM inbox_rest WHERE uid=?',(uid,))
                    if j.boundary=='stop':
                        box.db.execute('INSERT OR IGNORE INTO inbox_refusals VALUES(?)',(peer,))
                        box._refusals.add(peer)
                        box.visits.drop(uid)
                    if j.boundary=='resume':
                        box.db.execute('DELETE FROM inbox_refusals WHERE peer=?',(peer,))
                        box._refusals.discard(peer)
                    if (not ai and row is last and not j.stop and not j.display_only and base._now()<=ts+_REPLY
                            and not re.fullmatch(r'(?:算了|不用(?:再?查)?了|别查了|不必查了)',turns.norm(j.text))):
                        self.promise(j,'')
            if j.images and valid():
                stored = box.stored(uid,mid)
                if len(stored)==len(j.images):continue
                if isinstance(transport,onebot.OneBot) and type(row.get('message')) is list:
                    transport._friend_files(wire,j.generation,uid,mid,row['message'])
                until = time.monotonic()+onebot.IMAGE_BUDGET
                for i,(data,_) in enumerate(j.images):
                    if i in stored:continue
                    if not box._allowed(j,ignore_age=True):break
                    try:box._fetch(j,i,data,until)
                    except Exception:continue
        with box._sql,box._lock,box.db:
            if not valid() or not self._resume(uid,epoch,transport,last):return False
            box.db.execute('DELETE FROM inbox_away WHERE uid=?',(uid,))
        return True

    def promise(self,j,need):
        box = self.box
        if j.ts>box._cutoff(j.uid) and not box._recalled(j.uid,j.mid):
            j.promised = True
            box.db.execute('INSERT OR REPLACE INTO inbox_owed VALUES(?,?,?,?,?)',
                           (j.uid,j.mid,base._now() if need else j.ts,need,j.quoted))

    def paid(self,j):
        self.box.db.execute('DELETE FROM inbox_owed WHERE uid=? AND mid=?',(j.uid,j.mid))

    def _resume(self,uid,epoch,transport,last):
        box = self.box
        row = box.db.execute('''SELECT o.mid,o.ts,o.need,o.quoted,i.ts,i.text,i.answer,i.receipt,i.sent_at
            FROM inbox_owed o JOIN inbox i USING(uid,mid) WHERE uid=?''',(uid,)).fetchone()
        if not row:return True
        mid,stamp,need,quoted,ts,text,answer,receipt,sent = row
        if not last or any(peer==uid for peer,_ in box._pending):return False
        deadline = stamp+(_LOOKUP if need else _REPLY)
        controls = getattr(box.studio,'controls',{})
        later = box.db.execute('''SELECT 1 FROM inbox WHERE uid=? AND mid<>? AND
                  (ts>? OR sent_at>=?)''',(uid,mid,ts,ts)).fetchone()
        if (box.db.execute('SELECT 1 FROM inbox_ai WHERE uid=? AND mid=?',(uid,mid)).fetchone()
                or not text or later or ts<=box._cutoff(uid) or base._now()>deadline
                or box._key(uid) in box._refusals or box._recalled(uid,mid) or box._recalled(uid,quoted)
                or (need and (not controls.get('mate') or controls.get('lookup','off')=='off'))
                or (last and last['message_id']!=mid and last['time']>=ts
                    and not (need and last['user_id']==box.bot and last['message_id']==receipt))):
            box.db.execute('DELETE FROM inbox_owed WHERE uid=?',(uid,))
            return True
        if box._q.full():return False
        packet = dict(message=[dict(type='text',data=dict(text=text))])
        j = box._job(packet,uid,mid,ts,epoch,transport.generation,transport)
        j.packet,j.quoted,j.pace_plain = None,quoted,False
        j.recovery,j.need = True,need
        j.ack = (answer,receipt,sent)
        if not box._allowed(j) or not box._under_limit(uid):
            self.paid(j)
            return True
        box._pending.add((uid,mid))
        box._q.put_nowait(j)
        return True

    def allowed(self,j,ignore_age):
        box = self.box
        if j.ts<=box._cutoff(j.uid) or box._key(j.uid) in box._refusals:return False
        if getattr(j,'archive',False):return ignore_age
        now = base._now()
        app = box.studio
        controls = getattr(app,'controls',{})
        if getattr(j,'need','') and (not controls.get('mate') or controls.get('lookup','off')=='off'):return False
        # The 15/30 minute windows govern admission. Normal typing delays
        # and tool calls may finish after the last eligible second.
        if not ignore_age and base.time.monotonic()-j.queued>box._age():return False
        if rhythm.effective_phase(app.settings.get('schedule'),now,
                app.settings.get('timezone',localtime.DEFAULT),getattr(app,'online_until',0))=='sleep':return False
        with box._lock:
            return not any(uid==j.uid and mid!=j.mid for uid,mid in box._pending)

    def claim(self,j):
        box = self.box
        if not box.db.execute('SELECT 1 FROM inbox_owed WHERE uid=? AND mid=?',(j.uid,j.mid)).fetchone():
            return False
        if not j.need:
            return box.db.execute("""UPDATE inbox SET status='thinking' WHERE uid=? AND mid=?
                AND status IN ('silent','skipped','failed') AND receipt IS NULL""",(j.uid,j.mid)).rowcount
        return True
