"""Native QQ presentation metadata. Notices never enter the conversational queue."""
from contextlib import closing
import hashlib,json,re,sqlite3,threading,time
from itertools import islice
from . import character
from . import storage, commands,qq,qq_faces,emoji_library,memory

VIDEO_MARKER = re.compile(r'\[视频(?: · [^\]]*)?\]')

def safe(x,n=64):
    if not isinstance(x,str) or re.search(r'(?i)https?:|file:|base64|sk-|cookie|token|[\\/]|[\x00-\x1f]|\[cq:',x):return ''
    return re.sub(r'\d{5,}','…',x.strip())[:n]
def key(*args):return hashlib.sha256('\0'.join(map(str,args)).encode()).hexdigest()
def peer(x):return str(x) if re.fullmatch('[1-9][0-9]{0,19}',str(x)) else ''
def identity(x):return str(x) if re.fullmatch(r'[\w.-]{1,96}',str(x),re.ASCII) and x else ''
def channel(room,uid):return key('group',room) if room else key('private',uid)
def resource(v):
    return v if re.fullmatch(r'https://(?:www\.bilibili\.com/video/BV[0-9A-Za-z]{10}|b23\.tv/[A-Za-z0-9_-]{1,36})',v) else ''
LABEL={'file':'文件','record':'语音','audio':'语音','voice':'语音','video':'视频','forward':'合并转发','node':'转发节点','contact':'联系人名片','music':'音乐分享','location':'位置分享','dice':'骰子','rps':'猜拳','gift':'礼物','redbag':'红包','json':'分享卡片','share':'分享','xml':'应用卡片','markdown':'富文本','poke':'戳一戳','basketball':'篮球','market_face':'商城表情'}
SYSTEM={'group_increase':'加入了群聊','group_decrease':'离开了群聊','group_card':'更新了群名片','group_admin':'的管理员状态发生变化','group_upload':'上传了群文件','group_msg_emoji_like':'回应了消息','group_reaction':'回应了消息','essence':'更新了精华消息','friend_add':'已成为好友','group_ban':'的禁言状态发生变化'}

def reactions(event):
    likes=event.get('likes')
    ids=[str(x.get('emoji_id','')) for x in likes[:8] if type(x) is dict] if type(likes) is list else []
    return [i for i in ids if re.fullmatch('[0-9]{1,6}',i)]
def patted(event):
    """The words of a poke, such as 拍了拍 and 的脑袋. People choose them, so only a few plain characters pass."""
    act,tail=(str(event.get(k) or '').strip() for k in ('action','suffix'))
    return (act if re.fullmatch('[\u4e00-\u9fff]{1,6}',act) else '戳了戳',tail if re.fullmatch('[\u4e00-\u9fff]{1,10}',tail) else '')
def said(part):
    if 'faces' not in part:return part.get('detail','')
    faces=' '.join(filter(None,map(qq_faces.shown,part['faces'])))
    if part.get('gone'):return f'取消了 {faces} 回应' if faces else '取消了回应'
    return f'用 {faces} 回应了消息' if faces else part['detail']

