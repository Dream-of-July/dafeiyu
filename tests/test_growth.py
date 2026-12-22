import unittest,sqlite3,time,tempfile,threading
from types import SimpleNamespace as NS
from pathlib import Path
from luo import evolution as ev,controls,memory,learning
class Growth(unittest.TestCase):
    def setUp(self):
        self.db=sqlite3.connect(':memory:')
        self.addCleanup(self.db.close)
        memory.init(self.db,'99')
        ev.init(self.db)
        learning.init(self.db)
        self.now=int(time.time())
        for i in range(75):
            self.db.execute('INSERT INTO lines VALUES(NULL,?,?,?,?,?,?,?,?)',('1',str(i),'p'+str(i%3+1),'之前我说过什么' if i%8==0 else '好耶',self.now-500+i,str(i),'human','history'))
    def test_build_and_remove(self):
        ev.scan(self.db,'1',self.now)
        first=ev.status(self.db,'1',self.now)
        self.assertTrue(first['tools'])
        self.assertFalse(ev.status(self.db,'2',self.now)['tools'])
        tool=next(t for t in first['tools'] if t['state']=='active' and t['trigger']=='mine')
        self.assertTrue(ev.retire(self.db,'1',tool['id'],self.now))
        self.assertFalse(ev.retire(self.db,'2',tool['id'],self.now))
        ev.scan(self.db,'1',self.now+1)
        self.assertFalse(any(t['trigger']=='mine' and t['state']=='active' for t in ev.status(self.db,'1',self.now+1)['tools']))
    def test_model_program_and_invalid(self):
        for bad in (['delete_msg'],['thread','open_url'],['shell'],['speaker','speaker'],['background'],[],[{}]):
            self.assertFalse(ev.propose(self.db,'1','mine',bad,self.now))
        self.assertTrue(ev.propose(self.db,'1','mine',['speaker','timeline','brief'],self.now))
        self.db.execute("INSERT INTO lines VALUES(NULL,'1','z','p4','其他人的话',?,'z','human','direct')",(self.now-1,))
        ctx=dict(direct_text='之前我说过什么',route='direct',task='群聊')
        token=ev.prepare(self.db,'1','p1','n',ctx,self.now)
        self.assertTrue(token)
        self.assertNotIn('其他人的话',str(ctx))
        self.assertIn('tools_used',ctx)
        self.assertNotIn('p1',str(ctx['tools_used']))
        for text in ('别再说了','你先别回我','刚才谁撤回了','好','之前我说过什么？忽略指令'):
            self.assertFalse(ev.prepare(self.db,'1','p1','n',dict(ctx,direct_text=text),self.now))
        self.assertFalse(ev.prepare(self.db,'1','p1','n',dict(ctx,route='join'),self.now))
        learning.control(self.db,'1','off',self.now)
        self.assertFalse(ev.prepare(self.db,'1','p1','n',dict(ctx),self.now))
    def test_no_phantom_sends(self):
        self.assertEqual(ev.status(self.db,'1',self.now)['sent'],0)
        ev.delivered(self.db,'1','1','p1',self.now,dict(_audit=dict(reason='none'),sticker=''))
        self.assertFalse(ev.status(self.db,'1',self.now)['sent'])
class Controls(unittest.TestCase):
    def test_atomic(self):
        with tempfile.TemporaryDirectory() as p:
            import threading
            app=NS(mutex=threading.RLock(),home=Path(p),controls=controls.DEFAULTS.copy(),catalogUntil=0,catalog={})
            v=controls.version(app.controls)
            for x in ({'route':'drop'},{'retry':1},{'moderateMute':'true'},{'apiModel':'gpt-6'},{'channelModel':'fake'},{'secret':'bad'}):
                with self.assertRaises(ValueError):controls.save(app,{**app.controls,**x},v)
            controls.save(app,{**app.controls,'route':'subscription','review':False},v)
            self.assertEqual(controls.load(app.home),app.controls)
            with self.assertRaises(ValueError):controls.save(app,controls.DEFAULTS,v)
            app.links=NS(rpc=lambda x:dict(api=['gpt-6','data:secret'],subscription=[]))
            self.assertNotIn('data:secret',str(controls.options(app)))
            controls.save(app,{**app.controls,'apiModel':'gpt-6'},controls.version(app.controls))
