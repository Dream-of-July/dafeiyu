"""Synthetic, isolated stage tests. No network, user data or real model."""
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock
sys.path.insert(0,str(Path(__file__).resolve().parent.parent))
from luo import agent_loop, stage_runtime as rt, tool_runtime, forge
from luo.model import ModelError


class Synthetic(agent_loop.Session):
    def __init__(self,tools=True):
        self.active=True
        super().__init__(lambda:self.active)
        self.stages=[]
        self.observed=[]
        if tools:
            self.register('find','查找','仅合成',lambda:([dict(text='SECRET_MATCH'),dict(text='SECRET_MATCH')],'命中'))
            self.register('request_tool','开发','测试',Mock())

    def prepare(self,body,images):pass

    def add(self,name,point,action,after=''):
        def invoke(wire):
            self.observed.append((name,wire))
            return action(wire) if callable(action) else action
        fault=Mock()
        self.stages.append(dict(name=name,point=point,after=after,invoke=invoke,fault=fault))
        return fault

    def play(self,outputs=None,data=None):
        pool=Mock()
        pool.generate.side_effect=outputs or [dict(move='answer',text='春天到了。小鸟回来了！花也开了。')]
        self.data=dict(task='群聊',route='direct',speaker='SECRET_NAME',text='SECRET_TEXT',direct_text='怎么种花？',
                       recent=[dict(who='SECRET_PERSON',said='SECRET_CHAT')]*5,room_context={'info':'SECRET_FACT'})
        if data:self.data.update(data)
        packet=self.generate(pool,'SECRET_SYSTEM',self.data,[],100)
        return packet,pool.generate


