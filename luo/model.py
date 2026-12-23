"""Chat-completions JSON client with shared SQLite usage accounting. No retries."""

import base64
import binascii
import copy
import http.client
import ipaddress
import json
import os
import re
import socket
import sqlite3
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from urllib.parse import urlsplit

from . import preview_image


class ModelError(Exception):
    """Only a fixed code is suitable for logs. Never echo provider errors."""

    def __init__(self, code: str, *, unsent=False):
        super().__init__(code)
        self.code = code
        self.unsent = unsent  # certain that no model was asked


class _Place:
    """One way to hold a CallGate, used like a threading.Lock."""

    def __init__(self, gate, size=1, *, job=False):
        self._gate, self._size, self._job = gate, size, job

    def _fits(self):
        gate = self._gate
        return gate.used + self._size <= gate.SIZE and not (self._job and (gate.jobs or gate.waiting))

    def acquire(self, blocking=True, timeout=-1):
        gate = self._gate
        with gate.changed:
            gate.waiting += not self._job
            try:
                if not gate.changed.wait_for(self._fits, (None if timeout < 0 else timeout) if blocking else 0):
                    return False
                gate.used += self._size
                gate.jobs += self._job
                return True
            finally:
                gate.waiting -= not self._job
                gate.changed.notify_all()

    @contextmanager
    def queued(self):
        """Stay in line between several tries. Background work would slip in between them."""
        gate = self._gate
        with gate.changed:
            gate.waiting += not self._job
        try:
            yield
        finally:
            with gate.changed:
                gate.waiting -= not self._job
                gate.changed.notify_all()

    def release(self):
        gate = self._gate
        with gate.changed:
            gate.used -= self._size
            gate.jobs -= self._job
            gate.changed.notify_all()

    def locked(self):
        return self._gate.used > 0

    def __enter__(self):
        return self.acquire()

    def __exit__(self, *_):
        self.release()


class CallGate(_Place):
    """The lock around chat model calls. Two fit at once, as many as web/plan.mjs takes.

    `background` is for work that nobody waits for. It gets one of the two places at most, and
    only while no reply waits for one. `everything` takes both, to change the provider.
    """
    SIZE = 2

    def __init__(self):
        super().__init__(self)
        self.changed = threading.Condition()
        self.used = self.jobs = self.waiting = 0
        self.background = _Place(self, job=True)
        self.everything = _Place(self, self.SIZE)


def _day(now):
    try:
        return datetime.fromtimestamp(now, timezone.utc).date().isoformat()
    except (TypeError, OverflowError, ValueError, OSError):
        raise ModelError('invalid_clock') from None


def _endpoint(raw, allow_remote):
    if not raw or not raw.isascii() or re.search(r'[^!-~]|[?#@\\]', raw):
        raise ModelError('bad_endpoint')
    try:
        url = urlsplit(raw)
        host, port = url.hostname, url.port
    except ValueError:
        raise ModelError('bad_endpoint') from None
    if not host or port == 0 or url.scheme not in ('http', 'https') or '%' in host:
        raise ModelError('bad_endpoint')
    try:
        local = ipaddress.ip_address(host).is_loopback
    except ValueError:
        local = host == 'localhost'
    if not local and (not allow_remote or url.scheme != 'https'):
        raise ModelError('remote_disabled')
    path = url.path.rstrip('/') or '/v1'
    if not re.fullmatch(r'(?:/[a-zA-Z0-9_-]+)*/v1', path):
        raise ModelError('bad_endpoint')
    return url.scheme, host, port, path + '/chat/completions'


def _encode(obj):
    return json.dumps(obj, ensure_ascii=False, allow_nan=False, separators=(',', ':')).encode()


class TextPayload(dict):
    """A user message sent word for word. The mapping only carries host labels such as `task`."""

    def __init__(self, text, **labels):
        super().__init__(labels)
        self.text = text


def _content(payload):
    return payload.text.encode() if isinstance(payload, TextPayload) else _encode(payload)


