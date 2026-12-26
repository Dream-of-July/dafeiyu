"""qq_action：经 qq_policy 判定后调用 SnowLuma，把真实结果交还给模型或她写的代码。

free   立即执行，返回完整数据（只去掉密钥类字段，超过约 24 KB 时截断并注明）。
grant  已授权则执行；未授权立刻返回 needs_grant，并在工作台挂一条不过期的待办。
sealed 任何情况下都不执行。

写入的回执不明时只报告「结果未知」，同一请求不会被再次发出。
"""
import hashlib
import json
from pathlib import Path
import threading
import time
import weakref

from . import owner as owner_info
from . import moderation, onebot, qq_policy as policy, qq_scope, qq_scaffold as sdk, snow_tools as snow, timeline

NEVER = 4102444800          # 2100-01-01。待办不过期；旧版工作台靠 until 判断是否还能点。


@owner_info.on_configure
def _owner_text():
    global _GUIDE
    _GUIDE = (
        '调用任意 QQ 接口。action 是 snow_docs 查到的准确接口名，params 是参数对象，没有参数时可省略。'
        '可用 $group / $actor / $message / $self 指定当前群、互动者、消息和自己。'
        '读取结果里出现的真实编号可以直接用于后续调用。'
        '本群改名、发公告、改头衔、全员禁言等和本账号资料可直接操作。'
        '本群用 members 核对对象。set_group_ban 的 user_id 必填，duration 是秒，省略用群管理上限，0 解禁。'
        'delete_msg 的 message_id 必填。按群管理开关和限额当场执行，以回执中的实际时长为准。'
        f'踢人、授予管理权、删除和跨范围等操作遇到 needs_grant，要等{owner_info.name}在工作台授权一次。'
        '只有 ok 才算成功。refused 要说清原因，sealed 永不开放，unknown 结果不明，不重试。')


_UNKNOWN = '未取得有效回执，结果未知，不重试'
_HISTORY = ('get_group_msg_history', 'get_friend_msg_history', 'get_essence_msg_list')
_active = None              # 最近创建的 Broker（弱引用），供模块级 execute 使用


def _digest(*parts):
    return hashlib.sha256('\0'.join(map(str, parts)).encode()).hexdigest()


def _field(ctx, name, default=None):
    if isinstance(ctx, dict):
        return ctx.get(name, default)
    return getattr(ctx, name, default)


def _same_conversation(params, ctx):
    if ctx.kind == 'group':
        return str(params.get('group_id')) == ctx.room
    return 'group_id' not in params and str(params.get('user_id')) == ctx.peer


# Writes that end up in a private chat, always or when no group is named.
_INTO_PRIVATE = {*policy._PRIVATE_SEND, 'friend_poke', 'upload_private_file', 'set_input_status'}
_EITHER = {'send_msg', 'send_forward_msg', 'send_poke'}


class _Known:
    """当前会话的近期消息号：timeline 里有记录的，加上本轮从历史接口读到的。"""
    def __init__(self, history, room, uid):
        self.history, self.scope = history, timeline.channel(room, uid)
        self.extra = set()
        self.media = set()

    def __contains__(self, mid):
        if mid in self.extra:
            return True
        rows = getattr(self.history, 'rows', None)
        if type(rows) is not dict:
            return False
        with self.history.lock:
            row = rows.get(timeline.key(self.scope, mid))
        return bool(row) and not row.get('deleted')


def _message_ids(value, ctx, depth=0):
    if depth > 4:
        return
    if type(value) is list:
        for item in value[:500]:
            yield from _message_ids(item, ctx, depth + 1)
    elif type(value) is dict:
        if 'group_id' in value and str(value['group_id']) != ctx.room:
            return
        if value.get('message_type') and value['message_type'] != ctx.kind:
            return
        source = qq_scope._source(value, ctx.bot)
        if source and source != (ctx.room or 'private:' + ctx.peer):
            return
        if type(value.get('message_id')) in (int, str):
            yield str(value['message_id'])
        for key in ('messages', 'data'):
            yield from _message_ids(value.get(key), ctx, depth + 1)


