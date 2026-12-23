"""Offline fixtures only. No real account, external service, credentials or chat history."""
import json
from pathlib import Path
import tempfile
import threading
import unittest
from types import SimpleNamespace as Obj
from unittest.mock import patch

from luo import moderation as mod

BOT,OWNER,USER='10001','10002','10003'
ROOM,OTHER='20001','20002'
NOW=1780290000
TEXT='你是个废物'
BAD=dict(moderation='mute',signal='insult',evidence='废物',_single=True)
HOT=dict(available=True,emotion='生气')


class TestModerator(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.now=NOW
        fake=patch.object(mod,'_now',lambda:self.now)
        fake.start()
        self.addCleanup(fake.stop)
        self.wire=Obj(generation=1,connected=True,moderation=self.transport,verify_recall=self.verify_recall,recall=self.recall)
        self.role='admin'
        self.target='member'
        self.allowed=True
        self.confirm=True
        self.fail_transport=False
        self.before=lambda:None
        self.override=False
        self.lookups,self.writes=[],[]
        self.app=Obj(bot=BOT,july=OWNER,rooms=[ROOM,OTHER],home=Path(tmp.name),
            transport=self.wire,halt=threading.Event(),live_allowed=lambda r:self.allowed,controls={},
            moderation_state=lambda r,u:HOT)
        self.policy=self.app.home/'moderation-policy.json'
        self.policy.write_text(json.dumps(dict(version=1,bot=BOT,owner=OWNER,rooms=self.app.rooms,
            enabled=True,protected=['10009'],limits=mod._CAP)))
        self.policy.chmod(0o600)
        self.until={}
        self.m=mod.Moderator(self.app)
        self.assertTrue(self.m.status(ROOM)['enabled'])

    def notify(self,r,u,sec,actor=BOT):
        self.m.notice(dict(post_type='notice',notice_type='group_ban',self_id=BOT,group_id=r,user_id=u,
              operator_id=actor,sub_type='ban' if sec else 'lift_ban',duration=sec,time=self.now),self.wire.generation)

    def transport(self,action,params,guard):
        r,u=str(params['group_id']),str(params.get('user_id',''))
        if action=='get_group_member_info':
            self.lookups.append((r,u))
            self.assertTrue(guard())
            return dict(group_id=r,user_id=u,role=self.role if u==BOT else self.target,
                        shut_up_timestamp=self.until.get((r,u),0))
        self.assertEqual(action,'set_group_ban')
        self.before()
        if not guard():raise ValueError()
        sec=params['duration']
        self.writes.append((r,u,sec))
        self.until[r,u]=self.now+sec
        if self.fail_transport:raise TimeoutError()
        if self.confirm:self.notify(r,u,sec)

    def verify_recall(self,r,u,mid,ts,text,guard):
        self.assertTrue(guard())
        self.assertFalse(any(x['source']==self.m._hash(r,'message',mid) for x in self.m._records))
        self.proof=(r,u,mid,ts,text)
        return True

    def recall(self,r,u,mid,ts,text,guard):
        self.assertEqual(self.proof,(r,u,mid,ts,text))
        self.proof=None
        self.assertTrue(any(x['source']==self.m._hash(r,'message',mid) and x['status']=='unknown'
                            for x in self.m._records))
        self.before()
        if not guard():raise ValueError()
        self.writes.append((r,u,mid))
        if self.fail_transport:raise TimeoutError()
        return True

    def request(self,mid='1',user=USER,room=ROOM,packet=BAD,text=TEXT,route='direct',age=0,state=HOT):
        return self.m.submit(room,user,mid,self.now-age,text,route,packet,state)

    def flush(self):
        while not self.m._q.empty():
            job=self.m._q.get_nowait()
            try:self.m._process(job)
            except (ValueError,TimeoutError):pass
            finally:
                self.m._waiting.discard(job.source)
                self.m._q.task_done()

    def mute(self):
        self.assertTrue(self.request())
        self.flush()
        self.assertEqual(self.writes,[(ROOM,USER,120)])
        return self.m.status(ROOM)['active'][0]['id']

    def test_protected_and_strict(self):
        for uid in (BOT,OWNER,'10009'):
            self.assertFalse(self.request(user=uid))
        self.assertFalse(self.request(route='review'))
        self.assertFalse(self.request(room='30003'))
        self.assertFalse(self.request(packet={**BAD,'_single':False}))
        self.assertFalse(self.request(packet={**BAD,'evidence':'垃圾'}))
        self.assertFalse(self.request(packet={**BAD,'signal':'tease'}))
        self.assertFalse(self.request(text='有人说你是个废物'))
        self.assertFalse(self.request(text='你看新闻那个骗子真是个废物'))
        self.assertFalse(self.request(state=dict(available=True,emotion='平静')))
        self.assertFalse(self.request(age=31))
        self.assertFalse(self.writes)

    def test_no_incidental_or_quoted_attack(self):
        for text,clue in [('垃圾','垃圾'),('滚','滚'),('你滚动页面','你滚'),('你垃圾分类做得很好','垃圾'),
                          ('你是个废物利用专家','废物'),('你妈今天还好吗','你妈'),
                          ('你有病假单吗','有病'),('你去死海了吗','去死'),('你是个废物？','废物'),
                          ('他昨天骂我你是个废物','废物'),('示例：你是个废物','废物'),
                          ('大肥鱼，他是个废物','废物'),('我不是说你是个废物','废物')]:
            with self.subTest(text=text):
                self.assertFalse(self.request(text=text,packet={**BAD,'evidence':clue}))
                self.assertFalse(mod.is_attack(text))
        self.assertFalse(self.writes)

    def test_targeted_attack(self):
        for text in (TEXT,'大肥鱼，你就是个废物！','你这个傻逼','你他妈是个畜生','你去死吧！','操你妈'):
            self.assertTrue(mod.is_attack(text),text)
        self.assertFalse(mod.is_attack(None))
        self.assertFalse(self.request(text=TEXT,packet={**BAD,'evidence':'你是'}))

    def test_recall_reserves_after_verification(self):
        packet={**BAD,'moderation':'recall','category':'abuse'}
        self.wire.verify_recall=lambda *args:False
        self.assertTrue(self.request(packet=packet))
        self.flush()
        self.assertFalse(self.writes)
        self.assertFalse(self.m._records)
        self.wire.verify_recall=self.verify_recall
        for mid in ('2','3'):
            self.assertTrue(self.request(mid,packet=packet))
            self.flush()
        self.assertEqual(len(self.writes),2)

    def test_role_retry_after_temporary_failure(self):
        self.role='unknown'
        self.m._maintenance()
        self.assertEqual(self.m.status(ROOM)['role'],'unknown')
        self.role='admin'
        self.now+=1
        self.m._maintenance()
        self.assertEqual(len(self.lookups),2)
        self.now+=30
        self.m._maintenance()
        self.assertEqual(self.m.status(ROOM)['role'],'admin')
        self.assertEqual(len(self.lookups),4)

    def test_names_only_displayed_in_matching_room(self):
        self.app.directory=Obj(roster={ROOM:{'members':{USER:{'name':'本群称呼'}}},
                                       OTHER:{'members':{USER:{'name':'其他称呼'}}}})
        self.mute()
        self.assertEqual(self.m.status(ROOM)['active'][0].get('name'),'本群称呼')
        self.assertEqual(self.m.status(OTHER)['active'],[])
        self.assertNotIn('本群称呼',self.m._file.read_text())
        self.app.directory.roster[ROOM]['members'][USER]['name']=USER
        self.assertFalse(self.m.status(ROOM)['active'][0].get('name'))

    def test_roles_connections(self):
        self.m._maintenance()
        self.m._maintenance()
        self.assertEqual(len(self.lookups),2)
        self.assertEqual(self.m.status(ROOM)['role'],'admin')
        self.wire.generation+=1
        self.assertEqual(self.m.status(ROOM)['role'],'unknown')
        self.role='member'
        self.m._maintenance()
        self.assertEqual(self.m.status(ROOM)['role'],'member')
        self.request()
        self.flush()
        self.role='admin'
        self.target='owner'
        self.request('2')
        self.flush()
        self.assertFalse(self.writes)

    def test_recheck_existing(self):
        self.until[ROOM,USER]=self.now+500
        self.request()
        self.flush()
        self.assertFalse(self.writes)

    def test_release_manual_after_proof(self):
        token=self.mute()
        self.app.controls['moderateRelease']=False
        self.assertFalse(self.m.release(OTHER,token))
        self.assertTrue(self.m.release(ROOM,token))
        self.flush()
        self.assertEqual(self.writes[-1],(ROOM,USER,0))
        self.assertFalse(self.m.release(ROOM,token))
        self.assertNotIn(TEXT,self.m._file.read_text())
        self.assertNotIn('uid',self.m.status(ROOM)['recent'][0])

    def test_no_notice_no_release(self):
        self.confirm=False
        token=self.mute()
        self.assertFalse(self.m.release(ROOM,token))
        self.assertFalse(self.m.status(ROOM)['active'][0]['can_release'])

    def test_operator_override(self):
        token=self.mute()
        self.assertTrue(self.m.release(ROOM,token))
        self.before=lambda:self.notify(ROOM,USER,120,'14000')
        self.flush()
        self.assertEqual(len(self.writes),1)

    def test_timestamp_override(self):
        token=self.mute()
        self.until[ROOM,USER]+=1
        self.m.release(ROOM,token)
        self.flush()
        self.assertEqual(len(self.writes),1)

    def test_reconnect_no_release(self):
        token=self.mute()
        self.wire.generation+=1
        self.assertFalse(self.m.release(ROOM,token))

    def test_cooling(self):
        self.mute()
        self.now+=61
        self.app.moderation_state=lambda r,u:dict(available=True,emotion='平静')
        self.app.controls['moderateRelease']=False
        self.m._maintenance()
        self.flush()
        self.assertEqual(len(self.writes),1)
        self.app.controls['moderateRelease']=True
        self.m._maintenance()
        self.flush()
        self.assertEqual(self.writes[-1][-1],0)

    def test_lighter_mood_needs_half_of_this_mute(self):
        self.assertTrue(self.request('5',room=OTHER,packet={**BAD,'moderation':'recall','category':'abuse'}))
        self.flush()
        self.assertTrue(self.request())
        self.flush()
        self.assertEqual(self.writes[-1],(ROOM,USER,300))
        self.app.moderation_state=lambda *args:dict(HOT,mood='轻快')
        self.now+=61
        self.m._maintenance()
        self.flush()
        self.assertEqual(len(self.writes),2)
        self.now+=89
        self.m._maintenance()
        self.flush()
        self.assertEqual(self.writes[-1],(ROOM,USER,0))

    def test_lighter_mood_cannot_undo_other_operator(self):
        self.mute()
        self.notify(ROOM,USER,120,'14000')
        self.app.moderation_state=lambda *args:dict(HOT,mood='轻快')
        self.now+=61
        self.m._maintenance()
        self.flush()
        self.assertEqual(len(self.writes),1)

    def test_lighter_mood_must_still_be_current(self):
        self.mute()
        self.app.moderation_state=lambda *args:dict(HOT,mood='轻快')
        self.now+=61
        self.m._maintenance()
        self.assertEqual(self.m._q.qsize(),1)
        self.app.moderation_state=lambda *args:dict(HOT,mood='平常')
        self.flush()
        self.assertEqual(len(self.writes),1)

    def test_lighter_mood_rechecks_active_source(self):
        self.mute()
        self.app.moderation_state=lambda *args:dict(HOT,mood='轻快')
        self.now+=61
        self.m._maintenance()
        self.until[ROOM,USER]+=20
        self.flush()
        self.assertEqual(len(self.writes),1)

    def test_release_apology(self):
        self.mute()
        self.assertTrue(self.request('2',packet=dict(_single=True,moderation='release',signal='apology',evidence='抱歉'),
                 text='抱歉',state=dict(available=True,emotion='缓和')))
        self.flush()
        self.assertEqual(self.writes[-1][-1],0)

    def test_control_guard_and_pause(self):
        self.before=lambda:self.app.controls.update(moderateMute=False)
        self.request()
        self.flush()
        self.assertFalse(self.writes)
        self.m.toggle(False)
        self.m=mod.Moderator(self.app)
        self.assertFalse(self.m.status(ROOM)['enabled'])
        self.assertFalse(self.request('2'))

    def test_unknown_persistent(self):
        self.fail_transport=True
        self.request()
        self.flush()
        self.assertEqual(self.m.status(ROOM)['recent'][0]['status'],'unknown')
        self.m=mod.Moderator(self.app)
        self.assertFalse(self.request())
        self.assertEqual(len(self.writes),1)

    def test_revoke_while_queued(self):
        self.request()
        self.m.revoke()
        self.flush()
        self.assertFalse(self.writes)

    def test_policy_replaced(self):
        self.request()
        self.policy.write_text('{}')
        self.flush()
        self.assertFalse(self.writes)
        self.assertFalse(self.m.status(ROOM)['enabled'])

    def test_one_failed_write_does_not_close_moderation(self):
        full=patch.object(mod.emoji_library,'_write',side_effect=OSError(28,'full'))
        with full:
            self.assertTrue(self.request('8'))
            self.flush_failing()
            self.assertRaises(OSError,self.m.toggle,False)
        self.assertFalse(self.writes)
        self.assertFalse(self.m._records)
        self.assertTrue(self.m.status(ROOM)['enabled'])
        self.now+=1
        self.mute()
        self.assertFalse(self.m.toggle(False))
        with full:self.assertRaises(OSError,self.m.toggle,True)
        self.assertFalse(self.m.status(ROOM)['enabled'])
        self.assertTrue(self.m.toggle(True))
        self.assertTrue(mod.Moderator(self.app).status(ROOM)['enabled'])

    def test_a_write_that_failed_after_the_file_changed_still_closes(self):
        write=mod.emoji_library._write
        def late(path,data):
            write(path,data)
            raise OSError(5,'io')
        with patch.object(mod.emoji_library,'_write',late):
            self.assertTrue(self.request())
            self.flush_failing()
        self.assertFalse(self.writes)
        self.assertFalse(self.m.status(ROOM)['enabled'])

    def flush_failing(self):
        with self.assertRaises(OSError):self.m._process(self.m._q.get_nowait())

    def test_an_automatic_mute_that_never_left_costs_nothing(self):
        for error in (ValueError('busy'),mod.onebot.Rejected('rejected')):
            self.now+=1
            def refuse():raise error
            self.before=refuse
            self.assertTrue(self.request(str(self.now)))
            self.flush()
            status=self.m.status(ROOM)
            self.assertEqual((status['active'],status['recent'][0]['status']),([],'blocked'))
        self.before=lambda:None
        self.now+=1
        self.assertTrue(self.request('9'))
        self.flush()
        self.assertEqual(self.writes,[(ROOM,USER,120)])  # The first one is the short one.

    def test_the_role_is_renewed_before_it_expires(self):
        self.m._maintenance()
        self.now+=545
        seen=[]
        ask=self.wire.moderation
        def renewing(*args):
            seen.append(self.m.status(ROOM)['available'])
            return ask(*args)
        self.wire.moderation=renewing
        self.m._maintenance()
        self.assertEqual(seen,[True,True])  # One question for each group. She stays able to act meanwhile.
        self.now+=100
        self.assertTrue(self.m.status(ROOM)['available'])

    def test_recall_evidence(self):
        packet={**BAD,'moderation':'recall','category':'abuse'}
        self.assertFalse(self.request(route='review',packet={**packet,'category':'spam'}))
        self.assertFalse(self.request(route='review',packet=packet,text='这是引用：你是个废物'))
        self.assertTrue(self.request(route='review',packet=packet))
        self.flush()
        self.assertEqual(self.writes,[(ROOM,USER,'1')])
        self.assertFalse(self.request('1'))
        self.app.controls['moderateRecall']=False
        self.assertFalse(self.request('2',packet=packet))

    def test_spam_count(self):
        packet=dict(moderation='recall',category='spam',evidence='代刷',_single=True)
        text='代刷返利推广返现加我微信'
        self.assertFalse(self.request(packet={**packet,'_repeat':2},text=text))
        self.assertTrue(self.request(packet={**packet,'_repeat':3},text=text))
        self.flush()
        self.assertEqual(len(self.writes),1)

    def test_real_worker_preflight_denial(self):
        self.target='admin'
        self.assertTrue(self.request())
        worker=threading.Thread(target=self.m.run,daemon=True)
        worker.start()
        try:
            self.m._q.join()
            self.assertFalse(self.writes)
            self.assertEqual(self.m.status(ROOM)['recent'][0]['status'],'blocked')
        finally:
            self.app.halt.set()
            worker.join(2)
        self.assertFalse(worker.is_alive())

    def test_real_worker_mute_shutdown(self):
        self.assertTrue(self.request())
        worker=threading.Thread(target=self.m.run,daemon=True)
        worker.start()
        try:
            self.m._q.join()
            self.assertEqual(len(self.writes),1)
            self.assertEqual(self.m.status(ROOM)['recent'][0]['status'],'sent')
        finally:
            self.app.halt.set()
            worker.join(2)
        self.assertFalse(worker.is_alive())

    def test_disabled_does_not_probe(self):
        self.m.toggle(False)
        self.m._maintenance()
        self.assertFalse(self.lookups)
        self.assertFalse(self.request())

    def test_shut_list_fallback(self):
        def without_timestamp(action,params,guard):
            if action=='get_group_shut_list':
                return [dict(group_id=r,user_id=u,shut_up_timestamp=end) for (r,u),end in self.until.items()]
            data=self.transport(action,params,guard)
            if type(data) is dict:data.pop('shut_up_timestamp')
            return data
        self.wire.moderation=without_timestamp
        token=self.mute()
        self.assertTrue(self.m.release(ROOM,token))
        self.flush()
        self.assertEqual(len(self.writes),2)

    def test_budget_shared_across_rooms(self):
        packet={**BAD,'moderation':'recall','category':'abuse'}
        for n in range(3):
            self.request(str(10+n),room=ROOM if n%2==0 else OTHER,packet=packet)
            self.flush()
        self.assertEqual(len(self.writes),2)
        for n in range(5):
            self.request(str(20+n),user=str(15000+n),packet=packet)
            self.flush()
        self.assertEqual(len(self.writes),5)


if __name__=='__main__':
    unittest.main()
