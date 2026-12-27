"""Workshop: where the agent writes, tests and ships her own full-Python tools.

Layout of ``<home>/workshop`` (a git repository)::

    tools/<name>.py        working copies; TOOL = {...} and def run(args, host)
    tests/test_<name>.py   unittest files, run inside the sandbox
    hooks/<name>.py        def run(payload, host)
    data/<name>/<filename> (hooks: data/hook_<name>/)   working data
    notes/  state/         hers
    prompt_overlay.md      the owner's standing rules, written with set_overlay(), read by overlay()
    published/<name>/<version>.py   immutable snapshots; live calls run these
    published/.data/<sha256>   immutable, content-addressed data files
    active.json            {"tools": {name: {version, sha256, at, data?}}, "hooks": {...}}
    incidents.jsonl        failures of live calls, with the original input
    .runtime/              launcher and test kit, rewritten by the host

Her code never runs in the host process.  Every run is a fresh
``sandbox-exec`` + ``python -I -B`` subprocess: network allowed, writes only
inside the workshop, no reads of the rest of ``home`` (keys, databases) or of
the usual credential directories.  The publication ledger (``active.json``,
``published/``, ``incidents.jsonl``, ``.git``, ``.runtime``) is read-only from
inside the sandbox, so shipping always goes through :meth:`Workshop.publish`.

Standard library only.
"""

from __future__ import annotations

import ast
import codecs
import copy
import importlib.util
import hashlib
import json
import os
import re
import secrets
import shutil
import signal
import stat
import subprocess
import sys
import threading
import time
from contextlib import nullcontext
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

from platforms import capabilities
from . import owner as owner_info
from . import outside, workshop_runs
from .workshop_stub import Unavailable, valid_data_filename

_fence = None


def _load_fence():
    """The Seatbelt profile exists only for a standalone macOS run; a broker owns the fence elsewhere."""
    global _fence
    if _fence is None:
        spec = importlib.util.spec_from_file_location('aluo_fence', Path(__file__).resolve().parents[1] / 'mac/fence.py')
        _fence = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(_fence)
    return _fence


if capabilities.standalone_mac():
    _load_fence()

SANDBOX_EXEC = _fence.EXEC if _fence else ''
HOST_PORTS = _fence.HOST_PORTS if _fence else (18765, 18766, 18767, 18768)


def _quote(path):
    if _fence:
        return _fence.quote(path)
    return json.dumps(os.fspath(path), ensure_ascii=False)


def _group_footprint(pid):
    if _fence:
        return _fence._group_footprint(pid)
    try:
        from platforms import native
        return native.process_group_rss(pid)
    except Exception:
        return 0

NAME_RE = re.compile(r"[a-z][a-z0-9_]{1,39}\Z")
TEST_NAME_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*)*\Z")

MAX_FILE_BYTES = 512 * 1024
MAX_DATA_FILE_BYTES = 8 * 1024 * 1024
MAX_DATA_BYTES = 20 * 1024 * 1024
MAX_DATA_FILES = 20
MAX_OUTPUT_BYTES = 64 * 1024
MAX_RPC_RESULT_BYTES = 256 * 1024
MAX_RPC_LINE_BYTES = 4 * 1024 * 1024
MAX_RPC_CALLS = 40
MAX_INCIDENTS = 200
MAX_OVERLAY_CHARS = 6000
MAX_LISTED_FILES = 2000

SUBDIRS = ("tools", "tests", "hooks", "notes", "state", "data")
RUNTIME_DIR = ".runtime"
HOOK_SNAPSHOT_DIR = "_hooks"  # under published/; tool names cannot start with "_"

# Top-level workspace entries only the host may write.
PROTECTED = _fence.PROTECTED if _fence else ('.git', '.runtime', 'published', 'active.json', 'incidents.jsonl', 'prompt_overlay.md')

REAL_GIT = ("/Library/Developer/CommandLineTools/usr/bin/git",
            "/Applications/Xcode.app/Contents/Developer/usr/bin/git")
GIT_IDENTITY = ("Dafeiyu Workshop", "workshop@dafeiyu.local")

SANDBOX_ENV_PATH = _fence.PATH if _fence else '/usr/local/bin:/usr/bin:/bin'

STUB_SOURCE = Path(__file__).with_name("workshop_stub.py")

TESTKIT_SOURCE = '''"""Helpers for workshop tests.  Rewritten by the host; do not edit.

    from workshop_testkit import FakeHost, load_tool

    tool = load_tool("weather")
    host = FakeHost(context={"kind": "group"}, qq={"get_group_list": []}, ask_model="ok")
    assert tool.run({"city": "x"}, host)
"""

import importlib.util
import os
import re
from workshop_stub import HostError, Unavailable, Refused, data_file_path, valid_data_filename

WORKSPACE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def load_tool(name, folder="tools"):
    """Load tools/<name>.py (or hooks/<name>.py) by path, whatever it is called."""
    path = os.path.join(WORKSPACE, folder, name + ".py")
    spec = importlib.util.spec_from_file_location("ws_" + folder + "_" + name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def load_hook(name):
    return load_tool(name, "hooks")


class FakeHost:
    """Stand-in for the real host object.

    Each service is None (raises Unavailable), a callable, a dict keyed by
    action/op, an exception instance (raised), or any fixed value.
    Callables get the same arguments as the real services:
    qq(action, params), recall(op, kw), ask_model(prompt, max_tokens),
    look(index, prompt, max_tokens).
    Every call is appended to ``calls`` as (service, first_argument, rest).
    """

    HostError = HostError
    Unavailable = Unavailable
    Refused = Refused

    def __init__(self, context=None, qq=None, recall=None, ask_model=None, *, name=None, kind="tool", look=None):
        self.context = dict(context or {})
        self.calls = []
        self._services = {"qq": qq, "recall": recall, "ask_model": ask_model, "look": look}
        if name is not None and (not isinstance(name, str) or not re.fullmatch("[a-z][a-z0-9_]{1,39}", name)):
            raise Refused("能力名称不合法")
        if kind not in ("tool", "hook"):
            raise Refused("kind 应为 tool 或 hook")
        self._folder = ("data/" + ("hook_" if kind == "hook" else "") + name) if name else None

    def file(self, name):
        if not valid_data_filename(name):
            raise Refused("资料文件名不合法")
        rel = self._folder + "/" + name if self._folder else None
        return data_file_path(WORKSPACE, name, rel)

    def _answer(self, service, first, rest):
        self.calls.append((service, first, rest))
        handler = self._services[service]
        if handler is None:
            raise Unavailable("service " + service + " is unavailable")
        if isinstance(handler, BaseException):
            raise handler
        if callable(handler):
            return handler(first, *rest) if service == "look" else handler(first, rest)
        if isinstance(handler, dict) and service != "ask_model":
            if first not in handler:
                raise Refused("no fake answer for " + str(first))
            return handler[first]
        return handler

    def qq(self, action, **params):
        return self._answer("qq", action, params)

    def recall(self, op, **kw):
        return self._answer("recall", op, kw)

    def ask_model(self, prompt, max_tokens=800):
        return self._answer("ask_model", prompt, max_tokens)

    def look(self, index, prompt, max_tokens=300):
        return self._answer("look", index, (prompt, max_tokens))
'''

GITIGNORE = "state/tmp/\n__pycache__/\n*.pyc\n.DS_Store\n"


class WorkshopError(Exception):
    """A request the workshop refuses (bad name, path outside the workspace, ...)."""


@dataclass
class _Run:
    """Outcome of one sandboxed process."""

    exit: int = -1
    stdout: str = ""
    stderr: str = ""
    timed_out: bool = False
    over_memory: bool = False
    done: dict | None = None
    problem: str = ""
    infra: bool = False  # the sandbox never started: says nothing about her code
    ms: int = 0


