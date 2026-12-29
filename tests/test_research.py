"""Bounded retrieval. Only synthetic records, no actual wire or model."""
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import Mock
import tempfile,sqlite3,unittest
from luo import research as r,memory,directory
from luo.model import ModelError
import test_private_inbox as fixtures

class Tools(unittest.TestCase):
    def setUp(self):
        self.now=1780290000
        self.t=tempfile.TemporaryDirectory()
        self.addCleanup(self.t.cleanup)
        p=Path(self.t.name)
        self.db=sqlite3.connect(p/'live.sqlite')
        self.addCleanup(self.db.close)
        self.dir=directory.Directory(p,'900',['10','20'],'101')
        self.app=NS(directory=self.dir,rooms=['10','20'],bot='900',july='101',path=p/'live.sqlite',
          controls={'lookup':'adaptive'},aliases={'10':'拍照小组','20':'画报编辑组'},settings={'timezone':'Asia/Shanghai'},
          live_allowed=lambda x:x in ('10','20'), private_allowed=lambda u:u in ('101','102'))
        with self.db:
            memory.init(self.db,'900')
            directory.init(self.db)
            for room,mid,user,body in [('10','11','101','拍照试新的光圈'),('10','12','102','周五试镜头'),('20','13','102','蓝色画报定稿'),('20','14','102','密码12345678')]:
                peer=memory.handle(self.db,room,user)
                self.db.execute('INSERT INTO lines VALUES(NULL,?,?,?,?,?,?,?,?)',(room,mid,peer,body,self.now-200+int(mid),mid,'human','direct'))
        self.common={('101','10'),('101','20'),('102','10')}
        def membership(op,p,guard):
            assert op=='get_group_member_info'
            return dict(p,role='member') if (str(p['user_id']),str(p['group_id'])) in self.common and guard() else {}
        self.app.transport=NS(moderation=membership,generation=1)
        self.ok=True
    def tools(self,uid='101',room=None):
        return r.Tools(self.app,uid,self.now,'999',lambda:self.ok,room=room,db=self.db if room else None)
    def test_no_leak(self):
        for t in [self.tools('102'),self.tools('101','10')]:
            self.assertNotIn('画报',str(t.catalog()))
            self.assertNotIn('画报',str(t.run([dict(op='find',q='画报',scope=0)])))
            self.assertNotIn('画报',str(t.run([dict(op='recent',scope=2)])))
        self.app.controls['lookup']='local'
        self.assertFalse(self.tools().catalog())
    def old_day(self,marked=520):
        """A day that only QQ still has, with one known message near it. Every ten minutes somebody says something."""
        import json
        noon=1773460800  # 2026-03-14 12:00 in Shanghai
        rows=[dict(message_id=str(5000+n),group_id='10',user_id='102' if n%2 else '101',time=noon-3*86400+n*600,order=n,
                   message=[dict(type='text',data=dict(text=f'旧话第{n}句'))]) for n in range(900)]
        with self.db:
            self.db.executemany("INSERT INTO self_diary(room,day,did) VALUES('10',?,?)",[
                ('2026-03-20',json.dumps(['跟人争粽子甜咸'],ensure_ascii=False)),
                ('2026-03-14',json.dumps(['约好去看浮世绘'],ensure_ascii=False))])
            self.db.execute("INSERT OR REPLACE INTO diary_marks VALUES('10','2026-03-20',?,?)",(str(5000+marked),rows[marked]['time']))
        self.asked=[]
        def history(room,guard,mid,older):
            assert guard()
            self.asked.append((room,older))
            n=int(mid)-5000
            return rows[max(0,n-99):n+1] if older else rows[n:n+100]
        self.app.transport.history=history
        self.app.catchup=NS(_event=lambda x:x)
        return rows
    def test_partial_local_day_is_supplemented_and_incomplete_is_reported(self):
        rows=self.old_day(400)
        item=rows[400]
        with self.db:
            peer=memory.handle(self.db,'10',item['user_id'])
            self.db.execute('INSERT INTO lines VALUES(NULL,?,?,?,?,?,?,?,?)',
                            ('10',item['message_id'],peer,'旧话第400句',item['time'],'','human','history'))
        out,_=self.tools().history('2026-03-14',scope=1)
        self.assertEqual(out['共有'],144)
        self.assertNotIn('说明',out)
        self.app.transport.history=lambda *a:[]
        out,_=self.tools().history('2026-03-14',scope=1,q='不存在')
        self.assertIn('没翻全',out['说明'])

    def test_a_busy_local_day_does_not_wait_for_qq(self):
        self.old_day(400)
        noon=1773460800
        with self.db:
            peer=memory.handle(self.db,'10','102')
            for n in range(r.lookback.RECORDED):
                self.db.execute('INSERT INTO lines VALUES(NULL,?,?,?,?,?,?,?,?)',
                                ('10',f'k{n}',peer,'旧话',noon+n,'','human','history'))
        out,_=self.tools().history('2026-03-14',scope=1)
        self.assertEqual(out['共有'],r.lookback.RECORDED)
        self.assertNotIn('说明',out)
        self.assertEqual(self.asked,[])

    def test_history_at_is_local_clock_on_dst_day(self):
        from datetime import datetime
        from zoneinfo import ZoneInfo
        self.app.settings['timezone']='Europe/London'
        stamp=int(datetime(2026,3,29,9,30,tzinfo=ZoneInfo('Europe/London')).timestamp())
        with self.db:
            peer=memory.handle(self.db,'10','101')
            self.db.execute('INSERT INTO lines VALUES(NULL,?,?,?,?,?,?,?,?)',
                            ('10','dst',peer,'早上九点半',stamp,'','human','history'))
        out,_=self.tools().history('2026-03-29',scope=1,at=9)
        self.assertEqual(out['原话'],['09:30 提问者本人：早上九点半'])

    def test_a_day_that_only_qq_still_has(self):
        for marked,ways in ((700,{True}),(400,{True,False}),(100,{False})):
            with self.subTest(marked=marked):
                self.db.execute('DELETE FROM self_diary')
                self.old_day(marked)
                for t in (self.tools(),self.tools('101','10')):
                    out,_=t.history('2026-03-14',scope=1)
                    self.assertEqual(out['日记'],[dict(日期='2026-03-14',记了=['约好去看浮世绘'])])
                    self.assertEqual((out['共有'],len(out['原话'])),(144,40))
                    self.assertNotIn('说明',out)
                    self.assertEqual(set(self.asked),{('10',way) for way in ways})
                    late,_=t.history('2026-03-14',scope=1,at=23)
                    self.assertEqual(late['共有'],6)
                    self.assertTrue(late['原话'][0].startswith('23:'))
                    one,_=t.history('2026-03-14',scope=1,q='第400句')
                    self.assertEqual(len(one['原话']),1)
    def test_history_accepts_cq_string_messages(self):
        rows=self.old_day(400)
        for row in rows:
            text=row['message'][0]['data']['text']
            row['message']=text+' [CQ:image,file=synthetic] &#91;合成&#93;'
        out,_=self.tools().history('2026-03-14',scope=1,q='第400句')
        self.assertEqual(out['共有'],1)
        self.assertIn('旧话第400句 [图片] [合成]',out['原话'][0])
        self.assertNotIn('说明',out)

    def test_a_number_qq_forgot_gives_way_to_the_next(self):
        rows=self.old_day(700)
        with self.db:
            self.db.execute("INSERT INTO diary_marks VALUES('10','2026-03-15','5450',?)",(rows[450]['time']+86400,))
        read=self.app.transport.history
        def history(room,guard,mid,older):
            if mid=='5450':raise ValueError('unknown message')
            return read(room,guard,mid,older)
        self.app.transport.history=history
        self.assertEqual(self.tools().history('2026-03-14',scope=1)[0]['共有'],144)
    def test_a_forgotten_number_inside_the_day_gives_way_too(self):
        rows=self.old_day(700)
        with self.db:
            self.db.execute("INSERT INTO diary_marks VALUES('10','2026-03-14','5450',?)",(rows[450]['time'],))
        read=self.app.transport.history
        self.app.transport.history=lambda room,guard,mid,older:[] if mid=='5450' else read(room,guard,mid,older)
        self.assertEqual(self.tools().history('2026-03-14',scope=1)[0]['共有'],144)
    def test_the_diary_finds_the_day(self):
        self.old_day()
        t=self.tools('101','10')
        self.assertEqual([x['日期'] for x in t.history(q='浮世绘')[0]['日记']],['2026-03-14'])
        self.assertEqual(len(t.history('2026-03')[0]['日记']),2)
        self.assertEqual(self.asked,[])
    def test_an_old_day_without_what_was_cleared_or_recalled(self):
        rows=self.old_day()
        with self.db:
            self.db.execute('INSERT INTO person_cutoff VALUES(?,?)',('102',rows[-1]['time']))
            self.db.execute('INSERT INTO withdrawn VALUES(?,?,?)',('10',rows[400]['message_id'],0))
        self.assertEqual(self.tools().history('2026-03-14',scope=1)[0]['共有'],71)
    def test_qq_has_nothing_or_fails(self):
        self.old_day()
        for history in (Mock(side_effect=ValueError('busy')),lambda *a:[]):
            self.app.transport.history=history
            out,_=self.tools().history('2026-03-14',scope=1)
            self.assertEqual(out['原话'],[])
            self.assertIn('没翻全',out['说明'])
        for bad in (dict(day='昨天'),dict(day='2026-13-01'),dict(),dict(day='2026-03-14',at=24)):
            with self.assertRaises(ValueError):self.tools().history(scope=1,**bad)
        with self.assertRaises(ValueError):self.tools('102').history('2026-03-14',scope=2)
    def test_match_expand(self):
        t=self.tools()
        first=t.run([dict(op='find',scope=0,q='光圈')])
        self.assertIn('拍照试新的光圈',str(first))
        self.assertNotIn('画报定稿',str(first))
        second=t.run([dict(op='around',ref=1)])
        self.assertIn('周五试镜头',str(second))
        self.assertNotIn('画报定稿',str(second))
        self.assertNotIn('试镜头',str(t.trace))
        self.assertNotIn('12345678',str(t.run([dict(op='recent',scope=2)])))
        self.ok=False
        self.assertFalse(t.run([dict(op='recent',scope=2)]))
    def test_decide_search_follow(self):
        t=self.tools()
        pool=Mock()
        pool.generate.side_effect=[dict(move='lookup',calls=[dict(op='find',scope=0,q='光圈')]),dict(move='lookup',calls=[dict(op='around',ref=1)]),dict(move='answer',text='是拍照小组')]
        out=t.generate(pool,'说明',dict(task='私聊',text='这是哪个群',recent=[]),['test-image'],self.now)
        self.assertEqual(out['text'],'是拍照小组')
        self.assertEqual(pool.generate.call_count,3)
        self.assertIn('周五试镜头',str(pool.generate.call_args.args[1]))
    def test_stop_on_bad_plan(self):
        t=self.tools()
        for tool in [dict(op='delete_msg'),dict(op='recent',scope=3),dict(op='find',scope=0,q=''),dict(op='find',scope=0,q='密码'),dict(op='recent',scope=True),dict(op='find',scope=2,q='画报',uid='101')]:
            self.assertFalse(t.run([tool]))
        self.assertFalse(t.run({'op':'recent'}))
    def test_no_search_after_revocation(self):
        t=self.tools()
        self.app.controls['lookup']='off'
        self.assertFalse(t.run([dict(op='find',q='镜头',scope=0)]))
        self.assertFalse(t.catalog())

    def test_leave_and_join(self):
        t=self.tools('102')
        self.assertEqual(len(t.catalog()),1)
        self.common.add(('102','20'))
        self.assertEqual(len(self.tools('102').catalog()),2)
        self.common.clear()
        self.assertFalse(t.recheck())
        t=self.tools('101')
        self.assertFalse(t.catalog())

    def test_cancellation(self):
        t=self.tools()
        model=Mock()
        self.ok=False
        with self.assertRaises(ModelError):
            t.generate(model,'',dict(text='哪个群'),[],self.now)
        model.generate.assert_not_called()

    def test_direct_and_group_scope(self):
        app=self.app
        from luo import engine,live,rhythm,member_details
        with self.db:
            live._init(self.db,app.bot)
            rhythm.set_schedule(self.db,[('00:00','chat')])
        model=Mock()
        model.generate.side_effect=[dict(move='lookup',calls=[dict(op='find',q='镜头')]),
            dict(move='answer',text='有人提过周五试镜头。',moderation='mute')]
        bot=engine.Engine(self.db,engine.Config('900',frozenset({'10'}),curiosity=False),model)
        bot.studio=app
        draft=bot.hear(dict(group_id='10',self_id=app.bot,user_id='101',message_id='999',message='大肥鱼，上次说什么来着'),self.now)
        self.assertEqual(draft['text'],'有人提过周五试镜头')
        self.assertEqual(model.generate.call_count,2)
        self.assertIn('周五试镜头',str(model.generate.call_args.args[1]['tool_results']))
        self.assertNotIn('画报定稿',str(model.generate.call_args.args))
        self.assertFalse(bot.management)
        self.assertIsNotNone(bot.claim(draft['token'],self.now))
        self.assertTrue(bot.settle(draft['token'],'1009',self.now))
        self.assertIn('查找发言',self.db.execute('select summary from lookup_log where mid=?',('999',)).fetchone()[0])

