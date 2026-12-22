"""Offline top-level control with synthetic turns and isolated solve programs."""
import sys
from pathlib import Path
import time
import unittest
from unittest.mock import Mock
sys.path.insert(0,str(Path(__file__).resolve().parent.parent))
from luo import agent_loop, flow_program as fp, tool_runtime, forge
from luo.model import ModelError

ASK=dict(move='lookup',calls=[dict(op='find',q='RESULT_SECRET')])
ANSWER=dict(move='answer',text='收到。',point='原判断')
PASS=dict(move='pass',text='')
ALT="""def solve(text):
    f = text.split('|')
    if len(f)!=9 or f[0]!='f1':
        return ''
    if f[4] in ['answer','pass']:
        return 'settled|done'
    if f[1]=='start':
        return 'choose|next'
    if f[4]=='lookup':
        if f[5]=='1':
            return 'review|run'
        return 'wrap|final'
    if f[4]=='data' and f[6]=='hit':
        return 'wrap|final'
    return 'draft|ask'
"""


class Synthetic(agent_loop.Session):
    def __init__(self,group=True,tools=True,hits=True):
        self.active=True
        super().__init__(lambda:self.active)
        self.room='ROOM_SECRET' if group else None
        self.inputs=[]
        self.effects=[]
        self.prepares=0
        self.hits=hits
        self.fault=Mock()
        if tools:
            for name in ('find','recent','topics','direct','image_match','groups'):
                def read(op=name,**kw):
                    self.effects.append((op,kw))
                    return ([dict(text='EVIDENCE_SECRET')] if self.hits else []),'模拟'
                self.register(name,name,'合成工具',read)
            self.register('write','动作','只能执行模型原请求',lambda **kw:(self.effects.append(('write',kw)),'模拟'))
        self.pool=Mock()

    def prepare(self,body,images):
        self.prepares+=1

    def hook(self,program):
        def execute(wire):
            self.inputs.append(wire)
            return program(wire) if callable(program) else tool_runtime.run(program,wire)
        self.flow_program=(execute,self.fault)
        return self

    def play(self,*responses,text='今天聊点什么？',images=None):
        self.pool.generate.side_effect=responses
        payload=dict(task='群聊' if self.room else '私聊',text=text,direct_text=text,
                     is_july=False,speaker='NAME_SECRET',preferences={'rule':'SECRET'},
                     recent=[dict(said='SECRET')]*6)
        return self.generate(self.pool,'SYSTEM_SECRET',payload,images or [],100)


