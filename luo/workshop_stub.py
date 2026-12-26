"""Launcher that runs INSIDE the workshop sandbox.

The host (luo/workshop.py) starts it as

    sandbox-exec -p <profile> python -I -B workshop_stub.py <fd_out> <fd_in>

``fd_out`` carries JSON lines from this process to the host, ``fd_in`` carries
JSON lines from the host to this process.  They are dedicated pipes, so
anything the tool prints on stdout/stderr never corrupts the protocol.

Protocol
    host  -> stub   one job line: {"mode": "tool" | "hook" | "python" | "tests", ...}
    stub  -> host   {"op": "call", "id": n, "service": "qq" | "recall" | "ask_model", "payload": {...}}
    host  -> stub   {"id": n, "ok": true, "result": ...}
                    {"id": n, "ok": false, "kind": "unavailable" | "refused", "error": "..."}
    stub  -> host   {"op": "done", "ok": bool, "result": ..., "error": "..."}   (last line)

This file only uses the standard library and never imports the rest of luo.
"""

from __future__ import annotations

import importlib.util
import io
import json
import os
import sys
import threading
import traceback
import unicodedata


class HostError(Exception):
    """Base class of everything ``host`` raises."""


class Unavailable(HostError):
    """The host has no such service in this run (or the channel is gone)."""


class Refused(HostError):
    """The host declined the request; ``reason`` says why."""

    def __init__(self, reason: str = ""):
        super().__init__(reason)
        self.reason = reason


def valid_data_filename(name):
    return (isinstance(name, str) and bool(name.strip()) and not name.startswith(".")
            and not any(c in name for c in '/\\:*?"<>|')
            and not any(unicodedata.category(c).startswith("C") for c in name)
            and len(name.encode("utf-8")) <= 255)


def data_file_path(workspace, name, rel):
    if not valid_data_filename(name):
        raise Refused("资料文件名不合法")
    if rel is None:
        raise Refused(f"找不到资料文件：{name}")
    path = os.path.join(workspace, rel)
    current = workspace
    for part in rel.split("/"):
        current = os.path.join(current, part)
        if os.path.islink(current):
            raise Refused(f"资料文件不能是符号链接：{name}")
    if not os.path.isfile(path):
        raise Refused(f"找不到资料文件：{name}")
    return path


class Channel:
    """JSON-lines pipe pair shared with the host process."""

    def __init__(self, fd_out: int, fd_in: int):
        self._out = os.fdopen(fd_out, "wb", buffering=0)
        self._in = os.fdopen(fd_in, "rb")
        self._lock = threading.Lock()
        self._next_id = 0

    def read_job(self) -> dict:
        line = self._in.readline()
        if not line:
            raise SystemExit("workshop stub: host closed the channel before sending a job")
        return json.loads(line)

    def send(self, message: dict) -> None:
        # Half an emoji cannot be encoded; it must not cost the whole answer.
        data = json.dumps(message, ensure_ascii=False).encode("utf-8", "replace") + b"\n"
        view = memoryview(data)
        while view:
            written = self._out.write(view)
            view = view[written:]

    def request(self, service: str, payload: dict):
        with self._lock:
            self._next_id += 1
            request_id = self._next_id
            try:
                self.send({"op": "call", "id": request_id, "service": service, "payload": payload})
                line = self._in.readline()
            except (OSError, ValueError) as error:
                raise Unavailable(f"host channel failed: {error}") from None
            if not line:
                raise Unavailable("host channel closed")
            reply = json.loads(line)
        if reply.get("ok"):
            return reply.get("result")
        message = str(reply.get("error") or "")
        if reply.get("kind") == "unavailable":
            raise Unavailable(message or f"service {service} is unavailable")
        raise Refused(message or "refused")


class Host:
    """What a tool receives as its ``host`` argument."""

    HostError = HostError
    Unavailable = Unavailable
    Refused = Refused

    def __init__(self, channel: Channel, context: dict, files=None):
        self._channel = channel
        self.context = context
        self._files = dict(files or {})
        self._workspace = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

    def file(self, name: str) -> str:
        """Return the absolute data path for reading in this run."""
        if not valid_data_filename(name):
            raise Refused("资料文件名不合法")
        return data_file_path(self._workspace, name, self._files.get(name))

    def qq(self, action: str, **params):
        return self._channel.request("qq", {"action": action, "params": params})

    def recall(self, op: str, **kw):
        return self._channel.request("recall", {"op": op, "kw": kw})

    def look(self, index: int, prompt: str, max_tokens: int = 300) -> str:
        return self._channel.request("look", {"index": index, "prompt": prompt, "max_tokens": max_tokens})

    def ask_model(self, prompt: str, max_tokens: int = 800) -> str:
        return self._channel.request("ask_model", {"prompt": prompt, "max_tokens": max_tokens})