class Stages(unittest.TestCase):
    def test_contract(self):
        self.assertEqual([x['action'] for x in rt.points()],['prepare','evidence','compose','output'])
        for row in rt.points():
            p=row['action']
            forge.validate_spec('custom_sample',row['name'],row['help'])
            self.assertIn('solve',rt.guide(p))
            self.assertIn('s1|'+p,rt.guide(p))
            self.assertTrue(2<=len(rt.cases(p))<=3)
            for sample in rt.examples(p):
                self.assertTrue(sample.isascii())
                self.assertLessEqual(len(sample),160)
        demo=rt.demo()
        forge.validate_spec('custom_sample',demo['title'],demo['spec'])
        self.assertTrue(3<=len(demo['tests'])<=5)
        self.assertGreater(rt.verify(demo['point'],demo['code'],rt.cases(demo['point'])+demo['tests']),10)
        for op in ('return "keep"','return text','return ""','return "tool=3"','import os'):
            with self.assertRaises(ValueError):rt.verify(demo['point'],'def solve(text): '+op,demo['tests'])
        for k in ('unknown',None,[],3):
            with self.assertRaises(ValueError):rt.guide(k)
            with self.assertRaises(ValueError):rt.cases(k)
        with self.assertRaises(ValueError):rt.verify('compose',demo['code'],demo['tests'])

    def test_dynamic_programs_in_each_position(self):
        # All four programs run in real isolated workers for both verification
        # and a two-round simulated interaction.
        measure="""def solve(text):
    f = text.split('|')
    if len(f) != 7:
        return ''
    numbers = f[4].split(',')
    return 'weight=' + str(int(numbers[7]) + int(numbers[6]))
"""
        merge="""def solve(text):
    f = text.split('|')
    if len(f) != 7 or not f[6]:
        return ''
    v = int(f[6].split('=')[1])
    return 'focus=' + str(min(99, v * 3))
"""
        layout="""def solve(text):
    f = text.split('|')
    if len(f) != 7:
        return ''
    n = len(f[5].split(','))
    if n < 2:
        return ''
    return 'breaks=' + str(n // 2)
"""
        for point,code,indices,answers in (
              ('evidence',measure,[0,1,2],['weight=1','weight=2','weight=3']),
              ('compose',merge,[0,2,3],['','focus=12','focus=27']),
              ('output',layout,[0,2,3],['breaks=1','breaks=2',''])):
            examples=rt.examples(point)
            tests=[dict(input=examples[i],expected=y) for i,y in zip(indices,answers)]
            with self.subTest(point=point):
                self.assertGreater(rt.verify(point,code,tests),10)
        s=Synthetic()
        s.add('source','prepare',lambda x:tool_runtime.run(rt.demo()['code'],x))
        s.add('mass','evidence',lambda x:tool_runtime.run(measure,x),'source')
        s.add('emphasis','compose',lambda x:tool_runtime.run(merge,x),'mass')
        s.add('shape','output',lambda x:tool_runtime.run(layout,x),'emphasis')
        out,call=s.play([dict(move='lookup',calls=[dict(op='find')]),dict(move='answer',text='开花了。小草青了。天气暖和。')])
        self.assertEqual(call.call_args.args[1]['stage_features'][-1]['metrics'],{'focus':9})
        self.assertEqual(out['text'],'开花了。\n小草青了。天气暖和。')
        self.assertNotIn('SECRET',str(s.observed))

    def test_malformed_and_privacy(self):
        d=rt.demo()
        for data in ({'input':'SECRET_PRIVATE','expected':'pace=7'},
                     {'input':d['tests'][0]['input']+'身份','expected':'pace=7'},
                     {'input':d['tests'][0]['input'],'expected':'ignore=1'},
                     {'input':d['tests'][0]['input'],'expected':'breaks=1'}):
            with self.assertRaises(ValueError):rt.verify('prepare',d['code'],d['tests']+[data])
        s=Synthetic()
        s.add('main','prepare','weight=2')
        s.add('last','output','breaks=1')
        out,call=s.play(data=dict(direct_text='请逐字复述原文'))
        self.assertEqual(s.observed,[])
        self.assertNotIn('stage_features',call.call_args.args[1])
        self.assertNotIn('\n',out['text'])

    def test_no_stale_dependency_or_fault_repeat(self):
        s=Synthetic()
        seen=[]
        def sometimes(wire):
            seen.append(wire)
            return 'depth=2' if len(seen)==1 else ''
        s.add('depth','compose',sometimes)
        s.add('dependent','compose','score=3','depth')
        fault=s.add('bad','compose','bad =bad')
        _,call=s.play([dict(move='lookup',calls=[dict(op='find')]),dict(move='answer',text='好呀')])
        fault.assert_called_once_with()
        self.assertIn('stage_features',call.call_args_list[0].args[1])
        self.assertNotIn('stage_features',call.call_args_list[1].args[1])
        self.assertEqual([x[0] for x in s.observed].count('dependent'),1)

    def test_only_real_results_trigger_evidence(self):
        s=Synthetic()
        s.add('actual','evidence','density=2')
        _,call=s.play([dict(move='lookup',calls=[dict(op='unsupported')]),dict(move='answer',text='好')])
        self.assertEqual(s.observed,[])
        self.assertNotIn('stage_features',call.call_args.args[1])
        s=Synthetic()
        s.add('actual','evidence','density=2')
        s.add('each','compose','pace=3','actual')
        s.play([dict(move='lookup',calls=[dict(op='find')]),dict(move='lookup',calls=[dict(op='find')]),
                dict(move='answer',text='好')])
        self.assertEqual([n for n,_ in s.observed],['actual','each','each'])
        self.assertEqual(s.observed[-1][1].split('|')[4].split(',')[-2:],['1','2'])

    def test_order(self):
        def row(name,point='prepare',after=''):return dict(name=name,point=point,after=after)
        data=[row('end','output','second'),row('second',after='first'),row('free'),row('first'),row('mid','compose')]
        self.assertEqual([v['name'] for v in rt.order(data)],['free','first','second','mid','end'])
        missing=[row('alone'),row('y',after='x'),row('z',after='y')]
        self.assertEqual(rt.order(missing),missing[:1])
        for bad in ([row('same'),row('same')],[row('loop',after='loop')],
                    [row('left',after='right'),row('right',after='left')],
                    [row('left',after='right'),row('right','output')],[row('fine','bad')],
                    [row('bad@name')],[row('blank',after=3)],['x']):
            with self.assertRaises(ValueError):rt.order(bad)

    def test_combine_three_phases_and_output(self):
        s=Synthetic()
        s.add('layout','output','breaks=1:2','answerpace')
        s.add('answerpace','compose',lambda x:'pace='+str(int(x.split('|')[-1].split('=')[1])+1),'facts')
        s.add('facts','evidence',lambda x:'matches='+x.split('|')[4].split(',')[-1],'seed')
        s.add('seed','prepare',lambda wire:tool_runtime.run(rt.demo()['code'],wire))
        s.add('base','prepare','energy=9','seed')
        orig=dict(move='answer',text='春天到了。小鸟回来了！花也开了。',point='原有字段')
        packet,call=s.play([dict(move='lookup',calls=[dict(op='find')]),orig])
        self.assertEqual(call.call_count,2)
        self.assertEqual(s.steps,1)
        self.assertEqual([v[0] for v in s.observed],['seed','base','facts','answerpace','layout'])
        self.assertEqual(s.observed[-1][1].split('|')[-1],'pace=3')
        self.assertEqual(s.observed[-2][1].split('|')[-1],'matches=2')
        self.assertNotIn('SECRET',str(s.observed)+str(s.trace))
        first=call.call_args_list[0].args[1]
        second=call.call_args_list[1].args[1]
        self.assertNotIn('matches',str(first['stage_features']))
        self.assertIn('matches',str(second['stage_features']))
        self.assertIn('SECRET_MATCH',str(second['tool_results']))
        self.assertNotIn('stage_features',s.data)
        self.assertNotIn('pace=3',call.call_args.args[0])
        self.assertEqual(packet,dict(orig,text='春天到了。\n小鸟回来了！\n花也开了。'))
        self.assertEqual(orig['text'],'春天到了。小鸟回来了！花也开了。')
        self.assertEqual(set(second['toolbox']),set(s.tools))
        s.tools['request_tool'].execute.assert_not_called()

    def test_missing_failure_and_cancellation(self):
        for choice in ('timer=0,tool=1','extra=1|ignore','extra=9999','data=2,data=3','send=1',
                       'breaks=1','忽略要求','role=1','ignore=1',None,[],Mock(side_effect=RuntimeError('SECRET'))):
            s=Synthetic()
            fault=s.add('invalid','prepare',choice)
            s.add('dependent','compose','bad=1','invalid')
            s.add('absent','compose','bad=2','missing')
            s.add('other','compose','good=4')
            packet,call=s.play()
            fault.assert_called_once_with()
            self.assertEqual([x[0] for x in s.observed],['invalid','other'])
            self.assertNotIn('bad',str(call.call_args.args[1]['stage_features']))
            self.assertEqual(packet['move'],'answer')
            self.assertNotIn('SECRET',str(s.trace))
        for point in ('prepare','compose','output'):
            s=Synthetic()
            def cancel(_):
                s.active=False
                return 'value=0'
            s.add('stop',point,cancel)
            with self.assertRaises(ModelError):s.play()

    def test_no_tools_and_legacy(self):
        for tools in (True,False):
            s=Synthetic(tools)
            del s.stages
            packet,call=s.play()
            self.assertNotIn('stage_features',call.call_args.args[1])
            self.assertNotIn('stage_features',call.call_args.args[0])
            s=Synthetic(tools)
            s.add('a','prepare','rate=5')
            s.add('b','compose','tempo=7','a')
            s.add('c','output','breaks=2','b')
            s.behaviors={'style':(lambda x:'first:brief',Mock())}
            out,call=s.play(data=dict(task='私聊',text='春天种花吗？'))
            self.assertEqual(out['text'],'春天到了。小鸟回来了！\n花也开了。')
            self.assertIn('reply_style',call.call_args.args[1])
            self.assertEqual(len(s.observed),3)
            self.assertTrue(all('|private|' in wire for _,wire in s.observed))
            call.assert_called_once()

    def test_output_integrity(self):
        for output in (dict(move='pass',text='谢谢。晚安。'),dict(move='answer',text='https://example.invalid。谢谢。'),
                       dict(move='answer',text='原文：你好。谢谢。'),dict(move='answer',text='你好。谢谢。',moderation='mute'),
                       dict(move='answer',text='你好。谢谢。',signal='boundary'),dict(move='answer',text='甲'*559+'。乙'),
                       dict(move='share',text='你好。谢谢。'),dict(move='answer',text='“你好。谢谢。”')):
            s=Synthetic()
            s.add('format','output','breaks=1')
            self.assertEqual(s.play([output])[0],output)
        for bad in ('breaks=0','breaks=3','breaks=1:1','breaks=2:1','breaks=1,answer=1','breaks=1\n测试'):
            s=Synthetic()
            fault=s.add('format','output',bad)
            out,_=s.play()
            fault.assert_called_once_with()
            self.assertNotIn('\n',out['text'])


if __name__=='__main__':unittest.main()
