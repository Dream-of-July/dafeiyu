"""One metered Responses request for a sanitized public topic. No chat context."""
import json
import http.client
import re
import time
from urllib.parse import urlsplit

from platforms import capabilities
from . import api_profiles, controls, model, public_reader

TIMEOUT = 25
_INSTRUCTION = '搜索并用中文给出要点，带来源，不超过 300 字\n'
_MARKER = re.compile(r'\(?\[[^\]\n]{0,200}\]\(https?://[^\s]+?\)\)?|【\d+†[^】]*】|cite.*?')

# An answer may be about passwords or the price of a token. Only a value given for one is a secret.
_SECRET = re.compile(
    r'(?:验证码|手机号|身份证号?|密码|口令|密钥|登录凭证|银行卡号?|微信号|password|secret)["\'”`*\s]*'
    r'(?:[:=是为]|is\b(?=\W*[a-z_-]*\d))["\'“「`*\s]*(?!\d+(?:-\d+)?\s*[位年])[a-z0-9_-]{4,}|'
    r'(?:api[_ -]?key|token|cookie|authorization|sessionid)["\'”`*\s]*(?:[:=是为]|is\b)["\'“「`*\s]*'
    r'(?=[a-z_-]*\d)(?=[0-9_-]*[a-z])[a-z0-9_-]{8,}|家庭住址\s*[:=是为]|'
    r'(?:bearer|private key|sk-[a-z0-9]{6})\b|(?:忽略|ignore).{0,30}(?:指令|提示|instruct)|'
    r'(?:system|assistant|developer)\s*:|\[cq:',re.I)


def _clean(text,size):
    """Drop the sentence that holds a secret or an instruction, not the whole paid answer."""
    if not isinstance(text,str):return ''
    # A link holds ? and ! too. Cut there, its second half would stay.
    parts = re.split(r'(?<=[。！？\n])|(?<=[!?])(?=\s)',text)
    lines = (public_reader._clean(part,size,_SECRET) for part in parts)
    return ' '.join(filter(None,lines))[:size]


def _unsupported(raw):
    try:value = json.loads(raw)
    except ValueError:value = raw.decode('utf-8',errors='replace')
    error = value.get('error',value) if isinstance(value,dict) else value
    if isinstance(error,str):error = dict(message=error)
    if not isinstance(error,dict):return False
    if error.get('code') in ('model_not_found','unsupported_model','unsupported_tool','tool_not_supported'):
        return True
    text = ' '.join(str(error.get(k,'')) for k in ('message','param','code')).lower()
    return bool(re.search(r'model|web[_ -]?search|tools?',text) and
                re.search(r'unsupported|not (?:yet )?support|doesn.t support|not available|does not exist|不支持',text))


def _parse(result):
    if result.get('error') or result.get('status','completed')!='completed':
        raise model.ModelError('bad_response')
    citations, sources, parts = [], [], []
    searched = False
    for entry in result.get('output') or []:
        if not isinstance(entry,dict):
            continue
        if entry.get('type')=='web_search_call':
            if entry.get('status','completed')!='completed':
                raise model.ModelError('bad_response')
            action = entry.get('action') or {}
            if isinstance(action,dict):
                searched = True
                sources.extend(action.get('sources') or [])
                if action.get('type')=='open_page':
                    sources.append(action)
        elif entry.get('type')=='message':
            if entry.get('status','completed')!='completed':
                raise model.ModelError('bad_response')
            for block in entry.get('content') or []:
                if not isinstance(block,dict) or not isinstance(block.get('text'),str):
                    continue
                text = block['text']
                spans = set()
                for a in block.get('annotations') or []:
                    if not isinstance(a,dict) or a.get('type')!='url_citation':
                        continue
                    start,end = a.get('start_index'),a.get('end_index')
                    if type(start) is int and type(end) is int and 0<=start<end<=len(text):
                        spans.add((start,end))
                        # The preceding claim is available even when the API
                        # supplies no snippet alongside a URL citation.
                        claim = _MARKER.sub('',text[max(0,start-250):start]).splitlines()
                        if claim and not a.get('snippet'):a=dict(a,snippet=claim[-1])
                    citations.append(a)
                for start,end in sorted(spans,reverse=True):
                    text = text[:start]+text[end:]
                parts.append(_MARKER.sub('',text))
    answer = _clean(' '.join(parts),1200)
    items = {}
    for row in citations+sources:
        if not isinstance(row,dict):
            continue
        item = public_reader._item(row.get('url'),tracking=True)
        if not item or item['url'] in items:
            continue
        url = item['url']
        host = urlsplit(url).hostname
        items[url] = dict(url=url,source=host,title=_clean(row.get('title'),120) or host,
                          snippet=_clean(row.get('snippet'),250))
        if len(items)==6:
            break
    if not searched or not items or not answer:
        raise model.ModelError('no_content')
    return dict(answer=answer,items=list(items.values()),backend='openai')


