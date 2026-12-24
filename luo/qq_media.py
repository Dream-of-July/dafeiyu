"""Resolve ephemeral SnowLuma image references only in the QQ worker."""
from collections import Counter
import http.client
import logging
import re
import socket
import threading
import time
from urllib.parse import urlsplit

from platforms import native
from . import preview_image, qq

# Cross-border links are slow and large screenshots take long to stream: give each
# attempt real room, retry transient failures with backoff, and stay inside a total
# budget (callers may pass a tighter deadline). Every failure is logged.
# A few of the addresses behind one QQ host name accept a connection and never finish the
# handshake, which takes about a second when it works. Leave those early for another address,
# and be more patient later for a link that is really slow.
CONNECT_TIMEOUTS=(4,4,8,30)
ATTEMPT_TIMEOUT=30
ATTEMPT_DEADLINE=45
TOTAL_BUDGET=100
RETRIES=3
BACKOFF=(1.0,2.0,4.0)
_log=logging.getLogger(__name__)
_TRANSIENT_STATUS=(408,429,500,502,503,504)

# Failed stages, including those salvaged by a later path. Keep no references.
_MISSES={}
_LOCK=threading.Lock()
_LIVE_LOADS=threading.BoundedSemaphore(3)
_REASONS=frozenset(('no_reference','reference_http','reference_timeout','get_image_timeout',
                    'get_image_empty','bad_bytes','over_size','over_image_limit','budget_exhausted',
                    'loader_busy'))

_LAST=threading.local()
_WHY={'no_reference':'没有可用的图片地址','reference_http':'图片服务器连接或响应出错（已重试）',
      'reference_timeout':'跨境下载超时（已重试）','get_image_timeout':'QQ 取图接口超时',
      'get_image_empty':'QQ 取图接口没有返回内容','bad_bytes':'图片数据损坏或格式不支持',
      'over_size':'图片过大且无法压缩','over_image_limit':'本条图片数量超过上限',
      'budget_exhausted':'下载总时长用尽','loader_busy':'同时下载的图片太多'}

def take_reason():
    """Pop this thread's latest failure reason ('' if none)."""
    reason=getattr(_LAST,'reason','')
    _LAST.reason=''
    return reason

def describe(reason):
    return _WHY.get(reason,'下载失败，原因未知')

def miss(room,reason):
    if reason in _REASONS:_LAST.reason=reason
    if not room or reason not in _REASONS:return
    scope=qq._tag(room)
    _log.warning('qq image miss in %s: %s',scope,reason)
    with _LOCK:
        if scope not in _MISSES and len(_MISSES)>=64:
            del _MISSES[next(iter(_MISSES))]
        _MISSES.setdefault(scope,Counter())[reason]+=1

def misses(room):
    with _LOCK:
        return dict(_MISSES.get(qq._tag(room),{}))

_SHARED={
    'multimedia.nt.qq.com.cn':('/download',),
    'multimedia.nt.qq.com':('/download',),
    'gchat.qpic.cn':('/gchatpic_new/','/gchatpic/'),
    'gxh.vip.qq.com':('/club/item/','/club/face/'),
    'gxh-vip-web.qq.com':('/club/item/',),
    'p.qpic.cn':('/gchatpic_new/',),
}
_FRIEND={**_SHARED,'c2cpicdw.qpic.cn':('/offpic_new/','/offpic/')}


def target(value, *, private=False):
    if (type(value) is not str or len(value)>4096 or not re.fullmatch(r'[\x21-\x7e]+',value)
            or '\\' in value or '#' in value):
        return None
    try:
        u=urlsplit(value)
    except ValueError:
        return None
    # A legacy group reference may carry http; the transport always uses HTTPS.
    if u.scheme!='https' and (private or u.scheme!='http'):
        return None
    hosts=_FRIEND if private else _SHARED
    prefixes=hosts.get(u.netloc,())
    if not prefixes or not re.fullmatch(r'/[A-Za-z0-9_./~-]+',u.path):
        return None
    if any(part in ('','.','..') for part in u.path.split('/')[1:]):
        return None
    if not any(u.path.startswith(p) if p.endswith('/') else u.path==p for p in prefixes):
        return None
    return u.netloc,u.path+('?' + u.query if u.query else '')


def reference(data):
    return target(data.get('url')) or target(data.get('file'))


def private_reference(data):
    if type(data) is not dict:return None
    return target(data.get('url'),private=True) or target(data.get('file'),private=True)


def _dialer(tried):
    """Connect as http.client does, but turn to the addresses in tried last."""
    def dial(address,timeout=None,source_address=None):
        rows=socket.getaddrinfo(*address,type=socket.SOCK_STREAM)
        failure=OSError('no address')
        try:
            for ip in sorted(dict.fromkeys(row[4][0] for row in rows),key=tried.__contains__):
                tried.add(ip)
                try:
                    return socket.create_connection((ip,address[1]),timeout,source_address)
                except OSError as e:
                    failure=e
            raise failure
        finally:
            failure=None  # Its traceback holds this frame and, through it, the picture.
    return dial


