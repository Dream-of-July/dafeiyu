"""Synthetic catalogue only. No adapter, service, private files or model requests."""
import base64, hashlib, json, sqlite3, unittest
import threading, time
from types import SimpleNamespace
from unittest.mock import patch
import test_emoji_library as fixture
from luo import emoji_library as lib, limits, qq
from copy import deepcopy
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
        self.fx.batch()
        self.assertFalse(self.gallery.resolve(old,'20'))
        self.assertFalse(self.gallery.resolve(old,'10'))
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
        self.assertEqual(self.gallery.stats('20')['auto_reviewable'],1)
        calls=[]
        self.fx.batch(lambda images:calls.extend(images) or fixture.good(images))
        self.fx.reload()
        self.gallery=self.fx.gallery
        for r in ('10','30'):
            self.assertTrue(self.gallery.resolve(key,r))
        self.fx.batch(lambda images:self.fail('already reviewed'))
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
            key,=self.fx.pending(data=data,reviewer=lambda images:calls.extend(images) or fixture.good(images))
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
        self.fx.batch(remove)
        self.assertFalse(self.gallery.resolve(key,'10'))
        self.enable()
        self.assertFalse(self.gallery.keep('10',fixture.png(),'无语',100))
        self.assertFalse(self.gallery.resolve(key,'10'))
        self.assertFalse(self.gallery.preview('10',key))
        self.assertFalse(self.gallery.page('10')['total'])
        with self.assertRaises(ValueError):self.gallery.review('10',key,'approved','感谢')

    def test_only_explicit_no_deletes_and_allows_recollection(self):
        self.enable()
        keys=[self.fx.pending(data=fixture.png(i))[0] for i in range(4)]
        self.fx.batch(lambda images:{'图A':' 不 要 ','图B':'不要紧','图C':None,'图D':False,'图E':'不要'})
        self.fx.reload()
        album=self.fx.gallery
        self.assertNotIn(keys[0],album._keys)
        self.assertFalse((album.root/(hashlib.sha256(fixture.png()).hexdigest()+'.png')).exists())
        self.assertEqual(album._meta('10',keys[1])['note'],'不要紧')
        for key in keys[2:]:
            self.assertTrue(album.preview('10',key))
            self.assertEqual(album.doc['entries'][album._keys[key]]['attempts'],1)
            self.assertFalse(album.resolve(key,'10'))
        self.assertEqual(album.keep('10',fixture.png(),'又看中了',123),keys[0])

    def test_manual_decisions_apply_across_rooms(self):
        self.enable()
        for i,state in enumerate(('disabled','removed','approved',None)):
            key,=self.fx.pending(data=fixture.png(i))
            self.fx.pending('30',data=fixture.png(i))
            self.gallery.review('30',key,state,note='保留' if i>=2 else None)
        self.fx.reload()
        self.assertEqual(self.fx.gallery.stats('10')['auto_reviewable'],0)
        self.assertEqual(self.fx.gallery.page('10','auto')['total'],0)
        self.fx.batch(lambda images:self.fail('manual record'))
        self.assertEqual(self.fx.gallery.stats('10')['total'],4)

    def worker(self):
        self.enable()
        db=self.fx.db
        db.execute('CREATE TABLE ops(task TEXT, ts INTEGER)')
        self.calls=[]
        self.batches=[]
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
            self.batches.append(images)
            result=self.action(images)
            pool.billed+=1
            db.execute('INSERT INTO ops VALUES (?,?)',(payload['task'],stamp))
            return result
        pool=SimpleNamespace(client=SimpleNamespace(),usage=lambda now:self.usage,generate=generate,billed=0)
        self.pool=pool
        self.run_batch=lambda:lib.recognize_batch(self.app,lambda _:pool)

    def test_unbilled_defer_and_controls(self):
        self.worker()
        key,=self.fx.pending()
        for switch in ('review','collect'):
            self.app.controls[switch]=False
            self.run_batch()
            self.app.controls[switch]=True
        self.app.settings['auto']=False
        self.run_batch()
        self.app.settings['auto']=True
        self.usage.update(calls=96)
        self.run_batch()
        self.usage.update(calls=0,charged_tokens=200000)
        self.run_batch()
        self.usage.update(charged_tokens=0)
        self.app.live._pending['busy']=True
        self.run_batch()
        self.app.live._pending.clear()
        self.app.live_allowed=lambda r:False
        self.run_batch()
        self.app.live_allowed=lambda r:True
        self.assertFalse(self.calls)
        def budget(uri):raise ModelError('budget')
        self.action=budget
        self.run_batch()
        self.assertTrue(self.gallery.page('10','auto')['total'])
        self.assertNotIn('review',self.gallery.doc)
        def after(uri):
            self.app.live._pending['synthetic']=True
            return fixture.good(uri)
        self.action=after
        self.run_batch()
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
        self.run_batch()
        self.assertFalse(self.gallery.resolve(key,'10'))
        self.assertTrue(self.gallery._meta('10',key)['auto_reviewable'])
        self.app.controls['review']=True
        self.action=fixture.good
        self.run_batch()
        self.assertEqual(len(self.calls),2)
        self.assertTrue(self.gallery.resolve(key,'10'))
        key,=self.fx.pending(data=fixture.png(2))
        self.fx.pending(data=fixture.png(3))
        before=deepcopy(self.gallery.doc)
        def timeout(images):raise ModelError('timeout')
        self.action=timeout
        self.run_batch()
        self.run_batch()
        self.assertEqual(len(self.calls),4)
        self.assertEqual(self.gallery.doc['entries'],before['entries'])
        self.assertFalse(self.gallery._working)
        self.assertFalse(self.gallery.resolve(key,'10'))
        self.gallery.review('10',key,'disabled','无语')
        with self.assertRaises(ValueError):self.gallery.review('10',key,'approved','无语')

    def test_daily_quota_across_rooms_restarts_and_utc_midnight(self):
        self.worker()
        for i in range(12):
            key,=self.fx.pending(data=fixture.png(i))
            self.gallery.doc['entries'][self.gallery._keys[key]]['source']='legacy'
        self.fx.pending('30',data=fixture.png(0))
        self.fx.pending('30',data=fixture.gif(7))
        limits.save(self.fx.home,dict(sticker_reviews_per_day=0))
        with patch.object(time,'time',return_value=172799):
            self.run_batch()
            self.assertEqual(self.calls,[])
            limits.save(self.fx.home,dict(sticker_reviews_per_day=10))
            self.run_batch()
            self.fx.reload()
            self.gallery=self.app.album=self.fx.gallery
            self.run_batch()
            self.fx.reload()
            self.gallery=self.app.album=self.fx.gallery
            self.run_batch()
            self.run_batch()
            self.assertEqual(self.calls,['整理表情']*3)
            self.assertEqual(list(map(len,self.batches)),[4,4,2])
            self.assertEqual(self.gallery.stats()['auto_reviewable'],3)
            self.assertEqual(self.gallery.doc['review'],dict(day='1970-01-02',count=10))
        with patch.object(time,'time',return_value=172800):
            self.run_batch()
            self.assertEqual(list(map(len,self.batches)),[4,4,2,3])
            self.assertEqual(self.gallery.stats()['auto_reviewable'],0)

    def test_mixed_preview_and_duplicate(self):
        self.worker()
        self.fx.pending('30',data=fixture.gif(3))
        self.fx.pending('10',data=fixture.gif(3))
        self.fx.pending('10',data=fixture.png(2))
        with patch.object(lib.preview_image,'model_image',side_effect=lambda uri:uri) as render, \
             patch.object(lib.preview_image,'glimpse',side_effect=lambda uri:uri) as glimpse:
            self.run_batch()
        self.assertEqual(self.calls,['整理表情'])
        self.assertEqual([base64.b64decode(x.split(',')[1]) for x in self.batches[0]],[fixture.gif(3),fixture.png(2)])
        self.assertEqual(render.call_count,2)
        self.assertEqual(glimpse.call_args_list,render.call_args_list)
        self.assertEqual(self.gallery.doc['review']['count'],2)

    def test_failed_batch_waits_behind_the_others(self):
        self.worker()
        for i in range(8):self.fx.pending(data=fixture.png(i))
        def fail(images):
            self.pool.billed+=1
            raise ModelError('timeout')
        self.action=fail
        self.run_batch()
        self.action=lambda images:{}
        self.run_batch()
        first,second=self.batches
        self.assertEqual((len(first),len(second)),(4,4))
        self.assertFalse(set(first) & set(second))

    def test_failed_save_leaves_whole_batch_and_files(self):
        self.worker()
        keys=[self.fx.pending(data=fixture.png(i))[0] for i in range(3)]
        self.action=lambda images:{'图A':'不要','图B':'笑'}
        before=deepcopy(self.gallery.doc)
        with patch.object(self.gallery,'_save',side_effect=OSError),self.assertRaises(OSError):
            self.run_batch()
        self.assertEqual(self.gallery.doc,before)
        self.assertFalse(self.gallery._working)
        self.fx.reload()
        self.assertEqual(self.fx.gallery.doc,before)
        for key in keys:self.assertTrue(self.fx.gallery.preview('10',key))

    def test_guard_and_quota_rechecked_at_attempt(self):
        self.worker()
        self.fx.pending()
        before=deepcopy(self.gallery.doc)
        def queued(*args):
            self.assertTrue(self.pool.guard())
            self.app.live._pending['busy']=True
            self.assertFalse(self.pool.guard())
            self.app.live._pending.clear()
            limits.save(self.fx.home,dict(sticker_reviews_per_day=0))
            self.pool.before_attempt()
            self.fail('sent after quota was lowered')
        self.pool.generate=queued
        self.run_batch()
        self.assertEqual(self.gallery.doc,before)
        self.assertFalse(self.gallery._working)

    def test_manual_disable_during_batch_survives_no_and_trim(self):
        self.worker()
        key,=self.fx.pending()
        self.fx.pending('30')
        def disable(images):
            with patch.object(self.gallery,'_space',return_value=0):
                self.assertEqual(self.gallery.trim(),0)
            self.gallery.review('30',key,'disabled')
            self.assertFalse(self.pool.guard())
            return {'图A':'不要'}
        self.action=disable
        self.run_batch()
        self.fx.reload()
        self.assertTrue(self.fx.gallery.preview('10',key))
        self.assertEqual(self.fx.gallery.stats('30')['disabled'],1)
        self.assertEqual(self.fx.gallery.stats()['auto_reviewable'],0)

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
        keys=[self.fx.pending(data=fixture.png(i))[0] for i in range(4)]
        result=dict(choices=[dict(message=dict(content=json.dumps(fixture.good(keys))))],
                    usage=dict(prompt_tokens=101,completion_tokens=19,total_tokens=120))
        with patch('luo.model._post',return_value=result) as mock:
            app.settings['tokens']=1
            lib.recognize_batch(app,Pool)
            self.assertFalse(mock.called)
            self.assertEqual(self.gallery.stats('10')['auto_reviewable'],4)
            app.settings['tokens']=250000
            for _ in range(2):lib.recognize_batch(app,Pool)
            self.assertEqual(mock.call_count,1)
            for key in keys:self.assertTrue(self.gallery.resolve(key,'10'))
            self.assertEqual(tuple(app.meter.execute('SELECT task,outcome,charged FROM ops').fetchone()),
                             ('整理表情','ok',120))
            self.fx.pending(data=fixture.png(4))
            mock.side_effect=ModelError('timeout')
            for _ in range(2):lib.recognize_batch(app,Pool)
            self.assertEqual(mock.call_count,3)
            self.assertEqual(app.meter.execute('SELECT count(*) FROM ops').fetchone()[0],3)
            self.assertEqual(self.gallery.stats()['auto_reviewable'],1)
            self.assertEqual(self.gallery.doc['review']['count'],6)

if __name__=='__main__':unittest.main()
