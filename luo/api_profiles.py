"""Owner-managed API profiles. Public metadata and target-bound keys are separate."""
import ipaddress
import json
import os
import re
import secrets
from urllib.parse import urlsplit

from . import emoji_library as private, model as client, musing, outside

ID=re.compile(r'[a-f0-9]{32}')
MODEL=re.compile(r'[a-zA-Z0-9_@~][a-zA-Z0-9_.@:+/-]{0,159}')
SECRET_HINT=re.compile(r'(?:^|[/: .-])(?:sk-(?:ant-|proj-)?[a-z0-9_-]{8,}|bearer |api[_-]?key=)',re.I)
FIELDS={'id','name','format','style','base','model'}
STYLES={'openai':('chat','responses'),'anthropic':('messages',)}
class Error(ValueError):pass

def need(cond,message='请检查配置名、接口格式、地址和模型名称。'):
    if not cond:raise Error(message)

def base_url(raw, *, saving=False):
    msg='请填写完整的 HTTPS 地址。仅本机可使用 HTTP，不要包含密钥、查询参数或片段。'
    need(type(raw) is str and 1<=len(raw)<=512 and re.fullmatch(r'[\x21-\x7e]+',raw)
         and not re.search(r'[%\\?#]',raw) and not SECRET_HINT.search(raw),msg)
    try:
        u=urlsplit(raw)
        host=u.hostname or ''
        port=u.port
    except ValueError:raise Error(msg) from None
    need(u.scheme in ('http','https') and u.username is None and u.password is None and host
        and not u.netloc.endswith(':') and port!=0 and not host.endswith('.'),msg)
    if host=='localhost':host='127.0.0.1'
    local=host in ('127.0.0.1','::1')
    if saving and outside.enabled():
        need(port in (None, 443, 80) or (local and port in outside.call('state')['ports']),
             '隔离里连不到这个端口，请换成 https 地址。')
    if local:
        need(port and port not in (18765,18766,18767) and (u.scheme,port) not in (('http',80),('https',443)),msg)
        if host=='::1':host='[::1]'
    else:
        need(u.scheme=='https',msg)
        try:ip=ipaddress.ip_address(host)
        except ValueError:
            labels=host.split('.')
            need(len(host)<=253 and len(labels)>1 and re.fullmatch('[a-z][a-z0-9-]*',labels[-1])
                 and labels[-1] not in ('localhost','local','internal')
                 and all(re.fullmatch('[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?',s) for s in labels),msg)
        else:
            need(ip.version==4 and ip.is_global and not ip.is_multicast,msg)
    path=u.path.rstrip('/')
    for suffix in ('/chat/completions','/messages','/responses','/models'):
        if path.endswith(suffix):
            path=path[:-len(suffix)].rstrip('/')
            break
    need(re.fullmatch(r'(?:/[a-zA-Z0-9_~.+:@-]+)*',path) and not set(path.split('/'))&{'.','..'},msg)
    suffix=':'+str(port) if port and (local or port!=443) else ''
    return u.scheme+'://'+host+suffix+(path or '/v1')

def model_id(s):
    return (type(s) is str and bool(MODEL.fullmatch(s)) and not SECRET_HINT.search(s)
            and '//' not in s and '..' not in s)

def validate(rows,selected):
    need(type(rows) is list and len(rows)<=64 and type(selected) is str)
    ids,names,slots=set(),set(),set()
    for p in rows:
        need(type(p) is dict and set(p)==FIELDS|{'slot'} and all(type(v) is str for v in p.values()))
        need(ID.fullmatch(p['id']) and ID.fullmatch(p['slot']) and p['id'] not in ids and p['slot'] not in slots)
        name=p['name']
        need(name==name.strip() and 1<=len(name)<=48 and name.isprintable() and not SECRET_HINT.search(name)
             and not set(name)&set('<>') and name.casefold() not in names,'请换一个不重复的简短配置名。')
        need(p['style'] in STYLES.get(p['format'],()) and p['base']==base_url(p['base']))
        need(model_id(p['model']),'请检查模型 ID，可填服务商提供的别名或带斜线、冒号的型号。')
        ids.add(p['id']);names.add(name.casefold());slots.add(p['slot'])
    need(not selected or selected in ids,'所选配置已变化，请重新选择。')

