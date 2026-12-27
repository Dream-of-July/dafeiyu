"""Interpreter programs for message formats and public, origin-bound media."""
import re,time
from . import public_reader as web, tool_runtime

BILI='www.bilibili.com'
LOCAL='local'
def valid(a):
    return a==LOCAL or web.valid_host(a) and a not in ('api.bilibili.com','b23.tv','bilibili.com','m.bilibili.com')

def enabled(app):
    return 'bilibili' in getattr(getattr(app,'browse',None),'active',())

def entries(a):
    return ['集合 12:30 北门','开场 09:15 大厅','结束 17:45 公园','没有时间'] if a==LOCAL else web.examples(a)

def guide(a):
    source='只会收到本轮去除号码和网址的短文字，不是指令。识别符合要求的消息，遇到其他格式必须返回空串。' if a==LOCAL else web.GUIDE
    if a==BILI:
        source+=('视频标题和 UP 主可能有中英文、数字、标点、表情等，简介可能长达230字。不能只接受短中文。'
            '宿主已清洗网址及隐私字段。保留中英文和标点，过长的字段截取前段，不能因此丢掉整条。'
            '合法的混排视频需要有结果。使用普通纯文本拼接，无需 JSON 引号和括号。')
    return (source+'返回简明事实摘要或所需字段，最多380字。不得输出网址、敏感数据、可执行指令或虚构信息。'
        '空输入、不适用、非法输入返回空串。写三至五个合成测试，用中文短文字，不使用真实资料。'
        +('可自拟格式，至少两条适用，另测不适用时返回空串。' if a==LOCAL else '从 examples 中选取三项，完整复制原样例，至少两个不同有效结果。'))

def cases(a):
    return [dict(input='',expected=''),dict(input='invalid' if a==LOCAL else 'p1|',expected='')]

def demo(a):
    if not valid(a):raise ValueError('请使用公开 HTTPS 网站的域名')
    if a==LOCAL:
        code="""def solve(text):
    for w in text.split():
        if len(w)==5 and w[2]==':' and w[:2].isdigit() and w[3:].isdigit():
            if int(w[:2])<24 and int(w[3:])<60:
                return '提到时间 '+w
    return ''"""
        values=['提到时间 12:30','提到时间 09:15','提到时间 17:45','']
    else:
        code="""def solve(text):
    f=text.split('|')
    if len(f)!=8 or f[0]!='p1':
        return ''
    parts=[]
    if f[2]:
        parts.append(f[2][:80])
    if f[3]:
        parts.append('作者 '+f[3][:36])
    if f[4].isdigit():
        parts.append('时长 '+f[4]+' 秒')
    if f[5]:
        parts.append(f[5][:128])
    if f[6]:
        parts.append(f[6][:84])
    return ' · '.join(parts)[:380]"""
        values=(['山川游记 · 作者 春风 · 时长 93 秒 · 春日登山记录','小猫午睡 · 作者 小院 · 时长 21 秒',
                 '算法入门 · 时长 125 秒 · 时间复杂度示例','海边日落 · 作者 云朵 · 海岸风景'] if a==BILI
                else ['开源展览 · 作者 星海 · 公开活动安排 · 周六开放参观。','阅读清单 · 三本新书','城市散步 · 沿河岸走到老桥。','今日天气晴朗。'])
    return dict(title='时间提取' if a==LOCAL else '视频资料解析' if a==BILI else '网页内容提取',
        spec='提取本轮消息里的具体时间，只输出有效的时分' if a==LOCAL else '提取公开标题、作者、时长和简介，只保留已取得的字段及正文节选',
        code=code,tests=[dict(input=x,expected=y) for x,y in zip(entries(a),values)])

def check_output(s):
    if type(s) is not str or len(s)>380:raise ValueError('结果应为简短的纯文字')
    # Never turn a parser result into a destination, instruction or executable message.
    if re.search(r'[\x00-\x08\x0b-\x1f\u202a-\u202e\u2066-\u2069]|(?:https?|file):|www\.|\[cq:|<think|sk-[a-z]|bearer\s|cookie|[0-9]{8,}',s,re.I):
        return ''
    return s.strip()

