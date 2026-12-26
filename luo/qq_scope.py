"""Resolve QQ read provenance on the host. Never infer a message's room from input params."""
from contextlib import closing
import re
import sqlite3

from . import storage


MESSAGE_READS = frozenset({
    'get_msg', 'get_forward_msg', 'fetch_emoji_like', 'get_emoji_likes',
    'get_msg_emoji_likes', 'fetch_ptt_text', 'get_ptt_text', 'get_record_text',
})
CACHE_READS = frozenset({'get_file', 'get_image', 'get_record'})
# These endpoints have no group filter. Adding group_id cannot constrain their replies.
MIXED_READS = frozenset({'get_group_ignore_add_request', 'get_group_ignored_notifies',
                         'get_recent_contact', 'get_collection_list'})
PRIVATE_READS = frozenset({'get_friend_msg_history', 'get_private_file_url'})


MEDIA_READ_FIELDS = {'get_image': 'file', 'get_record': 'file', 'get_forward_msg': 'id'}
_MEDIA_ACTIONS = {'image': 'get_image', 'record': 'get_record', 'forward': 'get_forward_msg'}
MEDIA_SOURCE_MESSAGE = '请先读到含有这个文件标识或转发编号的消息，核实来源后再读取。'


def media_refs(body):
    """Only segment identifiers from a host-read message, never from model parameters."""
    if type(body) is dict:
        body = body.get('message', body.get('raw_message'))
    if type(body) is str:
        from . import qq
        body = list(qq._cq(body))
    refs = set()
    for segment in body if type(body) is list else ():
        if (type(segment) is not dict or type(segment.get('data')) is not dict
                or type(segment.get('type')) is not str):
            continue
        action = _MEDIA_ACTIONS.get(segment.get('type'))
        if action:
            data = segment['data']
            fields = ('id',) if action == 'get_forward_msg' else ('file', 'file_id')
            for field in fields:
                value = data.get(field)
                if type(value) in (int, str) and str(value).strip():
                    refs.add((action, str(value)))
    return refs


def media_bound(action, params, refs):
    field = MEDIA_READ_FIELDS.get(action)
    if not field or (action, str(params.get(field, ''))) not in refs:
        return False
    from . import sdk_shapes
    declared = sdk_shapes.SHAPES.get(action, ({}, {}))[0]
    # An additional unrecognized target cannot inherit this file's provenance.
    return params.keys() <= {key.rstrip('?') for key in declared}


def number(value, signed=False):
    if type(value) not in (str, int):
        raise ValueError('编号无效')
    raw = str(value).strip()
    if not re.fullmatch(r'-?[0-9]{1,20}' if signed else r'[0-9]{1,20}', raw) or not signed and not int(raw):
        raise ValueError('编号无效')
    return int(raw)


def _source(row, bot):
    if type(row) is not dict:
        return ''
    group = row.get('group_id', row.get('group_code'))
    if group not in (None, '', 0, '0'):
        if row.get('message_type') == 'private':
            raise ValueError('消息归属冲突')
        return str(number(group))
    if row.get('message_type') == 'private':
        uid = row.get('peer_id') or row.get('user_id')
        if str(uid) == bot:
            uid = row.get('target_id')
        return 'private:' + str(number(uid))
    return ''


def _reply_scopes(value, bot, depth=0):
    # Embedded identifiers can restrict a reply, never prove the outer message's source.
    if depth > 32:
        raise ValueError('消息嵌套过深')
    if type(value) is dict:
        source = _source(value, bot)
        if source:
            yield source
        value = value.values()
    elif type(value) is not list:
        return
    for child in value:
        yield from _reply_scopes(child, bot, depth+1)


def _has_source(action, reply, bot):
    if _source(reply, bot):
        return True
    if action == 'get_forward_msg':
        items = reply.get('messages') if type(reply) is dict else reply
        return type(items) is list and items and all(_source(item, bot) for item in items)
    return False


