"""Dafeiyu 1.0. Local QQ operator console, one verified account per process."""
from __future__ import annotations

import argparse
import ast
import copy
from contextlib import closing, contextmanager, nullcontext
from datetime import datetime, timezone
from functools import partial
import hmac
import hashlib
import stat
from http.server import BaseHTTPRequestHandler
import json
import os
from pathlib import Path
import re
import secrets
import signal
import sqlite3
import sys
import threading
import time
import webbrowser
from zoneinfo import ZoneInfo, available_timezones

from platforms import capabilities, native
from platforms.base import atomic_write
from . import __version__, billing, character, character_pictures, character_qq, storage, owner as owner_info
from .loopback import ThreadingHTTPServer
from . import dev_files, official
from . import fatigue, forge, hearing, musing, snow_tools, research, recall, controls, biography, moderation, evolution, media_repair, preview_image, private_inbox, room_context, public_feed, directory as presentation, emoji_library, liveconfig, live, onebot, discovery, events, memory, rhythm, voice, voice_lines, stickers, carry_closeness
from .anthropic import ClaudeModel
from .engine import Config, Engine
from . import api_profiles, card_page, card_worker, cards, mate_live, person, self_voice, writer
from .harness import Harness
from .model import DEV_MAX_OUTPUT, CallGate, Model, ModelError, complete as model_complete, development_prompt, init_ops, record_op

ROOT=Path(__file__).resolve().parents[1]
VERSION='1.0'
DEFAULTS=dict(name=character.LEGACY_NAME,timezone='Asia/Shanghai',persona=voice.CHARACTER,
              relationship=voice.RELATIONSHIP,followSeconds=Config.follow_seconds,
              privatePerPersonDaily=private_inbox._LIMIT,replyLength=Config.reply_length,writerSeconds=writer.TIMEOUT,voiceLines=[],tastes=[],
              shareDaily=Config.public_daily,moderation=moderation.DEFAULTS,searchDaily=80,searchModel='',
              daily=120,tokens=250000,privateDailyLimit=True,join=12,bridge=22,curiosity=True,auto=True,share=False,
              sources=[],schedule=[list(x) for x in rhythm._DEFAULT])
@owner_info.on_configure
def _owner_defaults():
    DEFAULTS['relationship'] = voice.RELATIONSHIP


SCHEDULE={k:v[0] for k,v in rhythm._PHASES.items()}
ZONES=sorted(available_timezones())

def fenced():
    return native.fenced()


def raw(obj):
    return json.dumps(obj,ensure_ascii=False,allow_nan=False,separators=(',',':')).encode()


# A revision is an opt-in acknowledgement of the client's last complete reply.
_POLL_HEADER = 'X-ALuo-Revision'
_POLL = object()
_POLL_ROUTES = ('state', 'persons', 'ws-state', 'ws-chat')


class PollReply:
    def __init__(self, revision, body):
        self.revision, self.body = revision, body

    @classmethod
    def unchanged(cls, revision, clock=None):
        value = {'unchanged': True}
        if clock is not None:
            value['now'] = clock
        return cls(revision, raw(value))


def _poll_reply(p, value):
    if _POLL not in p:
        return value
    clock = value.get('now') if isinstance(value, dict) else None
    stable = raw({k: v for k, v in value.items() if k != 'now'}) if clock is not None else raw(value)
    revision = hashlib.sha256(stable).hexdigest()
    if hmac.compare_digest(p[_POLL], revision):
        return PollReply.unchanged(revision, clock)
    return PollReply(revision, raw(value) if clock is not None else stable)


class Problem(Exception):
    def __init__(self,reason,code=400):
        self.reason,self.code=reason,code


def check(valid,reason='请检查填写的内容',code=400):
    if not valid:
        raise Problem(reason,code)


def string(x,n,*,empty=False):
    check(type(x) is str and (empty or x.strip()) and len(x)<=n and '\x00' not in x)
    return x.strip()


def number(x,lo,hi):
    check(type(x) is int and lo<=x<=hi,'数值超出范围')
    return x


def check_persona(text,*saved):
    """Only for words being written now. What was saved, or came with a character, may hold a name the owner took later."""
    check(text in saved or text in character.SHIPPED_PERSONAS or owner_info.name not in text,
          f'请将与{owner_info.name}有关的内容写在“与主人的关系”中')

def validate_settings(current,patch):
    check(type(patch) is dict and not set(patch)-DEFAULTS.keys()-{'usd'})
    s={**DEFAULTS,**current,**patch}
    check(type(s['timezone']) is str,'不支持的时区')
    try:
        ZoneInfo(s['timezone'])
    except (KeyError,ValueError,OSError):
        raise Problem('不支持的时区') from None
    relationship=s['relationship']
    check(type(relationship) is str and len(relationship)<=600 and
          not re.search(r'[\x00-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069\ud800-\udfff]',relationship),
          '关系设定不超过 600 字，不能包含控制字符')
    s['relationship']=relationship.strip() or voice.RELATIONSHIP
    number(s['followSeconds'],60,1800)
    number(s['privatePerPersonDaily'],1,500)
    number(s['shareDaily'],0,20)
    number(s['searchDaily'],0,500)
    s['searchModel']=string(s['searchModel'],160,empty=True)
    check(not s['searchModel'] or api_profiles.model_id(s['searchModel']),'请检查搜索模型 ID。')
    number(s['writerSeconds'],5,40)
    if s['replyLength']!='auto':number(s['replyLength'],6,60)
    check(type(s['tastes']) is list and len(s['tastes'])<=60,'喜好最多 60 条')
    tastes=[]
    for item in s['tastes']:
        check(type(item) is dict and set(item)=={'topic','stance'})
        check(all(type(value) is str and value.isprintable() for value in item.values()))
        topic,stance=string(item['topic'],20),string(item['stance'],80)
        check(topic.strip(' /、'))
        tastes.append(dict(topic=topic,stance=stance))
    s['tastes']=tastes
    try:
        s['voiceLines']=voice_lines.validate(s['voiceLines'])
    except ValueError:
        raise Problem('说法样本最多 80 条，每条为 1 到 40 个可打印字符') from None
    limits=patch.get('moderation',{})
    check(type(limits) is dict and limits.keys()<=moderation.DEFAULTS.keys())
    s['moderation']={**moderation.DEFAULTS,**current.get('moderation',{}),**limits}
    for key,cap in moderation.MAXIMUM.items():
        number(s['moderation'][key],1,cap)
    check(s['name'] == current.get('name', character.LEGACY_NAME))
    s['persona']=string(s['persona'],900)
    number(s['daily'],0,2000)
    number(s['tokens'],0,8000000)
    check(billing.valid_usd(s.setdefault('usd', billing.default_usd(s['tokens']))))
    for attr in ('join','bridge'):
        number(s[attr],0,100)
    for attr in ('curiosity','auto','share','privateDailyLimit'):
        check(type(s[attr]) is bool)
    try:
        s['sources']=discovery.validate(s['sources'])
        # Operators can use the checked built-in sources without typing RSS addresses.
        day=s['schedule']
        check(type(day) is list and 1<=len(day)<=16)
        with closing(storage.connect(':memory:')) as db:
            rhythm.set_schedule(db,day)
        s['schedule']=sorted(day)
    except (TypeError,ValueError):
        raise Problem('请检查作息时间和公开源。源地址须为不含查询参数的 HTTPS 网址。')
    return s


class TerraModel(Model):
    def _request(self,system,payload,images):
        endpoint,body,reserve=super()._request(system,payload,images)
        fields=json.loads(body)
        fields['max_completion_tokens']=fields.pop('max_tokens')
        if not re.match(r'gpt-[34]',self.model):  # these refuse the field
            fields['reasoning_effort']='medium'
        return endpoint,raw(fields),reserve


_DEV_PROVIDERS={'subscription':'OpenAI','openai':'OpenAI','anthropic':'Anthropic','local':'本机模型'}
_NON_CODE=re.compile(r'(?:^|[-_./:])(?:tts|audio|voice|speech|whisper|embedding[s]?|embed|vector|image[s]?|'
                     r'imagegen|imagen|dall-e|moderation|moderate|transcribe|realtime|sora|rerank)(?:$|[-_./:])',re.I)


def _dev_model(route,profile,name):
    line=dict(route=route,model=name)
    if profile:line['profile']=profile
    try:api_profiles.check_line(line)
    except ModelError:return False
    return not _NON_CODE.search(name)