def _fetch(ref,until,connect=CONNECT_TIMEOUTS[0],tried=None):
    """Return (bytes, reason). Only None in place of bytes is retryable."""
    left=until-time.monotonic()
    if left<1:
        return None,'reference_timeout'
    conn=http.client.HTTPSConnection(ref[0],timeout=min(connect,left))
    broker = getattr(native, 'network_broker', lambda: None)()
    if broker is not None:
        conn._create_connection = broker.connector('media', (ref[0], 443))
    elif tried is not None:
        conn._create_connection=_dialer(tried)
    try:
        deadline=min(time.monotonic()+ATTEMPT_DEADLINE,until)
        conn.connect()
        # A silent wait leaves about 6 seconds, enough for another try.
        left=max(1,until-time.monotonic())
        conn.sock.settimeout(min(ATTEMPT_TIMEOUT,left,max(8,left-6)))
        conn.request('GET',ref[1],headers={'Accept':'image/*','Connection':'close'})
        resp=conn.getresponse()
        if resp.status in _TRANSIENT_STATUS:return None,'reference_http'
        if resp.status!=200 or resp.getheader('Content-Encoding','identity')!='identity':return b'','reference_http'
        limit=preview_image.MAX_FILE
        if resp.length is not None and resp.length>limit:return b'','over_size'
        expected,b=resp.length,bytearray()
        while time.monotonic()<deadline and len(b)<=limit:
            chunk=resp.read1(min(65536,limit+1-len(b)))
            if not chunk:
                if expected is not None and len(b)<expected:return None,'reference_http'  # Cut off early.
                result=bytes(b)
                picture=preview_image.readable(result,until-time.monotonic()-1)
                return picture,'' if picture else 'over_size' if len(b)>qq._MAX_IMAGE else 'bad_bytes'
            b.extend(chunk)
        return (b'','over_size') if len(b)>limit else (None,'reference_timeout')
    except TimeoutError:
        return None,'reference_timeout'
    except (http.client.HTTPException,OSError):
        return None,'reference_http'
    except ValueError:
        return b'','bad_bytes'
    finally:
        conn.close()


def _download(ref,until):
    reason,tried='reference_timeout',set()
    for attempt in range(1+RETRIES):
        started=time.monotonic()
        result,reason=_fetch(ref,until,CONNECT_TIMEOUTS[min(attempt,len(CONNECT_TIMEOUTS)-1)],tried)
        if result is not None:
            if reason:
                _log.warning('qq image %s failed (not retryable): %s',ref[0],reason)
            elif attempt:
                _log.warning('qq image %s ok after %d retries',ref[0],attempt)
            return result,reason
        _log.warning('qq image %s attempt %d/%d failed: %s after %.1fs',
                     ref[0],attempt+1,1+RETRIES,reason,time.monotonic()-started)
        if attempt<RETRIES:
            pause=BACKOFF[min(attempt,len(BACKOFF)-1)]
            left=until-time.monotonic()
            if left<pause+2:
                _log.warning('qq image %s retry skipped: only %.1fs budget left',ref[0],left)
                break
            time.sleep(pause)
    _log.warning('qq image %s gave up: %s',ref[0],reason)
    return b'',reason


def load(ref,until=None,*,room=None):
    if (type(ref) is not tuple or len(ref)!=2 or not all(type(x) is str for x in ref)
            or ref[0] not in _FRIEND or target('https://'+ref[0]+ref[1],private=True)!=ref):
        miss(room,'no_reference')
        return b''
    now=time.monotonic()
    cap=now+TOTAL_BUDGET
    until=cap if type(until) not in (int,float) else min(until,cap)
    if not room:
        result,reason=_download(ref,until)
        if reason in _REASONS:_LAST.reason=reason
        return result

    # Socket timeouts apply per operation. DNS and thumbnail conversion can
    # also overrun. Bound the live worker's wait and discard late results.
    if until-now<1:
        miss(room,'reference_timeout')
        return b''
    if not _LIVE_LOADS.acquire(blocking=False):
        miss(room,'loader_busy')
        return b''
    outcome=(b'','reference_timeout')
    def fetch():
        nonlocal outcome
        try:
            outcome=_download(ref,until)
        except Exception:
            outcome=b'','reference_http'
        finally:
            _LIVE_LOADS.release()
    worker=threading.Thread(target=fetch,name='qq-image',daemon=True)
    try:
        worker.start()
    except RuntimeError:
        _LIVE_LOADS.release()
        miss(room,'loader_busy')
        return b''
    worker.join(max(0,until-time.monotonic()))
    if worker.is_alive() or time.monotonic()>until:
        miss(room,'reference_timeout')
        return b''
    result,reason=outcome
    if reason:miss(room,reason)
    return result
