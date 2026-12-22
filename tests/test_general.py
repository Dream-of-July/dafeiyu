"""All identities, responses, custom actions and sessions here are synthetic."""
import time,unittest
from unittest.mock import patch
from types import SimpleNamespace as NS
import test_forge as base
from catalog_mode import COUNTS, requires_sdk
from luo import qq_policy as policy, research, snow_tools as st, forge

class General(unittest.TestCase):
    def setUp(self):
        self.c=base.Lifecycle()
        self.c.setUp()
        self.addCleanup(self.c.doCleanups)
        self.f=self.c.f
        self.calls=[]
        self.reply=[]
        def record(action,params,room,uid,guard,**extra):
            if not guard():raise ValueError()
            self.calls.append(st.frame(action,room,uid,params,**extra))
            return self.reply.pop(0)
        self.c.app.transport.extension=record
    def turn(self,room='42',q='收到',uid='101',mid='313'):
        s=research.Tools(self.c.app,uid,int(time.time()),mid,lambda:True,room=room)
        s.question=q
        return s
    @requires_sdk
    def test_chat_discovers_and_calls_without_build(self):
        self.c.app.timeline=NS(withdrawn=lambda *args:False)
        calls=[]
        def fake(action,params,guard,*,room,peer):
            self.assertTrue(guard())
            calls.append((action,params,room))
            return dict(count=2,credentials={})
        self.c.app.transport.policy_call=fake
        def membership(action, params, guard):
            self.assertEqual(action, 'get_group_member_info')
            self.assertEqual(params, dict(group_id=43, user_id=101, no_cache=True))
            return dict(params, role='member')
        self.c.app.transport.moderation=membership
        s=self.turn()
        for a,params in [('get_group_honor_info',dict(group_id=43,type='all')),
                         ('fetch_custom_face',{}),('set_group_reaction',dict(code='32')),
                         ('create_group_file_folder',dict(name='demo'))]:
            doc=s.run([dict(op='snow_docs',q=a)])[0]['result']['docs'][0]
            self.assertEqual((doc['action'],doc['route']['access'],doc['scaffold']['tier']),(a,'open','free'))
            result=s.run([dict(op='qq_action',action=a,params=params)])[0]['result']
            self.assertEqual(result,dict(status='ok',data=dict(count=2)))
        self.assertEqual(calls[0][1]['group_id'],43)
        self.assertEqual(calls[-1][1],dict(group_id=42,name='demo'))
        again=s.run([dict(op='qq_action',action='set_group_reaction',params=dict(code='33'))])
        self.assertEqual(again[0]['result']['status'],'rate_limited')
        self.assertEqual(len(calls),4)
        self.assertFalse(self.f.data['jobs'] or self.f.qq.snapshot()['requests'])

    def test_all_free_actions_reachable_from_group_turns(self):
        self.c.app.timeline=NS(withdrawn=lambda *args:False)
        called=[]
        def fake(action,params,guard,*,room,peer):
            self.assertTrue(guard())
            called.append(action)
            if action=='get_group_list':return []
            if action in ('get_image','get_record','get_file'):return dict(group_id=room)
            return {}
        self.c.app.transport.policy_call=fake
        actions=[a for a in st.ACTIONS if policy.tier(a)==policy.FREE]
        for i,a in enumerate(actions):
            with self.subTest(action=a):
                s=self.turn(room=self.c.app.rooms[i%2],uid=str(500+i),mid=str(900+i))
                doc=s.run([dict(op='snow_docs',q=a)])[0]['result']['docs'][0]
                self.assertEqual((doc['action'],doc['route']['access']),(a,'open'))
                params=dict(user_id='$actor') if a=='set_input_status' else {}
                if a=='get_forward_msg':params=dict(message_id='$message')
                result=s.run([dict(op='qq_action',action=a,params=params)])[0]['result']
                if a in ('get_collection_list','get_group_ignore_add_request','get_group_ignored_notifies',
                         'get_recent_contact','send_private_msg','send_private_forward_msg','forward_friend_single_msg'):
                    self.assertEqual(result['status'],'needs_grant')
                    self.assertNotIn(a, called)
                    scope='private:'+s.uid if not policy.is_read(a) else 'all'
                    self.assertEqual(self.f.qq.snapshot()['requests'][-1]['scope_id'], scope)
                    self.assertTrue(self.f.qq.confirm(result['request_id'],True))
                    s=self.turn(room=s.room,uid=s.uid,mid=s.mid)
                    result=s.run([dict(op='qq_action',action=a,params=params)])[0]['result']
                expected=('delegated' if a in policy.MODERATION else
                          'needs_grant' if a in policy.PRIVATE_READS else 'ok')
                self.assertEqual(result['status'],expected)
        self.assertCountEqual(called,set(actions)-policy.MODERATION-policy.PRIVATE_READS)
        self.assertFalse(self.f.data['jobs'])

    @requires_sdk
    def test_new_read_from_document_next_session(self):
        s=self.turn()
        action='get_group_todo_list'
        op='custom_qq_'+action
        self.assertNotIn(op,s.tools)
        s.run([dict(op='snow_docs',q=action)])
        result=s.run([dict(op='learn_extension',kind='adapter',action=action,build='local')])
        self.assertTrue(result[0]['result']['accepted'])
        self.assertFalse(self.calls or self.c.pool.bodies)
        self.c.reload()
        self.assertNotIn(op,self.turn('43').tools)
        self.assertNotIn(op,self.turn(None).tools)
        self.reply.append([{'message_id':22,'text':'private'},{'text':'secret'}])
        response=self.turn().run([dict(op=op)])[0]['result']
        self.assertEqual(response,{'count':2})
        self.assertEqual(self.calls,[{'action':action,'params':{'group_id':42}}])

    def authorize(self,act):
        d=self.f.docs(act,1)['docs'][0]
        self.f.grant(act,True,d['route']['receipt'])

    def test_catalog_and_all_document_recipes(self):
        from luo import behavior
        counts=self.f.snapshot()['extension']['catalog']
        self.assertEqual(sum(counts.values()),len(st.ACTIONS))
        self.assertGreater(counts['open'],len(st.SUPPORTED))
        self.assertGreater(counts['gated'],0)
        enabled=set()
        for a in st.ACTIONS:
            if st.buildable(a):
                enabled.add(a)
                self.f.from_studio(dict(kind='adapter',action=a),local=True)
            else:
                self.assertTrue(st.route(a).notice)
                with self.assertRaises(forge.Refused):self.f.extend('adapter',a,local=True)
        for item in behavior.stages():
            self.f.from_studio(dict(kind='behavior',action=item['action']),local=True)
        self.c.reload()
        s=self.c.f.snapshot()
        self.assertFalse(s['reason'])
        self.assertEqual(counts,dict(open=COUNTS['free'],gated=COUNTS['grant'],reference=COUNTS['sealed']))
        self.assertEqual(len(s['extension']['pending']),sum(policy.tier(a)==policy.GRANT for a in enabled))
        self.assertFalse(s['extension']['grants'])
        self.assertEqual(len(s['tools']),len(enabled)+len(behavior.stages()))
        self.assertFalse(self.calls or self.c.pool.bodies or s['used'])
        for t in s['tools']:
            self.assertGreater(t['passed'],10)
            if t['kind']=='adapter' and st.route(t['action']).access=='gated':
                self.assertNotIn('custom_qq_'+t['action'],self.turn().tools)

    def test_future_group_list_works_from_type_without_new_handler(self):
        # No runtime API accepts new names. This fixture simulates an SDK update.
        a='get_group_demo_catalog'
        with patch.dict(st.ACTIONS,{a:('本群条目计数','group_id:number · no_cache?:boolean','DemoItem[]')}):
            self.assertTrue(st.buildable(a))
            self.f.extend('adapter',a,local=True)
            self.reply.append([{'note':'private'}])
            self.assertEqual(self.turn().run([dict(op='custom_qq_'+a)])[0]['result'],{'count':1})
            self.assertEqual(self.calls,[dict(action=a,params={'group_id':42})])
        self.assertFalse(st.buildable(a))
        with self.assertRaises(ValueError):st.frame(a,'42','101',{'group_id':42})
        for key,params in [('get_group_demo_catalog','group_id:number · file:string'),('set_group_demo','group_id:number')]:
            with patch.dict(st.ACTIONS,{key:('未测试',params,'DemoItem[]')}):
                self.assertFalse(st.buildable(key))

    @requires_sdk
    def test_model_uses_new_document_and_original_budget(self):
        a='get_group_file_system_info'
        self.f.extend('adapter',a)
        self.c.pool.responses.append(st.recipe(a))
        self.f.work_one()
        self.assertEqual(self.c.pool.bodies[0]['document']['action'],a)
        self.assertEqual(self.f.snapshot()['used'],1)
        self.reply.append(dict(file_count=12,raw='sentinel'))
        self.assertEqual(self.turn().run([dict(op='custom_qq_'+a)])[0]['result'],dict(file_count=12))

    @requires_sdk
    def test_must_learn_in_scope_and_not_grant_via_chat(self):
        a='set_group_reaction'
        ask=dict(op='learn_extension',kind='adapter',action=a,build='local')
        for s in (self.turn(None),self.turn()):
            self.assertFalse(s.run([ask])[0]['result']['accepted'])
            self.assertTrue(s.run([dict(op='snow_docs',q=a)]))
            self.assertFalse(s.run([dict(ask,enabled=True)]))
            result=s.run([ask])[0]['result']
            self.assertEqual(result['accepted'],bool(s.room))
        self.assertFalse(result['pending'])
        self.assertFalse(self.calls)
        self.assertIn('custom_qq_'+a,self.turn().tools)
        self.assertFalse(self.f.snapshot()['extension']['pending'])
        doc=self.turn().run([dict(op='snow_docs',q=a)])[0]['result']['docs'][0]
        self.assertNotIn('receipt',doc['route'])

    # All current adapter recipes are free. Exercise the same recipe under a grant policy.
    @patch.object(policy,'GRANT_ACTIONS',policy.GRANT_ACTIONS | {'set_group_reaction'})
    @requires_sdk
    def test_authorization_is_scoped_revocable_and_stale_safe(self):
        a='set_group_reaction';key='custom_qq_'+a
        self.f.extend('adapter',a,origin=self.f._scope('42','101'),local=True)
        receipt=self.f.docs(a,1)['docs'][0]['route']['receipt']
        self.f.extend('adapter',a,local=True)
        with self.assertRaises(forge.Refused):self.f.grant(a,True,receipt)
        with self.assertRaises(forge.Refused):self.f.grant(a,True)
        self.c.app.paused=True
        with self.assertRaisesRegex(forge.Refused,'缺少授权回执'):self.f.grant(a,True)
        self.authorize(a)
        self.c.app.paused=False
        self.c.reload();self.f=self.c.f
        old=self.turn()
        self.assertIn(key,old.tools)
        self.assertNotIn(key,self.turn(None).tools)
        self.f.grant(a,False)
        old.run([dict(op=key,code=32)])
        self.assertNotIn(key,self.turn().tools)
        self.assertFalse(self.calls)
        self.authorize(a)
        self.c.app.rooms.append('44')
        self.assertNotIn(key,self.turn('44').tools)
        self.assertNotIn(key,self.turn().tools)
        self.assertFalse(self.calls)

    @requires_sdk
    def test_message_effect_uses_actual_id_only_with_positive_switch(self):
        a='set_group_reaction';op='custom_qq_'+a
        self.f.extend('adapter',a,local=True)
        self.assertTrue(self.f._permitted(a))
        merged=research.Tools(self.c.app,'101',int(time.time()),'313',lambda:True,room='42',merged=True)
        self.assertNotIn(op,merged.tools)
        for extra in (dict(message_id=777),dict(is_set=False),dict(group_id=43),dict(code='123456789'),dict(code=None)):
            call=dict(op=op,code=12);call.update(extra)
            self.assertFalse(self.turn().run([call]))
        self.turn(q='不要给我点表情').run([dict(op=op,code=3)])
        self.assertFalse(self.calls)
        self.reply.append(None)
        self.assertTrue(self.turn().run([dict(op=op,code='3')])[0]['result']['confirmed'])
        self.assertEqual(self.calls,[dict(action=a,params=dict(group_id=42,message_id=313,code='3',is_set=True))])
        self.turn(mid='314').run([dict(op=op,code='4')])
        self.assertEqual(len(self.calls),1)
        fields=self.calls[0]['params']
        for delta in [dict(is_set=1),dict(is_set=False),dict(group_id=43),dict(message_id=315)]:
            with self.assertRaises(ValueError):st.frame(a,'42','101',{**fields,**delta},mid='313')

    def test_late_acknowledgement_and_like_bound(self):
        a='send_like'
        self.f.extend('adapter',a,local=True)
        s=self.turn()
        saved=self.c.app.transport.extension
        def after(*args,**kw):
            result=saved(*args,**kw)
            s.started-=32
            return result
        self.c.app.transport.extension=after
        self.reply.append(None)
        result=s.run([dict(op='custom_qq_'+a)])
        self.assertTrue(result[0]['result']['confirmed'])
        self.assertEqual(self.calls[0]['params'],dict(user_id=101,times=1))
        with self.assertRaises(ValueError):st.frame(a,'42','101',dict(user_id=101,times=10))

    def test_model_authored_phase_is_versioned_in_original_scope(self):
        from luo import behavior
        ask=dict(op='learn_extension',kind='behavior',action='style',spec='遇到短问题就先回答并简短回应')
        self.assertTrue(self.turn().run([ask])[0]['result']['accepted'])
        draft=behavior.recipe('style')
        self.c.pool.responses.append(draft)
        self.f.work_one()
        self.assertNotIn('style',self.turn('43').behaviors)
        self.assertIn('style',self.turn().behaviors)
        parent=self.f.snapshot()['tools'][0]['id']
        self.assertEqual(self.c.pool.bodies[0]['stage']['action'],'style')
        update=dict(kind='behavior',action='style',spec='简单提问使用简短回答并保留依据',parent=parent)
        with self.assertRaises(forge.Refused):self.f.from_studio(dict(update,action='finish'))
        self.f.from_studio(update)
        self.c.pool.responses.append(draft);self.f.work_one()
        self.assertEqual(self.f.snapshot()['tools'][0]['previous'],1)
        self.assertNotIn('style',self.turn('43').behaviors)
        with self.assertRaises(forge.Refused):self.f.from_studio(update)
        self.f.revert(self.f.snapshot()['tools'][0]['key'],2)
        self.assertEqual(self.f.snapshot()['tools'][0]['version'],1)

    def test_cap_exhausted_and_disabled(self):
        self.f.configure(True,1)
        self.c.build()
        self.f.extend('behavior','finish',local=True)
        self.assertEqual(self.f.snapshot()['used'],1)
        self.assertEqual(len(self.c.pool.bodies),1)
        s=self.turn()
        self.assertFalse(s.run([dict(op='learn_extension',kind='behavior',action='style',spec='在长问题先回答要点')])[0]['result']['accepted'])
        self.assertNotIn('style',self.turn().behaviors)
        self.f.configure(False,1)
        with self.assertRaises(forge.Refused):self.f.extend('adapter','fetch_sys_faces',local=True)
        self.assertNotIn('learn_extension',self.turn().tools)

    @requires_sdk
    def test_query_and_structured_result_only(self):
        a='search_sys_faces';op='custom_qq_'+a
        self.f.extend('adapter',a,local=True)
        for q in ['https://bad',123,'12345','一'*20]:
            self.assertFalse(self.turn().run([dict(op=op,query=q)]))
        self.assertFalse(self.calls)
        self.reply.append({'faces':[dict(q_sid='12',q_des='笑',url='hidden',private='secret',is_super=True)]})
        self.assertEqual(self.turn().run([dict(op=op,query='笑')])[0]['result'],
                         dict(faces=[dict(face_id='12',name='笑',is_super=True)]))
        self.assertEqual(self.calls[-1]['params'],dict(query='笑'))

    def test_no_access_to_sensitive_or_legacy_moderation_commands(self):
        for a in ('delete_msg','send_private_msg','send_group_msg','get_group_msg_history','get_credentials',
                  'set_group_ban','set_group_kick','send_packet','download_file','set_group_admin','unknown','get_cookies'):
            with self.assertRaises(forge.Refused):self.f.extend('adapter',a,local=True)
            with self.assertRaises(forge.Refused):self.f.grant(a,True,'invalid')
            with self.assertRaises(ValueError):st.frame(a,'42','101',{})
        self.assertFalse(self.calls)

    @requires_sdk
    def test_autonomous_selection_uses_contract_then_program(self):
        from luo import behavior
        for k,a in [('adapter','set_group_reaction'),('behavior','style')]:
            self.f.discover()
            packet=st.recipe(a) if k=='adapter' else behavior.recipe(a)
            self.c.pool.responses.extend([dict(kind=k,action=a,spec='简短问题尽量先回答再简短说明'),packet])
            self.f.work_one()
            self.assertEqual(self.f.snapshot()['jobs'][0]['status'],'queued')
            self.assertEqual(self.c.pool.bodies[-1]['task'],'工具选题')
            self.assertNotIn('get_credentials',str(self.c.pool.bodies[-1]))
            self.f.work_one()
            self.assertEqual(self.f.snapshot()['jobs'][0]['status'],'live')
            self.assertEqual(self.f.snapshot()['jobs'][0]['source'],'自主选题')
        self.assertEqual(self.f.snapshot()['used'],4)
        self.assertIn('style',self.turn().behaviors)
        self.assertIn('custom_qq_set_group_reaction',self.turn().tools)
        self.assertFalse(self.calls)

    def test_discovery_never_selects_privileged_action(self):
        self.f.discover()
        self.c.pool.responses.append(dict(kind='adapter',action='delete_msg'))
        self.f.work_one()
        self.assertEqual(self.f.snapshot()['jobs'][0]['status'],'failed')
        self.assertFalse(self.f.snapshot()['tools'] or self.calls)
