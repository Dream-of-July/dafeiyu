"""Chat-completions JSON client with shared SQLite usage accounting. No retries."""

import base64
import binascii
import copy
import hashlib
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

from . import billing, model_facts, musing, preview_image
from .billing import share


class ModelError(Exception):
    """Only a fixed code is suitable for logs. Never echo provider errors."""

    def __init__(self, code: str, *, unsent=False):
        super().__init__(code)
        self.code = code
        self.unsent = unsent  # certain that no model was asked
        self.cache_info = None
        self.billing_info = None
        self.meter = None  # sanitized provider counts, even when the reply was rejected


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


MAX_TEXT_PARTS = 32  # web/plan.mjs convert also allows four interleaved images.


class TextPayload(dict):
    """A user message sent word for word. The mapping only carries host labels such as `task`."""

    reminder = ''
    kind = 'other'

    def __init__(self, text, *, parts=None, **labels):
        super().__init__(labels)
        self.text = text
        self.parts = tuple(parts) if parts else None
        if self.parts and (len(self.parts) > MAX_TEXT_PARTS or not all(isinstance(p, str) and p for p in self.parts)
                           or ''.join(self.parts) != text):
            raise ModelError('bad_input')


def growing(body):
    """A lookup's request, the same text as before, cut after each result already found.

    Every step repeats all of it with one more result, and Claude reuses only whole blocks."""
    head, found, tail = {}, None, {}
    for key, value in body.items():
        if key == 'tool_results':
            found = [_encode(item).decode() for item in value]
        else:
            (head if found is None else tail)[key] = value
    start = _encode(dict(head, tool_results=[])).decode()[:-2]
    parts = [start, *(',' * bool(i) + item for i, item in enumerate(found))]
    while len(parts) >= MAX_TEXT_PARTS:
        parts[:2] = [''.join(parts[:2])]
    rest = _encode(tail).decode()[1:]
    parts.append(']' + (',' if tail else '') + rest)
    payload = TextPayload(''.join(parts), parts=parts)
    payload.kind = 'lookup_step'
    payload.update(body)
    return payload


def lookup(text):
    """Is this the first text of such a request? A group or private thread starts with 【."""
    return text.startswith('{')


def _text_blocks(payload, text):
    # A note describing attached frames belongs to the variable last block.
    parts = payload.parts if isinstance(payload, TextPayload) else None
    if not parts or len(parts) == 1:
        return [dict(type='text', text=text)]
    return [dict(type='text', text=p) for p in parts[:-1]] + [
        dict(type='text', text=parts[-1]+text[len(payload.text):])]


def _blocks(payload, images, split=True):
    counts = getattr(payload, 'image_counts', ())
    if images and counts and sum(counts) == len(images):
        blocks, offset = [], 0
        for text, count in zip(payload.parts, counts, strict=True):
            batch = images[offset:offset+count]
            text = _with_note(text.encode(), batch).decode()
            if not split and blocks and blocks[-1]['type'] == 'text':
                blocks[-1]['text'] += text
            else:
                blocks.append(dict(type='text', text=text))
            blocks.extend(dict(type='image_url', image_url=dict(url=uri)) for uri in batch)
            offset += count
        return blocks
    text = _with_note(_content(payload), images).decode()
    blocks = _text_blocks(payload, text) if split else [dict(type='text', text=text)]
    return blocks + [dict(type='image_url', image_url=dict(url=uri)) for uri in images]


def _turns(parts, text_type):
    """One turn per text part or consecutive run of images, in original order."""
    if parts[0]['type'] == text_type and lookup(parts[0]['text']):
        # The cut is only for Claude. The others find a repeated beginning by themselves.
        texts = [part['text'] for part in parts if part['type'] == text_type]
        parts = [dict(parts[0], text=''.join(texts)), *(part for part in parts if part['type'] != text_type)]
    turns = []
    for part in parts:
        if part['type'] != text_type and turns and turns[-1][0]['type'] != text_type:
            turns[-1].append(part)
        else:
            turns.append([part])
    return turns


def _cache_key(name, system):
    return 'luo-' + hashlib.sha256((name+system).encode()).hexdigest()[:32]


def _openai_chat(request, *, multi=False):
    system, *turns = request['messages']
    request['prompt_cache_key'] = _cache_key(request['model'], system['content'])
    if not multi and isinstance(turns[0]['content'], list):
        parts = turns[0]['content']
        messages = [dict(role='user', content=run[0]['text'] if run[0]['type']=='text' else run)
                    for run in _turns(parts, 'text')]
        request['messages'] = [system, *messages]
    # The cache is written up to the last user message, so guidance for this one reply follows it.
    request.pop('reminder_at', None)
    if reminder := request.pop('reminder', ''):
        request['messages'] = [*request['messages'], dict(role='developer', content=reminder)]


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


