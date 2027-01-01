"""Optional Claude Messages client. Studio enables validated inline images."""

import http.client
import json
import os
import re

from . import model, musing
from .model import Model, ModelError, _day, _encode, _check_image


DEFAULT_MODEL = 'claude-sonnet-5-5'
# These answer 400 to an effort setting.
_NO_EFFORT = re.compile(r'claude-(?:3|(?:sonnet|haiku)-4-5|(?:sonnet|opus)-4(?:-[01])?(?:-20\d{6})?(?:$|@))')


def reusable(system, **options):
    """Fixed instructions marked for the provider's cache: nothing unmarked is ever cached."""
    return [dict(type='text', text=system, cache_control=dict(type='ephemeral', **options))] if system else system


def mark_thread(content, reminder='', *, prefix=0):
    # Mark the end of the previous turn and this one, including any sheets.
    # Reserve the fourth marker for room information shared across rebuilds.
    ends = [i for i in range(len(content)) if i+1 == len(content) or content[i+1]['type'] == 'text']
    if model.lookup(content[0]['text']):
        # The next step follows in seconds and repeats all but the last text.
        if len(ends) > 1:
            content[ends[-2]]['cache_control'] = dict(type='ephemeral')
    else:
        for i in ends[-2:]:
            content[i]['cache_control'] = dict(type='ephemeral', ttl='1h')
        first = content[0]
        text = first['text']
        if text.startswith('【这个群】') and (cut := re.search(r'\n\n【(?:前面的聊天|群聊)】\n', text)):
            first['text'] = text[cut.start():]
            content.insert(0, dict(type='text', text=text[:cut.start()], cache_control=dict(type='ephemeral', ttl='1h')))
    # Pack near the end to preserve the longest prefix. Never cross an image or a cache mark.
    excess = prefix + sum(b['type']=='text' for b in content) + bool(reminder) - model.MAX_TEXT_PARTS
    for _ in range(excess):
        i = next(i for i in range(len(content)-2, -1, -1)
                 if content[i]['type']==content[i+1]['type']=='text'
                 and 'cache_control' not in content[i] and 'cache_control' not in content[i+1])
        content[i+1]['text'] = content[i]['text'] + content[i+1]['text']
        del content[i]
    if reminder:
        content.append(dict(type='text', text=reminder))


def development(messages):
    """Merge turns without rewriting text. Mark the last two user boundaries."""
    turns, users = [], []
    for message in messages:
        if not turns or turns[-1]['role'] != message['role']:
            turns.append(dict(role=message['role'], content=[]))
        content = message['content']
        parts = [dict(type='text', text=content)] if isinstance(content, str) else content
        for part in parts:
            if part['type'] == 'text':
                block = dict(part)
            else:
                meta, data = part['image_url']['url'].split(',', 1)
                block = dict(type='image', source=dict(type='base64', media_type=meta[5:].split(';')[0], data=data))
            turns[-1]['content'].append(block)
        if message['role'] == 'user':
            users.append(turns[-1]['content'][-1])
    for block in users[-2:]:
        block['cache_control'] = dict(type='ephemeral')
    return turns


def _post(key, body, timeout, *, connect=None, development=False):
    # A fixed TLS destination, with the same single deadline as every other route.
    options = dict(limit=model.DEV_RESPONSE_BYTES) if development else {}
    if connect is not None:
        options['connection'] = http.client.HTTPSConnection('api.anthropic.com', timeout=timeout)
        options['connection']._create_connection = connect
    return model._post(('https', 'api.anthropic.com', None, '/v1/messages'), key, body, timeout,
                       auth={'x-api-key': key, 'anthropic-version': '2026-10-21'}, **options)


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


def _answer(result, key=''):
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
        return musing.keep(obj, musing.claude(blocks, key))
    except (ValueError, TypeError, RecursionError):
        raise ModelError('invalid_output') from None


class ClaudeModel(Model):
    """Share Model's UTC ledger and limits, but never inherit its host or key."""

    def __init__(self, db, *, env=None, connect=None):
        config = os.environ if env is None else env
        names = ('LUO_ALLOW_REMOTE', 'LUO_DAILY_CALLS', 'LUO_DAILY_TOKENS', 'LUO_DAILY_USD',
                 'LUO_MAX_OUTPUT', 'LUO_TIMEOUT')
        super().__init__(db, env={k: config[k] for k in names if k in config}, connect=connect)
        self.base = 'https://api.anthropic.com/v1'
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
            blocks = model._blocks(payload, images)
            reminder = getattr(payload, 'reminder', '')
            size = len(system.encode()) + len(reminder.encode()) + sum(len(b['text'].encode()) for b in blocks if b['type']=='text')
            if size > 65536:
                raise ModelError('input_too_large')
            content = []
            for block in blocks:
                if block['type'] == 'image_url':
                    meta, data = block['image_url']['url'].split(',', 1)
                    block = dict(type='image', source=dict(type='base64', media_type=meta[5:].split(';')[0], data=data))
                content.append(block)
            if getattr(payload, 'parts', None):
                mark_thread(content, reminder)
            elif not images:
                content = content[0]['text']
            body = _encode({
                'model': self.model, 'max_tokens': self.max_output, 'stream': False,
                **({} if _NO_EFFORT.match(self.model) else {'output_config': {'effort': 'medium'}}),
                'system': reusable(system, ttl='1h'),  # chats can pause for longer than the default five minutes
                'messages': [{'role': 'user', 'content': content}],
            })
        except (ValueError, TypeError, RecursionError):
            raise ModelError('bad_input') from None
        return body, 96 + size + self.max_output + 2048*len(images)

    def _generate(self, system, payload, images, now):
        day = _day(now)
        try:
            body, reserve = self._request(system, payload, images)
            self._reserve(day, reserve, len(images), now=now)
            self._mark_sent()
        except ModelError as error:
            error.unsent = True
            raise
        failed, prompt, output, code, estimate = 1, 0, 0, '', self.input_estimate
        interrupted = False
        try:
            options = {'connect': self._connect} if self._connect is not None else {}
            result = _post(self.key, body, self.timeout, **options)
            prompt, output = _meter(result)
            self._count_cached(day, result)
            if output > self.max_output:
                raise ModelError('output_limit')
            answer = _answer(result, self.key)
            failed = 0
            return answer
        except ModelError as error:
            code = error.code
            if error.meter is not None:
                _, prompt, output = self._failure(error)
            if error.unsent:
                estimate = 0
            raise
        except (KeyboardInterrupt, SystemExit, GeneratorExit):
            interrupted = True
            raise
        finally:
            if not interrupted:
                self._settle(day, reserve, failed, prompt + output, prompt, output, code=code,
                             estimate=estimate)
