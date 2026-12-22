"""Reader failure recovery. Only the host sees the original public material.
An isolated reader has no socket. Its replacement must solve the failed input
and regressions before the active revision can be changed.
"""
import hashlib,json,os,re,time,unicodedata
from . import emoji_library,reading,tool_runtime,public_reader as web

TTL=48*3600
LIVE=('waiting','queued','building','testing')
FIELDS=('title','version','replacement','reason','status','note','at','checks','replayed')
class Later(Exception):pass

def valid_record(r):
    """Validate private linkage as well as the small set displayed by the workbench."""
    return (type(r) is dict and
        all(type(r.get(k)) is str for k in ('title','reason','status','note','task','source','key','scope','base','proof'))
        and all(type(r.get(k)) is int and r[k]>=0 for k in ('at','version','replacement','checks','attempts'))
        and type(r.get('retry_at',0)) is int and type(r.get('replayed')) is bool and type(r.get('private')) is bool
        and r['status'] in LIVE+('fixed','permission','failed','stopped') and bool(r['source'] and r['key'])
        and bool(re.fullmatch('[0-9a-f]{64}',r['proof'])) and bool(re.fullmatch('[0-9a-f]{64}',r['scope'])))

def valid_wire(host,wire):
    if not isinstance(wire,str) or len(wire)>1024 or not reading.valid(host):return False
    pieces=wire.split('|')
    if len(pieces)!=8 or pieces[0]!='p1':return False
    if pieces[4] and (not re.fullmatch('[1-9][0-9]{0,5}',pieces[4]) or int(pieces[4])>604800):return False
    if host==reading.BILI:return pieces[1]=='bili' and bool(pieces[2].strip())
    return host!=reading.LOCAL and pieces[1] in ('html','json','text') and any(pieces[i].strip() for i in (2,5,6,7))

def _flat(value):
    return re.sub(r'\s+', '', unicodedata.normalize('NFKC',value).casefold())

_TIME=re.compile(r'(?<![\d:.])(?:(?P<h>[0-9]{1,3}):)?(?P<m>[0-9]{1,5}):(?P<s>[0-9]{2})(?![\d:])'
    r'|(?<![\d:.])(?=[0-9]{1,6}\s*(?:小时|[分秒时]|s(?:ec(?:onds?)?)?\b))'
    r'(?:(?P<hr>[0-9]{1,3})\s*(?:小时|时)\s*)?(?:(?P<min>[0-9]{1,5})\s*分(?:钟)?\s*)?'
    r'(?:(?P<sec>[0-9]{1,6})\s*(?:秒|s(?:ec(?:onds?)?)?\b))?',re.I)

def _duration(value,seconds):
    text=unicodedata.normalize('NFKC',value)
    # Prefer explicit duration labels to timestamps that happen to be in a title.
    labeled=re.findall(r'(?:时长|duration)\s*[:=]?\s*([0-9][^|·,，;；]{0,32})',text,re.I)
    if labeled:
        return all(_time_field(v,seconds) for v in labeled)
    return _time_field(text,seconds)

def _time_field(text,seconds):
    matches=[]
    for m in _TIME.finditer(text):
        if m['s']:
            if int(m['s'])>=60 or m['h'] and int(m['m'])>=60:return False
            matches.append(int(m['h'] or 0)*3600+int(m['m'])*60+int(m['s']))
        else:matches.append(int(m['hr'] or 0)*3600+int(m['min'] or 0)*60+int(m['sec'] or 0))
    if matches:return all(n==int(seconds) for n in matches)
    return bool(re.search(r'(?<![\d.:])'+seconds+r'(?![\d.:分时])',text))

def failure(j,wire,value):
    """Do not reinterpret unrelated text, unavailable sources or privacy redactions as bugs."""
    a=j['action']
    if not valid_wire(a,wire):return ''
    if value is None:return '解析程序运行异常'
    if len(value)>380:return '结果超过长度限制'
    if not value.strip():return '已取得有效资料，解析结果为空'
    if not reading.check_output(value):return ''
    _,_,title,author,duration,summary,body,extra=wire.split('|')
    goal=_flat(j['spec'])
    result=_flat(value)
    matched=False
    timing=value
    for field,terms,n,label in ((title,('标题','原题','题目'),12,'标题'),(author,('作者','up主'),12,'作者'),
                               (summary,('简介','描述'),8,'简介'),(body,('正文',),8,'正文')):
        if not field:continue
        # A timestamp in a title, byline or excerpt must not count as the duration.
        timing=re.sub(r'(?<!\d)'+re.escape(field)+r'(?!\d)',' ',timing)
        present=_flat(field)[:n] in result
        requested=any(t in goal and not any(skip+t in goal for skip in ('不含','不要','忽略','不保留','省略')) for t in terms)
        if requested and not present and not (label in ('简介','正文') and '提炼' in goal):
            return '未保留原资料'+label
        matched=matched or present
    if duration:
        timed=_duration(timing,duration)
        if ('时长' in goal or '秒' in goal) and not timed:return '时长与原资料不符'
        matched=matched or timed
    for item in extra.split(';'):
        _,sep,v=item.partition('=')
        if sep and v and _flat(v) in result:matched=True
    if not matched:return '解析结果未保留可核对的原始字段'
    return ''

