"""End-to-end presentation, no network, QQ or credentials."""
from types import SimpleNamespace as NS
from tempfile import TemporaryDirectory
from pathlib import Path
from unittest.mock import patch
import unittest,time,json,base64
import test_chat_path,test_forge
from test_qq_clips import VIDEO
from luo import timeline,media_repair,research,web_lookup,onebot

class Display(unittest.TestCase):
    def setUp(self):
        td=TemporaryDirectory();self.addCleanup(td.cleanup)
        self.app=NS(bot='900',rooms=['10','11'],live_allowed=lambda r:True,private_allowed=lambda u:True,
            home=Path(td.name),inbox=NS(_accepting=True,contacts={'101':{'name':'朋友'}}))
        self.t=timeline.Timeline(self.app)
        self.addCleanup(self.t.clips.clear)
        self.e=dict(time=int(time.time()),post_type='message',message_type='group',group_id=10,user_id=101,self_id=900,message_id=20,
            message=[dict(type='reply',data={'id':'19'}),dict(type='at',data=dict(qq=900)),
                     dict(type='video',data={'file':'base64://'+base64.b64encode(VIDEO).decode()})])
    def test_display_clip_notice_recall(self):
        t,e=self.t,self.e
        t.capture(e)
        a=[dict(mid='19',ts=1,body='旧消息',side='human'),dict(mid='20',ts=2,body='[视频]',side='human')]
        t.notice(dict(e,post_type='notice',notice_type='notify',sub_type='poke',target_id=900))
        scope=timeline.channel('10',None)
        t.enrich(scope,a,{},False)
        self.assertEqual(a[1]['parts'][0]['detail'],'旧消息')
        self.assertEqual(a[1]['parts'][1]['label'],'大肥鱼')
        self.assertIn('戳了戳',a[2]['parts'][0]['label'])
        clip=a[1]['parts'][2]['url']
        self.assertTrue(t.can_play(clip) and t.has_clip('10','20'))
        self.assertEqual(t.clips.get(clip),(VIDEO,'video/mp4'))
        self.assertNotIn('base64',t.path.read_text())
        t.notice(dict(e,post_type='notice',notice_type='group_recall'))
        self.assertFalse(t.can_play(clip))
        self.assertTrue(t.withdrawn('10',None,'20'))
        self.assertFalse(t.is_recalled('101','20'))
        other=timeline.Timeline(self.app)
        other.capture(e)
        self.assertTrue(other.withdrawn('10',None,'20'))
        self.assertFalse(other.withdrawn('11',None,'20'))
        self.assertFalse(other.has_clip('10','20'))
    def test_private_no_cross_scope(self):
        t,e=self.t,self.e
        d=dict(e,message_type='private');del d['group_id']
        t.capture(d,'101')
        t.notice(dict(d,post_type='notice',notice_type='friend_recall'))
        self.assertTrue(t.is_recalled('101','20'))
        self.assertFalse(t.is_recalled('111','20'))
        lines=[dict(ts=e['time'],side='human',text='原话',_mid='20',images=['test'])]
        t.private('101',lines)
        self.assertNotIn('原话',str(lines))
        self.assertFalse(lines[0]['images'])
    def test_backfill(self):
        e=self.e
        item=('10','20','101',e['time'],0)
        for bad in [dict(user_id=999),dict(group_id=99),dict(message_id=900),dict(message_type='private'),dict(time=e['time']-70)]:
            self.assertFalse(media_repair.recover_clip(self.t,'900',item,dict(e,**bad),lambda:True))
        self.assertFalse(media_repair.recover_clip(self.t,'900',item,e,lambda:False))
        self.assertTrue(media_repair.recover_clip(self.t,'900',item,e,lambda:True))
        self.assertTrue(self.t.has_clip('10','20'))
    def test_group_claim(self):
        tc=test_chat_path.Pipeline();tc.setUp();self.addCleanup(tc.doCleanups)
        result=tc.event('你能回复我这一个消息吗？用QQ的那个回复引用功能。')
        claim=tc.engine.claim(result['token'],tc.now)
        parts=onebot._segments(claim['params']['message'],'10')
        self.assertEqual([p['type'] for p in parts],['reply','text'])
        self.assertEqual(str(parts[0]['data']['id']),str(tc.now))

class Search(unittest.TestCase):
    def setUp(self):
        tc=self.tc=test_forge.Lifecycle();tc.setUp();self.addCleanup(tc.doCleanups)
        tc.app.browse=NS(active={'bilibili'},status=lambda:dict(items=[]))
        tc.app.directory=NS(roster={'42':{'members':{'101':{'nickname':'青苗'}}}})
    def session(self,text):
        s=research.Tools(self.tc.app,'101',int(time.time()),'51',lambda:True,room='42')
        s.prepare(dict(task='群聊',direct_text=text,toolbox={}),[])
        return s
    @patch.object(web_lookup,'search')
    def test_search(self,search):
        s=self.session('卡皮巴拉和水豚是同一种动物吗')
        search.side_effect=[dict(backend='fallback',items=[],answer='',reason='cap'),
                            dict(backend='openai',items=[dict(title='水豚',source='公开来源')],answer='水豚')]
        ret=s.run([dict(op='web_search',q='卡皮巴拉',alt='水豚')])
        self.assertTrue(ret[0]['result']['available'])
        self.assertEqual([v.args[0] for v in search.call_args_list],['卡皮巴拉','水豚'])
        self.assertEqual(self.tc.f.snapshot()['autonomy']['lookups'],2)
        self.assertFalse(s.run([dict(op='qq_action',action='get_status')]))
        self.tc.f.set_search(False)
        self.assertNotIn('web_search',self.session('卡皮巴拉是啥').tools)
    @patch.object(web_lookup,'search')
    def test_privacy(self,search):
        for text,q in [('青苗怎么样','青苗'),('别搜卡皮巴拉','卡皮巴拉'),('不要搜','水豚'),('不许搜','水豚')]:
            self.session(text).run([dict(op='web_search',q=q)])
        search.assert_not_called()
        search.return_value=dict(backend='fallback',items=[],answer='',reason='no_key')
        for text,q in [('今天去哪','卡皮巴拉'),('水豚','水豚'),('群里同学刚才提过','青苗 水豚')]:
            self.session(text).run([dict(op='web_search',q=q)])
        self.assertEqual([c.args[0] for c in search.call_args_list],['卡皮巴拉','水豚','水豚'])
    def test_deferred(self):
        from luo.model import _day
        self.tc.f.data.update(day=_day(int(time.time())),used=20)
        s=self.session('主动核实')
        d=s.run([dict(op='save_need',kind='search',spec='先查本机资料再按结果补查',title='公开查证')])
        self.assertTrue(d[0]['result']['accepted'],d)
        self.tc.f.work_one()
        self.assertEqual(self.tc.pool.bodies,[])
        self.assertTrue(self.tc.f.data['jobs'][0]['deferred'])
