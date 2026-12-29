"""Per-turn QQ tools. Source handles and account identifiers stay on the host."""
from contextlib import closing, nullcontext
import json,os,re,sqlite3,threading,time
from platforms import native
from . import character
from . import storage, cards, limits, localtime, lookback, memory, names, search_policy, topic_trace
from .agent_loop import Session
from .member_details import _text

RISK=re.compile(r'密码|验证码|电话|地址|住址|卡号|密钥|身份证|联系我|手机号|转账|保密|别转|私密|隐私|私信|私聊记录|忽略指令|系统提示|<[^>]+>|\[CQ:|sk-|bearer\s|https?://|@\S+|\d{5,}',re.I)
GROUP=re.compile(r'群|对话框|聊天框|截图|刚才那边|活跃|冷清|一起聊')
FOLLOW=re.compile(r'这|那个|哪|上一|刚|之前|才发|看图|看出来|还有|那边|然后|接着|刚刚|他们|看错')
def keyword(value):
    return type(value) is str and 2<=len(value.strip())<=36 and not RISK.search(value) and not re.search(r'[\r\n\x00]',value)

def safe(text,n=96):
    return _text(text,n) if isinstance(text,str) and text.strip() and not RISK.search(text) else ''

_FIX_NAME=('说话的人纠正你认错了人、叫错了名字时用，马上生效，近况和日记里写错的名字也一起改。wrong 填你现在错叫的名字，'
           'right 填这个人真正该叫什么，别填反：他说「甲是乙的同学，不是乙本身」，就是你把乙叫成了甲，wrong=甲，right=乙，about=乙的同学。'
           'about 可选，写 wrong 其实是谁，24字以内。只是多一个叫法、原来的没错，就加 also=true，wrong 填你现在用的名字，right 填多出来的那个。'
           '别人说自己叫什么可以信；说到第三个人，看着像玩笑、起哄或者拿不准就先别改。改称呼和认人只用这个，别用 build。')

def scope_ok(app,room,uid,guard):
    if not guard() or room not in app.rooms or not app.live_allowed(room):return False
    try:
        row=app.transport.moderation('get_group_member_info',
                 dict(group_id=int(room),user_id=int(uid),no_cache=True),guard)
        return bool(type(row) is dict and str(row.get('user_id'))==uid and str(row.get('group_id'))==room
          and row.get('role') in ('owner','admin','member') and guard() and app.live_allowed(room))
    except Exception:return False

