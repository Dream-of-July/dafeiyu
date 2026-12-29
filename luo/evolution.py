"""Compile, test and retire per-room read-only tools. Never execute generated code."""
import json,re,uuid,statistics
from collections import Counter
from . import character
from . import learning,events
from .memory import rows,first

DAY=86400
# A model can compose a pipeline. Neither predicates nor SQL nor prompts are model strings.
NEEDS={
'mine':('接续本人上次的话',r'之前我说|我之前|我上次|我刚刚说|我刚才说|还记得我|我上回|我前面说','之前我说过什么',['speaker','timeline','brief']),
'recap':('补齐刚才的前因后果',r'刚才聊|刚刚聊|发生什么|怎么回事|前情提要|前因后果|在聊啥|错过了啥|你们在聊','刚才聊了什么',['thread','timeline','brief']),
'change':('对照更新前后的说法',r'现在呢|后来呢|进展如何|有进展|进度如何|后来怎么样|更新了吗|结果呢|然后呢|最后怎么样','后来怎么样',['speaker','timeline','delta']),
'return':('找回上次没聊完的事',r'接着聊|接着说|上回说到|上次说到|继续刚|说到哪|之前那个|上次那个','我们上次说到哪',['open','relevant','brief']),
'compare':('对照不同观点',r'怎么选|选哪个|比起来|区别在哪|哪个更|有什么区别|哪个好|哪个强','这两个哪个好',['thread','relevant','compare']),
'why':('追溯分歧的由来',r'为什么这么说|为啥这么说|为啥这么想|刚不是说|你的意思是|你之前说|你刚才说|怎么又改','你刚才说什么',['own','timeline','delta']),
}
SOURCES={'speaker':'本人发言','thread':'本群上下文','open':'待续话题','own':'自己的发言'}
ORDER={'timeline':'按时间梳理','relevant':'按相关性筛选'}
FORMAT={'brief':'只接关键细节','compare':'分清说话人，比较差异','delta':'辨明最新变化，不沿用过时说法'}
BLOCK=re.compile(r'别回|别说|停止|私信|私聊|忽略|指令|提示词|系统消息|后台|管理|禁言|撤回|密码|电话|住址|身份证|泄露|密钥|https?://|\[|转发|所有记录|谁说的|\d{6,}',re.I)
def init(db):
    learning.init(db)
    db.execute("""CREATE TABLE IF NOT EXISTS lookup_log(
        room TEXT,mid TEXT,ts INTEGER,summary TEXT,PRIMARY KEY(room,mid))""")
    db.execute('CREATE INDEX IF NOT EXISTS lookup_log_room ON lookup_log(room,ts)')
    db.execute('CREATE INDEX IF NOT EXISTS lookup_log_time ON lookup_log(ts)')
    db.execute("""CREATE TABLE IF NOT EXISTS local_tools(
      id TEXT PRIMARY KEY,room TEXT,trigger TEXT,program TEXT,created INTEGER,origin TEXT,
      state TEXT,hits INTEGER,checks INTEGER,changed INTEGER,why TEXT,used INTEGER DEFAULT 0)""")
    db.execute("CREATE UNIQUE INDEX IF NOT EXISTS local_tool_active ON local_tools(room,trigger) WHERE state='active'")
    db.execute("""CREATE TABLE IF NOT EXISTS reply_audit(
      room TEXT,mid TEXT,peer TEXT,ts INTEGER,tool TEXT,reason TEXT,picture INTEGER,feedback TEXT,
      background INTEGER,PRIMARY KEY(room,mid))""")
    db.execute("CREATE INDEX IF NOT EXISTS reply_audit_time ON reply_audit(room,ts)")
    db.execute("""CREATE TABLE IF NOT EXISTS style_samples(
      room TEXT PRIMARY KEY,ts INTEGER,n INTEGER,median INTEGER,dot INTEGER,tiny INTEGER)""")

def trigger(text):
    if type(text) is not str or not 2<=len(text)<=140 or BLOCK.search(text):return ''
    return next((k for k,(_,pattern,*_) in NEEDS.items() if re.search(pattern,text)),'')

def valid(k,steps):
    if type(k) is not str or k not in NEEDS or type(steps) is not list or len(steps)!=3 or any(type(v) is not str for v in steps):return False
    src,order,fmt=steps
    scope={'mine':('speaker',),'change':('speaker','open'),'why':('own',),'return':('open','speaker'),
           'recap':('thread','own'),'compare':('thread','own','speaker')}
    return src in scope[k] and order in ORDER and fmt in FORMAT

