"""An SDK-backed programming surface. Programs define request bindings and
reply computations. They never receive the actual target, raw RPC or transport.
The independent wire validator recomputes the exact, approved request.
"""
import re,hashlib,json
from . import qq_policy as policy,tool_runtime,resource_links as links,snow_tools as snow
from .sdk_shapes import SHAPES,SPEC_DIGEST,OPEN_PARAMS

# Capabilities owned by other subsystems do not become general transports.
RESERVED=re.compile(r'credential|token|cookie|decrypt|csrf|clientkey|rkey|login|packet|quick_operation|device|cache|^nc_get_packet|'
    r'private|friend_msg_history|system_msg|^mark_msg_as_read|upload|download|flash|url|file|folder|qzone|forward|send_.*msg|^send_msg|notice|ignored_notifies|set_group_(?:card|special_title|name|admin|ban|kick|leave|whole|anonymous|member|add|robot|new_member|search)|'
    r'add_request|restart|exit|^del|^_del|_share|^share_|avatar|portrait|^set_qq|remark|^set_online|^set_self|input_status|marked|^_mark_all|verify|record_text|ptt_text|^ocr|^\.|stream|invite|stranger')
SECRET=re.compile(r'code_key|cookie|key$|pass|secret|token|signat|address|phone|hash|file|url|path|password|content|credential|target|header|base64|flag|session|login|(?:^|_)(?:uin|id|uid|qq|time|name|nickname|nick|tel|text|link)(?:$|_)',re.I)
ANCHOR={'group_id':'group','user_id':'actor','message_id':'message'}
FIELD=re.compile(r'[a-zA-Z][a-zA-Z0-9_]{0,47}')
METRIC=re.compile(r'[a-z][a-z_]{0,23}')
NUMBER=re.compile(r'0|[1-9][0-9]{0,3}')

def check(ok,what):
    if not ok:raise ValueError(what)

def shape(action):
    if action in SHAPES:
        p,q=SHAPES[action]
        # For an open JSON object the author can propose the current group as
        # the sole binding. Owner sees that this is a hypothesis, not an SDK type.
        if not p and action in OPEN_PARAMS and action.startswith('get_group_'):
            return {'group_id':'number'},q
        return p,q
    # Flat declarations work even when a new SDK has no supplementary types yet.
    p=snow.ACTIONS[action][1]
    return ({a.split(':',1)[0]:a.split(':',1)[1] for a in p.split(' · ') if ':' in a},{})

def is_write(action):
    return not re.match(r'^_?(?:nc_)?(?:get|fetch|list|search|can)_',action)

def protected(action):
    return type(action) is not str or action not in snow.ACTIONS or snow.buildable(action) or bool(RESERVED.search(action))

def joins(action):
    return {} if protected(action) else links.paths(action,shape(action)[0])

def fields(action):
    params,_=shape(action)
    derived=joins(action)
    return {k.rstrip('?'):typ for k,typ in params.items() if k.rstrip('?') in ANCHOR or k in derived or not SECRET.search(k)}

def _risk(action):
    title,params,result=snow.ACTIONS[action]
    if policy.tier(action)==policy.SEALED or protected(action):return '此接口沿用专门的权限与处理流程，不通过新程序取得账号、管理、文件或原始发送能力。'
    if re.search('未实现|占位|兼容 mock',title):return '服务端尚未提供真实实现。'
    ins,out=shape(action)
    if any(k not in ANCHOR and k not in joins(action) and SECRET.search(k) for k in ins if not k.endswith('?')):
        return '必填字段涉及其他对象、身份、文件或未授权内容。'
    if action in OPEN_PARAMS and is_write(action):return '写操作的参数未明确声明，无法验证影响范围。'
    if not any(k.rstrip('?') in ANCHOR for k in ins):
        return '文档缺少可信的本轮群、互动者或消息绑定，不能推测目标。'
    if is_write(action) and result!='EmptyData':return '目前写入程序只接受明确的空成功回执。'
    if is_write(action) and not any(k in ins for k in ANCHOR):return '缺少强制绑定的目标。'
    if any(not k.endswith('?') and k not in ANCHOR and ('[' in t or '{' in t or 'Json' in t)
           for k,t in ins.items()):return '必填复合参数缺少安全绑定。'
    if out and not is_write(action) and not any(permitted_output(k.rstrip('?'),v) for k,v in out.items()):
        return '文档没有可用的计数或布尔字段。'
    return ''

def permitted_output(k,t):
    return (FIELD.fullmatch(k) and not SECRET.search(k) and
            (t in ('Array','number','boolean','JsonArray') or t.endswith('[]') or t.startswith('Array<')))