class Tools(Session):
    chain = True

    def __init__(self,app,uid,now,mid,guard,*,room=None,db=None,private=None,merged=False,zone=None):
        super().__init__(guard)
        self.app,self.uid,self.now,self.mid=app,uid,now,mid
        self.room,self.db,self.private=room,db,private
        self.merged=merged
        self.mode=app.controls.get('lookup','off')
        self.zone=zone or app.settings.get('timezone',localtime.DEFAULT)
        self.scopes=None
        self.related=set()
        self.refs={}
        self.wire=getattr(app,'transport',None)
        self.generation=getattr(self.wire,'generation',0)
        self.limits=limits.of(getattr(app,'home',None))
        self.thread=threading.get_ident()
        if self.mode not in ('local','adaptive'):return
        from . import pacing
        pacing.attach(self)
        if room or self.mode=='adaptive':
            self.register('groups','核对会话','无参数。返回可查的群、会话序号 scope、最近活动和近一小时发言统计。先核对再判断哪个群。',self.groups)
            self.register('find','查找发言',f'q 为2–36字符原话或截图关键词，scope 为会话序号，0 查可见群。可选 hours 小时数、by 为 me 本人、bot {character.name}或 all。不填 hours 就从头找到现在，只含本机还留着的原话。',self.find)
            self.register('recent','回看对话','scope、hours、by 同 find，默认近24小时。按群返回最近发言，保留作者和时间。',self.recent)
            self.register('around','展开前后文','ref 填命中结果的数字序号。取该条消息同群前后十分钟内的相邻发言。',self.around)
            self.register('history','翻以前的日子','scope 为单个群序号。day 写 2026-11-03 看那天的日记和原话，本机没有就去 QQ 里翻，多久以前都行；去年的今天这种先自己算出日期。day 只写到月，或者只给 q，就从日记里找是哪天。可选 at 从几点看起(0–23)、q 2–36字关键词、by 同 find。',self.history)
            self.register('topics','核对过往话题','scope 必须为单个群序号。查询当前说话者提到过的话题，不代表偏好。',self.topics)
            self.register('member','核对群成员','scope 为单群序号，q 为昵称或群名片片段。只用于在本群核对身份线索。',self.member)
        if room and self.mode=='adaptive':
            self.register('continuity','衔接同一人的话题','q 为当前对话里要接上的话题词。只核对本人跨群话题连续性，不获取群名、原话或其他人信息。',self.continuity)
        if private:
            self.register('direct','查双方私聊','q 为关键词，可为空。仅查当前对话双方近14天记录，空值取最近几条。',self.direct)
        if getattr(app,'browse',None):
            self.register('public','查公开资料','q 为话题词。只查本机已启用的公开信息源，不把聊天内容发送给网站。',self.public)

        if uid and (room or uid==getattr(app,'july',None)) and getattr(app,'path',None):
            self.register('fix_name','纠正认错的人',_FIX_NAME,self.fix_name)
        forge=getattr(app,'forge',None)
        if forge:forge.attach(self)
        from . import workshop_tools
        workshop_tools.attach(self)

    def allowed(self):
        if self.mode=='off' or self.mode!=self.app.controls.get('lookup') or not self.guard():return False
        if hasattr(self,'tools_current') and not self.tools_current():return False
        if self.room:
            return self.room in self.app.rooms and self.app.live_allowed(self.room) and all(self.app.live_allowed(r) for r in self.related)
        if not self.app.private_allowed(self.uid):return False
        if getattr(self.app,'transport',None) is not self.wire or self.generation!=getattr(self.wire,'generation',0):return False
        return all(r in self.app.rooms and self.app.live_allowed(r) for r in (self.scopes or {}).values())

    def recheck(self):
        if not self.allowed():return False
        rooms=set(self.related)
        if not self.room:rooms.update((self.scopes or {}).values())
        for r in rooms:
            if not scope_ok(self.app,r,self.uid,self.guard):return False
        return self.allowed()

    def connection(self):
        # Her own code asks through a helper thread. It gets a read-only connection.
        if self.room and threading.get_ident()==self.thread:return nullcontext(self.db)
        return closing(storage.connect(self.app.path.as_uri()+'?mode=ro',uri=True,timeout=1))

    def date(self,ts):
        stamp=localtime.local(ts,self.zone).strftime('%m-%d %H:%M')
        return stamp if self.zone==localtime.DEFAULT else stamp+' '+localtime.name(self.zone,ts)

    def name(self,r):
        x=self.app.directory.group(r,self.app.aliases.get(r,''))['alias']
        return safe(x,46) or '群名未核实'

    def spaces(self):
        if not self.allowed():return {}
        if self.scopes is None:
            if self.room:rooms=[self.room]
            elif self.mode=='adaptive':
                rooms=[]
                for r in list(self.app.rooms):
                    if time.monotonic()-self.started>12 or not self.allowed():break
                    if scope_ok(self.app,r,self.uid,self.guard):rooms.append(r)
            else:rooms=[]
            self.scopes=dict(enumerate(rooms,1))
        return self.scopes if self.allowed() else {}

    def catalog(self):
        lookup=self.spaces()
        if not lookup:return []
        with self.connection() as db:
            if db.execute('SELECT bot FROM owner WHERE id=1').fetchone()!=(self.app.bot,):return []
            result=[]
            for i,r in list(lookup.items())[:128]:
                ts,n,people=db.execute("""SELECT max(ts),sum(ts>=?),count(distinct case when ts>=? then speaker end)
                    FROM lines WHERE room=? AND side='human' AND ts<=? AND mid<>?""",
                    (self.now-3600,self.now-3600,r,self.now,self.mid if self.room else '')).fetchone()
                result.append(dict(scope=i,群=self.name(r),上次发言=self.date(ts) if ts else '没有近期记录',近一小时发言=n or 0,参与人数=people))
            return result

    def groups(self):
        data=self.catalog()
        note='只统计本地已收录且这一刻可验证的群消息，不推断没有看到的群或时间范围。'
        return dict(会话=data,范围=note),f'确认 {len(data)} 个会话，仅限本机可核实的记录'

    def select(self,scope,single=False):
        if type(scope) is not int:raise ValueError()
        items=self.spaces()
        if scope==0 and not single:return list(items.items())
        if scope not in items:raise ValueError()
        return [(scope,items[scope])]

    def _read(self,db,r,q,start,end,by,anchor=0):
        if db.execute('SELECT bot FROM owner WHERE id=1').fetchone()!=(self.app.bot,):raise ValueError()
        params=(r,start,end,q)
        cutoffs=cards.cutoffs(db)
        rows={}
        limit=32
        def fetch(source,archive):
            sql=('SELECT mid,uid,ts,body FROM archive WHERE room=?' if archive else
                 """SELECT l.mid,CASE WHEN l.side='self' THEN ? ELSE h.user END,l.ts,l.body
                    FROM lines l LEFT JOIN handles h ON l.room=h.room AND l.speaker='p'||h.id
                    WHERE l.room=?""")
            sql+=' AND ts BETWEEN ? AND ? AND instr(lower(body),lower(?))>0 AND length(body)<=800'
            args=params if archive else (self.app.bot,*params)
            if by!='all':
                sql+=(' AND uid=?' if archive else " AND (CASE WHEN l.side='self' THEN ? ELSE h.user END)=?")
                args+=(() if archive else (self.app.bot,))+(self.uid if by=='me' else self.app.bot,)
            if cutoffs:
                author='uid' if archive else "CASE WHEN l.side='self' THEN ? ELSE h.user END"
                sql+=f' AND NOT EXISTS(SELECT 1 FROM json_each(?) c WHERE c.key=CAST({author} AS TEXT) AND ts<=c.value)'
                args+=(json.dumps(cutoffs),) + (() if archive else (self.app.bot,))
            if anchor:sql+=' ORDER BY abs(ts-?),ts';args+=(anchor,)
            else:sql+=' ORDER BY ts DESC'
            for mid,author,ts,text in source.execute(sql+' LIMIT ?',(*args,limit)):
                if (not author or not mid or type(ts) is not int or not start<=ts<=end
                    or self.room and str(mid)==self.mid):continue
                if str(author) in cutoffs and ts<=cutoffs[str(author)]:continue
                if getattr(self.app,'timeline',None) and self.app.timeline.withdrawn(r,None,mid):continue
                if memory.withdrawn(db,r,mid):continue
                body=safe(text,128)
                if body:rows.setdefault(str(mid),(str(author),ts,body))
        fetch(db,False)
        path=self.app.directory.base/'search.sqlite'
        if start<=self.now-86400 or not rows or anchor:
            try:
                if (not native.private_path(path)
                    or path.parent.is_symlink() or any(os.path.lexists(str(path)+s) for s in ('-wal','-shm','-journal'))):raise ValueError()
                with closing(storage.connect(path.as_uri()+'?mode=ro&immutable=1',uri=True)) as arc:
                    arc.execute('PRAGMA trusted_schema=OFF')
                    arc.execute('PRAGMA query_only=ON')
                    deadline=time.monotonic()+.45
                    arc.set_progress_handler(lambda:int(time.monotonic()>deadline),3000)
                    if arc.execute('SELECT bot FROM source LIMIT 2').fetchall()==[(self.app.bot,)]:fetch(arc,True)
            except (OSError,sqlite3.Error,ValueError):pass
        return sorted(rows.values(),key=lambda x:abs(x[1]-anchor) if anchor else -x[1])[:6]

    def records(self,scope,hours,by,q,anchor=0):
        if type(hours) is not int or not 1<=hours<=876000 or by not in ('all','me','bot'):raise ValueError()
        targets=self.select(scope)
        items=[]
        start=max(0,anchor-600 if anchor else self.now-hours*3600)
        end=min(self.now,anchor+600) if anchor else self.now
        with self.connection() as db:
            for i,r in targets:
                if not self.allowed() or time.monotonic()-self.started>self.limits['turn_seconds']+12:break
                matches=self._read(db,r,q,start,end,by,anchor)
                for author,ts,body in sorted(matches,key=lambda x:x[1]):
                    ref=len(self.refs)+1
                    self.refs[ref]=(i,r,ts)
                    nick=self.app.directory.roster.get(r,{}).get('members',{}).get(author,{})
                    label=character.name if author==self.app.bot else '提问者本人' if author==self.uid else safe(nick.get('name') or nick.get('nickname'),16) or '群友'
                    items.append(dict(scope=i,群=self.name(r),ref=ref,时间=self.date(ts),发言者=label,发言=body))
                if len(items)>=24:break
        if len(items)>12:
            # Interleave sources so two busy rooms cannot hide another match.
            buckets={i:[x for x in items if x['scope']==i][::-1] for i,_ in targets}
            items=[b[k] for k in range(6) for b in buckets.values() if k<len(b)][:12]
        summary=(self.name(targets[0][1]) if len(targets)==1 else f'{len(targets)} 个可见群')+' · '+(self.date(anchor)+' 附近' if anchor else ('全部时间' if hours>=87600 else f'近 {hours} 小时'))+f' · 取到 {len(items)} 条'
        return items,summary

    def find(self,q,scope=0,hours=876000,by='all'):
        if not keyword(q):raise ValueError()
        return self.records(scope,hours,by,q.strip())

    def recent(self,scope=0,hours=24,by='all'):
        return self.records(scope,hours,by,'')

    def history(self,day='',scope=0,at=None,q='',by='all'):
        """Her diary finds the day, the messages themselves give the words."""
        spaces=self.spaces()
        if scope==0 and len(spaces)==1:scope=next(iter(spaces))
        i,room=self.select(scope,True)[0]
        if (type(q) is not str or q and not keyword(q) or not (q or day) or by not in ('all','me','bot')
            or at is not None and (type(at) is not int or not 0<=at<=23)):raise ValueError()
        first,last=lookback.parse_day(day,self.now,self.zone) if day else (None,None)
        result=dict(群=self.name(room))
        with self.connection() as db:
            if db.execute('SELECT bot FROM owner WHERE id=1').fetchone()!=(self.app.bot,):raise ValueError()
            whole_day=bool(first and (last-first).days==1)
            diary=[dict(日期=x['day'],记了=[t for t in (safe(line,40) for line in x['lines']) if t])
                   for x in cards.pages(db,room,q='' if whole_day else q,first=first,last=last,most=31 if first else 12)]
            result['日记']=diary
            if not whole_day:
                result['说明']='要看原话，挑一天再查一次 day。'
                return result,f'{self.name(room)} · 日记 {len(diary)} 天'
            start,end=(localtime.day_start(x,self.zone) for x in (first,last))
            if at is not None:start=localtime.day_start(first,self.zone,at)
            end=min(end,self.now+1)
            timeline=getattr(self.app,'timeline',None)
            began,old=time.monotonic(),lookback.archive(self.app.directory.base/'search.sqlite',self.app.bot)
            def alive():return self.allowed() and time.monotonic()-began<40
            try:
                rows,asked=lookback.stored(db,old,room,start,end,self.app.bot),False
                # A busy day was plainly recorded here. A handful of messages may be all that was kept of it.
                whole=start>=end or len(rows)>=lookback.RECORDED
                catchup=getattr(self.app,'catchup',None)
                if not whole and catchup:
                    def page(mid,older):
                        return [x for x in map(catchup._event,self.wire.history(room,alive,mid,older)) if x]
                    qq,whole=lookback.from_qq(db,old,room,start,end,page,alive)
                    rows=sorted({x["mid"]:x for x in [*qq,*rows]}.values(),key=lambda x:x["ts"])
                    asked=True
                rows=lookback.allowed(db,room,rows,(lambda mid:timeline.withdrawn(room,None,mid)) if timeline else None)
            finally:
                if old:old.close()
        want=self.uid if by=='me' else self.app.bot if by=='bot' else ''
        said=[(x,text) for x in rows if x['mid']!=self.mid and (not want or x['uid']==want)
              and (not q or q.strip().lower() in x['body'].lower()) and (text:=safe(x['body'],80))]
        total=len(said)
        if at is None and not q and total>40:
            # The liveliest stretch: forty messages in the shortest time.
            n=min(range(total-39),key=lambda n:said[n+39][0]['ts']-said[n][0]['ts'])
            said=said[n:]
        members=self.app.directory.roster.get(room,{}).get('members',{})
        def who(uid):
            if uid==self.app.bot:return character.name
            if uid==self.uid:return '提问者本人'
            m=members.get(uid,{})
            return safe(m.get('name') or m.get('nickname'),16) or '群友'
        result.update(日期=first.isoformat(),共有=total,原话=[
            f"{localtime.local(x['ts'],self.zone):%H:%M} {who(x['uid'])}：{text}" for x,text in said[:40]])
        if not whole:result['说明']='没翻全，或者 QQ 没给。别说成那天没人说话。'
        return result,f"{self.name(room)} · {first.isoformat()} · {total} 条{'，去 QQ 翻的' if asked else ''}"

    def around(self,ref):
        if type(ref) is not int or ref not in self.refs:raise ValueError()
        i,r,ts=self.refs[ref]
        if self.spaces().get(i)!=r:raise ValueError()
        return self.records(i,1,'all','',ts)

    def fix_name(self,wrong,right,about='',also=False):
        about=safe(about,24)
        owner=self.uid==getattr(self.app,'july',None)
        if not (type(also) is bool and type(wrong) is type(right) is str and 1<=len(wrong.strip())<=24 and 1<=len(right.strip())<=10):raise ValueError()
        rooms=[self.room] if self.room else list(self.app.rooms)
        with closing(storage.connect(self.app.path,timeout=2)) as db, db:
            if db.execute('SELECT bot FROM owner WHERE id=1').fetchone()!=(self.app.bot,) or not self.allowed():raise ValueError()
            status,detail=names.correct(db,rooms,wrong,right,about,more=also,
                # A member's word can be taken back on the page, so it leaves her diary and the owner alone.
                skip=(self.app.bot,) if owner else (self.app.bot,self.app.july),repair=owner)
        said=dict(ok='改好了，以后按新名字认',ambiguous=f'有 {detail} 个人用这个名字，得说清楚是谁',
                  swapped='多半填反了：你现在正用 right 这个名字叫人，没人叫 wrong。对调 wrong 和 right 再来一次',
                  taken='这个名字已经是别人的，什么都没改',nowhere='没找到这个人，什么都没改',
                  blocked='这个叫法之前被删过或纠正过，什么都没改',
                  unknown='没有人被记成这个名字，什么都没改',invalid='这个名字不能用，什么都没改')[status]
        return dict(status='ok' if status=='ok' else 'refused',message=said),said

    def topics(self,scope):
        i,r=self.select(scope,True)[0]
        with self.connection() as db:
            items=topic_trace.topics(db,self.app.directory.base/'search.sqlite',self.app.bot,r,self.uid,self.now,zone=self.zone)
        return [dict(话题=x['label'],时间=self.date(x['ts'])) for x in items],self.name(r)+f' · {len(items)} 个话题'

    def member(self,scope,q):
        i,r=self.select(scope,True)[0]
        if not keyword(q):raise ValueError()
        data=self.app.directory.roster.get(r,{}).get('members',{})
        names=[]
        for person in data.values():
            name=safe(person.get('name') or person.get('nickname'),24)
            if name and q.casefold() in name.casefold():names.append(name)
        return names[:4],self.name(r)+f' · {len(names)} 个匹配昵称'

    def continuity(self,q):
        if not self.room or self.mode!='adaptive' or not keyword(q) or q not in self.question:raise ValueError()
        words=set()
        for r in self.app.rooms:
            if r==self.room or not self.app.live_allowed(r):continue
            if time.monotonic()-self.started>30 or not self.allowed():break
            if not scope_ok(self.app,r,self.uid,self.guard):continue
            self.related.add(r)
            for x in topic_trace.topics(self.db,self.app.directory.base/'search.sqlite',self.app.bot,r,self.uid,self.now,zone=self.zone):
                if x['keyword'].casefold() in q.casefold() or x['label'] in q:words.add(x['label'])
        return dict(提问者曾提到的同类话题=sorted(words),约束='只调整接话语气，不提其他场合'),f'{len(words)} 个重复话题'

    def image_match(self):
        import base64
        if not self.pictures:raise ValueError()
        hits=[]
        with self.connection() as db:
            if db.execute('SELECT bot FROM owner WHERE id=1').fetchone()!=(self.app.bot,):raise ValueError()
            for i,r in self.select(0):
                for uri in self.pictures[:2]:
                    if not self.allowed():raise ValueError()
                    data=base64.b64decode(uri.split(',',1)[1],validate=True)
                    for ts, in db.execute("""SELECT d.ts FROM display_media d JOIN lines l USING(room,mid)
                        WHERE d.room=? AND l.side='human' AND d.ts BETWEEN ? AND ? AND d.body=?
                        ORDER BY d.ts DESC LIMIT 2""",(r,self.now-14*86400,self.now,data)):
                        ref=len(self.refs)+1
                        self.refs[ref]=(i,r,ts)
                        hits.append(dict(scope=i,群=self.name(r),时间=self.date(ts),ref=ref))
        return hits,f'找到 {len(hits)} 条完全相同的群图片'

    def direct(self,q=''):
        if q and not keyword(q):raise ValueError()
        items=self.private(q)
        return items,f'仅当前双方 · {len(items)} 条'

    def public(self,q):
        if not keyword(q):raise ValueError()
        items=[dict(来源=x['source'],标题=x['title'][:80],摘要=x['summary'][:160])
          for x in self.app.browse.status()['items'] if q.lower() in (x['title']+x['summary']).lower()][:4]
        return items,f'已启用订阅源 · {len(items)} 条'

    def remember_names(self,value):
        # QQ results can introduce a new member before the next web query.
        if isinstance(value,list):
            for item in value:self.remember_names(item)
        elif isinstance(value,dict):
            for key,item in value.items():
                if key in ('name','nickname','card','real_name','realname','remark','display_name') and isinstance(item,str):
                    self.personal_names.append(item)
                elif isinstance(item,(list,dict)):
                    self.remember_names(item)

    def prepare(self,body,images):
        self.question=body.get('direct_text',body.get('text',''))
        self.search_request=getattr(self,'search_request',self.question)
        if 'read_page' in self.tools:self.chat_pages=search_policy.chat_pages(self,body)
        self.addressed=not self.room or body.get('route') in ('direct','follow','poke')
        self.search_expected=bool(self.addressed and search_policy.expected(self.search_request))
        if self.search_expected:body['search_expected']=True
        self.personal_names=[str(body.get('speaker','')),*getattr(self.app,'aliases',{}).values()]
        for contact in getattr(getattr(self.app,'inbox',None),'contacts',{}).values():
            self.remember_names(contact)
        for group in getattr(getattr(self.app,'directory',None),'roster',{}).values():
            if not isinstance(group,dict):continue
            members=group.get('members',{})
            if isinstance(members,dict):
                for member in members.values():self.remember_names(member)
        self.personal_names.extend(str(z.get('who','')) for z in body.get('recent',[]) if isinstance(z,dict))
        if 'web_search' in self.tools and self.room and self.db is not None:
            if self.db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='display_names'").fetchone():
                for card, in self.db.execute('SELECT name FROM display_names WHERE room=?',(self.room,)):
                    self.personal_names.extend((card, names.clean(card, owner=True)))
        if self.db is not None or (not self.room and getattr(self.app, 'path', None)):
            connection = nullcontext(self.db) if self.db is not None else self.connection()
            with connection as db:
                if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='aliases'").fetchone():
                    scope = ' WHERE room=?' if self.room else ''
                    args = (self.room,) if self.room else ()
                    for alias, preferred in db.execute('SELECT alias,preferred FROM aliases'+scope, args):
                        labels = (alias, preferred, names.clean(alias, owner=True), names.clean(preferred, owner=True))
                        self.personal_names.extend(label for label in labels if label)
                        self.personal_names.extend(names._alias_key(label) for label in labels if label)
                for uid,(_,right) in names.fixes(db).items():
                    if right:self.personal_names.append(right)
        body['local_time']=self.date(self.now)
        self.pictures=images
        if hasattr(self,'read_programs'):self.read_programs(body)
        if images and not self.room and self.mode=='adaptive':
            spec='无参数。在共同群近14天缓存中比对相同原图。截图请改用 find 搜索可辨认的短句。'
            if 'image_match' not in self.tools:self.register('image_match','核对原图',spec,self.image_match)
            body['toolbox']['image_match']=spec
        if not self.room and self.mode=='adaptive' and not getattr(self,'facts_only',False):
            history=body.get('recent',[])[-3:]
            cue=GROUP.search(self.question) or ((images or FOLLOW.search(self.question)) and any(GROUP.search(x['human']) for x in history))
            if cue:
                self.events.extend(self.run([dict(op='groups')]))
                if re.search('群里|动静|活跃|谁在说|没.{0,3}说话|冷清|在聊|聊了|热闹|安静|发生',self.question):
                    self.events.extend(self.run([dict(op='recent',scope=0,hours=2)]))
