"""Simulated sessions and real isolated policy execution. No live model or user data."""
from pathlib import Path
import sys,unittest
from types import SimpleNamespace
from unittest.mock import Mock
sys.path.insert(0,str(Path(__file__).resolve().parent.parent))
from luo import harness_policy as hp, tool_runtime, agent_loop
from luo.model import ModelError

SOURCE="""def solve(text):
    p=text.split('|')
    menu=p[-1].split(',')
    if 'read:recent' in menu:
        return 'read:recent'
    if 'stop' in menu:
        return 'stop'
    if 'prefer:find' in menu:
        return 'prefer:find'
    return 'keep'
"""

class Synthetic(agent_loop.Session):
    room='r'
    def __init__(self):
        self.ok=True
        super().__init__(lambda:self.ok)
        self.reads=[]
        self.writes=[]
        self.register('request_tool','开发','拒绝自动调用',lambda **kw:self.writes.append(kw))
        self.register('custom_demo','自定义','拒绝自动调用',lambda **kw:self.writes.append(kw))
        for op in ('groups','find','recent','topics','around','direct','image_match','public','member'):
            def read(k=op,**kw):
                self.reads.append((k,kw))
                return [{'ref':2,'text':'RESULT_SENTINEL'}],'命中'
            self.register(op,op,'spec',read)
        self.policy_fault=Mock()
    def prepare(self,body,images):
        pass

class Policies(unittest.TestCase):
    def run_session(self,s,outputs,text='大肥鱼，之前说了什么 PRIVATE_SENTINEL'):
        model=Mock()
        model.generate.side_effect=outputs
        result=s.generate(model,'模板',dict(task='群聊',text=text),[],100)
        return result,model

    def test_real_code(self):
        n=hp.verify(SOURCE,hp.CASES+[{'input':'v1|group|history|0|none|keep,read:recent,prefer:find','expected':'read:recent'}])
        self.assertGreater(n,10)
        for source in ('def solve(text): return "keep"', 'def solve(text): return "read:direct"',
                       'def solve(text): return "stop"', 'def solve(text): return "request_tool"',
                       'def solve(text): return "read:recent,stop"', 'import os\ndef solve(text): return text'):
            with self.subTest(source=source):
                with self.assertRaises(ValueError):hp.verify(source,hp.CASES)
        with self.assertRaises(ValueError):
            hp.verify(SOURCE,[dict(input='v1|group|chat|0|none|keep',expected='stop')])
        with self.assertRaises(ValueError):
            hp.verify(SOURCE,[dict(input='v1|group|history|0|none|keep,read:request_tool',expected='keep')])

    def test_read_scope_and_redaction(self):
        s=Synthetic()
        calls=[]
        def policy(x):
            calls.append(x)
            return tool_runtime.run(SOURCE,x)
        s.harness_policy=policy
        result,m=self.run_session(s,[{'move':'lookup','calls':[{'op':'find','q':'例子'}]},{'move':'answer','text':'好'}])
        self.assertEqual(result['move'],'answer')
        self.assertEqual(s.reads[0],('recent',{'scope':1,'hours':2}))
        self.assertEqual(len(s.reads),2)
        self.assertEqual(s.writes,[])
        self.assertEqual(m.generate.call_args.args[1]['remaining_steps'],0)
        self.assertIn('RESULT_SENTINEL',str(m.generate.call_args.args[1]['tool_results']))
        self.assertNotIn('SENTINEL',str(calls))
        self.assertNotIn('request_tool',str(calls))
        self.assertNotIn('custom_demo',str(calls))
        self.assertNotIn('read:direct',str(calls))
        s.policy_fault.assert_not_called()

    def test_priority(self):
        s=Synthetic()
        s.harness_policy=lambda x:'prefer:find'
        _,m=self.run_session(s,[dict(move='answer')])
        data=m.generate.call_args.args[1]
        self.assertEqual(next(iter(data['toolbox'])),'find')
        self.assertEqual(set(data['toolbox']),set(s.tools))
        self.assertEqual(s.reads,[])
        self.assertEqual(s.writes,[])

    def test_illegal_protocol(self):
        for invalid in ('read:direct','request_tool','read:request_tool','stop','read:recent|scope=0',None):
            s=Synthetic()
            s.harness_policy=lambda x:invalid
            result,m=self.run_session(s,[dict(move='answer')])
            self.assertEqual(result['move'],'answer')
            self.assertEqual(s.writes+s.reads,[])
            s.policy_fault.assert_called_once_with()

    def test_failure_or_absence(self):
        old=Synthetic()
        _,original=self.run_session(old,[dict(move='answer')])
        broken=Synthetic()
        broken.harness_policy=Mock(side_effect=RuntimeError('SENSITIVE_EXCEPTION'))
        _,fallback=self.run_session(broken,[dict(move='answer')])
        self.assertEqual(original.generate.call_args,fallback.generate.call_args)
        self.assertNotIn('SENSITIVE_EXCEPTION',str(broken.trace))
        broken.policy_fault.assert_not_called()

    def test_stop_cannot_trigger_write(self):
        s=Synthetic()
        s.harness_policy=lambda x:'stop' if ',stop' in x else 'keep'
        out,_=self.run_session(s,[dict(move='lookup',calls=[dict(op='find',q='词语')]),
                                  dict(move='lookup',calls=[dict(op='request_tool')])])
        self.assertEqual(out['move'],'pass')
        self.assertFalse(s.writes)

    def test_revoke_and_bound(self):
        s=Synthetic()
        def cancel(x):
            s.ok=False
            return 'read:recent'
        s.harness_policy=cancel
        with self.assertRaises(ModelError):self.run_session(s,[dict(move='answer')])
        self.assertEqual(s.reads+s.writes,[])
        s=Synthetic()
        s.steps=24
        s.harness_policy=Mock(return_value='read:recent')
        _,m=self.run_session(s,[dict(move='answer')])
        s.harness_policy.assert_not_called()
        self.assertEqual(m.generate.call_args.args[1]['remaining_steps'],0)

    def test_scope_preflight_can_still_check_picture(self):
        s=Synthetic()
        s.room=None
        def preflight(body,images):
            s.events.extend(s.run([dict(op='groups')]))
        s.prepare=preflight
        s.harness_policy=lambda wire:'read:image_match' if 'read:image_match' in wire.split('|')[-1].split(',') else 'keep'
        m=Mock()
        m.generate.return_value={'move':'answer'}
        s.generate(m,'',{'text':'这张截图属于哪个群'},['fixture'],100)
        self.assertEqual(s.reads,[('groups',{}),('image_match',{})])
        self.assertEqual(s.steps,2)
        self.assertFalse(s.writes)

    def test_private_no_group_prefetch(self):
        s=Synthetic()
        s.room=None
        s.harness_policy=lambda wire:'read:recent'
        self.run_session(s,[dict(move='answer')])
        s.policy_fault.assert_called_once_with()
        self.assertEqual(s.reads,[])

    def test_missing_capability(self):
        s=Synthetic()
        del s.tools['recent']
        s.harness_policy=lambda wire:'read:recent'
        self.run_session(s,[dict(move='answer')])
        s.policy_fault.assert_called_once_with()
        self.assertFalse(s.reads)

if __name__=='__main__':unittest.main()
