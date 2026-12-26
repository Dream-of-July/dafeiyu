"""Dispatch published group listeners independently of conversation turns."""
from __future__ import annotations

import ast
from collections import deque
import copy
from dataclasses import dataclass
import re
import threading
import time
from types import SimpleNamespace

from . import model_facts, qq_broker, qq_policy, qq_scope, workshop_tools
from .model import ModelError
from .workshop_stub import Unavailable

# Bound retained message images, background model spending and stalled hooks.
QUEUE_LIMIT = 64
QUEUE_AGE = 60
IMAGE_PER_MESSAGE = 4
IMAGE_PER_HOUR = 120
IMAGE_WINDOW = 3600
RUN_SECONDS = 30
FAILURE_LIMIT = 5


def declaration(source, name):
    """Read only a module-level literal declaration; never execute hook code."""
    values = []
    for node in ast.parse(source).body:
        targets = node.targets if isinstance(node, ast.Assign) else (
            [node.target] if isinstance(node, (ast.AnnAssign, ast.AugAssign)) else [])
        if any(isinstance(target, ast.Name) and target.id == 'LISTEN' for target in targets):
            values.append(node.value if not isinstance(node, ast.AugAssign) else None)
    if not values:
        return None
    if name in ('before_turn', 'after_reply'):
        raise ValueError('LISTEN cannot use a conversation hook name')
    try:
        value = ast.literal_eval(values[0]) if len(values) == 1 else None
    except (ValueError, TypeError, SyntaxError, RecursionError):
        value = None
    if type(value) is not dict or set(value) != {'title', 'groups'}:
        raise ValueError('LISTEN must be a literal dict with title and groups')
    title, groups = value['title'], value['groups']
    if type(title) is not str or not title.strip() or len(title) > 40:
        raise ValueError('LISTEN title must be 1–40 characters')
    if (type(groups) is not list or not 1 <= len(groups) <= 20
            or any(type(group) is not str or not re.fullmatch(r'[0-9]+', group) for group in groups)
            or len(set(groups)) != len(groups)):
        raise ValueError('LISTEN groups must contain 1–20 distinct numeric strings')
    return value


def hook_fields(entry, failures):
    if entry and entry.get('listen'):
        return dict(title=entry['listen']['title'], paused=failures >= FAILURE_LIMIT)
    return {}


class RoomAccess(qq_scope.ReadAccess):
    """An explicit grant cannot expand a listener beyond its configured group."""
    def allowed(self, scope):
        return scope == self.ctx.room

    def check_reply(self, action, reply, grants):
        if any(scope != self.ctx.room for scope in qq_scope._reply_scopes(reply, self.ctx.bot)):
            raise ValueError('outside listener group')
        return super().check_reply(action, reply, grants)


def group_action(action, params, ctx, access):
    """Require a verifiable group destination, even for already granted actions."""
    from . import qq_payload
    bound = qq_payload.normalize(action, qq_policy.resolve(action, params or {}, ctx))
    if (qq_policy._outside('group', bound, ctx)
            or bound.get('message_type') == 'private'):
        return False
    if any(not ctx.knows(ref) for key in ('message', 'messages') for ref in qq_policy._nodes(bound.get(key))):
        return False
    if 'message_id' in bound and not ctx.knows(bound['message_id']):
        return False
    group_bound = qq_policy._group_bound(action, qq_policy._declared(action))
    family = qq_policy.FREE_WRITES.get(action)
    if qq_policy.is_read(action):
        if (action in qq_scope.MIXED_READS | qq_scope.PRIVATE_READS | qq_scope.CACHE_READS
                or not group_bound and action not in qq_scope.MESSAGE_READS):
            return False
        targets = access.required(action, bound, group_bound)
        targets += [str(g) for g in bound.get('group_ids', ())]
        return bool(targets) and all(scope == ctx.room for scope in targets)
    if action in qq_policy.MODERATION:
        return True  # Moderator independently verifies author, room and protection.
    # Account/global operations do not acquire a group destination merely because
    # someone supplied a group_id to an open parameter schema.
    if family in ('account', 'interaction', 'own', 'person') or action == 'set_group_add_request':
        return False
    if not (group_bound or family in ('send', 'poke', 'message', 'room', 'self')):
        return False
    targets = qq_policy._targets(action, bound, ctx)
    if qq_policy.tier(action) == qq_policy.FREE and qq_policy._scope_issue(action, bound, ctx, targets):
        return False
    return bool(bound.get('group_id') or bound.get('group_ids') or bound.get('message_id')) and not any(
        target != ctx.room for target in targets)


