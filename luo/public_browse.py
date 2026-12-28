"""Anonymous public previews. No sessions, cookies, proxies, model input or arbitrary URL reader."""
from contextlib import contextmanager
import html
from html.parser import HTMLParser
from datetime import datetime
from zoneinfo import ZoneInfo
import http.client
import ipaddress
import json
import re
import socket
from platforms import native
import ssl
import threading
import time
from urllib.parse import urljoin, urlsplit

from . import events,bili_card

CHANNELS = {'bilibili':'B 站热门', 'xiaohongshu':'小红书公开笔记',
            'ithome':'IT之家', 'sspai':'少数派', 'ifanr':'爱范儿', 'bangumi':'B 站番剧更新', 'gcores':'机核游戏文化'}
_API = 'https://api.bilibili.com/x/web-interface/'
_POPULAR = _API+'popular?pn=1&ps=10'
_VIEW = _API+'view?bvid='
_HOME = 'https://www.xiaohongshu.com/explore'
_SPECIAL = 'https://fe.xiaohongshu.com/ditto/vincent/eb2d2b023baa46b5ae2451dbc5048f46'
_TIMELINE = 'https://api.bilibili.com/pgc/web/timeline?types=1&before=0&after=1'
_SEASON = 'https://www.bilibili.com/bangumi/play/'
_RED = 'https://www.rednote.com/explore'
_FEEDS = {'ithome':'https://www.ithome.com/rss/', 'sspai':'https://sspai.com/feed',
          'ifanr':'https://www.ifanr.com/feed', 'gcores':'https://www.gcores.com/rss'}
_ARTICLES = {'gcores':r'https://www\.gcores\.com/(?:radios|articles)/[0-9]{1,10}',
             'ithome':r'https://www\.ithome\.com/[0-9]{1,4}/[0-9]{1,5}/[0-9]{1,6}\.htm',
             'sspai':r'https://sspai\.com/post/[0-9]{1,10}',
             'ifanr':r'https://www\.ifanr\.com/[0-9]{1,10}'}
_BV = r'BV[0-9A-Za-z]{10}'
_NOTE = r'[a-f0-9]{24}'
_SHORT = r'https://(?:b23\.tv/[A-Za-z0-9]{5,16}|xhslink\.com/(?:[ao]/)?[A-Za-z0-9]{5,28})'
_LIMIT = 1024*1024
_TIME = 8.0
_SLOTS = threading.BoundedSemaphore(3)
_EXHIBIT_CACHE = (0.0, None)


def _canonical(url):
    if not isinstance(url,str) or len(url)>2048 or re.search(r'[\s\\\x00-\x1f\x7f]',url):
        return ''
    clean = re.split('[?#]',url,1)[0].removesuffix('/')
    if clean==_SPECIAL or (clean.startswith(_SEASON) and re.fullmatch(r'(?:ss|ep)[1-9][0-9]{0,11}', clean[len(_SEASON):])):
        return clean
    match = re.fullmatch(r'https://(?:www\.|m\.)?bilibili\.com/video/('+_BV+')', clean)
    if match:
        return 'https://www.bilibili.com/video/'+match[1]
    match = re.fullmatch(r'https://www\.(xiaohongshu|rednote)\.com/(?:explore|discovery/item)/('+_NOTE+')',clean)
    if match:
        return (_HOME if match[1]=='xiaohongshu' else _RED)+'/'+match[2]
    if re.fullmatch(_SHORT,clean) or any(re.fullmatch(p,clean) for p in _ARTICLES.values()):
        return clean
    return ''


def _permitted(url):
    return (url in (_POPULAR,_HOME,_RED,_TIMELINE,*_FEEDS.values()) or
            (url.startswith(_VIEW) and re.fullmatch(_BV,url[len(_VIEW):])) or
            (url and _canonical(url)==url))


def _remaining(end):
    left=end-time.monotonic()
    if left<=0:
        raise TimeoutError
    return min(left,7.0)