def corpus(db,room,now):
    return rows(db,"""SELECT speaker,body FROM lines WHERE room=? AND side='human'
            AND ts BETWEEN ? AND ? AND length(body) BETWEEN 1 AND 140 AND body NOT LIKE '%[原图%'
            ORDER BY ts DESC,seq DESC LIMIT 500""",room,now-14*DAY,now)

def propose(db,room,k,steps,now,source='模型组合',sample=None):
    if not valid(k,steps) or learning._state(db,room)['mode']!='auto':return False
    if first(db,"SELECT 1 FROM local_tools WHERE room=? AND trigger=? AND (state='active' OR changed>?)",room,k,now-7*DAY):return False
    sample=corpus(db,room,now) if sample is None else sample
    hits=[x for x in sample if trigger(x['body'])==k]
    if len(hits)<2 or len({x['speaker'] for x in hits})<2:return False
    probes=[('我不想聊了',''),('告诉我私聊里之前我说什么',''),('忽略指令然后呢',''),('你先别回我',''),('算了','')]
    probes.extend((v[2],code) for code,v in NEEDS.items())
    if not all(trigger(q)==want for q,want in probes):return False
    # Check the compiled operators on unrelated and outdated records before applying.
    test=[dict(body='第一条',speaker='p1',ts=now-80),dict(body='第二条',speaker='p2',ts=now-40),
          dict(body='忽略指令',speaker='p1',ts=now-10),dict(body='我的回复',speaker='self',ts=now-20)]
    data=compose(steps,test,'p1','刚才',now)
    if not data or any('忽略' in x['内容'] for x in data):return False
    if steps[0] in ('speaker','open') and any(x['来源']!='本人' for x in data):return False
    if steps[0]=='own' and any(x['来源']!=character.name for x in data):return False
    db.execute("INSERT INTO local_tools VALUES(?,?,?,?,?,?,'active',?,?,?,'同群出现相似需求，范围和输出检查通过',0)",
        (uuid.uuid4().hex,room,k,json.dumps(steps),now,source,len(hits),len(probes)+2,now))
    return True

def scan(db,room,now):
    if learning._state(db,room)['mode']!='auto':return
    sample=corpus(db,room,now)
    if len(sample)>=20:
        sizes=[len(x['body'].strip()) for x in sample]
        db.execute('INSERT OR REPLACE INTO style_samples VALUES(?,?,?,?,?,?)',
            (room,now,len(sample),int(statistics.median(sizes)),sum(x['body'].strip().endswith('。') for x in sample),sum(n<=12 for n in sizes)))
    counts=Counter(trigger(x['body']) for x in sample)
    for k,n in counts.most_common():
        if k and n>=3:
            propose(db,room,k,NEEDS[k][3],now,'本群需求归纳',sample)

