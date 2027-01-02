"""Local GUI settings have a fixed schema. Provider credentials are isolated from public settings."""
from . import emoji_library, api_profiles
import hashlib,json,os,re,time,secrets
from platforms import native
from .anthropic import DEFAULT_MODEL

PROVIDERS=dict(apiProvider='openai',apiStyle='chat',claudeModel=DEFAULT_MODEL,openaiSlot='',anthropicSlot='')
CLAUDE=re.compile(r'claude-[a-z0-9][a-z0-9.-]{1,69}')
EXTRA=re.compile(r'(?:o[1-9][0-9]?(?:-mini)?|gpt-[4-9](?:[o]|\.[0-9]{1,2})?(?:-(?:mini|nano|astra|luna|sol|terra|chat|latest)){0,2})(?:-\d{4}-\d{2}-\d{2})?')
def claude_id(s):
    return type(s) is str and bool(CLAUDE.fullmatch(s)) and not re.search(r'-(sk|token|secret|key)-',s)
def credential_path(home,provider,slot):
    if provider not in ('openai','anthropic') or slot and not re.fullmatch('[a-f0-9]{32}',slot):raise ValueError()
    return home/(provider+('-'+slot if slot else '')+'.secret')
def _credential(home,c,provider,*,prefix=False):
    path=credential_path(home,provider,c[provider+'Slot'])
    try:
        s=path.lstat()
        if not (native.private_path(path, info=s, exact=0o600) and 0<s.st_size<=4096):return ''
        with os.fdopen(native.open_file(path),'rb') as fp:
            if not os.path.samestat(s,os.fstat(fp.fileno())) or not native.private_file(fp.fileno(), exact=0o600):return ''
            key=fp.read(7 if prefix else 4097).decode('ascii')
        if (provider=='anthropic')==key.startswith('sk-ant-') and re.fullmatch(r'[!-~]{1,4096}',key):
            return key
    except (OSError,ValueError):pass
    return ''
def configured(home,c):
    return {p:bool(_credential(home,c,p,prefix=True)) for p in ('openai','anthropic')}

def _openai_profile(c):
    return next((p for p in c.get('apiProfiles',[]) if p['id']==c['apiProfile'] and p['format']=='openai'),None)

def openai_configured(home,c):
    p=_openai_profile(c)
    if p:return api_profiles.configured(home,p)
    return 'openaiSlot' in c and bool(_credential(home,c,'openai',prefix=True))

def openai_api(home,c):
    """Use only the selected OpenAI profile or the official slot, never the chat gateway."""
    p=_openai_profile(c)
    if p:return p['base'],p['model'],p['slot'],api_profiles.profile_key(home,p)
    return 'https://api.openai.com/v1',c['apiModel'],c['openaiSlot'],_credential(home,c,'openai')

BASE='gpt-6.1-terra'
DEFAULTS=dict(route='auto',retry=True,cooldown=600,stickers='lively',lookup='adaptive',casual=True,tone=True,oldvoice=True,
              threads=True,writer=True,mate=True,bili_card=True,background=True,recipes=True,collect=True,review=True,
              moderateMute=True,moderateRecall=True,moderateRelease=True,shield=True,hearing='',visit=False,watch=False,errand='owner',fatigue=True,beta=False,paidFirst=False,
              channelModel=BASE,apiModel=BASE,apiProfiles=[],apiProfile='',**PROVIDERS)
MODELS={'channelModel':'subscription','apiModel':'api'}

def private_limit_enabled(settings):
    """The daily budget form persists this beside daily and tokens in preferences.json."""
    return settings.get('privateDailyLimit',True) is not False

# Kept in sync with web/plan.mjs. Public directory names are not by themselves chat permission.
CHAT=re.compile(r'gpt-(?:4o(?:-mini)?|4\.1(?:-mini|-nano)?|[56](?:\.[0-9]{1,2})?(?:-(?:mini|nano|astra|luna|sol|terra))?)(?:-[0-9]{4}-[0-9]{2}-[0-9]{2})?')
PUBLIC=re.compile(r'(?:gpt-|chatgpt-|o[1-9][0-9]*(?:-|$)|tts-|whisper-|dall-e-|sora-|omni-|text-|codex-|computer-use-|babbage-|davinci-|imagegen-)[a-z0-9._-]*')

