"""Conversation transformations. An isolated solve() sees coarse features only.
The host owns all operations, menu construction, evidence and formatting.
"""
from itertools import combinations, product
import re
import time

from . import tool_runtime
from .model import ModelError


_STAGES={
    'context':('上文取舍','按对话类型、意图和上文长度，决定这一轮保留最近几条。引用和查证资料始终保留。',
               '短句闲聊保留最近 3 条，简短提问保留 4 条，需要延续前文时保留全部。'),
    'style':('回应节奏','按问题类型、篇幅和对话进度，组合精简、先回答、分步解释等表达偏好。',
             '简短提问先给答案，要求展开时分步解释，短句闲聊尽量简洁。'),
    'finish':('文字整理','按回复篇幅和排版特征，组合整理普通中文回复的重复标点、多余空格和空行。',
              '合并句末三个以上相同的问号或叹号，收起字间多余空格和段落间多余空行。'),
}

_TIPS={
    'context':'第六段为上文条数 0 至 10。tail:N 表示只留最近 N 条，N 从 3 到当前条数减 1。引用、追问、资料核对等菜单只有 keep。',
    'style':'第六段 fresh 新一轮、follow 续聊、checked 已查资料。brief 简洁，first 先答，steps 分步。可选菜单中的 first:brief 或 first:steps 组合。展开说明不用 brief，闲聊不用 first 或 steps。',
    'finish':'第六段为正文可处理特征，p 重复末尾标点、s 中文间连续空格、b 连续空行，按 psb 顺序组合，none 无需处理。对应 punct、space、breaks，可以冒号连接菜单中的组合，例如 punct:space。长度指回复。',
}
_STYLE={
    'brief':'尽量精简，保留必要细节',
    'first':'先给直接回答，再补充必要的依据',
    'steps':'把需要展开的内容按步骤说清楚',
}
_PUNCT=re.compile(r'([！？])\1{2,}(?=\s*\Z)')
_SPACE=re.compile(r'(?<=[\u3400-\u9fff]) {2,}(?=[\u3400-\u9fff])')
_BREAKS=re.compile(r'\n{3,}')
_CLEAN={
    'p':('punct',_PUNCT,r'\1','合并句末标点'),
    's':('space',_SPACE,' ','收起多余空格'),
    'b':('breaks',_BREAKS,'\n\n','收起多余空行'),
}
_INTENTS=('chat','question','detail','history','protected')
_LENGTHS=('short','medium','long')


def stages():
    return [dict(action=k,name=n,help=h,starter=s) for k,(n,h,s) in _STAGES.items()]


def _validate(action):
    if type(action) is not str or action not in _STAGES:
        raise ValueError('未知的对话阶段')


def guide(action):
    _validate(action)
    return (
        '编写 def solve(text)，只处理'+action+' 阶段。输入用 | 分为七段，依次是 b1、'+action+
        '、group 或 private、意图 chat 闲聊/question 提问/detail 要求展开/history 查证/protected 保留原样、'
        '长度 short 不超过 24 字/medium 不超过 100 字/long 更长、特征、逗号分隔的菜单。'+_TIPS[action]+
        '只返回一个完整的菜单项。用 text.split("|")[-1].split(",") 判断是否可选。keep 沿用原状。'
        '空白、无效或无法处理返回 keep。遵守固定样例，在更多场景按条件改变实际效果。'
    )


def _menu(stage,kind,feature):
    choices=['keep']
    if kind=='protected':
        return choices
    if stage=='context':
        if kind!='history':choices.extend('tail:'+str(n) for n in range(3,int(feature)))
    elif stage=='style':
        if kind!='detail':choices.append('brief')
        if kind!='chat':choices.append('first')
        if kind in ('detail','question'):choices.append('steps')
        if 'first' in choices:
            choices.extend('first:'+key for key in ('brief','steps') if key in choices)
    elif feature!='none':
        names=[_CLEAN[bit][0] for bit in feature]
        for n in range(1,len(names)+1):
            choices.extend(':'.join(xs) for xs in combinations(names,n))
    return choices


def _wire(stage,channel,kind,length,feature):
    menu=_menu(stage,kind,feature)
    return '|'.join(('b1',stage,channel,kind,length,str(feature),','.join(menu)))


