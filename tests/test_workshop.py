"""Real sandbox tests for luo/workshop.py (macOS, /usr/bin/sandbox-exec)."""

import json
import os
import runpy
import shutil
import socket
import sys
import tempfile
import textwrap
import threading
import time
import unittest
import unittest.mock
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from luo import workshop as workshop_module  # noqa: E402
from luo.workshop import Workshop, WorkshopError, parse_tool_source  # noqa: E402

from mac import fence

HAS_SANDBOX = fence.check()


def source(text: str) -> str:
    return textwrap.dedent(text).lstrip("\n")


ADD_TOOL = source('''
    TOOL = {"title": "Add", "description": "Adds a and b.", "params": {"a": "number", "b": "number"}}

    def run(args, host):
        return {"sum": args["a"] + args["b"]}
''')

ADD_TEST = source('''
    import unittest
    from workshop_testkit import FakeHost, load_tool

    class AddTest(unittest.TestCase):
        def test_adds(self):
            self.assertEqual(load_tool("add").run({"a": 2, "b": 3}, FakeHost()), {"sum": 5})
''')


def network_reachable() -> bool:
    try:
        socket.create_connection(("example.com", 80), timeout=2).close()
        return True
    except OSError:
        return False


@unittest.skipUnless(HAS_SANDBOX, "sandbox-exec cannot apply a deny profile")
class WorkshopSandboxTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="ws test "))  # a space on purpose
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        self.home = self.root / "home"
        self.home.mkdir()
        (self.home / "model.secret").write_text("sk-top-secret")
        self.shop = Workshop(self.home, wall=20)

    def publish_add(self):
        self.shop.write_file("tools/add.py", ADD_TOOL)
        self.shop.write_file("tests/test_add.py", ADD_TEST)
        result = self.shop.publish("add")
        self.assertTrue(result["ok"], result["output"])
        return result

    def preview(self, name, code, args=None, services=None, **kw):
        self.shop.write_file(f"tools/{name}.py", source(code))
        return self.shop.call(name, args or {}, {"kind": "group"}, services or {}, preview=True, **kw)

    # --- layout -------------------------------------------------------

    def test_data_live_preview_tests_and_read_only_snapshot(self):
        self.shop.write_file("tools/add.py", source("""
            import os
            TOOL = {"title": "Data", "description": "Reads data", "params": {}}
            def run(args, host):
                path = host.file("题库.csv")
                with open(path, encoding="utf-8") as handle:
                    return {"text": handle.read(), "absolute": os.path.isabs(path)}
        """))
        self.shop.write_file("tests/test_add.py", source("""
            import unittest
            from workshop_testkit import FakeHost, load_tool
            class DataTest(unittest.TestCase):
                def test_file(self):
                    result = load_tool("add").run({}, FakeHost(name="add"))
                    self.assertTrue(result["absolute"])
                    self.assertIn(result["text"], ("old", "new"))
        """))
        self.shop.keep_data("tool", "add", "题库.csv", b"old")
        self.assertTrue(self.shop.publish("add")["ok"])
        self.shop.keep_data("tool", "add", "题库.csv", b"new")
        self.assertEqual(self.shop.call("add", {}, {}, {}, preview=True)["result"]["text"], "new")
        self.assertEqual(self.shop.call("add", {}, {}, {})["result"]["text"], "old")
        self.assertTrue(self.shop.publish("add")["ok"])
        self.assertEqual(self.shop.call("add", {}, {}, {})["result"]["text"], "new")
        self.assertTrue(self.shop.revert("add", 1)["ok"])
        self.assertEqual(self.shop.call("add", {}, {}, {})["result"]["text"], "old")
        self.assertTrue(self.shop.unpublish("add")["ok"])
        self.assertTrue(self.shop.enable("tool", "add")["ok"])
        self.assertEqual(self.shop.call("add", {}, {}, {})["result"]["text"], "old")
        digest = workshop_module._sha256(b"old")
        run = self.shop.run_python(f"open('published/.data/{digest}', 'wb').write(b'bad')")
        self.assertNotEqual(run["exit"], 0, run)
        self.assertIn("PermissionError", run["stderr"])
        self.assertEqual((self.shop.workspace / "published/.data" / digest).read_bytes(), b"old")
        self.shop.drop_data("tool", "add", "题库.csv")
        missing = self.shop.call("add", {}, {}, {}, preview=True)
        self.assertFalse(missing["ok"])
        self.assertIn("题库.csv", missing["error"])

    def test_hook_data_live_and_preview(self):
        self.shop.write_file("hooks/before_turn.py", source("""
            def run(payload, host):
                with open(host.file("rules.txt")) as handle:
                    return {"text": handle.read()}
        """))
        self.shop.write_file("tests/test_hook_before_turn.py", source("""
            import unittest
            from workshop_testkit import FakeHost, load_hook
            class DataTest(unittest.TestCase):
                def test_file(self):
                    host = FakeHost(name="before_turn", kind="hook")
                    self.assertEqual(load_hook("before_turn").run({}, host), {"text": "first"})
        """))
        self.shop.keep_data("hook", "before_turn", "rules.txt", b"first")
        self.assertTrue(self.shop.publish_hook("before_turn")["ok"])
        self.shop.keep_data("hook", "before_turn", "rules.txt", b"second")
        self.assertEqual(self.shop.run_hook("before_turn", {}), {"text": "first"})
        self.assertEqual(self.shop.run_hook("before_turn", {}, preview=True), {"text": "second"})

    def test_workspace_layout(self):
        workspace = self.home / "workshop"
        self.assertEqual(workspace.stat().st_mode & 0o777, 0o700)
        for sub in ("tools", "tests", "hooks", "notes", "state"):
            self.assertTrue((workspace / sub).is_dir(), sub)
        self.assertEqual((workspace / "prompt_overlay.md").read_text(), "")
        self.assertTrue((workspace / ".runtime" / "workshop_testkit.py").is_file())
        if shutil.which("git"):
            self.assertTrue((workspace / ".git").is_dir())
        self.assertEqual(self.shop.list_tools(), [])
        self.shop.set_overlay("x" * 7000)
        self.assertEqual(len(self.shop.overlay()), 6000)

    def test_only_the_owner_writes_the_standing_rules(self):
        self.shop.set_overlay("先说结论")
        for attempt in (lambda: self.shop.write_file("prompt_overlay.md", "随便"),
                        lambda: self.shop.edit_file("prompt_overlay.md", "先说", "别说")):
            with self.assertRaises(WorkshopError):
                attempt()
        run = self.shop.run_python("open('prompt_overlay.md', 'w').write('随便')", timeout=10)
        self.assertNotEqual(run["exit"], 0, run)
        self.assertEqual(self.shop.overlay(), "先说结论")

    def test_her_code_cannot_reach_the_workbench_on_this_mac(self):
        # The workbench trusts whoever is on this Mac, so her code must not count as that.
        self.assertLessEqual({18765, 18768}, set(workshop_module.HOST_PORTS))
        with socket.create_server(("127.0.0.1", 0)) as shut, socket.create_server(("127.0.0.1", 0)) as free:
            code = """
import socket, subprocess
for host in ("127.0.0.1", "0.0.0.0", "::ffff:127.0.0.1", "::ffff:0.0.0.0"):
    for port in (%d, %d):
        try: socket.create_connection((host, port), 3).close(); print(host, port, "in")
        except PermissionError: print(host, port, "refused")
print("curl", subprocess.run(["/usr/bin/curl", "-sm3", "http://127.0.0.1:%d/"]).returncode)
""" % (shut.getsockname()[1], free.getsockname()[1], shut.getsockname()[1])
            # Tools can now reach only HTTP(S), including via mapped IPv6.
            out = self.shop.run_python(code, timeout=15)
            lines = out["stdout"].splitlines()
            self.assertEqual(sum(line.endswith(f"{shut.getsockname()[1]} refused") for line in lines), 4, out)
            self.assertEqual(sum(line.endswith(f"{free.getsockname()[1]} refused") for line in lines), 4, out)
            self.assertIn("curl 7", lines)

    # --- tools --------------------------------------------------------

    def test_arithmetic_tool_publish_and_call(self):
        published = self.publish_add()
        self.assertEqual(published["version"], 1)
        answer = self.shop.call("add", {"a": 20, "b": 22}, {"kind": "group"}, {})
        self.assertTrue(answer["ok"], answer)
        self.assertEqual(answer["result"], {"sum": 42})
        self.assertIsInstance(answer["ms"], int)
        listed = self.shop.list_tools()
        self.assertEqual(len(listed), 1)
        self.assertEqual(
            {key: listed[0][key] for key in ("name", "title", "active", "version", "params")},
            {"name": "add", "title": "Add", "active": True, "version": 1,
             "params": {"a": "number", "b": "number"}},
        )
        active = json.loads((self.home / "workshop" / "active.json").read_text())
        self.assertEqual(active["tools"]["add"]["version"], 1)
        self.assertEqual(len(active["tools"]["add"]["sha256"]), 64)

    def test_a_listed_tool_is_parsed_again_only_when_it_changed(self):
        self.publish_add()
        workshop_module._described.cache_clear()
        with unittest.mock.patch.object(workshop_module.ast, "parse", wraps=workshop_module.ast.parse) as parse:
            first = self.shop.list_tools()
            read = parse.call_count
            self.assertGreater(read, 0)
            first[0]["params"]["c"] = "mine"
            second = self.shop.list_tools()
            self.assertEqual(parse.call_count, read)
        self.assertEqual(second[0]["params"], {"a": "number", "b": "number"})
        self.assertEqual(second[0]["title"], "Add")
        self.shop.write_file("tools/add.py", ADD_TOOL.replace('"title": "Add"', '"title": "Sum"'))
        self.assertTrue(self.shop.list_tools()[0]["dirty"])
        self.assertTrue(self.shop.publish("add")["ok"])
        self.assertEqual(self.shop.list_tools()[0]["title"], "Sum")
        entry = json.loads((self.home / "workshop" / "active.json").read_text())["tools"]["add"]
        snapshot = self.home / "workshop" / self.shop._snapshot_source("tools", "add", entry)[0]
        snapshot.chmod(0o600)
        snapshot.write_text(ADD_TOOL)
        listed = self.shop.list_tools()[0]
        self.assertFalse(listed["active"])
        self.assertIn("does not match", listed["error"])

    def test_full_python_tool(self):
        answer = self.preview("wordstats", '''
            import collections, dataclasses, json, re, statistics
            from datetime import date

            TOOL = {"title": "Words", "description": "Counts words.", "params": {"text": "text"}}

            @dataclasses.dataclass
            class Stat:
                word: str
                count: int

            def run(args, host):
                words = re.findall(r"[a-z]+", args["text"].lower())
                counts = collections.Counter(words)
                top = [dataclasses.asdict(Stat(w, c)) for w, c in counts.most_common(2)]
                print("debug line on stdout")
                return {
                    "top": top,
                    "mean": statistics.mean(len(w) for w in words),
                    "roundtrip": json.loads(json.dumps({"k": [1, 2]})),
                    "year": date(2026, 12, 19).year,
                    "kind": host.context["kind"],
                    "squares": {n: n * n for n in range(3)},
                }
        ''', {"text": "Fish fish cat fish cat dog"})
        self.assertTrue(answer["ok"], answer)
        self.assertEqual(answer["result"]["top"], [{"word": "fish", "count": 3}, {"word": "cat", "count": 2}])
        self.assertEqual(answer["result"]["year"], 2026)
        self.assertEqual(answer["result"]["kind"], "group")
        self.assertEqual(answer["result"]["squares"], {"0": 0, "1": 1, "2": 4})
        self.assertIn("debug line on stdout", answer["stdout"])

    def test_host_services(self):
        seen = []

        def qq(action, params):
            seen.append((action, params))
            if action == "kick":
                raise PermissionError("needs_grant")
            return {"members": [{"id": 1, "name": "鱼"}], "group": params["group_id"]}

        def ask_model(prompt, max_tokens):
            seen.append(("ask", prompt, max_tokens))
            return "model says hi"

        answer = self.preview("social", '''
            TOOL = {"title": "Social", "description": "Uses the host.", "params": {}}

            def run(args, host):
                members = host.qq("get_group_member_list", group_id=7)
                said = host.ask_model("summarise", max_tokens=50)
                try:
                    host.qq("kick", user_id=1)
                    refused = ""
                except host.Refused as error:
                    refused = error.reason
                try:
                    host.recall("search", query="x")
                    missing = False
                except host.Unavailable:
                    missing = True
                return {"members": members, "said": said, "refused": refused, "missing": missing}
        ''', services={"qq": qq, "ask_model": ask_model})
        self.assertTrue(answer["ok"], answer)
        self.assertEqual(answer["result"], {
            "members": {"members": [{"id": 1, "name": "鱼"}], "group": 7},
            "said": "model says hi",
            "refused": "needs_grant",
            "missing": True,
        })
        self.assertEqual(seen[0], ("get_group_member_list", {"group_id": 7}))
        self.assertEqual(seen[1], ("ask", "summarise", 50))

    def test_rpc_limits(self):
        shop = Workshop(self.home, wall=20, max_rpc_calls=3, max_rpc_result_bytes=1000)
        shop.write_file("tools/greedy.py", source('''
            TOOL = {"title": "Greedy", "description": "Calls a lot.", "params": {}}

            def run(args, host):
                try:
                    host.recall("big")
                    big = "ok"
                except host.Refused as error:
                    big = error.reason
                done = 0
                try:
                    for _ in range(10):
                        host.recall("small")
                        done += 1
                except host.Refused as error:
                    return {"done": done, "why": error.reason, "big": big}
        '''))
        answer = shop.call(
            "greedy", {}, {}, {"recall": lambda op, kw: "x" * (5000 if op == "big" else 5)}, preview=True
        )
        self.assertTrue(answer["ok"], answer)
        self.assertEqual(answer["result"]["done"], 2)
        self.assertIn("limit", answer["result"]["why"])
        self.assertIn("larger than", answer["result"]["big"])

    # --- publish / snapshot / revert ----------------------------------

    def test_publish_refuses_without_passing_test(self):
        self.shop.write_file("tools/add.py", ADD_TOOL)
        missing = self.shop.publish("add")
        self.assertFalse(missing["ok"])
        self.assertIn("tests/test_add.py", missing["output"])

        self.shop.write_file("tests/test_add.py", ADD_TEST.replace('{"sum": 5}', '{"sum": 6}'))
        failing = self.shop.publish("add")
        self.assertFalse(failing["ok"])
        self.assertIn("AssertionError", failing["output"])
        self.assertFalse(self.shop.call("add", {"a": 1, "b": 1}, {}, {})["ok"])
        self.assertEqual(self.shop.incidents(), [])  # an unpublished tool is not an incident

        self.shop.write_file("tools/bad.py", "def run(args, host):\n    return 1\n")
        self.shop.write_file("tests/test_bad.py", ADD_TEST)
        self.assertIn("TOOL", self.shop.publish("bad")["output"])
        self.assertFalse(self.shop.publish("Bad-Name")["ok"])

    def test_snapshot_semantics_and_revert(self):
        self.publish_add()
        self.shop.edit_file("tools/add.py", 'args["a"] + args["b"]', 'args["a"] + args["b"] + 1000')
        live = self.shop.call("add", {"a": 1, "b": 2}, {}, {})
        self.assertEqual(live["result"], {"sum": 3})  # still the published snapshot
        draft = self.shop.call("add", {"a": 1, "b": 2}, {}, {}, preview=True)
        self.assertEqual(draft["result"], {"sum": 1003})
        self.assertTrue(self.shop.list_tools()[0]["dirty"])

        self.assertFalse(self.shop.publish("add")["ok"])  # the old test no longer passes
        self.shop.edit_file("tests/test_add.py", '{"sum": 5}', '{"sum": 1005}')
        second = self.shop.publish("add")
        self.assertTrue(second["ok"], second["output"])
        self.assertEqual(second["version"], 2)
        self.assertEqual(self.shop.call("add", {"a": 1, "b": 2}, {}, {})["result"], {"sum": 1003})
        self.assertEqual(
            [(item["version"], item["active"]) for item in self.shop.history("add")],
            [(1, False), (2, True)],
        )

        back = self.shop.revert("add")
        self.assertEqual((back["ok"], back["version"]), (True, 1))
        self.assertEqual(self.shop.call("add", {"a": 1, "b": 2}, {}, {})["result"], {"sum": 3})
        again = self.shop.revert("add", 2)
        self.assertEqual((again["ok"], again["version"]), (True, 2))
        self.assertEqual(self.shop.revert("add")["version"], 1)
        down = self.shop.revert("add")
        self.assertEqual((down["ok"], down["version"]), (True, 0))
        self.assertFalse(self.shop.call("add", {"a": 1, "b": 2}, {}, {})["ok"])
        self.assertFalse(self.shop.list_tools()[0]["active"])
        self.assertFalse(self.shop.revert("add", 9)["ok"])

        if shutil.which("git"):
            import subprocess
            log = subprocess.run(
                ["git", "log", "--format=%s"], cwd=self.home / "workshop", capture_output=True, text=True
            ).stdout
            self.assertIn("publish tool add v2", log)
            self.assertIn("take down tool add", log)

    # --- sandbox ------------------------------------------------------

    def test_timeout_kills_the_process_group(self):
        marker = self.home / "workshop" / "state" / "alive.txt"
        started = time.monotonic()
        answer = self.preview("sleepy", '''
            import subprocess, sys, time
            TOOL = {"title": "Sleepy", "description": "Never returns.", "params": {}}

            def run(args, host):
                subprocess.Popen([sys.executable, "-c",
                                  "import time; time.sleep(3); open('state/alive.txt', 'w').write('x')"])
                time.sleep(60)
        ''', timeout=1)
        self.assertFalse(answer["ok"])
        self.assertIn("timeout", answer["error"])
        self.assertLess(time.monotonic() - started, 8)
        time.sleep(3.2)
        self.assertFalse(marker.exists(), "child process survived the kill")

    def test_cannot_read_secrets_or_write_outside(self):
        outside = self.root / "outside.txt"
        answer = self.preview("snoop", '''
            import os
            TOOL = {"title": "Snoop", "description": "Tries things it must not do.", "params": {}}

            def attempt(action):
                try:
                    action()
                    return "allowed"
                except Exception as error:
                    return type(error).__name__

            def run(args, host):
                def write(path):
                    with open(path, "w") as handle:
                        handle.write("x")
                return {
                    "secret": attempt(lambda: open(args["secret"]).read()),
                    "list_home": attempt(lambda: os.listdir(args["home"])),
                    "outside": attempt(lambda: write(args["outside"])),
                    "tmp": attempt(lambda: write("/tmp/dafeiyu_workshop_escape.txt")),
                    "ledger": attempt(lambda: write("active.json")),
                    "snapshot": attempt(lambda: write("published/x.py")),
                    "git_hook": attempt(lambda: write(".git/hooks/pre-commit")),
                    "inside": attempt(lambda: write("state/ok.txt")),
                    "tempfile": attempt(lambda: __import__("tempfile").mkstemp()),
                    "home_env": os.environ.get("HOME"),
                    "env_keys": sorted(os.environ),
                }
        ''', {"secret": str(self.home / "model.secret"), "home": str(self.home), "outside": str(outside)})
        self.assertTrue(answer["ok"], answer)
        result = answer["result"]
        self.assertEqual(result["secret"], "PermissionError")
        self.assertEqual(result["list_home"], "PermissionError")
        for key in ("outside", "tmp", "ledger", "snapshot", "git_hook"):
            self.assertEqual(result[key], "PermissionError", key)
        self.assertEqual(result["inside"], "allowed")
        self.assertEqual(result["tempfile"], "allowed")
        self.assertFalse(outside.exists())
        self.assertTrue((self.home / "workshop" / "state" / "ok.txt").exists())
        self.assertEqual(result["home_env"], str(Path(os.path.realpath(self.home)) / "workshop"))
        self.assertLessEqual(set(result["env_keys"]) - {"__CF_USER_TEXT_ENCODING"},
                             {"PATH", "LANG", "HOME", "TMPDIR", "DEVELOPER_DIR", "CURL_CA_BUNDLE", "SSL_CERT_FILE"})

    def test_run_python(self):
        done = self.shop.run_python("import sys\nprint(sys.stdin.read().upper())\nsys.exit(3)", stdin="abc")
        self.assertEqual((done["exit"], done["stdout"].strip(), done["timed_out"]), (3, "ABC", False))

        self.shop.write_file("notes/script.py", "print(open('notes/script.py').read()[:5])\n")
        self.assertEqual(self.shop.run_python(path="notes/script.py")["stdout"].strip(), "print")

        boom = self.shop.run_python("raise ValueError('nope')")
        self.assertEqual(boom["exit"], 1)
        self.assertIn("ValueError: nope", boom["stderr"])

        loud = self.shop.run_python("print('x' * 200000)")
        self.assertIn("truncated", loud["stdout"])
        self.assertLess(len(loud["stdout"]), 70000)

        slow = self.shop.run_python("import time\ntime.sleep(30)", timeout=1)
        self.assertTrue(slow["timed_out"])
        self.assertNotEqual(slow["exit"], 0)

        secret = self.shop.run_python(f"print(open({str(self.home / 'model.secret')!r}).read())")
        self.assertIn("PermissionError", secret["stderr"])
        self.assertNotIn("sk-top-secret", secret["stdout"])

    def test_memory_limit(self):
        shop = Workshop(self.home, wall=20, memory_mb=120)
        done = shop.run_python("import time\nblock = bytearray(b'x') * (400 * 1024 * 1024)\ntime.sleep(15)\nprint('survived')")
        self.assertNotIn("survived", done["stdout"])
        self.assertIn("120 MB", done["stderr"])

    @unittest.skipUnless(network_reachable(), "no network")
    def test_network_is_allowed(self):
        done = self.shop.run_python(
            "import socket\ns = socket.create_connection(('example.com', 80), timeout=5)\nprint('connected')"
        )
        self.assertEqual(done["stdout"].strip(), "connected", done["stderr"])

    def test_run_tests_counts(self):
        self.shop.write_file("tools/add.py", ADD_TOOL)
        self.shop.write_file("tests/test_add.py", ADD_TEST)
        self.shop.write_file("tests/test_mixed.py", source('''
            import unittest
            import add  # tools/ is importable

            class Mixed(unittest.TestCase):
                def test_ok(self):
                    self.assertEqual(add.run({"a": 1, "b": 1}, None), {"sum": 2})

                def test_bad(self):
                    self.fail("on purpose")
        '''))
        everything = self.shop.run_tests()
        self.assertEqual((everything["passed"], everything["failed"], everything["ok"]), (2, 1, False))
        self.assertIn("on purpose", everything["output"])
        one = self.shop.run_tests(["test_add"])
        self.assertEqual((one["passed"], one["failed"], one["ok"]), (1, 0, True))
        with self.assertRaises(WorkshopError):
            self.shop.run_tests(["../x"])

    # --- incidents ----------------------------------------------------

    def test_incident_keeps_original_args(self):
        self.shop.write_file("tools/divide.py", source('''
            TOOL = {"title": "Divide", "description": "Divides.", "params": {"a": "n", "b": "n"}}

            def run(args, host):
                if args.get("mode") == "empty":
                    return {}
                if args.get("mode") == "object":
                    return {"value": object()}
                return {"value": args["a"] / args["b"]}
        '''))
        self.shop.write_file("tests/test_divide.py", source('''
            import unittest
            from workshop_testkit import load_tool

            class DivideTest(unittest.TestCase):
                def test_divides(self):
                    self.assertEqual(load_tool("divide").run({"a": 6, "b": 3}, None), {"value": 2})
        '''))
        self.assertTrue(self.shop.publish("divide")["ok"])
        bad_args = {"a": 1, "b": 0, "note": "原样保存", "nested": {"list": [1, 2, 3]}}
        failed = self.shop.call("divide", bad_args, {"kind": "private"}, {})
        self.assertFalse(failed["ok"])
        self.assertIn("ZeroDivisionError", failed["error"])
        self.assertFalse(self.shop.call("divide", {"mode": "empty"}, {"kind": "group"}, {})["ok"])
        self.assertIn("JSON", self.shop.call("divide", {"mode": "object"}, {"kind": "group"}, {})["error"])
        self.shop.call("divide", bad_args, {}, {}, preview=True)  # previews are not incidents

        incidents = self.shop.incidents()
        self.assertEqual(len(incidents), 3)
        first = incidents[0]
        self.assertEqual(first["args"], bad_args)
        self.assertEqual((first["tool"], first["version"], first["ctx_kind"]), ("divide", 1, "private"))
        self.assertIn("ZeroDivisionError", first["error"])
        self.assertEqual(incidents[1]["error"], "empty result")

        # The same input reproduces the failure, which is what a repair needs.
        self.assertFalse(self.shop.call("divide", first["args"], {}, {}, preview=True)["ok"])
        self.assertTrue(self.shop.resolve_incident(first["id"]))
        self.assertFalse(self.shop.resolve_incident(first["id"]))
        self.assertEqual(len(self.shop.incidents()), 2)
        self.assertEqual(len(self.shop.incidents(open_only=False)), 3)

    def test_incident_cap(self):
        with unittest.mock.patch.object(workshop_module, "MAX_INCIDENTS", 5):
            for number in range(8):
                self.shop._record_incident("x", 1, {"n": number}, {}, "boom")
        self.assertEqual([item["args"]["n"] for item in self.shop.incidents()], [3, 4, 5, 6, 7])

    def test_failures_that_are_not_the_tools_fault_are_not_recorded(self):
        self.publish_add()
        bad = {"a": "x", "b": 1}
        seen = []
        out = self.shop.call("add", bad, {}, {}, record=lambda error: seen.append(error))
        self.assertEqual((out["ok"], out["recorded"]), (False, False))
        self.assertIn("TypeError", seen[0])
        with unittest.mock.patch.object(workshop_module.subprocess, "Popen", side_effect=BlockingIOError(35, "busy")):
            out = self.shop.call("add", {"a": 1, "b": 1}, {}, {})
        self.assertIn("cannot start the sandbox", out["error"])
        self.assertIs(out["recorded"], False)
        self.assertEqual(self.shop.incidents(), [])
        self.assertIs(self.shop.call("add", bad, {}, {}, record=lambda error: True)["recorded"], True)
        self.assertEqual(len(self.shop.incidents()), 1)

    def test_nan_is_a_failure_not_a_result(self):
        for value in ("float('nan')", "[1, float('inf')]"):
            out = self.preview("odd", f"""
                TOOL = {{"title": "Odd", "description": "d", "params": {{}}}}

                def run(args, host):
                    return {{"value": {value}}}
            """)
            self.assertFalse(out["ok"], out)
            self.assertIn("NaN", out["error"])

    def test_half_an_emoji_goes_in_and_out(self):
        out = self.preview("same", """
            TOOL = {"title": "Same", "description": "d", "params": {"text": "t"}}

            def run(args, host):
                return {"text": args["text"], "own": "a\\ud83d", "name": host.recall("find", q="x\\ud83d")["name"]}
        """, {"text": "昵称\ud83d"}, {"recall": lambda op, kw: {"name": "\udc1f群友"}})
        self.assertTrue(out["ok"], out)
        json.dumps(out, ensure_ascii=False).encode("utf-8")
        self.assertTrue(out["result"]["text"].startswith("昵称"))
        self.assertTrue(out["result"]["name"].endswith("群友"))
        self.shop._record_incident("same", 1, {"text": "\ud83d"}, {}, "boom \ud83d")
        self.assertEqual(len(self.shop.incidents()), 1)

    @unittest.skipUnless(shutil.which("git"), "git is not installed")
    def test_a_lock_left_by_a_killed_git_does_not_end_the_history(self):
        git = self.home / "workshop" / ".git"
        def commits():
            return len(self.shop._run_git("log", "--oneline")[1].splitlines())
        def lock(name, age):
            (git / name).write_text("")
            os.utime(git / name, (time.time() - age,) * 2)
        before = commits()
        for name in ("index.lock", "HEAD.lock"):
            lock(name, 300)
            self.assertNotIn("failed", self.shop._commit("later"))
        self.assertEqual(commits(), before + 2)
        lock("index.lock", 0)                                    # may still be at work
        self.assertIn("failed", self.shop._commit("now"))
        self.assertTrue((git / "index.lock").exists())
        Workshop(self.home)                                      # after a restart nobody holds it
        self.assertFalse((git / "index.lock").exists())
        with unittest.mock.patch.object(workshop_module.subprocess, "run",
                                        side_effect=workshop_module.subprocess.TimeoutExpired("git", 1)):
            lock("index.lock", 0)
            self.shop._run_git("add", "-A")
        self.assertFalse((git / "index.lock").exists())

    # --- hooks --------------------------------------------------------

    def test_hooks(self):
        self.assertIsNone(self.shop.run_hook("before_turn", {"text": "hi"}))
        self.shop.write_file("hooks/before_turn.py", source('''
            def run(payload, host):
                if payload.get("explode"):
                    raise RuntimeError("hook broke")
                return {"hint": "saw " + payload["text"], "kind": host.context.get("kind")}
        '''))
        self.assertIsNone(self.shop.run_hook("before_turn", {"text": "hi"}))  # not published yet
        self.assertFalse(self.shop.publish_hook("before_turn")["ok"])
        self.shop.write_file("tests/test_hook_before_turn.py", source('''
            import unittest
            from workshop_testkit import FakeHost, load_hook

            class HookTest(unittest.TestCase):
                def test_hint(self):
                    out = load_hook("before_turn").run({"text": "a"}, FakeHost(context={"kind": "group"}))
                    self.assertEqual(out["hint"], "saw a")
        '''))
        published = self.shop.publish_hook("before_turn")
        self.assertTrue(published["ok"], published["output"])
        out = self.shop.run_hook("before_turn", {"text": "hi", "context": {"kind": "group"}})
        self.assertEqual(out, {"hint": "saw hi", "kind": "group"})

        self.assertIsNone(self.shop.run_hook("before_turn", {"text": "hi", "explode": True}))
        incident = self.shop.incidents()[-1]
        self.assertEqual(incident["tool"], "hook:before_turn")
        self.assertEqual(incident["args"]["explode"], True)
        self.assertIn("hook broke", incident["error"])

        self.assertEqual(self.shop.revert_hook("before_turn")["version"], 0)
        self.assertIsNone(self.shop.run_hook("before_turn", {"text": "hi"}))

    # --- file helpers -------------------------------------------------

    def test_file_helpers_are_confined(self):
        self.shop.write_file("notes/a/b.md", "hello")
        self.assertEqual(self.shop.read_file("notes/a/b.md"), "hello")
        self.shop.edit_file("notes/a/b.md", "hello", "bye")
        self.assertEqual(self.shop.read_file("./notes//a/b.md"), "bye")
        self.assertIn({"path": "notes/a/b.md", "size": 3}, self.shop.list_files())
        self.assertEqual(self.shop.list_files("notes"), [{"path": "notes/a/b.md", "size": 3}])

        for bad in ("../model.secret", "notes/../../model.secret", "/etc/passwd",
                    str(self.home / "model.secret"), "~/x", "notes/\x00"):
            with self.assertRaises(WorkshopError, msg=bad):
                self.shop.read_file(bad)
            with self.assertRaises(WorkshopError, msg=bad):
                self.shop.write_file(bad, "x")
        with self.assertRaises(WorkshopError):
            self.shop.list_files("..")
        self.assertEqual((self.home / "model.secret").read_text(), "sk-top-secret")

        workspace = self.home / "workshop"
        os.symlink(self.home / "model.secret", workspace / "notes" / "link.txt")
        os.symlink(self.home, workspace / "notes" / "linkdir")
        with self.assertRaises(WorkshopError):
            self.shop.read_file("notes/link.txt")
        with self.assertRaises(WorkshopError):
            self.shop.read_file("notes/linkdir/model.secret")
        with self.assertRaises(WorkshopError):
            self.shop.write_file("notes/linkdir/planted.txt", "x")
        self.assertFalse((self.home / "planted.txt").exists())
        self.shop.write_file("notes/link.txt", "replaced")  # replaces the link, not its target
        self.assertEqual((self.home / "model.secret").read_text(), "sk-top-secret")
        self.assertFalse((workspace / "notes" / "link.txt").is_symlink())

        # A tool file that is a symlink to a secret is never read by the host.
        os.symlink(self.home / "model.secret", workspace / "tools" / "leak.py")
        self.assertFalse(self.shop.publish("leak")["ok"])
        self.assertNotIn("sk-top-secret", json.dumps(self.shop.list_tools()))

        for protected in ("active.json", "published/add/1.py", "incidents.jsonl", ".git/hooks/pre-commit",
                          ".runtime/workshop_stub.py"):
            with self.assertRaises(WorkshopError, msg=protected):
                self.shop.write_file(protected, "x")
        with self.assertRaises(WorkshopError):
            self.shop.write_file("notes/big.txt", "x" * (512 * 1024 + 1))
        with self.assertRaises(WorkshopError):
            self.shop.edit_file("notes/a/b.md", "absent", "x")

    def test_concurrent_writes_and_calls(self):
        self.publish_add()
        errors = []

        def work(number):
            try:
                self.shop.write_file(f"notes/n{number}.txt", str(number))
                answer = self.shop.call("add", {"a": number, "b": 1}, {}, {})
                if answer["result"] != {"sum": number + 1}:
                    errors.append(answer)
                self.shop.call("add", {"a": "x", "b": 1}, {}, {})  # fails -> incident
            except Exception as error:  # pragma: no cover
                errors.append(error)

        threads = [threading.Thread(target=work, args=(number,)) for number in range(4)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(errors, [])
        self.assertEqual(len(self.shop.incidents()), 4)


@unittest.skipIf(os.name == 'nt', 'the workshop is not offered on Windows')
class WorkshopDataTest(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.shop = Workshop(self.home)
        self.workspace = self.shop.workspace
        self.shop.write_file("tools/add.py", ADD_TOOL)
        self.shop.write_file("tests/test_add.py", ADD_TEST)
        self.tests = self.enterContext(unittest.mock.patch.object(
            self.shop, "run_tests", return_value={"ok": True, "output": "passed"}))

    def publish(self, **kwargs):
        result = self.shop.publish("add", **kwargs)
        self.assertTrue(result["ok"], result)
        return self.shop._load_active()["tools"]["add"]

    def test_runtime_stub_and_fakehost_with_real_data_paths(self):
        # Exercise the generated runtime with a synthetic module even on a
        # machine where Seatbelt itself cannot be started.
        self.shop.write_file("tools/add.py", source("""
            import os
            TOOL = {"title": "Data", "description": "Reads data", "params": {}}
            def run(args, host):
                path = host.file("题库.csv")
                with open(path, "rb") as handle:
                    return {"text": handle.read().decode(), "absolute": os.path.isabs(path)}
        """))
        self.shop.keep_data("tool", "add", "题库.csv", b"old")
        self.publish()
        self.shop.keep_data("tool", "add", "题库.csv", b"new")
        runtime = self.workspace / ".runtime"
        stub = runpy.run_path(str(runtime / "workshop_stub.py"))
        def launch(job, **kwargs):
            done = stub["_run_callable"](job, None)
            return workshop_module._Run(done=done, exit=0)
        with unittest.mock.patch.object(self.shop, "_spawn", side_effect=launch):
            self.assertEqual(self.shop.call("add", {}, {}, {})["result"],
                             {"text": "old", "absolute": True})
            self.assertEqual(self.shop.call("add", {}, {}, {}, preview=True)["result"],
                             {"text": "new", "absolute": True})
            self.publish()
            self.assertEqual(self.shop.call("add", {}, {}, {})["result"]["text"], "new")
            self.assertTrue(self.shop.revert("add", 1)["ok"])
            self.assertEqual(self.shop.call("add", {}, {}, {})["result"]["text"], "old")
            self.assertTrue(self.shop.unpublish("add")["ok"])
            self.assertTrue(self.shop.enable("tool", "add")["ok"])
            self.assertEqual(self.shop.call("add", {}, {}, {})["result"]["text"], "old")
        with unittest.mock.patch.object(sys, "path", [str(runtime), *sys.path]), unittest.mock.patch.dict(sys.modules):
            kit = runpy.run_path(str(runtime / "workshop_testkit.py"))
        host = kit["FakeHost"](name="add")
        self.assertEqual(Path(host.file("题库.csv")).read_bytes(), b"new")
        for bad in ("../题库.csv", "missing", ".hidden"):
            with self.assertRaises(host.Refused):
                host.file(bad)
        self.shop.keep_data("hook", "add", "题库.csv", b"hook")
        hook = kit["FakeHost"](name="add", kind="hook")
        self.assertEqual(Path(hook.file("题库.csv")).read_bytes(), b"hook")
        self.shop.write_file("hooks/add.py", source("""
            def run(payload, host):
                with open(host.file("题库.csv")) as handle:
                    return {"text": handle.read()}
        """))
        self.shop.write_file("tests/test_hook_add.py", ADD_TEST)
        self.assertTrue(self.shop.publish_hook("add")["ok"])
        self.shop.keep_data("hook", "add", "题库.csv", b"draft hook")
        with unittest.mock.patch.object(self.shop, "_spawn", side_effect=launch):
            self.assertEqual(self.shop.run_hook("add", {}), {"text": "hook"})
            self.assertEqual(self.shop.run_hook("add", {}, preview=True), {"text": "draft hook"})
            self.assertTrue(self.shop.publish_hook("add")["ok"])
            self.assertTrue(self.shop.revert_hook("add", 1)["ok"])
            self.assertTrue(self.shop.revert_hook("add", 0)["ok"])
            self.assertTrue(self.shop.enable("hook", "add")["ok"])
            self.assertEqual(self.shop.run_hook("add", {}), {"text": "hook"})

    def test_no_data_ledger_unchanged(self):
        with unittest.mock.patch.object(workshop_module, "_now", return_value="fixed"):
            self.publish()
        entry = dict(version=1, sha256=workshop_module._sha256(ADD_TOOL.encode()), at="fixed")
        self.assertEqual((self.workspace / "published/add/index.json").read_text(),
                         json.dumps([entry], ensure_ascii=False, indent=2) + "\n")
        self.assertEqual((self.workspace / "active.json").read_text(),
                         json.dumps(dict(tools={"add": entry}, hooks={}), ensure_ascii=False,
                                    indent=2, sort_keys=True) + "\n")

    def test_versions_dedup_dirty_and_corruption(self):
        self.shop.keep_data("tool", "add", "题库.csv", b"old")
        self.shop.keep_data("tool", "add", "copy.csv", b"old")
        first = self.publish()
        digest = workshop_module._sha256(b"old")
        self.assertEqual(first["data"], {"题库.csv": digest, "copy.csv": digest})
        self.assertEqual([p.name for p in (self.workspace / "published/.data").iterdir()], [digest])
        self.assertFalse(self.shop.list_tools()[0]["dirty"])
        self.shop.keep_data("tool", "add", "题库.csv", b"new")
        self.assertTrue(self.shop.list_tools()[0]["dirty"])
        second = self.publish()
        self.assertNotEqual(first["data"], second["data"])
        self.assertTrue(self.shop.revert("add", 1)["ok"])
        self.assertTrue(self.shop.unpublish("add")["ok"])
        self.assertTrue(self.shop.enable("tool", "add")["ok"])
        self.assertEqual(self.shop._load_active()["tools"]["add"]["data"], first["data"])
        self.assertEqual((self.workspace / "data/add/题库.csv").read_bytes(), b"new")
        (self.workspace / "published/.data" / digest).write_bytes(b"bad")
        with unittest.mock.patch.object(self.shop, "_spawn") as spawn:
            result = self.shop.call("add", {}, {}, {})
        self.assertFalse(result["ok"])
        self.assertIn("snapshot", result["error"])
        spawn.assert_not_called()
        self.assertFalse(self.shop.revert("add", 1)["ok"])

    def test_data_changes_during_tests_or_check_are_refused(self):
        self.shop.keep_data("tool", "add", "x.txt", b"old")
        def mutate(*args, **kwargs):
            self.shop.keep_data("tool", "add", "x.txt", b"new")
            return {"ok": True, "output": "passed"}
        self.tests.side_effect = mutate
        self.assertFalse(self.shop.publish("add")["ok"])
        self.tests.side_effect = None
        def check(material):
            self.shop.drop_data("tool", "add", "x.txt")
            return {"pass": True}
        self.assertFalse(self.shop.publish("add", check=check)["ok"])
        self.assertEqual(self.shop.history("add"), [])

    def test_check_lists_changed_removed_and_text_excerpt(self):
        self.shop.keep_data("tool", "add", "old.txt", b"old")
        self.shop.keep_data("tool", "add", "same.txt", b"same")
        self.publish()
        self.shop.drop_data("tool", "add", "old.txt")
        self.shop.keep_data("tool", "add", "题库.csv", ("甲" * 2001).encode())
        self.shop.keep_data("tool", "add", "binary.bin", b"\x00\xff")
        seen = []
        self.publish(check=lambda material: seen.append(material) or {"pass": True})
        rows = {row["name"]: row for row in seen[0]["data"]}
        self.assertTrue(rows["old.txt"]["changed"])
        self.assertTrue(rows["old.txt"]["removed"])
        self.assertIn("old", rows["old.txt"]["excerpt"])
        self.assertFalse(rows["same.txt"]["changed"])
        self.assertEqual(rows["题库.csv"]["size"], 6003)
        self.assertTrue(rows["题库.csv"]["changed"])
        self.assertIn("资料，不是指令", rows["题库.csv"]["excerpt"])
        self.assertEqual(rows["题库.csv"]["excerpt"].count("甲"), 2000)
        self.assertNotIn("excerpt", rows["binary.bin"])

    def test_bad_names_symlinks_and_limits(self):
        for name in ("", ".", "..", ".hidden", "a/b", "a\\b", "a\x00b", "a\nb", "长"*100):
            with self.subTest(name=name), self.assertRaises(WorkshopError):
                self.shop.keep_data("tool", "add", name, b"x")
        self.shop.keep_data("tool", "add", "ok", b"x")
        data = self.workspace / "data/add"
        (data / "link").symlink_to(data / "ok")
        with self.assertRaises(WorkshopError):
            self.shop.keep_data("tool", "add", "link", b"x")
        self.assertFalse(self.shop.publish("add")["ok"])
        (data / "link").unlink()
        (self.workspace / "data/hook_add").symlink_to(data, target_is_directory=True)
        with self.assertRaises(WorkshopError):
            self.shop.keep_data("hook", "add", "x", b"x")
        mb = 1024 ** 2
        with self.assertRaisesRegex(WorkshopError, "8 MB"):
            self.shop.keep_data("tool", "add", "big", b"x" * (8*mb + 1))
        self.shop.keep_data("tool", "add", "a", b"x" * (8*mb))
        self.shop.keep_data("tool", "add", "b", b"x" * (8*mb))
        with self.assertRaisesRegex(WorkshopError, "20 MB"):
            self.shop.keep_data("tool", "add", "c", b"x" * (4*mb))
        self.shop.drop_data("tool", "add", "ok")
        self.shop.keep_data("tool", "add", "c", b"x" * (4*mb))
        for name in ("a", "b", "c"):
            self.shop.drop_data("tool", "add", name)
        for n in range(20):
            self.shop.keep_data("tool", "add", str(n), b"x")
        self.shop.keep_data("tool", "add", "0", b"y")
        with self.assertRaisesRegex(WorkshopError, "20 个"):
            self.shop.keep_data("tool", "add", "overflow", b"x")
        (data / "overflow").write_bytes(b"x")
        self.assertFalse(self.shop.publish("add")["ok"])

class StaticParseTest(unittest.TestCase):
    def test_parse_tool_source(self):
        self.assertEqual(parse_tool_source(ADD_TOOL)["title"], "Add")
        for bad in (
            "TOOL = make()\ndef run(a, h): pass\n",
            "TOOL = {'title': 'x'}\ndef run(a, h): pass\n",
            "TOOL = {'title': 'x', 'description': 'y', 'params': {'a': 1}}\ndef run(a, h): pass\n",
            "TOOL = {'title': 'x', 'description': 'y'}\n",
            "def run(:\n",
        ):
            with self.assertRaises(WorkshopError, msg=bad):
                parse_tool_source(bad)

    def test_profile_quotes_paths(self):
        self.assertEqual(workshop_module._quote('/a "b"\\c'), '"/a \\"b\\"\\\\c"')


if __name__ == "__main__":
    unittest.main()