def development_prompt(messages: list[dict]) -> str:
    """Write the development conversation for routes that take one user message."""
    names = {'user': '任务与工具结果', 'assistant': '你之前的输出'}
    parts = []
    for message in messages:
        role = message.get('role')
        parts.append(f"### {names.get(role, role)}\n{message.get('content', '')}")
    parts.append('### 现在输出下一步（只要一个 JSON 对象）')
    return '\n\n'.join(parts)


def _with_note(text, images):
    note = preview_image.explain(images)
    return text + b'\n\n' + note.encode() if note else text


def _check_image(uri):
    line, sep, data = uri.partition(',')
    if not sep or len(data) > 5_592_408 or line not in (
        'data:image/png;base64', 'data:image/jpeg;base64',
        'data:image/webp;base64', 'data:image/gif;base64',
    ):
        raise ModelError('invalid_image')
    try:
        raw = base64.b64decode(data, validate=True)
    except (binascii.Error, ValueError):
        raise ModelError('invalid_image') from None
    signature = {'png': b'\x89PNG\r\n\x1a\n', 'jpeg': b'\xff\xd8\xff', 'gif': b'GIF', 'webp': b'RIFF'}
    kind = line.removeprefix('data:image/').removesuffix(';base64')
    if (len(raw) > 4 * 1024**2 or not raw.startswith(signature[kind])
            or (kind == 'webp' and raw[8:12] != b'WEBP')):
        raise ModelError('invalid_image')
    return len(raw)


# Self-development calls (luo/devagent.py): long code in, long code out.
DEV_MAX_OUTPUT = 8000
DEV_MAX_TIMEOUT = 180.0
DEV_INPUT_BYTES = 262144
DEV_RESPONSE_BYTES = 524288


def _dial(address, timeout, source_address=None):
    # One budget for all addresses of the host, not one each.
    end, last = time.monotonic() + timeout, OSError()
    for target in dict.fromkeys(row[4][:2] for row in socket.getaddrinfo(*address, type=socket.SOCK_STREAM)):
        left = end - time.monotonic()
        if left <= 0:
            raise TimeoutError
        try:
            return socket.create_connection(target, left, source_address)
        except OSError as error:
            last = error
    raise last


def _post(endpoint, key, data, timeout, limit=131072, *, unsupported=None, connection=None, auth=None, catalog=False):
    scheme, host, port, path = endpoint
    client = http.client.HTTPSConnection if scheme == 'https' else http.client.HTTPConnection
    conn = connection or client(host, port=port, timeout=timeout)
    if connection is None:
        conn._create_connection = _dial
    headers = {'Content-Type': 'application/json', 'Accept': 'application/json', 'Connection': 'close'}
    if auth is not None:
        headers.update(auth)
    elif key:
        headers['Authorization'] = 'Bearer ' + key
    try:
        # No redirections, automatic proxies, retries, arbitrary tools or file references.
        start = time.monotonic()
        conn.request('GET' if catalog else 'POST', path, body=data, headers=headers)
        sock = conn.sock  # getresponse() lets go of it on "Connection: close"
        if sock:
            sock.settimeout(max(.05, start + timeout - time.monotonic()))
        with conn.getresponse() as response:
            if response.status != 200:
                # Only the Responses client needs to distinguish unsupported tools.
                # Do not expose the response body in exceptions or logs.
                if unsupported and 400 <= response.status < 500:
                    try:
                        error = bytearray()
                        while len(error)<8192 and time.monotonic()-start<timeout:
                            part = response.read1(8192-len(error))
                            if not part:break
                            error.extend(part)
                        rejected = unsupported(error)
                    except (OSError, http.client.HTTPException, ValueError, RecursionError):
                        rejected = False
                    if rejected:
                        raise ModelError('unsupported_model')
                # Only her own gateway can say that it passed nothing on.
                own = (host, port) == ('127.0.0.1', 18766) and response.getheader('X-Not-Sent')
                raise ModelError('http_' + str(response.status), unsent=bool(own))
            body = bytearray()
            while True:
                if time.monotonic() - start > timeout:
                    raise ModelError('timeout')
                if sock and not response.isclosed():  # a finished body has closed the socket
                    sock.settimeout(max(.05, start + timeout - time.monotonic()))
                part = response.read1(16384)
                if not part:
                    break
                body.extend(part)
                if len(body) > limit:
                    raise ModelError('response_too_large')
            if time.monotonic() - start > timeout:
                raise ModelError('timeout')
            value = json.loads(body.decode('utf-8'))
            if not isinstance(value, dict) and not (catalog and isinstance(value, list)):
                raise ModelError('bad_response')
            return value
    except TimeoutError:
        raise ModelError('timeout') from None
    except (OSError, http.client.HTTPException):
        raise ModelError('transport') from None
    except (ValueError, RecursionError):
        raise ModelError('bad_response') from None
    finally:
        conn.close()


