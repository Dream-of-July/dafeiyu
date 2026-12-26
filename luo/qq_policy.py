"""QQ 开放策略：每个 SnowLuma 动作归入 free / grant / sealed 三档。

free    直接可用。只读、当前会话内的互动和可逆管理、本账号资料等。
grant   移除、转授权限、删除、指定流操作和跨范围写入。机主在工作台对「动作 × 范围」点一次，长期有效。
sealed  凭证、登录态、设备、原始包、重启、清缓存。任何路径都不执行。

本模块只做判定和记账，不接触网络。实际执行在 qq_broker。
档位表和授权账本属于宿主：模型和她写的代码只能读结果，不能改。
"""
from dataclasses import dataclass
import json
import os
import re
import secrets
from platforms import native
from platforms.base import atomic_write
import threading
import time

from . import owner as owner_info
from . import qq_payload, qq_scope, sdk_shapes, snow_catalog

FREE, GRANT, SEALED = 'free', 'grant', 'sealed'

# ---------------------------------------------------------------- 档位表

SEALED_ACTIONS = frozenset({
    # 凭证、cookie、csrf、各类 key
    'get_cookies', 'get_credentials', 'get_csrf_token', 'get_clientkey',
    'get_rkey', 'nc_get_rkey', 'get_rkey_server', 'request_decrypt_key',
    # 登录态与设备
    'get_login_info', 'get_online_clients', '_get_model_show', '_set_model_show',
    # 原始包、不经策略的快捷操作
    '.send_packet', 'send_packet', 'nc_get_packet_status',
    '.handle_quick_operation', '.handle_quick_operation_async',
    # 进程与缓存
    'bot_exit', 'set_restart', 'clean_cache', 'clean_stream_temp_file',
})
# 兜底：目录以后新增的同类动作，即使没写进上表也封存。
_SEALED_NAME = re.compile(
    r'cookie|credential|csrf|client_?key|rkey|p?skey|token|ticket|passw|secret|decrypt|'
    r'log(?:in|out)|qr_?code|packet|quick_operation|restart|reboot|shutdown|bot_exit|'
    r'clean_cache|device|online_clients|model_show', re.I)

GRANT_ACTIONS = frozenset({
    'set_group_admin', 'set_group_admin_permissions', 'set_group_kick', 'set_group_kick_members',
    'set_group_leave', 'delete_friend', '_del_group_notice',
    'delete_group_file', 'delete_group_file_folder', 'delete_group_folder',
    'del_group_album_media', 'delete_flash_file', 'delete_custom_face',
    'delete_qzone_msg', 'delete_qzone_public_comment', 'delete_qzone_public_reply',
    'upload_file_stream', 'test_download_stream',
})

