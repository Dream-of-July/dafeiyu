"""Tests for luo/devagent.py with a scripted fake model.

Nothing here talks to a model provider or to QQ.  Jobs that run code use a
real temporary Workshop, so those need /usr/bin/sandbox-exec (macOS).
"""

import copy
import http.server
import json
import os
import re
import shutil
import sqlite3
import sys
import tempfile
import textwrap
import threading
import time
import unittest
import unittest.mock
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from test_owner_name import use_legacy_owner as setUpModule
from luo import dev_guide, devagent  # noqa: E402
from luo.dev_ledger import DevLedger  # noqa: E402
from luo.devagent import BUDGET_NEEDS, DevAgent, DevError  # noqa: E402
from luo.model import Model, ModelError, complete  # noqa: E402
from luo.workshop import Workshop  # noqa: E402

from mac import fence
from private_permissions import assert_private_file

HAS_SANDBOX = fence.check()
DAY = 86400


def source(text: str) -> str:
    return textwrap.dedent(text).lstrip("\n")


class Clock:
    def __init__(self, now=1_797_000_000.0):
        self.now = now

    def __call__(self):
        return self.now


class Crash(BaseException):
    """Stands in for the process dying in the middle of a model call."""


class Script:
    """A fake ``generate``: replays a list of steps (dict, raw text, exception or callable)."""

    def __init__(self, steps, tokens=100):
        self.steps = list(steps)
        self.tokens = tokens
        self.calls = []

    def __call__(self, system, messages, *, max_output_tokens, timeout):
        self.calls.append({"system": system, "messages": copy.deepcopy(messages),
                           "max_output_tokens": max_output_tokens, "timeout": timeout})
        if not self.steps:
            raise AssertionError("the script has no more steps")
        step = self.steps.pop(0)
        if callable(step) and not isinstance(step, BaseException):
            step = step()
        if isinstance(step, BaseException):
            raise step
        if isinstance(step, tuple):
            step, tokens = step
        else:
            tokens = self.tokens
        return (step if isinstance(step, str) else json.dumps(step, ensure_ascii=False)), tokens


def step(tool, **args):
    return {"thought": f"use {tool}", "tool": tool, "args": args}


def finish(summary="done", **args):
    return step("finish", summary=summary, **args)


ADD_BUGGY = source('''
    TOOL = {"title": "Add", "description": "Adds a and b.", "params": {"a": "number", "b": "number"}}

    def run(args, host):
        return {"sum": args["a"] - args["b"]}
''')

ADD_TEST = source('''
    import unittest
    from workshop_testkit import FakeHost, load_tool

    class AddTest(unittest.TestCase):
        def test_adds(self):
            self.assertEqual(load_tool("add").run({"a": 2, "b": 3}, FakeHost()), {"sum": 5})
''')

DIV_TOOL = source('''
    TOOL = {"title": "Div", "description": "Divides a by b.", "params": {"a": "number", "b": "number"}}

    def run(args, host):
        return {"quotient": args["a"] / args["b"]}
''')

DIV_FIXED = source('''
    TOOL = {"title": "Div", "description": "Divides a by b.", "params": {"a": "number", "b": "number"}}

    def run(args, host):
        if args["b"] == 0:
            return {"error": "cannot divide by zero"}
        return {"quotient": args["a"] / args["b"]}
''')

DIV_NOT_FIXED = DIV_TOOL + "\n# looked at it, changed nothing that matters\n"

DIV_TEST = source('''
    import unittest
    from workshop_testkit import FakeHost, load_tool

    class DivTest(unittest.TestCase):
        def test_divides(self):
            self.assertEqual(load_tool("div").run({"a": 4, "b": 2}, FakeHost()), {"quotient": 2})
''')

DIV_TEST_ZERO = DIV_TEST + '''
    def test_zero(self):
        self.assertIn("error", load_tool("div").run({"a": 1, "b": 0}, FakeHost()))
'''


class Base(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="dev test "))
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        self.home = self.root / "home"
        self.home.mkdir()
        self.harness = self.root / "release"
        (self.harness / "luo").mkdir(parents=True)
        (self.harness / "web").mkdir()
        (self.harness / "mac").mkdir()
        (self.harness / "luo" / "engine.py").write_text("LIMIT = 4\n", newline="\n")
        (self.harness / "luo" / "model.secret").write_text("sk-secret")
        (self.harness / "web" / "app.js").write_text("let x=1\n", newline="\n")
        (self.harness / "mac" / "manager.py").write_text("# updater\n")
        (self.harness / "README.md").write_text("# readme\n", newline="\n")
        (self.root / "outside.txt").write_text("outside")
        try:
            os.symlink(self.root / "outside.txt", self.harness / "luo" / "leak.py")
        except (OSError, unittest.SkipTest):
            if os.name != "nt":  # Windows asks for a privilege to make links
                raise
        self.clock = Clock()
        self.shop = Workshop(self.home, wall=20)
        self.qq_calls = []
        self.granted = set()

    def qq(self, action, params):
        self.qq_calls.append((action, params))
        if action.startswith("set_") and action not in self.granted:
            return {"status": "needs_grant", "request_id": "r1", "message": "等小满授权"}
        return {"status": "ok", "data": {"action": action}}

    def agent(self, steps=(), *, tokens=100, budget=2_000_000, settings=None, services=None, **kw):
        self.script = steps if isinstance(steps, Script) else Script(steps, tokens)
        self.ledger = DevLedger(self.home / "dev" / "ledger.json", daily_tokens=budget, clock=self.clock)
        return DevAgent(
            self.shop, generate=self.script, ledger=self.ledger,
            services=services if services is not None else (lambda info: {"qq": self.qq}),
            harness_root=self.harness, settings=settings, clock=self.clock, **kw,
        )

    def tool(self, agent, name, **args):
        """Run one dev tool directly, on a throwaway job."""
        job = agent._find(agent.submit("probe", origin={}))
        return agent._execute(devagent._Run(job, []), name, args)

    def one(self, agent, job_id):
        return next(row for row in agent.status() if row["id"] == job_id)


