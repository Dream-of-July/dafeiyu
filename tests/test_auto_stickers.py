"""Synthetic catalogue only. No adapter, service, private files or model requests."""
import base64, hashlib, json, sqlite3, unittest
import threading, time
from types import SimpleNamespace
from unittest.mock import patch
import test_emoji_library as fixture
from luo import emoji_library as lib, qq
from luo.model import ModelError

class Auto(unittest.TestCase):
    def setUp(self):
        self.fx=fixture.Checks()
        self.fx.setUp()
        self.addCleanup(self.fx.doCleanups)
        self.gallery=self.fx.gallery

    def enable(self):
        self.gallery.enable_auto_collection()
        self.fx.reload()
        self.gallery=self.fx.gallery

    def test_authorization(self):
        old,=self.fx.pending('20')
        self.enable()
        self.assertEqual(self.gallery.collect,set(self.fx.rooms))
        with self.assertRaises(ValueError):self.gallery.preview('10',old)
        self.assertFalse(self.gallery.auto_review('20',old,fixture.good)['usable'])
        key=self.gallery.keep('20',fixture.png(1),'无语',100)
        self.assertTrue(self.gallery.resolve(key,'20'))
        self.assertFalse(self.gallery.resolve(key,'30'))
        # Posted in 30 by someone there, so it may be used in 30. Room 10 never had it.
        self.assertEqual(self.gallery.keep('30',fixture.png(1),'无语',100),key)
        self.assertTrue(self.gallery.resolve(key,'30'))
        self.assertFalse(self.gallery.resolve(key,'10'))
        self.assertTrue(self.gallery.keep('30',fixture.png(2),'无语',100))
        subset=lib.Library(self.fx.home,self.fx.bot,['10'])
        subset.enable_auto_collection()
        self.assertEqual(subset.enabled,{'10'})
        self.assertFalse(subset.resolve(key,'20'))
        self.fx.reload()
        self.assertEqual(self.fx.gallery.enabled,set(self.fx.rooms))
        self.assertTrue(self.fx.gallery.resolve(key,'20'))

    def test_legacy_scope_and_single_model_call(self):
        key,=self.fx.pending()
        rec=self.gallery.doc['entries'][self.gallery._keys[key]]
        g=rec['groups']['10']
        rec.update(source='legacy')
        g.update(auto=False,reason='待指定情绪')
        rec['groups']['20']=dict(g,lock=True)
        rec['groups']['30']=dict(g,reason='核对画面内容')
        self.gallery._save()
        self.enable()
        self.assertEqual(self.gallery.stats('10')['auto_reviewable'],1)
        self.assertFalse(self.gallery.stats('20')['auto_reviewable'])
        calls=[]
        for r in ('10','30'):
            self.assertTrue(self.gallery.auto_review(r,key,lambda uri:calls.append(uri) or fixture.good(uri))['usable'])
            self.fx.reload()
            self.gallery=self.fx.gallery
        self.assertEqual(len(calls),1)
        self.assertFalse(self.gallery.resolve(key,'20'))

    def test_qq_metadata(self):
        self.enable()
        raw=dict(self_id=self.fx.bot,post_type='message',message_type='group',group_id='10',user_id='111',
                 message_id='330',message=[dict(type='image',data={'sub_type':0,'file':'base64://'+base64.b64encode(fixture.png()).decode()})])
        for tag in ('[图片]','聊天截图','[照片]','[动画表情]'):
            raw['message'][0]['data']['summary']=tag
            parsed=qq.parse(raw,self.fx.bot,self.fx.db)
            self.assertEqual(len(parsed['images']),1)
            self.assertEqual(self.gallery.stats()['total'],0)
            self.assertFalse(hasattr(self.gallery,'observe'))

    def test_animation_uses_verified_grid_and_sends_original(self):
        self.enable()
        data=fixture.gif(2)
        checked='data:image/jpeg;base64,'+base64.b64encode(fixture.png(6)).decode()
        calls=[]
        with patch.object(lib.preview_image,'model_image',return_value=checked),patch.object(lib.preview_image,'moments',return_value=2):
            key,=self.fx.pending(data=data,reviewer=lambda uri:calls.append(uri) or fixture.good(uri))
        self.fx.reload()
        expected='data:image/gif;base64,'+base64.b64encode(data).decode()
        self.assertEqual(calls,[checked])
        self.assertEqual(self.fx.gallery.resolve(key,'10'),expected)
        self.assertEqual(self.fx.gallery.offer(self.fx.db,'10','无语',100)[0]['uri'],expected)
        f=self.gallery.root/(hashlib.sha256(data).hexdigest()+'.gif')
        self.assertEqual(f.read_bytes(),data)
        f.write_bytes(fixture.gif(7))
        self.assertFalse(self.fx.gallery.resolve(key,'10'))

    def test_removal_cannot_reactivate_or_repeat(self):
        self.enable()
        key,=self.fx.pending()
        def remove(uri):
            self.gallery.review('10',key,'removed')
            return fixture.good(uri)
        self.assertFalse(self.gallery.auto_review('10',key,remove)['usable'])
        self.enable()
        self.assertFalse(self.gallery.keep('10',fixture.png(),'无语',100))
        self.assertFalse(self.gallery.resolve(key,'10'))
        self.assertFalse(self.gallery.preview('10',key))
        self.assertFalse(self.gallery.page('10')['total'])
        with self.assertRaises(ValueError):self.gallery.review('10',key,'approved','感谢')

    def test_safety(self):
        self.enable()
        for i,k in enumerate(('safe','no_sensitive','sticker','no_person','keep')):
            key,=self.fx.pending(data=fixture.png(i),reviewer=lambda uri:dict(fixture.good(uri),**{k:False}))
            self.enable()
            self.assertFalse(self.gallery.auto_review('10',key,fixture.good)['usable'])
            self.assertFalse(self.gallery.resolve(key,'10'))
            if k!='keep':
                with self.assertRaises(ValueError):self.gallery.review('10',key,'approved','感谢')

    def worker(self):
        self.enable()
        db=self.fx.db
        db.execute('CREATE TABLE ops(task TEXT, ts INTEGER)')
        self.calls=[]
        self.usage=dict(calls=0,charged_tokens=0)
        self.action=fixture.good
        self.app=SimpleNamespace(album=self.gallery,meter=db,controls=dict(collect=True,review=True),
            halt=threading.Event(),stop=threading.Event(),live=SimpleNamespace(_pending={},last_received=0),
            settings=dict(auto=True,tokens=250000,daily=120),live_allowed=lambda r:True,
            transport=SimpleNamespace(connected=True))
        def generate(system,payload,images,stamp):
            self.assertTrue(pool.guard())
            self.assertIs(pool.background,True)
            pool.before_attempt()
            self.assertIn('JSON',system)
            self.assertEqual(set(payload),{'task'})
            self.calls.append(payload['task'])
            result=self.action(images[0])
            pool.billed+=1
            db.execute('INSERT INTO ops VALUES (?,?)',(payload['task'],stamp))
            return result
        pool=SimpleNamespace(client=SimpleNamespace(),usage=lambda now:self.usage,generate=generate,billed=0)
        self.run_one=lambda cursor=0:lib.recognize_one(self.app,lambda _:pool,cursor)

    def test_unbilled_defer_and_controls(self):
        self.worker()
        key,=self.fx.pending()
        for switch in ('review','collect'):
            self.app.controls[switch]=False
            self.run_one()
            self.app.controls[switch]=True
        self.app.settings['auto']=False
        self.run_one()
        self.app.settings['auto']=True
        self.usage.update(calls=96)
        self.run_one()
        self.usage.update(calls=0)
        self.assertFalse(self.calls)
        def budget(uri):raise ModelError('budget')
        self.action=budget
        self.run_one()
        self.assertTrue(self.gallery.page('10','auto')['total'])
        def after(uri):
            self.app.live._pending['synthetic']=True
            return fixture.good(uri)
        self.action=after
        self.run_one()
        self.assertTrue(self.gallery.resolve(key,'10'))
        self.gallery.review('10',key,'disabled')
        self.assertFalse(self.gallery.resolve(key,'10'))
        self.assertTrue(self.gallery.review('10',key,'approved','惊讶')['usable'])

    def test_cancel_and_uncertain(self):
        self.worker()
        key,=self.fx.pending()
        def pause(uri):
            self.app.controls['review']=False
            return fixture.good(uri)
        self.action=pause
        self.run_one()
        self.assertFalse(self.gallery.resolve(key,'10'))
        self.app.controls['review']=True
        self.run_one()
        self.assertEqual(len(self.calls),1)
        key,=self.fx.pending(data=fixture.png(2))
        def timeout(uri):raise ModelError('timeout')
        self.action=timeout
        self.run_one()
        self.run_one()
        self.assertEqual(len(self.calls),2)
        self.assertFalse(self.gallery.resolve(key,'10'))
        self.gallery.review('10',key,'disabled','无语')
        with self.assertRaises(ValueError):self.gallery.review('10',key,'approved','无语')

    def test_budget_and_rotation(self):
        self.worker()
        for i in range(4):
            key,=self.fx.pending(data=fixture.png(i))
            self.gallery.doc['entries'][self.gallery._keys[key]]['source']='legacy'
        key,=self.fx.pending('30',data=fixture.png(7))
        cursor=self.run_one()
        self.assertTrue(self.gallery.resolve(key,'30'))
        for i in range(6):cursor=self.run_one(cursor)
        self.assertEqual(self.calls,['表情识别','旧表情识别','旧表情识别'])
        self.fx.db.executemany('INSERT INTO ops VALUES (?,?)',[('表情审核',int(time.time()))]*7)
        self.fx.pending(data=fixture.png(9))
        self.run_one(cursor)
        self.assertEqual(len(self.calls),3)

    def test_pool_and_ledger(self):
        from luo.studio import CallGate,Pool
        self.worker()
        app=self.app
        app.meter=sqlite3.connect(':memory:')
        self.addCleanup(app.meter.close)
        app.meter.row_factory=sqlite3.Row
        app.meter.execute('CREATE TABLE ops(ts,lane,task,outcome,prompt,completion,charged)')
        app.meter_gate=CallGate()
        app.session=dict(lane='local',base='http://127.0.0.1:18766/v1',model='synthetic')
        app.links=None
        key,=self.fx.pending()
        result=dict(choices=[dict(message=dict(content=json.dumps(fixture.good(''))))],
                    usage=dict(prompt_tokens=101,completion_tokens=19,total_tokens=120))
        with patch('luo.model._post',return_value=result) as mock:
            app.settings['tokens']=1
            lib.recognize_one(app,Pool)
            self.assertFalse(mock.called)
            self.assertEqual(self.gallery.stats('10')['auto_reviewable'],1)
            app.settings['tokens']=250000
            for _ in range(2):lib.recognize_one(app,Pool)
            self.assertEqual(mock.call_count,1)
            self.assertTrue(self.gallery.resolve(key,'10'))
            self.assertEqual(tuple(app.meter.execute('SELECT task,outcome,charged FROM ops').fetchone()),
                             ('表情识别','ok',120))
            self.fx.pending(data=fixture.png(2))
            mock.side_effect=ModelError('timeout')
            for _ in range(2):lib.recognize_one(app,Pool)
            self.assertEqual(mock.call_count,2)
            self.assertEqual(app.meter.execute('SELECT count(*) FROM ops').fetchone()[0],2)

if __name__=='__main__':unittest.main()