# 直接可用的写入 → 范围规则名（见 _scope_issue）。指向别处时按 grant 处理。
FREE_WRITES = {
    'set_group_whole_ban': 'group', 'set_group_name': 'group', 'set_group_remark': 'group',
    'set_group_portrait': 'group', 'set_group_search': 'group', 'set_group_add_option': 'group',
    'set_group_member_invite_policy': 'group', 'set_group_member_permissions': 'group',
    'set_group_new_member_history_visibility': 'group', 'set_group_anonymous': 'group',
    'set_group_anonymous_ban': 'group', 'set_group_special_title': 'group',
    'set_group_robot_add_option': 'group', 'set_group_admin_receive_verify': 'group',
    'set_group_add_request': 'group', '_send_group_notice': 'group',
    'move_group_file': 'group', 'rename_group_file': 'group', 'rename_group_file_folder': 'group',
    'trans_group_file': 'group', 'create_flash_task': 'account', 'rename_flash_file': 'account',
    'set_friend_add_request': 'account', 'set_doubt_friends_add_request': 'account',
    'set_qq_avatar': 'account', 'set_qq_profile': 'account', 'set_qzone_profile': 'account',
    'send_qzone_msg': 'account', 'set_qzone_msg_right': 'account',
    'click_inline_keyboard_button': 'interaction', 'comment_qzone': 'interaction',
    'set_qzone_ban': 'interaction', 'comment_qzone_public_feed': 'interaction',
    'reply_qzone_public_feed': 'interaction', 'forward_qzone_public_feed': 'interaction',
    'set_qzone_public_like': 'interaction', 'set_qzone_public_upvote': 'interaction',
    'set_qzone_public_follow': 'interaction', 'set_qzone_public_comment_like': 'interaction',
    'set_group_todo': 'room', 'complete_group_todo': 'room', 'cancel_group_todo': 'room',
    'add_group_tag': 'own', 'delete_group_tag': 'own',
    'create_group_file_folder': 'room', 'upload_group_file': 'room', 'upload_private_file': 'person',
    'upload_image_to_qun_album': 'room', 'upload_video_to_qun_album': 'room',
    'download_file': 'own', 'download_file_stream': 'own', 'download_file_image_stream': 'own',
    'download_file_record_stream': 'own',
    'set_friend_remark': 'person', 'set_friends_category': 'person',
    'set_online_status': 'own', 'set_diy_online_status': 'own', 'set_self_longnick': 'own',
    'create_collection': 'own', '_mark_all_as_read': 'own',
    'like_qzone': 'person', 'unlike_qzone': 'person',
    'send_ark_share': 'room', 'send_group_ark_share': 'room', 'share_peer': 'room', 'share_group_ex': 'room',
    'send_poke': 'poke', 'group_poke': 'poke', 'friend_poke': 'person',
    'send_like': 'person', 'set_input_status': 'person',
    'set_group_reaction': 'message', 'set_msg_emoji_like': 'message',
    'mark_group_msg_as_read': 'message', 'mark_private_msg_as_read': 'message',
    'mark_msg_as_read': 'message',
    'set_essence_msg': 'message', 'delete_essence_msg': 'message',
    'set_group_card': 'self',
    'send_group_sign': 'room', 'set_group_sign': 'room',
    'set_group_album_media_like': 'room', 'cancel_group_album_media_like': 'room',
    'do_group_album_comment': 'room',
    'add_custom_face': 'own', 'modify_custom_face': 'own', 'move_custom_face_to_front': 'own',
    'send_group_msg': 'send', 'send_private_msg': 'send', 'send_msg': 'send',
    'send_forward_msg': 'send', 'send_group_forward_msg': 'send', 'send_private_forward_msg': 'send',
    'upload_forward_msg': 'send', 'upload_foward_msg': 'send',
    'forward_group_single_msg': 'send', 'forward_friend_single_msg': 'send',
    'send_group_ai_record': 'send', 'send_custom_face': 'send', 'send_flash_msg': 'send',
    'send_tuwen_ark': 'send',
}
# 禁言、解禁、撤回由当前群的 Moderator 同步核验和执行。
MODERATION_TARGET = {'set_group_ban': 'user_id', 'delete_msg': 'message_id'}
MODERATION = frozenset(MODERATION_TARGET)
# 名字不以 get_ 等开头的只读动作。
_READ_EXTRA = frozenset({'download_fileset'})
_READ_NAME = re.compile(r'^[._]?(?:nc_)?(?:get|fetch|list|search|can|check|translate|ocr)_')
# 私聊内容的读取：只在与本人私聊时直接可用，其余按「指向别处」处理。
PRIVATE_READS = qq_scope.PRIVATE_READS

_NAME = re.compile(r'[._]?[A-Za-z][A-Za-z0-9_]{0,63}')



@owner_info.on_configure
def _owner_text():
    global NOTES, NEEDS_GRANT_MESSAGE
    NOTES = {
        FREE: '直接可用。',
        GRANT: f'需要{owner_info.name}在工作台授权一次，之后长期可用。',
        SEALED: '涉及凭证、登录态、设备或原始协议，永不开放。',
    }
    NEEDS_GRANT_MESSAGE = f'已在工作台挂出授权待办，{owner_info.name}点一次后长期可用'


EXTERNAL_MESSAGE = '本轮读过外部网页，管理类动作留到下一轮'


def is_read(action):
    return action in _READ_EXTRA or bool(_READ_NAME.match(action))


def tier(action):
    """任何动作名都有档位；目录里没有的新动作按名字规则归档，未知写入默认 grant。"""
    if type(action) is not str or not _NAME.fullmatch(action):
        return SEALED
    if action in SEALED_ACTIONS:
        return SEALED
    if action in GRANT_ACTIONS:
        return GRANT
    if action in FREE_WRITES or action in MODERATION:
        return FREE
    if _SEALED_NAME.search(action):
        return SEALED
    return FREE if is_read(action) else GRANT


def access(action):
    """旧工作台的展示值，与实际授权共用档位表。"""
    return {FREE: 'open', GRANT: 'gated', SEALED: 'reference'}[tier(action)]


def is_write(action):
    return tier(action) != SEALED and not is_read(action)


