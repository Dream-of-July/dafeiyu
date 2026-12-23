"""Local OpenAI-compatible benchmark proxy. Only request metadata is logged."""

import argparse
from collections import Counter
from contextlib import ExitStack, closing, contextmanager
from http.client import HTTPConnection, HTTPSConnection, HTTPException
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import sys
from threading import Condition, Event, Lock, Thread
from time import monotonic, sleep
from urllib.parse import urlsplit

import gateway

ROUTE = re.compile(
    r"/(dafeiyu|maibot|dsh)(?:/([a-z0-9-]+))?/v1/(chat/completions|responses|models|embeddings)"
)
RESERVED_PORTS = range(18765, 18769)
GATEWAY_TIMEOUT = 180
BUSY_INTERVAL = 2
BUSY_LIMIT = 60
SCENE_TAIL = 60
REWRITES = 2
SCENE_EXTRA = 180


def encode(value):
    return json.dumps(value, ensure_ascii=False).encode("utf-8")


class LocalHTTP(ThreadingHTTPServer):
    def __init__(self, address, handler):
        while True:
            super().__init__(address, handler)
            if self.server_port not in RESERVED_PORTS:
                break
            self.server_close()

    def handle_error(self, request, client_address):
        pass  # BaseServer's default traceback can include request data.


@contextmanager
def serve(handler, host="127.0.0.1"):
    with LocalHTTP((host, 0), handler) as server:
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        thread.start()
        try:
            yield f"http://{host}:{server.server_port}"
        finally:
            server.shutdown()
            thread.join()


