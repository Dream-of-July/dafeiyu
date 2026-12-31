import sqlite3
import time
import unittest
from contextlib import closing
from types import SimpleNamespace as NS
from unittest.mock import patch

import test_manual_controls3 as fixture
from luo import card_page, cards, directory, memory, studio, timeline

ROOM, UID, NOW = "r-a", "fixture-a", 1766400000


class CardPageTest(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        memory.init(self.db, "bot-fixture")
        cards.init(self.db)
        self.db.commit()

    def change(self, op, **payload):
        return card_page.change(self.db, ROOM, UID, op, payload, NOW)

    def shown(self, now=NOW):
        return card_page.person(self.db, ROOM, UID, now)

    def test_edit_hide_and_drop(self):
        self.assertIsNone(self.shown())
        self.assertEqual(self.change("edit", card={"into": ["拼图", "剪纸"], "now": "搭纸桥", "note": "别催"}), "")
        card = self.shown()
        self.assertEqual((card["into"], card["now"], card["note"], card["hidden"]), (["拼图", "剪纸"], "搭纸桥", "别催", False))
        self.assertEqual(self.shown(NOW + 8 * 86400)["now"], "")
        self.assertEqual(self.change("drop", field="into", value="拼图"), "")
        self.assertIn("已经变了", self.change("drop", field="into", value="拼图"))
        self.assertEqual(self.shown()["into"], ["剪纸"])
        self.change("hide")
        self.assertTrue(self.shown()["hidden"])
        self.assertEqual(cards.people(self.db, ROOM, [UID], NOW), [])
        self.change("show")
        self.assertFalse(self.shown()["hidden"])

    def test_a_refused_field_refuses_the_whole_edit(self):
        for card, label in (({"note": "电话 13800000000", "into": ["拼图"]}, "备注"),
                            ({"into": ["拼图"] * 2 + ["剪纸", "雕塑"]}, "爱好"),
                            ({"with_her": "长" * 40}, "和她的关系")):
            self.assertIn(label, self.change("edit", card=card))
            self.assertIsNone(self.shown())
        for op, payload in (("edit", {}), ("edit", {"card": {"uid": "x"}}), ("drop", {"field": "room", "value": "x"}), ("other", {})):
            with self.assertRaises(ValueError):
                self.change(op, **payload)

    def test_overview_lists_room_and_recent_days(self):
        self.assertEqual(card_page.overview(self.db, ROOM, NOW, False), dict(on=False, vibe="", memes=[], ongoing=[], diary=[]))
        for n in range(9):
            self.db.execute("INSERT INTO self_diary(room,day,did,mood) VALUES(?,?,'[\"搭纸桥\"]','还行')", (ROOM, f"2026-12-0{n + 1}"))
        days = card_page.overview(self.db, ROOM, NOW, True)["diary"]
        self.assertEqual((len(days), days[0]["day"], days[0]["did"], days[0]["mood"]), (7, "2026-12-09", ["搭纸桥"], "还行"))


class CardRoutesTest(fixture.ManualControls):
    """The same edits through the real POST dispatch."""

    def setUp(self):
        super().setUp()
        self.app.directory = directory.Directory(self.home, fixture.BOT, [fixture.ROOM], "owner-fixture")
        self.app.live.revoke = lambda room=None: self.revoked.append(room)
        self.revoked = []
        bound = patch.object(studio.liveconfig, "exists_unchanged", return_value=True)
        bound.start()
        self.addCleanup(bound.stop)
        with closing(sqlite3.connect(self.app.path)) as db, db:
            directory.init(db)
            self.speaker = memory.handle(db, fixture.ROOM, UID)

    def card(self, op, status=200, **payload):
        return self.post("card", dict(speaker=self.speaker, op=op, **payload), status)

    def test_card_routes(self):
        out = self.card("edit", card={"into": ["拼图"], "note": "别催"})
        self.assertEqual((out["speaker"], out["card"]["into"], out["card"]["note"]), (self.speaker, ["拼图"], "别催"))
        self.assertEqual(self.revoked, [fixture.ROOM])
        self.assertIn("备注", self.card("edit", 409, card={"note": "电话 13800000000"})["error"])
        self.assertEqual(self.card("drop", field="into", value="拼图")["card"]["into"], [])
        self.assertTrue(self.card("hide")["card"]["hidden"])
        self.assertIn("error", self.post("card", dict(speaker="p999", op="hide"), 409))
        self.assertIn("error", self.post("card", dict(speaker="self", op="hide"), 409))

    def test_the_list_does_not_put_her_name_before_what_others_did(self):
        app, now = self.app, int(time.time())
        with closing(sqlite3.connect(app.path)) as db, db:
            db.execute("INSERT INTO lines VALUES(NULL,?,'1','self','合成回复',?,'sample','self','sent')", (fixture.ROOM, now-60))
        log = app.timeline = timeline.Timeline(app)
        self.addCleanup(log.clips.clear)

        def row():
            return next(r for r in app.state(fixture.ROOM)["rooms"] if r["room"] == fixture.ROOM)
        self.assertEqual((row()["side"], row()["preview"]), ("self", "合成回复"))
        with closing(sqlite3.connect(app.path)) as db, db:
            db.execute("UPDATE lines SET body='[表情：合成小猫发懵]' WHERE mid='1'")
        self.assertEqual(row()["preview"], "[表情]")
        app.album = NS(_items={}, described=lambda label: "s1" * (label == "合成小猫发懵"))
        page = lambda: next(x for x in app.state(fixture.ROOM)["current"]["lines"] if x["mid"] == "1")["images"]
        self.assertEqual(page(), [app.directory.link("", "album", "s1")])
        app.album = None
        self.assertEqual(page(), [])
        scope = timeline.channel(fixture.ROOM, None)
        log.put(scope, "like", [dict(kind="other", actor=timeline.key(scope, UID), detail="回应了消息")], now-30, True)
        self.assertEqual(row()["side"], "system")
        self.assertTrue(row()["preview"].endswith("回应了消息"))
        log.put(scope, "like2", [dict(kind="recall", actor=timeline.key(scope, UID), ref=timeline.key(scope, "1"))], now, True)
        log.rows[timeline.key(scope, "1")] = dict(scope=scope, ts=now, parts=[], deleted=True)
        log.rows.pop(timeline.key(scope, "like"))
        self.assertEqual(row()["side"], "system")

    def test_state_carries_notes_and_the_diary_can_be_cleared(self):
        with closing(sqlite3.connect(self.app.path)) as db, db:
            db.execute("INSERT INTO self_diary(room,day,mood) VALUES(?,'2026-12-21','还行')", (fixture.ROOM,))
        self.assertEqual(self.app.state(fixture.ROOM)["current"]["notes"]["diary"][0]["mood"], "还行")
        self.app.moderator = NS(status=lambda _: {}, revoke=lambda: None)
        self.assertEqual(self.post("diary-clear")["current"]["notes"], dict(on=True, vibe="", memes=[], ongoing=[], diary=[]))


# The base class brings its own cases; they already run in their own file.
for name in dir(fixture.ManualControls):
    if name.startswith("test_"):
        setattr(CardRoutesTest, name, None)


if __name__ == "__main__":
    unittest.main()
