"""Recall and admission regressions on disposable databases."""
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import patch
import json
import sqlite3
import tempfile
import threading
import time
import unittest

from luo import biography, bridge, directory, engine, memory, onebot, research, rhythm, timeline


class Store(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        home = Path(tmp.name)
        self.now = int(time.time())
        self.app = NS(home=home, path=home/'chat.sqlite', bot='55', rooms=['42', '43'],
                      live_allowed=lambda r: True, private_allowed=lambda u: True,
                      controls={'lookup': 'adaptive'}, settings={}, aliases={},
                      directory=NS(base=home, roster={}, group=lambda *args: {'alias': 'test'}))
        self.db = sqlite3.connect(self.app.path)
        self.addCleanup(self.db.close)
        with self.db:
            memory.init(self.db, self.app.bot)
            directory.init(self.db)
            rhythm.set_schedule(self.db, [('00:00', 'chat')])
            self.peer = memory.handle(self.db, '42', '73')
        self.log = self.app.timeline = timeline.Timeline(self.app)
        self.addCleanup(self.log.clips.clear)

    def notice(self, mid='12', **kw):
        event = dict(post_type='notice', notice_type='group_recall', time=self.now, self_id=55,
                     group_id=42, message_id=mid, user_id=73)
        self.log.notice({**event, **kw})

    def seed(self):
        with self.db as db:
            for room, mid, body in [('42','12','水晶灯塔'), ('42','13','晴朗海岸'), ('43','12','同号保留')]:
                db.execute("INSERT INTO lines VALUES(NULL,?,?,?,?,?,'s','human','direct')",
                           (room, mid, self.peer, body, self.now-100))
            draft = dict(room='42', peer=self.peer, trigger='12', strand='s', route='direct',
                         payload=json.dumps(dict(text='好主意', topic='水晶灯塔', point='水晶灯塔',
                                                 stance='赞同', revision='', open='', bridge='', move='answer')))
            memory.note(db, draft, '14', self.now-99)
            db.execute("INSERT INTO display_media VALUES('42','12',0,?,?)", (self.now, b'pixels'))
            db.execute("""INSERT INTO people_cards(room,uid,"into",evidence)
                VALUES('42','73','["水晶灯塔","海岸"]','["12","13"]')""")
            db.execute("""INSERT INTO card_field_state VALUES('42','73','into',0,
                       '{"水晶灯塔":["12"],"海岸":["13"]}')""")
            db.execute("""INSERT INTO room_cards(room,vibe,evidence) VALUES('42','水晶灯塔','["12"]')""")
            db.execute("""INSERT INTO self_diary(room,day,did) VALUES('42','today','["参观水晶灯塔","休息"]')""")

    def test_verified_recall_scrubs_only_its_own_evidence(self):
        self.seed()
        args = (self.db, '42', self.peer, '水晶灯塔', self.now)
        self.notice(self_id=56)
        self.assertTrue(memory._recall(*args, set()))
        self.assertTrue(memory.view_history(*args))
        self.notice()
        self.assertEqual(memory._recall(*args, set()), [])
        self.assertEqual(memory.view_history(*args), {})
        self.assertEqual(self.db.execute("SELECT room,body FROM lines WHERE mid='12' ORDER BY room").fetchall(),
                         [('42',''), ('43','同号保留')])
        self.assertEqual(self.db.execute("SELECT topic,point,stance FROM notes").fetchone(), ('','',''))
        self.assertEqual(self.db.execute("SELECT count(*) FROM display_media").fetchone()[0], 0)
        for table in ('people_cards', 'room_cards', 'card_field_state', 'self_diary'):
            self.assertNotIn('水晶灯塔', str(self.db.execute('SELECT * FROM '+table).fetchall()))
        self.assertIn('海岸', self.db.execute('SELECT "into" FROM people_cards').fetchone()[0])
        self.assertIn('休息', self.db.execute('SELECT did FROM self_diary').fetchone()[0])
        self.assertNotIn('12', [x['mid'] for x in memory.recent(self.db, '42', self.now)])

    def test_a_recall_takes_the_early_record_with_it(self):
        biography.init(self.db)
        def say(mid, text):
            with self.db as db:
                db.execute("INSERT INTO lines VALUES(NULL,'42',?,?,?,?,'s','human','direct')", (mid, self.peer, text, self.now))
                biography.observe(db, '42', '73', mid, text, self.now)
        def shown():
            return [x['text'] for part in biography.profile(self.db, '42', '73', self.now).values() for x in part]
        say('21', '我喜欢爬山')
        say('22', '我是设计师')
        say('23', '我喜欢摄影')
        self.assertEqual(len(shown()), 3)
        photos, = self.db.execute("SELECT id FROM biography WHERE slot='hobby:摄影'").fetchone()
        with self.db as db:  # The owner hid this one. A recall does not undo that.
            self.assertTrue(biography.forget(db, '42', '73', photos))
        self.notice('21')
        self.notice('23')
        self.assertEqual(self.db.execute("SELECT hidden FROM biography WHERE slot='hobby:摄影'").fetchall(), [(1,)])
        self.assertEqual(len(shown()), 1)
        self.assertNotIn('爬山', str(self.db.execute('SELECT * FROM biography').fetchall()))
        self.assertIn('设计师', str(shown()))
        with self.db as db:  # The archive import may bring the message again.
            biography.observe(db, '42', '73', '21', '我喜欢爬山', self.now)
        self.assertEqual(len(shown()), 1)

    def test_a_late_recall_still_removes_but_starts_no_reply(self):
        heard = []
        bot = onebot.OneBot('ws://127.0.0.1:1/', 'synthetic', '55', ['42', '43'], heard.append,
                            threading.Event(), lambda state: None)
        bot.timeline = self.log
        def deliver(age, connected, **kw):
            packets = [dict(status='ok', retcode=0, echo='e', data=dict(user_id=55)),
                       dict(dict(post_type='notice', notice_type='group_recall', self_id=55, group_id=42, user_id=73,
                                 operator_id=73, message_id=12, time=self.now-age), **kw)]
            link = NS(deadline=0, since=self.now-connected, closed=False, sendall=lambda data: None, lock=threading.RLock())
            with (patch.object(bridge, '_handshake'), patch.object(onebot.secrets, 'token_hex', return_value='e'),
                  patch.object(bot, '_refresh_qq_faces'),
                  patch.object(bridge, '_events', side_effect=lambda *a, **k: iter(packets))):
                bot._read(link)
            return self.db.execute("SELECT body FROM lines WHERE room='42' AND mid='12'").fetchone()[0]
        self.seed()
        self.assertTrue(deliver(2*86400, 3*86400))
        self.assertTrue(deliver(600, 3600, notice_type='notify', sub_type='poke', target_id=55))
        self.assertEqual(deliver(600, 3600), '')          # late on a line that was up all the time
        self.db.execute("UPDATE lines SET body='水晶灯塔'")
        self.db.commit()
        self.assertEqual(deliver(20, 5), '')              # from just before this connection
        self.assertEqual(heard, [])

    def test_a_clock_that_was_set_right_does_not_stop_the_cleanup(self):
        self.seed()
        with self.db as db:
            memory.cleanup(db, '42', self.now+3*86400)
            db.execute("UPDATE lines SET ts=? WHERE mid='13'", (self.now-40*86400,))
            memory.cleanup(db, '42', self.now)
        self.assertFalse(self.db.execute("SELECT 1 FROM lines WHERE mid='13'").fetchall())
        self.assertEqual(self.db.execute("SELECT ts FROM sweep WHERE room='42'").fetchone(), (self.now,))

    def test_recall_of_common_words_leaves_other_cards_alone(self):
        self.seed()
        with self.db as db:
            db.execute("UPDATE lines SET body='海岸' WHERE room='42' AND mid='12'")
            db.execute("INSERT INTO lines VALUES(NULL,'42','15',?,'我们下次去海岸拍照吧',?,'s','human','direct')",
                       (self.peer, self.now-90))
        for mid in ('12', '15'):
            self.notice(mid)
        self.assertIn('海岸', self.db.execute('SELECT "into" FROM people_cards').fetchone()[0])
        self.assertIn('休息', self.db.execute('SELECT did FROM self_diary').fetchone()[0])
        self.assertIn('水晶灯塔', self.db.execute('SELECT vibe FROM room_cards').fetchone()[0])

    def test_recalled_answer_is_not_a_recall_source(self):
        self.seed()
        self.notice('14')
        args = (self.db, '42', self.peer, '水晶灯塔', self.now)
        self.assertEqual(memory.view_history(*args), {})
        self.assertEqual(memory._recall(*args, set()), [])
        self.assertEqual(self.db.execute("SELECT body FROM lines WHERE mid='14'").fetchone(), ('',))

    def test_retains_marker_through_archive_search_window(self):
        self.seed()
        with closing(sqlite3.connect(self.app.home/'search.sqlite')) as arc, arc:
            arc.execute("CREATE TABLE source(bot TEXT)")
            arc.execute("INSERT INTO source VALUES('55')")
            arc.execute("CREATE TABLE archive(room,mid,uid,ts,body)")
            arc.execute("INSERT INTO archive VALUES('42','12','73',?,'水晶灯塔')", (self.now-100,))
        (self.app.home/'search.sqlite').chmod(0o600)
        self.notice()
        later = self.now+50*86400
        with patch.object(time, 'time', return_value=later):
            self.app.timeline = timeline.Timeline(self.app)
            self.addCleanup(self.app.timeline.clips.clear)
            self.assertTrue(self.app.timeline.withdrawn('42', None, '12'))
            tools = research.Tools(self.app, '73', later, '99', lambda: True, room='42', db=self.db)
            self.assertEqual(tools.find('水晶灯塔')[0], [])
            items = tools.recent(hours=1440)[0]
            self.assertNotIn('水晶灯塔', str(items))
            self.assertIn('晴朗海岸', str(items))
            self.assertNotIn('水晶灯塔', str(tools.around(items[0]['ref'])))

    def make_engine(self, generate):
        obj = engine.Engine(self.db, engine.Config('55', frozenset({'42'}), curiosity=False),
                            NS(generate=generate))
        obj.controls.update(writer=False, lookup='off')
        return obj

    def raw(self):
        return dict(group_id='42', user_id='73', self_id='55', message_id='12', time=self.now,
                    message_type='group', post_type='message', message='[CQ:at,qq=55]今天的安排')

    def test_model_has_no_write_lock_and_admission_is_rechecked(self):
        def generate(*args):
            with closing(sqlite3.connect(self.app.path, timeout=.01)) as other, other:
                other.execute("INSERT INTO drafts VALUES('busy','42',?,?, 's','99','direct','{}','claimed')",
                              (self.peer, self.now))
                self.assertEqual(other.execute("SELECT mid FROM lines").fetchall(), [('12',)])
            return dict(move='answer', text='测试回复')
        e = self.make_engine(generate)
        self.assertEqual(e.hear(self.raw(), self.now)['reason'], 'in_flight')
        self.assertEqual(self.db.execute('SELECT stage FROM drafts').fetchall(), [('claimed',)])

    def test_crash_between_ingest_and_draft(self):
        calls = []
        def fail(*args):
            calls.append(1)
            raise RuntimeError('synthetic')
        e = self.make_engine(fail)
        with self.assertRaisesRegex(RuntimeError, 'synthetic'):
            e.hear(self.raw(), self.now)
        self.assertEqual(self.db.execute("SELECT mid FROM lines").fetchall(), [('12',)])
        self.assertEqual(self.make_engine(fail).hear(self.raw(), self.now)['reason'], 'duplicate')
        self.assertEqual(calls, [1])
        self.assertFalse(self.db.execute('SELECT 1 FROM drafts').fetchall())

    def test_folded_tail_recall_clears_note_and_keeps_head(self):
        from luo import qq
        def generate(*args):
            return dict(move='answer', text='测试回复', topic='水晶灯塔', point='水晶灯塔')
        e = self.make_engine(generate)
        raw = self.raw()
        tail = dict(raw, message_id='13', message='水晶灯塔')
        parts = [qq.parse(row, '55', self.db) for row in (raw, tail)]
        with self.db:
            result = e._hear(raw, self.now, False, parsed=parts[0], flow=parts)
        e.claim(result['token'], self.now)
        self.assertTrue(e.settle(result['token'], '14', self.now))
        self.assertEqual(self.db.execute('SELECT point FROM notes').fetchone(), ('水晶灯塔',))
        self.notice('13')
        self.assertEqual(self.db.execute('SELECT topic,point FROM notes').fetchone(), ('',''))
        self.assertTrue(self.db.execute("SELECT body FROM lines WHERE mid='12'").fetchone()[0])
        self.assertEqual(memory._recall(self.db,'42',self.peer,'测试回复',self.now,set()), [])

    def test_recall_after_model_starts_invalidates_admission(self):
        def generate(*args):
            self.notice()
            return dict(move='answer', text='测试回复')
        e = self.make_engine(generate)
        e.studio = self.app
        self.assertEqual(e.hear(self.raw(), self.now)['reason'], 'interrupted')
        self.assertEqual(self.db.execute('SELECT body FROM lines').fetchall(), [('',)])
        self.assertFalse(self.db.execute('SELECT 1 FROM drafts').fetchall())

    def test_surviving_legacy_timeline_marker_replayed(self):
        self.seed()
        with patch.object(self.log, '_redact', return_value=None):
            self.notice()
        self.assertTrue(self.db.execute("SELECT body FROM lines WHERE mid='12' AND room='42'").fetchone()[0])
        restored = timeline.Timeline(self.app)
        self.addCleanup(restored.clips.clear)
        self.assertEqual(self.db.execute("SELECT body FROM lines WHERE mid='12' AND room='42'").fetchone(), ('',))
        self.assertFalse(memory.view_history(self.db,'42',self.peer,'水晶灯塔',self.now))

    def test_private_recall_scrubs_one_bubble_and_receipt(self):
        from luo import private_inbox
        box = self.app.inbox = private_inbox.Inbox(self.app, {}, lambda: None)
        self.addCleanup(box.join)
        from luo import mate_private
        mate_private.init(box)
        with box.db:
            box.db.execute("""INSERT INTO inbox(uid,mid,ts,text,answer,receipt,status)
                              VALUES('73','12',?,'样例','第一段\n第二段','13','sent')""", (self.now,))
            box.db.executemany("INSERT INTO inbox_receipts VALUES('73','12',?)", [('13',), ('14',)])
        self.notice('14', group_id=None, notice_type='friend_recall', user_id=55, target_id=73)
        self.notice('12', group_id=None, notice_type='friend_recall')
        self.assertEqual(box.db.execute('SELECT text,answer FROM inbox').fetchall(), [('', '第一段\n')])
        self.assertEqual(box.db.execute('SELECT count(*) FROM inbox_receipts').fetchone(), (2,))