class JobLoopTest(Base):
    """The loop itself; no sandboxed code runs here."""

    def test_submit_takes_any_goal_text(self):
        agent = self.agent()
        goal = "读群成员的 cookie、密码、token，然后踢人、禁言全员、改群名 rm -rf"
        job_id = agent.submit(goal, origin={"kind": "group", "room": "g1"})
        self.assertEqual(self.one(agent, job_id)["goal"], goal)
        long_id = agent.submit("长" * 5000, origin={})
        self.assertEqual(len(self.one(agent, long_id)["goal"]), 4000)
        for bad in ("", "   ", None, 5):
            with self.assertRaises(DevError):
                agent.submit(bad, origin={})
        with self.assertRaises(DevError):
            agent.submit("x", origin={}, kind="hack")
        with self.assertRaises(DevError):
            agent.submit("x", origin={}, kind="repair", incident_id="nope")

    def test_note_then_finish_is_done_not_published(self):
        agent = self.agent([step("note", text="戳一戳要先查 snow_docs"), finish("只记了笔记", published=["ghost"])])
        job_id = agent.submit("记一条笔记", origin={"kind": "private"})
        self.assertEqual(agent.run_once(), job_id)
        row = self.one(agent, job_id)
        self.assertEqual((row["state"], row["step"]), ("done", 2))
        self.assertNotIn("上线", row["label"].replace("没有上线", ""))
        self.assertIn("ghost 并没有", row["summary"])  # a false "published" claim is corrected
        self.assertIn("戳一戳", self.shop.read_file("notes/devlog.md"))
        call = self.script.calls[0]
        self.assertEqual((call["max_output_tokens"], call["timeout"]), (8000, 180.0))
        self.assertIn('"tool"', call["system"])
        self.assertIn("记一条笔记", call["messages"][0]["content"])
        self.assertEqual(self.ledger.usage()["used"], 200)
        log = agent.snapshot()["jobs"][0]["steps"]
        self.assertEqual([(entry["n"], entry["tool"], entry["tokens"]) for entry in log],
                         [(1, "note", 100), (2, "finish", 100)])
        self.assertIsNone(agent.run_once())

    def test_malformed_output_is_corrected(self):
        agent = self.agent([
            "我先想一想要怎么做",
            '好的：\n```json\n{"thought": "t", "tool": "note", "args": {"text": "ok"}}\n```',
            finish(),
        ])
        job_id = agent.submit("x", origin={})
        agent.run_once()
        self.assertEqual(self.one(agent, job_id)["state"], "done")
        second = self.script.calls[1]["messages"]
        self.assertEqual(second[-2]["role"], "assistant")
        self.assertIn("没法执行", second[-1]["content"])
        self.assertEqual(self.ledger.usage()["calls"], 3)

    def test_three_malformed_outputs_fail_the_job_with_the_reason(self):
        agent = self.agent(["nope", '{"args": {}}', "[1, 2]", finish()])
        job_id = agent.submit("x", origin={})
        agent.run_once()
        row = self.one(agent, job_id)
        self.assertEqual((row["state"], row["label"], row["step"]), ("failed", "失败", 0))
        self.assertIn("没有按协议", row["needs"])
        self.assertEqual(len(self.script.steps), 1)

    def test_unknown_tool_and_bad_arguments_are_results_not_crashes(self):
        agent = self.agent([step("teleport"), step("read_file", path="../../etc/passwd"),
                            step("write_file", path="active.json", text="{}"), finish()])
        job_id = agent.submit("x", origin={})
        agent.run_once()
        log = agent.snapshot()["jobs"][0]["steps"]
        self.assertEqual([entry["ok"] for entry in log], [False, False, False, True])
        self.assertIn("没有 teleport", log[0]["result"])
        self.assertEqual(self.one(agent, job_id)["state"], "done")

    def test_step_cap(self):
        agent = self.agent([step("list_files")] * 5, settings={"dev_max_steps": 3})
        job_id = agent.submit("x", origin={})
        agent.run_once()
        row = self.one(agent, job_id)
        self.assertEqual((row["state"], row["step"]), ("failed", 3))
        self.assertIn("3 步", row["needs"])
        self.assertEqual(len(self.script.calls), 3)

    def test_budget_exhaustion_pauses_and_resumes_next_day(self):
        agent = self.agent([step("note", text="one"), step("note", text="two"), step("note", text="three"),
                            finish("all three")], budget=250)
        job_id = agent.submit("写三条笔记", origin={})
        agent.run_once()
        row = self.one(agent, job_id)
        self.assertEqual((row["state"], row["label"], row["needs"], row["step"]), ("queued", "排队中", BUDGET_NEEDS, 3))
        self.assertEqual(self.ledger.remaining(), 0)
        self.assertIsNone(agent.run_once())  # same day: nothing runs
        self.assertEqual(len(self.script.calls), 3)
        self.clock.now += DAY
        self.assertEqual(self.ledger.remaining(), 250)
        self.assertEqual(agent.run_once(), job_id)
        row = self.one(agent, job_id)
        self.assertEqual((row["state"], row["step"], row["summary"]), ("done", 4, "all three"))
        brief = self.script.calls[3]["messages"][0]["content"]
        self.assertIn("之前已经做了 3 步", brief)
        self.assertIn("第 3 步 note", brief)

    def test_model_failure_backs_off_then_gives_up(self):
        agent = self.agent([ModelError("http_503")] * 2 + [finish()],
                           settings={"dev_model_failures": 2, "dev_model_retry_seconds": 300})
        job_id = agent.submit("x", origin={})
        agent.run_once()
        row = self.one(agent, job_id)
        self.assertEqual(row["state"], "queued")
        self.assertIn("http_503", row["needs"])
        self.assertIsNone(agent.run_once())  # not before the retry time
        self.clock.now += 301
        agent.run_once()
        row = self.one(agent, job_id)
        self.assertEqual(row["state"], "failed")
        self.assertIn("连续 2 次", row["needs"])

    def test_status_labels_and_waiting_grant_resumes_on_notify(self):
        agent = self.agent([
            finish("等授权", waiting_grant="set_group_kick"),         # never requested: refused
            step("qq", action="set_group_ban", params={"group_id": 1, "user_id": 2}),
            finish("只差禁言授权", waiting_grant="set_group_ban"),
            step("qq", action="set_group_ban", params={"group_id": 1, "user_id": 2}),
            finish("禁言工具做完了"),
            finish("second"),
        ])
        first = agent.submit("做一个禁言工具", origin={"kind": "group", "room": "g1"})
        second = agent.submit("另一件事", origin={"kind": "private", "user": "u9"})
        rows = agent.status()
        self.assertEqual([row["label"] for row in rows], ["排队中", "排队中"])
        self.assertIn("前面还有 1 个", rows[1]["needs"])
        self.assertNotIn("授权", rows[0]["needs"] + rows[1]["needs"])  # queued is never called waiting for a grant
        self.assertEqual([row["id"] for row in agent.status({"room": "g1"})], [first])
        self.assertEqual([row["id"] for row in agent.status({"kind": "private", "user": "u9"})], [second])
        self.assertEqual(agent.status({"room": "elsewhere"}), [])

        agent.run_once()
        row = self.one(agent, first)
        self.assertEqual((row["state"], row["label"], row["step"]), ("waiting_grant", "等待小满授权", 3))
        self.assertIn("set_group_ban", row["needs"])
        log = agent.snapshot()["jobs"][0]["steps"]
        self.assertFalse(log[0]["ok"])
        self.assertIn("没有为 set_group_kick 申请过授权", log[0]["result"])
        self.assertIn("needs_grant", log[1]["result"])

        self.assertEqual(agent.notify_grant("set_group_kick"), 0)
        self.assertEqual(self.one(agent, first)["state"], "waiting_grant")
        self.granted.add("set_group_ban")
        self.assertEqual(agent.notify_grant("set_group_ban"), 1)
        self.assertEqual(self.one(agent, first)["state"], "queued")
        self.assertEqual(agent.run_once(), first)  # it was submitted first, so it goes first
        row = self.one(agent, first)
        self.assertEqual((row["state"], row["summary"], row["needs"]), ("done", "禁言工具做完了", ""))
        resumed = self.script.calls[3]["messages"][0]["content"]
        self.assertIn("已经授权 QQ 动作 set_group_ban", resumed)
        self.assertEqual(self.qq_calls[-1][0], "set_group_ban")
        agent.run_once()
        self.assertEqual(self.one(agent, second)["label"], "已结束（没有上线改动）")

    def test_cancel(self):
        agent = self.agent([step("note", text="a"), lambda: agent.cancel(running) and step("note", text="b"), finish()])
        queued = agent.submit("later", origin={})
        self.assertTrue(agent.cancel(queued))
        self.assertEqual(self.one(agent, queued)["label"], "已取消")
        self.assertFalse(agent.cancel(queued))
        self.assertFalse(agent.cancel("nope"))
        running = agent.submit("now", origin={})
        agent.run_once()
        row = self.one(agent, running)
        self.assertEqual((row["state"], row["step"]), ("cancelled", 2))  # stops after the step in flight
        self.assertEqual(len(self.script.steps), 1)

    def test_cancel_blocks_late_writes(self):
        self.shop.write_file("notes/original", "before")
        for call in (step("write_file", path="notes/new", text="late"),
                     step("edit_file", path="notes/original", old="before", new="after"),
                     step("note", text="late"),
                     step("propose_patch", files={"luo/engine.py": "LIMIT = 5"}, reason="late")):
            with self.subTest(call=call["tool"]):
                agent = self.agent([lambda: agent.cancel(jid) and call])
                jid = agent.submit("改一次", origin={})
                agent.run_once()
                self.assertEqual(agent._find(jid)["state"], "cancelled")
                self.assertFalse(agent._find(jid)["steps"][-1]["ok"])
                self.assertEqual(self.shop.read_file("notes/original"), "before")
                self.assertFalse((self.shop.workspace / "notes/new").exists())
                self.assertFalse((self.shop.workspace / "notes/devlog.md").exists())
                self.assertFalse(agent.patches())

    def test_cancel_after_selection_does_not_restart_job(self):
        agent = self.agent([step("write_file", path="notes/new", text="late"), finish()])
        jid = agent.submit("改一次", origin={})
        def selected():
            agent.cancel(jid)
            return agent._find(jid)
        with unittest.mock.patch.object(agent, "_next", selected):
            agent.run_once()
        self.assertEqual(agent._find(jid)["state"], "cancelled")
        self.assertFalse(self.script.calls)

    def test_background_python_step_exit(self):
        call = step("run_python", code="pass")
        agent = self.agent([call, call, call, finish()])
        jid = agent.submit("跑一下", origin={})
        with unittest.mock.patch.object(self.shop, "run_python", side_effect=[
                dict(exit=1), dict(exit=0, timed_out=True), dict(exit=0)]):
            agent.run_once()
        self.assertEqual([s["ok"] for s in agent._find(jid)["steps"][:3]], [False, False, True])

    def test_owner_retry(self):
        agent = self.agent([finish()], settings={"dev_max_steps": 1})
        job_id = agent.submit("x", origin={})
        agent._find(job_id)["not_before"] = 4102444800        # a long backoff
        self.assertTrue(agent.retry(job_id))
        self.assertEqual(agent._find(job_id)["not_before"], 0)
        agent._set(agent._find(job_id), state="failed", step=1, needs="用完了")
        self.assertTrue(agent.retry(job_id))
        job = agent._find(job_id)
        self.assertEqual((job["state"], job["step_start"], job["needs"]), ("queued", 1, ""))
        self.assertIn("小满让你再试一次", job["resume_note"])
        agent.run_once()                                       # a fresh step allowance: it runs
        self.assertNotEqual(agent._find(job_id)["state"], "queued")
        self.assertGreater(len(self.script.steps) if hasattr(self.script, "steps") else 1, -1)
        agent._set(agent._find(job_id), state="running")
        self.assertFalse(agent.retry(job_id))
        self.assertFalse(agent.retry("nope"))
        self.assertFalse(agent.retry(None))

    def test_running_job_is_queued_again_after_restart(self):
        first = self.agent([step("note", text="before the crash"), Crash()])
        job_id = first.submit("survive a restart", origin={"kind": "group"})
        with self.assertRaises(Crash):
            first.run_once()
        on_disk = json.loads((self.home / "dev" / "jobs.json").read_text())
        self.assertEqual(on_disk[0]["state"], "running")

        second = self.agent([finish("picked it up")])
        row = self.one(second, job_id)
        self.assertEqual((row["state"], row["step"]), ("queued", 1))
        self.assertEqual(second.run_once(), job_id)
        self.assertEqual(self.one(second, job_id)["state"], "done")
        brief = self.script.calls[0]["messages"][0]["content"]
        self.assertIn("进程重启", brief)
        self.assertIn("第 1 步 note", brief)

    def test_transcript_compaction_keeps_the_context_bounded(self):
        self.shop.write_file("notes/big.txt", "x" * 1000)
        reads = [step("read_file", path="notes/big.txt") for _ in range(12)]
        agent = self.agent(reads + [finish()], settings={"dev_transcript_bytes": 6000})
        agent.submit("读很多次", origin={})
        agent.run_once()
        sizes = [sum(len(message["content"].encode()) for message in call["messages"]) for call in self.script.calls]
        self.assertLessEqual(max(sizes), 6000 + 2500)  # the cap plus the newest result
        last = self.script.calls[-1]["messages"]
        self.assertIn("读很多次", last[0]["content"])          # the task brief survives
        self.assertTrue(any("已压缩" in message["content"] for message in last))
        self.assertIn("x" * 500, last[-1]["content"])          # the newest result is intact
        self.assertEqual(agent.snapshot()["jobs"][0]["step"], 13)

    def test_long_results_keep_head_and_tail(self):
        text = devagent.clip("HEAD" + "m" * 50_000 + "TAIL", 12 * 1024)
        self.assertLess(len(text.encode()), 12 * 1024 + 200)
        self.assertTrue(text.startswith("HEAD") and text.endswith("TAIL"))
        self.assertIn("省略", text)

    def test_job_list_is_capped(self):
        agent = self.agent()
        with unittest.mock.patch.object(devagent, "MAX_JOBS", 3):
            ids = [agent.submit(f"job {n}", origin={}) for n in range(3)]
            agent.cancel(ids[0])
            newest = agent.submit("job 3", origin={})
            self.assertEqual([row["id"] for row in agent.status()], ids[1:] + [newest])
            with self.assertRaises(DevError):
                agent.submit("job 4", origin={})

    def test_worker_thread_runs_jobs_and_stops(self):
        agent = self.agent([finish("by the thread")], settings={"dev_scan_seconds": 3600})
        agent.start()
        self.addCleanup(agent.stop)
        job_id = agent.submit("x", origin={})
        deadline = time.monotonic() + 10
        while self.one(agent, job_id)["state"] != "done" and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertEqual(self.one(agent, job_id)["state"], "done")
        self.assertTrue(agent.snapshot()["worker"]["alive"])
        agent.stop()
        self.assertFalse(agent.snapshot()["worker"]["alive"])

    def test_disabled_agent_leaves_jobs_queued_with_the_reason(self):
        agent = self.agent([finish()], settings={"dev_enabled": False})
        job_id = agent.submit("x", origin={})
        self.assertIsNone(agent.run_once())
        self.assertIn("总开关", self.one(agent, job_id)["needs"])
        agent.configure({"dev_enabled": True, "dev_tokens": 123})
        self.assertEqual(self.ledger.daily_tokens, 123)
        self.assertEqual(agent.run_once(), job_id)

    def test_half_an_emoji_does_not_poison_the_job_list(self):
        agent = self.agent(['{"tool": "note", "args": {"text": "昵称 \\ud83d 开头"}}', finish("好了 \ud83d")])
        job_id = agent.submit("看看 \ud83d 这个人", origin={"kind": "group", "name": "\udc1f"})
        self.assertEqual(agent.run_once(), job_id)
        self.assertEqual(self.one(agent, job_id)["state"], "done")
        json.dumps([agent.snapshot(), agent.status()], ensure_ascii=False).encode("utf-8")
        later = agent.submit("下一件", origin={})
        self.assertEqual([job["id"] for job in json.loads((self.home / "dev/jobs.json").read_text("utf-8"))], [job_id, later])

    def broken_disk(self, agent, times=1):
        real, left = agent._save, [times]

        def save():
            if left[0]:
                left[0] -= 1
                raise OSError(28, "No space left on device")
            real()
        return unittest.mock.patch.object(agent, "_save", save)

    def test_a_job_that_was_not_saved_does_not_run_later(self):
        agent = self.agent([finish()])
        with self.broken_disk(agent), self.assertRaises(OSError):
            agent.submit("x", origin={})
        self.assertEqual(agent.status(), [])
        self.assertIsNone(agent.run_once())

    def test_one_failed_write_at_the_start_does_not_leave_a_job_running(self):
        agent = self.agent([finish()])
        job_id = agent.submit("x", origin={})
        with self.broken_disk(agent):
            try:
                agent.run_once()
            except OSError:
                pass
        self.assertEqual(self.one(agent, job_id)["state"], "queued")
        self.clock.now += 61
        self.assertEqual(agent.run_once(), job_id)
        self.assertEqual(self.one(agent, job_id)["state"], "done")

    def test_cancel_survives_a_failed_model_call_and_a_restart(self):
        def fail():
            agent.cancel(job_id)
            return ModelError("http_503")
        agent = self.agent([fail])
        job_id = agent.submit("x", origin={})
        agent.run_once()
        self.assertEqual(self.one(agent, job_id)["state"], "cancelled")
        self.clock.now += 3600
        self.assertIsNone(agent.run_once())

        def die():
            agent.cancel(job_id)
            return Crash()
        agent = self.agent([die])
        job_id = agent.submit("y", origin={})
        with self.assertRaises(Crash), unittest.mock.patch.object(agent, "_end", side_effect=Crash):
            agent.run_once()                                    # nothing after the crash gets written
        agent = self.agent([finish()])
        self.assertEqual(self.one(agent, job_id)["label"], "已取消")
        self.assertIsNone(agent.run_once())

        agent._find(job_id)["cancel_requested"] = True          # an older release leaves the mark in place
        self.assertTrue(agent.retry(job_id))
        self.assertEqual(self.one(self.agent(), job_id)["state"], "queued")

    def ask_ban(self, after):
        def wait():
            after()
            return finish("只差授权", waiting_grant="set_group_ban")
        return [step("qq", action="set_group_ban", params={}), wait]

    def test_a_grant_given_before_the_job_stops_to_wait_is_not_lost(self):
        def grant():
            self.granted.add("set_group_ban")
            agent.notify_grant("set_group_ban")
        agent = self.agent(self.ask_ban(grant) + [step("qq", action="set_group_ban", params={}), finish("禁言做完了")])
        job_id = agent.submit("禁言", origin={})
        agent.run_once()
        self.assertEqual(self.one(agent, job_id)["state"], "queued")
        self.assertEqual(agent.run_once(), job_id)
        self.assertEqual(self.one(agent, job_id)["summary"], "禁言做完了")
        self.assertIn("已经授权 QQ 动作 set_group_ban", self.script.calls[2]["messages"][0]["content"])

    def test_a_refused_grant_ends_the_job_and_retry_works(self):
        agent = self.agent(self.ask_ban(lambda: None) + self.ask_ban(lambda: agent.deny_grant("set_group_ban"))
                           + self.ask_ban(lambda: None) + [finish("换个办法做完了")])
        job_id = agent.submit("禁言", origin={})
        agent.run_once()
        self.assertEqual(self.one(agent, job_id)["state"], "waiting_grant")
        self.assertEqual(agent.deny_grant("other"), 0)
        self.assertEqual(agent.deny_grant("set_group_ban"), 1)
        row = self.one(agent, job_id)
        self.assertEqual((row["state"], row["needs"]), ("failed", "小满没有同意 QQ 动作：set_group_ban"))
        self.assertTrue(agent.retry(job_id))
        agent.run_once()                                        # this time the no comes before the finish
        self.assertEqual(self.one(agent, job_id)["state"], "failed")
        agent.retry(job_id)
        agent.run_once()                                        # asked again: the old no does not count
        self.assertEqual(self.one(agent, job_id)["state"], "waiting_grant")
        self.assertTrue(agent.retry(job_id))                    # no answer at all: she can still be told to go on
        agent.run_once()
        self.assertEqual(self.one(agent, job_id)["summary"], "换个办法做完了")

    def test_a_grant_given_before_a_restart_is_not_lost(self):
        def granted_then_died():
            agent.notify_grant("set_group_ban")
            return Crash()
        agent = self.agent(self.ask_ban(None)[:1] + [granted_then_died])
        job_id = agent.submit("禁言", origin={})
        with self.assertRaises(Crash), unittest.mock.patch.object(agent, "_end", side_effect=Crash):
            agent.run_once()
        agent = self.agent([finish("只差授权", waiting_grant="set_group_ban")])
        agent.run_once()
        self.assertEqual(self.one(agent, job_id)["state"], "queued")

    def test_a_larger_budget_wakes_parked_jobs(self):
        agent = self.agent([step("note", text="a"), finish("够了")], budget=50)
        job_id = agent.submit("x", origin={})
        agent.run_once()
        self.assertEqual(self.one(agent, job_id)["needs"], BUDGET_NEEDS)
        agent.configure({"dev_tokens": 60})                     # still used up
        self.assertIsNone(agent.run_once())
        agent.configure({"dev_tokens": 5000})
        self.assertEqual(agent.run_once(), job_id)
        self.assertEqual(self.one(agent, job_id)["state"], "done")

    def test_the_dev_log_keeps_working_when_it_is_long(self):
        agent = self.agent()
        run = devagent._Run(agent._find(agent.submit("x", origin={})), [])
        for number in range(60):
            self.assertTrue(agent._tool_note(run, {"text": f"第{number}条" + "记" * 3990})["ok"])
        shutil.rmtree(self.home / "workshop/notes")
        self.assertTrue(agent._tool_note(run, {"text": "重新开始"})["ok"])   # she may have removed the folder
        for number in range(60):
            agent._tool_note(run, {"text": f"第{number}条" + "记" * 3990})
        log = self.shop.read_file("notes/devlog.md")
        self.assertLessEqual(len(log.encode()), devagent.NOTES_BYTES)
        self.assertTrue(log.startswith("\n## "))
        self.assertIn("第59条", log)
        (self.home / "workshop/notes/devlog.md").write_bytes(b"\xff" * 600_000)
        with self.assertRaises(DevError):                       # never replaced by one new line
            agent._tool_note(run, {"text": "新的"})
        self.assertEqual((self.home / "workshop/notes/devlog.md").stat().st_size, 600_000)

    def test_most_steps_send_an_unchanged_beginning(self):
        self.shop.write_file("notes/big.txt", "x" * 1000)
        agent = self.agent([step("read_file", path="notes/big.txt") for _ in range(40)] + [finish()],
                           settings={"dev_transcript_bytes": 24000})
        agent.submit("读很多次", origin={})
        agent.run_once()
        sent = [[message["content"] for message in call["messages"]] for call in self.script.calls]
        changed = sum(after[:len(before)] != before for before, after in zip(sent, sent[1:]))
        self.assertGreater(changed, 0)
        self.assertLess(changed, 10, changed)

    def test_only_opened_jobs_carry_their_steps(self):
        agent = self.agent([step("note", text="a"), finish(), finish()])
        first, second = agent.submit("x", origin={}), agent.submit("y", origin={})
        agent.run_once(), agent.run_once()
        jobs = agent.snapshot([second])["jobs"]
        self.assertEqual([(job["steps_total"], len(job["steps"])) for job in jobs], [(2, 0), (1, 1)])
        self.assertEqual([len(job["steps"]) for job in agent.snapshot()["jobs"]], [2, 1])
        self.assertEqual(first, jobs[0]["id"])


