"""What she missed while she was closed. A real ledger and worker, a scripted QQ, no provider."""
from types import SimpleNamespace as NS
from unittest import TestCase
from unittest.mock import patch
import json
import threading

import test_mate_live
from test_owner_name import use_legacy_owner as setUpModule
from luo import cards, catchup, onebot, scene

BOT, ROOM = '999', '10'


class QQ:
    """Answers like SnowLuma: pages are oldest first and include the message they start from."""
    def __init__(self, rows, knows=None):
        self.rows, self.knows = rows, len(rows) if knows is None else knows
        self.rooms, self.bot, self.connected = frozenset([ROOM]), BOT, True
        self.halt, self.asked, self.failures = threading.Event(), [], []
        self.generation = 1

    def newest(self):
        return self.rows[max(0, self.knows-100):self.knows]

    def history(self, room, guard, mid='', older=True):
        assert guard()
        self.asked.append((mid, older))
        if self.failures and (error := self.failures.pop(0)):
            raise error
        if not mid:
            return self.newest()
        at = next(i for i, row in enumerate(self.rows) if row and str(row.get('message_id')) == mid)
        return self.rows[max(0, at-99):at+1] if older else self.rows[at:at+100]


class Missed(test_mate_live.Worker):
    # Only the helpers. The cases of the other file run there.
    for _name in dir(test_mate_live.Worker):
        if _name.startswith('test_'):
            locals()[_name] = None
    del _name

    def row(self, number, ago, text='合成闲聊', uid=101, **more):
        return dict(dict(message_type='group', sub_type='normal', group_id=int(ROOM), user_id=uid, message_id=number,
                         message_seq=number, time=self.now-ago, sender=dict(user_id=uid, card='样本甲'),
                         message=[dict(type='text', data=dict(text=text))]), **more)

    def known(self, ago=3600):
        """The last thing she took in before she was closed."""
        self.add('关机前的一句', time=int(self.now)-ago)
        with self.db:
            self.live._process(self.db, *self.live._next(self.db))
            self.db.execute('UPDATE lines SET ts=?', (self.now-ago,))
            self.db.execute('UPDATE live_turns SET ts=?', (self.now-ago,))
        self.live.mate.attention.stop(ROOM)

    again = 0, 0

    def work(self, seconds):
        if self.live._queues:
            self.step()
        else:
            self.now += seconds

    def open(self, rows, knows=None, *, since=0, failures=()):
        self.qq = QQ(rows, knows)
        self.qq.failures, self.qq.send = list(failures), self.send
        self.live.transport = self.app.transport = self.qq
        self.app.live, self.app.path = self.live, self.path
        self.app.catchup = catchup.Catchup(self.app)
        wire = self.qq._current = NS(since=int(self.now)-since)
        with patch.object(catchup, 'AGAIN', self.again), patch.object(catchup.time, 'sleep', side_effect=self.work):
            self.app.catchup._run(wire, wire.since, [ROOM])

    def drain(self):
        while self.live._queues:
            self.step()
        super().drain()

    def stored(self):
        return [mid for mid, in self.db.execute("SELECT mid FROM lines WHERE kind='history' ORDER BY ts,seq")]

    def test_ai_history_stays_in_chat_only(self):
        from luo import other_ai
        self.known()
        with self.db:
            other_ai.choose(self.db, '102', 'yes', self.now)
        self.open([self.row(100, 1, '大肥鱼在吗', uid=102)])
        self.drain()
        self.assertEqual(self.stored(), ['100'])
        self.assertEqual(self.db.execute('SELECT mid FROM lines_ai').fetchall(), [('100',)])
        self.assertFalse(self.calls or self.sent)

    def test_missed_talk_is_stored_and_nobody_gets_an_answer(self):
        self.known()
        self.open([self.row(100+i, 1800-i, '大肥鱼你在吗') for i in range(5)])
        self.drain()
        self.assertEqual(self.stored(), ['100', '101', '102', '103', '104'])
        for _ in range(30):
            self.now += 10
            self.assertFalse(self.live.busy())
        self.assertFalse(self.calls or self.sent)

    def test_connection_second_is_history_and_deduplicated_by_mid(self):
        self.known()
        rows = [self.row(100, 1), self.row(101, 0, '大肥鱼你在吗'),
                self.row(102, 0), self.row(102, 0), self.row(103, -1)]
        self.open(rows, knows=2)
        self.drain()
        self.assertEqual(self.stored(), ['100', '101', '102'])
        self.assertFalse(self.gap() or self.calls or self.sent)
        self.add('大肥鱼你在吗', message_id='101')
        self.drain()
        self.assertFalse(self.calls or self.sent)
        self.assertEqual(self.db.execute("SELECT count(*) FROM lines WHERE mid='101'").fetchone()[0], 1)
        self.now += 60
        self.open(rows[:-1])
        self.assertEqual(self.stored(), ['100', '101', '102'])
        self.assertFalse(self.calls or self.sent)

    def test_the_next_question_shows_both_parts_apart(self):
        self.known()
        self.open([self.row(100, 1800, '昨天那件事定了'), self.row(101, 1700, '周六去')])
        self.drain()
        self.now += 5
        self.script.append(dict(say=['周六'], to=100, react='赞'))
        self.add('大肥鱼，刚才他们说哪天去')
        self.drain()
        text = self.calls[0][1].text
        parts = [text.index(x) for x in ('关机前的一句', scene._AWAY, '昨天那件事定了', '周六去', scene._BACK,
                                         '—— 下面是你没看过的 ——', '刚才他们说哪天去')]
        self.assertEqual(parts, sorted(parts))
        self.assertEqual(len(self.sent), 1)
        self.assertNotIn('reply', json.dumps(self.sent))

    def test_an_answer_never_lands_on_an_old_message(self):
        self.known()
        self.open([self.row(100, 1800, '昨天那件事定了', uid=202)])
        self.drain()
        self.now += 5
        number = self.db.execute("SELECT seq%1000 FROM lines WHERE mid='100'").fetchone()[0]
        self.script.append(dict(say=['好的'], to=number, quote=True))
        self.add('大肥鱼，在不在')
        self.drain()
        self.assertEqual(len(self.sent), 1)
        self.assertNotIn('"100"', json.dumps(self.sent))
        self.assertEqual(self.db.execute("SELECT count(*) FROM notes WHERE trigger='100'").fetchone()[0], 0)

    def test_only_the_gap_is_taken(self):
        self.known(3600)
        rows = [self.row(90, 7200), self.row(100, 1800), self.row(101, 1700, uid=int(BOT)),
                self.row(102, 1600, group_id=20), self.row(103, 60), self.row(104, 10)]
        self.add('合成闲聊', message_id='103', time=self.now-60)
        self.step()
        self.open(rows, since=60)
        self.drain()
        self.assertEqual(self.stored(), ['100'])  # 103 and 104 come in live and may be answered.

    def test_a_long_gap_is_read_back_page_by_page_and_keeps_the_latest(self):
        self.known(3*86400)
        rows = [self.row(1000+i, 50000-i*60) for i in range(800)]
        self.open(rows)
        self.drain()
        self.assertEqual(self.stored(), [str(1600+i) for i in range(200)])
        self.assertLessEqual(len(self.qq.asked), 5)
        self.now += 60
        self.open(rows)
        self.drain()
        self.assertEqual(len(self.stored()), 200)

    def test_what_is_older_than_half_a_day_stays_out(self):
        self.known(3*86400)
        self.open([self.row(100, 13*3600), self.row(101, 11*3600)])
        self.drain()
        self.assertEqual(self.stored(), ['101'])

    def test_qq_was_closed_too(self):
        self.known()
        rows = [self.row(1000+i, 3500-i*10) for i in range(250)]
        self.open(rows, knows=1)
        self.drain()
        self.assertEqual(self.stored(), [str(1050+i) for i in range(200)])
        self.assertEqual([older for _, older in self.qq.asked[1:4]], [False]*3)

    def test_a_group_she_has_just_joined_is_not_read(self):
        self.open([self.row(100, 1800)])
        self.assertFalse(self.qq.asked or self.live._pending)

    def test_a_muted_group_is_not_read(self):
        self.known()
        self.app.modes[ROOM] = 'mute'
        self.open([self.row(100, 1800)])
        self.assertFalse(self.qq.asked or self.live._pending)

    def test_what_was_said_before_a_person_was_cleared_stays_gone(self):
        self.known()
        with patch.object(cards, 'cleared', side_effect=lambda db, uid, ts: uid == '101'):
            self.open([self.row(100, 1800), self.row(101, 1700, uid=202)])
        self.assertFalse(self.gap())
        self.assertEqual(self.stored(), ['101'])

    def test_qq_is_asked_again_once_and_a_partial_answer_is_kept(self):
        self.known()
        rows = [self.row(1000+i, 3500-i*10) for i in range(150)]
        self.open(rows, failures=[OSError()])
        self.drain()
        self.assertEqual(len(self.stored()), 150)
        self.now += 2000
        self.again = 0,
        rows = [self.row(5000+i, 1900-i*10) for i in range(150)]
        self.open(rows, failures=[None, None, None, OSError()])
        self.assertEqual(len(self.stored()), 250)
        self.assertTrue(self.gap())

    def gap(self):
        return self.db.execute('SELECT * FROM away').fetchall()

    def test_an_open_gap_survives_live_messages_and_a_restart(self):
        self.known()
        rows = [self.row(1000+i, 3500-i*10) for i in range(150)]
        self.again = 0,
        self.open(rows, failures=[OSError()])
        self.add('大家好', uid='202')
        self.step()
        self.now += 60
        self.open(rows)  # A new Catchup, as after a restart.
        self.assertEqual(len(self.stored()), 150)
        self.assertFalse(self.gap())

    def test_every_group_notes_its_gap_before_new_messages_come_in(self):
        self.known()
        self.open([])
        with self.db:
            self.db.execute('DELETE FROM away')
        with patch.object(catchup.threading, 'Thread') as thread:
            self.app.catchup.start(NS(since=int(self.now)))
        thread.return_value.start.assert_called_once()
        self.assertEqual(self.gap(), [(ROOM, self.now-3600-catchup.MARGIN)])
        self.assertEqual(self.app.catchup.holding(), {ROOM})

    def test_inconsistent_pages_keep_first_messages_and_retry_the_gap(self):
        self.known()
        rows = [self.row(100, 1500), self.row(101, 1490), self.row(102, 20)]
        original = QQ.history
        def partial(qq, room, guard, mid='', older=True):
            if mid and older:
                return rows[-1:]
            return original(qq, room, guard, mid, older)
        with patch.object(QQ, 'history', partial):
            self.open(rows)
        self.assertEqual(self.stored(), ['100', '101', '102'])
        self.assertTrue(self.gap())
        self.now += 60
        self.open([self.row(99, 1700)] + rows)
        self.assertEqual(self.stored(), ['99', '100', '101', '102'])
        self.assertFalse(self.gap())

    def test_conflicting_time_does_not_discard_the_cached_message(self):
        self.known()
        rows = [self.row(100, 1500), self.row(101, 20)]
        with patch.object(QQ, 'newest', return_value=rows):
            self.open([self.row(100, 7200), rows[1]])
        self.assertEqual(self.stored(), ['100', '101'])
        self.assertTrue(self.gap())

    def test_a_hole_in_what_qq_remembers_is_filled(self):
        self.known()
        rows = [self.row(1000+i, 3700-i*20) for i in range(160)] + [self.row(2000, 0)]
        self.open(rows)
        whole = self.stored()
        with self.db:
            self.db.execute("DELETE FROM lines WHERE kind='history'")
            self.db.execute("DELETE FROM live_turns WHERE status='history'")
        cached = rows[:8]+rows[-1:]
        with patch.object(QQ, 'newest', lambda qq: cached):
            self.open(rows)
        self.assertEqual(self.stored(), whole)
        self.assertGreater(len(whole), 150)

    def test_a_gap_too_long_for_one_try_goes_on_in_the_next(self):
        self.known(3*86400)
        rows = [self.row(10000+i, 3*86400-i*400) for i in range(648)]
        with patch.object(catchup, 'PAGES', 5):
            self.again = 0,
            self.open(rows, knows=1)
            self.assertFalse(self.stored())
            self.assertTrue(self.gap())
            self.open(rows, knows=600)
        self.assertEqual(self.stored()[-1], '10647')
        self.assertFalse(self.gap())

    def test_a_group_switched_off_while_the_rows_wait(self):
        self.known()
        self.again = 0,
        work, self.work = self.work, lambda seconds: (self.app.modes.update({ROOM: 'mute'}), work(seconds))
        self.open([self.row(100, 1800), self.row(101, 1700)])
        while self.live._queues:
            self.step()
        self.assertFalse(self.stored())
        self.assertTrue(self.gap())

    def test_a_message_that_failed_on_the_way_is_taken_again(self):
        self.known()
        rows = [self.row(100, 1800), self.row(101, 1700)]
        self.again = 0,
        whole = self.app.engine
        self.app.engine = lambda room, db: (_ for _ in ()).throw(OSError('disk'))
        self.open(rows)
        self.assertFalse(self.stored())
        self.assertTrue(self.gap())
        self.app.engine = whole
        with self.db:  # She stopped in the middle of the second one.
            self.db.execute("UPDATE live_turns SET status='skipped',reason='interrupted' WHERE mid='101'")
        self.live._errors.clear()
        self.open(rows)
        self.assertEqual(self.stored(), ['100', '101'])
        self.assertFalse(self.gap() or self.calls or self.sent)

    def test_old_words_are_no_part_of_a_new_request(self):
        asked = []
        self.tools(lambda app, db, model, ask, **k: asked.append(ask) or self.found(text='合成结果'))
        self.known()
        self.open([self.row(100, 1800, '帮我做一个新工具')])
        self.now += 5
        self.script.extend([dict(say=['稍等'], need='天气'), dict(say=['晴'])])
        self.add('大肥鱼，查一下天气')
        self.drain()
        self.assertEqual(len(asked), 1)
        self.assertNotIn('新工具', repr(asked[0]))

    def test_broken_rows_are_left_out(self):
        self.known()
        good = self.row(100, 1800)
        self.open([None, {}, dict(good, message_id='x'), dict(good, message_id=5, time='1'),
                   dict(good, message_id=6, group_id=None), dict(good, message_id=7, sender=3, user_id=None), good])
        self.drain()
        self.assertEqual(self.stored(), ['100'])

    def test_she_waits_for_the_background_but_not_for_long(self):
        self.known()
        self.open([])
        self.app.catchup.reading[ROOM] = self.now
        self.assertEqual(self.live.mate._held(), {ROOM})
        self.now += catchup.HOLD
        self.assertEqual(self.live.mate._held(), set())

    def test_the_longer_look_back_ends(self):
        self.known(7200)
        self.open([self.row(100+i, 7000-i) for i in range(80)])
        self.drain()
        wide = self.app.catchup.view(ROOM, self.now)
        self.assertGreaterEqual(wide['window'], 7000)
        self.now += catchup.FRESH
        self.assertEqual(self.app.catchup.view(ROOM, self.now), {})


