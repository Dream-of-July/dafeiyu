"""Provider selection, atomic updates, and public settings, with disposable credentials."""
import json, os, stat, tempfile, unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import patch
from private_permissions import assert_private_file
from luo import controls as c
from luo import api_profiles as profiles

class ProfileTests(unittest.TestCase):
    def setUp(self):
        td=tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.a=NS(home=Path(td.name),controls=dict(c.DEFAULTS),plan=True)
        self.key='demo-secret-key-A1'
        self.raw=dict(name='中转甲',format='openai',style='chat',model='vendor/Family-9:free',
                      base='https://Alpha.Example.test:443/openai/v1/',key=self.key,id='')
    def op(self,**changes):
        return c.edit_profile(self.a,dict(version=c.version(self.a.controls),op='save',profile=dict(self.raw,**changes)))['id']
    def remove(self,k):
        return c.edit_profile(self.a,dict(version=c.version(self.a.controls),op='remove',id=k))
    def save(self,**change):
        c.save(self.a,dict(c.visible(self.a.controls),**change),c.version(self.a.controls),manual=True)
    def test_hearing_follows_only_the_confirmed_address(self):
        from luo import hearing
        ident=self.op(model='whisper-1')
        self.save(hearing=ident)
        side=self.a.home/'hearing.json'
        url=hearing.ready(self.a)[1]['url']
        self.assertEqual(json.loads(side.read_bytes()),dict(on=ident,url=url))
        self.op(id=ident,model='whisper-1',name='改名',key='replacement',base='https://alpha.example.test/openai/v1')
        self.assertEqual(hearing.ready(self.a)[1]['url'],url)
        self.op(id=ident,model='whisper-1',base='https://alpha.example.test/other')
        self.assertEqual(self.a.controls['hearing'],'')
        self.a.controls=c.load(self.a.home)
        self.assertIsNone(hearing.ready(self.a))
        self.save(hearing=ident)
        self.assertIn('/other/',hearing.ready(self.a)[1]['url'])

    def test_hearing_migrates_once_and_checks_on_reload(self):
        ident=self.op(model='whisper-1')
        self.save(hearing=ident)
        side=self.a.home/'hearing.json'
        side.write_text(json.dumps(dict(on=ident)))
        self.assertEqual(c.load(self.a.home)['hearing'],ident)
        self.assertEqual(json.loads(side.read_bytes())['url'],'https://alpha.example.test/openai/v1/audio/transcriptions')
        settings=self.a.home/'controls.json'
        data=json.loads(settings.read_bytes())
        data['apiProfiles'][0]['base']='https://other.example.test/v1'
        settings.write_text(json.dumps(data))
        self.assertEqual(c.load(self.a.home)['hearing'],'')

    def test_can_edit_without_switching(self):
        k=self.op()
        self.assertEqual(self.a.controls['apiProfile'],'')
        m=self.op(name='乙',format='anthropic',style='messages',model='relay:custom',key='not-sk-248',base='https://relay.test')
        shown=c.public_profiles(self.a.home,c.load(self.a.home))
        self.assertEqual([v['id'] for v in shown],[k,m])
        self.assertEqual(shown[1]['base'],'https://relay.test/v1')
        self.assertEqual(shown[0]['base'],'https://alpha.example.test/openai/v1')
        self.assertNotIn('slot',str(shown))
        self.assertTrue(all(p['configured'] for p in shown))
        self.assertNotIn('apiProfiles',c.visible(self.a.controls))
        self.assertNotIn(self.key,(self.a.home/'controls.json').read_text())
        self.assertNotIn(self.key,str(shown))
        self.assertEqual(len(list(self.a.home.glob('profile-*.secret'))),2)
        for f in self.a.home.iterdir():assert_private_file(self, f)
        self.save(apiProfile=k,route='api')
        before=c.load(self.a.home)['apiProfiles'][0]
        self.assertRaises(ValueError,self.remove,k)
        self.assertRaises(ValueError,self.op,id=k,key='',base='https://else.test/v1')
        self.assertRaises(ValueError,self.op,id=k,key='',format='anthropic',style='messages')
        self.op(id=k,key='',model='model-B')
        self.assertEqual(self.a.controls['apiProfiles'][0]['slot'],before['slot'])
        self.op(id=k,key='temporary_key_b',base='https://else.test/labs')
        self.assertNotEqual(self.a.controls['apiProfiles'][0]['slot'],before['slot'])
        self.save(apiProfile=m,route='auto')
        self.remove(k)
        self.assertEqual([x['id'] for x in c.load(self.a.home)['apiProfiles']],[m])
        self.assertRaises(ValueError,self.save,apiProfile=k)
        self.save(apiProfile='',route='subscription')
        self.remove(m)
        self.assertEqual(c.load(self.a.home)['apiProfiles'],[])
    def test_validation(self):
        for bad in ['http://public.test','https://user@abc.test/v1','https://abc.test?token=abc',
                'https://abc.test/#abc','https://abc.test/../v1','https://abc.test/path%2fother',
                'http://127.0.0.1:18765','http://127.0.0.1:18766/v1','http://localhost:18767',
                'https://127.1','http://127.0.0.1.evil.test:18000','http://0.0.0.0:8080',
                'https://abc.test\\@other','https://abc.test/v1\nmore','https://abc.test:99999/']:
            with self.subTest(base=bad):self.assertRaises(ValueError,self.op,base=bad)
        for change in [dict(name=''),dict(name=self.key),dict(model=''),dict(model=self.key),dict(model='bad\nmodel'),
                dict(format='custom'),dict(style='messages'),dict(key=''),dict(key='secret\n'),dict(slot='0'*32)]:
            self.assertRaises(ValueError,self.op,**change)
        self.assertEqual(profiles.base_url('http://localhost:1234/v1/chat/completions'),'http://127.0.0.1:1234/v1')
        self.assertEqual(profiles.base_url('https://example.test/api/anthropic/v1/messages/'),'https://example.test/api/anthropic/v1')
    def test_stale_and_misbound(self):
        rev=c.version(self.a.controls)
        k=self.op()
        self.assertRaises(ValueError,c.edit_profile,self.a,dict(version=rev,op='remove',id=k))
        self.assertRaises(ValueError,self.op)
        self.assertRaises(ValueError,self.save,apiProfiles=[])
        slot=self.a.controls['apiProfiles'][0]['slot']
        f=self.a.home/('profile-'+slot+'.secret')
        f.write_text(json.dumps(dict(json.loads(f.read_text()),base='https://different.test/v1')))
        self.assertFalse(c.public_profiles(self.a.home,self.a.controls)[0]['configured'])
        self.assertRaises((ValueError,LookupError),self.save,apiProfile=k,route='api')
        self.assertRaises(ValueError,self.op,id=k,key='')
    def test_missing_credential_allows_subscription_only(self):
        k=self.op()
        self.save(apiProfile=k,route='api')
        next(self.a.home.glob('profile-*.secret')).unlink()
        self.save(route='subscription')
        self.assertEqual(self.a.controls['route'],'subscription')
        self.assertRaises(profiles.Error,self.save,route='auto')
        self.assertRaises(profiles.Error,self.save,route='api')
    def test_switch_cancels_queued_work_under_meter_lock(self):
        import threading
        from luo import studio
        k=self.op()
        a=self.a
        states=[]
        def protect():
            states.append(a.meter_gate.locked())
        a.meter_gate=studio.CallGate()
        a.stop=a.halt=threading.Event()
        a.live=a.moderator=a.inbox=NS(revoke=protect)
        a.forge=NS(invalidate=protect)
        with patch.object(studio.liveconfig,'exists_unchanged',return_value=True):
            data=dict(c.visible(a.controls),apiProfile=k,route='api')
            studio.Studio.action(a,'controls',dict(controls=data,version=c.version(a.controls),manual=True))
        self.assertEqual(states,[True]*4)
        self.assertFalse(a.meter_gate.locked())
    def test_failed_write_retains_original(self):
        k=self.op()
        old=c.load(self.a.home)
        write=c.emoji_library._write
        def fail(path,b):
            if path.name=='controls.json':raise OSError()
            write(path,b)
        with patch.object(c.emoji_library,'_write',fail):
            self.assertRaises(OSError,self.op,id=k,key='rotated')
        self.assertEqual(old,c.load(self.a.home))
        self.assertEqual(old,self.a.controls)
        self.assertEqual(len(list(self.a.home.glob('profile-*.secret'))),1)
        with patch.object(c.emoji_library,'_write',fail):
            self.assertRaises(OSError,self.op,name='另一套')
        self.assertEqual(len(list(self.a.home.glob('profile-*.secret'))),1)