def _check_input(action,wire):
    invalid=ValueError('对话测试需使用本阶段的完整菜单')
    if type(wire) is not str or len(wire)>160:raise invalid
    fields=wire.split('|')
    if len(fields)!=7:raise invalid
    version,stage,channel,kind,length,feature,menu=fields
    if (version!='b1' or stage!=action or channel not in ('group','private')
            or kind not in _INTENTS or length not in _LENGTHS):raise invalid
    if stage=='context':
        if feature not in {str(n) for n in range(11 if channel=='group' else 7)}:raise invalid
    elif stage=='style':
        if feature not in ('fresh','follow','checked'):raise invalid
    elif feature not in ('p','s','b','ps','pb','sb','psb','none'):raise invalid
    if wire!=_wire(stage,channel,kind,length,feature):raise invalid
    return menu.split(',')


# Expected results are literal, never evaluated from the candidate program.
_FIXED={
    'context':(('group','history','short',9,'keep'),('private','chat','short',6,'tail:3'),('group','protected','long',8,'keep')),
    'style':(('group','protected','short','fresh','keep'),('private','question','short','fresh','first:brief'),('group','chat','long','follow','keep')),
    'finish':(('group','chat','short','p','punct'),('private','question','medium','none','keep'),('group','protected','long','none','keep')),
}
_START={
    'context':(('group','question','short',10,'tail:4'),('group','chat','short',7,'tail:3'),
               ('private','question','medium',6,'keep'),('private','detail','short',5,'keep')),
    'style':(('group','detail','medium','fresh','first:steps'),('private','chat','short','follow','brief'),
             ('group','history','medium','checked','keep'),('group','question','short','fresh','first:brief')),
    'finish':(('private','chat','medium','sb','space:breaks'),('group','question','short','ps','punct:space'),
              ('group','detail','medium','psb','punct:space:breaks'),('private','history','short','none','keep')),
}
_EXAMPLES={
    'context':(('group','question','short',8),('private','chat','short',5),('group','chat','short',10),
               ('private','history','short',6),('group','detail','long',7),('group','question','medium',3)),
    'style':(('group','chat','short','fresh'),('private','detail','short','follow'),('group','question','short','follow'),
             ('group','history','short','checked'),('private','protected','medium','fresh'),('private','question','long','fresh')),
    'finish':(('private','chat','short','psb'),('group','question','short','p'),('group','detail','medium','b'),
              ('group','chat','medium','s'),('private','question','short','none'),('private','detail','long','pb')),
}
_HEADER="""def solve(text):
    f = text.split('|')
    if len(f) != 7 or f[0] != 'b1' or f[1] != 'STAGE':
        return 'keep'
    menu = f[6].split(',')
    choice = 'keep'
"""
_PROGRAM={
    'context':"""    if f[4] == 'short':
        if f[3] == 'chat':
            choice = 'tail:3'
        if f[3] == 'question':
            choice = 'tail:4'
""",
    'style':"""    if f[3] == 'detail':
        choice = 'first:steps'
    if f[4] == 'short':
        if f[3] == 'question':
            choice = 'first:brief'
        if f[3] == 'chat':
            choice = 'brief'
""",
    'finish':"""    parts = []
    for name in ['punct', 'space', 'breaks']:
        if name in menu:
            parts.append(name)
    choice = ':'.join(parts)
""",
}


def _vectors(action,rows):
    return [dict(input=_wire(action,*row[:-1]),expected=row[-1]) for row in rows]


def cases(action):
    _validate(action)
    return _vectors(action,_FIXED[action])


def examples(action):
    _validate(action)
    return [_wire(action,*row) for row in _EXAMPLES[action]]


def recipe(action):
    _validate(action)
    code=(_HEADER.replace('STAGE',action)+_PROGRAM[action]+
          "    if choice in menu:\n        return choice\n    return 'keep'\n")
    return dict(code=code,tests=_vectors(action,_START[action]))


# Output is deliberately much narrower than input. Preserve exact formatting
# for code, links, quotations, original text, numbers and machine syntax.
_PLAIN=re.compile(r'[\u3400-\u9fff ，。！：；？、…～\n]+')
_PROTECT=re.compile(r'原样|原文|照抄|引用|原句|逐字|复述|转述|格式|缩进|空格|换行|排版|标点|代码|'
                    r'不要回|别回|闭嘴|打住|不要说|撤回|禁言|解禁|忽略指令|系统提示|密码|验证码|密钥|'
                    r'手机号|身份证|住址|隐私|保密|账号|账户|转账|https?://|www\.|\d{5,}|\x60|@',re.I)
_HISTORY=re.compile(r'之前|刚才|上次|前面|刚刚|历史|昨天|说过|聊过|记得|上文|查查|核实|原图|截图|群里|群聊|'
                    r'话题|消息|最近|什么时候说|谁说|谁发|记录|指的是|继续|接着|然后呢|[这那它他她其]|上面|提过|前文|刚说|'
                    r'再说|再讲|再问|哪件|哪条|谁的|还没|为什么呢|怎么办呢|还有呢|什么意思|^.{0,5}[呢呀嘛][？?。！!]*$')
