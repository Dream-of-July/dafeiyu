"""Only generated turns, temporary inboxes and in-process fake transports."""
import threading
import time
import unittest
from types import SimpleNamespace as NS
from unittest.mock import patch

from luo import agent_loop, pacing
import test_private_inbox as dm
import test_conversation_flow as groups


class Rules(unittest.TestCase):
    def test_tool_is_local_per_turn_and_bounded(self):
        session = agent_loop.Session(lambda:True)
        pacing.attach(session)
        for invalid in (True,False,'2',None,-1,3.001,float('inf'),float('nan')):
            self.assertFalse(session.run([dict(op='reply_delay',seconds=invalid)])[0]['result']['accepted'])
        self.assertEqual(pacing.resolve('test',{},session),0)
        result=session.run([dict(op='reply_delay',seconds=.55)])[0]['result']
        self.assertTrue(result['local_only'])
        self.assertFalse(result['qq_permission_required'] or result['qq_typing_indicator'] or result['sends_message'])
        self.assertEqual(pacing.resolve('test',{},session),550)
        self.assertEqual(pacing.resolve('test',{'typing_ms':0},session),0)
        self.assertEqual(pacing.resolve('test',{'typing_ms':None},session),550)
        self.assertEqual(pacing.resolve('test',{},agent_loop.Session(lambda:True)),0)
        session.run([dict(op='reply_delay',seconds=1)])
        self.assertEqual(pacing.resolve('test',{},session),1000)
        for value in (True,-1,'5',3001,1e20):
            self.assertEqual(pacing.resolve('test',dict(typing_ms=value)),0)

    def test_wait_bounds_and_early_release(self):
        clock=[5.]
        def advance(seconds):clock[0]+=seconds
        with patch.object(pacing,'time',NS(monotonic=lambda:clock[0],sleep=advance)):
            self.assertEqual(pacing.wait(3000,lambda:True,lambda:False,5,0),3000)
            self.assertEqual(pacing.wait(1200,lambda:True,lambda:True,8,0),0)
            self.assertEqual(pacing.wait(1200,lambda:True,lambda:False,8,179),0)
            self.assertEqual(pacing.wait(1200,lambda:True,lambda:False,8,177),1000)
            self.assertIsNone(pacing.wait(1200,lambda:clock[0]<9.1,lambda:False,9,0))
            self.assertLess(clock[0],9.25)

    def test_explicit_requests_only(self):
        for q in ('以后回复我加一点模拟打字的延迟','今后给我回消息的时候模拟打字延迟','以后模拟打字','以后回复我慢一点'):
            self.assertEqual(pacing.preference(q),pacing.AUTO,q)
        for q in ('代我告诉他以后模拟打字','怎么模拟打字延迟','你可以模拟打字延迟吗','这次慢点回',
                  '以后延迟回复 60 秒','以后等两秒','以后回复我延迟 10 秒','以后模拟打字吗？','我说的是以后模拟打字'):
            self.assertIsNone(pacing.preference(q),q)
        self.assertEqual(pacing.preference('以后请你回复我延迟 1.5 秒。'),1500)
        self.assertEqual(pacing.preference('每次回复我延迟半秒'),500)
        self.assertEqual(pacing.preference('以后别再模拟打字了'),0)
        self.assertLess(pacing.resolve('短',{},None,pacing.AUTO),pacing.resolve('模拟文字'*100,{},None,pacing.AUTO))

    def test_estimate_by_length(self):
        for text in ('', '   ', None, 3, '好', '嗯嗯', '😂😂😂😂😂😂😂😂😂😂', '👍🏻', '！！！？？？。。。'):
            self.assertEqual(pacing.estimate(text),600,repr(text))
        self.assertEqual(pacing.estimate('a'*10),1200)
        self.assertEqual(pacing.estimate('一二三 四五六\n七'),840)
        self.assertEqual(pacing.estimate('你好世界啊'*20),3000)
        self.assertEqual(pacing.resolve('a'*10,{},None,pacing.AUTO),1200)
        self.assertEqual(pacing.resolve('a'*10,{'typing_ms':100},None,pacing.AUTO),100)
        self.assertEqual(pacing.resolve('a'*10,{},None,None),0)
        for n in range(0,60):
            ms=pacing.estimate('字'*n)
            self.assertTrue(600<=ms<=pacing.MAX_MS,ms)


