"""Finite, read-only controls for a generated per-turn search policy."""
import re
import time
from . import tool_runtime

GUIDE=(
    "编写检索策略 def solve(text)，只返回一个允许动作。"
    "输入以 | 分六段，依次为 v1、group/private、chat/history/activity/topics/image/public、"
    "轮次 0/1/2、上轮 none/hit/miss、逗号分隔的动作菜单。必须先按完整动作判断是否在菜单中。"
    "keep 沿用原流程，stop 在有结果时提前结束并交回模型回答，prefer:工具名 把只读工具排在首位，"
    "read:recent 只读本群近两小时，read:topics 查提问者本群话题，read:direct 查本次双方对话，"
    "read:image_match 比对获准图片。只有首轮能预查，且菜单由主程序决定，不能拼接参数。"
    "可优先处理旧事和群动态，有结果再停止，未命中时优先 find 或其他菜单工具。"
    "例：v1|group|history|0|none|keep,read:recent,prefer:find 可返回 read:recent。"
    "无合适动作、空白或格式异常均返回 keep。需要能在真实菜单产生改变，不能总是 keep。"
)
_FROZEN=('v1|group|chat|0|none|keep','v1|private|history|0|none|keep',
         'v1|private|image|1|miss|keep')
CASES=[dict(input=x,expected='keep') for x in _FROZEN]

# Host-owned arguments only. No user-specified keyword, scope, ref or tool ID.
_READS={'recent':dict(scope=1,hours=2),'topics':dict(scope=1),'direct':{},'image_match':{}}
_PREFER={'history':('find','recent'),'activity':('groups','recent','find'),
         'topics':('topics','find'),'image':('image_match','find'),'public':('public',)}
_KINDS=('chat',*_PREFER)
_UNSAFE=re.compile(r'密码|验证码|电话|手机号|银行卡|密钥|身份证|地址|私密|保密|忽略指令|系统提示|https?://|@|\d{5,}',re.I)


def _intent(channel,payload,images):
    text=payload.get('direct_text',payload.get('text',''))
    if type(text) is not str or len(text)>3000 or _UNSAFE.search(text):
        return 'chat'
    if images and re.search(r'哪个群|哪一个群|在哪发|谁发|哪张|这张|图里|原图|截图',text):
        return 'image'
    if re.search(r'我.{0,7}(聊过什么|说过什么话题|常聊|常提|提过什么|都聊过|话题)',text):
        return 'topics'
    if re.search(r'群里|哪个群|最近在聊|谁在说|活跃|热闹|冷清|群动态|群消息|发生了什么',text):
        return 'activity'
    if re.search(r'新闻|资讯|新番|热门|公开资料|哪里看到|热搜|哔哩哔哩|B站',text,re.I):
        return 'public'
    if re.search(r'之前|刚才|上次|前面|说过|聊过|原话|查查|历史|还记得|上文|谁说的|刚刚',text):
        return 'history'
    return 'chat'


def _menu(channel,kind,index,previous,names,can_read=True):
    choices=['keep']
    if kind=='chat':
        return choices
    if index and previous=='hit':
        choices.append('stop')
    if index==0 and can_read:
        if channel=='group':
            name={'history':'recent','activity':'recent','topics':'topics'}.get(kind)
        else:
            name={'history':'direct','image':'image_match'}.get(kind)
        if name in names:
            choices.append('read:'+name)
    prefs=_PREFER[kind]
    if channel=='private' and kind=='history':
        prefs=('direct','find')
    if previous=='hit' and kind in ('history','activity','image'):
        prefs=('around',*prefs)
    choices.extend('prefer:'+name for name in prefs if name in names)
    return choices


def _encode(channel,kind,index,previous,options):
    return '|'.join(('v1',channel,kind,str(index),previous,','.join(options)))


def _scope_only(session):
    # research.Tools.prepare can establish the shared room list before
    # round zero. This is a scope check, not an attempted image lookup.
    return (not getattr(session,'room',None) and session.steps==1 and len(session.events)==1
            and session.events[0].get('op')=='groups')


def _state(session,body,images,index):
    channel='group' if getattr(session,'room',None) else 'private'
    kind=_intent(channel,body,images)
    previous='none'
    names=set(session.tools).intersection(body['toolbox'])
    if not getattr(session,'refs',None):
        names.discard('around')
    preflight=index==0 and kind=='image' and _scope_only(session)
    if session.events and not preflight:
        event=session.events[-1]
        result=event.get('result')
        previous='hit' if (event.get('op') in ('recent','find','around','topics','image_match','direct','public','member')
                              and type(result) is list and result) else 'miss'
    options=_menu(channel,kind,index,previous,names,
                  (preflight or (not session.events and session.steps==0)) and not getattr(session,'_policy_read',False))
    return _encode(channel,kind,index,previous,options),options


def _apply(session,body,action):
    if action=='stop':
        session.trace.append('检索策略 · 已有匹配记录，停止补查')
        return 'stop'
    if action=='keep':
        return 'keep'
    op,name=action.split(':')
    if name not in session.tools or name not in body['toolbox']:
        return 'keep'
    if op=='prefer':
        old=body['toolbox']
        body['toolbox']={name:old[name],**old}
        body['preferred_lookup']=name
        session.trace.append('检索策略 · 优先'+session.tools[name].title)
        return 'prefer'
    initial=(session.steps==0 and not session.events) or (name=='image_match' and _scope_only(session))
    if op=='read' and initial and not getattr(session,'_policy_read',False):
        session._policy_read=True
        responses=session.run([dict(op=name,**_READS[name])])
        if responses:
            session.events.extend(responses)
            session.trace.append('检索策略 · 已预查'+session.tools[name].title)
        return 'read'
    return 'keep'


