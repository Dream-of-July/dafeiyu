"""Queue operations, authority and append-before-metadata crash recovery."""
import os
import json
import unittest
from unittest.mock import patch

import test_dev_chats as chats
from luo.dev_chats import ChatError
from luo.model import ModelError
from luo.phones import PHONE_VIEWER
import test_dev_files as files


@unittest.skipIf(os.name == "nt", "The workshop needs POSIX folders")
class Queue(unittest.TestCase):
    def setUp(self):
        self.f = chats.Chats()
        self.addCleanup(self.f.doCleanups)
        self.f.setUp()

    def send(self, text, **kw):
        return self.f.act("chat-send", text=text, **kw)

    def op(self, cid, n, op):
        return self.f.act("chat-queue", id=cid, n=n, op=op)

    def queued(self, cid):
        return self.f.chat(cid)["queued"]

    def crash(self, kind, callback):
        f = self.f
        append = f.dev.chats.append

        def fail(m, event, **fields):
            n = append(m, event, **fields)
            if event == kind:
                raise SystemExit
            return n

        with patch.object(f.dev.chats, "append", side_effect=fail), self.assertRaises(SystemExit):
            callback()
        f.restart()
        f.restart()

    def test_fifo_and_phone_origin(self):
        f = self.f
        cid = self.send("界面", later=True)["id"]
        one = self.send("手机排队", id=cid, later=True, viewer=PHONE_VIEWER)["n"]
        two = self.send("电脑排队", id=cid, later=True)["n"]
        self.assertEqual([q["n"] for q in self.queued(cid)], [one, two])
        self.assertEqual([q["via"] for q in self.queued(cid)], ["phone", "mac"])
        self.assertNotIn("手机排队", str(f.chat(cid)["items"]))
        f.run_steps(chats.reply())
        self.assertNotIn("手机排队", f.context())
        self.assertEqual([q["n"] for q in self.queued(cid)], [two])
        self.assertEqual(f.chat(cid)["chat"]["state"], "working")
        def phone_reply():
            self.assertTrue(f.dev.from_phone(cid))
            self.assertFalse(f.dev.owner_asked(cid))
            return chats.reply()
        f.run_steps(phone_reply)
        self.assertIn("手机排队", f.context())
        self.assertFalse(f.dev.from_phone(cid))  # Already started the next (Mac) turn.
        f.run_steps(chats.reply())
        self.assertIn("电脑排队", f.context())
        self.assertEqual(self.queued(cid), [])
        records = f.dev.chats.records(f.dev.chats.get(cid))
        self.assertEqual([r["source"] for r in records if r["type"] == "you" and "source" in r], [one, two])

    def test_queue_waits_for_ask_grant_stop_and_error(self):
        f = self.f
        for ending in ("ask", "grant", "stop", "error"):
            with self.subTest(ending=ending):
                cid = f.send("开始")
                n = self.send("排队", id=cid, later=True)["n"]
                if ending == "ask":
                    f.run_steps(chats.reply("怎么做？", ask=True))
                elif ending == "grant":
                    f.run_steps(chats.step("qq", action="set_x"),
                                chats.step("finish", summary="授权", waiting_grant="set_x"))
                    self.send("授权期间", id=cid, later=True)
                elif ending == "stop":
                    f.act("chat-stop", id=cid)
                else:
                    f.dev.configure({"dev_model_failures": 1})
                    f.run_steps(ModelError("timeout"))
                f.restart()
                self.assertEqual(self.queued(cid)[0]["n"], n)
                if ending == "grant":
                    f.dev.notify_grant("set_x")
                else:
                    self.send("继续", id=cid, later=True)
                f.run_steps(chats.reply())
                f.run_steps(chats.reply())
                if ending == "grant":
                    f.run_steps(chats.reply())
                self.assertEqual(self.queued(cid), [])
                f.act("chat-delete", id=cid)

    def test_move_remove_protection_and_context(self):
        f = self.f
        first = self.send("开始")
        cid = first["id"]
        pending = self.send("撤回的插话", id=cid)["n"]
        later = self.send("改为排队", id=cid)["n"]
        for op in ("later", "remove"):
            with self.assertRaises(ChatError):
                f.dev.chats.queue(cid, first["n"], op)
        self.assertTrue(self.op(cid, pending, "remove")["ok"])
        self.op(cid, later, "later")
        self.assertEqual([x["text"] for x in self.queued(cid)], ["改为排队"])
        self.assertNotIn("改为排队", str(f.chat(cid)["items"]))
        self.op(cid, self.queued(cid)[0]["n"], "now")
        another = self.send("撤回的排队", id=cid, later=True)["n"]
        self.op(cid, another, "remove")
        f.restart()
        f.run_steps(chats.reply())
        self.assertIn("改为排队", f.context())
        for text in ("撤回的排队", "撤回的插话"):
            self.assertNotIn(text, f.context())
            self.assertNotIn(text, str(f.chat(cid)))
            self.assertNotIn(text, str(f.dev.chats.requirements(f.dev.chats.get(cid))))
        for n in (first["n"], 9999):
            with self.assertRaises(ChatError):
                f.dev.chats.queue(cid, n, "remove")
        # Asked again after a lost answer: the same words come back and nothing else changes.
        before = len(f.dev.chats.records(f.dev.chats.get(cid)))
        for n, text in ((pending, "撤回的插话"), (another, "撤回的排队")):
            self.assertEqual(f.dev.chats.queue(cid, n, "remove"), dict(ok=True, text=text))
        self.assertEqual(len(f.dev.chats.records(f.dev.chats.get(cid))), before)

    def test_now_answers_question_preserving_phone(self):
        f = self.f
        cid = f.send("开始")
        n = self.send("手机回答", id=cid, later=True, viewer=PHONE_VIEWER)["n"]
        f.run_steps(chats.reply("选哪个？", ask=True))
        self.op(cid, n, "now")
        f.run_steps(chats.reply())
        self.assertTrue(f.dev.from_phone(cid))
        self.assertIn("手机回答", f.context())
        self.assertEqual(self.queued(cid), [])

    def test_recovery_after_each_queue_record(self):
        f = self.f
        cid = f.send("开始")
        self.crash("queued", lambda: self.send("排队幸存", id=cid, later=True))
        n = self.queued(cid)[0]["n"]
        self.crash("you", lambda: self.op(cid, n, "now"))
        self.assertEqual(self.queued(cid), [])
        pending = f.dev.chats.get(cid)["pending"][-1]
        self.crash("queued", lambda: self.op(cid, pending, "later"))
        self.assertEqual(len(self.queued(cid)), 1)
        n = self.queued(cid)[0]["n"]
        self.crash("removed", lambda: self.op(cid, n, "remove"))
        pending = self.send("也撤回", id=cid)["n"]
        self.crash("removed", lambda: self.op(cid, pending, "remove"))
        f.run_steps(chats.reply())
        self.assertNotIn("排队幸存", f.context())
        self.assertNotIn("也撤回", f.context())
        self.assertEqual(self.queued(cid), [])

    def test_recovery_at_each_normal_end_append(self):
        f = self.f
        for kind in ("step", "her", "you"):
            cid = f.send("开始")
            n = self.send("排队", id=cid, later=True, viewer=PHONE_VIEWER)["n"]
            f.queue.append(chats.reply())
            self.crash(kind, f.dev.run_once)
            self.assertEqual(self.queued(cid), [])
            records = f.dev.chats.records(f.dev.chats.get(cid))
            self.assertEqual(sum(r.get("source") == n for r in records), 1)
            f.run_steps(chats.reply())
            self.assertTrue(f.dev.from_phone(cid))
            self.assertIn("排队", f.context())
            f.act("chat-delete", id=cid)

    def test_started(self):
        f = self.f
        cid = f.send("开始")
        self.assertNotIn("started", f.chat(cid)["items"][-1])
        f.now += 10
        started = f.now

        def finish():
            self.assertEqual(f.chat(cid)["items"][-1]["started"], started)
            f.now += 5
            return chats.reply()

        f.run_steps(finish)
        self.assertEqual(f.chat(cid)["items"][-1]["started"], started)
        self.assertEqual(f.chat(cid)["items"][-1]["at"], started+5)

    def test_legacy_metadata_without_queue(self):
        f = self.f
        cid = f.send("旧对话")
        path = f.home / "dev/chats" / cid / "chat.json"
        old = json.loads(path.read_bytes())
        del old["queued"]
        path.write_text(json.dumps(old))
        f.restart()
        self.assertEqual(self.queued(cid), [])
        self.send("新排队", id=cid, later=True)
        f.run_steps(chats.reply())
        f.run_steps(chats.reply())
        self.assertIn("新排队", f.context())

    def test_pending_takes_priority_over_queue(self):
        f = self.f
        cid = f.send("开始")
        self.send("排队", id=cid, later=True)

        def finish():
            self.send("插话", id=cid)
            return chats.reply()

        f.run_steps(finish)
        self.assertEqual(len(self.queued(cid)), 1)
        f.run_steps(chats.reply())
        self.assertIn("插话", f.context())
        self.assertNotIn("排队", f.context())
        self.assertEqual(self.queued(cid), [])
        f.run_steps(chats.reply())
        self.assertIn("排队", f.context())

    def test_stop_recovery_keeps_queue(self):
        f = self.f
        for kind in ("step", "her", "note"):
            cid = f.send("开始")
            self.send("排队", id=cid, later=True)

            def stop():
                f.act("chat-stop", id=cid)
                return chats.reply()

            f.queue.append(stop)
            self.crash(kind, f.dev.run_once)
            self.assertEqual(f.chat(cid)["chat"]["state"], "stopped")
            self.assertEqual(f.chat(cid)["items"][-1]["text"], "已停止")
            self.assertEqual(len(self.queued(cid)), 1)
            f.act("chat-delete", id=cid)


@unittest.skipIf(os.name == "nt", "The workshop needs POSIX folders")
class QueueFiles(unittest.TestCase):
    def test_queued_attachment_recovery_and_origin(self):
        f = files.Files()
        self.addCleanup(f.doCleanups)
        f.setUp()
        cid = f.act("chat-send", text="开始")["id"]
        fid = f.put(via="phone")
        append = f.dev.chats.append

        def crash(m, kind, **fields):
            append(m, kind, **fields)
            raise SystemExit

        with patch.object(f.dev.chats, "append", side_effect=crash), self.assertRaises(SystemExit):
            f.act("chat-send", text="附件排队", id=cid, files=[fid], later=True)
        f.restart()
        f.restart()
        page = f.chat(cid)
        self.assertEqual(page["queued"][0]["files"][0]["id"], fid)
        self.assertEqual(page["queued"][0]["via"], "phone")
        self.assertNotIn(fid, str(page["items"]))
        f.run_steps(chats.reply())
        self.assertNotIn(fid, str(f.calls[-1]))
        f.run_steps(chats.reply())
        self.assertIn(fid, str(f.calls[-1]))
        self.assertTrue(f.dev.from_phone(cid))