class Conversation(unittest.TestCase):
    def setUp(self):
        f=fixtures.TestInbox()
        self.fx=f
        f.setUp()
        self.addCleanup(f.doCleanups)
        self.d=Path(f.studio.home)
        f.studio.path=self.d/'chat.sqlite'
        f.studio.rooms=['10','20']
        f.studio.aliases={'10':'动画群','20':'摄影群'}
        f.studio.directory=directory.Directory(self.d,f.studio.bot,f.studio.rooms,f.studio.july)
        f.studio.live_allowed=lambda r:r in f.studio.rooms
        f.studio.controls={'lookup':'adaptive'}
        self.active=True
        f.wire.moderation=lambda action,p,guard:dict(p,role='member') if self.active and guard() else {}
        with closing(sqlite3.connect(f.studio.path)) as db,db:
            memory.init(db,fixtures.BOT)
            directory.init(db)
            peer=memory.handle(db,'20',fixtures.A)
            db.execute('INSERT INTO lines VALUES(NULL,?,?,?,?,?,?,?,?)',('20','7',peer,'新镜头好重',fixtures.NOW-100,'7','human','direct'))
    def test_follow_screenshot_and_verify(self):
        f=self.fx
        steps=iter([dict(move='answer',text='刚刚有人说了一句'),dict(move='answer',text='看到了'),
                    dict(move='lookup',calls=[dict(op='find',q='新镜头',scope=0)]),dict(move='answer',text='摄影群。')])
        f.before=lambda:setattr(f,'reply',next(steps))
        f.feed(fixtures.A,'1','群里怎么没人说话')
        self.assertIn('新镜头好重',str(f.calls[-1][1]))
        f.feed(fixtures.A,'2',[dict(type='image',data=dict(file=fixtures.PNG))])
        f.feed(fixtures.A,'3','你觉得这是哪个群')
        self.assertEqual(len(f.calls[-1][2]),1)
        self.assertIn('新镜头好重',str(f.calls[-1][1]))
        self.assertEqual(len(f.out),3)
        self.assertEqual(f.out[-1][1],'摄影群')
        self.assertIn('查找发言',str(f.view()['items'][-1]['basis']))
        self.assertNotIn('新镜头好重',str(f.view()['items'][-1]['basis']))
        f.before=lambda:None
        f.feed(fixtures.B,'4','这是哪个群')
        self.assertEqual(f.calls[-1][2],[])
        f.feed(fixtures.A,'5','那明天见')
        self.assertEqual(f.calls[-1][2],[])
        f.feed(fixtures.A,'6','再看这张图')
        self.assertEqual(f.calls[-1][2],[])
    def test_stop_when_membership_changes(self):
        f=self.fx
        f.before=lambda:setattr(self,'active',False)
        f.feed(fixtures.A,'1','群里怎么样了')
        self.assertFalse(f.out)
    def test_preview_switch_and_contact(self):
        f=self.fx
        f.studio.controls['lookup']='local'
        f.feed(fixtures.A,'1','我选蓝色')
        f.feed(fixtures.B,'2','我选紫色')
        first=dict(move='lookup',calls=[dict(op='direct',q='我选')])
        f.reply=first
        f.before=lambda:setattr(f,'reply',first if len(f.calls)==3 else dict(move='answer',text='蓝色'))
        f.feed(fixtures.A,'3','我选什么颜色')
        last=f.calls[-1][1]
        self.assertIn('我选蓝色',str(last))
        self.assertNotIn('紫色',str(last))
        self.assertNotIn('find',last['toolbox'])
        self.assertEqual(last['topics'],[])
        f.studio.controls['lookup']='off'
        f.feed(fixtures.A,'4','看看群里')
        self.assertNotIn('toolbox',f.calls[-1][1])
        self.assertEqual(f.calls[-1][1]['topics'],[])