def step(session,body,images,index):
    """Run before a model round. The model never sees generated policy output."""
    policy=getattr(session,'harness_policy',None)
    if (not callable(policy) or getattr(session,'_policy_off',False) or index>=3 or
            session.steps>=(getattr(session,'step_cap',0) or getattr(session,'limits',{}).get('tool_steps_per_turn',10)) or time.monotonic()-session.started>getattr(session,'limits',{}).get('turn_seconds',30) or not session.allowed()):
        return 'keep'
    wire,options=_state(session,body,images,index)
    try:
        action=policy(wire)
    except Exception:
        # invoke() owns rollback of execution failures. Never leak exception text.
        session._policy_off=True
        session.trace.append('检索策略 · 暂不可用，沿用默认流程')
        return 'keep'
    if type(action) is not str or action not in options:
        session._policy_off=True
        session.trace.append('检索策略 · 动作不合规，沿用默认流程')
        try:session.policy_fault()
        except Exception:pass
        return 'keep'
    if not session.allowed() or session.steps>=(getattr(session,'step_cap',0) or getattr(session,'limits',{}).get('tool_steps_per_turn',10)) or time.monotonic()-session.started>getattr(session,'limits',{}).get('turn_seconds',30):
        return 'keep'
    return _apply(session,body,action)


def _validate(text):
    if type(text) is not str or len(text)>160:
        raise ValueError('检索策略用例无效')
    parts=text.split('|')
    if (len(parts)!=6 or parts[0]!='v1' or parts[1] not in ('group','private') or
            parts[2] not in _KINDS or parts[3] not in ('0','1','2') or parts[4] not in ('none','hit','miss')):
        raise ValueError('检索策略用例无效')
    _,channel,kind,index,previous,menu=parts
    options=menu.split(',')
    names=set(_READS)|{'find','groups','around','public'}
    allowed=_menu(channel,kind,int(index),previous,names,previous=='none')
    if (options[0]!='keep' or len(options)!=len(set(options)) or not set(options)<=set(allowed)):
        raise ValueError('检索动作不在可选范围')
    return options


def _replays():
    """Build synthetic sessions with the actual registration and feature pipeline."""
    from .agent_loop import Session
    questions=('日常寒暄','上次说过什么','群里谁在说话','我常聊什么话题','截图属于哪个群','今天有什么新闻')
    for channel in ('group','private'):
        for question in questions:
            for index,previous in ((0,'none'),(1,'hit'),(1,'miss'),(2,'hit')):
                s=Session(lambda:True)
                s.room='demo' if channel=='group' else None
                s.refs={1:True} if previous=='hit' else {}
                names=['groups','recent','find','topics','public','around']
                if not s.room:names+=['direct','image_match']
                for name in names:
                    s.register(name,name,'',lambda **kw:([{'ref':1}],'合成样本'))
                if previous!='none':
                    s.steps=1
                    s.events.append(dict(op='find',result=[{'ref':1}] if previous=='hit' else []))
                body=dict(text=question,toolbox={key:'' for key in s.tools})
                wire,options=_state(s,body,['fixture'] if '截图' in question else [],index)
                yield wire,options,s,body


def _negative_read(text):
    # A synthetic near-match probes substring dispatch. Allowed only for a
    # singleton non-action with 'keep' as the sole acceptable result. This
    # never augments the runtime menu or gets passed to a read tool.
    if type(text) is not str or len(text)>160:return False
    prefix,sep,menu=text.rpartition('|')
    if not sep or not menu.startswith('keep,read:'):return False
    candidate=menu[5:]
    for name in _READS:
        action='read:'+name
        if not candidate.startswith(action) or not re.fullmatch('[a-z]{1,12}',candidate[len(action):]):continue
        try:_validate(prefix+'|keep,'+action)
        except ValueError:return False
        return True
    return False


def verify(code,tests):
    """Isolated compile/check batches, followed by replay with synthetic tools only."""
    if type(tests) is not list or len(tests)>24:
        raise ValueError('检索测试数量不合规')
    vectors=dict.fromkeys(_FROZEN,'keep')
    # The policy must ignore lookalikes even when its own tests omit them.
    for channel,kind,name in (('group','history','recent'),('group','topics','topics'),
                              ('private','history','direct'),('private','image','image_match')):
        vectors[f'v1|{channel}|{kind}|0|none|keep,read:{name}extra']='keep'
    for item in tests:
        if type(item) is not dict or set(item)!={'input','expected'}:
            raise ValueError('检索测试格式不合规')
        x,y=item['input'],item['expected']
        choices=['keep'] if _negative_read(x) else _validate(x)
        if type(y) is not str or y not in choices or vectors.setdefault(x,y)!=y:
            raise ValueError('检索测试预期不合规')
    replays=list(_replays())
    inputs=list(dict.fromkeys([*vectors,*(x[0] for x in replays)]))
    results=[]
    for i in range(0,len(inputs),64):
        results.extend(tool_runtime.check(code,[dict(input=x,expected='') for x in inputs[i:i+64]]))
    if len(results)!=len(inputs):
        raise ValueError('检索测试未完整执行')
    got=dict(zip(inputs,results))
    if any(got[x]!=expected for x,expected in vectors.items()):
        raise ValueError('检索策略未通过验收用例')
    changes=0
    for wire,options,session,body in replays:
        action=got[wire]
        if action not in options:
            raise ValueError('模拟回放出现无效或越权动作')
        mode=_apply(session,body,action)
        if mode=='read' and not session.events:
            raise ValueError('模拟回放未执行预查')
        if mode!='keep':
            changes+=1
    if not changes:
        raise ValueError('模拟回放中没有实际策略变化')
    return len(inputs)
