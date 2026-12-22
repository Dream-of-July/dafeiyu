"""Validate the same CQ segments that will be sent, including forwarded nodes."""
import base64
import re
from urllib.parse import urlsplit


_MEDIA = re.compile(r'(?:^|_)(?:file|files|file_id|url|src|uri|path|cover|thumb|thumbnail|'
                    r'image|images|video|record|voice|audio|pic|picture|avatar|poster|media|base64)'
                    r'(?:_?(?:url|src|uri|path|file))?$', re.I)
_OPAQUE = re.compile(r'[A-Za-z0-9_-]+(?:\.image)?|[a-f0-9]{16,64}\.(?:amr|silk|mp4|jpg|png|gif|webp)', re.I)
_DATA = re.compile(r'(?:base64://|data:[\w.+-]+/[\w.+-]+;base64,)(.+)', re.I)
_INVALID = '不接受本机路径，改用 http(s) 链接、base64:// 或 QQ 返回的文件标识'


def _media(value, key):
    if type(value) is int and value > 0:
        return
    if type(value) is not str or not value or value != value.strip():
        raise ValueError(_INVALID)
    if re.match(r'https?://', value, re.I):
        if not re.search(r'[\s\\\x00-\x1f]', value) and urlsplit(value).hostname:
            return
    # An opaque id has no path separators, drive/scheme prefix or escape syntax.
    # In particular '%' and '&' cannot start a decoding chain on the receiver.
    elif _OPAQUE.fullmatch(value):
        return
    else:
        data = _DATA.fullmatch(value)
        if data or key == 'base64':
            try:
                base64.b64decode(data[1] if data else value, validate=True)
                return
            except ValueError:
                pass
    raise ValueError(_INVALID)


def normalize(action, params):
    escape = params.get('auto_escape', False)
    if type(escape) is not bool:
        raise ValueError('auto_escape 须为布尔值')

    def visit(value, key='', depth=0, media=False):
        if depth > 32:
            raise ValueError('消息嵌套过深')
        if type(value) is list:
            return [visit(item, key, depth+1, media) for item in value]
        if type(value) is dict:
            kind = value.get('type')
            result = {}
            for name, item in value.items():
                if type(name) is not str:
                    raise ValueError('消息字段无效')
                field = re.sub(r'([a-z])([A-Z])', r'\1_\2', name.strip()).lower()
                source = bool(_MEDIA.search(field)) or (field == 'data' and (media or kind in
                    ('image', 'video', 'record', 'audio', 'file', 'voice', 'short_video')))
                result[name] = visit(item, field, depth+1, source)
            return result
        if media:
            _media(value, key)
        elif type(value) is str and key in ('message', 'messages', 'content') and '[CQ:' in value:
            if key == 'message' and depth == 1 and escape and action in ('send_msg', 'send_group_msg', 'send_private_msg'):
                return value
            from . import qq
            segments = list(qq._cq(value))
            if any(s['type'] in ('malformed', 'overflow') for s in segments):
                raise ValueError('消息段无效')
            return visit(segments, depth=depth+1)
        return value

    return visit(params)