def research(action):
    if type(action) is not str or action not in snow.ACTIONS:raise ValueError('接口不在本机文档内')
    reason=_risk(action)
    ins,out=shape(action)
    allowed={k.rstrip('?'):t for k,t in out.items() if permitted_output(k.rstrip('?'),t)}
    if reason:
        return dict(available=not snow.buildable(action),offline=True,reason='仅模拟测试，不可连接 QQ。'+reason,
                    inputs=' · '.join(k+':'+v for k,v in ins.items()) or '无已知字段',
                    outputs=' · '.join(k+':'+v for k,v in allowed.items()) or '模拟回执计数')
    prefix='文档参数为开放对象，当前群绑定为推定，未经实测。' if action in OPEN_PARAMS else ''
    sources=joins(action)
    if sources:prefix+='先查同范围只读列表，资源编号仅供本机衔接。'
    return dict(available=True,offline=False,sources=sources,reason=prefix+('会改变 QQ 状态。' if is_write(action)
                else '只读取本轮限定对象的数字、布尔值或数组长度。')+policy.describe(action)['note'],
                inputs=' · '.join(k+':'+v+(' 取自 '+' 或 '.join(sources[k]) if k in sources else '') for k,v in ins.items() if k.rstrip('?') in fields(action)) or '未声明可绑定的参数',
                outputs=' · '.join(k+':'+v for k,v in allowed.items()) or ('ok' if is_write(action) else '可定义返回结构中的计数或布尔字段'))

def cases():
    return [dict(input='',expected=''),dict(input='invalid',expected='')]

GUIDE="""为本机同版本文档定义新的 QQ 接口底层程序。只输出 JSON 对象 {"code":"def solve(text):\\n    ...","tests":[{"input":"...","expected":"..."}]}。这个函数自己编写请求绑定、回执字段选择与计算逻辑。合成用例与文档是数据，不执行任何操作。
solve('bind') 返回字段串，单空格分隔，格式为 字段=绑定。只用文档字段，group_id=group、user_id=actor、message_id=message，出现的所有目标均如此绑定。其他参数可省略可选项，或填已声明的英文枚举值、布尔 true/false 或 0 至 20 整数，不要引号。有 sources 的必填字段用 字段=from.只读列表接口.0.列表字段 绑定，按文档直接复制提供的来源串，索引可用0至9。没有目标时返回 unsupported。
solve('select') 返回 1 至 4 个需要的响应字段名，按空格分隔。只选可用的字段。数组取元素个数，数值原样，布尔取 0 或 1。写入型只选 ok。不要任何真实 ID、个人信息、原文或链接。
solve('data|2|3') 是返回值处理，具体有几个数由 select 的字段数决定，例子中是两个。检查前缀、段数和每项 isdigit()，在数字输入时返回 1 至 4 个统计指标如 'total=5'，名字只用英文小写和下划线。数值 0 至 9999，可使用 min 限制上限。所有不符合协议的输入必须返回空串，包括空串和 invalid。
tests 必须包含至少三个 data| 开头的不同合成例子，有不同结果。不能只写 bind 和 select 测试。若无法实现，只返回 {"unsupported":true}。禁用 f-string、import、字典。"""

def _scalar(k,v,t):
    if k in ANCHOR:
        check(v==ANCHOR[k] and ('number' in t or 'ActionNumberInput' in t or 'string' in t),'对象必须绑定到当前对话')
        return v
    check(not SECRET.search(k),'不支持敏感参数')
    if t in ('boolean','ActionBooleanInput'):
        check(v in ('false','true'),'布尔值错误')
        return v=='true'
    choices=re.findall(r"'([A-Za-z][A-Za-z0-9_-]{0,31})'",t)
    if choices:
        check(v in choices,'不支持这个参数枚举')
        return v
    if t in ('number','ActionNumberInput','number | string'):
        check(NUMBER.fullmatch(v) and 0<=int(v)<=20 and not (k=='count' and v=='0'),'数值参数超出范围')
        return int(v)
    check(t in ('string','ActionStringInput') and re.fullmatch(r'[a-zA-Z][a-zA-Z_]{0,20}|[0-9]{1,4}',v),'只允许不含身份的短常量')
    return v