class Pool:
    """A shared cost ledger, separate from user data and chat transaction rollbacks."""
    bounded=True
    background=False  # True for work that nobody waits for, see CallGate
    def __init__(self,studio):
        self.studio=studio
        self.model=studio.session.get('model','')
        self.key=studio.session.get('key','')
        self.lane=studio.session['lane']
        opts=studio.settings
        options={'LUO_DAILY_CALLS':str(opts['daily']),'LUO_DAILY_TOKENS':str(opts['tokens']),
                 'LUO_MAX_OUTPUT':'1536','LUO_TIMEOUT':'45'}
        cls=Model
        if self.lane=='claude':
            cls=ClaudeModel
            options.update(LUO_CLAUDE_MODEL=self.model,LUO_ALLOW_REMOTE='1',ANTHROPIC_API_KEY=self.key,LUO_INLINE_IMAGES='1')
        elif self.lane=='terra':
            cls=TerraModel
            options.update(LUO_ALLOW_REMOTE='1',LUO_BASE_URL='https://api.openai.com/v1',
                           LUO_MODEL=self.model,LUO_API_KEY=self.key)
        elif self.lane=='local':
            options.update(LUO_BASE_URL=studio.session['base'],LUO_MODEL=self.model,LUO_API_KEY=self.key)
        self.reported=None
        self.billed=0
        self.guard=None
        runtime=capabilities.runtime(studio)
        if runtime is not None and self.lane=='custom':
            route={name: studio.session[name] for name in ('base','model','style')}
            route['id']='windows'  # Reuse the existing compatible-provider response handling.
            options.update(LUO_ALLOW_REMOTE='1',LUO_BASE_URL='https://api.openai.com/v1',
                           LUO_MODEL=self.model,LUO_API_KEY=self.key)
            self.client=api_profiles.PaidModel(studio,options,selection=(route,self.key),connect=runtime.model)
        elif getattr(studio, 'without_node', False):
            options['LUO_API_KEY']=''
            self.key=''
            self.client=api_profiles.PaidModel(studio, options)
        else:
            connect={'connect': runtime.model} if runtime is not None else {}
            self.client=cls(studio.meter,env=options,**connect)

        self.client.daily_usd=opts.get('usd',self.client.daily_usd)
        self.client.price_entry=partial(billing.profile_entry,self)
        if self._gateway():
            self.client.selection_line=partial(billing.selected,self)
            self.client.profile_line=partial(billing.profile_line,self)

    def usage(self,now,status=None):
        client=copy.copy(self.client)
        if self._gateway():client.selection_line=partial(billing.selected,self,status)
        return client.usage(now)

    def generate(self,system,payload,images,now,*,seconds=None):
        if self.lane=='offline':
            raise ModelError('not_configured',unsent=True)
        writing=isinstance(payload,writer.Payload)
        gate=self.studio.meter_gate
        if self.background:gate=gate.background
        # A lookup that was called off can still be running on this pool, with its own guard and time limit.
        client,guard=copy.copy(self.client),getattr(self,'guard',None)
        def called_off():return self.studio.stop.is_set() or bool(guard and not guard())
        if writing:seconds=getattr(payload,'seconds',writer.TIMEOUT)
        prepared=[preview_image.model_image(uri) for uri in images]  # outside the gate, a long animation takes seconds
        with self._place(gate,called_off) if seconds is None else writer.limited(client,gate,seconds):
            if called_off():
                raise ModelError('interrupted',unsent=True)
            # Budget changes take effect even for already queued messages.
            client.daily_calls=self.client.daily_calls=self.studio.settings['daily']
            client.daily_tokens=self.client.daily_tokens=self.studio.settings['tokens']
            client.daily_usd=self.client.daily_usd=self.studio.settings.get('usd',billing.default_usd(client.daily_tokens))
            if prepared and (self.studio.halt.is_set() or called_off()):
                raise ModelError('interrupted',unsent=True)
            start=time.monotonic()
            try:
                return self._invoke(client,system,payload,prepared)
            except ModelError as exc:
                # Only the bundled gateway can reserve 424 for a confirmed pre-output error.
                if (writing or exc.code!='http_424' or self.lane!='local' or not self.studio.links
                        or self.studio.session.get('base')!='http://127.0.0.1:18766/v1'
                        or time.monotonic()-start>10):
                    raise
                if not self._other_line():
                    raise
            # The first attempt has already reached the provider.
            if self.studio.halt.is_set() or called_off():
                raise ModelError('interrupted')
            client.daily_calls=self.client.daily_calls=self.studio.settings['daily']
            client.daily_tokens=self.client.daily_tokens=self.studio.settings['tokens']
            client.daily_usd=self.client.daily_usd=self.studio.settings.get('usd',billing.default_usd(client.daily_tokens))
            try:
                return self._invoke(client,system,payload,prepared)
            except ModelError as exc:
                exc.unsent=False
                raise

    @contextmanager
    def _place(self,gate,called_off):
        # A share waits here on the group worker. It must make room as soon as somebody writes.
        with getattr(gate,'queued',nullcontext)():
            while not gate.acquire(timeout=.5):
                if called_off():raise ModelError('interrupted',unsent=True)
        try:yield
        finally:gate.release()

    def _gateway(self):
        return (self.lane=='local' and not getattr(self.studio,'without_node',False)
                and self.studio.session.get('base')=='http://127.0.0.1:18766/v1')

    def _dev_client(self,line):
        if self.lane=='offline':
            raise ModelError('not_configured')
        if line is None:
            return self.client
        api_profiles.check_line(line)
        if self._gateway():
            if capabilities.runtime(self.studio) and line['route']!='subscription':
                raise ModelError('not_configured')
            return self.client
        client=copy.copy(self.client)
        if getattr(self.studio,'without_node',False):
            client.selection=api_profiles.development_route(self.studio.home,self.studio.controls,line)
        elif self.key and line['route']=={'terra':'openai','claude':'anthropic'}.get(self.lane):
            client.model=line['model']
        else:
            raise ModelError('not_configured')
        return client

    def _direct_line(self):
        # A standalone endpoint has no selectable profile. Bind delayed reviews
        # to its original address without storing the address in the patch.
        if self.lane in ('local','custom') and not self._gateway() and not getattr(self.studio,'without_node',False):
            return dict(route='local',model=self.model,binding=controls.version(self.studio.session.get('base','')))

    def develop(self,system,messages,*,max_output_tokens=DEV_MAX_OUTPUT,timeout=180.0,line=None,cached=False):
        """One step outside the chat budget and gate. A pinned route never switches."""
        if not isinstance(messages,list):
            raise ModelError('bad_input')
        if cached:
            if not line:
                raise ModelError('not_configured')
            if line['route']=='local':
                if line!=self._direct_line():raise ModelError('not_configured')
                line=None
        for retry in (False,True):
            if self.studio.stop.is_set() or self.studio.halt.is_set():
                raise ModelError('interrupted')
            try:
                with self._long_call():
                    start=time.monotonic()
                    self._own_gateway()
                    # Remember the provider actually used, including an automatic fallback.
                    used={}
                    def price(route,profile,name):
                        if not used:
                            used.update(route=route,model=name)
                            if profile:used['profile']=profile
                        return (self._dev_entry if cached else self._dev_price)(route,profile,name)
                    reply=model_complete(self._dev_client(line),system,messages,max_output=max_output_tokens,
                        timeout=timeout,gateway=self._gateway(),line=line,lookup=price,
                        route={'terra':'openai','claude':'anthropic'}.get(self.lane,'local'))
                    if used and hasattr(reply,'route'):
                        reply.writer_line=line or self._direct_line() or used
                    return reply
            except ModelError as exc:
                if (line is not None or retry or exc.code!='http_424' or not self._gateway()
                        or not self.studio.links or time.monotonic()-start>10):
                    raise
                if not self._other_line():
                    raise

    def _other_line(self):
        """After a 424: whether the gateway has settled on the line that stands by."""
        status=self.studio.links.status()
        if not status.get('available'):return False
        if self._paid_first():return status.get('selected') in ('subscription','api')
        return status.get('subscription') is False

    def _paid_first(self):
        c=getattr(self.studio,'controls',controls.DEFAULTS)
        return c.get('route')=='auto' and c.get('paidFirst') is True

    def _dev_cache(self):
        app=self.studio
        version=(self.lane,self.model,controls.version(getattr(app,'controls',{})),self._gateway())
        cache=getattr(app,'_dev_catalog',None)
        return cache if cache and cache['version']==version else dict(version=version,until=0,entries={},sources={},status={})

    def _dev_entry(self,route,profile,name):
        return self._dev_cache()['entries'].get((route,profile,name))

    def _dev_price(self,route,profile,name):
        """For the bill after a call. This may read the catalog, so never call it with a lock held."""
        from . import model_facts
        cache=self._dev_cache()
        if not cache['until'] and not model_facts.facts(name)['priced']:
            # Nobody has opened the page yet, and only the catalog knows this price.
            self.studio._dev_catalog=self._dev_catalog(cache)
        return self._dev_entry(route,profile,name)

    def _dev_default(self,status):
        c=getattr(self.studio,'controls',controls.DEFAULTS)
        if self._gateway() or getattr(self.studio,'without_node',False):
            if self._gateway() and (c['route']=='subscription' or self._paid_first() and
                    status.get('selected')=='subscription' or c['route']=='auto' and not self._paid_first() and
                    status.get('subscription',capabilities.for_app(self.studio).supervisor_binding)):
                return 'subscription',None,c['channelModel']
            if c['apiProfile']:
                row=next((p for p in c['apiProfiles'] if p['id']==c['apiProfile']),None)
                if row:return 'profile',row['id'],row['model']
            return c['apiProvider'],None,c['claudeModel'] if c['apiProvider']=='anthropic' else c['apiModel']
        return {'terra':'openai','claude':'anthropic','custom':'profile'}.get(self.lane,'local'),None,self.model

    def dev_line_facts(self,line):
        from . import model_facts
        if line is None:
            route,profile,name=self._dev_default(self._dev_cache()['status'])
        else:
            api_profiles.check_line(line)
            route,profile,name=line['route'],line.get('profile'),line['model']
        data=model_facts.facts(name,self._dev_entry(route,profile,name))
        return dict(context=data['context'],compact_at=data['compact_at'],priced=data['priced'],
                    subscription=route=='subscription',model=name,images=data['images'],
                    **({'provider':(route,profile)} if line is None else {}))

    def _dev_catalog(self,old):
        import hashlib
        app=self.studio
        c=getattr(app,'controls',controls.DEFAULTS)
        gateway,paid=self._gateway(),getattr(app,'without_node',False)
        native=capabilities.for_app(app).supervisor_binding
        status,options=old['status'],{}
        if gateway and getattr(app,'links',None):
            try:
                current=app.links.status()
                if current and current.get('available'):status=current
            except Exception:pass
            try:
                result=app.links.rpc('model-options')
                if isinstance(result,dict):options=result
            except Exception:pass
        sources={}
        if gateway and (status.get('subscription') or status.get('authorized') and status.get('status')!='unsupported'):
            sources['subscription',None]=('OpenAI',c['channelModel'])
        if (gateway or paid) and not native and getattr(app,'home',None) is not None:
            configured=controls.configured(app.home,c)
            for service,label,setting in [('openai','OpenAI','apiModel'),('anthropic','Anthropic','claudeModel')]:
                if configured[service]:sources[service,None]=(label,c[setting])
            for row in c['apiProfiles']:
                if api_profiles.configured(app.home,row):
                    sources['profile',row['id']]=(row['name'],row['model'])
        elif self.key and self.lane in ('terra','claude'):
            route,_,name=self._dev_default(status)
            sources[route,None]=('Anthropic' if route=='anthropic' else 'OpenAI',name)
        entries={}
        for (route,profile),(_,default) in sources.items():
            ids,info=[],{}
            try:
                if profile:
                    row=next(p for p in c['apiProfiles'] if p['id']==profile)
                    receipt=hashlib.sha256(row['slot'].encode()).hexdigest()[:24]
                    raw=(api_profiles.profile_models(app.home,profile,receipt,facts=True) if paid else
                         app.links.rpc('profile-models/'+profile+'/'+receipt))
                    ids,info=raw['models'],raw.get('facts',{})
                elif paid:
                    selected=api_profiles.development_route(app.home,c,dict(route=route,model=default))
                    raw=api_profiles._catalog(*selected)
                    ids,info=raw['models'],raw['facts']
                elif not gateway:
                    direct=dict(base='https://api.'+route+'.com/v1',style='messages' if route=='anthropic' else 'chat')
                    raw=api_profiles._catalog(direct,self.key,connect=self.client._connect)
                    ids,info=raw['models'],raw['facts']
                else:
                    key='api' if route=='openai' else route
                    if options.get('confirmed',{}).get(key,1)>0:
                        ids=options.get(key,[])
                        if options.get('baseListed',{}).get(key) is False:
                            ids=[name for name in ids if name!=controls.BASE]
                    if route=='openai':ids=ids+options.get('apiOther',[])
                    info=options.get('facts',{}).get(key,{})
            except Exception:pass
            for name in ids if isinstance(ids,list) else []:
                if not _dev_model(route,profile,name):continue
                entry=info.get(name,{}) if isinstance(info,dict) else {}
                if not isinstance(entry,dict):entry={}
                if route=='subscription' and not entry.get('pricing'):
                    api=options
                    for field in ('facts','api',name,'pricing'):
                        api=api.get(field) if isinstance(api,dict) else None
                    if isinstance(api,dict):entry=dict(entry,pricing=api)
                entries[route,profile,name]=entry
            if not any(k[:2]==(route,profile) for k in entries):
                entries.update({k:v for k,v in old['entries'].items() if k[:2]==(route,profile)})
                if not any(k[:2]==(route,profile) for k in entries) and _dev_model(route,profile,default):
                    entries[route,profile,default]={}
        # What the subscription offers could not be read. Ask again soon, not in ten minutes.
        missing=('subscription',None) in sources and options.get('confirmed',{}).get('subscription',0)<0
        return dict(version=old['version'],until=time.monotonic()+(20 if missing else 600),entries=entries,sources=sources,status=status)

    def dev_lines(self,refresh=False,*,cached=False):
        from . import model_facts
        cache=self._dev_cache()
        if not cached and (refresh or time.monotonic()>=cache['until']):
            cache=self.studio._dev_catalog=self._dev_catalog(cache)
        rows=[]
        for index,(route,profile,name) in enumerate([self._dev_default(cache['status']),*cache['entries']]):
            line=None
            if index:
                line=dict(route=route,model=name)
                if profile:line['profile']=profile
            provider=cache['sources'].get((route,profile),(_DEV_PROVIDERS.get(route,'自定义接口'),))[0]
            facts=model_facts.facts(name,cache['entries'].get((route,profile,name)))
            same={} if index else dict(same=dict(route=route,model=name,**({'profile':profile} if profile else {})))
            rows.append(dict(line=line,label=name,provider=provider,**same,
                             paid=route not in ('subscription','local'),to='内容会发给'+provider,**facts))
        return rows

    @contextmanager
    def _long_call(self,wait=185):
        # The gateway takes one long call at a time and refuses a second one at once.
        gate,end=getattr(self.studio,'dev_gate',None) or threading.Lock(),time.monotonic()+wait
        while not gate.acquire(timeout=.5):
            if self.studio.stop.is_set() or self.studio.halt.is_set():raise ModelError('interrupted')
            if time.monotonic()>end:raise ModelError('busy')
        try:yield
        finally:gate.release()

    def _own_gateway(self):
        # Another program on her gateway's port must get neither the key nor the chat.
        down=getattr(getattr(self.studio,'links',None),'down',None)
        if down and self.key and self.studio.session.get('base')=='http://127.0.0.1:18766/v1' and down():
            raise ModelError('transport',unsent=True)

    def _invoke(self,client,system,payload,images):
        actual=int(time.time())
        db=self.studio.meter
        if getattr(self,'before_attempt',None):self.before_attempt()
        client.receipt=None
        outcome='ok'
        try:
            self._own_gateway()
            return client.generate(system,payload,images,actual)
        except ModelError as e:
            outcome=e.code
            raise
        finally:
            if client.receipt:
                total,prompt,output,charge=client.receipt
                if total:self.reported=total
                self.billed+=1
                task='群聊写稿' if isinstance(payload,writer.Payload) else payload.get('task','opinion')
                record_op(db,actual,self.lane,task,outcome,prompt,output,charge,getattr(client,'cached',0),
                          bill=client.bill,restart=getattr(payload,'restart',None),
                          kind=getattr(payload,'kind','other'),reminder=bool(getattr(payload,'reminder','')),
                          cache_info=getattr(client,'cache_info',None))
            elif getattr(self,'no_charge',None):
                self.no_charge()
            if db.isolation_level is not None:db.commit()


class NotePool(Pool):
    def develop(self,system,messages,**options):
        start=time.time()
        try:
            reply=super().develop(system,messages,**options)
        except ModelError as error:
            if error.code not in card_worker.UNSENT:
                billing.note_receipt(self,getattr(error,'receipt',None),start,system,messages)
            raise
        billing.note_receipt(self,reply,start,system,messages)
        return reply


def _conn(path):
    check(not path.is_symlink(),'数据路径无效')
    # The client meter is used from the UI and the model worker. Do not
    # share cached cursors across those threads while network calls are active.
    native.prepare_database(path)
    db=storage.connect(path,check_same_thread=False,cached_statements=0,
                       factory=billing.MeterConnection if path.name=='meter.sqlite' else sqlite3.Connection)
    native.enforce_private_path(path)
    db.execute('PRAGMA busy_timeout=4000')
    return db


def atomic(path,data):
    atomic_write(native, path, data)


