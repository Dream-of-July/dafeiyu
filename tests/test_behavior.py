"""Offline behavior contracts. No credentials, service, data, or real model."""
import copy
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock

sys.path.insert(0,str(Path(__file__).resolve().parent.parent))
from luo import agent_loop, behavior, tool_runtime, forge
from luo.model import ModelError


class Session(agent_loop.Session):
    def __init__(self,group=True,tools=True):
        self.active=True
        super().__init__(lambda:self.active)
        self.room='ROOM_SENTINEL' if group else None
        if tools:
            self.register('find','查找','演示',lambda:([dict(said='HIT_SENTINEL')],'命中'))
            self.register('request_tool','开发','不可由行为调用',Mock())
        self.behaviors={}
        self.wires=[]

    def prepare(self,body,images):
        self.before=list(body['recent'])

    def install(self,stage,code=None):
        code=code or behavior.recipe(stage)['code']
        def invoke(text):
            self.wires.append(text)
            return tool_runtime.run(code,text)
        self.behaviors[stage]=(invoke,Mock())


def sample(group=True):
    if not group:
        return dict(task='私聊',text='春天适合种花吗？',preferences={'topic':'PREF_SENTINEL'},
                    relationship='REL_SENTINEL',recent=[dict(human=str(i),answer='好') for i in range(6)])
    return dict(task='群聊',route='direct',speaker='NAME_SENTINEL',direct_text='春天适合种花吗？',
                text='TEXT_SENTINEL',is_july=False,local_style='EXISTING_HINT',
                room_context=dict(topic='EVIDENCE_SENTINEL'),state={'tone':'gentle'},
                recent=[dict(who='ID_SENTINEL',said=str(i)) for i in range(10)])


def exercise(session,payload,output=None,images=None):
    model=Mock()
    model.generate.return_value=output if output is not None else dict(move='answer',text='好呀！！！')
    reply=session.generate(model,'SYSTEM_SENTINEL',payload,images or [],100)
    return reply,model.generate