def diagnose(j,wire,guard=lambda:True):
    """Differential replay, with one synthetic field substitution at a time."""
    fields=wire.split('|')
    trial=[wire]
    labels=[]
    for i,name in ((2,'标题'),(3,'作者'),(4,'时长'),(5,'简介'),(6,'正文'),(7,'补充项')):
        if not fields[i]:continue
        for v,tag in (('测试' if i!=4 else '12','内容'), (fields[i][:30],'长度')):
            if i==4 and tag=='长度' or v==fields[i]:continue
            p=fields.copy();p[i]=v
            trial.append('|'.join(p));labels.append(name+tag)
    try:out=tool_runtime.check(j['code'],[dict(input=t,expected='') for t in trial])
    except tool_runtime.RuntimeFault:
        # Only confirm the original once. A failed differential batch must not
        # fan out into a dozen serial processes on the incoming QQ path.
        if not guard():return ''
        try:out=[tool_runtime.run(j['code'],wire)]
        except tool_runtime.RuntimeFault:out=[None]
    issue=failure(j,wire,out[0])
    if not issue:return ''
    signals=[tag for x,v,tag in zip(trial[1:],out[1:],labels) if v and not failure(j,x,v)]
    if len(fields[5])>60:signals.append('较长简介')
    if re.search('[a-zA-Z0-9]',fields[2]+fields[3]):signals.append('中英文或数字混排')
    return issue+('。排查线索：'+'、'.join(signals[:4]) if signals else '。已在相同输入上复现')

def digest(value):
    return hashlib.sha256(value.encode('utf8')).hexdigest()

def _proof(case):
    # Bind the optional video ID and the expiry as well as the normalized wire.
    return digest(json.dumps(case,sort_keys=True,ensure_ascii=True,separators=(',',':')))

def _usable(case,now):
    return (type(case) is dict and set(case)<=set(('wire','expires','video'))
        and type(case.get('expires')) is int and now<case['expires']<=now+TTL
        and type(case.get('wire')) is str and 0<len(case['wire'])<=1024
        and ('video' not in case or type(case['video']) is str and bool(web._BV.fullmatch(case['video']))))