def _check_image(uri, limit=4 * 1024**2):
    line, sep, data = uri.partition(',')
    if not sep or len(data) > 4 * ((limit+2)//3) or line not in (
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
    if (len(raw) > limit or not raw.startswith(signature[kind])
            or (kind == 'webp' and raw[8:12] != b'WEBP')):
        raise ModelError('invalid_image')
    return len(raw)


# Self-development calls (luo/devagent.py): long code in, long code out.
DEV_MAX_OUTPUT = 8000
DEV_MAX_TIMEOUT = 180.0
DEV_INPUT_BYTES = 4 * 1024**2
DEV_RESPONSE_BYTES = 524288


class DevReply(tuple):
    """The historical pair, with a separate receipt for the development ledger."""

    def __new__(cls, text, tokens, *, model, route, prompt, cached, cache_write, output, entry=None):
        reply = super().__new__(cls, (text, tokens))
        reply.model, reply.route = model, route
        reply.prompt, reply.cached, reply.cache_write, reply.output = prompt, cached, cache_write, output
        reply.subscription = route == 'subscription'
        reply.usd = (model_facts.development_cost(model, prompt, cached, cache_write, output, entry)
                     if tokens == prompt + output else None)
        return reply


_CONTEXT = re.compile(r'prompt is too long|context (?:length|window) (?:has been )?exceeded|'
                      r'maximum context length is [0-9,]+ tokens|input (?:token count|length)(?: \([0-9,]+\))? exceeds '
                      r'(?:the )?(?:maximum|limit)|exceeds? (?:the |your )?(?:model.s )?(?:maximum )?context window', re.I)


def context_error(result):
    if not isinstance(result, dict):
        return False
    if result.get('stop_reason') == 'model_context_window_exceeded':
        return True
    issue = result.get('error')
    return isinstance(issue, dict) and (
        (issue.get('code') or issue.get('type')) in ('context_length_exceeded', 'context_too_large', 'prompt_too_long',
                              'context_window_exceeded', 'input_too_long') or
        isinstance(issue.get('message'), str) and _CONTEXT.search(issue['message']))


def images_unsupported(result):
    issue = result.get("error") if isinstance(result, dict) else None
    if not isinstance(issue, dict):
        return False
    return (issue.get("code") in ("images_unsupported", "image_input_not_supported", "unsupported_image_input") or
            bool(re.search(r"(?:does not support|doesn't support|cannot accept|does not accept|unsupported) "
                           r"(?:input )?(?:images?\b(?! (?:format|type|size|resolution|dimension|encoding|media))|image_url|input_image|vision)|"
                           r"(?:images?|image[_ ]url|input_image|vision)(?: inputs?| content| messages?)? "
                           r"(?:(?:is|are) )?(?:not supported|unsupported|only supported)|text.only model|model (?:only supports|accepts only) text",
                           str(issue.get("message", "")), re.I)))


def _dev_content(messages):
    from .dev_files import IMAGE_BYTES
    count = size = text = 0
    for message in messages:
        content = message['content']
        if isinstance(content, str):
            text += len(content.encode())
            continue
        if message['role'] != 'user' or not isinstance(content, list) or not content:
            raise ModelError('bad_input')
        for part in content:
            if type(part) != dict:
                raise ModelError('bad_input')
            if part.get('type') == 'text' and set(part) == {'type','text'} and isinstance(part['text'], str):
                text += len(part['text'].encode())
            elif (part.get('type') == 'image_url' and set(part) == {'type','image_url'}
                  and type(part['image_url']) == dict and set(part['image_url']) == {'url'}
                  and isinstance(part['image_url']['url'], str)):
                count += 1
                size += _check_image(part['image_url']['url'], IMAGE_BYTES)
                if count > 8 or size > IMAGE_BYTES:
                    raise ModelError('images_too_large')
            else:
                raise ModelError('bad_input')
    return text, count


def _dev_usage(result, style):
    usage = result.get('usage')
    fields = ('prompt_tokens', 'completion_tokens') if style == 'chat' else ('input_tokens', 'output_tokens')
    if not isinstance(usage, dict) or not any(type(usage.get(k)) is int and 0 <= usage[k] <= 10**10
                                              for k in (*fields, 'total_tokens', 'cache_read_input_tokens',
                                                        'cache_creation_input_tokens')):
        return None
    def count(value):
        return value if type(value) is int and 0 <= value <= 10**10 else 0
    details = usage.get('prompt_tokens_details') or usage.get('input_tokens_details') or {}
    if not isinstance(details, dict):
        details = {}
    cached = count(details.get('cached_tokens', usage.get('cache_read_input_tokens', usage.get('prompt_cache_hit_tokens'))))
    written = count(usage.get('cache_creation_input_tokens', details.get('cache_write_tokens')))
    prompt = count(usage.get(fields[0]))
    output = count(usage.get(fields[1]))
    if style == 'messages':
        prompt += cached + written
    return max(count(usage.get('total_tokens')), prompt + output), prompt, cached, written, output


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


def _failure_usage(exc, issue, endpoint, key):
    """Keep only counts and safe model metadata from a provider error."""
    from .api_profiles import model_id
    _, host, port, path = endpoint
    # A proxy can serve an unrelated success body on an HTTP refusal. Only
    # accept its counts if it identifies the body as an error receipt.
    if not isinstance(issue, dict) or not (host in billing.OFFICIAL or (host, port) == ('127.0.0.1', 18766)
                                          or 'error' in issue or issue.get('status') in ('failed', 'incomplete')):
        return
    style = 'messages' if path.endswith('/messages') else 'responses' if path.endswith('/responses') else 'chat'
    exc.cache_info = _cache_info(issue, gateway=(host, port)==('127.0.0.1', 18766))
    counts = _dev_usage(issue, style)
    if not counts:
        return
    name = issue.get('model')
    if not model_id(name) or key and key in name:
        name = None
    meta = dict(model=name)
    if issue.get('route') in ('subscription', 'profile', 'openai', 'anthropic'):
        meta.update(route=issue['route'], official=issue.get('official') is True)
        ident = issue.get('profile')
        if isinstance(ident, str) and re.fullmatch('[a-f0-9]{32}', ident):
            meta['profile'] = ident
    rows = issue.get('output')
    searches = sum(isinstance(r, dict) and r.get('type') == 'web_search_call' for r in rows) if isinstance(rows, list) else 0
    exc.meter = counts
    exc.billing_info = meta, billing.writes(issue.get('usage')), searches


def _post(endpoint, key, data, timeout, limit=131072, *, unsupported=None, connection=None, auth=None, catalog=False):
    scheme, host, port, path = endpoint
    client = http.client.HTTPSConnection if scheme == 'https' else http.client.HTTPConnection
    conn = connection or client(host, port=port, timeout=timeout)
    if connection is None:
        conn._create_connection = _dial
    headers = {'Content-Type': 'application/json', 'Accept': 'application/json', 'Connection': 'close'}
    development = limit == DEV_RESPONSE_BYTES
    if development and (host, port) == ('127.0.0.1', 18766):
        headers['X-Development'] = '1'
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
                # A development context refusal takes precedence over a format retry.
                # Do not expose the response body in exceptions or logs.
                own = (host, port) == ('127.0.0.1', 18766) and response.getheader('X-Not-Sent')
                failure = ModelError('http_' + str(response.status), unsent=bool(own))
                if (not development and not catalog and not own
                        or (unsupported or development) and 400 <= response.status < 500
                        or development and own and response.status == 503):
                    try:
                        error = bytearray()
                        while len(error)<8192 and time.monotonic()-start<timeout:
                            part = response.read1(8192-len(error))
                            if not part:break
                            error.extend(part)
                        if development:
                            try:
                                issue = json.loads(error)
                            except (ValueError, RecursionError):
                                issue = {}
                            if context_error(issue):
                                raise ModelError('context_too_large')
                            if images_unsupported(issue):
                                raise ModelError('images_unsupported')
                            if own and issue == {'error': {'code': 'not_configured'}}:
                                raise ModelError('not_configured', unsent=True)
                        rejected = unsupported and 400 <= response.status < 500 and unsupported(error)
                        if rejected:
                            failure = ModelError('unsupported_model')
                        if not development and not catalog and not own:
                            header = response.getheader('X-Model-Usage') if (host, port) == ('127.0.0.1', 18766) else None
                            _failure_usage(failure, json.loads(header or error), endpoint, key)
                    except (OSError, http.client.HTTPException, ValueError, RecursionError):
                        pass
                if (host, port) == ('127.0.0.1', 18766) and not own:
                    # A quota refusal can trigger a paid retry without returning a usage receipt.
                    connection = response.getheader('X-Model-Connection')
                    if connection in _CONNECTIONS:
                        failure.cache_info = dict(failure.cache_info or {}, connection=connection)
                raise failure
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
            if development and images_unsupported(value):
                raise ModelError('images_unsupported')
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
    if not responses and not total:
        completion = usage.get('completion_tokens')
        if not prompt or type(completion) is not int or not 0 <= completion <= 10**10:
            return 0, 0, 0
    return max(total, prompt + output), prompt, output


def _cached(result, missing=0):
    """Prompt tokens the provider served from its cache, already part of the prompt count."""
    usage = result.get('usage')
    if not isinstance(usage, dict):
        return missing
    details = usage.get('prompt_tokens_details') or usage.get('input_tokens_details')
    fallback = usage.get('cache_read_input_tokens', usage.get('prompt_cache_hit_tokens'))
    value = details.get('cached_tokens', fallback) if isinstance(details, dict) else fallback
    return value if type(value) is int and 0 <= value <= 10**10 else missing


def _cache_info(result, *, gateway):
    usage = result.get('usage')
    usage = usage if isinstance(usage, dict) else {}
    details = usage.get('prompt_tokens_details') or usage.get('input_tokens_details')
    reported = usage.get('cache_creation_input_tokens',
                         details.get('cache_write_tokens') if isinstance(details, dict) else None)
    written, hours = billing.writes(usage)
    if hours is None and not (type(reported) is int and 0 <= reported <= 10**10):
        written = None
    connection = result.get('connection') if gateway and result.get('route')=='subscription' else None
    return dict(known=_cached(result, None) is not None, written=written,
                connection=connection if connection in _CONNECTIONS else None)


_ops_lock = billing._LOCK


def init_ops(db):
    db.execute("""CREATE TABLE IF NOT EXISTS ops(
        ts INTEGER,lane TEXT,task TEXT,outcome TEXT,prompt INTEGER,completion INTEGER,charged INTEGER)""")
    _init_cached(db)
    _init_cache_calls(db)
    billing.init_ops(db)


def _init_cached(db):
    # A table of its own, because an older version fills in ops with exactly its columns.
    db.execute('CREATE TABLE IF NOT EXISTS ops_cached(op INTEGER PRIMARY KEY,cached INTEGER NOT NULL)')


def _init_cache_calls(db):
    db.execute("""CREATE TABLE IF NOT EXISTS ops_cache_calls(
        op INTEGER PRIMARY KEY, ts INTEGER NOT NULL, kind TEXT NOT NULL, known INTEGER NOT NULL,
        written INTEGER, reminder INTEGER NOT NULL, restart TEXT, connection TEXT)""")
    db.execute('CREATE INDEX IF NOT EXISTS ops_cache_time ON ops_cache_calls(ts)')


_CONNECTIONS = ('same', 'other', 'new', 'https')
_KINDS = ('main', 'second_look', 'correction', 'after_lookup', 'lookup_step', 'share', 'other')
_RESTARTS = ('cold', 'room', 'system', 'zone', 'cutoff', 'idle', 'expired', 'cleared', 'identity',
             'changed', 'number', 'history', 'parts', 'images', 'bytes', 'cost')


def record_op(db, ts, lane, task, outcome, prompt, output, charged, cached=0, *, bill=None, restart=None,
              kind='other', reminder=False, cache_info=None):
    # Threads share this connection. Not lastrowid: an insert into another table can change it.
    with billing.atomic(db):
        (op,), = db.execute('INSERT INTO ops VALUES(?,?,?,?,?,?,?) RETURNING rowid',
                            (ts, lane, task, outcome, prompt, output, charged)).fetchall()
        billing.record(db, op, task, bill)
        if lane == 'speech':
            return
        if cached:
            _init_cached(db)
            db.execute('INSERT OR REPLACE INTO ops_cached VALUES(?,?)', (op, cached))
        _init_cache_calls(db)
        info = cache_info or {}
        connection = info.get('connection')
        written = info.get('written')
        restart = restart if restart in _RESTARTS else None
        db.execute('INSERT OR REPLACE INTO ops_cache_calls VALUES(?,?,?,?,?,?,?,?)',
                   (op, ts, kind if kind in _KINDS else 'other', int(bool(cached or info.get('known'))),
                    written if type(written) is int and 0 <= written <= 10**10 else None,
                    int(bool(reminder)), restart, connection if connection in _CONNECTIONS else None))
        db.execute('DELETE FROM ops_cache_calls WHERE ts<?', (ts-14*86400,))
        if restart:
            db.execute('CREATE TABLE IF NOT EXISTS ops_restart(op INTEGER PRIMARY KEY, reason TEXT NOT NULL)')
            db.execute('INSERT OR REPLACE INTO ops_restart VALUES(?,?)', (op, restart))


def _answer(result, key=''):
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
        return musing.keep(obj, musing.chain(choice['message'], key))
    except (ValueError, KeyError, TypeError, IndexError, AttributeError, RecursionError):
        raise ModelError('invalid_output') from None


# The provider turned the request away before generating anything.
_REFUSED = frozenset('http_%d' % n for n in (400, 401, 402, 403, 404, 413, 422, 424, 429)) | {'unsupported_model'}


class _Result(threading.local):
    receipt = bill = cache_info = None
    cached = 0


class Model:
    """The caller owns transactions. Keep charge records even after a ModelError."""
    @property
    def receipt(self):
        return self._result.receipt

    @receipt.setter
    def receipt(self, value):
        self._result.receipt = value

    @property
    def bill(self):
        return self._result.bill

    @property
    def cache_info(self):
        return self._result.cache_info

    @property
    def cached(self):
        return self._result.cached

    def __init__(self, db: sqlite3.Connection, *, env=None, connect=None):
        self.db = db
        self._result = _Result()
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
            self.daily_usd = float(config.get('LUO_DAILY_USD', billing.default_usd(self.daily_tokens)))
            if 'LUO_DAILY_USD' in config and not billing.valid_usd(self.daily_usd):
                raise ValueError
            self.max_output = int(config.get('LUO_MAX_OUTPUT', '768'))
            self.timeout = float(config.get('LUO_TIMEOUT', '20'))
            if not (0 <= self.daily_calls <= 10**6 and 0 <= self.daily_tokens <= 10**10
                    and 1 <= self.max_output <= 4096 and 0.05 <= self.timeout <= 90):
                raise ValueError
        except (ValueError, TypeError, OverflowError):
            raise ModelError('bad_config') from None
        with _ops_lock:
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

            billing.init(db)

    def _line(self, images=0):
        if getattr(self, 'selection_line', None):
            return self.selection_line()
        name = self.vision if images and self.vision else self.model
        return billing.direct(self.base, '' if self.key and self.key in name else name)

    def usage(self, now: int) -> dict:
        return billing.usage(self.db, _day(now), now, self._line(), self.daily_calls,
                             self.daily_tokens, self.daily_usd, self.max_output)

    def _request(self, system, payload, images, *, split=None, separate_reminder=False):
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
            official = split is None and self.base == 'https://api.openai.com/v1'
            gateway = split is None and self.base == billing.GATEWAY
            separate = official or split or gateway
            reminder = getattr(payload, 'reminder', '')
            if reminder and not (separate_reminder or gateway or official):
                # Legacy providers expect it before the animation note, even for joined text.
                payload = copy.copy(payload)
                payload.text += reminder
                payload.parts = (*payload.parts[:-1], payload.parts[-1]+reminder)
                reminder = ''
            blocks = _blocks(payload, images, separate)
            size = len(system.encode()) + len(reminder.encode()) + sum(len(b['text'].encode()) for b in blocks if b['type']=='text')
            if size > 65536:
                raise ModelError('input_too_large')
            content = blocks if images or separate and getattr(payload, 'parts', None) else blocks[0]['text']
            request = {
                'model': self.vision if images else self.model,
                'messages': [{'role': 'system', 'content': system}, {'role': 'user', 'content': content}],
                'response_format': {'type': 'json_object'},
                'max_tokens': self.max_output,
                'stream': False,
            }
            if reminder:
                request['reminder'] = reminder
                last = next(b['text'] for b in reversed(blocks) if b['type']=='text')
                if last != payload.parts[-1]:
                    # JavaScript slices by UTF-16 units. Reinsert before the image note on legacy routes.
                    request['reminder_at'] = len(payload.parts[-1].encode('utf-16-le')) // 2
            if official:
                _openai_chat(request)
            body = _encode(request)
        except (ValueError, TypeError, RecursionError):
            raise ModelError('bad_input') from None
        # A planning estimate, never labelled as provider usage.
        reserve = 96 + size + 2048 * len(images) + self.max_output
        return endpoint, body, reserve

    def _reserve(self, day, reserve, images=0, *, search_cap=None, now=None):
        self.line = self._line(images)
        self.started = time.time() if now is None else now
        self.tick = time.monotonic()
        self.written, self.hours, self.searches = 0, None, 0
        self.input_estimate = self._estimate(reserve, images)
        hold = self.line.quote(self.input_estimate, self.max_output, self.started,
                               searches=3 if search_cap is not None else 0)
        self._reserve_usage(day, reserve, hold, images, search_cap)

    def _reserve_usage(self, day, reserve, hold, images=0, search_cap=None):
        self.hold = hold
        priced = hold is not None
        with billing.atomic(self.db):
            self.db.execute('INSERT OR IGNORE INTO luo_model_usage(day) VALUES (?)', (day,))
            self.db.execute('INSERT OR IGNORE INTO luo_daily_cost(day) VALUES (?)', (day,))
            # The first insert has already acquired the write lock for this transaction.
            budget = self.db.execute("""SELECT calls,search_calls,unpriced_tokens,spent+reserved
                FROM luo_daily_budget WHERE day=?""", (day,)).fetchone()
            calls, searches, unpriced, money = budget
            # Check this attempt against its own pool only. Both dollar values
            # here are integer micros, so the projection does not add floats.
            projected = dict(calls=calls+1, daily_calls=self.daily_calls, mode='usd' if priced else 'tokens',
                             daily_usd=round(self.daily_usd * billing.MILLION), daily_tokens=self.daily_tokens,
                             usd=money + self.hold if priced else 0, unpriced_tokens=0 if priced else unpriced + reserve)
            if (not self.daily_calls or not projected['daily_' + projected['mode']] or share(projected) > 1
                    or search_cap is not None and searches >= search_cap):
                raise ModelError('budget')
            self.db.execute("""UPDATE luo_model_usage SET calls=calls+1,
                reserved_tokens=reserved_tokens+?, charged_tokens=charged_tokens+?, images=images+?,
                search_calls=search_calls+? WHERE day=?""",
                (reserve, reserve, images, int(search_cap is not None), day))
            if priced:
                self.db.execute("""UPDATE luo_daily_cost SET reserved=reserved+?,
                    priced_tokens=priced_tokens+? WHERE day=?""", (self.hold, reserve, day))
            self.reservation = billing.reserve(self.db, day, reserve, self.hold, images, search_cap is not None)
        self._result.cached = 0
        self._result.cache_info = None
        self._result.bill = None
        self.receipt = 0, 0, 0, reserve  # stays if the disk refuses the settlement

    def _mark_sent(self):
        if not billing.mark_sent(self.db, self.reservation):
            self.receipt = None
            raise ModelError('interrupted', unsent=True)

    def _estimate(self, reserve, image_count):
        """What a call without reported usage probably cost: three bytes a token, and its pictures."""
        pictures = 2048 * image_count
        return (reserve - self.max_output - pictures) // 3 + pictures

    def _actual_line(self, name, key):
        return self.line.actual(name, key)

    def _capture(self, result, key=None):
        self._result.cache_info = _cache_info(result, gateway=self.base == billing.GATEWAY and key is None)
        if self.base == billing.GATEWAY and key is None:
            self.line = billing.gateway(result, self.line, self.key, getattr(self, 'profile_line', None))
        else:
            self.line = self._actual_line(result.get('model'), self.key if key is None else key)
        self.written, self.hours = billing.writes(result.get('usage'))

    def _failure(self, error):
        if error.cache_info is not None:
            self._result.cache_info = error.cache_info
        total, prompt, self._result.cached, self.written, output = error.meter
        if error.billing_info:
            meta, (written, self.hours), self.searches = error.billing_info
            if self.base == billing.GATEWAY and getattr(self, 'selection_line', None):
                self.line = billing.gateway(meta, self.line, self.key, getattr(self, 'profile_line', None))
            else:
                self.line = self._actual_line(meta.get('model'), self.key)
            self.written = max(self.written, written)
        return total, prompt, output

    def _settle(self, day, reserve, failed, total, prompt, output, *, code='', estimate=None):
        # Preserve the legacy token receipt even for calls billed in dollars.
        charge = total or (0 if code in _REFUSED else reserve if estimate is None else min(estimate, reserve))
        end = self.started + max(0, time.monotonic() - self.tick)
        band = self.line.rate(self.started, end)
        estimated = bool(charge and (not prompt or total != prompt + output))
        if not charge and not self.searches:
            micros = 0 if self.line.priced else None
        else:
            inputs = prompt or max(0, total - output) or self.input_estimate
            extra = max(0, total - inputs - output)
            estimated |= model_facts.cache_price_estimated(self.line.model, inputs, self.cached,
                                                           self.written, self.line.entry)
            micros = self.line.quote(inputs, output + extra, self.started, end, cached=self.cached,
                                     written=self.written, hours=self.hours, searches=self.searches)
        bill = billing.Bill(self.line, micros, band and band['period'], estimated and micros is not None)
        return self._settle_usage(day, bill, failed, reserve=reserve, total=total, prompt=prompt,
                                  output=output, charge=charge)

    def _settle_usage(self, day, bill, failed, *, reserve=0, total=0, prompt=0, output=0, charge=0):
        self._result.bill = bill
        micros, estimated = bill.micros, bill.estimated
        with billing.atomic(self.db):
            self.db.execute("""UPDATE luo_model_usage SET failures=failures+?,
                reserved_tokens=max(0,reserved_tokens-?),actual_tokens=actual_tokens+?, charged_tokens=charged_tokens+?,
                metered_calls=metered_calls+?, prompt_tokens=prompt_tokens+?,
                completion_tokens=completion_tokens+?, cached_tokens=cached_tokens+? WHERE day=?""",
                (failed, reserve, total, charge - reserve, int(total > 0), prompt, output, self.cached, day))
            self.db.execute("""UPDATE luo_daily_cost SET spent=spent+?,reserved=reserved-?,
                priced_tokens=priced_tokens+?,estimated=estimated+? WHERE day=?""",
                (micros or 0, self.hold or 0, (charge if micros is not None else 0)
                 - (reserve if self.hold is not None else 0), (micros or 0) if estimated else 0, day))
            billing.finish(self.db, self.reservation)
        self.receipt = total, prompt, output, charge
        return charge

    def _count_cached(self, day, result):
        self._result.cached = _cached(result)
        self._capture(result)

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
        # The direct client can be shared, just like Pool. Hold, selected route
        # and timing belong to one invocation. Only its thread sees the receipt.
        return copy.copy(self)._generate(system, payload, images, now)

    def _generate(self, system, payload, images, now):
        day = _day(now)
        try:
            endpoint, body, reserve = self._request(system, payload, images)
            self._reserve(day, reserve, len(images), now=now)
            if self.base == billing.GATEWAY:
                body = body[:-1] + b',"reserved_route":' + _encode(self.line.route) + b'}'
            self._mark_sent()
        except ModelError as error:
            error.unsent = True
            raise
        failed, total, prompt, output, code = 1, 0, 0, 0, ''
        estimate = self.input_estimate
        interrupted = False
        try:
            result = self._send(endpoint, body, self.timeout)
            total, prompt, output = _meter(result)
            self._count_cached(day, result)
            answer = _answer(result, self.key)
            failed = 0
            return answer
        except ModelError as error:
            code = error.code
            if error.meter is not None:
                total, prompt, output = self._failure(error)
            elif error.cache_info is not None:
                self._result.cache_info = error.cache_info
            if error.unsent:
                estimate = 0
            raise
        except (KeyboardInterrupt, SystemExit, GeneratorExit):
            interrupted = True
            raise
        finally:
            if not interrupted:
                self._settle(day, reserve, failed, total, prompt, output, code=code, estimate=estimate)


def complete(client, system, text, *, max_output=DEV_MAX_OUTPUT, timeout=DEV_MAX_TIMEOUT,
             gateway=False, line=None, route='local', lookup=None):
    """Unmetered development step. Keep the single-string entry point for older callers."""
    from . import anthropic, api_profiles
    multi = isinstance(text, list)
    messages = text if multi else [dict(role='user', content=text)]
    if multi:  # Anthropic refuses an empty block, and one in the history would refuse every later call.
        messages = [dict(m, content='（空）') if isinstance(m, dict) and isinstance(m.get('content'), str)
                    and not m['content'].strip() else m for m in messages]
    if not (isinstance(system, str) and messages and type(max_output) is int
            and 1 <= max_output <= DEV_MAX_OUTPUT and type(timeout) in (int, float)
            and .05 <= timeout <= DEV_MAX_TIMEOUT and all(
                type(m) is dict and set(m) == {'role', 'content'} and m['role'] in ('user', 'assistant')
                and (multi or isinstance(m['content'], str)) for m in messages) and messages[-1]['role'] == 'user'):
        raise ModelError('bad_input')
    try:
        text_bytes, images = _dev_content(messages)
        if len(system.encode()) + text_bytes > DEV_INPUT_BYTES:
            raise ModelError('input_too_large')
    except UnicodeError:
        raise ModelError('bad_input') from None
    clone = copy.copy(client)
    clone.max_output = DEV_MAX_OUTPUT if gateway else max_output
    # Preserve subclass authentication, endpoint checks and body fields without the chat size limit.
    prepared = clone._request('', {}, [])
    fields = json.loads(prepared[-2])
    name, profile = clone.model, None
    meter = None

    def receipt(reply, actual, counts, *, failed=False):
        tokens, prompt, cached, written, output = counts or (0, 0, 0, 0, 0)
        used = actual if api_profiles.model_id(actual) and not (clone.key and clone.key in actual) else name
        entry = None
        if lookup:  # The catalog may list the requested name without its date.
            entry = lookup(route, profile, used) or (lookup(route, profile, name) if name != used else None)
        if not failed and images and not prompt and tokens == output:
            provider = 'anthropic' if route == 'anthropic' or used.startswith('claude') else route
            prompt = development_estimate(system, messages, provider)
            output = output or max(1, len(reply)//3)
            tokens = prompt + output
        receipt = DevReply(reply, tokens, model=used, route=route, prompt=prompt, cached=cached,
                           cache_write=written, output=output, entry=entry)
        receipt.profile = profile
        return receipt

    try:
        if len(prepared) == 3:
            fields['messages'] = [dict(role='system', content=system), *messages]
            if 'prompt_cache_key' in fields:
                fields['prompt_cache_key'] = _cache_key(fields['model'], system)
            if gateway:
                fields['development'] = dict(line=line, max_output_tokens=max_output)
            if clone.base == billing.GATEWAY and (gateway or getattr(clone, 'selection_line', None)):
                fields['reserved_route'] = line['route'] if line is not None else clone._line().route
            if isinstance(clone, api_profiles.PaidModel):
                selected = prepared[0][0]
                profile = selected.get('id')
                route = 'profile' if profile else 'anthropic' if selected['style'] == 'messages' else 'openai'
                name = selected['model']
                clone.multi_turn = multi
            result = clone._send(prepared[0], _encode(fields), timeout, DEV_RESPONSE_BYTES)
            if gateway:
                route = result.get('route', (line or {}).get('route', 'local'))
                if route not in ('subscription', 'openai', 'anthropic', 'profile', 'local'):
                    raise ModelError('bad_response')
                profile = result.get('profile')
                name = (line or {}).get('model', name)
            meter = result.get('model'), _dev_usage(result, 'chat')
            if context_error(result):
                raise ModelError('context_too_large')
            choice = result['choices'][0]
            if choice.get('finish_reason') not in ('stop', 'length', None):
                raise ModelError('incomplete')
            reply = choice['message']['content']
        else:
            fields.update(system=anthropic.reusable(system),
                          messages=anthropic.development(messages) if multi else messages)
            result = anthropic._post(clone.key, _encode(fields), timeout, connect=clone._connect, development=True)
            route = 'anthropic'
            meter = result.get('model'), _dev_usage(result, 'messages')
            if context_error(result):
                raise ModelError('context_too_large')
            if result.get('type') != 'message' or result.get('stop_reason') not in ('end_turn', 'max_tokens'):
                raise ModelError('incomplete')
            reply = ''.join(block['text'] for block in result['content']
                            if isinstance(block, dict) and block.get('type') == 'text')
        if reply is None:
            reply = ''
        if not isinstance(reply, str):
            raise ModelError('invalid_output')
    except (ModelError, KeyError, TypeError, IndexError, AttributeError) as exc:
        error = exc if isinstance(exc, ModelError) else ModelError('invalid_output')
        meter = meter or getattr(clone, 'dev_meter', None)
        if meter and meter[1] is not None:
            error.receipt = receipt('', *meter, failed=True)
        raise error from None
    return receipt(reply, *meter)


def development_estimate(system, messages, provider):
    """Only for missing receipts. Estimate decoded pixels, never charge for base64 characters."""
    from math import ceil
    from .qq import _jpeg_size
    chars, pictures = len(system), 0
    for message in messages:
        content = message["content"]
        if isinstance(content, str):
            chars += len(content)
            continue
        for block in content:
            if block["type"] == "text":
                chars += len(block["text"])
                continue
            uri = block["image_url"]["url"]
            head = base64.b64decode(uri.split(",", 1)[1][:131072])
            width = height = 0
            if head.startswith(b"\xff\xd8"):
                try:
                    width, height = _jpeg_size(head)
                except ValueError:
                    pass
            elif head.startswith(b"\x89PNG"):
                width, height = int.from_bytes(head[16:20], "big"), int.from_bytes(head[20:24], "big")
            elif head.startswith(b"GIF"):
                width, height = int.from_bytes(head[6:8], "little"), int.from_bytes(head[8:10], "little")
            if not width or not height:
                width = height = 1024
            if provider == "anthropic":
                pictures += min(1600, ceil(width * height / 750))
            else:
                scale = min(1, 2048 / max(width, height), 768 / min(width, height))
                pictures += 85 + 170 * ceil(width*scale/512) * ceil(height*scale/512)
    return chars // 3 + pictures