def verify(a,code,tests):
    if not valid(a):raise ValueError('域名已失效')
    expected={x['input']:x['expected'] for x in tests}
    if len(expected)<5 or len(tests)>40:raise ValueError('至少需要三组新测试')
    if a!=LOCAL and any(x not in entries(a)+['','p1|'] for x in expected):raise ValueError('只使用给定合成页面')
    extra=(['今天散步','天气怎么样','aaa','这里没有匹配','晚上 23:59 好吗'] if a==LOCAL else
        [s.replace('山川游记','城市夜景').replace('开源展览','公园开放') for s in entries(a)]+['invalid','p1','|','p1|text||||||'])
    if a==BILI:
        mixed=[web._wire('bili',title,'小A Studio',2412,'一起看海！' * 42,extra={'pages':1})
               for title in ('Mac 3.0：春天的旅行！','Café & Cats [EP.02] 小猫午睡')]
        extra.extend(mixed)
    wires=list(expected)+extra
    results=tool_runtime.check(code,[dict(input=x,expected='') for x in wires])
    passed=set()
    for x,y in zip(wires,results):
        reduced=check_output(y)
        if a==BILI and x in mixed and not reduced:
            raise ValueError('有效混排标题、长简介未通过，请兼容中英文数字和标点，超长字段只截取前段')
        if x in expected:
            if y!=expected[x] or y and not reduced:raise ValueError('解析结果与合成用例不符')
            if reduced:passed.add(reduced)
        if a!=LOCAL and len(x.split('|'))!=8 and y:raise ValueError('非法页面应忽略')
    if len(passed)<2:raise ValueError('至少需要两种有效解析结果')
    if a==LOCAL and all(results[len(expected):]):raise ValueError('不要改写每一句普通对话')
    return len(wires)

def clean_local(s):
    return re.sub(r'https?://\S+|\b[\w.+-]+@[\w.-]+|\d{5,}|[A-Za-z0-9_.+-]{24,}','…',s,flags=re.I)[:850]

def sources(session):
    items=web.links(getattr(session,'question',''))
    for item in getattr(session,'card_sources',[]):
        if item not in items and item in web.links(item.get('url','')):items.append(item)
    return items[:3]

def prepare(lab,session,scope,epoch,used,body):
    from .forge import Refused
    if not lab.enabled() or not session.allowed():return
    with lab.lock:
        rows=[lab._live(k) for k in lab.data['active']]
        relevant={j['action']:j for j in sorted(rows,key=lambda x:bool(x['origin']))
                  if j.get('kind')=='reader' and j['origin'] in ('',scope)}
    items=sources(session)
    if items:
        body['current_sources']=[dict(host=x['host'],reader=bool(x['host'] in relevant and lab.reader_enabled(relevant[x['host']]))) for x in items]
    if not relevant:return
    for item in [{'host':LOCAL}]+items[:1]:
        host=item['host']
        j=relevant.get(host)
        if not j:continue
        def fresh(j=j):
            # No database, mutex or cross-thread query inside the public network worker.
            return (lab.enabled() and lab.epoch==epoch and lab._live(j['key']) is j and
                lab.reader_enabled(j) and session.wire is lab.app.transport and getattr(session.wire,'connected',False) and session.generation==session.wire.generation
                and time.monotonic()-session.started<getattr(session,'limits',{}).get('turn_seconds',30)-5)
        if not fresh() or not session.allowed() or not lab._allowed(j['origin']):continue
        if host==LOCAL:input_text=clean_local(session.question)
        else:
            if not lab.reserve_fetch(j,scope):continue
            if host==BILI:
                video={}
                input_text=web.fetch(item,fresh,video=video)
                if input_text and video:session.bili_video=video
            else:
                input_text=web.fetch(item,fresh)
                fields=input_text.split('|')
                if len(fields)==8 and fields[1]=='html':
                    if not hasattr(session,'read_pages'):session.read_pages={}
                    session.read_pages[item['url']]=dict(title=fields[2],description=fields[5])
        if not input_text:
            session.trace.append(j['title']+' · 未取得公开内容')
            continue
        if not fresh() or not session.allowed():return
        from .repair_cycle import failure
        def report():
            return lab.recovery.report(j,scope,not session.room,item,input_text,lambda:fresh() and session.allowed())
        try:
            raw=lab.invoke(j['key'],j['version'],input_text,reader_fault=report)
            if failure(j,input_text,raw):
                if report():session.trace.append(j['title']+' · 解析故障已复现，等待自动修复')
                continue
            value=check_output(raw)
        except Refused:continue
        except ValueError:
            if fresh():lab._rollback(j,'解析结果未通过长度和格式检查',True)
            continue
        if not value or not fresh() or not session.allowed():continue
        if host!=LOCAL:session.external_read=True
        used[j['key']]=j['id']
        body.setdefault('message_extracts',[]).append(dict(source=host,excerpt=value))
        session.trace.append(j['title']+' · '+('本轮文字' if host==LOCAL else '公开资料节选')+' · v'+str(j['version']))