class Recovery:
    def __init__(self,lab):
        self.lab=lab
        self.path=lab.path.with_suffix('.replay')
        self.cases={}
        self.next_cleanup=0
        self.pending_cleanup=False
        if os.path.lexists(self.path):
            try:
                items=emoji_library._load(self.path)
                now=time.time()
                self.cases={k:v for k,v in items.items() if _usable(v,now)}
                self.pending_cleanup=len(self.cases)!=len(items)
            except (OSError,ValueError,AttributeError,TypeError):pass

    @property
    def rows(self):return self.lab.data.get('incidents',[])
    def write(self):
        emoji_library._write(self.path,json.dumps(self.cases,ensure_ascii=False,allow_nan=False).encode())
        self.pending_cleanup=False
    def find(self,j):
        return next((r for r in self.rows if r.get('task')==j['id'] and r['source']==j.get('incident')
                     and r['key']==j['key'] and r['replacement']==j['version']),None)

    def _released(self,r,task):
        if not task or self.find(task) is not r or task['status']!='live':
            return 'stopped','复验版本已撤回或已被替换'
        if self.lab.data.get('candidates',{}).get(r['key'])==r['task']:
            return 'permission','原资料已复验，等待新版授权'
        if self.lab._live(task['key']) is not task:
            return 'stopped','复验版本已被替换'
        if self.lab.reader_enabled(task):
            return ('fixed',r['note'] if r['status']=='fixed' else '复验通过，新版已授权')
        if r['status']=='fixed':return 'stopped','复验版本的授权已撤销'
        return 'permission','原资料已复验，等待新版授权'

    def sync(self):
        """Mirror job changes in the same journal write. Never call lab._save here."""
        changed=False
        for r in self.rows:
            if not valid_record(r):continue
            task=self.lab._get(r['task']) if r['task'] else None
            if r['status'] in ('fixed','permission'):
                status,note=self._released(r,task)
                if (r['status'],r['note'])!=(status,note):
                    r.update(status=status,note=note)
                    changed=True
                continue
            if r['status'] not in LIVE or not r['task']:continue
            if not task or self.find(task) is not r:
                self.end(r,'stopped','修复任务或版本已变化，停止发布')
            elif task['status'] in LIVE:continue
            elif (task['status']=='failed' or task['status']=='stopped' and task['note'].startswith('服务重启')) and r['attempts']<2:
                delay=300 if task['status']=='failed' else 0
                r.update(task='',status='waiting',retry_at=int(time.time())+delay,checks=0,replayed=False,
                         note='本轮修复未通过，五分钟后按额度重试' if delay else '服务已重启，等待重新复验')
            else:
                self.end(r,'failed' if task['status'] in ('blocked','failed') else 'stopped',task['note'])
            changed=True
        return changed

    def state(self):
        out=[]
        for r in self.rows:
            if not valid_record(r):continue
            item={k:r[k] for k in FIELDS}
            task=self.lab._get(r['task'])
            if item['status'] in ('permission','fixed'):
                item['status'],item['note']=self._released(r,task)
            elif item['status'] in LIVE:
                if not self._evidence(r):
                    item.update(status='stopped',note='原始复验资料过期或不可用')
                elif task and self.find(task) is r and task['status'] in LIVE:
                    item.update(status=task['status'],note=task['note'])
            out.append(item)
        return out

    def end(self,r,status,note):
        r.update(status=status,note=note)
        if self.cases.pop(r['source'],None) is not None:
            try:self.write()
            except (OSError,ValueError):self.pending_cleanup=True

    def cancel(self,room=None,private=False):
        lab=self.lab
        for r in self.rows:
            if r['status'] not in LIVE:continue
            if room and r['scope']!=lab._scope(room,''):continue
            if private and not r['private']:continue
            self.end(r,'stopped','设置或授权已变更，已取消修复')
            task=lab._get(r['task'])
            if task and task['status'] in LIVE:
                from .forge import note
                note(task,'stopped',r['note'])

    def _evidence(self,r):
        case=self.cases.get(r['source'])
        if _usable(case,time.time()) and case['expires']==r['at']+TTL and _proof(case)==r['proof']:
            return case
        return None

    def current(self,j):
        r=self.find(j)
        if not r or r['status'] not in LIVE or j['status'] not in LIVE or j['prior']!=r['base']:return False
        old=self.lab._get(r['source'])
        return (bool(old) and j['repair']==old['id'] and j['kind']==old['kind']=='reader'
            and all(j[k]==old[k] for k in ('origin','action','spec')) and self.active(r))

    def active(self,r):
        lab=self.lab
        case=self._evidence(r)
        if r['status'] not in LIVE or not case or r['key'] in lab.data.get('candidates',{}):return False
        live=lab._live(r['key'])
        if (live['id'] if live else '')!=r['base']:return False
        old=lab._get(r['source'])
        if (not old or old.get('kind')!='reader' or old['status']!='rolled_back' or old['version']!=r['version']
            or old['key']!=r['key'] or old['origin'] not in ('',r['scope']) or not lab.reader_enabled(old)
            or not valid_wire(old['action'],case['wire']) or 'video' in case and old['action']!=reading.BILI):return False
        if r['private']:
            inbox=getattr(lab.app,'inbox',None)
            return bool(inbox and inbox._accepting and any(lab._scope(None,u)==r['scope'] and lab.app.private_allowed(u) for u in inbox.contacts))
        return any(lab._scope(g,'')==r['scope'] and lab.app.live_allowed(g) for g in lab.app.rooms)

    def report(self,j,scope,private,item,wire,guard):
        lab=self.lab
        if not guard() or not valid_wire(j['action'],wire):return False
        reason=diagnose(j,wire,guard)
        if not reason or not guard():return False
        with lab.lock:
            if (not guard() or not lab.enabled() or lab._live(j['key']) is not j or
                not lab.reader_enabled(j) or any(r['source']==j['id'] for r in self.rows)):return False
            now=int(time.time())
            # The exact normalized response is stored separately, owner-only, with a short TTL.
            # Never persist a user's message, tracking query or arbitrary web address.
            value=dict(wire=wire,expires=now+TTL)
            u=item.get('url','')
            if j['action']==reading.BILI and u.startswith(web._VIDEO) and web._BV.fullmatch(u[len(web._VIDEO):]):
                value['video']=u[len(web._VIDEO):]
            rows=lab.data.setdefault('incidents',[])
            if sum(r['status'] in LIVE for r in rows)>=8:return False
            self.cases[j['id']]=value
            try:self.write()
            except (OSError,ValueError):
                self.cases.pop(j['id'],None)
                return False
            base=lab._get(j['prior'])
            r=dict(source=j['id'],version=j['version'],key=j['key'],scope=scope,private=private,
                   title=j['title'],at=now,attempts=0,reason=reason,status='waiting',task='',replacement=0,
                   note='已隔离，等待空闲或开发额度',checks=0,replayed=False,proof=_proof(value),
                   base=base['id'] if base and base['status']=='superseded' else '')
            rows.insert(0,r)
            rows[:]=[v for i,v in enumerate(rows) if i<10 or v['status'] in LIVE]
            lab._rollback(j,reason,False)
            return True

    def service(self):
        """Run under the forge lock. Normal budgets and original scope remain authoritative."""
        from .forge import Refused,note
        lab=self.lab
        now=int(time.time())
        if self.sync():lab._save()
        if now>=self.next_cleanup:
            self.next_cleanup=now+120
            active={r['source'] for r in self.rows if r['status'] in LIVE}
            keep={k:v for k,v in self.cases.items() if k in active and _usable(v,now)}
            if len(keep)!=len(self.cases) or getattr(self,'pending_cleanup',False):
                self.cases=keep
                try:self.write()
                except (OSError,ValueError):self.pending_cleanup=True
        for r in self.rows:
            if r['status'] not in LIVE:continue
            task=lab._get(r['task'])
            if not self.active(r):
                self.end(r,'stopped','原始复验资料过期或授权、版本发生变化，停止发布')
                if task and self.find(task) is r and task['status'] in LIVE:note(task,'stopped',r['note'])
                lab._save()
                continue
            if task or now<r.get('retry_at',0):continue
            if lab._used()>=lab.data['limit'] or not lab.enabled():continue
            old=lab._get(r['source'])
            try:
                ident=lab.request(old['key'],old['title'],old['spec'],old['examples'],old['origin'],
                    repair=old,kind='reader',action=old['action'])
            except Refused:continue
            job=lab._get(ident)
            note(job,'queued','已自动复现故障，等待编写和原资料复验')
            lab._save()
            return

    def replay(self,j,code):
        """No publication with missing evidence, a stale scope or an unrelated output."""
        from .forge import Refused
        if not j.get('incident'):return 0
        lab=self.lab
        r=self.find(j)
        def current():
            return bool(r and self.current(j) and lab._guard(j))
        if not current():raise Refused('修复范围已变化')
        original=self._evidence(r)
        if not original:raise Refused('原始复验资料不可用，未发布')
        def run(wire):
            if not current():raise Refused('复验权限已变化')
            value=tool_runtime.run(code,wire)
            issue=failure(j,wire,value)
            if issue or not reading.check_output(value):
                raise Refused('原资料复验失败，'+(issue or '未返回可用结果'))
        # Preserve known-good synthetic scenarios even when the repair supplies
        # new tests. Do not freeze the failed reader's exact formatting.
        old=lab._get(r['source'])
        tests=[t for t in old['tests'] if t['expected'] and valid_wire(old['action'],t['input'])]
        if tests:
            outputs=tool_runtime.check(code,tests)
            if len(outputs)!=len(tests) or any(not reading.check_output(v) or failure(j,t['input'],v)
                                              for t,v in zip(tests,outputs)):
                raise Refused('旧版合成用例复验未通过')
        run(original['wire'])
        count=1
        if 'video' in original:
            bv=original['video']
            if not web._BV.fullmatch(bv):raise Refused('视频标识发生变化')
            fresh=web.fetch(dict(host=reading.BILI,url=web._VIDEO+bv),current)
            if not current():raise Refused('复验权限已变化')
            if not valid_wire(reading.BILI,fresh):raise Later()
            run(fresh)
            count+=1
        with lab.lock:
            if not current():raise Refused('修复期间范围已变化')
            r.update(checks=count,replayed=True)
        return count+len(tests)

    def publish(self,j):
        r=self.find(j)
        if not r:return
        pending=self.lab.data.get('candidates',{}).get(j['key'])==j['id'] or not self.lab.reader_enabled(j)
        msg='原输入和同一视频重新获取的资料均通过' if r['checks']==2 else '原始公开资料复验通过'
        self.end(r,'permission' if pending else 'fixed',msg+('，等待新版授权' if pending else '，已自动上线'))