class ReadAccess:
    def __init__(self, ctx, app=None, guard=None):
        self.ctx, self.app, self.guard = ctx, app, guard
        self.checked = set()
        self.local = set()
        self.message_id = None
        owner = getattr(app, 'july', '') if app is not None else ctx.owner
        self.owner = bool(owner and ctx.peer and ctx.peer == str(owner))

    def _local(self, mid):
        known = set()
        if self.ctx.knows(mid):
            if self.ctx.room:
                known.add(self.ctx.room)
            elif self.ctx.kind == 'private' and self.ctx.peer:
                known.add('private:' + self.ctx.peer)
        history = getattr(self.app, 'timeline', None)
        if type(getattr(history, 'rows', None)) is dict:
            from . import timeline
            with history.lock:
                for room in getattr(self.app, 'rooms', ()):
                    if timeline.key(timeline.channel(room, None), mid) in history.rows:
                        known.add(room)
        path = getattr(self.app, 'path', None)
        if path:
            try:
                with closing(storage.connect(path.as_uri()+'?mode=ro', uri=True, timeout=1)) as db:
                    if db.execute('SELECT bot FROM owner WHERE id=1').fetchone() == (self.app.bot,):
                        known.update(str(number(r)) for r, in db.execute('SELECT room FROM lines WHERE mid=?', (mid,)))
            except (AttributeError, OSError, sqlite3.Error):
                return set()
        return known

    def required(self, action, params, group_bound):
        if action in MIXED_READS:
            return [] if self.owner else ['all']
        if action in PRIVATE_READS:
            peers = {params[k] for k in ('user_id','peer_id','target_id','target_uin','uin') if k in params}
            if len(peers) != 1 or any(k in params for k in ('group_id','group_ids','peer_ids','user_ids','target_uins')):
                raise ValueError('须指定唯一私聊对象')
            params.setdefault('user_id', peers.pop())
            return ['private:' + str(params['user_id'])]
        if action in MESSAGE_READS:
            if 'id' in params:
                if (action != 'get_forward_msg' or 'message_id' in params
                        or type(params['id']) not in (int, str) or not str(params['id']).strip()):
                    raise ValueError('转发编号无效')
                if media_bound(action, params, getattr(self.ctx.message_ids, 'media', ())):
                    self.local = {self.ctx.room or 'private:' + self.ctx.peer}
            elif 'message_id' in params:
                self.message_id = params['message_id']
                self.local = self._local(str(self.message_id))
            else:
                raise ValueError('缺少消息编号')
            if not self.local and self.app is None:
                raise ValueError('无法核实消息来源')
            return sorted(self.local)
        if action in CACHE_READS:
            if media_bound(action, params, getattr(self.ctx.message_ids, 'media', ())):
                self.local = {self.ctx.room or 'private:' + self.ctx.peer}
                return sorted(self.local)
            return []  # an unbound file id must be verified from the reply
        if group_bound and 'group_id' not in params:
            raise ValueError('缺少目标群')
        return [str(params['group_id'])] if 'group_id' in params else []

    def allowed(self, scope):
        if scope == 'all':
            return False
        if scope.startswith('private:'):
            return self.ctx.kind == 'private' and scope == 'private:' + self.ctx.peer
        if self.owner or scope == self.ctx.room or scope in self.checked:
            return True
        if (self.app and self.ctx.peer and scope in getattr(self.app, 'rooms', ())
                and callable(getattr(self.app, 'live_allowed', None))):
            from . import research
            if research.scope_ok(self.app, scope, self.ctx.peer, self.guard):
                self.checked.add(scope)
                return True
        return False

    def check_reply(self, action, reply, grants):
        if action == 'get_group_list':
            if self.owner:
                return reply, ''
            if type(reply) is not list:
                raise ValueError('群列表格式无效')
            return {'count': len(reply)}, ''
        if action in MIXED_READS:
            return reply, ''  # already checked owner or account-wide grant
        if (action == 'get_msg' and type(reply) is dict and 'message_id' in reply
                and number(reply['message_id'], signed=True) != self.message_id):
            raise ValueError('返回的消息编号不符')
        if action in MESSAGE_READS | CACHE_READS and not self.local and not _has_source(action, reply, self.ctx.bot):
            raise ValueError('无法核实消息来源')
        for scope in sorted(set(_reply_scopes(reply, self.ctx.bot))):
            if not self.allowed(scope) and not grants.allowed(action, scope):
                return None, scope
        return reply, ''
