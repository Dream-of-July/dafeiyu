"""One requester-bound fact lookup, separate from the speaking turn."""
from concurrent.futures import Future
from dataclasses import dataclass, replace
from itertools import islice
import re
import threading
import time
import unicodedata
from urllib.parse import urlsplit

from . import bili_card, harness, mate, mate_text, qq, qq_policy, research, search_policy, workshop_tools, writer
from .model import Model, ModelError


@dataclass(frozen=True)
class Ask:
    room: str
    uid: str
    mid: str
    name: str
    speaker: str
    text: str
    need: str
    recent: tuple = ()
    quote: dict | None = None
    images: tuple = ()
    raw: object = None
    private: object = None
    cards: tuple = ()
    zone: str | None = None


@dataclass(frozen=True)
class Found:
    text: str = ''
    urls: tuple = ()
    error: str = ''
    trace: tuple = ()
    session: object = None


_SECONDS = 90
_MEMBER = frozenset('groups find recent around topics member public web_search read_page '
                    'snow_docs qq_action dev_status reply_delay direct image_match'.split())
_LOCAL = frozenset('groups find recent around topics member image_match'.split())
_MAKE = re.compile(
    r'(?:^\s*|(?:请|麻烦|帮我|帮忙|能不能|可以|想让你|给我|给你|给自己|需要|希望你|你来|你去|再|把|就|你).{0,16}?)'
    r'(?:[做写弄搞整建加改修]|学会|学一下|开发|实现|继续|开工|新增|添加|制作|创建|优化|更新)|'
    r'^(?:please +)?(?:build|make|add|implement|change|fix|create|update)\b', re.I)
_NEGATIVE = re.compile(r'别|不要|不用|先不|算了|取消|不许|不准|无需|禁止|不必')
_PROGRESS = re.compile(r'做好没|怎么样了|进度(?!条)|完成了吗|开发好了没|做完了没')


def _requested(text, *, private=False):
    parts = [part.strip() for part in re.split(r'[，。！？；,;!?\n]', text) if part.strip()]
    candidates = [part for part in parts if not _NEGATIVE.search(part) and not _PROGRESS.search(part)]
    if private and len(candidates) == len(parts):
        return True
    return any(_MAKE.search(part) for part in candidates)


def _private_permitted(s, ask, action, params, rooms):
    ctx = qq_policy.Context(kind='private', peer=ask.uid, message=ask.mid, bot=s.app.bot)
    try:
        target = qq_policy.resolve(action, params, ctx)
    except ValueError:
        return False
    fields = qq_policy._declared(action)
    if qq_policy.is_read(action) and 'group_id' in fields:
        room = str(target.get('group_id', ''))
        if not room or not research.scope_ok(s.app, room, ask.uid, s.guard):
            return False
        rooms.add(room)
        # The broker consumes this check for this call only. recheck() still runs before release.
        s._verified_qq_read = (action, ask.uid, room)
        return True
    if 'group_id' in target or 'id' in target:
        return False
    peers = {k for k in qq_policy._USER_KEYS if k in target}
    if any(str(target[k]) != ask.uid for k in peers):
        return False
    if 'message_id' in fields and action not in qq_policy.PRIVATE_READS:
        return str(target.get('message_id', '')) == ask.mid
    return bool(peers.intersection(fields) or peers and qq_policy.FREE_WRITES.get(action) in ('person','poke'))


def _permitted(s, ask, action, params, owner, rooms):
    if type(action) is not str or qq_policy.FREE_WRITES.get(action) == 'send':
        return False
    if not ask.room:
        return owner or _private_permitted(s, ask, action, params, rooms)
    if type(params) is not dict or str(params.get('group_id', ask.room)) not in (ask.room, '$group'):
        return False
    if action in qq_policy.PRIVATE_READS:
        return False
    if not qq_policy.is_read(action):
        return True
    # A caller-supplied group_id cannot scope a global read. Require a
    # declared room parameter or a reference to the triggering message.
    fields = qq_policy._declared(action)
    if 'group_id' in fields:
        return True
    if 'message_id' in fields and 'id' not in params:
        return str(params.get('message_id', '$message' if fields['message_id'] else '')) in ('$message', ask.mid)
    return False


