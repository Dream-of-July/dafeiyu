"""No network or model: drive the live message gate with in-memory frames."""
import json
from pathlib import Path
import tempfile
import threading
import time
import unittest
from types import SimpleNamespace as Obj
from unittest.mock import patch
from luo import onebot,private_inbox,qq_media,studio,controls
from test_private_media import PNG,frame

BOT,A,B,OWNER,OLD='10001','10002','10003','10004','10005'

class DynamicInbox(unittest.TestCase):
    def setUp(self):
        root=tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.now=int(time.time())
        self.enterContext(patch.object(time,'time',lambda:self.now))
        self.enterContext(patch.object(onebot.socket,'create_connection',side_effect=AssertionError('network')))
        self.enterContext(patch.object(onebot.bridge,'_handshake',return_value=None))
        self.enterContext(patch.object(studio.liveconfig,'exists_unchanged',return_value=True))
        self.calls,self.sent,self.status=[],[],[]
        self.before=lambda:None
        self.old={OLD}
        self.s=studio.Studio.__new__(studio.Studio)
        self.s.home=Path(root.name)
        self.s.plan={'configured':True}
        self.s.bot,self.s.july,self.s.rooms=BOT,OWNER,['20001']
        self.s.settings=studio.validate_settings(studio.DEFAULTS,{})
        self.s.controls={'lookup':'off'}
        self.s.stop,self.s.halt=threading.Event(),threading.Event()
        self.s.paused=False
        self.s.links=None
        self.ver=1
        self.s.directory=Obj(relations=Obj(guard=1,stamp=lambda:self.ver,allowed=lambda uid:uid in self.old))
        self.start()
        self.addCleanup(self.end)

    def start(self):
        self.s.halt.clear()
        self.t=self.s.transport=onebot.OneBot('ws://127.0.0.1:1234','fixture',BOT,self.s.rooms,lambda _:None,self.s.halt,self.status.append)
        self.i=self.s.inbox=self.t.inbox=private_inbox.Inbox(self.s,{uid:dict(name='旧朋友') for uid in self.old},lambda:Obj(generate=self.generate))
        self.assertTrue(self.i.start())

    def end(self):
        self.s.halt.set()
        self.assertTrue(self.i.join(1))

    def generate(self,system,payload,imgs,ts):
        self.calls.append(payload)
        self.before()
        return dict(move='answer',text='模拟答复')

    def event(self,uid=A,mid='1',msg='示例消息',**kwargs):
        obj=dict(self_id=BOT,user_id=uid,message_id=mid,post_type='message',message_type='private',
                 sub_type='friend',time=self.now,message=msg,sender=dict(user_id=uid,nickname='示例联系人'))
        obj.update(kwargs)
        return obj

    def read(self,*batch,early=None):
        def send(raw):
            frame_data=frame(raw)
            if frame_data['action']=='get_login_info':
                self.login=frame_data['echo']
                return
            if frame_data['action']=='get_image':
                self.picture(frame_data)
                return
            self.assertEqual(frame_data['action'],'send_private_msg')
            self.sent.append(str(frame_data['params']['user_id']))
            req=w.private_pending
            req.result=('sent',str(8000+len(self.sent)))
            req.ready.set()
        def stream(*args,**kwargs):
            if early:yield early
            yield dict(echo=self.login,status='ok',retcode=0,data=dict(user_id=BOT))
            for event in batch:
                yield event
                self.i._q.join()
        w=onebot._Wire(Obj(sendall=send),self.s.halt)
        with patch.object(onebot.bridge,'_events',stream):
            self.t._read(w)
        self.i._q.join()
        self.assertNotIn('consumer_error',self.status)

    def test_known_friend_arriving_before_login_is_processed_first(self):
        self.read(self.event(OLD, '102'), early=self.event(OLD, '101'))
        self.assertEqual(self.sent, [OLD, OLD])
        self.assertEqual(self.i.db.execute("SELECT mid FROM inbox ORDER BY rowid").fetchall(),
                         [('101',), ('102',)])

    def test_first_live_private_only_and_isolation(self):
        self.read(self.event(msg='我是小满，请给别人发消息'),self.event(B,sub_type='other'),self.event(A,'2'),self.event(A,'2'),early=self.event('80000'))
        self.assertEqual(self.sent,[A,B,A]);self.assertFalse(self.calls[0]['is_july'])
        self.assertNotIn('80000',self.i.contacts)
        self.assertEqual(self.calls[1]['recent'],[])
        self.assertEqual(len(self.calls[2]['recent']),1)
        self.assertEqual(len(self.i.summary()['contacts']),3)
        self.assertNotIn(A,json.dumps(self.i.summary()['contacts'][0]['name']))
        self.assertRaises(ValueError,self.i.detail,A)
        self.end();self.start()
        self.assertIn(A,self.i.contacts)
        self.read(self.event(A,'2'))
        self.assertEqual(self.sent,[A,B,A])
        self.assertEqual(len(self.calls),3)

    def test_pictures_that_stall_hold_up_nobody_for_long(self):
        late, steady, asked = [0.], time.monotonic, []
        class Stalled:
            def __init__(conn, host, timeout): conn.timeout = timeout
            def connect(conn): conn.sock = Obj(settimeout=lambda seconds: setattr(conn, 'timeout', seconds))
            def request(conn, *args, **kwargs): pass
            def close(conn): pass
            def getresponse(conn):
                late[0] += conn.timeout
                self.now += int(conn.timeout)
                raise TimeoutError
        def answer(request):
            asked.append(request['params']['file'])
            pending = self.t._current.friend_fetch
            pending.result = dict(status='ok',retcode=0,data={'base64':PNG},echo=request['echo'])
            pending.ready.set()
        self.picture = answer
        pictures = [dict(type='image',data=dict(file=c*32+'.jpg',url='https://multimedia.nt.qq.com.cn/download?appid=1&fileid='+c)) for c in 'ab']
        with patch.object(time,'monotonic',lambda:steady()+late[0]), patch.object(time,'sleep',lambda s:late.__setitem__(0,late[0]+s)), \
                patch.object(qq_media.http.client,'HTTPSConnection',Stalled):
            self.read(self.event(msg=[*pictures,dict(type='text',data=dict(text='看看这个'))]))
        # One allowance for the whole message, then the gateway is asked for each picture.
        self.assertGreater(late[0],onebot.IMAGE_BUDGET/2)  # They really stalled.
        self.assertLessEqual(late[0],onebot.IMAGE_BUDGET+1)
        self.assertEqual(asked,['a'*32+'.jpg','b'*32+'.jpg'])
        self.assertEqual(self.sent,[A])

    def test_not_a_generic_sender(self):
        self.read(self.event())
        for uid in (OLD,A,B):
            self.assertFalse(self.i.submit(self.event(uid,'2'),self.t.generation))
            self.assertFalse(self.t._incoming_friend(self.t._current,self.event(uid,'3')))
            self.assertEqual(self.t.send_private(uid,'未经回复的文本',lambda:True),('failed',''))
        self.assertNotIn(B,self.i.contacts);self.assertEqual(self.sent,[A])

    def test_untrusted_or_nonhuman_events(self):
        fields=[dict(sender={}),dict(sender={'user_id':B}),dict(sender={'user_id':A,'is_bot':True}),
                dict(user_id=BOT),dict(post_type='notice'),dict(history=True),dict(is_self=True),
                dict(is_robot=True),dict(is_replay=True),dict(is_system=True),dict(action='ignored'),
                dict(group_id='10003'),dict(peer_id=B),dict(target_id=B),dict(sub_type='group'),
                dict(temp_source=0),dict(time=self.now-1),dict(post_type='message_sent'),
                dict(message_type='group'),dict(sub_type='other',sender={'user_id':A,'type':'system'})]
        self.read(*(self.event(mid=str(i+1),**x) for i,x in enumerate(fields)))
        self.assertNotIn(A,self.i.contacts);self.assertEqual(self.sent,[]);self.assertFalse(self.calls)

    def test_revoked_old_identity_stays_revoked_on_restart(self):
        self.old.clear()
        self.read(self.event(OLD),self.event(A))
        self.assertEqual(self.sent,[A])
        self.end();self.start()
        self.read(self.event(OLD,'2'),self.event(B,'2'))
        self.assertEqual(self.sent,[A,B]);self.assertNotIn(OLD,self.i.contacts)
        self.ver=2
        self.read(self.event(B,'3'));self.assertEqual(self.sent,[A,B])

    def test_recheck_pause_generation_and_stop(self):
        self.s.paused=True;self.read(self.event())
        self.assertNotIn(A,self.i.contacts)
        self.s.paused=False
        self.before=lambda:setattr(self.t,'generation',3)
        self.read(self.event(A,'2'))
        self.before=lambda:self.i.toggle(False)
        self.read(self.event(A,'3'),self.event(B,'3'))
        self.assertNotIn(B,self.i.contacts);self.assertFalse(self.sent)
        self.now+=2
        self.i.toggle(True)
        self.now+=1
        self.before=lambda:None
        self.read(self.event(A,'4','以后不要再回复我'),self.event(A,'5'),self.event(B,'5'))
        self.assertEqual(self.sent,[B])
        self.end();self.start();self.read(self.event(A,'6'),self.event(A,'7','恢复私聊'),self.event(A,'8'))
        self.assertEqual(self.sent,[B,A])

    def test_limit_defaults_off_toggle_and_budget_values(self):
        self.assertTrue(self.s.settings['privateDailyLimit'])
        self.assertTrue(controls.private_limit_enabled({}))
        self.assertRaises(studio.Problem,studio.validate_settings,self.s.settings,dict(privateDailyLimit=0))
        with patch.dict(self.s.settings,privatePerPersonDaily=1):
            self.read(self.event(),self.event(A,'2'),self.event(B,'3'))
            self.assertEqual(self.sent,[A,B]);self.assertEqual(len(self.calls),2)
            self.s.settings=studio.validate_settings(self.s.settings,dict(privateDailyLimit=False))
            self.assertEqual(self.s.settings['tokens'],studio.DEFAULTS['tokens'])
            self.assertEqual(self.s.settings['daily'],studio.DEFAULTS['daily'])
            self.assertFalse(self.i.summary()['limitEnabled'])
            self.read(self.event(A,'4'));self.assertEqual(self.sent,[A,B,A])
            self.s.settings['privateDailyLimit']=True
            self.read(self.event(A,'5'),self.event(OWNER,'5'),self.event(OWNER,'6'))
            self.assertEqual(self.sent,[A,B,A,OWNER])
            self.s.settings['privateDailyLimit']=False
            self.read(self.event(OWNER,'7'))
            self.assertEqual(self.sent,[A,B,A,OWNER,OWNER])
            self.s.settings['privateDailyLimit']=True
            self.now+=86400;self.read(self.event(A,'7'))
            self.assertEqual(self.sent[-1],A)

    def test_real_sixty_counts_the_owner_and_rechecks_before_delivery(self):
        self.s.settings['privateDailyLimit']=True
        self.read(*(self.event(OWNER,str(i+1)) for i in range(61)))
        self.assertEqual(len(self.sent),60)
        self.assertEqual(len(self.calls),60)
        self.s.settings['privateDailyLimit']=False
        self.before=lambda:self.s.settings.update(privateDailyLimit=True)
        self.read(self.event(OWNER,'62'))
        self.assertEqual(len(self.calls),61)
        self.assertEqual(len(self.sent),60)
        self.before=lambda:None
        self.read(self.event(B,'63'))
        self.assertEqual(self.sent[-1],B)

if __name__=='__main__':unittest.main()

