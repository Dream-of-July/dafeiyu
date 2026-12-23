"""Optional Claude Messages client. Studio enables validated inline images."""

import http.client
import json
import os
import re
import time

from .model import Model, ModelError, _content, _day, _encode, _check_image, _with_note


DEFAULT_MODEL = 'claude-sonnet-5-5'
# These answer 400 to an effort setting.
_NO_EFFORT = re.compile(r'claude-(?:3|(?:sonnet|haiku)-4-5|(?:sonnet|opus)-4(?:-[01]|-20\d{6})?(?:$|@))')


def _post(key, body, timeout, *, connect=None):
    # A fixed TLS destination. http.client does not use proxy env vars or follow redirects.
    conn = http.client.HTTPSConnection('api.anthropic.com', timeout=timeout)
    if connect is not None:
        conn._create_connection = connect
    headers = {'x-api-key': key, 'anthropic-version': '2026-10-21',
               'Content-Type': 'application/json', 'Accept': 'application/json',
               'Connection': 'close'}
    try:
        start = time.monotonic()
        conn.request('POST', '/v1/messages', body=body, headers=headers)
        with conn.getresponse() as response:
            if response.status != 200:
                raise ModelError('http_' + str(response.status))
            raw = bytearray()
            while True:
                chunk = response.read1(16384)
                if time.monotonic() - start > timeout:
                    raise ModelError('timeout')
                if not chunk:
                    break
                raw.extend(chunk)
                if len(raw) > 131072:
                    raise ModelError('response_too_large')
            result = json.loads(raw.decode('utf-8'))
            if not isinstance(result, dict):
                raise ModelError('bad_response')
            return result
    except TimeoutError:
        raise ModelError('timeout') from None
    except (OSError, http.client.HTTPException):
        raise ModelError('transport') from None
    except (ValueError, RecursionError):
        raise ModelError('bad_response') from None
    finally:
        conn.close()


def _meter(result):
    usage = result.get('usage')
    if not isinstance(usage, dict):
        return 0, 0
    counts = [usage.get('input_tokens'), usage.get('output_tokens')]
    for name in ('cache_creation_input_tokens', 'cache_read_input_tokens'):
        count = usage.get(name)
        counts.append(0 if count is None else count)
    if not all(type(n) is int and 0 <= n <= 10**10 for n in counts):
        return 0, 0
    plain, output, written, read = counts
    return plain + written + read, output


def _answer(result):
    if result.get('type') != 'message' or result.get('role') != 'assistant':
        raise ModelError('bad_response')
    if result.get('stop_reason') != 'end_turn':
        raise ModelError('incomplete')
    blocks = result.get('content')
    if not isinstance(blocks, list):
        raise ModelError('invalid_output')
    parts = []
    for block in blocks:
        if not isinstance(block, dict):
            raise ModelError('invalid_output')
        if block.get('type') in ('thinking', 'redacted_thinking'):
            continue
        if block.get('type') != 'text' or not isinstance(block.get('text'), str):
            raise ModelError('invalid_output')
        parts.append(block['text'])
    try:
        text = ''.join(parts)
        if len(text.encode()) > 16384:
            raise ModelError('invalid_output')
        obj = json.loads(text)
        if not isinstance(obj, dict):
            raise ModelError('invalid_output')
        _encode(obj)  # Same finite-number and Unicode checks as Model.
        return obj
    except (ValueError, TypeError, RecursionError):
        raise ModelError('invalid_output') from None


class ClaudeModel(Model):
    """Share Model's UTC ledger and limits, but never inherit its host or key."""

    def __init__(self, db, *, env=None, connect=None):
        config = os.environ if env is None else env
        names = ('LUO_ALLOW_REMOTE', 'LUO_DAILY_CALLS', 'LUO_DAILY_TOKENS',
                 'LUO_MAX_OUTPUT', 'LUO_TIMEOUT')
        super().__init__(db, env={k: config[k] for k in names if k in config}, connect=connect)
        self.model = config.get('LUO_CLAUDE_MODEL', DEFAULT_MODEL).strip()
        self.key = config.get('ANTHROPIC_API_KEY', '')
        self.vision_enabled = config.get('LUO_INLINE_IMAGES')=='1'

    def _request(self, system, payload, images):
        if not self.model or not self.key:
            raise ModelError('not_configured')
        if not self.allow_remote:
            raise ModelError('remote_disabled')
        if not re.fullmatch(r'[!-~]{1,4096}', self.key):
            raise ModelError('bad_config')
        if not isinstance(system, str) or not isinstance(payload, dict) or not isinstance(images, list):
            raise ModelError('bad_input')
        if images and not self.vision_enabled:
            raise ModelError('text_only')
        if len(images)>4 or not all(isinstance(i,str) for i in images) or sum(
                map(_check_image,images))>8*1024**2:
            raise ModelError('invalid_image')
        try:
            text = _with_note(_content(payload), images)
            size = len(system.encode()) + len(text)
            if size > 65536:
                raise ModelError('input_too_large')
            content=text.decode()
            if images:
                content=[dict(type='text',text=content)]
                for image in images:
                    meta,encoded=image.split(',',1)
                    content.append(dict(type='image',source=dict(
                         type='base64',media_type=meta[5:].split(';')[0],data=encoded)))
            body = _encode({
                'model': self.model, 'max_tokens': self.max_output, 'stream': False,
                **({} if _NO_EFFORT.match(self.model) else {'output_config': {'effort': 'medium'}}), 'system': system,
                'messages': [{'role': 'user', 'content': content}],
            })
        except (ValueError, TypeError, RecursionError):
            raise ModelError('bad_input') from None
        return body, 96 + size + self.max_output + 2048*len(images)

    def generate(self, system: str, payload: dict, images: list[str], now: int) -> dict:
        day = _day(now)
        body, reserve = self._request(system, payload, images)
        self.db.execute('INSERT OR IGNORE INTO luo_model_usage(day) VALUES (?)', (day,))
        update = self.db.execute("""UPDATE luo_model_usage SET calls=calls+1,
            reserved_tokens=reserved_tokens+?, charged_tokens=charged_tokens+?, images=images+?
            WHERE day=? AND calls<? AND charged_tokens+?<=?""",
            (reserve, reserve, len(images), day, self.daily_calls, reserve, self.daily_tokens))
        if update.rowcount != 1:
            raise ModelError('budget')
        failed, prompt, output = 1, 0, 0
        try:
            options = {'connect': self._connect} if self._connect is not None else {}
            result = _post(self.key, body, self.timeout, **options)
            prompt, output = _meter(result)
            self._count_cached(day, result)
            if output > self.max_output:
                raise ModelError('output_limit')
            answer = _answer(result)
            failed = 0
            return answer
        finally:
            total = prompt + output
            charge = max(reserve, total) if failed or not total else total
            self.db.execute("""UPDATE luo_model_usage SET failures=failures+?,
                actual_tokens=actual_tokens+?, charged_tokens=charged_tokens+?,
                metered_calls=metered_calls+?, prompt_tokens=prompt_tokens+?,
                completion_tokens=completion_tokens+? WHERE day=?""",
                (failed, total, charge - reserve, int(total > 0), prompt, output, day))