def _describe(s, ask):
    body = ask.raw
    if isinstance(body, dict):
        body = body.get('message', body.get('raw_message'))
    if isinstance(body, str):
        body = list(islice(qq._cq(body), 128))
    quote = ask.quote or {}
    workshop_tools.describe(s, body=body, sender=ask.name,
                            quote=quote.get('said') or quote.get('text') or quote.get('body'))
    s.card_sources = []
    for part in body[:128] if isinstance(body, list) else ():
        if isinstance(part, dict) and part.get('type') in ('json', 'share'):
            data = part.get('data')
            if isinstance(data, dict) and (source := qq.card_source(data)):
                s.card_sources.append(source)
    s.card_sources = [*s.card_sources, *(x for x in ask.cards if x not in s.card_sources)][:2]


class _Clock:
    """One deadline shared by model calls, tools and the final scope check."""
    def __init__(self, guard):
        self.end = time.monotonic() + _SECONDS
        self.guard = guard
        self.cancelled = False

    def active(self):
        try:
            if not self.cancelled and time.monotonic() < self.end and self.guard():
                return time.monotonic() < self.end
        except Exception:
            pass
        self.cancelled = True
        return False

    def call(self, fn, *args, **kwargs):
        # A provider or transport may block past its own timeout. Never wait
        # for a late result, and never dispatch its next call.
        result = Future()

        def run():
            try:
                result.set_result(fn(*args, **kwargs))
            except Exception as error:
                result.set_exception(error)

        if time.monotonic() >= self.end:
            raise TimeoutError()
        threading.Thread(target=run, daemon=True).start()
        return result.result(timeout=max(0, self.end - time.monotonic()))


class _Model:
    def __init__(self, model, clock):
        # Live group Harness adds unrelated chat previews using a thread-bound
        # connection. Its delegate still holds the original meter and guard.
        self.model = model.delegate if isinstance(model, harness.Harness) else model
        self.clock = clock

    def generate(self, *args):
        if not self.clock.active():
            raise ModelError('interrupted')
        if isinstance(self.model, Model):
            # Standalone clients own a thread-bound SQLite ledger.
            with writer.limited(self.model, seconds=self.clock.end - time.monotonic()):
                return self.model.generate(*args)
        return self.clock.call(self.model.generate, *args)


def _links(value):
    if isinstance(value, str):
        for url in mate._urls(value):
            if url.lower().startswith(('https://', 'http://')):
                yield url
    elif isinstance(value, (list, tuple, dict)):
        for item in value.values() if isinstance(value, dict) else value:
            yield from _links(item)


def _host(url):
    return urlsplit(url).hostname or ''


def _restrict(s, ask, owner, clock, urls, given):
    s.tools = {key: tool for key, tool in s.tools.items()
               if (owner or key in _MEMBER or key.startswith(('ws_', 'custom_qq_')))
               and not (ask.room and key == 'continuity')}
    built = False
    rooms = set()

    def wrap(key, execute):
        def run(*args, **kwargs):
            nonlocal built
            if key == 'qq_action':
                action = args[0] if args else kwargs.get('action')
                params = args[1] if len(args) > 1 else kwargs.get('params')
                if not clock.call(_permitted, s, ask, action, {} if params is None else params, owner, rooms):
                    return dict(status='refused', message='权限不够'), '权限不够'
            if key == 'build':
                if not _requested(ask.text, private=not ask.room):
                    reason = '这句没听出是要做新东西'
                    return dict(status='refused', message=reason), reason
                if built:
                    return dict(status='refused', message='权限不够'), '权限不够'
                built = True
            if not s.allowed():
                return None
            if ask.room and key in _LOCAL:
                # Group recall must use the caller's thread-bound SQLite connection.
                value = execute(*args, **kwargs)
            else:
                value = clock.call(execute, *args, **kwargs)
            if value:
                # Collect actual results before the loop trims old events.
                found = list(_links(value[0]))
                if key == 'read_page':
                    # A page may name any address. Pass on only the site she was sent to.
                    sites = {_host(url) for url in (*given, *urls)}
                    found = [url for url in found if _host(url) in sites]
                urls.update(dict.fromkeys(found))
            return value
        return run

    for key, tool in s.tools.items():
        s.tools[key] = replace(tool, execute=wrap(key, tool.execute))
    return rooms