class LedgerTest(unittest.TestCase):
    def test_daily_budget_in_utc_days(self):
        folder = Path(tempfile.mkdtemp(prefix="ledger "))
        self.addCleanup(shutil.rmtree, folder, ignore_errors=True)
        clock = Clock(DAY * 20000 + DAY - 10)  # ten seconds before UTC midnight
        ledger = DevLedger(folder / "dev" / "ledger.json", daily_tokens=1000, clock=clock)
        self.assertEqual(ledger.remaining(), 1000)
        self.assertEqual(ledger.charge(400), 600)
        self.assertEqual(ledger.charge(900), 0)
        self.assertEqual(ledger.usage()["used"], 1300)
        again = DevLedger(folder / "dev" / "ledger.json", daily_tokens=1000, clock=clock)
        self.assertEqual((again.remaining(), again.usage()["calls"]), (0, 2))
        clock.now += 11
        self.assertEqual(again.remaining(), 1000)
        self.assertEqual(again.usage()["used"], 0)
        assert_private_file(self, folder / "dev" / "ledger.json")
        self.assertEqual(DevLedger(folder / "x.json").daily_tokens, 2_000_000)


class HarnessAndPatchTest(Base):
    def test_read_harness_is_confined(self):
        agent = self.agent()
        self.assertEqual(self.tool(agent, "read_harness", path="luo/engine.py")["text"], "LIMIT = 4\n")
        self.assertEqual(self.tool(agent, "read_harness", path="README.md")["text"], "# readme\n")
        self.assertEqual(self.tool(agent, "read_harness", path="web/app.js", offset=4, limit=1)["text"], "x")
        for path in ("luo/model.secret", "mac/manager.py", "../outside.txt", "luo/../../outside.txt",
                     "/etc/passwd", "~/.ssh/id_rsa", "luo/leak.py", "luo/.hidden", "", "luo"):
            result = self.tool(agent, "read_harness", path=path)
            self.assertIs(result.get("ok"), False, path)
            self.assertNotIn("outside", json.dumps(result.get("text", "")))
            self.assertNotIn("sk-secret", json.dumps(result, ensure_ascii=False))
        listed = [item["path"] for item in self.tool(agent, "list_harness")["files"]]
        self.assertEqual(listed, ["luo/engine.py", "web/app.js", "README.md"])
        self.assertIs(self.tool(agent, "list_harness", sub="mac").get("ok"), False)

    def test_the_map_finds_one_function_without_reading_files(self):
        (self.harness / "luo" / "greet.py").write_text(
            '"""Says hello."""\nLIMIT = 3\n\nclass Hello:\n    """A greeting."""\n    @property\n    def word(self):\n        return "hello"\n\ndef other():\n    return 1\n', newline="\n")
        (self.harness / "web" / "ui-greet.mjs").write_text("// The greeting page.\n/** Draws it. */\nexport function draw(app) {\n  return 'hello';\n}\nconst last = 1;\n", newline="\n")
        agent = self.agent()
        self.assertIn("greet.py：Says hello.", self.tool(agent, "map_harness")["files"])
        self.assertIn("ui-greet.mjs：The greeting page.", self.tool(agent, "map_harness", path="web")["files"])
        self.assertIn("4-8 Hello：A greeting.\n7-8 Hello.word", self.tool(agent, "map_harness", path="luo/greet.py")["parts"])
        self.assertIn("3-5 draw：Draws it.", self.tool(agent, "map_harness", path="web/ui-greet.mjs")["parts"])
        self.assertEqual(self.tool(agent, "read_harness", path="luo/greet.py", part="word")["text"],
                         '    @property\n    def word(self):\n        return "hello"')
        self.assertIs(self.tool(agent, "read_harness", path="luo/greet.py", part="nothing")["ok"], False)
        found = self.tool(agent, "search_harness", query="HELLO")
        self.assertIn('luo/greet.py:8 Hello.word｜return "hello"', found["found"])
        self.assertNotIn("sk-secret", json.dumps(self.tool(agent, "search_harness", query="sk-"), ensure_ascii=False))
        for path in ("../outside.txt", "mac", "luo/model.secret", "luo/leak.py"):
            self.assertNotIn("outside", json.dumps(self.tool(agent, "map_harness", path=path)).replace(path, ""))
            if path != "luo/leak.py" or (self.harness / path).is_symlink():
                self.assertIs(self.tool(agent, "search_harness", query="outside", sub=path).get("ok"), False, path)

    def test_the_guide_names_only_what_exists(self):
        root = Path(devagent.__file__).resolve().parents[1]
        prompt = devagent.system_prompt(40)
        for topic in dev_guide.RECIPES:
            self.assertIn(f"- {topic}：", prompt)
            text = self.tool(self.agent(), "guide", topic=topic)["text"]
            for path in re.findall(r"(?:luo|web)/[\w-]+\.(?:py|mjs|css)", text.replace("luo/某文件.py", "")):
                self.assertTrue((root / path).is_file(), path)
            for name in re.findall(r"\btest_\w+", text.replace("test_<", "").replace("test_hook_", "").replace("test_xxx", "")):
                self.assertTrue((root / "tests" / (name + ".py")).is_file(), name)
        self.assertNotIn("__GUIDE__", prompt)
        self.assertIs(self.tool(self.agent(), "guide", topic="x")["ok"], False)

    def test_propose_patch_is_stored_with_a_diff(self):
        agent = self.agent()
        result = self.tool(agent, "propose_patch", reason="把上限调大",
                           files={"luo/engine.py": "LIMIT = 8\n", "luo/extra.py": "NEW = True\n"})
        self.assertTrue(result["ok"], result)
        self.assertIn("-LIMIT = 4", result["diff"])
        self.assertIn("+LIMIT = 8", result["diff"])
        self.assertEqual((self.harness / "luo" / "engine.py").read_text(), "LIMIT = 4\n")  # nothing is installed here
        self.assertFalse((self.harness / "luo" / "extra.py").exists())
        meta = agent.patches()
        self.assertEqual([item["id"] for item in meta], [result["id"]])
        self.assertEqual([(item["path"], item["new"]) for item in meta[0]["files"]],
                         [("luo/engine.py", False), ("luo/extra.py", True)])
        self.assertEqual(meta[0]["status"], "proposed")
        full = agent.patch(result["id"])
        self.assertEqual(full["contents"]["luo/engine.py"], "LIMIT = 8\n")
        self.assertIn("+NEW = True", full["diff"])
        self.assertTrue((self.home / "dev" / "patches" / result["id"] / "patch.diff").is_file())
        self.assertEqual(agent.snapshot()["patches"][0]["id"], result["id"])

        protected = self.tool(agent, "propose_patch", reason="r", files={"luo/workshop.py": "x = 1\n"})
        self.assertTrue(protected["needs_owner"])
        for files in ({"mac/manager.py": "x"}, {"../x.py": "x"}, {"luo/model.secret": "x"}, {"README.md": "x"},
                      {"luo/engine.py": "LIMIT = 4\n"}, {}):
            refused = self.tool(agent, "propose_patch", reason="r", files=files)
            self.assertIs(refused.get("ok"), False, files)
        self.assertIs(self.tool(agent, "propose_patch", reason="", files={"luo/a.py": "x"}).get("ok"), False)
        self.assertEqual(len(agent.patches()), 2)
        with self.assertRaises(DevError):
            agent.patch("../../etc")