class Behaviors(unittest.TestCase):
    def test_catalog_and_isolation(self):
        stages=behavior.stages()
        self.assertEqual([item['action'] for item in stages],['context','style','finish'])
        for item in stages:
            key=item['action']
            with self.subTest(stage=key):
                forge.validate_spec('custom_demo',item['name'],item['help'])
                self.assertTrue(item['starter'])
                self.assertIn('solve',behavior.guide(key))
                tests=forge.vectors(behavior.cases(key),3,'behavior')
                self.assertEqual(len(tests),3)
                recipe=behavior.recipe(key)
                extra=forge.vectors(recipe['tests'],3,'behavior')
                self.assertTrue(3<=len(extra)<=5)
                self.assertTrue(behavior.examples(key))
                self.assertFalse({x['input'] for x in tests}&{x['input'] for x in extra})
                self.assertGreater(behavior.verify(key,recipe['code'],tests+extra),len(tests+extra))
                self.assertGreater(behavior.verify(key,recipe['code'],extra),len(extra))
                tests[0]['expected']='bad'
                self.assertNotEqual(behavior.cases(key)[0]['expected'],'bad')
                for fn in ('return "keep"','return "lookup"','return text','import os'):
                    with self.assertRaises(ValueError):behavior.verify(key,'def solve(text): '+fn,extra)
                for bad in (dict(input='真实内容',expected='keep'),
                    dict(input=extra[0]['input']+',send',expected='send'),
                    dict(input=extra[0]['input'],expected='read:direct')):
                    with self.assertRaises(ValueError):behavior.verify(key,recipe['code'],[bad])
        for fn in (behavior.guide,behavior.cases,behavior.examples,behavior.recipe):
            with self.assertRaises(ValueError):fn('unknown')
        with self.assertRaises(ValueError):behavior.verify('bad','',[])

    def test_real_pipeline(self):
        for group in (True,False):
            session=Session(group)
            for stage in ('context','style','finish'):session.install(stage)
            data=sample(group)
            orig=copy.deepcopy(data)
            reply,call=exercise(session,data,dict(move='answer',text='春天  很暖和\n\n\n好呀！！！',extra='SAFE'))
            call.assert_called_once()
            system,body,_,_=call.call_args.args
            self.assertTrue(system.startswith('SYSTEM_SENTINEL'))
            self.assertEqual(data,orig)
            self.assertEqual(session.before,data['recent'])
            self.assertLess(len(body['recent']),len(data['recent']))
            self.assertEqual(body['recent'],data['recent'][-len(body['recent']):])
            self.assertIn('reply_style',body)
            for name,value in data.items():
                if name!='recent':self.assertEqual(body[name],value)
            self.assertEqual(reply,dict(move='answer',text='春天 很暖和\n\n好呀！',extra='SAFE'))
            self.assertEqual(len(session.wires),3)
            self.assertNotIn('SENTINEL',str(session.wires)+str(session.trace))
            for wire in session.wires:
                self.assertTrue(wire.isascii())
                self.assertEqual(wire.split('|')[2],'group' if group else 'private')
            self.assertEqual(len(session.trace),3)
            session.tools['request_tool'].execute.assert_not_called()

    def test_programmable_depth(self):
        for depth in (3,5,8,9):
            s=Session()
            s.install('context','def solve(text):\n    return "tail:'+str(depth)+'"')
            data=sample()
            _,call=exercise(s,data)
            self.assertEqual(call.call_args.args[1]['recent'],data['recent'][-depth:])

    def test_preserve_evidence(self):
        for extra in (dict(quote={'said':'引用'}),dict(quoted_but_missing=True),
                      dict(direct_text='上次说了什么？'),dict(direct_text='那他呢？'),
                      dict(original_count=1),dict(previous_image=True),dict(missing=['图片']),
                      dict(missing_images=1),dict(route='follow'),dict(view_history={'a':1}),
                      dict(open='待核实'),dict(tool_results=[{'answer':'演示'}]),
                      dict(moderation_choices=['mute']),dict(direct_text='他之前提过吗？'),
                      dict(direct_text='哪件事？'),dict(direct_text='能不能再说一遍？')):
            s=Session()
            s.behaviors['context']=(lambda wire:'tail:3',Mock())
            data=dict(sample(),**extra)
            _,call=exercise(s,data)
            self.assertEqual(call.call_args.args[1]['recent'],data['recent'])
        s=Session()
        s.behaviors['context']=(lambda wire:'tail:3',Mock())
        _,call=exercise(s,sample(),images=['fake'])
        self.assertEqual(call.call_args.args[1]['recent'],sample()['recent'])

    def test_keep_corrections_and_boundaries(self):
        for group in (True,False):
            for earlier in ('请不要再提','更正一下','请叫我小花','不要把名字告诉别人','说错了','别再发了'):
                data=sample(group)
                data['recent'][0]['said' if group else 'human']=earlier
                session=Session(group)
                session.install('context')
                _,call=exercise(session,data)
                self.assertEqual(call.call_args.args[1]['recent'],data['recent'])

    def test_restore_context_on_lookup(self):
        s=Session()
        s.install('context')
        model=Mock()
        model.generate.side_effect=[dict(move='lookup',calls=[dict(op='find')]),dict(move='answer',text='答复')]
        data=sample()
        s.generate(model,'system',data,[],100)
        self.assertLess(len(model.generate.call_args_list[0].args[1]['recent']),len(data['recent']))
        self.assertEqual(model.generate.call_args.args[1]['recent'],data['recent'])
        self.assertEqual(model.generate.call_args.args[1]['tool_results'][0]['op'],'find')

    def test_every_menu_is_checked(self):
        for action,match in [('context','group|detail|long|9|'),('style','private|question|long|checked|'),
                             ('finish','group|detail|long|psb|')]:
            r=behavior.recipe(action)
            injected='    if "'+match+'" in text:\n        return "direct"\n'
            code=r['code'].replace('def solve(text):\n','def solve(text):\n'+injected)
            with self.assertRaises(ValueError):behavior.verify(action,code,r['tests'])

    def test_alternative_depth_policy(self):
        code="""def solve(text):
    f = text.split('|')
    menu = f[-1].split(',')
    if f[2] == 'private' and f[3] == 'chat' and f[4] == 'short' and f[5] == '6' and 'tail:3' in menu:
        return 'tail:3'
    if 'tail:8' in menu:
        return 'tail:8'
    return 'keep'
"""
        self.assertGreater(behavior.verify('context',code,behavior.cases('context')),90)

    def test_retrieval_untouched(self):
        s=Session()
        for stage in ('context','style','finish'):s.install(stage)
        s.harness_policy=lambda wire:'prefer:find' if 'prefer:find' in wire.split('|')[-1].split(',') else 'keep'
        model=Mock()
        model.generate.side_effect=[dict(move='lookup',calls=[dict(op='find')]),dict(move='answer',text='好呀！！！')]
        payload=dict(sample(),direct_text='上次说过什么？')
        result=s.generate(model,'system',payload,[],100)
        self.assertEqual(s.steps,1)
        self.assertEqual(len(model.generate.call_args_list),2)
        self.assertEqual(model.generate.call_args_list[0].args[1]['preferred_lookup'],'find')
        body=model.generate.call_args.args[1]
        self.assertEqual(body['recent'],payload['recent'])
        self.assertEqual(body['tool_results'][0]['result'][0]['said'],'HIT_SENTINEL')
        self.assertNotIn('SENTINEL',str(s.wires))
        self.assertEqual(result['move'],'answer')
        self.assertLessEqual(len(s.wires),3)
        self.assertEqual(body['remaining_steps'],6)

    def test_preserve_decisions_and_formatted_text(self):
        for reply in (dict(move='pass',text='好！！！'),dict(move='share',text='好！！！'),
                      dict(move='answer',text='原文！！！',public_index=1),dict(move='answer',text='好了！！！',moderation='release'),
                      dict(move='answer',text='“原话”！！！'),dict(move='answer',text='https://example.invalid！！！'),
                      dict(move='answer',text='[CQ:演示]！！！'),dict(move='answer',text='原文：保留！！！'),
                      dict(move='answer',text='你'*2000+'！！！'),dict(move='answer',text='好的  朋友！',signal='boundary'),
                      dict(move='invalid',text='好！！！'),dict(move='answer',text=123)):
            s=Session()
            s.install('finish')
            self.assertEqual(exercise(s,sample(),reply)[0],reply)
        s=Session()
        s.install('finish')
        raw=dict(move='answer',text='好呀！！！')
        self.assertEqual(exercise(s,dict(sample(),direct_text='原样复述'),raw)[0],raw)

    def test_fault_and_guard(self):
        for stage in ('context','style','finish'):
            for invalid in ('ignore',None,'tail:0','read:direct','SECRET_SENTINEL',[]):
                s=Session()
                fault=Mock()
                s.behaviors[stage]=(lambda wire:invalid,fault)
                out,call=exercise(s,sample())
                fault.assert_called_once_with()
                self.assertEqual(out['text'],'好呀！！！')
                self.assertNotIn('reply_style',call.call_args.args[1])
                self.assertEqual(call.call_args.args[1]['recent'],sample()['recent'])
                self.assertNotIn('SENTINEL',str(s.trace))
            s=Session()
            s.behaviors[stage]=(Mock(side_effect=RuntimeError('SECRET_SENTINEL')),Mock())
            out,_=exercise(s,sample())
            self.assertEqual(out['text'],'好呀！！！')
            self.assertNotIn('SENTINEL',str(s.trace))
            s=Session()
            def cancel(wire):
                s.active=False
                return 'keep'
            s.behaviors[stage]=(cancel,Mock())
            with self.assertRaises(ModelError):exercise(s,sample())

    def test_install_reload_revert_offline(self):
        import time
        import test_forge
        from luo import research
        c=test_forge.Lifecycle()
        c.setUp()
        self.addCleanup(c.doCleanups)
        for stage in behavior.stages():
            c.f.extend('behavior',stage['action'],local=True)
        self.assertEqual(c.pool.bodies,[])
        self.assertEqual(c.f.snapshot()['used'],0)
        c.reload()
        self.assertEqual(len(c.f.snapshot()['tools']),3)
        def make():
            return research.Tools(c.app,'101',int(time.time()),'fixture',lambda:True,room='42')
        s=make()
        out,call=exercise(s,sample())
        self.assertEqual(out['text'],'好呀！')
        self.assertEqual(len(call.call_args.args[1]['recent']),4)
        self.assertIn('reply_style',call.call_args.args[1])
        self.assertEqual(c.f.snapshot()['used'],0)
        self.assertNotIn('SENTINEL',str(c.f.data))
        self.assertEqual(s.steps,0)
        item=next(t for t in c.f.snapshot()['tools'] if t['action']=='finish')
        c.f.revert(item['key'],item['version'])
        out,call=exercise(make(),sample())
        self.assertEqual(out['text'],'好呀！！！')
        self.assertIn('reply_style',call.call_args.args[1])
        c.app.settings['auto']=False
        s=make()
        self.assertFalse(getattr(s,'behaviors',None))
        _,call=exercise(s,sample())
        self.assertNotIn('reply_style',call.call_args.args[1])
        self.assertEqual(call.call_args.args[1]['recent'],sample()['recent'])

    def test_tool_free_and_old_path(self):
        s=Session(tools=False)
        del s.behaviors
        data=sample()
        _,call=exercise(s,data)
        call.assert_called_once_with('SYSTEM_SENTINEL'+agent_loop.capabilities(),data,[],100)
        s=Session(tools=False)
        s.install('finish')
        out,call=exercise(s,data)
        self.assertEqual(out['text'],'好呀！')
        self.assertNotIn('toolbox',call.call_args.args[1])
        self.assertEqual(s.steps,0)


if __name__=='__main__':unittest.main()
