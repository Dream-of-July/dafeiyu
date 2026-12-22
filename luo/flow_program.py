"""A bounded, programmable conversation driver. No text or tool arguments
cross the solve() boundary, and programs can never manufacture a reply.
"""
import re
import time

from . import harness_policy, tool_runtime

_MAX=18
_NODE=re.compile('[a-z][a-z0-9_]{0,23}')
_ACTIONS={'next':'转移','probe':'只读预查','ask':'调用模型','blend':'沿用对话阶段生成',
          'run':'执行原请求','final':'收束生成','done':'交回原结果'}
_PROBES={'group':{'history':'recent','activity':'recent','topics':'topics'},
         'private':{'history':'direct','image':'image_match'}}
_QUIET=dict(move='pass',text='')


def cases():
    return [dict(input=x,expected='') for x in ('','f1','f1|start|group')]


def examples():
    return [
        'f1|start|group|history|start|0|none|recent|10',
        'f1|start|private|image|start|0|none|image_match|10',
        'f1|start|group|chat|start|0|none|none|10',
        'f1|checked|group|history|data|0|hit|none|9',
        'f1|checked|private|history|data|0|miss|none|9',
        'f1|draft|group|question|lookup|1|none|none|10',
        'f1|result|private|history|data|1|hit|none|8',
        'f1|draft|group|topics|answer|2|hit|none|9',
        'f1|closing|group|activity|pass|4|miss|none|0',
    ]


def guide():
    return (
        '编写整轮对话的状态机 def solve(text)。状态名由你定义，可按事件分支和循环。'
        '输入按 | 分九段，依次为 f1、当前状态（初值 start）、group 或 private、意图 '
        'chat/question/detail/history/activity/topics/image/public、事件、已生成次数0到4、'
        '最近查询 none/hit/miss、可预查项 none/recent/topics/direct/image_match、剩余工具步数0到10。'
        '返回 下一状态|动作，状态名用1到24个小写英文、数字或下划线，字母开头。空白、格式错误返回空串。'
        '事件 start 开始，data 已收到工具结果，lookup 模型请求工具，answer 已有结果，pass 已放弃。'
        '动作 next 只转移不改变事件。start 且有可预查项时 probe 查一次并得到 data。'
        'start 或 data 可 ask 直接生成，或 blend 复用原先的检索策略和对话阶段生成。'
        'lookup 可 run 原样执行一次模型请求并得到 data。start、data 或 lookup 可 final 不再使用工具，收束生成。'
        'answer 和 pass 最后必须 done，交回已有结果。每轮最多18步、4次生成，不循环空转。'
        '例 f1|start|group|history|start|0|none|recent|10 可返回 checked|probe。'
        '测试需覆盖多种状态并给出至少两种不同的结果。'
    )


def demo():
    source="""def solve(text):
    f = text.split('|')
    if len(f) != 9 or f[0] != 'f1':
        return ''
    event = f[4]
    if event == 'answer' or event == 'pass':
        return 'settled|done'
    if event == 'start':
        if f[7] != 'none':
            return 'checked|probe'
        return 'draft|blend'
    if event == 'lookup':
        return 'result|run'
    if event == 'data':
        if f[6] == 'hit' or int(f[5]) >= 2 or f[8] == '0':
            return 'closing|final'
        return 'draft|blend'
    return ''
"""
    inputs=examples()
    return dict(title='先核对再回答',
        spec='涉及旧事先核对资料，命中后收束，未命中时按需继续查找，平常沿用原有表达。',
        code=source,tests=[dict(input=inputs[i],expected=y) for i,y in (
            (0,'checked|probe'),(2,'draft|blend'),(3,'closing|final'),(5,'result|run'),(7,'settled|done'))])


def _node(name):
    return bool(_NODE.fullmatch(name) and not re.search('[0-9]{5}',name))


def _fields(wire):
    invalid=ValueError('整轮流程样例需要有效的合成会话状态')
    if type(wire) is not str or len(wire)>160:raise invalid
    fields=wire.split('|')
    if len(fields)!=9:raise invalid
    version,state,channel,kind,event,count,report,probe,left=fields
    if (version!='f1' or not _node(state) or channel not in _PROBES or
        kind not in ('chat','question','detail','history','activity','topics','image','public') or
        event not in ('start','lookup','data','answer','pass') or count not in ('0','1','2','3','4') or
        report not in ('none','hit','miss') or left not in {str(i) for i in range(11)}):
        raise invalid
    if (event=='start' and count!='0' or event in ('answer','pass','lookup') and count=='0' or
        event in ('lookup','data') and count=='4' or event=='lookup' and left=='0' or
        probe!='none' and (event!='start' or left=='0' or _PROBES[channel].get(kind)!=probe)):
        raise invalid
    return fields