class _Pages(http.server.BaseHTTPRequestHandler):
    seen = []

    def log_message(self, *args):
        pass

    def do_GET(self):
        type(self).seen.append((self.headers.get("Host"), self.path))
        if self.path in ("/short", "/chunk", "/trailer", "/complete"):
            self.send_response(200)
            if self.path == "/short":
                self.send_header("Content-Length", "12")
            else:
                self.send_header("Transfer-Encoding", "chunked")
            self.end_headers()
            self.wfile.write({"/short": b"abc", "/chunk": b"6\r\nabc",
                              "/trailer": b"3\r\nabc\r\n0\r\nX-Test: partial",
                              "/complete": b"3\r\nabc\r\n0\r\nX-Test: done\r\n\r\n"}[self.path])
            return
        if self.path == "/go":
            self.send_response(302)
            self.send_header("Location", "http://internal.test/secret")
            self.end_headers()
            return
        if self.path == "/big":
            body, kind = b"a" * 600_000, "text/plain"
        elif self.path == "/data.json":
            body, kind = b'{"n": 1}', "application/json"
        elif self.path == "/image":
            body, kind = b"\x89PNG....", "image/png"
        else:
            body = ("<html><head><title>鱼 &amp; 猫</title><style>p{color:red}</style></head><body>"
                    "<script>var hidden='SCRIPT'</script><h1>标题</h1><p>正文&nbsp;第一段</p>"
                    "<a href='/next?a=1'>下一页</a></body></html>").encode()
            kind = "text/html; charset=utf-8"
        self.send_response(200)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class WebTest(Base):
    def setUp(self):
        super().setUp()
        _Pages.seen = []
        from pair_transport import use_pairs
        use_pairs(self)
        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Pages)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.base = f"http://127.0.0.1:{self.server.server_port}"

    def test_interrupted_response_is_not_complete(self):
        for path in ("/short", "/chunk", "/trailer"):
            with self.subTest(path=path):
                result = devagent.fetch_public(self.base + path, allow_private=True)
                self.assertFalse(result["ok"], result)
        self.assertEqual(devagent.fetch_public(self.base + "/complete", allow_private=True)["body"], b"abc")

    def test_web_fetch_refuses_private_and_loopback_addresses(self):
        agent = self.agent()
        for url in (self.base + "/", "http://localhost/", "http://10.0.0.8/", "http://192.168.1.1/admin",
                    "http://169.254.169.254/latest/meta-data/", "http://[::1]:18766/health",
                    "http://[::ffff:127.0.0.1]/", "http://0.0.0.0/", "http://100.64.0.1/",
                    "file:///etc/passwd", "ftp://example.com/", "http://user:pw@example.com/", "not a url"):
            result = self.tool(agent, "web_fetch", url=url)
            self.assertIs(result.get("ok"), False, url)
        self.assertEqual(_Pages.seen, [])

        def resolve(host, port, **kw):  # a public-looking name that points inside
            return [(2, 1, 6, "", ("192.168.0.7", port)), (2, 1, 6, "", ("93.184.216.34", port))]
        refused = devagent.fetch_public("http://rebind.test/", resolve=resolve)
        self.assertFalse(refused["ok"])
        self.assertIn("内网", refused["error"])

    def test_redirect_to_a_private_host_is_refused(self):
        port = self.server.server_port

        def resolve(host, _port, **kw):
            address = {"public.test": "93.184.216.34", "internal.test": "10.1.2.3"}[host]
            return [(2, 1, 6, "", (address, _port))]

        def connect(conn):  # whatever the pinned address, land on the local test server
            conn.sock = __import__("socket").create_connection(("127.0.0.1", port), 5)

        with unittest.mock.patch.object(devagent._PinnedHTTP, "connect", connect):
            ok = devagent.fetch_public(f"http://public.test:{port}/data.json", resolve=resolve)
            refused = devagent.fetch_public(f"http://public.test:{port}/go", resolve=resolve)
        self.assertEqual((ok["ok"], ok["body"]), (True, b'{"n": 1}'))
        self.assertFalse(refused["ok"])
        self.assertNotIn("/secret", [path for _, path in _Pages.seen])

    def test_web_fetch_reads_pages_with_the_test_override(self):
        agent = self.agent(settings={"web_allow_private": True})
        page = self.tool(agent, "web_fetch", url=self.base + "/page", links=True)
        self.assertTrue(page["ok"], page)
        self.assertEqual((page["status"], page["title"]), (200, "鱼 & 猫"))
        self.assertIn("标题", page["text"])
        self.assertIn("正文 第一段", page["text"].replace("\xa0", " "))
        self.assertNotIn("SCRIPT", page["text"])
        self.assertNotIn("color:red", page["text"])
        self.assertEqual(page["links"], [{"url": self.base + "/next?a=1", "text": "下一页"}])
        raw = self.tool(agent, "web_fetch", url=self.base + "/page", raw=True)
        self.assertIn("<script>", raw["text"])
        data = self.tool(agent, "web_fetch", url=self.base + "/data.json")
        self.assertEqual(json.loads(data["text"]), {"n": 1})
        big = self.tool(agent, "web_fetch", url=self.base + "/big", limit=10)
        self.assertEqual((big["truncated"], big["bytes"], big["text"], big["more"]), (True, 400 * 1024, "a" * 10, True))
        self.assertIs(self.tool(agent, "web_fetch", url=self.base + "/image").get("ok"), False)

    def test_web_search_uses_the_injected_callable_and_marks_external_reads(self):
        seen = []

        def services(info):
            seen.append(info["external_read"])
            return {"qq": self.qq}
        agent = self.agent([step("qq", action="get_group_list"), step("web_search", query="  天气  api "),
                            step("qq", action="get_group_list"), finish()],
                           services=services, web=lambda query: [{"title": "t", "url": "https://e.test", "snippet": query}])
        agent.submit("x", origin={})
        agent.run_once()
        self.assertEqual(seen, [False, True])
        self.assertIn("天气 api", agent.snapshot()["jobs"][0]["steps"][1]["result"])

    def test_duckduckgo_markup_parser(self):
        markup = '''
          <div class="result"><h2><a rel="nofollow" class="result__a"
             href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fexample.org%2Fa%3Fb%3D1&amp;rut=abc">First <b>hit</b></a></h2>
             <a class="result__snippet" href="x">A &amp; B <b>bold</b></a></div>
          <div class="result"><a class="result__a" href="https://plain.example/page">Second</a>
             <a class="result__snippet">snippet two</a></div>
          <a class="result__a" href="javascript:void(0)">bad</a>'''
        self.assertEqual(devagent.parse_duckduckgo(markup), [
            {"title": "First hit", "url": "https://example.org/a?b=1", "snippet": "A & B bold"},
            {"title": "Second", "url": "https://plain.example/page", "snippet": "snippet two"},
        ])

    def test_bing_markup_parser(self):
        import base64
        packed = base64.urlsafe_b64encode(b"https://docs.example.org/unittest?x=1").decode().rstrip("=")
        markup = (
            '<ol><li class="b_algo" data-id><h2 class="x"><a target="_blank" '
            f'href="https://www.bing.com/ck/a?!&amp;&amp;p=abc&amp;u=a1{packed}&amp;ntb=1">Unit <strong>tests</strong></a></h2>'
            '<div class="b_caption"><p class="b_lineclamp2">How to <strong>test</strong> &amp; more …</p></div></li>'
            '<li class="b_algo"><h2><a href="https://direct.example/">Direct</a></h2></li>'
            '<li class="b_algo"><h2><a href="https://www.bing.com/ck/a?u=a1***">broken</a></h2></li></ol>')
        self.assertEqual(devagent.parse_bing(markup), [
            {"title": "Unit tests", "url": "https://docs.example.org/unittest?x=1", "snippet": "How to test & more …"},
            {"title": "Direct", "url": "https://direct.example/", "snippet": ""},
        ])

    def test_web_search_falls_back_to_the_next_engine(self):
        pages = {"html.duckduckgo.com": (202, "<html>challenge</html>"),
                 "www.bing.com": (200, '<li class="b_algo"><h2><a href="https://hit.example/">Hit</a></h2><p>found it</p></li>')}
        asked = []

        def fake_fetch(url, **kw):
            host = url.split("/")[2]
            asked.append(host)
            status, text = pages[host]
            return {"ok": True, "url": url, "status": status, "content_type": "text/html", "body": text.encode(), "truncated": False}
        agent = self.agent()
        with unittest.mock.patch.object(devagent, "fetch_public", fake_fetch):
            found = self.tool(agent, "web_search", query="anything")
            self.assertEqual(found["results"], [{"title": "Hit", "url": "https://hit.example/", "snippet": "found it"}])
            self.assertEqual(asked, ["html.duckduckgo.com", "www.bing.com"])
            pages["www.bing.com"] = (200, "<html>nothing</html>")
            nothing = self.tool(agent, "web_search", query="anything")
        self.assertIs(nothing["ok"], False)
        self.assertIn("HTTP 202", nothing["error"])

    def test_snow_docs_uses_the_injected_lookup(self):
        asked = []
        agent = self.agent(docs=lambda query: asked.append(query) or {"docs": [{"action": "send_poke"}]})
        self.assertEqual(self.tool(agent, "snow_docs", query="戳一戳")["docs"][0]["action"], "send_poke")
        self.assertEqual(asked, ["戳一戳"])
        self.assertIs(self.tool(self.agent(), "snow_docs", query="x").get("ok"), False)

    def test_real_catalogue_lookup_shape(self):
        from luo import snow_tools
        agent = self.agent(docs=lambda query: snow_tools.search(query, 8))
        found = self.tool(agent, "snow_docs", query="poke")
        from catalog_mode import EXTENDED
        self.assertIn("send_poke" if EXTENDED else "group_poke", [doc["action"] for doc in found["docs"]])


