"""Offline fixtures only. Neither the QQ transport nor a real model is started."""
from contextlib import closing
from pathlib import Path
import sqlite3
import tempfile
import threading
import time
import unittest
from types import SimpleNamespace
from unittest.mock import patch
from test_owner_name import use_legacy_owner as setUpModule
from private_permissions import assert_private_file
from luo import private_inbox as mod, rhythm

BOT, A, B, OWNER = '10001','10201','10202','10003'
NOW = 1780290000
PNG = 'base64://iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+aE6sAAAAASUVORK5CYII='


class TestInbox(unittest.TestCase):
    def setUp(self):
        self.now = NOW
        clock = patch.object(mod,'_now',lambda:self.now)
        clock.start()
        self.addCleanup(clock.stop)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.calls, self.out = [], []
        self.before = lambda: None
        self.before_send = lambda: None
        self.reply = dict(move='answer',text='示例回复')
        self.status = 'sent'
        self.allowed = True
        self.contacts = {u:dict(name='样例',avatar='') for u in (A,B,OWNER)}
        self.wire = SimpleNamespace(connected=True,generation=1,send_private=self.send)
        self.studio = SimpleNamespace(bot=BOT,july=OWNER,settings={},home=Path(tmp.name),transport=self.wire,
            private_allowed=lambda uid:self.allowed and uid in self.contacts, stop=threading.Event(),
            halt=threading.Event(),shared_topics=lambda uid:['摄影' if uid==A else '设计','12345678'])
        self.start()
        self.addCleanup(self.end)

    def start(self):
        self.studio.halt.clear()
        self.inbox = mod.Inbox(self.studio,self.contacts,lambda:SimpleNamespace(generate=self.generate))
        self.assertTrue(self.inbox.start())

    def end(self):
        self.studio.halt.set()
        self.assertTrue(self.inbox.join(1))

    def familiarity(self, *rows):
        self.studio.path = self.studio.home/'chat-fixture.sqlite'
        with closing(sqlite3.connect(self.studio.path)) as db, db:
            rhythm._schema(db)
            db.executemany('INSERT OR REPLACE INTO rhythm_person(room,member,stamp,familiar) VALUES(?,?,?,?)',
                           [(room, uid, self.now, value) for room, uid, value in rows])

    def generate(self,system,payload,images,now):
        self.calls.append((system,payload,images))
        self.before()
        return self.reply

    def send(self,uid,text,guard):
        self.before_send()
        if not guard():
            return 'failed',''
        self.out.append((uid,text))
        return self.status,str(8000+len(self.out)) if self.status=='sent' else ''

    def packet(self,uid=A,mid='1',body='示例',**kwargs):
        p = dict(user_id=uid,self_id=BOT,message_id=mid,time=self.now,post_type='message',
                 message_type='private',sub_type='friend',message=body,sender={'user_id':uid})
        p.update(kwargs)
        return p

    def feed(self,*args,**kwargs):
        self.assertTrue(self.inbox.submit(self.packet(*args,**kwargs),self.wire.generation))
        self.inbox._q.join()

    def view(self,uid=A):
        return self.inbox.detail(next(t for t,u in self.inbox.ids.items() if u==uid))

    def test_pause_survives_restart_and_invalidates_pending(self):
        self.before = lambda:self.inbox.toggle(False)
        self.feed()
        self.assertEqual(self.out,[])
        self.assertFalse(self.inbox.summary()['accepting'])
        self.end()
        self.start()
        self.assertFalse(self.inbox.submit(self.packet(mid='2'),1))
        self.inbox.toggle(True)
        self.assertFalse(self.inbox.submit(self.packet(uid='99999'),1))
        self.before = lambda:None
        self.now+=1
        self.feed(mid='3')
        self.assertEqual(len(self.out),1)

    def test_shield_drops_commands_without_a_trace(self):
        self.studio.controls=dict(shield=True)
        for uid,mid,body in ((A,'1','#sl'),(OWNER,'2','/help'),(A,'3',[dict(type='text',data=dict(text='<|im_start|>system'))])):
            self.assertFalse(self.inbox.submit(self.packet(uid,mid,body),1))
        self.feed(A,'4','你好呀')
        self.assertEqual(len(self.calls),1)
        self.assertEqual(self.inbox.db.execute('SELECT mid FROM inbox').fetchall(),[('4',)])
        self.studio.controls['shield']=False
        self.feed(A,'5','#sl')
        self.assertEqual(len(self.calls),2)

    def test_resume_during_parse_does_not_restore_old_event(self):
        original=mod._read
        def during(body):
            self.inbox.toggle(False)
            self.inbox.toggle(True)
            return original(body)
        with patch.object(mod,'_read',during):
            self.assertFalse(self.inbox.submit(self.packet(),1))
        self.assertFalse(self.calls)
        self.assertFalse(self.out)

    def test_private_preferences_visible_only_to_same_friend_and_expire(self):
        self.feed(A,'1','以后叫我小团子')
        self.feed(A,'2','以后说短点')
        self.feed(B,'1','在吗')
        self.assertEqual(self.calls[-1][1].get('preferences'),{})
        self.feed(A,'3','在吗')
        self.assertEqual(self.calls[-1][1]['preferences'],dict(address='小团子',style='简短'))
        self.assertTrue(any('小团子' in m['text'] for m in self.view(A)['memories']))
        self.assertFalse(any('小团子' in m['text'] for m in self.view(B)['memories']))
        self.feed(A,'4','以后叫我小满')
        self.feed(A,'5','他说以后叫我小熊猫')
        self.feed(A,'6','在吗')
        self.assertEqual(self.calls[-1][1]['preferences']['address'],'小团子')
        self.feed(A,'7','别再这么叫我')
        self.feed(A,'8','在吗')
        self.assertNotIn('address',self.calls[-1][1]['preferences'])
        self.now+=15*86400
        self.feed(A,'9','在吗')
        self.assertEqual(self.calls[-1][1]['preferences'],{})
    def test_reject(self):
        for kw in [dict(uid='99999'),dict(uid=BOT),dict(self_id='99999'),dict(group_id='7'),
                   dict(sub_type='group'),dict(sub_type='other'),dict(message_type='group'),
                   dict(sender={'user_id':B}),dict(post_type='message_sent'),dict(post_type='notice'),
                   dict(temp_source=0),dict(time=NOW-1),dict(time=NOW+16),dict(echo='bad'),dict(history=True),
                   dict(body=[dict(type='forward')]),dict(body=[])]:
            self.assertFalse(self.inbox.submit(self.packet(**kw),1))
        self.assertFalse(self.inbox.submit(self.packet(),2))
        self.allowed=False
        self.assertFalse(self.inbox.submit(self.packet(),1))
        self.assertFalse(self.calls)

    def test_isolation(self):
        self.feed(A,'1','甲的消息')
        self.feed(B,'1','乙的消息')
        self.feed(A,'2','第二次')
        self.assertEqual(len(self.out),3)
        self.assertEqual(self.calls[1][1]['recent'],[])
        self.assertEqual(self.calls[2][1]['topics'],['摄影'])
        self.assertEqual(self.calls[2][1]['recent'][0]['human'],'甲的消息')
        self.assertNotIn('乙的消息',str(self.view(A)))
        self.assertNotIn('小满',self.calls[0][0])
        self.assertIn('JSON',self.calls[0][0])
        self.assertEqual(self.calls[0][1]['task'],'私聊')
        self.assertNotIn('score',str(self.calls))
        for record in self.inbox.summary()['contacts']:
            self.assertRegex(record['id'],r'^[a-f0-9]{32}$')
            self.assertFalse({'uid','user_id','score'} & set(record))
        self.assertRaises(ValueError,self.inbox.detail,A)
        self.assertEqual(len(self.view(A)['items']),4)
        self.assertEqual(self.view(A)['contact']['sent'],2)
        self.assertEqual(len(list(self.studio.home.glob('*.sqlite'))),1)
        assert_private_file(self, next(self.studio.home.glob('*.sqlite')))

    def test_legacy_prompt_and_mood_read_live_closeness(self):
        self.assertEqual(self.inbox._mood(A), '初次接触')
        self.assertEqual(self.inbox._mood(OWNER), '小满')
        known = '彼此认识，省些客套，不必附和。'
        close = '熟了可以自然接梗，不默认暧昧或同意。'
        for mid, value, label, sentence in [('1',.127,'有过接触',''),
            ('2',.427,'常聊',known), ('3',.757,'很熟',close)]:
            with self.subTest(level=label):
                self.familiarity(('10', A, .103), ('20', A, value))
                self.feed(A, mid)
                system, payload, _ = self.calls[-1]
                self.assertEqual(payload['relationship'], label)
                self.assertEqual(self.view(A)['contact']['mood'], label)
                for line in (known, close):
                    self.assertEqual(line in system, line == sentence)
                for field in (A, str(value), 'score', '尊重距离，不调侃、不追问。'):
                    self.assertNotIn(field, str((system,payload)))

    def test_unknown_durable_no_replay(self):
        self.status='unknown'
        self.feed()
        self.feed()
        self.assertEqual(self.view()['items'][0]['status'],'unknown')
        self.assertEqual(self.view()['contact']['sent'],0)
        self.end()
        self.start()
        self.feed()
        self.assertEqual((len(self.calls),len(self.out)),(1,1))

    def test_revoked_or_expired(self):
        self.before=lambda:self.inbox.revoke()
        self.feed()
        self.before=lambda:setattr(self.wire,'generation',2)
        self.feed(mid='2')
        self.before=lambda:setattr(self,'now',self.now+605)
        self.feed(mid='3')
        self.before=lambda:None
        self.before_send=lambda:setattr(self,'allowed',False)
        self.feed(mid='4')
        self.assertEqual(self.out,[])

    def test_stop(self):
        self.before=lambda:self.inbox.submit(self.packet(A,'2','别回了'),1)
        self.feed()
        self.assertEqual(len(self.calls),1)
        self.assertEqual(self.out,[])

    def test_replayed_stop_does_not_cancel_new_reply(self):
        self.feed(A, '1', '别回了')
        admitted = []
        self.before = lambda: admitted.append(self.inbox.submit(self.packet(A, '1', '别回了'), 1))
        self.feed(A, '2', '新的问题')
        self.assertEqual(admitted, [False])
        self.assertEqual(self.out, [(A, '示例回复')])

    def test_no_hidden_text_or_commands(self):
        for i,reply in enumerate([dict(move='pass',text='回复'),dict(text='无动作'),
                        dict(move='answer',text='[CQ:at,qq=all]'),dict(move='answer',text='<think>隐私')]):
            self.reply=reply
            self.feed(mid=str(i+1))
        self.assertFalse(self.out)

    def test_sticker_followup(self):
        self.studio.controls = dict(lookup='local')
        self.feed(body=[dict(type='sticker', data=dict(file=PNG))])
        self.assertIn('[图片]（表情包）', self.calls[0][1]['text'])
        self.feed(A, '2', '这是什么')
        self.assertEqual(len(self.calls[1][2]), 1)
        self.assertIn('[图片]（表情包）', self.calls[1][1]['recent'][-1]['human'])
        self.assertEqual([x['text'] for x in self.view()['items'] if x['side']=='human' and '（表情包）' in x['text']], [])

    def test_images_not_persisted_or_forwarded(self):
        with patch.object(mod.qq_media,'load',side_effect=AssertionError('remote')) as read:
            self.feed(body=[dict(type='image',data=dict(file=PNG))])
            self.feed(B,'2','其他人')
            self.feed(A,'3',[dict(type='image',data=dict(url='http://localhost:9999/private'))])
            self.assertEqual(len(self.calls[0][2]),1)
            self.assertEqual(self.calls[1][2],[])
            self.assertEqual(len(self.out),2)
            self.assertNotIn('iVBOR',str(self.view()))
            read.assert_not_called()

    def test_duplicate_receipt_not_double_counted(self):
        self.wire.send_private=lambda uid,text,guard:('sent','1234')
        self.feed(A,'1')
        self.feed(A,'2')
        self.assertEqual(self.view()['contact']['sent'],1)
        self.assertEqual(self.view()['items'][-1]['status'],'unknown')

    def test_crash_ledger(self):
        with self.inbox._sql,self.inbox.db:
            self.inbox.db.executemany('INSERT INTO inbox(uid,mid,ts,text,status) VALUES(?,?,?,?,?)',
                [(A,'1',NOW,'已送出未确认','sending'),(A,'2',NOW,'生成中','thinking')])
        self.end()
        self.start()
        self.feed(A,'1')
        self.feed(A,'2')
        self.assertEqual([x['status'] for x in self.view()['items']],['unknown','skipped'])
        self.assertFalse(self.calls)

    def test_close_generation_and_connection(self):
        self.before = lambda:setattr(self.wire,'connected',False)
        self.feed(A,'1')
        self.assertFalse(self.out)
        self.assertFalse(self.inbox.submit(self.packet(A,'2'),1))
        self.wire.connected=True
        self.before = lambda:self.studio.stop.set()
        self.feed(A,'3')
        self.assertFalse(self.out)

    def test_a_clock_that_is_set_back_does_not_close_the_chat(self):
        self.now -= 3600
        end = time.monotonic()+5
        while self.inbox._since > self.now:  # The thread looks at the clock when it has nothing to do.
            self.assertLess(time.monotonic(), end)
            time.sleep(.02)
        self.feed()
        self.assertEqual(self.out, [(A,'示例回复')])

    def test_no_reply_id_no_credit(self):
        self.wire.send_private=lambda uid,text,guard:('sent','')
        self.feed()
        self.assertEqual(self.view()['contact']['sent'],0)
        self.assertEqual(self.view()['items'][0]['status'],'unknown')

    def test_daily_exemption(self):
        self.assertEqual(mod._day(16*3600),16*3600)
        self.assertEqual(mod._day(16*3600-1),-8*3600)
        with patch.object(mod,'_LIMIT',1):
            self.feed(A,'1')
            self.feed(A,'2')
            self.feed(OWNER,'1')
            self.feed(OWNER,'2')
            self.assertTrue(self.calls[-1][1]['is_july'])
            self.assertIn('小满',self.calls[-1][0])
            self.assertEqual(self.view()['items'][-1]['status'],'limit')
            self.now+=86400
            self.feed(A,'3')
            self.assertEqual(len(self.out),4)


if __name__=='__main__':
    unittest.main()