@contextmanager
def _cut(sock,end):
    """Every byte that arrives restarts a socket timeout. This ends the read at the deadline itself."""
    cut=[]
    def stop():
        cut.append(1)
        try:sock.shutdown(socket.SHUT_RDWR)
        except OSError:pass
    timer=threading.Timer(max(0,end-time.monotonic()),stop)
    timer.daemon=True
    timer.start()
    try:yield
    finally:
        timer.cancel()
        # Cut off means a timeout, whatever the half answer looked like. A coarse clock may still read just before the end.
        if cut:raise TimeoutError
        _remaining(end)


def _request(url,end):
    if not _permitted(url):
        raise ValueError('not an approved public address')
    broker = getattr(native, 'network_broker', lambda: None)()
    if broker is not None:
        return broker.fetch('browse', url, min(12, _remaining(end)))
    p=urlsplit(url)
    ips=[ipaddress.ip_address(r[4][0]) for r in socket.getaddrinfo(p.hostname,443,type=socket.SOCK_STREAM)]
    if not ips or any(not i.is_global or i.is_multicast or i.is_reserved or i.is_loopback
            or i.is_link_local or (i.version==6 and (i.ipv4_mapped or i.sixtofour or i.teredo)) for i in ips):
        raise ValueError('public endpoints only')
    ip=min(ips,key=lambda x:x.version)
    conn=http.client.HTTPSConnection(p.hostname,timeout=_remaining(end))
    try:
        with socket.create_connection((str(ip),443),timeout=_remaining(end)) as sock:
            sock.settimeout(_remaining(end))
            tls=ssl.create_default_context().wrap_socket(sock,server_hostname=p.hostname)
            conn.sock=tls
            tls.settimeout(_remaining(end))
            conn.request('GET',p.path+('?'+p.query if p.query else ''),headers={
                'Accept-Encoding':'identity','User-Agent':'Dafeiyu/1.0 (+public preview)','Connection':'close'})
            with _cut(tls,end),conn.getresponse() as res:
                if res.status!=200:
                    return res.status,res.getheader('Location','')[:2048],b''
                if (res.getheader('Content-Encoding','identity').lower()!='identity'
                        or int(res.getheader('Content-Length','0'))>_LIMIT):
                    raise ValueError('unexpected encoding or size')
                data=bytearray()
                while len(data)<=_LIMIT:
                    if res.isclosed():
                        return 200,'',bytes(data)
                    tls.settimeout(_remaining(end))
                    chunk=res.read1(min(65536,_LIMIT+1-len(data)))
                    if not chunk:
                        return 200,'',bytes(data)
                    data.extend(chunk)
                raise ValueError('oversize')
    finally:
        conn.close()


def _get(url,end):
    status,location,data=_request(url,end)
    if status==200:
        return data
    if status in (301,302,303,307,308) and url.startswith(_HOME+'/'):
        # Only the exact corresponding Rednote public path is eligible, never a login or challenge page.
        if location==_RED+url[len(_HOME):]:
            status,_,data=_request(location,end)
            if status==200:
                return data
    raise ValueError('not publicly accessible')


def _clean(text,size):
    if not isinstance(text,str):
        return ''
    text=html.unescape(text[:4096])
    text=re.sub(r'<[^>]*>|https?://\S+|[\x00-\x1f\x7f\u200b-\u200f\u202a-\u202e]', ' ', text,flags=re.I)
    if re.search(r'\[cq:|(?:ignore|忽略).{0,24}(?:instructions|指令|提示词)|(?:system|assistant|developer)\s*[:：]',text,re.I):
        return ''
    return ' '.join(text.split())[:size]


def _item(channel,url,title,summary=''):
    url=_canonical(url)
    title=_clean(title,100)
    if title and url:
        return dict(title=title,url=url,summary=_clean(summary,160),source=CHANNELS[channel])


