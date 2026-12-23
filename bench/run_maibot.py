"""Run the unmodified MaiBot image in a disposable, network-less container."""

from base64 import b64decode, b64encode
from contextlib import ExitStack, contextmanager, suppress
from http.server import BaseHTTPRequestHandler
import json
import os
import socket
import subprocess
from threading import Condition, Event, Lock, Thread
from time import monotonic, sleep, time
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

from proxy import SCENE_EXTRA, SCENE_TAIL, encode, serve

VERSION = "1.4.11"
IMAGE = "74640672289f"
PYTHON = "/MaiMBot/.venv/bin/python"
TG_PORT, MODEL_PORT = 18080, 18081
MEMORY_LIMIT = 1800 * 1024 * 1024
MIN_AVAILABLE_KIB = 3500 * 1024
START_LOCK = Lock()
CONFIG_CHANGES = [
    "bot.nickname = 大肥鱼",
    "DeepSeek provider base_url = local benchmark proxy",
    "telegram_adapter.plugin.enabled = true",
    "telegram_adapter.telegram.api_base_url = fake local Bot API",
    "telegram_adapter.telegram.bot_token field uses a synthetic local marker",
    "Fake Telegram only serves the assigned synthetic group",
]

# Create the official defaults first. Use the image's config types and writer
# so that all unrelated defaults, including model task selection, are retained.
CONFIGURE = """
import json
import os
from pathlib import Path
import sys

import tomlkit
from src.host.layout import open_workspace
from src.host.config_transaction import write_private

data = json.load(sys.stdin)
root = Path('/MaiMBot')
workspace = open_workspace(root)
bot, = workspace.registry.list_bots()
os.environ['MAIBOT_INSTANCE_DIR'] = str(bot.directory)
os.environ['MAIBOT_INITIALIZE_ONLY'] = '1'
from src.config.config import Config, ModelConfig, CONFIG_VERSION, write_config_to_file
from src.config.default_model_config import create_default_model_config
from src.config.shared_models import extract_catalog, validate_catalog, CATALOG_FILENAME
from src.host.model_migration import _config_values

settings = Config()
settings.bot.nickname = data['name']
write_config_to_file(settings, bot.directory / 'config' / 'bot_config.toml', CONFIG_VERSION)
model = create_default_model_config(ModelConfig)
model.api_providers[0].base_url = data['model_endpoint']
catalog = extract_catalog(_config_values(model))
validate_catalog(catalog)
write_private(root / 'host' / CATALOG_FILENAME, tomlkit.dumps(catalog))
plugin = bot.directory / 'config' / 'builtin_plugins' / 'telegram_adapter' / 'config.toml'
plugin.parent.mkdir(parents=True, exist_ok=True)
write_private(plugin, tomlkit.dumps({
    'plugin': {'enabled': True, 'config_version': '0.1.0'},
    'telegram': {'bot_token': '0:' + 'local-fixture', 'api_base_url': data['tg_endpoint']},
}))
"""

TELEGRAM_RECEIPTS = """
import json
from pathlib import Path
import sqlite3

root = Path('/MaiMBot')
stores = set()
for parent in (root / 'bots', root / 'data' / 'plugins'):
    stores.update(path.resolve() for path in parent.rglob('telegram.sqlite3'))
path, = stores
with sqlite3.connect(path.as_uri() + '?mode=ro', uri=True) as db:
    offset, = db.execute('SELECT COALESCE(MAX(offset), 1) FROM cursors').fetchone()
    errors, = db.execute('SELECT COUNT(*) FROM failed_updates').fetchone()
    print(json.dumps({'stored': offset - 1, 'failed_updates': errors}))
"""

# A raw TCP relay across docker exec's stdio. The container has no network
# interfaces other than loopback. Only the two fixed host destinations exist.
RELAY = """
from base64 import b64decode, b64encode
from itertools import count
import json
import socket
import sys
from threading import Lock, Thread

conns, lock, ids = {}, Lock(), count(1)

def send(frame):
    with lock:
        print(json.dumps(frame), flush=True)

def read_peer(peer, key, index):
    send([key, 'open', index])
    try:
        while data := peer.recv(16384):
            send([key, 'data', b64encode(data).decode()])
    except OSError:
        pass
    finally:
        send([key, 'close', None])
        conns.pop(key, None)
        peer.close()

def accept(server, index):
    while True:
        peer, _ = server.accept()
        key = next(ids)
        conns[key] = peer
        Thread(target=read_peer, args=(peer, key, index), daemon=True).start()

for index, port in enumerate(map(int, sys.argv[1:])):
    server = socket.create_server(('127.0.0.1', port))
    Thread(target=accept, args=(server, index), daemon=True).start()
send([0, 'ready', None])

for line in sys.stdin:
    key, event, data = json.loads(line)
    peer = conns.get(key)
    if peer is not None:
        try:
            if event == 'data':
                peer.sendall(b64decode(data))
            else:
                peer.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
"""


