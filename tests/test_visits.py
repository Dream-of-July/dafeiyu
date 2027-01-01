"""Fictional friends, group histories, clocks, QQ receipts and model outputs only."""
from contextlib import closing
from datetime import datetime
import json
from pathlib import Path
import sqlite3
import tempfile
import threading
import time
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch

from luo import (card_worker, cards, controls, fatigue, localtime, mate, mate_private, mate_text, mate_tools,
                 memory, model, phones, private_inbox, studio, visits)
import test_private_inbox as fixture

A, B, C, D, BOT = '11001', '11002', '11003', '11004', fixture.BOT
ROOM = '30303'
ZONE = 'Asia/Shanghai'
MONDAY = int(datetime.fromisoformat('2026-12-28T18:00:00+08:00').timestamp())
WED = MONDAY+50*3600
WHY = '他周三面试，问问怎么样'
OPEN = '面试咋样了'


class Visits(unittest.TestCase):
    packet = fixture.TestInbox.packet

    def setUp(self):
        self.now = MONDAY
        self.enterContext(patch.object(private_inbox, '_now', lambda: self.now))
        self.enterContext(patch.object(mate, 'pause_seconds', return_value=0))
        self.enterContext(patch.object(mate_private, '_due', return_value=0))
        home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.script, self.calls, self.out, self.removed = [], [], [], set()
        self.friends = [dict(id=u, nickname='同学') for u in (A,B,C,D)]
        self.wire = NS(connected=True, generation=1, send_private=self.send,
                       directory=Mock(side_effect=lambda kind, guard: self.friends if guard() else None))
        self.usage = dict(calls=0, daily_calls=100, charged_tokens=0, daily_tokens=100)
        self.app = NS(bot=BOT, july=D, home=home, path=home/'chat.sqlite', rooms=[ROOM],
            controls=dict(controls.DEFAULTS, visit=True, lookup='off', stickers='off', collect=False),
            settings=dict(timezone=ZONE, auto=True, schedule=[['00:00','chat']], privateDailyLimit=True),
            transport=self.wire, stop=threading.Event(), halt=threading.Event(), paused=False,
            private_allowed=lambda u: u in self.box.contacts, private_ready=lambda: True,
            timeline=NS(forget=lambda *a: None, private=lambda *a: None, is_recalled=lambda u,m:(u,m) in self.removed,
                        withdrawn=lambda r,u,m:(r,m) in self.removed))
        self.status = 'sent'
        self.db = self.enterContext(closing(sqlite3.connect(self.app.path, check_same_thread=False)))
        memory.init(self.db, BOT)
        self.people = {u:memory.handle(self.db, ROOM, u) for u in (A,B,C,D)}
        self.db.commit()
        self.restart()
        self.addCleanup(lambda: self.box.db.close())

    def restart(self):
        if hasattr(self, 'box'):
            self.box.db.close()
        self.box = self.app.inbox = private_inbox.Inbox(self.app, {u:dict(name='同学') for u in (A,B,C,D)},
            lambda: NS(generate=self.generate, usage=lambda now:self.usage))
        self.box._since = self.now
        self.box._thread = threading.current_thread()
        self.store = self.box.visits

    def send(self, uid, text, guard):
        grant = self.box.claim_reply(uid, text, guard)
        if not grant:
            return 'failed',''
        self.assertIs(grant, True)
        self.assertFalse(self.box.claim_reply(uid, text, guard))
        self.out.append((uid,text))
        return self.status, str(8000+len(self.out)) if self.status == 'sent' else ''

    def generate(self, system, payload, images, now):
        self.calls.append((system,payload.text+getattr(payload,'reminder','')))
        reply = self.script.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply() if callable(reply) else reply

    def receive(self, mid='1', text='我周三面试', uid=A, reply=None):
        self.script.append(reply if reply is not None else dict(say=[]))
        self.assertTrue(self.box.submit(self.packet(uid,mid,text),1))
        mate_private.process(self.box,self.box._q.get_nowait())
        self.assertFalse(self.box._pending)

    def line(self, mid, text, uid=A, room=ROOM, target=None):
        with self.db:
            who = memory.handle(self.db, room, uid) if uid else 'self'
            self.db.execute("INSERT INTO lines VALUES(NULL,?,?,?,?,?,'',?,'history')",
                            (room,mid,who,text,self.now,'human' if uid else 'self'))
            if target:
                self.db.execute("INSERT INTO line_links VALUES(?,?,?,'')", (room,mid,target))

    def item(self, at=WED, why=WHY):
        return dict(at=localtime.local(at,ZONE).strftime('%Y-%m-%d %H:%M'), why=why)

    def note(self, uid=A, at=WED, why=WHY, mid='1'):
        self.receive(mid, uid=uid, reply=dict(say=[],visit=self.item(at, why)))

    def compose(self, entries):
        self.ask = Mock(return_value=dict(room=dict(vibe='轻松',ev=[1]), visit=entries))
        return cards.compose(self.db, ROOM, self.now, self.ask, zone=ZONE,
                             visits=self.store if self.store.enabled() else None)

    def pending(self):
        if not self.store.ready:
            return []
        return self.box.db.execute('SELECT uid,why,tries FROM visits ORDER BY due,rowid').fetchall()

    def visit(self, reply=None, now=None):
        self.now = self.now if now is None else now
        if reply is not None:
            self.script.append(reply)
        mate_private.visit(self.box)

    def detail(self, uid=A):
        return self.box.detail(next(t for t,u in self.box.ids.items() if u==uid))

    def test_ai_choice_shared_with_private_turns_and_visit_planner(self):
        from luo import other_ai
        with self.db:
            other_ai.choose(self.db, A, 'yes', self.now)
        self.note()
        self.assertEqual(len(self.calls), 1)
        self.assertIn('也是个 AI', self.calls[0][1])
        self.assertEqual(self.pending(), [])
        self.assertFalse(self.store._eligible(A))
        self.receive(mid='2')
        self.assertEqual(len(self.calls), 1)

    def test_self_reply_to_other_person_is_not_visit_evidence(self):
        self.line('1', '我周三面试')
        self.line('2', '天气不错', B)
        with self.db:
            packet = mate.packet(NS(ats=(), to=1, signal=''), '好，周三问你面试怎么样')
            memory.note(self.db, dict(payload=json.dumps(packet), room=ROOM, strand='1',
                peer=self.people[A], trigger='1', route='direct'), '3', self.now)
        self.compose([dict(self.item(), who=self.people[B], ev=[3])])
        self.assertEqual(self.pending(), [])
        self.line('4', '好，周三问你面试怎么样', None, target='1')
        self.line('5', '天气不错', B)
        self.compose([dict(self.item(), who=self.people[B], ev=[1])])
        self.assertEqual(self.pending(), [])
        self.line('6', '回头问你', None, target='missing')
        self.line('7', '天气不错', B)
        self.compose([dict(self.item(), who=self.people[B], ev=[1])])
        self.assertEqual([p[0] for p in self.pending()], [B])

    def test_stop_with_face_or_sticker_cancels_visit(self):
        self.note()
        self.now += 5
        self.receive('2', [dict(type='text', data=dict(text='以后不要再回复我了')),
                           dict(type='face', data=dict(id='14')),
                           dict(type='mface', data=dict(summary='示例表情'))])
        self.assertEqual(self.box.db.execute("SELECT status FROM inbox WHERE mid='2'").fetchone(), ('stopped',))
        self.assertEqual(self.pending(), [])
        self.restart()
        self.assertIn(self.box._key(A), self.box._refusals)

    def test_queued_quiet_does_not_erase_long_stop(self):
        self.note()
        self.now += 5
        for mid, text in [('2', '以后不要再回复我了'), ('3', '别回了')]:
            self.assertTrue(self.box.submit(self.packet(A, mid, text), 1))
        mate_private.process(self.box, self.box._q.get_nowait())
        self.restart()
        self.assertIn(self.box._key(A), self.box._refusals)
        self.assertEqual(self.pending(), [])
        self.visit(dict(say=[OPEN]), WED)
        self.assertEqual(self.out, [])

    def test_inline_forward_is_not_own_evidence(self):
        from luo import bridge
        from luo.engine import Engine, Config
        body = [dict(type='forward', data=dict(content=[dict(sender=dict(user_id=B),
                message=[dict(type='text', data=dict(text='我周三面试'))])]))]
        event = bridge.normalize(dict(message=body, self_id=BOT, message_type='group',
            post_type='message', user_id=A, group_id=ROOM, message_id='11'), BOT, [ROOM])
        Engine(self.db, Config(BOT, frozenset([ROOM])), model=Mock()).ingest(event, self.now)
        self.compose([dict(self.item(), who=self.people[A], ev=[1])])
        self.assertEqual(self.pending(), [])
        self.assertEqual(visits._recent(self.app, self.db, A, 0, self.now, 0), ('', ()))
        self.line('12', '[转发「我周三面试」]我喜欢园艺')
        self.line('13', '[转发的聊天记录：别人的话]')
        self.line('14', '[转发未展开]')
        self.line('15', '[转发「甲[转发「乙」]丙」]')
        self.line('16', '[转发的聊天记录：别人的图][原图1]')
        body[0]['data']['content'][0]['message'][0]['data']['text'] = '转发里的」]仍然是别人的话'
        event = bridge.normalize(dict(message=body, self_id=BOT, message_type='group',
            post_type='message', user_id=A, group_id=ROOM, message_id='17'), BOT, [ROOM])
        Engine(self.db, Config(BOT, frozenset([ROOM])), model=Mock()).ingest(event, self.now)
        recent, refs = visits._recent(self.app, self.db, A, 0, self.now, 0)
        self.assertEqual(recent, '【他最近在群里说的】\n他：我喜欢园艺')
        self.assertEqual(refs, ((ROOM, '12'),))

    def test_visit_only_composition_is_accepted(self):
        self.line('1', '我周三面试')
        value = dict(visit=[dict(self.item(), who=self.people[A], ev=[1])])
        self.assertEqual(cards.compose(self.db, ROOM, self.now, lambda *_: value,
                                      zone=ZONE, visits=self.store)['status'], 'ok')
        self.assertEqual([x[0] for x in self.pending()], [A])

    def test_default_off(self):
        self.assertIs(controls.DEFAULTS['visit'],False)
        self.app.controls['visit'] = False
        self.line('a','面试')
        self.compose([dict(self.item(),who=self.people[A],ev=[1])])
        self.assertEqual(self.ask.call_args.args[0].encode(),cards.SYSTEM.encode())
        self.note()
        self.assertNotIn('"visit"', self.calls[0][0])
        self.assertEqual(mate.system('鱼','设定',[],private=True).encode(),
                         mate_text.PRIVATE.format(name='鱼',persona='设定',tastes='').encode())
        self.visit(now=WED)
        self.assertEqual(len(self.calls),1)
        self.wire.directory.assert_not_called()
        self.assertFalse(self.store.ready)
        self.assertFalse(self.out)

    def test_removed_group(self):
        self.line('a', '周三面试')
        self.compose([dict(self.item(), who=self.people[A], ev=[1])])
        self.assertEqual(self.pending(), [(A, WHY, 0)])
        self.app.rooms = ['40404']
        self.restart()
        self.now = WED
        self.assertIsNone(self.store.next())
        self.assertEqual(self.pending(), [])
        self.assertTrue(self.store._valid(self.db, A, [('', 'private', MONDAY)]))

    def test_group_to_opening_and_filtered_recent(self):
        self.line('a','周三面试')
        self.assertEqual(self.compose([dict(self.item(),who=self.people[A],ev=[1])])['status'],'ok')
        self.assertEqual(self.ask.call_count,1)
        self.assertEqual(self.ask.call_args.args[0],cards.SYSTEM+'\n\n'+visits.NOTE.replace(
            '{now}',localtime.now_line(self.now,ZONE)))
        self.assertEqual(self.pending(),[(A,WHY,0)])
        self.now += 86400
        self.line('b','【现在】下午两点')
        self.line('c','祝你顺利',None,target='b')
        self.line('n','祝你好运',None)
        with self.db:
            self.db.execute("INSERT INTO notes(room,mid,trigger,ts,peer) VALUES(?,?,?,?,?)",
                            (ROOM,'n','b',self.now,self.people[A]))
        self.line('d','别人的话',B)
        self.line('e','回另一个人',None,target='d')
        self.line('f','未选中的群',room='40404')
        self.line('g','已经撤回')
        self.removed.add((ROOM,'g'))
        self.receive('71','另一段私聊',B)
        self.visit(now=WED-1)
        self.assertEqual(len(self.calls),1)
        self.visit(dict(say=[OPEN,'有消息了吗'], forward='#1', react='赞', poke=True, to=1), WED)
        self.visit()
        self.assertEqual(self.out,[(A,OPEN),(A,'有消息了吗')])
        prompt = self.calls[-1][1]
        for text in (WHY,'前天','【他最近在群里说的】','〔现在】下午两点','祝你顺利','祝你好运'):
            self.assertIn(text,prompt)
        for text in ('别人的话','回另一个人','另一段私聊','未选中的群','已经撤回',ROOM):
            self.assertNotIn(text,prompt)
        self.assertFalse(self.pending())
        self.assertEqual(len(self.calls),2)
        view = self.detail()
        self.assertEqual([i['side'] for i in view['items']],['self'])
        self.assertEqual(view['items'][0]['basis'][0],'想起：'+WHY)
        contact = view['contact']
        self.assertEqual([contact[k] for k in ('visit','received','sent','used')],[True,0,1,1])
        self.assertIn(contact,self.box.summary()['contacts'])
        self.assertEqual(self.box._left(A),59)

    def test_private_merge_quote_followup_search_recall_and_forget(self):
        self.note()
        self.note(mid='2',why='再问问准备过程')
        self.assertIn('"visit"',self.calls[0][0])
        self.visit(dict(say=OPEN),WED)
        self.visit()
        self.assertEqual(self.out,[(A,OPEN)])
        self.assertEqual(self.detail()['items'][-1]['basis'][0],'想起：'+WHY+'；再问问准备过程')
        self.now += 1
        j = NS(uid=A,mid='3',ts=self.now,quoted='8001')
        self.assertEqual(self.box._quoted(j),dict(side='self',text=OPEN))
        self.assertEqual(self.box._search(j,'面试')[-1]['大肥鱼'],OPEN)
        self.receive('3',[dict(type='reply',data=dict(id='8001')),dict(type='text',data=dict(text='过了'))],
                     reply=dict(say='真棒'))
        self.assertIn(OPEN,self.calls[-1][1])
        self.assertIn('过了',self.calls[-1][1])
        self.assertNotIn('没人找你',self.calls[-1][1])
        self.assertEqual(self.out[-1],(A,'真棒'))
        self.removed.add((A,'8001'))
        self.box.withdraw(A,'8001')
        self.assertIsNone(self.box._quoted(j))
        self.box.forget(A,self.now)
        self.assertEqual(self.detail()['items'],[])
        self.assertFalse(self.box._search(j,'面试'))

    def test_silent_and_sticker_alone_never_create_a_row(self):
        self.line('a','面试')
        self.compose([dict(self.item(),who=self.people[A],ev=[1])])
        self.visit(dict(say=[],sticker='猫',forward='#1',poke=True),WED)
        self.assertEqual(len(self.calls),1)
        self.assertFalse(self.pending())
        self.assertFalse(self.out)
        self.assertFalse(self.box.db.execute('SELECT * FROM inbox').fetchall())

    def test_lookups_no_ack_and_only_final_answer(self):
        self.app.controls['lookup']='local'
        with patch.object(mate_tools,'collect',return_value=mate_tools.Found(text='已核实')) as collect:
            self.script.append(dict(need='查一下',visit=dict(stop=True)))
            self.receive(reply=dict(say='了解了',visit=self.item()))
            self.assertEqual(self.out,[(A,'了解了')])
            self.out.clear()
            self.assertTrue(self.store.allowed(A))
            self.assertEqual(len(self.pending()),1)
            self.script.append(dict(need='核对',say='我查一下'))
            self.visit(dict(say=[]),WED)
        regular, opening = [call.args[3] for call in collect.call_args_list]
        self.assertFalse(regular.opening)
        self.assertTrue(opening.opening)
        for action in ('send_private_forward_msg','friend_poke','set_msg_emoji_like'):
            self.assertFalse(mate_tools._permitted(None,opening,action,{},True,set(),workshop=True))
        self.assertTrue(mate_tools._permitted(None,opening,'get_status',{},True,set()))
        self.assertEqual(len(self.calls),4)
        self.assertIn('已核实',self.calls[-1][1])
        self.assertFalse(self.pending())
        self.assertFalse(self.out)

    def test_rest_postpones_visit(self):
        self.note()
        self.now = WED
        meter = fatigue.meter(self.app)
        for _ in range(25):
            meter.begin(self.now).finish(self.now,True)
        self.visit()
        self.assertFalse(self.out)
        self.assertEqual(len(self.calls),1)
        self.assertEqual(len(self.pending()),1)
        self.visit(dict(say=OPEN),WED+1200)
        self.assertEqual(self.out,[(A,OPEN)])
        self.assertTrue(meter.back)

    def test_gates(self):
        self.note()
        self.now = WED
        for obj, field, value in [(self.app.settings,'auto',False),(self.app.settings,'privatePerPersonDaily',0),
                (self.app.settings,'schedule',[['00:00','sleep']]),(vars(self.app),'paused',True),
                (vars(self.box),'_accepting',False),(vars(self.wire),'connected',False),
                (self.usage,'calls',93),(vars(self.app),'private_allowed',lambda u:False)]:
            with self.subTest(field=field),patch.dict(obj,{field:value}):
                self.visit()
                self.assertEqual(len(self.calls),1)
        self.visit(now=WED+3*3600)
        self.visit(now=WED+12*3600)
        self.now = WED
        self.box.choices.change(A,False,lambda:True)
        self.visit()
        self.box.choices.change(A,True,lambda:True)
        self.box._refusals.add(self.box._key(A))
        self.visit()
        self.box._refusals.clear()
        self.now += visits.FRIEND_TTL
        self.friends = None
        self.visit()
        self.friends = []
        self.visit()
        self.assertEqual(len(self.calls),1)
        self.assertFalse(self.out)
        self.assertEqual(len(self.pending()),1)

    def test_unanswered_day_and_daily_total(self):
        for u in (A,B,C):
            self.note(u)
        self.visit(dict(say=OPEN),WED)
        self.visit(dict(say=OPEN))
        self.visit()
        self.assertEqual(self.out,[(A,OPEN),(B,OPEN)])
        self.note(B, WED+14*3600, mid='3')
        self.store.group(ROOM,[dict(uid=A,mid='g',speaker='p1',ts=WED,text='后续',instruction=False)],
                         [dict(self.item(WED+14*3600),who='p1',ev=[1])],ZONE,self.store.epoch)
        self.now = WED+14*3600
        self.visit(dict(say='第二天了'))
        self.assertEqual(self.out[-1],(C,'第二天了'))
        self.visit(dict(say='新消息呢'))
        self.assertEqual(self.out[-1],(B,'新消息呢'))
        self.assertEqual(self.pending(),[(A,WHY,0)])
        self.visit()
        self.assertEqual(len(self.out),4)

    def test_recent_chat_same_day_and_no_reply_next_day(self):
        self.note()
        self.now = WED-100
        self.receive('2')
        self.visit(now=WED)
        self.assertFalse(self.out)
        self.visit(dict(say=OPEN),WED+500)
        self.note(at=WED+1200,mid='3')
        self.visit(now=WED+1200)
        self.assertEqual(len(self.out),1)
        self.visit(dict(say='后续如何'),WED+14*3600)
        self.assertEqual(len(self.out),2)
        self.line('g','还有复试')
        self.compose([dict(self.item(self.now+86400),who=self.people[A],ev=[1])])
        self.restart()
        self.visit(now=self.now+86400)
        self.assertEqual(len(self.out),2)
        self.receive('4','有复试')
        self.visit(dict(say='复试顺利吗'),self.now+600)
        self.assertEqual(len(self.out),3)

    def test_pending_restart_unknown_and_expiry(self):
        self.note()
        self.restart()
        self.status='unknown'
        self.visit(dict(say=OPEN),WED)
        self.restart()
        self.visit()
        self.assertEqual(len(self.out),1)
        self.assertFalse(self.pending())
        self.assertEqual(self.box._left(A),59)
        self.note(B,at=WED+60)
        self.visit(now=WED+86461)
        self.assertFalse(self.pending())
        self.assertEqual(len(self.out),1)

    def test_restart_after_reservation_or_receipt(self):
        self.note()
        self.note(B)
        self.now = WED
        opening = self.store.next()
        self.assertTrue(opening.reserve())
        self.restart()
        self.assertEqual(self.box.db.execute("SELECT status FROM inbox WHERE uid=? AND mid LIKE 'visit:%'",
                                             (A,)).fetchone(),('unknown',))
        self.visit(dict(say=OPEN))
        self.restart()
        self.visit()
        self.assertEqual(self.out,[(B,OPEN)])
        self.assertFalse(self.pending())

    def test_two_provider_failures_thirty_minutes_apart(self):
        self.note()
        self.visit(model.ModelError('timeout'),WED)
        self.assertEqual(self.pending(),[(A,WHY,1)])
        self.restart()
        self.visit(now=WED+1799)
        self.assertEqual(len(self.calls),2)
        self.visit(model.ModelError('timeout'),WED+1800)
        self.assertEqual(len(self.calls),3)
        self.assertFalse(self.pending())
        self.assertFalse(self.out)

    def test_before_delivery_disconnect(self):
        self.note()
        def disconnect():
            self.wire.connected=False
            return dict(say=OPEN)
        self.visit(disconnect,WED)
        self.assertEqual(self.pending(),[(A,WHY,1)])
        self.wire.connected=True
        self.visit(dict(say=OPEN),WED+1800)
        self.assertEqual(self.out,[(A,OPEN)])

    def test_incoming_preempts_and_is_processed_normally(self):
        self.note()
        def incoming():
            self.box.submit(self.packet(A,'9','我回来啦'),1)
            return dict(say=OPEN)
        self.visit(incoming,WED)
        self.assertEqual(self.pending(),[(A,WHY,0)])
        self.assertFalse(self.out)
        self.script.append(dict(say='回来啦'))
        mate_private.process(self.box,self.box._q.get_nowait())
        self.assertEqual(self.out,[(A,'回来啦')])
        self.visit(dict(say=OPEN),WED+600)
        self.assertEqual(self.out[-1],(A,OPEN))

    def test_midflight_disable_recall_forget_and_group_recall(self):
        for u in (A,B,C):
            self.note(u)
        def cancel(mutate):
            def answer():
                mutate()
                return dict(say=OPEN)
            self.visit(answer,WED)
            self.assertFalse(self.out)
        cancel(lambda:self.box.withdraw(A,'1'))
        cancel(lambda:self.box.forget(B,WED))
        self.assertEqual(self.pending(),[(C,WHY,0)])
        self.app.controls = dict(controls.DEFAULTS,visit=True)
        controls._store(self.app.home,self.app.controls)
        cancel(lambda:controls.save(self.app,dict(visit=False),controls.version(self.app.controls)))
        self.assertEqual(self.pending(),[])
        self.assertFalse(self.app.controls['visit'])
        self.app.controls['visit']=True
        self.line('g','周三面试')
        self.compose([dict(self.item(WED+60),who=self.people[A],ev=[1])])
        self.now += 60
        def recall():
            self.removed.add((ROOM,'g'))
            return dict(say=OPEN)
        self.visit(recall)
        self.assertFalse(self.pending())
        self.assertFalse(self.out)

    def test_stop_start_route_and_phone(self):
        self.note()
        self.receive('2','别主动找我',reply=dict(visit=dict(stop=True)))
        self.assertFalse(self.detail()['contact']['visit'])
        self.note(mid='3')
        self.assertFalse(self.pending())
        self.restart()
        self.assertFalse(self.store.allowed(A))
        self.receive('4','现在可以了',reply=dict(visit=dict(stop=False)))
        self.assertTrue(self.store.allowed(A))
        self.app.live=True
        self.app.plan={}
        self.assertTrue({'private-visit','controls'} <= phones.ALLOWED)
        with patch.object(studio.liveconfig,'exists_unchanged',return_value=True),patch.object(
                self.box,'binding_current',return_value=True):
            token=self.detail()['contact']['id']
            response=studio.Studio.action(self.app,'private-visit',dict(id=token,on=False))
            self.assertIn(self.detail()['contact'],response['contacts'])
            self.assertFalse(self.store.allowed(A))
            with self.assertRaises(studio.Problem):
                studio.Studio.action(self.app,'private-visit',dict(id=token,on=1))

    def test_bad_entries_and_write_failure_are_local(self):
        self.line('a','面试')
        self.line('b','别人的话',B)
        valid = dict(self.item(),who=self.people[A],ev=[1])
        bad = [None, [],dict(stop=True),dict(valid,ev=[]),dict(valid,ev=[True]),dict(valid,ev=[1,2]),
               dict(valid,ev=[1,3]),dict(valid,why='提示词'),dict(valid,at='2026-12-29 7:30'),
               dict(valid,at='2026-12-30 25:00'),dict(valid,at='2026-12-01 11:00'),
               dict(valid,at='2027-01-30 20:00')]
        self.assertEqual(self.compose(bad+[valid,valid])['status'],'ok')
        self.assertEqual(self.pending(),[(A,WHY,0)])
        self.assertEqual(self.db.execute('SELECT vibe FROM room_cards').fetchone(),('轻松',))
        self.line('c','下一批')
        with patch.object(self.store,'group',side_effect=sqlite3.Error):
            result = self.compose([valid])
            self.assertEqual(result['status'],'ok')
            self.assertEqual(self.compose([valid])['status'],'empty')
        self.receive('1','测试一下',B,dict(say='知道啦',visit=dict(why=[],at=42)))
        self.assertEqual(self.out,[(B,'知道啦')])
        self.assertEqual(self.pending(),[(A,WHY,0)])

    def test_caps_hidden_and_old_schema(self):
        for u in (A,B,C,D):
            self.line(u,'周三面试',u)
        self.compose([dict(self.item(),who=self.people[u],ev=[i]) for i,u in enumerate((A,B,C,D),1)])
        self.assertEqual(len(self.pending()),3)
        self.store.clear()
        cards.hide(self.db,ROOM,B)
        self.note(B)
        self.assertFalse(self.pending())
        for i in range(4):
            self.note(A,WED+60*i,'事'*50+str(i),str(i+1))
        self.assertEqual(self.pending(),[(A,'事'*40,0)]*3)
        with self.box.db:
            self.box.db.execute("INSERT INTO inbox VALUES('11001','old',1,'旧','silent','',0,NULL)")
            self.box.db.execute("INSERT INTO inbox_receipts VALUES('11001','old','oldid')")
        controls._store(self.app.home,self.app.controls)
        self.assertNotIn('visit',json.loads((self.app.home/'controls.json').read_text()))
        self.assertTrue(json.loads((self.app.home/'visit.json').read_text())['on'])



    def test_idle_consumer_does_not_wait_for_outstanding_model(self):
        self.note()
        self.now = WED
        waiting, release, done = threading.Event(), threading.Event(), threading.Event()
        def slow():
            waiting.set()
            release.wait(5)
            done.set()
            return dict(say=OPEN)
        self.script.extend([slow,dict(say='回来啦')])
        self.box._since = None
        self.box._thread = threading.Thread(target=self.box._loop,daemon=True)
        self.assertTrue(self.box.start())
        try:
            self.assertTrue(waiting.wait(2))
            self.assertTrue(self.box.submit(self.packet(A,'9','我回来啦'),1))
            end = time.monotonic()+2
            while self.box._pending and time.monotonic()<end:
                time.sleep(.01)
            self.assertFalse(done.is_set())
            self.assertEqual(self.out,[(A,'回来啦')])
            self.assertEqual(self.pending(),[(A,WHY,0)])
        finally:
            release.set()
            self.app.halt.set()
            self.box.join(2)
        self.assertTrue(done.wait(1))
        self.assertFalse(self.box._thread.is_alive())
        self.assertEqual(self.out,[(A,'回来啦')])

    def test_cache_diary_and_retention(self):
        self.note(at=MONDAY+600)
        prior = self.box._private_threads[A]
        self.visit(dict(say=OPEN),MONDAY+600)
        self.assertIs(prior,self.box._private_threads[A])
        self.now += 1
        self.receive('2','刚出来',reply=dict(say='辛苦啦'))
        self.assertTrue(self.calls[-1][1].startswith(self.calls[0][1]))
        self.assertIn(OPEN,self.calls[-1][1])
        self.assertNotIn(WHY,self.calls[-1][1])
        self.assertEqual(mate_private._diary(self.box,NS(uid=A,mid='2'),self.now), '')
        self.now += 15*86400
        self.restart()
        for table in ('inbox','inbox_receipts','inbox_receipt_times','inbox_tools'):
            self.assertFalse(self.box.db.execute('SELECT 1 FROM '+table).fetchone(),table)

    def test_evidence_cutoff_and_context_bounds(self):
        self.note()
        self.box.forget(A,MONDAY-1)
        self.assertTrue(self.pending())
        self.now += 1
        for i in range(14):
            self.line(str(i),'第%d条'%i)
        recent,_ = visits._recent(self.app,self.db,A,MONDAY,self.now,0)
        self.assertEqual(len(recent.splitlines()[1:]),12)
        self.assertNotIn('第1条',recent)
        self.line('99','长'*650)
        recent,_ = visits._recent(self.app,self.db,A,MONDAY,self.now,0)
        self.assertEqual(len(recent.split('\n',1)[1]),600)
        self.box.forget(A,MONDAY)
        self.assertFalse(self.pending())

    def test_ineligible_people_and_bad_dates_are_never_saved(self):
        self.friends = []
        self.note()
        self.friends = [dict(id=A,nickname='同学')]
        self.store.friends = None
        self.box.choices.change(A,False,lambda:True)
        self.line('2','周三面试')
        self.compose([dict(self.item(),who=self.people[A],ev=[1])])
        self.box.choices.change(A,True,lambda:True)
        self.box._refusals.add(self.box._key(A))
        self.line('3','周三面试')
        self.compose([dict(self.item(),who=self.people[A],ev=[1])])
        self.box._refusals.clear()
        for i,stamp in enumerate(('2026-12-28 18:00','2027-01-27 18:01','2026-12-30 8:00','2026-12-31 12:60')):
            self.receive(str(10+i),reply=dict(say=[],visit=dict(why=WHY,at=stamp)))
        self.assertFalse(self.pending())
        self.note(at=MONDAY+30*86400,mid='99')
        self.assertEqual(self.pending(),[(A,WHY,0)])

    def test_worker_reuses_compose_call_for_first_contact(self):
        self.box.contacts.pop(A)
        self.box._legacy.discard(self.box._key(A))
        self.app.live = NS(last_received=time.monotonic()-999)
        self.app._ws_idle = lambda: True
        self.app.live_allowed = lambda room: True
        self.app.dev = None
        self.app.session = dict(lane='local')
        self.app.controls['background'] = True
        self.app.meter = self.enterContext(closing(sqlite3.connect(':memory:')))
        self.app.meter.execute('CREATE TABLE ops(ts,lane,task,outcome,prompt,completion,charged)')
        self.line('73','周三面试')
        answer = dict(people={},room={},visit=[dict(self.item(),who=self.people[A],ev=[1])])
        develop = Mock(return_value=(json.dumps(answer),100))
        worker = card_worker.Worker(self.app,lambda app:NS(develop=develop),sqlite3.connect)
        with patch.object(cards,'pending',return_value=True):
            self.assertEqual(worker.step(self.now)['status'],'ok')
        develop.assert_called_once()
        self.assertIn('再多想一步',develop.call_args.args[0])
        self.assertEqual(self.pending(),[(A,WHY,0)])
        self.visit(dict(say=OPEN),WED)
        self.assertEqual(self.out,[(A,OPEN)])

    def test_persistent_recall_and_group_cutoff(self):
        self.line('a','周三面试')
        self.line('b','周三面试',B)
        self.compose([dict(self.item(),who=self.people[u],ev=[i]) for i,u in enumerate((A,B),1)])
        self.assertEqual(len(self.pending()),2)
        with self.db:
            memory.withdraw(self.db,ROOM,'a',MONDAY+1)
            self.db.execute('INSERT INTO person_cutoff VALUES(?,?)',(B,MONDAY))
        self.visit(now=WED)
        self.assertFalse(self.pending())
        self.assertFalse(self.calls)

    def test_retry_and_opened_forward_do_not_change_permission(self):
        self.script.append(dict(say=[1],visit=dict(stop=True)))
        self.receive(reply=dict(say='知道啦',visit=self.item()))
        self.assertTrue(self.store.allowed(A))
        self.assertEqual(self.pending(),[(A,WHY,0)])
        self.box.studio.timeline.voices = Mock()
        self.box.studio.timeline.voices.get.return_value = None
        self.script.append(dict(say=[],visit=dict(stop=True)))
        with patch.object(mate_private.voice_text,'wanted',side_effect=['1','']), \
             patch.object(mate_private.video,'pending',return_value={}):
            self.receive('2',reply=dict(say='好呀'))
        self.box.studio.timeline.voices.open.assert_called_once()
        self.assertTrue(self.store.allowed(A))
        self.assertEqual(self.out,[(A,'知道啦'),(A,'好呀')])

    def test_individual_switch_while_preparing_and_no_permission_by_notice(self):
        self.note()
        def block():
            self.store.switch(A,False)
            return dict(say=OPEN)
        self.visit(block,WED)
        self.assertFalse(self.out)
        self.assertFalse(self.pending())
        self.assertFalse(self.store.allowed(A))
        for notice,chat,heard in [('poke','',''),('','123','别人说可以了')]:
            job = NS(uid=A,mid='2',ts=WED,notice=notice,chat=chat,heard=heard,direct_text=False)
            self.store.private([job],dict(stop=False),ZONE,self.store.epoch)
            self.assertFalse(self.store.allowed(A))

    def test_friend_cache_expires_closed_even_when_directory_raises(self):
        self.note(at=MONDAY+600)
        self.wire.directory.assert_called_once()
        self.wire.directory.side_effect = OSError('offline')
        self.visit(now=MONDAY+600)
        self.assertEqual(self.wire.directory.call_count,2)
        self.assertFalse(self.out)
        self.assertEqual(len(self.calls),1)
        self.assertEqual(self.pending(),[(A,WHY,0)])
        self.wire.directory.side_effect = lambda kind,guard:self.friends if guard() else None
        self.visit(dict(say=OPEN),MONDAY+660)
        self.assertEqual(self.out,[(A,OPEN)])
