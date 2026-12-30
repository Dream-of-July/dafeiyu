"""Scripted, scoped QQ pages. Real SQLite, inbox worker and receipt grants."""
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace as NS
import unittest
from unittest.mock import patch

import test_private_inbox as dm
import test_mate_private as mate
import test_catchup as group
import test_link_card as card
from test_owner_name import use_legacy_owner as setUpModule
from luo import bili_card, catchup, link_card, onebot, private_inbox, web_search_hosted

A, BOT = dm.A, dm.BOT


class History:
    def connect(self, rows, *, fail=()):
        self.studio.settings.setdefault('schedule',[('00:00','chat')])
        self.wire.connected = True
        self.wire._current = wire = NS(since=self.now)
        self.wire.halt = self.studio.halt
        qq = group.QQ(rows)
        qq.failures = list(fail)
        self.wire.friend_history = qq.history
        self.studio.private_allowed = lambda uid:self.allowed and uid==A
        b = self.inbox.backlog
        peers = b.prepare(wire)
        with patch.object(catchup,'AGAIN',(0,)):
            b.run(wire,peers)
        self.inbox._q.join()
        return qq.asked

    def restart(self):
        self.end()
        self.start()

    def line(self,mid,age,text='离线问题',**kw):
        return self.packet(A,str(mid),text,time=self.now-age,message_seq=mid,**kw)

    def own(self,mid,age):
        return self.packet(BOT,str(mid),'已回',time=self.now-age,message_seq=mid,target_id=A)

    def saved(self):
        return self.inbox.db.execute('SELECT mid,ts,text FROM inbox ORDER BY ts,rowid').fetchall()

    def gap(self):
        return self.inbox.db.execute('SELECT start FROM inbox_away WHERE uid=?',(A,)).fetchone()


