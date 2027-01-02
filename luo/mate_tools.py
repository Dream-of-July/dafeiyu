"""One requester-bound fact lookup, separate from the speaking turn."""
from concurrent.futures import Future
from dataclasses import dataclass, replace
from itertools import islice
import re
import threading
import time
import unicodedata
from urllib.parse import urlsplit

from . import bili_card, harness, mate, mate_text, musing, qq, qq_policy, qq_scope, research, search_policy, workshop_tools, writer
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
    quote_id: str = ""
    quote_images: int | None = None
    opening: bool = False
    video_resume: tuple = ()
    on_watching: object = None


@dataclass(frozen=True)
class Found:
    text: str = ''
    urls: tuple = ()
    error: str = ''
    trace: tuple = ()
    session: object = None
    steps: tuple = ()  # for the owner to read, see musing.step


_SECONDS = 90
_MEMBER = frozenset('groups find recent history around topics member members public web_search read_page watch_video '
                    'snow_docs qq_action dev_status reply_delay direct image_match fix_name'.split())
_LOCAL = frozenset('groups find recent history around topics member image_match'.split())
# The account's request queue, filesets and posts, and the public feed/comment objects
# required by the corresponding writes. No friends' timeline or private inbox.
_WRITE_INPUTS = frozenset({'get_doubt_friends_add_request', 'list_filesets', 'get_qzone_msg_list',
                           'get_qzone_public_feeds', 'get_qzone_public_feed_detail', 'get_qzone_public_comments'})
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


_SAFE_READS = frozenset({'get_status', 'get_version_info', 'can_send_image', 'can_send_record', 'get_group_list'})


def _known_message(s, ask, mid):
    mid = str(mid)
    known = getattr(s, 'qq_known', ())
    return bool(mid) and (mid in ('$message', str(ask.mid), str(getattr(ask, 'quote_id', '') or ''))
                          or mid in getattr(known, 'extra', known))


def _media_permitted(s, action, params):
    refs = getattr(s, 'qq_media_refs', set()) | getattr(getattr(s, 'qq_known', None), 'media', set())
    return qq_scope.media_bound(action, params, refs)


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
        return _known_message(s, ask, target.get('message_id', ''))
    return bool(peers.intersection(fields) or peers and qq_policy.FREE_WRITES.get(action) in ('person','poke'))


def _permitted(s, ask, action, params, owner, rooms, *, workshop=False):
    if type(action) is not str or type(params) is not dict:
        return False
    if getattr(ask, 'opening', False) and not qq_policy.is_read(action):
        return False
    if action == 'get_group_list' and owner and ask.room:
        return False  # The owner gets every name, which does not belong in a group. Others get a count.
    if action in _SAFE_READS:
        return params.keys() <= qq_policy._declared(action).keys()
    if action in qq_scope.MEDIA_READ_FIELDS:
        return _media_permitted(s, action, params)
    if qq_policy.FREE_WRITES.get(action) == 'send':
        return workshop  # The broker binds the destination and checks every forwarded node.
    if action in qq_policy.MODERATION:
        return True  # The broker checks the original target and refuses non-group calls.
    # A write that already has the required standing grant can reach the
    # broker from either lookup lane. The broker rechecks it before dispatch.
    if qq_policy.is_write(action):
        broker = getattr(s, 'qq_broker', None)
        if broker:
            ctx = qq_policy.Context(kind='group' if ask.room else 'private', room=ask.room or '',
                                    peer=ask.uid, message=ask.mid, bot=s.app.bot,
                                    owner=str(getattr(s.app, 'july', '') or ''))
            verdict, detail = qq_policy.decide_call(action, params, ctx, broker.grants,
                                                    external_read=getattr(s, 'external_read', False))
            if verdict == 'run' and detail['tier'] == qq_policy.GRANT:
                return True
    if not ask.room:
        if action in ('set_group_add_request', '_send_group_notice', 'set_group_name', 'set_group_special_title'):
            return True  # The broker requires a standing grant for the destination.
        return owner or _private_permitted(s, ask, action, params, rooms)
    # For these writes the broker binds cross-scope grants to the actual destination.
    if qq_policy.FREE_WRITES.get(action) in qq_policy._SCOPED:
        return True
    if type(params) is not dict or str(params.get('group_id', ask.room)) not in (ask.room, '$group'):
        return False
    if action in qq_policy.PRIVATE_READS:
        return False
    if not qq_policy.is_read(action):
        return True
    # A caller-supplied group_id cannot scope a global read. Require a
    # declared room parameter or a reference to the triggering message.
    fields = qq_policy._declared(action)
    if action in _WRITE_INPUTS:
        if not params.keys() <= fields.keys():
            return False
        if action == 'get_qzone_msg_list':
            return str(params.get('target_uin', '$self')) in ('$self', str(s.app.bot))
        return True
    if 'group_id' in fields:
        return True
    if 'message_id' in fields and 'id' not in params:
        return _known_message(s, ask, params.get('message_id', '$message' if fields['message_id'] else ''))
    return False