def _meter(result, *, responses=False):
    usage = result.get('usage')
    if not isinstance(usage, dict):
        return 0, 0, 0
    def count(key):
        value = usage.get(key)
        return value if type(value) is int and 0 <= value <= 10**10 else 0
    prompt, output = map(count, ('input_tokens','output_tokens') if responses else ('prompt_tokens','completion_tokens'))
    total = count('total_tokens')
    if not responses and not total and not (prompt and output):
        return 0, 0, 0
    return max(total, prompt + output), prompt, output


def _cached(result):
    """Prompt tokens the provider served from its cache, already part of the prompt count."""
    usage = result.get('usage')
    if not isinstance(usage, dict):
        return 0
    details = usage.get('prompt_tokens_details') or usage.get('input_tokens_details')
    value = details.get('cached_tokens') if isinstance(details, dict) else usage.get('cache_read_input_tokens')
    return value if type(value) is int and 0 <= value <= 10**10 else 0


def _answer(result):
    try:
        choice = result['choices'][0]
        if choice.get('finish_reason') not in ('stop', None):
            raise ModelError('incomplete')
        text = choice['message']['content']
        if not isinstance(text, str) or len(text.encode()) > 16384:
            raise ModelError('invalid_output')
        obj = json.loads(text)
        if not isinstance(obj, dict):
            raise ModelError('invalid_output')
        _encode(obj)  # Reject non-finite numbers and invalid Unicode.
        return obj
    except (ValueError, KeyError, TypeError, IndexError, AttributeError, RecursionError):
        raise ModelError('invalid_output') from None


# The provider turned the request away before generating anything.
_REFUSED = frozenset('http_%d' % n for n in (400, 401, 402, 403, 404, 413, 422, 424, 429)) | {'unsupported_model'}