class Missed(History,unittest.TestCase):
    for name in ('setUp','start','end','send','packet','generate','feed','view'):
        locals()[name] = getattr(dm.TestInbox,name)

    def test_ai_history_never_creates_a_promise(self):
        from luo import other_ai
        with self.inbox.db:
            other_ai.choose(self.inbox.db, A, 'yes', self.now)
        self.connect([self.line(1, 5)])
        self.assertEqual(self.saved(), [('1', self.now-5, '离线问题')])
        self.assertEqual(self.inbox.db.execute('SELECT mid FROM inbox_ai').fetchall(), [('1',)])
        self.assertFalse(self.inbox.db.execute('SELECT 1 FROM inbox_owed').fetchall())
        self.assertFalse(self.calls or self.out)

    def test_page_failure_two_restarts_no_duplicate_and_original_time(self):
        rows = [self.line(i,3200-i) for i in range(1,205)]
        rows.append(self.line(205,1800,'最后一个问题'))
        self.connect(rows,fail=[None,None,OSError()])
        self.assertTrue(self.gap())
        self.assertFalse(self.out)
        self.restart()
        self.connect(rows)
        self.assertFalse(self.gap())
        self.assertEqual(len(self.saved()),200)
        self.assertEqual(self.saved()[-1],('205',self.now-1800,'最后一个问题'))
        self.assertEqual(len(self.out),1)
        self.assertEqual(self.calls[-1][1]['recent'][-1]['human'],'离线问题')
        self.restart()
        self.connect(rows)
        self.assertEqual((len(self.out),len(self.saved())),(1,200))

    def test_empty_error_scope_and_own_last(self):
        self.connect([])
        gap = self.gap()
        self.assertTrue(gap)
        self.connect([],fail=[OSError()])
        self.assertEqual(self.gap(),gap)
        self.connect([self.line(1,43201), self.line(2,43200), self.line(3,40,peer_id=dm.B),
                      self.line(4,22,group_id=7),self.line(5,12),self.own(6,5)])
        self.assertEqual([r[0] for r in self.saved()],['2','5'])
        self.assertFalse(self.out)
        self.assertFalse(self.gap())

    def test_old_in_context_recalled_images_and_forget(self):
        self.studio.timeline = NS(is_recalled=lambda u,m:m=='2',forget=lambda *a:None)
        body = [dict(type='image',data=dict(file=dm.PNG))]
        rows = [self.line(1,3000,'旧问题'),self.line(2,2010),self.line(3,2000,body),self.line(4,1801,body)]
        self.connect(rows)
        self.assertEqual([r[0] for r in self.saved()],['1','3','4'])
        self.assertFalse(self.calls)
        self.assertTrue(self.inbox.stored(A,'3'))
        self.assertTrue(self.inbox.stored(A,'4'))
        self.feed(A,'5','新问题')
        self.assertIn('旧问题',str(self.calls[-1][1]['recent']))
        self.inbox.withdraw(A,'3')
        self.assertFalse(self.inbox.stored(A,'3'))
        self.inbox.forget(A,self.now)
        self.restart()
        self.connect(rows)
        self.assertFalse(self.inbox.stored(A,'4'))
        self.assertFalse(any(t for _,_,t in self.saved()))

    def test_disconnect_during_image_copy_then_recover_once(self):
        rows = [self.line(1,30,[dict(type='image',data=dict(file=dm.PNG))])]
        def disconnect(*args):
            self.wire.connected = False
            raise OSError()
        with patch.object(self.inbox,'_fetch',side_effect=disconnect):
            self.connect(rows)
        self.assertTrue(self.gap())
        self.assertFalse(self.out)
        self.restart()
        self.connect(rows)
        self.assertEqual((len(self.saved()),len(self.out)),(1,1))
        self.assertTrue(self.inbox.stored(A,'1'))
        self.restart()
        self.connect(rows)
        self.assertEqual(len(self.out),1)

    def test_rejected_history_remains_pending(self):
        self.connect([],fail=[onebot.Rejected('unsupported')])
        self.assertTrue(self.gap())
        self.assertFalse(self.out)
        self.connect([self.line(1,15,is_recalled=True)])
        self.assertFalse(self.saved())
        self.assertFalse(self.out)

    def test_sticker_backlog(self):
        body = [dict(type='image', data=dict(file=dm.PNG, emoji_id='1'))]
        self.connect([self.line(1, 15, body)])
        self.assertEqual(self.saved(), [('1', self.now-15, '[图片]（表情包）')])

    def test_recent_image_from_history_keeps_original_time_and_expires(self):
        body = [dict(type='image',data=dict(file=dm.PNG))]
        self.connect([self.line(1,15,body,is_history=True,is_offline=True)])
        self.assertEqual(len(self.out),1)
        self.assertEqual(len(self.calls[0][2]),1)
        self.assertIn('received_at',self.calls[0][1])
        self.assertEqual(self.inbox.db.execute('SELECT ts FROM inbox_media').fetchone(),(self.now-15,))
        self.now += 14*86400
        self.assertFalse(self.inbox.stored(A,'1'))

    def test_explicit_friend_without_previous_live_message(self):
        self.inbox.contacts.pop(A)
        self.inbox._epoch.pop(A)
        self.inbox.binding_current = lambda:True
        self.studio.private_ready = lambda:True
        self.inbox.choices.change(A,True,lambda:True)
        self.now += 15
        self.connect([self.line(1,30),self.line(2,5)])
        self.assertEqual([r[0] for r in self.saved()],['2'])
        self.assertEqual(len(self.out),1)

    def test_permission_pause_limit_sleep_and_midnight(self):
        self.allowed = False
        self.assertFalse(self.connect([self.line(1,5)]))
        self.allowed = True
        self.inbox.toggle(False)
        self.assertFalse(self.connect([self.line(1,5)]))
        self.inbox.toggle(True)
        self.now += 30
        self.studio.settings.update(schedule=[('00:00','sleep')])
        self.connect([self.line(2,5)])
        self.assertFalse(self.out)
        self.studio.settings.update(schedule=[('00:00','chat')],privatePerPersonDaily=1)
        self.feed(A,'3')
        self.now += 20
        self.connect([self.line(4,10)])
        self.assertEqual(len(self.out),1)
        self.now = private_inbox._day(self.now)+86400+15
        self.connect([self.line(5,20)])
        self.assertEqual(len(self.out),2)
        self.assertEqual(self.inbox._left(A),0)

    def test_block_mid_page_and_resume_does_not_reopen_gap(self):
        def revoke(*args):
            self.inbox.choices.change(A,False,lambda:True)
            return [self.line(1,10)]
        self.wire._current = wire = NS(since=self.now)
        self.wire.friend_history = revoke
        b = self.inbox.backlog
        b.prepare(wire)
        self.assertFalse(b.read(wire,A,0))
        self.assertFalse(self.saved())
        self.assertFalse(self.connect([self.line(1,10)]))
        self.inbox.choices.change(A,True,lambda:True)
        self.connect([self.line(1,10)])
        self.assertFalse(self.saved())

    def test_no_answer_after_stop_or_recall_or_clear_during_generation(self):
        self.connect([self.line(1,40,'以后别再回复我了'),self.line(2,15)])
        self.assertFalse(self.out)
        self.connect([self.line(3,10,'恢复私聊')])
        self.before = lambda:self.inbox.forget(A,self.now)
        self.connect([self.line(4,6)])
        self.assertFalse(self.out)
        self.assertEqual(len(self.calls),1)