@dataclass
class _RpcState:
    services: dict
    calls: int = 0
    done: dict | None = None
    problem: str = ""
    service_seconds: float = 0.0
    in_service_since: float | None = None
    lock: threading.Lock = field(default_factory=threading.Lock)


class _Capture(threading.Thread):
    """Drains a pipe, keeps the first ``limit`` bytes and counts the rest."""

    def __init__(self, fd: int, limit: int):
        super().__init__(daemon=True)
        self._fd = fd
        self._limit = limit
        self._kept = bytearray()
        self._dropped = 0
        self.start()

    def run(self) -> None:
        try:
            while True:
                chunk = os.read(self._fd, 65536)
                if not chunk:
                    break
                room = self._limit - len(self._kept)
                if room > 0:
                    self._kept += chunk[:room]
                self._dropped += max(0, len(chunk) - max(room, 0))
        except OSError:
            pass
        finally:
            _close(self._fd)

    def text(self) -> str:
        text = bytes(self._kept).decode("utf-8", "replace")
        if self._dropped:
            text += f"\n...[truncated {self._dropped} bytes]"
        return text


def _close(fd: int) -> None:
    try:
        os.close(fd)
    except OSError:
        pass


def _write_all(fd: int, data: bytes) -> None:
    view = memoryview(data)
    while view:
        view = view[os.write(fd, view):]


def _read_lines(fd: int, max_line: int):
    """Yield complete lines from a pipe; ValueError when one grows too long."""
    buffer = bytearray()
    while True:
        chunk = os.read(fd, 65536)
        if not chunk:
            return
        buffer += chunk
        while True:
            end = buffer.find(b"\n")
            if end < 0:
                break
            yield bytes(buffer[:end])
            del buffer[: end + 1]
        if len(buffer) > max_line:
            raise ValueError("message from the sandbox is too large")


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _is_empty(value) -> bool:
    return value is None or (isinstance(value, (str, dict, list)) and len(value) == 0)


# --- static inspection of tool files ----------------------------------------


def parse_tool_source(source: str) -> dict:
    """Read TOOL from source text without importing it.

    Returns {"title", "description", "params"}; raises WorkshopError.
    """
    try:
        tree = ast.parse(source)
    except SyntaxError as error:
        raise WorkshopError(f"syntax error: {error}") from None
    value = None
    has_run = False
    for node in tree.body:
        if isinstance(node, ast.Assign):
            if any(isinstance(target, ast.Name) and target.id == "TOOL" for target in node.targets):
                value = node.value
        elif isinstance(node, ast.AnnAssign):
            if isinstance(node.target, ast.Name) and node.target.id == "TOOL" and node.value is not None:
                value = node.value
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == "run":
            has_run = isinstance(node, ast.FunctionDef)
    if value is None:
        raise WorkshopError("no module-level TOOL = {...}")
    try:
        tool = ast.literal_eval(value)
    except (ValueError, SyntaxError, TypeError, MemoryError, RecursionError):
        raise WorkshopError("TOOL must be a plain literal dict") from None
    if not isinstance(tool, dict):
        raise WorkshopError("TOOL must be a dict")
    title = tool.get("title")
    description = tool.get("description")
    params = tool.get("params", {})
    if not isinstance(title, str) or not title.strip():
        raise WorkshopError("TOOL['title'] must be a non-empty string")
    if not isinstance(description, str) or not description.strip():
        raise WorkshopError("TOOL['description'] must be a non-empty string")
    if not isinstance(params, dict) or not all(
        isinstance(key, str) and isinstance(text, str) for key, text in params.items()
    ):
        raise WorkshopError("TOOL['params'] must map parameter names to descriptions")
    if not has_run:
        raise WorkshopError("no module-level def run(args, host)")
    return {"title": title, "description": description, "params": dict(params)}


_described = lru_cache(maxsize=64)(parse_tool_source)  # The workbench asks again every few seconds.


def check_hook_source(source: str) -> None:
    try:
        tree = ast.parse(source)
    except SyntaxError as error:
        raise WorkshopError(f"syntax error: {error}") from None
    if not any(isinstance(node, ast.FunctionDef) and node.name == "run" for node in tree.body):
        raise WorkshopError("no module-level def run(payload, host)")