def key_path(home,slot):
    need(type(slot) is str and ID.fullmatch(slot))
    return home/('profile-'+slot+'.secret')

def bound(p):
    return {k:p[k] for k in ('id','format','base')}

def usable(key,p):
    return (type(key) is str and bool(re.fullmatch(r'[\x21-\x7e]{1,4096}',key))
        and not any(key==v or len(key)>=8 and key in v for v in (p['model'],p['base'],p['name'])))

def profile_key(home,p):
    try:
        record=private._load(key_path(home,p['slot']))
        if (type(record) is dict and all(record.get(k)==v for k,v in bound(p).items())
                and usable(record.get('key'),p)):
            return record['key']
    except (OSError,TypeError,ValueError):pass
    return ''

def configured(home,p):
    return bool(profile_key(home,p))

def public(home,data):
    return [dict({k:p[k] for k in FIELDS},configured=configured(home,p)) for p in data.get('apiProfiles',[])]

def mutate(home,data,p,commit):
    rows=list(data['apiProfiles'])
    op=p.get('op')
    item=p.get('profile') if op=='save' else {}
    need(op in ('save','remove') and type(item) is dict)
    ident=p.get('id') if op=='remove' else item.get('id','')
    need(type(ident) is str)
    old=next((v for v in rows if v['id']==ident),None)
    need(not ident or old,'该配置已不存在，请刷新。')
    key=''
    if op=='remove':
        need(old and data['apiProfile']!=ident,'请先切换到其他 API 配置并保存，再移除这一套。')
        rows.remove(old)
    else:
        need(not (set(item)-FIELDS-{'key'}) and all(type(v) is str for v in item.values()))
        key=item.get('key','')
        ident=ident or secrets.token_hex(16)
        row=dict(id=ident,name=item.get('name','').strip(),format=item.get('format'),
            style=item.get('style'),base=base_url(item.get('base'), saving=True),model=item.get('model','').strip(),
            slot=secrets.token_hex(16) if key or not old else old['slot'])
        if key:
            need(usable(key,row),'请检查密钥格式，并确保密钥只填在密钥栏。')
        else:
            need(old and bound(old)==bound(row) and configured(home,row),
                 '新配置、更改地址或切换协议时，请重新填写对应的密钥。')
        if old:rows[rows.index(old)]=row
        else:
            need(len(rows)<64,'已保存 64 套配置，请先移除不用的配置。')
            rows.append(row)
    validate(rows,data['apiProfile'])
    updated=dict(data,apiProfiles=rows)
    if key:
        dest=key_path(home,row['slot'])
        need(not os.path.lexists(dest))
        private._write(dest,json.dumps(dict(bound(row),key=key)).encode())
    try:
        commit(updated)
    except Exception:
        from .controls import APART
        # Never remove a key after the atomic swap, even when readback failed.
        if key:
            try:
                if private._load(home/'controls.json')=={k:v for k,v in data.items() if k not in APART}:dest.unlink()
            except FileNotFoundError:
                if not os.path.lexists(home/'controls.json'):dest.unlink(missing_ok=True)
            except (OSError,ValueError):pass
        raise
    if old and (key or op=='remove'):
        # Keep original official slots and all unrelated files untouched.
        path=key_path(home,old['slot'])
        if configured(home,old):
            try:path.unlink(missing_ok=True)
            except OSError:pass
    return ident

# --- 测试连接：只向已保存配置发一次极小请求，不切换配置，不占用聊天预算 ---
import http.client
import threading
import time