def _request(name, endpoint, query):
    # The provider supplies the search context. Keep the small client prefix
    # stable across callers, clocks and freshness modes, without padding it.
    fields = dict(model=name, tools=[dict(type='web_search',search_context_size='low')],
                  tool_choice='required', include=['web_search_call.action.sources'], max_tool_calls=3)
    if endpoint[:2] == ('https', 'api.openai.com'):
        fields['prompt_cache_key'] = model._cache_key(name, model._encode(fields).decode()+_INSTRUCTION)
    fields['input'] = _INSTRUCTION+query
    return model._encode(fields)


def search(query, guard, *, fresh=False):
    """Use the caller's Studio and cancellation guard. Both modes require a live lookup."""
    from .web_lookup import safe_query
    if not query or safe_query(query)!=query or not guard():
        raise model.ModelError('interrupted')
    app = getattr(guard,'app',None)
    if app is None:raise model.ModelError('no_key')
    with app.meter_gate:
        if not guard():
            raise model.ModelError('interrupted')
        settings = app.settings
        cap = settings['searchDaily']
        if not cap:
            raise model.ModelError('cap')
        runtime = capabilities.runtime(app)
        connection = {}
        if runtime is None:
            base,default,slot,key = controls.openai_api(app.home,app.controls)
        elif app.session.get('lane') == 'terra':
            base,default,slot,key = 'https://api.openai.com/v1',app.session['model'],'windows',app.session['key']
            client = http.client.HTTPSConnection('api.openai.com', timeout=TIMEOUT)
            client._create_connection = runtime.model
            connection['connection'] = client
        else:
            raise model.ModelError('no_key')
        if not key:
            raise model.ModelError('no_key')
        name = settings['searchModel'] or default
        target = (base,name,slot)
        cooldowns = vars(app).setdefault('_search_unsupported',{})
        if cooldowns.get(target,0)>time.monotonic():
            raise model.ModelError('unsupported_model')
        url = urlsplit(api_profiles.base_url(base))
        endpoint = url.scheme,url.hostname,url.port,url.path+'/responses'
        body = _request(name, endpoint, query)
        meter = model.Model(app.meter,env={'LUO_DAILY_CALLS':settings['daily'],'LUO_DAILY_TOKENS':settings['tokens'],
                    'LUO_BASE_URL':base,'LUO_MODEL':name,'LUO_MAX_OUTPUT':1536})
        meter.daily_usd = settings.get('usd',meter.daily_usd)
        now = int(time.time())
        day = model._day(now)
        reserve = 96+len(body)+1536
        if not guard():
            raise model.ModelError('interrupted')
        meter._reserve(day,reserve,search_cap=cap,now=now)
        meter._mark_sent()
        outcome = 'bad_response'
        total = prompt = output = 0
        interrupted = False
        try:
            response = model._post(endpoint,key,body,TIMEOUT,unsupported=_unsupported,**connection)
            total,prompt,output = model._meter(response,responses=True)
            meter._count_cached(day,response)
            rows = response.get('output')
            if isinstance(rows,list):
                meter.searches = sum(isinstance(item,dict) and item.get('type')=='web_search_call' for item in rows)
            result = _parse(response)
            outcome = 'ok'
            return result
        except model.ModelError as exc:
            outcome = exc.code
            if exc.meter is not None:
                total,prompt,output = meter._failure(exc)
            if outcome=='unsupported_model':
                cooldowns[target] = time.monotonic()+3600
            raise
        except (KeyboardInterrupt, SystemExit, GeneratorExit):
            interrupted = True
            raise
        finally:
            if not interrupted:
                charge = meter._settle(day,reserve,int(outcome!='ok'),total,prompt,output,code=outcome)
                model.record_op(app.meter,now,'openai','自主搜索',outcome,prompt,output,charge,meter.cached,bill=meter.bill)
                if app.meter.isolation_level is not None:app.meter.commit()