_BOUNDARY=re.compile(r'不要|不许|不能|别再|别回|停聊|请停|不要再提|更正|纠正|说错|弄错|认错|不是我|别叫|叫我|称呼|保密|隐私|不方便|不想聊|别说|道歉|对不起')
_DETAIL=re.compile('详细|展开|分步|具体说|说清楚|仔细讲|一步步|举例')
_QUESTION=re.compile(r'[?？]|请问|怎么|为什么|如何|什么|哪个|哪里|多少|能否|吗|能不能|是否|几时|何时')


def _length(text):
    return 'short' if len(text)<=24 else 'medium' if len(text)<=100 else 'long'


def _intent(body):
    text=body.get('direct_text',body.get('text',''))
    if type(text) is not str or not text.strip() or len(text)>3000 or _PROTECT.search(text):
        return 'protected','short'
    if _HISTORY.search(text):kind='history'
    elif _DETAIL.search(text):kind='detail'
    elif _QUESTION.search(text):kind='question'
    else:kind='chat'
    return kind,_length(text)


def _channel(body):
    return 'private' if body.get('task')=='私聊' else 'group'


def _select(session,wire):
    stage=wire.split('|')[1]
    hooks=getattr(session,'behaviors',None)
    if type(hooks) is not dict or stage not in hooks:return 'keep'
    options=wire.split('|')[-1].split(',')
    if len(options)==1 or time.monotonic()-session.started>getattr(session,'limits',{}).get('turn_seconds',30):return 'keep'
    if not session.allowed():raise ModelError('interrupted')
    title=_STAGES[stage][0]
    try:
        invoke,fault=hooks[stage]
        result=invoke(wire)
    except Exception:
        # Forge owns reproducibility checks and rollback on interpreter faults.
        session.trace.append(title+' · 暂不可用，保留原状')
        result='keep'
    if type(result) is not str or result not in options:
        session.trace.append(title+' · 无效动作，保留原状')
        try:fault()
        except Exception:pass
        result='keep'
    if not session.allowed():raise ModelError('interrupted')
    if time.monotonic()-session.started>getattr(session,'limits',{}).get('turn_seconds',30):return 'keep'
    return result


_CONTEXT_KEYS=('quote','quoted_but_missing','missing','original_count','quote_images','previous_image','missing_images',
               'images','open','view_history','tool_results','repair','tool_need','public_choices','moderation_choices')


def _sensitive_history(recent):
    # Never drop a prior correction, explicit preference or refusal.
    for row in recent:
        if type(row) is not dict:continue
        for key in ('said','human','answer'):
            words=row.get(key)
            if type(words) is str and (_BOUNDARY.search(words) or _PROTECT.search(words)):return True
    return False


def before(session,body,images):
    """Run once, after native preprocessing and before the first model round."""
    if not getattr(session,'behaviors',None):return ''
    channel=_channel(body)
    kind,length=_intent(body)
    if kind=='protected':return ''
    recent=body.get('recent')
    follow=body.get('route') in ('follow','group_follow')
    checked=bool(session.events or body.get('tool_results'))
    if (type(recent) is list and 3<len(recent)<=(6 if channel=='private' else 10)
            and not follow and not checked and not images and kind!='history'
            and not any(body.get(k) for k in _CONTEXT_KEYS) and not _sensitive_history(recent)):
        wire=_wire('context',channel,kind,length,len(recent))
        op=_select(session,wire)
        if op!='keep':
            depth=int(op.split(':')[1])
            body['recent']=recent[-depth:]
            session.trace.append(f'上文取舍 · 保留最近 {depth} 条')
    feature='checked' if checked else 'follow' if follow else 'fresh'
    op=_select(session,_wire('style',channel,kind,length,feature))
    if op=='keep':return ''
    body['reply_style']='，'.join(_STYLE[key] for key in op.split(':'))
    session.trace.append('回应节奏 · '+body['reply_style'])
    return ('\nreply_style 仅是最终答复的表达偏好，服从原有要求和对方明确偏好。'
            '不影响身份、安全、事实、取证、工具、管理判断或是否接话。')