class Timeline:
    def __init__(self,app,clips=None):
        self.app=app
        if clips is None:
            from .qq_clips import ClipStore
            clips=ClipStore()
        from .video import Previews
        self.clips=clips
        self.films=Previews(self)
        from .voice_text import Transcripts
        self.voices=Transcripts(self)
        self.lock=threading.RLock()
        self.path=app.home/('timeline-'+key(app.bot)[:16]+'.json')
        self.media={}
        self._pending_recalls={}
        self._saved,self._dirty=float('-inf'),False
        self.min_ts=lambda:int(time.time())-14*86400
        try:
            raw=emoji_library._load(self.path)
            self.rows={k:v for k,v in raw.items() if type(v) is dict and self._fresh(v)}
        except (OSError,AttributeError,ValueError,TypeError):self.rows={}

        if any(v.get('deleted') for v in self.rows.values()):
            self._redact()  # replay surviving markers from older installations

    def _fresh(self,row):
        cutoff=int(time.time())-60*86400 if row.get('deleted') else self.min_ts()
        return row.get('ts',0)>=cutoff

    def _redact(self,room=None,mid=None,ts=None):
        path=getattr(self.app,'path',None)
        if not path or not path.is_file():return
        with closing(storage.connect(path.as_uri()+'?mode=rw',uri=True,timeout=1)) as db,db:
            if db.execute('SELECT bot FROM owner WHERE id=1').fetchone()!=(self.app.bot,):return
            if room:
                memory.withdraw(db,room,mid,ts)
                return
            pending={h:v for h,v in self.rows.items() if v.get('deleted')}
            for group,msg in db.execute('SELECT room,mid FROM withdrawn'):
                pending.pop(key(channel(group,None),msg),None)
            if not pending:return
            for group,msg in db.execute("""SELECT room,mid FROM lines UNION SELECT room,mid FROM notes
                                           UNION SELECT room,trigger FROM notes"""):
                marker=pending.get(key(channel(group,None),msg))
                if marker and not memory.withdrawn(db,group,msg):
                    memory.withdraw(db,group,msg,marker['ts'])

    def retry_recalls(self,db):
        # Called before building context, on the chat writer's connection.
        with self.lock:
            pending=dict(self._pending_recalls)
        for (room,mid),ts in pending.items():
            with db:
                memory.withdraw(db,room,mid,ts)
            with self.lock:
                self._pending_recalls.pop((room,mid),None)

    def withdrawn(self,room,uid,mid):
        with self.lock:
            return bool(mid and self.rows.get(key(channel(room,uid),mid),{}).get('deleted'))

    def is_recalled(self,uid,mid):
        return self.withdrawn(None,uid,mid)

    def forget(self,uid,cutoff):
        scope=channel(None,uid)
        self.films.drop(scope,cutoff=cutoff)
        self.voices.drop(scope,cutoff=cutoff)
        with self.lock:
            removed={h for h,row in self.rows.items() if row.get('scope')==scope
                     and not row.get('deleted') and row['ts']<=cutoff}
            if not removed:return
            kept={h:v for h,v in self.rows.items() if h not in removed}
            # On write failure keep the in-memory keys discoverable for a retry.
            emoji_library._write(self.path,json.dumps(kept,ensure_ascii=False,separators=(',',':')).encode())
            self.rows=kept
            self.media={k:v for k,v in self.media.items() if k[0] not in removed}
            for h in removed:self.clips.drop(h)

    def put(self,scope,mid,parts,ts,notice=False):
        if not mid or not parts:return
        h=key(scope,mid)
        with self.lock:
            if not notice and self.rows.get(h,{}).get('deleted'):return
            self.rows[h]=dict(scope=scope,ts=ts,parts=parts[:12],notice=notice)
            # Every write syncs the whole file. Labels may be seconds late on disk, a recall may not.
            self._dirty=True
            if notice or time.monotonic()-self._saved>=5:self._save()

    def flush(self):
        with self.lock:
            if self._dirty:self._save()

    def flush_due(self):
        with self.lock:
            if self._dirty and time.monotonic()-self._saved>=5:
                try:self._save()
                except (OSError,ValueError):pass  # Retry on the next maintenance tick.

    def _save(self):
        with self.lock:
            if len(self.rows)>1000 or len(self.rows)%32==0:
                fresh=[(k,x) for k,x in self.rows.items() if self._fresh(x)]
                self.rows=dict([(k,x) for k,x in fresh if x.get('deleted')][-4096:]+
                               [(k,x) for k,x in fresh if not x.get('deleted')][-960:])
                self.media={k:v for k,v in self.media.items() if k[0] in self.rows}
            clean=json.dumps(self.rows,ensure_ascii=False,separators=(',',':')).encode()
            if len(clean)<7000000:emoji_library._write(self.path,clean)
            self._saved,self._dirty=time.monotonic(),False

    def capture(self,event,uid=None):
        room=None if uid else peer(event.get('group_id'))
        if str(event.get('self_id'))!=self.app.bot or event.get('post_type')!='message':return
        if uid:
            if event.get('message_type')!='private' or str(event.get('user_id'))!=uid:return
        elif room not in self.app.rooms or not self.app.live_allowed(room):return
        scope=channel(room,uid);mid=identity(event.get('message_id'))
        if not mid:return
        body=event.get('message',event.get('raw_message'))
        if not event.get('_notice') and commands.blocked(self.app,body,group=not uid):return
        if type(body) is str:body=list(islice(qq._cq(body),128))
        if not isinstance(body,list):return
        items=[]
        typed_videos=0
        text_parts=[]
        for segment in body[:128]:
            if not isinstance(segment,dict) or len(items)>=12:continue
            t=segment.get('type')
            if t=='short_video':t='video'
            d=segment.get('data')
            if t=='text' and type(d) is dict and type(d.get('text')) is str:
                text_parts.append(d['text'])
            if type(d) is not dict or not isinstance(t,str) or t in ('image','text','sticker','mface','market_face','face'):continue
            if t=='reply' and identity(d.get('id')):
                items.append(dict(kind='reply',ref=key(scope,d['id'])))
            elif t=='at':
                who=str(d.get('qq',''))
                items.append(dict(kind='at',who=key(scope,who),label='全体成员' if who=='all' else safe(d.get('name')) or '群成员'))
            elif t in ('record','audio','voice','video'):
                kind='video' if t=='video' else 'audio'
                h=key(scope,mid)
                with self.lock:
                    if self.rows.get(h,{}).get('deleted'):return
                    uri=self.clips.add(kind,d,message=h)
                    if uri:self.media[h,len(items)]=uri
                items.append(dict(kind=kind,label=LABEL[t],detail=safe(d.get('name'))))
                if kind=='video':
                    from . import scene
                    typed_videos+=len(VIDEO_MARKER.findall(scene._clean(''.join(text_parts))))
                    text_parts.clear()
                    if typed_videos:items[-1]['typed_before']=typed_videos
            elif t in ('share','json','xml'):
                ref=qq.card_source(d)
                try:title=qq._card(d) if t=='json' else d.get('title','')
                except (RecursionError,ValueError):title=''
                link=resource(ref['url']) if ref else ''
                items.append(dict(kind='card',label='B 站视频' if link else LABEL[t],detail=safe(title,130),link=link))
            elif t=='poke':items.append(dict(kind='poke',label='戳一戳'))
            elif t=='file':items.append(dict(kind='file',label='文件',detail=safe(d.get('name'))))
            else:items.append(dict(kind='other',label=LABEL.get(t,'其他消息'),detail='' if t in LABEL else safe(t,32)))
        self.put(scope,mid,items,int(event.get('time') or time.time()))

    def has_clip(self,room,mid):
        h=key(channel(room,None),mid)
        with self.lock:
            return any(k[0]==h and self.clips.present(url) for k,url in self.media.items())

    def can_play(self,url):
        with self.lock:
            scope=next((self.rows[h]['scope'] for (h,_),v in self.media.items() if v==url and h in self.rows and not self.rows[h].get('deleted')),None)
        if not scope:return False
        if any(scope==channel(g,None) and self.app.live_allowed(g) for g in self.app.rooms):return True
        return bool(self.app.inbox and self.app.inbox._accepting and any(scope==channel(None,u) and self.app.private_allowed(u) for u in self.app.inbox.contacts))

    def quoted(self,room,uid,mid,target):
        scope=channel(room,uid)
        self.put(scope,mid,[dict(kind='reply',ref=key(scope,target))],int(time.time()))

    def notice(self,p):
        if p.get('post_type')!='notice' or str(p.get('self_id'))!=self.app.bot or 'echo' in p:return
        t=p.get('notice_type')
        if t=='notify':t=p.get('sub_type')
        # In a private chat user_id is always the other person, and sender_id the one who poked.
        who=peer(not p.get('group_id') and t=='poke' and p.get('sender_id') or p.get('user_id') or p.get('sender_id'));other=peer(p.get('target_id'))
        group=peer(p.get('group_id'))
        shown=True
        if group:
            if group not in self.app.rooms or t=='friend_recall':return
            shown=self.app.live_allowed(group)
            if not shown and t!='group_recall':return
            scope=channel(group,None)
        else:
            if t not in ('friend_recall','poke','friend_add') or p.get('group_id') not in (None,'',0,'0'):return
            uid=other if who==self.app.bot else who
            if not uid or uid==self.app.bot:return
            shown=self.app.private_allowed(uid)
            # What somebody takes back goes, also after the owner switched them off. The same holds for a group.
            if not shown and (t!='friend_recall' or uid not in getattr(self.app.inbox,'contacts',())):return
            if t=='poke' and self.app.bot not in (other,who):return
            scope=channel(None,uid)
        mid=identity(p.get('message_id'))
        ts=int(p.get('time',0))
        if not (-15<=time.time()-ts<=(86400 if t in ('group_recall','friend_recall') else 65)):return
        actor=key(scope,peer(p.get('operator_id')) or who)
        if t in ('group_recall','friend_recall') and mid:
            h=key(scope,mid)
            row=dict(kind='recall',actor=actor,ref=h)
            with self.lock:
                self.clips.drop(h)
                self.films.drop(scope,mid)
                self.voices.drop(scope,mid)
                self.media={k:v for k,v in self.media.items() if k[0]!=h}
                self.rows[h]=dict(scope=scope,ts=ts,parts=[],deleted=True)
                self._dirty=True
        elif t=='poke' and who and other:row=dict(kind='poke',actor=key(scope,who),target=key(scope,other),words=patted(p))
        elif t in SYSTEM:
            row=dict(kind='other',actor=key(scope,who),detail=SYSTEM[t])
            if t=='group_msg_emoji_like':row.update(faces=reactions(p),gone=p.get('sub_type')=='remove')
        else:return
        try:
            if shown:self.put(scope,key(t,mid,who,other,ts,*(row.get('faces') or ()),*(['gone'] if row.get('gone') else ())),[row],ts,True)
            else:self._save()  # Not shown, but the mark has to outlive a restart.
        finally:
            # Never wait for SQLite while holding the timeline lock.
            if t in ('group_recall','friend_recall'):
                from . import workshop_runs
                if t=='group_recall':workshop_runs.erase(self.app,room=group,mid=mid)
                else:workshop_runs.erase(self.app,sender=uid,mid=mid)
            if t=='group_recall':
                try:self._redact(group,mid,ts)
                except sqlite3.OperationalError:
                    with self.lock:self._pending_recalls[group,mid]=ts
            elif t=='friend_recall':
                redact=getattr(getattr(self.app,'inbox',None),'withdraw',None)
                if redact:redact(uid,mid)

    def group(self,room,data,db,known=None):
        scope=channel(room,None)
        people,byuid,_=known or self.app.directory._people(db,room)
        names={key(scope,uid):people.get(sp,{}).get('name','群成员') for uid,sp in byuid.items()}
        self.enrich(scope,data['lines'],names,False)
    def private(self,uid,items):
        scope=channel(None,uid)
        name=safe(self.app.inbox.contacts.get(uid,{}).get('name')) or '对方'
        self.enrich(scope,items,{key(scope,uid):name},True)

    def enrich(self,scope,lines,names,private):
        names[key(scope,self.app.bot)]=character.name
        text='text' if private else 'body'
        byref={key(scope,x.get('_mid' if private else 'mid','')):x for x in lines}
        with self.lock:
            cutoff, deleted_cutoff = self.min_ts(), int(time.time())-60*86400
            meta={k:r for k,r in self.rows.items() if r['scope']==scope
                  and r.get('ts',0)>=(deleted_cutoff if r.get('deleted') else cutoff)}
            media=dict(self.media)
        removed={k for k,v in meta.items() if v.get('deleted')}
        for h,line in byref.items():
            if h in removed:
                line.update(recalled=True,images=[],parts=[dict(kind='recall',label='消息已撤回')],basis=[])
                line[text]=''
                for k in ('point','topic','stance','revision','pending','evidence','detail','mind'):line.pop(k,None)
                continue
            parts=[]
            for i,s in enumerate(meta.get(h,{}).get('parts',[])):
                kind=s['kind'];part=dict(kind=kind,label=s.get('label',''))
                if kind=='at':part.update(label=names.get(s['who'],s['label']))
                elif kind=='reply':
                    target=byref.get(s['ref'])
                    if s['ref'] in removed:part.update(label='引用',detail='原消息已撤回')
                    elif not target:part.update(label='引用',detail='原消息不在当前记录内')
                    else:part.update(label=character.name if target['side']=='self' else target.get('name') or ('对方' if private else '群友'),
                         detail=(emoji_library.unnamed(target.get(text,'')) if target['side']=='self' else target.get(text,''))[:150] or ('[图片]' if target.get('images') else '[非文字消息]'))
                elif kind in ('audio','video'):
                    url=media.get((h,i),'')
                    part.update(url=url if url and self.clips.present(url) else '',detail=s.get('detail',''))
                else:
                    part.update(detail=s.get('detail',''))
                    if s.get('link'):part['link']=s['link']
                parts.append(part)
            if not parts and ('[视频]' in line.get(text,'') or '[语音]' in line.get(text,'')):
                kind='video' if '[视频]' in line[text] else 'audio'
                parts.append(dict(kind=kind,label=LABEL[kind],url=''))
            if parts:
                line['parts']=parts
                line[text]=re.sub(r'\[(?:视频|语音|文件|引用消息，未展开|引用|分享|卡片|戳一戳|转发未展开|合并转发)(?:未解析| · [^\]]*)?\]','',line.get(text,'')).strip()
                line[text]=re.sub(r'\[语音，转成文字：([^\]]*)\]',r'转成文字：\1',line[text])
                line[text]=re.sub(r'\[转发的聊天记录：([^\]]*)\]',r'\1',line[text])
                for p in parts:
                    if p.get('link'):line[text]=line[text].replace(p['link'],'').strip()
        for h,z in meta.items():
            if not z.get('notice'):continue
            p=z['parts'][0];a=names.get(p['actor'],'对方' if private else '群成员')
            if p['kind']=='recall' and p['ref'] in byref and p['ref'] in removed:
                byref[p['ref']]['parts'][0]['label']=a+' 撤回了一条消息'
                continue
            act,tail=p.get('words') or ('戳了戳','')
            label=(f"{a} {act} {names.get(p['target'],'对方' if private else '群成员')}{tail}" if p['kind']=='poke' else a+' 撤回了一条消息' if p['kind']=='recall' else a+said(p))
            lines.append(dict(side='system',kind='notice',status='notice',mid='notice'+h[:16],seq=h[:16],ts=z['ts'],body='',text='',images=[],basis=[],
                    parts=[dict(kind=p['kind'],label=label)]))
        lines.sort(key=lambda x:x['ts'])
        del lines[:-180]
