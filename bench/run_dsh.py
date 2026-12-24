"""Replay each incoming group line as a fresh dsh headless turn."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import suppress
import json
import os
from pathlib import Path
import signal
import subprocess
from tempfile import TemporaryDirectory
from threading import Event, Lock
from time import monotonic
from urllib.parse import urlsplit

from proxy import SCENE_EXTRA, SCENE_TAIL

VERSION = "0.3.0-rc.4"
INSTRUCTION = (
    "你在一个 QQ 群里，名字叫大肥鱼。下面是到现在为止的群聊。"
    "轮到你时，直接写要发到群里的话；不想说话就只写 [沉默]。"
)


def reply_text(output):
    text = output.strip()
    return "" if text == "[沉默]" else text


def launch_config(home, model, endpoint, gateway_mode):
    profile = home / "profiles" / "headless"
    profile.mkdir(parents=True)
    timeout_ms = (SCENE_TAIL + SCENE_EXTRA) * 1000
    provider_timeout = f"        timeoutMs: {timeout_ms}\n" if gateway_mode else ""
    title_timeout = ""
    if gateway_mode:
        title_timeout = f"- id: session-title-llm\n  config:\n    timeoutMs: {timeout_ms}\n"
    (profile / "cordis.patch.yml").write_text(
        "- id: llm-pi-ai\n"
        "  config:\n"
        "    providers:\n"
        "      bench:\n"
        "        apiKeyEnv: BENCH_CLIENT_MARKER\n"
        "        api: openai-completions\n"
        f"        baseURL: {json.dumps(endpoint)}\n"
        f"{provider_timeout}"
        "        models:\n"
        f"          - id: {json.dumps(model)}\n"
        "- id: agent-default-model\n"
        "  config:\n"
        "    provider: bench\n"
        f"    model: {json.dumps(model)}\n"
        f"{title_timeout}",
        encoding="utf-8",
    )


def sandbox(root, node, entry, port):
    # The installation is read-only. The process can write only under its
    # fresh root and make TCP connections only to the local model proxy.
    packages = next(parent for parent in entry.parents if parent.name == "node_modules")
    readable = (root, packages, node, Path("/System/Library"), Path("/usr/lib"),
                Path("/Library/Apple/System/Library"), Path("/usr/share/zoneinfo"))
    paths = " ".join(f"(subpath {json.dumps(str(p))})" for p in readable)
    return f"""(version 1)
(deny default)
(allow process-fork)
(allow process-exec (literal {json.dumps(str(node))}))
(allow sysctl-read)
(allow file-read-metadata)
(allow file-read-data {paths} (literal "/dev/null") (literal "/dev/urandom") (literal "/dev/random"))
; Node accesses the root directory itself at startup. This covers only
; that directory vnode, with no permission on any of its descendants.
(allow file-read-data (require-all (literal "/") (vnode-type DIRECTORY)))
(deny file-read-data (regex #"/[.]env([./]|$)"))
(allow file-write* (subpath {json.dumps(str(root))}) (literal "/dev/null"))
(allow network-outbound (remote tcp "localhost:{port}"))
"""


def invoke(root, prompt, model, endpoint, deadline, stop, scene_finished, gateway_mode):
    node = Path(os.environ.get("BENCH_NODE", "/usr/local/bin/node")).resolve(strict=True)
    entry = Path(os.environ["BENCH_DSH"]).resolve(strict=True)
    home, cwd = root / "home", root / "empty"
    cwd.mkdir()
    launch_config(home, model, endpoint, gateway_mode)
    environment = {
        "PATH": str(node.parent) + ":/usr/bin:/bin",
        "HOME": str(home), "DSH_HOME": str(home), "TMPDIR": str(root),
        "BENCH_CLIENT_MARKER": "local-bench", "LANG": "en_US.UTF-8", "TZ": "UTC", "NO_COLOR": "1",
    }
    port = urlsplit(endpoint).port
    cmd = [
        "/usr/bin/sandbox-exec", "-p", sandbox(root, node, entry, port),
        str(node), str(entry), "headless", "--approval-policy", "never", prompt,
    ]
    with subprocess.Popen(
        cmd, cwd=cwd, env=environment, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        start_new_session=True, encoding="utf-8",
    ) as proc:
        while True:
            try:
                stdout, _ = proc.communicate(timeout=min(1, max(0, deadline - monotonic())))
                break
            except subprocess.TimeoutExpired:
                if stop.is_set() or scene_finished.is_set() or monotonic() >= deadline:
                    with suppress(ProcessLookupError, PermissionError):
                        os.killpg(proc.pid, signal.SIGKILL)
                    proc.communicate()
                    if stop.is_set():
                        return ""
                    raise RuntimeError("dsh exceeded the scene deadline") from None
        if proc.returncode:
            raise RuntimeError(f"dsh headless exited with status {proc.returncode}")
    return reply_text(stdout)


def run(scene, model, endpoint, result, wait_tail, stop):
    transcript = []
    lock = Lock()
    scene_finished = Event()
    with TemporaryDirectory(prefix="bench-dsh-") as tmp, ThreadPoolExecutor(
        max_workers=len(scene["lines"])
    ) as pool:
        start = monotonic()
        deadline = start + scene["lines"][-1]["t"] + SCENE_TAIL
        if result["gateway"]:
            deadline += SCENE_EXTRA

        def turn(number, prompt):
            root = Path(tmp).resolve() / str(number)
            root.mkdir()
            text = invoke(root, prompt, model, endpoint, deadline, stop, scene_finished, result["gateway"])
            if text:
                with lock:
                    result["replies"].append({"t": round(monotonic() - start, 3), "text": text})
                    transcript.append(f'{scene["bot"]}：{text}')

        jobs = []
        for number, line in enumerate(scene["lines"], 1):
            if stop.wait(max(0, start + line["t"] - monotonic())):
                return
            with lock:
                transcript.append(f'{line["who"]}：{line["text"]}')
                prompt = INSTRUCTION + "\n\n" + "\n".join(transcript)
            jobs.append(pool.submit(turn, number, prompt))
        wait_tail(jobs)
        scene_finished.set()
        for job in jobs:
            job.result()