def _describe(s, ask):
    body = ask.raw
    if isinstance(body, dict):
        body = body.get('message', body.get('raw_message'))
    if isinstance(body, str):
        body = list(islice(qq._cq(body), 128))
    quote = ask.quote or {}
    if ask.quote_id and quote and hasattr(s, 'qq_known'):
        # Only an actual host-resolved quote proves locality. A bare reply ID
        # can be queried, but the broker must still establish its source.
        s.qq_known.extra.add(str(ask.quote_id))
    workshop_tools.describe(s, body=body, sender=ask.name,
                            quote=quote.get('said') or quote.get('text') or quote.get('body'))
    s.card_sources = []
    s.qq_mentions = set()
    replies = []
    for part in body[:128] if isinstance(body, list) else ():
        if isinstance(part, dict) and isinstance(part.get('data'), dict):
            data = part['data']
            uid = str(data.get('qq', ''))
            if ask.room and part.get('type') == 'at' and uid != s.app.bot and re.fullmatch('[1-9][0-9]{0,19}', uid):
                s.qq_mentions.add(uid)
            if part.get('type') == 'reply':
                replies.append(str(data.get('id', '')))
        if isinstance(part, dict) and part.get('type') in ('json', 'share'):
            data = part.get('data')
            if isinstance(data, dict) and (source := qq.card_source(data)):
                s.card_sources.append(source)
    reply = replies[0] if len(replies) == 1 and re.fullmatch(r'-?[1-9][0-9]{0,18}', replies[0]) else ''
    s.qq_quote = reply if ask.room else ''
    quote_id = ask.quote_id or reply or quote.get('message_id') or quote.get('mid') or quote.get('id')
    count = ask.quote_images if ask.quote_images is not None else quote.get('images')
    s.workshop_ids = workshop_tools.identifiers(ask.mid, ask.uid, ask.room, quote_id, count)
    s.card_sources = [*s.card_sources, *(x for x in ask.cards if x not in s.card_sources)][:2]


class _Clock:
    """One deadline shared by model calls, tools and the final scope check."""
    def __init__(self, guard):
        self.end = time.monotonic() + _SECONDS
        self.guard = guard
        self.cancelled = False
        self.interrupted = False

    def active(self):
        try:
            if not self.cancelled and time.monotonic() < self.end:
                if self.guard():
                    return time.monotonic() < self.end
                self.interrupted = True
        except Exception:
            self.interrupted = True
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
    def __init__(self, model, clock, steps=None):
        # Live group Harness adds unrelated chat previews using a thread-bound
        # connection. Its delegate still holds the original meter and guard.
        self.model = model.delegate if isinstance(model, harness.Harness) else model
        self.clock = clock
        self.steps = [] if steps is None else steps

    def generate(self, *args):
        answer = self._generate(*args)
        if thoughts := musing.chain_of(answer):
            self.steps.append(dict(kind='think', see='', ideas=[], chain=thoughts))
        return answer

    def _generate(self, *args):
        if not self.clock.active():
            raise ModelError('interrupted')
        if isinstance(self.model, Model):
            # Standalone clients own a thread-bound SQLite ledger.
            with writer.limited(self.model, seconds=self.clock.end - time.monotonic()):
                return self.model.generate(*args)
        limit = dict(seconds=max(.01, self.clock.end - time.monotonic())) if getattr(self.model, 'bounded', False) is True else {}
        return self.clock.call(self.model.generate, *args, **limit)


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


