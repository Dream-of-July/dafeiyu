"""Document lookup and the host side of locally written SnowLuma adapters.

Only opaque argument handles enter the generated function. The host independently
checks the call against its typed contract before resolving any numeric identity.
"""
import re,secrets
from . import qq_policy as policy
from . import tool_runtime, schema_routes as schema
from .snow_catalog import VERSION,ACTIONS

POKE=('send_poke','group_poke','friend_poke')
READ=('get_version_info','get_status','can_send_image','can_send_record','get_group_info','get_group_member_info')
SUPPORTED=tuple(a for a in POKE+READ if a in ACTIONS)  # stable v1 wire and tests only. New routes use route(action).
GROUP=('group_poke','get_group_info','get_group_member_info')
GUIDE=('输入由单个空格分隔的三个词组成，第一项是 group 或 private，第二项是群代号（私聊固定为 -），'
       '私聊带群代号、群聊缺群代号时必须返回空串。第三项是当前互动者代号。代号均为不含空格的英文或数字串，不能替换成实际号码。'
       '输出格式是动作名加空格分隔的字段，群号字段 group_id 在前，用户字段 user_id 在后，格式为 字段=代号。'
       '只输出允许的必需字段，不要引号或其他字段。不适用的会话、未知类型和词数不为三的输入必须返回空串。'
       '使用 split() 拆分即可，不需要判断代号的字符。代码不能直接调用接口。')

def binding(action):
    if type(action) is str and action in SUPPORTED:
        return schema.Route(policy.access(action),schema.GROUP if action in GROUP else '仅私聊' if action=='friend_poke' else schema.ANY,
            '另受工作台戳一戳模式限制。' if action in POKE else '只返回核验后的摘要。',write=action in POKE)
    return schema.infer(action)

def buildable(action):
    return binding(action).access!='reference'

def route(action):
    # A missing adapter recipe does not block the generic qq_action path.
    shape=binding(action)
    if shape.access!='reference' or type(action) is not str or action not in ACTIONS:return shape
    info=policy.describe(action)
    return schema.Route(policy.access(action),'qq_action',info['note'],write=info['write'])

def info(action,grants=(),installed=(),*,broker=None,scope=None):
    r=route(action)
    approved = False
    if broker:
        if scope is None:
            approved = any(row['action'] == action for row in broker.grants.list())
        else:
            approved = broker.grants.allowed(action,scope) or (
                scope.startswith('private:') and broker.grants.allowed(action,'private'))
    notice = policy.describe(action)['note'] if action in policy.qq_scope.MEDIA_READ_FIELDS or action == 'get_group_list' else r.notice
    if approved and r.access=='gated':
        notice = '已有 QQ 授权，实际调用仍按目标范围核对。'
    return dict(access=r.access,notice=notice,scope=r.scope,compiled=action in installed,
                granted=action in grants or approved if r.access=='gated' else r.access=='open')

def document(action,grants=(),installed=()):
    title,params,result=ACTIONS[action]
    r=binding(action)
    kind='poke' if action in POKE else 'reference' if r.access=='reference' else 'interaction' if r.write else 'read'
    return dict(action=action,title=title,params=params,result=result,kind=kind,version=VERSION,route=info(action,grants,installed))

def search(q='',limit=24,grants=(),installed=()):
    if type(q) is not str or len(q)>60:raise ValueError('查询长度不正确')
    q=q.strip().lower()
    if q in ('拍','戳','戳我','拍我','戳一下','拍一下','戳一戳','拍一拍','poke'):q='poke'
    keys=list(dict.fromkeys([*SUPPORTED,*ACTIONS]))
    if q in keys:keys=[q]+[k for k in keys if k!=q]
    found=[k for k in keys if all(term in (k+' '+ACTIONS[k][0]).lower() for term in q.split())]
    found.sort(key=lambda k:(q!=k,not buildable(k)))
    return dict(version=VERSION,count=len(found),docs=[document(k,grants,installed) for k in found[:limit]])

