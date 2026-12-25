"""Offline development conversations, through the workshop routes."""
import copy
import json
import os
import stat
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from luo import phones, studio
from luo.devagent import DevAgent, DevLedger
from luo.model import ModelError
from luo.workshop import Workshop

LINE = {"route": "openai", "model": "small"}


def step(tool, **args):
    return json.dumps(dict(thought="原因", tool=tool, args=args), ensure_ascii=False)


def reply(text="好了", **kw):
    return step("reply", text=text, **kw)


class Priced(tuple):
    usd = 2.0
    subscription = True
    prompt = 700
    model = "test"


@unittest.skipIf(os.name == "nt", "The workshop needs POSIX folders")
class Chats(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.now = 1800000000
        self.s = s = studio.Studio.__new__(studio.Studio)
        s.home = self.home
        s.stop = threading.Event()
        s.workshop = Workshop(self.home)
        s.live = s.inbox = s.updates = None
        self.calls, self.queue, self.access = [], [], []
        self.cap = 100000
        self.restart()

    def restart(self):
        def services(info):
            self.access.append(info)
            return {"qq": lambda a, p: {"status": "needs_grant" if a == "set_x" else "ok"}}
        clock = lambda: self.now
        self.dev = self.s.dev = DevAgent(
            self.s.workshop, generate=self.generate, clock=clock, services=services, web=lambda q: ["资料"],
            ledger=DevLedger(self.home / "dev/ledger.json", clock=clock), harness_root=self.home,
            lines=lambda refresh=False: [{"line": None}, {"line": LINE}],
            facts=lambda line: dict(compact_at=self.cap if not line else 100, context=200 if line else 128000,
                                    priced=False, model="small" if line else "", subscription=False))

    def generate(self, system, messages, **kw):
        self.calls.append((system, copy.deepcopy(messages), kw))
        if not self.queue:
            self.fail("unscripted model call")
        value = self.queue.pop(0)
        if callable(value):
            value = value()
        if isinstance(value, Exception):
            raise value
        return value if isinstance(value, tuple) else (value, 10)

    def act(self, name, **p):
        return self.s._workshop_action("ws-" + name, p)

    def send(self, text, **kw):
        return self.act("chat-send", text=text, **kw)["id"]

    def run_steps(self, *steps):
        before = len(self.calls)
        self.queue.extend(steps)
        self.assertIsNotNone(self.dev.run_once())
        self.assertFalse(self.queue)
        self.assertEqual(len(self.calls) - before, len(steps))

    def chat(self, cid):
        return self.act("chat", id=cid)

    def context(self, i=-1):
        return "\n".join(m["content"] for m in self.calls[i][1])

    def test_replay_resumes_original_turn_and_authority(self):
        (self.home / "luo").mkdir()
        for via in ("phone", "mac"):
            with self.subTest(via=via):
                self.dev.configure({"dev_model_failures": 1})
                cid = self.dev.chats.send("任务", via=via)["id"]
                self.run_steps(ModelError("timeout"))
                turn = self.dev.chats.get(cid)["turn"]["id"]
                with patch.object(self.dev.chats, "save", side_effect=SystemExit), self.assertRaises(SystemExit):
                    self.send("继续", id=cid)
                self.restart()
                self.assertEqual(self.dev.chats.get(cid)["turn"]["id"], turn)
                updates = self.dev.updates = Mock()
                updates.status.return_value = {}
                updates.request.return_value = {"state": "waiting_owner"}
                updates.approve.return_value = {"state": "tests_failed"}
                self.run_steps(step("propose_patch", files={"luo/new.py": "pass"}, reason="改"), reply())
                self.assertEqual(self.dev.from_phone(cid), via == "phone")
                self.assertEqual(updates.request.call_args.kwargs.get("ask", False), via == "phone")
                self.assertEqual(updates.approve.called, via == "mac")

    def test_stop_before_delayed_tool(self):
        cid = self.send("开始")
        def delayed():
            self.act("chat-stop", id=cid)
            return step("write_file", path="notes/late", text="late")
        with patch.object(self.dev, "_execute", wraps=self.dev._execute) as execute:
            self.run_steps(delayed)
        self.assertEqual(self.chat(cid)["chat"]["state"], "stopped")
        self.assertFalse((self.s.workshop.workspace / "notes/late").exists())
        execute.assert_not_called()

    def test_first_append_failure_leaves_no_chat(self):
        for error in (OSError, SystemExit):
            with patch.object(self.dev.chats, "append", side_effect=error), self.assertRaises(error):
                self.send("未写成")
            if error is SystemExit:
                self.restart()
            self.act("state")
            self.assertFalse(self.dev.chats.all)
            self.assertFalse(list(self.dev.chats.root.iterdir()))
        cid = self.send("成功")
        self.restart()
        self.assertEqual(list(self.dev.chats.all), [cid])

    def test_first_log_survives_missing_final_metadata(self):
        for error in (OSError, SystemExit):
            with patch.object(self.dev.chats, "save", side_effect=error), self.assertRaises(error):
                self.dev.chats.send("首条", via="phone", line=LINE)
            cid, = self.dev.chats.all
            self.act("state")
            self.restart()
            self.restart()
            self.assertEqual(self.dev.chats.get(cid)["pending"], [1])
            self.assertEqual(self.chat(cid)["chat"]["line"], LINE)
            self.run_steps(reply())
            self.assertTrue(self.dev.from_phone(cid))
            self.act("chat-delete", id=cid)

    def test_first_log_survives_disk_still_full_at_restart(self):
        with patch("luo.dev_chats.atomic_write", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                self.send("写入了日志")
            self.restart()
            self.act("state")
        cid, = self.dev.chats.all
        self.assertEqual(self.chat(cid)["items"][0]["text"], "写入了日志")
        self.run_steps(reply())

    def test_restart_and_torn_tail(self):
        cid = self.send("第一句")
        self.run_steps(step("write_file", path="tools/demo.py", text="A\nB"), reply())
        self.send("只改第二行", id=cid)
        self.run_steps(step("edit_file", path="tools/demo.py", old="B", new="C"), reply())
        self.assertEqual(self.s.workshop.read_file("tools/demo.py"), "A\nC")
        self.send("接着看", id=cid)
        self.run_steps(ModelError("timeout"))
        folder = self.home / "dev/chats" / cid
        for path, mode in [(folder, 0o700), (folder / "chat.json", 0o600), (folder / "log.jsonl", 0o600)]:
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), mode)
        with (folder / "log.jsonl").open("ab") as f:
            f.write(b'{"n":99,\xe4')
        self.restart()
        self.now += 300
        self.run_steps(reply("继续了"))
        self.assertEqual(self.calls[-1][1], self.calls[-2][1])
        self.assertEqual([x["text"] for x in self.chat(cid)["items"] if x["who"] == "her"],
                         ["好了", "好了", "继续了"])
        self.act("chat-delete", id=cid)
        self.assertFalse(folder.exists())
        self.assertEqual(self.s.workshop.read_file("tools/demo.py"), "A\nC")

    def test_insert_and_last_step(self):
        cid = self.send("开始")

        def insert():
            self.dev.chats.send("手机插话", id=cid, via="phone")
            items = self.chat(cid)["items"]
            self.assertTrue(items[-2]["pending"])
            self.assertEqual(items[-1]["text"], "")
            return step("list_files")

        def last():
            self.assertIn("手机插话", self.context())
            self.assertFalse(self.dev.owner_asked(cid))
            self.assertTrue(self.dev.from_phone(cid))
            self.send("最后插话", id=cid)
            return reply()

        self.run_steps(insert, last)
        self.assertEqual(self.chat(cid)["chat"]["state"], "working")
        self.run_steps(reply("答复"))
        self.assertTrue(self.dev.owner_asked(cid))
        self.assertIn("最后插话", self.context())
        self.assertFalse(any(x["pending"] for x in self.chat(cid)["items"]))

    def test_stop_continue_and_title(self):
        cid = self.send("开头" * 15)
        self.assertEqual(self.chat(cid)["chat"]["title"], "开头" * 10)

        def stop():
            self.act("chat-stop", id=cid)
            return step("read_file", path="notes/other")

        self.run_steps(step("title", text="新题"), stop)
        data = self.chat(cid)
        self.assertEqual(data["chat"]["state"], "stopped")
        self.assertEqual(data["chat"]["title"], "新题")
        self.assertEqual(data["items"][-1]["text"], "已停止")
        self.act("chat-rename", id=cid, title="手动")
        self.send("继续", id=cid)
        self.run_steps(step("title", text="不要"), reply("怎么做？", ask=True))
        self.assertIn("notes/other", self.context())
        self.assertEqual(self.chat(cid)["chat"]["title"], "手动")
        self.assertEqual(self.chat(cid)["chat"]["state"], "waiting")

    def test_background_yields_and_retry(self):
        job = self.dev.submit("后台", origin={"kind": "workbench"})
        self.s.workshop.write_file("notes/test", "x" * 1100 + "不可丢")
        self.run_steps(lambda: (self.send("插队"), step("read_file", path="notes/test"))[1])
        self.run_steps(reply())
        self.run_steps(step("finish", summary="后台好了"))
        self.assertIn("不可丢", self.context())
        self.assertTrue(self.dev.retry(job, viewer="phone"))
        self.restart()
        self.assertTrue(self.dev.from_phone(job))
        self.assertFalse(self.dev.owner_asked(job))

    def test_compact_and_external(self):
        cid = self.send("第一句不能丢")
        self.run_steps(step("web_search", query="资料"), *[step("list_files", sub=str(i)) for i in range(5)], reply())
        self.cap = 500
        self.send("第二句", id=cid)
        self.run_steps("较早摘要", step("qq", action="get_x"), reply())
        self.assertIn("已整理较早的对话", [x["text"] for x in self.chat(cid)["items"]])
        self.cap = 100000
        self.restart()
        self.send("然后呢", id=cid)
        self.run_steps(step("qq", action="get_x"), reply())
        self.assertTrue(self.access[-1]["external_read"])
        self.assertIn("第一句不能丢", self.context())
        self.assertIn("较早摘要", self.context())

    def test_summary_failure_and_smaller_line(self):
        cid = self.send("第一句")
        self.run_steps(*[step("list_files", sub=str(i)) for i in range(7)], reply())
        self.act("chat-line", id=cid, line=LINE)
        self.send("接着", id=cid)
        self.run_steps("原线路摘要", reply())
        self.assertNotIn("line", self.calls[-2][2])
        self.assertEqual(self.calls[-1][2]["line"], LINE)
        self.assertIn("第一句", self.context())

    def test_too_large(self):
        cid = self.send("记住")
        self.run_steps(ModelError("context_too_large"), ModelError("context_too_large"))
        self.assertEqual(self.chat(cid)["chat"]["state"], "waiting")
        self.send("继续", id=cid)
        self.run_steps(ModelError("context_too_large"), reply())
        self.assertIn("记住", self.context())

    def test_grant(self):
        for yes in (True, False):
            cid = self.send("改")
            self.run_steps(step("qq", action="set_x"), step("finish", summary="需要同意", waiting_grant="set_x"))
            self.assertEqual(self.chat(cid)["items"][-1]["grant"], "set_x")
            self.restart()
            self.assertEqual((self.dev.notify_grant if yes else self.dev.deny_grant)("set_x"), 1)
            self.run_steps(reply())
            self.assertIn("授权" if yes else "拒绝", self.context())
            self.assertEqual(self.chat(cid)["chat"]["state"], "ready")

    def test_budget_and_legacy(self):
        self.dev.dir.joinpath("ledger.json").write_text(json.dumps({"days": {
            self.dev.ledger.usage()["day"]: {"tokens": 23, "calls": 2, "bonus": 1}}}))
        self.dev.dir.joinpath("jobs.json").write_text(json.dumps([dict(id="legacy", state="queued", kind="build",
            goal="原任务", step=0, steps=[], published=[], origin={})]))
        self.restart()
        self.assertEqual(self.dev.ledger.remaining(), 2000001 - 23)
        self.run_steps(Priced((step("finish", summary="已做"), 9)))
        self.assertEqual(self.dev.ledger.remaining(), 0)
        self.dev.submit("等", origin={})
        self.assertIsNone(self.dev.run_once())
        self.send("说话")
        self.run_steps(reply())
        spend = self.act("state")["spend"]
        self.assertEqual(spend["talk"]["tokens"], 10)
        self.assertEqual(spend["auto"]["unpriced"], 23)
        self.assertEqual(spend["auto"]["left"], 0)
        self.act("spend-more")
        self.assertGreater(self.dev.ledger.remaining(), 0)
        self.act("spend-cap", usd=0)
        self.assertEqual(self.dev.ledger.remaining(), 0)
        for bad in [-1, True, 100.01, 0.001]:
            with self.assertRaises(studio.Problem):
                self.act("spend-cap", usd=bad)

    def test_conflict_and_about(self):
        about = dict(kind="tool", name="demo", title="例子")
        self.assertEqual(self.act("chat-open", about=about), {"id": ""})
        first = self.send("改一", about=about)
        self.run_steps(step("write_file", path="tools/demo.py", text="one"), reply())
        other = self.send("改二")
        self.s.workshop.publish = Mock(return_value=dict(ok=True, version=2))
        self.run_steps(step("write_file", path="tools/demo.py", text="two"), step("publish_tool", name="demo"), reply())
        self.assertEqual(self.act("chat-open", about=about)["id"], other)
        self.send("继续", id=first)
        self.run_steps(reply())
        self.assertIn("重新读", self.context())
        self.assertEqual(self.send("试试", about=about), other)

    def test_no_progress(self):
        cid = self.send("试试")
        self.run_steps(*[step("list_files")] * 8)
        self.assertEqual(self.chat(cid)["chat"]["state"], "waiting")
        self.assertTrue(self.chat(cid)["items"][-1]["ask"])

    def test_routes(self):
        self.assertIn("ws-chat-send", phones.ALLOWED)
        cid = self.send("开头", viewer="phone")
        self.run_steps(reply())
        self.assertTrue(self.dev.owner_asked(cid))
        self.assertTrue(self.act("state")["chats"][0]["unread"])
        self.assertFalse(self.chat(cid)["chat"]["unread"])
        self.assertEqual(self.act("chat-lines")["lines"][1]["line"], LINE)
        with self.assertRaises(studio.Problem):
            self.send("鱼" * 20001)

    def test_empty_or_failed_summary_keeps_history(self):
        cid = self.send("第一句")
        self.run_steps(step("web_search", query="很早的搜索"),
                       *[step("list_files", sub=str(i)) for i in range(5)], reply())
        self.cap = 500
        for error in ("", ModelError("timeout")):
            self.send("还是接着看", id=cid)
            self.run_steps(error, reply())
            self.assertIn("很早的搜索", self.context())
            self.assertFalse(any(x["who"] == "note" for x in self.chat(cid)["items"]))
        self.send("写摘要", id=cid)
        self.run_steps('{"text":"已记住"}', reply())
        self.assertIn("第一句", self.context())
        self.assertNotIn("很早的搜索", self.context())
        self.assertIn("很早的搜索", self.chat(cid)["items"][1]["steps"][0]["args"]["query"])

    def test_large_prompt_and_owner_pins(self):
        cid = self.send("第一句原样")
        self.send("旧的要求", id=cid)
        self.run_steps(*[step("list_files", sub=str(i)) for i in range(6)], Priced((reply(), 8)))
        self.cap = 900
        self.send("补" * 210, id=cid)
        self.run_steps("压缩了", reply())
        self.assertIn("旧的要求", self.context())
        self.assertIn("第一句原样", self.context())
        self.assertIn("压缩了", self.context())
        self.assertEqual(self.act("state")["spend"]["talk"]["usd"], 2)
        self.assertEqual(self.dev.ledger.remaining(), 2000000)

    def test_large_context_retry_only_shrinks_old_results(self):
        cid = self.send("原样")
        self.s.workshop.write_file("notes/long", "长" * 2000)
        read = step("read_file", path="notes/long")
        self.run_steps(read, *[step("list_files", sub=str(i)) for i in range(5)], read,
                       ModelError("context_too_large"), reply())
        self.assertEqual(self.context(-2).count("长" * 2000), 2)
        self.assertEqual(self.context().count("长" * 2000), 1)
        self.assertIn("原样", self.context())
        self.assertIn("长" * 2000, self.chat(cid)["items"][-1]["steps"][0]["result"])

    def test_phone_during_idle_line_change(self):
        cid = self.send("开始")
        self.run_steps(*[step("list_files", sub=str(i)) for i in range(6)], reply())
        self.act("chat-line", id=cid, line=LINE)

        def during_switch():
            self.dev.chats.send("手机继续", id=cid, via="phone")
            return "整理好了"

        self.run_steps(during_switch)
        self.run_steps(reply(), "再次整理")
        self.assertTrue(self.dev.from_phone(cid))
        self.assertFalse(self.dev.owner_asked(cid))
        self.assertIn("手机继续", self.context(-2))
        self.assertIn("整理下面", self.calls[-1][0])

    def test_failed_line_change(self):
        cid = self.send("开始")
        self.run_steps(*[step("list_files", sub=str(i)) for i in range(6)], reply())
        self.act("chat-line", id=cid, line=LINE)
        self.run_steps(ModelError("unavailable"), ModelError("context_too_large"))
        self.assertIsNone(self.chat(cid)["chat"]["line"])
        self.assertIsNone(self.dev.run_once())

    def test_a_paid_day_is_not_called_a_subscription(self):
        ledger = self.dev.ledger
        ledger.charge(10, reply=Priced((reply(), 10)))
        self.assertTrue(ledger.spend()["subscription"])
        paid = Priced((reply(), 10))
        paid.subscription = False
        ledger.charge(10, reply=paid)
        self.assertFalse(ledger.spend()["subscription"])

    def test_leaving_a_dead_line(self):
        cid = self.send("开始")
        self.run_steps(*[step("list_files", sub=str(i)) for i in range(6)], reply())
        self.act("chat-line", id=cid, line=LINE)
        self.assertEqual(self.chat(cid)["chat"]["line"], LINE)
        self.run_steps(ModelError("http_401"), "整理好了")
        self.assertEqual([kw.get("line") for _, _, kw in self.calls[-2:]], [None, LINE])
        self.assertEqual(self.dev.chats.get(cid)["line"], LINE)
        self.assertNotIn("next_line", self.dev.chats.get(cid))

    def test_restart_while_the_model_answers(self):
        cid = self.send("开始")

        def closing():
            self.dev._stop.set()
            return ModelError("transport")

        self.run_steps(closing)
        self.assertEqual(self.dev.chats.get(cid)["turn"]["model_errors"], 0)
        self.restart()
        self.run_steps(reply("接上了"))
        self.assertEqual(self.chat(cid)["items"][-1]["text"], "接上了")

    def test_grant_written_just_before_a_crash(self):
        for yes in (True, False):
            cid = self.send("开始" + str(yes))
            self.run_steps(step("qq", action="set_x"), step("finish", summary="需要同意", waiting_grant="set_x"))
            before = (self.home / "dev/chats" / cid / "chat.json").read_bytes()
            (self.dev.notify_grant if yes else self.dev.deny_grant)("set_x")
            (self.home / "dev/chats" / cid / "chat.json").write_bytes(before)
            self.restart()
            self.assertEqual(self.chat(cid)["chat"]["state"], "working")
            self.run_steps(reply())
            self.assertIn("主人已经授权" if yes else "主人拒绝了授权", self.context())

    def test_model_backoff_and_wait(self):
        cid = self.dev.chats.send("从手机发的", via="phone")["id"]
        self.dev.configure({"dev_model_failures": 2, "dev_model_retry_seconds": 25})
        self.run_steps(step("list_files"), ModelError("timeout"))
        self.assertIsNone(self.dev.run_once())
        self.now += 25
        self.run_steps(ModelError("timeout"))
        self.assertEqual(self.chat(cid)["chat"]["state"], "waiting")
        self.send("继续", id=cid)
        self.run_steps(reply())
        self.assertIn("list_files", self.context())
        self.assertTrue(self.dev.from_phone(cid))
        self.send("新一轮", id=cid)
        self.run_steps(reply())
        self.assertTrue(self.dev.owner_asked(cid))

    def test_twenty_thousand_and_pages(self):
        cid = self.send("鱼" * 20000)
        for i in range(62):
            self.send(str(i), id=cid)
        page = self.chat(cid)
        self.assertTrue(page["more"])
        self.assertEqual(len(page["items"]), 60)
        early = self.act("chat", id=cid, before=page["items"][0]["n"])
        self.assertFalse(early["more"])
        self.assertEqual(early["items"][0]["text"], "鱼" * 20000)
        for i in range(100):
            self.send("新" + str(i))
        self.dev.chats.records = Mock(side_effect=AssertionError("state read a log"))
        recent = self.act("state")["chats"]
        self.assertEqual((len(recent), recent[0]["title"]), (100, "新99"))
        self.assertNotIn(cid, [c["id"] for c in recent])

    def test_200_and_progress(self):
        cid = self.send("长任务")
        self.run_steps(*[step("list_files", sub="notes", index=i) for i in range(200)])
        data = self.chat(cid)
        self.assertEqual(data["chat"]["state"], "waiting")
        self.assertEqual(len(data["items"][-1]["steps"]), 200)
        self.assertTrue(data["items"][-1]["ask"])
        self.send("继续", id=cid)
        self.run_steps(*[step("note", text="有改动")] * 9, reply())
        self.assertEqual(self.chat(cid)["chat"]["state"], "ready")

    def test_phone_patch_cannot_be_promoted_by_new_turn(self):
        (self.home / "luo").mkdir()
        cid = self.dev.chats.send("从手机提", via="phone")["id"]
        self.run_steps(step("propose_patch", files={"luo/new.py": "pass"}, reason="改"), reply())
        job = self.dev.patches()[0]["job_id"]
        self.send("Mac 新任务", id=cid)
        self.run_steps(reply())
        self.restart()
        self.assertTrue(self.dev.owner_asked(cid))
        self.assertFalse(self.dev.owner_asked(job))
        self.assertTrue(self.dev.from_phone(job))

    def test_phone_retry_and_mac_spoof(self):
        job = self.dev.submit("测试", origin={"kind": "workbench"})
        self.act("retry", id=job, viewer="phone")
        self.assertTrue(self.dev.owner_asked(job))
        self.act("retry", id=job, viewer=phones.PHONE_VIEWER)
        self.assertFalse(self.dev.owner_asked(job))
        self.assertTrue(self.dev.from_phone(job))

    def test_delayed_patch_publication(self):
        (self.home / "luo").mkdir()
        cid = self.send("改一下")
        self.run_steps(step("propose_patch", files={"luo/new.py": "pass"}, reason="新功能"), reply())
        patch = self.dev.patches()[0]["id"]
        about = dict(name=patch, kind="patch", title="新功能")
        self.assertEqual(self.chat(cid)["items"][-1]["published"], [])
        self.restart()
        self.s.updates = Mock()
        self.s.updates.collect_result.return_value = dict(patch_id=patch, outcome="kept", to_release="r2")
        self.s._ws_collect()
        self.assertEqual(self.act("chat-open", about=about), {"id": cid})
        self.assertEqual(self.chat(cid)["items"][-1]["published"], [dict(about, version="r2")])

    def test_legacy_line_callback_and_bounded_result(self):
        self.dev.chats.lines = lambda: [{"line": None}]
        self.assertEqual(self.act("chat-lines"), {"lines": [{"line": None}]})
        self.dev.configure({"dev_result_bytes": 128})
        self.s.workshop.write_file("notes/long", "长" * 2000)
        cid = self.send("看看")
        self.run_steps(step("read_file", path="notes/long"), reply())
        shown = self.chat(cid)["items"][-1]["steps"][0]["result"]
        self.assertLessEqual(len(shown.encode()), 128)

    def test_grant_before_finish(self):
        cid = self.send("试试")
        def denied():
            self.dev.deny_grant("set_x")
            return step("finish", summary="需要授权", waiting_grant="set_x")
        self.run_steps(step("qq", action="set_x"), denied)
        self.assertEqual(self.chat(cid)["chat"]["state"], "working")
        self.run_steps(reply())
        self.assertIn("拒绝", self.context())