class Proxy:
    def __init__(self, upstream, model, key, cap, log=None, *, gateway_mode=False, paid_model=""):
        self.upstream = urlsplit(upstream)
        if (
            self.upstream.scheme not in ("http", "https")
            or not self.upstream.hostname
            or any((self.upstream.username, self.upstream.password,
                    self.upstream.query, self.upstream.fragment))
            or not model
            or cap < 1
        ):
            raise ValueError("invalid proxy configuration")
        if gateway_mode and (self.upstream.scheme != "http" or self.upstream.hostname != "127.0.0.1"
                             or self.upstream.path.rstrip("/") not in ("", "/v1") or not key):
            raise ValueError("invalid local gateway configuration")
        self.model, self.key, self.cap, self.log = model, key, cap, log
        self.gateway_mode = gateway_mode
        # The gateway accepts one request model and answers with the model its route selects.
        self.paid_model = paid_model
        self.label = paid_model or model
        self.spent = Counter()
        self.rewrites = Counter()
        self.gateway_lock = Lock()
        self.stopped = Event()
        self.lock = Lock()
        self.activity = Condition(self.lock)
        self.pending = Counter()
        self.closed_scenes = set()
        self.total = 0
        self.counts = Counter()
        self.source_counts = Counter()
        self.errors = {}

    @classmethod
    def from_env(cls, cap, log=None):
        try:
            gateway_mode = os.environ.get("BENCH_GATEWAY") == "1"
            key = Path(os.environ["BENCH_KEY_FILE"]).read_text().strip()
            if gateway_mode:
                return cls(os.environ.get("BENCH_UPSTREAM", "http://127.0.0.1:18766"),
                           os.environ.get("BENCH_MODEL", gateway.MODEL), key, cap, log, gateway_mode=True,
                           paid_model=os.environ.get("BENCH_PAID_MODEL", ""))
            return cls(os.environ["BENCH_UPSTREAM"], os.environ["BENCH_MODEL"], key, cap, log)
        except (KeyError, ValueError, OSError):
            raise ValueError("check BENCH_UPSTREAM, BENCH_MODEL and BENCH_KEY_FILE") from None

    def begin(self, source, scene, kind):
        with self.lock:
            self.total += 1
            self.counts[source, scene, kind] += 1
            self.source_counts[source] += 1
            if self.gateway_mode and kind == "chat/completions":
                self.pending[source, scene] += 1
            return self.total <= self.cap, self.source_counts[source]

    def finish(self, source, scene, kind, count, tokens, started, status):
        with self.lock:
            if self.gateway_mode and kind == "chat/completions":
                self.pending[source, scene] -= 1
                self.activity.notify_all()
            if status >= 400:
                self.errors.setdefault((source, scene), status)
            if self.log:
                self.log.write(encode(dict(
                    source=source, count=count, tokens=tokens,
                    elapsed_ms=round((monotonic() - started) * 1000), status=status,
                )).decode() + "\n")
                self.log.flush()

    def wait_for_scene(self, source, scene, tail, extra, turns=()):
        def turn_finished(_):
            with self.activity:
                self.activity.notify_all()

        for turn in turns:
            turn.add_done_callback(turn_finished)
        if self.stopped.wait(tail):
            return False
        scope = source, scene
        with self.activity:
            # A turn without a pending request may be running a tool and still submit another one.
            finished = self.activity.wait_for(
                lambda: self.stopped.is_set() or (
                    not self.pending[scope] and all(turn.done() for turn in turns)
                ), timeout=extra,
            )
            if self.gateway_mode:
                self.closed_scenes.add(scope)
            return finished

    def spend(self, data):
        try:
            counts = json.loads(data)["usage"]
            spent = {name: counts[name] for name in ("prompt_tokens", "completion_tokens")}
        except (ValueError, KeyError, TypeError):
            return
        if all(type(count) is int and count >= 0 for count in spent.values()):
            with self.lock:
                self.spent.update(spent)

    def stats(self, source, scene):
        with self.lock:
            calls = sum(self.counts[source, scene, kind] for kind in ("chat/completions", "responses"))
            return {
                "calls": calls, "embeddings": self.counts[source, scene, "embeddings"],
                "models": self.counts[source, scene, "models"],
                "error": self.errors.get((source, scene)),
            }

    def connect(self, timeout=None):
        conn = HTTPSConnection if self.upstream.scheme == "https" else HTTPConnection
        if timeout is None:
            timeout = GATEWAY_TIMEOUT if self.gateway_mode else 55
        return conn(self.upstream.hostname, self.upstream.port, timeout=timeout)

    def gateway_request(self, method, path, data=None, timeout=None):
        headers = {"Authorization": "Bearer " + self.key}
        if data is not None:
            headers["Content-Type"] = "application/json"
        with closing(self.connect(timeout)) as conn:
            conn.request(method, path, data, headers)
            with conn.getresponse() as response:
                return response.status, response.read() if response.status == 200 else b""

    def gateway_health(self, timeout=None):
        status, raw = self.gateway_request("GET", "/health", timeout=timeout)
        if status != 200:
            raise ValueError("gateway health unavailable")
        health = gateway.json_object(raw)
        wanted = ("api", self.paid_model) if self.paid_model else ("subscription", None)
        if (health.get("selected"), health.get("activeModel") if self.paid_model else None) != wanted:
            with self.activity:
                self.stopped.set()
                self.activity.notify_all()
        return health

    def gateway_chat(self, body, source, scene):
        def blocked_status():
            with self.lock:
                if self.stopped.is_set():
                    return 503
                return 504 if (source, scene) in self.closed_scenes else None

        with self.gateway_lock:
            retry_until = None
            while True:
                if status := blocked_status():
                    return status, b""
                remaining = None if retry_until is None else retry_until - monotonic()
                if remaining is not None and remaining <= 0:
                    return 503, b""
                self.gateway_health(remaining)
                if status := blocked_status():
                    return status, b""
                if retry_until is not None and monotonic() > retry_until:
                    return 503, b""
                status, data = self.gateway_request("POST", "/v1/chat/completions", body)
                if status != 503:
                    return status, data
                if retry_until is None:
                    retry_until = monotonic() + BUSY_LIMIT
                remaining = retry_until - monotonic()
                if remaining < BUSY_INTERVAL:
                    return status, data
                health = self.gateway_health(remaining)
                if (self.stopped.is_set() or health.get("devBusy") is not True
                        or monotonic() + BUSY_INTERVAL > retry_until):
                    return status, data
                sleep(BUSY_INTERVAL)

    def handler(self):
        proxy = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def do_GET(self):
                self.route()

            def do_POST(self):
                self.route()

            def reply(self, status, data):
                body = encode(data)
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def route(self):
                match = ROUTE.fullmatch(urlsplit(self.path).path)
                if not match:
                    self.reply(404, {"error": "unknown benchmark route"})
                    return
                source, scene, kind = match.groups()
                if self.command != ("GET" if kind == "models" else "POST"):
                    self.reply(405, {"error": "method not supported"})
                    return
                started = monotonic()
                allowed, count = proxy.begin(source, scene, kind)
                status, tokens = 400, None
                try:
                    if proxy.stopped.is_set():
                        status = 503
                        self.reply(status, {"error": gateway.ROUTE_CHANGED})
                        return
                    if not allowed:
                        status = 429
                        self.reply(status, {"error": "benchmark call cap reached"})
                        return
                    body = None
                    if self.command == "POST":
                        length = int(self.headers.get("Content-Length", "0"))
                        if not 0 < length <= 16 * 1024 * 1024:
                            raise ValueError("invalid request length")
                        body = json.loads(self.rfile.read(length))
                        if not isinstance(body, dict):
                            raise ValueError("expected a JSON object")
                        body["model"] = proxy.model
                    if proxy.gateway_mode and kind == "responses":
                        self.reply(status, {"error": "responses is unavailable in gateway mode"})
                    elif proxy.gateway_mode and kind == "models":
                        status = 200
                        self.reply(status, {"object": "list",
                                            "data": [{"id": proxy.model, "object": "model"}]})
                    elif kind == "embeddings":
                        inputs = body.get("input")
                        size = len(inputs) if isinstance(inputs, list) and inputs and type(inputs[0]) is not int else 1
                        status = 200
                        self.reply(status, {
                            "object": "list", "model": proxy.model,
                            "data": [{"object": "embedding", "index": i, "embedding": [1.0, 0.0, 0.0]}
                                     for i in range(size)],
                            "usage": {"prompt_tokens": 0, "total_tokens": 0},
                        })
                        tokens = 0
                    elif proxy.gateway_mode:
                        status, tokens = self.forward_gateway(body, source, scene)
                    else:
                        status, tokens = self.forward(kind, body)
                except (ValueError, UnicodeError, RecursionError):
                    self.reply(400, {"error": "invalid benchmark request"})
                except (OSError, HTTPException):
                    # A streaming response can already have sent its headers.
                    status = 502
                    if not getattr(self, "forward_started", False):
                        self.reply(status, {"error": "benchmark upstream unavailable"})
                finally:
                    proxy.finish(source, scene, kind, count, tokens, started, status)

            def forward_gateway(self, body, source, scene):
                request, mode, names = gateway.translate(body, proxy.model)
                content_type = "application/json"
                tokens = None
                try:
                    for left in range(REWRITES, -1, -1):
                        status, data = proxy.gateway_chat(encode(request), source, scene)
                        if status != 200:
                            break
                        tokens = (tokens or 0) + (usage(data) or 0)
                        proxy.spend(data)
                        if mode == "native":
                            break
                        try:
                            result = gateway.completion(data, proxy.model, mode, names)
                            break
                        except (ValueError, RecursionError):
                            # The JSON wrapper is this adapter's own demand, so a miss is not the caller's failure.
                            if not left:
                                raise
                            with proxy.lock:
                                proxy.rewrites[source] += 1
                    if status == 200:
                        if mode != "native":
                            if body.get("stream") is True:
                                content_type = "text/event-stream"
                                options = body.get("stream_options")
                                include_usage = isinstance(options, dict) and options.get("include_usage") is True
                                data = b"".join(b"data: " + encode(event) + b"\n\n"
                                                for event in gateway.events(result, include_usage))
                                data += b"data: [DONE]\n\n"
                            else:
                                data = encode(result)
                    elif status < 400:
                        status = 502
                except (ValueError, RecursionError):
                    status = 502
                if status != 200:
                    error = (gateway.ROUTE_CHANGED if proxy.stopped.is_set()
                             else "benchmark gateway failed")
                    self.reply(status, {"error": error})
                else:
                    self.forward_started = True
                    self.send_response(status)
                    self.send_header("Content-Type", content_type)
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    try:
                        self.wfile.write(data)
                    except BrokenPipeError:
                        # The scene may already have reached its deadline.
                        return 502, tokens
                return status, tokens

            def forward(self, kind, body):
                headers = {"Accept": "application/json, text/event-stream", "Accept-Encoding": "identity"}
                if proxy.key:
                    headers["Authorization"] = "Bearer " + proxy.key
                if body is not None:
                    headers["Content-Type"] = "application/json"
                prefix = proxy.upstream.path.rstrip("/")
                path = (prefix if prefix else "/v1") + "/" + kind
                with closing(proxy.connect()) as conn:
                    conn.request(self.command, path, encode(body) if body is not None else None, headers)
                    with conn.getresponse() as response:
                        status = response.status
                        if status >= 300:
                            # Error payloads can echo authorization or input.
                            status = status if status >= 400 else 502
                            self.reply(status, {"error": "benchmark upstream rejected request"})
                            return status, None
                        content_type = response.getheader("Content-Type", "application/json")
                        self.forward_started = True
                        self.send_response(status)
                        self.send_header("Content-Type", content_type)
                        self.end_headers()
                        if content_type.split(";", 1)[0] == "text/event-stream":
                            return status, self.stream(response)
                        data = response.read()
                        self.wfile.write(data)
                        return status, usage(data)

            def stream(self, response):
                tokens = None
                for line in iter(response.readline, b""):
                    self.wfile.write(line)
                    self.wfile.flush()
                    if line.startswith(b"data:"):
                        count = usage(line[5:].strip())
                        if count is not None:
                            tokens = count
                return tokens

        return Handler

    @contextmanager
    def start(self, bind=None):
        with ExitStack() as stack:
            local = stack.enter_context(serve(self.handler()))
            additional = stack.enter_context(serve(self.handler(), bind)) if bind else None
            yield local, additional


def usage(data):
    try:
        value = json.loads(data)
        if isinstance(value.get("response"), dict):
            value = value["response"]
        tokens = value.get("usage", {}).get("total_tokens")
        return tokens if type(tokens) is int and tokens >= 0 else None
    except (ValueError, AttributeError):
        return None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cap", type=int, default=500)
    parser.add_argument("--bind", help="optional second listening address for containers")
    args = parser.parse_args()
    try:
        proxy = Proxy.from_env(args.cap, sys.stderr)
        with proxy.start(args.bind) as (local, additional):
            print(local, flush=True)
            if additional:
                print(additional, flush=True)
            Event().wait()
    except KeyboardInterrupt:
        pass
    except (ValueError, OSError):
        parser.exit(1, "Unable to start the benchmark proxy. Check its configuration.\n")


if __name__ == "__main__":
    main()
