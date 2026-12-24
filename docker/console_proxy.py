"""Authenticated external facade for the internal workbench.

The internal studio only listens on loopback and requires the in-memory
``X-Dafeiyu-Internal`` secret. This facade is the only unauthenticated
listener: it answers ``GET /healthz``, serves a minimal login page, and
otherwise proxies to the internal studio after cookie + Host/Origin checks.
"""
import hashlib
import hmac
import http.client
import re
import secrets
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

_COOKIE = 'dafeiyu_console'
_SUBSCRIPTION_RETURN = (
    '<!doctype html><meta charset="utf-8">'
    '<meta http-equiv="refresh" content="0; url=/#connection">'
    '<p><a href="/#connection">返回大肥鱼工作台</a></p>'
)
_LOGIN_HEADERS = (
    ('X-Frame-Options', 'DENY'),
    ('X-Content-Type-Options', 'nosniff'),
    ('Cache-Control', 'no-store'),
    ('Content-Security-Policy', "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; frame-ancestors 'none'"),
)
LOGIN = ('<!doctype html><meta charset="utf-8"><title>大肥鱼工作台</title>'
         '<form method="post" action="/__login__">'
         '<input type="password" name="token" required autocomplete="current-password">'
         '<button type="submit">登录</button></form>')


class Facade:
    def __init__(self, token, internal_port, tier, *, allowed_hosts=(), behind_https=False):
        if isinstance(token, str):
            token = token.encode()
        self.token = token
        self.internal_port = internal_port
        self.tier = tier
        self.allowed = {h.lower() for h in allowed_hosts}
        self.behind_https = behind_https
        self.signing = secrets.token_bytes(32)
        self.failures = {}
        self.lock = threading.Lock()
        self._secret = ''
        self._ready = False

    def set_worker(self, secret, ready):
        with self.lock:
            self._secret = secret or ''
            self._ready = bool(ready and secret)

    def worker_state(self):
        with self.lock:
            return self._secret, self._ready

    def allowed_host(self, host, port):
        host = (host or '').lower()
        if host in self.allowed:
            return True
        return host in {f'127.0.0.1:{port}', f'localhost:{port}', f'[::1]:{port}'}

    def cookie_value(self, expiry):
        mac = hmac.new(self.signing, str(expiry).encode(), hashlib.sha256).hexdigest()
        return f'{expiry}.{mac}'

    def valid_cookie(self, header):
        prefix = _COOKIE + '='
        for part in (header or '').split(';'):
            part = part.strip()
            if part.startswith(prefix):
                value = part[len(prefix):]
                expiry, _, mac = value.partition('.')
                try:
                    expiry = int(expiry)
                except ValueError:
                    return False
                expected = hmac.new(self.signing, str(expiry).encode(), hashlib.sha256).hexdigest()
                return expiry > time.time() and hmac.compare_digest(mac, expected)
        return False

    def _prune_locked(self, now):
        stale = [ip for ip, hits in self.failures.items() if not hits or now - hits[-1] >= 60]
        for ip in stale:
            del self.failures[ip]

    def throttled(self, ip):
        now = time.monotonic()
        with self.lock:
            self._prune_locked(now)
            hits = [t for t in self.failures.get(ip, []) if now - t < 60]
            if hits:
                self.failures[ip] = hits
            else:
                self.failures.pop(ip, None)
            return len(hits) >= 5

    def record_failure(self, ip):
        now = time.monotonic()
        with self.lock:
            self._prune_locked(now)
            hits = [t for t in self.failures.get(ip, []) if now - t < 60]
            hits.append(now)
            self.failures[ip] = hits


def _parse_content_length(headers, limit):
    if headers.get('Transfer-Encoding') is not None:
        return None, 411
    values = headers.get_all('Content-Length')
    if not values:
        return 0, None
    if len(values) != 1 or not re.fullmatch(r'[0-9]{1,12}', values[0].strip()):
        return None, 400
    length = int(values[0].strip())
    if length > limit:
        return None, 413
    return length, None


