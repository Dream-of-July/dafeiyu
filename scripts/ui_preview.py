"""Serve the synthetic workbench on loopback, without starting the studio."""

import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import re
import socket
import socketserver
import sys

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "web"
FIXTURES = ROOT / "tests" / "fixtures"
POLICY = (
    "default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data:; media-src 'self'; connect-src 'none'; "
    "frame-ancestors 'none'; base-uri 'none'; form-action 'none'"
)


def cast(owner, pronoun):
    """The shipped characters as the service describes them. Only data is read, nothing of the studio starts."""
    sys.path.insert(0, str(ROOT))
    try:
        from luo import character_pictures
        from luo.character_data import BUILTINS
    finally:
        sys.path.remove(str(ROOT))
    return [dict(item, id=key, builtin=True, relationship=item["relationship"].format(name=owner, p=pronoun), **character_pictures.view(ROOT, key, {})) for key, item in BUILTINS.items()]


def scenario(state, name):
    """Only synthetic in-memory variations. The default exercises all four inbox types."""
    if name in ("live", "asleep"):
        # A connected evening with a real amount of chat, for judging the design.
        extra = json.loads((FIXTURES / "ui_live.json").read_text(encoding="utf-8"))
        for key, value in extra["state"].items():
            state[key] = {**state[key], **value} if isinstance(value, dict) and key in state else value
        state["responses"].update(extra["responses"])
        if name == "asleep":
            state["schedulePhase"] = "sleep"
            state["now"] += 6 * 3600
            state["paused"] = False
    if name == "setup":
        state.update(wiring="missing", connected=False, rooms=[], recent=[], current=None, groups=0, enabled=0, paused=False, modelLink=None, setup=True)
    if name == "update":
        state["news"] = True
    if name == "phone":
        state["viewer"] = "phone"
    ws = state["responses"]["ws-state"]
    if name in ("quiet", "empty"):
        for qq in (ws["qq"], state["forge"]["qq"]):
            qq["requests"] = []
        ws.update(repairs=[], needs_human=[])
        ws["updates"].update(pending=[], patches=[])
        state["recent"] = [r for r in state["recent"] if r["status"] == "sent"]
    if name == "many":
        ws["tools"].extend(dict(name=f"demo_{n}", title=f"资料整理 {n}", active=True,
                                description="整理公开资料，保留来源和时间。", version=1)
                           for n in range(1, 41))
    if name == "empty":
        state.update(rooms=[], recent=[], current=None, groups=0, enabled=0, paused=False)
        state["responses"]["browse"].update(items=[], channels=[])
        state["responses"]["inbox"]["contacts"] = []
        ws.update(tools=[], jobs=[], incidents=[])
        ws["updates"]["history"] = []
        state["forge"].update(tools=[], jobs=[])
        state["settings"]["tastes"] = []
        for qq in (ws["qq"], state["forge"]["qq"]):
            qq["grants"] = []
    return state


def assets(name="full"):
    # No filesystem fallback, directory listing, proxy, or studio endpoints.
    files = {}
    for suffix, mime in ((".css", "text/css"), (".js", "text/javascript"), (".mjs", "text/javascript"),
                         (".webp", "image/webp"), (".png", "image/png")):
        for path in WEB.glob("*" + suffix):
            if suffix == ".mjs" and not re.fullmatch(r"ui-[a-z0-9-]+\.mjs", path.name):
                continue
            if not path.is_symlink() and path.is_file():
                files["/" + path.name] = (mime, path.read_bytes())
    files["/ui-preview.mjs"] = ("text/javascript", (FIXTURES / "ui-preview.mjs").read_bytes())
    for icon in FIXTURES.glob("[0-6].svg"):
        files["/demo-icon/" + icon.name] = ("image/svg+xml", icon.read_bytes())
    # Real group numbers are digits, and the addresses accept nothing else.
    state = json.loads((FIXTURES / "ui_state.json").read_text(encoding="utf-8").replace("sample-room-", "9000"))
    state["version"] = re.search(r"__version__ = '(.+)'", (ROOT / "luo" / "__init__.py").read_text())[1]
    state["cast"] = cast(state.get("owner_name", "小满"), state.get("owner_pronoun", "她"))
    script = "window.localView = " + json.dumps(scenario(state, name), ensure_ascii=False) + ";"
    files["/local-view.js"] = ("text/javascript", script.encode())
    html = (WEB / "index.html").read_text(encoding="utf-8")
    html = html.replace("<!--SEA-->", (WEB / "sea.svg").read_text(encoding="utf-8"))
    html = html.replace("<title>", "<title>合成预览 · ")
    html = html.replace("</head>", '<script src="/local-view.js"></script></head>')
    files["/"] = files["/index.html"] = ("text/html", html.encode())
    files["/pair"] = ("text/html", (WEB / "pair.html").read_bytes())
    return files


class Preview(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        path = self.path
        if path == "/favicon.ico":
            self.send_response(204)
            self.end_headers()
            return
        asset = assets(self.server.scenario).get(path)
        if not asset:
            self.send_error(404)
            return
        mime, body = asset
        self.send_response(200)
        self.send_header("Content-Type", mime if mime in ("image/webp", "image/png") else mime + "; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Content-Security-Policy", POLICY)
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)


class PreviewServer(ThreadingHTTPServer):
    request_queue_size = 128

    def server_bind(self):
        if sys.platform == "win32":
            self.allow_reuse_address = False
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        # The preview never uses a server name and should avoid a reverse DNS lookup.
        socketserver.TCPServer.server_bind(self)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("port", nargs="?", type=int, default=18790)
    parser.add_argument("--port", type=int, dest="port_override")
    parser.add_argument("--scenario", choices=("full", "live", "asleep", "quiet", "many", "empty", "phone", "setup", "update"), default="full")
    args = parser.parse_args()
    port = args.port if args.port_override is None else args.port_override
    try:
        server = PreviewServer(("127.0.0.1", port), Preview)
    except OSError:
        sys.exit(f"端口 {port} 用不了，可能已被占用。请用 --port 换一个。")
    with server:
        server.scenario = args.scenario
        if not sys.stdout.isatty():
            sys.stdout.reconfigure(encoding="utf-8")
        print(f"合成预览  http://127.0.0.1:{server.server_address[1]}/", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