def describe(action):
    """给模型和工作台看的一句话说明，与 tier() 同源。"""
    level = tier(action)
    if action == 'set_group_ban':
        note = 'user_id 必填。当前群直接禁言，duration 为秒，省略或超长按群管理上限，0 可解除本群其他管理员设的禁言。受开关、权限、保护名单和限额约束。'
    elif action == 'delete_msg':
        note = 'message_id 必填。当前群直接撤回自己的消息或本会话已知消息。受群管理开关约束，撤回他人消息还要核对权限、保护名单和限额。'
    elif action == 'get_group_list':
        note = '普通用户仅返回已加入群的数量，主人可读取群列表。'
    elif action in qq_scope.MEDIA_READ_FIELDS:
        note = qq_scope.MEDIA_SOURCE_MESSAGE
    elif action in PRIVATE_READS:
        note = f'与本人私聊时直接可用；读别人的私聊内容需要{owner_info.name}授权一次。'
    elif FREE_WRITES.get(action) in ('own', 'account'):
        note = '本账号直接可用，不接受本机文件路径。'
    elif FREE_WRITES.get(action) == 'group':
        note = '当前群及群内成员可直接操作，指向其他群或从私聊操作需授权一次，不接受本机路径。'
    elif FREE_WRITES.get(action) == 'room':
        note = f'当前群直接可用，指向其他群需要{owner_info.name}授权一次。'
    elif action in FREE_WRITES:
        note = f'当前会话内直接可用；指向别的群或别的人需要{owner_info.name}授权一次。'
    elif level == FREE:
        note = '只读，可查询本账号所在的其他群和好友，返回结果会移除密钥类字段。'
    else:
        note = NOTES[level]
    return dict(tier=level, write=is_write(action), note=note)


def counts():
    result = dict(total=len(snow_catalog.ACTIONS), free=0, grant=0, sealed=0)
    for action in snow_catalog.ACTIONS:
        result[tier(action)] += 1
    return result


# ---------------------------------------------------------------- 会话上下文与范围

@dataclass(frozen=True)
class Context:
    kind: str = 'group'            # 'group' | 'private'
    room: str = ''                 # 当前群号（私聊为空）
    peer: str = ''                 # 当前互动者
    message: str = ''              # 触发本轮的消息号
    message_ids: object = frozenset()      # 当前会话里已知的近期消息号（任何支持 in 的容器）
    bot: str = ''
    owner: str = ''

    @property
    def scope(self):
        """授权账本里的范围键：群号，私聊统一为 'private'。"""
        return self.room if self.kind == 'group' and self.room else 'private'

    def knows(self, message_id):
        """这条消息是否属于当前会话的近期消息。"""
        mid = str(message_id)
        return bool(mid) and (mid == self.message or mid in self.message_ids)


def context(value):
    """接受 Context、字典或带同名属性的对象。"""
    if isinstance(value, Context):
        return value
    get = value.get if isinstance(value, dict) else lambda k, d=None: getattr(value, k, d)
    text = lambda k: '' if get(k) in (None, '') else str(get(k))
    room = text('room')
    kind = get('kind') or ('group' if room else 'private')
    if kind not in ('group', 'private'):
        raise ValueError('会话类型无效')
    ids = get('message_ids')
    if ids is None or isinstance(ids, (list, tuple, set, frozenset)):
        ids = frozenset(str(x) for x in ids or ())
    return Context(kind=kind, room=room if kind == 'group' else '', peer=text('peer'),
                   message=text('message'), message_ids=ids,
                   bot=text('bot'), owner=text('owner'))


_ALIASES = {'$group': 'room', '$actor': 'peer', '$message': 'message', '$self': 'bot', '$owner': 'owner'}
_USER_KEYS = ('user_id', 'target_id', 'target_uin', 'uin', 'peer_id', 'comment_uin', 'reply_uin')
_PRIVATE_SEND = ('send_private_msg', 'send_private_forward_msg', 'forward_friend_single_msg')
_ID_KEYS = ('group_id', 'message_id') + _USER_KEYS
_LIST_IDS = ('target_uins', 'user_ids', 'peer_ids', 'group_ids')


def _declared(action):
    shape = sdk_shapes.SHAPES.get(action)
    fields = shape[0] if shape else {}
    return {k.rstrip('?'): not k.endswith('?') for k in fields}