class Model:
    """The caller owns transactions. Keep charge records even after a ModelError."""
    receipt = None  # total, prompt, output and charged tokens of the last call that was counted

    def __init__(self, db: sqlite3.Connection, *, env=None, connect=None):
        self.db = db
        self._connect = connect
        config = os.environ if env is None else env
        self.base = config.get('LUO_BASE_URL', '')
        self.allow_remote = config.get('LUO_ALLOW_REMOTE') == '1'
        self.key = config.get('LUO_API_KEY', '')
        self.model = config.get('LUO_MODEL', '').strip()
        self.vision = config.get('LUO_VISION_MODEL', '').strip() or self.model
        try:
            self.daily_calls = int(config.get('LUO_DAILY_CALLS', '120'))
            self.daily_tokens = int(config.get('LUO_DAILY_TOKENS', '250000'))
            self.max_output = int(config.get('LUO_MAX_OUTPUT', '768'))
            self.timeout = float(config.get('LUO_TIMEOUT', '20'))
            if not (0 <= self.daily_calls <= 10**6 and 0 <= self.daily_tokens <= 10**10
                    and 1 <= self.max_output <= 4096 and 0.05 <= self.timeout <= 90):
                raise ValueError
        except (ValueError, TypeError, OverflowError):
            raise ModelError('bad_config') from None
        self.db.execute("""CREATE TABLE IF NOT EXISTS luo_model_usage (
            day TEXT PRIMARY KEY, calls INTEGER DEFAULT 0, failures INTEGER DEFAULT 0,
            reserved_tokens INTEGER DEFAULT 0, actual_tokens INTEGER DEFAULT 0,
            charged_tokens INTEGER DEFAULT 0, metered_calls INTEGER DEFAULT 0,
            prompt_tokens INTEGER DEFAULT 0, completion_tokens INTEGER DEFAULT 0,
            images INTEGER DEFAULT 0, search_calls INTEGER DEFAULT 0,
            cached_tokens INTEGER DEFAULT 0)""")
        present = {c[1] for c in db.execute('PRAGMA table_info(luo_model_usage)')}
        for column in ('search_calls', 'cached_tokens'):
            if column not in present:
                db.execute(f'ALTER TABLE luo_model_usage ADD COLUMN {column} INTEGER DEFAULT 0')

    def usage(self, now: int) -> dict:
        day = _day(now)
        cur = self.db.execute('SELECT * FROM luo_model_usage WHERE day=?', (day,))
        row = cur.fetchone()
        values = {col[0]: (row[i] if row else 0) for i, col in enumerate(cur.description)}
        values.update(day=day, daily_calls=self.daily_calls, daily_tokens=self.daily_tokens)
        return values

    def _request(self, system, payload, images):
        if not self.base or not self.model:
            raise ModelError('not_configured')
        if self.key and not re.fullmatch(r'[!-~]{1,4096}', self.key):
            raise ModelError('bad_config')
        endpoint = _endpoint(self.base, self.allow_remote)
        if not (isinstance(system, str) and isinstance(payload, dict)
                and isinstance(images, list) and all(isinstance(i, str) for i in images)):
            raise ModelError('bad_input')
        if len(images) > 4 or sum(map(_check_image, images)) > 8 * 1024**2:
            raise ModelError('images_too_large')
        try:
            text = _with_note(_content(payload), images)
            size = len(text) + len(system.encode())
            if size > 65536:
                raise ModelError('input_too_large')
            content = text.decode()
            if images:
                content = [{'type': 'text', 'text': content}] + [
                    {'type': 'image_url', 'image_url': {'url': uri}} for uri in images]
            body = _encode({
                'model': self.vision if images else self.model,
                'messages': [{'role': 'system', 'content': system}, {'role': 'user', 'content': content}],
                'response_format': {'type': 'json_object'},
                'max_tokens': self.max_output,
                'stream': False,
            })
        except (ValueError, TypeError, RecursionError):
            raise ModelError('bad_input') from None
        # A planning estimate, never labelled as provider usage.
        reserve = 96 + size + 2048 * len(images) + self.max_output
        return endpoint, body, reserve

    def _reserve(self, day, reserve, images=0, *, search_cap=None):
        self.db.execute('INSERT OR IGNORE INTO luo_model_usage(day) VALUES (?)', (day,))
        # rowcount belongs to the connection, so a call on another thread could change it before it is read.
        granted = self.db.execute("""UPDATE luo_model_usage SET calls=calls+1,
            reserved_tokens=reserved_tokens+?, charged_tokens=charged_tokens+?, images=images+?,
            search_calls=search_calls+? WHERE day=? AND calls<? AND charged_tokens+?<=?
            AND (? IS NULL OR search_calls<?) RETURNING day""",
            (reserve, reserve, images, int(search_cap is not None), day, self.daily_calls,
             reserve, self.daily_tokens, search_cap, search_cap)).fetchall()
        if not granted:
            raise ModelError('budget')
        self.receipt = 0, 0, 0, reserve  # stays if the disk refuses the settlement

    def _estimate(self, reserve, images):
        """What a call without reported usage probably cost: three bytes a token, and its pictures."""
        pictures = 2048 * len(images)
        return (reserve - self.max_output - pictures) // 3 + pictures

    def _settle(self, day, reserve, failed, total, prompt, output, *, code='', estimate=None):
        # Known usage counts as reported. A refused request used nothing. Otherwise estimate.
        charge = total or (0 if code in _REFUSED else reserve if estimate is None else min(estimate, reserve))
        self.db.execute("""UPDATE luo_model_usage SET failures=failures+?,
            reserved_tokens=max(0,reserved_tokens-?),actual_tokens=actual_tokens+?, charged_tokens=charged_tokens+?,
            metered_calls=metered_calls+?, prompt_tokens=prompt_tokens+?,
            completion_tokens=completion_tokens+? WHERE day=?""",
            (failed, reserve, total, charge - reserve, int(total > 0), prompt, output, day))
        self.receipt = total, prompt, output, charge
        return charge

    def _count_cached(self, day, result):
        cached = _cached(result)
        if cached:
            self.db.execute('UPDATE luo_model_usage SET cached_tokens=cached_tokens+? WHERE day=?', (cached, day))

    def _send(self, endpoint, body, timeout, limit=131072):
        if self._connect is None:
            return _post(endpoint, self.key, body, timeout, limit)
        scheme, host, port, _ = endpoint
        client = http.client.HTTPSConnection if scheme == 'https' else http.client.HTTPConnection
        connection = client(host, port=port, timeout=timeout)
        # Reuse the normal HTTP client, including verified TLS and hostname handling.
        connection._create_connection = self._connect
        return _post(endpoint, self.key, body, timeout, limit, connection=connection)

    def generate(self, system: str, payload: dict, images: list[str], now: int) -> dict:
        day = _day(now)
        endpoint, body, reserve = self._request(system, payload, images)
        self._reserve(day, reserve, len(images))
        failed, total, prompt, output, code = 1, 0, 0, 0, ''
        estimate = self._estimate(reserve, images)
        try:
            result = self._send(endpoint, body, self.timeout)
            total, prompt, output = _meter(result)
            self._count_cached(day, result)
            answer = _answer(result)
            failed = 0
            return answer
        except ModelError as error:
            code = error.code
            if error.unsent:
                estimate = 0
            raise
        finally:
            self._settle(day, reserve, failed, total, prompt, output, code=code, estimate=estimate)


