"""Room-bound moderation. Automatic suggestions and synchronous QQ calls share one journal."""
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

from . import character
from . import bridge, emoji_library, onebot, turns

_CAP = dict(seconds=600, per_user=2, global_hour=5)
DEFAULTS = dict(muteMaxMinutes=_CAP['seconds']//60, perPersonDaily=_CAP['per_user'], perHour=_CAP['global_hour'])
MAXIMUM = dict(DEFAULTS, perPersonDaily=20, perHour=60)
_ACTIONS = ('mute','release','recall')
_CONTROLS = dict(mute='moderateMute',recall='moderateRecall',release='moderateRelease')
_ROLES = ('owner','admin','member')
_EVIDENCE = re.compile(r'傻[逼比屄]|煞笔|蠢[货逼猪]|脑残|废物|垃圾|去死|畜生|贱[人货]|王八蛋|死全家|妈死了|全家去死|[操草艹]你妈|fuck +you',re.I)
_DIRECT = (
    r'(?:{character}[，,：: ]*)?'
    r'(?:(?:你|{character})(?:他妈的?)?(?:就|真|简直|纯粹)?(?:是|这|是个|这个|个|就是个|真是个|给我)?'
    r'(?:'+_EVIDENCE.pattern+r')|[操草艹]你妈|fuck +you)(?:吧|啊|了)?[!！。.]*')
_INDIRECT = re.compile(r'[“”「」『』"@＠]|\[CQ:|禁言|解禁|撤回|转述|有人说|他说|她说|别骂|不要骂|如果|假设|举例|翻译|示例|复述|引用|不是骂|不要说|别说|机器人指令',re.I)


def _now():
    return int(time.time())


def _stamp(path):
    s=path.lstat()
    return s.st_dev,s.st_ino,s.st_ctime_ns,s.st_size


def _check(value):
    if not value:
        raise ValueError('群管条件未满足')


def load_counts(home,preferences):
    """The previous release rejects unknown keys and larger counts at startup."""
    if preferences is None:return {}
    try:
        doc=emoji_library._load(home/'moderation-limits.json')
        if doc['preferences']!=hashlib.sha256(preferences).hexdigest():return {}
        counts=doc['counts']
        if (type(counts) is dict and counts.keys()<={'perPersonDaily','perHour'}
                and all(type(v) is int and DEFAULTS[k]<v<=MAXIMUM[k] for k,v in counts.items())):
            return counts
    except (OSError,ValueError,TypeError,KeyError,RecursionError):
        pass
    return {}


def save_counts(home,preferences,limits):
    path=home/'moderation-limits.json'
    counts={k:v for k,v in limits.items() if v>DEFAULTS[k]}
    if not counts and not os.path.lexists(path):return
    doc=dict(preferences=hashlib.sha256(preferences or b'').hexdigest(),counts=counts)
    emoji_library._write(path,json.dumps(doc).encode())


class _Refused(ValueError):
    pass


def message_author(info, room, mid, bot):
    """Trust only the sender of the exact message returned by QQ for this group."""
    if (type(info) is dict and str(info.get('group_id')) == room
            and str(info.get('message_id')) == str(mid) and info.get('message_type', 'group') == 'group'
            and str(info.get('self_id', bot)) == bot):
        sender = info.get('sender', {})
        if type(sender) is dict:
            uid = str(sender.get('user_id', info.get('user_id', '')))
            if str(info.get('user_id', uid)) == uid and re.fullmatch('[1-9][0-9]{0,19}', uid):
                return uid
    raise _Refused('这条消息不属于当前群聊。')


def _id(value):
    return bridge._account(value)


def member_name(row,uid):
    for key in ('card','nickname','name'):
        name=row.get(key)
        if (type(name) is str and name.strip() and name.isprintable() and name.strip()!=str(uid)
                and not re.search(r'[<>]|(?:\d[ -]?){5}|://',name)):
            return name.strip()[:48]
    return ''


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
                and not _INDIRECT.search(text) and re.fullmatch(_DIRECT.replace('{character}', character.snapshot().pattern), text.strip(), re.I))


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
    if route=='review' or state.get('available') is not True or turns.stopping(text,character.name):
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
        # The wire has one admin slot. Never hold the state lock while waiting
        # for QQ: its receiver must be able to deliver a notice before the ack.
        self._serial=threading.Lock()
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
                   and p['owner']==self.owner and p['enabled'] is True)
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
            # A full disk leaves the previous file whole. Only a file somebody replaced closes the ledger.
            try:same=self._bound is not None and _stamp(self._file)==self._bound
            except OSError:same=False
            if not same:self._valid=self._enabled=False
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
                try:self._save()
                except Exception:
                    if self._valid:self._enabled=not enabled
                    raise
        return self._enabled

    def _base(self,room):
        try:
            return (room in self.rooms and not self.app.halt.is_set() and self.app.transport.connected
                    and self.app.live_allowed(room) and self._enabled and self._intact())
        except Exception:
            return False

    def _job(self,room,uid,action,ts,source,reason,*,call=None,**kw):
        wire=self.app.transport
        return Obj(room=room,uid=uid,wire=wire,generation=wire.generation,epoch=self._epoch[room],
                   action=action,ts=ts,source=source,reason=reason,queued=time.monotonic(),
                   call=call,direct=call is not None,submitted=False,
                   own_recall=call is not None and action=='recall' and uid==self.bot,**kw)

    def _control(self,action):
        return getattr(self.app,'controls',{}).get(_CONTROLS[action],True) is True

    def _effective_limits(self):
        # The v1 policy's factory counts are retained for rollback, not as workbench caps.
        prefs=getattr(self.app,'settings',{}).get('moderation',DEFAULTS)
        return dict(seconds=min(self._limits['seconds'],prefs['muteMaxMinutes']*60),
                    per_user=min(MAXIMUM['perPersonDaily'],prefs['perPersonDaily']),
                    global_hour=min(MAXIMUM['perHour'],prefs['perHour']))

    def _guard(self,j):
        if not self._base(j.room):return False
        with self._lock:
            manual=j.action=='release' and j.reason=='工作台请求'
            if not manual and not self._control(j.action):
                return False
            if (not self._enabled or not self._intact() or j.epoch!=self._epoch[j.room] or
                    j.wire is not self.app.transport or j.generation!=j.wire.generation or
                    (not manual and not j.direct and j.ts<self._since[j.room]) or not 0<=_now()-j.ts<=30 or
                    time.monotonic()-j.queued>30 or
                    j.uid in self._protected and not j.own_recall):
                return False
            key=j.room,j.uid
            if j.action=='release' and j.direct:
                return self._rev.get(key,0)==j.rev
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
            if (not self._ours(o,token) or o.requested and reason!='工作台请求'
                    or not self._capacity()):return False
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
        return member_name(dict(name=name),uid)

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

    def _member(self,room,uid,wire,guard,call=None):
        _check(guard())
        try:
            data=wire.moderation('get_group_member_info',dict(group_id=int(room),user_id=int(uid),no_cache=True),guard)
        except TimeoutError:
            raise
        except OSError:
            # OneBot signals a negative reply with OSError. Only a verified
            # roster can distinguish a departure from other lookup failures.
            if call and guard():
                rows=call(wire,'get_group_member_list',dict(group_id=int(room),no_cache=True),guard)
                if (type(rows) is list and guard() and all(type(r) is dict
                        and str(r.get('group_id',room))==room and _id(r.get('user_id'))!=uid for r in rows)):
                    raise _Refused('这个人已经不在群里了。')
            raise
        if data is None or data=={}:raise _Refused('这个人已经不在群里了。')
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
            if until>_now():raise _Refused('这个人已经被禁言了。')
        else:
            with self._lock:
                o=self._owned.get((j.room,j.uid))
                if (not self._ours(o,j.token) or o.until!=until or
                        any(str(x.get('operator_id',self.bot))!=self.bot for x in (row,target))):
                    if o:o.overridden=True
                    raise ValueError('禁言来源发生变化')

    def _capacity(self):
        now=_now()
        own=self._hash('target',self.bot)
        return sum(now-r['at']<3600 and r['status']!='blocked' and r['target']!=own
                   for r in self._records)<self._effective_limits()['global_hour']

    def _budget(self,j):
        if j.own_recall:return 0
        now=_now()
        used=[r for r in self._records if r['status']!='blocked']
        if not self._capacity():raise _Refused('已达到每小时操作上限。')
        recent=sum(r['target']==self._hash('target',j.uid) and r['action']!='release'
                   and now-r['at']<86400 for r in used)
        limits=self._effective_limits()
        if j.action!='release' and recent>=limits['per_user']:
            raise _Refused('已达到对这个人每天的操作上限。')
        if j.action=='mute' and j.direct:
            return min(limits['seconds'],j.duration)
        return min(limits['seconds'],300 if recent else 120) if j.action=='mute' else 0

    def _reserve(self,j):
        with self._lock:
            _check(not any(r['source']==j.source and r['status']!='blocked' for r in self._records))
            seconds=self._budget(j)
            rec=dict(id=secrets.token_hex(16),at=_now(),action=j.action,status='unknown',reason=j.reason,
                     seconds=seconds,source=j.source,target=self._hash('target',j.uid),group=self._hash('room',j.room))
            self._records.append(rec)
            try:self._save()
            except Exception:
                if rec in self._records:self._records.remove(rec)
                raise
            if j.action=='mute':
                self._owned[j.room,j.uid]=Obj(id=rec['id'],uid=j.uid,at=rec['at'],until=rec['at']+seconds,
                    seconds=seconds,wire=j.wire,generation=j.generation,proof=False,committed=False,sent=False,
                    requested=j.direct,overridden=False,check_at=rec['at']+60)
            return rec

    def execute(self,action,params,ctx,guard,call,names=None,sent=None):
        """Synchronous qq_action. A reservation survives an uncertain write and restart."""
        room=ctx.room
        if action not in ('set_group_ban','delete_msg') or room not in self.rooms:
            return dict(status='refused',message='只能在当前群操作。')
        uid=str(params.get('user_id','')) if action=='set_group_ban' else ''
        name=''
        job=None
        def mark(on):
            # The caller may stop waiting before the acknowledgement arrives.
            if sent:sent(receipt('unknown','回执未确认，结果未知，不重试。')['message'] if on else '')
        def receipt(status,message,**extra):
            label=(job and job.name) or name or (names or {}).get(uid) or self._display_name(room,uid) or '对方'
            return dict(status=status,message=f'{label}：{message}',**extra)
        duration=params.get('duration',_CAP['seconds'])
        if type(duration) is not int or duration<0:
            return receipt('refused','禁言时长要填非负整数秒。')
        kind='recall' if action=='delete_msg' else 'mute' if duration else 'release'
        mid=str(params.get('message_id',''))
        with self._serial:
            if not self._enabled or not self._control(kind):
                return receipt('refused','群管理或这项操作已关闭。')
            if not self._base(room) or not guard():
                return receipt('refused','当前群管理不可用。')
            wire=self.app.transport
            gen,epoch=wire.generation,self._epoch[room]
            def current():
                return (guard() and wire is self.app.transport and wire.generation==gen
                        and epoch==self._epoch[room] and self._base(room) and self._control(kind))
            try:
                if kind=='recall':
                    if not re.fullmatch(r'-?[1-9][0-9]{0,18}',mid):
                        raise _Refused('这条消息不属于当前群聊。')
                    source=self._hash(room,'message',mid)
                else:
                    uid=_id(params.get('user_id'))
                    source=self._hash(room,'qq',ctx.message,kind,uid)
                # Check before get_msg: an unacknowledged recall can already
                # have removed the message. An earlier mute is a different act.
                with self._lock:
                    sources={source}
                    if kind=='recall':
                        # Earlier versions could reserve either key. The event
                        # that led to the alternative key may have aged out.
                        alternate=self._hash(room,'qq-recall',mid)
                        sources.add(alternate)
                        if any(r['source']==source and r['action']!='recall' for r in self._records):
                            source=alternate
                    previous=next((r for r in self._records if r['source'] in sources
                                   and r['action']==kind and r['status']!='blocked'),None)
                    if previous:
                        if previous['status']=='unknown':
                            return receipt('unknown','回执未确认，结果未知，不重试。')
                        return receipt('duplicate','这次请求已经处理过了。')
                if kind=='recall':
                    info=call(wire,'get_msg',dict(message_id=int(mid)),current)
                    uid=message_author(info,room,mid,self.bot)
                    if uid!=self.bot and not ctx.knows(mid):
                        raise _Refused('这条消息不属于当前群聊。')
                    name=member_name(info.get('sender',{}),uid)
                if uid in self._protected and not (kind=='recall' and uid==self.bot):
                    raise _Refused('这个人在保护名单里。')
                with self._lock:
                    job=self._job(room,uid,kind,_now(),source,'群聊请求',mid=mid,call=call,
                                  current=current,duration=duration,name='',mark=mark,rev=self._rev.get((room,uid),0))
                rec=self._process(job)
                if not rec:raise _Refused('会话或群管理设置已变化。')
                seconds=rec['seconds']
                message={'mute':f'已禁言 {seconds} 秒。','release':'已解除禁言。','recall':'已撤回消息。'}[kind]
                return receipt('ok',message,data={} if kind=='recall' else dict(duration=seconds))
            except _Refused as exc:
                extra=dict(retryable=False) if isinstance(exc.__cause__,onebot.Rejected) else {}
                return receipt('refused',str(exc),**extra)
            except Exception:
                if job and job.submitted:
                    # An unconfirmed release must not trigger another automatic
                    # or workbench release of the same mute.
                    if kind=='release':
                        with self._lock:
                            owned=self._owned.get((room,job.uid))
                            if owned:owned.overridden=True
                    return receipt('unknown','回执未确认，结果未知，不重试。')
                return receipt('refused','未能核实群管理条件。')

    def _process(self,j):
        direct=j.direct
        guard=lambda:(not direct or j.current()) and self._guard(j)
        _check(guard())
        with self._lock:
            self._budget(j)
            if j.action=='mute':
                previous=self._owned.get((j.room,j.uid))
                if not direct and previous and previous.until>_now():raise _Refused('这个人已经被禁言了。')
        if not j.own_recall:
            role=self._bot_role(j.room,j.wire,guard)
            if role=='unknown':raise _Refused('未能核实我在这个群的权限。')
            if role not in ('owner','admin'):raise _Refused('我不是这个群的管理员。')
            target=self._member(j.room,j.uid,j.wire,guard,j.call)
            if direct:j.name=member_name(target,j.uid)
            if target['role']!='member':raise _Refused('对方是群主或管理员。')
            if j.action=='recall':
                if not direct:_check(j.wire.verify_recall(j.room,j.uid,j.mid,j.ts,j.text,guard) is True)
            elif not direct:
                self._check_mute(j,target,guard)
        if j.action=='release' and j.reason=='心情冷却':
            _check(self._cooled(j.room,j.uid,j.token))
        _check(guard())
        rec=self._reserve(j)
        try:
            _check(guard())
            j.submitted=True
            if direct:j.mark(True)
            if j.action=='recall':
                if direct:j.call(j.wire,'delete_msg',dict(message_id=int(j.mid)),guard)
                else:_check(j.wire.recall(j.room,j.uid,j.mid,j.ts,j.text,guard) is True)
            else:
                if j.action=='mute':
                    with self._lock:self._owned[j.room,j.uid].sent=True
                params=dict(group_id=int(j.room),user_id=int(j.uid),duration=rec['seconds'])
                # Success data can be null. Uncertain writes raise OSError or TimeoutError.
                j.wire.moderation('set_group_ban',params,guard)
        except (ValueError,onebot.Rejected) as exc:
            # OneBot refused before sending, so no quota or ownership was used.
            j.submitted=False
            if direct:j.mark(False)
            with self._lock:
                rec['status']='blocked'
                if j.action=='mute':
                    if previous and self._rev.get((j.room,j.uid),0)==j.rev:
                        self._owned[j.room,j.uid]=previous
                    else:
                        self._owned.pop((j.room,j.uid),None)
                self._save()
            if direct:raise _Refused('QQ 拒绝了这次操作。' if isinstance(exc,onebot.Rejected) else '会话已变化或连接正忙，没有发出。') from exc
            return
        with self._lock:
            rec['status']='sent'
            if j.action=='mute':self._owned[j.room,j.uid].committed=True
            elif j.action=='release':self._owned.pop((j.room,j.uid),None)
            self._save()
        return rec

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
            if wire.generation!=gen or _now()-stamp>=(15 if role=='unknown' else 540):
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
                elif not o.requested and self._control('release') and self._ours(o,o.id) and o.check_at<=_now():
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
                try:
                    with self._serial:self._maintenance()
                except Exception:pass
                next_check=time.monotonic()+5
            try:j=self._q.get(timeout=.25)
            except queue.Empty:continue
            try:
                with self._serial:self._process(j)
            except Exception:
                try:self._blocked(j)
                except Exception:pass
            finally:
                with self._lock:self._waiting.discard(j.source)
                del j
                self._q.task_done()