def _videos(studio, s):
    for item in bili_card.known_items(studio, s):
        if not isinstance(item, dict):
            continue
        url = item.get('url')
        if isinstance(url, str) and url.startswith(bili_card._VIDEO) and bili_card.video_link(url) == (url, 0, len(url)):
            yield url
            short = item.get('short_url')
            if isinstance(short, str) and short.startswith(bili_card._SHORT) and bili_card.video_link(short) == (short, 0, len(short)):
                yield short


def _error(exc):
    if isinstance(exc, TimeoutError):
        return '超时了'
    if isinstance(exc, PermissionError):
        return '权限不够'
    if isinstance(exc, ModelError):
        return {'budget': '额度用完了', 'cap': '额度用完了', 'timeout': '超时了',
                'interrupted': '中断了', 'http_403': '权限不够', 'permission': '权限不够',
                'http_429': '额度用完了'}.get(exc.code, '模型没回')
    return '模型没回'


def collect(studio, db, model, ask, *, now, guard) -> Found:
    clock = _Clock(guard)
    s = None

    def finish(error='', text='', urls=()):
        if not clock.active():
            error = '超时了' if time.monotonic() >= clock.end else '中断了'
            text, urls = '', ()
        if s is not None:
            s.guard = guard  # The deadline applies to lookup only, including its final scope check.
        return Found(text, tuple(urls), error, tuple(s.trace) if s else (), s)

    try:
        scope = dict(room=ask.room, db=db) if ask.room else dict(private=ask.private)
        s = clock.call(research.Tools, studio, ask.uid, now, ask.mid, clock.active, zone=ask.zone, **scope)
        # Construction only attaches tools. All group SQL runs here.
        s.thread = threading.get_ident()
        s.facts_only = True
        s.observing = False
        s.search_request = ask.text
        s.limits = dict(s.limits, turn_seconds=min(_SECONDS, s.limits['turn_seconds']))
        owner = bool(ask.uid and ask.uid == getattr(studio, 'july', None))
        urls = {}
        requested_urls = list(_links(ask.text))
        rooms = _restrict(s, ask, owner, clock, urls, requested_urls)
        _describe(s, ask)
        for card in s.card_sources:
            if isinstance(card, dict):
                requested_urls.extend(_links(card.get('url')))
        if not clock.call(s.allowed):
            return finish('权限不够')
        payload = dict(task='群聊' if ask.room else '私聊', route='direct', speaker=ask.speaker,
                       text=ask.text, direct_text=ask.text, need=ask.need, recent=list(ask.recent),
                       quote=ask.quote, is_july=owner, local_time=s.date(now))
        if hasattr(s, 'workshop_bridge'):
            s.workshop_bridge.body = payload
        if hasattr(s, 'read_programs'):
            # Auto-readers may start repairs and can fetch links without web_search.
            read = s.read_programs
            if owner and not search_policy.OPT_OUT.search(ask.text):
                s.read_programs = lambda body: clock.call(read, body)
            else:
                del s.read_programs
        failure = ''
        try:
            out = s.generate(_Model(model, clock), mate_text.TOOLS, payload, list(ask.images), now)
        except Exception as exc:
            failure = _error(exc)
        # Keep the lazy room catalog intact during tool dispatch. Include QQ
        # reads in the normal membership recheck before releasing any results.
        if rooms:
            s.scopes = s.scopes or {}
            for room in rooms.difference(s.scopes.values()):
                s.scopes[len(s.scopes)+1] = room
        try:
            checked = clock.call(s.recheck)
        except Exception:
            checked = False
        if not checked:
            return finish('中断了')
        if failure:
            return finish(failure)
        text = out.get('text') if type(out) is dict and out.get('move') == 'answer' else None
        if isinstance(text, str):
            text = ''.join(c for c in text if not unicodedata.category(c).startswith('C')).strip()[:1200]
        else:
            text = ''
        if not text:
            if any(e.get('result', {}).get('status') in ('refused', 'denied', 'sealed')
                   for e in s.events if isinstance(e.get('result'), dict)):
                return finish('权限不够')
            return finish('没搜到' if 'web_search' in s.attempted and not urls else '模型没回')
        for url in clock.call(lambda: list(_videos(studio, s))):
            urls.setdefault(url, None)
        return finish(text=text, urls=dict.fromkeys((*requested_urls, *urls)))
    except Exception as exc:
        return finish(_error(exc))
