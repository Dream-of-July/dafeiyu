"""Host-only webpage shares. Metadata workers never get a sender."""
from dataclasses import dataclass, replace
import json
import re
import threading
import time
import unicodedata
from pathlib import Path
from urllib.parse import urljoin, urlsplit

from . import public_browse, public_reader, qq, qq_scope

_CLAIM_TIMEOUT = 4.0
_ECHO_WAIT = .5
_APP_REFUSAL = re.compile(r'\bOIDB error on 0xdc2_34\b.*?\boidb rule type not match app\b', re.I | re.S)
_DAY = 24*3600
_FILE = re.compile(r'\.(?:pdf|docx?|xlsx?|pptx?|zip|rar|7z|gz|tar|exe|dmg|apk|mp[34]|mov|wav|'
                   r'avi|mkv|webm|jpg|jpeg|gif|png|svg|webp|json|xml|txt|csv|css|js)$', re.I)


def _state(app):
    if getattr(app, 'home', None) and re.fullmatch(r'[0-9]+', str(getattr(app, 'bot', ''))):
        return Path(app.home)/f'link-card-{app.bot}.json'


def blocked(app):
    from . import emoji_library
    until = getattr(app, '_link_card_until', None)
    if until is None and (path := _state(app)):
        try:
            until = emoji_library._load(path)['until']
        except (OSError, ValueError, KeyError, TypeError):
            until = 0
        app._link_card_until = until
    return type(until) in (int, float) and time.time() < until


def refused(app, error):
    """Only called for a scoped, definite rejection. Keep no URL or error text."""
    if not _APP_REFUSAL.search(str(error.args[1] if len(error.args)>1 else '')):
        return False
    if app is not None:
        from . import emoji_library
        app._link_card_until = time.time()+_DAY
        if path := _state(app):
            try:
                emoji_library._write(path, json.dumps(dict(until=app._link_card_until)).encode())
            except (OSError, ValueError):
                pass
    return True


def page_link(text):
    from .mate import _urls
    links = list(_urls(text))
    if len(links) != 1 or text.count('://') != 1:
        return None
    url = links[0].rstrip('.,!;:')
    if not _page(url):
        return None
    start = text.index(url)
    return url, start, start + len(url)


def _page(url):
    if (not isinstance(url, str) or not re.match('https?://', url, re.I)
            or re.search(r'[\\\s\x00-\x1f\x7f]',url)):
        return None
    try:
        p = urlsplit(url)
        if (p.username is not None or p.port not in (None, 443 if p.scheme=='https' else 80)
                or not public_reader.valid_host(p.hostname) or _FILE.search(p.path)
                or p.netloc.lower() not in (p.hostname, p.hostname+(':443' if p.scheme=='https' else ':80'))):
            return None
    except ValueError:
        return None
    # The reader only permits HTTPS. Preserve the exact original for QQ.
    target = p._replace(scheme='https', netloc=p.hostname, fragment='').geturl()
    item = public_reader._item(target)
    if item and item['host'] != public_reader._BILI and item in public_reader.links(target):
        return item
    return None


def _cover(base, raw):
    if not isinstance(raw, str) or not raw or len(raw)>2048 or re.search(r'[\s\\\x00-\x1f\x7f]',raw):
        return ''
    try:
        url = urljoin(base, raw)
        p = urlsplit(url)
        if (p.scheme=='https' and public_reader.valid_host(p.hostname)
                and p.netloc.lower() in (p.hostname, p.hostname+':443') and len(url)<=2048):
            return url
    except ValueError:
        pass
    return ''


def _text(value):
    if not isinstance(value, str):
        return ''
    clean = ''.join(' ' if unicodedata.category(c).startswith('C') else c for c in value[:3000])
    return ' '.join(clean.split())[:100].rstrip()


@dataclass(frozen=True)
class Card:
    jump_url: str
    title: str
    desc: str
    preview_url: str = ''

    def params(self, room, peer):
        if (not _page(self.jump_url) or not self.title or not self.desc
                or self.title != _text(self.title) or self.desc != _text(self.desc)
                or self.preview_url != _cover(self.jump_url, self.preview_url)):
            raise ValueError('invalid card')
        fields = dict(jump_url=self.jump_url, title=self.title, desc=self.desc)
        if self.preview_url:
            fields['preview_url'] = self.preview_url
        fields['group_id' if room else 'user_id'] = int(room or peer)
        return fields


def prepare(url, items, session, guard, timeout):
    item = _page(url)
    def build(end):
        title = desc = site = pic = ''
        for row in items:
            if not row or row.get('url') != url:
                continue
            title = title or _text(row.get('title'))
            desc = desc or _text(row.get('summary') or row.get('desc') or row.get('description'))
            site = site or _text(row.get('site_name') or row.get('source'))
            pic = pic or _cover(url, row.get('cover') or row.get('pic'))
            if title and desc and pic:
                break
        page = getattr(session, 'read_pages', {}).get(item['url'], {})
        title = title or _text(page.get('title'))
        desc = desc or _text(page.get('description'))
        if not (title and desc and pic):
            meta = {}
            try:
                public_reader._read(item, end, guard, card_out=meta)
                if meta.get('non_html'):
                    return None, 'not_html'
            except ValueError:
                return None, 'unsafe_page'
            except TimeoutError:
                return None, 'timeout'
            except OSError:
                pass  # A missing optional field need not invalidate a known title.
            title = title or _text(meta.get('title'))
            desc = desc or _text(meta.get('description'))
            site = site or _text(meta.get('site'))
            pic = pic or _cover(meta.get('url',url), meta.get('image'))
        if time.monotonic() >= end:
            return None, 'timeout'
        if not title:
            return None, 'missing_metadata'
        return Card(url, title, desc or site or item['host'], pic), ''

    return public_browse._bounded(build, (None,'timeout'), timeout=timeout)


