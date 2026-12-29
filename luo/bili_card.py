"""Full mini-app share request for one Bilibili Ark.

SnowLuma's get_mini_app_ark sends six body fields only. This sends the whole request through
send_packet, locked to one command. Field table and NapCat's values:
https://github.com/NapNeko/NapCatQQ/blob/98d781d19815d1625b24d717ce280ecf0a4f6d0c/packages/napcat-core/packet/transformer/action/GetMiniAppAdaptShareInfo.ts
https://github.com/NapNeko/NapCatQQ/blob/98d781d19815d1625b24d717ce280ecf0a4f6d0c/packages/napcat-core/packet/utils/helper/miniAppHelper.ts
"""
import json
import re
import time
import threading
from urllib.parse import urlsplit, urlunsplit

CMD='LightAppSvc.mini_app_share.AdaptShareInfo'
SDK='V1_PC_MINISDK_99.99.99_1_APP_A'
APPID='1109937557'
ICON='https://miniapp.gtimg.cn/public/appicon/51f90239b78a2e4994c11215f4c4ba15_200.jpg'
VARIANTS={
    'napcat':{'scene':1,'ver_type':3,'version_id':'cfc5f7b05b44b5956502edaecf9d2240'},
    # What real member cards carry (scene 1036), without pinning a version that may go stale.
    'release':{'scene':1036,'ver_type':3,'version_id':''},
}


def _varint(value):
    if value<0:raise ValueError('invalid_ark')
    out=bytearray()
    while value>127:
        out.append(value&127|128);value>>=7
    out.append(value)
    return bytes(out)


def _int(field,value):return _varint(field<<3)+_varint(value)
def _bytes(field,value):return _varint(field<<3|2)+_varint(len(value))+value
def _str(field,value):return _bytes(field,value.encode())


def encode_request(params,variant,now_ms):
    v=VARIANTS[variant]
    body=b''.join((
        _bytes(1,_bytes(2,b'')),_str(2,APPID),_str(3,params['title']),_str(4,params['desc']),
        _int(5,now_ms),_int(6,v['scene']),_int(7,1),_int(8,0),_str(9,params['picUrl']),_str(10,''),
        _str(11,params['jumpUrl']),_str(12,ICON),_int(13,v['ver_type']),_int(14,0),_str(15,v['version_id']),
        _int(16,0),_str(17,params['webUrl']),_bytes(18,b''),_bytes(19,_str(1,'')+_str(2,'')),_str(20,'')))
    return _str(2,SDK)+_bytes(4,body)


def mini_page(url):
    """The mini program opens its own page path; a web URL opens blank or errors. Owner-confirmed form, 11-07."""
    match=re.fullmatch(r'https://www\.bilibili\.com/video/(BV[A-Za-z0-9]{10})',str(url))
    if not match:raise ValueError('invalid_card_link')
    return f'pages/video/video?avid=&bvid={match.group(1)}&share_source=qq_ugc'


def packet_params(params,variant,now_ms=None):
    if variant not in VARIANTS:raise ValueError('invalid_ark')
    now_ms=int(time.time()*1000) if now_ms is None else now_ms
    return {'cmd':CMD,'data':encode_request(params,variant,now_ms).hex(),'rsp':True}


def _fields(data):
    offset=0;out=[]
    def varint():
        nonlocal offset
        value=shift=0
        while True:
            byte=data[offset];offset+=1
            value|=(byte&127)<<shift;shift+=7
            if not byte&128:return value
            if shift>63:raise ValueError('invalid_ark')
    try:
        while offset<len(data):
            tag=varint();kind=tag&7
            if not tag>>3:raise ValueError('invalid_ark')
            if kind==0:value=varint()
            elif kind==2:
                size=varint();value=data[offset:offset+size]
                if len(value)!=size:raise ValueError('invalid_ark')
                offset+=size
            else:raise ValueError('invalid_ark')
            out.append((tag>>3,kind,value))
    except IndexError:raise ValueError('invalid_ark') from None
    return out


def decode_response(data):
    content=None
    for field,kind,value in _fields(data):
        if field==2 and kind==0 and value:raise ValueError('ark_action_failed')
        if field==4 and kind==2:content=value
    for field,kind,value in _fields(content or b''):
        if field==2 and kind==2:
            try:return value.decode()
            except UnicodeDecodeError:raise ValueError('invalid_ark') from None
    raise ValueError('invalid_ark')