def reserve_image(shop, now):
    """Persist only bounded timestamps in the protected ledger, across restarts."""
    with shop._lock:
        active = shop._load_active()
        if not active["hooks"]:
            return False
        timestamps = active.get("listener_looks", [])
        if not isinstance(timestamps, list) or any(type(at) not in (float, int) for at in timestamps):
            return False
        recent = [at for at in timestamps if at > now - IMAGE_WINDOW]
        if len(recent) >= IMAGE_PER_HOUR:
            return False
        recent.append(now)
        active["listener_looks"] = recent
        shop._save_active(active)
        return True


@dataclass
class Message:
    payload: dict
    pictures: tuple
    hooks: tuple
    live: object
    job: object
    model: object
    queued: float
    looks: int = 0
    quote_id: str = ""
    quote_images: int | None = None


class Listeners:
    def __init__(self, app, shop):
        self.app, self.shop = app, shop
        self.queue = deque()
        self.look_lock = threading.Lock()
        self.dropped = self.expired = 0
        self.cv = threading.Condition()
        self.closed = False
        self.thread = threading.Thread(target=self._loop, name='group-listeners', daemon=True)

    def start(self):
        self.thread.start()

    def stop(self):
        with self.cv:
            self.closed = True
            self.queue.clear()
            self.cv.notify_all()

    def submit(self, live, job, engine, result):
        room, mid = job.key
        hooks = self.shop.listener_groups.get(room, ())
        if not hooks or self.closed or not workshop_tools.switched_on(self.app):
            return
        raw, message = job.event, result['message']
        uid = str(raw['user_id'])
        if (job.history or job.share or raw.get('_notice') or uid == live.bot
                or live._blocked(job)):
            return
        group = getattr(getattr(self.app, 'directory', None), 'roster', {}).get(room, {})
        member = group.get('members', {}).get(uid, {})
        sender = raw.get('_display') or member.get('name') or member.get('nickname') or ''
        room_name = group.get('name') or room
        pictures = tuple(message.get('image_slots', message['images']))
        ctx = dict(kind='group', room=room_name, sender=sender, text=message['direct_text'],
                   segments=workshop_tools.segments(raw.get('message')), images=len(pictures))
        payload = dict(room=str(room), room_name=room_name, sender=uid, sender_name=sender,
                       text=message['direct_text'], message_id=str(mid), at=result['heard'].at,
                       images=len(pictures), context=ctx)
        role = raw.get('_role') or member.get('role')
        if role in ('member', 'admin', 'owner'):
            payload['role'] = role
        # The delegate uses the shared daily meter. Do not send the worker's SQLite Harness across threads.
        model = getattr(engine.model, 'delegate', engine.model)
        item = Message(payload, pictures, hooks, live, job, model, time.monotonic())
        item.quote_id = message.get('reply_to') or ''
        quote = result.get('quote') or {}
        item.quote_images = quote['body'].count('[原图') if quote.get('body') else None
        with self.cv:
            if self.closed:
                return
            if len(self.queue) >= QUEUE_LIMIT:
                self.queue.popleft()
                self.dropped += 1
            self.queue.append(item)
            self.cv.notify()

    def _valid(self, item, name, entry):
        try:
            return (not self.closed
                    and getattr(self.app, "transport", item.job.wire) is item.job.wire
                    and workshop_tools.switched_on(self.app)
                    and self.shop.listener_entries.get(name) is entry
                    and self.shop._exists(f"hooks/{name}.py")
                    and not item.live._blocked(item.job))
        except Exception:
            return False

    def _loop(self):
        while True:
            with self.cv:
                self.cv.wait_for(lambda: self.closed or self.queue)
                if self.closed:
                    return
                item = self.queue.popleft()
            try:
                self.run(item)
            finally:
                # In particular, do not retain the most recent image while idle.
                item.pictures = ()
                del item

    def run(self, item):
        for name, entry in item.hooks:
            if time.monotonic() - item.queued >= QUEUE_AGE:
                self.expired += 1
                break
            deadline = time.monotonic() + RUN_SECONDS
            alive = lambda name=name, entry=entry: self._valid(item, name, entry)
            guard = lambda alive=alive, deadline=deadline: alive() and time.monotonic() < deadline
            if not alive():
                continue
            try:
                services = self._services(item, guard, deadline)
                payload = item.payload
                ids = workshop_tools.identifiers(payload['message_id'], payload['sender'], payload['room'],
                                                 item.quote_id, item.quote_images)
                payload = dict(payload, context=dict(payload['context'], **ids))
                self.shop.run_hook(name, payload, services=services, timeout=RUN_SECONDS,
                                   listener_entry=entry, listener_guard=alive)
            except Exception:
                # The workshop handles sandbox failures. An unexpected host failure must not stop intake.
                continue


    def _services(self, item, guard, deadline):
        payload = item.payload
        room, uid, mid = payload['room'], payload['sender'], payload['message_id']
        ctx = qq_policy.Context(kind='group', room=room, peer=uid, message=mid,
                                message_ids=qq_broker._Known(getattr(self.app, 'timeline', None), room, uid),
                                bot=str(item.live.bot), owner=str(getattr(self.app, 'july', '') or ''))
        def qq(action, params):
            broker = getattr(getattr(self.app, 'forge', None), 'qq', None)
            if not guard() or broker is None:
                return dict(status='not_sent', message='会话已变化，没有执行')
            return broker.execute(action, params, ctx, guard=guard, room_only=True)

        def generate(system, body, pictures, now, max_tokens=None):
            if not guard():
                raise Unavailable('会话已变化')
            model = copy.copy(item.model)
            if hasattr(model, 'guard'):
                model.guard = guard
            if hasattr(model, 'client') and max_tokens is not None:
                model.client = copy.copy(model.client)
                model.client.max_output = max_tokens
            if getattr(model, 'bounded', False):
                model.background = True
                return model.generate(system, body, pictures, now, seconds=max(.05, deadline-time.monotonic()))
            return model.generate(system, body, pictures, now)

        bridge = workshop_tools.Bridge(SimpleNamespace(allowed=guard, model_ref=SimpleNamespace(generate=generate)),
                                       self.shop, None)

        def look(index, prompt, max_tokens=300):
            if not guard() or type(index) is not int or not 1 <= index <= len(item.pictures):
                raise Unavailable('图片不可用')
            picture = item.pictures[index-1]
            if not picture or not prompt.strip() or item.looks >= IMAGE_PER_MESSAGE:
                raise Unavailable('图片不可用或本消息次数已满')
            provider = getattr(item.model, "client", item.model)
            vision = getattr(provider, "vision", getattr(provider, "model", ""))
            if model_facts.facts(vision or "")["images"] is False:
                raise Unavailable('模型不支持图片')
            from .workshop import WorkshopError
            # Keep disk I/O on the RPC thread and out of the intake queue lock.
            with self.look_lock:
                if item.looks >= IMAGE_PER_MESSAGE or not guard():
                    raise Unavailable('看图额度已满或会话已变化')
                try:
                    reserved = reserve_image(self.shop, time.time())
                except (OSError, ValueError, WorkshopError):
                    raise Unavailable('看图额度暂时不可用') from None
                if not reserved:
                    raise Unavailable('看图额度已满')
                item.looks += 1
            try:
                out = generate(workshop_tools._ASK, dict(task='工具内提问', prompt=prompt[:8000]),
                               [picture], int(time.time()), max(1, min(int(max_tokens), 4000)))
            except (ModelError, TimeoutError):
                raise Unavailable('看图模型暂时不可用') from None
            text = out.get('text') if isinstance(out, dict) else None
            if not guard() or not isinstance(text, str):
                raise Unavailable('看图模型没有给出文本')
            return text[:max(200, min(int(max_tokens), 4000)*4)]

        return dict(qq=qq, ask_model=bridge._ask, look=look)
