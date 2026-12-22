"""User-authorized SDK programs. Untrusted code composes envelopes, not transports.
The host resolves ephemeral subjects, compiles declarations and reduces replies.
"""
import hashlib,json,re
from . import driver_runtime as dr,tool_runtime,qq_policy as policy
from .sdk_shapes import OPEN_PARAMS,SHAPES,SPEC_DIGEST

snow=dr.snow
check=dr.check
# Do not expose credentials, arbitrary device/file access, alternate message delivery,
# destructive administration or relationship changes via the capability broker.
SYSTEM=re.compile(r'clientkey|rkey|credential|cookie|csrf|token|login|packet|quick_operation|decrypt|cache|stream|device|restart|bot_exit|upload|download|file_url|share_link|image$|^get_(?:file|record)$|flash|avatar|portrait|^\.')
DEDICATED=re.compile(r'^(?:comment|reply|do_group_album_comment|trans_group_file)|private|friend_msg_history|forward|^_?send(?!_group_sign$)|^share_|^_?del|^set_(?:friend|doubt|group_(?:kick|ban|admin|whole|anonymous|robot|member|new_member|leave|add|card|special_title|invite))|^mark_msg_as_read|^_mark_all|input_status|button|^group_poke|^friend_poke|^set_(?:msg_emoji_like|group_reaction)|^move_group_file')
DANGER=re.compile(r'cookie|clientkey|csrf|password|auth|secret|token|url|header|path|base64|signature|cmd|proxy|shell|credential|rkey|hash|avatar|^file$|^phone|^operation|^context$|^flag$|^data$|^image|^media$|^message$|^address$|^hosts?$',re.I)
ID=re.compile(r'(^|_)(?:ids?|uid|uin|user|qq|contact|peer|target|sender|receiver|account|group|member|bot|owner)(?:_|$)|(?:Id|ID|Uin|Uid)$')
FIELDS={'group_id':'$group','user_id':'$actor','message_id':'$message','target_uin':'$actor','uin':'$actor'}
IDENT=re.compile(r'[a-zA-Z][a-zA-Z0-9_]{0,47}')
SHORT=re.compile(r'[\u3400-\u9fffA-Za-z0-9 _.,，。！?？+-]{1,64}')
KEYWORD=re.compile(r'^_?(?:(?:nc_)?get|fetch|list|search|can|check|translate|ocr)_')
REF=re.compile(r'@([01])\.([a-zA-Z0-9_.]{1,96})')
HIDDEN=re.compile(r'(?i)cookie|token|pass|hash|key|secret|auth|credential|signature|url|path|base64|phone|imei|uin|(?:^|_)id$')
POLICY='sdk-program-v1'
def digest(value):
    return hashlib.sha256(json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(',',':')).encode()).hexdigest()

def shape(a):
    return SHAPES.get(a) or dr.shape(a)

def write(a):return not KEYWORD.match(a)

def reason(a):
    if type(a) is not str or a not in snow.ACTIONS:return '接口不在当前 SDK 中。'
    if policy.tier(a)==policy.SEALED or SYSTEM.search(a):return '账号凭据、底层数据包、设备与本机资源由宿主管理。'
    if DEDICATED.search(a):return '保留原有消息出口、联系人与群管保护，不能通过新程序绕开。'
    if re.search('未实现|占位|兼容 mock',snow.ACTIONS[a][0]):return '当前服务端没有实际实现。'
    if any(DANGER.search(k) for k in shape(a)[0] if not k.endswith('?')):
        return '必填项需要专用资源通道，不能把本机路径、密钥或网址交给接口。'
    return ''

def _strict(pairs):
    check(len(pairs)==len(dict(pairs)),'请求中出现重复字段')
    return dict(pairs)

def _group(a):
    return 'group_id' in {x.rstrip('?') for x in shape(a)[0]} or a in OPEN_PARAMS and '_group_' in a

def _path(v):
    parts=v.split('.')
    check(1<=len(parts)<=6 and all(IDENT.fullmatch(x) or re.fullmatch('[0-9]',x) for x in parts),'字段路径无效')
    check(not any(HIDDEN.search(x) for x in parts[:-1]),'上游字段需要另行授权')
    return parts