def _decode(wire,command):
    invalid=ValueError('流程返回了当前状态不允许的操作')
    if type(command) is not str or len(command)>32:raise invalid
    name,sep,op=command.partition('|')
    if not sep or not _node(name) or op not in _ACTIONS:raise invalid
    _,state,_,_,event,_,_,probe,_=_fields(wire)
    if op=='next':
        if name==state:raise invalid
    elif op=='done':
        if event not in ('answer','pass'):raise invalid
    elif op=='probe':
        if probe=='none':raise invalid
    elif op=='run':
        if event!='lookup':raise invalid
    elif event not in ('start','data') and not (event=='lookup' and op=='final'):
        raise invalid
    return name,op


def _status(events):
    if not events:return 'none'
    for event in events:
        result=event.get('result')
        if type(result) is list and result:return 'hit'
        if type(result) is dict and result and not result.get('error'):
            if any(k in result and result[k] is not True for k in ('confirmed','accepted','ok')):continue
            return 'hit'
    return 'miss'


class _Machine:
    """The same transition implementation drives live turns and offline tests."""
    def __init__(self,turn):
        self.turn=turn
        self.s=turn.session
        self.state='start'
        self.event='start'
        self.out=None
        self.seen=set()
        self.channel='group' if getattr(self.s,'room',None) else 'private'
        self.kind=harness_policy._intent(self.channel,turn.payload,turn.images)
        if self.kind=='chat':
            from .behavior import _intent
            intent,_=_intent(turn.payload)
            if intent in ('detail','question'):self.kind=intent
        self.report=_status(self.s.events)
        self.probe='none'
        if self.s.tools:
            _,options=harness_policy._state(self.s,turn.body,turn.images,0)
            self.probe=next((op[5:] for op in options if op.startswith('read:')),'none')

    def wire(self):
        left=0 if not self.s.tools or self.turn.closed else max(0,10-self.s.steps)
        return '|'.join(('f1',self.state,self.channel,self.kind,self.event,str(self.turn.count),
                         self.report,self.probe if self.event=='start' and left else 'none',str(left)))

    def apply(self,name,op):
        """Only host primitives. Neither next-state text nor solve output enters a prompt."""
        self.state=name
        self.s.trace.append('整轮流程 · '+name+' · '+_ACTIONS[op])
        if op=='done':return True
        if op=='next':return False
        if op=='probe':
            count=len(self.s.events)
            harness_policy._apply(self.s,self.turn.body,'read:'+self.probe)
            self.report=_status(self.s.events[count:]) if len(self.s.events)>count else 'miss'
            self.event='data'
        elif op=='run':
            request,self.out=self.out,None
            results=self.turn.dispatch(request)
            self.report=_status(results) if results else 'miss'
            self.event='data'
        else:
            before=len(self.s.events)
            self.out=self.turn.generate(reuse=op=='blend',final=op=='final')
            if len(self.s.events)>before:self.report=_status(self.s.events[before:])
            move=self.out.get('move') if type(self.out) is dict else None
            if move=='lookup':
                if self.turn.closed or not self.s.tools:
                    self.out=dict(_QUIET)
                    self.event='pass'
                else:self.event='lookup'
            else:self.event='pass' if move=='pass' else 'answer'
        return False

    def abort(self):
        if not self.turn.count:return self.turn.default()
        if self.event in ('answer','pass'):return self.out
        return dict(_QUIET)


def drive(turn,program):
    """Callback faults never replay completed effects or buy a replacement answer."""
    machine=_Machine(turn)
    session=turn.session
    elapsed=0.
    deadline=session.limits["turn_seconds"] if turn.chain else 30
    for _ in range(_MAX):
        turn.guard()
        if elapsed>=3:break
        if time.monotonic()-session.started>deadline:
            session.trace.append('整轮流程 · 已到时限，保留已有结果')
            return machine.abort()
        if turn.chain and machine.event=='lookup':
            # Keep the verified f1 program's 0..4 counter contract. Hand the original
            # request and accumulated evidence to the host before an early final.
            session.trace.append('整轮流程 · 继续工具查询')
            turn.dispatch(machine.out)
            return turn.default()
        wire=machine.wire()
        if wire in machine.seen:break
        machine.seen.add(wire)
        start=time.monotonic()
        try:
            command=program[0](wire)
            name,action=_decode(wire,command)
        except Exception:
            break
        elapsed+=time.monotonic()-start
        turn.guard()
        if elapsed>=3:break
        if time.monotonic()-session.started>deadline:
            session.trace.append('整轮流程 · 已到时限，保留已有结果')
            return machine.abort()
        # Model, budget, cancellation and host errors must propagate, never
        # become a second attempt through the fallback branch.
        if machine.apply(name,action):return machine.out
    turn.guard()
    session.trace.append('整轮流程 · 程序异常，已停止本轮编排')
    try:program[1]()
    except Exception:pass
    turn.guard()
    return machine.abort()