TEST_MESSAGES={
    'auth':'密钥无效或没有权限，请编辑这套配置并检查密钥。',
    'billing':'服务商提示账户余额不足。',
    'notfound':'地址或模型不存在，请核对 Base URL 和模型名称。',
    'ratelimit':'服务商限流或额度用完，请稍后再试。',
    'badrequest':'服务商拒绝了这次请求，常见原因是模型名或接口格式不匹配。',
    'server':'服务商暂时出错，请稍后再试。',
    'timeout':'连接超时，服务商在 20 秒内没有响应。',
    'network':'无法连接到这个地址，请检查网络和 Base URL。',
    'format':'连接成功，但返回内容无法识别，请检查接口格式（OpenAI 兼容或 Anthropic 兼容）。',
    'key':'没有找到这套配置的密钥，请编辑并重新填写。',
    'http':'服务商返回了意外的状态。',
    'gateway':'本机模型服务没有响应，请先在连接页检查连接。',
    'busy':'正在进行另一次测试，请稍候。',
    'wait':'请隔几秒再测。',
}
TEST_INTERVAL=3.0
_test_lock=threading.Lock()
_last_test={}

def test_message(category,status=0):
    text=TEST_MESSAGES.get(category,TEST_MESSAGES['http'])
    return text[:-1]+'（HTTP '+str(status)+'）。' if type(status) is int and status>=400 and category!='format' else text

def run_test(links,ident,receipt,clock=time.monotonic,*,direct_home=None):
    """One tiny request. Returns a public, secret-free dict."""
    def fail(category,status=0):
        return dict(ok=False,category=category,status=status,latency=0,message=test_message(category,status))
    need(type(ident) is str and ID.fullmatch(ident) and type(receipt) is str)
    if not _test_lock.acquire(blocking=False):return fail('busy')
    try:
        now=clock()
        if now-_last_test.get(ident,-TEST_INTERVAL)<TEST_INTERVAL:return fail('wait')
        _last_test[ident]=now
        if direct_home is not None:
            try:
                row, key = _saved(direct_home, ident, receipt)
                request = dict(messages=[dict(role='system', content=''), dict(role='user',
                    content='Reply with exactly this JSON and nothing else: {"ok":"pong"}')],
                    max_tokens=16 if thinking(row) is None else 1024, stream=False, response_format=dict(type='json_object'))
                raw = _ask(row, key, _paid_request(request, row), 20)
                text = _paid_reply(raw, row['style'])['choices'][0]['message']['content']
                if not isinstance(text, str) or not text.strip() or key in text:
                    return fail('format')
                return dict(ok=True, category='', status=200, latency=int((clock()-now)*1000),
                            reply=text.strip()[:80], message='')
            except Error:
                return fail('key')
            except client.ModelError as exc:
                if exc.code.startswith('http_'):
                    status = int(exc.code[5:])
                    return fail({400:'badrequest',401:'auth',402:'billing',403:'auth',404:'notfound',
                                 408:'timeout',422:'badrequest',429:'ratelimit',504:'timeout'}.get(
                                 status,'server' if status >= 500 else 'http'), status)
                return fail({'timeout':'timeout','transport':'network'}.get(exc.code,'format'))
            except (AttributeError, IndexError, KeyError, OSError, TypeError, ValueError):
                return fail('format')
        try:
            need(links is not None and links.model is not None and links.model.poll() is None)
            c=http.client.HTTPConnection('127.0.0.1',18766,timeout=25)
            try:
                c.request('POST','/profile-test/'+ident+'/'+receipt,headers={'Authorization':'Bearer '+links.key})
                r=c.getresponse()
                need(r.status==200)
                raw=json.loads(r.read(8192))
            finally:c.close()
            need(type(raw) is dict)
        except Exception:return fail('gateway')
        category=raw.get('category','')
        status=raw.get('status') if type(raw.get('status')) is int else 0
        latency=raw.get('latency') if type(raw.get('latency')) is int and 0<=raw['latency']<=10**6 else 0
        if raw.get('ok') is True and type(raw.get('reply')) is str:
            return dict(ok=True,category='',status=200,latency=latency,reply=raw['reply'][:80],message='')
        category=category if category in TEST_MESSAGES else 'http'
        return dict(ok=False,category=category,status=status,latency=latency,message=test_message(category,status))
    finally:_test_lock.release()