def _node(v,k,typ,level,steps,action):
    check(level<=3 and IDENT.fullmatch(k) and not DANGER.search(k),'参数名、嵌套层数或资源类型不允许')
    if k in FIELDS:
        check(v==FIELDS[k] and level==0,'互动对象须由当前消息提供')
        return
    if type(v) is str and (m:=REF.fullmatch(v)):
        idx=int(m[1])
        check(idx<len(steps) and not write(action) and _group(action) and _group(steps[idx]['action']),'关联资源只能来自同群的前置只读结果')
        tail=_path(m[2])[-1]
        check(k.endswith('_id') and not ID.search(k[:-3]) and not HIDDEN.search(k[:-3])
              and tail in ('id',k) and k[:-3] in steps[idx]['action'].split('_'),'资源类型与来源不符')
        return
    if k=='group_class' and type(v) is int and 0<=v<=9999 and level==0 and action not in OPEN_PARAMS:return
    check(not ID.search(k) and not HIDDEN.search(k),'不能指定外部对象，须改用本轮绑定或已核准的资源引用')
    if type(v) is dict:
        check(len(v)<=8 and ('Json' in typ or 'Object' in typ or typ not in ('string','number','boolean')),'复合参数无效')
        for name,item in v.items():_node(item,name,'JsonValue',level+1,steps,action)
    elif type(v) is list:
        check(len(v)<=6 and ('Json' in typ or '[' in typ or 'Array' in typ),'数组参数无效')
        for item in v:_node(item,k,'JsonValue',level+1,steps,action)
    elif type(v) is int:
        check(0<=v<=9999 and (not re.search('count|size|limit|num',k,re.I) or 1<=v<=50) and typ not in ('string','boolean'),'数值参数不适用')
    elif type(v) is bool:check(typ not in ('number','string','ActionStringInput','ActionNumberInput'),'开关字段类型不匹配')
    else:
        check(type(v) is str and SHORT.fullmatch(v) and not re.search(r'\d{5,}',v) and typ not in ('number','boolean','ActionNumberInput'),'只允许非敏感短常量')
        opts=re.findall("'([^']+)'",typ)
        check(not opts or v in opts,'枚举值无效')

def compile_plan(a,raw):
    check(not reason(a),reason(a))
    if type(raw) is str:
        try:plan=json.loads(raw,object_pairs_hook=_strict)
        except (ValueError,RecursionError):raise ValueError('plan 须为无重复字段的 JSON 对象') from None
    else:plan=raw
    check(type(plan) is dict and set(plan) in ({'params','pick'},{'params','pick','before'}),'需声明 params、pick 和可选的 before')
    earlier=plan.get('before',[])
    check(type(earlier) is list and len(earlier)<=2,'前置请求最多两步')
    steps=[]
    for i,step in enumerate(earlier+[dict(action=a,params=plan['params'])]):
        check(type(step) is dict and set(step)=={'action','params'},'每步需要 action 和 params')
        method=step['action']
        check(not reason(method) and (i==len(earlier) or policy.tier(method)==policy.FREE and not write(method)),'前置步骤限可授权的只读请求')
        params=step['params']
        shape_in=shape(method)[0]
        fields={k.rstrip('?'):v for k,v in shape_in.items()}
        check(type(params) is dict and len(params)<=14,'请求字段过多')
        check(all(k in params for k in shape_in if not k.endswith('?')),'缺少文档必填项')
        check(not _group(method) or params.get('group_id')=='$group','缺少本群绑定')
        for k,v in params.items():
            check(k in fields or method in OPEN_PARAMS,'出现 SDK 未声明的参数')
            _node(v,k,fields.get(k,'JsonValue'),0,steps,method)
        if write(method):
            check(not any(k in params for k in ('user_id','uin','target_uin')),'对他人账号的变更须使用专门流程')
            check(method not in OPEN_PARAMS or params=={'group_id':'$group'},'不接受对象不明确的写操作')
            check(bool(params),'写操作缺少明确参数')
        steps.append(step)
    pick=plan['pick']
    check(type(pick) is list and 1<=len(pick)<=4 and all(type(v) is str for v in pick) and len(set(pick))==len(pick),'请指定一到四项回执指标')
    if write(a):check(pick==['ack'],'写入只读取成功回执')
    else:
        for path in pick:
            mode,sep,key=path.partition(':')
            check(sep and mode in ('len','size','num','flag','has'),'指标使用 len/size/num/flag/has 加冒号和字段')
            parts=_path(key)
            check(not any(HIDDEN.search(x) for x in parts) and (mode!='num' or not ID.search(parts[-1])),'不读取标识、口令或原文')
    return plan

