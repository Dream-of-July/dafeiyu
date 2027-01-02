"""Group worker, real SQLite ledger, deterministic time. No provider or QQ."""
from collections import deque
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace as NS
from unittest import TestCase
from unittest.mock import patch
import sqlite3
import threading
from concurrent.futures import wait as finished
import time

from test_owner_name import use_legacy_owner as setUpModule
from luo import controls, engine, live, mate_live, memory, model, onebot, person, rhythm, scene


class Worker(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.now = 1780290000
        self.enterContext(patch.object(live, '_now', side_effect=lambda: int(self.now)))
        self.enterContext(patch.object(live.time, 'time', side_effect=lambda: self.now))
        self.enterContext(patch.object(live.time, 'monotonic', side_effect=lambda: self.now))
        self.script, self.calls, self.sent = deque(), [], []
        self.receipts, self.withdrawn = deque(), set()
        self.meter = dict(calls=0, daily_calls=100, charged_tokens=0, daily_tokens=1000)
        self.model = NS(model='fake', generate=self.generate, usage=lambda now: self.meter, guard=None)
        self.wire = NS(connected=True, generation=1, send=self.send)
        self.app = NS(controls=dict(controls.DEFAULTS, mate=True), modes={}, engine=self.engine,
                      live_allowed=lambda r: self.app.modes.get(r) != 'mute',
                      timeline=NS(withdrawn=lambda r, u, m: (r,m) in self.withdrawn,
                                  quoted=lambda *args: None),
                      settings=dict(join=12, schedule=[('00:00','chat')], tastes=[]))
        self.path = Path(tmp.name)/'group.db'
        self.live = live.Live(self.app, '999', ['10','20'], self.path, self.wire)
        self.addCleanup(self.live.stop)
        self.db = sqlite3.connect(self.path)
        self.addCleanup(self.db.close)
        self.live._running = True
        wait = self.live._cv.wait

        def only_for_lookups(timeout):
            self.assertTrue(self.live.mate and (self.live.mate.looking or self.live._loading()), f"unexpected wait {timeout}")
            return wait(5)
        self.live._cv.wait = only_for_lookups
        self.index = 0

    def engine(self, room, db):
        rhythm.set_schedule(db, self.app.settings['schedule'])
        cfg = engine.Config('999', frozenset([room]), july='101', tastes=self.app.settings['tastes'])
        e = engine.Engine(db, cfg, self.model, album=getattr(self.app, 'album', None))
        e.controls, e.studio = self.app.controls, self.app
        e.moderator = getattr(self.app, 'moderator', None)
        e.local_media = self.app.controls['mate']
        return e

    def generate(self, system, payload, images, now):
        self.calls.append((system,payload,images))
        answer = self.script.popleft()
        return answer() if callable(answer) else answer

    def send(self, room, segments, guard):
        self.assertTrue(guard())
        self.sent.append((room,onebot._segments(segments,room)))
        return self.receipts.popleft() if self.receipts else ('sent', str(8000+len(self.sent)))

    def add(self, text='大肥鱼，测试一下', uid='101', room='10', **more):
        self.index += 1
        raw = dict(post_type='message', message_type='group', self_id='999', group_id=room,
                   user_id=uid, message_id=str(self.index), message=text, time=int(self.now))
        self.assertTrue(self.live.submit(dict(raw, **more)))

    def step(self):
        item = self.live._next(self.db)
        self.live._process(self.db, *item)
        self.assertEqual(self.live._errors, {})
        return item[1]

    def drain(self):
        for _ in range(100):
            if self.live._queues or self.live._controls:
                self.step()
            elif self.live.busy():
                self.now += 10
                self.step()
            else:
                return
        self.fail('worker did not drain')

    def test_long_burst_fits_model_with_trigger_quote_and_recent_lines(self):
        client = model.Model(self.db,env=dict(LUO_MODEL='m',LUO_BASE_URL='http://127.0.0.1:18766/v1'))
        peer = memory.handle(self.db,'10','102')
        self.db.executemany("INSERT INTO lines VALUES(NULL,'10',?,?,?,?,'x','human','listen')",
            [(str(i),peer,f'第{i}句'+'群'*150,self.now-1000+i) for i in range(2,152)])
        self.db.commit()
        self.add('[CQ:reply,id=2]大肥鱼，看看刚才的话')
        self.script.append(dict(say=[]))
        self.drain()
        system,payload,images = self.calls[0]
        client._request(system,payload,images)
        self.assertIn('大肥鱼，看看刚才的话',payload.text)
        self.assertIn('第2句'+'群'*150,payload.text)
        self.assertIn('第151句'+'群'*150,payload.text)
        self.assertIn('第3句',payload.text)
        self.assertIn('…',payload.text)
        self.assertEqual(self.live.mate.seen['10'],151)

    def test_omitted_count_matches_the_missing_lines(self):
        peer = memory.handle(self.db,'10','102')
        self.db.executemany("INSERT INTO lines VALUES(NULL,'10',?,?,?,?,'x','human','listen')",
            [(str(i),peer,f'长句{i}号'+'鱼'*150,self.now-1000+i) for i in range(2,902)])
        self.db.commit()
        self.add()
        self.script.append(dict(say=[]))
        self.drain()
        system,payload,_ = self.calls[0]
        omitted = 900-payload.text.count('长句')
        self.assertGreater(omitted,0)
        self.assertIn(f'前面还有 {omitted} 条没列出',payload.text)
        self.assertLessEqual(len((system+payload.text).encode()),65536)
        self.assertNotIn('长句2号',payload.text)
        self.index = 901
        self.now += 60
        self.add()
        self.script.append(dict(say=[]))
        self.drain()
        self.assertIn('长句2号',self.calls[-1][1].text)

    def test_unsent_request_keeps_unread_and_history_never_advances_seen(self):
        def refused():
            raise model.ModelError('input_too_large')
        self.add()
        self.step()
        self.db.execute("INSERT INTO lines VALUES(NULL,'10','late','p1','补看',?,'x','human','history')",
                        (self.now-1,))
        self.db.commit()
        self.script.extend([refused,dict(say=[])])
        self.now += 7
        self.step()
        self.assertEqual(self.live.mate.seen.get('10',0),0)
        self.pump(60)
        self.assertEqual(len(self.calls),2)
        self.assertIn(scene._NEW,self.calls[-1][1].text)
        self.assertEqual(self.live.mate.seen['10'],1)

    def test_burst_beyond_the_line_numbers_keeps_omitted_messages_unread(self):
        peer = memory.handle(self.db,'10','102')
        self.db.executemany("INSERT INTO lines VALUES(NULL,'10',?,?,?,?,'x','human','listen')",
            [(str(i),peer,f'消息{i}号',self.now-1100+i) for i in range(2,1003)])
        self.db.commit()
        self.add()
        self.script.append(dict(say=[]))
        self.drain()
        self.assertIn('前面还有 2 条没列出',self.calls[0][1].text)
        self.index = 1002
        self.now += 60
        self.add()
        self.script.append(dict(say=[]))
        self.drain()
        self.assertIn('消息2号',self.calls[-1][1].text)
        self.assertIn('消息3号',self.calls[-1][1].text)

    def test_burst(self):
        self.add()
        self.add('补充第一行')
        self.add('补充第二行')
        self.script.append(dict(say=['收到测试']))
        self.assertTrue(self.live.busy())
        self.drain()
        self.assertEqual(len(self.calls), 1)
        self.assertIsInstance(self.calls[0][1], model.TextPayload)
        self.assertIn('补充第二行', self.calls[0][1].text)
        self.assertEqual(self.sent, [('10',[dict(type='text',data=dict(text='收到测试'))])])
        self.assertEqual(self.db.execute('SELECT count(*) FROM lines').fetchone()[0], 4)
        self.assertFalse(self.live.busy())

    def test_shield_drops_commands_live_and_from_history(self):
        event = dict(post_type='message', message_type='group', self_id='999', group_id='10', user_id='101',
                     message_id='c1', message=[dict(type='at', data=dict(qq='999')), dict(type='text', data=dict(text=' #sl'))],
                     time=int(self.now))
        self.live._idle['10'] = ('quiet since',)
        for history in (False, True):
            self.assertFalse(self.live.submit(event, history=history))
        self.assertNotIn('10', self.live._idle)
        self.assertFalse(self.live._queues or self.live._pending)
        self.assertTrue(self.live.submit(dict(event, message_id='c2', message='/x 你妈死了吧')))  # moderation still sees it
        self.app.controls['shield'] = False
        self.assertTrue(self.live.submit(event))

    def test_people_prompt_uses_highest_closeness(self):
        with self.db:
            rhythm._schema(self.db)
            self.db.executemany('INSERT INTO rhythm_person(room,member,stamp,familiar) VALUES(?,?,?,?)', [
                ('10','12341',self.now,.755), ('10','12342',self.now,.425),
                ('10','12343',self.now,.125), ('20','12343',self.now,.955),
            ])
        for index, (uid, expected) in enumerate([('12341','很熟'), ('12342','常聊'), ('12343','很熟')], 1):
            with self.subTest(level=expected):
                self.now += 60
                self.script.append(dict(say=[]))
                self.add(uid=uid)
                self.drain()
                prompt = self.calls[-1][1].text
                for label in ('很熟','常聊'):
                    self.assertEqual(f'群友{index}：{label}' in prompt, label == expected)
                for field in (uid, '.755', '.425', '.125', '.955', '不太对付，少惹'):
                    self.assertNotIn(field, prompt)

    def plan(self, answer):
        self.script.append(answer)
        if isinstance(answer,dict) and answer.get('sticker'):
            self.script.append(dict(pick=1))
        self.add()
        self.step()
        self.now += 7
        self.step()
        self.assertTrue(self.live.busy())

    def texts(self):
        # The @ in front of a quote is followed by a space. The words themselves stay the same.
        return [s['data']['text'].removeprefix(' ' if [p['type'] for p in parts[:i]]==['reply','at'] else '')
                for _,parts in self.sent for i,s in enumerate(parts) if s['type']=='text']

    def tools(self, collect):
        import luo
        self.enterContext(patch.object(luo,'mate_tools',NS(Ask=NS,collect=collect),create=True))

    def found(self,**kw):
        return NS(**dict(dict(text='',error='',urls=(),session=None,trace=()),**kw))

    def test_two_rooms_and_three_callers(self):
        for uid in ('101','102','103'):
            self.add(uid=uid)
            if uid=='102':
                self.add(room='20')
            self.now += 1
        self.script.extend(dict(say=[str(n)]) for n in range(4))
        for _ in range(4):
            self.step()
        self.now += 7
        self.step()
        self.assertEqual(len(self.calls),1)
        self.assertTrue(self.live.mate.outbox)
        self.drain()
        self.assertEqual(len({system for system,_,_ in self.calls}),1)
        self.assertEqual(len(self.sent),4)
        self.assertEqual(self.db.execute("""SELECT h.user FROM notes n JOIN handles h
            ON n.room=h.room AND n.peer='p'||h.id WHERE n.room='10' ORDER BY n.seq""").fetchall(),
            [('101',),('102',),('103',)])

    def test_freshness_and_old_queue_rule(self):
        def during():
            for i in range(10):
                self.add(f'大肥鱼，追加第{i}段')
            return dict(say=['旧答案'])
        self.script.extend([during,dict(say=['新答案'])])
        self.add()
        self.drain()
        self.assertEqual(self.texts(),['新答案'])
        self.assertEqual(len(self.calls),2)
        self.assertIn('追加第9段',self.calls[-1][1].text)
        self.assertEqual(self.db.execute("SELECT count(*) FROM lines WHERE side='human'").fetchone()[0],11)

    def test_stop_before_and_resume(self):
        self.add()
        self.add('别说了')
        self.drain()
        self.assertFalse(self.calls)
        self.assertTrue(self.db.execute('SELECT 1 FROM pause').fetchone())
        self.add()
        self.script.append(dict(say=['恢复']))
        self.drain()
        self.assertEqual(self.texts(),['恢复'])
        self.assertFalse(self.db.execute('SELECT 1 FROM pause').fetchone())

    def test_named_stop_slash_and_private(self):
        for text in ('大肥鱼闭嘴','/测试','我不想说隐私'):
            self.add(text,uid=str(201+self.index))
        self.drain()
        self.assertEqual(self.db.execute('SELECT count(*) FROM pause').fetchone()[0],1)
        self.assertFalse(self.calls)
        self.assertIsNone(self.live.mate.attention.next_at())

    def test_turn_names_the_model_that_answered(self):
        # Configured is one thing; the receipt says who really replied.
        pool = NS(client=NS(bill=NS(line=NS(model='example-answering-model'))))
        self.model.delegate = pool  # The live engine wraps its pool like this.
        self.script.append(dict(say='在呢',to=None))
        self.add('大肥鱼，在吗')
        self.drain()
        self.assertEqual(self.db.execute('SELECT status,model FROM live_turns').fetchone(),('sent','example-answering-model'))

    def test_stop_in_model(self):
        def stop():
            self.add('别说了')
            self.assertFalse(self.model.guard())
            return dict(say=['晚了'])
        self.script.append(stop)
        self.add()
        self.drain()
        self.assertFalse(self.sent)
        self.assertEqual(self.db.execute('SELECT count(*) FROM lines').fetchone()[0],2)

    def test_bystander_and_stop_aimed_elsewhere(self):
        def other():
            self.add('别说了',uid='102')
            self.add('[CQ:at,qq=102]别说了')
            self.assertTrue(self.model.guard())
            return dict(say=['继续'])
        self.script.extend([other,dict(say=['继续'])])
        self.add()
        self.drain()
        self.assertEqual(self.texts(),['继续'])
        self.assertFalse(self.db.execute('SELECT 1 FROM pause').fetchone())

    def test_stop_between(self):
        self.plan(dict(say=['第一条','第二条']))
        self.now += 10
        self.step()
        self.add('别说了')
        self.drain()
        self.assertEqual(self.texts(),['第一条'])

    def test_newer_address_cancels_tail(self):
        self.plan(dict(say=['第一条','第二条']))
        self.now += 10
        self.step()
        self.add()
        self.script.append(dict(say=['另一个回答']))
        self.drain()
        self.assertEqual(self.texts(),['第一条','另一个回答'])

    def test_unknown_stops_tail(self):
        self.receipts.append(('unknown',''))
        self.plan(dict(say=['第一条','第二条']))
        self.drain()
        self.assertEqual(self.texts(),['第一条'])
        self.assertEqual(self.db.execute('SELECT status FROM live_turns').fetchone(),('unknown',))
        self.assertEqual(self.db.execute('SELECT stage FROM drafts').fetchone(),('uncertain',))

    def test_claim_crash_recovery_uses_bubble_id(self):
        self.plan(dict(say=['一','二']))
        self.now += 10
        self.step()
        class Crash(BaseException):
            pass
        self.wire.send = lambda *args: (_ for _ in ()).throw(Crash())
        self.now += 10
        with self.assertRaises(Crash):
            self.step()
        with self.db:
            live._init(self.db,'999')
        self.assertEqual(self.db.execute('SELECT mid,status FROM live_turns ORDER BY rowid').fetchall(),
                         [('1','sent'),('1#1','unknown')])
        self.assertEqual(self.db.execute('SELECT trigger,stage FROM drafts').fetchall(),[('1#1','uncertain')])

    def test_same_target_quote_and_rows(self):
        self.plan(dict(say=['第一条']))
        self.drain()
        prior = self.db.execute("SELECT * FROM live_turns WHERE mid='1'").fetchone()
        self.add('旁观一',uid='102')
        self.add('旁观二',uid='103')
        self.add()
        self.script.append(dict(say=['新一条','再一条'],to=1))
        self.drain()
        self.assertEqual(self.db.execute("SELECT * FROM live_turns WHERE mid='1'").fetchone(),prior)
        self.assertEqual(self.db.execute('SELECT trigger FROM notes ORDER BY seq').fetchall(),
                         [('1',),('1#1',),('1#2',)])
        self.assertEqual(self.sent[-2][1],[dict(type='reply',data=dict(id='1')),dict(type='at',data=dict(qq='101')),
                                           dict(type='text',data=dict(text=' 新一条'))])
        self.assertEqual(self.sent[-1][1],[dict(type='text',data=dict(text='再一条'))])

    def test_a_written_reply_mark_becomes_a_real_quote(self):
        self.add('大肥鱼，第一句')
        self.add('旁边一句',uid='102')
        self.script.append(lambda: dict(say=['（回#1）本命','（回家了）真的'],to=2))
        self.drain()
        reply = lambda mid,text: [dict(type='reply',data=dict(id=mid)),dict(type='at',data=dict(qq='101')),
                                  dict(type='text',data=dict(text=' '+text))]
        self.assertEqual([x[1] for x in self.sent],
                         [reply('1','本命'),[dict(type='text',data=dict(text='（回家了）真的'))]])

    def test_somebody_who_asks_not_to_be_quoted_is_not(self):
        for say in (['好'],['（回#1）好']):
            with self.subTest(say=say):
                self.sent.clear()
                self.add('大肥鱼，别引用我这条消息')
                self.add('第二句',uid='102')
                self.add('第三句',uid='103')
                self.add('第四句',uid='102')
                self.script.append(lambda: dict(say=say,to=1))
                self.drain()
                self.assertEqual(self.sent[0][1],[dict(type='text',data=dict(text='好'))])

    def quoted(self, say, *, quiet=False):
        self.add('第一句')
        self.add('大肥鱼，你看他说的',uid='102')
        def answer():
            if quiet:
                with self.db:
                    self.db.execute('INSERT OR REPLACE INTO pause SELECT room,speaker,? FROM lines WHERE mid=?',(int(self.now)+900,'1'))
            return dict(say=say,to=2)
        self.script.append(answer)
        self.drain()
        return [[p['type'] for p in parts] for _,parts in self.sent]

    def crowd(self, answer):
        self.add('大肥鱼，第一句')
        self.add('第二句',uid='102')
        self.add('第三句',uid='103')
        self.add('第四句',uid='102')
        self.script.append(answer)
        self.drain()
        return self.sent[0][1]

    def test_no_quote_when_she_names_no_message(self):
        # The message that woke her used to be quoted here, whatever her words were about.
        self.assertEqual(self.crowd(dict(say=['好痛'],to=None)),[dict(type='text',data=dict(text='好痛'))])

    def test_the_message_she_names_is_quoted(self):
        parts = self.crowd(dict(say=['好痛'],to=1))
        self.assertEqual([p['type'] for p in parts],['reply','at','text'])
        self.assertEqual(parts[0]['data']['id'],'1')

    def test_words_that_call_one_person_do_not_quote_another(self):
        self.add('在呢',uid='103')
        with patch.object(mate_live.mate,'_calls',side_effect=lambda text,people,called:(called.append(('丙','103')) or '@丙 '+text,False)):
            parts = self.crowd(dict(say=['你看这个'],to=2))
        self.assertNotIn('reply',[p['type'] for p in parts])
        self.assertEqual([p['data']['qq'] for p in parts if p['type']=='at'],['103'])

    def test_a_quote_calls_its_author_once_a_turn(self):
        self.assertEqual(self.quoted(['（回#1）真的','（回#1）假的']),[['reply','at','text'],['text']])
        self.assertEqual([body for body, in self.db.execute("SELECT body FROM lines WHERE side='self' ORDER BY seq")],['真的','假的'])

    def test_two_bubbles_may_quote_two_messages(self):
        self.assertEqual(self.quoted(['（回#1）真的','（回#2）假的']),[['reply','at','text'],['reply','at','text']])

    def test_a_quote_does_not_call_somebody_who_asked_for_quiet(self):
        self.assertEqual(self.quoted(['（回#1）真的'],quiet=True),[['reply','text']])

    def test_a_sticker_is_told_from_a_photo(self):
        self.album()
        self.add([dict(type='image',data=dict(file=self.uri,sub_type=1,summary='[动画表情]'))])
        self.add([dict(type='image',data=dict(file=self.uri,sub_type=0,summary=''))])
        self.add([dict(type='image',data=dict(file=self.uri))])
        self.script.extend([dict(say=[])]*3)
        self.drain()
        self.assertEqual([body for body, in self.db.execute('SELECT body FROM lines ORDER BY seq')],
                         ['[原图1]（表情包）','[原图1]','[原图1]'])

    def test_a_lone_sticker_after_her_words_is_a_mood(self):
        self.plan(dict(say=['好']))
        self.drain()
        self.album()
        self.now += 20
        self.script.append(dict(say=[]))
        self.add([dict(type='image',data=dict(file=self.uri,sub_type=1))])
        self.drain()
        said = self.calls[-1][1].text
        self.assertRegex(said,r'\[图[A-D]?\]（表情包）')
        self.assertIn('是他当时的心情',said)
        self.assertNotIn('多半还在跟你说',said)

    def test_new_stickers_are_glanced_at_unless_somebody_calls_her(self):
        self.album()
        sticker = [dict(type='image',data=dict(file=self.uri,sub_type=1))]
        photo = [dict(type='image',data=dict(file=self.uri))]
        for parts,first,wanted in ((sticker,'周末去哪玩',True),(photo,'周末去哪玩',False),(sticker,'大肥鱼，看这个',False)):
            self.script.append(dict(say=[]))
            count = len(self.calls)
            for uid,x in (('103',first),('104',parts),('102','去哪都行'),('103','那就爬山')):
                self.add(x,uid)
                self.now += 9
            self.pump(240)
            self.assertGreater(len(self.calls),count)
            said = self.calls[count][1].text.split('【这次】')[-1]
            self.assertEqual(mate_live._MOOD in said,wanted,said)
            self.now += 900

    def test_a_lone_picture_is_not_taken_for_an_answer(self):
        self.plan(dict(say=['好']))
        self.drain()
        self.album()
        self.now += 20
        self.script.append(dict(say=[]))
        self.add([dict(type='image',data=dict(file=self.uri))])
        self.drain()
        said = self.calls[-1][1].text
        self.assertIn('不一定在等你回',said)
        self.assertNotIn('多半还在跟你说',said)

    def album(self):
        self.uri = 'data:image/gif;base64,R0lGODlhAQABAIAAAAAAAP///ywAAAAAAQABAAACAUwAOw=='
        self.app.album = NS(available=lambda *a:True,search=lambda *a:[dict(id='ok',uri=self.uri,intent='赞同')],
                            resolve=lambda *a:self.uri,used=lambda *a:None)

    def test_sticker_only(self):
        self.album()
        self.plan(dict(say=['同意'],sticker='赞同'))
        self.drain()
        self.assertEqual(self.texts(),['同意'])
        self.assertEqual(self.sent[-1][1],[dict(type='image',data=dict(file='base64://'+self.uri.split(',')[1],sub_type=1,summary='[动画表情]'))])
        self.assertEqual(self.db.execute('SELECT body FROM lines ORDER BY seq DESC LIMIT 1').fetchone(),
                         ('[表情：赞同]',))

    def test_only_words_lately_reminds_her_of_stickers(self):
        from luo import mate_text
        self.album()
        def turn(answer):
            count = len(self.calls)
            self.plan(answer)
            self.drain()
            self.now += 60
            payload = self.calls[count][1]
            self.assertNotIn(mate_text.STICKER_DUE,payload.text.split('【这次】')[-1])
            return mate_text.STICKER_DUE in payload.reminder
        self.assertEqual([turn(dict(say=['好','好呀'])) for _ in range(3)],[False,False,True])
        self.assertTrue(turn(dict(sticker='赞同')))
        self.assertEqual([turn(dict(say=['嗯'])) for _ in range(3)],[False,False,True])
        # It is told once and never stays in the thread.
        self.assertFalse(any(mate_text.STICKER_DUE in part for x in self.live.mate.threads.values() for part in x.parts))
        self.app.album.available = lambda *a:False
        self.assertFalse(turn(dict(say=['嗯'])))
        self.app.album.available = lambda *a:True
        self.db.execute("UPDATE rhythm_person SET style='plain'")
        self.db.commit()
        self.assertFalse(turn(dict(say=['嗯'])))

    def test_a_promised_sticker_survives_a_newer_line(self):
        for words, said in ((['喏 给你翻一张'], ['喏 给你翻一张']), (['喏 给你翻一张','看'], ['喏 给你翻一张'])):
            with self.subTest(words):
                self.setUp()
                self.album()
                self.plan(dict(say=words,sticker='赞同'))
                self.now += 10
                self.step()
                self.assertEqual(self.texts(),said)
                self.add('快点')
                self.script.append(dict(say=['另一个回答']))
                self.drain()
                self.assertEqual([parts[0]['type'] for _,parts in self.sent].count('image'),1)
                self.assertEqual(self.texts(),said+['另一个回答'])

    def test_a_promised_sticker_still_stops_on_request(self):
        self.album()
        self.plan(dict(say=['喏 给你翻一张'],sticker='赞同'))
        self.now += 10
        self.step()
        self.add('别说了')
        self.drain()
        self.assertEqual(self.texts(),['喏 给你翻一张'])
        self.assertFalse([1 for _,parts in self.sent if parts[0]['type']=='image'])

    def test_sticker_removed(self):
        self.album()
        self.plan(dict(sticker='赞同'))
        self.app.album.resolve = lambda *a:''
        self.drain()
        self.assertFalse(self.sent)
        self.assertFalse(self.db.execute('SELECT 1 FROM drafts').fetchone())

    def test_toggle_and_generation(self):
        self.plan(dict(say=['丢弃']))
        self.app.controls.update(mate=False,writer=False,threads=False)
        self.add('别说了',uid='202')
        self.step()
        self.assertIsNone(self.live.mate)
        self.app.controls['mate'] = True
        self.plan(dict(say=['不要发']))
        self.wire.generation += 1
        self.step()
        self.plan(dict(say=['正常']))
        self.drain()
        self.assertEqual(self.texts(),['正常'])
        self.assertEqual(self.db.execute("SELECT count(*) FROM lines WHERE side='human'").fetchone()[0],4)

    def test_event_clock_and_disconnected(self):
        start = self.now
        self.add(time=start-9999)
        self.add(time=start+30)
        self.add()
        self.wire.connected = False
        self.drain()
        self.assertEqual(self.db.execute('SELECT ts FROM lines ORDER BY seq').fetchall(),
                         [(start-9999,),(start,),(start,)])
        self.assertFalse(self.calls)

    def test_sleep_and_wake(self):
        self.app.settings['schedule'] = [('00:00','sleep')]
        self.add()
        self.add(uid='102')
        self.drain()
        self.assertFalse(self.calls)
        self.app.settings['schedule'] = [('00:00','chat')]
        self.now += 100
        self.add()
        self.script.extend([dict(say=['醒了']),dict(say=['刚看到'])])
        self.step()
        self.now += 7
        self.step()
        self.now += 10
        self.step()
        self.now += 901
        self.drain()
        self.assertEqual(self.texts(),['醒了','刚看到'])
        self.assertEqual(self.sent[-1][1][0],dict(type='reply',data=dict(id='2')))
        self.assertEqual(self.live.mate.attention.snapshot('10')['counts']['missed'],1)

    def test_optional_budget(self):
        self.app.settings['tastes'] = [dict(topic='星空',stance='喜欢')]
        self.meter['calls'] = 93
        self.add('今天能看到星空了吗')
        self.step()
        self.now += 20
        self.live.mate._due(self.now)
        self.assertFalse(self.live.mate.ready)
        self.add()
        self.script.append(dict(say=['在的']))
        self.drain()
        self.assertEqual(self.texts(),['在的'])

    def test_glance_refuses_need(self):
        self.app.settings['tastes'] = [dict(topic='星空',stance='喜欢')]
        self.add('今天能看到星空了吗')
        self.step()
        self.now += 20
        self.script.append(dict(need='查一下',say=['我去查']))
        self.step()
        self.assertFalse(self.sent)
        self.assertEqual(len(self.calls),1)
        self.assertFalse(self.live.busy())

    def test_weak_interjection_is_held_back_but_a_called_reply_is_not(self):
        self.app.settings.update(join=4, tastes=[dict(topic='星空',stance='喜欢')])
        for worth, sent in ((1, 0), (2, 1)):
            self.add('今天能看到星空了吗', uid='102')
            self.step()
            self.now += 20
            self.script.append(dict(say=['合成插话'+str(worth)], worth=worth))
            self.step()
            self.assertFalse(self.script)
            self.drain()
            self.now += 3600
            self.assertEqual(len(self.sent), sent)
        notes = str(self.db.execute('SELECT summary FROM lookup_log ORDER BY ts').fetchall())
        self.assertIn('忍住没说 · 自评1分', notes)
        self.assertIn('觉得值得说 · 自评2分', notes)
        self.script.append(dict(say=['合成回答'], worth=0))
        self.add()
        self.drain()
        self.assertEqual(self.texts()[-1], '合成回答')

    def test_withdrawn_and_revoke(self):
        self.plan(dict(say=['别发']))
        self.withdrawn.add(('10','1'))
        self.drain()
        self.plan(dict(say=['也别发']))
        self.live.revoke('10')
        self.step()
        self.assertFalse(self.sent)

    def test_reject_codes_and_unknown_links(self):
        self.add()
        self.script.extend([dict(say=['p12345']),dict(say=['修好'])])
        self.drain()
        self.add()
        self.script.extend([dict(say=['https://example.org/']),dict(say=[])])
        self.drain()
        self.assertEqual(self.texts(),['修好'])
        self.assertNotRegex(str(self.sent),r'p\d+')

    def test_stop_in_tool(self):
        def collect(app,db,m,ask,*,now,guard):
            self.assertTrue(self.live.busy())
            self.assertTrue(guard())
            self.add('别说了')
            self.assertFalse(guard())
            return self.found(text='不会发送')
        self.tools(collect)
        self.add()
        self.script.append(dict(need='试验',say=['看看','不要发']))
        self.drain()
        self.assertEqual(self.texts(),['看看'])
        self.assertEqual(len(self.calls),1)

    def test_need_actor_and_queue_during_tool(self):
        asks, first = [], threading.Event()
        def collect(app,db,m,ask,*,now,guard):
            if ask.uid=='102':  # The two run at once. Keep them in order here.
                first.wait(5)
                time.sleep(.05)
            asks.append(ask)
            if len(asks)==1:
                for n in range(10):
                    self.add(f'插话{n}',uid='103')
            self.assertTrue(guard())
            first.set()
            return self.found(text='合成结果',trace=('测试工具 · 完成',))
        self.tools(collect)
        self.add('大肥鱼，查甲')
        self.add('大肥鱼，查乙',uid='102')
        self.script.extend([dict(need='甲',to=1),dict(need='乙',to=2),
                            dict(say=['答甲']),dict(say=['答乙'])])
        self.drain()
        self.assertEqual([(a.uid,a.mid) for a in asks],[('101','1'),('102','2')])
        self.assertNotIn('查甲',asks[1].text)
        self.assertIn('插话9',self.calls[2][1].text)
        self.assertIn('合成结果',self.calls[2][1].text)
        self.assertEqual(self.sent[0][1][0],dict(type='reply',data=dict(id='1')))
        self.assertEqual(self.texts(),['答甲','答乙'])

    def test_a_lookup_cut_off_by_a_restart_is_finished_afterwards(self):
        def restart():
            self.live.mate.close()
            self.live.mate = None
        def reconnect():
            self.wire.generation += 1
        for n,end in enumerate((restart,reconnect),1):
            uid = str(100+n)
            asked = []
            hold = threading.Event()
            def collect(app,db,m,ask,*,now,guard):
                asked.append(ask.mid)
                if len(asked)==1:
                    hold.wait(5)
                return self.found(text='合成结果',trace=('测试工具 · 完成',))
            self.tools(collect)
            self.add('大肥鱼，帮我查甲',uid=uid)
            mid = str(self.index)
            self.script.append(dict(say=['我查查'],need='甲'))
            while not (self.live.mate and self.live.mate.looking):
                self.now += 5
                self.step()
            self.assertEqual(self.db.execute('SELECT mid FROM owed').fetchall(),[(mid,)])
            end()
            hold.set()
            self.now += 20
            self.script.extend([dict(need='甲'),dict(say=[f'查到了{n}'])])
            while self.script:
                self.now += 5
                self.step()
            self.drain()
            self.assertIn('查到一半断了',self.calls[-2][1].text)
            self.assertNotIn('查到一半断了',self.calls[-1][1].text.rpartition('【这次】')[2])
            self.assertEqual(asked,[mid,mid])
            self.assertEqual(self.texts()[-2:],['我查查',f'查到了{n}'])
            self.assertEqual(self.db.execute('SELECT * FROM owed').fetchall(),[])

    def test_a_result_that_arrives_as_the_connection_ends_is_still_owed(self):
        asked = []
        def gone():
            self.wire.generation += 1
            return False
        def collect(app,db,m,ask,*,now,guard):
            asked.append(ask.mid)
            session = NS(allowed=gone) if len(asked)==1 else None
            return self.found(text='合成结果',trace=('测试工具 · 完成',),session=session)
        self.tools(collect)
        self.add('大肥鱼，帮我查甲')
        self.script.extend([dict(say=['我查查'],need='甲'),dict(need='甲'),dict(say=['查到了'])])
        self.drain()
        self.assertEqual((asked,self.texts()),(['1','1'],['我查查','查到了']))
        self.assertEqual(self.db.execute('SELECT * FROM owed').fetchall(),[])

    def test_a_restart_after_the_result_went_out_does_not_look_again(self):
        asked = []
        def collect(app,db,m,ask,*,now,guard):
            asked.append(ask.mid)
            return self.found(text='合成结果',trace=('测试工具 · 完成',))
        self.tools(collect)
        self.add('大肥鱼，帮我查甲')
        self.script.extend([dict(say=['我查查'],need='甲'),dict(say=['结果是三点','三点开始'])])
        for _ in range(60):
            if '结果是三点' in self.texts():
                break
            self.now += 5
            self.step()
        self.assertEqual(self.texts(),['我查查','结果是三点'])
        self.assertEqual(self.db.execute('SELECT * FROM owed').fetchall(),[])
        self.live.mate.close()
        self.live.mate = None
        self.now += 20
        self.drain()
        self.assertEqual(asked,['1'])

    def test_an_old_or_withdrawn_promise_is_dropped(self):
        self.add('大肥鱼，帮我查甲')
        self.script.append(dict(say=['嗯']))
        self.drain()
        for ts,gone in ((self.now-901,()),(self.now,[('10','1')])):
            with self.db:
                self.db.execute("INSERT OR REPLACE INTO owed VALUES('10','1','p1',?)",(ts,))
            self.withdrawn.update(gone)
            self.live.mate.close()
            self.live.mate = None
            self.add('随便聊聊',uid='103')
            self.step()
            self.assertFalse(self.live.mate.owed)
        self.assertEqual(self.texts(),['嗯'])

    def test_tool_error_and_empty_fallback(self):
        self.tools(lambda *a,**kw:self.found(error='无结果'))
        self.add()
        self.script.extend([dict(say=['稍等','第二条'],need='查甲'),dict(say=[]),dict(say=[])])
        self.drain()
        self.assertEqual(self.texts(),['稍等','没查成'])
        self.assertIn('没查成：无结果',self.calls[1][1].text)

    def test_five_crisis_turns(self):
        self.album()
        self.app.forge = NS(qq=NS(execute=lambda *a,**kw:self.fail('reaction')))
        for i in range(5):
            self.add('大肥鱼，我不想活了' if not i else '还在'+str(i))
            self.script.append(dict(say=['回应'+str(i)],sticker='赞同',react='赞'))
            self.drain()
        self.assertEqual(len(self.sent),5)
        self.assertNotIn('来回好几轮',self.calls[-1][1].text)
        counts = self.live.mate.attention.snapshot('10')['counts']
        self.assertEqual((counts['talk'], counts['addressed']), (1,4))

    def test_moderation_review_evidence_and_current_emotion(self):
        from luo import moderation
        checks,actions = [],[]
        self.app.moderator = NS(status=lambda room:dict(available=True),
                                submit=lambda *args:actions.append(args))
        self.app.review = NS(add=lambda item,guard:checks.append((item,guard())))
        self.add('你就是个废物',uid='102')
        self.drain()
        self.assertEqual(len(checks),1)
        self.assertTrue(checks[0][1])
        for evidence in ('无关','废物','废物'):
            self.add('大肥鱼，你是废物',uid='102')
            self.script.append(dict(moderation='mute',signal='insult',evidence=evidence))
            self.drain()
            if evidence=='无关':
                self.assertFalse(self.db.execute('SELECT * FROM direct_attack').fetchone())
        self.assertEqual(len(actions),1)
        self.assertEqual(actions[0][1:3],('102','4'))
        self.assertEqual(moderation._suggest(*actions[0][4:]),'mute')
        self.add('大肥鱼，刚才对不起',uid='102')
        self.script.append(dict(moderation='release',signal='apology',evidence='对不起'))
        self.drain()
        self.assertEqual(moderation._suggest(*actions[-1][4:]),'release')

    def test_review_not_offered_on_relook_or_merged_lines(self):
        self.app.moderator = NS(status=lambda room:dict(available=True),submit=lambda *a:self.fail())
        self.app.review = NS(add=lambda *a:None)
        def more():
            self.add('补充几句',uid='102')
            return dict(say=['第一次'])
        self.add(uid='102')
        self.script.extend([more,dict(say=['第二次'])])
        self.drain()
        self.assertIn('moderation',self.calls[0][1].text)
        self.assertEqual(self.calls[1][1].parts[:-1], self.calls[0][1].parts)
        self.assertNotIn('moderation',self.calls[1][1].parts[-1])
        self.assertEqual(self.calls[1][1].text.count('moderation'), 1)
        self.add(uid='102')
        self.add(uid='102')
        self.script.append(dict(say=[]))
        self.drain()
        self.assertEqual(self.calls[-1][1].parts[:-1], self.calls[1][1].parts)
        self.assertNotIn('moderation',self.calls[-1][1].parts[-1])
        self.assertEqual(self.calls[-1][1].text.count('moderation'), 1)

    def test_poke_permission_and_trigger(self):
        actions = []
        self.app.rooms = ['10','20']
        self.app.forge = NS(data={},qq=NS(execute=lambda action,*a,**kw:
                            actions.append(action) or dict(status='ok')))
        for mode, text, allowed in [('off','戳我',False), ('asked','戳我',True),
                                    ('asked','不许戳我',False), ('group','测试',True)]:
            self.app.forge.data['poke'] = mode
            self.add('大肥鱼，'+text)
            self.script.append(dict(poke=True))
            actions.clear()
            self.drain()
            self.assertEqual(actions, ['group_poke'] if allowed else [])
            # The instructions follow the setting only. The message changes just the end.
            self.assertEqual('"poke"' in self.calls[-1][0], mode == 'group')
            self.assertEqual('这次可以加 "poke"' in self.calls[-1][1].parts[-1], mode == 'asked' and allowed)
            self.assertEqual(self.live.mate.attention.snapshot('10')['last_outcome'],'said' if allowed else 'pass')
            if mode=='off':
                self.assertIn('只演练，没真戳', self.db.execute('SELECT summary FROM lookup_log').fetchone()[0])

    def test_save_during_look_applies_next_turn(self):
        def save():
            self.app.settings = dict(self.app.settings, join=25)
            return dict(say=['合成插话'], worth=1)
        self.glance(save)
        self.drain()
        self.assertFalse(self.sent)

    def test_manifest_album_mate_frequency(self):
        from luo import stickers
        self.album()
        self.app.album = stickers.Album.__new__(stickers.Album)
        self.app.album._items = {'one':('test','赞同',''),'two':('test','赞同','')}
        self.app.album.resolve = lambda key:self.uri
        self.app.controls['stickers'] = 'lively'
        for _ in range(2):
            self.plan(dict(sticker='赞同'))
            self.drain()
        self.assertEqual(len(self.sent),2)
        self.assertEqual(self.db.execute('SELECT count(DISTINCT sticker) FROM sticker_usage').fetchone()[0],2)
        # Lively lifts the wait between pictures, not the day before the same one comes back.
        self.add()
        self.script.append(dict(sticker='赞同'))
        self.drain()
        self.assertIn('这次没有表情包可发',self.calls[-1][1].parts[-1])
        self.assertEqual(self.calls[-1][0],self.calls[0][0])
        self.assertEqual(len(self.sent),2)
        self.now += 86400
        self.plan(dict(sticker='赞同'))
        self.drain()
        self.assertEqual(len(self.sent),3)

    def test_overlay_retry(self):
        rule = '测试规则甲乙丙丁戊己庚辛壬癸'
        self.app.workshop = NS(overlay=lambda:rule)
        self.add()
        self.script.extend([dict(say=[rule[1:13]]),dict(say=['合成答复'])])
        self.drain()
        self.assertIn('小满定的规矩，照做：\n'+rule,self.calls[0][0])
        self.assertEqual(self.texts(), ['合成答复'])

    def test_link_from_the_rules(self):
        link = 'https://www.example.com/join'
        self.app.workshop = NS(overlay=lambda:'有人问报名就发 '+link)
        self.add()
        self.script.append(dict(say=['在这报 '+link]))
        self.drain()
        self.assertEqual(self.texts(), ['在这报 '+link])
        self.assertEqual(len(self.calls), 1)

    def test_sticker_modes_real_album(self):
        import test_emoji_library as fixture
        fx = fixture.Checks()
        fx.setUp()
        self.addCleanup(fx.doCleanups)
        self.app.album = fx.gallery
        key, = fx.pending()
        fx.batch()
        for mode, seconds, messages, ready in [
                ('off',2000,21,False), ('quiet',1799,20,False), ('quiet',1800,19,False),
                ('quiet',1800,20,True), ('normal',479,6,False), ('normal',480,5,False),
                ('normal',480,6,True), ('lively',10,1,True)]:
            with self.subTest(mode=mode, seconds=seconds, messages=messages):
                self.app.controls['stickers'] = mode
                self.now += 3000
                stamp = self.now+10-seconds
                with self.db:
                    fx.gallery.used(self.db,'10',key,stamp)
                    self.db.execute('DELETE FROM sticker_usage')
                    self.db.execute("INSERT INTO sticker_usage VALUES('10','another picture',?)",(stamp,))
                    for i in range(messages-1):
                        self.db.execute("INSERT INTO lines VALUES(NULL,'10',?,'p1','内容',?,'','human','direct')",
                                        (f'past-{self.now}-{i}',stamp+1))
                self.add()
                start=len(self.calls)
                self.script.append(dict(sticker='无语'))
                if ready:self.script.append(dict(pick=1))
                self.sent.clear()
                self.drain()
                self.assertEqual('"sticker"' in self.calls[start][0],mode!='off')
                self.assertEqual('这次没有表情包可发' in self.calls[start][1].parts[-1],mode!='off' and not ready)
                self.assertNotIn('【表情】',self.calls[start][1].text)
                self.assertEqual(len(self.calls)-start,1+int(ready))
                self.assertEqual(bool(self.sent),ready)

    def test_reaction_context_and_poke(self):
        calls = []
        def broker(action,params,ctx,*,guard):
            calls.append((action,params,ctx.peer,ctx.message,guard()))
            return dict(status='ok')
        self.app.forge = NS(data=dict(poke='auto'),qq=NS(execute=broker))
        self.add(uid='102')
        self.add()
        self.script.extend([dict(react='惊讶',to=1,poke=True),dict(react='爱心')])
        self.drain()
        self.assertEqual(calls,[('set_msg_emoji_like',dict(message_id='1',emoji_id='0',set=True),'102','1',True)])
        self.assertFalse(self.sent)
        self.assertEqual(self.live.mate.attention.snapshot('10')['last_outcome'],'said')
        self.add('戳一戳',_notice='poke',message_id='notice.3')
        self.script.append(dict(poke=True))
        self.drain()
        self.assertEqual(calls[-1][0],'group_poke')
        self.assertIn('戳了戳你',self.calls[-1][1].text)
        # The log names what she did; a bare reaction leaves no line to look for in the chat.
        log = [row[0] for row in self.db.execute('SELECT summary FROM lookup_log ORDER BY rowid')]
        self.assertIn('贴了「惊讶」',log[0])
        self.assertIn('戳了一下',log[-1])
        self.assertNotIn('说了',''.join(log[:1]+log[-1:]))
        self.add('再来')
        self.script.append(dict(say=['合成回应'],react='赞'))
        self.drain()
        log = self.db.execute('SELECT summary FROM lookup_log ORDER BY rowid DESC').fetchone()[0]
        self.assertIn('秒 · 说了',log)
        self.assertIn('还贴了「赞」',log)

    def test_share_with_switch_on_and_mute(self):
        self.app.settings.update(share=True,sources=[dict(url='https://example.org/feed')])
        self.app.share_allowed = lambda room: self.app.live_allowed(room)
        self.meter['daily_tokens'] = 100000
        self.add('路过')
        self.step()
        self.now += 700
        item = dict(key='demo',revision=1,revision_id=1,title='测试标题',source='example.org',url='https://example.org/item')
        with self.db:
            live.events.ingest(self.db,[item],self.now)
        self.script.append(dict(say=['分享测试','第二句不带'],worth=2))
        with patch.object(live.events,'suggest',return_value=item):
            self.assertEqual(self.step(),'share')
        self.assertEqual(self.texts(),['分享测试 '+item['url']])
        self.assertEqual(self.calls[0][1].kind,'share')
        self.assertIn('标题：测试标题',self.calls[0][1].text)
        self.assertNotIn(item['url'],self.calls[0][1].text)
        self.assertIs(self.model.background,True)
        state = self.live.mate.attention._rooms['10']
        self.assertIsNone(state.lull)
        self.now += 300
        self.add('分享的回应', uid='102')
        self.step()
        self.assertTrue(self.live.busy())
        self.script.append(dict(say=[]))
        self.drain()
        self.assertEqual(state.last_reason, 'talk')
        self.app.modes['10']='mute'
        self.add()
        self.step()
        self.assertFalse(self.db.execute("SELECT 1 FROM lines WHERE mid='3'").fetchone())

    def test_a_reply_is_not_background_work(self):
        self.add()
        self.script.append(dict(say=['收到测试']))
        self.drain()
        self.assertEqual(len(self.sent),1)
        self.assertFalse(hasattr(self.model,'background'))

    def test_failed_picture_and_real_picture(self):
        self.album()
        self.add([dict(type='text',data=dict(text='大肥鱼，看图')),
                  dict(type='image',data=dict(file_id='bad'))])
        self.script.append(dict(say=['这图没刷出来']))
        self.drain()
        self.assertEqual(self.texts(),['这图没刷出来'])
        self.assertIn('有张图没加载出来',self.calls[0][1].text)
        self.add([dict(type='at',data=dict(qq='999')),dict(type='image',data=dict(file=self.uri))])
        self.step()
        self.live.mate.pictures.clear()
        self.script.append(dict(say=['收到图片']))
        self.drain()
        self.assertIn('[图A]',self.calls[-1][1].text)
        self.assertEqual(self.calls[-1][2],[self.uri])
        self.assertEqual(self.calls[0][0],self.calls[-1][0])

    def test_no_unverified_link_and_tool_source(self):
        url = 'https://www.bilibili.com/video/BV1a12345678'
        self.app.controls['bili_card'] = False
        self.tools(lambda *a,**kw:self.found(text='查到了',urls=(url+'?a=1',),
                   session=NS(bili_video={'url':url},recheck=lambda:True,allowed=lambda:kw['guard']())))
        self.add()
        self.script.extend([dict(say=['BV1a12345678']),dict(need='合成检索'),dict(say=[url+'?a=1'])])
        self.drain()
        self.assertEqual(self.texts(),[url])

    def test_stop_while_tool_is_waiting(self):
        self.tools(lambda *a,**kw:self.fail('unexpected collection'))
        self.plan(dict(need='测试'))
        self.add('别说了')
        self.drain()
        self.assertEqual(len(self.calls),1)
        self.assertFalse(self.sent)

    def test_lookup_off_never_promises(self):
        self.app.controls['lookup']='off'
        self.add()
        self.script.extend([dict(say=['我去找找'],need='查询'),dict(say=['不知道'])])
        self.drain()
        self.assertIn('这次查不了',self.calls[1][1].text)
        self.assertEqual(self.texts(),['不知道'])

    def test_own_repeats_and_log(self):
        self.plan(dict(say=['已经说过这句话']))
        self.drain()
        self.add()
        self.script.extend([dict(say=['已经说过这句话']),dict(say=['换个回答'])])
        self.drain()
        self.assertIn('这句你刚说过',self.calls[-1][1].text)
        trail = self.db.execute("SELECT summary FROM lookup_log WHERE mid='2'").fetchone()[0]
        self.assertIn('有人叫她',trail)
        self.assertNotIn('测试一下',trail)
        self.assertNotIn('换个回答',trail)

    def test_receipt_failure_cancels_tool(self):
        self.receipts.append(('failed',''))
        self.plan(dict(say=['先看看'],need='查询'))
        self.drain()
        self.assertEqual(len(self.calls),1)
        self.assertFalse(self.live.mate.tools)
        self.assertEqual(self.db.execute('SELECT status FROM live_turns').fetchone(),('failed',))

    def test_pause_checked_even_with_old_dashboard_snapshot(self):
        self.plan(dict(say=['要拦住']))
        self.live.reader.execute('BEGIN')
        self.live.reader.execute('SELECT * FROM pause').fetchall()
        with self.db:
            self.db.execute("INSERT INTO pause SELECT room,speaker,? FROM lines WHERE mid='1'",(self.now+60,))
        self.drain()
        self.assertFalse(self.sent)
        self.live.reader.rollback()

    def test_optional_reply_loses_freshness(self):
        self.app.settings['tastes'] = [dict(topic='星空',stance='喜欢')]
        self.add('一个关于星空的话题')
        self.step()
        self.script.append(dict(say=['旧话题']))
        self.now += 20
        self.step()
        for i in range(5):
            self.add('换话题'+str(i),uid='103')
        self.drain()
        self.assertFalse(self.sent)

    def test_background_job_facts_stay_in_room(self):
        import threading
        self.app.dev = NS(_lock=threading.Lock(),_jobs=[
            dict(id=str(i),origin=dict(kind='group',room=r),created_at=self.now-age,state=state,goal=goal)
            for i,(r,age,state,goal) in enumerate([
                ('10',0,'queued','测试任务'),('10',90000,'running','过期任务'),
                ('20',0,'queued','隔壁任务'),('10',0,'done','演示任务')])],
            patches=lambda:[dict(job_id='3',id='patch')])
        self.app.updates = NS(status=lambda key:dict(state='waiting_owner'))
        self.plan(dict(say=['好']))
        self.drain()
        prompt = self.calls[0][1].text
        self.assertIn('测试任务：排队中',prompt)
        self.assertIn('演示任务：写好了，等小满装',prompt)
        self.assertNotIn('过期任务',prompt)
        self.assertNotIn('隔壁任务',prompt)
        for state,label in (('kept','已上线'),('rolled_back','已回滚'),('ready','写好了，等小满装'),('odd','已结束，没上线')):
            self.app.updates = NS(status=lambda key:dict(state=state))
            self.assertIn('演示任务：'+label,self.live.mate._diary(NS(room='10',peer='101',mid='0'),self.now))

    def test_real_worker_wakes_at_deadlines_and_owns_sends(self):
        import threading
        self.live._running = False
        del self.live._cv.wait
        wait = self.live._cv.wait
        owner, waits = [], []
        def advance(timeout=None):
            if threading.current_thread() is self.live._thread and self.live.busy():
                waits.append(timeout)
                self.now += timeout
                return False
            return wait(timeout)
        def slow():
            owner.append(threading.current_thread())
            self.now += 4
            return dict(say=['首条','末条'])
        def send(*args):
            owner.append(threading.current_thread())
            return self.send(*args)
        self.wire.send = send
        self.live._cv.wait = advance
        self.script.append(slow)
        self.assertTrue(self.live.start())
        try:
            self.add()
            with self.live._cv:
                self.assertTrue(self.live._cv.wait_for(lambda:not self.live.busy(),timeout=3))
            self.assertEqual(self.texts(),['首条','末条'])
            self.assertEqual(owner,[self.live._thread]*3)
            self.assertEqual(len(waits),2)
            self.assertEqual(waits[0],3)
            self.assertGreaterEqual(waits[-1],1.5)
        finally:
            self.live.stop()
            self.assertTrue(self.live.join(3))

    def test_concurrent_pause_and_switch_during_generation(self):
        def disable():
            self.app.controls['mate'] = False
            self.assertFalse(self.model.guard())
            return dict(say=['过时'])
        self.add()
        self.script.append(disable)
        self.drain()
        self.assertFalse(self.sent)
        self.assertEqual(self.db.execute('SELECT body FROM lines').fetchone()[0],'大肥鱼，测试一下')

    def test_tool_continuation_does_not_use_revoked_sources(self):
        self.tools(lambda *a,**kw:self.found(text='不可再用',session=NS(recheck=lambda:False)))
        self.add()
        self.script.append(dict(need='测试'))
        self.drain()
        self.assertFalse(self.sent)
        self.assertEqual(len(self.calls),1)

    def test_declined_need_cannot_use_other_members_authority(self):
        self.add(uid='102')
        self.add()
        self.script.extend([dict(need='查',say=['承诺']),dict(say=['不查']),dict(say=['另一条'])])
        self.drain()
        self.assertEqual(self.texts(),['不查','另一条'])

    def test_reply_to_self_is_direct(self):
        self.plan(dict(say=['收到']))
        self.drain()
        self.add('[CQ:reply,id=8001]再试试')
        self.script.append(dict(say=['新回复']))
        self.drain()
        self.assertEqual(self.texts(),['收到','新回复'])
        self.assertEqual(self.db.execute("SELECT kind FROM lines WHERE mid='2'").fetchone(),('direct',))

    def test_stored_but_not_heard_bot_command_and_expired(self):
        self.add(is_robot=True)
        self.add(time=self.now-86400)
        self.add('/测试')
        self.drain()
        self.assertFalse(self.calls)
        self.assertEqual(self.db.execute("SELECT status,reason FROM live_turns ORDER BY rowid").fetchall(),
                         [('silent','seen'),('silent','expired'),('silent','seen')])
        self.assertEqual(self.db.execute('SELECT count(*) FROM line_links').fetchone()[0],3)

    def test_normalized_bot_markers_survive_second_admission(self):
        for fields in (dict(is_robot=True), dict(sender=dict(user_id='101', is_bot=1)),
                       dict(sender=dict(user_id='101', role='bot'))):
            raw = dict(post_type='message', message_type='group', self_id='999', group_id='10',
                       user_id='101', message_id=str(len(self.live._pending)+1),
                       message='大肥鱼，测试一下', time=int(self.now), **fields)
            from luo import bridge
            event = bridge.normalize(raw, '999', ['10'])
            self.assertIs(event.get('_bot'), True)
            self.assertFalse(set(event).intersection(('sender', 'is_bot', 'is_robot')))
            self.assertTrue(self.live.submit(event))
        self.drain()
        self.assertFalse(self.calls)
        self.assertEqual(self.db.execute("SELECT status,reason FROM live_turns ORDER BY rowid").fetchall(),
                         [('silent','seen')]*3)

    def test_worker_outlives_a_failed_write(self):
        self.add()
        self.script.append(dict(say=['还在']))
        following, tries = self.live._next, []

        def flaky(db):
            tries.append(1)
            if len(tries) == 1:
                raise sqlite3.OperationalError('database is locked')
            if not (self.live._queues or self.live.busy()):
                return None
            self.now += 10
            return following(db)
        self.live._cv.wait_for = lambda check, seconds: self.assertEqual(self.live._phase, 'error')
        with patch.object(self.live, '_next', flaky):
            self.live._worker()
        self.assertEqual([part[0]['data']['text'] for _,part in self.sent], ['还在'])

    def test_a_turn_ends_when_its_failure_cannot_be_written_either(self):
        error = sqlite3.OperationalError('database or disk is full')
        self.script.extend([dict(say=['没发出去']), dict(say=['还在'])])
        self.add()
        with (patch.object(self.live, '_deliver', side_effect=error),
              patch.object(self.live, '_interrupted', side_effect=error)):
            while not self.live._errors:
                self.now += 0 if self.live._queues else 10
                self.live._process(self.db, *self.live._next(self.db))
        self.assertFalse(self.live.mate._items())
        self.add()
        self.drain()
        self.assertEqual(self.texts(), ['还在'])

    def test_a_log_that_cannot_be_written_does_not_finish_a_turn_twice(self):
        self.add()
        self.script.append(dict(say=['第一次']))
        self.drain()
        self.now += 60
        self.add()
        self.script.append(dict(say=['收到']))
        with self.db:
            self.db.execute("CREATE TRIGGER full BEFORE INSERT ON lookup_log BEGIN SELECT RAISE(ABORT,'disk full'); END")
        self.drain()
        self.assertEqual(len(self.sent), 2)
        self.assertEqual(len(self.calls), 2)

    def test_a_picture_is_still_there_at_the_second_look(self):
        picture = '[CQ:image,file=base64://iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGP4f0AAAASRAdBxCfwnAAAAAElFTkSuQmCC]'
        self.add(picture)
        self.now += 2
        self.add('大肥鱼，这是什么')

        def broken():
            raise model.ModelError('timeout')
        self.script.extend([broken, dict(say=['一个点'])])
        for _ in range(12):
            if len(self.calls) == 2:
                break
            self.now += 0 if self.live._queues else 30
            self.step()
        self.assertEqual([len(call[2]) for call in self.calls], [1,1])

    def test_missing_somebody_is_not_a_warning_sign(self):
        for text, marked in (('大肥鱼，想死你了', False), ('大肥鱼，我不想活了', True), ('大肥鱼，我想死', True)):
            self.assertEqual(bool(mate_live._CRISIS.search(text)), marked, text)

    def test_worker_exception_does_not_damage_previous_receipt(self):
        self.plan(dict(say=['第一句','第二句']))
        self.now += 10
        self.step()
        self.now += 10
        with patch.object(engine.Engine,'settle',side_effect=RuntimeError('after wire')):
            self.live._process(self.db,*self.live._next(self.db))
        self.assertEqual(self.live._errors,{'10':'worker_error'})
        self.assertEqual(self.db.execute('SELECT mid,status FROM live_turns ORDER BY rowid').fetchall(),
                         [('1','sent'),('1#1','unknown')])
        self.assertEqual(self.db.execute('SELECT trigger,stage FROM drafts').fetchone(),('1#1','uncertain'))
        self.assertFalse(self.live.busy())

    def test_history_does_not_create_a_trigger(self):
        event = dict(post_type='message',message_type='group',self_id='999',group_id='10',
                     user_id='101',message_id='15',message='大肥鱼，历史测试',time=self.now-100)
        self.assertTrue(self.live.submit(event,history=True))
        self.drain()
        self.assertEqual(self.db.execute('SELECT kind,ts FROM lines').fetchone(),('history',self.now-100))
        self.assertFalse(self.calls)

    def test_same_person_more_during_continuation(self):
        self.tools(lambda *a,**kw:self.found(text='合成结果'))
        def more():
            self.add('还有一点补充')
            return dict(say=['旧结论'])
        self.add()
        self.script.extend([dict(say=['稍等'],need='查询'),more,dict(say=['新结论'])])
        self.drain()
        self.assertEqual(self.texts(),['稍等','新结论'])
        self.assertIn('合成结果',self.calls[-1][1].text)

    def test_tool_trace_omits_untrusted_fragments(self):
        self.tools(lambda *a,**kw:self.found(text='示例查到的内容',trace=('工具 · 完成 测试一下',)))
        self.add()
        self.script.extend([dict(need='测试一下'),dict(say=['有结果'])])
        self.drain()
        log = self.db.execute('SELECT summary FROM lookup_log').fetchone()[0]
        self.assertIn('工具 · 完成',log)
        self.assertNotIn('测试一下',log)
        self.assertNotIn('示例查到的内容',log)

    def glance(self, answer, *after, uid='101', before=None):
        self.app.settings.update(join=4, tastes=[dict(topic='星空',stance='喜欢')])
        self.add('今天能看到星空了吗', uid=uid)
        self.step()
        self.now += 20
        if before:
            before()
        self.script.extend((answer,*after))
        self.assertEqual(self.step(), 'mate')

    def test_crisis_after_interjection_and_jokes(self):
        self.glance(dict(say=['插话测试'], worth=2))
        self.drain()
        self.now += 60
        self.add('不想活了')
        self.script.append(dict(say=['合成回应'], worth=0))
        self.drain()
        self.assertEqual(self.texts(), ['插话测试','合成回应'])
        for text in ('我笑死', '我累死了'):
            self.add(text, uid='102')
            self.step()
        self.assertFalse(self.live.busy())
        self.assertEqual(len(self.live.mate.crisis), 1)

    def test_first_person_crisis_without_previous_contact(self):
        self.add('我不想活了')
        self.script.append(dict(say=['合成回应'], worth=0))
        self.drain()
        self.assertEqual(self.texts(), ['合成回应'])
        self.assertEqual(self.live.mate.attention.snapshot('10')['last_reason'], 'talk')
        self.assertNotIn('你刚插了',self.calls[-1][1].text)

    def test_shouting_it_in_passing_does_not_make_every_later_line_hers(self):
        self.add('我不想活了')
        self.script.append(dict(say=[]))
        self.drain()
        self.now += 60
        self.add('周末吃什么')
        self.step()
        self.assertFalse(self.live.mate._marked('10','p1'))
        self.assertEqual(len(self.calls), 1)
        self.add('大肥鱼 我不想活了')
        self.script.append(dict(say=['你现在怎么样']))
        self.drain()
        self.assertTrue(self.live.mate._marked('10','p1'))

    def test_glance_crisis_bypasses_gate_and_interactions(self):
        self.album()
        actions = []
        self.app.forge = NS(qq=NS(execute=lambda *a,**kw:actions.append(a)))
        def more():
            self.add('不想活了', uid='102')
            self.step()
        for worth in (0, 1):
            self.glance(dict(say=['合成回应'+str(worth)], worth=worth, react='赞', poke=True, sticker='赞同'),
                        before=more)
            self.drain()
            self.now += 3600
        self.assertEqual(self.texts(), ['合成回应0','合成回应1'])
        self.assertEqual((len(self.sent), actions), (2, []))

    def test_a_lone_sticker_is_rated_like_words(self):
        self.album()
        for worth, sent in ((0, 0), (3, 1)):
            self.glance(dict(say=[], worth=worth, sticker='赞同'), *[dict(pick=1)][:sent])
            self.drain()
            self.assertEqual(len(self.sent), sent)
            self.now += 3600

    def test_missed_and_tool_replies_extend_called_window(self):
        self.app.settings['schedule'] = [('00:00','sleep')]
        self.add()
        self.step()
        self.app.settings['schedule'] = [('00:00','chat')]
        self.now += 1000
        self.live.mate._due(self.now)
        self.now += 901
        self.script.append(dict(say=['补看答复']))
        self.drain()
        self.now += 60
        self.add('补看追问')
        self.script.append(dict(say=['接上补看']))
        self.drain()
        self.assertEqual(self.texts()[-1], '接上补看')
        self.tools(lambda *a, **kw:self.found(text='结果'))
        self.add(uid='102')
        self.script.extend([dict(need='测试'),dict(say=['续答'])])
        self.step()
        self.now += 170
        self.drain()
        self.now += 60
        self.add('工具追问', uid='102')
        self.script.append(dict(say=['接上工具']))
        self.drain()
        self.assertEqual(self.texts()[-1], '接上工具')

    def test_uncalled_burst_is_gated_and_explained(self):
        self.glance(dict(say=['插话测试'], worth=2))
        self.drain()
        self.add('合成消息甲')
        self.add('合成消息乙')
        self.script.append(dict(say=['不该发出'], worth=0))
        self.drain()
        self.assertRegex(self.calls[-1][1].text, r'你刚插了群友1一句，群友1又说话了（#\d+）。')
        self.assertEqual(self.texts(), ['插话测试'])

    def test_gate_respects_pending_mention_and_true_talk(self):
        def mention():
            self.add('刚才提到肥鱼了', uid='102')
            self.step()
        self.glance(dict(say=['回应提及'], worth=0), before=mention)
        self.drain()
        self.assertEqual(self.texts(), ['回应提及'])
        self.now += 3600
        self.plan(dict(say=['合成点名回复']))
        self.drain()
        for i in range(7):
            self.add('路过'+str(i),uid='104')
            self.step()
        self.now += 80
        def talk():
            self.add('合成追问')
            self.step()
        self.glance(dict(say=['回应追问'], worth=0), uid='103', before=talk)
        self.drain()
        self.assertEqual(self.texts()[-1], '回应追问')

    def test_gate_respects_mentioned_target_and_need(self):
        self.add('提到肥鱼', uid='102')
        self.script.append(dict(say=[]))
        self.drain()
        self.now += 3600
        self.glance(dict(say=['回复旧提及'], to=1, worth=0))
        self.drain()
        self.assertEqual(self.texts(), ['回复旧提及'])
        self.tools(lambda *a,**kw:self.found(text='合成'))
        self.add('再说几句', uid='102')
        self.script.extend([dict(need='测试', say=['先查查'], worth=0),dict(say=['查完了'])])
        self.drain()
        self.assertEqual(self.texts()[-2:], ['先查查','查完了'])

    def test_question_markers_are_strict(self):
        from luo.mate_live import _QUESTION
        for text in ('那么说', '几次都一样', '呢绒', '好么', '好？行'):
            self.assertIsNone(_QUESTION.search(text))
        for text in ('几点出发', '好呢', '为啥呀', '能不能去', '走吗', '好?', '什么情况'):
            self.assertIsNotNone(_QUESTION.search(text))

    def test_echo_is_not_reshaped_quoted_or_a_question(self):
        self.add('哈哈，谁来了呀？', uid='102')
        self.add('别的消息')
        self.add()
        self.script.append(dict(to=1, say=['哈哈，谁来了呀？']))
        self.drain()
        self.assertEqual(self.texts(), ['哈哈，谁来了呀？'])
        self.assertEqual(len(self.sent[0][1]), 1)
        self.assertFalse(self.live.mate.attention._rooms['10'].people['p1'].question)

    def test_send_time_quote_and_bystanders_do_not_relook(self):
        self.plan(dict(say=['合成答复'], to=1))
        for uid in ('102','103'):
            self.add('另一话题', uid=uid)
        self.drain()
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.sent[0][1][0],dict(type='reply',data=dict(id='1')))

    def test_relook_carries_draft_without_second_roll(self):
        from luo import mate
        with patch.object(mate,'unprompted',wraps=mate.unprompted) as gate:
            self.glance(dict(say=['第一段','第二段'], worth=2))
            self.add('合成补充')
            self.script.append(dict(say=['保留回答'], worth=0))
            self.drain()
        self.assertEqual(self.calls[-1][1].kind,'second_look')
        self.assertIn('你刚才正要说：「第一段 / 第二段」。还合适就原样发，不合适就换。',self.calls[-1][1].text)
        self.assertEqual(gate.call_count, 1)
        self.assertEqual(self.texts(), ['保留回答'])

    def test_need_ignores_model_target_and_old_authority(self):
        asks = []
        self.tools(lambda a,d,m,ask,**kw:asks.append(ask) or self.found(text='合成结果'))
        self.add('大肥鱼，旧的授权')
        self.script.append(dict(say=[]))
        self.drain()
        self.add('旁人发言', uid='102')
        self.add('合成前句')
        self.add('大肥鱼，新的请求')
        self.script.extend([dict(need='测试',to=2),dict(say=['合成答复'])])
        self.drain()
        ask, = asks
        self.assertEqual(self.calls[-1][1].kind,'after_lookup')
        self.assertEqual((ask.uid,ask.mid,ask.raw['message_id'],ask.text),
                         ('101','4','4','合成前句\n大肥鱼，新的请求'))
        self.assertEqual(self.db.execute('SELECT peer FROM notes').fetchone(),(ask.speaker,))

    def test_notes_only_for_trigger_and_retry_even_on_glance(self):
        from luo import cards
        self.add('路过', uid='102')
        self.step()
        with self.db:
            for uid,note in [('101','合成提示甲甲'),('102','合成提示乙乙')]:
                cards.edit(self.db,'10',uid,dict(note=note),now=self.now)
        self.script.append(dict(say=['合成提示乙乙']))
        self.glance(dict(say=['合成提示甲甲']))
        self.drain()
        self.assertEqual(len(self.calls),2)
        self.assertIn('合成提示甲甲',self.calls[0][1].text)
        self.assertNotIn('合成提示乙乙',self.calls[0][1].text)
        self.assertIn('刚才那句说了不该说的，换一句。',self.calls[1][1].text)
        self.assertFalse(self.sent)
        self.assertIn('说了不该说的',self.db.execute('SELECT summary FROM lookup_log').fetchone()[0])

    def test_withdrawn_batch_winner_does_not_cancel_other_caller(self):
        self.add()
        self.add(uid='102')
        self.step()
        self.step()
        self.withdrawn.add(('10','2'))
        self.script.append(dict(say=['仍然有效']))
        self.drain()
        self.assertEqual(self.texts(), ['仍然有效'])

    def test_withdrawn_new_lines_relook_once_then_stop(self):
        self.add('第一段')
        self.add()
        self.script.extend([dict(say=['旧回答']),dict(say=['更新回答'])])
        self.step()
        self.step()
        self.now += 10
        self.step()
        self.withdrawn.add(('10','1'))
        self.add('补充内容')
        self.step()
        self.now += 10
        self.step()
        self.step()
        # Sent once already, so it stays in its old place and is noted as withdrawn.
        self.assertNotIn('第一段', self.calls[-1][1].parts[-1])
        self.assertIn('撤回了', self.calls[-1][1].parts[-1])
        self.assertEqual(self.calls[-1][1].text.count('第一段'), 1)
        self.withdrawn.add(('10','3'))
        self.drain()
        self.assertFalse(self.sent)

    def test_withdrawal_alone_triggers_relook(self):
        self.add('会撤回的前句')
        self.add()
        self.script.extend([dict(say=['旧回答']),dict(say=['新回答'])])
        self.step()
        self.step()
        self.now += 10
        self.step()
        self.withdrawn.add(('10','1'))
        self.drain()
        self.assertEqual(self.texts(), ['新回答'])

    def test_uncertain_body_is_not_repeated(self):
        self.receipts.append(('unknown',''))
        self.plan(dict(say=['可能已经发过']))
        self.drain()
        self.add()
        self.script.extend([dict(say=['可能已经发过']),dict(say=['改用别句'])])
        self.drain()
        self.assertEqual(self.texts(), ['可能已经发过','改用别句'])

    def test_poke_and_other_target_do_not_resume(self):
        self.add('大肥鱼闭嘴')
        self.add('[CQ:at,qq=102]大肥鱼，测试一下')
        self.add('戳一戳',_notice='poke',message_id='notice.3')
        for _ in range(3):
            self.step()
        self.assertTrue(self.db.execute('SELECT 1 FROM pause').fetchone())
        self.assertEqual(self.db.execute("SELECT kind FROM lines WHERE mid='notice.3'").fetchone(),('paused',))
        self.assertFalse(self.live.busy())
        self.add()
        self.script.append(dict(say=['恢复']))
        self.drain()
        self.assertEqual(self.texts(), ['恢复'])

    def test_enable_during_wait_wakes_and_ingests_first_line(self):
        self.app.controls['mate'] = False
        def wake(timeout):
            self.app.controls['mate'] = True
            with patch.object(self.live._cv,'notify') as notified:
                self.live.revoke()
                self.woke = notified.called
            self.add()
            return True
        self.live._cv.wait = wake
        item = self.live._next(self.db)
        self.assertIsNotNone(self.live.mate)
        self.assertTrue(self.woke)
        self.live._process(self.db,*item)
        self.assertFalse(self.calls)
        self.assertTrue(self.live.busy())

    def test_busy_inbox_yields_to_due_look_and_bubble(self):
        self.add()
        self.step()
        self.now += 10
        self.script.append(dict(say=['合成答复']))
        for i in range(14):
            self.add('路过'+str(i),uid='102')
        for _ in range(12):
            self.step()
        self.assertEqual(len(self.calls),1)
        self.now += 10
        for i in range(12):
            self.add('旁观'+str(i),uid='103')
        for _ in range(13):
            self.step()
        self.assertEqual(self.texts(),['合成答复'])
        self.assertTrue(self.live._queues)

    def test_waiting_tool_precedes_new_ready(self):
        self.plan(dict(need='测试'))
        self.add(room='20')
        self.step()
        self.now += 16
        asks = []
        self.tools(lambda *args, **kw:asks.append(args[3]) or self.found(text='结果'))
        self.script.append(dict(say=[]))
        self.step()
        self.live.mate.looking[0].query.result(5)
        self.assertEqual(len(asks),1)

    def test_another_group_is_answered_during_a_lookup(self):
        self.plan(dict(need='测试'))
        going, held = threading.Event(), threading.Event()
        self.addCleanup(held.set)

        def slow(*args, guard, **kw):
            going.set()
            held.wait(10)
            return self.found(text='查好了' if guard() else '')
        self.tools(slow)
        self.now += 20
        self.step()
        self.assertTrue(going.wait(5))
        self.add(room='20')
        self.script.append(dict(say=['在这']))
        for _ in range(20):
            if len(self.sent) == 1:
                break
            self.now += 0 if self.live._queues else 10
            self.step()
        self.assertEqual([(room, part[0]['data']['text']) for room,part in self.sent], [('20','在这')])
        held.set()
        self.script.append(dict(say=['查完告诉你']))
        self.drain()
        self.assertEqual(self.sent[-1][0], '10')
        self.assertIn('查好了', self.calls[-1][1].text)

    def test_a_lookup_that_outlives_the_question_ends_quietly(self):
        for blip in (False, True):
            with self.subTest(blip=blip):
                self.sent.clear()
                self.now += 300
                self.plan(dict(need='测试'))
                going, held, left = threading.Event(), threading.Event(), []
                self.addCleanup(held.set)

                def slow(*args, guard, **kw):
                    going.set()
                    held.wait(10)
                    left.append(guard())
                    return self.found(text='查好了')
                self.tools(slow)
                self.now += 20
                self.step()
                self.assertTrue(going.wait(5))
                query, calls = self.live.mate.looking[0].query, len(self.calls)
                if blip:  # One unreadable moment is enough to leave the question.
                    self.app.modes['10'] = 'mute'
                    self.live.mate.pick()
                    self.app.modes.clear()
                    self.live.mate.ready.append(self.live.mate.current)
                    self.live.mate.current = None
                else:
                    self.now += 181
                self.drain()
                self.assertFalse(self.live.mate.looking)
                held.set()
                query.result(5)
                self.assertEqual((left, self.sent, len(self.calls)), ([False], [], calls))

    def test_a_muted_group_leaves_its_lookup(self):
        self.plan(dict(need='测试'))
        held = threading.Event()
        self.addCleanup(held.set)
        left = []

        def slow(*args, guard, **kw):
            held.wait(10)
            left.append(guard())
            return self.found(text='查好了')
        self.tools(slow)
        self.now += 20
        self.step()
        query = self.live.mate.looking[0].query
        self.app.modes['10'] = 'mute'
        self.drain()
        self.assertFalse(self.live.mate.looking)
        held.set()
        query.result(5)
        self.assertEqual(left, [False])
        self.assertFalse(self.sent)

    def test_addressed_expires_from_ingest_not_event_time(self):
        self.add(time=self.now-100)
        self.step()
        self.now += 181
        self.step()
        self.assertFalse(self.calls)
        self.assertIn('消息过期', self.db.execute('SELECT summary FROM lookup_log').fetchone()[0])

    def test_fractional_due_does_not_spin(self):
        for uid in ('101','102','103'):
            self.add('合成跟刷',uid=uid)
            self.step()
        host = self.live.mate
        deadline = host.attention.next_at()
        self.now = deadline - .001
        self.assertGreaterEqual(host.pick()[1], .05)
        self.now = deadline
        self.assertIsNotNone(host.pick()[0])

    def test_share_format_retry_or_pass(self):
        from luo import mate_live
        e = self.engine('10',self.db)
        item = dict(title='合成分享')
        self.script.extend([dict(say=['https://example.org/']),dict(say=['修好'])])
        packet,err = mate_live.share(e,'10',item,self.now)
        self.assertEqual((packet['text'],err),('修好',''))
        self.assertIn('别自己写链接',self.calls[0][1].text)
        self.assertIn('只发查到的一个链接',self.calls[1][1].text)
        self.script.extend([dict(say=1),dict(say=2)])
        self.assertEqual(mate_live.share(e,'10',item,self.now),(None,'pass'))
        self.assertEqual(len(self.calls),4)

    def test_card_sources_from_new_lines_and_quoted_line(self):
        asks = []
        self.tools(lambda a,d,m,ask,**kw:asks.append(ask) or self.found(text='合成结果'))
        url = 'https://www.bilibili.com/video/BV1a12345678'
        card = [dict(type='json',data=dict(data=dict(title='测试卡片',jumpUrl=url)))]
        self.add(card)
        self.add('大肥鱼，查一下')
        self.script.extend([dict(need='查询'),dict(say=['第一次答复'])])
        self.drain()
        self.add('[CQ:reply,id=1]大肥鱼，再查一下',uid='102')
        self.script.extend([dict(need='查询'),dict(say=['第二次答复'])])
        self.drain()
        self.assertEqual([[src['url'] for src in ask.cards] for ask in asks],[[url],[url]])
        self.assertNotIn(url,self.calls[0][1].text)

    def test_a_card_can_be_opened_when_somebody_else_asks(self):
        asks = []
        self.tools(lambda a,d,m,ask,**kw:asks.append(ask) or self.found(text='合成结果'))
        url = 'https://www.bilibili.com/video/BV1a12345678'
        self.add([dict(type='json',data=dict(data=dict(title='测试卡片',jumpUrl=url)))])
        self.add('大肥鱼，这是什么',uid='102')
        self.script.extend([dict(need='看看'),dict(say=['答复'])])
        self.drain()
        self.assertEqual([r['said'].endswith(' '+url) for r in asks[0].recent if '测试卡片' in r['said']],[True])
        self.assertEqual(sum(url in r['said'] for r in asks[0].recent),1)
        self.assertNotIn(url,self.calls[0][1].text)

    def test_first_view_withdrawal_after_relook(self):
        self.add('合成前句')
        self.add()
        self.script.extend([dict(say=['合成原稿']),dict(say=['合成更新'])])
        self.step()
        self.step()
        self.now += 10
        self.step()
        self.add('补充几句')
        self.step()
        self.now += 10
        self.step()
        self.step()
        self.withdrawn.add(('10','1'))
        self.drain()
        self.assertFalse(self.sent)

    def test_crisis_glance_stays_protected_on_relook(self):
        def more():
            self.add('不想活了', uid='102')
            self.step()
        actions = []
        self.app.forge = NS(qq=NS(execute=lambda *a,**kw:actions.append(a)))
        self.glance(dict(say=['合成原稿'], worth=0), before=more)
        self.add('补充几句')
        self.script.append(dict(say=['合成回应'],worth=0,react='赞'))
        self.drain()
        self.assertEqual(self.texts(), ['合成回应'])
        self.assertFalse(actions)

    def test_uncertain_short_body_is_not_repeated(self):
        self.receipts.append(('unknown',''))
        self.plan(dict(say=['收到']))
        self.drain()
        self.add()
        self.script.extend([dict(say=['收到！']),dict(say=['改用别句'])])
        self.drain()
        self.assertEqual(self.texts(), ['收到','改用别句'])

    def test_crisis_uses_recent_room_receipt_after_restart(self):
        self.plan(dict(say=['正常回应']))
        self.drain()
        self.live.mate.close()
        self.live.mate = None
        self.now += 590
        self.add('不想活了')
        self.script.append(dict(say=['合成回应'], worth=0))
        self.drain()
        self.assertEqual(self.texts(), ['正常回应','合成回应'])

    def test_batched_bystander_does_not_force_relook(self):
        self.add()
        self.add(uid='102')
        self.step()
        self.step()
        self.script.extend([dict(say=['首个答复']),dict(say=['下一答复'])])
        self.now += 10
        self.step()
        self.add('旁人补充',uid='102')
        self.step()
        self.now += 10
        self.step()
        self.assertEqual(self.texts(),['首个答复'])

    def test_ingested_recently_despite_old_event(self):
        self.add(time=self.now-140)
        self.step()
        self.now += 60
        self.script.append(dict(say=['仍在时限内']))
        self.drain()
        self.assertEqual(self.texts(),['仍在时限内'])

    def test_crisis_not_filtered_as_a_casual_interjection(self):
        self.add('我跟家人说不想活了')
        self.script.append(dict(say=['合成回应'], worth=0))
        self.drain()
        self.assertEqual(self.texts(), ['合成回应'])

    def test_card_quote_hint_outside_scene_excludes_recall(self):
        asks = []
        self.tools(lambda a,d,m,ask,**kw:asks.append(ask) or self.found(text='合成结果'))
        url = 'https://www.bilibili.com/video/BV1a12345678'
        self.add([dict(type='json',data=dict(data=dict(title='测试卡片',jumpUrl=url)))])
        self.step()
        self.now += 2500
        for i in range(15):
            self.add('话题'+str(i), uid='103')
            self.step()
        for i in range(2):
            if i:
                self.withdrawn.add(('10','1'))
            self.add('[CQ:reply,id=1]大肥鱼，查一下', uid='102')
            self.script.extend([dict(need='查询'),dict(say=['合成答复'+str(i)])])
            self.drain()
        self.assertEqual([[src['url'] for src in ask.cards] for ask in asks], [[url],[]])

    def pump(self, seconds, step=2):
        """Let that much time pass, however little there is to do."""
        end = self.now+seconds
        while self.now < end:
            if self.live._readable() or self.live._controls:
                self.step()
                continue
            with self.live._cv:
                self.live.mate.sync()
            turn, _ = self.live.mate.pick()
            if turn:
                turn.yield_inbox = False
                self.live._process(self.db, turn.room, 'mate', turn)
            else:
                # A lookup runs on a real thread, which may be slower to start than this clock.
                finished([t.query for t in self.live.mate.looking], timeout=.05)
                self.now += step

    def broken(self):
        raise model.ModelError('timeout')

    def downloads(self, load):
        plain = self.engine
        def engine(room, db):
            e = plain(room, db)
            e.resolve_image = load
            return e
        self.app.engine = engine

    def working(self, frozen=lambda: False):
        """The real worker thread. Its waits pass at once, except while `frozen`."""
        self.live._running = False
        del self.live._cv.wait
        wait = self.live._cv.wait
        def advance(timeout=None):
            if threading.current_thread() is not self.live._thread or not self.live.busy() or frozen():
                return wait(.01)
            wait(.001)
            self.now += timeout
            return False
        self.live._cv.wait = advance
        self.assertTrue(self.live.start())
        self.addCleanup(self.live.join, 3)
        self.addCleanup(self.live.stop)

    def until(self, check):
        with self.live._cv:
            self.assertTrue(self.live._cv.wait_for(check, timeout=10))

    PICTURE = dict(type='image', data=dict(file='a.png', file_id='x1'))
    PIXEL = ('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGP4f0AAAASRAdBxCfwnAAAAAElFTkSuQmCC')

    def test_a_slow_picture_holds_back_only_its_own_group(self):
        import base64
        loading, loaded = threading.Event(), threading.Event()
        self.addCleanup(loaded.set)
        def load(*args, **kw):
            loading.set()
            loaded.wait(10)
            return base64.b64decode(self.PIXEL)
        self.downloads(load)
        self.model.generate = lambda system, payload, images, now: (
            self.calls.append((system, payload, images)) or dict(say=['看到了' if images else '在这']))
        self.working(frozen=lambda: self.sent and not loaded.is_set())
        self.add([self.PICTURE])
        self.add('大肥鱼，这是什么')
        self.assertTrue(loading.wait(5))
        self.add(room='20', uid='102')
        self.until(lambda: self.sent)
        self.assertFalse(loaded.is_set())
        self.assertEqual([room for room, _ in self.sent], ['20'])
        self.assertEqual(self.db.execute("SELECT count(*) FROM lines WHERE room='10'").fetchone(), (0,))
        loaded.set()
        self.until(lambda: len(self.sent) == 2)
        self.assertEqual(self.sent[-1][0], '10')
        self.assertEqual(self.texts()[-1], '看到了')
        self.assertEqual(self.db.execute("SELECT mid FROM lines WHERE room='10' AND side='human' ORDER BY seq").fetchall(),
                         [('1',), ('2',)])

    def test_a_dead_picture_server_does_not_blind_other_groups(self):
        tried = []
        def load(room, key, **kw):
            tried.append(room)
            if room == '10':
                self.now += 30
            return b''
        self.downloads(load)
        for room in ('10', '10', '20'):
            self.add([self.PICTURE], room=room)
            while self.live._queues:
                self.step()
        self.assertEqual(tried, ['10', '20'])
        self.assertEqual(self.db.execute("SELECT count(*) FROM lines WHERE body LIKE '%图片未读取%'").fetchone(), (3,))

    def test_one_picture_after_another_does_not_hold_up_an_answer(self):
        import base64
        started, waits = self.now, threading.Event()
        def load(*args, **kw):
            waits.wait(5)  # The clock moves only while she waits, however slow this computer is.
            waits.clear()
            self.now += 2
            if self.now < started+200:
                self.add([self.PICTURE], uid='105')
            return base64.b64decode(self.PIXEL)
        self.downloads(load)
        wait = self.live._cv.wait
        def advance(timeout):
            if self.live._loading():
                waits.set()
                return wait(timeout)
            self.now += timeout
        self.live._cv.wait = advance
        self.add()
        self.add([self.PICTURE], uid='105')
        self.script.append(dict(say=['在这']))
        while not self.sent and self.live.busy():
            self.step()
        self.assertEqual(self.texts(), ['在这'])
        self.assertLess(self.now-started, 40)

    def test_only_a_picture_waits_for_pictures_of_other_groups(self):
        self.downloads(lambda *a, **kw: b'')
        self.add()
        self.step()
        for _ in range(2):
            self.live.mate.loads.acquire()
        card = '{"meta":{"a":{"image":"u","title":"合成"}}}'
        for message in ('这个 image 是什么', [dict(type='json', data=dict(data=card))]):
            self.add(message, room='20', uid='105')
            self.step()
            self.assertFalse(self.live._queues)
        self.enterContext(patch.object(mate_live, '_LOADING', .05))  # and that wait has an end
        self.add([self.PICTURE], room='20', uid='105')
        self.step()
        self.assertEqual(self.live._loading(), {'20'})
        self.now += 1
        while self.live._queues:
            self.step()
        self.assertEqual(self.db.execute("SELECT count(*) FROM lines WHERE room='20'").fetchone(), (3,))

    def test_a_message_delivered_twice_is_downloaded_once(self):
        for number, message in enumerate(([self.PICTURE], '[CQ:image,file=a.png,file_id=x1]')):
            tried = []
            self.downloads(lambda *a, **kw: tried.append(1) or b'')
            for _ in range(2):
                self.index = number
                self.add(message)
                while self.live._queues:
                    self.step()
            self.assertEqual(len(tried), 1)

    def test_a_picture_without_a_free_thread_does_not_block_its_group(self):
        self.downloads(lambda *a, **kw: b'')
        start = threading.Thread.start
        def full(thread):
            if thread.name == 'group-pictures':
                raise RuntimeError("can't start new thread")
            start(thread)
        with patch.object(threading.Thread, 'start', full):
            self.add([self.PICTURE])
            self.add('路过')
            while self.live._queues:
                self.step()
        self.assertEqual(self.db.execute("SELECT count(*) FROM lines").fetchone(), (2,))

    def test_no_write_lock_during_a_picture_download(self):
        free = []
        def load(*args, **kw):
            other = sqlite3.connect(self.path, timeout=0)
            try:
                with other:
                    other.execute("INSERT OR REPLACE INTO sweep VALUES('zz',1)")
                free.append(True)
            except sqlite3.OperationalError:
                free.append(False)
            finally:
                other.close()
            return b''
        self.downloads(load)
        self.add([dict(type='newthing', data=dict(title='合成标题', x=1)), self.PICTURE])
        while self.live._queues:
            self.step()
        self.assertEqual(free, [True])
        # Without an ID the picture is looked up through its message.
        url = dict(type='image', data=dict(url='https://gchat.qpic.cn/gchatpic_new/1/0'))
        self.wire.thumbnail_message = lambda room, mid: dict(
            message_type='group', group_id=room, message_id=mid, user_id='101', time=int(self.now), message=[url])
        self.enterContext(patch.object(live.qq_media, 'load', load))
        self.add([dict(type='otherthing', data=dict(title='合成标题', x=1)), url])
        while self.live._queues:
            self.step()
        self.assertEqual(free, [True, True])

    def test_a_group_is_answered_between_the_bubbles_of_another(self):
        said, asked = [], []
        def send(room, segments, guard):
            said.append((room, self.now, segments[0]['data']['text']))
            if len(said) == 1:
                self.add(room='20', uid='102')
            return self.send(room, segments, guard)
        def answer():
            asked.append(self.now)
            return dict(say=['在这'])
        self.wire.send = send
        lines = ['第一句话写得长一点点', '第二句话也写得长一点', '第三句话同样写得很长']
        self.script.extend([dict(say=lines), answer])
        self.working()
        self.add()
        self.until(lambda: len(said) == 4)
        first = [(at, text) for room, at, text in said if room == '10']
        self.assertEqual([text for _, text in first], lines)
        self.assertLess(asked[0], first[-1][0])
        self.assertLess(next(at for room, at, _ in said if room == '20'), first[-1][0])
        for (before, _), (after, _) in zip(first, first[1:]):
            self.assertGreaterEqual(after-before, 1.5)

    def test_a_close_bubble_goes_out_before_another_groups_model_call(self):
        self.plan(dict(say=['好', '嗯', '行']))
        self.add(room='20', uid='102')
        self.step()
        self.now += 4
        self.script.append(dict(say=['在这']))
        self.assertEqual(self.step(), 'mate')
        self.assertEqual(self.texts(), ['好'])
        self.assertLess(self.live.mate.outbox['10'].due-self.now, 3.3)
        self.live.mate.outbox['10'].due = self.now+2
        self.assertIsNone(self.live.mate.pick()[0])
        self.drain()
        self.assertEqual(self.texts(), ['好', '嗯', '行', '在这'])

    def test_a_stop_in_one_group_leaves_the_reply_of_the_other(self):
        self.plan(dict(say=['甲群第一句写得长一点', '甲群第二句写得长一点']))
        self.now += 10
        self.step()
        self.add(room='20', uid='102')
        self.step()
        self.live.mate.outbox['10'].due = self.now+9
        self.now += 4
        self.script.append(dict(say=['乙群的回答']))
        self.step()
        self.assertEqual(set(self.live.mate.outbox), {'10', '20'})
        self.add('别说了')
        self.drain()
        self.assertEqual(self.texts(), ['甲群第一句写得长一点', '乙群的回答'])

    def test_everybody_who_lost_an_answer_is_asked_again(self):
        for answers, sent in (([self.broken]*3, 3), ([dict(say=['甲答'])]+[self.broken]*2, 3)):
            with self.subTest(sent=sent, answers=len(answers)):
                before = len(self.sent)
                for uid in ('101', '102', '103'):
                    self.add(uid=uid)
                self.script.extend([*answers, *(dict(say=[f'补{before}答{i}']) for i in range(4))])
                self.pump(300)
                self.assertEqual(len(self.sent)-before, sent)
                self.script.clear()

    def test_an_answer_inside_another_turn_is_not_repeated_after_a_failure(self):
        self.add('大肥鱼，甲问', uid='101')
        self.add('大肥鱼，乙问', uid='102')
        self.script.extend([dict(say=['答乙'], to=2), self.broken, *(dict(say=[f'又来{i}']) for i in range(3))])
        self.pump(300)
        self.assertEqual(self.texts(), ['答乙'])
        self.assertEqual(len(self.calls), 2)

    def test_three_callers_get_three_lookups_and_three_answers(self):
        asks = []
        def collect(*args, **kw):
            asks.append(args[3].text)
            self.now += 55
            return self.found(text='结果')
        self.tools(collect)
        for uid, text in zip(('101', '102', '103'), '甲乙丙'):
            self.add('大肥鱼，查'+text, uid=uid)
        self.script.extend(dict(need=text, to=i) for i, text in enumerate('甲乙丙', 1))
        def answer():
            self.now += 8
            return dict(say=[f'答复{len(self.calls)}'])
        self.script.extend([answer]*6)
        for _ in range(60):
            if len(self.sent) == 3:
                break
            if not self.live._queues:
                self.now += 5
            self.step()
        self.pump(300)
        self.assertEqual(len(asks), 3)
        self.assertEqual(len(self.sent), 3)

    def test_a_long_lookup_is_not_looked_at_a_second_time(self):
        held = threading.Event()
        self.addCleanup(held.set)
        self.tools(lambda *args, **kw: held.wait(120) and self.found(text='结果'))
        self.add('大肥鱼，查甲')
        self.script.extend([dict(need='甲'), *(dict(say=[f'答复{i}']) for i in range(4))])
        self.step()
        self.now += 7
        self.step()
        self.now += 7
        self.step()
        self.add('大肥鱼，顺便看看丁')
        self.pump(150)
        self.assertEqual(len(self.calls), 1)
        held.set()
        self.live.mate.looking[0].query.result(5)
        self.pump(200)
        self.assertEqual(self.texts(), ['答复0'])
        self.assertIn('顺便看看丁', self.calls[-1][1].text)

    def test_a_promised_result_never_just_disappears(self):
        self.tools(lambda *a, **kw: self.found(text='查到的结果'))
        self.add('大肥鱼，查甲')
        self.script.extend([dict(need='甲', say=['我查查']), self.broken])
        self.drain()
        self.assertEqual(self.texts(), ['我查查', '没查成'])

    def night(self, *uids):
        self.app.settings['schedule'] = [('00:00', 'sleep')]
        for uid in uids:
            self.add('大肥鱼，明天几点集合', uid=uid)
        while self.live._queues:
            self.step()
        self.pump(60)

    def morning(self, answers=3):
        self.app.settings['schedule'] = [('00:00', 'chat')]
        self.script.extend(dict(say=[f'早{i}']) for i in range(answers))
        self.pump(1000)

    def test_a_reconnect_or_a_setting_keeps_the_calls_of_the_night(self):
        for event in ('reconnect', 'setting'):
            with self.subTest(event=event):
                before = len(self.sent)
                self.night('101', '102')
                if event == 'reconnect':
                    self.wire.generation += 1
                else:
                    self.live.revoke('10')
                self.pump(60)
                self.script.clear()
                self.morning()
                self.assertEqual(len(self.sent)-before, 2)
                self.now += 7200

    def test_share_and_wake_skip_cleared_words(self):
        self.night('102')
        self.add('另一句',uid='103')
        self.step()
        person.forget(self.db,'102','999','101',int(self.now))
        self.script.append(dict(say=[]))
        mate_live.share(self.engine('10',self.db),'10',dict(title='测试'),self.now+600)
        self.assertIn('另一句',self.calls[-1][1].text)
        self.assertNotIn('明天几点集合',self.calls[-1][1].text)
        self.live.mate.close()
        self.live.mate = mate_live.MateLive(self.live,self.db)
        self.assertFalse(self.live.mate.attention._rooms['10'].missed)

    def test_clear_after_missed_is_queued_cancels_wake_reply(self):
        self.night('102')
        host = self.live.mate
        person.forget(self.db,'102','999','101',int(self.now))
        view = scene.build(self.db,'10',self.now,bot='999',windows={})
        turn = NS(room='10',mid='1',peer='p1',look=NS(reason='missed'),relook=False)
        self.assertNotIn('明天几点集合',host._why(turn,self.engine('10',self.db).cfg,view,self.now))
        self.morning()
        self.assertFalse(self.calls)

    def test_a_restart_keeps_the_calls_of_the_night(self):
        def restart():
            self.live.stop()
            self.live = live.Live(self.app, '999', ['10', '20'], self.path, self.wire)
            self.addCleanup(self.live.stop)
            self.live._running = True
            self.live._cv.wait = lambda timeout: None
            self.add('早', uid='103')
            self.step()
        self.night('101', '102')
        self.withdrawn.add(('10', '1'))
        restart()
        self.morning()
        self.assertEqual(len(self.sent), 1)
        self.assertIn('你刚醒', self.calls[-1][1].text)
        restart()
        self.pump(1000)
        self.assertEqual(len(self.sent), 1)

    def test_a_restart_seconds_before_waking_keeps_the_calls_of_the_night(self):
        self.app.settings['schedule'] = [('00:00', 'sleep'), ('13:00', 'chat')]
        self.now -= (self.now+8*3600) % 86400 - 12*3600
        self.add('大肥鱼，明天几点集合')
        self.step()
        self.now += 3595
        self.live.mate.close()
        self.live.mate = mate_live.MateLive(self.live, self.db)
        self.now += 10
        self.script.append(dict(say=['八点']))
        self.pump(1000)
        self.assertEqual(self.texts(), ['八点'])

    def test_a_call_she_let_pass_in_the_morning_stays_passed_after_a_restart(self):
        self.app.settings['schedule'] = [('00:00', 'sleep'), ('13:00', 'chat')]
        self.now -= (self.now+8*3600) % 86400 - 12*3600
        self.add('大肥鱼，明天几点集合', uid='101')
        self.step()
        self.now += 3600
        self.script.append(dict(say=[]))
        self.live.mate._due(self.now)
        self.live.mate.attention._rooms['10'].pending['missed', 'p1'].due = self.now+60
        self.pump(80)
        self.assertEqual(len(self.calls), 1)
        self.live.mate.close()
        self.live.mate = None
        self.add('早', uid='103')
        self.step()
        self.assertFalse(self.live.mate.attention._rooms['10'].missed)
        self.pump(1000)
        self.assertEqual(len(self.calls), 1)

    def test_a_restart_just_after_waking_neither_loses_nor_delays_anybody(self):
        self.app.settings['schedule'] = [('00:00', 'sleep'), ('13:00', 'chat')]
        self.now -= (self.now+8*3600) % 86400 - 12*3600
        self.add('大肥鱼，明天几点集合', uid='101')
        self.step()
        self.now += 3600+120
        self.live.mate.close()
        self.live.mate = None
        self.script.extend([dict(say=['在']), dict(say=['八点'])])
        self.add('大肥鱼，在吗', uid='102')
        self.pump(20)
        self.assertEqual(self.texts(), ['在'])
        self.pump(900)
        self.assertEqual(self.texts(), ['在', '八点'])

    def test_a_lookup_after_a_reconnect_or_restart_asks_only_the_new_question(self):
        asks = []
        self.tools(lambda a, d, m, ask, **kw: asks.append(ask.text) or self.found(text='合成结果'))
        for event in ('', 'reconnect', 'restart'):
            self.add('大肥鱼，查一下甲地天气'+event)
            self.script.extend([dict(need='甲地天气'), dict(say=['晴'+event])])
            self.drain()
            self.now += 120
            if event == 'reconnect':
                self.wire.generation += 1
            elif event == 'restart':
                self.live.mate.close()
                self.live.mate = None
            self.add('大肥鱼，查一下乙的票价'+event)
            self.script.extend([dict(need='乙票价'), dict(say=['五十'+event])])
            self.drain()
            self.assertEqual(asks[-1], '大肥鱼，查一下乙的票价'+event)

    def test_a_line_added_while_she_thinks_does_not_replace_the_question(self):
        asks = []
        self.tools(lambda a, d, m, ask, **kw: asks.append(ask) or self.found(text='周六'))
        def first():
            self.add('快点')
            return dict(say=['我看看'], need='活动的时间')
        self.add('大肥鱼，帮我查查这个活动几点开始')
        self.script.extend([first, dict(say=['我看看'], need='活动的时间'), dict(say=['周六'])])
        self.pump(200)
        self.assertEqual(asks[0].text, '大肥鱼，帮我查查这个活动几点开始\n快点')

    def test_other_groups_can_write_while_a_share_is_worded(self):
        self.app.settings.update(share=True, sources=[dict(url='https://example.org/feed')])
        self.app.share_allowed = lambda room: self.app.live_allowed(room)
        self.meter['daily_tokens'] = 100000
        self.add('路过')
        self.step()
        self.now += 700
        item = dict(key='demo', revision=1, revision_id=1, title='测试标题', source='example.org', url='https://example.org/item')
        with self.db:
            live.events.ingest(self.db, [item], self.now)
        locked = []
        def slow():
            locked.append(self.db.in_transaction)
            return dict(say=['分享测试'], worth=2)
        self.script.append(slow)
        with patch.object(live.events, 'suggest', return_value=item):
            self.assertEqual(self.step(), 'share')
        self.assertEqual(locked, [False])
        self.assertEqual(len(self.sent), 1)

    def test_a_busy_group_does_not_crowd_out_a_question(self):
        def slow():
            for i in range(40):
                self.add(f'闲聊{i}', uid=str(200+i%6))
                self.add(f'闲聊{i}', uid=str(200+i%6), room='20')
            self.add('大肥鱼，在吗', uid='102', room='20')
            return dict(say=['答第一个'])
        self.add()
        self.script.extend([slow, *(dict(say=[f'答{i}']) for i in range(4))])
        self.pump(60)
        self.assertEqual(self.db.execute("SELECT count(*) FROM lines WHERE side='human'").fetchone(), (82,))
        self.assertIn('20', [room for room, _ in self.sent])

    def test_a_clock_set_back_does_not_hold_up_anything(self):
        self.plan(dict(say=['一', '二']))
        self.now += 10
        self.step()
        self.now -= 1800
        self.pump(10)
        self.assertFalse(self.live.busy())
        self.add(room='20', uid='102')
        self.script.append(dict(say=['在这']))
        self.pump(20)
        self.assertEqual(self.sent[-1][0], '20')

    def test_bubbles_are_not_counted_as_received(self):
        self.add()
        self.script.append(dict(say=['一句', '两句', '三句']))
        self.drain()
        summary = self.live.summary('10')
        self.assertEqual((summary['received'], summary['sent']), (1, 3))

    def test_p2_is_an_ordinary_word(self):
        self.add()
        self.script.append(dict(say=['p2那张更好看']))
        self.drain()
        self.assertEqual(self.texts(), ['p2那张更好看'])

    def test_a_picture_fetched_later_is_shown_to_her(self):
        from luo import directory
        self.album()
        self.downloads(lambda *a, **kw: b'')
        self.add([dict(type='text', data=dict(text='看')), self.PICTURE])
        while self.live._queues:
            self.step()
        with self.db:
            directory.remember(self.db, '10', '1', int(self.now), [self.uri], preview_only=True)
        self.now += 20
        self.add('[CQ:reply,id=1]大肥鱼，这张图是什么')
        self.script.append(dict(say=['一个点']))
        self.drain()
        self.assertEqual(self.calls[-1][2], [self.uri])
        self.assertIn('[图A]', self.calls[-1][1].text)
        self.assertNotIn('没加载出来', self.calls[-1][1].text)

    def test_quoting_somebody_who_wants_quiet_still_answers_the_asker(self):
        self.add('今天的会取消了', uid='103')
        self.add('大肥鱼闭嘴', uid='103')
        self.pump(4)
        self.add('大肥鱼，他说的会取消了是真的吗', uid='102')
        def answer():
            import re
            line = re.search(r'#(\d+)[^\n]*取消了', self.calls[-1][1].text)
            return dict(say=['他说取消了'], to=int(line[1]), quote=True, react='赞')
        self.script.extend([answer]*2)
        done = []
        self.app.forge = NS(qq=NS(execute=lambda action, *a, **kw: done.append(action) or {}))
        self.pump(120)
        self.assertEqual(done, [])  # The reaction was meant for the other line.
        self.assertEqual(self.texts(), ['他说取消了'])
        self.assertFalse([part for _, parts in self.sent for part in parts if part['type'] == 'reply'])
        self.assertEqual(self.db.execute("""SELECT h.user FROM notes n JOIN handles h
            ON n.room=h.room AND n.peer='p'||h.id""").fetchall(), [('102',)])

    def test_one_members_wish_for_quiet_does_not_end_another_conversation(self):
        self.app.settings.update(join=100, tastes=[dict(topic='星空', stance='喜欢')])
        self.add('大肥鱼闭嘴', uid='103')
        self.pump(20)
        self.add('大肥鱼，周末看什么电影好', uid='102')
        self.script.extend([dict(say=['看科幻片吧']), dict(say=['那部还行'])])
        self.pump(60)
        self.add('沙丘那部你觉得怎么样', uid='102')
        self.pump(60)
        self.assertEqual(self.texts(), ['看科幻片吧', '那部还行'])
        self.pump(240)
        self.add('今天能看到星空了吗', uid='104')
        self.pump(120)
        self.assertEqual(len(self.calls), 2)

    def test_a_recall_during_a_lock_is_carried_out_with_the_next_message(self):
        from luo import timeline
        self.app.home, self.app.path, self.app.bot, self.app.rooms = self.path.parent, self.path, '999', ['10', '20']
        self.app.timeline = timeline.Timeline(self.app)
        self.add('这句等会要撤回', uid='102')
        self.step()
        lock = sqlite3.connect(self.path, isolation_level=None)
        self.addCleanup(lock.close)
        lock.execute('BEGIN IMMEDIATE')
        self.app.timeline.notice(dict(post_type='notice', notice_type='group_recall', self_id='999', group_id='10',
                                      user_id='102', operator_id='102', message_id='1', time=int(self.now)))
        lock.execute('ROLLBACK')
        self.assertTrue(self.app.timeline._pending_recalls)
        self.add('路过')
        self.step()
        self.assertEqual(self.db.execute("SELECT body FROM lines WHERE mid='1'").fetchone(), ('',))
        self.assertFalse(self.app.timeline._pending_recalls)

    def test_a_silent_group_is_cleaned_up_too(self):
        for mid, room, body in (('a', '20', '很久以前'), ('b', '20', '后来'), ('c', '30', '取消选择的群'), ('d', '10', '在聊')):
            self.db.execute("INSERT INTO lines VALUES(NULL,?,?,'p1',?,?,'s','human','direct')", (room, mid, body, int(self.now)))
        self.db.commit()
        self.now += 31*86400
        self.add('路过')
        self.step()
        # Deselecting a group keeps its memories, the workbench says so. The newest line keeps the numbering.
        self.assertEqual(self.db.execute("SELECT mid FROM lines ORDER BY seq").fetchall(), [('c',), ('d',), ('1',)])
        # The clock was a month ahead and is set right.
        self.now -= 31*86400
        for mid, room, age in (('e', '20', 31*86400), ('f', '10', 0)):
            self.db.execute("INSERT INTO lines VALUES(NULL,?,?,'p1','样例',?,'s','human','direct')", (room, mid, int(self.now)-age))
        self.db.commit()
        self.add('路过')
        self.step()
        self.assertFalse(self.db.execute("SELECT 1 FROM lines WHERE mid='e'").fetchall())

    def test_a_photo_in_passing_goes_out_smaller(self):
        from luo import preview_image
        self.enterContext(patch.object(preview_image, 'glimpse', lambda uri: 'small'))
        uri = 'data:image/png;base64,'+self.PIXEL
        picture = [dict(type='image', data=dict(file='base64://'+self.PIXEL))]
        def more():
            self.add(picture, uid='102')
            self.step()
        self.glance(dict(say=[]), before=more)
        self.assertEqual(self.calls[-1][2], ['small'])
        self.now += 60
        self.add(picture, uid='103')
        self.add('大肥鱼，看看这张', uid='103')
        self.script.append(dict(say=['看到了']))
        self.drain()
        self.assertIn(uri, self.calls[-1][2])
        # The small one stays where it was first sent. The one she is asked about comes in full.
        self.assertEqual(self.calls[-1][2].count('small'), 1)
