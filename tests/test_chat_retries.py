"""Regression coverage for replies lost between the workbench and a device."""
import os
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

import test_dev_chats as chats
import test_dev_files as files
from luo.studio import Problem


@unittest.skipIf(os.name == "nt", "The workshop needs POSIX folders")
class Retries(unittest.TestCase):
    def setUp(self):
        self.f = chats.Chats()
        self.addCleanup(self.f.doCleanups)
        self.f.setUp()

    def send(self, text, **kw):
        return self.f.act("chat-send", text=text, **kw)

    def test_send_replay_and_intentional_repeat(self):
        f = self.f
        first = self.send("原话", request_id="first")
        f.restart()
        self.assertEqual(self.send("原话", request_id="first"), first)
        self.assertEqual(len(f.dev.chats.all), 1)
        second = self.send("原话", id=first["id"], request_id="second")
        f.restart()
        self.assertEqual(self.send("原话", id=first["id"], request_id="second"), second)
        self.assertNotEqual(self.send("原话", id=first["id"], request_id="third"), second)
        self.assertEqual(sum(x["who"] == "you" for x in f.chat(first["id"])["items"]), 3)

    def test_concurrent_retry_and_legacy_requests(self):
        f = self.f
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _: self.send("原话", request_id="same"), range(2)))
        self.assertEqual(results[0], results[1])
        cid = results[0]["id"]
        a = self.send("原话", id=cid)
        b = self.send("原话", id=cid)
        self.assertNotEqual(a, b)
        self.assertEqual(sum(x["who"] == "you" for x in f.chat(cid)["items"]), 3)

    def test_attachment_retry_after_upload_is_claimed(self):
        f = files.Files()
        self.addCleanup(f.doCleanups)
        f.setUp()
        fid = f.put()
        first = f.act("chat-send", text="", files=[fid], request_id="attachment")
        f.restart()
        self.assertEqual(f.act("chat-send", text="", files=[fid], request_id="attachment"), first)
        self.assertEqual(f.chat(first["id"])["items"][0]["files"][0]["id"], fid)

    def test_retry_after_log_before_metadata(self):
        f = self.f
        with patch.object(f.dev.chats, "save", side_effect=SystemExit), self.assertRaises(SystemExit):
            self.send("原话", request_id="crash")
        f.restart()
        cid, = f.dev.chats.all
        self.assertEqual(self.send("原话", request_id="crash"), dict(id=cid, n=1))

    def test_remove_replay_but_seen_still_fails(self):
        f = self.f
        first = self.send("开始")
        cid = first["id"]
        n = self.send("原话", id=cid, later=True)["n"]
        result = f.act("chat-queue", id=cid, n=n, op="remove")
        f.restart()
        self.assertEqual(f.act("chat-queue", id=cid, n=n, op="remove"), result)
        f.run_steps(chats.reply())
        with self.assertRaises(Problem):
            f.act("chat-queue", id=cid, n=first["n"], op="remove")

    def test_question_identity_and_replay(self):
        f = self.f
        cid = self.send("开始")["id"]
        questions = [dict(question="哪一个？", options=[dict(label="甲"), dict(label="乙")])]
        f.run_steps(chats.step("ask", questions=questions))
        n = f.chat(cid)["items"][-1]["n"]
        result = self.send("甲", id=cid, question_n=n, request_id="answer")
        f.run_steps(chats.step("ask", questions=questions))
        f.restart()
        self.assertEqual(self.send("甲", id=cid, question_n=n, request_id="answer"), result)
        with self.assertRaisesRegex(Problem, "这个问题已经回答过了"):
            self.send("乙", id=cid, question_n=n, request_id="stale")
        self.send("直接回答", id=cid)
        self.assertEqual(f.chat(cid)["chat"]["state"], "working")