def _group_bound(action, declared):
    return ('group_id' in declared or FREE_WRITES.get(action) == 'group'
            or action in sdk_shapes.OPEN_PARAMS and '_group_' in action)


def resolve(action, params, ctx):
    """把代号换成真实编号，并用当前会话补齐没填的对象。不改调用方的字典。"""
    if type(params) is not dict or any(type(k) is not str for k in params):
        raise ValueError('params 须为对象')
    out = {}
    for key, value in params.items():
        if type(value) is str and value in _ALIASES:
            real = getattr(ctx, _ALIASES[value])
            if not real:
                raise ValueError('当前会话没有 ' + value)
            value = real
        if key in _LIST_IDS or action == 'set_group_kick_members' and key == 'user_id':
            if type(value) is not list or not value:
                raise ValueError(key + ' 须为非空编号列表')
            value = [qq_scope.number(item) for item in value]
        elif key in _ID_KEYS:
            value = qq_scope.number(value, signed=key == 'message_id')
        out[key] = value
    declared = _declared(action)
    in_group = ctx.kind == 'group' and bool(ctx.room)
    family = FREE_WRITES.get(action)
    has_user = any(k in out for k in _USER_KEYS + ('user_ids', 'peer_ids', 'target_uins'))
    has_group = 'group_id' in out or 'group_ids' in out
    if family == 'send':
        if not has_user and not has_group:
            if in_group and action not in _PRIVATE_SEND and out.get('message_type') != 'private':
                out['group_id'] = qq_scope.number(ctx.room)
            elif ctx.peer:
                out['user_id'] = qq_scope.number(ctx.peer)
        return out
    if in_group and not has_group and _group_bound(action, declared):
        out['group_id'] = qq_scope.number(ctx.room)
    if action == 'set_group_card' and 'user_id' not in out and ctx.bot:
        out['user_id'] = int(ctx.bot)
    if tier(action) != FREE or action in MODERATION:
        return out              # 管理类动作的对象必须明确写出，不替她猜
    if family == 'group' and declared.get('user_id') and 'user_id' not in out and out.keys() - declared.keys():
        raise ValueError('请明确填写 user_id。')  # A misspelled target must not become the asker.
    if 'user_id' not in out and not has_user and ctx.peer and (declared.get('user_id') or
                                                not in_group and 'user_id' in declared and family):
        out['user_id'] = int(ctx.peer)
    if family == 'person' and ctx.peer and not has_user:
        for key in ('uin', 'target_uin'):
            if key in declared and key not in out:
                out[key] = int(ctx.peer)
    if 'message_id' not in out and declared.get('message_id') and ctx.message:
        out['message_id'] = int(ctx.message)
    return out


def _nodes(value):
    """合并转发节点里按消息号引用的消息。"""
    if type(value) is list:
        for item in value:
            yield from _nodes(item)
    elif type(value) is dict:
        data = value.get('data')
        if value.get('type') == 'node' and type(data) is dict:
            if data.get('id') is not None:
                yield str(data['id'])
            yield from _nodes(data.get('content'))


_GROUP_ONLY = '只适用于当前群'


_SCOPED = ('account', 'interaction', 'group')


def _outside(family, params, ctx):
    """Public feeds, comments, replies and buttons can embed their own targets."""
    allowed = {ctx.bot} if family == 'account' else {ctx.bot, ctx.peer}
    groups, people = [], []

    def visit(value):
        if type(value) is list:
            for item in value:
                visit(item)
        elif type(value) is dict:
            for key, item in value.items():
                field = re.sub(r'([a-z])([A-Z])', r'\1_\2', key).lower()
                if field in ('group_id', 'group_code'):
                    groups.append(str(qq_scope.number(item)))
                elif field in _USER_KEYS or field in ('author_uin', 'owner_uin'):
                    people.append(str(qq_scope.number(item)))
                elif field in _LIST_IDS:
                    if type(item) is not list or not item:
                        raise ValueError('目标编号列表无效')
                    target = groups if field == 'group_ids' else people
                    target.extend(str(qq_scope.number(n)) for n in item)
                else:
                    visit(item)

    visit(params)
    return ([g for g in groups if g != ctx.room] +
            ['private:' + uid for uid in people if family != 'group' and uid not in allowed])


