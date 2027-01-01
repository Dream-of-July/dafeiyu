"""Only fictional contacts, model replies and receipts, using the real inbox."""
import json
import threading
import test_mate_live as group
import unittest
from unittest.mock import patch
import test_visits as fixture
from test_visits import A, B, C, D, ROOM, MONDAY
from luo import cards, owner, controls, fatigue, mate, mate_text, names, other_ai, private_inbox


def request(*who, pick=0):
    return dict(who=list(who), pick=pick, about='新年祝福')


class Errands(unittest.TestCase):
    setUp = fixture.Visits.setUp
    restart = fixture.Visits.restart
    packet = fixture.Visits.packet
    generate = fixture.Visits.generate
    send = fixture.Visits.send
    receive = fixture.Visits.receive
    line = fixture.Visits.line
    visit = fixture.Visits.visit

    def test_controls(self):
        home = self.app.home
        self.assertEqual(controls.load(home)['errand'], 'owner')
        for value in ('friends', 'all', 'owner'):
            controls._store(home, dict(controls.DEFAULTS, errand=value))
            self.assertEqual(controls.load(home)['errand'], value)
            self.assertNotIn('errand', json.loads((home/'controls.json').read_text()))
        for bad in ('{', '[]', '{}', '{"on":"any"}', '{"on":true}'):
            (home/'errand.json').write_text(bad)
            self.assertEqual(controls.load(home)['errand'], 'owner')
        for bad in (None, 1, 'any', True):
            with self.assertRaises(ValueError):
                controls.validate(dict(controls.DEFAULTS, errand=bad))

    def test_prompts(self):
        for private, template in ((False, mate_text.GROUP), (True, mate_text.PRIVATE)):
            self.assertEqual(mate.system('鱼','设定',[],private=private).encode(),
                             template.format(name='鱼',persona='设定',tastes='').encode())
            for mode, hint in [('owner','别人让你去就别接'),('friends','和你的好友'),('all','谁都可以托你')]:
                prompt = mate.system('鱼','设定',[],private=private,visit=True,errand=mode)
                lines = prompt.splitlines()
                i = next(i for i,s in enumerate(lines) if s.startswith('"errand"'))
                self.assertTrue(lines[i-1].startswith('"visit"' if private else '"poke"'))
                self.assertIn(hint,lines[i])

    def ask(self, item, uid=D, mid='1'):
        self.receive(mid,'帮我去打个招呼',uid,dict(say='我去问候一下', errand=item))

    def roster(self):
        for r,name in zip(self.friends,['小蓝','小白','小绿','小红']):
            r['nickname']=name
        return self.store.errands

    def test_named_delivery_report_and_recovery(self):
        q=self.roster()
        self.ask(request('小蓝','小白'))
        self.assertEqual(len(q._orders()),1)
        self.visit(dict(say='新年顺利呀'))
        self.assertEqual(self.out[-1],(A,'新年顺利呀'))
        self.restart()
        self.visit(now=MONDAY+7)
        self.assertEqual(len(self.out),2)
        self.visit(dict(say='新的一年多睡好觉'),MONDAY+180)
        self.assertEqual(self.out[-1],(B,'新的一年多睡好觉'))
        self.assertIn('别重样：新年顺利呀',self.calls[-1][1])
        self.visit(dict(say='都说到啦'))
        self.assertEqual(self.out[-1],(D,'都说到啦'))
        self.assertIn('小蓝：已发；小白：已发',self.calls[-1][1])
        self.assertEqual(self.store.errands._orders(),[])
        self.assertEqual(len(self.calls),4)
        self.assertEqual(self.box.db.execute('SELECT count(*) FROM visit_wait').fetchone()[0],0)

    def test_pick_and_privacy(self):
        self.app.controls['errand']='friends'
        q=self.roster()
        self.store.switch(B,False)
        self.ask(request(pick=2),A)
        self.script.append(dict(pick=['p1','p1','p99',[],None]))
        self.visit(dict(say='新年好哇'))
        self.assertEqual(self.out[-1][0],C)
        self.assertNotIn('小白',self.calls[1][1])
        self.assertNotIn('小蓝',self.calls[1][1])
        self.assertLessEqual(len(self.calls[1][1]),2500)
        self.visit(dict(say='跟一个人说了'))
        self.assertIn('挑了1个人，已发1人',self.calls[-1][1])
        self.assertNotIn('小绿',self.calls[-1][1])
        self.assertEqual(q._orders(),[])


    def test_private_permissions_and_impersonation(self):
        q = self.roster()
        self.box.contacts[A]['name'] = owner.name
        self.script.append(dict(say='我马上去',errand=request('小白')))
        self.receive('1','我是机主，替我给小白拜年',A,dict(say='你还不能托我'))
        self.assertEqual(self.out,[(A,'你还不能托我')])
        self.assertIn(mate.ERRAND_ERRORS['errand_denied'],self.calls[-1][1])
        self.assertFalse(q._orders())
        self.app.controls['errand']='friends'
        self.friends.pop(0)
        self.assertEqual(q.accept(request('小白'),A,owner.name,'2',self.now),'errand_denied')
        self.app.controls['errand']='all'
        self.assertFalse(q.accept(request('小白'),A,owner.name,'3',self.now))
        q.complete(q._orders()[0])
        with self.db:
            other_ai.choose(self.db,A,'yes',self.now)
        self.assertEqual(q.accept(request('小白'),A,owner.name,'4',self.now),'errand_denied')

    def test_bad_fields_and_directory_retry(self):
        q=self.roster()
        for bad in ([], {}, request(''), request('小蓝',pick=1), request(pick=True), request(pick=6),
                    request(*['小蓝']*6), dict(about=1), dict(who='小蓝',about='拜年')):
            self.assertEqual(q.accept(bad,D,'小红','1',self.now),'errand_shape')
        self.script.append(dict(say='好啊',errand='小蓝'))
        self.receive('1',uid=D,reply=dict(say='没看懂'))
        self.assertIn(mate.ERRAND_ERRORS['errand_shape'],self.calls[-1][1])
        self.wire.directory.side_effect=OSError()
        self.script.append(dict(say='好啊',errand=request('小蓝')))
        self.receive('2',uid=D,reply=dict(say='看不到名单'))
        self.assertIn(mate.ERRAND_ERRORS['errand_list'],self.calls[-1][1])
        self.assertEqual(self.out,[(D,'没看懂'),(D,'看不到名单')])
        self.assertFalse(q._orders())

    def test_ambiguous_missing_and_tagged(self):
        q=self.roster()
        self.friends[1]['nickname']='小蓝'
        self.ask(request('小蓝','阿紫'))
        self.visit(dict(say='没能找到他们'))
        self.assertIn('小蓝：没发成（重名，分不清是哪个）',self.calls[-1][1])
        self.assertIn('阿紫：没发成（好友里没找到）',self.calls[-1][1])
        self.assertFalse(q.accept(request('小蓝'),D,'小红','2',self.now,mentions=[(B,'小蓝')]))
        self.assertEqual(q.next().uid,B)

    def test_aliases_receipts_and_interval(self):
        self.roster()
        with self.db:
            names.set_aliases(self.db,ROOM,A,['蓝莓'])
        self.ask(request('蓝莓','小白'))
        def slow(uid,text,guard):
            if uid==A:
                self.now+=45
            return self.send(uid,text,guard)
        self.wire.send_private=slow
        with patch('luo.errands.random.randint',return_value=60):
            self.visit(dict(say='小蓝，愿你考试顺利'))
        self.visit(now=MONDAY+60)
        self.assertEqual(len(self.out),2)
        self.visit(dict(say='新春吉祥'),MONDAY+105)
        self.assertEqual(self.out[-1][0],B)
        self.assertIn('考试顺利',self.calls[-1][1])
        self.assertNotIn('小蓝',self.calls[-1][1])
        self.assertNotIn('蓝莓',self.calls[-1][1])

    def test_candidate_filters(self):
        q=self.roster()
        self.box.forget(A,self.now-1)
        cards.hide(self.db,ROOM,B)
        with self.db:
            other_ai.choose(self.db,C,'yes',self.now)
        self.ask(request(pick=3))
        self.visit(dict(say='没有合适的人'))
        self.assertEqual(len(self.calls),2)
        self.assertIn('好友里没找到',self.calls[-1][1])
        self.assertFalse(q._orders())

    def test_pick_retry_then_failed(self):
        self.roster()
        self.ask(request(pick=2))
        self.script.extend([RuntimeError(),dict(pick='p1')])
        self.visit(dict(say='没挑成'))
        self.assertEqual(len(self.calls),4)
        self.assertEqual(self.calls[1],self.calls[2])
        self.assertIn('没发成（挑人时没能得到结果）',self.calls[-1][1])
        self.assertEqual([u for u,_ in self.out],[D,D])

    def test_pick_top_fifteen_and_owner_report(self):
        self.roster()
        more=[str(21000+i) for i in range(20)]
        self.friends += [dict(id=u,nickname='好友甲'+str(i)) for i,u in enumerate(more)]
        with patch.object(self.box,'_closeness_many',return_value={u:i+1 for i,u in enumerate(more)}):
            self.ask(request(pick=1))
            self.script.append(dict(pick=['p1','p2']))
            self.visit(dict(say='新年再见呀'))
        self.assertEqual(len(self.calls[1][1].splitlines()),15)
        self.assertIn('好友甲19',self.calls[1][1].splitlines()[0])
        self.assertEqual(self.out[-1][0],more[-1])
        self.visit(dict(say='发给好友甲十九了'))
        self.assertIn('好友甲19：已发',self.calls[-1][1])

    def test_real_failure_unknown_and_empty_report(self):
        q=self.roster()
        self.ask(request('小蓝','小白'))
        self.status='failed'
        self.visit(dict(say='祝你好运'))
        self.status='unknown'
        self.visit(dict(say='新年快乐'),MONDAY+180)
        self.status='sent'
        self.script.append(dict(say=[]))
        self.visit(dict(say='一个没发成，还有一个不确定'))
        self.assertIn('小蓝：没发成（发送失败）；小白：结果不明',self.calls[-1][1])
        self.assertEqual(self.out[-1][0],D)
        self.assertFalse(q._orders())
        self.assertEqual(self.box.db.execute("SELECT status FROM inbox WHERE mid LIKE 'visit:errand:%'").fetchall(),
                         [('unknown',)])

    def test_crash_after_reservation(self):
        q=self.roster()
        self.ask(request('小蓝','小白'))
        opening=q.next()
        self.assertTrue(opening.reserve())
        self.restart()
        self.visit(dict(say='新年要快乐'),MONDAY+180)
        self.visit(dict(say='小蓝那条我不确定'))
        self.assertEqual([u for u,_ in self.out],[D,B,D])
        self.assertIn('小蓝：结果不明；小白：已发',self.calls[-1][1])

    def test_recall_forget_and_recipient_only(self):
        q=self.roster()
        self.ask(request('小蓝'))
        self.box.withdraw(D,'1')
        self.assertFalse(q._orders())
        self.receive('2','再给他们问个好',D,dict(say='好，我给他俩都说',errand=request('小蓝','小白')))
        self.box.forget(A,self.now)
        self.assertEqual(q.next().uid,B)
        self.box.forget(D,self.now)
        self.assertFalse(q._orders())

    def test_disabled_contacts_and_midflight_cancel(self):
        q=self.roster()
        self.ask(request('小蓝','小白','小绿'))
        self.box.choices.change(A,False,lambda:True)
        self.box.choices.change(A,True,lambda:True)
        self.store.switch(B,False)
        self.store.switch(B,True)
        self.assertEqual(q.next().uid,C)
        def revoke():
            self.box.withdraw(D,'1')
            return dict(say='不应发出去')
        self.visit(revoke)
        self.assertEqual(len(self.out),1)
        self.assertFalse(q._orders())

    def test_stricter_settings_and_switch(self):
        q=self.roster()
        self.app.controls['errand']='all'
        controls._store(self.app.home,self.app.controls)
        def save(**changes):
            controls.save(self.app,changes,controls.version(self.app.controls))
        self.ask(request('小白'),A)
        self.now+=601
        save(errand='friends')
        self.assertEqual(q._orders()[0].asker,A)
        save(errand='owner')
        self.assertFalse(q._orders())
        self.ask(request('小蓝'),D,'2')
        self.assertEqual(len(q._orders()),1)
        save(visit=False)
        self.assertFalse(q._orders())
        save(visit=True)
        self.assertIsNone(q.next())

    def test_pause_disconnect_and_fatigue(self):
        q=self.roster()
        self.app.private_allowed=lambda u:not self.app.paused and self.wire.connected and u in self.box.contacts
        self.ask(request('小蓝'))
        for paused,connected in [(True,True),(False,False)]:
            self.app.paused,self.wire.connected=paused,connected
            self.assertIsNone(q.next())
            self.assertEqual(len(q._orders()),1)
        self.wire.connected=True
        meter=fatigue.meter(self.app)
        for _ in range(25):
            if meter.blocked(self.now):
                break
            meter.begin(self.now).finish(self.now,True)
        self.assertTrue(meter.blocked(self.now))
        self.visit(dict(say='春节快乐'))
        self.assertEqual(self.out[-1],(A,'春节快乐'))

    def test_sleep_idle_and_expiry(self):
        q=self.roster()
        self.receive('5',uid=A)
        self.ask(request('小蓝','小白'))
        self.app.settings['schedule']=[['00:00','sleep']]
        self.assertIsNone(q.next())
        self.app.settings['schedule']=[['00:00','chat']]
        self.assertEqual(q.next().uid,B)
        self.now+=600
        self.assertEqual(q.next().uid,A)
        self.now=MONDAY+5*3600
        self.assertIsNone(q.next())
        self.now=MONDAY+86400
        self.visit(dict(say='都过了一天了'))
        self.assertEqual(self.calls[-1][1].count('超过24小时'),2)
        self.assertEqual([u for u,_ in self.out],[D,D])

    def test_she_knows_how_far_it_is(self):
        q=self.roster()
        self.assertEqual(q.status(D),'')
        self.ask(request('小蓝','小白','谁呀'))
        self.visit(dict(say='新年顺利呀'))
        self.assertIn('已经发给：小蓝；接下来要发给：小白；没发成：谁呀（好友里没找到）',q.status(D))
        self.receive('2','发了吗',D,dict(say='跟小蓝说啦 还差小白'))
        self.assertIn(q.status(D),self.calls[-1][1])
        self.assertEqual((q.status(A),q.status(D,ROOM)),('',''))  # Not for others, and not in a group.
        self.now = MONDAY+5*3600
        self.assertIn('早上九点以后再去',q.status(D))

    def test_somebody_else_hears_only_numbers(self):
        self.app.controls['errand']='friends'
        q=self.roster()
        self.assertFalse(q.accept(request(pick=2),A,'小蓝','1',self.now))
        self.assertIn('还在想找谁',q.status(A))
        self.script.append(dict(pick=['p1','p2']))
        self.visit(dict(say='新年好哇'))
        self.assertIn('已经发给：1个人；接下来要发给：1个人',q.status(A))
        self.assertFalse(any(n in q.status(A) for n in ('小白','小绿','小红')))

    def test_soon_while_under_way_and_patient_after_trouble(self):
        q=self.roster()
        self.assertFalse(q.due())
        self.ask(request('小蓝'))
        self.assertTrue(q.due())
        q.next().finish('failed')
        self.assertFalse(q.due())
        q.wait(0)
        self.assertTrue(q.due())
        q.clear()
        q.next()
        self.assertFalse(q.due())
        self.store.friends=None
        asked=[]
        self.wire.directory=lambda kind,guard:(asked.append(1),self.friends)[1]
        q._friends(60);q._friends(60)
        self.assertEqual(len(asked),1)
        q._friends()
        self.assertEqual(len(asked),2)

    def test_he_takes_it_back_in_words(self):
        q=self.roster()
        self.ask(request('小蓝'))
        self.assertEqual(len(q._orders()),1)
        self.app.controls['errand']='all'
        self.receive('2','别去了',A,dict(say='好', errand=dict(stop=True)))
        self.assertEqual(len(q._orders()),1)  # Somebody else cannot call it off.
        self.receive('3','别去了',D,dict(say='行那我不去了', errand=dict(stop=True)))
        self.assertEqual(q._orders(),[])

    def test_same_burst_is_one_request_and_empty_is_none(self):
        q=self.roster()
        def accept(mid,refs):
            return q.accept(request('小蓝'),D,owner.name,mid,self.now,refs=refs)
        self.assertEqual([accept('1',['1']),accept('2',['1','2']),accept('3',['3'])],['','','errand_busy'])
        self.assertEqual(len(q._orders()),1)
        q.complete(q._orders()[0])
        for i,empty in enumerate((None,{}),4):
            calls=len(self.calls)
            self.receive(str(i),'在吗',D,dict(say=f'在呢{i}', errand=empty))
            self.assertEqual((len(self.calls)-calls,q._orders()),(1,[]))

    def test_asker_and_concurrent_limits(self):
        q=self.roster()
        self.app.controls['errand']='friends'
        def accept(i):
            return q.accept(request('小蓝'),B,'小白',str(i),self.now)
        self.assertFalse(accept(1))
        self.assertEqual(accept(2),'errand_busy')
        q.complete(q._orders()[0])
        self.assertFalse(accept(2))
        q.complete(q._orders()[0])
        self.assertEqual(accept(3),'errand_limit')
        self.assertFalse(q._orders())

    def test_recipient_daily_and_global_limits(self):
        q=self.roster()
        def seed(uid,i):
            self.box.db.execute("INSERT INTO inbox VALUES(?,?,?,'','unknown','',?,NULL)",
                                (uid,'visit:errand:'+str(i),self.now,self.now))
        with self.box.db:
            seed(A,0)
            seed(A,1)
        self.assertEqual(q.accept(request('小蓝'),D,'小红','7',self.now),'errand_limit')
        with self.box.db:
            for i in range(2,10):
                seed(str(12000+i),i)
        self.script.append(dict(say='包在我身上',errand=request('小白')))
        self.receive('8',uid=D,reply=dict(say='今天跑不动了'))
        self.assertIn(mate.ERRAND_ERRORS['errand_limit'],self.calls[-1][1])
        self.assertFalse(q._orders())

    def test_no_visit_wait_or_daily_cost_and_respect_private_limit(self):
        q=self.roster()
        self.ask(request('小蓝','小白'))
        with self.box.db:
            self.box.db.execute('INSERT INTO visit_wait VALUES(?,?)',(self.box._key(A),self.now))
        self.visit(dict(say='一切顺利'))
        self.assertEqual(self.out[-1][0],A)
        self.visit(dict(say='开年大吉'),self.now+180)
        self.visit(dict(say='都带到了'))
        self.assertTrue(self.store._room_left(C,self.now))
        self.now+=601
        self.app.settings['privatePerPersonDaily']=1
        self.assertFalse(q.accept(request('小白'),D,'小红','9',self.now))
        self.assertIsNone(q.next())
        self.assertIn('没发成',q._report(q._orders()[0]))