def chain(a,p):
    return p.get('before',[])+[dict(action=a,params=p['params'])]

def message_bound(a,p):
    return any('message_id' in t['params'] for t in chain(a,p))

def _value(obj,path):
    if path=='root':return obj
    for x in _path(path):
        if type(obj) is list and x.isdigit() and int(x)<len(obj):obj=obj[int(x)]
        elif type(obj) is dict and x in obj:obj=obj[x]
        else:raise ValueError('回执缺少字段')
    return obj

def parameters(t,room,user,mid,prior):
    def fill(v):
        if type(v) is dict:return {k:fill(x) for k,x in v.items()}
        if type(v) is list:return [fill(x) for x in v]
        if type(v) is str:
            if v in FIELDS.values():
                num={'$group':room,'$actor':user,'$message':mid}[v]
                check(re.fullmatch(r'-?[1-9][0-9]{0,15}',str(num)),'本轮对象无效')
                return int(num)
            if (m:=REF.fullmatch(v)):
                value=_value(prior[int(m[1])],m[2])
                check(type(value) is str and re.fullmatch('[A-Za-z0-9_-]{1,96}',value),'无适用资源')
                return value
        return v
    return fill(t['params'])

def project(a,plan,data):
    if write(a):return 'data|1'
    fields=[]
    for expr in plan['pick']:
        mode,path=expr.split(':',1)
        try:x=_value(data,path)
        except ValueError:
            if mode!='has':raise
            x=None
        if mode=='has':value=int(x is not None)
        elif mode=='len' and type(x) in (list,dict):value=len(x)
        elif mode=='size' and type(x) is str:value=len(x)
        elif mode=='flag' and type(x) is bool:value=int(x)
        elif mode=='num' and type(x) is int:value=x
        else:raise ValueError('回执类型不符')
        check(0<=value<=9999,'回执超出计数范围')
        fields.append(str(value))
    return 'data|'+'|'.join(fields)

def dispatch(read,a,plan,room,uid,mid,guard):
    plan=compile_plan(a,plan)
    prior=[]
    for t in chain(a,plan):
        check(guard(),'授权已撤销')
        values=parameters(t,room,uid,mid,prior)
        if t['action'] in policy.FREE_WRITES and policy.tier(t['action'])==policy.FREE:
            # Optional targets (e.g. target_uin) still belong to this turn.
            verdict,detail=policy.decide_call(t['action'],values,dict(room=room,peer=uid,message=mid),None)
            check(verdict=='run' and detail['route']=='direct','请求超出本轮互动范围')
            values=detail['params']
        value=read(t['action'],room,values,guard,extension=True)
        if type(value) is dict:
            for k in FIELDS.keys() & values.keys() & value.keys():
                check(str(value[k])==str(values[k]),'响应目标不符')
        prior.append(value)
    return prior[-1]

def fingerprint(row,rooms):
    plan=compile_plan(row['action'],row['plan'])
    sdk=[(t['action'],snow.ACTIONS[t['action']],shape(t['action']),t['action'] in OPEN_PARAMS) for t in chain(row['action'],plan)]
    # A legacy, ten-minute approval must never turn into standing permission.
    return digest((POLICY,'standing',snow.VERSION,SPEC_DIGEST,sdk,row['code'],plan,row['id'],row['origin'],sorted(rooms)))

def notice(row):
    a,p=row['action'],row['plan']
    calls=['第 '+str(i)+' 步 '+t['action']+' '+snow.ACTIONS[t['action']][0]+' '+json.dumps(t['params'],ensure_ascii=False) for i,t in enumerate(chain(a,p),1)]
    return '。'.join(calls)+'。'+('将改变 QQ 状态。' if write(a) else '只读。')+(
      policy.describe(a)['note'])+(
      '含 SDK 未细分参数的开放对象，字段由程序提出，尚未实测。' if any(t['action'] in OPEN_PARAMS for t in chain(a,p)) else '')+(
      '只保留 '+'、'.join(p['pick'])+'。$group 指本群，$actor 指当前互动者，$message 指本条消息。')