# The paid route must remain usable if the subscription gateway has no Node.
# Select the current, validated slot at send time just as web/plan.mjs does.
def paid_route(home, settings):
    from . import controls
    if settings['route'] == 'subscription':
        return None
    if settings['apiProfile']:
        row = next(p for p in settings['apiProfiles'] if p['id'] == settings['apiProfile'])
        key = profile_key(home, row)
        return (row, key) if key else None
    provider = settings['apiProvider']
    key = controls._credential(home, settings, provider)
    if not key:
        return None
    if provider == 'anthropic':
        return dict(base='https://api.anthropic.com/v1', model=settings['claudeModel'], style='messages'), key
    return dict(base='https://api.openai.com/v1', model=settings['apiModel'], style=settings['apiStyle']), key


def check_line(line):
    from . import controls
    if type(line) is not dict or not model_id(line.get('model')):
        raise client.ModelError('bad_input')
    route, name = line.get('route'), line['model']
    if route == 'profile':
        if set(line) == {'route','model','profile'} and type(line['profile']) is str and ID.fullmatch(line['profile']):
            return
    elif set(line) == {'route','model'} and (
            route == 'subscription' and controls.CHAT.fullmatch(name)
            or route == 'openai' and (controls.CHAT.fullmatch(name) or controls.EXTRA.fullmatch(name))
            or route == 'anthropic' and controls.claude_id(name)):
        return
    raise client.ModelError('bad_input')


def development_route(home, settings, line):
    """Select only the requested slot, even when the saved chat route is subscription-only."""
    check_line(line)
    route = line['route']
    if route == 'subscription':
        raise client.ModelError('not_configured')
    if route == 'profile' and not any(p['id'] == line['profile'] for p in settings['apiProfiles']):
        raise client.ModelError('not_configured')
    selected = paid_route(home, dict(settings, route='api', apiProvider=route, apiProfile=line.get('profile','')))
    if not selected:
        raise client.ModelError('not_configured')
    row, key = selected
    if key == line['model'] or len(key) >= 8 and key in line['model']:
        raise client.ModelError('bad_input')
    return dict(row, model=line['model']), key


def _profile_connection(url, timeout):
    """Match the gateway's DNS policy. Preserve SNI and connect to a checked IP."""
    import socket
    from .public_reader import _public_ip
    if url.hostname in ('127.0.0.1', '::1'):
        return None
    def connect(address, timeout, source_address=None):
        answers = socket.getaddrinfo(*address, type=socket.SOCK_STREAM)
        if not answers or not all(_public_ip(ipaddress.ip_address(a[4][0])) for a in answers):
            raise OSError
        return socket.create_connection((answers[0][4][0], address[1]), timeout, source_address)
    conn = http.client.HTTPSConnection(url.hostname, port=url.port, timeout=timeout)
    conn._create_connection = connect
    return conn