def fits(action,group):
    r=binding(action)
    return r.access!='reference' and (action!='friend_poke' if group else r.scope!=schema.GROUP)

def fields(action,group):
    if not fits(action,group):raise ValueError('不适用当前会话')
    if action not in SUPPORTED:return list(route(action).fields)
    result=[]
    if group and action in (*GROUP,'send_poke'):result.append('group_id')
    if action in (*POKE,'get_group_member_info'):result.append('user_id')
    return result

def aliases(action,r,u,m='Msg',a='Arg'):
    rmap={'group_id':r,'user_id':u,'message_id':m}
    argument=route(action).argument
    if argument:rmap[argument]=a
    return rmap

def line(action,lane,r,u,m='Msg',a='Arg'):
    return ' '.join([lane,r,u]+([] if action in SUPPORTED else [m,a]))

def expected(action,text):
    parts=text.split()
    old=action in SUPPORTED
    if len(parts)!=(3 if old else 5) or parts[0] not in ('group','private'):return ''
    kind,g,u=parts[:3]
    if (kind=='private')!=(g=='-') or not fits(action,kind=='group'):return ''
    mapping=aliases(action,g,u,*parts[3:])
    return ' '.join([action]+[k+'='+mapping[k] for k in fields(action,kind=='group')])

def cases(action):
    xs=[line(action,*a.split()) for a in ('group R M','private - U','unknown - Z')]
    return [dict(input=x,expected=expected(action,x)) for x in xs]

def guide(action):
    if action not in SUPPORTED:
        r=route(action)
        return ('输入恰好五个以空格分隔的词，依次为 group 或 private、群代号（私聊为 -）、互动者代号、消息代号、参数代号。'
          '通道不符、词数不对、群聊群代号为 - 或私聊群代号不是 - 时输出空串。其余代号均有效。适用范围：'+r.scope+
          '。输出严格按样例用单个空格分隔动作名和字段，按顺序复制字段代号，字段为 '+(','.join(r.fields) or '无')+
          '。group_id 用群代号，user_id 用互动者代号，message_id 用消息代号，其余用参数代号。不请求 QQ。')
    if action=='send_poke':suffix='群聊同时传 group_id 和 user_id，私聊只传 user_id。'
    elif action=='friend_poke':suffix='只适用于私聊，只传 user_id，不使用 target_id。'
    elif action in GROUP:suffix='只适用于群聊。只用文档的必填参数。'
    else:suffix='群聊、私聊都只输出动作名，无参数。'
    return GUIDE+suffix

def recipe(action):
    """Compile a minimal implementation from field bindings, independent of the test oracle."""
    if not buildable(action):raise ValueError('没有可绑定的字段')
    src=['def solve(text):','    p = text.split()',f'    if len(p) != {3 if action in SUPPORTED else 5}:',"        return ''"]
    for group in (True,False):
        if not fits(action,group):continue
        cond="p[0] == 'group' and p[1] != '-'" if group else "p[0] == 'private' and p[1] == '-'"
        expr=repr(action)
        for k in fields(action,group):
            expr+=' + '+repr(' '+k+'=')+' + p['+str({'group_id':1,'user_id':2,'message_id':3}.get(k,4))+']'
        src+=['    if '+cond+':','        return '+expr]
    src.append("    return ''")
    examples=[line(action,*a.split(),'M2','Q2') for a in ('group Room Peer','private - Guest','private Bad Alias','group - Peer')]
    return dict(code='\n'.join(src),tests=[dict(input=x,expected=expected(action,x)) for x in examples])

def compile_plan(action,encoded,group,actor,room_token,actor_token,*,mid=None,arg=None,m='Msg',a='Arg'):
    if type(encoded) is not str:raise ValueError('动作格式无效')
    if bool(group)==(room_token=='-') or not actor_token or actor_token=='-':
        raise ValueError('会话代号与通道不匹配')
    names=fields(action,bool(group))
    tokens=aliases(action,room_token,actor_token,m,a)
    if encoded.split()!=[action]+[k+'='+tokens[k] for k in names]:
        raise ValueError('字段或目标与接口契约不符')
    if action not in SUPPORTED:return schema.bound(action,group,actor,mid,arg)
    values={'user_id':actor,'group_id':group}
    return {key:int(values[key]) for key in names}

