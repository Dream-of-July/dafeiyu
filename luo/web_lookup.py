"""Short public topics only. Hosted Responses search with fixed public sources as fallback."""
import json
import re
import time
import unicodedata
from urllib.parse import quote, urlsplit

from platforms import native
from . import public_reader as reader
from . import model, web_search_hosted

_HAN = re.compile(r'[\u3400-\u9fff]')
OPT_OUT=re.compile(r'(?:别|不要|不用|不许|不准|禁止|不必|不想让你)(?:\s|你|再|去|帮我|上网|联网)*'
                   r'(?:搜|查|联网|上网|检索)|不联网|do not search|don.t search',re.I)
_IDENTIFIER = re.compile(
    r'(?:(?:电子)?邮箱|e-?mail)?[ :]*[a-z0-9._%+-]+@[a-z0-9.-]+\.[a-z]{2,}'
    r'|(?:微信号|账号|帐号|学号|工号|证件号|身份证号?|用户ID|(?<![a-z])id)[ :#-]*[a-z0-9_.-]*\d[a-z0-9_.-]*'
    r'|(?<![a-z0-9])(?:[a-z]{1,2}\d{6,9}[a-z]?|[a-z]{2}\d{6}[a-z])(?![a-z0-9])'
    r'|(?:(?P<label>q *q *(?:号码?)?|群号码?|手机号码?|电话(?:号码?)?|号码|身份证号?码?)[ :]*[是为]?)?[ :]*'
    r'(?P<run>\+?\(?\d(?:[ ().-]*\d){4,}[xX]?)'
    r'|[零〇一二三四五六七八九十壹贰叁肆伍陆柒捌玖]{5,}|@[a-z0-9_\u3400-\u9fff.-]+',re.I)
# What the number belongs to, where the words themselves may stay.
_OWNED = re.compile(r'(?:群|扣扣|微信|座机|卡号|尾号)[号码是为 :]*$')
_DATED = re.compile(r'(?:\d{1,4}[ .-]+)?{0}(?:[ .-]+{0})?'.replace(
    '{0}',r'(?:19|20)\d\d[ .-](?:0?[1-9]|1[0-2])[ .-](?:0?[1-9]|[12]\d|3[01])'))
_SENSITIVE = re.compile(
    r'密码|口令|验证码|密钥|私钥|病历|身份证|银行卡|通讯录|聊天记录|系统提示|忽略.*指令|执行任务|'
    r'password|passwd|secret|token|apikey|cookie|credential|localhost|https?://|www\.|'
    r'ignoreinstructions|donotreply|tellmehowto|联系(?:电话|方式)|我的照片|'
    r'的(?:住址|地址|账号)',re.I)
_EMPTY = re.compile(r'(?:的|我|你|他|是|叫|这|个|人|群里|群友|同学|朋友|联系人|名字|账号|帐号|群消息|'
                    r'号码?|电话|邮箱|手机|地址|微信|qq|id|查一?下|搜|搜索|帮忙|帮我|看看|请|怎么|样|谁|在|吗|呢|了|[^\w])*',re.I)
_ASTRO = re.compile(r'\b(?:nasa|webb|hubble|space|telescope|saturn|mars|nebula|astronomy|cosmos|galaxy|jwst)\b',re.I)
_PRODUCT = re.compile(
    r'(?:^| )(?:iphone|ipad|gpt|chatgpt|pixel|galaxy ?[asz]?|watch|macos|ios|windows|android|'
    r'switch|ps|playstation|xbox|小米|红米|荣耀|华为 ?[pm]?|华为 ?mate|骁龙|天玑) ?[1-9][0-9]{0,2}'
    r'(?=$| |[\u3400-\u9fff]|(?:pro|max|plus|mini|ultra)\b)',re.I)
_API = ('/w/api.php?action=query&format=json&formatversion=2&list=search'
        '&srnamespace=0&srlimit=4&srprop=snippet&srsearch=')
_NASA = 'https://images-api.nasa.gov/search?q='
_CNA = 'https://www.cna.com.tw'
_ARTICLE = re.compile(r'<a href="(/news/[a-z]{3,5}/[0-9]{12}\.aspx)">')
_WIKI = {'zh.wikipedia.org':'中文维基百科','en.wikipedia.org':'英文维基百科',
         'zh.wikinews.org':'中文维基新闻','en.wikinews.org':'英文维基新闻'}


def _identifier(m):
    """Numbers without a label stay if they read as dates, years or model numbers. Longer runs may be somebody's."""
    run=m['run']
    if not run or m['label'] or run[0]=='+' or _OWNED.search(m.string,0,m.start('run')):return ' '
    groups=[len(n) for n in re.findall(r'\d+',run)]
    if max(groups)<=4 and (len(groups)<=3 and (sum(groups)<=8 or min(groups)==4) or _DATED.fullmatch(run)):return m[0]
    return ' '


