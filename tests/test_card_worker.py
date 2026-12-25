import sqlite3
from contextlib import closing
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch
from types import SimpleNamespace as NS

from luo import card_worker, cards, memory
from luo.model import ModelError

ROOMS = ("r-a", "r-b")
NOW = 1766400000 + 9 * 3600


class CardWorkerTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "chat.sqlite"
        self.db = self.connect(self.path)
        self.addCleanup(self.db.close)
        memory.init(self.db, "bot-fixture")
        cards.init(self.db)
        self.db.commit()
        meter = sqlite3.connect(":memory:")
        self.addCleanup(meter.close)
        meter.execute("CREATE TABLE ops(ts INTEGER,lane TEXT,task TEXT,outcome TEXT,"
                      "prompt INTEGER,completion INTEGER,charged INTEGER)")
        self.charged, self.calls, self.reply, self.recalled = [], [], '```json\n{"people":{},"room":{"vibe":"合成"}}\n```', set()
        self.app = NS(
            controls=dict(mate=True, background=True), settings=dict(auto=True), rooms=ROOMS, path=self.path, home=Path(folder.name),
            halt=threading.Event(), stop=threading.Event(), transport=NS(connected=True), july="owner-fixture",
            live=NS(last_received=time.monotonic() - 999), _ws_idle=lambda: True, live_allowed=lambda room: True,
            timeline=NS(withdrawn=lambda room, uid, mid: mid in self.recalled),
            meter=meter, meter_gate=threading.Lock(), session=dict(lane="local"),
            dev=NS(ledger=NS(remaining=lambda: 10, charge=lambda spent, reply=None: self.charged.append(spent))))
        self.worker = card_worker.Worker(self.app, lambda app: NS(develop=self.develop), self.connect)

    @staticmethod
    def connect(path):
        return sqlite3.connect(path, timeout=1)

    def develop(self, system, messages, **options):
        self.calls.append(messages[0]["content"])
        with closing(sqlite3.connect(self.path, timeout=0.2)) as other, other:
            other.execute("INSERT INTO lines(room,mid,speaker,body,ts,side,kind) "
                          "VALUES('r-z',?,'self','合成',1,'self','history')", (f"z{len(self.calls)}",))
        if isinstance(self.reply, Exception):
            raise self.reply
        return self.reply, 1234

    def talk(self, room="r-a", count=400, text="合成闲聊"):
        who = memory.handle(self.db, room, "u-" + room)
        for n in range(count):
            self.db.execute("INSERT INTO lines(room,mid,speaker,body,ts,side,kind) VALUES(?,?,?,?,?,'human','history')",
                            (room, f"{room}-{n}", who, text, NOW - 5))
        self.db.commit()

    def vibe(self, room="r-a"):
        return self.db.execute("SELECT vibe,cursor FROM room_cards WHERE room=?", (room,)).fetchone()

    def test_due_room_is_composed_and_metered_without_holding_the_database(self):
        self.assertIsNone(self.worker.step(NOW))
        self.talk()
        self.assertEqual(self.worker.step(NOW)["status"], "ok")
        self.assertEqual(self.app.meter.execute("SELECT task,outcome,charged FROM ops").fetchall(),
                         [("整理印象", "ok", 1234)])
        self.assertEqual(self.charged, [1234])
        self.assertGreater(self.vibe()[1], 0)
        self.assertIsNone(self.worker.step(NOW + 1))

    def test_it_writes_its_cost_without_a_place_among_the_chat_calls(self):
        self.app.meter_gate = None
        self.talk()
        self.assertEqual(self.worker.step(NOW)["status"], "ok")
        self.assertEqual(self.charged, [1234])

    def test_switches_activity_and_the_daily_cap_hold_it_back(self):
        self.talk()
        for change in (lambda a: a.controls.update(mate=False), lambda a: a.controls.update(background=False),
                       lambda a: a.settings.update(auto=False), lambda a: setattr(a, "_ws_idle", lambda: False),
                       lambda a: setattr(a.live, "last_received", time.monotonic()),
                       lambda a: setattr(a, "live_allowed", lambda room: False)):
            saved = dict(self.app.controls), dict(self.app.settings), self.app._ws_idle, self.app.live.last_received, self.app.live_allowed
            change(self.app)
            self.assertIsNone(self.worker.step(NOW))
            self.app.controls, self.app.settings, self.app._ws_idle, self.app.live.last_received, self.app.live_allowed = saved
        self.app.meter.executemany("INSERT INTO ops VALUES(?,'local','整理印象','ok',1,0,1)",
                                   [(NOW,)] * card_worker.DAILY_RUNS)
        self.assertIsNone(self.worker.step(NOW))
        self.assertEqual(self.calls, [])

    def test_changes_during_request_leave_cursor_and_failures_alone(self):
        self.talk()
        for n, change in enumerate(('mate', 'background', 'recall')):
            def develop(*args, **kwargs):
                if change == 'recall':
                    self.recalled.add('r-a-1')
                else:
                    self.app.controls[change] = False
                return self.develop(*args, **kwargs)
            self.worker.pool = lambda app: NS(develop=develop)
            with self.subTest(change=change):
                self.assertEqual(self.worker.step(NOW + 2000*n)['status'], 'unavailable')
                self.assertEqual(self.vibe(), ('', 0))
                self.assertFalse(self.db.execute('SELECT 1 FROM card_compose_state WHERE failures>0').fetchone())
            self.app.controls.update(mate=True, background=True)

    def test_recall_while_waiting_for_write_lock(self):
        self.talk()
        lock = cards._lock_cursor
        def recall(db, room):
            cursor = lock(db, room)
            self.recalled.add("r-a-1")
            return cursor
        with patch.object(cards, "_lock_cursor", recall):
            self.assertEqual(self.worker.step(NOW)["status"], "unavailable")
        self.assertEqual(self.vibe(), ("", 0))

    def test_disabled_while_waiting_to_record_bad_answer(self):
        self.talk()
        self.reply = 'broken'
        lock = cards._lock_cursor
        def disable(db, room):
            cursor = lock(db, room)
            self.app.controls['background'] = False
            return cursor
        with patch.object(cards, "_lock_cursor", disable):
            self.assertEqual(self.worker.step(NOW)["status"], "unavailable")
        self.assertFalse(self.db.execute("SELECT 1 FROM card_compose_state WHERE failures>0").fetchone())

    def test_timeouts_count_but_not_unsent_requests(self):
        self.talk()
        start = NOW + 86400 - NOW % 86400
        for i, code in enumerate(('not_configured', 'budget', 'interrupted') + ('timeout',)*14):
            self.reply = ModelError(code)
            self.assertEqual(self.worker.step(start + i*1801)['status'], 'unavailable')
        self.assertEqual(card_worker.runs_today(self.app.meter, start), 14)
        self.assertIsNone(self.worker.step(start + 17*1801))
        self.assertEqual(self.vibe(), ('', 0))

    def test_an_outage_never_costs_a_batch(self):
        self.talk()
        self.reply = ModelError("http_503")
        for n in range(5):
            self.assertEqual(self.worker.step(NOW + n * 2000)["status"], "unavailable")
            self.assertIsNone(self.worker.step(NOW + n * 2000 + 60))
        self.assertEqual(self.vibe(), ("", 0))
        self.assertEqual(self.charged, [])

    def test_unreadable_answers_are_charged_and_retried_later(self):
        self.talk()
        self.reply = "没有对象"
        self.assertEqual(self.worker.step(NOW)["status"], "failed")
        self.assertEqual(len(self.charged), 1)
        self.assertIsNone(self.worker.step(NOW + 60))

    def test_recalled_lines_are_left_out(self):
        self.talk()
        self.recalled = {"r-a-0", "r-a-1"}
        self.worker.step(NOW)
        self.assertEqual(self.calls[0].count("合成闲聊"), 398)
        self.talk("r-b")
        self.recalled = {f"r-b-{n}" for n in range(400)}
        self.assertEqual(self.worker.step(NOW)["status"], "ok")
        self.assertEqual(len(self.calls), 1)
        self.assertGreater(self.vibe("r-b")[1], 0)


if __name__ == "__main__":
    unittest.main()