def version(data):
    return hashlib.sha256(json.dumps(data,sort_keys=True).encode()).hexdigest()[:24]

def validate(d):
    if type(d) is not dict:raise ValueError()
    if 'mate' not in d:d=dict(d,mate=True)
    if d['mate'] is not True:raise ValueError()
    if 'fatigue' not in d:d=dict(d,fatigue=DEFAULTS['fatigue'])
    if 'beta' not in d:d=dict(d,beta=DEFAULTS['beta'])
    if 'paidFirst' not in d:d=dict(d,paidFirst=DEFAULTS['paidFirst'])
    if 'errand' not in d:d=dict(d,errand=DEFAULTS['errand'])
    if 'visit' not in d:d=dict(d,visit=DEFAULTS['visit'])
    if 'watch' not in d:d=dict(d,watch=DEFAULTS['watch'])
    if 'shield' not in d:d=dict(d,shield=DEFAULTS['shield'])
    if 'hearing' not in d:d=dict(d,hearing=DEFAULTS['hearing'])
    if 'bili_card' not in d:d=dict(d,bili_card=DEFAULTS['bili_card'])
    if 'writer' not in d:d=dict(d,writer=DEFAULTS['writer'])
    if 'oldvoice' not in d:d=dict(d,oldvoice=DEFAULTS['oldvoice'])
    if 'tone' not in d:d=dict(d,tone=DEFAULTS['tone'])
    if not set(d).intersection(PROVIDERS):d={**d,**PROVIDERS}
    if 'apiProfiles' not in d and 'apiProfile' not in d:d=dict(d,apiProfiles=[],apiProfile='')
    if 'threads' not in d:d=dict(d,threads=DEFAULTS['threads'])
    if set(d)==set(DEFAULTS)-{'lookup'}:
        d={**d,'lookup':DEFAULTS['lookup']}
    if set(d)!=set(DEFAULTS):raise ValueError()
    for k,v in DEFAULTS.items():
        if type(d[k]) is not type(v):raise ValueError()
    if (d['route'] not in ('auto','api','subscription') or d['stickers'] not in ('off','lively','normal','quiet')
            or d['errand'] not in ('owner','friends','all')
            or d['lookup'] not in ('off','local','adaptive')
            or not re.fullmatch('(?:openai|setup|[a-f0-9]{32})?',d['hearing'])
            or d['cooldown'] not in (60,300,600,1800,3600)):raise ValueError()
    if (d['apiProvider'] not in ('openai','anthropic') or d['apiStyle'] not in ('chat','responses')
        or not claude_id(d['claudeModel']) or not CHAT.fullmatch(d['channelModel'])
        or not (CHAT.fullmatch(d['apiModel']) or EXTRA.fullmatch(d['apiModel']))):raise ValueError()
    for provider in ('openai','anthropic'):
        if not re.fullmatch('(?:[a-f0-9]{32})?',d[provider+'Slot']):raise ValueError()
    api_profiles.validate(d['apiProfiles'],d['apiProfile'])
    return dict(d)

def visible(d):
    return {k:v for k,v in d.items() if k not in ('apiProfiles','openaiSlot','anthropicSlot')}

public_profiles=api_profiles.public

def edit_profile(app,p):
    session=getattr(app,'session',None)
    if type(p) is not dict or p.get('version')!=version(app.controls) or load(app.home,session)!=app.controls:
        raise api_profiles.Error('设置已被更新，请刷新后再改。')
    def commit(d):
        from . import hearing
        if d['hearing'] and hearing.address(d,session)!=hearing.address(app.controls,session):
            d['hearing']=''
        validate(d)
        binary=json.dumps(d,ensure_ascii=False,allow_nan=False,separators=(',',':')).encode()
        if len(binary)>128000:raise api_profiles.Error('配置过长，请缩短名称或地址。')
        _store(app.home,d,session)
        if load(app.home,session)!=d:raise OSError()
        app.controls=d
    ident=api_profiles.mutate(app.home,app.controls,p,commit)
    return dict(saved=True,version=version(app.controls),id=ident)