class _CallGrants:
    """Remember every successful policy lookup, including legacy private scopes."""
    def __init__(self, grants):
        self.grants = grants
        self.required = set()

    def allowed(self, action, scope):
        if not self.grants.allowed(action, scope):
            return False
        self.required.add((action, scope))
        return True

    def valid(self):
        with self.grants.lock:
            return all(self.grants.allowed(*item) for item in self.required)


class Broker:
    def __init__(self, lab, *, grants=None, limits=None):
        global _active
        self.lab = lab
        self.lock = threading.Lock()
        self.catalog = sdk.integrity()
        home = getattr(lab.app, 'home', None)
        self.grants = grants or policy.Grants(Path(home) / 'qq-grants.json' if home else None)
        self.limiter = policy.RateLimiter(limits)
        self.log = []           # 最近的写入回执，只在内存里
        self.done = {}          # 已提交过的写入指纹 → 过期时间
        self.effects = {}       # broker and legacy adapter receipts for the same turn
        _active = weakref.ref(self)

    # ------------------------------------------------------------ 工作台

    def _scope_label(self, scope):
        if scope == 'all':
            return '所有会话'
        if scope == 'private':
            return '私聊'
        if scope.startswith('private:'):
            return '私聊 ' + scope[8:]
        rooms = list(getattr(self.lab.app, 'rooms', ()))
        return '群 ' + scope + (' · 授权列表第 ' + str(rooms.index(scope) + 1) + ' 群' if scope in rooms else '')

    def _title(self, action):
        return snow.ACTIONS[action][0] if action in snow.ACTIONS else action

    def snapshot(self):
        """catalog 是各档数量；requests 是不过期的授权待办；grants 是已授权清单。"""
        requests = [dict(id=r['id'], action=r['action'], title=self._title(r['action']),
                         scope=self._scope_label(r['scope']), scope_id=r['scope'], params=r['sample'],
                         notice=r['reason'] or policy.describe(r['action'])['note'], until=NEVER,
                         write=policy.is_write(r['action']), at=r['at'], asked=r['asked'])
                    for r in self.grants.pending()]
        grants = [dict(g, title=self._title(g['action']), scope_label=self._scope_label(g['scope']))
                  for g in self.grants.list()]
        with self.lock:
            return dict(catalog=dict(self.catalog), requests=requests, grants=grants,
                        receipts=[dict(x) for x in self.log])

    def confirm(self, id, allow, scope=None):
        """机主对一条待办的决定。同意后这个「动作 × 范围」长期可用。"""
        row = next((r for r in self.grants.pending() if r['id'] == id), None)
        if not self.grants.decide(id, allow, scope):
            return False
        if not allow:
            self._receipt(row['action'], 'denied', f'{owner_info.name}没有同意这项授权')
        return True

    def revoke(self, action, scope):
        return self.grants.revoke(action, scope)

    def _receipt(self, action, status, note):
        with self.lock:
            self.log.insert(0, dict(title=self._title(action), status=status, at=int(time.time()), note=note))
            del self.log[16:]

    # ------------------------------------------------------------ 执行

    def execute(self, action, params=None, ctx=None, *, guard=None, external_read=None, _session=None, room_only=False):
        """宿主代码和 qq_action 共用的入口。返回带 status 的字典，从不抛出策略类异常。

        ctx 是 qq_policy.Context 或同名键的字典/对象；可另带 guard（可调用）和 external_read。
        """
        if guard is None:
            guard = _field(ctx, 'guard') or (lambda: True)
        if external_read is None:
            external_read = bool(_field(ctx, 'external_read', False))
        try:
            ctx = policy.context(ctx or {})
        except (ValueError, TypeError, AttributeError):
            return dict(status='refused', message='会话无效')
        if room_only:
            from .listeners import RoomAccess, group_action
            if not guard():
                return dict(status='not_sent', message='会话已变化')
            access = RoomAccess(ctx, self.lab.app, guard)
            if action in policy.snow_catalog.ACTIONS and policy.tier(action) != policy.SEALED:
                try:
                    if not group_action(action, params, ctx, access):
                        return dict(status='refused', message='只能在当前群操作')
                except (ValueError, TypeError, AttributeError):
                    return dict(status='refused', message='目标无法核实')
        else:
            access = qq_scope.ReadAccess(ctx, self.lab.app, guard)
        if _session is not None:
            if isinstance(ctx.message_ids, _Known):
                ctx.message_ids.media.update(getattr(_session, 'qq_media_refs', ()))
            verified = vars(_session).pop('_verified_qq_read', None)
            if verified and verified[:2] == (action, ctx.peer):
                access.checked.add(verified[2])
        grants = _CallGrants(self.grants)
        verdict, detail = policy.decide_call(action, params, ctx, grants,
                                             external_read=external_read, read_access=access)
        if room_only and not guard():
            return dict(status='not_sent', message='会话已变化')
        if verdict in ('sealed', 'refused', 'unavailable'):
            return dict(status=verdict, message=detail)
        if verdict == 'needs_grant':
            requested = self._request(action, detail['scope'], detail['reason'], detail['params'])
            if requested['status'] != 'approved':
                return requested
            grants = _CallGrants(self.grants)
            verdict, detail = policy.decide_call(action, params, ctx, grants,
                                                 external_read=external_read, read_access=access)
            if verdict == 'needs_grant':
                requested = self._request(action, detail['scope'], detail['reason'], detail['params'])
                return requested if requested['status'] != 'approved' else dict(
                    status='refused', message='授权状态已变化，请重新核对')
            if verdict != 'run':
                return dict(status=verdict, message=detail)
        if detail['route'] == 'moderation':
            moderator = getattr(self.lab.app, 'moderator', None)
            if not moderator:
                return dict(status='unavailable', message='群管理尚未启动。')
            field = policy.MODERATION_TARGET[action]
            if type(params) is not dict or field not in params:
                return dict(status='refused', message=f'请明确填写 {field}。')
            def call(wire, name, args, valid):
                return self._call(wire, name, ctx, args, valid)
            def sent(message):
                if _session is not None:
                    _session.qq_sent = message
            result = moderator.execute(action, detail['params'], ctx, guard, call,
                                       getattr(_session, 'qq_names', None), sent)
            if result['status'] in ('ok', 'unknown'):
                self._receipt(action, 'confirmed' if result['status'] == 'ok' else 'unknown', result['message'])
            return result
        def before_send():
            return guard() and grants.valid()
        result = self._run(action, detail, ctx, before_send if grants.required else guard, access, external_read)
        if (_session is not None and policy.FREE_WRITES.get(action) == 'send'
                and result['status'] in ('ok', 'unknown')):
            # Keep the receipt before control returns to sandbox code or a timed model call.
            label = self._title(action)
            receipt = label + ('已发送' if result['status'] == 'ok' else '回执未确认，不重复发送')
            if not hasattr(_session, 'send_receipts'):
                _session.send_receipts = []
            _session.send_receipts.append(receipt)
            _session.qq_sent = ' '.join(_session.send_receipts)
            _session.other_results = True
        if access.checked and hasattr(_session, 'related'):
            _session.related.update(access.checked)
        return result

    def _request(self, action, scope, reason, params):
        try:
            with self.grants.lock:
                request_id = self.grants.request(action, scope, reason, params)
                state = self.grants.request_state(action, scope) if not request_id else ''
        except OSError:
            return dict(status='unavailable', message=f'这个要{owner_info.name}授权，但待办现在存不下来，没有挂上，也没有执行')
        if not request_id:
            if state == 'approved':
                return dict(status='approved')
            full = state == 'full'
            return dict(status='denied', message=f'授权待办已满，等{owner_info.name}处理后再申请' if full
                        else f'{owner_info.name}暂时没有同意这项授权，先不要再申请')
        return dict(status='needs_grant', request_id=request_id, message=policy.NEEDS_GRANT_MESSAGE)

    @staticmethod
    def effect_key(action, params):
        if action in snow.POKE:
            users = {str(params[k]) for k in policy._USER_KEYS if params.get(k) is not None}
            if len(users) == 1:
                return ('poke', str(params.get('group_id', '')), users.pop())
        return (action, json.dumps(params, sort_keys=True, default=str))

    def begin_effect(self, room, uid, mid, action, params, origin):
        if not mid:
            return None, None
        key = (room or 'private:' + uid, uid, mid, self.effect_key(action, params))
        now = time.monotonic()
        with self.lock:
            self.effects = {k: entry for k, entry in self.effects.items() if entry[0] > now}
            previous = self.effects.get(key)
            if previous:
                return None, previous[1:]
            self.effects[key] = (now + 600, origin, dict(status='unknown', message='回执未确认，不重试'))
            return key, None

    def finish_effect(self, key, origin, result):
        if key is None:
            return
        with self.lock:
            if result['status'] in ('ok', 'unknown'):
                self.effects[key] = (time.monotonic() + 600, origin, result)
            else:
                self.effects.pop(key, None)

    def _run(self, action, detail, ctx, guard, access, external_read):
        key = None
        if policy.is_write(action):
            key, receipt = self.begin_effect(ctx.room, ctx.peer, ctx.message, action, detail['params'], 'broker')
            if receipt is not None:
                origin, previous = receipt
                if origin == 'broker':
                    params = detail['params']
                    target = next((str(params[k]) for k in ('user_id', 'target_id', 'message_id')
                                   if params.get(k) is not None), '')
                    lane = ctx.scope if ctx.kind == 'group' else 'private:' + ctx.peer
                    ok, wait = self.limiter.admit(action, lane, target)
                    if not ok:
                        return dict(status='rate_limited', retry_after=wait, receipt=previous,
                                    message='同一请求已有回执，不重复执行')
                    self.limiter.forget(action, lane, target)
                return dict(status='duplicate', receipt=previous, message='同一请求已经提交过，不重复执行')
        result = self._run_once(action, detail, ctx, guard, access, external_read)
        self.finish_effect(key, 'broker', result)
        return result

    def _run_once(self, action, detail, ctx, guard, access, external_read):
        params = detail['params']
        write = policy.is_write(action)
        if self._switched_off(action, params):
            return dict(status='refused', message=f'{owner_info.name}关了和这个人的私聊，没有发出')
        wire = getattr(self.lab.app, 'transport', None)
        if not wire or not getattr(wire, 'connected', False):
            return dict(status='unavailable', message='QQ 连接不可用，未执行')
        key = ''
        if write:
            target = next((str(params[k]) for k in ('user_id', 'target_id', 'message_id')
                           if params.get(k) is not None), '')
            lane = ctx.scope if ctx.kind == 'group' else 'private:' + ctx.peer
            ok, wait = self.limiter.admit(action, lane, target)
            if not ok:
                return dict(status='rate_limited', retry_after=wait, message=f'太频繁了，{wait} 秒后再试，未执行')
            key = _digest(ctx.scope, ctx.message, action, json.dumps(params, sort_keys=True, default=str))
            now = time.monotonic()
            with self.lock:
                self.done = {k: t for k, t in self.done.items() if t > now}
                if key in self.done:
                    self.limiter.forget(action, lane, target)
                    return dict(status='duplicate', message='同一请求已经提交过，不重复执行')
                # 先记账再发出：之后无论回执如何，这一请求都不会再发第二次。
                self.done[key] = now + 600
        try:
            reply = self._call(wire, action, ctx, params, guard)
        except ValueError:
            # 传输层在写出字节之前就拒绝了（会话已变、连接忙）。确定没有发出，可以稍后再提。
            with self.lock:
                self.done.pop(key, None)
            if write:
                self.limiter.forget(action, lane, target)
            return dict(status='not_sent', message='会话已变化或连接正忙，没有发出')
        except onebot.Rejected:
            with self.lock:
                self.done.pop(key, None)
            if write:
                self._receipt(action, 'denied', 'QQ 拒绝了这次操作')
            return dict(status='failed', message='QQ 拒绝了这次请求，没有生效')
        except Exception:
            if not write:
                return dict(status='failed', message='没有取得结果')
            self._receipt(action, 'unknown', '回执未核实，不重试')
            return dict(status='unknown', message=_UNKNOWN)
        if not write:
            try:
                if action == 'get_doubt_friends_add_request' and ctx.kind == 'group' and type(reply) is list:
                    # group_code describes how an applicant found this account,
                    # not a group transcript. Omit it before checking chat scopes.
                    reply = [{k: v for k, v in row.items() if k != 'group_code'}
                             if type(row) is dict else row for row in reply]
                original_reply = reply
                reply, missing = access.check_reply(action, reply, self.grants)
            except ValueError:
                reason = qq_scope.MEDIA_SOURCE_MESSAGE if action in qq_scope.MEDIA_READ_FIELDS else '无法核实返回内容的会话归属'
                return dict(status='refused', message=reason)
            if missing:
                if external_read:
                    return dict(status='refused', message=policy.EXTERNAL_MESSAGE)
                requested = self._request(action, missing, '未核实目标会话的读取权限', params)
                if requested['status'] != 'approved':
                    return requested
                try:
                    reply, missing = access.check_reply(action, original_reply, self.grants)
                except ValueError:
                    return dict(status='refused', message='无法核实返回内容的会话归属')
                if missing:
                    return dict(status='refused', message='授权状态已变化，请重新核对')
            if not guard():
                return dict(status='not_sent', message='会话已变化')
        if write:
            self._receipt(action, 'confirmed', '收到成功回执')
        elif isinstance(ctx.message_ids, _Known):
            current = ctx.room or 'private:' + ctx.peer
            if action in _HISTORY and _same_conversation(params, ctx):
                ctx.message_ids.extra.update(_message_ids(reply, ctx))
                rows = reply.get('messages', reply.get('data', [])) if type(reply) is dict else reply
                if type(rows) is list:
                    for row in rows:
                        if type(row) is dict and str(row.get('message_id', '')) in ctx.message_ids.extra:
                            source = qq_scope._source(row, ctx.bot)
                            if not source or source == current:
                                ctx.message_ids.media.update(qq_scope.media_refs(row))
            elif action == 'get_msg':
                source = qq_scope._source(reply, ctx.bot)
                if source == current or not source and access.local == {current}:
                    ctx.message_ids.extra.add(str(params['message_id']))
                    ctx.message_ids.media.update(qq_scope.media_refs(reply))
        data, note = policy.fit(policy.strip_secrets(action, reply))
        result = dict(status='ok', data=data)
        if note:
            result['note'] = note
        return result

    def _switched_off(self, action, params):
        """Whether this would land in the private chat of somebody the owner switched off."""
        if action not in _INTO_PRIVATE and not (action in _EITHER and not params.get('group_id')):
            return False
        choices = getattr(getattr(self.lab.app, 'inbox', None), 'choices', None)
        uids = {str(params[k]) for k in policy._USER_KEYS if params.get(k) is not None}
        return bool(choices and any(not choices.allowed(uid) for uid in uids))

    @staticmethod
    def _call(wire, action, ctx, params, guard):
        room = ctx.room if ctx.kind == 'group' else ''
        hook = getattr(wire, 'policy_call', None)
        if callable(hook):
            return hook(action, params, guard, room=room or None, peer='' if room else ctx.peer)
        # 过渡写法：onebot 还没有通用入口时借用 _admin_call。它按已授权群登记回执，
        # 所以私聊里借第一个已授权群当回执槽位，请求内容不受影响。
        rooms = list(getattr(wire, 'rooms', ()))
        if room and room not in rooms or not rooms:
            raise ValueError('scope')
        return wire._admin_call(action, room or rooms[0], params, guard, extension=True)

    # ------------------------------------------------------------ 会话接入

    def _alive(self, session, wire, generation, room, uid, mid):
        """本轮仍然有效：会话没被打断，连接没换，群或私聊仍被允许，触发消息没被撤回。"""
        try:
            app = self.lab.app
            if not session.allowed() or getattr(app, 'paused', False):
                return False
            if any(getattr(app, name).is_set() for name in ('stop', 'halt') if hasattr(app, name)):
                return False
            if (session.room, session.uid, session.mid) != (room, uid, mid):
                return False
            if wire is not app.transport or not wire.connected or wire.generation != generation:
                return False
            if room is None:
                inbox = app.inbox
                if not (inbox and inbox._accepting and uid in inbox.contacts and app.private_allowed(uid)):
                    return False
            elif room not in app.rooms or not app.live_allowed(room):
                return False
            history = app.timeline
            if hasattr(history, 'withdrawn'):
                return not history.withdrawn(room, uid, mid)
            with history.lock:
                return not history.rows.get(timeline.key(timeline.channel(room, uid), mid), {}).get('deleted')
        except Exception:
            return False

    def _members(self, session, ctx, guard, q='', source='name'):
        """Match before result truncation. Never accept a model-supplied quote or @ ID."""
        if not guard():
            return None
        def checked(*uids):
            session.qq_checked.update(uids)
            if session.qq_clarify:
                # Somebody else was not found. Keep her own note about that beside the receipts.
                session.other_results = True
            session.qq_clarify = ''
        if getattr(session, 'qq_tie', False):
            return dict(status='refused', message=session.qq_clarify), '需要问清对象'
        try:
            if source == 'quote':
                mid = getattr(session, 'qq_quote', '')
                if not mid:
                    raise ValueError()
                info = self._call(session.wire, 'get_msg', ctx, dict(message_id=int(mid)), guard)
                uid = moderation.message_author(info, ctx.room, mid, ctx.bot)
                if not guard() or self.lab.app.timeline.withdrawn(ctx.room, None, mid):
                    raise ValueError()
                ctx.message_ids.extra.add(mid)
                ctx.message_ids.media.update(qq_scope.media_refs(info))
                session.qq_names[uid] = moderation.member_name(info.get('sender', {}), uid)
                checked(uid)
                return dict(status='ok', user_id=uid, message_id=mid), '已核对引用'
            if source == 'at':
                matches = getattr(session, 'qq_mentions', set())
                if len(matches) > 1:
                    checked(*matches)
                    return dict(status='ok', user_ids=sorted(matches)), '已核对多位成员'
            elif source == 'name' and type(q) is str and q.strip():
                term = q.strip().casefold()
                rows = self._call(session.wire, 'get_group_member_list', ctx,
                                  dict(group_id=int(ctx.room), no_cache=True), guard)
                if type(rows) is not list or not guard():
                    raise ValueError()
                exact, partial = set(), set()
                for row in rows:
                    if type(row) is not dict or str(row.get('group_id', ctx.room)) != ctx.room:
                        raise ValueError()
                    values = [str(row.get(k) or '').strip().casefold() for k in ('nickname', 'card', 'name')]
                    if any(term in value for value in values):
                        uid = str(qq_scope.number(row.get('user_id')))
                        (exact if term in values else partial).add(uid)
                        session.qq_names[uid] = moderation.member_name(row, uid)
                matches = exact or partial
            else:
                raise ValueError()
        except (ValueError, OSError, RuntimeError, KeyError):
            session.qq_clarify = '没能核实本群的对象，请对方重新 @ 或引用。'
            return dict(status='refused', message=session.qq_clarify), '无法核实'
        if len(matches) == 1:
            checked(*matches)
            return dict(status='ok', user_id=next(iter(matches))), '已核对成员'
        session.qq_tie = bool(matches)
        session.qq_clarify = ('有好几个人符合，请问清楚具体是哪位，让对方单独 @ 一下。' if matches
                              else '没找到这个人，请对方直接 @ 一下。')
        return dict(status='refused', message=session.qq_clarify), '需要问清对象'

    def attach(self, session, origin, epoch):
        """把 qq_action 注册进本轮工具箱。origin、epoch 为兼容旧调用保留，不再使用。"""
        if (not getattr(session, 'mid', '') or not getattr(session, 'wire', None)
                or any(not hasattr(session, k) for k in ('generation', 'room', 'uid'))):
            return
        app = self.lab.app
        wire, generation = session.wire, session.generation
        room, uid, mid = session.room, session.uid, session.mid
        if uid == app.bot:
            return
        ctx = policy.Context(kind='group' if room else 'private', room=room or '', peer=uid, message=mid,
                             message_ids=_Known(getattr(app, 'timeline', None), room, uid),
                             bot=app.bot, owner=str(getattr(app, 'july', '') or ''))
        session.qq_known = ctx.message_ids
        session.qq_broker = self
        # collect() restores session.guard for later rechecks. A blocked tool
        # must still observe its original deadline when the wire becomes free.
        turn_guard = session.guard
        session.qq_alive = lambda: self._alive(session, wire, generation, room, uid, mid)
        guard = lambda: turn_guard() and session.qq_alive()

        if room:
            session.qq_names, session.qq_checked = {}, set()
            session.qq_clarify = getattr(session, 'qq_clarify', '')
            def members(q='', source='name'):
                return self._members(session, ctx, guard, q, source)
            session.register('members', '核对本群对象',
                             '昵称或群名片填 q；本条消息里的 @ 用 source="at"，引用用 source="quote"。'
                             '单人返回 user_id，引用还返回 message_id。多个 @ 返回 user_ids，逐个操作。重名先问清楚。', members)

        def action_call(action, params=None):
            if not guard():
                return None
            # One missing name must not hold back a person who was already identified.
            known = (action == 'set_group_ban' and type(params) is dict and not getattr(session, 'qq_tie', False)
                     and str(params.get('user_id')) in getattr(session, 'qq_checked', ()))
            if getattr(session, 'qq_clarify', '') and policy.is_write(action) and not known:
                return dict(status='refused', message=session.qq_clarify,
                            retryable=action in policy.MODERATION), '需要问清对象'
            result = self.execute(action, params, ctx, guard=guard, _session=session,
                                  external_read=bool(getattr(session, 'external_read', False)))
            if action in policy.MODERATION and result['status'] == 'refused':
                result.setdefault('retryable', True)  # No write reached the wire.
            if 'web_search' in session.tools and hasattr(session,'personal_names'):
                session.remember_names(result.get('data'))
            # 执行后不再因连接变化而丢弃结果：结果未知也要如实告诉她。会话被打断时由回合循环自己丢弃。
            summary = {'ok': '已执行', 'needs_grant': f'等待{owner_info.name}授权', 'sealed': '永不开放',
                       'unknown': '回执未确认', 'duplicate': '同一请求已有回执'}.get(result['status'], '未执行')
            return result, summary
        session.register('qq_action', '使用 QQ 能力', _GUIDE, action_call)


def execute(action, params=None, ctx=None, **options):
    """模块级入口：交给当前进程里的 Broker。没有 Broker 时如实返回不可用。"""
    broker = _active() if _active else None
    if broker is None:
        return dict(status='unavailable', message='QQ 通道尚未启动')
    return broker.execute(action, params, ctx, **options)
