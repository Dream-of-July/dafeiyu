"""Only synthetic users and a fake in-process transport."""
import json,time,unittest
from types import SimpleNamespace as NS
from unittest.mock import patch
import test_forge as base
from catalog_mode import requires_sdk
from luo import forge, research,driver_runtime as old,protocol as p
from luo.onebot import OneBot

def packet(plan):
    return dict(code="""def solve(text):
    if text=='plan':
        return """+repr(json.dumps(plan,separators=(',',':')))+"""
    x=text.split('|')
    if len(x)==2 and x[0]=='data' and x[1].isdigit():
        return 'items='+x[1]
    return ''
""",tests=[dict(input='data|'+k,expected='items='+k) for k in ('1','0','6')])

class Programs(unittest.TestCase):
    def setUp(self):
        self.c=base.Lifecycle();self.c.setUp();self.addCleanup(self.c.doCleanups)
        self.f=self.c.f
        self.app=self.c.app
        self.log=[]
        self.wire=self.app.transport
        self.wire.rooms=self.app.rooms
        self.wire.bot='100'
        self.wire._admin_call=self.rpc
        self.wire.bound_protocol=lambda *a:OneBot.bound_protocol(self.wire,*a)
        self.reply=[{'name':'secret','user_id':'secret'}]
    def rpc(self,a,r,params,guard,*,extension):
        self.assertTrue(extension and guard())
        self.log.append((a,r,params))
        return self.reply
    def session(self,room='42',mid='313'):
        s=research.Tools(self.app,'101',int(time.time()),mid,lambda:True,room=room)
        s.question='想知道现在的情况'
        return s
    def build(self,a,plan,parent=None):
        ref=self.f.design(dict(kind='protocol',action=a,spec='按本机文档编写参数转换及结果统计',parent=parent))
        self.c.pool.responses.append(packet(plan))
        self.f.work_one()
        j=self.f._get(ref)
        self.assertEqual(j['status'],'live',j['note'])
        return next(t for t in self.f.snapshot()['tools'] if t['id']==ref)
    def grant(self,item,enable=True,index=0):
        route=item['route']
        tok=route['targets'][index]['token'] if route.get('once') and enable else ''
        self.f.grant_driver(item['id'],item['action'],enable,route['receipt'],tok)
    @requires_sdk
    def test_action_previously_simulated_can_be_developed_without_named_handler(self):
        a='fetch_custom_face'
        self.assertTrue(old.research(a)['offline'])
        item=self.build(a,dict(params=dict(count=6),pick=['len:root']))
        self.assertIn(item['key'],self.session().tools)
        self.assertFalse(self.log or item['route']['once'] or item['route']['receipt'])
        reply=self.session().run([dict(op=item['key'])])
        self.assertEqual(reply[0]['result'],dict(confirmed=True,metrics=dict(items=1)))
        self.assertEqual(self.log,[(a,'42',{'count':6})])
        self.assertNotIn('secret',str(reply))
    @requires_sdk
    def test_standing_grant_while_paused_preserves_scope_and_revocation(self):
        from luo.studio import Studio,Problem
        item=self.build('set_group_search',dict(params=dict(group_id='$group'),pick=['ack']))
        self.assertFalse(item['route']['once'] or item['route']['granted'])
        self.assertNotIn(item['key'],self.session().tools)
        self.app.paused=True
        self.f.data['limit']=0
        self.app.plan=False
        self.assertEqual(self.f.snapshot()['tools'][0]['route']['receipt'],item['route']['receipt'])
        self.app.state=lambda room:self.f.snapshot()
        payload=dict(action=item['action'],parent=item['id'],enabled=True)
        for proof,reason in [('', '缺少授权回执'),('obsolete','授权回执不匹配')]:
            with self.assertRaises(Problem) as err:
                Studio.action(self.app,'forge-grant',dict(payload,receipt=proof))
            self.assertEqual(err.exception.code,409)
            self.assertIn(reason,err.exception.reason)
        payload['receipt']=item['route']['receipt']
        self.f.data['enabled']=False
        with self.assertRaises(Problem) as err:Studio.action(self.app,'forge-grant',payload)
        self.assertIn('自研工具已关闭',err.exception.reason)
        self.f.data['enabled']=True
        page=Studio.action(self.app,'forge-grant',payload)
        self.assertTrue(page['tools'][0]['route']['granted'])
        self.assertFalse(self.log or self.f.snapshot()['extension']['pending'])
        self.assertNotIn(item['key'],self.session().tools)
        self.app.paused=False
        self.app.plan=True
        self.c.reload();self.f=self.c.f
        self.assertIn(item['key'],self.session().tools)
        self.reply={}
        self.assertTrue(self.session().run([dict(op=item['key'])])[0]['result']['confirmed'])
        self.assertIn(item['key'],self.session().tools)
        self.grant(item,False)
        self.assertNotIn(item['key'],self.session().tools)
        self.app.rooms.append('44')
        with self.assertRaisesRegex(forge.Refused,'授权回执不匹配'):self.grant(item)
        self.assertEqual(len(self.log),1)

    @requires_sdk
    def test_program_contract_uses_sdk_and_version_permission(self):
        from luo import program_lab,tool_runtime
        payload={}
        program_lab.compose(dict(kind='protocol',action='fetch_custom_face'),payload,tool_runtime.GUIDE)
        self.assertEqual(payload['document']['params'],'count?:number')
        self.assertNotIn('route',payload['document'])
        self.assertNotIn('kind',payload['document'])
        self.assertTrue(payload['sdk']['available'])
        self.assertFalse(payload['approval_required'])

    def test_bound_subject(self):
        self.reply=dict(group_id=42,user_id=103)
        with self.assertRaisesRegex(ValueError,'响应目标'):
            p.dispatch(self.rpc,'get_group_member_info',dict(params=dict(group_id='$group',user_id='$actor'),
                pick=['len:root']),'42','101','313',lambda:True)

    @requires_sdk
    def test_free_protocol_write_binds_optional_target_to_current_peer(self):
        plan=dict(params=dict(tid='post'),pick=['ack'])
        for action in ('like_qzone','unlike_qzone'):
            p.dispatch(self.rpc,action,plan,'42','101','313',lambda:True)
            self.assertEqual(self.log[-1],(action,'42',dict(tid='post',target_uin=101)))
            with self.assertRaises(ValueError):
                p.dispatch(self.rpc,action,plan,'42','','313',lambda:True)
        self.assertEqual(len(self.log),2)

    def test_new_document_with_nested_shape_without_python_handler(self):
        a='get_lantern_index'
        with patch.dict(p.snow.ACTIONS,{a:('灯会','group_id:number; options?:JsonObject','JsonObject')}),patch.dict(p.SHAPES,{a:({'group_id':'number','options?':'JsonObject'},{'root':'JsonObject'})}):
            self.reply=dict(info={'lanterns':[1,2,3]})
            plan=dict(params=dict(group_id='$group',options=dict(count=3)),pick=['len:info.lanterns'])
            result=p.dispatch(self.rpc,a,plan,'42','101','313',lambda:True)
            self.assertEqual(p.project(a,plan,result),'data|3')
            for bad in [dict(url='abc'),dict(token=1),dict(user_id='$actor'),dict(user_id=1234)]:
                plan['params']['options']=bad
                with self.assertRaises(ValueError):p.compile_plan(a,plan)
            self.assertEqual(len(self.log),1)

    def test_card_keeps_only_safe_source(self):
        from luo import qq,private_inbox
        raw=dict(data=json.dumps(dict(meta=dict(detail_1=dict(qqdocurl='https://example.com/page',note='hidden')))))
        self.assertEqual(qq.card_source(raw),dict(host='example.com',url='https://example.com/page'))
        self.assertNotIn('hidden',private_inbox._read([dict(type='json',data=raw)])[0])
        for url in ('http://localhost', 'https://example.com/page?secret=q','file:///no','https://127.0.0.1/','https://example.com/#secret'):
            self.assertIsNone(qq.card_source(dict(url=url)))

    def test_grant_disconnect_and_revoke_reader(self):
        from luo import reading,public_reader as w
        self.f.example(dict(kind='reader',action='example.com'))
        item=next(x for x in self.f.snapshot()['tools'] if x.get('action')=='example.com')
        def check(visible):
            body=dict(task='群聊',direct_text='',toolbox={})
            s=self.session()
            s.card_sources=w.links('https://example.com/page')
            s.prepare(body,[])
            self.assertEqual(bool(body.get('message_extracts')),visible)
            self.assertEqual(bool(getattr(s,'external_read',False)),visible)
            self.assertEqual(body['current_sources'][0]['host'],'example.com')
        with patch.object(w,'fetch',return_value=reading.entries('example.com')[0]) as fetch:
            check(False)
            fetch.assert_not_called()
            self.grant(item)
            check(True)
            self.wire.connected=False
            self.f._reader_book={}
            check(False)
            self.wire.connected=True
            self.grant(item,False)
            check(False)
            self.assertEqual(fetch.call_count,1)
        self.assertFalse(self.log)

    def test_bili_read_allows_only_enabled_source(self):
        from luo import reading,public_reader as w
        self.app.browse=NS(active=set())
        self.f.example(dict(kind='reader',action=reading.BILI))
        with patch.object(w,'fetch',return_value=reading.entries(reading.BILI)[0]) as fetch:
            for enabled in (False,True):
                if enabled:self.app.browse.active.add('bilibili')
                body=dict(task='群聊',direct_text='BV17x411w7KC',toolbox={})
                self.session().prepare(body,[])
                self.assertEqual(bool(body.get('message_extracts')),enabled)
            fetch.assert_called_once()
        self.assertFalse(self.log)

    def test_bili_rejects_reader_that_only_accepts_short_chinese(self):
        from luo import reading
        host=reading.BILI
        demo=reading.demo(host)
        bad=demo['code'].replace("    parts=[]","    if len(f[5])>60 or 'A' in f[2]:return ''\n    parts=[]")
        tests=reading.cases(host)+demo['tests']
        with self.assertRaisesRegex(ValueError,'混排'):
            reading.verify(host,bad,tests)
        self.assertGreater(reading.verify(host,demo['code'],tests),14)

    def test_flow_installed_and_invoked(self):
        from unittest.mock import Mock
        self.f.example(dict(kind='flow'))
        s=self.session()
        pool=Mock()
        pool.generate.return_value=dict(move='answer',text='好的')
        self.assertTrue(s.flow_program)
        self.assertEqual(s.generate(pool,'系统',dict(task='群聊',direct_text='好的',recent=[]),[],s.now)['text'],'好的')
        self.assertEqual(pool.generate.call_count,1)
        self.assertFalse(self.log)