def to_ark(text):
    try:raw=json.loads(text)
    except ValueError:raise ValueError('invalid_ark') from None
    meta=raw.get('metaData') if isinstance(raw,dict) else None
    detail=meta.get('detail_1') if isinstance(meta,dict) else None
    if not isinstance(detail,dict) or str(detail.get('appid'))!=APPID:raise ValueError('invalid_ark')
    if raw.get('appName')!='com.tencent.miniapp_01' or not isinstance(raw.get('appView'),str) or not raw['appView']:
        raise ValueError('invalid_ark')
    return {'ver':raw.get('ver'),'prompt':raw.get('prompt'),'config':raw.get('config'),'app':raw.get('appName'),
            'view':raw.get('appView'),'meta':meta,'miniappShareOrigin':3,'miniappOpenRefer':'10002'}


def packet_ark(response):
    value=response
    for _ in range(5):
        if not isinstance(value,dict):break
        if value.get('success') is False or value.get('status') in ('failed','error') or value.get('retcode',0) not in (0,'0',None):
            raise ValueError('ark_action_failed')
        value=value.get('data')
    if not isinstance(value,str) or not value or len(value)>512*1024:raise ValueError('invalid_ark')
    try:raw=bytes.fromhex(value)
    except ValueError:raise ValueError('invalid_ark') from None
    return to_ark(decode_response(raw))


def cover(value):
    if not isinstance(value,str):return ''
    if value.startswith('//'):value='https:'+value
    if value.startswith('http://'):value='https://'+value[7:]
    try:
        p=urlsplit(value)
        valid=p.scheme=='https' and not p.username and not p.password and p.port in (None,443)
    except ValueError:return ''
    if not valid or not (p.hostname=='hdslb.com' or (p.hostname or '').endswith('.hdslb.com')):
        return ''
    return urlunsplit((p.scheme,p.netloc,p.path,'',''))


_VIDEO = 'https://www.bilibili.com/video/'
_SHORT = 'https://b23.tv/'
_TIMEOUT = 5.0
# Consume whole URLs so an embedded BV in some other site's path cannot match.
_LINK = re.compile(
    r'(?:https?://|(?<![a-zA-Z0-9_./@-])(?:b23\.tv/|(?:www\.|m\.)?bilibili\.com/video/))'
    r'[a-zA-Z0-9./_~%?&=+#:@-]+'
    r'|(?<![a-zA-Z0-9_./?&=#%:@-])BV[A-Za-z0-9]{10}(?![a-zA-Z0-9_/])')


def video_link(text):
    """Return one video occurrence and its original span. No URL resolution."""
    from .public_browse import _canonical
    found = None
    for match in _LINK.finditer(text):
        raw = match.group().rstrip('.,!;:)')
        url = _VIDEO + raw if raw.startswith('BV') else _canonical(
            raw.replace('http://', 'https://', 1) if '://' in raw else 'https://' + raw)
        if not url.startswith((_VIDEO, _SHORT)):
            continue
        if found:
            return None
        found = url, match.start(), match.start() + len(raw)
    return found


def known_items(app, session=None, items=()):
    video = getattr(session, 'bili_video', None)
    if video:
        yield video
    yield from items
    feed = getattr(app, 'browse', None)
    if feed and hasattr(feed, 'status'):
        yield from feed.status()['items']


def card_params(url, items):
    for item in items:
        if not item or url not in (item.get('url'), item.get('short_url')):
            continue
        web = item.get('url', '')
        if not web.startswith(_VIDEO):
            continue
        title = item.get('title')
        desc = item.get('summary') or item.get('desc') or item.get('description')
        pic = cover(item.get('cover') or item.get('pic'))
        if pic and all(isinstance(x, str) and x.strip() for x in (title, desc)):
            return dict(title=title.strip()[:300], desc=desc.strip()[:100], picUrl=pic,
                        jumpUrl=mini_page(web), webUrl=web)
    return None


class CardSegment(dict):
    """Host marker. Plain JSON supplied by a caller cannot enter the reply sender."""
    def __init__(self, ark):
        payload = json.dumps(ark, ensure_ascii=False, allow_nan=False, separators=(',', ':'))
        if len(payload.encode()) > 256 * 1024:
            raise ValueError('invalid_ark')
        super().__init__(type='json', data=dict(data=payload))


