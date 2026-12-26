"""Offline only: no files, timers, sockets, providers or QQ credentials."""
import sqlite3
import threading
import unittest
from collections import OrderedDict, deque
from types import SimpleNamespace
from unittest.mock import patch

from luo import conversation_flow as flow, engine, live

NOW = 1780290000
BOT, ROOM, USER = '12345', '22222', '34567'


class Offline(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(':memory:')
        self.addCleanup(self.db.close)
        clock = patch.object(live, '_now', return_value=NOW)
        clock.start()
        self.addCleanup(clock.stop)
        with self.db:
            live._init(self.db, BOT)
        self.calls, self.out = [], []
        self.during = lambda: None
        self.engine = engine.Engine(self.db, engine.Config(BOT, frozenset([ROOM]), adapt=False,
                                                          curiosity=False, direct_only=True),
                                    SimpleNamespace(generate=self.generate, model='offline'))
        self.engine.controls['writer'] = False  # Original four-line continuation contract.
        wire = SimpleNamespace(generation=1, connected=True, send=self.send)
        app = SimpleNamespace(live_allowed=lambda room: room == ROOM, engine=lambda room, db: self.engine)
        self.live = live.Live.__new__(live.Live)
        vars(self.live).update(bot=BOT, rooms={ROOM}, _cv=threading.Condition(), _running=True,
            _stopped=False, _queues=OrderedDict(), _pending={}, _controls=deque(), _epoch={ROOM:0},
            _idle={}, _errors={}, _sweep=0, _dropped=0, transport=wire, app=app,
            _stop_reader=self.db)

    def generate(self, system, ctx, images, now):
        self.calls.append(ctx)
        self.during()
        return dict(move='answer', text='测试结果')

    def send(self, room, segments, guard):
        self.assertTrue(guard())
        self.out.append((room, segments))
        return ('sent', '8888')

    def add(self, mid, body, age=0, uid=USER, history=False):
        self.assertTrue(self.live.submit(dict(group_id=ROOM, self_id=BOT, user_id=uid, time=NOW-age,
            message_id=str(mid), message=body, post_type='message', message_type='group'), history))
        return self.live._queues[ROOM][-1]

    def pop(self):
        return self.live._next()[2]

    def run_all(self):
        while self.live._queues:
            job = self.pop()
            self.live._run(self.db, job)
            self.live._pending.pop(job.key)

    def test_one_answer_three_real_rows(self):
        self.add(1, '大肥鱼', 8)
        self.add(2, '我有个问题', 5)
        self.add(3, '明天几点？')
        self.run_all()
        self.assertEqual([c['text'] for c in self.calls], ['大肥鱼\n我有个问题\n明天几点？'])
        self.assertEqual(len(self.out), 1)
        self.assertEqual(self.db.execute('SELECT mid,body FROM lines ORDER BY seq').fetchall(),
            [('1','大肥鱼'),('2','我有个问题'),('3','明天几点？'),('8888','测试结果')])
        self.assertEqual(self.db.execute("SELECT mid,status FROM live_turns ORDER BY mid").fetchall(),
            [('1','sent'),('2','silent'),('3','silent')])
        self.add(2, '大肥鱼，重放')
        self.run_all()
        self.assertEqual(len(self.calls), 1)

    def test_quote_own(self):
        self.db.execute("INSERT INTO lines VALUES(NULL,?,?, 'self','旧回复',?,'a','self','direct')", (ROOM,'77',NOW-10))
        self.add(1, '[CQ:reply,id=77]这个', 1)
        self.add(2, '还有吗')
        self.run_all()
        self.assertEqual(len(self.out), 1)
        self.assertIn('还有吗', self.calls[0]['text'])

    def test_boundaries(self):
        for first, second, uid, age, history in [
            ('普通消息','继续',USER,2,False), ('大肥鱼','继续','54321',2,False),
            ('大肥鱼','@小明',USER,2,False), ('大肥鱼','[CQ:at,qq=54321]在吗',USER,2,False),
            ('大肥鱼','[CQ:reply,id=77]继续',USER,2,False), ('[CQ:reply,id=77]问你','补充',USER,2,False),
            ('大肥鱼','继续',USER,9,False), ('大肥鱼','继续',USER,2,True),
            ('大肥鱼','小王，明天',USER,1,False), ('大肥鱼','大肥鱼在吗',USER,1,False),
            ('大肥鱼','[CQ:image,file=x]',USER,2,False), ('大肥鱼','问'*81,USER,2,False),
            ('大肥鱼 @小王','补充',USER,2,False), ('大肥鱼','别回了',USER,2,False), ('[CQ:at,qq=54321]大肥鱼','继续',USER,1,False)]:
            with self.subTest(first=first, second=second):
                self.live._queues.clear()
                self.live._pending.clear()
                self.add(1,first,age)
                self.add(2,second,0,uid,history)
                self.assertFalse(flow._prefix(self.live,self.db,self.engine,self.pop(),NOW))

    def test_stops_with_no_send(self):
        self.add(1,'大肥鱼',2)
        self.add(2,'等一下',1)
        self.add(3,'别回了')
        self.run_all()
        self.assertEqual(self.out, [])

    def test_revocation_during_generation(self):
        self.add(1,'大肥鱼',1)
        self.add(2,'什么情况')
        self.during = lambda: self.live.revoke(ROOM)
        self.run_all()
        self.assertEqual((len(self.calls),len(self.out)),(1,0))

    def test_stop_during_generation(self):
        self.add(1,'大肥鱼',1)
        self.add(2,'什么情况')
        self.during = lambda: self.add(3,'别回了')
        self.run_all()
        self.assertEqual((len(self.calls),len(self.out)),(1,0))

    def test_replayed_stop_does_not_cancel_new_reply(self):
        self.add(1, '别回了')
        self.run_all()
        self.add(2, '大肥鱼，新的问题')
        self.during = lambda: self.add(1, '别回了')
        self.run_all()
        self.assertEqual(len(self.out), 1)

    def test_model_failure_preserves_grouped_input(self):
        self.add(1,'大肥鱼',1)
        self.add(2,'还有这件事')
        self.during = lambda: (_ for _ in ()).throw(RuntimeError('synthetic'))
        with self.assertRaises(RuntimeError):
            self.live._run(self.db,self.pop())
        self.assertEqual(self.db.execute('SELECT mid FROM lines ORDER BY seq').fetchall(), [('1',), ('2',)])
        self.assertEqual(self.db.execute("SELECT reason FROM live_turns WHERE mid='2'").fetchone(), ('grouped',))
        self.run_all()
        self.assertEqual((len(self.calls), len(self.out)), (1, 0))

    def test_abandon_on_rollback(self):
        self.add(1,'大肥鱼',1)
        self.add(2,'还有这件事')
        with patch.object(engine.events, 'observe', side_effect=RuntimeError('synthetic')):
            with self.assertRaises(RuntimeError):
                self.live._run(self.db,self.pop())
        self.assertEqual(self.db.execute('SELECT count(*) FROM lines').fetchone()[0],0)
        self.assertIsNone(self.db.execute("SELECT 1 FROM live_turns WHERE mid='2'").fetchone())
        self.assertEqual(self.pop().key,(ROOM,'2'))

    def test_no_reordering_or_skipping(self):
        self.add(1, '[CQ:at,qq=12345]请问', 6)
        self.add(2, '这个', 5)
        self.add(3, '路过', 4, '54321')
        self.add(4, '还有这个')
        self.assertEqual([m['id'] for m in flow._prefix(self.live,self.db,self.engine,self.pop(),NOW)], ['1','2'])

    def test_cap_four_and_no_sliding_window(self):
        self.add(1,'大肥鱼',7)
        for n in range(2,7):
            self.add(n,'补充'+str(n),7-n)
        self.assertEqual([m['id'] for m in flow._prefix(self.live,self.db,self.engine,self.pop(),NOW)],
                         ['1','2','3','4'])

    def test_monotonic_time_and_source(self):
        self.add(1,'大肥鱼',1)
        other = self.add(2,'继续')
        head = self.pop()
        for attr, value in [('queued',head.queued+8.1),('queued',head.queued-.1),('generation',2),
                             ('wire',object()),('epoch',1),('cancel','revoked')]:
            with self.subTest(condition=attr), patch.object(other,attr,value):
                self.assertFalse(flow._prefix(self.live,self.db,self.engine,head,NOW))
        with patch.dict(other.event,group_id='88888'):
            self.assertFalse(flow._prefix(self.live,self.db,self.engine,head,NOW))

    def test_revocation_before_run(self):
        self.add(1,'大肥鱼',1)
        self.add(2,'继续')
        self.live.revoke(ROOM)
        self.run_all()
        self.assertEqual((self.calls,self.out),([],[]))

    def test_unambiguous_name(self):
        self.add(1,'@大肥鱼',1)
        self.add(2,'继续')
        self.run_all()
        self.assertEqual(len(self.out),1)
        self.assertEqual(self.calls[0]['text'],'@大肥鱼\n继续')

    def test_stale_gate_still_wins(self):
        with patch.object(live.time, 'monotonic', return_value=100):
            self.add(1,'大肥鱼',7)
            for n in range(2,9):
                self.add(n,'补充'+str(n),8-n)
            self.live._run(self.db,self.pop())
        self.assertEqual((self.calls,self.out),([],[]))

    def test_no_merge_with_previous_receipt(self):
        self.add(1,'大肥鱼',1)
        self.add(2,'继续')
        self.db.execute("INSERT INTO live_turns(room,mid,ts,status) VALUES(?,'2',?,'unknown')",(ROOM,NOW))
        self.assertFalse(flow._prefix(self.live,self.db,self.engine,self.pop(),NOW))


if __name__ == '__main__':
    unittest.main()