# Older builds refuse unknown keys in controls.json, so a rollback must not meet these there.
# paidFirst is also read by web/plan.mjs: with route auto, the paid line answers and the subscription stands by.
SIDE=dict(paidFirst='paid-first.json',fatigue='fatigue.json',beta='beta.json',visit='visit.json',watch='watch.json',errand='errand.json',shield='shield.json',hearing='hearing.json')
# There is one way of chatting. The key stays for the code that reads it; mate.json is left for older builds.
APART={'mate',*SIDE}

def _side(home,k):
    path=home/SIDE[k]
    if not os.path.lexists(path):return dict(on=DEFAULTS[k])
    if k in ('errand','watch'):
        try:
            saved=emoji_library._load(path)
            value=saved.get('on') if type(saved) is dict else None
            if (k=='watch' and type(value) is bool) or (k=='errand' and value in ('owner','friends','all')):
                return saved
        except (OSError,ValueError,RecursionError):
            pass
        return dict(on=DEFAULTS[k])
    saved=emoji_library._load(path)
    return saved if type(saved['on']) is type(DEFAULTS[k]) else dict(on=DEFAULTS[k])

def _store(home,d,session=None):
    path=home/'controls.json'
    before={k:_side(home,k) for k in SIDE}
    changed=[k for k in SIDE if d[k]!=before[k]['on']]
    previous=None
    if changed and os.path.lexists(path):
        with os.fdopen(native.open_file(path),'rb') as fp:
            previous=fp.read()
    kept={k:v for k,v in d.items() if k not in APART}
    emoji_library._write(path,json.dumps(kept,ensure_ascii=False,allow_nan=False,separators=(',',':')).encode())
    for i,k in enumerate(changed):
        try:
            saved=dict(on=d[k])
            if k=='hearing' and d[k]:
                from . import hearing
                saved['url']=hearing.address(d,session)
            emoji_library._write(home/SIDE[k],json.dumps(saved).encode())
        except (OSError,ValueError):
            for done in changed[:i]:
                emoji_library._write(home/SIDE[done],json.dumps(before[done]).encode())
            if previous is None:
                path.unlink()
            else:
                emoji_library._write(path,previous)
            # Callers verify by reading both settings back before publishing them.
            return False
    return True

def load(home,session=None):
    path=home/'controls.json'
    data=validate(emoji_library._load(path)) if os.path.lexists(path) else dict(DEFAULTS)
    sides={k:_side(home,k) for k in SIDE}
    data.update({k:v['on'] for k,v in sides.items()})
    saved=sides['hearing']
    if data['hearing'] and (data['hearing']!='setup' or session is not None):
        from . import hearing
        url=hearing.address(data,session)
        if 'url' not in saved:
            emoji_library._write(home/SIDE['hearing'],json.dumps(dict(on=saved['on'],url=url)).encode())
        elif saved['url']!=url:
            data['hearing']=''
            emoji_library._write(home/SIDE['hearing'],b'{"on":""}')
    return data

# These fields are read by the gateway, including the paid fallback policy.
CLIENT_KEYS={'route','paidFirst','retry','cooldown','apiProfile','apiProfiles',*MODELS,*PROVIDERS}
REVOKE_KEYS={'lookup','background',*(k for k in DEFAULTS if k.startswith('moderate'))}

def client_change(current,patch,credentials):
    return bool(credentials) or any(patch[k]!=current[k] for k in CLIENT_KEYS & patch.keys())