class Owed(History,unittest.TestCase):
    for name in ('setUp','start','end','advance','send','packet','generate','submit','feed','stub','rows','prompt'):
        locals()[name] = getattr(mate.PrivateTurns,name)

    def interrupt(self,restart=True):
        self.stub(during=lambda:setattr(self.wire,'connected',False))
        self.script = [dict(say=['我查查'],need='核对样例')]
        self.feed(1,'查一下样例')
        self.assertEqual(self.out,[(A,'我查查')])
        self.assertTrue(self.inbox.db.execute('SELECT 1 FROM inbox_owed').fetchone())
        self.stub()
        self.script = [dict(say=['查完了'])]
        if restart:self.restart()
        self.advance(60)

    def test_lookup_resumes_without_a_second_ack(self):
        self.interrupt()
        rows = [self.line(1,70,'查一下样例'),self.own(8001,60)]
        self.connect(rows)
        self.assertEqual([a.need for a in self.asks],['核对样例'])
        self.assertEqual(self.out,[(A,'我查查'),(A,'查完了')])
        self.assertEqual(self.rows(),[('1','sent','我查查\n查完了','8001')])
        self.restart()
        self.connect(rows)
        self.assertEqual(len(self.out),2)

    def test_reconnect_at_deadline(self):
        self.interrupt(restart=False)
        self.advance(840)
        self.connect([self.own(8001,900)])
        self.assertEqual(self.out,[(A,'我查查'),(A,'查完了')])

    def test_cancel(self):
        self.interrupt()
        self.connect([self.own(8001,60),self.line(2,10,'不用了')])
        self.assertFalse(self.asks)
        self.assertEqual(len(self.out),1)

    def test_change_topic(self):
        self.interrupt()
        self.script = [dict(say=['另一个回答'])]
        self.connect([self.own(8001,60),self.line(2,10,'说说别的')])
        self.assertFalse(self.asks)
        self.assertEqual(self.out[-1],(A,'另一个回答'))

    def test_expired(self):
        self.interrupt()
        self.advance(901)
        self.connect([self.own(8001,950)])
        self.assertFalse(self.asks)
        self.assertEqual(len(self.out),1)

    def test_interrupted_lookup_recalled(self):
        self.interrupt()
        self.removed.add((A,'1'))
        self.connect([self.line(1,70),self.own(8001,60)])
        self.assertFalse(self.asks)
        self.assertEqual(self.out,[(A,'我查查')])

    def test_forgotten(self):
        self.interrupt()
        self.studio.timeline.forget = lambda *a:None
        self.inbox.forget(A,self.now)
        self.connect([self.own(8001,60)])
        self.assertFalse(self.asks)
        self.assertEqual(len(self.out),1)


class HistoryWire(unittest.TestCase):
    for name in ('setUp','stop','row','emit','actions'):
        locals()[name] = getattr(card.Wire,name)

    def test_friend_frame_and_permission(self):
        self.card = dict(jump_url=card.URL)
        self.mode = 'history'
        page = self.bot.friend_history(A,lambda:True,'11',False)
        self.assertEqual(page[0]['message_id'],88)
        self.assertEqual(self.frames,[('get_friend_msg_history',dict(user_id=int(A),count=100,
                                                                  message_id=11,reverse_order=False))])
        with self.assertRaises(ValueError):
            self.bot.friend_history(dm.B,lambda:True)
        with self.assertRaises(ValueError):
            self.bot.friend_history(A,lambda:False)
        self.assertEqual(len(self.frames),1)


class Routing(unittest.TestCase):
    def test_app_rule_rejection_only_once_across_restart(self):
        home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        app = NS(home=home,bot=BOT)
        wire = NS(inbox=NS(studio=app),_current=NS(shares=set()),bot=BOT)
        reason = 'OIDB error on 0xdc2_34: 10001, oidb rule type not match app'
        attempts = []
        def call(*args,**kwargs):
            attempts.append(args)
            raise onebot.Rejected(1404,reason)
        wire._admin_call = call
        def send(message,first):
            if isinstance(message,str):return 'sent','3'
            return onebot.OneBot._send_link(wire,None,A,message,lambda:True)
        def deliver():
            return bili_card.deliver(app,wire,card.URL,lambda:True,send,peer=A,items=[card.ITEM])
        clock = self.enterContext(patch.object(link_card.time,'time',return_value=500))
        self.assertEqual(deliver()[0],'sent')
        self.assertEqual(len(attempts),1)
        app = wire.inbox.studio = NS(home=home,bot=BOT)
        clock.return_value += 86399
        with patch.object(link_card,'prepare',side_effect=AssertionError()) as prepare:
            self.assertEqual(deliver()[0],'sent')
            prepare.assert_not_called()
        clock.return_value += 1
        self.assertEqual(deliver()[0],'sent')
        self.assertEqual(len(attempts),2)
        for msg in ('oidb rule type not match app','OIDB error on 0xdc2_34','invalid cover'):
            self.assertFalse(link_card.refused(app,onebot.Rejected(1404,msg)))

    def test_prefix_shared_by_queries_and_gateway_keeps_contract(self):
        def body(q,host='api.openai.com',name='fixture'):
            return web_search_hosted._request(name,('https',host,None,'/v1/responses'),q)
        a,b = body('北京'),body('上海')
        self.assertEqual(a.replace('北京'.encode(),'上海'.encode()),b)
        fields = json.loads(a)
        key = fields.pop('prompt_cache_key')
        self.assertNotEqual(key,json.loads(body('北京',name='another'))['prompt_cache_key'])
        self.assertEqual(fields,json.loads(body('北京','example.org')))
        self.assertTrue(fields['input'].endswith('北京'))