def _bili(end,bvid=''):
    doc=json.loads(_get(_VIEW+bvid if bvid else _POPULAR,end))
    if doc.get('code')!=0:
        raise ValueError('refused')
    entries=[doc['data']] if bvid else doc['data']['list'][:20]
    items={}
    for row in entries:
        ident=row.get('bvid')
        if not isinstance(ident,str) or not re.fullmatch(_BV,ident) or (bvid and ident!=bvid):
            continue
        item=_item('bilibili','https://www.bilibili.com/video/'+ident,row.get('title'),row.get('desc'))
        if item:
            item['cover']=bili_card.cover(row.get('pic'))
            items[ident]=item
    return list(items.values())[:10]


def _bangumi(end):
    doc=json.loads(_get(_TIMELINE,end))
    if doc.get('code')!=0:
        raise ValueError('refused')
    episodes={}
    for day in doc['result'][:3]:
        for row in day['episodes'][:64]:
            published=row.get('published')==1
            ident=row.get('episode_id' if published else 'season_id')
            stamp=row.get('pub_ts')
            if not (type(ident) is int and 0<ident<10**12 and type(stamp) is int and
                    0<stamp<4102444800 and not row.get('delay')):
                continue
            url=_SEASON+('ep' if published else 'ss')+str(ident)
            when=datetime.fromtimestamp(stamp,ZoneInfo('Asia/Shanghai')).strftime('%m 月 %d 日 %H:%M')
            label='已更新' if published else '计划更新'
            detail=f"北京时间 {when} {label} " + _clean(row.get('pub_index'),30)
            item=_item('bangumi',url,row.get('title'),detail)
            if item:
                episodes[url]=item
    return list(episodes.values())[:10]


class _Exhibition(HTMLParser):
    """Only check visible institutional names on one official editorial page."""
    venues=('西岸美术馆','TANK 油罐艺术中心','START星美术馆','龙美术馆')

    def __init__(self):
        super().__init__()
        self.ignore=0
        self.found=set()

    def handle_starttag(self,tag,attrs):
        if tag in ('script','style','template','head','noscript'):
            self.ignore+=1

    def handle_endtag(self,tag):
        if tag in ('script','style','template','head','noscript'):
            self.ignore=max(0,self.ignore-1)

    def handle_data(self,text):
        if not self.ignore and text.strip() in self.venues:
            self.found.add(text.strip())


def _exhibition(end):
    # Only this fixed, fully public and validated index is cached. Never store
    # incoming text, note links, HTML, redirects or credentials.
    global _EXHIBIT_CACHE
    expires,card=_EXHIBIT_CACHE
    if card and time.monotonic()<expires:
        return [dict(card)]
    parser=_Exhibition()
    try:
        body=_get(_SPECIAL,min(end,time.monotonic()+2.0))
    except TimeoutError:
        # Only retry a timeout on the fixed official index, never a refusal,
        # authentication wall, personal link or any model request.
        _remaining(end)
        body=_get(_SPECIAL,min(end,time.monotonic()+5.0))
    parser.feed(body.decode('utf-8-sig'))
    parser.close()
    names=[v for v in parser.venues if v in parser.found]
    if len(names)<2:
        return []
    card=_item('xiaohongshu',_SPECIAL,'官方专题 · 非热门｜上海美术馆展览合集',
               '专题收录了'+'、'.join(names)+'的展览介绍。仅展示公开索引，展期以馆方公告为准。')
    if not card:
        return []
    _EXHIBIT_CACHE=(time.monotonic()+900,card)
    return [dict(card)]


def _discover_xhs(end):
    try:
        listings=_xhs(min(end,time.monotonic()+1.0))
    except (ValueError,OSError,http.client.HTTPException):
        listings=[]
    return listings or _exhibition(end)


class _PublicHTML(HTMLParser):
    def __init__(self):
        super().__init__()
        self.meta={}
        self.cards={}

    def handle_starttag(self,tag,attrs):
        attr=dict(attrs)
        if tag=='meta':
            self.meta[attr.get('property') or attr.get('name')]=attr.get('content') or ''
        if tag=='a' and attr.get('href') and attr.get('title') and len(self.cards)<12:
            url=_canonical(urljoin(_HOME,attr['href']))
            if url.startswith((_HOME+'/',_RED+'/')):
                item=_item('xiaohongshu',url,attr['title'])
                if item:
                    self.cards[url]=item