class Wire(TestCase):
    def test_a_closed_port_is_told_apart_from_a_lost_connection(self):
        class Socket:
            def __enter__(self): return self
            def __exit__(self, *_): pass
            def settimeout(self, _): pass
            def shutdown(self, _): pass
            def close(self): pass
            def dup(self): raise OSError('lost')
        def refuse(*_, **__):
            raise ConnectionRefusedError
        for connect, state in ((refuse, 'unreachable'), (lambda *_, **__: Socket(), 'reconnecting')):
            halt, seen = threading.Event(), []
            def status(code):
                seen.append(code)
                if code not in ('starting', 'stopped'):
                    halt.set()
            qq = onebot.OneBot('ws://127.0.0.1:1/', 'token', BOT, [ROOM], lambda e: None, halt, status)
            qq._connect = connect
            qq.run()
            self.assertEqual(seen, ['starting', state, 'stopped'])

    def test_the_request_and_its_answer(self):
        qq = onebot.OneBot('ws://127.0.0.1:1/', 'token', BOT, [ROOM], lambda e: None, threading.Event(), lambda s: None)
        asked = []
        with patch.object(qq, '_admin_call', side_effect=lambda *a, **k: asked.append(a[:3]) or dict(messages=[1])):
            self.assertEqual(qq.history(ROOM, lambda: True), [1])
            qq.history(ROOM, lambda: True, '-55', older=False)
        self.assertEqual(asked, [('get_group_msg_history', ROOM, dict(group_id=10, count=100)),
                                 ('get_group_msg_history', ROOM, dict(group_id=10, count=100, message_id=-55, reverse_order=False))])
        for bad in (None, [], dict(messages=None)):
            with patch.object(qq, '_admin_call', return_value=bad), self.assertRaises(ValueError):
                qq.history(ROOM, lambda: True)