def _build(wire, room, peer, guard, params):
    # Both variants share a single deadline. This worker can request metadata
    # only. A late result can never send a message or trigger the next variant.
    end = time.monotonic() + _TIMEOUT
    result = []

    def valid():
        return time.monotonic() < end and guard()

    def build():
        reason = 'adapter_error'
        for variant in ('release', 'napcat'):
            try:
                if not valid():
                    break
                request = packet_params(params, variant)
                reply = wire._admin_call('send_packet', room, request, valid, extension=True,
                                         private_peer=peer if room is None else '')
                ark = packet_ark(reply)
                result.append((CardSegment(ark), ''))
                return
            except TimeoutError:
                reason = 'timeout'
                break
            except ValueError as exc:
                reason = str(exc) if str(exc) in ('invalid_ark', 'ark_action_failed') else 'adapter_error'
            except Exception:
                reason = 'adapter_error'
        result.append((None, reason))

    worker = threading.Thread(target=build, name='bili-card', daemon=True)
    worker.start()
    worker.join(max(0, end - time.monotonic()))
    return result[0] if result and time.monotonic() < end else (None, 'timeout')


_LINKED = r'://|www\.|b23\.tv/|bilibili\.com/|BV[a-z0-9]{10}'


def deliver(app, wire, original, guard, send, *, room=None, peer='', session=None, items=()):
    """Return status, final receipt, first receipt (for native quotes), and a log note.
    The original draft stays intact until a complete, validated card exists.
    """
    from .onebot import _mid
    from . import link_card
    label = 'bili_card: '

    def plain(reason=''):
        status, mid = send(original, True)
        return status, mid, mid, label + 'fallback:' + reason if reason else ''

    if not getattr(app, 'controls', {}).get('bili_card', True):
        return plain()
    said = [] if room is None else [s['data']['text'] for s in original if s['type'] == 'text']
    text = original if room is None else next((s for s in said if re.search(_LINKED, s, re.I)), said[0] if said else '')
    link = video_link(text)
    web = not link
    if web:
        link = link_card.page_link(text)
        if not link:
            return plain()
        label = 'link_card: '
        if link_card.blocked(app):
            return plain('app_refused')
        if not callable(getattr(wire,'_admin_call',None)):
            return plain('unsupported')
    elif re.search(r'://|www\.', text[:link[1]]+text[link[2]:], re.I):
        return plain()
    url, start, stop = link
    try:
        known = known_items(app, session, items)
        if web:
            segment, reason = link_card.prepare(url, known, session, guard, _TIMEOUT)
        else:
            params = card_params(url, known)
            segment, reason = _build(wire, room, peer, guard, params) if params else (None, 'missing_metadata')
    except Exception:
        segment, reason = None, 'adapter_error'
    if not guard():
        return 'failed', '', '', label + 'fallback:revoked'
    if not segment:
        return plain(reason)
    words = (text[:start] + text[stop:]).strip()
    quote = original[:1] if room and original[0]['type']=='reply' else []
    first = ''
    calling = room is not None and any(s['type']=='at' for s in original)
    if words or calling:
        prefix = words if room is None else [*quote, dict(type='text', data=dict(text=words))]
        if calling:  # Whoever she calls belongs with the words, in the same order.
            rest = dict(type='text', data=dict(text=' '+words))
            prefix = [part for s in original if s['type'] in ('reply','at','text')
                      for part in ([s] if s['type']!='text' or s['data']['text'] is not text else [rest] if words else [])]
        status, first = send(prefix, True)
        if status != 'sent' or not _mid(first):
            note = 'unconfirmed' if web and status != 'failed' else 'fallback:prefix_unconfirmed'
            return status, first, first, label + note
        if not guard():
            return 'unknown', '', first, label + 'fallback:revoked'
    card = segment if web else ([segment] if first else [*quote, segment])
    status, mid = send(card, not first)
    if web and status == 'sent' and not _mid(mid):
        return ('sent' if first else 'unknown'), first, first, label + 'unconfirmed'
    if status == 'failed' and not mid and guard():
        # Only a definite rejection permits a text fallback. Do not repeat the prefix.
        why = getattr(wire, 'card_refusal', '') if web else ''
        failed = 'send_failed' + (':' + why if why else '')
        if not first:
            return plain(failed)
        raw = text[start:stop]
        status, mid = send(raw if room is None else [dict(type='text', data=dict(text=raw))], False)
        note = 'fallback:' + failed
    else:
        note = 'sent' if status == 'sent' and _mid(mid) else ('unconfirmed' if web else 'fallback:unconfirmed')
    if first and status != 'sent':
        status, mid = 'unknown', ''
    return status, mid, first or mid, label + note