class Studio:
    native_runtime = None
    # A port's name and the abilities it leaves out. docker/worker.py sets this.
    edition = None

    def __init__(self,home,*,native_runtime=None):
        self.native_runtime=native_runtime
        self.phones=None
        self.official=official.Official()
        from .onboarding import Onboarding  # It needs this module.
        self.setup=Onboarding(self)
        self.links=self.directory=self.inbox=self.browse=self.moderator=None
        self.workshop=self.dev=None  # W2: her workshop and dev agent, set by _open_dev()
        self.home=Path(home).absolute()
        native.private_mkdir(self.home, parents=True)
        check(native.private_directory(self.home, mask=0o022),
              '请使用本账户独享的数据目录')
        lock=self.home/'runtime.lock'
        self.fd=native.open_file(lock, os.O_RDWR | os.O_CREAT, nonblocking=False)
        self.mutex=threading.RLock()
        self.meter_gate=CallGate()
        self.dev_gate=threading.Lock()
        self.csrf=secrets.token_urlsafe(32)
        self.run_id=secrets.token_hex(8)  # Lets the first setup tell a restarted process from the old one.
        self.stop=threading.Event()
        self.halt=threading.Event()
        self.transport=self.live=self.meter=self.album=None
        self.threads=[]
        self.wsstate='stopped'
        self.feed_state={}
        self.alarm=''
        try:
            check(native.private_file(self.fd, mask=0))
            native.lock_exclusive(self.fd)
            self._open()
        except BaseException:
            self.shutdown()
            raise

    def _open(self):
        from .chats import Chats
        self.chats=Chats(self)
        character.configure()
        display={}
        runtime=capabilities.runtime(self)
        read=getattr(runtime,'secret',None)
        self.wiring,self.plan=liveconfig.load(self.home,display=display,secret_reader=read)
        p=self.plan or {}
        display=self.plan or display
        owner_info.configure(display.get('owner_name', owner_info.DEFAULT_NAME),
                             display.get('owner_pronoun', owner_info.DEFAULT_PRONOUN))
        self.catalog,self.catalogUntil={},0
        self.controls=controls.load(self.home,p.get('provider',{}))
        self.moderator=None
        self._load_manual()
        self.config=self.home/'preferences.json'
        check(not self.config.is_symlink())
        self._preferences=self.config.read_bytes() if self.config.exists() else None
        saved=json.loads(self._preferences.decode('utf8')) if self._preferences is not None else {}
        if isinstance(saved,dict) and voice.is_stock_relationship(saved.get('relationship')):
            saved.pop('relationship')
        self.settings=validate_settings(DEFAULTS,saved)
        self.settings['usd']=billing.load_limit(self.home,self.settings['tokens'])
        self.settings['moderation'].update(moderation.load_counts(self.home,self._preferences))
        self.settings['voiceLines']=voice_lines.seed(self.home)
        self.characters=character.Store(self.home,self.settings,self._character_fields)
        self.character_qq=character_qq.Sync(self)
        active=self.characters.items[self.characters.active]
        try:
            self._apply_character(active)
        except (OSError,Problem):
            self.characters.note='unavailable'
            self.settings.update(name=active['name'],**character.shared(active))
        self.meter=_conn(self.home/'meter.sqlite')
        self.meter.isolation_level=None
        init_ops(self.meter)
        self.bot=p.get('bot','')
        self.rooms=p.get('rooms',[])
        self.aliases=p.get('aliases',{})
        self.july=p.get('owner','')
        self.session=p.get('provider',{'lane':'offline'})
        self.switchpath=self.home/('switches-'+(self.bot or 'offline')+'.json')
        try:
            seen=json.loads((self.home/'failures-seen.json').read_text(encoding='utf8'))
        except (OSError,ValueError):
            seen={}
        self.failures_seen={str(k):int(v) for k,v in seen.items() if type(v) is int} if isinstance(seen,dict) else {}
        check(not self.switchpath.is_symlink())
        switches=json.loads(self.switchpath.read_text('utf8')) if self.switchpath.exists() else {'paused':False,'modes':{}}
        check(type(switches.get('paused')) is bool and type(switches.get('modes')) is dict)
        check(all(x in ('auto','direct','mute') for x in switches['modes'].values()))
        self.paused=switches['paused']
        self.modes=switches['modes']
        directory=self.home/'stickers'
        # A new binding can save its first picture before a catalog exists.
        manifest=(directory/'manifest.json').exists()
        if self.plan and (not manifest or any((self.home/'emoji-library'/name).exists() for name in ('library.json','catalog.json'))):
            try:
                self.album=emoji_library.Library(self.home,self.bot,self.rooms)
            except (ValueError,KeyError,TypeError,OSError,AttributeError):
                self.alarm='album'
        elif manifest:
            try:
                check(not directory.is_symlink())
                self.album=stickers.Album(directory)
            except (Problem,ValueError,OSError,TypeError):
                self.alarm='album'
        # Initialise metering even if the console has no QQ binding yet.
        Pool(self)
        if runtime is not None:
            self.links=getattr(runtime,'gateway',None)
        if capabilities.local_gateway(self):
            from . import macos_link as platform

            self.links=platform.for_binding(self.home,self.session)
            if self.links:
                try:
                    self.links.ensure(True)
                except Exception:
                    pass  # _watch asks again every 8 checks.
                if self.links.key is not None and not platform.NODE:
                    # Do not send gateway credentials to a different listener on its port.
                    self.without_node=True
        self.forge=forge.Forge(self,lambda:Pool(self))
        if not self.plan:
            return
        self.path=self.home/('chat-'+self.bot+'.sqlite')
        for suffix in ('','-wal','-shm','-journal'):
            check(not Path(str(self.path)+suffix).is_symlink())
        with closing(_conn(self.path)) as db:
            with db:
                memory.init(db,self.bot)
                if isinstance(self.album,emoji_library.Library):
                    try:self.album.backfill(db)
                    except (OSError,ValueError):self.alarm='album'
                presentation.init(db)
                biography.init(db)
                evolution.init(db)
                if self.settings['auto'] and self.controls['recipes']:
                    for room in self.rooms:evolution.scan(db,room,int(time.time()))
                rhythm.set_schedule(db,self.settings['schedule'])
                events._init(db)
                discovery.status(db,int(time.time()),[])
            carry_closeness.run(db,self.home,self.bot,self.july,self.rooms,int(time.time()))
        self.directory=presentation.Directory(self.home,self.bot,self.rooms,self.july)
        self.directory.aliases=self.aliases
        from .timeline import Timeline
        self.timeline=Timeline(self)
        self.live=live.Live(self,self.bot,self.rooms,self.path)
        from . import qq_faces
        qq_faces.configure(self.home/'qq-faces.json')
        qq_faces.load()
        connect={'connect': runtime.qq} if runtime is not None else {}
        self.transport=onebot.OneBot(p['url'],p['access'],self.bot,self.rooms,
                                      self.live.submit,self.halt,self._status,**connect)
        self.live.transport=self.transport
        self.transport.timeline=self.timeline
        from .catchup import Catchup
        self.catchup=self.transport.catchup=Catchup(self)
        self.moderator=moderation.Moderator(self)
        self.review=recall.Review(self,lambda:Pool(self))
        self.transport.moderator=self.moderator
        self.browse=public_feed.Feed(self)
        relations=self.directory.relations
        contacts={uid:dict(name=label,avatar=self.directory.avatar(self.rooms[0],'u:'+uid))
                  for uid,label in relations.roster.items()}
        self.inbox=private_inbox.Inbox(self,contacts,lambda:Pool(self))
        self.transport.inbox=self.inbox
        # Complete interrupted erasures before either worker starts. Preferences
        # have no timestamp, so never clear them again after the inbox commit.
        with closing(_conn(self.path)) as db:
            for uid,ts in cards.cutoffs(db).items():
                if self.inbox._cutoff(uid)<ts:
                    relations.forget(uid,person._rooms_of(db,uid))
                    self.inbox.forget(uid,ts)
                # Timeline persistence follows the inbox commit and can fail separately.
                self.timeline.forget(uid,ts)
        self.inbox.start()
        self.live.start()
        if capabilities.for_app(self).workshop:
            self._open_dev()
        from . import avatars
        for target in (self._listen,self.forge.run,self._watch,self._discover,self._reviews,self.browse.run,self._background,self.moderator.run,self.review.run,lambda:media_repair.worker(self),card_worker.Worker(self,NotePool,_conn).run,lambda:avatars.worker(self)):
            t=threading.Thread(target=target,daemon=True)
            t.start()
            self.threads.append(t)

    # --- W2 self-development -------------------------------------------------
    def _open_dev(self):
        """Create the workshop and start the dev agent for a live binding.

        Later work orders wire chat tools (build, dev_status, ws_<name>), the
        workbench page and the settings form to studio.workshop / studio.dev;
        until then the defaults in luo/devagent.py apply."""
        from . import devagent, workshop
        def generate(system,messages,*,max_output_tokens,timeout,line=None,cached=False):
            pool=Pool(self)
            return pool.develop(system,messages,max_output_tokens=max_output_tokens,timeout=timeout,
                                **({'cached':True} if cached else {}),**({'line':line} if line is not None else {}))
        def lines(refresh=None):
            # Explicit False reads only the cache. Opening the selector may refresh it.
            return Pool(self).dev_lines(refresh=bool(refresh),cached=refresh is False)
        def facts(line):
            return Pool(self).dev_line_facts(line)
        def services(info):
            # --- W6b: the dev agent's QQ calls go through the broker with a development context.
            return {'qq':lambda action,params:self._dev_qq(action,params,info), 'people':self._dev_people}
        try:
            self.workshop=workshop.Workshop(self.home)
            self.dev=devagent.DevAgent(self.workshop,generate=generate,generate_cached=partial(generate,cached=True),
                ledger=devagent.DevLedger(self.home/'dev'/'ledger.json'),services=services,
                harness_root=ROOT,docs=lambda q:self.forge.docs(q,8),
                lines=lines if hasattr(Pool,'dev_lines') else None,
                facts=facts if hasattr(Pool,'dev_line_facts') else None, places=self._dev_places)
            self.dev.preview_broker=self._broker()
            self._open_workshop_page()  # --- W6b
            self.dev.start()
            from .listeners import Listeners
            self.listeners=Listeners(self,self.workshop)
            self.listeners.start()
            self.threads.append(self.listeners.thread)
        except Exception:
            # The chat side must come up even if the workshop cannot (no git, odd directory state).
            self.workshop=self.dev=None
            self.alarm=self.alarm or 'workshop'
    # --- end W2 ----------------------------------------------------------------

    # --- W6b workshop page -----------------------------------------------------
    WS_DEV_RANGES={'dev_tokens':(0,20_000_000),'dev_max_steps':(5,200)}
    WS_TEXT_CAP=512*1024

    def _open_workshop_page(self):
        """Owner dev settings saved from the workbench, and the self-update flow."""
        try:
            saved=self._ws_dev_saved()
            if saved:self.dev.configure(saved)
        except Exception:
            pass
        self.updates=None
        if not capabilities.for_app(self).self_update:return
        try:
            from . import selfupdate
            self.updates=selfupdate.SelfUpdate(self.home,ROOT,idle=self._ws_idle,health=self.health,
                                              check=self.dev.check_patch)
            if hasattr(self.dev,'updates'):self.dev.updates=self.updates
            if hasattr(self.dev,'owner'):self.dev.owner=str(getattr(self,'july','') or '')
        except Exception:
            self.updates=None
            return
        self._ws_collect()
        t=threading.Thread(target=self._ws_update_loop,daemon=True,name='ws-update-loop')
        t.start()
        self.threads.append(t)

    def _ws_idle(self):
        """True when no chat turn is queued or running (group and private)."""
        try:
            for part in (self.live,self.inbox):
                if part is None:continue
                if hasattr(part,'busy'):
                    if part.busy():return False
                elif getattr(part,'_pending',None) or getattr(part,'_queues',None):return False
            return True
        except Exception:
            return True

    def _ws_collect(self):
        """Pick up the supervisor's verdict; a rolled-back update becomes a dev job."""
        u=getattr(self,'updates',None)
        if u is None:return None
        try:
            entry=u.collect_result()
        except Exception:
            return None
        if entry and entry.get('outcome')=='kept' and self.dev:
            self.dev.chats.installed(entry)
        manual = entry and '手动回滚' in str(entry.get('reason') or '')
        if entry and entry.get('outcome')=='rolled_back' and not manual and self.dev:
            try:
                self.dev.submit('上次自我更新被自动回滚：'+(entry.get('reason') or entry.get('outcome') or '原因未记录')
                                +'。查清原因，修好后重新 propose_patch。',
                                origin={'kind':'selfupdate','patch':str(entry.get('patch_id') or '')},kind='build')
            except Exception:
                pass
        return entry

    def _ws_update_loop(self):
        while not self.halt.wait(30):
            try:
                self.updates.tick()
            except Exception:
                pass
            self._ws_collect()
            try:
                self._ws_redo(self.updates.advance(getattr(self.dev,'owner_asked',None)))
            except Exception:
                pass

    def _ws_redo(self,patch_id):
        """A patch made before another one went live would undo that one. It was refused; its job makes it again."""
        from . import selfupdate
        record=self.updates.status(patch_id) if patch_id else {}
        if record.get('state')=='refused' and str(record.get('reason')).startswith(selfupdate.STALE) and self.dev:
            self.dev.redo_patch(patch_id)
        elif record.get('state')=='check_failed' and self.dev:
            self.dev.redo_patch(patch_id,record['reason'])

    def _broker(self):
        return getattr(getattr(self,'forge',None),'qq',None)

    def _dev_qq(self,action,params,info):
        """Bind reads to the job initiator. A background job has no active write target."""
        broker=self._broker()
        if broker is None:
            return {'status':'unavailable','message':'QQ 连接尚未启动'}
        ctx={'kind':'private','room':'','peer':'','message':'','bot':str(getattr(self,'bot','') or '')}
        from . import qq_policy
        if type(action) is str and qq_policy.is_read(action):
            origin=(info or {}).get('origin') or {}
            if origin.get('kind') in ('group','private'):
                ctx['peer']=str(origin.get('peer') or '')
                if origin.get('kind')=='group':
                    ctx['kind']='group'
            elif origin.get('kind')=='workbench' and origin.get('via')!='phone':
                ctx['peer']=str(getattr(self,'july','') or '')
        alive=lambda:not self.stop.is_set() and not self.halt.is_set()
        return broker.execute(action,params,ctx,guard=alive,external_read=bool((info or {}).get('external_read')))

    def _ws_dev_path(self):
        return self.home/'dev'/'dev-settings.json'

    def _ws_dev_clean(self,patch,strict=True):
        check(type(patch) is dict and patch and not set(patch)-{'dev_enabled','dev_tokens','dev_max_steps'})
        clean={}
        for key,value in patch.items():
            if key=='dev_enabled':
                ok=type(value) is bool
            else:
                lo,hi=self.WS_DEV_RANGES[key]
                ok=type(value) is int and lo<=value<=hi
            if ok:clean[key]=value
            elif strict:
                raise Problem('总开关须为开或关' if key=='dev_enabled' else
                              '每日额度须为 0 到 2000 万' if key=='dev_tokens' else '每个任务步数须为 5 到 200')
        return clean

    def _ws_dev_saved(self):
        path=self._ws_dev_path()
        if not path.is_file() or path.is_symlink():
            return {}
        try:
            data=json.loads(path.read_text('utf8'))
            return self._ws_dev_clean(data,strict=False) if type(data) is dict and data else {}
        except (ValueError,OSError,Problem):
            return {}

    def _ws_confirm(self,request_id,allow,scope=None):
        broker=self._broker()
        check(broker is not None,'QQ 连接尚未启动',409)
        check(type(request_id) is str and type(allow) is bool and scope in (None,'all'))
        pending=broker.snapshot().get('requests',[])
        row=next((r for r in pending if r.get('id')==request_id),None)
        check(row and broker.confirm(request_id,allow,scope),'此请求已处理或已失效',409)
        if self.dev:
            action=row['action']
            ids={request_id}
            if allow and (scope or row.get('scope_id'))=='all':
                ids.update(r['id'] for r in pending if r['action']==action)
            remaining=any(r.get('action')==action for r in broker.snapshot().get('requests',[]))
            self.dev.grant_decided(action,ids,allow,remaining)

    def _ws_revoke(self,action,scope):
        broker=self._broker()
        check(broker is not None,'QQ 连接尚未启动',409)
        check(type(action) is str and type(scope) is str and len(action)<=80 and len(scope)<=28)
        check(broker.revoke(action,scope),'此权限已撤销',409)

    def _ws_dev_save(self,clean):
        path=self._ws_dev_path()
        path.parent.mkdir(parents=True,exist_ok=True,mode=0o700)
        check(not path.is_symlink(),'数据路径无效')
        atomic(path,raw({**self._ws_dev_saved(),**clean}))
        self.dev.configure(clean)

    def _ws_hooks(self,ws):
        from .workshop import WorkshopError
        names=set()
        try:
            active=ws._load_active().get('hooks',{})
        except Exception:
            active={}
        names.update(active)
        try:
            for item in ws.list_files('hooks'):
                parts=item['path'].split('/')
                if len(parts)==2 and parts[1].endswith('.py') and re.fullmatch(r'[a-z][a-z0-9_]{1,39}',parts[1][:-3]):
                    names.add(parts[1][:-3])
        except Exception:
            pass
        hooks=[]
        for name in sorted(names):
            entry=active.get(name)
            try:history=ws.hook_history(name)
            except Exception:history=[]
            try:
                source=(ws._snapshot_source('hooks',name,entry)[1].decode('utf-8','replace') if entry
                        else ws.read_file('hooks/'+name+'.py'))
                about=(ast.get_docstring(ast.parse(source)) or '').split('\n',1)[0]
            except (SyntaxError,ValueError,RecursionError,WorkshopError):
                about=''
            hooks.append(dict(name=name,path='hooks/'+name+'.py',active=bool(entry),
                              about=about,at=history[-1].get('at','') if history else '',
                              version=int(entry.get('version') or 0) if entry else 0,history=history,
                              **(ws.listener_fields(name,entry) if entry else
                                 {k: history[-1][k] for k in ('title','paused') if history and k in history[-1]})))
        return hooks

    def _ws_updates(self):
        u=getattr(self,'updates',None)
        busy=dict(getattr(self,'_ws_busy',{}))
        notes=dict(getattr(self,'_ws_notes',{}))
        patches=[]
        try:
            records=u.all_records() if u is not None else {}
        except Exception:
            records={}
        for meta in (self.dev.patches() if self.dev else [])[-40:]:
            item={k:meta.get(k) for k in ('id','reason','files','needs_owner','at','created_at')}
            item['job']=meta.get('job_id') or meta.get('job')
            if u is not None:
                record=records.get(meta.get('id')) or {}
                test=record.get('test') or {}
                if record.get('check_digest')==record.get('digest') and record.get('check'):
                    item['check']=record['check']
                item.update(state=record.get('state',''),state_reason=str(record.get('reason') or '')[:600],
                            release=record.get('release',''),
                            test={k:test.get(k) for k in ('passed','failed')} if test else None)
            item['busy']=busy.get(meta.get('id'),'')
            item['note']=notes.get(meta.get('id'),'')
            patches.append(item)
        if u is None:
            return dict(available=False,patches=patches)
        try:
            pending=[dict(x,diff=str(x.get('diff',''))[:200_000]) for x in u.pending()]
            history=list(u.history())[-40:]
        except Exception:
            return dict(available=False,patches=patches)
        restart=self._restart_info()
        return dict(available=True,pending=pending,history=history,patches=patches,restart=restart)

    def _ws_limits(self):
        try:
            from . import limits
        except ImportError:
            return dict(available=False)
        try:
            return dict(available=True,values=limits.of(self.home),ranges=limits.describe())
        except Exception:
            return dict(available=False)

    def _ws_state(self,opened=()):
        ws,dev=self.workshop,self.dev
        broker=self._broker()
        out=dict(available=bool(ws and dev),now=int(time.time()),qq=broker.snapshot() if broker else None,
                 limits=self._ws_limits(),overlay_default='',
                 files=dict(available=bool(ws and dev and dev_files.reader()),items=[]))
        if not out['available']:
            out['reason']=('还没有完成 QQ 接入，工坊会在接入后启动。' if not getattr(self,'plan',None)
                           else '学习功能启动失败，请检查数据目录和 git。')
            from .dev_ledger import DevLedger
            out.update(chats=[],spend=DevLedger(self.home/'dev'/'ledger.json').spend())
            out['updates']=dict(available=False,patches=[])
            return out
        snap=dev.snapshot(opened)
        jobs=snap.get('jobs',[])[-60:]
        tools=[]
        for tool in ws.list_tools():
            tool=dict(tool,path='tools/'+tool['name']+'.py')
            try:tool['history']=ws.history(tool['name'])
            except Exception:tool['history']=[]
            tools.append(tool)
        incidents=[]
        for item in ws.incidents()[-50:]:
            args=json.dumps(item.get('args'),ensure_ascii=False,default=str)
            incidents.append(dict({k:item.get(k) for k in ('id','at','tool','version','ctx_kind','resolved')},
                                  error=str(item.get('error') or '')[:2000],args=args[:1200]))
        try:files=ws.list_files()[:600]
        except Exception:files=[]
        out['files']['items']=files
        out.update(chats=snap.get('chats',[]),spend=snap.get('spend'),
                   jobs=jobs,budget=snap.get('budget'),settings=snap.get('settings'),worker=snap.get('worker'),
                   repairs=snap.get('repairs',[]),needs_human=snap.get('needs_human',[]),
                   tools=tools,hooks=self._ws_hooks(ws),incidents=incidents,
                   overlay=ws.overlay(),overlay_cap=6000,updates=self._ws_updates())
        return out

    def _ws_background(self,patch_id,label,work):
        """Approving runs the full test suite and deploying installs a release: neither may hold the page lock."""
        busy=self.__dict__.setdefault('_ws_busy',{})
        notes=self.__dict__.setdefault('_ws_notes',{})
        check(patch_id not in busy,'此更新正在处理，请稍候',409)
        busy[patch_id]=label
        notes.pop(patch_id,None)
        def run():
            try:work()
            except Exception as exc:notes[patch_id]=(str(exc) or type(exc).__name__)[:300]
            finally:busy.pop(patch_id,None)
        t=threading.Thread(target=run,daemon=True,name='ws-update')
        self.__dict__.setdefault('_ws_threads',[]).append(t)
        t.start()

    def _ws_deploy(self,patch_id):
        record=getattr(self.updates,'check_ready',self.updates.status)(patch_id)
        if record.get('state')=='ready' and not record.get('check_error'):
            self.updates.deploy(patch_id)
        self._ws_redo(patch_id)

    def _ws_approve_and_deploy(self,patch_id,**preview):
        record=self.updates.approve(patch_id,True,**preview)
        if (record or {}).get('state')=='ready' and not record.get('check_error'):
            self.updates.deploy(patch_id)
        self._ws_redo(patch_id)

    def _dev_places(self):
        return dict(groups=[dict(id=room, name=self.directory.roster.get(room,{}).get('name')
                                 or self.aliases.get(room) or '') for room in self.rooms])

    def _dev_people(self, room, q):
        if room not in self.rooms:
            return dict(ok=False,error='找不到这个群')
        directory=self.directory
        members=directory.roster.get(room,{}).get('members',{})
        # Read only the local names and owner-entered labels for this selected group.
        labels={}
        display={}
        path=getattr(self,'path',None)
        if path and path.is_file():
            with closing(storage.connect(path.as_uri()+'?mode=ro',uri=True,timeout=2)) as db:
                for sql, params, is_card in (
                    ("SELECT uid,name FROM display_names WHERE room=?", (room,), True),
                    ("SELECT uid,alias FROM aliases WHERE room=?", (room,), False),
                    ("SELECT uid,value FROM person_shared WHERE field IN ('name','call')", (), False)):
                    try:
                        for uid, name in db.execute(sql,params):
                            if uid in members:
                                labels.setdefault(uid,[]).append(name)
                                if is_card:
                                    display[uid]=name
                    except sqlite3.OperationalError as err:
                        if 'no such table' not in str(err):
                            raise  # Older databases may lack one of these tables.
        people=[]
        term=q.strip().casefold()
        for uid, info in sorted(members.items()):
            nick=presentation.clean(info.get('nickname'))
            card=presentation.clean(display.get(uid) or info.get('card') or info.get('name'))
            role=presentation.clean(info.get('role'))
            relations=directory.relations
            known=relations.roster.get(uid,'')
            address=relations.preferences(room,uid).get('address','') if uid!=directory.bot else ''
            if term and not any(term in presentation.clean(name).casefold()
                                for name in [nick,card,info.get('name'),info.get('card'),known,address,
                                             *labels.get(uid,[])]):
                continue
            item=dict(user_id=uid,name=nick or card or known)
            if card:
                item['card']=card
            if role:
                item['role']=role
            people.append(item)
        return dict(ok=True,people=people[:20],total=len(people))

    def _workshop_action(self,route,p):
        from .devagent import DevError
        from .dev_chats import ChatError
        from .phones import PHONE_VIEWER
        from .workshop import WorkshopError
        opened=p.get('open') or []
        check(type(opened) is list and len(opened)<=5 and all(type(x) is str and len(x)<=40 for x in opened))
        if route=='ws-state':
            return _poll_reply(p, self._ws_state(set(opened)))
        ws,dev=self.workshop,self.dev
        if route in ('ws-grant','ws-revoke'):
            if route=='ws-grant':
                self._ws_confirm(p.get('request_id'),p.get('allow'),p.get('scope'))
                message='已授权，直到你撤销为止' if p.get('allow') else '已拒绝'
            else:
                self._ws_revoke(p.get('action'),p.get('scope'))
                message='已撤销授权'
            return dict(self._ws_state(set(opened)),message=message)
        if route=='ws-limits':
            try:from . import limits
            except ImportError:raise Problem('处理限制尚未就绪',409) from None
            check(type(p.get('patch')) is dict and p['patch'])
            try:limits.save(self.home,p['patch'])
            except ValueError as err:raise Problem('上限超出范围：'+str(err)[:120]) from None
            return dict(self._ws_state(set(opened)),message='已保存，下一轮对话起生效')
        if route=='ws-hear':
            check(type(p.get('sound')) is bytes,'需要录音')
            with self.mutex:line=hearing.picked(self)
            check(line,'请先选择语音识别服务。',409)
            from .voice_text import clean
            return dict(text=clean(hearing.transcribe(self,line,p['sound'],60,'wav'),4000))
        if route=='ws-upload':
            check(dev_files.reader(),'还不能传文件',409)
        check(ws and dev,'学习功能未启动',409)
        viewer='phone' if p.get('viewer') is PHONE_VIEWER else 'mac'
        try:
            if route=='ws-upload':
                handler=p.get('upload')
                check(isinstance(handler,Handler),'需要文件名')
                return handler._upload(dev.chats.uploads)
            if route=='ws-upload-state':
                return dev.chats.uploads.states(p.get('ids'))
            if route=='ws-upload-drop':
                return dev.chats.uploads.drop(p.get('id'))
            if route=='ws-chat':
                return _poll_reply(p, dev.chats.page(p.get('id'),p.get('before')))
            if route=='ws-chat-open':
                return dict(id=dev.chats.lookup(p.get('about')))
            if route=='ws-chat-send':
                return dev.chats.send(p.get('text',''),files=p.get('files',[]),id=p.get('id'),about=p.get('about'),
                                      line=p.get('line',...),via=viewer,later=p.get('later',False),
                                      request_id=p.get('request_id'),question_n=p.get('question_n'))
            if route=='ws-chat-queue':
                return dev.chats.queue(p.get('id'),p.get('n'),p.get('op'))
            if route=='ws-chat-lines':
                check(type(p.get('refresh',False)) is bool)
                return dict(lines=dev.chats.lines(refresh=True) if p.get('refresh') else dev.chats.lines())
            if route in ('ws-chat-stop','ws-chat-delete','ws-chat-rename','ws-chat-line'):
                if route=='ws-chat-line':
                    check('line' in p,'请选择模型线路')
                    dev.chats.change(p.get('id'),'line',p['line'])
                elif route=='ws-chat-rename':dev.chats.change(p.get('id'),'rename',p.get('title'))
                elif route=='ws-chat-stop':dev.chats.change(p.get('id'),'stop')
                else:dev.chats.change(p.get('id'),'delete')
                return dict(ok=True)
            if route in ('ws-spend-cap','ws-spend-more'):
                if route=='ws-spend-cap':
                    usd=p.get('usd')
                    check(type(usd) in (int,float) and 0<=usd<=100 and round(usd,2)==usd,
                          '请填写 0 到 100 之间的金额，最多两位小数')
                    dev.ledger.set_cap(usd)
                else:
                    dev.ledger.more()
                dev._wake_budget()
                return dict(ok=True)
            if route=='ws-file':
                path=string(p.get('path'),300)
                text=ws.read_file(path)
                return dict(path=path,text=text[:self.WS_TEXT_CAP],clipped=len(text)>self.WS_TEXT_CAP)
            if route=='ws-patch':
                found=dev.patch(p.get('id'))
                diff=str(found.get('diff',''))
                return dict(id=found['id'],reason=found.get('reason',''),files=found.get('files',[]),
                            diff=diff[:self.WS_TEXT_CAP],clipped=len(diff)>self.WS_TEXT_CAP)
            if route=='ws-submit':
                job=dev.submit(string(p.get('goal'),4000),origin=dict(kind='workbench',**({'via':'phone'} if p.get('viewer')=='phone' else {})))
                message='已交给她，任务 '+job
            elif route=='ws-bonus':
                tokens=p.get('tokens')
                check(type(tokens) is int and 0<=tokens<=20_000_000,'临时额度应在 0 到 2000 万 token 之间')
                dev.add_bonus(tokens)
                message='今天的自我迭代额度已临时加 %s token，明天恢复常规上限' % format(tokens,',') if tokens else '已撤销今天的临时加额'
            elif route=='ws-retry':
                check(type(p.get('id')) is str and dev.retry(p['id'],viewer=viewer),'此任务正在进行或不存在',409)
                message='已重新排队，马上开始'
            elif route=='ws-repair':
                sig,op=p.get('signature'),p.get('op')
                check(type(sig) is str and len(sig)<=200 and op in ('retry','resolve'))
                if op=='retry':
                    check(dev.reset_repair(sig),'找不到此修复记录',409)
                    dev.scan_incidents()
                    message='已重置次数，她会再修一次'
                else:
                    check(dev.drop_repair(sig),'找不到此修复记录',409)
                    message='已标为处理完，不再自动修'
            elif route=='ws-incident':
                iid=p.get('id')
                check(type(iid) is str and len(iid)<=80 and ws.resolve_incident(iid),'此故障已处理或不存在',409)
                message='已标为处理完'
            elif route=='ws-rollback':
                u=getattr(self,'updates',None)
                check(u is not None,'恢复功能尚未就绪',409)
                try:
                    out=u.rollback_now()
                except ValueError as err:
                    raise Problem(str(err),409) from None
                message=('看门狗正在退回 '+out['to']+'，约半分钟后恢复' if out['mode']=='probation'
                         else '正在退回上一版 '+out['to']+'，约一分钟后恢复；页面会短暂打不开')
            elif route=='ws-cancel':
                check(type(p.get('id')) is str and dev.cancel(p['id']),'此任务已结束或不存在',409)
                message='已取消；正在进行的一步做完就停'
            elif route in ('ws-revert','ws-enable'):
                name,version,kind=p.get('name'),p.get('version'),p.get('kind','tool')
                check(type(name) is str and kind in ('tool','hook') and (version is None or type(version) is int and 0<=version<=100000))
                if route=='ws-enable':
                    result=ws.enable(kind,name)
                else:
                    result=(ws.revert if kind=='tool' else ws.revert_hook)(name,version)
                check(result.get('ok'),str(result.get('output') or '未恢复')[:200],409)
                message=('已暂停' if result.get('paused') else '已启用' if route=='ws-enable' else '已下架' if result.get('version')==0
                         else '已回退到 v'+str(result['version']))
            elif route=='ws-overlay':
                text=p.get('text')
                check(type(text) is str and len(text)<=6000 and '\x00' not in text,'补充准则最多 6000 字')
                ws.set_overlay(text)
                message='已保存，她下一轮就按新的准则来'
            elif route=='ws-dev-config':
                self._ws_dev_save(self._ws_dev_clean({k:v for k,v in p.items() if k not in ('room','open')}))
                message='已保存'
            elif route=='ws-all':
                # One switch: her tools and QQ actions, what waits in the background, and what is being made now.
                on=p.get('on')
                check(type(on) is bool)
                f=getattr(self,'forge',None)
                if f:f.configure(on,f.data['limit'])
                self._ws_dev_save(dict(dev_enabled=on))
                if not on:
                    for job in dev.status():
                        if job.get('state') in ('queued','running','waiting_grant'):dev.cancel(job['id'])
                    for cid,chat in list(dev.chats.all.items()):
                        if chat['state'] in ('working','waiting_grant'):dev.chats.change(cid,'stop')
                message='已启用' if on else '已全部停用'
            elif route=='ws-restart':
                u=getattr(self,'updates',None)
                check(u is not None,'重新启动功能尚未就绪',409)
                check(not u.on_probation(),'正在检查新版本的运行情况，请在 10 分钟后再重新启动',409)
                waiting=(u.restart_info() or {}).get('waiting')
                u.restart_now()
                message=('正在重启进入新版本，约半分钟后恢复；看门狗会观察 10 分钟' if waiting
                         else '正在重启，约半分钟后恢复')+('；正在想的回复这次会放弃' if not self._ws_idle() else '')
            elif route in ('ws-update-request','ws-update-approve','ws-update-deploy'):
                u=getattr(self,'updates',None)
                check(u is not None,'代码更新功能尚未就绪',409)
                patch_id=p.get('patch_id')
                check(type(patch_id) is str and re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,79}',patch_id))
                state=u.status(patch_id).get('state')
                if route=='ws-update-approve':
                    allow=p.get('allow')
                    check(type(allow) is bool)
                    check(state=='waiting_owner','此更新已处理',409)
                    if allow:
                        digest=p.get('digest')
                        check(any(x['id']==patch_id and x.get('digest')==digest for x in u.pending()),
                              '请求内容已更改，请重新查看。',409)
                        preview=dict(digest=digest) if digest is not None else {}
                        self._ws_background(patch_id,'testing',lambda:self._ws_approve_and_deploy(patch_id,**preview))
                        message='已同意，正在跑全量测试；通过后自动安装，空闲时重启'
                    else:
                        u.approve(patch_id,False)
                        message='已拒绝，线上不变'
                elif route=='ws-update-request':
                    check(state in ('','tests_failed','install_failed','aborted',None),'此更新正在处理',409)
                    self._ws_background(patch_id,'testing',lambda:(u.request(patch_id),self._ws_redo(patch_id)))
                    message='已提交测试'
                else:
                    check(state=='ready','仅可安装已通过测试的更新',409)
                    self._ws_background(patch_id,'deploying',lambda:self._ws_deploy(patch_id))
                    message='正在安装；空闲时重启，看门狗观察 10 分钟，不过就自动回滚'
            else:
                raise Problem('不支持此操作',404)
        except ModelError:
            raise Problem('模型线路暂时不可用，请检查设置',409) from None
        except (DevError,WorkshopError,ChatError) as err:
            raise Problem(str(err)[:300] or '操作未完成',409) from None
        return dict(self._ws_state(set(opened)),message=message)
    # --- end W6b ---------------------------------------------------------------

    def _load_manual(self):
        path=self.home/'manual-controls.json'
        self.manual=dict(bioStopped=False,mediaPaused=False,onlineUntil=0)
        if not path.is_symlink():
            try:
                saved=json.loads(path.read_text('utf8'))
            except (OSError,ValueError):
                saved={}
            if isinstance(saved,dict):
                for key,default in self.manual.items():
                    value=saved.get(key)
                    if type(value) is type(default) and (key!='onlineUntil' or 0<=value<=253402300799):
                        self.manual[key]=value
        self.bio_state={'state':'stopped' if self.manual['bioStopped'] else 'idle'}
        self._bio_wake=threading.Event()

    def _save_manual(self,**patch):
        data=dict(self.manual,**patch)
        atomic(self.home/'manual-controls.json',raw(data))
        self.manual=data

    @property
    def online_until(self):
        return self.manual['onlineUntil']

    def _check_rest(self,now):
        fatigue.meter(self).state(now)
        if self.live:
            with self.live._cv:
                self.live._cv.notify_all()

    def _background(self):
        while not self.halt.is_set():
            with self.mutex:
                self._bio_wake.clear()
                run=(not self.halt.is_set() and self.controls['background']
                     and self.bio_state['state'] in ('idle','skipped'))
                if run:self.bio_state={'state':'working'}
            if run:
                result=biography.replay(self.path,self.directory.base/'search.sqlite',self.bot,self.rooms,
                    lambda:self.halt.is_set() or self.manual['bioStopped'] or not self.controls['background'])
                with self.mutex:
                    if self.manual['bioStopped']:
                        result=dict(result,state='stopped')
                    elif result['state']=='stopped':
                        result=dict(result,state='idle')
                    self.bio_state=result
            if self.halt.is_set():return
            self._bio_wake.wait(15)

    def moderation_state(self,room,uid):
        if room not in self.rooms or not self.live_allowed(room):return {}
        with closing(storage.connect(self.path.as_uri()+'?mode=ro',uri=True,timeout=1)) as db:
            return rhythm.state(db,room,uid,int(time.time()),self.settings['timezone'],self.online_until)

    def _status(self,state):
        self.wsstate=state

    def _listen(self):
        # Until the old sender was seen stopped, a listener on the tunnel's port is not to be trusted.
        while getattr(self.links,'compose',False) and not self.links.cleared:
            self._status('reconnecting')
            if self.halt.wait(1):return
        self.transport.run()

    def _watch(self):
        checks=changed=0
        since,patience=time.monotonic(),60
        while not self.halt.wait(1):
            if getattr(self,'timeline',None):self.timeline.flush_due()
            checks+=1
            if self.links and checks%8==0 and liveconfig.exists_unchanged(self.home,self.plan):
                now=time.monotonic()
                if self.transport.connected:since,patience=now,60
                try:
                    if getattr(self.links,'compose',False) and now-since>=patience:
                        # The tunnel stays up when the QQ container comes back with another address.
                        since,patience=now,min(600,patience*5)
                        self.links.renew()
                    else:
                        self.links.ensure(True)
                except Exception:
                    pass
            changed=changed+1 if liveconfig.binding(self.home,self.plan) is False else 0
            # On Windows other programs can disturb a single look at the file.
            if changed>(2 if capabilities.runtime(self) else 0) or (self.links and not self.links.handover_valid()):
                self.halt.set()
                self._bio_wake.set()
                self.live.revoke()
                self.wiring='changed'
                return

    def _reviews(self):
        if not isinstance(self.album,emoji_library.Library):return
        while not self.halt.wait(12):
            if self.manual['mediaPaused']:continue
            try:
                if emoji_library._idle(self):
                    self.album.fill_looks(lambda: not self.manual['mediaPaused'] and not self.halt.is_set()
                                          and not self.stop.is_set() and emoji_library._idle(self))
                    if not self.manual['mediaPaused'] and emoji_library._idle(self):self.album.trim()
                emoji_library.recognize_batch(self,Pool)
            except (OSError,ValueError,KeyError,ModelError,sqlite3.Error):continue

    def _discover(self):
        while not self.halt.wait(15):
            sources=self.settings['sources']
            if not sources or self.paused or not self.transport.connected:
                continue
            try:
                with closing(storage.connect(self.path,timeout=2)) as db, db:
                    self.feed_state=discovery.tick(db,int(time.time()),sources)
            except (sqlite3.Error,ValueError,OSError):
                self.feed_state={'state':'failed'}

    def live_allowed(self,room):
        return bool(self.plan and not self.stop.is_set() and not self.halt.is_set() and
                    not self.paused and room in self.rooms and self.modes.get(room)!='mute'
                    and (not self.links or self.links.handover_valid())
                    and liveconfig.exists_unchanged(self.home,self.plan))

    def private_ready(self):
        return bool(self.plan and self.directory and not self.paused and self.transport.connected
                    and not self.stop.is_set() and not self.halt.is_set()
                    and self.inbox and self.inbox.binding_current() and liveconfig.exists_unchanged(self.home,self.plan)
                    and (not self.links or self.links.handover_valid()))

    def private_allowed(self,uid):
        return bool(self.private_ready() and self.inbox.contact_allowed(uid))

    def shared_topics(self,uid):
        return self.directory.relations.shared(uid) if self.private_allowed(uid) else []

    def share_allowed(self,room):
        return bool(self.live_allowed(room) and self.modes.get(room,'auto')=='auto'
                    and self.settings['share'] and self.settings['shareDaily']
                    and (self.settings['sources'] or self.browse.active))

    def engine(self,room,db):
        s=character.settings(self)
        with db:
            rhythm.set_schedule(db,s['schedule'])
        cfg=Config(self.bot,frozenset({room}),name=s['name'],timezone=s['timezone'],
                   persona=s['persona'],bridge_rate=s['bridge']/100,join_rate=s['join']/100,
                   relationship=s['relationship'],reply_length=s['replyLength'],tastes=s['tastes'],
                   follow_seconds=s['followSeconds'],public_daily=s['shareDaily'],
                   curiosity=s['curiosity'],adapt=s['auto'],july=self.july,
                   direct_only=self.modes.get(room)=='direct')
        result=Engine(db,cfg,Harness(db,room,Pool(self)),album=self.album,
                      resolve_image=self.transport.resolve_image,
                      resolve_quote=lambda r,mid:presentation.quoted(db,r,mid) if r==room else b'')
        result.controls=controls.visible(self.controls)
        result.moderator=self.moderator
        result.studio=self
        result.online_until=self.online_until
        result.local_media=True
        result.relations=self.directory.relations
        result.public=self.browse
        return result

    def limits(self):
        """The platform's name and the abilities it lacks. None on a Mac, which has them all."""
        return capabilities.limits(self)

    def health(self, *, readiness=False):
        code=self.wiring
        if not readiness and self.plan and not liveconfig.exists_unchanged(self.home,self.plan):
            code='changed'
        connected=bool(self.transport and self.transport.connected and code=='ready' and not readiness)
        limits=self.limits()
        details={} if limits is None else {'platform':limits[0],'unavailable':limits[1]}
        if hasattr(self,'characters') and self.characters.note:
            details['characterHealth']=self.characters.note
        return dict(app='ALuo',version=__version__ if capabilities.for_app(self).supervisor_binding else VERSION,fenced=fenced(),wiring=code,connected=connected,
                    connection=self.wsstate,paused=self.paused,groups=len(self.rooms),
                    enabled=sum(self.modes.get(r)!='mute' for r in self.rooms),**details)

    def _current(self,room):
        db=self.live.reader
        current=self.live.snapshot(room)
        known=self.directory.enrich(db,room,current)
        for line in current['lines']:  # Her own copy is cleared with the pictures others sent.
            if line['side']=='self' and not line.get('images'):
                line['images']=emoji_library.sent(self,line.get('body',''))
        if getattr(self,'timeline',None):
            self.timeline.group(room,current,db,known)
        return current

    def _home_peek(self,room):
        if not self.live:return dict(turns=[])
        lines=self._current(room)['lines']
        # Match ui-home's spoken(): group consecutive eligible bubbles before
        # limiting turns, and resolve causes against the entire visible window.
        fields=('mid','side','kind','ts','cause','trigger','recalled','body','text','images','parts','avatar','name')
        def project(line):
            return {k:line[k] for k in fields if k in line}
        by_id={line['mid']:line for line in lines}
        turns=[]
        for line in lines:
            if (line['side']!='self' or line['kind']=='history' or line.get('recalled')
                    or not (line.get('body') or line.get('images'))):
                continue
            cause=line.get('cause') or line.get('trigger') or ''
            last=turns[-1] if turns else None
            if last and cause and last['cause']==cause and line['ts']-last['ts']<120:
                last['lines'].append(project(line))
                last['ts']=line['ts']
                continue
            turn=dict(cause=cause,ts=line['ts'],lines=[project(line)])
            if cause in by_id:turn['from']=project(by_id[cause])
            turns.append(turn)
        return dict(turns=sorted(turns,key=lambda t:-t['ts'])[:6])

    def state(self,room):
        now=int(time.time())
        rooms=[]
        current=None
        recent=[]
        feeling=dict(kind='',mood='')
        if self.live:
            db=self.live.reader
            for r in self.rooms:
                info=self.live.summary(r)
                last=memory.first(db,'SELECT substr(body,1,88) AS body,side,ts,mid FROM lines WHERE room=? ORDER BY ts DESC,seq DESC LIMIT 1',r)
                if last and getattr(self,'timeline',None) and self.timeline.withdrawn(r,None,last['mid']):
                    last['body']='消息已撤回'
                rooms.append(dict(info,**self.directory.group(r,self.aliases.get(r,'')),
                                  mode=self.modes.get(r,'auto'),
                                  preview=emoji_library.unnamed(last.get('body','')) if last.get('side')=='self' else last.get('body',''),
                                  latest=last.get('ts',0),side=last.get('side','')))
            rooms.sort(key=lambda x:x['last'] or x['latest'],reverse=True)
            selected=room if room in self.rooms else rooms[0]['room']
            current=self._current(selected)
            if getattr(self,'timeline',None):
                for item in rooms:
                    if item['room']==selected and current['lines']:
                        last=current['lines'][-1]
                        if last.get('recalled') or last.get('parts') and not last.get('body'):
                            item['preview']=last['parts'][0]['label']
                            item['latest']=last['ts']
                            # The label names who it was. Her name belongs only before her own words.
                            item['side']='system' if last.get('recalled') else last['side']
            current['moderation']=self.moderator.status(selected)
            try:
                current['cooldowns']=[dict(kind=r['kind'],until=r['until_ts']) for r in memory.rows(db,
                    "SELECT kind,until_ts FROM idle WHERE room=? AND until_ts>? ORDER BY kind",selected,now)]
            except sqlite3.Error:
                current['cooldowns']=[]
            current['evolution']=evolution.status(db,selected,now)
            bio=self.bio_state['state']
            stopping=self.manual['bioStopped']
            current['backgroundStats']=dict(self.bio_state,state='stopped' if stopping else bio,
                canRun=not self.halt.is_set() and self.controls['background'] and bio!='working',
                canStop=not self.halt.is_set() and not stopping and bio in ('idle','skipped','working'))
            current['backgroundStats'].update(dict(zip(('members','facts'),db.execute("""SELECT count(DISTINCT uid),count(*) FROM biography
                 WHERE room=? AND hidden=0 AND summary<>'' AND ts<=? AND expires>?""",(selected,now,now)).fetchone())))
            current['digest']=room_context.digest(db,selected,now,self.settings['timezone'])
            current['notes']=card_page.overview(db,selected,now,self.controls['mate'])
            recent=self.live.recent(now)
            feeling=rhythm.feeling(db,self.rooms,now)
        model_link=self.links.status() if self.links else None
        usage=Pool(self).usage(now,model_link)
        usage.update(resets_at=(now//86400+1)*86400,quiet=mate_live.quiet(usage))
        ops=memory.rows(self.meter,billing.OPERATIONS)
        until=self.online_until if self.online_until>now else 0
        if getattr(self,'without_node',False):
            paid=api_profiles.paid_route(self.home,self.controls)
            if paid:
                model_link.update(available=True,selected='api',activeModel=paid[0]['model'])
        # The installer compares /health with the prefix of its releases, so only the page gets the public number.
        result = dict(self.health(),version=__version__,owner_name=owner_info.name,owner_pronoun=owner_info.pronoun,owner=self.chats.owner_summary(),
                    forge=self.forge.snapshot(),modelLink=model_link,now=now,character=self.characters.worn(),settings=self.settings,relation=self.settings['relationship'],
                    providers=controls.configured(self.home,self.controls),hearing=hearing.choices(self),apiProfiles=controls.public_profiles(self.home,self.controls),
                    controls=controls.visible(self.controls),controlDefaults=controls.visible(controls.DEFAULTS),controlVersion=controls.version(self.controls),defaults=DEFAULTS,zones=ZONES,phases=SCHEDULE,rooms=rooms,current=current,
                    session=dict(lane=self.session['lane'],model=self.session.get('model','')),
                    fatigue=fatigue.meter(self).state(now),
                    mediaPaused=self.manual['mediaPaused'],onlineOverride=dict(until=until),
                    schedulePhase=rhythm.effective_phase(self.settings['schedule'],now,self.settings['timezone'],until),
                    usage=usage,recent=recent,feeling=feeling,operations=ops,feed=self.feed_state,alarm=self.alarm,
                    stickers=len(self.album._items) if self.album else 0,restart=self._restart_info(),
                    selfVoice=self_voice.view(self,voice.visible_persona(self.settings['persona'])),
                    phones=self.phones.summary() if getattr(self,'phones',None) else dict(on=False,state='off',count=0))

        setup = capabilities.for_app(self).setup
        return setup.public(self, result) if hasattr(setup, 'public') else result

    def _usage_history(self,count):
        end=(int(time.time())//86400+1)*86400
        start=end-count*86400
        return billing.history(self.meter,start,end,(card_worker.TASK,self_voice.TASK))

    def _restart_info(self):
        u=getattr(self,'updates',None)
        if u is None:return None
        try:
            return dict(u.restart_info(),busy=not self._ws_idle())
        except Exception:
            return None

    def _character_fields(self,fields):
        try:
            return validate_settings(self.settings,fields)
        except Problem:
            raise ValueError('invalid character settings') from None

    def _apply_character(self,item):
        patch={k:v for k,v in character.shared(item).items() if v!=self.settings[k]}
        if patch:
            self._write_settings(dict(validate_settings(self.settings,patch), name=item['name']),patch)
        elif self.settings['name']!=item['name']:
            self.settings=dict(self.settings,name=item['name'])

    def _save_settings(self,patch):
        s=validate_settings(self.settings,patch)
        check_persona(s['persona'],self.settings['persona'])
        if hasattr(self,'characters') and any(s[k]!=self.settings[k] for k in character.SHARED):
            try:
                return self.characters.edit_settings(s,lambda:self._write_settings(s,patch))
            except (OSError,ValueError):
                raise Problem('无法保存设置，请检查数据目录权限',500) from None
        Studio._write_settings(self,s,patch)

    def _write_settings(self,s,patch):
        seed_path=self.home/'voice-lines.json'
        save_seed='voiceLines' in patch
        save_prefs=bool(patch.keys()-{'voiceLines'})
        if save_seed:check(not seed_path.is_symlink(),'说法样本路径无效')
        if save_prefs:
            check(not self.config.is_symlink(),'偏好设置路径无效')
            prefs={k:v for k,v in s.items() if k not in ('voiceLines','usd')
                   and not (k=='relationship' and v==voice.RELATIONSHIP)}
            # Earlier releases require this exact name and reject unknown keys.
            prefs['name']=character.LEGACY_NAME
            prefs['moderation']={k:min(v,moderation.DEFAULTS[k]) for k,v in s['moderation'].items()}
            data=raw(prefs)
            atomic(self.config,data)
        counts_saved=limit_saved=False
        path=self.home/'daily-usd.json'
        try:
            if save_prefs:
                moderation.save_counts(self.home,data,s['moderation'])
                counts_saved=True
                if path.is_symlink():raise OSError()
                # Preserve the initial rate across token edits. Only an explicit
                # dollar edit may replace an existing (possibly damaged) file.
                if 'usd' in patch or not path.exists():
                    previous=path.read_bytes() if save_seed and path.exists() else None
                    atomic(path,raw(dict(usd=s['usd'])))
                    limit_saved=True
            if save_seed:
                emoji_library._write(seed_path,raw(dict(v=1,lines=s['voiceLines'])))
        except (OSError,ValueError):
            # Restore the last accepted preferences without reopening a replaced path.
            if save_prefs:
                if self._preferences is None:self.config.unlink()
                else:atomic(self.config,self._preferences)
                if limit_saved:
                    if previous is None:path.unlink()
                    else:atomic(path,previous)
                if counts_saved:moderation.save_counts(self.home,self._preferences,self.settings['moderation'])
            raise Problem('无法保存设置，请检查数据目录权限',500) from None
        if save_seed:
            # A turn still using the previous dict cannot repopulate this one.
            self._voice_lines_cache={}
        if save_prefs:self._preferences=data
        inbox = getattr(self, 'inbox', None)
        if inbox and s['timezone'] != self.settings['timezone']: inbox.keep_allowance()
        self.settings=s
        if inbox and patch.keys()-set(character.SHARED): inbox.keep_allowance()

    def action(self,route,p):
        check(type(p) is dict and not self.stop.is_set(),'服务已关闭',409)
        if route=='character-qq-state':
            check(not p)
            with self.mutex:
                return self.character_qq.snapshot()
        if route=='character-to-qq':
            with self.mutex:
                reason=character_qq.unavailable(self)
                check(not reason,reason,409)
                try:
                    return self.character_qq.submit(p)
                except ValueError:
                    raise Problem('请检查形象和头像图片') from None
        if route in ('characters','character-activate','character-save','character-create',
                     'character-delete','character-restore','character-put-picture','character-remove-picture'):
            with self.mutex:
                check(route=='characters' or not self.plan or liveconfig.exists_unchanged(self.home,self.plan),
                      '正在重新启动，请稍后再更改',409)
                if type(fields:=p.get('patch')) is dict and type(fields.get('persona')) is str:
                    check_persona(fields['persona'],*(c['persona'] for c in self.characters.items.values()))
                try:
                    return self.characters.action(route,p,self._apply_character,self.bot)
                except ValueError:
                    raise Problem('请检查填写的内容') from None
                except OSError:
                    raise Problem('无法保存设置，请检查数据目录权限',500) from None
        if route in ('update-check','update-start','update-state'):
            try:
                if route=='update-check':
                    check(not p or set(p)=={'force'} and p['force'] is True)
                    return self.official.check(force=bool(p),beta=self.controls.get('beta',False))
                if route=='update-start':
                    check(set(p)=={'version'} and type(p['version']) is str)
                    return self.official.start(p['version'],beta=self.controls.get('beta',False))
                check(not p)
                return self.official.state()
            except ValueError as error:
                raise Problem(str(error),409) from None
            except OSError:
                raise Problem('更新服务已断开，请稍后重试。',503) from None
        if route=='setup-state':return dict(setup=self.setup.state(),run=self.run_id)
        if route=='setup-connect':
            check(set(p)=={'url','token'})
            return self.setup.connect(p['url'],p['token'])
        if route=='setup-save':
            check(set(p)=={'owner','name','pronoun','groups','sole'})
            return self.setup.save(**p)
        if route=='setup-probe':return self.setup.probe()
        if route=='setup-finish':return self.setup.finish()
        if route=='setup-reset':return self.setup.reset()
        if route=='chat-choices':return self.chats.choices(p)
        if route=='chat-groups':return self.chats.choose_groups(p)
        if route=='chat-friend':return self.chats.friend(p)
        if route=='chat-owner':return self.chats.owner(p)
        room=p.get('room','')
        check(type(room) is str)
        name=forge.port(self)
        if route in ('forge-qq','forge-qq-confirm','forge-qq-revoke','forge-search'):
            pass  # QQ permissions and web search are not part of the workshop.
        elif name and (route.startswith('ws-') or route.startswith('forge-')):
            raise Problem(name+' 暂不支持工具工坊和自我更新', 409)
        if capabilities.for_app(self).supervisor_binding:
            setup = capabilities.for_app(self).setup
            if getattr(setup, 'pending', False) and (route=='api-profile' or route=='controls' and (
                    p.get('credentials') or setup.choice and type(p.get('controls')) is dict
                    and p['controls'].get('route')=='api')):
                return setup.model(self,p,own_service=route=='api-profile')
            if route in ('api-profile','profile-models','profile-test') or route=='model-options' and not self.links:
                raise Problem('请在 Windows 安装目录的设置命令中更换模型线路', 409)
            if route == 'controls' and p.get('credentials'):
                raise Problem('请在 Windows 安装目录的设置命令中更新凭据', 409)
        if route.startswith('forge-'):
            try:
                f=self.forge
                if route=='forge-qq':return dict(qq=f.qq.snapshot())
                if route=='forge-detail':return f.detail(p.get('id'))
                if route=='forge-docs':
                    q=p.get('q','')
                    check(type(q) is str and len(q)<=60)
                    return f.docs(q,len(snow_tools.ACTIONS))
                if route=='forge-run':
                    return dict(output=f.invoke(p.get('key'),p.get('version'),p.get('text'),preview=True))
                if route=='forge-config':
                    f.configure(p.get('enabled'),p.get('limit'))
                elif route=='forge-qq-confirm':
                    self._ws_confirm(p.get('id'),p.get('allow'),p.get('scope'))  # --- W6b: also wakes waiting dev jobs
                elif route=='forge-qq-revoke':  # --- W6b
                    self._ws_revoke(p.get('action'),p.get('scope'))
                elif route=='forge-search':f.set_search(p.get('enabled'))
                elif route=='forge-mend':f.mend(p.get('id'))
                elif route=='forge-retest':f.retest(p.get('id'))
                elif route=='forge-cancel':f.cancel_job(p.get('id'))
                elif route=='forge-now':f.run_now(p.get('id'))
                elif route=='forge-discover':f.discover()
                elif route=='forge-extend':f.from_studio(p)
                elif route=='forge-compile':f.from_studio(p,local=True)
                elif route=='forge-bonus':f.set_bonus(p.get('ceiling'))
                elif route=='forge-example':f.example(p)
                elif route=='forge-design':f.design(p)
                elif route=='forge-grant' and p.get('parent'):f.grant_driver(p.get('parent'),p.get('action'),p.get('enabled'),p.get('receipt',''),p.get('target',''))
                elif route=='forge-grant':f.grant(p.get('action'),p.get('enabled'),p.get('receipt',''))
                elif route=='forge-poke-mode':f.mode(p.get('mode'))
                elif route=='forge-revert':f.revert(p.get('key'),p.get('version'))
                elif route=='forge-request':f.request(p.get('key'),p.get('title'),p.get('spec'),p.get('examples'))
                else:raise Problem('不支持此操作',404)
                return self.state(room)
            except forge.Refused as err:
                raise Problem(str(err),409) from None
        if route.startswith('ws-'):  # --- W6b workshop page
            return self._workshop_action(route,p)
        if route=='lookup-check':
            check(self.inbox and self.controls['lookup']=='adaptive','请先启用按对话关系自动检索',409)
            uid=self.inbox.ids.get(p.get('contact')) if p.get('contact') else self.july
            check(uid in self.inbox.contacts and self.private_allowed(uid) and self.inbox._accepting,'私聊尚未启用或授权发生变化',409)
            valid=lambda:self.inbox._accepting and self.private_allowed(uid)
            tool=research.Tools(self,uid,int(time.time()),'',valid)
            rooms=tool.catalog()
            if p.get('day'):
                # How far back QQ itself can still be read. Counts only, no words.
                began=time.monotonic()
                try:out,note=tool.history(p['day'],scope=p.get('scope',0))
                except ValueError:raise Problem('日期或群聊无效')
                return dict(diary=sum(len(d['记了']) for d in out['日记']),lines=out.get('共有',0),
                            whole='共有' in out and '说明' not in out,asked=note.endswith('翻的'),seconds=round(time.monotonic()-began,1))
            result=tool.run([dict(op='recent',scope=0,hours=2)])
            check(tool.allowed(),'连接或授权已改变，请重查',409)
            return dict(verified=len(rooms),enabled=sum(self.live_allowed(r) for r in self.rooms),
                        hits=sum(len(step['result']) for step in result),
                        recent=sum(x['近一小时发言'] for x in rooms))
        if route in ('controls','model-options','api-profile','profile-models','profile-test','amend','forget','card','diary-clear','govern','release-mute','retire'):
            check(self.live and not self.halt.is_set() and liveconfig.exists_unchanged(self.home,self.plan),'请先检查接入',409)
            if route=='profile-models':
                check(self.links and type(p.get('id')) is str,'请先保存配置',409)
                with self.mutex:
                    check(p.get('version')==controls.version(self.controls) and
                          any(x['id']==p['id'] for x in self.controls['apiProfiles']),'设置已被更新，请刷新后再改。',409)
                    ident=p['id']
                    slot=next(x['slot'] for x in self.controls['apiProfiles'] if x['id']==ident)
                    import hashlib
                    receipt=hashlib.sha256(slot.encode()).hexdigest()[:24]
                try:
                    if getattr(self,'without_node',False):
                        return api_profiles.profile_models(self.home,ident,receipt)
                    response=self.links.rpc('profile-models/'+ident+'/'+receipt)
                    ids=[x for x in response['models'] if controls.api_profiles.model_id(x)]
                    return dict(models=ids[:250])
                except Exception:raise Problem('无法读取该接口的模型目录，可手填模型 ID。',503) from None
            if route=='profile-test':
                check(self.links and type(p.get('id')) is str,'请先保存配置',409)
                with self.mutex:
                    check(p.get('version')==controls.version(self.controls) and
                          any(x['id']==p['id'] for x in self.controls['apiProfiles']),'设置已被更新，请刷新后再改。',409)
                    slot=next(x['slot'] for x in self.controls['apiProfiles'] if x['id']==p['id'])
                    import hashlib
                    receipt=hashlib.sha256(slot.encode()).hexdigest()[:24]
                # One tiny request outside the chat ledger; the active profile is never switched.
                direct = self.home if getattr(self,'without_node',False) else None
                result=controls.api_profiles.run_test(self.links,p['id'],receipt,direct_home=direct)
                try:
                    record_op(self.meter,int(time.time()),'test','连接测试',
                              'ok' if result['ok'] else result['category'] or 'failed',0,0,0)
                except sqlite3.Error:pass
                return result
            if route=='model-options':
                check(self.links,'请先检查本机模型连接',409)
                try:return controls.options(self)
                except Exception:raise Problem('无法载入模型列表，请检查授权和连接。',503)
            if route in ('controls','api-profile'):
                check(p['version']==controls.version(self.controls),'设置已被更新，请刷新后再改。',409)
                before=self.controls
                if route=='controls':check(type(p.get('controls')) is dict)
                gated=route=='api-profile' or controls.client_change(before,p['controls'],p.get('credentials'))
                if gated:check(self.meter_gate.everything.acquire(blocking=False),'模型正在使用，稍后再保存。',409)
                saved=None
                try:
                    if route=='api-profile':
                        saved=controls.edit_profile(self,p)
                        if self.controls['route']=='subscription' or saved['id']!=self.controls['apiProfile']:
                            return saved
                    else:controls.save(self,p['controls'],p['version'],p.get('credentials'),p.get('manual',False))
                except controls.api_profiles.Error as err:raise Problem(str(err),409) from None
                except LookupError:raise Problem('请先填写所选 API 的密钥。',409) from None
                except ValueError:raise Problem('请检查供应商、密钥格式和模型名。',400) from None
                else:
                    if before['beta']!=self.controls['beta']:
                        self.official.invalidate()
                    if before['fatigue']!=self.controls['fatigue']:
                        self._check_rest(int(time.time()))
                    # Invalidate pending work before a queued request can see the new recipient.
                    if gated or any(before[k]!=self.controls[k] for k in controls.REVOKE_KEYS):
                        self.moderator.revoke()
                        self.live.revoke()
                        if self.inbox:self.inbox.revoke()
                        self.forge.invalidate()
                    return saved or dict(saved=True,version=controls.version(self.controls))
                finally:
                    if gated:self.meter_gate.everything.release()
            check(room in self.rooms,'群不可用',403)
            if route=='govern':
                check(type(p.get('enabled')) is bool)
                self.moderator.toggle(p['enabled'])
                self.live.revoke()
            elif route=='release-mute':
                check(self.moderator.release(room,string(p['id'],80)),'权限已更改，未解除禁言。',409)
            else:
                with closing(_conn(self.path)) as db,db:
                    if route=='diary-clear':cards.clear_diary(db,room)
                    elif route=='card':
                        db.execute("BEGIN IMMEDIATE")
                        touched=[]
                        speaker=string(p['speaker'],48)
                        uid=self.directory.uid(db,room,speaker)
                        check(uid,'此成员的资料已更改，请重新打开',409)
                        problem=card_page.change(db,room,uid,p.get('op'),p,int(time.time()),touched)
                        check(not problem,problem or '',409)
                    elif route in ('forget','amend'):
                        db.execute("BEGIN IMMEDIATE")
                        speaker=string(p['speaker'],48)
                        _,mapping,_=self.directory._people(db,room)
                        uid=next((u for u,k in mapping.items() if k==speaker and u!=self.bot),None)
                        if route=='forget':check(uid and biography.forget(db,room,uid,string(p['id'],48)),'此记录已过期或已更改',409)
                        else:check(uid and biography.amend(db,room,uid,p['value'],int(time.time()),p['previous']),'备注已更改或包含不宜保存的内容，请核对后重试',409)
                    else:
                        check(evolution.retire(db,room,string(p['id'],48),int(time.time())),'调整已变化',409)
                if route=='diary-clear':
                    from . import workshop_runs
                    workshop_runs.erase(self,room=room)
                if route=='card':
                    for target in dict.fromkeys(touched):
                        if target in self.rooms:self.live.revoke(target)
                else:self.live.revoke(room)
                if route in ('forget','amend','card'):return self.directory.member(self.live.reader,room,speaker,zone=self.settings['timezone'])
            return self.state(room)
        if route in ('inbox','private','private-switch','private-visit','browse','browse-refresh','browse-toggle'):
            check(self.live and not self.halt.is_set() and liveconfig.exists_unchanged(self.home,self.plan),'授权已变化',403)
            if route.startswith('browse'):
                if route=='browse-toggle':
                    check(p['id'] in self.browse.channels and type(p['enabled']) is bool)
                    self.browse.toggle(p['id'],p['enabled'])
                if route=='browse-refresh':self.browse.refresh()
                return self.browse.status()
            if not self.inbox and route=='inbox':return dict(enabled=False,limit=60,contacts=[])
            check(self.inbox and self.inbox.binding_current(),'私聊配置已变更',403)
            if route=='private-visit':
                uid=self.inbox.ids.get(string(p['id'],48))
                check(uid is not None and type(p.get('on')) is bool)
                self.inbox.visits.switch(uid,p['on'])
                return self.inbox.summary()
            if route=='private-switch':
                check(type(p.get('enabled')) is bool)
                self.inbox.toggle(p['enabled'])
                if not p['enabled']:self.forge.invalidate(private=True)
                return self.inbox.summary()
            return self.inbox.summary() if route=='inbox' else self.inbox.detail(string(p['id'],48))
        if route=='usage-history':
            return self._usage_history(number(p.get('days'),1,30))
        if route in ('persons','person','person-card'):
            write=route=='person-card'
            if route=='persons' and not self.rooms:return _poll_reply(p, [])
            check(self.live and not self.halt.is_set() and liveconfig.exists_unchanged(self.home,self.plan),
                  '请先检查接入' if write else '该群不可用',409 if write else 403)
            now=int(time.time())
            if route=='persons':
                term=string(p.get('q',''),20,empty=True)
                return _poll_reply(p, person.listing(self.directory,self.inbox,self.live.reader,self.rooms,term,now))
            if 'id' not in p and (route=='person' or p.get('op')=='ai'):
                check(room in self.rooms,'该群不可用',403)
                uid=self.directory.uid(self.live.reader,room,string(p['speaker'],48))
            else:
                uid=self.directory.person_uid(p.get('id'))
            check(uid,'这份资料已更新，请重新打开',409)
            if write and p.get('op')=='forget':
                try:
                    with closing(_conn(self.path)) as db:
                        person.forget_all(self,db,uid,now)
                except (sqlite3.Error,OSError,ValueError):
                    raise Problem('清理未完成，请重试',409) from None
            elif write:
                op=p.get('op')
                check(op in ('drop','hide','show','edit','name-add','name-drop','name-use','ai'))
                with closing(_conn(self.path)) as db,db:
                    db.execute("BEGIN IMMEDIATE")
                    if op=='ai':
                        from . import other_ai
                        check(uid!=str(self.directory.owner) and p.get('value') in ('auto','yes','no'))
                        other_ai.choose(db,uid,p['value'],now)
                        touched=()
                    elif op=='drop':
                        field,value=p.get('field'),p.get('value')
                        check(field in ('into','note') and type(value) is str and value)
                        check(any(value in person._items(cards._person(db,r,uid),field) for r in self.rooms),
                              '这一条已经变了，请重新打开看看',409)
                        touched=person.drop(db,uid,field,value)
                    elif op.startswith('name-'):
                        try:
                            touched=person.nickname(db,uid,string(p.get('value'),40),op[5:],
                                                    owner=self.directory.owner)
                        except person.EditError as error:
                            raise Problem(str(error),409) from None
                    elif op=='edit':
                        try:
                            touched=person.edit(db,uid,p.get('card'),now,self.directory.labels(),
                                                rooms=self.rooms,owner=self.directory.owner)
                        except person.EditError as error:
                            raise Problem(str(error),409) from None
                    else:
                        touched=person.use(db,uid,op=='show')
                for target in touched:
                    if target in self.rooms:self.live.revoke(target)
            return person.detail(self.directory,self.inbox,self.live.reader,self.rooms,uid,now,zone=self.settings['timezone'])
        if route=='people':
            term=string(p.get('q',''),20,empty=True)
            if not self.rooms:return []
            check(self.live and not self.halt.is_set() and liveconfig.exists_unchanged(self.home,self.plan),'该群不可用',403)
            return self.directory.people(self.live.reader,self.rooms,term)
        if route in ('member','member-prefs','search-history'):
            check(self.live and room in self.rooms and not self.halt.is_set() and liveconfig.exists_unchanged(self.home,self.plan),'该群不可用',403)
            if route=='search-history':
                return self.directory.search(self.live.reader,room,string(p.get('speaker',''),48,empty=True),
                      string(p.get('q',''),120,empty=True),number(p.get('offset',0),0,200000))
            if route=='member-prefs':
                profile=self.directory.set_preferences(self.live.reader,room,string(p['speaker'],48),
                         string(p['address'],16,empty=True),string(p['style'],12),zone=self.settings['timezone'])
                self.live.revoke(room)
                return profile
            if route=='member':
                return self.directory.member(self.live.reader,room,string(p['speaker'],48),zone=self.settings['timezone'])
        if route in ('album','review-sticker'):
            check(self.live and not self.halt.is_set() and liveconfig.exists_unchanged(self.home,self.plan),'不可用',403)
            check(isinstance(self.album,emoji_library.Library),'表情库未接入，请检查本机目录',409)
            state=string(p.get('state','all'),16)
            if route=='album':
                page=self.album.page(string(p.get('from','all'),48),state,number(p.get('offset',0),0,10000))
                for item in page['items']:
                    item['url']=self.directory.link('','album',item['id'])
                for place in page['places']:
                    kind,uid=place['id'].split(':')
                    if kind=='group':
                        roster=getattr(self.directory,'roster',{}).get(uid,{})
                        name=presentation.clean(roster.get('name')) or presentation.clean(self.aliases.get(uid))
                        place['name']=name if name and uid in self.rooms else '已移除的群聊'
                    else:
                        contact=self.inbox.contacts.get(uid) if self.inbox else None
                        place['name']=(owner_info.name if uid==str(self.july) else '已移除的好友' if contact is None
                                       else contact.get('name') or '好友')
                page['reviews']=emoji_library.limits.get(self.home,'sticker_reviews_per_day')
                return page
            note=string(p['note'],40,empty=True) if 'note' in p else None
            item=self.album.review(string(p['key'],48),state if 'state' in p else None,
                                   string(p.get('intent',''),24,empty=True),note)
            self.live.revoke()
            return item
        if route in ('authorize','reconnect'):
            if route=='authorize' and capabilities.for_app(self).supervisor_binding:
                check(self.links is not None,'请先在 Windows 设置命令中选择 ChatGPT 订阅',409)
            check(self.links and self.wiring=='ready' and not self.halt.is_set(),'请检查工作台的连接配置',409)
            try:
                if route=='reconnect' and getattr(self.links,'compose',False) and not self.transport.connected:
                    self.links.renew()
                else:
                    self.links.ensure(True)
                if route=='authorize':
                    return self.links.rpc('authorize')
                with self.mutex:return self.state(room)
            except Exception:
                raise Problem('连接暂不可用，请检查模型服务或 SnowLuma。',503) from None
        if route=='home-peek':
            check(room in self.rooms,'无法访问此群聊，请重新打开工作台',409)
            return self._home_peek(room)
        if route=='mind':
            ident=number(p.get('id'),1,2**53)
            if 'contact' in p:
                check(self.inbox and self.inbox.binding_current() and self.inbox.ids.get(string(p['contact'],48)),'私聊配置已变更',403)
                return self.inbox.mind(p['contact'],ident)
            check(room in self.rooms,'无法访问此群聊，请重新打开工作台',409)
            with closing(_conn(self.path)) as db:
                return musing.read(db,room,ident)
        if route=='state':
            check(not room or room in self.rooms,'无法访问此群聊，请重新打开工作台',409)
            return _poll_reply(p, self.state(room))
        if route=='settings':
            # A new name for the owner counts from the next start, and a persona with that name in it would prevent it.
            check(not self.plan or 'persona' not in p['patch'] or liveconfig.exists_unchanged(self.home,self.plan),'正在重新启动，请稍后再更改',409)
            before=self.settings
            self._save_settings(p['patch'])
            stopped=before['auto'] and not self.settings['auto']
            if stopped:self.forge.invalidate()
            if (stopped or any(before[k]!=self.settings[k] for k in ('moderation','privateDailyLimit'))
                    or any(self.settings[k]<before[k] for k in ('privatePerPersonDaily','daily','tokens','usd'))):
                if self.inbox:self.inbox.revoke()
                if self.live:
                    self.moderator.revoke()
                    self.live.revoke()
        elif route in ('pause','mode'):
            check(self.live,'请先完成本机接入',409)
            paused,modes=self.paused,self.modes.copy()
            if route=='pause':
                check(type(p['paused']) is bool)
                paused=p['paused']
            else:
                check(room in self.rooms and p['mode'] in ('auto','direct','mute'))
                modes[room]=p['mode']
            atomic(self.switchpath,raw(dict(paused=paused,modes=modes)))
            self.paused,self.modes=paused,modes
            if paused:self.forge.invalidate()
            elif route=='mode':self.forge.invalidate(room)
            if self.inbox and route=='pause':self.inbox.revoke()
            self.moderator.revoke(room if route=='mode' else None)
            self.live.revoke(room if route=='mode' else None)
        elif route=='cooldown-clear':
            check(self.live,'请先完成本机接入',409)
            check(room in self.rooms)
            check(self.live.control(room,'cooldown'),'稍后重试',409)
        elif route=='failures-seen':
            check(self.live,'请先完成本机接入',409)
            targets=[room] if room else list(self.rooms)
            check(all(r in self.rooms for r in targets))
            now=int(time.time())
            seen=dict(self.failures_seen,**{r:now for r in targets})
            atomic(self.home/'failures-seen.json',raw(seen))
            self.failures_seen=seen
        elif route in ('bio-run','bio-stop'):
            check(set(p)<= {'room'})
            check(self.live and not self.halt.is_set(),'传记回放暂不可用',409)
            with self.mutex:
                bio=self.bio_state['state']
                if route=='bio-run':
                    check(bio!='working','请等当前回放结束',409)
                    check(self.controls['background'],'请先开启后台整理',409)
                    self._save_manual(bioStopped=False)
                    self.bio_state={'state':'idle'}
                    self._bio_wake.set()
                else:
                    check(not self.manual['bioStopped'] and bio in ('idle','skipped','working'),'没有可停止的回放',409)
                    self._save_manual(bioStopped=True)
                    if bio!='working':self.bio_state={'state':'stopped'}
        elif route=='self-voice':
            changed=self_voice.change(self,voice.visible_persona(self.settings['persona']),p.get('op'),string(p.get('text',''),200))
            check(changed,'示例已更新，请重新查看',409)
        elif route=='media-pause':
            paused=p.get('paused')
            check(type(paused) is bool)
            check(self.live and not self.halt.is_set(),'表情功能暂不可用',409)
            self._save_manual(mediaPaused=paused)
            if paused and getattr(self,'timeline',None):self.timeline.films.drop()
        elif route=='fatigue-reset':
            check(set(p)<={'room'})
            now=int(time.time())
            fatigue.meter(self).reset(now)
            self._check_rest(now)
        elif route=='online-override':
            hours=p.get('hours')
            check((type(hours) is int and hours in (0,1,3)) or hours=='next')
            now=int(time.time())
            if hours=='next':
                until=rhythm.next_boundary(self.settings['schedule'],now,self.settings['timezone'])
            else:
                until=now+hours*3600 if hours else 0
            self._save_manual(onlineUntil=until)
            self._check_rest(now)
        elif route=='learn':
            check(self.live and room in self.rooms and self.settings['auto'],'自动学习未开启',409)
            mode=p['mode']
            check(mode in ('auto','off','frozen','rollback'))
            if mode=='rollback':
                check(self.live.snapshot(room)['learning'].get('canRollback'),'没有可撤销的更改')
            check(self.live.control(room,mode),'稍后重试',409)
            if mode!='auto':self.forge.invalidate(room)
            self.live.revoke(room)
        else:
            raise Problem('不支持此操作',404)
        return self.state(room)

    def shutdown(self):
        if getattr(self,'phones',None):
            self.phones.close()
        with self.mutex:
            if self.stop.is_set():
                return
            if self.moderator:self.moderator.revoke()
            if getattr(self,"listeners",None):self.listeners.stop()
            if self.dev:self.dev.stop(.5)  # W2: a job in mid-step is queued again on the next start
            f=getattr(self,'forge',None)
            with f.lock if f else self.mutex:
                self.stop.set()
                self.halt.set()
                if hasattr(self,'_bio_wake'):self._bio_wake.set()
                if f:f.invalidate()
            if self.live:
                self.live.stop()
        if self.links:
            self.links.close()
        for thread in self.threads:
            thread.join(.35)
        idle=not self.live or self.live.join(timeout=1.5)
        if self.inbox:idle=self.inbox.join(timeout=1.5) and idle
        if getattr(self,'timeline',None):
            try:self.timeline.flush()
            except (OSError,ValueError):pass  # Only labels of the last seconds are lost.
        if idle and self.meter and not any(t.is_alive() for t in self.threads):
            self.meter.close()
        # On shutdown with outstanding network I/O the process owns the lock
        # until exit. A late result cannot re-enter the sending path.
        if idle and not any(t.is_alive() for t in self.threads):
            os.close(self.fd)


class Handler(BaseHTTPRequestHandler):
    server_version='Dafeiyu/1.0'
    viewer='mac'
    timeout=12
    sensitive=('Origin','X-ALuo','Sec-Fetch-Site','Authorization','Content-Type')

    def log_message(self,*args):
        pass

    def _host(self):
        return '127.0.0.1:'+str(self.server.server_port)

    def _csrf(self):
        return self.server.studio.csrf

    def _origin(self,web=False):
        host=self._host()
        check(self.headers.get_all('Host')==[host],'非法来源',403)
        for k in self.sensitive:
            check(len(self.headers.get_all(k,[]))<=1,'请求头重复',403)
        origin=self.headers.get('Origin')
        check(not origin or origin=='http://'+host,'非法来源',403)
        check(self.headers.get('Sec-Fetch-Site','none') in ('same-origin','none'),'非法来源',403)
        if web:
            check(origin=='http://'+host and hmac.compare_digest(
                self._csrf().encode(),self.headers.get('X-ALuo','').encode()),'请重新打开工作台',403)

    def _compress_json(self, data):
        return data, False

    def send(self,data,kind='application/json',code=200):
        revision = None
        compressed = False
        if kind=='application/json':
            if isinstance(data, PollReply):
                revision, data = data.revision, data.body
            else:
                data=raw(data)
            data, compressed = self._compress_json(data)
        self.send_response(code)
        if revision is not None:
            self.send_header(_POLL_HEADER, revision)
        if self.viewer == 'phone' and kind == 'application/json':
            self.send_header('Vary', 'Accept-Encoding')
        if compressed:
            self.send_header('Content-Encoding', 'gzip')
        self.send_header('Content-Type',kind if kind.startswith('image/') else kind+'; charset=utf-8')
        self.send_header('Cross-Origin-Resource-Policy','same-origin')
        self.send_header('Content-Length',str(len(data)))
        self.send_header('Cache-Control','no-store')
        self.send_header('X-Content-Type-Options','nosniff')
        self.send_header('X-Frame-Options','DENY')
        self.send_header('Referrer-Policy','no-referrer')
        self.send_header('Content-Security-Policy',"default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; media-src 'self'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
        self.end_headers()
        self.wfile.write(data)

    def _asset(self,name,kind):
        try:
            fd=native.open_file(ROOT/'web'/name)
            with os.fdopen(fd,'rb') as source:
                check(stat.S_ISREG(os.fstat(fd).st_mode),'找不到此页面',404)
                body=source.read()
        except (OSError, ValueError):raise Problem('找不到此页面',404) from None
        return self.send(body,kind)

    def handle_route(self,post):
        a=self.server.studio
        if a is None:
            # Still constructing Studio: answer liveness only, nothing else.
            check(not post and self.path=='/health','正在启动，请稍候',503)
            return self.send({'starting':True,'wiring':'starting','connected':False})
        if not post:
            if (self.path=='/subscription-return' and
                    (self.headers.get_all('Host')==['127.0.0.1:18765'] or
                     capabilities.for_app(a).supervisor_binding and self.headers.get_all('Host')==['127.0.0.1:8000'])):
                return self.send('<!doctype html><meta charset="utf-8"><meta http-equiv="refresh" content="0; url=/#connection"><p><a href="/#connection">返回大肥鱼工作台</a></p>'.encode(),'text/html')
            self._origin()
            if self.path=='/health':
                # Inventory reads can outlast the supervisor's 600 ms probe.
                if self.headers.get('X-ALuo-Probe')=='readiness':
                    if capabilities.for_app(a).supervisor_binding:
                        return self.send(a.health(readiness=True))
                    return self.send(a.health())
                try:
                    workshop_tools=sum(1 for tool in a.workshop.list_tools() if tool.get('active'))
                except Exception:
                    workshop_tools=0
                return self.send(dict(a.health(),workshop_tools=workshop_tools))
            if self.path.startswith(character_pictures.PREFIX):
                with a.mutex:
                    self._still()
                    try:
                        data=character_pictures.read(a.home,a.characters.kept_pictures(),
                                                     self.path[len(character_pictures.PREFIX):])
                    except (OSError,ValueError):
                        raise Problem('找不到此图片',404) from None
                return self.send(data,character_pictures.mime(data))
            thumb=re.fullmatch(r'/api/ws-upload-thumb/(?:([a-f0-9]{24})/)?([a-f0-9]{24})',self.path)
            if thumb:
                check(a.dev and not forge.port(a),'找不到小图',404)
                self._still()
                data,kind=a.dev.chats.uploads.thumb(thumb[2],thumb[1])
                self._still()
                return self.send(data,kind)
            if re.fullmatch('/clip/[a-f0-9]{64}',self.path):
                from .qq_clips import byte_range
                store=getattr(a,'timeline',None)
                allowed=lambda:store and not a.halt.is_set() and not a.paused and liveconfig.exists_unchanged(a.home,a.plan) and store.can_play(self.path)
                check(allowed(),'媒体不可用',403)
                media=store.clips.get(self.path)
                check(media and allowed(),'媒体已过期或不支持预览',404)
                blob,mime=media
                try:span=byte_range(self.headers.get('Range'),len(blob))
                except ValueError:
                    self.send_response(416)
                    self.send_header('Content-Range','bytes */'+str(len(blob)))
                    self.send_header('Content-Length','0')
                    self.end_headers()
                    return
                self.send_response(206 if span else 200)
                if span:
                    start,end=span
                    self.send_header('Content-Range',f'bytes {start}-{end}/{len(blob)}')
                    blob=memoryview(blob)[start:end+1]
                self.send_header('Content-Type',mime)
                self.send_header('Accept-Ranges','bytes')
                self.send_header('Content-Length',str(len(blob)))
                self.send_header('Cache-Control','no-store')
                self.send_header('X-Content-Type-Options','nosniff')
                self.send_header('Cross-Origin-Resource-Policy','same-origin')
                self.send_header('Referrer-Policy','no-referrer')
                self.end_headers()
                return self.wfile.write(blob)
            if re.fullmatch('/media/[a-f0-9]{64}',self.path):
                with a.mutex:
                    check(a.live and not a.halt.is_set() and liveconfig.exists_unchanged(a.home,a.plan),'不可用',403)
                    try:
                        token=self.path[7:]
                        id,where,mid,index=a.directory.links[token]
                        data,kind=(a.inbox.picture(id,mid,index) if where=='private' else
                                   a.directory.media(a.live.reader,a.album,token))
                    except (KeyError,ValueError,AttributeError,OSError):
                        raise Problem('图片已失效',404)
                return self.send(data,kind)
            files={'/':('index.html','text/html'),'/app.js':('app.js','text/javascript'),'/style.css':('style.css','text/css')}
            if re.fullmatch(r'/ui-[a-z0-9-]+\.(mjs|css|webp|png)',self.path):
                name=self.path[1:]
                return self._asset(name,dict(mjs='text/javascript',css='text/css',webp='image/webp',png='image/png')[name.rsplit('.',1)[1]])
            check(self.path in files,'找不到此页面',404)
            name,kind=files[self.path]
            body=(ROOT/'web'/name).read_bytes()
            if name=='index.html':
                body=body.replace(b'__CSRF__',self._csrf().encode()).replace(b'__VIEWER__',self.viewer.encode())
                body=body.replace(b'<!--SEA-->',(ROOT/'web/sea.svg').read_bytes())
            return self.send(body,kind)
        check(self.path.startswith('/api/'),'不支持此操作',404)
        self._origin(web=True)
        if self.path=='/api/ws-upload':
            return self.send(self._action('ws-upload',{'upload':self} if 'X-File-Name' in self.headers else {}))
        if self.path=='/api/ws-hear':
            return self.send(self._action('ws-hear',{'sound':self._sound()}))
        route,p = self.path[5:],self._json()
        revision = self.headers.get(_POLL_HEADER, '')
        if route in _POLL_ROUTES and type(p) is dict and re.fullmatch(r'0|[a-f0-9]{64}', revision):
            p[_POLL] = revision
        return self.send(self._action(route,p))

    def _sound(self):
        """What the owner just said into the workbench: up to two minutes, used once and not kept."""
        check('Transfer-Encoding' not in self.headers and len(self.headers.get_all('Content-Length',[]))==1
              and re.fullmatch('[0-9]{1,8}',self.headers['Content-Length']),'需要明确的长度')
        size=int(self.headers['Content-Length'])
        check(44<size<=4_000_000,'录音过长',413)
        body=self.rfile.read(size)
        check(len(body)==size and body[:4]==b'RIFF' and body[8:12]==b'WAVE','需要录音')
        return body

    def _upload(self,uploads):
        check('Transfer-Encoding' not in self.headers and len(self.headers.get_all('Content-Length',[]))==1
              and re.fullmatch('[0-9]+',self.headers['Content-Length']),'需要明确的长度')
        check(len(self.headers.get_all('X-File-Name',[]))==1 and self.headers['X-File-Name'],'需要文件名')
        if self.viewer=='phone':
            self.rfile.raw.upload()
        return uploads.receive(self.rfile,int(self.headers['Content-Length']),self.headers['X-File-Name'],
                               self.viewer,self._still)

    def _json(self,limit=None,**options):
        if self.path in ('/api/character-put-picture','/api/character-to-qq'):
            limit=4*((character_pictures.MAX_BYTES+2)//3)+1024
        elif self.path in ('/api/character-create','/api/character-save'):
            limit=524288
        limit=limit or (131072 if self.path=='/api/ws-chat-send' else 32768)  # 20000 characters in a chat
        check(self.headers.get_content_type()=='application/json','请使用 JSON',415)
        check(not self.headers.get('Transfer-Encoding') and len(self.headers.get_all('Content-Length',[]))==1,'需要明确的长度')
        size=int(self.headers['Content-Length'])
        check(0<size<=limit,'数据过大',413)
        body=self.rfile.read(size)
        if self.viewer=='phone':
            check(len(body)==size,'请求不完整')
        p=json.loads(body.decode('utf8'),**options)
        raw(p)
        return p

    def _action(self,route,p):
        a=self.server.studio
        if route in ('phone-state','phone-switch','phone-pair','phone-remove'):
            check(getattr(a,'phones',None),'手机访问暂时不可用',409)
            return a.phones.mac(route,p)
        if route in ('setup-state','setup-connect','setup-probe','setup-save','setup-finish','setup-reset',
                     'update-check','update-start','update-state','model-options','profile-models','profile-test','lookup-check','chat-choices','authorize','reconnect',
                     'ws-chat-lines','ws-upload','ws-upload-state','ws-upload-drop','ws-hear'):
            # A slow catalog request must not delay live state or pause actions.
            out=a.action(route,p)
            self._still()  # The phone may have been removed while this took its time.
            return out
        if route in ('ws-chat-send','ws-chat-line') and isinstance(p,dict) and p.get('line'):
            a.action('ws-chat-lines',{})  # Read before the lock. The check under it finds the fresh list.
        with a.mutex:
            self._still()
            return a.action(route,p)

    def _still(self):
        pass

    def serve(self,post):
        self.connection.settimeout(12)
        try:
            self.handle_route(post)
        except Problem as e:
            self.send({'error':e.reason},code=e.code)
        except ModelError as e:
            self.send({'error':e.code},code=409)
        except (TypeError,KeyError,ValueError,RecursionError,IndexError):
            self.send({'error':'请检查参数格式'},code=400)
        except (BrokenPipeError,ConnectionResetError,TimeoutError):
            pass
        except Exception:
            self.send({'error':'本机服务暂时遇到问题，请检查数据目录和配置'},code=500)

    def do_GET(self):
        self.serve(False)

    def do_POST(self):
        self.serve(True)


def start(home,port,*,listener=None,native_runtime=None):
    if native_runtime is not None and (listener is None or not fenced()):
        raise PermissionError('Native runtime requires isolation and an exclusive supervisor listener')
    srv = (ThreadingHTTPServer(('127.0.0.1',port),Handler) if listener is None
           else listener(Handler))  # windows/browser.py. The real listener stays outside the sandbox.
    if listener is not None:
        port = srv.server_port
    if native_runtime is not None:
        # A readiness client can leave while startup is finishing. Its broken
        # connection does not belong in the application crash log.
        srv.handle_error = lambda *_: None
    srv.studio=None
    # Answer /health while Studio is being built, so a slow start is not
    # mistaken for a dead release by the supervisor's health probe.
    early=threading.Thread(target=srv.serve_forever,kwargs=dict(poll_interval=.2),daemon=True)
    early.start()
    try:
        studio=Studio(home, native_runtime=native_runtime) if native_runtime is not None else Studio(home)
    except BaseException:
        srv.shutdown()
        early.join(5)
        srv.server_close()
        raise
    if native_runtime is None or getattr(native_runtime, 'phones', None) is not None:
        try:
            if native_runtime is None:
                from .phones import Phones

                studio.phones=Phones(home,port+3 if port else 0)
            else:
                from windows.phone_worker import WindowsPhones

                studio.phones=WindowsPhones(home,native_runtime.phones)
            studio.phones.start(studio)
        except Exception:
            # LAN access is optional. The local console and readiness probe stay up.
            studio.phones=None
    srv.studio=studio
    srv.shutdown()
    early.join(5)
    return srv


def main():
    parser=argparse.ArgumentParser(description='大肥鱼本机工作台')
    parser.add_argument('--home',type=Path,default=native.data_home())
    parser.add_argument('--port',type=int,default=18765)
    parser.add_argument('--open',action='store_true')
    args=parser.parse_args()
    if capabilities.windows_host():
        parser.error('请从大肥鱼 Windows 安装目录启动工作台')
    os.umask(0o077)
    if not 1024<=args.port<=65535:
        parser.error('请使用 1024 到 65535 的端口')
    try:
        srv=start(args.home,args.port)
    except (OSError,ValueError,sqlite3.Error,Problem):
        parser.error('启动失败，请检查端口、目录权限和配置')
    with srv:
        url='http://127.0.0.1:'+str(srv.server_port)+'/'
        print('大肥鱼本机工作台　'+url,flush=True)
        if args.open:
            threading.Timer(.5,lambda:webbrowser.open(url)).start()
        signal.signal(signal.SIGTERM,signal.default_int_handler)
        try:
            srv.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            srv.studio.shutdown()


if __name__=='__main__':
    # phones extends this Handler and must catch the same Problem under python -m.
    import sys
    sys.modules[__spec__.name]=sys.modules[__name__]
    main()