class Private(unittest.TestCase):
    def setUp(self):
        self.c=dm.TestInbox()
        self.c.setUp()
        self.addCleanup(self.c.doCleanups)

    def test_default_silent_and_one_explicit_reply(self):
        c=self.c
        with patch.object(pacing,'wait',return_value=250) as waiting:
            c.feed()
            c.reply=dict(move='pass',typing_ms=400)
            c.feed(mid='2')
            waiting.assert_not_called()
            c.reply=dict(move='answer',text='回复',typing_ms=250)
            c.feed(mid='3')
            c.feed(mid='3')
            waiting.assert_called_once()
            self.assertEqual(waiting.call_args.args[0],250)
            self.assertEqual(len(c.out),2)
            self.assertIn('本机等待 250 毫秒',str(c.view()))

    def test_toolbox_to_one_real_inbox_claim_and_reset_next_turn(self):
        c=self.c
        c.studio.controls=dict(lookup='local')
        c.reply=dict(move='lookup',calls=[dict(op='reply_delay',seconds=0.3)])
        def next_reply():
            if len(c.calls)>1:c.reply=dict(move='answer',text='回复一次')
        c.before=next_reply
        with patch.object(pacing,'wait',return_value=300) as waiting:
            c.feed()
            self.assertIn('reply_delay',c.calls[0][1]['toolbox'])
            self.assertFalse(c.calls[1][1]['tool_results'][0]['result']['qq_permission_required'])
            self.assertEqual(c.out,[(dm.A,'回复一次')])
            c.feed(mid='2')
            self.assertEqual(len(c.out),2)
            waiting.assert_called_once()
            self.assertEqual(waiting.call_args.args[0],300)

    def test_explicit_live_owner_only_retained_and_cancelled(self):
        c=self.c
        with patch.object(pacing,'wait',return_value=1200) as waiting:
            c.feed(dm.A,'1','以后回复我延迟1.2秒')
            c.feed(dm.OWNER,'2','以后回复我延迟1.2秒吗？')
            c.feed(dm.OWNER,'3',[dict(type='reply',data={'id':'2'}),dict(type='text',data={'text':'以后回复我延迟1.2秒'})])
            waiting.assert_not_called()
            c.feed(dm.OWNER,'4','以后回复我延迟1.2秒')
            self.assertEqual(waiting.call_args.args[0],1200)
            c.end()
            c.start()
            c.feed(dm.OWNER,'4','以后回复我延迟1.2秒')
            c.feed(dm.A,'2','你好')
            self.assertNotIn('pacing',c.calls[-1][1]['preferences'])
            self.assertEqual(waiting.call_count,1)
            c.feed(dm.OWNER,'5','今天怎么样')
            self.assertIn('pacing',c.calls[-1][1]['preferences'])
            self.assertEqual(waiting.call_count,2)
            self.assertIn('本人指定的回复节奏',str(c.view(dm.OWNER)))
            c.feed(dm.OWNER,'6','取消打字延迟')
            c.feed(dm.OWNER,'7','早')
            self.assertEqual(waiting.call_count,2)
            self.assertNotIn('pacing',c.calls[-1][1]['preferences'])

    def test_prior_rows_do_not_enable_and_recalled_request_is_ignored(self):
        c=self.c
        with c.inbox._sql,c.inbox.db:
            c.inbox.db.execute("INSERT INTO inbox(uid,mid,ts,text,status) VALUES(?,?,?,?,'sent')",
                               (dm.OWNER,'10',c.now,'以后模拟打字'))
        with patch.object(pacing,'wait',return_value=800) as waiting:
            c.feed(dm.OWNER,'11','再看看')
            waiting.assert_not_called()
            c.feed(dm.OWNER,'12','以后模拟打字')
            with patch.object(c.inbox,'_recalled',side_effect=lambda u,m:m=='12'):
                c.feed(dm.OWNER,'13','新消息')
            waiting.assert_called_once()
            c.now+=15*86400
            c.feed(dm.OWNER,'14','早')
            waiting.assert_called_once()

    def test_new_fresh_turn_preempts_real_wait(self):
        c=self.c
        c.reply=dict(move='answer',text='消息',typing_ms=2900)
        entered=threading.Event()
        original=pacing.wait
        def slow(*args):
            entered.set()
            return original(*args)
        with patch.object(pacing,'wait',side_effect=slow):
            self.assertTrue(c.inbox.submit(c.packet(dm.A,'1'),1))
            self.assertTrue(entered.wait(1))
            c.reply=dict(move='answer',text='另一个回复')
            start=time.monotonic()
            c.feed(dm.B,'2')
            self.assertLess(time.monotonic()-start,1)
            self.assertEqual(c.out,[(dm.A,'消息'),(dm.B,'另一个回复')])

    def test_stop_and_reconnect_during_delay_cancel_without_replay(self):
        c=self.c
        c.reply=dict(move='answer',text='消息',typing_ms=700)
        def reconnect(*args):
            c.wire.generation+=1
            return 1
        with patch.object(pacing,'wait',side_effect=reconnect):
            c.feed(mid='1')
            c.feed(mid='1')
            self.assertFalse(c.out)
        entered=threading.Event()
        original=pacing.wait
        def wait(*args):
            entered.set()
            return original(*args)
        with patch.object(pacing,'wait',side_effect=wait):
            self.assertTrue(c.inbox.submit(c.packet(dm.A,'2'),c.wire.generation))
            self.assertTrue(entered.wait(1))
            c.feed(dm.A,'3','别回了')
            self.assertFalse(c.out)


class Group(unittest.TestCase):
    def setUp(self):
        self.c=groups.Offline()
        self.c.setUp()
        self.addCleanup(self.c.doCleanups)
        old=self.c.engine.model.generate
        self.c.engine.model.generate=lambda *args:dict(old(*args),typing_ms=250)

    def test_before_claim_no_transaction_and_one_reply(self):
        c=self.c
        def wait(ms,guard,busy,*_):
            self.assertEqual(ms,250)
            self.assertFalse(c.db.in_transaction or busy())
            self.assertTrue(guard())
            self.assertEqual(c.db.execute("SELECT stage FROM drafts").fetchone()[0],'ready')
            return ms
        with patch.object(pacing,'wait',side_effect=wait) as waiting:
            c.add(1,'大肥鱼')
            c.run_all()
            c.add(1,'大肥鱼')
            c.run_all()
            waiting.assert_called_once()
            self.assertEqual(len(c.out),1)
            self.assertIn('本机等待 250 毫秒',c.db.execute("SELECT summary FROM lookup_log WHERE mid='1'").fetchone()[0])

    def test_revoke_before_claim(self):
        c=self.c
        def revoke(*args):
            c.live.revoke(groups.ROOM)
            return 1
        with patch.object(pacing,'wait',side_effect=revoke):
            c.add(1,'大肥鱼')
            c.run_all()
            self.assertFalse(c.out)
            self.assertFalse(c.db.execute('SELECT 1 FROM drafts').fetchall())


if __name__=='__main__':unittest.main()
