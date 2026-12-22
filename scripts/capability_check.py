"""Run offline by default. --live uses the installed binding without starting Studio."""
import argparse
from contextlib import ExitStack
import json
from pathlib import Path
import sqlite3
import sys
import threading
import time
from types import SimpleNamespace as NS
from unittest.mock import patch
from urllib.parse import unquote

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from luo import (bili_card, card_worker, cards, controls, engine, liveconfig, memory, model, onebot, public_reader,
                 qq, qq_broker, qq_policy, research, studio, turns, voice, web_lookup, writer)

# 96x64 PNG with two solid panels. Kept here so installed copies need no test tree.
_PNG = ('iVBORw0KGgoAAAANSUhEUgAAAGAAAABACAIAAABqVuVZAAAAiUlEQVR4nO3QsQkAQRDEsO2/6f8CroBxIHBu0H13qdb/p/Uf'
        'ECBAgEqt/4AAAQKUav0HBAgQoFLrPyBAgAClWv8BAQIEqNT6DwgQIECp1n9AgAABKrX+AwIECFCq9R8QIECASq3/gAABApRq/'
        'QcECBCgUus/IECAAKVa/wEBAgSo1PoPCBAgQKV+5WHpWnY4WfIAAAAASUVORK5CYII=')
_TOPIC = 'Saturn'
_TOPIC_CN = '电饭煲'


def _fake_post(endpoint, key, data, timeout, limit=None):
    content = json.loads(data)['messages'][1]['content']
    if isinstance(content,list):
        reply = dict(left='red',right='blue')
    elif content.startswith('###'):  # Pool.develop wraps the payload in headings
        reply = dict(people={},room=dict(vibe='合成闲聊',ev=[1,2]))
    elif 'intent' in json.loads(content):
        reply = dict(text='风车转起来了')
    else:
        reply = dict(move='answer',text='风使叶片转动')
    return dict(choices=[dict(finish_reason='stop',message=dict(role='assistant',content=json.dumps(reply)))],
                usage=dict(prompt_tokens=1,completion_tokens=1,total_tokens=2))


def _fake_page(parts, target, deadline, guard):
    if target == '/wiki/Saturn':
        return 200,'text/html',b'<title>Saturn</title><p>Saturn has rings.</p>'
    body = dict(type='standard',title=_TOPIC,namespace=dict(id=0),extract='Saturn has rings.')
    if _TOPIC_CN in unquote(target):
        body.update(title=_TOPIC_CN,extract='电饭煲是一种用来煮饭的家用电器。')
    return 200,'application/json',json.dumps(body).encode()


class _Probe(onebot.OneBot):
    """Keep the normal handshake and receipt handling. No consumers or background sync."""
    def _refresh_qq_faces(self):
        pass

    def _incoming(self,event):
        pass

    def _notice_trigger(self,*args):
        pass