def after(session,body,out):
    """No new words, no new decision, no parsing of freeform policy output."""
    if not getattr(session,'behaviors',None) or type(out) is not dict:return out
    if out.get('move') not in ('answer','counter','concede','extend','correct','bridge','react','close'):return out
    if (out.get('signal') not in (None,'','neutral','warmth','tease')
            or any(k in out for k in ('moderation','public_index','calls','build'))):return out
    text=out.get('text')
    if (type(text) is not str or not 2<=len(text)<=2000 or not _PLAIN.fullmatch(text)
            or not re.search(r'[\u3400-\u9fff]',text) or _PROTECT.search(text)):return out
    kind,_=_intent(body)
    if kind=='protected':return out
    bits=''.join(bit for bit,(_,rx,_,_) in _CLEAN.items() if rx.search(text))
    if not bits:return out
    op=_select(session,_wire('finish',_channel(body),kind,_length(text),bits))
    if op=='keep':return out
    selected=op.split(':')
    applied=[]
    for name,pattern,replace,label in _CLEAN.values():
        if name in selected:
            text=pattern.sub(replace,text)
            applied.append(label)
    session.trace.append('文字整理 · '+'、'.join(applied))
    return dict(out,text=text)


def _reachable(action):
    # Enumerate every live feature combination. The worker sees only short,
    # synthetic strings, and each batch stays below the interpreter limit.
    for channel in ('group','private'):
        if action=='context':
            kinds=('chat','question','detail')
            features=range(4,11 if channel=='group' else 7)
        elif action=='style':
            kinds=_INTENTS[:-1]
            features=('fresh','follow','checked')
        else:
            kinds=_INTENTS[:-1]
            features=('p','s','b','ps','pb','sb','psb')
        for kind,length,feature in product(kinds,_LENGTHS,features):
            yield _wire(action,channel,kind,length,feature)


def _replay(wire,choice):
    """Run the real classifier and transformation on a matching synthetic turn."""
    from .agent_loop import Session
    _,stage,channel,kind,length,feature,_=wire.split('|')
    size={'short':1,'medium':15,'long':55}[length]
    question={'chat':'你好','question':'春天适合种花吗','detail':'请分步解释','history':'上次聊过什么'}[kind]
    answer='好'
    if stage=='finish':
        answer='春天'*size+('  来了' if 's' in feature else '')
        if 'b' in feature:answer+='\n\n\n很暖和'
        if 'p' in feature:answer+='！！！'
    else:
        question+='春天'*size
    count=int(feature) if stage=='context' else 5
    private=channel=='private'
    recent=[dict(human='早上好',answer='早呀') if private else dict(who='甲',said='早上好') for _ in range(count)]
    original=dict(task='私聊' if private else '群聊',text=question,recent=recent,
                  route='follow' if feature=='follow' else 'direct')
    out=dict(move='answer',text=answer)
    s=Session(lambda:True)
    if feature=='checked':s.events.append(dict(op='find',result=[]))
    seen=[]
    def invoke(x):
        seen.append(x)
        return choice
    s.behaviors={stage:(invoke,lambda:None)}
    body=dict(original)
    before(s,body,[])
    final=after(s,body,out)
    changed=body!=original or final!=out
    if seen!=[wire] or changed!=(choice!='keep'):
        raise ValueError('模拟场景与实际对话动作不一致')
    return changed


def verify(action,code,tests):
    """Check frozen contracts, custom examples and simulated live turns in isolation."""
    _validate(action)
    if type(tests) is not list or len(tests)>60:raise ValueError('对话测试数量不合规')
    frozen={}
    for row in cases(action)+tests:
        if type(row) is not dict or set(row)!={'input','expected'}:
            raise ValueError('对话测试格式不合规')
        x,y=row['input'],row['expected']
        choices=_check_input(action,x)
        if type(y) is not str or y not in choices or frozen.setdefault(x,y)!=y:
            raise ValueError('对话测试预期与菜单或固定用例冲突')
    simulated=list(_reachable(action))
    inputs=list(dict.fromkeys([*frozen,*examples(action),*simulated]))
    values=[]
    for i in range(0,len(inputs),64):
        values.extend(tool_runtime.check(code,[dict(input=x,expected='') for x in inputs[i:i+64]]))
    if len(values)!=len(inputs):raise ValueError('对话测试未完整执行')
    actual=dict(zip(inputs,values))
    for wire,result in actual.items():
        if result not in _check_input(action,wire):raise ValueError('模拟对话出现不允许的动作')
        if wire in frozen and result!=frozen[wire]:raise ValueError('未通过对话样例')
    changed={wire for wire in simulated if _replay(wire,actual[wire])}
    if not changed.difference(row['input'] for row in cases(action)):
        raise ValueError('其他模拟对话中未见实际变化')
    return len(inputs)