class ProfileTestRoute(unittest.TestCase):
    """测试连接：只经网关发一次极小请求，不改变当前配置。"""
    op=ProfileTests.op
    def fake(self,status=200,payload=None):
        seen=[]
        class Conn:
            def __init__(me,host,port,timeout=0):seen.append(('open',host,port,timeout))
            def request(me,method,path,headers=None):seen.append((method,path,'Authorization' in (headers or {})))
            def getresponse(me):
                return NS(status=status,read=lambda n:json.dumps(payload or {}).encode())
            def close(me):pass
        return seen,patch.object(profiles.http.client,'HTTPConnection',Conn)
    def setUp(self):
        ProfileTests.setUp(self)
        profiles._last_test.clear()
        self.links=NS(model=NS(poll=lambda:None),key='gateway-key-X9')
        self.k=self.op()
    def run_it(self,ident=None,**kw):
        return profiles.run_test(self.links,ident or self.k,'a'*24,**kw)
    def test_success_is_public_and_secret_free(self):
        seen,ctx=self.fake(payload=dict(ok=True,latency=321,reply='{"ok":"pong"}',status=200,secret=self.key))
        with ctx:r=self.run_it()
        self.assertEqual(r,dict(ok=True,category='',status=200,latency=321,reply='{"ok":"pong"}',message=''))
        self.assertEqual(seen[1],('POST','/profile-test/'+self.k+'/'+'a'*24,True))
        self.assertEqual(seen[0][1:3],('127.0.0.1',18766))
        self.assertNotIn(self.key,str(r))
        self.assertEqual(self.a.controls['apiProfile'],'')
    def test_failures_have_plain_chinese(self):
        for category,status,words in [('auth',401,'密钥'),('notfound',404,'模型'),('ratelimit',429,'限流'),
                ('server',503,'服务商'),('timeout',0,'超时'),('network',0,'无法连接'),('format',200,'无法识别'),('key',0,'密钥')]:
            profiles._last_test.clear()
            _,ctx=self.fake(payload=dict(ok=False,category=category,status=status,latency=12))
            with ctx:r=self.run_it()
            with self.subTest(category=category):
                self.assertFalse(r['ok'])
                self.assertIn(words,r['message'])
                self.assertEqual(r['category'],category)
        self.assertIn('HTTP 401',profiles.test_message('auth',401))
        self.assertNotIn('HTTP',profiles.test_message('format',200))
    def test_gateway_down_busy_and_spacing(self):
        r=profiles.run_test(NS(model=None,key='x'),self.k,'b'*24)
        self.assertEqual(r['category'],'gateway')
        profiles._last_test.clear()
        _,ctx=self.fake(payload=dict(ok=True,latency=1,reply='x'))
        with ctx:
            self.assertTrue(self.run_it(clock=lambda:100.0)['ok'])
            self.assertEqual(self.run_it(clock=lambda:101.0)['category'],'wait')
            self.assertTrue(self.run_it(clock=lambda:104.5)['ok'])
        self.assertTrue(profiles._test_lock.acquire())
        try:self.assertEqual(self.run_it()['category'],'busy')
        finally:profiles._test_lock.release()
        self.assertRaises(profiles.Error,profiles.run_test,self.links,'bad','c'*24)
    def test_studio_route_checks_version_and_does_not_switch(self):
        import threading,sqlite3
        from luo import studio
        a=self.a
        a.mutex=threading.RLock();a.live=True;a.halt=threading.Event();a.stop=a.halt
        a.links=self.links;a.plan=True
        a.meter=sqlite3.connect(':memory:');a.meter.execute('CREATE TABLE ops(ts,lane,task,outcome,prompt,completion,charged)')
        a.headers=NS(get_content_type=lambda:'application/json')
        seen,ctx=self.fake(payload=dict(ok=True,latency=5,reply='pong'))
        with patch.object(studio.liveconfig,'exists_unchanged',return_value=True),ctx:
            before=dict(a.controls)
            out=studio.Studio.action(a,'profile-test',dict(id=self.k,version=c.version(a.controls)))
            self.assertTrue(out['ok'])
            self.assertEqual(a.controls,before)
            self.assertEqual(a.meter.execute('SELECT lane,task,outcome,charged FROM ops').fetchall(),[('test','连接测试','ok',0)])
            self.assertRaises(Exception,studio.Studio.action,a,'profile-test',dict(id=self.k,version='stale'))
            self.assertRaises(Exception,studio.Studio.action,a,'profile-test',dict(id='f'*32,version=c.version(a.controls)))