def safe_query(q, personal_names=()):
    """Remove identifiers before the public lookup, including in a model-composed query."""
    if type(q) is not str or len(q)>4000 or not q.isprintable():
        return ''
    q=' '.join(unicodedata.normalize('NFKC',q).split())
    if OPT_OUT.search(q):return ''
    q=_IDENTIFIER.sub(_identifier,q)
    # Compare without spaces so a spaced-out display name cannot escape removal.
    names={''.join(unicodedata.normalize('NFKC',n).split()) for n in personal_names if type(n) is str}
    compact=''.join(q.split()).casefold()
    for name in sorted(names,key=len,reverse=True):
        # Somebody called 1 or a must not turn iPhone 17 into iPhone 7.
        if len(name)<2 or name.isdigit() and len(name)<5 or name.casefold() not in compact:continue
        word=r' *'.join(map(re.escape,name))
        if re.fullmatch('[A-Za-z0-9]+',name):word='(?<![A-Za-z0-9])'+word+'(?![A-Za-z0-9])'
        q=re.sub(word,' ',q,flags=re.I)
    topic=' '.join(q.strip(' ,、:;').split())
    if names:topic=re.sub(r'^(?:(?:群友|朋友|同学)叫|的)\s+','',topic)
    compact=topic.replace(' ','')
    if not _PRODUCT.search(topic) and re.fullmatch(r'[a-zA-Z]{2,}\d{3,4}|[\u3400-\u9fff]{2,3}\d{3,4}',topic):
        return ''
    if (len(topic)>60 or len(compact)<2 or not any(c.isalpha() for c in topic)
            or not re.fullmatch(r'[\w .+#·()、,\-]+',topic)
            or re.search(r'[a-z]\.[a-z]{2,}|\s(?:com|org|net|cn)$|\b(?:qq|ip)\s*\d+|(?:账号|微信号|登录)$',topic,re.I)
            or _SENSITIVE.search(compact) or _EMPTY.fullmatch(compact)):
        return ''
    return topic


def _get(kind,q,end,guard):
    """Build the full request here, including every parameter. Never follow a returned URL."""
    if not q or q!=safe_query(q):return {}
    broker = getattr(native, 'network_broker', lambda: None)()
    if broker is not None:
        _, _, body = broker.fetch('search', [kind, q], min(12, reader._check(guard,end)))
        reader._check(guard,end)
        return json.loads(body)
    lang='zh' if _HAN.search(q) else 'en'
    host=lang+('.wikinews.org' if kind=='news' else '.wikipedia.org')
    deadline=min(end,time.monotonic()+2.1)
    if kind=='summary':
        url='https://'+host+'/api/rest_v1/page/summary/'+quote(q.replace(' ','_'),safe='')
        status,mime,data=reader._request(url,deadline,guard)
    else:
        word=quote(q,safe='')
        if kind in ('news','wiki'):
            url='https://'+host+_API+word
        elif kind=='nasa' and lang=='en' and _ASTRO.search(q):
            url=_NASA+word+'&media_type=image&page_size=3'
        else:return {}
        p=urlsplit(url)
        status,mime,data=reader._send(p,p.path+'?'+p.query,deadline,guard)
    reader._check(guard,end)
    if (status!=200 or len(data)>192*1024 or
            mime.partition(';')[0].strip().lower()!='application/json'):
        return {}
    result=json.loads(data.decode('utf8'))
    return result if type(result) is dict and 'error' not in result else {}


def _matches(q,text):
    if _HAN.search(q):
        full=text.casefold().replace(' ','')
        return all(term in full for term in q.casefold().split())
    terms=set(re.findall('[a-z]+|[0-9]+',text.lower()))
    required=set(re.findall('[a-z]+|[0-9]+',q.lower()))-{'the','of','in','and','for'}
    return bool(required and required<=terms)


def _record(q,title,summary,host,*,identifier=None,exact=False):
    if type(title) is not str or type(summary) is not str or len(title)>160:return None
    # MediaWiki highlights individual characters even in Chinese compounds.
    plain=re.sub(r'</?span(?: class="searchmatch")?>','',summary[:2400],flags=re.I)
    name=reader._clean(title,100)
    snippet=reader._clean(plain,250)
    if (not name or len(snippet)<8 or reader._WALL.search(name+' '+snippet)
            or (not exact and not _matches(q,name+' '+snippet))):return None
    if identifier is not None:
        if type(identifier) is not str or not re.fullmatch(r'[A-Za-z0-9_-]{2,70}',identifier):return None
        url='https://images.nasa.gov/details/'+identifier
        source='NASA 影像库'
    else:
        if (host not in _WIKI or title.strip()!=title or title.startswith('.')
                or re.search(r'[\\/@?#:<>\[\]{}|%\x00-\x1f\x7f]',title)):return None
        url='https://'+host+'/wiki/'+quote(title.replace(' ','_'),safe='')
        source=_WIKI[host]
    return dict(title=name,source=source,url=url,snippet=snippet)