def complete(client, system, text, *, max_output=DEV_MAX_OUTPUT, timeout=DEV_MAX_TIMEOUT):
    """One long-form call for the dev agent. Returns (reply text, total tokens).

    The request goes exactly where ``client.generate`` would send it (same
    endpoint, key and model; the client's own _request builds the body, so
    subclass adjustments apply), with three differences: the user message is
    the given plain text, the output cap and timeout are the larger ones
    passed here, and nothing is written to the chat usage table. The caller
    meters the call in the dev ledger.

    The reply is not parsed. A reply cut off at the output cap comes back as
    whatever text arrived (possibly empty) so the caller can ask for smaller steps.
    """
    if not (isinstance(system, str) and isinstance(text, str) and type(max_output) is int
            and 1 <= max_output <= DEV_MAX_OUTPUT and 0.05 <= timeout <= DEV_MAX_TIMEOUT):
        raise ModelError('bad_input')
    if len(system.encode()) + len(text.encode()) > DEV_INPUT_BYTES:
        raise ModelError('input_too_large')
    clone = copy.copy(client)
    clone.max_output = max_output
    prepared = clone._request(system, {}, [])
    try:
        fields = json.loads(prepared[-2])
        fields['messages'][-1]['content'] = text
        body = _encode(fields)
    except (ValueError, TypeError, KeyError, IndexError, RecursionError):
        raise ModelError('bad_input') from None
    try:
        if len(prepared) == 3:
            # Chat-completions shape: Model and its subclasses.
            result = clone._send(prepared[0], body, timeout, DEV_RESPONSE_BYTES)
            tokens = _meter(result)[0]
            choice = result['choices'][0]
            if choice.get('finish_reason') not in ('stop', 'length', None):
                raise ModelError('incomplete')
            reply = choice['message']['content']
        else:
            # Messages shape: ClaudeModel returns (body, reserve).
            from . import anthropic
            body = _encode(dict(fields, system=anthropic.reusable(system)))
            options = {'connect': clone._connect} if clone._connect is not None else {}
            result = anthropic._post(clone.key, body, timeout, **options)
            tokens = sum(anthropic._meter(result))
            if result.get('type') != 'message' or result.get('stop_reason') not in ('end_turn', 'max_tokens'):
                raise ModelError('incomplete')
            reply = ''.join(block['text'] for block in result['content']
                            if isinstance(block, dict) and block.get('type') == 'text')
    except (KeyError, TypeError, IndexError, AttributeError):
        raise ModelError('invalid_output') from None
    if reply is None:
        reply = ''
    if not isinstance(reply, str):
        raise ModelError('invalid_output')
    return reply, tokens