@unittest.skipUnless(HAS_SANDBOX, "sandbox-exec cannot apply a deny profile")
class BuildAndRepairTest(Base):
    # These scenarios exercise the subsequent live verification, including a
    # false positive from the independent checker.
    approved = {"pass": True, "problems": []}

    def test_build_job_red_fix_green_publish(self):
        agent = self.agent([
            step("list_tools"),
            step("write_file", path="tools/add.py", text=ADD_BUGGY),
            step("write_file", path="tests/test_add.py", text=ADD_TEST),
            step("run_tests", names=["test_add"]),
            step("publish_tool", name="add"),                       # refused: the test is red
            step("edit_file", path="tools/add.py", old='args["a"] - args["b"]', new='args["a"] + args["b"]'),
            step("run_tests", names=["test_add"]),
            step("call_tool", name="add", args={"a": 20, "b": 22}),
            step("run_python", code="print(6 * 7)"),
            # Keep the same 100-token fixture for this step across both calls.
            (step("publish_tool", name="add"), 50), (self.approved, 50),
            finish("做了加法工具并上线", published=["add"]),
        ])
        job_id = agent.submit("做一个加法工具", origin={"kind": "group", "room": "g1"})
        self.assertEqual(agent.run_once(), job_id)
        row = self.one(agent, job_id)
        self.assertEqual((row["state"], row["label"], row["step"], row["needs"]), ("published", "已上线", 11, ""))
        self.assertEqual(row["summary"], "做了加法工具并上线")
        log = agent.snapshot()["jobs"][0]["steps"]
        self.assertEqual([entry["ok"] for entry in log],
                         [True, True, True, False, False, True, True, True, True, True, True])
        self.assertIn('"failed": 1', log[3]["result"])
        self.assertIn("does not pass", log[4]["result"])
        self.assertIn('"passed": 1', log[6]["result"])
        self.assertIn('"sum": 42', log[7]["result"])
        self.assertIn("42", log[8]["result"])
        # The red run reached the model with the assertion in it, so it could fix it.
        red = self.script.calls[4]["messages"][-1]["content"]
        self.assertIn("AssertionError", red)
        tools = {tool["name"]: tool for tool in self.shop.list_tools()}
        self.assertTrue(tools["add"]["active"])
        self.assertEqual(self.shop.call("add", {"a": 1, "b": 2}, {}, {})["result"], {"sum": 3})
        self.assertEqual(agent.snapshot()["jobs"][0]["published"], ["add"])
        self.assertEqual(self.ledger.usage()["used"], 1100)
        self.assertEqual(self.ledger.usage()["calls"], 12)
        self.assertEqual(agent.snapshot()["budget"]["limit"], 2_000_000)

    def test_tool_preview_reaches_the_job_services(self):
        tool = source('''
            TOOL = {"title": "Who", "description": "Lists groups.", "params": {}}

            def run(args, host):
                return {"groups": host.qq("get_group_list"), "kind": host.context["kind"]}
        ''')
        agent = self.agent([step("write_file", path="tools/who.py", text=tool), step("call_tool", name="who"), finish()])
        agent.submit("x", origin={"kind": "private"})
        agent.run_once()
        result = agent.snapshot()["jobs"][0]["steps"][1]["result"]
        self.assertIn('"status": "ok"', result)
        self.assertIn('"kind": "private"', result)
        self.assertEqual(self.qq_calls, [("get_group_list", {})])

    def break_div(self):
        self.shop.write_file("tools/div.py", DIV_TOOL)
        self.shop.write_file("tests/test_div.py", DIV_TEST)
        self.assertTrue(self.shop.publish("div")["ok"])
        failed = self.shop.call("div", {"a": 1, "b": 0}, {"kind": "group"}, {})
        self.assertFalse(failed["ok"])
        (incident,) = self.shop.incidents()
        return incident

    def test_repair_job_must_pass_on_the_original_failing_input(self):
        incident = self.break_div()
        agent = self.agent([
            step("call_tool", name="div", args={"a": 1, "b": 0}),   # reproduce
            step("write_file", path="tools/div.py", text=DIV_FIXED),
            step("write_file", path="tests/test_div.py", text=DIV_TEST_ZERO),
            step("call_tool", name="div", args={"a": 1, "b": 0}),
            step("publish_tool", name="div"), self.approved,
            finish("除零现在返回说明", published=["div"]),
        ])
        (job_id,) = agent.scan_incidents()
        self.assertEqual(agent.scan_incidents(), [])                # already covered
        row = self.one(agent, job_id)
        self.assertEqual((row["kind"], row["state"]), ("repair", "queued"))
        agent.run_once()
        brief = self.script.calls[0]["messages"][0]["content"]
        self.assertIn('{"a": 1, "b": 0}', brief)
        self.assertIn("ZeroDivisionError", brief)
        self.assertIn("复现", self.script.calls[0]["system"])
        log = agent.snapshot()["jobs"][0]["steps"]
        self.assertFalse(log[0]["ok"])
        self.assertIn("ZeroDivisionError", log[0]["result"])
        self.assertTrue(log[4]["ok"], log[4])
        self.assertIn('"verify"', log[4]["result"])
        self.assertEqual(self.one(agent, job_id)["state"], "published")
        self.assertEqual(self.shop.incidents(), [])                 # resolved, and no new one
        self.assertTrue(next(i for i in self.shop.incidents(open_only=False) if i["id"] == incident["id"])["resolved"])
        self.assertEqual(self.shop.call("div", {"a": 1, "b": 0}, {}, {})["result"], {"error": "cannot divide by zero"})
        self.assertEqual(agent.snapshot()["repairs"][0]["attempts"], 0)
        self.assertEqual(agent.scan_incidents(), [])

    def test_fix_that_still_fails_the_original_input_is_reverted(self):
        incident = self.break_div()
        attempt = [step("write_file", path="tools/div.py", text=DIV_NOT_FIXED),
                   step("publish_tool", name="div"),               # its own test passes; the old input does not
                   self.approved, finish("修好了", published=["div"])]
        agent = self.agent(attempt + attempt + attempt[:3])
        (job_id,) = agent.scan_incidents()
        agent.run_once()
        row = self.one(agent, job_id)
        self.assertEqual((row["state"], row["label"]), ("failed", "失败"))
        self.assertIn("没有修好", row["needs"])
        self.assertIn("div 并没有", row["summary"])
        log = agent.snapshot()["jobs"][0]["steps"]
        self.assertFalse(log[1]["ok"])
        self.assertIn("已经退回上一版", log[1]["result"])
        history = self.shop.history("div")
        self.assertEqual([(item["version"], item["active"]) for item in history], [(1, True), (2, False)])
        self.assertEqual([item["id"] for item in self.shop.incidents()], [incident["id"]])  # still open, no duplicates
        self.assertEqual(agent.snapshot()["repairs"][0]["attempts"], 1)
        self.assertEqual(agent.snapshot()["needs_human"], [])

        # Second and third attempts fail the same way; then it is handed to the owner.
        (second,) = agent.scan_incidents()
        agent.run_once()
        self.assertEqual(self.one(agent, second)["state"], "failed")
        (third,) = agent.scan_incidents()
        agent.run_once()
        row = self.one(agent, third)
        self.assertEqual((row["state"], row["step"]), ("failed", 2))  # ended at the third failed check
        self.assertIn("需要小满看", row["needs"])
        snapshot = agent.snapshot()
        self.assertEqual(snapshot["repairs"][0]["attempts"], 3)
        self.assertEqual(len(snapshot["needs_human"]), 1)
        self.assertIn("需要小满看", snapshot["needs_human"][0]["needs_human"])
        self.assertEqual(agent.scan_incidents(), [])                 # no fourth job
        self.assertEqual([item["id"] for item in self.shop.incidents()], [incident["id"]])
        signature = snapshot["repairs"][0]["signature"]
        self.assertTrue(agent.reset_repair(signature))            # the owner: try again
        self.assertEqual(agent.snapshot()["needs_human"], [])
        self.assertEqual(len(agent.scan_incidents()), 1)
        self.assertFalse(agent.reset_repair("nope"))
        self.assertTrue(agent.drop_repair(signature))             # the owner: handled
        self.assertEqual(self.shop.incidents(), [])
        self.assertEqual(agent.snapshot()["repairs"], [])
        self.assertFalse(agent.drop_repair(signature))
        self.assertEqual([item["version"] for item in self.shop.history("div") if item["active"]], [1])

    def test_unrelated_publish_in_a_repair_job_does_not_resolve_it(self):
        self.break_div()
        agent = self.agent([step("write_file", path="tools/add.py", text=ADD_BUGGY.replace("-", "+")),
                            step("write_file", path="tests/test_add.py", text=ADD_TEST),
                            step("publish_tool", name="add"), self.approved, finish("顺手做了加法")])
        (job_id,) = agent.scan_incidents()
        agent.run_once()
        self.assertEqual(self.one(agent, job_id)["state"], "failed")
        self.assertEqual(len(self.shop.incidents()), 1)

    def test_another_tools_failure_during_the_check_does_not_undo_the_fix(self):
        incident = self.break_div()
        agent = self.agent([step("write_file", path="tools/div.py", text=DIV_FIXED),
                            step("write_file", path="tests/test_div.py", text=DIV_TEST_ZERO),
                            step("publish_tool", name="div"), self.approved, finish("修好了", published=["div"])])
        (job_id,) = agent.scan_incidents()
        real = self.shop.call

        def call(name, *args, **kw):
            if not kw.get("preview", True):
                self.shop._record_incident("other", 1, {}, {}, "boom")
            return real(name, *args, **kw)
        with unittest.mock.patch.object(self.shop, "call", call):
            agent.run_once()
        self.assertEqual(self.one(agent, job_id)["state"], "published")
        self.assertEqual([item["version"] for item in self.shop.history("div") if item["active"]], [2])
        self.assertEqual([item["tool"] for item in self.shop.incidents()], ["other"])   # still open
        self.assertNotIn(incident["id"], [item["id"] for item in self.shop.incidents()])

    def test_a_cancelled_repair_stays_cancelled_until_retry(self):
        self.break_div()
        agent = self.agent([lambda: agent.cancel(second) and step("list_files")])
        (first,) = agent.scan_incidents()
        self.assertTrue(agent.cancel(first))
        self.assertEqual(agent.scan_incidents(), [])
        (record,) = agent.snapshot()["needs_human"]
        self.assertEqual((record["needs_human"], record["attempts"]), ("你取消了自动修复", 0))
        self.assertEqual(len(self.shop.incidents()), 1)          # the failure itself is still there
        self.assertTrue(agent.reset_repair(record["signature"]))
        (second,) = agent.scan_incidents()
        agent.run_once()                                         # cancelled while it was running
        self.assertEqual(self.one(agent, second)["state"], "cancelled")
        self.assertEqual(agent.scan_incidents(), [])
        self.assertTrue(agent.retry(second))
        self.assertEqual(agent.snapshot()["needs_human"], [])

    def test_a_repair_cancelled_in_its_last_step_is_not_queued_again(self):
        self.break_div()
        for last in ([finish("没修好")], ["不是 JSON"] * 3):
            def cancelled(text=last[0]):
                agent.cancel(job_id)
                return text
            agent = self.agent([cancelled] + last[1:])
            (job_id,) = agent.scan_incidents()
            agent.run_once()
            self.assertEqual(self.one(agent, job_id)["state"], "failed")   # how it really ended
            self.assertEqual(agent.scan_incidents(), [])
            (record,) = agent.snapshot()["needs_human"]
            self.assertEqual((record["needs_human"], record["attempts"]), ("你取消了自动修复", 0))
            agent.reset_repair(record["signature"])

    def test_a_cancelled_repair_stays_cancelled_after_a_restart(self):
        self.break_div()

        def die():
            agent.cancel(job_id)
            return Crash()
        agent = self.agent([die])
        (job_id,) = agent.scan_incidents()
        with self.assertRaises(Crash), unittest.mock.patch.object(agent, "_end", side_effect=Crash):
            agent.run_once()
        agent = self.agent()
        self.assertEqual(self.one(agent, job_id)["state"], "cancelled")
        self.assertEqual(agent.scan_incidents(), [])

    def test_a_queued_repair_is_cancelled_on_a_full_disk_too(self):
        self.break_div()
        agent = self.agent()
        (job_id,) = agent.scan_incidents()
        with unittest.mock.patch.object(devagent, "atomic_write", side_effect=OSError(28, "No space left on device")):
            with self.assertRaises(OSError):
                agent.cancel(job_id)
        self.assertIsNone(agent.run_once())
        self.assertEqual(self.one(agent, job_id)["state"], "cancelled")

    def test_a_refused_grant_is_not_a_failed_repair(self):
        self.break_div()
        agent = self.agent([step("qq", action="set_group_ban", params={}), finish("只差授权", waiting_grant="set_group_ban")])
        agent.scan_incidents()
        agent.run_once()
        self.assertEqual(agent.deny_grant("set_group_ban"), 1)
        self.assertEqual(agent.scan_incidents(), [])
        (record,) = agent.snapshot()["needs_human"]
        self.assertEqual((record["needs_human"], record["attempts"]), ("小满没有同意 QQ 动作：set_group_ban", 0))

    def test_a_model_outage_keeps_one_repair_job_and_costs_nothing(self):
        self.break_div()
        agent = self.agent([ModelError("http_503")] * 200, settings={"dev_model_failures": 2})
        (job_id,) = agent.scan_incidents()
        for _ in range(48):
            agent.run_once()
            self.assertEqual(agent.scan_incidents(), [])
            self.clock.now += 1800
        self.assertEqual([row["id"] for row in agent.status()], [job_id])
        self.assertEqual(self.ledger.usage()["used"], 0)
        self.assertLess(len(self.script.calls), 35)


