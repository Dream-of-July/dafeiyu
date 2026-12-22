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
from . import qq_policy as policy, qq_scope, qq_scaffold as sdk, snow_tools as snow, timeline

NEVER = 4102444800          # 2100-01-01。待办不过期；旧版工作台靠 until 判断是否还能点。


@owner_info.on_configure
def _owner_text():
    global _GUIDE
    _GUIDE = (
        '调用任意 QQ 接口。action 是 snow_docs 查到的准确接口名，params 是参数对象，可省略。'
        '当前群、当前互动者、当前消息可以不填，或写 $group / $actor / $message / $self；'
        '读取结果里出现的真实编号可以直接用于后续调用。'
        '只读接口和当前会话内的互动（戳一戳、表情回应、点赞、已读、精华、自己的群名片、发各种消息段）直接执行并返回完整数据。'
        f'status=needs_grant 表示管理类动作已在工作台挂出待办，{owner_info.name}点一次后长期可用，这一轮不要说已完成。'
        'status=sealed 永不开放。status=unknown 是结果不明，不要重试，也不要说成功。'
        '禁言、解禁、撤回不在这里执行，沿用最终回复里的 moderation 字段。')


_UNKNOWN = '未取得有效回执，结果未知，不重试'
_MODERATION = '禁言、解禁、撤回沿用群管流程：在最终回复 JSON 里用 moderation 字段提出，保护名单和限额不变。这里没有执行。'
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
        if type(value.get('message_id')) in (int, str):
            yield str(value['message_id'])
        for key in ('messages', 'data'):
            yield from _message_ids(value.get(key), ctx, depth + 1)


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

    def execute(self, action, params=None, ctx=None, *, guard=None, external_read=None, _session=None):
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
        access = qq_scope.ReadAccess(ctx, self.lab.app, guard)
        if _session is not None:
            verified = vars(_session).pop('_verified_qq_read', None)
            if verified and verified[:2] == (action, ctx.peer):
                access.checked.add(verified[2])
        verdict, detail = policy.decide_call(action, params, ctx, self.grants,
                                             external_read=external_read, read_access=access)
        if verdict in ('sealed', 'refused', 'unavailable'):
            return dict(status=verdict, message=detail)
        if verdict == 'needs_grant':
            return self._request(action, detail['scope'], detail['reason'], detail['params'])
        if detail['route'] == 'moderation':
            return dict(status='delegated', message=_MODERATION)
        result = self._run(action, detail, ctx, guard, access, external_read)
        if access.checked and hasattr(_session, 'related'):
            _session.related.update(access.checked)
        return result

    def _request(self, action, scope, reason, params):
        request_id = self.grants.request(action, scope, reason, params)
        if not request_id:
            full = len(self.grants.pending()) >= policy.PENDING_CAP
            return dict(status='denied', message=f'授权待办已满，等{owner_info.name}处理后再申请' if full
                        else f'{owner_info.name}暂时没有同意这项授权，先不要再申请')
        return dict(status='needs_grant', request_id=request_id, message=policy.NEEDS_GRANT_MESSAGE)

    def _run(self, action, detail, ctx, guard, access, external_read):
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
            ok, wait = self.limiter.admit(action, ctx.scope, target)
            if not ok:
                return dict(status='rate_limited', retry_after=wait, message=f'太频繁了，{wait} 秒后再试，未执行')
            key = _digest(ctx.scope, ctx.message, action, json.dumps(params, sort_keys=True, default=str))
            now = time.monotonic()
            with self.lock:
                self.done = {k: t for k, t in self.done.items() if t > now}
                if key in self.done:
                    return dict(status='duplicate', message='同一请求已经提交过，不重复执行')
                # 先记账再发出：之后无论回执如何，这一请求都不会再发第二次。
                self.done[key] = now + 600
        try:
            reply = self._call(wire, action, ctx, params, guard)
        except ValueError:
            # 传输层在写出字节之前就拒绝了（会话已变、连接忙）。确定没有发出，可以稍后再提。
            with self.lock:
                self.done.pop(key, None)
            return dict(status='not_sent', message='会话已变化或连接正忙，没有发出')
        except Exception:
            if not write:
                return dict(status='failed', message='没有取得结果')
            self._receipt(action, 'unknown', '回执未核实，不重试')
            return dict(status='unknown', message=_UNKNOWN)
        if not write:
            try:
                reply, missing = access.check_reply(action, reply, self.grants)
            except ValueError:
                return dict(status='refused', message='无法核实返回内容的会话归属')
            if missing:
                if external_read:
                    return dict(status='refused', message=policy.EXTERNAL_MESSAGE)
                return self._request(action, missing, '未核实目标会话的读取权限', params)
            if not guard():
                return dict(status='not_sent', message='会话已变化')
        if write:
            self._receipt(action, 'confirmed', '收到成功回执')
        elif action in _HISTORY and isinstance(ctx.message_ids, _Known) and _same_conversation(params, ctx):
            # 本轮从当前会话历史里读到的消息，之后可以对它们回应、设精华等。
            ctx.message_ids.extra.update(_message_ids(reply, ctx))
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
        guard = lambda: self._alive(session, wire, generation, room, uid, mid)

        def action_call(action, params=None):
            if not guard():
                return None
            result = self.execute(action, params, ctx, guard=guard, _session=session,
                                  external_read=bool(getattr(session, 'external_read', False)))
            if 'web_search' in session.tools and hasattr(session,'personal_names'):
                session.remember_names(result.get('data'))
            # 执行后不再因连接变化而丢弃结果：结果未知也要如实告诉她。会话被打断时由回合循环自己丢弃。
            summary = {'ok': '已执行', 'needs_grant': f'等待{owner_info.name}授权', 'sealed': '永不开放',
                       'unknown': '回执未确认', 'delegated': '转群管流程'}.get(result['status'], '未执行')
            return result, summary
        session.register('qq_action', '使用 QQ 能力', _GUIDE, action_call)


def execute(action, params=None, ctx=None, **options):
    """模块级入口：交给当前进程里的 Broker。没有 Broker 时如实返回不可用。"""
    broker = _active() if _active else None
    if broker is None:
        return dict(status='unavailable', message='QQ 通道尚未启动')
    return broker.execute(action, params, ctx, **options)