def _limit_memory(megabytes: int) -> None:
    """Best effort.  macOS on Apple silicon rejects these; the host also watches."""
    if not megabytes:
        return
    try:
        import resource
    except ImportError:
        return
    size = int(megabytes) * 1024 * 1024
    for name in ("RLIMIT_AS", "RLIMIT_DATA"):
        limit = getattr(resource, name, None)
        if limit is None:
            continue
        try:
            resource.setrlimit(limit, (size, size))
        except (ValueError, OSError):
            pass


def _load_module(path: str, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def _short_traceback() -> str:
    """Traceback without the frames of this launcher."""
    kind, error, trace = sys.exc_info()
    frames = traceback.extract_tb(trace)
    own = os.path.abspath(__file__)
    kept = [frame for frame in frames if os.path.abspath(frame.filename) != own]
    lines = ["Traceback (most recent call last):\n"] if kept else []
    lines += traceback.format_list(kept)
    lines += traceback.format_exception_only(kind, error)
    return "".join(lines).strip()


def _run_callable(job: dict, channel: Channel) -> dict:
    """Modes ``tool`` and ``hook``: load a module and call ``run(first, host)``."""
    host = Host(channel, job.get("context") or {}, job.get("data_files"))
    module = _load_module(job["path"], job.get("module") or "workshop_entry")
    run = getattr(module, "run", None)
    if not callable(run):
        return {"ok": False, "error": "module has no run(args, host) function"}
    result = run(job.get("input"), host)
    if job.get("ignore_result"):
        # Listener returns have no effects. Only send a bounded diagnostic preview.
        try:
            preview = result if isinstance(result, str) else json.dumps(result, ensure_ascii=False)
            return {"ok": True, "result": preview[:300] if result is not None else None}
        except Exception:
            return {"ok": True, "result": None}
    try:
        json.dumps(result)
    except (TypeError, ValueError) as error:
        return {"ok": False, "error": f"result is not JSON-serialisable: {error}"}
    return {"ok": True, "result": result}


def _run_tests(job: dict) -> dict:
    import unittest

    loader = unittest.TestLoader()
    names = job.get("names")
    if names:
        suite = loader.loadTestsFromNames(list(names))
    else:
        suite = loader.discover(job["tests_dir"], pattern="test_*.py", top_level_dir=job["tests_dir"])
    stream = io.TextIOWrapper(sys.stderr.buffer, encoding="utf-8", errors="replace", line_buffering=True)
    outcome = unittest.TextTestRunner(stream=stream, verbosity=2).run(suite)
    stream.flush()
    stream.detach()
    failed = len(outcome.failures) + len(outcome.errors) + len(outcome.unexpectedSuccesses)
    skipped = len(outcome.skipped)
    passed = outcome.testsRun - failed - skipped
    return {"ok": True, "result": {"passed": passed, "failed": failed, "skipped": skipped}}


def _run_python(job: dict) -> None:
    """Mode ``python``: behave like ``python file.py`` / ``python -c code``."""
    scope = {"__name__": "__main__", "__builtins__": __builtins__}
    if job.get("path"):
        path = job["path"]
        scope["__file__"] = path
        sys.argv = [path]
        sys.path.insert(0, os.path.dirname(path))
        with open(path, "rb") as handle:
            source = handle.read()
        code = compile(source, path, "exec")
    else:
        sys.argv = ["-c"]
        code = compile(job.get("code") or "", "<run_python>", "exec")
    exec(code, scope)


def main() -> int:
    channel = Channel(int(sys.argv[1]), int(sys.argv[2]))
    job = channel.read_job()
    _limit_memory(job.get("memory_mb") or 0)
    # Appended, so files in the workspace never shadow the standard library.
    for entry in job.get("sys_path") or []:
        if entry not in sys.path:
            sys.path.append(entry)

    mode = job.get("mode")
    if mode == "python":
        # Exit code, stdout and stderr are the whole answer; exceptions and
        # SystemExit propagate exactly as in a plain interpreter.
        _run_python(job)
        return 0

    try:
        if mode in ("tool", "hook"):
            done = _run_callable(job, channel)
        elif mode == "tests":
            done = _run_tests(job)
        else:
            done = {"ok": False, "error": f"unknown mode {mode!r}"}
    except SystemExit as error:
        done = {"ok": False, "error": f"SystemExit: {error.code!r}"}
    except BaseException:
        done = {"ok": False, "error": _short_traceback()}

    sys.stdout.flush()
    sys.stderr.flush()
    done["op"] = "done"
    try:
        channel.send(done)
    except (OSError, ValueError):
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
