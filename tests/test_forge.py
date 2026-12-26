"""No QQ, no real account, no network. All source and examples here are synthetic."""
import json, tempfile, threading, unittest, time
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import patch
from luo import forge, research
from luo.model import ModelError

KEY='custom_flip'
BASE=dict(key=KEY,title='翻转文字',spec='将输入文字逆序输出，空串返回空串')
def cases(*items):return [dict(input=x,expected=x[::-1]) for x in items]
def draft(code='return text[::-1]'):
    return dict(code='def solve(text):\n    '+code,tests=cases('cd','123','松鼠'))
class Stub:
    def __init__(self):self.responses=[];self.bodies=[]
    def generate(self,system,payload,images,now):
        if not self.guard():raise ModelError('interrupted')
        self.before_attempt()
        self.bodies.append(payload)
        val=self.responses.pop(0)
        return val() if callable(val) else val
class Lifecycle(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory();self.addCleanup(tmp.cleanup)
        self.pool=Stub()
        self.app=NS(home=Path(tmp.name),bot='100',rooms=['42','43'],stop=threading.Event(),halt=threading.Event(),
            paused=False,settings={'auto':True},controls={'lookup':'adaptive'},plan=True,
            private_allowed=lambda uid:True,live_allowed=lambda room:True,
            transport=NS(connected=True,generation=1),session={'lane':'local'},
            live=NS(_pending={},last_received=0),inbox=NS(_pending=set(),_accepting=True,contacts={'101':{},'102':{}}))
        self.reload()
    def reload(self):
        self.f=self.app.forge=forge.Forge(self.app,lambda:self.pool)
    def build(self,packet=None,**opts):
        self.f.request(**BASE,examples=cases('ab',''),**opts)
        packet=packet or draft()
        if self.f.snapshot()['tools']:packet=dict(packet,tests=cases('new','case','二版'))
        self.pool.responses.append(packet)
        self.f.work_one()
    def test_first_publish_persistence(self):
        self.build()
        self.reload()
        self.assertEqual(self.f.snapshot()['tools'][0]['version'],1)
        self.assertEqual(self.f.invoke(KEY,1,'甲乙'),'乙甲')
        self.assertEqual(self.f.snapshot()['tools'][0]['calls'],1)
        self.assertNotIn('code',self.f.snapshot()['jobs'][0])
    def test_a_build_leaves_a_place_for_replies(self):
        self.build()
        self.assertIs(self.pool.background,True)
    def test_fault_rolls_back_and_queues_one_repair(self):
        self.build()
        self.build(draft('if text == "broken":\n        return str(1 // 0)\n    return text[::-1]'))
        self.assertEqual(self.f.snapshot()['tools'][0]['version'],2)
        with self.assertRaises(forge.Refused):self.f.invoke(KEY,2,'broken')
        self.reload()
        self.assertEqual(self.f.snapshot()['tools'][0]['version'],1)
        self.assertEqual(self.f.invoke(KEY,1,'abc'),'cba')
        self.assertEqual(self.f.snapshot()['jobs'][0]['source'],'自动修复')
        self.assertEqual(self.f.snapshot()['jobs'][1]['status'],'rolled_back')
        self.pool.responses.append(dict(draft(),tests=cases('额外','repair','ok')))
        self.f.work_one()
        self.assertEqual(self.f.snapshot()['tools'][0]['version'],3)
        self.assertEqual(self.f.invoke(KEY,3,'broken'),'nekorb')
    def test_gates(self):
        self.build(draft('return text'))
        self.assertFalse(self.f.snapshot()['tools'])
        self.pool.responses.append(draft())
        self.f.work_one()
        self.assertEqual(self.f.snapshot()['jobs'][0]['attempts'],2)
        self.assertEqual(self.f.invoke(KEY,1,'abc'),'cba')
        self.build(draft('return "wrong" if text == "ab" else text[::-1]'))
        self.pool.responses.append(draft('return text'))
        self.f.work_one()
        self.assertEqual(self.f.snapshot()['jobs'][0]['status'],'failed')
        self.assertEqual(self.f.invoke(KEY,1,'abc'),'cba')
    def test_toolbox_discovery_private_and_group(self):
        def session(uid='101',room=None):
            return research.Tools(self.app,uid,int(time.time()),'fake',lambda:True,room=room)
        event=dict(op='request_tool',**BASE,examples=cases('ab',''))
        self.assertTrue(session().run([event]))
        self.pool.responses.append(draft());self.f.work_one()
        action=[dict(op=KEY,text='abc')]
        self.assertIn('cba',str(session().run(action)))
        self.assertNotIn(KEY,session('102').tools)
        self.assertNotIn(KEY,session(room='42').tools)
        self.f.configure(False,3)
        self.assertNotIn(KEY,session().tools)
        self.assertNotIn('request_tool',session().tools)
    def test_windows_takes_no_order_that_it_could_never_finish(self):
        def tools():
            return research.Tools(self.app,'101',int(time.time()),'fake',lambda:True,room='42').tools
        orders={'request_tool','learn_extension','design_extension'}
        self.assertLessEqual(orders|{'snow_docs'},set(tools()))
        self.app.native_runtime=object()
        self.assertFalse(orders&set(tools()))
        self.assertIn('snow_docs',tools())
        with self.assertRaisesRegex(forge.Refused,'Windows'):self.f.request(**BASE)
        self.assertFalse(self.f.snapshot()['jobs'])
    def test_autonomous_pick_to_invocation(self):
        self.f.discover()
        self.pool.responses.extend([dict(**BASE,tests=cases('ab','','aa')),draft()])
        self.f.work_one()
        self.assertFalse(self.f.snapshot()['tools'])
        self.f.work_one()
        self.assertEqual(self.f.snapshot()['used'],2)
        self.assertEqual(self.f.snapshot()['jobs'][0]['source'],'自主选题')
        self.assertNotIn('recent',self.pool.bodies[0])
        self.assertNotIn('aa',str(self.pool.bodies[1]))
        s=research.Tools(self.app,'102',int(time.time()),'fake',lambda:True,room='42')
        self.assertIn('cba',str(s.run([dict(op=KEY,text='abc')])))
        self.f.revert(KEY,1)
        self.assertFalse(s.allowed())
        self.assertFalse(self.f.snapshot()['tools'])
        self.assertEqual(s.run([dict(op=KEY,text='d')]),[])
    def test_group_scope_survives_owner_upgrade(self):
        self.build(origin=self.f._scope('42','101'))
        self.build()
        self.assertEqual(self.f.snapshot()['tools'][0]['version'],2)
        def session(r):
            return research.Tools(self.app,'101',int(time.time()),'fake',lambda:True,room=r)
        self.assertIn(KEY,session('42').tools)
        self.assertNotIn(KEY,session('43').tools)
        self.assertNotIn(KEY,session(None).tools)
        self.assertEqual(self.f.snapshot()['tools'][0]['scope'],'原会话')
        with self.assertRaises(forge.Refused):self.f.revert(KEY,1)
        self.f.revert(KEY,2)
        self.assertEqual(self.f.snapshot()['tools'][0]['version'],1)
    def test_no_permission_or_private_context_in_builder(self):
        # No keyword bans any more: only type, length and invisible control characters are checked.
        for title in ('读取文件','私信转发','发消息','手机号','代码@某人'):
            forge.validate_spec(KEY,title,BASE['spec'])
        forge.validate_spec(KEY,'接口查询','调用接口查询编号 123456 的状态并发送结果')
        for title in ('零宽\u200b字符','x','标题'*10):
            with self.assertRaises(forge.Refused):self.f.request(**dict(BASE,title=title))
        self.assertEqual(self.f.snapshot()['used'],0)
        self.f.request(**BASE,examples=cases('ab',''),origin=self.f._scope(None,'101'))
        self.app.inbox._accepting=False
        self.f.work_one()
        self.assertFalse(self.pool.bodies)
        self.assertFalse(self.f.snapshot()['tools'])
        self.assertEqual(self.f.snapshot()['jobs'][0]['status'],'failed')
    def test_cancel_while_building_never_publishes(self):
        def stop():
            self.f.configure(False,4)
            self.f.configure(True,4)
            return draft()
        self.f.request(**BASE,examples=cases('ab',''))
        self.pool.responses.append(stop)
        self.f.work_one()
        self.assertFalse(self.f.snapshot()['tools'])
        self.assertEqual(self.f.snapshot()['jobs'][0]['status'],'stopped')
    def test_no_charge_for_waiting_and_no_retry_over_cap(self):
        self.f.configure(True,1)
        with self.assertRaises(forge.Refused):self.f.discover()
        # A busy room no longer pauses a build.
        self.app.live._pending={'busy':True}
        self.build(draft('return text'))
        self.assertEqual(self.f.snapshot()['used'],1)
        self.app.live._pending={}
        self.f.work_one()
        self.reload()
        self.assertEqual(self.f.snapshot()['used'],1)
        with self.assertRaises(forge.Refused):self.f.request(**BASE)
        self.assertEqual(self.f.snapshot()['jobs'][0]['status'],'failed')
    def test_unrecoverable_first_version(self):
        self.build(draft('if text == "bad":\n        return str(2 // 0)\n    return text[::-1]'))
        with self.assertRaises(forge.Refused):self.f.invoke(KEY,1,'bad',preview=True)
        self.assertTrue(self.f.snapshot()['tools'])
        with self.assertRaises(forge.Refused):self.f.invoke(KEY,1,'bad')
        self.assertFalse(self.f.snapshot()['tools'])
        self.assertEqual(self.f.snapshot()['jobs'][1]['status'],'rolled_back')
        self.assertEqual(self.f.snapshot()['jobs'][0]['source'],'自动修复')
    def test_transient_failure_preserves_active(self):
        self.build()
        with patch.object(forge.tool_runtime,'run',side_effect=[forge.tool_runtime.RuntimeFault('工具运行超时'),'x']):
            with self.assertRaises(forge.Refused):self.f.invoke(KEY,1,'x')
        self.assertEqual(self.f.invoke(KEY,1,'abc'),'cba')
    def test_a_busy_mac_does_not_take_a_good_tool_down(self):
        for fault in (forge.tool_runtime._TIMEOUT,forge.tool_runtime._FAILED):
            self.setUp();self.build()
            slow=patch.object(forge.tool_runtime,'check',side_effect=forge.tool_runtime.RuntimeFault(fault))
            with slow as run:
                self.f.audit()
                self.assertGreater(run.call_count,1)               # tried again at once
                self.f.audit()
                with self.assertRaises(forge.Refused) as caught:self.f.invoke(KEY,1,'abc')
            self.assertNotIn('撤回',str(caught.exception))
            self.assertEqual(self.f.snapshot()['tools'][0]['version'],1)
            self.assertEqual(len(self.f.snapshot()['jobs']),1)
            self.assertEqual(self.f.invoke(KEY,1,'abc'),'cba')
            self.f.audit()
            with slow:
                for left in (1,1,0):                               # really stuck: three audits in a row
                    self.f.audit()
                    self.assertEqual(len(self.f.snapshot()['tools']),left)
    def test_an_audit_still_takes_a_wrong_tool_down_at_once(self):
        self.build()
        self.f.data['jobs'][0]['code']='def solve(text):\n    return "broken"'
        self.f.audit()
        self.assertFalse(self.f.snapshot()['tools'])
    def test_a_full_disk_stops_tools_only_until_it_can_save_again(self):
        self.build()
        with patch.object(forge.emoji_library,'_write',side_effect=OSError(28,'full')):
            with self.assertRaises(forge.Refused):self.f.request(**BASE,examples=cases('ab',''))
            self.assertEqual(len(self.f.snapshot()['jobs']),1)
            self.assertFalse(self.f.enabled())
            self.assertFalse(self.f.snapshot()['enabled'])
            self.assertIn('保存失败',self.f.snapshot()['reason'])
        waits=iter([False,True])
        self.app.halt.wait=lambda seconds:next(waits)
        self.app.meter_gate=threading.Lock()
        with patch.object(self.f,'work_one'):self.f.run()
        self.assertTrue(self.f.snapshot()['enabled'])
        self.assertEqual(self.f.invoke(KEY,1,'abc'),'cba')
    def test_one_failed_write_does_not_strand_the_build_in_progress(self):
        real=forge.emoji_library._write
        for bad in range(1,5):
            self.setUp()
            self.app.meter_gate=threading.Lock()
            self.f.request(**BASE,examples=cases('ab',''))
            self.pool.responses.extend([draft(),draft()])
            writes=iter(range(1,99))
            def write(*args):
                if next(writes)==bad:raise OSError(28,'full')
                return real(*args)
            rounds=iter([False]*5+[True])
            self.app.halt.wait=lambda seconds:next(rounds)
            with patch.object(forge.emoji_library,'_write',write):self.f.run()
            job=self.f.snapshot()['jobs'][0]
            self.assertEqual((bad,job['status'],job['attempts']),(bad,'live',1))
            self.assertEqual(self.f.invoke(KEY,1,'abc'),'cba')
    def test_publish_save_failure_restores_previous_live_version(self):
        self.build()
        old = self.f._live(KEY)
        ident = self.f.request(**BASE, examples=cases('ab',''))
        row = self.f._get(ident)
        row['status'] = 'testing'
        with patch.object(self.f, '_verify', return_value=3), patch.object(
                forge.emoji_library, '_write', side_effect=OSError(28, 'full')):
            with self.assertRaises(forge.Refused):
                self.f._publish(row, old, old['code'], old['tests'])
        self.assertIs(self.f._live(KEY), old)
        self.assertEqual(old['status'], 'live')
        self.assertEqual(row['status'], 'testing')
        self.f._save()
        self.reload()
        self.assertEqual(self.f._live(KEY)['id'], old['id'])

    def test_local_build_unaccepted_at_publication_stays_offline(self):
        real = forge.emoji_library._write
        def write(path, raw):
            if path == self.f.path and json.loads(raw)['active']:
                raise OSError(28, 'full')
            return real(path, raw)
        with patch.object(forge.emoji_library, '_write', side_effect=write):
            with self.assertRaises(forge.Refused):
                self.f.extend('adapter', action='group_poke', local=True)
        self.assertFalse(self.f.data['active'])
        self.assertEqual(self.f.data['jobs'][0]['status'], 'failed')
        self.f._save()
        self.reload()
        self.assertFalse(self.f.data['active'])

    def test_failed_writes_never_end_the_worker(self):
        self.build()
        self.app.meter_gate=threading.Lock()
        rounds=iter([False]*30+[True])
        self.app.halt.wait=lambda seconds:next(rounds)
        def work():
            with patch.object(forge.emoji_library,'_write',side_effect=OSError(28,'full')):self.f._save()
        with patch.object(self.f,'work_one',work):self.f.run()
        self.assertEqual(self.f.problem,'')
        self.f.configure(True,4)
        self.assertEqual(self.f.invoke(KEY,1,'abc'),'cba')
    def test_a_retest_that_was_not_saved_is_not_left_testing(self):
        self.build(draft('return text'))
        self.pool.responses.append(draft('return text'))
        self.f.work_one()
        row=self.f.data['jobs'][0]
        row['kind']='adapter'
        with patch.object(forge,'combined',side_effect=lambda first,last:last),patch.object(forge.emoji_library,'_write',side_effect=OSError(28,'full')):
            with self.assertRaises(forge.Refused):self.f.retest(row['id'])
        self.assertEqual((row['status'],row['note']),('failed','保存失败，未上线'))
    def test_half_an_emoji_from_the_model_does_not_stop_every_tool(self):
        self.build()
        self.f.request(**dict(BASE,key='custom_other',title='另一个'),examples=cases('ab',''))
        self.pool.responses.append(draft('return text[::-1] + ("\ud83d" if text == "zz" else "")'))
        self.f.work_one()
        self.assertTrue(self.f.enabled())
        self.assertEqual(self.f.invoke(KEY,1,'abc'),'cba')
        self.reload()
        self.assertTrue(self.f.enabled())
    def test_one_fault_in_the_worker_does_not_end_it(self):
        self.build()
        self.app.meter_gate=threading.Lock()
        for faults,left in ((3,True),(20,False)):
            rounds=iter([False]*(faults+1)+[True])
            self.app.halt.wait=lambda seconds:next(rounds)
            with patch.object(self.f,'work_one',side_effect=[RuntimeError('x')]*faults+[None]) as work:self.f.run()
            self.assertGreaterEqual(work.call_count,faults)
            self.assertEqual(self.f.snapshot()['enabled'],left)
    def test_audit_and_restart_do_not_run_untested_revision(self):
        self.build()
        self.build()
        journal=json.loads(self.f.path.read_text())
        journal['jobs'][0]['code']='def solve(text):\n    return "broken"'
        self.f.path.write_text(json.dumps(journal))
        self.reload()
        with self.assertRaises(forge.Refused):self.f.invoke(KEY,2,'foo')
        self.assertEqual(self.f.invoke(KEY,1,'foo'),'oof')
        self.assertEqual(self.f.snapshot()['jobs'][1]['status'],'rolled_back')
    def test_repair_must_correct_the_runtime_fault(self):
        self.build(draft('if len(text) == 9:\n        return str(2 // 0)\n    return text[::-1]'))
        with self.assertRaises(forge.Refused):self.f.invoke(KEY,1,'synthetic')
        self.assertNotIn('synthetic',self.f.path.read_text())
        self.pool.responses.extend([draft('if len(text) == 9:\n        return str(3 // 0)\n    return text[::-1]'),draft()])
        self.f.work_one()
        self.assertFalse(self.f.snapshot()['tools'])
        self.f.work_one()
        self.assertEqual(self.f.invoke(KEY,2,'synthetic'),'citehtnys')
        self.assertFalse(self.f.probes)
        self.assertNotIn('synthetic',str(self.pool.bodies))
        self.assertNotIn('synthetic',self.f.path.read_text())
    def test_broken_journal_fails_closed(self):
        self.build()
        d=json.loads(self.f.path.read_text())
        del d['jobs'][0]['prior']
        self.f.path.write_text(json.dumps(d))
        self.reload()
        self.assertFalse(self.f.snapshot()['enabled'])
        self.assertNotIn(KEY,research.Tools(self.app,'101',1,'fake',lambda:True).tools)
        self.assertEqual(json.loads(self.f.path.read_text()),d)
    def test_request_then_new_turn_real_session_loop(self):
        events=[]
        def model(system,payload,images,now):
            events.append(payload['tool_results'])
            if len(events)==1:return dict(move='lookup',calls=[dict(op='request_tool',**BASE,examples=cases('ab',''))])
            if len(events)==3:return dict(move='lookup',calls=[dict(op=KEY,text='abcd')])
            return dict(move='pass',text='')
        for n in range(2):
            session=research.Tools(self.app,'101',int(time.time()),'fake',lambda:True,room='42')
            out=session.generate(NS(generate=model),'',dict(task='群聊',direct_text='合成场景'),[],1)
            if not n:
                self.assertTrue(events[1][0]['result']['accepted'])
                self.pool.responses.append(draft());self.f.work_one()
        self.assertEqual(events[-1][0]['result']['value'],'dcba')
        self.assertEqual(self.f.snapshot()['tools'][0]['calls'],1)
        self.assertNotIn('abcd',str(self.pool.bodies))