def _scope_issue(action, p, ctx, targets):
    """free 写入是否落在当前会话内。返回空串表示在范围内，否则是给人看的原因。"""
    family = FREE_WRITES.get(action)
    in_group = ctx.kind == 'group' and bool(ctx.room)
    group = p.get('group_id')
    users = [str(p[k]) for k in _USER_KEYS if p.get(k) is not None]
    if group is not None and not (in_group and str(group) == ctx.room):
        return '目标群不是当前会话'
    if family in _SCOPED:
        if family == 'group' and not (in_group and group is not None) and 'group_ids' not in p:
            if action == 'set_group_add_request' and ctx.kind == 'private':
                return '私聊处理入群申请需授权一次'
            return _GROUP_ONLY
        if targets:
            return '对象不在当前范围内'
    elif any(key in p for key in _LIST_IDS):
        return '多个目标须分别授权'
    if not family:
        return ''
    if p.get('message_id') is not None and not ctx.knows(p['message_id']):
        return '这条消息不在当前会话的近期消息里'
    if family in _SCOPED or family == 'own':
        return ''
    if family == 'send':
        if any(not ctx.knows(ref) for key in ('message', 'messages') for ref in _nodes(p.get(key))):
            return '转发的消息不属于当前会话'
        kind = p.get('message_type')
        if in_group:
            ok = group is not None and not users and kind in (None, 'group')
        else:
            ok = bool(users) and all(u == ctx.peer for u in users) and kind in (None, 'private')
        return '' if ok else '发送目标不是当前会话'
    if family == 'room':
        if action in ('send_ark_share', 'share_peer') and (p.get('phone_number') or any(u != ctx.peer for u in users)):
            return '名片对象不是当前互动者'
        return '' if in_group and group is not None else _GROUP_ONLY
    if family == 'self':
        return '' if group is not None and users == [ctx.bot] else '只能改自己在当前群的名片'
    if family == 'poke' and group is not None:
        return ''                       # 当前群里的任何成员
    if family == 'message':
        if action in ('set_essence_msg', 'delete_essence_msg') and not in_group:
            return _GROUP_ONLY
        return '' if all(u == ctx.peer for u in users) else '对象不是当前互动者'
    allowed = {ctx.peer} - {''}
    if action in ('send_like', 'friend_poke', 'set_input_status', 'send_poke') and ctx.owner:
        allowed.add(ctx.owner)
    return '' if users and all(u in allowed for u in users) else '对象不是当前互动者'


def _targets(action, p, ctx):
    """The destination of a grant. Group members are not private recipients."""
    family = FREE_WRITES.get(action)
    groups = [str(g) for g in p.get('group_ids', ())]
    if 'group_id' in p:
        groups.append(str(p['group_id']))
    group_action = (_group_bound(action, _declared(action)) or family in ('room', 'self', 'poke'))
    if not groups and (group_action and tier(action) == GRANT or action.startswith('send_group_')
                       or action == 'forward_group_single_msg' or p.get('message_type') == 'group'):
        raise ValueError('缺少目标群')
    if groups and (family == 'person' or action in _PRIVATE_SEND or action in
                   ('delete_friend', 'mark_private_msg_as_read') or p.get('message_type') == 'private'):
        raise ValueError('私聊对象不能混用群号')
    if family in _SCOPED:
        targets = _outside(family, p, ctx)
        if action == 'set_group_add_request' and ctx.kind == 'private' and not groups and not targets:
            return ['private']
        return targets
    if groups and group_action and family != 'send':
        return groups
    users = [p[k] for k in _USER_KEYS if k in p]
    for key in ('user_ids', 'peer_ids', 'target_uins'):
        users.extend(p.get(key, ()))
    return groups + ['private:' + str(u) for u in users]