def docker(*args, input_bytes=None, timeout=90):
    try:
        proc = subprocess.run(
            ["docker", *args], input=input_bytes, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, timeout=timeout,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise RuntimeError(f"Docker {args[0]} unavailable ({type(exc).__name__})") from None
    if proc.returncode:
        raise RuntimeError(f"Docker {args[0]} failed (status {proc.returncode})")
    return proc.stdout


def parallel_limit():
    try:
        limit = int(os.environ.get("BENCH_MAIBOT_PARALLEL", "1"))
    except ValueError:
        limit = 0
    if not 1 <= limit <= 2:
        raise ValueError("BENCH_MAIBOT_PARALLEL must be 1 or 2")
    return limit


def start_container(tag, stack, stop):
    def remove_container(exc_type, *_):
        try:
            docker("rm", "-f", "-v", tag)
        except RuntimeError:
            if exc_type is None:
                raise

    with START_LOCK:
        if stop.is_set():
            return False
        meminfo = docker(
            "run", "--rm", "--pull", "never", "--network", "none", "--memory", "64m",
            "--memory-swap", "64m", "--cpus", "1", "--pids-limit", "16",
            "--oom-score-adj", "1000", "--entrypoint", "/bin/cat", IMAGE, "/proc/meminfo",
        )
        if stop.is_set():
            return False
        available = next((line.split() for line in meminfo.splitlines()
                          if line.startswith(b"MemAvailable:")), [])
        if len(available) != 3 or not available[1].isdigit() or available[2] != b"kB":
            raise RuntimeError("MaiBot could not check available memory")
        if int(available[1]) < MIN_AVAILABLE_KIB:
            raise RuntimeError("MaiBot skipped: not enough free memory")
        docker("volume", "create", tag)
        stack.callback(docker, "volume", "rm", tag)
        if stop.is_set():
            return False
        stack.push(remove_container)
        docker(
            "run", "-d", "--pull", "never", "--network", "none", "--name", tag,
            "--memory", "1800m", "--memory-swap", "1800m", "--cpus", "2",
            "--pids-limit", "512", "--oom-score-adj", "1000",
            "--mount", f"type=volume,src={tag},dst=/MaiMBot/host",
            "--entrypoint", "/bin/sh", IMAGE, "-c",
            "while [ ! -f /tmp/bench-configured ]; do sleep 0.1; done; exec ./docker-entrypoint.sh",
        )
        limits = docker("inspect", "--format", "{{.HostConfig.Memory}} {{.HostConfig.MemorySwap}}", tag)
        if limits.split() != [str(MEMORY_LIMIT).encode()] * 2:
            raise RuntimeError("MaiBot container memory limit check failed")
        if docker("inspect", "--format", "{{.HostConfig.NetworkMode}} {{len .NetworkSettings.Ports}}", tag).strip() != b"none 0":
            raise RuntimeError("MaiBot container isolation check failed")
        return not stop.is_set()


@contextmanager
def bridge(container, destinations, model_timeout):
    ready, lock = Event(), Lock()
    peers = {}
    try:
        proc = subprocess.Popen(
            ["docker", "exec", "-i", container, PYTHON, "-u", "-c", RELAY,
             str(TG_PORT), str(MODEL_PORT)],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        )
    except OSError:
        raise RuntimeError("could not start MaiBot loopback relay") from None

    def send(key, event, data=None):
        with lock:
            try:
                proc.stdin.write(encode([key, event, data]) + b"\n")
                proc.stdin.flush()
            except (OSError, ValueError):
                pass

    def receive_response(peer, key):
        try:
            while data := peer.recv(16384):
                send(key, "data", b64encode(data).decode())
        except OSError:
            pass
        finally:
            send(key, "close")

    def receive():
        for line in proc.stdout:
            key, event, data = json.loads(line)
            if event == "ready":
                ready.set()
            elif event == "open":
                try:
                    peer = socket.create_connection(destinations[data], timeout=3)
                    peer.settimeout(model_timeout if data == 1 else 65)
                except OSError:
                    send(key, "close")
                    continue
                peers[key] = peer
                Thread(target=receive_response, args=(peer, key), daemon=True).start()
            elif key in peers:
                peer = peers[key]
                try:
                    if event == "data":
                        peer.sendall(b64decode(data))
                    else:
                        peers.pop(key).close()
                except OSError:
                    peers.pop(key, peer).close()
                    send(key, "close")

    reader = Thread(target=receive, daemon=True)
    reader.start()
    try:
        if not ready.wait(15):
            raise RuntimeError("MaiBot loopback relay did not start")
        yield proc
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
        reader.join()
        for peer in peers.values():
            try:
                peer.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            peer.close()
        with suppress(BrokenPipeError):
            proc.stdin.close()
        proc.stdout.close()


class Telegram:
    def __init__(self, scene, result):
        number = scene["number"]
        self.chat = {"type": "supergroup", "id": -1009000000000 - number, "title": "Benchmark"}
        self.first_user = 900001100 + number * 10
        self.bot = dict(id=900000001, is_bot=True, first_name=scene["bot"], username="bench_group_bot")
        self.ready, self.cv = Event(), Condition()
        self.updates, self.people, self.acked = [], {}, 0
        self.sent = 0
        self.result = result
        self.start = None

    def add(self, line):
        with self.cv:
            name, text = line["who"], line["text"]
            uid = self.people.setdefault(name, self.first_user + len(self.people))
            number = len(self.updates) + 1
            message = {
                "message_id": number, "from": dict(id=uid, is_bot=False, first_name=name),
                "chat": self.chat, "date": int(time()), "text": text,
            }
            mention = "@" + self.bot["first_name"]
            if text.startswith(mention):
                message["entities"] = [{
                    "type": "text_mention", "offset": 0, "length": len(mention.encode("utf-16-le")) // 2,
                    "user": self.bot,
                }]
            self.updates.append(dict(update_id=number, message=message))
            self.cv.notify_all()

    def call(self, method, args):
        if method == "getMe":
            return self.bot
        if method == "getWebhookInfo":
            return {"url": "", "has_custom_certificate": False, "pending_update_count": 0}
        if method == "getUpdates":
            offset = int(args.get("offset", 0))
            with self.cv:
                self.acked = max(self.acked, min(len(self.updates), offset - 1))
                self.ready.set()
                self.cv.wait_for(lambda: len(self.updates) >= max(1, offset), timeout=2)
                return [update for update in self.updates if update["update_id"] >= offset]
        if str(args.get("chat_id")) != str(self.chat["id"]):
            return None
        if method == "getChat":
            return self.chat
        if method == "getChatAdministrators":
            return []
        if method in ("sendChatAction", "setMessageReaction"):
            return True
        if method == "sendMessage":
            with self.cv:
                self.sent += 1
                text = args["text"]
                self.result["replies"].append({"t": round(monotonic() - self.start, 3), "text": text})
                return {"message_id": 1000 + self.sent, "from": self.bot,
                        "chat": self.chat, "date": int(time()), "text": text}
        return None

    def handler(self):
        telegram = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def do_GET(self):
                self.route()

            def do_POST(self):
                self.route()

            def route(self):
                parsed = urlsplit(self.path)
                args = {key: values[-1] for key, values in parse_qs(parsed.query).items()}
                if length := int(self.headers.get("Content-Length", 0)):
                    raw = self.rfile.read(length)
                    if self.headers.get("Content-Type", "").startswith("application/json"):
                        args.update(json.loads(raw))
                    else:
                        args.update({key: values[-1] for key, values in parse_qs(raw.decode()).items()})
                method = parsed.path.rsplit("/", 1)[-1]
                result = telegram.call(method, args)
                status = 200 if result is not None else 400
                data = encode({"ok": True, "result": result} if status == 200 else {
                    "ok": False, "error_code": status, "description": "unsupported fixture request",
                })
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        return Handler


def address(url):
    parsed = urlsplit(url)
    return parsed.hostname, parsed.port


def run(scene, model, endpoint, result, wait_tail, stop):
    del model  # The proxy enforces the model without modifying MaiBot task defaults.
    tg = Telegram(scene, result)
    result["config_changes"] = CONFIG_CHANGES
    tag = "wo-bench-maibot-" + uuid4().hex
    with ExitStack() as stack:
        tg_url = stack.enter_context(serve(tg.handler()))
        if not start_container(tag, stack, stop):
            return
        model_timeout = SCENE_TAIL + SCENE_EXTRA if result["gateway"] else 65
        relay = stack.enter_context(bridge(tag, (address(tg_url), address(endpoint)), model_timeout))
        if stop.is_set():
            return
        docker("exec", "-i", tag, PYTHON, "-c", CONFIGURE, input_bytes=encode({
            "name": scene["bot"], "tg_endpoint": f"http://127.0.0.1:{TG_PORT}",
            "model_endpoint": f"http://127.0.0.1:{MODEL_PORT}" + urlsplit(endpoint).path,
        }))
        if stop.is_set():
            return
        docker("exec", tag, "touch", "/tmp/bench-configured")
        deadline = monotonic() + 100
        while not tg.ready.wait(min(1, max(0, deadline - monotonic()))):
            if stop.is_set():
                return
            if monotonic() >= deadline:
                raise RuntimeError("MaiBot Telegram adapter did not start polling")
        tg.start = monotonic()
        for line in scene["lines"]:
            if stop.wait(max(0, tg.start + line["t"] - monotonic())):
                return
            tg.add(line)
        wait_tail()
        if stop.is_set():
            return
        result["telegram"] = {"acked": tg.acked, "send_message": tg.sent, "network": "none"}
        if docker("inspect", "--format", "{{.State.Running}}", tag).strip() != b"true":
            raise RuntimeError("MaiBot container exited during replay")
        receipts = json.loads(docker("exec", tag, PYTHON, "-c", TELEGRAM_RECEIPTS))
        result["telegram"].update(receipts)
        if relay.poll() is not None:
            result["error"] = "MaiBot loopback relay exited during replay"
        elif receipts["failed_updates"]:
            result["error"] = "MaiBot failed to process Telegram updates"
        elif receipts["stored"] != len(scene["lines"]):
            result["error"] = "MaiBot did not acknowledge all Telegram messages"