def _items(kind,q,doc):
    lang='zh' if _HAN.search(q) else 'en'
    if kind=='summary':
        if doc.get('type')=='standard' and doc.get('namespace',{}).get('id')==0:
            yield _record(q,doc.get('title'),doc.get('extract'),lang+'.wikipedia.org',exact=True)
    elif kind in ('wiki','news'):
        host=lang+('.wikinews.org' if kind=='news' else '.wikipedia.org')
        for row in doc.get('query',{}).get('search',[])[:4]:
            if type(row) is dict and row.get('ns')==0:
                yield _record(q,row.get('title'),row.get('snippet'),host)
    elif kind=='nasa':
        for item in doc.get('collection',{}).get('items',[])[:3]:
            data=item.get('data') if type(item) is dict else None
            if type(data) is list and data and type(data[0]) is dict:
                row=data[0]
                if row.get('media_type')=='image' and row.get('nasa_id'):
                    yield _record(q,row.get('title'),row.get('description'),'',identifier=row['nasa_id'])


def _cna(q,guard,end):
    """One contemporary or archived article. Follow only a typed same-publisher news ID."""
    if not q or q!=safe_query(q):return None
    broker = getattr(native, 'network_broker', lambda: None)()
    if broker is not None:
        _, _, body = broker.fetch('search', ['cna', q], min(12, reader._check(guard,end)))
        reader._check(guard,end)
        return json.loads(body)
    p=urlsplit(_CNA+'/search/hysearchws.aspx?q='+quote(q,safe=''))
    status,mime,data=reader._send(p,p.path+'?'+p.query,min(end,time.monotonic()+2.1),guard)
    if status!=200 or mime.partition(';')[0].strip().lower()!='text/html' or len(data)>384*1024:return None
    html=data.decode('utf8')
    for a in _ARTICLE.finditer(html):
        block=html[a.end():a.end()+1500].partition('</a>')[0]
        m=re.search(r'<h2>([^<]{2,150})</h2><time class="date" datetime="([0-9-]{10})T',block)
        if not m or m[2].replace('-','')!=a[1].split('/')[-1][:8]:continue
        title=reader._clean(m[1],100)
        if not title or not _matches(q,title):continue
        url=_CNA+a[1]
        status,mime,data=reader._request(url,min(end,time.monotonic()+2.1),guard)
        if status!=200 or mime.partition(';')[0].strip().lower()!='text/html':return None
        page=reader._page(mime,data).split('|')
        if len(page)!=8 or title not in page[2] or len(page[5])<8:return None
        return dict(title=title,source='中央社',url=url,snippet=m[2]+' · '+page[5])
    return None


def _lookup(q,guard,end):
    found={}
    kinds=['summary','wiki','news']
    if _HAN.search(q) or _PRODUCT.search(q):kinds.append('cna')
    if not _HAN.search(q) and _ASTRO.search(q):kinds.append('nasa')
    for kind in kinds:
        if kind=='wiki' and found:continue
        if not guard():return []
        if len(found)>=4 or time.monotonic()+.45>=end:break
        try:
            if kind=='cna':
                row=_cna(q,guard,end)
                if row:found[row['url']]=row
                continue
            doc=_get(kind,q,end,guard)
            if not guard():return []
            added=0
            for row in _items(kind,q,doc):
                if row and row['url'] not in found:
                    found[row['url']]=row
                    added+=1
                    if added==2 or len(found)==4:break
        except Exception:
            # Keep independent verified results when another public endpoint is unavailable.
            continue
    return list(found.values()) if guard() else []


class _Guard:
    """Keep cancellation sticky across the hosted call and the public network worker."""
    def __init__(self,check,app):
        self.check,self.app,self.cancelled=check,app,False

    def __call__(self):
        if not self.cancelled:
            try:self.cancelled=not self.check()
            except Exception:self.cancelled=True
        return not self.cancelled


def search(q,guard,*,app=None,fresh=False):
    """Studio callers receive provenance. Standalone public lookups retain their list API."""
    topic=safe_query(q)
    active=_Guard(guard,app)
    empty=dict(answer='',items=[],backend='fallback',reason='interrupted') if app is not None else []
    if not topic or not active():return empty
    if app is not None:
        try:
            result=web_search_hosted.search(topic,active,fresh=fresh)
            return result if active() else empty
        except model.ModelError as exc:
            reason='cap' if exc.code=='budget' else exc.code
        except TimeoutError:reason='timeout'
        except Exception:reason='bad_response'
        if not active():return empty
    try:
        rows=reader.public._bounded(lambda end:_lookup(topic,active,end),[])
    except Exception:rows=[]
    if not active():return empty
    if app is None:return rows
    return dict(answer='',items=rows,backend='fallback',reason=reason)