def decide_call(action, params, ctx, grants, *, external_read=False, read_access=None):
    """返回 (判定, 细节)。

    ('run', {tier, route, params, scope})   route: direct | send | moderation
    ('needs_grant', {scope, kind, reason, params})
    ('sealed', 说明)   ('refused', 说明)   ('unavailable', 说明)
    """
    if type(action) is not str or not _NAME.fullmatch(action):
        return 'refused', '动作名无效'
    if action not in snow_catalog.ACTIONS:
        return 'unavailable', '当前目录没有这个动作'
    level = tier(action)
    if level == SEALED:
        return 'sealed', NOTES[SEALED]
    try:
        ctx = context(ctx)
        bound = qq_payload.normalize(action, resolve(action, {} if params is None else params, ctx))
        if is_read(action):
            access = read_access or qq_scope.ReadAccess(ctx)
            targets = access.required(action, bound, _group_bound(action, _declared(action)))
            targets += [str(g) for g in bound.get('group_ids', ())]
            targets = [t for t in targets if not access.allowed(t)]
        else:
            targets = _targets(action, bound, ctx)
    except (ValueError, TypeError, AttributeError) as exc:
        return 'refused', str(exc) or '参数或会话无效'
    reason = ''
    if level == FREE:
        if is_read(action):
            reason = '未核实目标会话的读取权限' if targets else ''
        else:
            reason = _scope_issue(action, bound, ctx, targets)
        if action in MODERATION:
            group = bound.get('group_id')
            if ctx.kind != 'group' or not ctx.room or group is not None and str(group) != ctx.room:
                return 'refused', '禁言、解禁和撤回只能在当前群操作。'
            return 'run', dict(tier=FREE, route='moderation', params=bound, scope=ctx.scope)
        if reason == _GROUP_ONLY:
            return 'refused', ('私聊里要写明 group_id，不知道就问对方群号' if ctx.kind == 'private'
                               else '这个动作只适用于群聊')
        if not reason:
            route = 'send' if FREE_WRITES.get(action) == 'send' else 'direct'
            return 'run', dict(tier=FREE, route=route, params=bound, scope=ctx.scope)
    # 以下按 grant 档处理：本来就是 grant，或 free 写入指向了当前会话之外。
    if external_read:
        return 'refused', EXTERNAL_MESSAGE
    scopes = targets or ['all' if level == FREE else ctx.scope]
    for scope in scopes:
        if grants and grants.allowed(action, scope):
            continue
        # Legacy private grants apply only to the actual chat partner.
        if (grants and ctx.kind == 'private' and ctx.peer and scope == 'private:' + ctx.peer
                and grants.allowed(action, 'private')):
            continue
        return 'needs_grant', dict(scope=scope, kind='cross_scope' if level == FREE else 'grant',
                                   reason=reason or NOTES[GRANT], params=bound)
    return 'run', dict(tier=GRANT, route='direct', params=bound, scope=scopes[0])


# ---------------------------------------------------------------- 响应清理

_SECRET_KEY = re.compile(
    r'cookie|token|p?s_?key|csrf|bkn|client_?key|rkey|passw|secret|credential|'
    r'session_?key|access_?key|authorization|ticket|decrypt', re.I)
# 这些动作里同名字段只是翻页游标，不是登录 cookie。
_CURSOR_FIELDS = {'fetch_emoji_like': {'cookie'}}
SIZE_CAP = 24_000


def strip_secrets(action, data, depth=0):
    """只去掉密钥、令牌、cookie 类字段；成员、昵称、消息正文原样保留。"""
    keep = _CURSOR_FIELDS.get(action, ())
    if depth > 24:
        return None
    if type(data) is dict:
        return {k: strip_secrets(action, v, depth + 1) for k, v in data.items()
                if not (type(k) is str and _SECRET_KEY.search(k) and k not in keep)}
    if type(data) is list:
        return [strip_secrets(action, v, depth + 1) for v in data]
    return data


def _size(data):
    return len(json.dumps(data, ensure_ascii=False, default=str).encode())


def _largest_list(data, name='结果'):
    """占用最大的、还能再截的列表：(字节数, 列表, 字段名)。"""
    best = (0, None, '')
    if type(data) is list:
        if len(data) > 1:
            best = (_size(data), data, name)
        children = [(name, v) for v in data]
    elif type(data) is dict:
        children = [(k if type(k) is str else name, v) for k, v in data.items()]
    else:
        return best
    for key, value in children:
        found = _largest_list(value, key)
        if found[0] > best[0]:
            best = found
    return best