_LOW, _OFF = dict(reasoning_effort='low'), dict(thinking=dict(type='disabled'))
# Keep in step with THINKING in web/profile_gateway.mjs, which says why.
THINKING = (
    ('api.deepseek.com', r'deepseek-', {}),  # Only the connection test needs to know.
    ('generativelanguage.googleapis.com', r'gemini-(?:helium|[3-9])', _LOW),
    ('open.bigmodel.cn', r'glm-5\.[2-9]', _LOW),
    ('api.z.ai', r'glm-5\.[2-9]', _LOW),
    ('api.moonshot.cn', r'kimi-k3', _LOW),
    ('api.moonshot.ai', r'kimi-k3', _LOW),
    ('api.grok.com', r'grok-4\.7', _LOW),
    ('dashscope.aliyuncs.com', r'qwen3\.[78]-', dict(enable_thinking=False)),
    ('dashscope-intl.aliyuncs.com', r'qwen3\.[78]-', dict(enable_thinking=False)),
    ('ark.cn-beijing.volces.com', r'doubao-seed-2-[12]-', _OFF),
    ('tokenhub.tencentmaas.com', r'hy4', _OFF),
    ('api.xiaomimimo.com', r'mimo-v2\.6', _OFF),
    ('api.minimax.cn', r'MiniMax-M(?:3\.1|4)', _LOW),
    ('api.minimax.io', r'MiniMax-M(?:3\.1|4)', _LOW),
    ('api.stepfun.com', r'step-(?:3\.7|5)', _LOW),
    ('api.siliconflow.cn', r'deepseek-ai/', {}),
    ('api.mistral.ai', r'mistral-small-latest', dict(reasoning_effort='none')),
    ('openrouter.ai', r'~(?:google|openai)/', _LOW),
)


def thinking(route):
    if route['style'] != 'chat' or 'id' not in route:
        return None
    host = urlsplit(route.get('base', '')).hostname
    return next((extra for name, models, extra in THINKING if name == host and re.match(models, route['model'])), None)


def _paid_request(request, route, *, long=False, multi=False):
    style, name = route['style'], route['model']
    reminder = request.get('reminder', '')
    cap = request['max_tokens']
    if not multi:
        request_user = request['messages'][1]['content']
        parts = [dict(type='text', text=request_user)] if isinstance(request_user, str) else request_user
        texts = sum(p['type'] == 'text' for p in parts)
        if (not 1 <= texts <= client.MAX_TEXT_PARTS or len(parts)-texts > 4
                or parts[0]['type'] != 'text'
                or any(p['type'] not in ('text','image_url') for p in parts)):
            raise client.ModelError('bad_input', unsent=True)
    if style == 'chat':
        request['model'] = name
        if 'id' not in route:
            client._openai_chat(request, multi=multi)
            request['max_completion_tokens'] = request.pop('max_tokens')
            request['store'] = False
            if name == 'gpt-6.1-terra':
                request['reasoning_effort'] = 'medium'
        elif not long and not multi:
            request.update(thinking(route) or {})
        if 'id' in route and urlsplit(route.get('base', '')).hostname == 'api.xiaomimimo.com':
            request['max_completion_tokens'] = request.pop('max_tokens')  # The only name it documents.
        return request
    if multi:
        from . import anthropic
        system, messages = request['messages'][0]['content'], request['messages'][1:]
        if style == 'responses':
            messages = [dict(m, content=[dict(type='input_text', text=p['text']) if p['type'] == 'text'
                                         else dict(type='input_image', image_url=p['image_url']['url'])
                                         for p in m['content']]) if isinstance(m['content'], list) else m
                        for m in messages]
            body = dict(model=name, instructions=system, input=messages, store=False, stream=False,
                        max_output_tokens=cap, text=dict(format=dict(type='json_object')))
            if 'id' not in route:
                body['prompt_cache_key'] = client._cache_key(name, system)
            return body
        body = dict(model=name, system=anthropic.reusable(system), messages=anthropic.development(messages),
                    max_tokens=cap, stream=False)
        if 'id' not in route and not anthropic._NO_EFFORT.match(name):
            body['output_config'] = dict(effort='medium')
        return body
    system = request['messages'][0]['content']
    content = [dict(type='text', text='请按给定字段返回一个 JSON 对象，不使用代码块。下文是需要处理的数据。'), *parts]
    converted = []
    for part in content:
        if part['type'] == 'text':
            converted.append(dict(type='input_text' if style == 'responses' else 'text', text=part['text']))
        elif style == 'responses':
            converted.append(dict(type='input_image', image_url=part['image_url']['url']))
        else:
            meta, data = part['image_url']['url'].split(',', 1)
            converted.append(dict(type='image', source=dict(type='base64', media_type=meta[5:].split(';')[0], data=data)))
    messages = [dict(role='user', content=converted)]
    if style == 'responses':
        body = dict(model=name, instructions=system, input=messages, store=False, stream=False,
                    max_output_tokens=cap, text=dict(format=dict(type='json_object')))
        if 'id' not in route:
            body['prompt_cache_key'] = client._cache_key(name, system)
            del body['instructions']
            leading = [dict(role='developer', content=[dict(type='input_text', text=system)])] if system else []
            turns = client._turns(converted[1:], 'input_text')
            turns[0].insert(0, converted[0])
            body['input'] = leading + [dict(role='user', content=run) for run in turns]
            if reminder:
                body['input'].append(dict(role='developer', content=reminder))
        return body
    request = dict(model=name, system=system, messages=messages, max_tokens=cap, stream=False)
    if 'id' not in route:  # other services may refuse these fields
        from . import anthropic
        if not long:
            request['system'] = anthropic.reusable(system, ttl='1h')
            if isinstance(request_user, list):  # a group thread, see anthropic.py
                thread = converted[1:]
                anthropic.mark_thread(thread, reminder, prefix=1)
                converted[1:] = thread
        else:
            request['system'] = anthropic.reusable(system)
        if not anthropic._NO_EFFORT.match(name):
            request['output_config'] = dict(effort='medium')
    return request