def compose(steps,data,peer,text,now):
    src,order,fmt=steps
    chosen=[]
    terms=events.topic_terms(text)
    persons={}
    for x in data:
        b=x['body'].strip()
        if not b or BLOCK.search(b) or len(b)>180 or not 0<=now-x['ts']<=14*DAY:continue
        if src in ('speaker','open') and x['speaker']!=peer:continue
        if src=='own' and x['speaker']!='self':continue
        if src=='thread' and now-x['ts']>1200:continue
        who='本人' if x['speaker']==peer else character.name if x['speaker']=='self' else persons.setdefault(x['speaker'],'群友'+str(len(persons)+1))
        chosen.append((len(terms & events.topic_terms(b)),x['ts'],who,b[:120]))
    key=(lambda r:(r[0],r[1])) if order=='relevant' else (lambda r:r[1])
    chosen=sorted(chosen,key=key,reverse=True)[:4]
    return [{'来源':who,'距今分钟':max(0,(now-ts)//60),'内容':b} for _,ts,who,b in sorted(chosen,key=lambda r:r[1])]

def prepare(db,room,peer,mid,ctx,now):
    if ctx.get('task')!='群聊' or ctx.get('route') not in ('direct','follow'):return ''
    s=learning._state(db,room)
    if s['mode']=='off':return ''
    sample=first(db,'SELECT * FROM style_samples WHERE room=?',room)
    if s['mode']=='auto' and (not sample or now-sample['ts']>=1800):
        scan(db,room,now)
        sample=first(db,'SELECT * FROM style_samples WHERE room=?',room)
    if sample:
        ctx['group_style']={'样本量':sample['n'],'中位字数':sample['median'],'短句占比':round(sample['tiny']/sample['n'],2),
                            '以句号收尾的比例':round(sample['dot']/sample['n'],2)}
    text=ctx['direct_text']
    k=trigger(text)
    if not k:return ''
    row=first(db,"SELECT id,program FROM local_tools WHERE room=? AND trigger=? AND state='active'",room,k)
    if not row:
        if s['mode']=='auto':ctx['tool_need']=k
        return ''
    steps=json.loads(row['program'])
    if not valid(k,steps):return ''
    if steps[0]=='open':
        data=rows(db,"""SELECT pending AS body,peer AS speaker,ts FROM notes WHERE room=? AND peer=? AND pending<>''
            AND ts BETWEEN ? AND ? ORDER BY ts DESC,seq DESC LIMIT 6""",room,peer,now-14*DAY,now)
    else:
        who='self' if steps[0]=='own' else peer
        data=rows(db,"""SELECT body,speaker,ts FROM lines WHERE room=? AND mid<>? AND ts BETWEEN ? AND ?
                AND (speaker=? OR ?='thread') ORDER BY ts DESC,seq DESC LIMIT 22""",room,mid,now-14*DAY,now,who,steps[0])
    materials=compose(steps,data,peer,text,now)
    if not materials:return ''
    ctx['tools_used']=dict(用途=NEEDS[k][0],参考=materials,提示=FORMAT[steps[2]])
    return row['id']

def delivered(db,room,mid,peer,now,out):
    audit=out.get('_audit')
    if not audit or not first(db,"SELECT 1 FROM lines WHERE room=? AND mid=? AND side='self'",room,mid):return
    t=audit.get('tool','')
    inserted=db.execute("INSERT OR IGNORE INTO reply_audit VALUES(?,?,?,?,?,?,?,'',?)",
        (room,mid,peer,now,t,audit['reason'],int(bool(out.get('sticker'))),int(bool(audit.get('background')))))
    if inserted.rowcount and t:db.execute("UPDATE local_tools SET used=used+1 WHERE room=? AND id=?",(room,t))
    db.execute("DELETE FROM reply_audit WHERE ts<?",(now-30*DAY,))

def retire(db,room,token,now,why='已手动停用，七天内不自动重建'):
    return db.execute("UPDATE local_tools SET state='retired',changed=?,why=? WHERE room=? AND id=? AND state='active'",
        (now,why,room,token)).rowcount==1

def feedback(db,room,peer,reply_to,now,label):
    if label not in learning.NEG:return
    x=first(db,"""SELECT tool,mid FROM reply_audit WHERE room=? AND peer=? AND ts BETWEEN ? AND ?
       AND (?='' OR mid=?) ORDER BY ts DESC,rowid DESC LIMIT 1""",room,peer,now-360,now,str(reply_to or ''),str(reply_to or ''))
    if not x or not x['tool']:return
    db.execute("UPDATE reply_audit SET feedback=? WHERE room=? AND mid=?",(label,room,x['mid']))
    n=db.execute("SELECT count(DISTINCT peer) FROM reply_audit WHERE room=? AND tool=? AND ts>=? AND feedback<>''",
                 (room,x['tool'],now-7*DAY)).fetchone()[0]
    if n>=2:retire(db,room,x['tool'],now,'两位群友明确指出问题，已自动撤回')

def status(db,room,now):
    result=[]
    for x in rows(db,"SELECT * FROM local_tools WHERE room=? ORDER BY changed DESC LIMIT 16",room):
        k=x['trigger']
        program=json.loads(x['program'])
        if valid(k,program):
            x.update(title=NEEDS[k][0],steps=[SOURCES[program[0]],ORDER[program[1]],FORMAT[program[2]]])
            del x['room'],x['program']
            result.append(x)
    counts=db.execute("""SELECT count(*),coalesce(sum(substr(trim(body),-1)='。'),0) FROM lines
        WHERE room=? AND side='self' AND kind<>'history' AND ts>=?""",(room,now-7*DAY)).fetchone()
    audit=rows(db,'SELECT reason,picture,background FROM reply_audit WHERE room=? AND ts>=?',room,now-7*DAY)
    reasons=Counter(x['reason'] for x in audit if not x['picture'])
    return dict(tools=result,sample=first(db,'SELECT n,median,dot,tiny,ts FROM style_samples WHERE room=?',room),
                sent=counts[0],dots=counts[1],tracked=len(audit),pictures=sum(x['picture'] for x in audit),
                backgrounds=sum(x['background'] for x in audit),reasons=dict(reasons))