def save(app,d,rev,credentials=None,manual=False):
    if type(d) is not dict or type(manual) is not bool:raise ValueError()
    for k in ('apiProfiles','openaiSlot','anthropicSlot'):
        if k in d and d[k]!=app.controls[k]:raise ValueError()
    data=validate({**app.controls,**d})
    flags_only=not client_change(app.controls,d,credentials)
    session=getattr(app,'session',None)
    if rev!=version(app.controls) or load(app.home,session)!=app.controls:raise ValueError()
    for k,lane in MODELS.items():
        if manual:continue
        if data[k] not in (app.controls[k],BASE):
            if app.catalogUntil<time.monotonic() or data[k] not in app.catalog.get(lane,[]):raise ValueError()
    if credentials is None:credentials={}
    if type(credentials) is not dict or set(credentials)-{'openai','anthropic'}:raise ValueError()
    for provider,secret in credentials.items():
        if type(secret) is not str or not re.fullmatch(r'sk-[a-zA-Z0-9_.-]{15,1010}',secret):raise ValueError()
        if (provider=='anthropic')!=secret.startswith('sk-ant-'):raise ValueError()
    if not flags_only and data['apiProfile']:
        chosen=next(p for p in data['apiProfiles'] if p['id']==data['apiProfile'])
        if data['route']!='subscription' and not api_profiles.configured(app.home,chosen):raise api_profiles.Error('配置密钥失效，请编辑这套配置并重新填写密钥。')
    elif not flags_only and getattr(app,'plan',None) and data['route']!='subscription':
        provider=data['apiProvider']
        if provider not in credentials and not configured(app.home,data)[provider]:
            raise LookupError('API')
    # New slots cannot affect a running gateway until the single atomic settings swap.
    for provider,secret in credentials.items():
        slot=secrets.token_hex(16)
        path=credential_path(app.home,provider,slot)
        emoji_library._write(path,secret.encode('ascii'))
        data[provider+'Slot']=slot
    _store(app.home,data,session)
    if load(app.home,session)!=data:raise ValueError()
    disabled=app.controls.get('visit') and not data['visit']
    changed=app.controls.get('errand','owner')!=data['errand']
    app.controls=data
    if disabled and getattr(app,'inbox',None):
        app.inbox.visits.clear()
    elif changed and data['visit'] and getattr(app,'inbox',None):
        app.inbox.visits.errands.restrict()

def options(app):
    raw=app.links.rpc('model-options')
    selected,confirmed,catalogued,base_listed={},{},{},{}
    for lane in MODELS.values():
        values=raw[lane]
        if type(values) is not list:raise ValueError()
        candidates=dict.fromkeys(value for value in values if type(value) is str and CHAT.fullmatch(value))
        count=raw.get('confirmed',{}).get(lane)
        total=raw.get('catalogued',{}).get(lane)
        counted=type(count) is int and 0<=count<=len(candidates)
        base_listed[lane]=bool(counted and BASE in candidates and raw.get('baseListed',{}).get(lane) is True)
        confirmed[lane]=count if counted else None if count is None else -1
        catalogued[lane]=total if counted and type(total) is int and total>=count else -1
        selected[lane]=list(dict.fromkeys([BASE,*candidates])) if count is None or (counted and count) else [BASE]
    remaining=raw.get('apiOther',[])
    if type(remaining) is not list:raise ValueError()
    other=list(dict.fromkeys(x for x in remaining if type(x) is str and len(x)<=80 and PUBLIC.fullmatch(x)
                  and not CHAT.fullmatch(x) and not re.search(r'(?:^|-)(?:sk|token|secret|key)-',x)))
    if catalogued['api']<0:other=[]
    with app.mutex:
        app.catalog=selected
        app.catalogUntil=time.monotonic()+900
    ids=raw.get('anthropic',[])
    claude=list(dict.fromkeys(v for v in ids if claude_id(v)))[:200] if type(ids) is list else []
    return dict(selected,anthropic=claude,confirmed=confirmed,catalogued=catalogued,baseListed=base_listed,apiOther=other)