def fit(data, cap=SIZE_CAP):
    """超过上限时把最大的列表逐次砍半，返回 (数据, 截断说明)。说明为空表示完整。"""
    if _size(data) <= cap:
        return data, ''
    data = json.loads(json.dumps(data, ensure_ascii=False, default=str))
    cut = {}                    # id(列表) -> [字段名, 原长度, 列表]
    while _size(data) > cap:
        _, items, name = _largest_list(data)
        if items is None:
            text = json.dumps(data, ensure_ascii=False)
            return text[:cap // 3], '结果过大，只保留了开头的文本片段'
        cut.setdefault(id(items), [name, len(items), items])
        del items[max(1, len(items) // 2):]
    parts = [f'{name} 保留前 {len(items)}/{total} 项' for name, total, items in cut.values()]
    return data, '结果过大已截断：' + '，'.join(parts) + '。可用分页或更小的 count 再取。'


# ---------------------------------------------------------------- 限频

# 数据而非写死：调用方可传同结构的字典覆盖。每项是 (次数, 秒)。
DEFAULT_LIMITS = {
    'social': dict(actions=('send_poke', 'group_poke', 'friend_poke', 'send_like',
                            'set_group_reaction', 'set_msg_emoji_like'),
                   per_target=(1, 60), per_room=(30, 3600), per_day=(300, 86400)),
    'send': dict(actions=tuple(a for a, f in FREE_WRITES.items() if f == 'send'),
                 per_room=(12, 600), per_day=(400, 86400)),
}


class RateLimiter:
    """进程内滑动窗口。admit() 通过时立即记一次，所以结果未知的写入也占额度。"""
    def __init__(self, limits=None, clock=time.time):
        self.limits = {**DEFAULT_LIMITS, **(limits or {})}
        self.clock = clock
        self.lock = threading.Lock()
        self.events = []        # (时间, 类别, 范围, 对象)

    def _class(self, action):
        return next((name for name, rule in self.limits.items() if action in rule.get('actions', ())), '')

    def admit(self, action, scope, target=''):
        """返回 (是否放行, 还要等多少秒)。不在任何类别里的动作不限频。"""
        name = self._class(action)
        if not name:
            return True, 0
        rule = self.limits[name]
        now = self.clock()
        with self.lock:
            self.events = [e for e in self.events if now - e[0] < 86400]
            mine = [e for e in self.events if e[1] == name]
            checks = (('per_target', [e for e in mine if e[2] == scope and e[3] == target] if target else None),
                      ('per_room', [e for e in mine if e[2] == scope]),
                      ('per_day', mine))
            for key, rows in checks:
                if rows is None or key not in rule:
                    continue
                count, window = rule[key]
                recent = [e[0] for e in rows if now - e[0] < window]
                if len(recent) >= count:
                    return False, max(1, int(recent[-count] + window - now + .999))
            self.events.append((now, name, scope, target))
            return True, 0

    def forget(self, action, scope, target=''):
        """Nothing left the process, so give the latest matching use back."""
        name = self._class(action)
        with self.lock:
            for i in range(len(self.events)-1, -1, -1):
                if self.events[i][1:] == (name, scope, target):
                    del self.events[i]
                    return


# ---------------------------------------------------------------- 授权账本

PENDING_CAP = 200
DENY_COOLDOWN = 86400      # 机主拒绝后，同一项一天内不再挂待办


class Grants:
    """「动作 × 范围」的长期授权。范围是 'all'、群号或 'private'。JSON 文件，原子写入，权限 0600。

    path 为 None 时只存在内存里（测试或没有数据目录时）。
    """
    def __init__(self, path=None, clock=time.time):
        self.path = None if path is None else os.fspath(path)
        self.clock = clock
        self.lock = threading.RLock()
        self.grants = {}       # (action, scope) -> 授权时间
        self.waiting = []      # 待办，按提出顺序
        self.denied = {}       # (action, scope) -> 拒绝时间
        self._load()

    # -- 存取
    def _load(self):
        if not self.path or not os.path.exists(self.path):
            return
        try:
            with open(self.path, encoding='utf-8') as handle:
                doc = json.load(handle)
            for row in doc.get('grants', []):
                if self._valid(row.get('action'), row.get('scope')):
                    self.grants[row['action'], row['scope']] = int(row.get('at', 0))
            for row in doc.get('pending', [])[:PENDING_CAP]:
                if self._valid(row.get('action'), row.get('scope')) and type(row.get('id')) is str:
                    # Only explicit cross-scope requests can still need approval for a free action.
                    if doc.get('version', 1) == 1 and tier(row['action']) == FREE and row['scope'] != 'all':
                        continue
                    self.waiting.append(dict(id=row['id'], action=row['action'], scope=row['scope'],
                                             reason=str(row.get('reason', ''))[:200],
                                             sample=row.get('sample') if type(row.get('sample')) is dict else {},
                                             at=int(row.get('at', 0)), asked=int(row.get('asked', 1))))
            for row in doc.get('denied', []):
                if self._valid(row.get('action'), row.get('scope')):
                    self.denied[row['action'], row['scope']] = int(row.get('at', 0))
        except (OSError, ValueError, TypeError, AttributeError):
            # 账本读不出来时按「没有任何授权」处理，不猜。
            self.grants, self.waiting, self.denied = {}, [], {}

    @staticmethod
    def _valid(action, scope):
        return (type(action) is str and type(scope) is str and tier(action) != SEALED
                and bool(re.fullmatch(r'all|private|(?:private:)?[0-9]{1,20}', scope)))

    def _save(self):
        if not self.path:
            return
        doc = dict(version=2,
                   grants=[dict(action=a, scope=s, at=at) for (a, s), at in self.grants.items()],
                   pending=self.waiting,
                   denied=[dict(action=a, scope=s, at=at) for (a, s), at in self.denied.items()])
        atomic_write(native, self.path, json.dumps(doc, ensure_ascii=False, indent=1).encode('utf-8'))

    # -- 查询
    def allowed(self, action, scope):
        if tier(action) == SEALED or action not in snow_catalog.ACTIONS:
            return False
        with self.lock:
            return (action, 'all') in self.grants or (action, str(scope)) in self.grants

    def request_state(self, action, scope):
        """Explain an empty request result using the same ledger and cooldown."""
        with self.lock:
            if self.allowed(action, scope):
                return 'approved'
            if int(self.clock()) - self.denied.get((action, str(scope)), -DENY_COOLDOWN) < DENY_COOLDOWN:
                return 'denied'
            return 'full' if len(self.waiting) >= PENDING_CAP else 'denied'

    def pending(self):
        with self.lock:
            # Keep dormant entries on disk, but never offer an unavailable action for approval.
            return [dict(row, sample=dict(row['sample'])) for row in self.waiting
                    if row['action'] in snow_catalog.ACTIONS]

    def list(self):
        with self.lock:
            return [dict(action=a, scope=s, at=at) for (a, s), at in sorted(self.grants.items())]

    # -- 变更
    def request(self, action, scope, reason='', sample_params=None):
        """挂一条待办并返回它的 id。同一「动作 × 范围」只有一条，不过期。

        已授权、机主刚拒绝过、或待办已满时返回空串。sealed 动作直接报错。
        """
        scope = str(scope)
        if tier(action) == SEALED:
            raise ValueError('sealed 动作不能申请授权')
        if not self._valid(action, scope) or action not in snow_catalog.ACTIONS:
            raise ValueError('动作或范围无效')
        with self.lock:
            if self.allowed(action, scope):
                return ''
            for row in self.waiting:
                if (row['action'], row['scope']) == (action, scope):
                    row['asked'] += 1
                    try:
                        self._save()
                    except OSError:
                        pass    # Already on disk; only the count is behind.
                    return row['id']
            now = int(self.clock())
            if now - self.denied.get((action, scope), -DENY_COOLDOWN) < DENY_COOLDOWN:
                return ''
            if len(self.waiting) >= PENDING_CAP:
                return ''
            sample = json.loads(json.dumps(sample_params or {}, ensure_ascii=False, default=str))
            if _size(sample) > 800:
                sample = {'说明': '参数较长，未保存样例'}
            row = dict(id=secrets.token_hex(12), action=action, scope=scope, reason=str(reason)[:200],
                       sample=sample, at=now, asked=1)
            self.waiting.append(row)
            try:
                self._save()
            except BaseException:
                self.waiting.remove(row)
                raise
            return row['id']

    def decide(self, request_id, allow, scope=None):
        """机主的决定。scope 可把授权放宽为 'all'。返回是否处理了这条待办。"""
        if type(request_id) is not str or type(allow) is not bool:
            return False
        with self.lock:
            row = next((r for r in self.waiting if r['id'] == request_id), None)
            if not row or row['action'] not in snow_catalog.ACTIONS:
                return False
            target = row['scope'] if scope is None else str(scope)
            if not self._valid(row['action'], target):
                return False
            before = dict(self.grants), list(self.waiting), dict(self.denied)
            now = int(self.clock())
            self.waiting.remove(row)
            if allow:
                self.grants[row['action'], target] = now
                self.denied.pop((row['action'], row['scope']), None)
                if target == 'all':
                    self.waiting = [r for r in self.waiting if r['action'] != row['action']]
            else:
                self.denied[row['action'], row['scope']] = now
            try:
                self._save()
            except BaseException:
                self.grants, self.waiting, self.denied = before
                raise
            return True

    def revoke(self, action, scope):
        with self.lock:
            at = self.grants.pop((action, str(scope)), None)
            if at is None:
                return False
            try:
                self._save()
            except BaseException:
                self.grants[action, str(scope)] = at
                raise
            return True
