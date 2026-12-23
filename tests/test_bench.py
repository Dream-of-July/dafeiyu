"""Offline checks and the synthetic OpenAI endpoint for the end-to-end run."""

from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import ExitStack, nullcontext, redirect_stdout, redirect_stderr
from http.client import HTTPResponse
from http.server import BaseHTTPRequestHandler
from io import BytesIO, StringIO
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from threading import Event, Timer
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bench"))
import gateway
from proxy import Proxy, encode, serve
import run_all
from run_dsh import launch_config, reply_text
import run_maibot
from score import markdown, summarize


class Exchange:
    def __init__(self, request):
        self.input = BytesIO(request)
        self.output = BytesIO()

    def makefile(self, mode, *_):
        return self.input if mode == "rb" else self.output

    def sendall(self, data):
        self.output.write(data)


class Upstream:
    status = 200

    def __init__(self):
        self.requests = []
        self.payload = b'{"usage":{"total_tokens":7},"choices":[]}'
        self.content_type = "application/json"

    def connect(self):
        return self

    def request(self, *args):
        self.requests.append(args)

    def getresponse(self):
        return self

    def __enter__(self):
        return self

    def __exit__(self, *_):
        pass

    def getheader(self, _, default):
        return self.content_type or default

    def read(self):
        return self.payload

    def close(self):
        pass

    def readline(self):
        return self.stream.readline()


class ProxyTest(unittest.TestCase):
    def setUp(self):
        self.log = StringIO()
        self.proxy = Proxy("http://localhost/v1", "same-model", "fixture-authorization", 3, self.log)
        self.upstream = Upstream()
        self.proxy.connect = self.upstream.connect

    def send(self, route, payload=None):
        body = encode(payload) if payload is not None else b""
        method = "POST" if payload is not None else "GET"
        request = (
            f"{method} {route} HTTP/1.0\r\nAuthorization: Bearer client-placeholder\r\n"
            f"Content-Length: {len(body)}\r\n\r\n"
        ).encode() + body
        exchange = Exchange(request)
        self.proxy.handler()(exchange, ("127.0.0.1", 1234), None)
        return exchange.output.getvalue()

    def test_routes_cap_model_tools_and_private_logging(self):
        tools = [{"type": "function", "function": {"name": "example"}}]
        payload = {"model": "original-model", "input": "fixture-message", "tools": tools, "stream": True}
        response = self.send("/dsh/r1-judge/v1/responses", payload)
        self.assertIn(b"200 OK", response)
        method, path, body, headers = self.upstream.requests[0]
        self.assertEqual((method, path), ("POST", "/v1/responses"))
        self.assertEqual(json.loads(body), dict(payload, model="same-model"))
        self.assertEqual(headers["Authorization"], "Bearer fixture-authorization")
        self.assertNotIn(b"fixture-authorization", response)
        self.assertIn(b"200 OK", self.send("/dafeiyu/v1/models"))
        response = self.send("/maibot/v1/embeddings", {"input": ["a", "b"]})
        vectors = json.loads(response.split(b"\r\n\r\n", 1)[1])["data"]
        self.assertEqual([row["embedding"] for row in vectors], [[1.0, 0.0, 0.0]] * 2)
        self.assertIn(b"429", self.send("/maibot/v1/chat/completions", payload))
        self.assertEqual(len(self.upstream.requests), 2)
        self.assertEqual(self.proxy.stats("dsh", "r1-judge")["calls"], 1)
        self.assertEqual(self.proxy.stats("dafeiyu", None)["models"], 1)
        self.assertEqual(self.proxy.stats("maibot", None), {
            "calls": 1, "embeddings": 1, "models": 0, "error": 429,
        })
        log = self.log.getvalue()
        for secret in ("fixture-authorization", "client-placeholder", "fixture-message", "original-model"):
            self.assertNotIn(secret, log)
        records = list(map(json.loads, log.splitlines()))
        self.assertEqual(records[0]["tokens"], 7)
        self.assertEqual(set(records[0]), {"source", "count", "tokens", "elapsed_ms", "status"})
        self.assertEqual([item["count"] for item in records], [1, 1, 1, 2])

    def test_upstream_error_body_is_not_returned(self):
        self.upstream.status = 401
        self.upstream.payload = b"fixture-authorization"
        response = self.send("/dafeiyu/v1/chat/completions", {"model": "different"})
        self.assertIn(b"401", response)
        self.assertNotIn(self.upstream.payload, response)

    def test_sse_events_are_forwarded_and_metered(self):
        wire = b'data: {"response":{"usage":{"total_tokens":16}}}\n\ndata: [DONE]\n\n'
        self.upstream.content_type = "text/event-stream"
        self.upstream.stream = BytesIO(wire)
        response = self.send("/dsh/v1/responses", {"stream": True})
        self.assertIn(b"Content-Type: text/event-stream", response)
        self.assertEqual(response.split(b"\r\n\r\n", 1)[1], wire)
        self.assertEqual(json.loads(self.log.getvalue())["tokens"], 16)