# Saved profiles whose provider refused a JSON format setting, until the next start.
_no_format = set()
_FORMAT_COMPLAINT = re.compile(rb'response_format|json_object|json_schema|json[ _-]?mode|text\.format|'
                               rb'json.{0,40}(?:support|available|enabled)|(?:support|available).{0,40}json', re.I)


def _tolerant(text, want_move=False):
    """The JSON object inside prose, a fence or thoughts. Keep in step with web/profile_gateway.mjs."""
    def find(part):
        start = part.find('{')
        while start >= 0:
            try:
                return part[start:json.JSONDecoder().raw_decode(part, start)[1]]
            except (ValueError, RecursionError):
                start = part.find('{', start + 1)
        return ''
    text = re.sub(r'<think>.*?</think>', '', text, flags=re.I | re.S).strip()
    first = find(text)
    if first != text:
        for inner in re.findall(r'```[a-z]*\s*(.*?)\s*```', text, re.I | re.S):
            if find(inner):
                return find(inner)
    if not first and want_move and text and text[0] not in '{[':
        return json.dumps(dict(move='answer', text=text), ensure_ascii=False)
    return first or text


def _paid_reply(result, style, *, partial=False):
    """``partial`` also takes the text of a reply that was cut off at the output cap."""
    if style == 'chat':
        choice = result['choices'][0]
        message = choice['message']
        cut = partial and choice.get('finish_reason') == 'length'
        if (not cut and choice.get('finish_reason') != 'stop' or message.get('role') == 'tool'
                or message.get('tool_calls') or message.get('refusal')):
            raise client.ModelError('incomplete')
        if cut and message.get('content') is None:  # thinking used up the whole cap
            message['content'] = ''
        return result
    if style == 'messages':
        from . import anthropic
        cut = partial and result.get('stop_reason') == 'max_tokens'
        if (result.get('type') != 'message' or result.get('role') != 'assistant'
                or not cut and result.get('stop_reason') != 'end_turn'):
            raise client.ModelError('incomplete')
        text = ''.join(b['text'] for b in result['content'] if b['type'] == 'text')
        prompt, output = anthropic._meter(result)
        total = prompt + output
    else:
        cut = (partial and result.get('status') == 'incomplete'
               and (result.get('incomplete_details') or {}).get('reason') == 'max_output_tokens')
        if not cut and result.get('status') != 'completed' or result.get('error'):
            raise client.ModelError('incomplete')
        parts = [b for m in result.get('output', []) if m['type'] == 'message'
                 and m.get('role', 'assistant') == 'assistant' for b in m['content']]
        if any(b['type'] == 'refusal' for b in parts):
            raise client.ModelError('incomplete')
        text = ''.join(b['text'] for b in parts if b['type'] == 'output_text') or result.get('output_text')
        text = text or '' if cut else text
        total, prompt, output = client._meter(result, responses=True)
    return dict(choices=[dict(finish_reason='length' if cut else 'stop', message=dict(content=text))],
                usage=dict(prompt_tokens=prompt, completion_tokens=output, total_tokens=total,
                           prompt_tokens_details=dict(cached_tokens=client._cached(result))))


