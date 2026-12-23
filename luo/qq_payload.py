"""Validate the same CQ segments that will be sent, including forwarded nodes."""
import base64
from ipaddress import ip_address
import re
from urllib.parse import unquote, urlsplit

from .public_reader import _public_ip


_MEDIA = re.compile(r'(?:^|_)(?:file|files|file_id|url|src|uri|path|cover|thumb|thumbnail|'
                    r'image|images|img|imgs|video|record|voice|audio|pic|pics|picture|pictures|avatar|portrait|poster|media|base64)'
                    r'(?:_?(?:url|src|uri|path|file))?$', re.I)
_OPAQUE = re.compile(r'[A-Za-z0-9_-]+(?:\.image)?|[a-f0-9]{16,64}\.(?:amr|silk|mp4|jpg|png|gif|webp)', re.I)
_DATA = re.compile(r'(?:base64://|data:[\w.+-]+/[\w.+-]+;base64,)(.+)', re.I)
_INVALID = '不接受本机路径，改用 http(s) 链接、base64:// 或 QQ 返回的文件标识'
# Names that home routers and this computer answer, and public services that turn a name into any address.
_LOCAL_NAME = re.compile(r'(?:^|\.)(?:localhost|localdomain|local|lan|home|home\.arpa|internal|intranet|corp|private|'
                         r'localtest\.me|lvh\.me|(?:nip|sslip|xip)\.io)$')
_LOCAL_LINK = '不接受指向本机或局域网的链接，改用公网 http(s) 链接'
_GROUP_FILES = {'move_group_file', 'rename_group_file', 'trans_group_file', 'get_group_file_url', 'delete_group_file'}
_GROUP_FILE_ID = re.compile(r'/[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}', re.I)


def _public_host(host):
    """The QQ program opens the link itself, from inside the owner's computer and home network."""
    host = unquote(host)
    try:
        return _public_ip(ip_address(host))
    except ValueError:
        pass
    # Receivers also read full-width letters and other dots, so judge the plain form of the name.
    try:
        host = host.encode('idna').decode('ascii').lower().rstrip('.')
    except UnicodeError:
        return False
    # 127.1, 0x7f000001 and 2130706433 are addresses too. Public links have no reason to use them.
    return (re.fullmatch(r'[a-z0-9_-]+(?:\.[a-z0-9_-]+)+', host) is not None
            and not re.search(r'(?:^|\.)(?:[0-9]+|0x[0-9a-f]*)$', host) and not _LOCAL_NAME.search(host))


def _media(value, key):
    if type(value) is int and value > 0:
        return
    if type(value) is not str or not value or value != value.strip():
        raise ValueError(_INVALID)
    if re.match(r'https?://', value, re.I):
        host = None if re.search(r'[\s\\\x00-\x1f]', value) else urlsplit(value).hostname
        if host:
            if _public_host(host):
                return
            raise ValueError(_LOCAL_LINK)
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
                if (depth == 0 and name == 'file_id' and action in _GROUP_FILES
                        and type(item) is str and _GROUP_FILE_ID.fullmatch(item)):
                    result[name] = item
                    continue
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