def frame(action,room,uid,params,*,mid=None):
    if not buildable(action) or type(params) is not dict or type(uid) is not str or not re.fullmatch(r'[1-9]\d{0,19}',uid):
        raise ValueError('非法动作')
    names=fields(action,bool(room))
    if action not in SUPPORTED:
        r=route(action)
        want=schema.bound(action,room,uid,mid,params.get(r.argument))
        if params!=want or any(type(params[k]) is not type(v) for k,v in want.items()):raise ValueError('目标不匹配')
    else:
        ids={'user_id':uid,'group_id':room}
        if set(params)!=set(names) or any(type(params[k]) is not int or str(params[k])!=ids[k] for k in names):
            raise ValueError('目标不匹配')
    return dict(action=action,params=dict(params))

def verify(action,code,tests):
    if not buildable(action):raise ValueError('尚未开放此接口')
    extra=['','x','group X','private - Y Z','other X Y']
    if action not in SUPPORTED:extra.extend(['private wrong R M Q','group - U M Q','wrong x x x x'])
    for i in range(3):
        r=('R' if not i else 'g')+secrets.token_hex(3)
        a=('U' if not i else 'u')+secrets.token_hex(3)
        m='m'+secrets.token_hex(3)
        v='a'+secrets.token_hex(3)
        extra.extend([line(action,'group',r,a,m,v),line(action,'private','-',a,m,v)])
    samples=tests+[dict(input=x,expected=expected(action,x)) for x in extra]
    if len(samples)>64:raise ValueError('测试过多')
    actual=tool_runtime.check(code,samples)
    if len(samples)!=len(actual):raise ValueError('用例未全部执行')
    for i,(row,got) in enumerate(zip(samples,actual)):
        x=row['input']
        if row['expected']!=expected(action,x) or got!=row['expected']:
            raise ValueError(f'接口用例 {i+1} 不符合字段和会话要求')
        if got:
            lane,r,u,*rest=x.split()
            room='42' if lane=='group' else None
            key=route(action).argument
            opts=dict(mid='95',m=rest[0],a=rest[1],arg=('smile' if key=='query' else '12' if key else None)) if rest else {}
            params=compile_plan(action,got,room,'73',r,u,**opts)
            frame(action,room,'73',params,mid='95')
    for room,alias in (('42','-'),(None,'WrongRoom')):
        probe=' '.join([action]+[k+'='+('Guest' if k=='user_id' else alias) for k in fields(action,bool(room))]) if fits(action,bool(room)) else action
        try:compile_plan(action,probe,room,'73',alias,'Guest')
        except ValueError:continue
        raise ValueError('会话代号检查失败')
    return len(samples)+2

def projection(action,data,room,uid):
    if action not in SUPPORTED:return schema.summarize(route(action),data,room,uid)
    if action in POKE:
        if data is not None and data!={}:raise ValueError('戳一戳回执不符')
        return {'confirmed':True}
    if type(data) is not dict:raise ValueError('结果格式错误')
    if action=='get_status':
        if all(type(data.get(k)) is bool for k in ('online','good')):
            return {k:data[k] for k in ('online','good')}
    if action=='get_version_info':
        v=data.get('app_version')
        if type(v) is str and re.fullmatch(r'v?\d+\.\d+\.\d+(?:[-.]\w+)?',v):return {'version':v}
    if action in ('can_send_image','can_send_record') and type(data.get('yes')) is bool:
        return {'supported':data['yes']}
    if str(data.get('group_id'))==room:
        if action=='get_group_info' and type(data.get('member_count')) is int:
            return {'members':data['member_count']}
        if (action=='get_group_member_info' and str(data.get('user_id'))==uid
                and data.get('role') in ('owner','admin','member')):
            return {'role':data['role']}
    raise ValueError('接口结果未通过校验')