class ScoreTest(unittest.TestCase):
    def test_frozen_labels_and_failed_rows(self):
        def row(scene, *texts, error=None, calls=2):
            return dict(scene=scene, system="test", replies=[dict(t=1, text=t) for t in texts],
                        error=error, calls=calls)

        summary = summarize(
            [row("split", "字"), row("split", "# A", "- b"), row("split"),
             row("quiet"), row("quiet", error="timeout"),
             row("ask", "# 标题", error="broken", calls=100),
             row("any", "1. ignored", calls=99)],
            dict(split="reply", quiet="silent", ask="reply", any="any"),
        )
        self.assertEqual(summary["test"], dict(
            reply=2 / 3, silent=1, split=1 / 3, chars=2.5, messages=1.5,
            markdown=2, calls=2, errors=2,
        ))
        self.assertIn("66.7%", markdown(summary))

    def test_dsh_silence(self):
        self.assertEqual(reply_text("  [沉默]\n"), "")
        self.assertEqual(reply_text(" \n"), "")
        self.assertEqual(reply_text("[沉默] 之后再说"), "[沉默] 之后再说")


class FakeModel(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def reply(self, payload):
        data = encode(payload)
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        self.reply({"object": "list", "data": [{"id": "bench-local", "object": "model"}]})

    def do_POST(self):
        request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        model = request["model"]
        usage = {"prompt_tokens": 12, "completion_tokens": 4, "total_tokens": 16}
        text = "收到合成测试。"
        message = {"role": "assistant", "content": text}
        reason = "stop"
        if (request.get("response_format") or {}).get("type") == "json_object":
            message["content"] = json.dumps({"say": [text]}, ensure_ascii=False)
        if any(tool.get("function", {}).get("name") == "reply" for tool in request.get("tools", [])):
            # Exercise MaiBot's planner and replyer, including actual delivery.
            message["content"] = None
            message["tool_calls"] = [{
                "id": "call_fixture", "type": "function",
                "function": {"name": "reply", "arguments": '{"chat_anlyze":"合成群聊测试。"}'},
            }]
            reason = "tool_calls"
        base = {"id": "chatcmpl-bench", "model": model, "created": 1}
        if not request.get("stream"):
            self.reply(dict(base, object="chat.completion", usage=usage, choices=[
                {"index": 0, "message": message, "finish_reason": reason}
            ]))
            return
        if reason == "tool_calls":
            message["tool_calls"][0]["index"] = 0
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        for delta, finish in [(message, None), ({}, reason)]:
            self.wfile.write(b"data: " + encode(dict(base, object="chat.completion.chunk", usage=usage,
                choices=[{"index": 0, "delta": delta, "finish_reason": finish}])) + b"\n\n")
        self.wfile.write(b"data: [DONE]\n\n")


class StrictGateway(BaseHTTPRequestHandler):
    authorization = "Bearer fixture-authorization"
    usage = {"prompt_tokens": 12, "completion_tokens": 4, "total_tokens": 16}

    def log_message(self, *_):
        pass

    def respond(self, status, payload):
        data = encode(payload)
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def authorized(self):
        return (self.headers.get("Host") == f"127.0.0.1:{self.server.server_port}"
                and self.headers.get("Authorization") == self.authorization
                and not self.headers.get("Origin"))

    def do_GET(self):
        if not self.authorized():
            self.respond(403, {})
        elif self.path != "/health":
            self.respond(400, {})
        else:
            self.respond(200, self.server.RequestHandlerClass.health())

    def do_POST(self):
        if not self.authorized():
            self.respond(403, {})
            return
        try:
            length = int(self.headers.get("Content-Length", 0))
        except ValueError:
            length = 0
        if (self.path != "/v1/chat/completions"
                or self.headers.get("Content-Type") != "application/json"
                or not 0 < length <= 12582912):
            self.respond(400, {})
            return
        try:
            data = gateway.json_object(self.rfile.read(length))
            system, user = data["messages"]
            valid = (data["model"] == "gpt-6.1-terra" and data["stream"] is False
                     and data["max_tokens"] == 8000
                     and data["response_format"] == {"type": "json_object"}
                     and not {"tools", "tool_choice", "functions", "function_call"} & data.keys()
                     and system["role"] == "system" and isinstance(system["content"], str)
                     and user["role"] == "user")
            content = user["content"]
            if not isinstance(content, str):
                valid = valid and isinstance(content, list) and 1 <= len(content) <= 5 and all(
                    (part["type"] == "text" and isinstance(part["text"], str))
                    or (part["type"] == "image_url" and part["image_url"]["url"].startswith(
                        ("data:image/jpeg;base64,", "data:image/png;base64,",
                         "data:image/gif;base64,", "data:image/webp;base64,")))
                    for part in content
                )
        except (ValueError, KeyError, TypeError, AttributeError):
            valid = False
        if not valid:
            self.respond(400, {})
            return
        self.respond(*self.server.RequestHandlerClass.generate(data))

    @classmethod
    def envelope(cls, value):
        return {"choices": [{"finish_reason": "stop", "message": {"role": "assistant", "content": value}}],
                "usage": cls.usage}


class ReplayGateway(StrictGateway):
    tool_calls = 0
    tool_results = 0
    native = 0
    marker_file = "bench-gateway-fixture.txt"

    @staticmethod
    def health():
        return {"selected": "subscription", "devBusy": False}

    @classmethod
    def generate(cls, request):
        system, user = [message["content"] for message in request["messages"]]
        definitions = next((line.removeprefix("Function definitions: ") for line in system.splitlines()
                            if line.startswith("Function definitions: ")), None)
        text = "收到合成测试。"
        if definitions is not None:
            roles = [json.loads(line) for line in user.splitlines() if line.startswith('{"role":')]
            returned = {message.get("tool_call_id"): message for message in roles if message["role"] == "tool"}
            if returned:
                calls = {call["id"]: call["function"]["name"] for message in roles if message["role"] == "assistant"
                         for call in message.get("tool_calls", [])}
                if any(calls.get(id_) == "write" and cls.marker_file in str(result["content"])
                       and "Created file" in str(result["content"]) for id_, result in returned.items()):
                    cls.tool_results += 1
                else:
                    return 502, {}
                answer = {"content": text, "tool_calls": []}
            elif any(tool["name"] == "write" for tool in json.loads(definitions)):
                cls.tool_calls += 1
                answer = {"content": None, "tool_calls": [
                    {"name": "write", "arguments": {"file_path": cls.marker_file, "content": "synthetic fixture"}},
                ]}
            else:
                return 502, {}
        elif system.endswith('Return one JSON object of the form {"content": string}.'):
            answer = {"content": text}
        else:
            cls.native += 1
            answer = {"say": [text]}
        return 200, cls.envelope(json.dumps(answer, ensure_ascii=False))


def exchange(handler, route, body, headers, method="POST", server=None):
    wire = f"{method} {route} HTTP/1.0\r\n"
    wire += "".join(f"{name}: {value}\r\n" for name, value in headers.items())
    connection = Exchange(wire.encode() + b"\r\n" + (body or b""))
    handler(connection, ("127.0.0.1", 1234), server)
    response = HTTPResponse(Exchange(connection.output.getvalue()))
    response.begin()
    return response


class GatewayConnection:
    def __init__(self, handler):
        self.handler = handler

    def request(self, method, path, data, headers):
        server = SimpleNamespace(server_port=19234, RequestHandlerClass=self.handler)
        headers = dict(headers, Host="127.0.0.1:19234")
        if data is not None:
            headers["Content-Length"] = len(data)
        self.response = exchange(self.handler, path, data, headers, method, server)

    def getresponse(self):
        return self.response

    def close(self):
        pass


class GatewayTest(unittest.TestCase):
    def setUp(self):
        self.log = StringIO()
        self.proxy = Proxy("http://127.0.0.1:19234", gateway.MODEL, "fixture-authorization",
                           100, self.log, gateway_mode=True)
        self.posts, self.events = [], []
        self.selected, self.active_model = "subscription", gateway.MODEL
        self.dev_busy = False
        self.status = 200
        self.content = '{"content":"测试回复"}'
        self.on_generate = lambda: None

        def health():
            self.events.append("health")
            return {"selected": self.selected, "devBusy": self.dev_busy, "activeModel": self.active_model}

        def generate(body):
            self.events.append("chat")
            self.posts.append(body)
            self.on_generate()
            return self.status, StrictGateway.envelope(self.content)

        self.handler = type("FixtureGateway", (StrictGateway,),
                            dict(health=staticmethod(health), generate=staticmethod(generate)))
        self.proxy.connect = lambda timeout=None: GatewayConnection(self.handler)

    def send(self, body, kind="chat/completions", scene="r1-judge"):
        data = encode(body)
        return exchange(self.proxy.handler(), f"/dsh/{scene}/v1/{kind}", data, {"Content-Length": len(data)})

    def native(self):
        return {"model": "old", "max_tokens": 1536, "stream": False,
                "response_format": {"type": "json_object"}, "temperature": 0.25,
                "messages": [{"role": "system", "content": "原提示  \n"},
                             {"role": "user", "content": [{"type": "text", "text": " 原话 "}]}]}

    def translated(self, **fields):
        return dict(messages=[{"role": "user", "content": " 合成输入 \n"}], **fields)

    def with_tools(self, **fields):
        return self.translated(tools=[{"type": "function", "function": {
            "name": "read", "description": "Read the fixture.",
            "parameters": {"type": "object", "properties": {"path": {"type": "string"}}},
        }}], **fields)

    def test_native_body_and_reply(self):
        body = self.native()
        self.content = '{ "say" : ["合成测试"] }'
        response = self.send(body)
        self.assertEqual(response.status, 200)
        self.assertEqual(response.read(), encode(StrictGateway.envelope(self.content)))
        self.assertEqual(self.posts, [dict(body, model=gateway.MODEL, max_tokens=8000)])
        self.assertEqual(self.events, ["health", "chat"])
        self.assertEqual(set(json.loads(self.log.getvalue())),
                         {"source", "count", "tokens", "elapsed_ms", "status"})
        self.assertNotIn("合成测试", self.log.getvalue())

    def test_strict_fixture_rejects_wrong_protocol(self):
        native = dict(self.native(), model=gateway.MODEL, max_tokens=8000)
        server = SimpleNamespace(server_port=19234, RequestHandlerClass=self.handler)
        for route, body, header, status in (
            ("/responses", native, {}, 400),
            ("/v1/chat/completions", native, {"Host": "localhost:19234"}, 403),
            ("/v1/chat/completions", native, {"Authorization": "Bearer other-fixture"}, 403),
            ("/v1/chat/completions", native, {"Content-Type": "application/json; charset=utf-8"}, 400),
            ("/v1/chat/completions", dict(native, max_tokens=1536), {}, 400),
            ("/v1/chat/completions", dict(native, stream=True), {}, 400),
            ("/v1/chat/completions", dict(native, tools=[]), {}, 400),
            ("/v1/chat/completions", dict(native, messages=[]), {}, 400),
        ):
            data = encode(body)
            headers = {"Host": "127.0.0.1:19234", "Authorization": self.handler.authorization,
                       "Content-Type": "application/json", "Content-Length": len(data)} | header
            with self.subTest(route=route, header=header, body=body):
                self.assertEqual(exchange(self.handler, route, data, headers, server=server).status, status)
        self.assertEqual(self.posts, [])

    def test_transcript_and_json_schema(self):
        conversation = [
            {"role": "user", "content": " input "},
            {"role": "assistant", "content": None, "tool_calls": [
                {"id": "call_prev", "type": "function", "function": {"name": "read", "arguments": "{}"}},
            ]},
            {"role": "tool", "tool_call_id": "call_prev", "name": "read", "content": "tool output"},
            {"role": "user", "content": " next "},
        ]
        schema = {"name": "answer", "schema": {"type": "object", "properties": {"answer": {"type": "integer"}}}}
        raw = '{\n  "answer" :  4\n}'
        self.content = raw
        response = self.send({"messages": [{"role": "system", "content": "first"}, *conversation[:2],
                                           {"role": "developer", "content": "second"}, *conversation[2:]],
                              "response_format": {"type": "json_schema", "json_schema": schema}})
        upstream = self.posts[0]["messages"]
        self.assertTrue(upstream[0]["content"].startswith("first\n\nsecond\n\n"))
        self.assertIn(json.dumps(schema), upstream[0]["content"])
        self.assertEqual([json.loads(line) for line in upstream[1]["content"].splitlines()], conversation)
        self.assertEqual(json.loads(response.read())["choices"][0]["message"]["content"], raw)

    def test_tools_and_sse(self):
        calls = [{"name": "read", "arguments": {"path": "测试"}}, {"name": "read", "arguments": {}}]
        self.content = json.dumps({"content": None, "tool_calls": calls})
        body = self.with_tools(tool_choice={"type": "function", "function": {"name": "read"}})
        response = self.send(body)
        upstream = self.posts[0]["messages"]
        self.assertEqual(upstream[1], body["messages"][0])
        self.assertIn(json.dumps([body["tools"][0]["function"]]), upstream[0]["content"])
        self.assertIn('requires calling "read"', upstream[0]["content"])
        choice = json.loads(response.read())["choices"][0]
        self.assertEqual(choice["finish_reason"], "tool_calls")
        self.assertIsNone(choice["message"]["content"])
        response = self.send(dict(body, stream=True, stream_options={"include_usage": True}))
        self.assertEqual(response.getheader("Content-Type"), "text/event-stream")
        frames = response.read().decode().split("\n\n")
        self.assertEqual(frames[-2:], ["data: [DONE]", ""])
        role, first, second, finish, usage = [json.loads(frame[6:]) for frame in frames[:-2]]
        self.assertEqual(role["choices"][0]["delta"], {"role": "assistant"})
        self.assertEqual({chunk["id"] for chunk in (role, first, second, finish, usage)}, {role["id"]})
        wire_calls = [frame["choices"][0]["delta"]["tool_calls"][0] for frame in (first, second)]
        self.assertEqual([call["index"] for call in wire_calls], [0, 1])
        self.assertEqual(len({call["id"] for call in wire_calls + choice["message"]["tool_calls"]}), 4)
        for wire, original in zip(wire_calls, calls):
            self.assertEqual(wire["type"], "function")
            self.assertEqual(wire["function"]["name"], original["name"])
            self.assertEqual(json.loads(wire["function"]["arguments"]), original["arguments"])
        self.assertEqual(finish["choices"][0], {"index": 0, "delta": {}, "finish_reason": "tool_calls"})
        self.assertEqual((usage["choices"], usage["usage"]), ([], StrictGateway.usage))

    def test_text_stream_and_optional_usage(self):
        response = self.send(self.translated(stream=True))
        lines = response.read().decode().splitlines()[::2]
        self.assertEqual(lines.pop(), "data: [DONE]")
        role, content, finish = [json.loads(line[6:]) for line in lines]
        self.assertEqual(role["choices"][0]["delta"]["role"], "assistant")
        self.assertEqual(content["choices"][0]["delta"]["content"], "测试回复")
        self.assertEqual(finish["choices"][0]["finish_reason"], "stop")
        self.assertNotIn("usage", finish)

    def test_equivalent_tool_shapes_are_accepted_without_another_request(self):
        call = {"name": "read", "arguments": {"path": "a"}}
        for shape in (dict(call), dict(call, arguments='{"path":"a"}'), dict(call, id="x"),
                      {"type": "function", "function": call}):
            with self.subTest(shape=shape):
                self.content = json.dumps({"tool_calls": [shape]})
                previous = len(self.posts)
                message = json.loads(self.send(self.with_tools()).read())["choices"][0]["message"]
                self.assertEqual(json.loads(message["tool_calls"][0]["function"]["arguments"]), {"path": "a"})
                self.assertEqual(len(self.posts), previous + 1)
        self.content = '{"content":"只说话"}'
        message = json.loads(self.send(self.with_tools()).read())["choices"][0]["message"]
        self.assertEqual((message["content"], "tool_calls" in message), ("只说话", False))
        self.assertFalse(self.proxy.rewrites)

    def test_invalid_model_output_is_regenerated_twice_and_upstream_status_is_not(self):
        with patch("proxy.sleep") as delay:
            for invalid in ('bad JSON', '[]', '{"content":null}',
                            '{"content":null,"tool_calls":[{"name":"wrong","arguments":{}}]}',
                            '{"content":null,"tool_calls":[{"name":"read","arguments":"[]"}]}'):
                with self.subTest(invalid=invalid):
                    self.content = invalid
                    previous = len(self.posts)
                    self.assertEqual(self.send(self.with_tools()).status, 502)
                    self.assertEqual(len(self.posts), previous + 3)
            answers = iter(("bad JSON", '{"content":"第二次对了"}'))
            self.on_generate = lambda: setattr(self, "content", next(answers))
            self.assertEqual(self.send(self.with_tools()).status, 200)
            self.on_generate = lambda: None
            for status in (424, 429, 502, 503):
                with self.subTest(status=status):
                    self.status = status
                    previous = len(self.posts)
                    self.assertEqual(self.send(self.translated()).status, status)
                    self.assertEqual(len(self.posts), previous + 1)
        delay.assert_not_called()

    def test_images_and_responses(self):
        body = self.native()
        parts = body["messages"][1]["content"]
        parts.append({"type": "image_url", "image_url": {"url": "https://example.invalid/image"}})
        self.assertEqual(self.send(body).status, 400)
        self.assertEqual(self.send(body, kind="responses").status, 400)
        self.assertEqual(self.events, [])
        parts[-1]["image_url"]["url"] = "data:image/png;base64,YWJj"
        self.assertEqual(self.send(body).status, 200)
        self.assertEqual(self.posts[0]["messages"], body["messages"])

    def test_busy_retry_rechecks_health_and_stops_at_limit(self):
        self.status, self.dev_busy = 503, True

        def clear_busy(_):
            self.status, self.dev_busy = 200, False

        with patch("proxy.sleep", side_effect=clear_busy) as delay:
            self.assertEqual(self.send(self.translated()).status, 200)
        delay.assert_called_once_with(2)
        self.assertEqual(self.events, ["health", "chat", "health", "health", "chat"])

        self.status, self.dev_busy = 503, True
        elapsed = 0

        def tick(seconds):
            nonlocal elapsed
            elapsed += seconds

        with patch("proxy.monotonic", side_effect=lambda: elapsed), patch("proxy.sleep", side_effect=tick):
            self.assertEqual(self.send(self.translated()).status, 503)
        self.assertEqual(elapsed, 60)

    def test_subscription_stays_stopped(self):
        self.selected = "api"
        response = self.send(self.translated())
        self.assertEqual(response.status, 503)
        self.assertEqual(json.loads(response.read())["error"], gateway.ROUTE_CHANGED)
        self.selected = "subscription"
        self.assertEqual(self.send(self.translated()).status, 503)
        self.assertTrue(self.proxy.stopped.is_set())
        self.assertEqual(self.events, ["health"])

    def test_paid_route_needs_its_model_named(self):
        self.proxy = Proxy("http://127.0.0.1:19234", gateway.MODEL, "fixture-authorization",
                           100, self.log, gateway_mode=True, paid_model="claude-paid")
        self.proxy.connect = lambda timeout=None: GatewayConnection(self.handler)
        self.selected, self.active_model = "api", "claude-paid"
        self.assertEqual(self.send(self.translated()).status, 200)
        self.assertEqual((self.posts[0]["model"], self.proxy.label), (gateway.MODEL, "claude-paid"))
        self.assertEqual(dict(self.proxy.spent), {"prompt_tokens": 12, "completion_tokens": 4})
        self.active_model = "claude-other"
        self.assertEqual(self.send(self.translated()).status, 503)
        self.assertTrue(self.proxy.stopped.is_set())
        self.assertEqual(len(self.posts), 1)

    def test_paid_run_refuses_the_subscription(self):
        self.proxy.paid_model = self.active_model = "claude-paid"
        self.assertEqual(self.send(self.translated()).status, 503)
        self.assertEqual(self.posts, [])

    def test_subscription_switch_during_busy_retry_prevents_another_post(self):
        self.status, self.dev_busy = 503, True
        self.on_generate = lambda: setattr(self, "selected", "api")
        with patch("proxy.sleep") as delay:
            response = self.send(self.translated())
        self.assertEqual(response.status, 503)
        self.assertEqual(json.loads(response.read())["error"], gateway.ROUTE_CHANGED)
        self.assertEqual(self.events, ["health", "chat", "health"])
        delay.assert_not_called()

    def test_serial_queue_and_scene_wait(self):
        first_active, second_queued, third_queued, release = Event(), Event(), Event(), Event()
        waiting_started = Event()
        turn = Future()
        begin = self.proxy.begin
        wait_for = self.proxy.activity.wait_for

        def track(source, scene, kind):
            result = begin(source, scene, kind)
            if scene == "r1-split":
                second_queued.set()
            elif scene == "r1-quiet":
                third_queued.set()
            return result

        def hold_first():
            if len(self.posts) == 1:
                first_active.set()
                self.assertTrue(release.wait(2))

        def track_wait(*args, **kwargs):
            waiting_started.set()
            return wait_for(*args, **kwargs)

        self.proxy.begin = track
        self.on_generate = hold_first
        with ThreadPoolExecutor(max_workers=4) as pool:
            first = pool.submit(self.send, self.translated())
            try:
                self.assertTrue(first_active.wait(1))
                second = pool.submit(self.send, self.translated(), scene="r1-split")
                self.assertTrue(second_queued.wait(1))
                third = pool.submit(self.send, self.translated(), scene="r1-quiet")
                self.assertTrue(third_queued.wait(1))
                self.assertEqual(self.events, ["health", "chat"])
                self.assertFalse(self.proxy.wait_for_scene("dsh", "r1-quiet", 0.01, 0.01))
                self.assertTrue(self.proxy.wait_for_scene("dsh", "r1-other", 0, 0))
                self.proxy.activity.wait_for = track_wait
                waiting = pool.submit(self.proxy.wait_for_scene, "dsh", "r1-split", 0, 2, [turn])
                self.assertTrue(waiting_started.wait(1))
            finally:
                release.set()
            self.assertEqual(first.result().status, 200)
            self.assertEqual(second.result().status, 200)
            self.assertEqual(third.result().status, 504)
            self.assertFalse(waiting.done())
            self.assertEqual(self.send(self.translated(), scene="r1-split").status, 200)
            turn.set_result(None)
            self.assertTrue(waiting.result())
        self.assertEqual(self.events, ["health", "chat"] * 3)

    def test_scene_waits_for_a_turn_that_is_between_model_requests(self):
        turn = Future()
        timer = Timer(0.1, turn.set_result, [None])
        timer.start()
        self.addCleanup(timer.join)
        self.assertTrue(self.proxy.wait_for_scene("dsh", "r1-tool", 0, 2, [turn]))
        self.assertTrue(turn.done())
        self.assertFalse(self.proxy.wait_for_scene("dsh", "r1-stuck", 0, 0.01, [Future()]))

    def test_run_all_stops_and_does_not_save_success(self):
        self.selected = "blocked"

        def run(*_):
            self.assertEqual(self.send(self.translated()).status, 503)

        with TemporaryDirectory() as tmp, patch.object(Proxy, "from_env", return_value=self.proxy), \
                patch.object(Proxy, "start", return_value=nullcontext(("fixture-local", None))), \
                patch("run_all.run_dsh.run", side_effect=run), redirect_stderr(StringIO()) as errors, \
                redirect_stdout(StringIO()) as output, \
                patch.object(sys, "argv", ["run_all.py", "--systems", "dsh,dafeiyu", "--scenes", "judge",
                                            "--parallel", "2", "--out", tmp]):
            with self.assertRaises(SystemExit) as exit_:
                run_all.main()
            self.assertEqual(exit_.exception.code, 1)
            self.assertEqual(errors.getvalue(), gateway.ROUTE_CHANGED + "\n")
            self.assertEqual(output.getvalue(), "")
            rows = json.loads((Path(tmp) / "results.json").read_text())
            self.assertEqual([(row["system"], row["error"]) for row in rows],
                             [("dsh", gateway.ROUTE_CHANGED)])


class BenchmarkRunTest(unittest.TestCase):
    def test_dsh_gateway_extends_mandatory_and_auxiliary_requests(self):
        with TemporaryDirectory() as tmp:
            for use_gateway in (False, True):
                home = Path(tmp) / str(use_gateway)
                launch_config(home, gateway.MODEL, "http://127.0.0.1:19234/dsh/v1", use_gateway)
                config = (home / "profiles" / "headless" / "cordis.patch.yml").read_text()
                if use_gateway:
                    self.assertIn("        timeoutMs: 240000\n", config)
                    self.assertIn("- id: session-title-llm\n  config:\n    timeoutMs: 240000\n", config)
                else:
                    self.assertNotIn("timeoutMs", config)

    def test_resume_replaces_only_the_matching_system_run_and_scene(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp)
            old = [{"system": "dsh", "run": 1, "scene": "judge", "error": "old"},
                   {"system": "dsh", "run": 2, "scene": "judge", "gateway": True},
                   {"system": "dsh", "run": 1, "scene": "split", "gateway": False},
                   {"system": "dafeiyu", "run": 1, "scene": "judge", "gateway": True}]
            results = path / "results.json"
            results.write_text(json.dumps(old))
            replacement = dict(old[0], error=None, gateway=True)
            run_all.save(path, [replacement])
            self.assertEqual(json.loads(results.read_text()), [replacement, *old[1:]])

    def test_maibot_parallel_is_independent(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(run_all.scene_workers("maibot", 12), 1)
        with patch.dict(os.environ, {"BENCH_MAIBOT_PARALLEL": "2"}):
            self.assertEqual(run_all.scene_workers("maibot", 12), 2)
            self.assertEqual(run_all.scene_workers("maibot", 1), 1)
            self.assertEqual(run_all.scene_workers("dsh", 12), 12)
        with patch.dict(os.environ, {"BENCH_MAIBOT_PARALLEL": "3"}):
            with self.assertRaisesRegex(ValueError, "BENCH_MAIBOT_PARALLEL must be 1 or 2"):
                run_all.scene_workers("maibot", 12)
            self.assertEqual(run_all.scene_workers("dafeiyu", 12), 12)

    def test_maibot_docker_arguments_and_inspected_limits(self):
        limit = str(1800 * 1024 * 1024).encode()

        def fake_docker(*args):
            if "/proc/meminfo" in args:
                return b"MemTotal: 8388608 kB\nMemAvailable: 3584000 kB\n"
            if args[0] == "inspect":
                return limit + b" " + limit if "HostConfig.Memory" in args[2] else b"none 0"
            return b""

        with patch.object(run_maibot, "docker", side_effect=fake_docker) as docker, ExitStack() as stack:
            self.assertTrue(run_maibot.start_container("fixture", stack, Event()))
        calls = [call.args for call in docker.call_args_list]
        probe, main = [args for args in calls if args[0] == "run"]
        self.assertEqual(probe, calls[0])
        self.assertIn("--rm", probe)
        self.assertIn("/proc/meminfo", probe)
        self.assertIn(run_maibot.IMAGE, probe)
        self.assertEqual(probe[probe.index("--memory") + 1], "64m")
        for key, value in {"--memory": "1800m", "--memory-swap": "1800m", "--cpus": "2",
                           "--pids-limit": "512", "--oom-score-adj": "1000"}.items():
            self.assertEqual(main[main.index(key) + 1], value)
        self.assertEqual(calls[calls.index(main) + 1][0:2], ("inspect", "--format"))

    def test_maibot_rejects_bad_inspected_limit_and_skips_low_memory(self):
        with patch.object(run_maibot, "docker", return_value=b"MemAvailable: 3583999 kB\n") as docker:
            with ExitStack() as stack, self.assertRaisesRegex(RuntimeError, "^MaiBot skipped: not enough free memory$"):
                run_maibot.start_container("fixture", stack, Event())
        self.assertEqual(docker.call_count, 1)
        self.assertIn("/proc/meminfo", docker.call_args.args)

        with patch.object(run_maibot, "docker", side_effect=[
            b"MemAvailable: 3584000 kB\n", b"", b"", b"0 0", b"", b"",
        ]) as docker:
            with self.assertRaisesRegex(RuntimeError, "^MaiBot container memory limit check failed$"):
                with ExitStack() as stack:
                    run_maibot.start_container("fixture", stack, Event())
        self.assertEqual(docker.call_args_list[-2].args, ("rm", "-f", "-v", "fixture"))

    def test_maibot_skips_startup_after_stop(self):
        stop = Event()
        stop.set()
        with patch.object(run_maibot, "docker") as docker, ExitStack() as stack:
            self.assertFalse(run_maibot.start_container("fixture", stack, stop))
        docker.assert_not_called()


if __name__ == "__main__":
    if sys.argv[1:] == ["--fake-model"]:
        from threading import Event

        with serve(FakeModel) as url:
            print(url + "/v1", flush=True)
            Event().wait()
    elif sys.argv[1:] == ["--fake-gateway"]:
        with serve(ReplayGateway) as url:
            print(url, flush=True)
            Event().wait()
    else:
        unittest.main()