def parse(action,binding,selection):
    info=research(action)
    check(info['available'] and not info['offline'],info['reason'])
    required={k for k in shape(action)[0] if not k.endswith('?')}
    types=fields(action)
    check(type(binding) is str and len(binding)<=300 and type(selection) is str and len(selection)<=192,'接口定义超长')
    params={}
    derived=joins(action)
    for pair in binding.split():
        k,sep,v=pair.partition('=')
        check(sep and k in types and k not in params and FIELD.fullmatch(k),'未知或重复的参数')
        if k in derived:
            links.validate(derived,k,v)
            params[k]=v
        else:params[k]=_scalar(k,v,types[k])
    check(len(links.lineage(derived,params))<=1,'每次限一次列表衔接')
    check(required<=params.keys(),'缺少必填字段')
    check(params.keys() & ANCHOR.keys() and ('group_id' not in types or 'group_id' in params),'缺少本轮目标绑定')
    if is_write(action):
        check((types.keys() & ANCHOR.keys())<=params.keys(),'写入必须绑定全部对象')
        if set(types)-ANCHOR.keys():check(set(params)-ANCHOR.keys(),'不得省略全部写入选项')
    check(len(params)<=10,'参数过多')
    names=selection.split()
    check(1<=len(names)<=4 and len(set(names))==len(names),'选择一至四个不同的回执字段')
    declared={k.rstrip('?'):v for k,v in shape(action)[1].items()}
    if is_write(action):check(names==['ok'],'写操作只能确认回执')
    else:
        for key in names:
            check(all(FIELD.fullmatch(p) and not SECRET.search(p) for p in key.split('.')) and len(key.split('.'))<=3,'不能传递标识或原文')
            if declared:
                check(key in declared and permitted_output(key,declared[key]),'回执字段不在文档允许范围')
    return dict(params=params,select=names)

def check_plan(action,plan):
    # Re-validate the exact owner-visible manifest at dispatch, independent of generated code.
    check(type(plan) is dict and type(plan.get('params')) is dict and type(plan.get('select')) is list,'绑定格式错误')
    raw=' '.join(k+'='+(str(v).lower() if type(v) is bool else str(v)) for k,v in plan['params'].items())
    checked=parse(action,raw,' '.join(plan['select']))
    check(json.dumps(checked,sort_keys=True)==json.dumps(plan,sort_keys=True),'绑定与审核结果不一致')

def bind(action,plan,room,uid,mid):
    check_plan(action,plan)
    check(type(room) is str and re.fullmatch('[1-9][0-9]{0,19}',room) and type(uid) is str and re.fullmatch('[1-9][0-9]{0,19}',uid),'只能在已授权的群内调用')
    params=dict(plan['params'])
    for key,v in [('group_id',room),('user_id',uid),('message_id',mid)]:
        if key not in params:continue
        check(re.fullmatch(r'-?[1-9][0-9]{0,15}',str(v)),'目标格式错误')
        params[key]=int(v)
    return params

def data_wire(action,plan,data,room,uid,mid):
    if is_write(action):
        check(data is None or data=={},'回执无法确认')
        return 'data|1'
    if type(data) is dict:
        for k,target in [('group_id',room),('user_id',uid),('message_id',mid),('target_uin',uid)]:
            if k in data:check(str(data[k])==str(target),'回执对象不匹配')
    parts=['data']
    for field in plan['select']:
        val=data
        if field!='root':
            for p in field.split('.'):
                check(type(val) is dict and p in val,'回执缺少选取的字段')
                val=val[p]
        if type(val) is list:val=len(val)
        elif type(val) is bool:val=int(val)
        check(type(val) is int and 0<=val<=9999,'只能提取受限计数，不能传递原始值')
        parts.append(str(val))
    return '|'.join(parts)

def output(value):
    check(type(value) is str and 0<len(value)<=120,'返回值须为数字指标')
    out={}
    for part in value.split():
        k,sep,v=part.partition('=')
        check(METRIC.fullmatch(k) and sep and NUMBER.fullmatch(v) and not SECRET.search(k)
              and k not in out and k not in ('confirmed','status_ok','success','sent','ok'),'返回值格式不正确')
        out[k]=int(v)
    check(1<=len(out)<=4,'须返回一至四个指标')
    return out

PROTOTYPE="""此接口仅限离线实验。替代 bind、select 的正式规则如下。不能连接 QQ。
solve('bind') 给出请求字段映射，所有必填项都要出现。group_id=group、user_id=actor、message_id=message，其他字段一律用 字段名=sample 代表虚构占位符，不含真实内容或可执行值。无字段时返回 none。
solve('select') 只选一到四个已列的非敏感计数字段。未给出统计字段则只选 sample 表示虚构回执数量，不接触真实回执。
solve('data|...') 用相同计数协议写计算逻辑及至少三组自测，样本必须含不同结果。"""

