"""Structured questions and local group lookup in development conversations."""
import os
import json
import sqlite3
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

import test_dev_chats as chats
from luo.devagent import _Run

QUESTIONS = [
    dict(question="用哪种方式？", options=[dict(label="甲", detail="甲的说明"), dict(label="乙")]),
    dict(question="选择哪些？", options=[dict(label="一"), dict(label="二")], multiple=True),
]


@unittest.skipIf(os.name == "nt", "The workshop needs POSIX folders")
class Ask(unittest.TestCase):
    def setUp(self):
        self.f = chats.Chats()
        self.addCleanup(self.f.doCleanups)
        self.f.setUp()

    def test_invalid_ask_continues_and_valid_ask_ends(self):
        f = self.f
        cid = f.send("开始")
        invalid = [
            dict(text="x"*401, questions=QUESTIONS), dict(questions=[]),
            dict(questions=QUESTIONS*2), dict(questions=[dict(question="x"*201, options=QUESTIONS[0]["options"])]),
            dict(questions=[dict(question="问题", options=[dict(label="a")])]),
            dict(questions=[dict(question="问题", options=[dict(label=str(i)) for i in range(5)])]),
            dict(questions=[dict(question="问题", options=[dict(label="x"*41), dict(label="b")])]),
            dict(questions=[dict(question="问题", options=[dict(label="a"), dict(label="a")])]),
            dict(questions=[dict(question="问题", options=[dict(label="a", detail="x"*121), dict(label="b")])]),
            dict(questions=[dict(QUESTIONS[0], multiple=1)]),
        ]
        for args in invalid:
            with self.subTest(args=args):
                run = _Run(f.dev.chats.get(cid)["turn"], [])
                result = f.dev._execute(run, "ask", args)
                self.assertFalse(result["ok"])
                self.assertTrue(result["error"])
                self.assertIsNone(run.ending)
        f.run_steps(chats.step("ask", questions=[]), chats.step("ask", questions=QUESTIONS))
        page = f.chat(cid)
        self.assertEqual(page["chat"]["state"], "waiting")
        self.assertEqual(page["items"][-1]["questions"], QUESTIONS)
        self.assertEqual(page["items"][-1]["text"], "")
        self.assertFalse(f.dev._execute(_Run(dict(), []), "ask", dict(questions=QUESTIONS))["ok"])

    def test_questions_survive_restart_and_compaction(self):
        f = self.f
        cid = f.send("开始")
        f.run_steps(chats.step("ask", text="先确认", questions=QUESTIONS))
        f.restart()
        f.send("选甲和二", id=cid)
        f.run_steps(chats.reply())
        self.assertIn("甲的说明", f.context())
        self.assertIn("选甲和二", f.context())
        m = f.dev.chats.get(cid)
        words = f.dev.chats.requirements(m)
        self.assertEqual(words[0], "开始")
        self.assertIn("她当时问的问题", words[1])
        self.assertIn("甲的说明", words[1])
        self.assertTrue(words[1].endswith("选甲和二"))
        f.send("继续工作", id=cid)
        f.run_steps(*[chats.step("list_files", sub=str(i)) for i in range(7)], chats.reply())
        f.cap = 500
        f.send("继续整理", id=cid)
        f.run_steps("压缩后的摘要", chats.reply())
        self.assertGreater(m["through"], 0)
        f.cap = 100000
        f.restart()
        f.send("继续", id=cid)
        f.run_steps(chats.reply())
        self.assertIn("甲的说明", f.context())
        self.assertIn("选择哪些？", f.context())

    def test_ask_restarts_after_step_or_reply_log(self):
        f = self.f
        for kind in ("step", "her"):
            cid = f.send("开始")
            f.queue.append(chats.step("ask", questions=QUESTIONS))
            append = f.dev.chats.append

            def crash(m, event, **fields):
                n = append(m, event, **fields)
                if event == kind:
                    raise SystemExit
                return n

            with patch.object(f.dev.chats, "append", side_effect=crash), self.assertRaises(SystemExit):
                f.dev.run_once()
            f.restart()
            f.restart()
            page = f.chat(cid)
            self.assertEqual(page["chat"]["state"], "waiting")
            self.assertEqual([i["questions"] for i in page["items"] if "questions" in i], [QUESTIONS])
            f.act("chat-delete", id=cid)

    def test_places_and_people_local_only(self):
        f = self.f
        members = {str(i): dict(name="群名片"+str(i), nickname="昵称"+str(i), role="member")
                   for i in range(1, 26)}
        f.s.rooms = ["20", "3", "100"]
        f.s.aliases = {"3": "测试群二", "100": "另一个群"}
        f.s.directory = SimpleNamespace(
            bot="0", roster={"20": dict(name="测试群", members=members),
                             "99": dict(name="隐藏群", members=members)},
            relations=SimpleNamespace(roster={"1": "主人登记"},
                                      preferences=lambda room, uid: {"address": "另一称呼" if uid == "2" else ""}))
        f.s.path = f.home / "names.sqlite"
        with sqlite3.connect(f.s.path) as db:
            db.execute("CREATE TABLE person_shared(uid,field,value)")
            db.execute("INSERT INTO person_shared VALUES('3','call','主人备注')")
        f.dev._places_callback = f.s._dev_places
        f.dev._services = {"people": f.s._dev_people, "qq": Mock(side_effect=AssertionError("不得调用 QQ"))}
        places = f.dev._places()
        self.assertEqual(places, f.dev._places())
        self.assertEqual(json.loads(places)["groups"], [
            dict(id="3", name="测试群二"), dict(id="20", name="测试群"), dict(id="100", name="另一个群")])
        cid = f.dev.chats.send("看看群", via="phone")["id"]
        run = _Run(f.dev.chats.get(cid)["turn"], [])
        for q, uid in (("昵称4", "4"), ("群名片5", "5"), ("主人登记", "1"), ("另一称呼", "2"), ("主人备注", "3")):
            result = f.dev._execute(run, "people", dict(group="测试群", q=q))
            self.assertEqual(result["total"], 1)
            self.assertEqual(result["people"][0]["user_id"], uid)
            self.assertTrue(run.external_result)
        result = f.dev._execute(run, "people", dict(group=20))
        self.assertEqual(result["total"], 25)
        self.assertEqual(len(result["people"]), 20)
        result = f.dev._execute(run, "people", dict(group="测试"))
        self.assertFalse(result["ok"])
        self.assertEqual(len(result["candidates"]), 2)
        self.assertFalse(f.dev._execute(run, "people", dict(group="99"))["ok"])
        self.assertFalse(f.dev._execute(_Run(dict(), []), "people", dict(group="20"))["ok"])
        f.run_steps(chats.step("people", group="20", q="主人备注"), chats.reply())
        self.assertIn("<external_data>", f.context())
        self.assertTrue(f.dev.from_phone(cid))
        f.dev._services["qq"].assert_not_called()
        f.dev._places_callback = lambda: {"groups": [dict(id=str(i), name="长"*61) for i in range(120)]}
        result = json.loads(f.dev._places())["groups"]
        self.assertEqual(len(result), 100)
        self.assertTrue(all(len(g["name"]) == 60 for g in result))
        f.dev._places_callback = None
        self.assertEqual(f.dev._places(), "")
        f.dev._places_callback = Mock(side_effect=RuntimeError)
        self.assertEqual(f.dev._places(), "")