def _xhs(end,url=_HOME):
    parser=_PublicHTML()
    parser.feed(_get(url,end).decode('utf-8-sig'))
    parser.close()
    if url==_HOME:
        return list(parser.cards.values())[:10]
    meta=parser.meta
    if meta.get('og:url'):
        expected=_canonical(meta['og:url'])
        if not expected.startswith((_HOME+'/',_RED+'/')) or expected.split('/')[-1]!=url.split('/')[-1]:
            return []
    title=meta.get('og:title','').strip()
    if not title or re.search(r'登录|验证|访问受限|无法访问|不存在|页面错误|sign in|log in|captcha|^(小红书|rednote)(?:$|\s*[-—·|])',title,re.I):
        return []
    summary=meta.get('og:description') or meta.get('description')
    if not meta.get('og:url') and not summary:
        return []
    item=_item('xiaohongshu',url,title,summary)
    return [item] if item else []


def _feed(channel,end):
    url=_FEEDS[channel]
    data=_get(url,end)
    entries=events._parse_feed(data,url,int(time.time()))
    items={}
    for entry in reversed(entries):
        clean=_canonical(entry['url'])
        if re.fullmatch(_ARTICLES[channel],clean):
            item=_item(channel,clean,entry['title'],entry['summary'])
            if item:
                items[clean]=item
        if len(items)>=10:
            break
    return list(items.values())


def _bounded(fn,default,*,timeout=None):
    # DNS resolution and response headers can outlive a socket timeout.
    # Cap both synchronous wait and total outstanding workers.
    if not _SLOTS.acquire(blocking=False):
        return default
    result=[]
    end=time.monotonic()+(_TIME if timeout is None else timeout)
    def work():
        try:
            result.append(fn(end))
        except Exception:
            pass
        finally:
            _SLOTS.release()
    worker=threading.Thread(target=work,daemon=True,name='public-preview')
    try:
        worker.start()
    except RuntimeError:
        _SLOTS.release()
        return default
    worker.join(_TIME if timeout is None else max(0,end-time.monotonic()))
    if timeout is not None and time.monotonic()>=end:return default
    return result[0] if result and not worker.is_alive() else default


def fetch(channel):
    """Read one fixed public source. None means it could not be read, [] that it had nothing."""
    if not isinstance(channel,str) or channel not in CHANNELS:
        return []
    if channel=='bilibili':
        return _bounded(_bili,None)
    if channel=='xiaohongshu':
        return _bounded(_discover_xhs,None)
    if channel=='bangumi':
        return _bounded(_bangumi,None)
    return _bounded(lambda end:_feed(channel,end),None)


def _inspect(url,end):
    original=url
    if re.fullmatch(_SHORT,url):
        status,location,_=_request(url,end)
        if status not in (301,302,303,307,308):
            return None
        target=_canonical(location)
        if url.startswith('https://b23.tv/'):
            if not target.startswith('https://www.bilibili.com/video/'):
                return None
        elif not target.startswith((_HOME+'/',_RED+'/')):
            return None
        url=target
    if url.startswith('https://www.bilibili.com/video/'):
        items=_bili(end,url.split('/')[-1])
    elif url.startswith(_SEASON):
        items=[it for it in _bangumi(end) if it['url']==url]
    elif url==_SPECIAL:
        items=_exhibition(end)
    elif url.startswith((_HOME+'/',_RED+'/')):
        items=_xhs(end,url)
    else:
        channel=next(k for k,pattern in _ARTICLES.items() if re.fullmatch(pattern,url))
        items=[it for it in _feed(channel,end) if it['url']==url]
    if items and original.startswith('https://b23.tv/'):
        return dict(items[0],short_url=original)
    return items[0] if items else None


def inspect_link(text):
    """Inspect at most one link. Only the platform identifier is used, never user queries."""
    if not isinstance(text,str) or len(text)>16000:
        return None
    for match in events._LINKS.finditer(text):
        url=_canonical(match[0])
        if url:
            return _bounded(lambda end:_inspect(url,end),None)
    return None