def _restrict(s, ask, owner, clock, urls, given, steps):
    s.tools = {key: tool for key, tool in s.tools.items()
               if (owner or key in _MEMBER or key.startswith(('ws_', 'custom_qq_')))
               and (not ask.opening or key in _MEMBER and key not in ('fix_name', 'reply_delay'))
               and not (ask.room and key == 'continuity')}
    built = False
    rooms = set()

    def wrap(key, execute, *, workshop=False):
        def run(*args, **kwargs):
            title = s.tools[key].title if key in s.tools else key
            try:
                value = call(*args, **kwargs)
            except Exception:
                steps.append(musing.step(key, title, kwargs, None))
                raise
            if value:
                result = value[0]
                if key in ('read_page', 'watch_video') and isinstance(result, dict) and result.get('available') and getattr(s, 'read_pages', None):
                    result = dict(result, url=next(reversed(s.read_pages)))  # The page just opened.
                steps.append(musing.step(key, title, kwargs, result))
            return value

        def call(*args, **kwargs):
            nonlocal built
            if key == 'qq_action':
                action = args[0] if args else kwargs.get('action')
                params = args[1] if len(args) > 1 else kwargs.get('params')
                if not workshop and type(action) is str and qq_policy.FREE_WRITES.get(action) == 'send':
                    reason = workshop_tools.DIRECT_SEND
                    return dict(status='refused', message=reason), reason
                if not clock.call(_permitted, s, ask, action, {} if params is None else params, owner, rooms,
                                  workshop=workshop):
                    reason = qq_scope.MEDIA_SOURCE_MESSAGE if type(action) is str and action in qq_scope.MEDIA_READ_FIELDS else '权限不够'
                    return dict(status='refused', message=reason), reason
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
                # Persist before the model sees "watching", on the lookup connection's thread.
                if (key == 'watch_video' and ask.on_watching and value[0].get('status') == 'watching'):
                    ask.on_watching(s.db, s.video_tickets)
                if key == 'snow_docs' and isinstance(value[0], dict):
                    workshop_tools.routes(value[0], dict(s.workshop_ids, kind='group' if ask.room else 'private'),
                                          broker=getattr(s.app.forge, 'qq', None), owner=owner,
                                          external_read=getattr(s, 'external_read', False))
                # Keep the actual moderation receipt even if the model drops or
                # contradicts it when composing its answer.
                if key == 'qq_action' and action in qq_policy.MODERATION:
                    message, status = value[0].get('message'), value[0].get('status')
                    s.qq_sent = ' '.join(s.send_receipts)
                    target = params.get(qq_policy.MODERATION_TARGET[action]) if type(params) is dict else None
                    act = action, str(target or '')
                    # A later attempt at the same target supersedes a refusal, never a real receipt.
                    s.moderation_receipts = [r for r in s.moderation_receipts
                                             if not (r[1] == 'refused' and r[0] in (act, (action, '')))]
                    if message and message != getattr(s, 'qq_clarify', ''):
                        s.moderation_receipts.append((act, status, message))
                    if status in ('ok', 'unknown'):
                        s.moderation_succeeded = True
                elif (key not in ('snow_docs', 'members') and
                      (not isinstance(value[0], dict) or value[0].get('status') not in
                       ('refused', 'denied', 'sealed', 'failed', 'unavailable', 'not_sent'))):
                    s.other_results = True
                if key == 'fix_name' and isinstance(value[0], dict) and value[0].get('status') == 'ok':
                    s.name_fixed = value[0]['message']  # It stays changed, whatever happens to the rest of the turn.
                # Collect actual results before the loop trims old events.
                found = list(_links(value[0]))
                if key == 'watch_video':
                    found = list(getattr(s, 'video_pages', ()))
                elif key == 'read_page':
                    # A page may name any address. Pass on only the site she was sent to.
                    sites = {_host(url) for url in (*given, *urls)}
                    found = [url for url in found if _host(url) in sites]
                urls.update(dict.fromkeys(found))
            return value
        return run

    for key, tool in s.tools.items():
        if key == 'qq_action' and hasattr(s, 'workshop_bridge'):
            # A separate closure: no argument supplied by the model can opt in.
            s.workshop_bridge.qq_call = wrap(key, tool.execute, workshop=True)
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
    steps = []

    def finish(error='', text='', urls=()):
        active = clock.active()
        if s is not None:
            s.guard = guard  # The deadline applies to lookup only, including its final scope check.
        if not active:
            expired = not clock.interrupted and time.monotonic() >= clock.end
            error, text, urls = '超时了' if expired else '中断了', '', ()
            # A timed-out model cannot cancel an acknowledged write. Never
            # release unrelated lookup data without its final scope check.
            sent = getattr(s, 'qq_sent', '') or getattr(s, 'name_fixed', '')
            if expired and (sent or getattr(s, 'moderation_succeeded', False)):
                try:
                    if s.qq_alive():
                        error, text = '', ' '.join([*(r[2] for r in s.moderation_receipts), sent]).strip()
                    else:
                        error = '中断了'
                except Exception:
                    error = '中断了'
        return Found(text, tuple(urls), error, tuple(s.trace) if s else (), s, tuple(steps))

    try:
        scope = dict(room=ask.room, db=db) if ask.room else dict(private=ask.private)
        s = clock.call(research.Tools, studio, ask.uid, now, ask.mid, clock.active, zone=ask.zone, **scope)
        # Construction only attaches tools. All group SQL runs here.
        s.thread = threading.get_ident()
        s.facts_only = True
        s.moderation_receipts = []
        s.send_receipts = []
        s.qq_sent = ''
        s.moderation_succeeded = s.other_results = False
        s.observing = False
        s.search_request = ask.text
        s.video_resume = ask.video_resume
        s.lookup_end = clock.end
        s.limits = dict(s.limits, turn_seconds=min(_SECONDS, s.limits['turn_seconds']))
        owner = bool(ask.uid and ask.uid == getattr(studio, 'july', None))
        urls = {}
        requested_urls = list(_links(ask.text))
        rooms = _restrict(s, ask, owner, clock, urls, requested_urls, steps)
        _describe(s, ask)
        for card in s.card_sources:
            if isinstance(card, dict):
                requested_urls.extend(_links(card.get('url')))
        if not clock.call(s.allowed):
            return finish('权限不够')
        payload = dict(task='群聊' if ask.room else '私聊', route='direct', speaker=ask.speaker,
                       text=ask.text, direct_text=ask.text, need=ask.need, recent=list(ask.recent),
                       quote=ask.quote, is_july=owner, local_time=s.date(now))
        if ask.video_resume:
            from . import bili_text
            payload['video_urls'] = bili_text.links(ask.video_resume)
        # A quoted card may have scrolled out of recent. Its title alone
        # gives the lookup model no URL to pass to read_page.
        if ask.room and (shared := [card['url'] for card in s.card_sources if isinstance(card, dict)]):
            payload['card_urls'] = list(dict.fromkeys(shared))
        if ask.quote:
            payload['quote'] = {k: v for k, v in ask.quote.items()
                                if k not in ('id', 'mid', 'message_id', 'sender_id', 'room_id', 'quote_id')}
        if s.qq_mentions or s.qq_quote:
            payload['qq_targets'] = dict(at=len(s.qq_mentions), quote=bool(s.qq_quote))
        if hasattr(s, 'workshop_bridge'):
            s.workshop_bridge.body = payload
        if hasattr(s, 'read_programs'):
            # Auto-readers may start repairs and can fetch links without web_search.
            read = s.read_programs
            if owner and not ask.opening and not search_policy.OPT_OUT.search(ask.text):
                s.read_programs = lambda body: clock.call(read, body)
            else:
                del s.read_programs
        failure = ''
        try:
            out = s.generate(_Model(model, clock, steps), mate_text.TOOLS, payload, list(ask.images), now)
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
        prefix = ' '.join([*s.send_receipts, *(r[2] for r in s.moderation_receipts), getattr(s, 'qq_clarify', '')]).strip()
        if prefix and (failure or not s.other_results):
            return finish(text=prefix)
        fixed = getattr(s, 'name_fixed', '')
        if failure:
            return finish(text=fixed) if fixed else finish(failure)
        text = out.get('text') if type(out) is dict and out.get('move') == 'answer' else None
        if isinstance(text, str):
            text = ''.join(c for c in text if not unicodedata.category(c).startswith('C')).strip()[:1200]
        else:
            text = fixed
        if prefix:
            separator = '\n其余结果（群管以回执为准）\n' if s.moderation_receipts else '\n'
            text = prefix + (separator + text if text else '')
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