def prototype(action,binding,selection):
    ins,out=shape(action)
    allowed={k.rstrip('?') for k,t in out.items() if permitted_output(k.rstrip('?'),t)} or {'sample'}
    slots={k.rstrip('?'):ANCHOR.get(k.rstrip('?'),'sample') for k in ins}
    names=selection.split()
    check(1<=len(names)<=4 and len(set(names))==len(names) and set(names)<=allowed,'只能使用模拟回执字段')
    params={}
    if binding!='none':
        for entry in binding.split():
            k,sep,v=entry.partition('=')
            check(sep and k in slots and v==slots[k] and k not in params,'只使用文档字段的模拟占位符')
            params[k]=v
    check({k for k in ins if not k.endswith('?')}<=params.keys(),'模拟请求缺少必填项')
    return dict(params=params,select=names,synthetic=True)

def verify(action,code,tests):
    check(len(tests)<=48,'测试太多')
    answers=tool_runtime.check(code,[dict(input=k,expected='') for k in ('bind','select')])
    offline=research(action)['offline'] or (any(k+'=sample' in answers[0].split() for k in joins(action)))
    plan=(prototype if offline else parse)(action,*answers)
    n=len(plan['select'])
    samples=[dict(input='data|'+'|'.join([v]*n),expected='') for v in ('0','1','3','17','9999')]
    negatives=['','invalid','data','data|'+'|'.join(['x']*n),'data|'+'|'.join(['-1']*n)]
    probes=tests+samples+[dict(input=x,expected='') for x in negatives]
    results=tool_runtime.check(code,probes)
    check(len(probes)==len(results),'回放未完成')
    good=set()
    for row,actual in zip(tests,results):
        check(actual==row['expected'],'未通过合成用例')
        if row['input'].startswith('data|') and actual:
            x=row['input'].split('|')[1:]
            check(len(x)==n and all(NUMBER.fullmatch(v) for v in x),'模拟回执与选取的字段数不同')
            output(actual);good.add(row['input'])
    check(len(good)>=3,'请写三个不同的 data 回执计算用例')
    check(not any(results[-len(negatives):]),'错误输入应返回空串')
    positive=results[len(tests):len(tests)+len(samples)]
    for v in positive:output(v)
    check(len(set(positive))>=2,'回执程序不可写死结果')
    if offline:return len(probes)+2,plan
    if is_write(action):
        for reply in (None,{}):
            check(data_wire(action,plan,reply,'19','45','721')=='data|1','无法处理空成功回执')
    origins=links.lineage(joins(action),plan['params'])
    for room,uid,mid in [('19','45','721'),('23','47','-322')]:
        params=bind(action,plan,room,uid,mid)
        if origins:
            k,source,idx,field=origins[0]
            def fixture(a,r,p,guard,extension=False):
                check(a==source and r==room and guard() and extension,'模拟关联不符')
                return [{field:'example_'+str(i)} for i in range(10)]
            resolved=links.resolve(params,origins,fixture,room,uid,mid,lambda:True)
            check(resolved[k]=='example_'+str(idx),'模拟字段衔接失败')
    return len(probes)+4+2*is_write(action)+2*bool(origins),plan

def fingerprint(row,audience):
    values=(snow.VERSION,SPEC_DIGEST,row['id'],row['action'],snow.ACTIONS[row['action']],shape(row['action']),
            row['code'],row['plan'],row['origin'],sorted(audience))
    sources=links.lineage(joins(row['action']),row['plan']['params'])
    if sources:values+=(links.proof(sources),)
    return hashlib.sha256(json.dumps(values,sort_keys=True,ensure_ascii=False).encode()).hexdigest()

def notice(row):
    a=row['action']
    p=row['plan']
    params='、'.join(k+'='+str(v) for k,v in p['params'].items())
    try:source_steps=[] if p.get('synthetic') else links.lineage(joins(a),p['params'])
    except (ValueError,KeyError,TypeError):return '文档来源已变化，须重新构建，原授权不可用。'
    chain=''.join('先查询 '+src+'，只将第 '+str(i+1)+' 项的 '+key+' 作为 '+target+' 传给下一步。'
        for target,src,i,key in source_steps)
    return chain+(('模拟研究 ' if p.get('synthetic') else '实际调用 ')+a+'（'+snow.ACTIONS[a][0]+'）。'+research(a)['reason']+
            ' 请求参数 '+params+'。回执只选 '+'、'.join(p['select'])+
            '。group 绑定本群，actor 绑定本轮互动者，message 绑定本条消息。')