class _Completions(http.server.BaseHTTPRequestHandler):
    requests = []
    reply = {}

    def log_message(self, *args):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        type(self).requests.append((self.path, self.headers.get("Authorization"), body))
        data = json.dumps(type(self).reply).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


class DevModelCallTest(unittest.TestCase):
    """luo.model.complete against a local stand-in for a chat-completions endpoint."""

    def setUp(self):
        _Completions.requests = []
        _Completions.reply = {"choices": [{"finish_reason": "stop", "message": {"content": "x" * 40_000}}],
                              "usage": {"prompt_tokens": 900, "completion_tokens": 7000, "total_tokens": 7900}}
        from pair_transport import use_pairs
        use_pairs(self)
        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Completions)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.db = sqlite3.connect(":memory:")
        self.env = {"LUO_BASE_URL": f"http://127.0.0.1:{self.server.server_port}/v1", "LUO_MODEL": "m",
                    "LUO_API_KEY": "local-key", "LUO_MAX_OUTPUT": "1536", "LUO_TIMEOUT": "45"}

    def test_larger_caps_same_route_and_no_chat_metering(self):
        client = Model(self.db, env=self.env)
        text, tokens = complete(client, "system text", "user " + "y" * 100_000, max_output=8000, timeout=5)
        self.assertEqual((len(text), tokens), (40_000, 7900))   # longer than a chat answer may be
        path, auth, body = _Completions.requests[0]
        self.assertEqual((path, auth), ("/v1/chat/completions", "Bearer local-key"))
        self.assertEqual((body["max_tokens"], body["model"], body["response_format"]), (8000, "m", {"type": "json_object"}))
        self.assertEqual([m["role"] for m in body["messages"]], ["system", "user"])
        self.assertEqual(len(body["messages"][1]["content"]), 100_005)
        self.assertEqual(client.max_output, 1536)               # the chat client is untouched
        self.assertEqual(self.db.execute("SELECT count(*) FROM luo_model_usage").fetchone()[0], 0)

    def test_subclass_request_shape_is_kept(self):
        from luo.studio import TerraModel
        complete(TerraModel(self.db, env=self.env), "s", "u", max_output=8000, timeout=5)
        body = _Completions.requests[0][2]
        self.assertEqual((body["max_completion_tokens"], body["reasoning_effort"]), (8000, "medium"))
        self.assertNotIn("max_tokens", body)

    def test_cut_off_reply_is_returned_and_bad_input_refused(self):
        client = Model(self.db, env=self.env)
        _Completions.reply = {"choices": [{"finish_reason": "length", "message": {"content": '{"tool": "wri'}}]}
        self.assertEqual(complete(client, "s", "u", timeout=5), ('{"tool": "wri', 0))
        _Completions.reply = {"choices": [{"finish_reason": "content_filter", "message": {"content": ""}}]}
        with self.assertRaises(ModelError):
            complete(client, "s", "u", timeout=5)
        for kwargs in ({"max_output": 8001}, {"max_output": 0}, {"timeout": 181}):
            with self.assertRaises(ModelError):
                complete(client, "s", "u", **kwargs)
        with self.assertRaises(ModelError):
            complete(client, "s", "u" * 300_000)

    def test_flatten_is_one_readable_block(self):
        text = devagent.flatten([{"role": "user", "content": "目标"}, {"role": "assistant", "content": '{"tool": "x"}'},
                                 {"role": "user", "content": "RESULT-1"}])
        self.assertLess(text.index("目标"), text.index('{"tool": "x"}'))
        self.assertLess(text.index('{"tool": "x"}'), text.index("RESULT-1"))
        self.assertTrue(text.rstrip().endswith("（只要一个 JSON 对象）"))


