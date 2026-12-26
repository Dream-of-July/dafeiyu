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
    def test_labels_are_written_together_and_a_recall_at_once(self):
        t,e=self.t,self.e
        with patch.object(timeline.emoji_library,'_write',wraps=timeline.emoji_library._write) as write:
            for mid in range(100,150):t.capture(dict(e,message_id=mid))
            self.assertLessEqual(write.call_count,3)
            t.notice(dict(e,post_type='notice',notice_type='group_recall',message_id=100))
            on_disk=json.loads(t.path.read_text())
            self.assertEqual(on_disk,t.rows)
            self.assertTrue(on_disk[timeline.key(timeline.channel('10',None),100)]['deleted'])
            done=write.call_count
            t.flush()
            self.assertEqual(write.call_count,done)
            t.capture(dict(e,message_id=150))
            self.assertNotEqual(json.loads(t.path.read_text()),t.rows)
            with patch.object(timeline.time,'monotonic',return_value=timeline.time.monotonic()+6):
                t.capture(dict(e,message_id=151))
            self.assertEqual(json.loads(t.path.read_text()),t.rows)
    def test_idle_maintenance_persists_quotes_without_rewriting_clean_file(self):
        from luo import studio
        t,e = self.t,self.e
        clock = [100.]
        def tick(seconds):
            clock[0] += seconds
            return clock[0] > 110
        self.app.halt = NS(wait=tick)
        self.app.timeline, self.app.links, self.app.plan = t, None, None
        with (patch.object(studio.liveconfig, 'binding', return_value=True),
              patch.object(timeline.time, 'monotonic', side_effect=lambda: clock[0]),
              patch.object(timeline.emoji_library, '_write', wraps=timeline.emoji_library._write) as write):
            t.quoted('10', None, '20', '19')
            t.quoted('10', None, '21', '20')
            self.assertEqual(write.call_count, 1)
            studio.Studio._watch(self.app)
            self.assertEqual(write.call_count, 2)
            self.assertEqual(json.loads(t.path.read_text()), t.rows)

    def test_a_recall_that_could_not_be_written_is_written_on_stop(self):
        t,e=self.t,self.e
        t.capture(e)
        for shown,mid in ((True,20),(False,21)):
            self.app.live_allowed=lambda r:shown
            with patch.object(timeline.emoji_library,'_write',side_effect=OSError(28,'full')):
                self.assertRaises(OSError,t.notice,dict(e,post_type='notice',notice_type='group_recall',message_id=mid))
            t.flush()
            self.assertTrue(timeline.Timeline(self.app).withdrawn('10',None,str(mid)))
    def test_a_recall_counts_while_the_group_is_paused(self):
        t,e=self.t,self.e
        t.capture(e)
        self.app.live_allowed=lambda r:False
        with patch.object(t,'_redact') as redact:
            t.notice(dict(e,post_type='notice',notice_type='notify',sub_type='poke',target_id=900))
            t.notice(dict(e,post_type='notice',notice_type='group_recall',group_id=12))
            t.notice(dict(e,post_type='notice',notice_type='group_recall'))
        redact.assert_called_once_with('10','20',e['time'])
        self.assertTrue(t.withdrawn('10',None,'20'))
        self.assertTrue(timeline.Timeline(self.app).withdrawn('10',None,'20'))
        # Nothing new is shown for the time she was away.
        self.assertEqual([r for r in t.rows.values() if r.get('parts') and r['parts'][0]['kind'] in ('recall','poke')],[])
    def test_reactions_show_which_face(self):
        t,e=self.t,self.e
        def react(*ids,kind='add',**more):
            t.notice(dict(e,post_type='notice',notice_type='group_msg_emoji_like',sub_type=kind,operator_id=101,
                          likes=[dict(emoji_id=i,count=1) for i in ids],**more))
        react('128557');react('76');react('76',kind='remove');react('277');react('99999');react('x/../y')
        t.notice(dict(e,post_type='notice',notice_type='group_msg_emoji_like',operator_id=101,likes='bad',time=e['time']-1))
        scope=timeline.channel('10',None)
        # A row kept by an older version has no face to show.
        t.put(scope,'old',[dict(kind='other',actor=timeline.key(scope,'101'),detail='回应了消息')],e['time'],True)
        def seen():
            lines=[];t.enrich(scope,lines,{timeline.key(scope,'101'):'小明'},False)
            return sorted(x['parts'][0]['label'] for x in lines)
        with patch('luo.qq_faces._cache',(1,{'277':'汪汪'})):
            # Same person, message and second: every reaction keeps its own line.
            self.assertEqual(seen(),sorted(['小明用 😭 回应了消息','小明用 👍 回应了消息','小明取消了 👍 回应',
                '小明用 [汪汪] 回应了消息']+['小明回应了消息']*4))
            again=timeline.Timeline(self.app);self.addCleanup(again.clips.clear)
            self.assertEqual(again.rows,t.rows)
        self.assertNotIn('..',t.path.read_text())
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