class Check:
    def __init__(self,home,live,stack):
        self.home,self.live,self.stack = home,live,stack
        self.now = int(time.time())
        self.pool = self.wire = self.db = None
        self.items = []
        self.settings = dict(studio.DEFAULTS)
        self.cfg = engine.Config('900',frozenset({'42'}),persona='用简短的中文回答。',relationship='')
        self.ctx = dict(task='群聊',route='direct',now=self.now,own_recent=[],text='风车为什么会转？')
        if live:
            _,self.plan = liveconfig.load(home)
        else:
            self.plan = dict(bot='900',rooms=['42'],provider=dict(lane='local',model='offline',
                                                                  base='http://127.0.0.1/v1'))
            stack.enter_context(patch.object(model,'_post',_fake_post))
            stack.enter_context(patch.object(public_reader,'_send',_fake_page))
            stack.enter_context(patch.object(controls,'openai_api',return_value=('','','','')))

    def valid(self):
        return not self.live or bool(self.plan and liveconfig.exists_unchanged(self.home,self.plan))

    def client(self):
        if self.pool is None:
            if self.live:
                prefs = self.home/'preferences.json'
                meter = self.home/'meter.sqlite'
                if prefs.is_symlink() or meter.is_symlink() or not meter.is_file() or meter.stat().st_nlink!=1:
                    raise ValueError()
                if prefs.exists():
                    self.settings = studio.validate_settings({},json.loads(prefs.read_bytes()))
                db = sqlite3.connect(meter.as_uri()+'?mode=rw',uri=True,isolation_level=None)
            else:
                db = sqlite3.connect(':memory:')
                db.execute('CREATE TABLE ops(ts,lane,task,outcome,prompt,completion,charged)')
            self.stack.callback(db.close)
            app = NS(home=self.home,controls=controls.load(self.home) if self.live else dict(controls.DEFAULTS),
                     session=self.plan['provider'],settings=self.settings,links=None,meter=db,
                     meter_gate=threading.Lock(),stop=threading.Event(),halt=threading.Event())
            self.pool = studio.Pool(app)
            self.pool.guard = self.valid
        return self.pool

    def main_model(self):
        system = voice.prompt(self.cfg.name,self.cfg.persona)+'\n请直接回答，使用 move=answer。'
        out = self.client().generate(system,self.ctx,[],self.now)
        packet,_ = turns.validate(out,self.ctx)
        return bool(packet and packet['move']=='answer'), 'invalid_answer'

    def write(self):
        pool = self.client()
        draft,_ = turns.validate(dict(move='answer',text='风吹动了叶片'),self.ctx)
        trace = []
        # No live examples, chat history, persona or names in any model input.
        out = writer.write(pool,self.cfg,self.ctx,draft,None,'',560,trace,seconds=self.settings['writerSeconds'])
        ok = trace[-1] in ('writer · 已运行 · 已改写','writer · 已运行 · 未改写') and bool(out['text'])
        reason = trace[-1].split(' · ')[-1]
        return ok, reason if reason in ('timeout','shape','budget','validate','link','curiosity') else 'writer_failed'

    def notes(self):
        """The long-form call behind her impressions, on made-up lines in a throwaway database."""
        db = sqlite3.connect(':memory:')
        self.stack.callback(db.close)
        memory.init(db,'900')
        cards.init(db)
        peer = memory.handle(db,'42','101')
        for n,text in enumerate(('昨天拼图拼到两点','那盒星空一千片的','还差一个角','下周再买一盒'),1):
            db.execute('INSERT INTO lines VALUES(NULL,?,?,?,?,?,?,?,?)',
                       ('42',str(n),peer,text,self.now-300+n,'1','human','direct'))
        db.commit()
        pool,codes = self.client(),[]
        def ask(system,payload):
            try:
                return card_worker._object(pool.develop(system,[dict(role='user',content=payload)],
                    max_output_tokens=card_worker.MAX_OUTPUT,timeout=card_worker.TIMEOUT)[0])
            except model.ModelError as exc:
                codes.append(exc.code)
                raise
        out = cards.compose(db,'42',self.now,ask)
        return out['status']=='ok',codes[0] if codes else out['status']

    def search(self,topic=_TOPIC):
        result = web_lookup.search(topic,self.valid,app=self.client().studio)
        items = []
        for row in result['items']:
            item = public_reader._item(row.get('url'),tracking=True)
            if item and item not in items:items.append(item)
            if len(items)==3:break
        if topic==_TOPIC:self.items=items
        backend = result['backend']
        if backend=='fallback':backend+=':'+result['reason']
        return bool(items),backend if items else 'no_readable_result '+backend

    def page(self):
        if not self.items:return False,'no_result'
        for item in self.items:
            if not self.valid():return False,'binding_unavailable'
            if public_reader.read_article(item,self.valid)['available']:return True,''
        return False,'no_content'

    def image(self):
        uri = qq._image_uri(dict(base64=_PNG),'',None)
        out = self.client().generate('Identify the two panel colors in English. Return JSON with left and right.',
                                     dict(task='图片自检'),[uri],self.now)
        return (out.get('left','').lower(),out.get('right','').lower())==('red','blue'),'wrong_colors'

    def connect(self):
        if not self.live:
            def read(action,params,guard,**kwargs):
                if action!='get_status' or params or not guard():raise ValueError()
                return dict(online=True,good=True)
            self.wire = NS(connected=True,policy_call=read)
        else:
            ready,halt = threading.Event(),threading.Event()
            p = self.plan
            def status(code):
                if code in ('connected','identity_mismatch','identity_unverified','unauthorized'):ready.set()
            self.wire = _Probe(p['url'],p['access'],p['bot'],p['rooms'],lambda *_:None,halt,status)
            thread = threading.Thread(target=self.wire.run,daemon=True)
            thread.start()
            self.stack.callback(thread.join,3)
            self.stack.callback(halt.set)
            ready.wait(7)
        return self.wire.connected,'not_connected'

    def qq_read(self):
        if not self.wire or not self.wire.connected:return False,'not_connected'
        action = 'get_status'
        if qq_policy.tier(action)!=qq_policy.FREE or not qq_policy.is_read(action):return False,'not_free'
        broker = qq_broker.Broker(NS(app=NS(transport=self.wire)))
        ctx = qq_policy.Context(room=self.plan['rooms'][0],bot=self.plan['bot'])
        out = broker.execute(action,{},ctx,guard=self.valid)
        data = out.get('data')
        return out.get('status')=='ok' and isinstance(data,dict) and type(data.get('online')) is bool,'no_status'

    def chat(self):
        if self.db is None:
            bot = self.plan['bot']
            if self.live:
                path = self.home/('chat-'+bot+'.sqlite')
                if path.is_symlink() or not path.is_file():raise ValueError()
                # Preserve committed WAL pages. Never bootstrap missing sidecars.
                wal,shm = (Path(str(path)+suffix) for suffix in ('-wal','-shm'))
                if wal.is_symlink() or shm.is_symlink() or wal.is_file()!=shm.is_file():
                    raise ValueError()
                mode = '?mode=ro' if wal.is_file() else '?mode=ro&immutable=1'
                db = sqlite3.connect(path.as_uri()+mode,uri=True)
            else:
                db = sqlite3.connect(':memory:')
                memory.init(db,bot)
                peer = memory.handle(db,'42','101')
                db.execute('INSERT INTO lines VALUES(NULL,?,?,?,?,?,?,?,?)',
                           ('42','1',peer,'风车',self.now-10,'1','human','direct'))
            self.stack.callback(db.close)
            db.execute('PRAGMA trusted_schema=OFF')
            db.execute('PRAGMA query_only=ON')
            if db.execute('SELECT bot FROM owner WHERE id=1').fetchone()!=(bot,):raise ValueError()
            self.db = db
        return self.db

    def history(self):
        room = self.plan['rooms'][0]
        directory = NS(base=self.home/'directory',roster={},group=lambda *_:dict(alias='自检'))
        app = NS(rooms=[room],bot=self.plan['bot'],directory=directory,settings={},aliases={},
                 controls=dict(lookup='local'),live_allowed=lambda r:r==room and self.valid())
        tools = research.Tools(app,'',self.now,'',self.valid,room=room,db=self.chat())
        rows,_ = tools.recent(scope=1,hours=2)
        return isinstance(rows,list) and (self.live or bool(rows)),'history_unavailable'

    def remember(self):
        room = self.plan['rooms'][0]
        db = self.chat()
        result = memory.context(db,room,'','','风车',self.now,memory.recent(db,room,self.now))
        return 'recall' in result and (self.live or bool(result['recent'])),'memory_unavailable'

    def card(self):
        url = 'https://www.bilibili.com/video/BV1a12345678'
        params = bili_card.card_params(url,[dict(url=url,title='风车',summary='风车原理',
                                                cover='https://i0.hdslb.com/bfs/archive/example.jpg')])
        packet = bili_card.packet_params(params,'release')
        return packet['cmd']==bili_card.CMD and bool(packet['data']),'build_failed'

    def run(self):
        passed = True
        for name,probe in [('model',self.main_model),('writer',self.write),('notes',self.notes),('web_search',self.search),
                           ('page_read',self.page),('web_search_cn',lambda:self.search(_TOPIC_CN)),
                           ('image_read',self.image),('qq_transport',self.connect),
                           ('qq_read',self.qq_read),('history',self.history),('memory',self.remember),
                           ('bilibili_card',self.card)]:
            start = time.monotonic()
            try:
                if name!='bilibili_card' and not self.valid():
                    ok,reason = False,'binding_unavailable'
                else:
                    ok,reason = probe()
            except model.ModelError as exc:
                ok,reason = False,exc.code if exc.code in ('timeout','budget','invalid_output','transport') else 'model_error'
            except (sqlite3.Error,OSError):
                ok,reason = False,'storage_or_connection'
            except Exception:
                ok,reason = False,'check_error'
            passed &= bool(ok)
            label = ('verified' if self.live else 'fake') if ok else reason
            if ok and name in ('web_search','web_search_cn'):
                label = reason if self.live else reason+' fake'
            print(name,'ok' if ok else 'fail',label,
                  str(round((time.monotonic()-start)*1000))+'ms',flush=True)
        return 0 if passed else 1


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--home',required=True,type=Path)
    parser.add_argument('--live',action='store_true')
    args = parser.parse_args(argv)
    with ExitStack() as stack:
        return Check(args.home.absolute(),args.live,stack).run()


if __name__=='__main__':
    raise SystemExit(main())