class Flow(unittest.TestCase):
    def test_contract_and_replay(self):
        p=fp.demo()
        forge.validate_spec('custom_flow',p['title'],p['spec'])
        self.assertTrue(2<=len(fp.cases())<=5)
        self.assertTrue(all(not row['expected'] for row in fp.cases()))
        forge.vectors(p['tests'],3,'flow')
        self.assertIn('solve',fp.guide())
        self.assertGreater(len(fp.examples()),3)
        self.assertGreater(fp.verify(p['code'],fp.cases()+p['tests']),20)
        tests=[dict(input='f1|start|group|chat|start|0|none|none|10',expected='choose|next'),
               dict(input='f1|choose|group|chat|start|0|none|none|10',expected='draft|ask'),
               dict(input='f1|draft|group|chat|answer|1|none|none|10',expected='settled|done')]
        self.assertGreater(fp.verify(ALT,tests),20)
        for source in (ALT.replace('review|run','run|write'),ALT.replace('review|run','review|ask'),
                       ALT.replace('review|run','review|next'),ALT.replace('wrap|final','wrap|probe'),
                       'def solve(text): return "start|next"','def solve(text): return ""','import os'):
            with self.assertRaises(ValueError):fp.verify(source,tests)
        for x in ('SECRET',tests[0]['input']+'|extra','f1|start|group|chat|start|0|none|direct|10'):
            with self.assertRaises(ValueError):fp.verify(ALT,tests+[dict(input=x,expected='choose|next')])

    def test_probe_first(self):
        for group,text,name,params,images in (
                (True,'上次说过什么','recent',dict(scope=1,hours=2),[]),
                (True,'我常聊什么话题','topics',dict(scope=1),[]),
                (False,'之前说过什么','direct',{},[]),
                (False,'这张截图是哪个群','image_match',{},['IMAGE_SECRET'])):
            s=Synthetic(group).hook(fp.demo()['code'])
            self.assertEqual(s.play(ANSWER,text=text,images=images),ANSWER)
            self.assertEqual(s.effects,[(name,params)])
            self.assertEqual(s.pool.generate.call_count,1)
            self.assertEqual(s.pool.generate.call_args.args[1]['remaining_steps'],0)
            self.assertIn('EVIDENCE_SECRET',str(s.pool.generate.call_args.args[1]))
            self.assertNotIn('SECRET',str(s.inputs)+str(s.trace))
            self.assertEqual(s.prepares,1)
            s.fault.assert_not_called()

    def test_branch_model_first(self):
        s=Synthetic().hook(ALT)
        s.harness_policy=Mock(side_effect=AssertionError())
        s.behaviors={'style':(Mock(),Mock())}
        s.stages=[dict(name='my_stage',point='prepare',after='',invoke=Mock(),fault=Mock())]
        self.assertEqual(s.play(ASK,ANSWER,text='之前聊过什么'),ANSWER)
        self.assertEqual(s.effects,[('find',{'q':'RESULT_SECRET'})])
        self.assertEqual(s.pool.generate.call_count,2)
        self.assertEqual([v.split('|')[1] for v in s.inputs],['start','choose','draft','review','wrap'])
        self.assertEqual(s.pool.generate.call_args.args[1]['remaining_steps'],0)
        s.harness_policy.assert_not_called()
        s.behaviors['style'][0].assert_not_called()
        s.stages[0]['invoke'].assert_not_called()
        s.fault.assert_not_called()
        s=Synthetic(hits=False).hook(ALT)
        self.assertEqual(s.play(ASK,ASK,ANSWER),ANSWER)
        self.assertEqual(s.pool.generate.call_count,3)
        self.assertEqual(len(s.effects),1)

    def test_reuse_selective(self):
        s=Synthetic().hook(lambda x:'take|blend' if x.split('|')[4]=='start' else 'end|done')
        s.behaviors={'style':(lambda x:'first:brief',Mock())}
        s.stages=[dict(name='my_stage',point='prepare',after='',invoke=lambda x:'density=5',fault=Mock())]
        s.harness_policy=Mock(return_value='keep')
        self.assertEqual(s.play(ANSWER),ANSWER)
        self.assertIn('stage_features',s.pool.generate.call_args.args[1])
        self.assertIn('reply_style',s.pool.generate.call_args.args[1])
        s.harness_policy.assert_called_once()
        s.fault.assert_not_called()

    def test_fault_before_generation_falls_back_once(self):
        for choice in ('stage|write','x|probe','x|run','x|done','alter|model','a|ask|extra',
                       'SECRET','start|next','x|next',None,Mock(side_effect=ValueError('SECRET'))):
            s=Synthetic().hook(lambda x:choice(x) if callable(choice) else choice)
            self.assertEqual(s.play(ANSWER),ANSWER)
            self.assertEqual(s.prepares,1)
            self.assertEqual(s.pool.generate.call_count,1)
            self.assertFalse(s.effects)
            s.fault.assert_called_once_with()
            self.assertNotIn('SECRET',str(s.trace))

    def test_fault_after_generation_does_not_buy_retry(self):
        for original,expected in [(ANSWER,ANSWER),(PASS,PASS),(ASK,PASS)]:
            s=Synthetic().hook(lambda x:'node|ask' if x.split('|')[4]=='start' else 'node|ask')
            self.assertEqual(s.play(original),expected)
            self.assertEqual(s.pool.generate.call_count,1)
            self.assertFalse(s.effects)
            s.fault.assert_called_once_with()
        s=Synthetic().hook(lambda x:'read|ask' if x.split('|')[4]=='start' else 'sent|run')
        write=dict(move='lookup',calls=[dict(op='write',marker='MODEL_SECRET')])
        self.assertEqual(s.play(write),PASS)
        self.assertEqual(s.effects,[('write',{'marker':'MODEL_SECRET'})])
        self.assertEqual(s.pool.generate.call_count,1)
        s.fault.assert_called_once_with()

    def test_ambiguous_receipts_and_time_limit(self):
        s=Synthetic()
        def attempt():
            s.effects.append(('once',{}))
            return dict(confirmed=False,reason='未确认'),'未确认'
        s.register('once','动作','等待回执',attempt)
        def choose(x):
            event=x.split('|')[4]
            return {'start':'first|ask','lookup':'check|run','data':'safe|final','answer':'end|done'}[event]
        s.hook(choose)
        self.assertEqual(s.play(dict(move='lookup',calls=[dict(op='once')]),ANSWER),ANSWER)
        self.assertEqual(s.inputs[2].split('|')[6],'miss')
        self.assertEqual(s.effects,[('once',{})])
        s=Synthetic()
        def expire(x):
            if x.split('|')[4]=='lookup':s.started-=31
            return 'first|ask' if x.split('|')[4]=='start' else 'do|run'
        s.hook(expire)
        self.assertEqual(s.play(ASK),PASS)
        self.assertFalse(s.effects)
        self.assertEqual(s.pool.generate.call_count,1)
        s.fault.assert_not_called()

    def test_revoke_after_tool(self):
        s=Synthetic()
        def cancel():
            s.active=False
            return [],'取消'
        s.register('cancel','观察','不可重试',cancel)
        s.hook(ALT)
        with self.assertRaises(ModelError):s.play(dict(move='lookup',calls=[dict(op='cancel')]))
        self.assertEqual(s.pool.generate.call_count,1)
        self.assertEqual(s.steps,1)
        s.fault.assert_not_called()

    def test_limits_and_cancellation(self):
        s=Synthetic()
        def stop(wire):
            s.active=False
            return 'draft|ask'
        s.hook(stop)
        with self.assertRaises(ModelError):s.play(ANSWER)
        s.pool.generate.assert_not_called()
        s.fault.assert_not_called()
        for tools in (True,False):
            s=Synthetic(tools=tools).hook(ALT)
            with self.assertRaises(ModelError):s.play(ModelError('budget'))
            s.fault.assert_not_called()
            self.assertEqual(s.pool.generate.call_count,1)
        s=Synthetic().hook(fp.demo()['code'])
        self.assertEqual(s.play(*[dict(move='lookup',calls=[dict(op='find',q=str(i))]) for i in range(6)]),PASS)
        self.assertLessEqual(s.pool.generate.call_count,4)
        self.assertLessEqual(len(s.effects),3)
        self.assertLessEqual(s.steps,10)


if __name__=='__main__':unittest.main()