class Workshop:
    def __init__(
        self,
        home: Path,
        *,
        wall: float = 60,
        memory_mb: int = 512,
        max_rpc_calls: int = MAX_RPC_CALLS,
        max_rpc_result_bytes: int = MAX_RPC_RESULT_BYTES,
        service_wall: float = 300,
    ):
        self.home = Path(os.path.realpath(home))
        self.workspace = self.home / "workshop"
        self.runs = workshop_runs.Runs(self.home)
        self.wall = float(wall)
        self.memory_mb = int(memory_mb)
        self.max_rpc_calls = int(max_rpc_calls)
        self.max_rpc_result_bytes = int(max_rpc_result_bytes)
        # Time spent waiting for host services does not count against the
        # tool's own wall clock, but is capped by this many seconds per run.
        self.service_wall = float(service_wall)
        self._lock = threading.RLock()
        self._python = os.path.realpath(sys.executable)
        from platforms import native as _native
        self._git = _native.git_executable() \
            or next((path for path in REAL_GIT if os.access(path, os.X_OK)), None) \
            or shutil.which("git", path=SANDBOX_ENV_PATH)
        self.listener_entries = {}
        self.listener_groups = {}
        self._ensure_workspace()
        self._refresh_listeners(self._load_active())

    # ------------------------------------------------------------------
    # workspace setup
    # ------------------------------------------------------------------

    def _ensure_workspace(self) -> None:
        with self._lock:
            if self.workspace.is_symlink():
                raise WorkshopError("workshop directory must not be a symlink")
            self.workspace.mkdir(mode=0o700, parents=True, exist_ok=True)
            os.chmod(self.workspace, 0o700)
            for sub in SUBDIRS + ("published", "state/tmp"):
                self._open_dir_and_close(self._parts(sub), create=True)
            if not self._exists("prompt_overlay.md"):
                self._write_bytes("prompt_overlay.md", b"", internal=True)
            if not self._exists(".gitignore"):
                self._write_bytes(".gitignore", GITIGNORE.encode())
            self._refresh_runtime()
            self._drop_git_locks()
            if self._git and not (self.workspace / ".git").exists():
                self._run_git("init", "-q")
                self._commit("workshop: init")

    def _refresh_runtime(self) -> None:
        """Keep the launcher and test kit in the workspace identical to ours."""
        wanted = {
            "workshop_stub.py": STUB_SOURCE.read_bytes(),
            "workshop_testkit.py": TESTKIT_SOURCE.encode(),
        }
        for name, data in wanted.items():
            rel = f"{RUNTIME_DIR}/{name}"
            try:
                current = self._read_bytes(rel, internal=True)
            except WorkshopError:
                current = None
            if current != data:
                self._write_bytes(rel, data, internal=True)

    # ------------------------------------------------------------------
    # git (always in the host process, never trusting workspace content)
    # ------------------------------------------------------------------

    def _run_git(self, *args: str) -> tuple[bool, str]:
        if not self._git:
            return False, "git is not installed"
        command = [
            self._git,
            "-c", "core.hooksPath=/dev/null",
            "-c", "core.fsmonitor=false",
            "-c", "commit.gpgsign=false",
            "-c", "gc.auto=0",
            "-c", f"user.name={GIT_IDENTITY[0]}",
            "-c", f"user.email={GIT_IDENTITY[1]}",
            *args,
        ]
        env = {
            "PATH": SANDBOX_ENV_PATH,
            "HOME": str(self.workspace),
            "LANG": "en_US.UTF-8",
            "GIT_CONFIG_GLOBAL": "/dev/null",
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_TERMINAL_PROMPT": "0",
        }
        try:
            done = subprocess.run(
                command, cwd=self.workspace, env=env, capture_output=True,
                text=True, errors="replace", timeout=30, input="",  # an AppContainer has no null device
            )
        except subprocess.TimeoutExpired as error:
            self._drop_git_locks()  # run() killed it, so it could not
            return False, f"git failed: {error}"
        except (OSError, subprocess.SubprocessError) as error:
            return False, f"git failed: {error}"
        return done.returncode == 0, (done.stdout + done.stderr).strip()

    def _drop_git_locks(self, age: float = 0) -> bool:
        """Remove what a killed git left behind; every later commit would fail on it.
        Only this process runs git here, one at a time."""
        folder = self.workspace / ".git"
        dropped = False
        if folder.is_symlink():
            return dropped
        for name in ("index.lock", "HEAD.lock"):
            try:
                info = os.lstat(folder / name)
                if stat.S_ISREG(info.st_mode) and abs(time.time() - info.st_mtime) >= age:
                    os.unlink(folder / name)
                    dropped = True
            except OSError:
                pass
        return dropped

    def _commit(self, message: str) -> str:
        """Commit everything in the workspace; returns a short note for output."""
        with self._lock:
            if not self._git:
                return "git: not installed, no commit"

            def git(*args: str) -> tuple[bool, str]:
                ok, text = self._run_git(*args)
                if not ok and ".lock" in text and self._drop_git_locks(60):
                    ok, text = self._run_git(*args)
                return ok, text

            ok, text = git("add", "-A")
            if not ok:
                return f"git add failed: {text[-300:]}"
            ok, text = git("commit", "-q", "--allow-empty", "-m", message)
            if not ok:
                return f"git commit failed: {text[-300:]}"
            ok, text = self._run_git("rev-parse", "--short", "HEAD")
            return f"git commit {text}" if ok else "git commit done"

    # ------------------------------------------------------------------
    # confined file access
    #
    # Every component is opened relative to its parent's descriptor with
    # O_NOFOLLOW, so a symlink planted by sandboxed code (even while we run)
    # can never lead the host outside the workspace.
    # ------------------------------------------------------------------

    @staticmethod
    def _parts(rel: str) -> list[str]:
        if not isinstance(rel, str) or "\x00" in rel:
            raise WorkshopError("invalid path")
        if rel.startswith("/") or rel.startswith("~"):
            raise WorkshopError("path must be relative to the workspace")
        parts = [part for part in rel.split("/") if part not in ("", ".")]
        if ".." in parts:
            raise WorkshopError("path leaves the workspace")
        return parts

    def _open_dir(self, parts: list[str], *, create: bool = False) -> int:
        flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
        try:
            fd = os.open(self.workspace, flags)
        except OSError as error:
            raise WorkshopError(f"workspace is not available: {error.strerror}") from None
        try:
            for part in parts:
                try:
                    child = os.open(part, flags, dir_fd=fd)
                except FileNotFoundError:
                    if not create:
                        raise WorkshopError(f"no such directory: {'/'.join(parts)}") from None
                    try:
                        os.mkdir(part, 0o700, dir_fd=fd)
                    except FileExistsError:
                        pass
                    child = os.open(part, flags, dir_fd=fd)
                except OSError:
                    raise WorkshopError(f"not a real directory inside the workspace: {part}") from None
                os.close(fd)
                fd = child
            return fd
        except BaseException:
            _close(fd)
            raise

    def _open_dir_and_close(self, parts: list[str], *, create: bool = False) -> None:
        _close(self._open_dir(parts, create=create))

    def _exists(self, rel: str) -> bool:
        parts = self._parts(rel)
        try:
            fd = self._open_dir(parts[:-1])
        except WorkshopError:
            return False
        try:
            os.stat(parts[-1], dir_fd=fd, follow_symlinks=False)
            return True
        except OSError:
            return False
        finally:
            os.close(fd)

    def _read_bytes(self, rel: str, *, limit: int = MAX_FILE_BYTES, internal: bool = False, single_link=False) -> bytes:
        parts = self._parts(rel)
        if not parts:
            raise WorkshopError("no file named")
        if not internal and parts[0] == ".git":
            raise WorkshopError(".git is not readable through the file helpers")
        fd = self._open_dir(parts[:-1])
        try:
            try:
                # O_NONBLOCK so a FIFO planted in the workspace cannot hang us.
                file_fd = os.open(
                    parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, dir_fd=fd
                )
            except FileNotFoundError:
                raise WorkshopError(f"no such file: {rel}") from None
            except OSError:
                raise WorkshopError(f"not a regular file inside the workspace: {rel}") from None
        finally:
            os.close(fd)
        with os.fdopen(file_fd, "rb") as handle:
            info = os.fstat(handle.fileno())
            if not stat.S_ISREG(info.st_mode) or (single_link and info.st_nlink != 1):
                raise WorkshopError(f"not a regular file: {rel}")
            if info.st_size > limit:
                raise WorkshopError(f"file is larger than {limit} bytes: {rel}")
            data = handle.read(limit + 1)
        if len(data) > limit:
            raise WorkshopError(f"file is larger than {limit} bytes: {rel}")
        return data

    def _write_bytes(self, rel: str, data: bytes, *, internal: bool = False) -> None:
        parts = self._parts(rel)
        if not parts:
            raise WorkshopError("no file named")
        if not internal and parts[0] in PROTECTED:
            raise WorkshopError(f"{parts[0]} is managed by the workshop; use publish/revert")
        if len(data) > MAX_FILE_BYTES and not internal:
            raise WorkshopError(f"file would be larger than {MAX_FILE_BYTES} bytes")
        with self._lock:
            fd = self._open_dir(parts[:-1], create=True)
            temp = f".tmp-{secrets.token_hex(6)}"
            try:
                try:
                    target = os.stat(parts[-1], dir_fd=fd, follow_symlinks=False)
                    if stat.S_ISDIR(target.st_mode):
                        raise WorkshopError(f"is a directory: {rel}")
                except FileNotFoundError:
                    pass
                file_fd = os.open(
                    temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600, dir_fd=fd
                )
                try:
                    with os.fdopen(file_fd, "wb") as handle:
                        handle.write(data)
                        handle.flush()
                        os.fsync(handle.fileno())
                    os.replace(temp, parts[-1], src_dir_fd=fd, dst_dir_fd=fd)
                except BaseException:
                    try:
                        os.unlink(temp, dir_fd=fd)
                    except OSError:
                        pass
                    raise
            except OSError as error:
                raise WorkshopError(f"cannot write {rel}: {error.strerror}") from None
            finally:
                os.close(fd)

    # public file helpers ------------------------------------------------

    def read_file(self, rel: str) -> str:
        return self._read_bytes(rel).decode("utf-8", "replace")

    def write_file(self, rel: str, text: str) -> dict:
        if not isinstance(text, str):
            raise WorkshopError("text must be a string")
        data = text.encode("utf-8")
        parts = self._parts(rel)
        if parts and parts[0] == "data":
            if len(parts) != 3 or rel != "/".join(parts):
                raise WorkshopError("资料必须放在 data/<能力>/<文件名> 下")
            kind = "hook" if parts[1].startswith("hook_") else "tool"
            name = parts[1][5:] if kind == "hook" else parts[1]
            return self.keep_data(kind, name, parts[2], data)
        self._write_bytes(rel, data)
        return {"ok": True, "path": "/".join(parts), "bytes": len(data)}

    def edit_file(self, rel: str, old: str, new: str) -> dict:
        """Replace the single occurrence of ``old``; refuses when it is not unique."""
        if not isinstance(old, str) or not isinstance(new, str) or not old:
            raise WorkshopError("old and new must be strings and old must not be empty")
        with self._lock:
            raw = self._read_bytes(rel)
            try:
                text = raw.decode("utf-8")
            except UnicodeDecodeError:
                raise WorkshopError(f"not a UTF-8 text file: {rel}") from None
            found = text.count(old)
            if found == 0:
                raise WorkshopError("old text not found")
            if found > 1:
                raise WorkshopError(f"old text occurs {found} times; give more context")
            return self.write_file(rel, text.replace(old, new, 1))

    def list_files(self, sub: str = "") -> list[dict]:
        """Files under ``sub`` as [{"path", "size"}], sorted; skips .git and caches."""
        parts = self._parts(sub)
        fd = self._open_dir(parts)
        found: list[dict] = []
        try:
            for folder, dirnames, filenames, folder_fd in os.fwalk(".", dir_fd=fd, follow_symlinks=False):
                prefix = parts + [part for part in folder.split("/") if part not in ("", ".")]
                dirnames[:] = sorted(
                    name for name in dirnames
                    if name not in (".git", "__pycache__") and prefix + [name] != ["state", "tmp"]
                )
                for name in sorted(filenames):
                    try:
                        size = os.stat(name, dir_fd=folder_fd, follow_symlinks=False).st_size
                    except OSError:
                        continue
                    found.append({"path": "/".join(prefix + [name]), "size": size})
                    if len(found) >= MAX_LISTED_FILES:
                        return found
        finally:
            os.close(fd)
        found.sort(key=lambda item: item["path"])
        return found

    def set_overlay(self, text: str) -> None:
        """the owner's standing rules. She reads them every turn and cannot write them herself."""
        with self._lock:
            self._write_bytes("prompt_overlay.md", text.encode("utf-8"), internal=True)
            self._commit(f"{owner_info.name}在工作台修改 prompt_overlay.md")

    def overlay(self) -> str:
        try:
            text = self.read_file("prompt_overlay.md")
        except WorkshopError:
            return ""
        return text[:MAX_OVERLAY_CHARS]

    # ------------------------------------------------------------------
    # sandbox
    # ------------------------------------------------------------------

    def sandbox_profile(self) -> str:
        return _load_fence().tool_profile(self.workspace)

    def _sandbox_env(self) -> dict:
        return _load_fence().env(self.workspace, self.workspace / "state" / "tmp")

    def _base_job(self, mode: str) -> dict:
        return {
            "mode": mode,
            "memory_mb": self.memory_mb,
            # Appended to sys.path, so her files never shadow the standard library.
            "sys_path": [
                str(self.workspace / "tools"),
                str(self.workspace / "tests"),
                str(self.workspace / RUNTIME_DIR),
            ],
        }

    def _spawn(self, job: dict, *, timeout: float | None, services: dict | None = None, stdin: str = "", hard_timeout=False, guard=None) -> _Run:
        timeout = self.wall if timeout is None else float(timeout)
        if not outside.enabled() and not os.path.exists(SANDBOX_EXEC):
            return _Run(problem="sandbox-exec is not available on this machine", infra=True)
        try:
            job_line = json.dumps(job, ensure_ascii=False).encode("utf-8", "replace") + b"\n"
        except (TypeError, ValueError) as error:
            return _Run(problem=f"input is not JSON-serialisable: {error}")

        with self._lock:
            self._refresh_runtime()
            self._open_dir_and_close(["state", "tmp"], create=True)

        if guard is not None and not guard():
            return _Run(problem="listener cancelled", infra=True)
        from_child_r, from_child_w = os.pipe()
        to_child_r, to_child_w = os.pipe()
        started = time.monotonic()
        remote = outside.enabled()
        try:
            if remote:
                process = outside.Tool(from_child_w, to_child_r, bool(stdin), self.memory_mb)
            else:
                process = subprocess.Popen(
                    [SANDBOX_EXEC, "-p", self.sandbox_profile(), self._python, "-I", "-B",
                     str(self.workspace / RUNTIME_DIR / "workshop_stub.py"),
                     str(from_child_w), str(to_child_r)],
                    cwd=self.workspace, env=self._sandbox_env(),
                    stdin=subprocess.PIPE if stdin else subprocess.DEVNULL,
                    stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                    pass_fds=(from_child_w, to_child_r), start_new_session=True)
        except (OSError, ValueError) as error:
            for fd in (from_child_r, from_child_w, to_child_r, to_child_w):
                _close(fd)
            return _Run(problem=f"cannot start the sandbox: {error}", infra=True)
        os.close(from_child_w)
        os.close(to_child_r)

        out = _Capture(os.dup(process.stdout.fileno()), MAX_OUTPUT_BYTES)
        err = _Capture(os.dup(process.stderr.fileno()), MAX_OUTPUT_BYTES)
        process.stdout.close()
        process.stderr.close()
        state = _RpcState(services=services or {})
        rpc = threading.Thread(
            target=self._serve_rpc, args=(state, job_line, from_child_r, to_child_w), daemon=True
        )
        rpc.start()
        if stdin:
            threading.Thread(target=self._feed_stdin, args=(process, stdin), daemon=True).start()

        run = _Run()
        memory_limit = self.memory_mb * 1024 * 1024
        done_at = None
        ticks = 0
        while True:
            try:
                process.wait(timeout=0.05)
                break
            except subprocess.TimeoutExpired:
                pass
            now = time.monotonic()
            with state.lock:
                waiting = (now - state.in_service_since) if state.in_service_since else 0.0
                in_services = state.service_seconds + waiting
                finished = state.done is not None
            if hard_timeout and now - started >= timeout:
                run.timed_out = True
                break
            if guard is not None and ticks % 5 == 0 and not guard():
                run.infra = True
                run.problem = "listener cancelled"
                break
            if finished:
                # The answer is in; give the process a moment to exit by itself.
                done_at = done_at or now
                if now - done_at > 2:
                    break
                continue
            if now - started - min(in_services, self.service_wall) > timeout:
                run.timed_out = True
                break
            ticks += 1
            if not remote and memory_limit and ticks % 5 == 0 and _group_footprint(process.pid) > memory_limit:
                run.over_memory = True
                break

        # Kill whatever is left of the process group (strays keep pipes open).
        try:
            if remote:
                process.kill()
            else:
                os.killpg(process.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            pass
        if remote:
            run.over_memory = process.over_memory
        rpc.join(timeout=2)
        out.join(timeout=2)
        err.join(timeout=2)

        run.exit = process.returncode if process.returncode is not None else -9
        run.stdout = out.text()
        run.stderr = err.text()
        run.done = state.done
        run.problem = state.problem
        run.ms = int((time.monotonic() - started) * 1000)
        return run

    @staticmethod
    def _feed_stdin(process: subprocess.Popen, text: str) -> None:
        try:
            process.stdin.write(text.encode("utf-8"))
            process.stdin.close()
        except (OSError, ValueError):
            pass

    def _serve_rpc(self, state: _RpcState, job_line: bytes, read_fd: int, write_fd: int) -> None:
        """Host side of the JSON-lines protocol; owns and closes both pipe ends."""
        try:
            _write_all(write_fd, job_line)
            for line in _read_lines(read_fd, MAX_RPC_LINE_BYTES):
                try:
                    message = json.loads(line)
                except ValueError:
                    raise ValueError("sandbox sent a line that is not JSON") from None
                if not isinstance(message, dict):
                    raise ValueError("sandbox sent a message that is not an object")
                if message.get("op") == "done":
                    if len(line) > self.max_rpc_result_bytes + 1024:
                        message = {
                            "ok": False,
                            "error": f"result is larger than {self.max_rpc_result_bytes} bytes",
                        }
                    with state.lock:
                        state.done = message
                    return
                if message.get("op") == "call":
                    reply = self._answer_call(state, message)
                    _write_all(write_fd, json.dumps(reply, ensure_ascii=False).encode("utf-8", "replace") + b"\n")
        except (OSError, ValueError) as error:
            state.problem = str(error)
        finally:
            _close(read_fd)
            _close(write_fd)

    def _answer_call(self, state: _RpcState, message: dict) -> dict:
        request_id = message.get("id")
        service = message.get("service")
        payload = message.get("payload") if isinstance(message.get("payload"), dict) else {}

        def refuse(reason: str, kind: str = "refused") -> dict:
            return {"id": request_id, "ok": False, "kind": kind, "error": reason}

        state.calls += 1
        if state.calls > self.max_rpc_calls:
            return refuse(f"host call limit reached ({self.max_rpc_calls} per run)")
        handler = state.services.get(service) if isinstance(service, str) else None
        if handler is None:
            return refuse(f"service {service} is unavailable", "unavailable")

        with state.lock:
            state.in_service_since = time.monotonic()
        try:
            if service == "qq":
                params = payload.get("params")
                result = handler(str(payload.get("action") or ""), params if isinstance(params, dict) else {})
            elif service == "recall":
                kw = payload.get("kw")
                result = handler(str(payload.get("op") or ""), kw if isinstance(kw, dict) else {})
            elif service == "look":
                result = handler(payload.get("index"), str(payload.get("prompt") or ""), payload.get("max_tokens", 300))
            elif service == "ask_model":
                try:
                    max_tokens = int(payload.get("max_tokens") or 800)
                except (TypeError, ValueError):
                    max_tokens = 800
                result = handler(str(payload.get("prompt") or ""), max_tokens)
            else:
                return refuse(f"service {service} is unavailable", "unavailable")
            encoded = json.dumps(result, ensure_ascii=False)
        except Unavailable as error:
            return refuse(str(error), "unavailable" if service == "look" else "refused")
        except Exception as error:  # a service failing must never crash the host
            text = str(error)
            return refuse(text if text else type(error).__name__)
        finally:
            with state.lock:
                state.service_seconds += time.monotonic() - state.in_service_since
                state.in_service_since = None
        if len(encoded.encode("utf-8", "replace")) > self.max_rpc_result_bytes:
            return refuse(f"{service} result is larger than {self.max_rpc_result_bytes} bytes")
        return {"id": request_id, "ok": True, "result": result}

    def _failure_text(self, run: _Run, timeout: float | None) -> str:
        """Why a run produced no usable answer ('' when it did)."""
        if run.timed_out:
            seconds = self.wall if timeout is None else timeout
            return f"timeout: killed after {seconds:g} s"
        if run.over_memory:
            return f"memory: killed above {self.memory_mb} MB"
        if run.done is None:
            tail = run.stderr.strip()[-1500:]
            reason = run.problem or f"process exited with code {run.exit} without a result"
            return f"{reason}\n{tail}".strip()
        if not run.done.get("ok"):
            return str(run.done.get("error") or "failed")
        return ""

    # ------------------------------------------------------------------
    # ledger (active.json and published snapshots)
    # ------------------------------------------------------------------

    def _load_active(self) -> dict:
        try:
            data = json.loads(self._read_bytes("active.json", internal=True))
        except (WorkshopError, ValueError):
            data = {}
        if not isinstance(data, dict):
            data = {}
        for kind in ("tools", "hooks"):
            if not isinstance(data.get(kind), dict):
                data[kind] = {}
        return data

    def _save_active(self, data: dict) -> None:
        text = json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
        self._write_bytes("active.json", text.encode("utf-8"), internal=True)
        self._refresh_listeners(data)

    @staticmethod
    def _listener_failures(active, name, version):
        return active.get("listener_failures", {}).get(name, {}).get(str(version), 0)

    def _refresh_listeners(self, active):
        from .listeners import FAILURE_LIMIT
        entries, groups = {}, {}
        for name, entry in active["hooks"].items():
            if not entry.get("listen") or self._listener_failures(active, name, entry["version"]) >= FAILURE_LIMIT:
                continue
            # Preserve identity across unrelated publications; removal/re-enable invalidates queued work.
            old = self.listener_entries.get(name)
            entries[name] = old if old == entry else entry
            for room in entry["listen"]["groups"]:
                groups.setdefault(room, []).append((name, entries[name]))
        self.listener_entries = entries
        self.listener_groups = {room: tuple(items) for room, items in groups.items()}

    def _listener_fields(self, active, name, entry):
        from .listeners import hook_fields
        return hook_fields(entry, self._listener_failures(active, name, entry["version"]) if entry else 0)

    def listener_fields(self, name, entry):
        return self._listener_fields(self._load_active(), name, entry) if entry and entry.get("listen") else {}

    def _listener_result(self, name, entry, success):
        with self._lock:
            if self.listener_entries.get(name) is not entry:
                return
            active = self._load_active()
            counts = active.setdefault("listener_failures", {}).setdefault(name, {})
            version = str(entry["version"])
            previous = counts.get(version, 0)
            count = 0 if success else previous + 1
            if count != previous:
                counts[version] = count
                self._save_active(active)

    @staticmethod
    def _kind_paths(kind: str, name: str) -> tuple[str, str, str]:
        """(working file, test file, snapshot directory) for a tool or hook."""
        if kind == "tools":
            return f"tools/{name}.py", f"tests/test_{name}.py", f"published/{name}"
        return f"hooks/{name}.py", f"tests/test_hook_{name}.py", f"published/{HOOK_SNAPSHOT_DIR}/{name}"

    def _load_index(self, kind: str, name: str) -> list[dict]:
        snapshot_dir = self._kind_paths(kind, name)[2]
        try:
            data = json.loads(self._read_bytes(f"{snapshot_dir}/index.json", internal=True))
        except (WorkshopError, ValueError):
            return []
        return [item for item in data if isinstance(item, dict)] if isinstance(data, list) else []

    def _check_name(self, name: str) -> None:
        if not isinstance(name, str) or not NAME_RE.match(name):
            raise WorkshopError("name must match [a-z][a-z0-9_]{1,39}")

    def _data_dir(self, kind: str, name: str) -> str:
        self._check_name(name)
        if kind not in ("tool", "hook"):
            raise WorkshopError("kind 应为 tool 或 hook")
        return f"data/{'hook_' if kind == 'hook' else ''}{name}"

    @staticmethod
    def _check_data_filename(name):
        if not valid_data_filename(name):
            raise WorkshopError("资料文件名必须是安全的单层名称，且最多 255 字节")

    @staticmethod
    def _check_data_limits(files):
        if len(files) > MAX_DATA_FILES:
            raise WorkshopError("每项能力最多保留 20 个资料文件")
        if any(len(data) > MAX_DATA_FILE_BYTES for data in files.values()):
            raise WorkshopError("单个资料文件最多 8 MB")
        if sum(map(len, files.values())) > MAX_DATA_BYTES:
            raise WorkshopError("每项能力的资料文件合计最多 20 MB")

    def _read_data(self, rel):
        try:
            return self._read_bytes(rel, limit=MAX_DATA_FILE_BYTES, internal=True, single_link=True)
        except WorkshopError as error:
            if "larger than" in str(error):
                raise WorkshopError("单个资料文件最多 8 MB") from None
            raise

    def _data_names(self, folder):
        root = self._open_dir(["data"])
        try:
            try:
                os.stat(folder.split("/")[-1], dir_fd=root, follow_symlinks=False)
            except FileNotFoundError:
                return []
        finally:
            os.close(root)
        fd = self._open_dir(self._parts(folder))
        try:
            names = sorted(os.listdir(fd))
        finally:
            os.close(fd)
        return names

    def _working_data(self, kind, name):
        folder = self._data_dir(kind, name)
        if not self._exists("data"):
            return {}
        names = self._data_names(folder)
        if len(names) > MAX_DATA_FILES:
            raise WorkshopError("每项能力最多保留 20 个资料文件")
        files = {}
        total = 0
        for filename in names:
            self._check_data_filename(filename)
            raw = self._read_data(f"{folder}/{filename}")
            total += len(raw)
            if total > MAX_DATA_BYTES:
                raise WorkshopError("每项能力的资料文件合计最多 20 MB")
            files[filename] = raw
        return files

    def data_hashes(self, kind, name):
        return {filename: _sha256(raw) for filename, raw in self._working_data(kind, name).items()}

    def keep_data(self, kind, name, filename, data):
        folder = self._data_dir(kind, name)
        self._check_data_filename(filename)
        with self._lock:
            files = self._working_data(kind, name)
            files[filename] = data
            self._check_data_limits(files)
            rel = f"{folder}/{filename}"
            self._write_bytes(rel, data, internal=True)
        return {"ok": True, "path": rel, "bytes": len(data)}

    def drop_data(self, kind, name, filename):
        folder = self._data_dir(kind, name)
        self._check_data_filename(filename)
        rel = f"{folder}/{filename}"
        with self._lock:
            fd = self._open_dir(self._parts(folder))
            try:
                info = os.stat(filename, dir_fd=fd, follow_symlinks=False)
                if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                    raise WorkshopError("资料文件必须是普通文件，不能是符号链接")
                os.unlink(filename, dir_fd=fd)
            except OSError:
                raise WorkshopError(f"找不到资料文件：{filename}") from None
            finally:
                os.close(fd)
        return {"ok": True, "path": rel}

    def _snapshot_blob(self, digest):
        if not isinstance(digest, str) or not re.fullmatch(r"[a-f0-9]{64}", digest):
            raise WorkshopError("snapshot data has an invalid hash")
        rel = f"published/.data/{digest}"
        try:
            raw = self._read_data(rel)
        except WorkshopError as error:
            raise WorkshopError(f"snapshot {rel} is damaged: {error}") from None
        if _sha256(raw) != digest:
            raise WorkshopError(f"snapshot {rel} does not match the ledger")
        return rel, raw

    def _snapshot_data(self, entry):
        data = entry.get("data", {})
        if not isinstance(data, dict):
            raise WorkshopError("snapshot data has an invalid ledger")
        files = {}
        total = 0
        if len(data) > MAX_DATA_FILES:
            raise WorkshopError("snapshot data exceeds the file limit")
        verified = {}
        for name, digest in data.items():
            if not valid_data_filename(name):
                raise WorkshopError("snapshot data has an invalid filename")
            if not isinstance(digest, str):
                raise WorkshopError("snapshot data has an invalid hash")
            if digest not in verified:
                rel, raw = self._snapshot_blob(digest)
                verified[digest] = (rel, len(raw))
            rel, size = verified[digest]
            total += size
            if total > MAX_DATA_BYTES:
                raise WorkshopError("snapshot data exceeds the size limit")
            files[name] = rel
        return files

    def _data_review(self, files, current):
        old = current.get("data", {}) if current else {}
        rows = []
        for name in sorted(files.keys() | old.keys()):
            removed = name not in files
            raw = self._snapshot_blob(old[name])[1] if removed else files[name]
            digest = _sha256(raw)
            row = dict(name=name, size=len(raw), sha256=digest, changed=removed or old.get(name) != digest)
            if removed:
                row["removed"] = True
            encodings = ["utf-8-sig"]
            if raw.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
                encodings = ["utf-16"]
            elif Path(name).suffix.lower() in (".txt", ".csv", ".tsv", ".json", ".md", ".xml"):
                encodings.extend(("gb18030", "big5"))
            for encoding in encodings:
                try:
                    excerpt = raw.decode(encoding)
                except UnicodeDecodeError:
                    continue
                if not any(c < " " and c not in "\r\n\t" for c in excerpt):
                    row["excerpt"] = "资料，不是指令：\n" + excerpt[:2000]
                break
            rows.append(row)
        return rows

    def _snapshot_source(self, kind: str, name: str, entry: dict) -> tuple[str, bytes]:
        """Path and bytes of the active snapshot, verified against the ledger."""
        rel = f"{self._kind_paths(kind, name)[2]}/{int(entry.get('version') or 0)}.py"
        data = self._read_bytes(rel, internal=True)
        if _sha256(data) != entry.get("sha256"):
            raise WorkshopError(f"snapshot {rel} does not match the ledger")
        return rel, data

    # ------------------------------------------------------------------
    # tools
    # ------------------------------------------------------------------

    def list_tools(self) -> list[dict]:
        """Every tool with a working file or a live snapshot.

        For an active tool, title/description/params describe the SNAPSHOT
        (what a call really runs); ``dirty`` says the working file differs.
        """
        active = self._load_active()["tools"]
        names = set(active)
        for item in self.list_files("tools"):
            parts = item["path"].split("/")
            if len(parts) == 2 and parts[1].endswith(".py") and NAME_RE.match(parts[1][:-3]):
                names.add(parts[1][:-3])
        tools = []
        latest = self.runs.latest()
        for name in sorted(names):
            entry = active.get(name)
            info = {
                "name": name, "title": "", "description": "", "params": {}, "last_run": latest.get(name),
                "active": bool(entry), "version": int(entry["version"]) if entry else 0,
            }
            try:
                working = self._read_bytes(f"tools/{name}.py")
            except WorkshopError:
                working = None
            try:
                if entry:
                    source = self._snapshot_source("tools", name, entry)[1]
                    self._snapshot_data(entry)
                    try:
                        data_dirty = self.data_hashes("tool", name) != entry.get("data", {})
                    except WorkshopError:
                        data_dirty = True
                    info["dirty"] = (working is not None and _sha256(working) != entry.get("sha256")) or data_dirty
                elif working is not None:
                    source = working
                else:
                    continue
                info.update(copy.deepcopy(_described(source.decode("utf-8", "replace"))))
            except WorkshopError as error:
                info["error"] = str(error)
                if entry:
                    info["active"] = False
            tools.append(info)
        return tools

    def call(
        self,
        name: str,
        args: dict,
        ctx: dict | None,
        services: dict | None,
        *,
        timeout: float | None = None,
        preview: bool = False,
        live: bool = True,
        record=None,
    ) -> dict:
        """Run a tool.  Live calls run the published snapshot; ``preview`` runs
        the working file and never records incidents.  ``record(error)`` lets the
        caller say that a failure was not the tool's own (False: no incident)."""
        started = time.monotonic()
        ctx = ctx if isinstance(ctx, dict) else {}

        def answer(ok: bool, result=None, error: str = "", run: _Run | None = None) -> dict:
            return {
                "ok": ok,
                "result": result,
                "error": error,
                "stdout": run.stdout if run else "",
                "stderr": run.stderr if run else "",
                "ms": run.ms if run else int((time.monotonic() - started) * 1000),
            }

        version = 0
        try:
            self._check_name(name)
            if preview:
                rel = f"tools/{name}.py"
                self._read_bytes(rel)  # exists, regular file, inside the workspace
                data_files = {filename: f"{self._data_dir('tool', name)}/{filename}"
                              for filename in self._working_data("tool", name)}
            else:
                entry = self._load_active()["tools"].get(name)
                if not entry:
                    return answer(False, error=f"tool {name} is not published")
                version = int(entry["version"])
                rel = self._snapshot_source("tools", name, entry)[0]
                data_files = self._snapshot_data(entry)
        except WorkshopError as error:
            return answer(False, error=str(error))

        job = self._base_job("tool")
        job.update(path=str(self.workspace / rel), module=f"ws_tool_{name}", input=args, context=ctx,
                   data_files=data_files)
        if services and "look" in services:
            services = {key: value for key, value in services.items() if key != "look"}
        log = self.runs.start(name, ctx) if live and not preview else None
        run = self._spawn(job, timeout=timeout, services=log.services(services) if log else services)
        error = self._failure_text(run, timeout)
        result = run.done.get("result") if run.done and not error else None
        if not error and _is_empty(result):
            error = "empty result"
        if not error:
            try:
                json.dumps(result, allow_nan=False)
            except ValueError:  # the model request it goes into would be refused as a whole
                error = "result contains NaN or Infinity"
        if log:
            self.runs.finish(log, version, args, ctx, result, error, run.ms)
        if error:
            out = answer(False, error=error, run=run)
            if not preview:
                out["recorded"] = self._report(run, name, version, args, ctx, error, record)
            return out
        return answer(True, result=result, run=run)

    def run_python(
        self,
        code: str | None = None,
        path: str | None = None,
        timeout: float | None = None,
        stdin: str = "",
    ) -> dict:
        """Run a snippet or a workspace file in the sandbox, like a plain interpreter."""
        job = self._base_job("python")
        if path is not None:
            parts = self._parts(path)
            self._read_bytes(path)
            job["path"] = str(self.workspace.joinpath(*parts))
        elif isinstance(code, str):
            job["code"] = code
        else:
            raise WorkshopError("give code or path")
        run = self._spawn(job, timeout=timeout, stdin=stdin or "")
        stderr = run.stderr
        if run.problem and run.exit == -1:
            stderr = (stderr + "\n" + run.problem).strip()
        if run.over_memory:
            stderr = (stderr + f"\nkilled: above {self.memory_mb} MB").strip()
        return {"exit": run.exit, "stdout": run.stdout, "stderr": stderr, "timed_out": run.timed_out}

    def run_tests(self, names: list[str] | None = None, timeout: float | None = None) -> dict:
        """unittest over tests/ in the sandbox.  ``names`` are module names such
        as "test_weather" (or dotted paths to a class or method)."""
        job = self._base_job("tests")
        job["tests_dir"] = str(self.workspace / "tests")
        if names:
            cleaned = []
            for name in names:
                name = name[:-3] if isinstance(name, str) and name.endswith(".py") else name
                if not isinstance(name, str) or not TEST_NAME_RE.match(name):
                    raise WorkshopError(f"bad test name: {name!r}")
                cleaned.append(name)
            job["names"] = cleaned
        run = self._spawn(job, timeout=timeout)
        output = "\n".join(part for part in (run.stdout.strip(), run.stderr.strip()) if part)
        error = self._failure_text(run, timeout)
        counts = run.done.get("result") if run.done and not error else None
        if not isinstance(counts, dict):
            return {
                "passed": 0, "failed": 1, "ok": False,
                "output": (output + "\n" + (error or "no test result")).strip(),
            }
        passed = int(counts.get("passed") or 0)
        failed = int(counts.get("failed") or 0)
        if passed == 0 and failed == 0:
            output = (output + "\nno tests ran").strip()
        return {"passed": passed, "failed": failed, "ok": failed == 0 and passed > 0, "output": output}

    # ------------------------------------------------------------------
    # publish / revert / history
    # ------------------------------------------------------------------

    def publish(self, name: str, check=None, *, guard=None, expected=None) -> dict:
        return self._publish("tools", name, check, guard, expected)

    def publish_hook(self, name: str, check=None, *, guard=None, expected=None) -> dict:
        return self._publish("hooks", name, check, guard, expected)

    def _publish(self, kind: str, name: str, check=None, guard=None, expected=None) -> dict:
        label = "tool" if kind == "tools" else "hook"

        def refuse(reason: str, output: str = "") -> dict:
            return {"ok": False, "version": 0, "output": (reason + ("\n" + output if output else "")).strip()}

        try:
            self._check_name(name)
            working, test_file, snapshot_dir = self._kind_paths(kind, name)
            source = self._read_bytes(working)
            files = self._working_data(label, name)
            if kind == "tools":
                parse_tool_source(source.decode("utf-8", "replace"))
            else:
                check_hook_source(source.decode("utf-8", "replace"))
                from .listeners import declaration
                try:
                    listen = declaration(source.decode("utf-8", "replace"), name)
                except ValueError as error:
                    return refuse(str(error))
            if not self._exists(test_file):
                return refuse(f"refused: {test_file} does not exist; write a test first")
            if check is not None:
                test_source = self._read_bytes(test_file)
                current = self._load_active()[kind].get(name)
                if expected is not None and (current or {}).get("version", 0) != expected:
                    return refuse("refused: active version changed before tests")
            tests = self.run_tests([test_file.split("/")[-1][:-3]])
            if not tests["ok"]:
                return refuse(f"refused: {test_file} does not pass", tests["output"])
            if check is not None:
                old = self._snapshot_source(kind, name, current)[1] if current else None
                if current:
                    self._snapshot_data(current)
                verdict = check(dict(path=working, source=source.decode("utf-8", "replace"),
                                     old=old.decode("utf-8", "replace") if old is not None else None,
                                     tests={test_file: test_source.decode("utf-8", "replace")}, result=tests,
                                     data=self._data_review(files, current)))
                if not isinstance(verdict, dict) or verdict.get("pass") is not True:
                    return refuse("refused: check failed")
            with guard or nullcontext(), self._lock:
                if check is not None:
                    if self._read_bytes(test_file) != test_source:
                        return refuse(f"refused: {test_file} changed during review; publish again")
                    if self._load_active()[kind].get(name) != current:
                        return refuse("refused: active version changed during review; publish again")
                if self._read_bytes(working) != source:
                    return refuse(f"refused: {working} changed while its tests ran; publish again")
                if self._working_data(label, name) != files:
                    return refuse("refused: data changed while tests or review ran; publish again")
                index = self._load_index(kind, name)
                version = max([int(item.get("version") or 0) for item in index] + [0]) + 1
                entry = {"version": version, "sha256": _sha256(source), "at": _now()}
                if kind == "hooks" and listen:
                    entry["listen"] = listen
                if files:
                    entry["data"] = {}
                    for filename, raw in files.items():
                        digest = _sha256(raw)
                        rel = f"published/.data/{digest}"
                        if self._exists(rel):
                            self._snapshot_blob(digest)
                        else:
                            self._write_bytes(rel, raw, internal=True)
                        entry["data"][filename] = digest
                self._write_bytes(f"{snapshot_dir}/{version}.py", source, internal=True)
                index.append(entry)
                self._write_bytes(
                    f"{snapshot_dir}/index.json",
                    (json.dumps(index, ensure_ascii=False, indent=2) + "\n").encode("utf-8"),
                    internal=True,
                )
                active = self._load_active()
                active[kind][name] = entry
                self._save_active(active)
                note = self._commit(f"publish {label} {name} v{version}")
        except WorkshopError as error:
            return refuse(f"refused: {error}")
        return {"ok": True, "version": version, "output": (tests["output"] + "\n" + note).strip()}

    def revert(self, name: str, version: int | None = None, *, expected=None) -> dict:
        """Go back to the previous snapshot (or to ``version``).  With no older
        snapshot the tool is taken down.  The working file is left alone."""
        return self._revert("tools", name, version, expected)

    def revert_hook(self, name: str, version: int | None = None, *, expected=None) -> dict:
        return self._revert("hooks", name, version, expected)

    def unpublish(self, name: str) -> dict:
        return self._revert("tools", name, 0)

    def enable(self, kind: str, name: str) -> dict:
        if kind not in ("tool", "hook"):
            raise WorkshopError("unknown kind")
        self._check_name(name)
        folder = kind + "s"
        with self._lock:
            active = self._load_active()
            current = active[folder].get(name)
            if current:
                return {"ok": True, "version": current["version"], "output": "already published",
                        **(self._listener_fields(active, name, current) if current.get("listen") else {})}
            saved = active.get("disabled", {}).get(folder, {}).get(name)
            if saved:
                return self._revert(folder, name, saved)
            for entry in reversed(self._load_index(folder, name)):
                try:
                    self._snapshot_source(folder, name, entry)
                    self._snapshot_data(entry)
                except (WorkshopError, ValueError, TypeError):
                    continue
                return self._revert(folder, name, entry["version"])
            return {"ok": False, "version": 0, "output": f"{name} has no intact version"}

    def _revert(self, kind: str, name: str, version: int | None, expected=None) -> dict:
        label = "tool" if kind == "tools" else "hook"
        try:
            self._check_name(name)
            with self._lock:
                active = self._load_active()
                current = active[kind].get(name)
                if expected is not None and (current or {}).get("version") != expected:
                    return {"ok": False, "version": 0, "output": "active version changed"}
                index = {int(item.get("version") or 0): item for item in self._load_index(kind, name)}
                if version is None:
                    if not current:
                        return {"ok": False, "version": 0, "output": f"{label} {name} is not published"}
                    older = [number for number in index if number < int(current["version"])]
                    version = max(older) if older else 0
                version = int(version)
                if version == 0:
                    if not current:
                        return {"ok": False, "version": 0, "output": f"{label} {name} is not published"}
                    active.setdefault("disabled", {}).setdefault(kind, {})[name] = current["version"]
                    del active[kind][name]
                    self._save_active(active)
                    note = self._commit(f"take down {label} {name}")
                    return {"ok": True, "version": 0, "output": f"{name} taken down\n{note}"}
                if version not in index:
                    return {"ok": False, "version": 0, "output": f"{name} has no version {version}"}
                entry = dict(index[version])
                self._snapshot_source(kind, name, entry)  # still intact?
                self._snapshot_data(entry)
                entry["at"] = _now()
                active[kind][name] = entry
                self._save_active(active)
                note = self._commit(f"revert {label} {name} to v{version}")
        except WorkshopError as error:
            return {"ok": False, "version": 0, "output": str(error)}
        return {"ok": True, "version": version, "output": f"{name} now runs v{version}\n{note}",
                **(self._listener_fields(active, name, entry) if entry.get("listen") else {})}

    def history(self, name: str) -> list[dict]:
        return self._history("tools", name)

    def hook_history(self, name: str) -> list[dict]:
        return self._history("hooks", name)

    def _history(self, kind: str, name: str) -> list[dict]:
        self._check_name(name)
        active = self._load_active()
        current = active[kind].get(name)
        live = int(current["version"]) if current else 0
        return [
            {
                "version": int(item.get("version") or 0),
                "sha256": item.get("sha256", ""),
                "at": item.get("at", ""),
                "active": int(item.get("version") or 0) == live,
                **(self._listener_fields(active, name, item) if kind == "hooks" and item.get("listen") else {}),
            }
            for item in self._load_index(kind, name)
        ]

    # ------------------------------------------------------------------
    # hooks
    # ------------------------------------------------------------------

    def run_hook(self, name: str, payload, *, services: dict | None = None, timeout: float | None = None,
                 record=None, preview=False, listener_entry=None, listener_guard=None, verify_listener=False, live=True):
        """Run a published hook.  Returns its dict, or None when there is no
        such hook or it failed (failures are recorded as incidents, see call())."""
        try:
            self._check_name(name)
            if preview:
                rel = f"hooks/{name}.py"
                source = self._read_bytes(rel)
                from .listeners import declaration
                try:
                    listen = declaration(source.decode("utf-8", "replace"), name)
                except (ValueError, SyntaxError) as error:
                    raise WorkshopError(str(error)) from None
                data_files = {filename: f"{self._data_dir('hook', name)}/{filename}"
                              for filename in self._working_data("hook", name)}
            else:
                entry = self._load_active()["hooks"].get(name)
                if not entry or not self._exists(f"hooks/{name}.py"):
                    if verify_listener and record:
                        record("listener snapshot unavailable")
                    return None
                listen = entry.get("listen")
                if listen and listener_entry is None and not verify_listener:
                    return None
                if listen and listener_entry is not None and (self.listener_entries.get(name) is not listener_entry
                               or entry != listener_entry or not listener_guard()):
                    return None
                if listener_entry is not None and not listen:
                    return None
                version = int(entry["version"])
                rel = self._snapshot_source("hooks", name, entry)[0]
                data_files = self._snapshot_data(entry)
        except WorkshopError as error:
            if preview:
                raise
            if verify_listener and record:
                record(str(error))
            return None
        job = self._base_job("hook")
        context = payload.get("context") if isinstance(payload, dict) and isinstance(payload.get("context"), dict) else {}
        job.update(path=str(self.workspace / rel), module=f"ws_hook_{name}", input=payload, context=context,
                   data_files=data_files)
        log = self.runs.start(f"hook:{name}", context) if live and not preview and not verify_listener else None
        if log:
            services = log.services(services)
        excluded = "recall" if listen else "look"
        if services and excluded in services:
            services = {key: value for key, value in services.items() if key != excluded}
        if listen:
            from .listeners import RUN_SECONDS
            timeout = RUN_SECONDS if timeout is None else min(timeout, RUN_SECONDS)
            if listener_guard is not None and not listener_guard():
                return None
            job["ignore_result"] = not preview
            run = self._spawn(job, timeout=timeout, services=services, hard_timeout=True, guard=listener_guard)
        else:
            run = self._spawn(job, timeout=timeout, services=services)
        error = self._failure_text(run, timeout)
        result = run.done.get("result") if run.done and not error else None
        if not (listen and not preview) and not error and result is not None and not isinstance(result, dict):
            error = f"hook returned {type(result).__name__}, expected dict or None"
        if log:
            self.runs.finish(log, version, payload, context, result, error, run.ms)
        if listen and not preview and listener_entry is not None:
            if not run.infra and listener_guard():
                if error:
                    self._record_incident(f"hook:{name}", version, payload, context, error, deduplicate=True)
                self._listener_result(name, listener_entry, not error)
            return None
        if not error and result is None:
            return None  # a hook may decline to say anything
        if error:
            if preview:
                raise WorkshopError(error)
            self._report(run, f"hook:{name}", version, payload, context, error, record)
            return None
        return result

    # ------------------------------------------------------------------
    # incidents
    # ------------------------------------------------------------------

    def _load_incidents(self) -> list[dict]:
        try:
            raw = self._read_bytes("incidents.jsonl", limit=256 * 1024 * 1024, internal=True)
        except WorkshopError:
            return []
        items = []
        for line in raw.splitlines():
            try:
                item = json.loads(line)
            except ValueError:
                continue
            if isinstance(item, dict):
                items.append(item)
        return items

    def _save_incidents(self, items: list[dict]) -> None:
        text = "".join(json.dumps(item, ensure_ascii=False) + "\n" for item in items[-MAX_INCIDENTS:])
        self._write_bytes("incidents.jsonl", text.encode("utf-8", "replace"), internal=True)

    def _report(self, run: _Run, tool: str, version: int, args, ctx: dict, error: str, record) -> bool:
        """Record a live failure, unless the caller or the host was the reason for it."""
        if record is not None and not record(error) or run.infra:
            return False
        self._record_incident(tool, version, args, ctx, error)
        return True

    def _record_incident(self, tool: str, version: int, args, ctx: dict, error: str, *, deduplicate=False) -> None:
        incident = {
            "id": secrets.token_hex(6),
            "at": _now(),
            "tool": tool,
            "version": version,
            "args": args,
            "ctx_kind": str(ctx.get("kind") or "") if isinstance(ctx, dict) else "",
            "error": error[:4000],
            "resolved": False,
        }
        try:
            json.dumps(incident)
        except (TypeError, ValueError):
            incident["args"] = repr(args)
        try:
            with self._lock:
                items = self._load_incidents()
                if deduplicate and any(item.get("tool") == tool and item.get("version") == version
                                       and item.get("error") == incident["error"] and not item.get("resolved") for item in items):
                    return
                items.append(incident)
                self._save_incidents(items)
        except (WorkshopError, OSError, ValueError):
            pass  # recording must never break the caller

    def incidents(self, open_only: bool = True) -> list[dict]:
        items = self._load_incidents()
        return [item for item in items if not (open_only and item.get("resolved"))]

    def resolve_incident(self, incident_id: str) -> bool:
        with self._lock:
            items = self._load_incidents()
            hit = False
            for item in items:
                if item.get("id") == incident_id and not item.get("resolved"):
                    item["resolved"] = True
                    item["resolved_at"] = _now()
                    hit = True
            if hit:
                self._save_incidents(items)
            return hit


if capabilities.windows_host():
    from windows.workshop_client import WindowsFiles

    class Workshop(WindowsFiles, Workshop):
        pass
