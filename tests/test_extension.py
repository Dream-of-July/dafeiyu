"""Synthetic sessions only. The wire recorder never opens a socket."""
from types import SimpleNamespace as NS
import unittest,time,threading,json
from unittest.mock import patch
import test_forge as base
from catalog_mode import COUNTS, EXTENDED, requires_sdk
from luo import snow_tools as st,research,onebot,forge

SRC="""def solve(text):
    parts = text.split()
    if len(parts) != 3:
        return ''
    k,g,u = parts
    if k == 'group':
        return 'send_poke group_id=' + g + ' user_id=' + u
    if k == 'private':
        return 'send_poke user_id=' + u
    return ''
"""
def sample(code=SRC):
    return dict(code=code,tests=[dict(input='group A B',expected='send_poke group_id=A user_id=B'),
        dict(input='private - J',expected='send_poke user_id=J'),dict(input='unknown',expected='')])

class Integration(unittest.TestCase):
    def setUp(self):
        self.c=base.Lifecycle()
        self.c.setUp()
        self.addCleanup(self.c.doCleanups)
        self.sent=[]
        self.app=self.c.app
        self.app.transport.extension=self.record
        self.f=self.c.f
    def record(self,action,params,room,uid,guard):
        if not guard():raise ValueError()
        self.sent.append((action,params))
    def session(self,room='42',uid='101',text='戳我一下',mid='33'):
        s=research.Tools(self.app,uid,int(time.time()),mid,lambda:True,room=room)
        s.question=text
        return s
    def deploy(self):
        self.f.extend('adapter',action='send_poke')
        self.c.pool.responses.append(sample())
        self.f.work_one()
        self.assertEqual(self.f.snapshot()['jobs'][0]['status'],'live')
        self.assertEqual(self.sent,[])
    def test_same_turn_broker_and_adapter_share_poke_receipt(self):
        self.f.extend('adapter', action='group_poke', local=True)
        self.f.mode('auto')
        self.app.timeline = NS(withdrawn=lambda *args: False)
        self.app.transport.policy_call = lambda action, params, guard, **kw: self.sent.append((action, params)) or {}
        for first in ('broker', 'adapter', 'standalone'):
            self.f.qq.limiter.events.clear()
            self.f.data['effects'] = []
            self.sent.clear()
            s = self.session(mid={'broker':'33', 'adapter':'34', 'standalone':'35'}[first])
            direct = lambda: s.tools['qq_action'].execute('group_poke')[0]
            legacy = lambda: s.tools['custom_qq_group_poke'].execute()[0]
            if first in ('broker', 'standalone'):
                if first == 'standalone':
                    direct = lambda: self.f.qq.execute('group_poke', {}, dict(
                        room=s.room, peer=s.uid, message=s.mid, bot=self.app.bot))
                self.assertEqual(direct()['status'], 'ok')
                self.assertTrue(legacy()['confirmed'])
            else:
                self.assertTrue(legacy()['confirmed'])
                self.assertEqual(direct()['status'], 'duplicate')
            self.assertEqual(len(self.sent), 1)

    def test_docs_reflect_broker_grant_in_current_room(self):
        self.f.qq.grants.grants['set_group_kick', '42'] = 1
        s = self.session()
        doc = s.tools['snow_docs'].execute('set_group_kick')[0]['docs'][0]
        self.assertTrue(doc['route']['granted'])
        other = self.session(room='43')
        doc = other.tools['snow_docs'].execute('set_group_kick')[0]['docs'][0]
        self.assertFalse(doc['route']['granted'])

    @requires_sdk
    def test_document_action(self):
        s=self.session()
        ask=[dict(op='learn_extension',kind='adapter',action='send_poke')]
        self.assertFalse(s.run(ask)[0]['result']['accepted'])
        s=self.session()
        doc=s.run([dict(op='snow_docs',q='戳一戳')])[0]['result']
        self.assertEqual(doc['version'],'2.2.1')
        self.assertIn('send_poke',[x['action'] for x in doc['docs']])
        self.assertTrue(s.run(ask)[0]['result']['accepted'])
        self.c.pool.responses.append(sample())
        self.f.work_one()
        self.assertEqual(self.f.snapshot()['jobs'][0]['status'],'live')
        self.assertIn('group_id?',str(self.c.pool.bodies))
        self.assertNotIn('戳我一下',str(self.c.pool.bodies))
        self.assertEqual(self.sent,[])
    @requires_sdk
    def test_restricted_and_bad_adapter(self):
        for a in ('delete_msg','set_group_ban','send_group_msg','unknown'):
            with self.assertRaises(forge.Refused):self.f.extend('adapter',action=a)
        self.f.extend('adapter',action='send_poke')
        self.c.pool.responses.extend([sample(SRC.replace('user_id=', 'target_id=')),sample(SRC.replace('send_poke','delete_msg'))])
        self.f.work_one();self.f.work_one()
        self.assertFalse(self.f.snapshot()['tools'])
        self.assertFalse(self.sent)
    @requires_sdk
    def test_only_actor_then_cooldown(self):
        self.deploy()
        self.f.mode('asked')
        s=self.session()
        self.assertFalse(s.run([dict(op='custom_qq_send_poke',user_id=999)]))
        self.assertTrue(s.run([dict(op='custom_qq_send_poke')]))
        self.assertEqual(self.sent,[('send_poke',dict(group_id=42,user_id=101))])
        self.c.reload()
        self.session(mid='34').run([dict(op='custom_qq_send_poke')])
        self.assertEqual(len(self.sent),1)
        self.session(room=None,uid='102',mid='35').run([dict(op='custom_qq_send_poke')])
        self.assertEqual(self.sent[-1],('send_poke',dict(user_id=102)))
    @requires_sdk
    def test_consent_changed(self):
        self.deploy()
        self.f.mode('auto')
        s=self.session()
        self.f.mode('off')
        s.run([dict(op='custom_qq_send_poke')])
        self.assertFalse(self.sent)
    @requires_sdk
    def test_limits_uncertain_and_pause(self):
        self.deploy()
        self.f.mode('auto')
        def missing(*a):
            self.sent.append('attempt')
            raise TimeoutError()
        self.app.transport.extension=missing
        def fire(i):
            return self.session(uid=str(i),mid=str(i)).run([dict(op='custom_qq_send_poke')])
        self.assertFalse(fire(201)[0]['result']['confirmed'])
        fire(201)
        self.assertEqual(self.sent,['attempt'])
        for i in range(202,208):fire(i)
        self.assertEqual(len(self.sent),6)
        self.assertEqual(self.f.snapshot()['extension']['recent'][0]['status'],'unknown')
        self.app.paused=True
        self.assertNotIn('custom_qq_send_poke',self.session().tools)
    @requires_sdk
    def test_mode_and_wire_generation(self):
        self.deploy();self.f.mode('asked')
        for q in ['别戳我','她上次说戳我','帮我戳他','不要戳我一下']:
            self.session(text=q).run([dict(op='custom_qq_send_poke')])
        self.assertFalse(self.sent)
        s=self.session()
        self.app.transport.generation+=1
        s.run([dict(op='custom_qq_send_poke')])
        self.assertFalse(self.sent)
    def test_projection_and_ids(self):
        self.assertEqual(st.projection('get_group_info',dict(group_id=42,member_count=3,raw='private'),'42','123'),{'members':3})
        with self.assertRaises(ValueError):st.frame('send_poke','42','123',dict(group_id=42,user_id=124))
        with self.assertRaises(ValueError):st.frame('get_group_info',None,'123',dict(group_id=42))
        with self.assertRaises(ValueError):st.frame('set_group_ban','42','123',dict(group_id=42,user_id=123))
        with self.assertRaises(ValueError):st.frame('friend_poke','42','123',dict(user_id=123))
    @requires_sdk
    def test_synthetic_wire(self):
        bot=object.__new__(onebot.OneBot)
        bot.bot='100';bot.rooms=['42'];bot.halt=threading.Event()
        bot.inbox=self.app.inbox
        for uid,room in [('101',None),('102','42')]:
            def emit(frame):
                self.assertTrue(frame[1]&128)
                pos={126:4,127:10}.get(frame[1]&127,2)
                mask=frame[pos:pos+4]
                body=bytes(b^mask[i%4] for i,b in enumerate(frame[pos+4:]))
                self.sent.append(json.loads(body))
                wire.extension_pending.result=(None,)
                wire.extension_pending.ready.set()
            wire=bot._current=NS(closed=False,admin=object(),extension_pending=None,lock=threading.RLock(),sendall=emit)
            args={'user_id':int(uid)}
            if room:args['group_id']=42
            bot.extension('send_poke',args,room,uid,lambda:True)
            self.assertEqual(self.sent[-1]['params'],args)
            self.assertEqual(self.sent[-1]['action'],'send_poke')
            with self.assertRaises(ValueError):bot.extension('send_poke',args,room,uid,lambda:False)
        self.assertEqual(len(self.sent),2)
    def test_generate_policy_use_revert(self):
        from test_harness_policy import SOURCE
        self.f.extend('harness',spec='查旧话题时优先回看近期消息，已有足够资料就停止')
        self.c.pool.responses.append(dict(code=SOURCE,tests=[
          dict(input='v1|group|history|0|none|keep,read:recent,prefer:find',expected='read:recent'),
          dict(input='v1|group|history|1|miss|keep,prefer:find',expected='prefer:find'),
          dict(input='v1|private|history|1|hit|keep,stop',expected='stop')]))
        self.f.work_one()
        snap=self.f.snapshot()
        self.assertEqual(snap['jobs'][0]['status'],'live',snap['jobs'])
        self.assertGreaterEqual(snap['tools'][0]['passed'],48)
        s=self.session()
        self.assertTrue(hasattr(s,'harness_policy'))
        self.assertEqual(s.harness_policy('v1|group|history|0|none|keep,read:recent,prefer:find'),'read:recent')
        self.f.revert('custom_harness',1)
        self.assertFalse(s.allowed())
        self.assertFalse(hasattr(self.session(),'harness_policy'))
        self.assertEqual(self.sent,[])
    def test_untrusted_policy_cannot_trigger_writes(self):
        self.f.extend('harness',spec='有资料时检查已知结果，避免反复查询')
        self.c.pool.responses.extend([dict(code='def solve(text): return "custom_qq_send_poke"',tests=[
          dict(input='v1|group|history|0|none|keep,read:recent,prefer:find',expected='read:recent'),
          dict(input='v1|group|history|1|miss|keep,prefer:find',expected='prefer:find'),
          dict(input='v1|private|history|1|hit|keep,stop',expected='stop')])]*2)
        self.f.work_one();self.f.work_one()
        self.assertEqual(self.f.snapshot()['jobs'][0]['status'],'failed')
        self.assertFalse(self.f.snapshot()['tools'])
        self.assertFalse(self.sent)
    @requires_sdk
    def test_independent_scopes(self):
        for origin in (self.f._scope(None,'101'),self.f._scope('42','102'),''):
            self.f.extend('adapter',action='send_poke',origin=origin)
            self.c.pool.responses.append(sample())
            self.f.work_one()
            self.assertEqual(self.f.snapshot()['jobs'][0]['status'],'live')
        self.assertEqual(len(self.f.snapshot()['tools']),3)
        s=self.session()
        self.assertIn('custom_qq_send_poke',s.tools)
        self.assertTrue(s.run([dict(op='custom_qq_send_poke')])[0]['result']['dry_run'])
        self.assertEqual(self.sent,[])
    @requires_sdk
    def test_no_means_no_and_expiry(self):
        self.deploy();self.f.mode('auto')
        for text in ('不要戳我','别再拍我','戳我干嘛，别了'):
            self.session(text=text).run([dict(op='custom_qq_send_poke')])
        s=self.session();s.started-=91
        s.run([dict(op='custom_qq_send_poke')])
        self.assertEqual(self.sent,[])
    def test_version_document_boundaries(self):
        self.assertEqual(len(st.ACTIONS),COUNTS['total'])
        self.assertEqual(len(st.SUPPORTED),9 if EXTENDED else 7)
        for a in st.SUPPORTED:
            self.assertNotEqual(st.document(a)['kind'],'reference')
            self.assertIn('params',st.document(a))
        self.assertEqual(st.search('delete_msg')['docs'][0]['kind'],'reference')
        self.assertEqual(st.search('拍一拍')['docs'][0]['action'],'send_poke' if EXTENDED else 'group_poke')
    @requires_sdk
    def test_wrong_lane_and_fresh_recheck(self):
        self.assertEqual(st.expected('send_poke','private Team3 Guest8'),'')
        self.assertEqual(st.expected('send_poke','group - Guest8'),'')
        with self.assertRaises(ValueError):st.compile_plan('send_poke','send_poke group_id=- user_id=A','32','101','-','A')
        with self.assertRaises(ValueError):st.compile_plan('send_poke','send_poke user_id=A',None,'101','team','A')
        self.f.configure(True,1)
        job=self.f.extend('adapter',action='send_poke')
        packet=sample(SRC.replace("if k == 'private':","if k == 'private' and g == '-':"))
        packet['tests'].append(dict(input='private Team3 Guest8',expected=''))
        self.c.pool.responses.append(packet)
        with patch.object(st,'verify',side_effect=ValueError('校验失败')):
            self.f.work_one()
        self.assertFalse(self.f.snapshot()['tools'])
        self.c.reload()
        self.c.f.retest(job)
        self.assertEqual(self.c.f.snapshot()['used'],1)
        self.assertEqual(self.c.f.snapshot()['tools'][0]['action'],'send_poke')
        self.assertEqual(len(self.c.pool.bodies),1)
        self.assertFalse(self.sent)
        with self.assertRaises(forge.Refused):self.c.f.retest(job)
    @requires_sdk
    def test_group_only_mode(self):
        self.deploy();self.f.mode('group')
        self.c.reload()
        self.assertEqual(self.c.f.snapshot()['extension']['mode'],'group')
        key='custom_qq_send_poke'
        self.assertNotIn(key,self.session(room=None).tools)
        self.assertFalse(self.session(room='44').run([dict(op=key)]))
        for r,u in [('42','110'),('43','111')]:
            self.session(r,u,text='今天不错').run([dict(op=key)])
        self.assertEqual(self.sent,[('send_poke',{'group_id':42,'user_id':110}),('send_poke',{'group_id':43,'user_id':111})])
    def test_induction_without_code(self):
        from luo import policy_learning as learn
        examples=learn.starter()
        packet=dict(synthesize=True,tests=examples[:5])
        self.f.extend('harness',spec='查旧话题时按会话关系优先选择来源')
        self.c.pool.responses.append(packet)
        self.f.work_one()
        self.assertEqual(self.f.snapshot()['jobs'][0]['status'],'live')
        self.assertEqual(self.session().harness_policy(examples[0]['input']),'read:recent')
        self.assertEqual(self.session(room=None).harness_policy(examples[1]['input']),'read:direct')
        with self.assertRaises(ValueError):learn.synthesize(examples+[dict(input=examples[0]['input'],expected='keep')])

class NegativeMenus(unittest.TestCase):
    def test_prefix_lookalikes_are_not_actions(self):
        from luo import harness_policy as hp
        from test_harness_policy import SOURCE
        for wrong in ('read:recently','read:recentextra'):
            value='v1|group|history|0|none|keep,'+wrong
            with self.assertRaises(ValueError):hp._validate(value)
            self.assertGreater(hp.verify(SOURCE,[dict(input=value,expected='keep')]),48)
            for action in (wrong,'read:recent','stop'):
                with self.assertRaises(ValueError):
                    hp.verify(SOURCE,[dict(input=value,expected=action)])
        evil=SOURCE.replace("if 'read:recent' in menu:", "if 'read:recent' in p[-1]:")
        with self.assertRaises(ValueError):hp.verify(evil,hp.CASES)
        for wrong in ('read:request_tool','read:directly','read:recent,delete_msg','read:recently,stop'):
            with self.assertRaises(ValueError):
                hp.verify(SOURCE,[dict(input='v1|group|history|0|none|keep,'+wrong,expected='keep')])