GUIDE="""编写 Python 子集函数 solve(text)，负责定义新的底层请求、返回结构和计算。只处理合成数据。你的函数不联网。宿主在另行得到许可后负责按 plan 取数和提取 pick 指标，再把 data 字符串交给函数。计划中的 JSON 为字符串常量，不能在代码中构造字典。
当 text 等于 plan 时，返回一个 JSON 字符串。字符串示例 '{"params":{"group_id":"$group"},"pick":["len:root"]}'。请在 Python 中用单引号包住双引号 JSON，无需字典和 import。
params 对应当前动作，字段依 SDK。group_id 用 $group、user_id 用 $actor、message_id 用 $message，其他参数用明确小常量。无参数返回空对象。可包含嵌套对象和短数组。开放对象可自拟必要字段。禁止身份、文件、URL、凭据。
如确需上游数据，可在 JSON 里加 before 数组，最多两项已查过文档的只读步骤，每项有 action 和 params。资源编号仅可用同群来源的 @0.0.id 这类引用。禁止自行指定号码。
pick 选择一至四项统计方式，写入类只选 ["ack"]。只读用 len:root 统计列表或对象长度，size:字段 统计文字长度，num:字段 读取小整数，flag:字段 读取布尔，has:字段 仅看存在。支持嵌套路径如 len:data.items。不能读取原始内容、秘密或身份。
其余输入为 data|2 或 data|3|4（数字个数与 pick 相同）。检查前缀、段数和每项 isdigit()，只输出例如 items=2 或 total=7 n=2。名字用小写英文，不用 ok 或 success，数值限制在0至9999。其他输入一律返回空串。只提供三到五组有效 data 样例，数字最多四位，不写 plan 样例。"""

def cases():return dr.cases()

def _simple(a):
    if reason(a) or write(a):return None
    ins,out=shape(a)
    params={k:FIELDS[k] for k in ins if k in FIELDS}
    if _group(a):params['group_id']='$group'
    if any(k not in params and not k.endswith('?') for k in ins):return None
    if out.get('root')=='Array':pick='len:root'
    else:
        candidate=next((k for k,t in out.items() if (t.endswith('[]') or t in ('Array','JsonArray')) and IDENT.fullmatch(k) and not HIDDEN.search(k)),None)
        if not candidate:return None
        pick='len:'+candidate
    try:return compile_plan(a,dict(params=params,pick=[pick]))
    except ValueError:return None

def demo(a):
    plan=_simple(a)
    check(plan,'本接口需要模型编写字段定义')
    source="""def solve(text):
    if text=='plan':
        return """+repr(json.dumps(plan,separators=(',',':')))+"""
    f=text.split('|')
    if len(f)==2 and f[0]=='data' and f[1].isdigit():
        return 'items='+str(min(9999,int(f[1])))
    return ''
"""
    return dict(code=source,tests=[dict(input='data|'+x,expected='items='+x) for x in ['0','2','9']])

def info(a):
    err=reason(a)
    ins,out=shape(a)
    return dict(available=not err,reason=err or policy.describe(a)['note'],
                inputs=' · '.join(k+':'+v for k,v in ins.items()) or ('开放对象' if a in OPEN_PARAMS else '无参数'),
                outputs=' · '.join(k+':'+v for k,v in out.items()) or snow.ACTIONS[a][-1],example=bool(_simple(a)))

def verify(a,code,tests):
    raw=tool_runtime.check(code,[dict(input='plan',expected='')])[0]
    plan=compile_plan(a,raw)
    n=len(plan['pick'])
    extra=['data|'+'|'.join([x]*n) for x in ['0','1','12','9999']]
    invalid=['','invalid','data','data|'+'|'.join(['a']*n),'data|'+'|'.join(['-1']*n)]
    probes=tests+[dict(input=x,expected='') for x in extra+invalid]
    answers=tool_runtime.check(code,probes)
    good=set()
    for t,y in zip(tests,answers):
        check(y==t['expected'],'程序结果与自测不一致')
        if y:
            units=t['input'].split('|')
            check(units[0]=='data' and len(units)==n+1 and all(dr.NUMBER.fullmatch(x) for x in units[1:]),'自测应覆盖合成数据')
            dr.output(y)
            good.add(t['input'])
    check(len(good)>=3 and not any(answers[-len(invalid):]),'须通过三组有效样例并拒绝错误输入')
    counts=answers[len(tests):len(tests)+len(extra)]
    for result in counts:dr.output(result)
    check(len(set(counts))>1,'不能返回常量')
    for group,actor,mid in [('20','25','76'),('21','29','-22')]:
        for t in chain(a,plan):
            if not any(type(v) is str and v.startswith('@') for v in t['params'].values()):
                parameters(t,group,actor,mid,[])
    return len(probes)+3,plan