def _saved(home, ident, receipt):
    """Recheck the selected slot after leaving the settings lock, like the gateway."""
    import hashlib
    from . import controls
    row = next((p for p in controls.load(home)['apiProfiles'] if p['id'] == ident), None)
    need(row and hashlib.sha256(row['slot'].encode()).hexdigest()[:24] == receipt)
    key = profile_key(home, row)
    need(key)
    return row, key


def profile_models(home, ident, receipt, *, facts=False):
    return _catalog(*_saved(home, ident, receipt), facts=facts)


def _catalog(row, key, *, facts=True, connect=None):
    from . import model_facts
    raw = _fetch(row, key, None, 8, 2097152 if facts else 131072, connect=connect)
    entries = raw if isinstance(raw, list) else raw.get('data', raw.get('models'))
    need(isinstance(entries, list))
    ids = {}
    for entry in entries:
        name = entry.get('id', entry.get('name')) if isinstance(entry, dict) else entry
        if 'id' not in row and isinstance(entry, dict):
            if entry.get('visibility', 'list') != 'list':
                continue
            if entry.get('owned_by') and entry['owned_by'] not in ('openai','openai-internal','system','openai-public'):
                continue
        if model_id(name) and key not in name and name not in key:
            ids[name] = model_facts.catalog_entry(entry) if facts else None
        if len(ids) == 250:
            break
    return dict(models=list(ids), facts=ids) if facts else dict(models=list(ids))


def _fetch(route, key, request, timeout, limit=131072, *, connect=None, unsupported=None):
    url = urlsplit(base_url(route['base']))
    style = route['style']
    suffix = 'models' if request is None else {'chat':'chat/completions', 'responses':'responses', 'messages':'messages'}[style]
    target = url.scheme, url.hostname, url.port, url.path + '/' + suffix
    auth = None
    if style == 'messages':
        auth = {'x-api-key':key, 'anthropic-version':'2023-06-01' if 'id' in route else '2026-10-21'}
    if connect is None:
        connection = _profile_connection(url, timeout) if 'id' in route else None
    else:
        connection = http.client.HTTPSConnection(url.hostname, port=url.port, timeout=timeout)
        connection._create_connection = connect
    return client._post(target, key, client._encode(request) if request is not None else None, timeout, limit,
                        auth=auth, catalog=request is None, connection=connection, unsupported=unsupported)


def _ask(route, key, request, timeout, limit=131072, **options):
    """Once more without the JSON format setting when a saved profile's provider refuses that."""
    plain = {k: v for k, v in request.items() if k not in ('response_format', 'text')}
    if 'id' not in route or plain == request:
        return _fetch(route, key, request, timeout, limit, **options)
    saved, start = (route['id'], route['base'], route['model']), time.monotonic()
    if limit == client.DEV_RESPONSE_BYTES:
        saved += ('development',)
    if saved not in _no_format:
        try:
            return _fetch(route, key, request, timeout, limit, unsupported=_FORMAT_COMPLAINT.search, **options)
        except client.ModelError as error:
            if error.code != 'unsupported_model':
                raise
        _no_format.add(saved)
    return _fetch(route, key, plain, max(.05, start + timeout - time.monotonic()), limit, **options)