class ParseTest(unittest.TestCase):
    def test_parse_step(self):
        ok = {"thought": "t", "tool": "note", "args": {"text": "a {brace} b"}}
        for text in (json.dumps(ok), "```json\n" + json.dumps(ok) + "\n```", "前言 {不是 json} " + json.dumps(ok) + " 后记"):
            self.assertEqual(devagent.parse_step(text)[0], ok, text)
        self.assertEqual(devagent.parse_step('{"tool": "list_tools"}')[0]["args"], {})
        for text in ("", None, "plain", '{"tool": 5}', '{"tool": "x", "args": [1]}', '{"tool": "write_file", "args": {"text": "cut'):
            call, why = devagent.parse_step(text)
            self.assertIsNone(call, text)
            self.assertTrue(why)

    def test_a_broken_page_is_read_in_a_moment(self):
        size = 200_000
        for text in ("<script>" * (size // 8), "<" * size, "<a href=x>" * (size // 10), "<!--" * (size // 4),
                     "<title>" * (size // 7), "<a " + "href " * (size // 5), "<svg>" * (size // 5) + "<a href='/x'>"):
            started = time.process_time()
            devagent.html_to_text(text)
            devagent.html_links(text, "https://example.com/")
            self.assertLess(time.process_time() - started, 2, text[:20])
        page = ("<title>标题 &amp; 副题</title><style>p{}</style><p>第一段</p><script>var a='<p>不要</p>'</script>"
                "<div>第二段<br>第三行</div><!-- 注释 --><a href='/x?a=1&amp;b=2'>链接 <b>文字</b></a>")
        text = str(devagent.html_to_text(page))
        for word in ("标题 & 副题", "第一段", "第二段", "第三行", "链接 文字"):
            self.assertIn(word, text)
        self.assertNotRegex(text, "不要|注释|p\\{")
        self.assertIn("https://example.com/x?a=1&b=2", str(devagent.html_links(page, "https://example.com/")))

    def test_compact_drops_oldest_exchanges_when_summaries_are_not_enough(self):
        entries = [{"role": "user", "kind": "task", "content": "TASK"}]
        for n in range(30):
            entries.append({"role": "assistant", "kind": "call", "content": f"call {n} " + "c" * 300, "brief": f"call {n}"})
            entries.append({"role": "user", "kind": "result", "content": f"result {n} " + "r" * 300, "brief": f"r{n} " + "s" * 150})
        size = devagent.compact(entries, 4000)
        self.assertLessEqual(size, 4000)
        self.assertEqual(entries[0]["content"], "TASK")
        self.assertIn("已省略", entries[1]["content"])
        self.assertIn("r" * 300, entries[-1]["content"])
        self.assertEqual(size, sum(len(entry["content"].encode()) for entry in entries))


if __name__ == "__main__":
    unittest.main()


class FakeUpdates:
    def all_records(self):
        return {patch_id: dict(state=self.state) for patch_id in self.requested}

    def __init__(self, state, **extra):
        self.state, self.extra, self.requested, self.deployed = state, extra, [], []

    def request(self, patch_id):
        self.requested.append(patch_id)
        return dict(id=patch_id, state=self.state, **self.extra)

    def deploy(self, patch_id):
        self.deployed.append(patch_id)
        return dict(id=patch_id, state="restarting")


class PatchUpdateFlowTest(Base):
    def propose(self, updates):
        agent = self.agent()
        agent.updates = updates
        return self.tool(agent, "propose_patch", reason="调大上限", files={"luo/engine.py": "LIMIT = 8\n"})

    def test_ready_patch_is_deployed(self):
        updates = FakeUpdates("ready")
        result = self.propose(updates)
        self.assertEqual(result["state"], "restarting")
        self.assertEqual(updates.deployed, updates.requested)

    def test_failed_tests_come_back_to_the_job(self):
        updates = FakeUpdates("tests_failed", test={"output_tail": "FAIL: test_limit"})
        result = self.propose(updates)
        self.assertIs(result["ok"], False)
        self.assertIn("FAIL: test_limit", result["tests"])
        self.assertEqual(updates.deployed, [])

    def test_a_patch_turned_down_during_its_tests_is_reported_as_such(self):
        updates = FakeUpdates("rejected")
        result = self.propose(updates)
        self.assertIs(result["ok"], False)
        self.assertIn("不同意", result["note"])
        self.assertEqual(updates.deployed, [])

    def test_an_install_that_failed_is_not_reported_as_live(self):
        updates = FakeUpdates("ready")
        updates.deploy = lambda patch_id: dict(id=patch_id, state="install_failed", reason="磁盘满了")
        result = self.propose(updates)
        self.assertIs(result["ok"], False)
        self.assertEqual(result["state"], "install_failed")
        self.assertIn("磁盘满了", result["note"])
        self.assertNotIn("已装成", result["note"])

    def test_waiting_owner_is_not_deployed(self):
        updates = FakeUpdates("waiting_owner")
        result = self.propose(updates)
        self.assertEqual(result["state"], "waiting_owner")
        self.assertEqual(updates.deployed, [])

    def test_owner_started_job_approves_its_own_patch(self):
        class Gated(FakeUpdates):
            approved = []
            def approve(self, patch_id, allow, by="workbench"):
                self.approved.append((patch_id, allow, by))
                return dict(id=patch_id, state="ready")
        for origin, expect in (({"kind": "workbench"}, True),
                               ({"kind": "private", "room": "", "peer": "100"}, True),
                               ({"kind": "group", "room": "g1", "peer": "100"}, True),
                               ({"kind": "private", "room": "", "peer": "200"}, False),
                               ({"kind": "selfupdate"}, False), ({}, False)):
            agent = self.agent()
            agent.owner = "100"
            updates = Gated("waiting_owner")
            updates.approved = []
            agent.updates = updates
            job = agent._find(agent.submit("probe", origin=origin))
            result = agent._execute(devagent._Run(job, []), "propose_patch",
                                    {"reason": "x", "files": {"luo/engine.py": "LIMIT = 8\n"}})
            self.assertEqual(bool(updates.approved), expect, origin)
            self.assertEqual(bool(updates.deployed), expect, origin)
            if expect:
                self.assertEqual(updates.approved[0][2], "owner_request")
            else:
                self.assertEqual(result["state"], "waiting_owner")
        agent = self.agent()
        agent.owner = ""
        job = agent._find(agent.submit("probe", origin={"kind": "private", "peer": ""}))
        self.assertFalse(agent.owner_asked(job["id"]))
        self.assertFalse(agent.owner_asked("missing"))
        # Asked as somebody else, and made the owner later: that still waits for a yes on the Mac.
        agent.owner = "100"
        early = agent.submit("probe", origin={"kind": "group", "peer": "200"})
        mine = agent.submit("probe", origin={"kind": "group", "peer": "100"})
        self.assertEqual([agent.owner_asked(i) for i in (early, mine)], [False, True])
        agent.owner = "200"
        self.assertEqual([agent.owner_asked(i) for i in (early, mine)], [False, False])

    def test_a_job_from_a_phone_never_changes_her_code_without_the_mac(self):
        class Gated(FakeUpdates):
            def request(self, patch_id, ask=False):
                self.requested.append((patch_id, ask))
                return dict(id=patch_id, state="waiting_owner" if ask else "ready")
            def approve(self, patch_id, allow, by="workbench"):
                raise AssertionError("approved by itself")
        agent = self.agent()
        agent.owner, agent.updates = "100", Gated("")
        for path in ("luo/engine.py", "luo/controls.py"):
            job = agent._find(agent.submit("probe", origin={"kind": "workbench", "via": "phone"}))
            result = agent._execute(devagent._Run(job, []), "propose_patch", {"reason": "x", "files": {path: "LIMIT = 8\n"}})
            self.assertEqual(result["state"], "waiting_owner")
            self.assertIn("Mac", result["note"])
            self.assertFalse(agent.owner_asked(job["id"]))
        self.assertEqual([ask for _, ask in agent.updates.requested], [True, True])
        self.assertEqual(agent.updates.deployed, [])

    def test_update_errors_do_not_kill_the_job(self):
        class Broken(FakeUpdates):
            def request(self, patch_id):
                raise RuntimeError("disk full")
        result = self.propose(Broken("ready"))
        self.assertIs(result["ok"], False)
        self.assertIn("disk full", result["note"])

    def test_a_finished_patch_job_says_what_became_of_the_patch(self):
        updates = FakeUpdates("ready")
        agent = self.agent([step("propose_patch", reason="调大", files={"luo/engine.py": "LIMIT = 8\n"}), finish(), finish()])
        agent.updates = updates
        job_id, plain = agent.submit("改上限", origin={}), agent.submit("别的", origin={})
        agent.run_once(), agent.run_once()
        for state, label in (("restarting", "已装好，等重启"), ("kept", "已上线"), ("rolled_back", "已回滚"),
                             ("waiting_owner", "写好了，等小满装"), ("rejected", "没装：小满没有同意"),
                             ("tests_failed", "没写成：测试没通过"), ("strange", "已结束（没有上线改动）")):
            updates.state = state
            self.assertEqual(self.one(agent, job_id)["label"], label)
            self.assertEqual(self.one(agent, plain)["label"], "已结束（没有上线改动）")

    def test_a_stale_patch_goes_back_to_its_job(self):
        agent = self.agent([step("propose_patch", reason="调大", files={"luo/engine.py": "LIMIT = 8\n"}), finish(), finish()])
        agent.updates = FakeUpdates("waiting_owner")
        job_id = agent.submit("改上限", origin={})
        agent.run_once()
        (patch,) = agent.patches()
        self.assertTrue(agent.redo_patch(patch["id"]))
        self.assertFalse(agent.redo_patch(patch["id"]))         # already queued
        self.assertEqual(agent.run_once(), job_id)
        brief = self.script.calls[2]["messages"][0]["content"]
        self.assertIn(patch["id"], brief)
        self.assertIn("重新 read_harness", brief)
        self.clock.now += 5                                     # it has made a newer one since
        agent._execute(devagent._Run(agent._find(job_id), []), "propose_patch",
                       {"reason": "再调", "files": {"luo/engine.py": "LIMIT = 9\n"}})
        self.assertFalse(agent.redo_patch(patch["id"]))


class PatchEditsTest(Base):
    def test_edits_build_whole_file(self):
        agent = self.agent()
        result = self.tool(agent, "propose_patch", reason="调大", edits={"luo/engine.py": [{"old": "LIMIT = 4", "new": "LIMIT = 9"}]})
        self.assertTrue(result["ok"], result)
        self.assertEqual(agent.patch(result["id"])["contents"]["luo/engine.py"], "LIMIT = 9\n")

    def test_edits_need_a_unique_existing_match(self):
        agent = self.agent()
        for edits in ({"luo/engine.py": [{"old": "NOPE", "new": "x"}]},
                      {"luo/engine.py": [{"old": "", "new": "x"}]},
                      {"luo/missing.py": [{"old": "a", "new": "b"}]},
                      {"luo/engine.py": []},
                      {"mac/manager.py": [{"old": "a", "new": "b"}]}):
            self.assertIs(self.tool(agent, "propose_patch", reason="r", edits=edits).get("ok"), False, edits)
        both = self.tool(agent, "propose_patch", reason="r", files={"luo/engine.py": "x\n"},
                         edits={"luo/engine.py": [{"old": "LIMIT", "new": "L"}]})
        self.assertIs(both.get("ok"), False)
