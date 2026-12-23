"""Offline end-to-end driver, program and publication checks. Synthetic objects only."""
import time,unittest
from unittest.mock import patch
from types import SimpleNamespace as NS
import test_forge as base
from catalog_mode import COUNTS, EXTENDED, requires_sdk
from luo import qq_policy as policy,forge,research,driver_runtime as dr,stage_runtime as sr

HONOR='get_group_honor_info'
def program():
    return dict(code="""def solve(text):
    if text == 'bind':
        return 'group_id=group type=all'
    if text == 'select':
        return 'talkative_list performer_list'
    x=text.split('|')
    if len(x)==3 and x[0]=='data' and x[1].isdigit() and x[2].isdigit():
        return 'talk='+x[1]+' fire='+x[2]
    return ''
""",tests=[dict(input='data|2|3',expected='talk=2 fire=3'),dict(input='data|0|7',expected='talk=0 fire=7'),
           dict(input='data|8|4',expected='talk=8 fire=4')])

class OpenLab(unittest.TestCase):
    def setUp(self):
        self.c=base.Lifecycle();self.c.setUp()
        self.addCleanup(self.c.doCleanups)
        self.f=self.c.f
        self.sent=[]
    def session(self,room='42'):
        s=research.Tools(self.c.app,'101',int(time.time()),'313',lambda:True,room=room)
        s.question='来聊聊'
        return s
    def test_self_research(self):
        s=self.session()
        doc=s.run([dict(op='snow_docs',q=HONOR)])[0]['result']['docs'][0]
        self.assertTrue(doc['research']['available'])
        self.assertIn('talkative_list',doc['research']['outputs'])
        result=s.run([dict(op='design_extension',kind='driver',action=HONOR,spec='返回两种群荣誉的统计数量')])
        self.assertTrue(result[0]['result']['accepted'])
        self.c.pool.responses.append(program())
        self.f.work_one()
        v=self.f.snapshot()['tools'][0]
        self.assertEqual(v['kind'],'driver')
        self.assertTrue(v['route']['granted'])
        self.assertFalse(v['route']['receipt'] or self.f.snapshot()['extension']['pending'])
        self.assertIn(v['key'],self.session().tools)
    def build(self,a=HONOR,p=None,origin='',parent=None):
        ident=self.f.design(dict(kind='driver',action=a,spec='按文档计算合成状态统计数量',parent=parent),origin)
        self.c.pool.responses.append(p or program())
        self.f.work_one()
        self.assertEqual(self.f._get(ident)['status'],'live',self.f._get(ident)['note'])
        return next(x for x in self.f.snapshot()['tools'] if x['id']==ident)
    def grant(self,v,enable=True):
        self.f.grant_driver(v['id'],v['action'],enable,v['route']['receipt'])
    def rpc(self,a,plan,room,user,message,guard):
        self.assertTrue(guard())
        self.sent.append(dr.bind(a,plan,room,user,message))
        return {'group_id':42,'talkative_list':[{'user_id':'SECRET'}],'performer_list':[{},{}]}
    @patch.object(policy,'GRANT_ACTIONS',policy.GRANT_ACTIONS | {HONOR})
    def test_scoped_grant_recheck_and_metrics(self):
        v=self.build(origin=self.f._scope('42',''))
        self.c.app.transport.bound_driver=self.rpc
        with self.assertRaises(forge.Refused):self.f.grant_driver(v['id'],HONOR,True,'incorrect')
        self.c.app.paused=True
        self.assertEqual(v['route']['receipt'],self.f._receipt(self.f._get(v['id'])))
        with self.assertRaisesRegex(forge.Refused,'授权回执不匹配'):self.f.grant_driver(v['id'],HONOR,True,'incorrect')
        self.grant(v)
        self.c.app.paused=False
        self.c.reload();self.f=self.c.f
        self.assertFalse(self.f.problem)
        k=v['key']
        self.assertNotIn(k,self.session('43').tools)
        s=self.session()
        ans=s.run([dict(op=k)])[0]['result']
        self.assertEqual(ans,dict(confirmed=True,metrics=dict(talk=1,fire=2)))
        self.assertEqual(self.sent,[dict(group_id=42,type='all')])
        self.assertEqual(self.f._live(k)['calls'],1)
        stale=self.session()
        self.grant(v,False)
        self.assertFalse(stale.run([dict(op=k)]))
        self.assertNotIn(k,self.session().tools)
        self.assertEqual(len(self.sent),1)
    @requires_sdk
    def test_upgrade_three_installed_tools_with_empty_permissions(self):
        from test_programs import packet
        self.f.extend('adapter','set_group_reaction',local=True)
        self.build()
        self.f.design(dict(kind='protocol',action='fetch_custom_face',spec='按文档统计表情数量'))
        self.c.pool.responses.append(packet(dict(params=dict(count=6),pick=['len:root'])))
        self.f.work_one()
        self.c.reload()
        self.f=self.c.f
        self.assertFalse(self.f.data.get('grants') or self.f.data.get('permissions'))
        snap=self.f.snapshot()
        self.assertFalse(snap['extension']['pending'] or snap['extension']['grants'])
        self.assertCountEqual([t['action'] for t in snap['tools']],['set_group_reaction',HONOR,'fetch_custom_face'])
        session=self.session()
        for item in snap['tools']:
            self.assertEqual(item['route']['access'],'open')
            self.assertFalse(item['route'].get('receipt'))
            self.assertIn(item['key'],session.tools)

    def test_upgrade_activates_old_free_candidate_and_keeps_rollback(self):
        with patch.object(policy,'GRANT_ACTIONS',policy.GRANT_ACTIONS | {HONOR}):
            first=self.build()
            self.grant(first)
            second=self.build(parent=first['id'])
            self.assertTrue(second['candidate'])
        self.c.reload()
        self.f=self.c.f
        self.assertFalse(self.f.problem or self.f.snapshot()['extension']['pending'])
        self.assertEqual(self.f._live(first['key'])['id'],second['id'])
        self.assertFalse(self.f.data['candidates'])
        self.f.revert(second['key'],second['version'])
        self.assertEqual(self.f._live(first['key'])['id'],first['id'])

    def test_mend_and_verify_every_frozen_test(self):
        p=program()
        p['code']=p['code'].replace("+' fire='+x[2]","+' fire='+str(x[2])'").replace("    return ''\n","")
        p['code']=p['code'].replace("    if len(x)==3 and", "    if len(x)!=3 or x[0]!='data' or not x[1].isdigit() or not x[2].isdigit():return ''\n    if len(x)==3 and")
        item=self.build(p=p)
        row=self.f._get(item['id'])
        self.assertEqual(row['original_code'],p['code'])
        self.assertFalse(self.f.can_mend(row))
        self.assertEqual(row['tests'][2:],p['tests'])
        self.assertTrue(item['route']['granted'])
        self.f.revert(item['key'],item['version'])
        ident=self.f.design(dict(kind='driver',action=HONOR))
        failed=self.f._get(ident)
        failed.update(code=p['code'],tests=failed['examples']+p['tests'])
        forge.note(failed,'failed','工具语法错误，未上线')
        self.assertTrue(self.f.detail(ident)['mend'])
        with patch.object(forge.emoji_library,'_write',side_effect=OSError(28,'full')):
            with self.assertRaises(forge.Refused):self.f.mend(ident)
        self.assertFalse([j for j in self.f.data['jobs'] if j['status'] in forge.PENDING])
        self.f._save()
        self.f.mend(ident)
        self.assertEqual(self.f._live(failed['key'])['tests'],failed['tests'])
        self.assertEqual(failed['status'],'failed')
        self.assertEqual(self.f._used(),1)
        with self.assertRaises(forge.Refused):self.f.mend(ident)
    @patch.object(policy,'GRANT_ACTIONS',policy.GRANT_ACTIONS | {HONOR})
    def test_upgrade_tamper_rollback(self):
        v=self.build()
        self.grant(v)
        new=self.build(parent=v['id'])
        self.assertTrue(new['candidate'])
        k=v['key']
        self.assertEqual(self.f._live(k)['id'],v['id'])
        self.assertIn(k,self.session().tools)
        with self.assertRaises(forge.Refused):self.f.grant_driver(new['id'],HONOR,True,v['route']['receipt'])
        self.f.revert(k,new['version'])
        self.assertIn(k,self.session().tools)
        new=self.build(parent=v['id'])
        self.grant(new)
        self.assertEqual(self.f._live(k)['id'],new['id'])
        self.c.app.transport.bound_driver=self.rpc
        self.f._live(k)['plan']['params']['type']='secret'
        self.assertNotIn(k,self.session().tools)
        self.f.revert(k,new['version'])
        self.assertEqual(self.f._live(k)['id'],v['id'])
        self.assertIn(k,self.session().tools)
        self.c.app.rooms.append('44')
        self.assertNotIn(k,self.session().tools)
        self.assertFalse(self.sent)
    def test_new_sdk_method_has_no_named_adapter(self):
        a='get_group_custom_report'
        p=program()
        p['code']=p['code'].replace(' type=all','')
        with patch.dict(dr.snow.ACTIONS,{a:('群内报告','group_id:number','JsonValue')}):
            self.assertFalse(dr.snow.buildable(a))
            v=self.build(a,p)
            self.assertTrue(v['route']['granted'])
            self.c.app.transport.bound_driver=self.rpc
            self.assertEqual(self.session().run([dict(op=v['key'])])[0]['result']['metrics'],dict(talk=1,fire=2))
            self.assertEqual(self.sent,[{'group_id':42}])
    def test_incompatible_reply_triggers_rollback_and_repair(self):
        v=self.build()
        new=self.build(parent=v['id'])
        self.assertFalse(new['candidate'] or self.f.snapshot()['extension']['pending'])
        k=v['key']
        self.c.app.transport.bound_driver=lambda *args:{'group_id':44,'talkative_list':[1],'performer_list':[2]}
        reply=self.session().run([dict(op=k)])
        self.assertFalse(reply[0]['result']['confirmed'])
        self.assertEqual(self.f._live(k)['id'],v['id'])
        self.assertEqual(self.f.snapshot()['jobs'][0]['source'],'自动修复')
        self.assertIn(k,self.session().tools)
    @requires_sdk
    def test_prototype_never_publishes(self):
        a='get_group_album_media_list'
        p=program()
        p['code']=p['code'].replace('type=all','album_id=sample').replace('talkative_list performer_list','mediaList').replace('==3','==2').replace(" and x[2].isdigit()","").replace("+' fire='+x[2]","")
        p['tests']=[dict(input='data|'+i,expected='talk='+i) for i in '234']
        ident=self.f.design(dict(kind='driver',action=a,spec='仅用合成占位符计算相册媒体数量'))
        self.c.pool.responses.append(p)
        self.f.work_one()
        self.assertEqual(self.f._get(ident)['status'],'prototype',self.f._get(ident)['note'])
        self.assertFalse(self.f.snapshot()['tools'] or self.f.snapshot()['extension']['pending'])
        self.assertTrue(self.f.detail(ident)['code'])
        with self.assertRaises(forge.Refused):self.f.grant_driver(ident,a,True,'anything')
        with self.assertRaises(ValueError):dr.bind(a,self.f._get(ident)['plan'],'42','101','313')
    @patch.object(policy,'GRANT_ACTIONS',policy.GRANT_ACTIONS | {'get_group_album_media_list'})
    @requires_sdk
    def test_automatic_join_proof_and_compound_dispatch(self):
        from luo.onebot import OneBot
        a='get_group_album_media_list'
        v=dr.research(a)
        self.assertFalse(v['offline'])
        link=v['sources']['album_id'][0]
        self.assertEqual(link,'from.get_group_album_list.0.id')
        plan=dr.parse(a,'group_id=group album_id='+link,'mediaList')
        for bad in ('random','from.get_group_member_list.0.id','from.get_group_album_list.0.name','from.get_group_album_list.10.id','xxxx'):
            with self.assertRaises(ValueError):dr.parse(a,'group_id=group album_id='+bad,'mediaList')
        active=[True]
        log=[]
        def read(action,room,params,guard,extension=False):
            self.assertTrue(guard() and extension)
            log.append((action,params))
            if action==a:return dict(mediaList=[{'uploader':'private'}])
            return [dict(group_id=42,id='sample_1',name='private')]
        wire=NS(rooms=['42'],bot='100',connected=True,generation=1,_admin_call=read)
        wire.bound_driver=lambda *args:OneBot.bound_driver(wire,*args)
        self.c.app.transport=wire
        p=program()
        p['code']=p['code'].replace('type=all','album_id='+link).replace('talkative_list performer_list','mediaList').replace('==3','==2').replace(" and x[2].isdigit()","").replace("+' fire='+x[2]","")
        p['tests']=[dict(input='data|'+i,expected='talk='+i) for i in '234']
        tool=self.build(a,p)
        self.assertIn('先查询 get_group_album_list',tool['route']['notice'])
        self.assertNotIn(tool['key'],self.session().tools)
        self.grant(tool)
        result=self.session().run([dict(op=tool['key'])])[0]['result']
        self.assertEqual(result,dict(confirmed=True,metrics=dict(talk=1)))
        self.assertEqual(log,[('get_group_album_list',dict(group_id=42)),(a,dict(group_id=42,album_id='sample_1'))])
        for rows in ([],[dict(id='https://example.invalid')],[dict(group_id=44,id='sample')]):
            wire._admin_call=lambda *args,**kw: rows
            with self.assertRaises(ValueError):wire.bound_driver(a,plan,'42','101','313',lambda:True)
        def cancel(*args,**kw):
            active[0]=False
            return [dict(id='sample')]
        wire._admin_call=cancel
        with self.assertRaises(ValueError):wire.bound_driver(a,plan,'42','101','313',lambda:active[0])
        with patch.dict(dr.links.ITEMS,{'get_group_album_list':{'album_id':'string'}}):
            view=self.f.snapshot()['tools'][0]['route']
            self.assertFalse(view['receipt'] or view['granted'])
            self.assertIn('重新构建',view['notice'])
            self.assertNotIn(tool['key'],self.session().tools)
            self.f._save()
            self.assertFalse(self.f.problem)
        self.assertNotIn(tool['key'],self.session().tools)
    def test_novel_unregistered_join_uses_types(self):
        source='get_group_book_list'
        leaf='get_group_book_stats'
        with patch.dict(dr.snow.ACTIONS,{source:('书目','group_id:number','GroupBook[]'),leaf:('书目分布','group_id:number · book_id:string','JsonObject')}),patch.dict(dr.links.ITEMS,{source:{'id':'string','title':'string'}}):
            self.assertEqual(dr.joins(leaf),dict(book_id=['from.get_group_book_list.0.id']))
            self.assertFalse(dr.research(leaf)['offline'])
            plan=dr.parse(leaf,'group_id=group book_id=from.get_group_book_list.2.id','total')
            self.assertEqual(dr.links.lineage(dr.joins(leaf),plan['params']),[('book_id',source,2,'id')])
    @patch.object(policy,'GRANT_ACTIONS',policy.GRANT_ACTIONS | {'set_group_todo'})
    @requires_sdk
    def test_write_ack_not_optional(self):
        a='set_group_todo'
        p=program()
        code=p['code'].replace('type=all','message_id=message').replace('talkative_list performer_list','ok').replace('==3','==2').replace(" and x[2].isdigit()","").replace("+' fire='+x[2]","")
        tests=[dict(input='data|'+i,expected='talk='+i) for i in '234']
        with self.assertRaises(ValueError):dr.verify(a,code.replace("if len(x)","if text!='data|1' and len(x)"),tests)
        v=self.build(a,dict(code=code,tests=tests));self.grant(v)
        def send(a,plan,room,uid,mid,guard):
            self.sent.append(dr.bind(a,plan,room,uid,mid))
            return {}
        self.c.app.transport.bound_driver=send
        action=dict(op=v['key'])
        odd=self.session()
        odd.mid='a1x'
        self.assertFalse(odd.run([action]))
        self.assertEqual(self.f._live(v['key'])['id'],v['id'])
        self.assertTrue(self.session().run([action])[0]['result']['confirmed'])
        self.session().run([action])
        self.assertEqual(self.sent,[{'group_id':42,'message_id':313}])
        def revoked(*args):
            self.grant(v,False)
            return {}
        self.c.app.transport.bound_driver=revoked
        s=research.Tools(self.c.app,'102',int(time.time()),'315',lambda:True,room='42')
        s.question='好耶'
        self.assertFalse(s.run([action]))
        self.assertEqual(self.f.data['effects'][0]['status'],'confirmed')
        self.assertEqual(self.f._live(v['key'])['calls'],1)
    def test_catalog_and_bind_fail_closed(self):
        docs=self.f.docs('',300)['docs']
        self.assertEqual(len(docs),COUNTS['total'])
        self.assertEqual(sum(bool(d.get('research',{}).get('available')) for d in docs),193 if EXTENDED else 31)
        for d in docs:
            if d['kind']!='reference':continue
            cfg=self.f.design_definition(dict(kind='driver',action=d['action']),'')
            forge.validate_spec(cfg['key'],cfg['title'],cfg['spec'])
        for a in ('get_msg','set_group_sign','send_group_sign','set_group_card','set_group_special_title','set_group_ban','send_packet','get_credentials','send_private_msg','delete_msg','get_cookies','set_group_kick','set_group_admin','get_friend_msg_history'):
            if not EXTENDED and a not in dr.snow.ACTIONS:
                with self.assertRaises(ValueError):dr.research(a)
            else:
                self.assertTrue(dr.research(a)['offline'],a)
            with self.assertRaises(ValueError):dr.parse(a,'group_id=group','ok')
        for b,k in [('group_id=42','performer_list'),('group_id=group','user_id'),('group_id=group cookie=x','performer_list'),('','performer_list'),('group_id=group','invalid')]:
            with self.assertRaises(ValueError):dr.parse(HONOR,b,k)
    def test_discover_foreign_interface_and_arbitrary_stage(self):
        x=sr.demo()
        for choice,src in [(dict(kind='driver',action=HONOR),program()),(dict(kind='stage',**x),x)]:
            self.f.discover()
            self.c.pool.responses.extend([choice,src])
            self.f.work_one()
            self.assertEqual(self.f.snapshot()['jobs'][0]['status'],'queued',self.f.snapshot()['jobs'][0]['note'])
            self.assertNotIn('get_credentials',str(self.c.pool.bodies[-1]))
            self.f.work_one()
            self.assertEqual(self.f.snapshot()['jobs'][0]['status'],'live',self.f.snapshot()['jobs'][0]['note'])
        self.assertEqual(self.f._used(),4)
        self.assertTrue(self.session().stages)
        self.assertFalse(self.sent)
    def stage(self,name='measure',after='',origin='',parent=None):
        x=dict(sr.demo(),name=name,after=after)
        ident=self.f.design(dict(kind='stage',parent=parent,**x),origin)
        self.c.pool.responses.append(x)
        self.f.work_one()
        self.assertEqual(self.f._get(ident)['status'],'live',self.f._get(ident)['note'])
        return self.f._get(ident)
    def test_dynamic_chain_live_scope_and_dangling(self):
        p=self.stage()
        scope=self.f._scope('42','')
        self.stage('second','measure',scope)
        self.stage('other')
        s=self.session()
        body=dict(task='群聊',route='direct',text='下雨了吗？')
        self.assertEqual(len(sr.Flow(s,body,[]).before(body,0)[0]['stage_features']),3)
        self.assertEqual(len(self.session('43').stages),2)
        self.f.revert(p['key'],p['version'])
        self.assertEqual([r['name'] for r in sr.order(self.session().stages)],['other'])
        self.c.reload();self.f=self.c.f
        self.assertFalse(self.f.problem)
        alt=dict(name='measure',key='local_key',point='prepare')
        self.assertEqual(len(sr.order(self.session().stages+[alt])),2)
        late=dict(alt,key=p['key'],point='output')
        with self.assertRaises(ValueError):sr.order(self.session().stages+[late])
        self.assertEqual(len(sr.order(self.session().stages+[dict(alt,point='output')])),2)
    def test_failed_stage_falls_back(self):
        old=self.stage()
        new=self.stage(parent=old['id'])
        new['code']="def solve(text): return 'bad'"
        self.f.unchecked.add(new['id'])
        self.assertFalse(self.f._recheck(new))
        self.assertEqual(self.f._live(old['key'])['id'],old['id'])
        self.assertEqual(self.f.snapshot()['jobs'][0]['source'],'自动修复')
    def test_owner_extra_ceiling_never_applies_to_chat(self):
        self.f.data.update(day=forge._day(int(time.time())),used=6,limit=4)
        self.f.set_bonus(10)
        self.assertNotIn('design_extension',self.session().tools)
        self.stage()
        self.assertEqual(self.f._used(),7)
        self.f.set_bonus(0)
        self.assertEqual(self.f.bonus(),0)
        with self.assertRaises(forge.Refused):self.build()
        self.c.reload();self.assertFalse(self.c.f.problem)
        self.assertEqual(self.c.f._used(),7)
        self.assertEqual(self.c.f.data['limit'],4)