def make_handler(facade, public_port, internal_secret=None):
    # ``internal_secret`` is kept optional for unit tests; production updates
    # ``facade.set_worker(secret, ready)`` without rebinding port 18765.
    if internal_secret is not None:
        facade.set_worker(internal_secret, True)

    class Handler(BaseHTTPRequestHandler):
        protocol_version = 'HTTP/1.1'

        def log_message(self, *args):
            pass

        def _reply(self, code, body=b'', kind='text/plain; charset=utf-8', extra=()):
            self.send_response(code)
            self.send_header('Content-Type', kind)
            self.send_header('Content-Length', str(len(body)))
            for key, value in extra:
                self.send_header(key, value)
            self.end_headers()
            if body:
                self.wfile.write(body)

        def _host_ok(self):
            hosts = self.headers.get_all('Host')
            if not hosts or len(hosts) != 1:
                return False
            host = hosts[0].strip()
            if not facade.allowed_host(host, public_port):
                return False
            origins = self.headers.get_all('Origin')
            if origins:
                if len(origins) != 1:
                    return False
                parts = urlsplit(origins[0].strip())
                if (parts.scheme not in ('http', 'https')
                        or parts.path not in ('', '/')
                        or parts.query or parts.fragment
                        or parts.username is not None or parts.password is not None
                        or parts.netloc.lower() != host.lower()):
                    return False
            return True

        def do_GET(self):
            path = self.path.split('?', 1)[0]
            if path == '/healthz':
                _secret, ready = facade.worker_state()
                code = 200 if ready else 503
                flag = b'true' if ready else b'false'
                return self._reply(
                    code,
                    b'{"ok": ' + flag + b', "tier": "' + facade.tier.encode() + b'"}',
                    'application/json',
                    extra=(('Cache-Control', 'no-store'),),
                )
            if not self._host_ok():
                return self._reply(403, '来源不被允许。已拒绝。'.encode())
            if not facade.valid_cookie(self.headers.get('Cookie')):
                return self._reply(200, LOGIN.encode(), 'text/html; charset=utf-8', extra=_LOGIN_HEADERS)
            if path == '/subscription-return':
                return self._reply(200, _SUBSCRIPTION_RETURN.encode(), 'text/html; charset=utf-8', extra=_LOGIN_HEADERS)
            self._proxy()

        def do_POST(self):
            if self.path == '/__login__':
                if not self._host_ok():
                    return self._reply(403, '来源不被允许。已拒绝。'.encode())
                self._login()
                return
            if not self._host_ok() or not facade.valid_cookie(self.headers.get('Cookie')):
                return self._reply(403, '请先登录。'.encode())
            self._proxy()

        def _non_login_write(self):
            if self.path == '/__login__':
                return self._reply(405, '不支持此方法。'.encode())
            if not self._host_ok() or not facade.valid_cookie(self.headers.get('Cookie')):
                return self._reply(403, '请先登录。'.encode())
            self._proxy()

        do_PUT = do_DELETE = do_PATCH = _non_login_write

        def _login(self):
            ip = self.client_address[0]
            if facade.throttled(ip):
                return self._reply(429, '尝试太频繁，请稍后再试。'.encode(), extra=_LOGIN_HEADERS)
            length, err = _parse_content_length(self.headers, 4096)
            if err is not None:
                return self._reply(err, '请求长度无效。'.encode(), extra=_LOGIN_HEADERS)
            body = self.rfile.read(length) if length else b''
            token = parse_qs(body.decode('utf8', 'replace')).get('token', [''])[0]
            if not hmac.compare_digest(token.encode(), facade.token):
                facade.record_failure(ip)
                return self._reply(401, '口令不对。未登录，工作台未打开。'.encode(), extra=_LOGIN_HEADERS)
            expiry = int(time.time()) + 12 * 3600
            cookie = f'{_COOKIE}={facade.cookie_value(expiry)}; HttpOnly; SameSite=Strict; Path=/'
            if facade.behind_https:
                cookie += '; Secure'
            self._reply(303, b'', extra=(('Location', '/'), ('Set-Cookie', cookie), ('Cache-Control', 'no-store')))

        def _proxy(self):
            length, err = _parse_content_length(self.headers, 64 * 1024 * 1024)
            if err is not None:
                return self._reply(err, '请求长度无效或过大，已拒绝。'.encode())
            secret, ready = facade.worker_state()
            if not secret or not ready:
                return self._reply(503, '工作台还没准备好，请稍后再试。'.encode())
            body = self.rfile.read(length) if length else b''
            headers = {}
            for name in ('X-ALuo', 'Range', 'Content-Type', 'Authorization'):
                if self.headers.get(name):
                    headers[name] = self.headers[name]
            headers['Host'] = f'127.0.0.1:{facade.internal_port}'
            headers['Origin'] = f'http://127.0.0.1:{facade.internal_port}'
            headers['X-Dafeiyu-Internal'] = secret
            conn = http.client.HTTPConnection('127.0.0.1', facade.internal_port, timeout=120)
            try:
                conn.request(self.command, self.path, body=body or None, headers=headers)
                response = conn.getresponse()
                data = response.read()
            except (OSError, http.client.HTTPException):
                return self._reply(503, '工作台还没准备好，请稍后再试。'.encode())
            finally:
                conn.close()
            self.send_response(response.status)
            for key, value in response.getheaders():
                if key.lower() in ('transfer-encoding', 'connection', 'content-length'):
                    continue
                self.send_header(key, value)
            self.send_header('Content-Length', str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    return Handler


def serve(facade, port, internal_secret=None):
    server = ThreadingHTTPServer(('0.0.0.0', port), make_handler(facade, port, internal_secret))
    server.daemon_threads = True
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server
