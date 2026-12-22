"""Room-bound, short moderation actions. No generic tool, chat sender or retry loop."""
import hashlib
import hmac
import json
import os
import queue
import re
import secrets
import threading
import time
from pathlib import Path
from types import SimpleNamespace as Obj

from . import bridge, emoji_library, onebot, turns

_CAP = dict(seconds=600, per_user=2, global_hour=5)
DEFAULTS = dict(muteMaxMinutes=_CAP['seconds']//60, perPersonDaily=_CAP['per_user'], perHour=_CAP['global_hour'])
_ACTIONS = ('mute','release','recall')
_CONTROLS = dict(mute='moderateMute',recall='moderateRecall',release='moderateRelease')
_ROLES = ('owner','admin','member')
_EVIDENCE = re.compile(r'傻[逼比屄]|煞笔|蠢[货逼猪]|脑残|废物|垃圾|去死|畜生|贱[人货]|王八蛋|死全家|妈死了|全家去死|[操草艹]你妈|fuck +you',re.I)
_DIRECT = re.compile(
    r'(?:大肥鱼[，,：: ]*)?'
    r'(?:(?:你|大肥鱼)(?:他妈的?)?(?:就|真|简直|纯粹)?(?:是|这|是个|这个|个|就是个|真是个|给我)?'
    r'(?:'+_EVIDENCE.pattern+r')|[操草艹]你妈|fuck +you)(?:吧|啊|了)?[!！。.]*',re.I)
_INDIRECT = re.compile(r'[“”「」『』"@＠]|\[CQ:|禁言|解禁|撤回|转述|有人说|他说|她说|别骂|不要骂|如果|假设|举例|翻译|示例|复述|引用|不是骂|不要说|别说|机器人指令',re.I)


def _now():
    return int(time.time())


def _stamp(path):
    s=path.lstat()
    return s.st_dev,s.st_ino,s.st_ctime_ns,s.st_size


def _check(value):
    if not value:
        raise ValueError('群管条件未满足')


def _id(value):
    return bridge._account(value)


def _until(row):
    for field in ('shut_up_timestamp','shut_up_until','shut_until','shutUpTime'):
        if field in row:
            v=row[field]
            _check(type(v) in (str,int) and re.fullmatch(r'[0-9]{1,13}',str(v)))
            n=int(v)
            if n>=10**12:n//=1000
            _check(n==0 or 1000000000<=n<10000000000)
            return n
    return None


def is_attack(text):
    """Accept a whole, direct personal attack, never an embedded keyword."""
    from .recall import AMBIG
    return bool(type(text) is str and 2<=len(text)<=96 and not AMBIG.search(text)
                and not _INDIRECT.search(text) and _DIRECT.fullmatch(text.strip()))


def _suggest(text,route,packet,state):
    if (type(text) is not str or not 1<=len(text)<=2000 or type(packet) is not dict
            or packet.get('_single') is not True or route not in ('direct','follow','review')):
        return ''
    action,signal,evidence=packet.get('moderation'),packet.get('signal'),packet.get('evidence')
    if type(evidence) is not str or not 2<=len(evidence.strip())<=80 or evidence not in text:
        return ''
    if action=='recall' and packet.get('category') in ('abuse','harassment','spam'):
        from . import recall
        if packet['category']=='spam':
            _check(type(packet.get('_repeat')) is int and packet['_repeat']>=3)
        return action if recall.eligible(text,packet) else ''
    if route=='review' or state.get('available') is not True or turns.stopping(text,'大肥鱼'):
        return ''
    if action=='mute' and signal=='insult' and state.get('emotion')=='生气':
        if is_attack(text) and _EVIDENCE.search(evidence):
            return action
    if action=='release' and signal=='apology' and state.get('emotion')=='缓和':
        return action
    return ''


class Moderator:
    """Write-ahead journal contains only keyed digests, opaque IDs and fixed labels."""
    def __init__(self,app):
        self.app=app
        self.rooms=set(app.rooms)
        self.bot,self.owner=_id(app.bot),_id(app.july)
        self._policy=Path(app.home)/'moderation-policy.json'
        self._file=Path(app.home)/'moderation-ledger.json'
        self._q=queue.Queue(16)
        self._lock=threading.RLock()
        self._epoch=dict.fromkeys(self.rooms,0)
        self._since=dict.fromkeys(self.rooms,_now())
        self._roles={}
        self._rev={}
        self._owned={}
        self._waiting=set()
        self._valid=False
        self._limits=_CAP.copy()
        self._enabled=False
        self._bound=None
        self._records=[]
        self._protected={self.bot,self.owner}
        try:
            stamp=_stamp(self._policy)
            p=emoji_library._load(self._policy)
            _check(stamp==_stamp(self._policy) and p['version']==1 and p['bot']==self.bot
                   and p['owner']==self.owner and set(p['rooms'])==self.rooms and p['enabled'] is True)
            self._protected.update(_id(x) for x in p['protected'])
            limits=p['limits']
            _check(all(type(limits[k]) is int and 0<limits[k]<=v for k,v in _CAP.items()))
            self._limits={k:limits[k] for k in _CAP}
            self._pin=stamp
            if os.path.lexists(self._file):
                self._bound=_stamp(self._file)
                doc=emoji_library._load(self._file)
                _check(doc['version']==1 and doc['bot']==self.bot and _stamp(self._file)==self._bound)
                self._salt=bytes.fromhex(doc['salt'])
                _check(len(self._salt)==32 and type(doc['enabled']) is bool and type(doc['events']) is list)
                self._enabled=doc['enabled']
                self._records=doc['events']
                for r in self._records:
                    _check(r['action'] in _ACTIONS and type(r['at']) is int and r['status'] in ('unknown','sent','blocked'))
                    _check(all(re.fullmatch('[a-f0-9]{64}',r[k]) for k in ('target','group','source')))
            else:
                self._salt=secrets.token_bytes(32)
                self._enabled=True
                self._save()
            self._valid=True
        except Exception:
            self._enabled=False

    def _hash(self,*parts):
        return hmac.new(self._salt,'\0'.join(map(str,parts)).encode(),'sha256').hexdigest()

    def _save(self):
        if self._bound is not None:_check(_stamp(self._file)==self._bound)
        self._records[:]=[r for r in self._records if r['at']>=_now()-172800]
        data=dict(version=1,bot=self.bot,salt=self._salt.hex(),enabled=self._enabled,events=self._records)
        try:
            emoji_library._write(self._file,json.dumps(data,separators=(',',':')).encode())
            self._bound=_stamp(self._file)
        except Exception:
            self._valid=self._enabled=False
            raise

    def _intact(self):
        try:
            return self._valid and _stamp(self._policy)==self._pin and _stamp(self._file)==self._bound
        except OSError:
            return False

    def revoke(self,room=None):
        with self._lock:
            for r in self.rooms if room is None else (room,):
                if r in self.rooms:
                    self._epoch[r]+=1
                    self._since[r]=_now()+1
                    self._roles.pop(r,None)

    def toggle(self,enabled):
        with self._lock:
            _check(type(enabled) is bool and self._intact())
            if enabled!=self._enabled:
                self.revoke()
                self._enabled=enabled
                self._save()
        return self._enabled

    def _base(self,room):
        try:
            return (room in self.rooms and not self.app.halt.is_set() and self.app.transport.connected
                    and self.app.live_allowed(room) and self._enabled and self._intact())
        except Exception:
            return False

    def _job(self,room,uid,action,ts,source,reason,**kw):
        wire=self.app.transport
        return Obj(room=room,uid=uid,wire=wire,generation=wire.generation,epoch=self._epoch[room],
                   action=action,ts=ts,source=source,reason=reason,queued=time.monotonic(),**kw)

    def _control(self,action):
        return getattr(self.app,'controls',{}).get(_CONTROLS[action],True) is True

    def _effective_limits(self):
        # Preferences may only tighten the separately authorised policy.
        prefs=getattr(self.app,'settings',{}).get('moderation',DEFAULTS)
        return dict(seconds=min(self._limits['seconds'],prefs['muteMaxMinutes']*60),
                    per_user=min(self._limits['per_user'],prefs['perPersonDaily']),
                    global_hour=min(self._limits['global_hour'],prefs['perHour']))

    def _guard(self,j):
        if not self._base(j.room):return False
        with self._lock:
            manual=j.action=='release' and j.reason=='工作台请求'
            if not manual and not self._control(j.action):
                return False
            if (not self._enabled or not self._intact() or j.epoch!=self._epoch[j.room] or
                    j.wire is not self.app.transport or j.generation!=j.wire.generation or
                    (not manual and j.ts<self._since[j.room]) or not 0<=_now()-j.ts<=30 or
                    time.monotonic()-j.queued>30 or j.uid in self._protected):
                return False
            key=j.room,j.uid
            if j.action=='release':
                return self._ours(self._owned.get(key),j.token)
            return j.action!='mute' or self._rev.get(key,0)==j.rev

    def _offer(self,j):
        if not self._guard(j):return False
        with self._lock:
            if (j.source in self._waiting or self._q.full()
                    or any(r['source']==j.source for r in self._records)):
                return False
            self._waiting.add(j.source)
            self._q.put_nowait(j)
            return True

    def submit(self,room,uid,mid,ts,raw_text,route,packet,state):
        try:
            if (not self._base(room) or type(ts) is not int or ts<self._since[room] or str(uid) in self._protected
                    or not onebot._mid(mid) or not 0<=_now()-ts<=30):
                return False
            uid=_id(uid)
            action=_suggest(raw_text,route,packet,state)
            if action=='release':
                with self._lock:
                    row=self._owned.get((room,uid))
                    token=row.id if row else ''
                return self._release(room,token,'本人道歉')
            if action not in ('mute','recall'):return False
            reason='持续辱骂' if action=='mute' else dict(abuse='明显辱骂',spam='恶意刷屏',harassment='骚扰')[packet['category']]
            j=self._job(room,uid,action,ts,self._hash(room,'message',mid),reason,
                        mid=str(mid),text=raw_text if action=='recall' else '',
                        rev=self._rev.get((room,uid),0))
            return self._offer(j)
        except Exception:
            return False

    def _ours(self,o,token):
        return bool(o and o.id==token and o.committed and o.proof and not o.overridden
                    and o.wire is self.app.transport and o.generation==o.wire.generation
                    and o.until>_now()+2)

    def notice(self,packet,generation):
        """Only an independently received same-connection ban notice proves ownership."""
        try:
            if (packet.get('post_type')!='notice' or packet.get('notice_type')!='group_ban'
                    or _id(packet['self_id'])!=self.bot or generation!=self.app.transport.generation):
                return False
            room=_id(packet['group_id'])
            if room not in self.rooms:return False
            uid=str(packet['user_id'])
            with self._lock:
                if uid=='0':
                    for (r,_),o in self._owned.items():
                        if r==room:o.overridden=True
                    return False
                key=room,_id(uid)
                self._rev[key]=self._rev.get(key,0)+1
                o=self._owned.get(key)
                if not o:return False
                stamp=packet.get('time')
                if type(stamp) in (int,str) and re.fullmatch(r'[0-9]{10}|[0-9]{13}',str(stamp)):
                    stamp=int(stamp)
                    if stamp>=10**12:stamp//=1000
                if (not o.overridden and o.sent and o.generation==generation and
                        str(packet.get('operator_id'))==self.bot and packet.get('sub_type')=='ban'
                        and type(stamp) is int and abs(o.at-stamp)<=5 and
                        type(packet.get('duration')) is int and packet['duration']==o.seconds
                        and (not o.proof or o.until==stamp+o.seconds)):
                    o.proof=True
                    o.until=stamp+o.seconds
                    return True
                o.overridden=True
        except Exception:
            pass
        return False

    def release(self,room,id):
        return self._release(room,id,'工作台请求')

    def _release(self,room,token,reason):
        if not self._base(room):return False
        with self._lock:
            o=next((o for (r,_),o in self._owned.items() if r==room and o.id==token),None)
            if not self._ours(o,token) or not self._capacity():return False
            job=self._job(room,o.uid,'release',_now(),self._hash(room,'release',token),reason,token=token)
        return self._offer(job)

    def _role(self,room):
        role,gen,ts=self._roles.get(room,('unknown',-1,0))
        return role if self.app.transport.generation==gen and _now()-ts<600 else 'unknown'

    def _display_name(self,room,uid):
        try:
            name=self.app.directory.roster[room]['members'][uid]['name']
        except (AttributeError,KeyError,TypeError):
            return ''
        if (type(name) is not str or not name.isprintable() or
                re.search(r'[<>]|(?:\d[ -]?){5}|://',name)):
            return ''
        return name.strip()[:48]

    def status(self,room):
        _check(room in self.rooms)
        allowed=self._base(room)
        with self._lock:
            valid=self._intact()
            role=self._role(room) if allowed else 'unknown'
            available=bool(allowed and role in ('admin','owner'))
            active=[]
            for (r,_),o in self._owned.items():
                if r!=room or not o.committed or o.until<=_now() or o.overridden:continue
                source=self._hash(room,'release',o.id)
                ready=(available and self._capacity() and self._ours(o,o.id) and source not in self._waiting
                       and not any(x['source']==source for x in self._records))
                active.append(dict(id=o.id,name=self._display_name(room,o.uid),until=o.until,seconds=o.seconds,can_release=ready,
                        reason='已核实本次禁言来源' if o.proof else '未核实操作人，仅等待到期'))
            recent=[{k:x[k] for k in ('id','at','action','status','reason','seconds')}
                    for x in reversed(self._records) if valid and x['group']==self._hash('room',room)][:30]
            return dict(enabled=bool(valid and self._enabled),available=available,role=role,
                        active=active,recent=recent,limits=self._effective_limits())

    def _member(self,room,uid,wire,guard):
        _check(guard())
        data=wire.moderation('get_group_member_info',dict(group_id=int(room),user_id=int(uid),no_cache=True),guard)
        _check(type(data) is dict and str(data.get('group_id'))==room and str(data.get('user_id'))==uid
               and data.get('role') in _ROLES and guard())
        return data

    def _bot_role(self,room,wire,guard):
        gen=wire.generation
        try:
            role=self._member(room,self.bot,wire,guard)['role']
        except Exception:
            role='unknown'
        with self._lock:
            self._roles[room]=(role,gen,_now())
        return role

    def _check_mute(self,j,target,guard):
        until=_until(target)
        row=target
        if until is None:
            _check(guard())
            rows=j.wire.moderation('get_group_shut_list',dict(group_id=int(j.room)),guard)
            _check(type(rows) is list and len(rows)<=10000 and guard())
            matches=[]
            for entry in rows:
                _check(type(entry) is dict and str(entry.get('group_id',j.room))==j.room)
                if _id(entry['user_id'])==j.uid:matches.append(entry)
            _check(len(matches)<=1)
            row=matches[0] if matches else {}
            until=_until(row) if matches else 0
        _check(until is not None)
        if j.action=='mute':
            _check(until<=_now())
        else:
            with self._lock:
                o=self._owned.get((j.room,j.uid))
                if (not self._ours(o,j.token) or o.until!=until or
                        any(str(x.get('operator_id',self.bot))!=self.bot for x in (row,target))):
                    if o:o.overridden=True
                    raise ValueError('禁言来源发生变化')

    def _capacity(self):
        now=_now()
        return sum(now-r['at']<3600 and r['status']!='blocked' for r in self._records)<self._effective_limits()['global_hour']

    def _budget(self,j):
        now=_now()
        used=[r for r in self._records if r['status']!='blocked']
        _check(self._capacity())
        recent=sum(r['target']==self._hash('target',j.uid) and r['action']!='release'
                   and now-r['at']<86400 for r in used)
        limits=self._effective_limits()
        if j.action!='release':_check(recent<limits['per_user'])
        return min(limits['seconds'],300 if recent else 120) if j.action=='mute' else 0

    def _reserve(self,j):
        with self._lock:
            _check(not any(r['source']==j.source for r in self._records))
            seconds=self._budget(j)
            rec=dict(id=secrets.token_hex(16),at=_now(),action=j.action,status='unknown',reason=j.reason,
                     seconds=seconds,source=j.source,target=self._hash('target',j.uid),group=self._hash('room',j.room))
            self._records.append(rec)
            self._save()
            if j.action=='mute':
                self._owned[j.room,j.uid]=Obj(id=rec['id'],uid=j.uid,at=rec['at'],until=rec['at']+seconds,
                    seconds=seconds,wire=j.wire,generation=j.generation,proof=False,committed=False,sent=False,
                    overridden=False,check_at=rec['at']+60)
            return rec

    def _process(self,j):
        guard=lambda:self._guard(j)
        _check(guard())
        with self._lock:
            self._budget(j)
            if j.action=='mute':
                previous=self._owned.get((j.room,j.uid))
                _check(not previous or previous.until<=_now())
        _check(self._bot_role(j.room,j.wire,guard) in ('owner','admin'))
        target=self._member(j.room,j.uid,j.wire,guard)
        _check(target['role']=='member')
        if j.action=='recall':
            _check(j.wire.verify_recall(j.room,j.uid,j.mid,j.ts,j.text,guard) is True)
        else:
            self._check_mute(j,target,guard)
        if j.action=='release' and j.reason=='心情冷却':
            _check(self._cooled(j.room,j.uid,j.token))
        _check(guard())
        rec=self._reserve(j)
        if not guard():
            with self._lock:
                rec['status']='blocked'
                self._save()
            return
        if j.action=='recall':
            _check(j.wire.recall(j.room,j.uid,j.mid,j.ts,j.text,guard) is True)
        else:
            if j.action=='mute':
                with self._lock:self._owned[j.room,j.uid].sent=True
            params=dict(group_id=int(j.room),user_id=int(j.uid),duration=rec['seconds'])
            # Adapter returns the success data (often null); all other outcomes raise.
            j.wire.moderation('set_group_ban',params,guard)
        with self._lock:
            rec['status']='sent'
            if j.action=='mute':self._owned[j.room,j.uid].committed=True
            elif j.action=='release':self._owned.pop((j.room,j.uid),None)
            self._save()

    def _cooled(self,room,uid,token):
        state=self.app.moderation_state(room,uid)
        if state.get('available') is not True:return False
        with self._lock:
            o=self._owned.get((room,uid))
            if not self._ours(o,token):return False
            if state.get('emotion') in ('缓和','平静','愉快','不悦'):return True
            # The existing person-specific anger decays much more slowly than
            # a short mute. A brighter overall mood helps only after halfway.
            return (state.get('emotion')=='生气' and state.get('mood')=='轻快'
                    and _now()>=o.until-o.seconds/2)

    def _maintenance(self):
        if not self._enabled or not self._intact():return
        wire=self.app.transport
        for r in self.rooms:
            if not self._base(r) or not any(map(self._control,_ACTIONS)):continue
            role,gen,stamp=self._roles.get(r,('',-1,0))
            if wire.generation!=gen or _now()-stamp>=(15 if role=='unknown' else 600):
                generation,epoch=wire.generation,self._epoch[r]
                def guard(room=r,g=generation,e=epoch):
                    return (self._base(room) and self.app.transport is wire and
                            wire.generation==g and self._epoch[room]==e)
                self._bot_role(r,wire,guard)
        todo=[]
        with self._lock:
            for key,o in list(self._owned.items()):
                if o.until<=_now():
                    self._owned.pop(key)
                elif self._control('release') and self._ours(o,o.id) and o.check_at<=_now():
                    o.check_at=_now()+30
                    todo.append((key[0],o.uid,o.id))
        for r,uid,token in todo:
            if not self._base(r):continue
            try:
                if self._cooled(r,uid,token):
                    self._release(r,token,'心情冷却')
            except Exception:
                pass

    def _blocked(self,j):
        # A declined preflight is a distinct local audit event. It consumes no
        # action budget and cannot replace an uncertain transport receipt.
        if j.action=='release':return
        with self._lock:
            if not self._intact() or any(r['source']==j.source for r in self._records):return
            self._records.append(dict(id=secrets.token_hex(16),at=_now(),action=j.action,status='blocked',
                reason='权限、时效、额度或目标核验未通过',seconds=0,source=j.source,
                target=self._hash('target',j.uid),group=self._hash('room',j.room)))
            blocked=[r for r in self._records if r['status']=='blocked']
            if len(blocked)>128:self._records.remove(blocked[0])
            self._save()

    def run(self):
        next_check=0
        while not self.app.halt.is_set():
            if time.monotonic()>=next_check:
                try:self._maintenance()
                except Exception:pass
                next_check=time.monotonic()+5
            try:j=self._q.get(timeout=.25)
            except queue.Empty:continue
            try:
                self._process(j)
            except Exception:
                try:self._blocked(j)
                except Exception:pass
            finally:
                with self._lock:self._waiting.discard(j.source)
                del j
                self._q.task_done()