class PaidModel(client.Model):
    """Use the existing request limits and ledger without contacting the gateway."""
    def __init__(self, app, env, *, selection=None, connect=None):
        super().__init__(app.meter, env=env)
        self.app = app
        self.selection = selection
        self.connect = connect

    def _line(self, images=0):
        selected = getattr(self, '_selected', None) or self.selection or paid_route(self.app.home, self.app.controls)
        if not selected:
            return client.billing.Line('local', self.model)
        row = selected[0]
        entry = self.price_entry(row) if getattr(self, 'price_entry', None) else None
        return client.billing.direct(row.get('base', ''), row['model'], row.get('id'), entry)

    def _request(self, system, payload, images):
        # Check authorization before reserving any of the daily chat budget.
        selected = self.selection if self.selection is not None else paid_route(self.app.home, self.app.controls)
        if not selected:
            raise client.ModelError('not_configured')
        route, _ = selected
        split = 'id' not in route
        _, body, reserve = super()._request(system, payload, images, split=split,
                                            separate_reminder=split)
        self._selected = selected
        return selected, body, reserve

    def _actual_line(self, name, key):
        line = super()._actual_line(name, key)
        if line is self.line or not line.profile or not getattr(self, 'price_entry', None):
            return line
        row = dict(self._selected[0], model=line.model)
        return client.billing.direct(row['base'], line.model, line.profile, self.price_entry(row))

    def _count_cached(self, day, result):
        # _send already captured the original response before format normalization.
        self._result.cached = client._cached(result)

    def _send(self, selected, body, timeout, limit=131072):
        route, key = selected
        style = route['style']
        long = limit == client.DEV_RESPONSE_BYTES  # only complete() asks for this much
        request = json.loads(body)
        want_move = not long and bool(re.search(r'\bmove\b', request['messages'][0]['content'], re.A))
        request = _paid_request(request, route, long=long, multi=getattr(self, 'multi_turn', False))
        options = {'connect': self.connect} if self.connect is not None else {}
        result = _ask(route, key, request, timeout, limit, **options)
        if not long:
            self._capture(result, key)
        try:
            if long:
                # complete() uses a per-call clone. Keep only the sanitized
                # meter if response validation fails before normalization.
                actual = result.get('model')
                name = actual if model_id(actual) and key not in actual else route['model']
                self.dev_meter = name, client._dev_usage(result, style)
            if long and client.context_error(result):
                raise client.ModelError('context_too_large')
            reply = _paid_reply(result, style, partial=long)
            if long:
                reply['model'], counts = self.dev_meter
                total, prompt, cached, written, output = counts or (0, 0, 0, 0, 0)
                reply['usage'] = dict(total_tokens=total, prompt_tokens=prompt, completion_tokens=output,
                                      cache_read_input_tokens=cached, cache_creation_input_tokens=written)
            choice = reply['choices'][0]
            text = choice['message']['content']
            if not isinstance(text, str) or key in text:
                raise client.ModelError('invalid_output')
            if not long:
                # Read the thoughts before the text around the answer is dropped.
                thoughts = (musing.claude(result['content'], key) if style == 'messages' else
                            musing.responses(result.get('output') or [], key) if style == 'responses' else
                            musing.chain(choice['message'], key))
                choice['message'].pop('reasoning_content', None)
                if thoughts:
                    choice['message']['reasoning_content'] = thoughts
                choice['message'].pop('reasoning', None)
                choice['message'].pop('reasoning_details', None)
            if 'id' in route and choice['finish_reason'] == 'stop':
                choice['message']['content'] = _tolerant(text, want_move)
            elif style == 'messages':
                choice['message']['content'] = re.sub(
                    r'^\s*```(?:json)?\s*([\s\S]*?)\s*```\s*$', r'\1', text, flags=re.I)
            return reply
        except client.ModelError as error:
            if not long:
                error.meter = client._dev_usage(result, style)
            raise
        except (AttributeError, KeyError, IndexError, TypeError):
            error = client.ModelError('invalid_output')
            if not long:
                error.meter = client._dev_usage(result, style)
            raise error from None