class _ReplayModel:
    """Deterministic model stub. Its only possible tool asks for synthetic data."""
    def __init__(self,scenario):
        self.scenario=scenario
        self.calls=0

    def generate(self,system,body,images,now):
        self.calls+=1
        if self.scenario=='silent':return dict(_QUIET)
        if (self.scenario=='loop' or self.scenario=='lookup' and self.calls<=2
                or self.scenario=='duplicate' and self.calls<=3):
            q='fixed' if self.scenario=='duplicate' else 'sample'+str(self.calls)
            return dict(move='lookup',calls=[dict(op='find',q=q)])
        return dict(move='answer',text='演示回复')


def _simulations():
    from .agent_loop import Session, _Turn

    class Simulated(Session):
        def prepare(self,body,images):pass

    prompts=('早上好','怎么种花？','请详细展开','上次说过什么','群里最近在聊什么',
             '我常聊什么话题','这张截图在哪发的','今天有什么新番')
    for room in ('demo',None):
        for i,question in enumerate(prompts):
            for scenario in ('answer','lookup'):
                s=Simulated(lambda:True)
                s.room=room
                s.responses=[]
                def read(session=s,hit=scenario=='answer',**kw):
                    session.responses.append(kw)
                    return ([dict(ref=1)] if hit else []),'合成资料'
                for op in ('recent','find','topics','image_match','direct'):
                    if room and op in ('image_match','direct'):continue
                    s.register(op,'核对','无外部动作',read)
                payload=dict(task='群聊' if room else '私聊',text=question,recent=[])
                images=['fixture'] if i==6 else []
                yield _Machine(_Turn(s,_ReplayModel(scenario),'',payload,images,100))
    for scenario in ('loop','duplicate','silent','direct','exhausted','missing'):
        s=Simulated(lambda:True)
        s.room='demo'
        s.responses=[]
        if scenario!='direct':
            def find(session=s,**kw):
                session.responses.append(kw)
                return [dict(ref=1)],'合成资料'
            s.register('find','查找','无外部动作',find)
        if scenario=='exhausted':s.steps=10
        question='上次聊了什么' if scenario=='missing' else '怎么种花？'
        yield _Machine(_Turn(s,_ReplayModel(scenario),'',dict(task='群聊',text=question),[],100))


def verify(code,tests):
    """Batch all pending synthetic transitions, then advance actual host turns."""
    if type(tests) is not list or len(tests)>60:raise ValueError('整轮流程测试数量不正确')
    fixed={row['input']:'' for row in cases()}
    expected=dict(fixed)
    for row in tests:
        if type(row) is not dict or set(row)!={'input','expected'}:raise ValueError('流程测试格式无效')
        x,y=row['input'],row['expected']
        if type(x) is not str or type(y) is not str:raise ValueError('流程测试须为文本')
        if x not in fixed:_decode(x,y)
        if expected.setdefault(x,y)!=y:raise ValueError('流程测试结果存在冲突')
    pending=list(_simulations())
    deadline=time.monotonic()+8
    outputs={}
    for _ in range(_MAX):
        wires=list(dict.fromkeys([*expected,*(m.wire() for m in pending)]))
        fresh=[x for x in wires if x not in outputs]
        for i in range(0,len(fresh),64):
            if time.monotonic()>=deadline:raise ValueError('流程回放超时')
            batch=fresh[i:i+64]
            results=tool_runtime.check(code,[dict(input=x,expected='') for x in batch])
            if len(results)!=len(batch):raise ValueError('流程测试未完整执行')
            outputs.update(zip(batch,results))
        if any(outputs[x]!=y for x,y in expected.items()):raise ValueError('未通过整轮流程用例')
        more=[]
        for m in pending:
            x=m.wire()
            if x in m.seen:raise ValueError('流程在同一状态空转')
            m.seen.add(x)
            done=m.apply(*_decode(x,outputs[x]))
            if not done:
                more.append(m)
                continue
            if (not 1<=m.turn.count<=4 or m.s.steps>10 or len(m.s.responses)>m.s.steps
                    or type(m.out) is not dict or m.out.get('move') not in ('answer','pass')):
                raise ValueError('闭环回放未保留合法结果')
        pending=more
        if not pending:return len(outputs)
    raise ValueError('整轮流程未在限定步数内结束')