def _matches(body, url):
    if isinstance(body, str) and len(body)<=65536:
        body = list(qq._cq(body))
    if not isinstance(body, list):
        return False
    for seg in body[:128]:
        if not isinstance(seg,dict) or seg.get('type')!='json' or not isinstance(seg.get('data'),dict):
            continue
        obj = seg['data'].get('data',seg['data'])
        if isinstance(obj,str) and len(obj)<=65536:
            try:
                obj = json.loads(obj)
            except (ValueError, RecursionError):
                continue
        if not isinstance(obj,dict):
            continue
        meta = obj.get('meta')
        parts = [obj, *meta.values()] if isinstance(meta,dict) else [obj]
        if any(isinstance(p,dict) and p.get(k)==url for p in parts for k in ('jumpUrl','jump_url')):
            return True
    return False


class Claim:
    """One outgoing write on one connection. An echo may precede the action reply."""
    def __init__(self, wire, room, peer, card):
        self.wire, self.room, self.peer, self.card = wire, room, peer, card
        self.ready = threading.Event()
        self.since = self.deadline = None
        self.mid = ''

    def match(self, row, bot):
        from .onebot import _mid
        if (not isinstance(row,dict) or str(row.get('self_id',bot))!=bot
                or row.get('message_type','group')!=('group' if self.room else 'private')):
            return ''
        sender = row.get('sender',{})
        if (not isinstance(sender,dict) or str(sender.get('user_id',row.get('user_id')))!=bot
                or str(row.get('user_id',bot)) not in ((bot,self.peer) if self.peer else (bot,))
                or row.get('anonymous') is not None or 'action' in row or 'retcode' in row):
            return ''
        try:
            if qq_scope._source(row,bot) != (self.room or 'private:'+self.peer):
                return ''
        except ValueError:
            return ''
        if self.peer and any(str(row.get(k,self.peer))!=self.peer for k in ('target_id','peer_id')):
            return ''
        stamp = row.get('time')
        if type(stamp) not in (str,int) or not re.fullmatch(r'[0-9]{10}|[0-9]{13}',str(stamp)):
            return ''
        scale = 1000 if len(str(stamp))==13 else 1
        if not int(self.since*scale) <= int(stamp) <= int(time.time()*scale):
            return ''
        mid = _mid(row.get('message_id'))
        return mid if mid and _matches(row.get('message'),self.card.jump_url) else ''

    def find(self, client, guard):
        end = self.deadline = time.monotonic() + _CLAIM_TIMEOUT
        if self.ready.wait(min(_ECHO_WAIT,_CLAIM_TIMEOUT)):
            return self.mid

        def current():
            return (not self.ready.is_set() and client._current is self.wire
                    and time.monotonic()<end and guard() and time.monotonic()<end)

        def lookup():
            try:
                if not current():
                    return
                rows = client.history(self.room,current,share=self)
                for row in reversed(rows):
                    if time.monotonic()>=end or self.ready.is_set():
                        return
                    mid = self.match(row,client.bot)
                    if mid and not self.ready.is_set():
                        self.mid = mid
                        return
            except Exception:
                pass
            finally:
                self.ready.set()
        threading.Thread(target=lookup, name='link-receipt', daemon=True).start()
        return self.mid if self.ready.wait(max(0,end-time.monotonic())) else ''


def receipt(packet, room, peer, bot):
    """Only a scoped, explicit rejection permits a second (text) write."""
    from .onebot import Rejected
    code = packet.get('retcode')
    if type(code) is not int:
        return None
    data = packet.get('data')
    for part in (packet, data if isinstance(data,dict) else {}):
        if 'message_id' in part or str(part.get('self_id',bot))!=bot:
            return None
        if room:
            if str(part.get('group_id',room))!=room or part.get('message_type','group')!='group':
                return None
        elif (part.get('group_id') not in (None,0,'0') or part.get('message_type','private')!='private'
              or any(str(part.get(k,peer))!=peer for k in ('user_id','target_id','peer_id'))):
            return None
    if packet.get('status')=='ok' and code==0:
        return (data,)
    reason = ' '.join(str(packet.get(key) or '') for key in ('wording','message','msg','error','data'))
    if (packet.get('status')=='failed' and code not in (0,1) and
            not re.search(r'time[ -]?out|timed[ -]?out|disconnect|connection (?:lost|reset|closed)|'
                          r'ECONNRESET|broken pipe|socket hang up|partial write|超时|断线|断开|写入一半',reason,re.I)):
        return Rejected(code, reason)
    return None


def plain_reason(error):
    """What QQ itself said, for the log: a code and a few words, without numbers that could name anyone."""
    code, words = (*error.args, '')[:2] if error.args else ('', '')
    words = re.sub(r'https?://\S+|\d{5,}', '', str(words))
    return '_'.join(re.findall(r'\w+', f'{code} {words}'))[:80]