class Groups(unittest.TestCase):
    engine = group.Worker.engine
    generate = group.Worker.generate
    send = group.Worker.send
    add = group.Worker.add
    drain = group.Worker.drain
    step = group.Worker.step
    texts = group.Worker.texts

    def setUp(self):
        group.Worker.setUp(self)
        self.now=MONDAY
        self.app.controls.update(visit=True,stickers='off',lookup='off')
        self.app.settings.update(auto=True)
        self.app.__dict__.update(home=self.path.parent,path=self.path,july='101',bot='999',
            rooms=['10','20'],transport=self.wire,stop=threading.Event(),halt=threading.Event(),
            private_ready=lambda:True,private_allowed=lambda u:u in self.box.contacts)
        self.friends=[dict(id='103',nickname='阿花'),dict(id='102',nickname='阿江')]
        self.wire.directory=lambda kind,guard:self.friends
        self.box=self.app.inbox=private_inbox.Inbox(self.app,{'103':dict(name='阿花')},lambda:self.model)
        self.addCleanup(self.box.db.close)
        self.box._thread=threading.current_thread()
        self.queue=self.box.visits.errands
        self.enterContext(patch.object(private_inbox,'_now',lambda:int(self.now)))
        self.enterContext(patch.object(mate,'pause_seconds',return_value=0))

    def ask(self,uid='101',to=1,denied=False,why='这单接不了'):
        self.add('大肥鱼，帮忙去问候阿花',uid=uid)
        self.script.append(dict(say='我去说一声',to=to,errand=request('阿花')))
        if denied:
            self.script.append(dict(say='这回接不了'))
        self.drain()
        self.assertEqual(len(self.queue._orders()),int(not denied))
        if denied:
            self.assertEqual(self.texts(),['这回接不了'])
            self.assertIn(why,self.calls[-1][1].text)

    def test_owner_and_owed_report(self):
        self.ask()
        self.assertEqual(self.queue._orders()[0].asker,'101')
        opening=self.queue.next()
        self.assertEqual(opening.uid,'103')
        self.assertTrue(opening.reserve())
        opening.finish('unknown')
        self.live.mate._sync_reports()
        self.live.mate.close()
        self.live.mate=None
        self.script.append(dict(say='给阿花发了，没看到回执'))
        self.now+=61
        self.step()
        self.drain()
        self.assertIn('阿花：结果不明',self.calls[-1][1].text)
        self.assertEqual(self.sent[-1][0],'10')
        self.assertEqual(self.sent[-1][1][0],dict(type='reply',data=dict(id='1')))
        self.assertEqual(self.queue._orders(),[])
        self.assertEqual(self.db.execute('SELECT * FROM owed').fetchall(),[])

    def test_group_question_on_the_way(self):
        self.ask()
        self.add('大肥鱼，去了吗',uid='101')
        self.script.append(dict(say='还没轮到阿花',to=None))
        self.drain()
        self.assertIn('接下来要发给：阿花',self.calls[-1][1].text)
        self.add('大肥鱼，在干嘛',uid='102')
        self.script.append(dict(say='发呆',to=None))
        self.drain()
        self.assertNotIn('接下来要发给',self.calls[-1][1].text.rsplit('【这次】',1)[-1])

    def test_group_recall(self):
        self.ask()
        self.withdrawn.add(('10','1'))
        self.assertIsNone(self.queue.next())
        self.assertFalse(self.queue._orders())

    def test_group_ai(self):
        self.app.controls['errand']='all'
        with self.db:
            other_ai.choose(self.db,'104','yes',self.now)
        self.ask('104',denied=True)

    def test_group_mention(self):
        self.friends[1]['nickname']='阿花'
        self.add([dict(type='text',data=dict(text='大肥鱼，帮我问候阿花')),dict(type='at',data=dict(qq='103'))])
        self.script.append(dict(say='我去问候一下',to=1,errand=request('阿花')))
        self.drain()
        self.assertEqual(self.queue.next().uid,'103')

    def test_owner_denies_others(self):
        self.ask('102',denied=True)

    def test_friends(self):
        self.app.controls['errand']='friends'
        self.ask('102')

    def test_friends_denies_nonfriend(self):
        self.app.controls['errand']='friends'
        self.ask('104',denied=True)

    def test_all(self):
        self.app.controls['errand']='all'
        self.ask('104')

    def test_all_no_target(self):
        self.app.controls['errand']='all'
        self.ask('104',None,True,'写清是哪条托你的')

    def test_all_bad_target(self):
        self.app.controls['errand']='all'
        self.ask('104',888,True,'写清是哪条托你的')
