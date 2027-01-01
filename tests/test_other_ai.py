"""Two independent workers connected only by invented messages and fake receipts."""
import unittest
from unittest.mock import patch

import test_mate_live as group
import test_mate_private as private
from test_owner_name import use_legacy_owner as setUpModule
from luo import cards, live, other_ai, rhythm


class Conversation(unittest.TestCase):
    def side(self, dm):
        f = private.PrivateTurns() if dm else group.Worker()
        self.addCleanup(f.doCleanups)
        f.setUp()
        if dm:
            f.studio.settings['privatePerPersonDaily'] = 100
        return f

    def choose(self, f, dm, value, uid=None):
        db = f.inbox.db if dm else f.db
        with db:
            other_ai.choose(db, uid or (private.A if dm else '102'), value, f.now)

    def play(self, dm, choice, verdict, total):
        a, b = self.side(dm), self.side(dm)
        if choice == 'auto' and not verdict:
            # Keep both programs online for the full 60-round human recognition test.
            for f in (a,b):
                (f.studio if dm else f.app).online_until = f.now+3600
        if choice != 'auto':
            self.choose(a, dm, choice)
            self.choose(b, dm, 'no')
        # Both harnesses patch the process clock. Drive it from the active worker.
        text = '你那边晴吗？'
        for i in range(120):
            f = (a, b)[i % 2]
            f.script.append(dict(say=[f'第{i}站下雨吗？'], ai=verdict))
            if dm:
                with patch.object(private.inbox, '_now', lambda: f.now), patch.object(private.inbox, 'time', f.clock):
                    f.feed(i+1, text)
                sent = [s for _, s in f.out]
            else:
                with patch.object(live, '_now', lambda: int(f.now)), patch.object(live.time, 'time', lambda: f.now), \
                        patch.object(live.time, 'monotonic', lambda: f.now):
                    f.add(('[CQ:at,qq=999]' if i < 2 else '')+text, '102')
                    f.drain()
                sent = f.texts()
            if len(sent) <= i//2:
                break
            text = sent[-1]
        self.assertEqual((len(a.calls), len(b.calls)), total)
        for f, n in zip((a,b), total):
            self.assertEqual(len(f.out if dm else f.sent), n)
            checks = [i for i, (_, p, _) in enumerate(f.calls, 1) if '每次都接得很快' in p.reminder]
            self.assertEqual(checks, [] if choice != 'auto' else [7,13] if verdict else [7])
            # Nobody has to be an AI for this one, and it never decides for her.
            longs = [i for i, (_, p, _) in enumerate(f.calls, 1) if '一回二十多次' in p.reminder]
            self.assertEqual(longs, [] if choice != 'auto' or verdict else list(range(21, n+1)))
            self.assertTrue(all('"ai"' not in system for system, _, _ in f.calls))
            if choice == 'auto':
                old, new = [call[1] for call in f.calls[5:7]]
                self.assertEqual(new.parts[:-1], old.parts)
                self.assertNotIn('"ai"', f.calls[7][1].text+f.calls[7][1].reminder)

    def test_group_yes(self):
        self.play(False, 'yes', True, (1,1))

    def test_private_yes(self):
        self.play(True, 'yes', True, (1,1))

    def test_group_auto(self):
        self.play(False, 'auto', True, (13,13))

    def test_private_auto(self):
        self.play(True, 'auto', True, (13,13))

    def test_group_fast_person(self):
        self.play(False, 'auto', False, (60,60))

    def test_private_fast_person(self):
        self.play(True, 'auto', False, (60,60))

    def test_shared_round_and_human_quote(self):
        f = self.side(False)
        for uid in ('102','103','104'):
            self.choose(f, False, 'yes', uid)
        f.script.extend(dict(say=[s]) for s in ('先说好','听到了'))
        for uid in ('102','103','104'):
            f.add(uid=uid)
            f.drain()
        self.assertEqual(f.texts(), ['先说好'])
        f.add('[CQ:reply,id=2]好像是这样', '105')
        f.add(uid='103')
        f.drain()
        self.assertEqual(f.texts(), ['先说好'])
        f.add(uid='104')
        f.add(uid='105')
        f.drain()
        self.assertIn('听到了', f.texts())
        self.assertIsNone(rhythm.closeness(f.db, '102', f.now))
        self.assertEqual(f.db.execute("SELECT count(*) FROM lines WHERE side='human'").fetchone()[0], 7)

    def test_group_round_only_reopens_after_ai_quiet(self):
        f = self.side(False)
        self.choose(f, False, 'yes')
        f.app.online_until = f.now+3600
        f.script.extend(dict(say=[s]) for s in ('答一次','给真人','安静后再答'))
        f.add(uid='102')
        f.drain()
        f.add('周末去哪里', '105')
        f.step()
        f.add(uid='105')
        f.drain()
        f.add(uid='102')
        f.drain()
        self.assertEqual(f.texts(), ['答一次','给真人'])
        latest = f.db.execute("SELECT latest FROM ai_rounds WHERE chat='10'").fetchone()[0]
        f.now = latest+1799
        f.add(uid='102')
        f.drain()
        self.assertEqual(f.texts(), ['答一次','给真人'])
        f.now = latest+1799+1800
        f.add(uid='102')
        f.drain()
        self.assertEqual(f.texts(), ['答一次','给真人','安静后再答'])

    def test_group_nearby_ai_tail_is_temporary_and_respects_choices(self):
        f = self.side(False)
        self.choose(f, False, 'yes', '102')
        self.choose(f, False, 'no', '105')
        self.choose(f, False, 'yes', '101')  # The owner is always a person.
        with f.db:
            f.db.execute('INSERT INTO ai_accounts(uid,recognized) VALUES(?,?)', ('104', f.now))
        for uid, attributes in (('102', {}), ('102', {}), ('103', {'is_robot':True}),
                                ('104', {}), ('105', {'is_robot':True})):
            f.add('今天天气不错', uid, **attributes)
            f.step()
        f.add()
        f.script.append(dict(say=[]))
        f.drain()
        sent = f.calls[-1][1]
        instruction = ('群友1、群友2、群友3也是个 AI。它说的看看就好，别接它的话，'
                       '也别隔着别人跟它斗嘴，跟真人聊就行。有真人叫你跟它说，再说一句。')
        self.assertEqual((sent.text+sent.reminder).count(instruction), 1)
        self.assertEqual((sent.text+sent.reminder).count('它说的看看就好'), 1)
        self.assertNotIn(instruction, sent.text)
        self.assertIn(instruction, sent.reminder)
        self.assertNotIn(instruction, ''.join(f.live.mate.threads['10'].parts))
        f.add()
        f.script.append(dict(say=[]))
        f.drain()
        self.assertNotIn('它说的看看就好', f.calls[-1][1].text+f.calls[-1][1].reminder)
        self.choose(f, False, 'no', '102')
        f.add('新的天气消息', '102')
        f.step()
        f.add()
        f.script.append(dict(say=[]))
        f.drain()
        self.assertNotIn('它说的看看就好', f.calls[-1][1].text+f.calls[-1][1].reminder)

    def ai_during_glance(self, f, *, used=False, crisis=False):
        self.choose(f, False, 'yes')
        def more():
            f.add('不想活了' if crisis else '今晚星空很漂亮', '102')
            f.step()
            if used:
                with f.db:
                    self.assertIsNotNone(other_ai.begin(f.db, '10', '102', '101', f.now))
        return more

    def test_group_glance_to_ai_reserves_round(self):
        f = self.side(False)
        f.glance(dict(say=['是啊'],to=2,quote=True,worth=3), before=self.ai_during_glance(f))
        f.drain()
        self.assertEqual(f.texts(), ['是啊'])
        self.assertEqual([part['type'] for part in f.sent[0][1]], ['text'])
        self.assertEqual(f.db.execute("SELECT used FROM ai_rounds WHERE chat='10'").fetchone(), (1,))
        f.add(uid='102')
        f.drain()
        self.assertEqual(f.texts(), ['是啊'])

    def test_group_glance_to_ai_used_passes(self):
        f = self.side(False)
        f.glance(dict(say=['又接上了'],to=2,quote=True,worth=3), before=self.ai_during_glance(f, used=True))
        f.drain()
        self.assertEqual(f.sent, [])
        self.assertEqual(len(f.calls), 1)
        log = f.db.execute('SELECT summary FROM lookup_log').fetchone()[0]
        self.assertIn('又是跟 AI 接话，忍住了', log)
        self.assertIn('没说', log)

    def test_group_addressed_can_answer_ai_even_when_used(self):
        f = self.side(False)
        self.choose(f, False, 'yes')
        f.add('今晚星空很漂亮', '102')
        f.step()
        with f.db:
            self.assertIsNotNone(other_ai.begin(f.db, '10', '102', '101', f.now))
        f.add('大肥鱼，和它说一句')
        f.script.append(dict(say=['是啊'],to=1,quote=True))
        f.drain()
        self.assertEqual(f.texts(), ['是啊'])
        self.assertEqual([part['type'] for part in f.sent[0][1]], ['text'])
        self.assertEqual(f.db.execute("SELECT used FROM ai_rounds WHERE chat='10'").fetchone(), (1,))

    def test_group_crisis_can_answer_ai_even_when_used(self):
        f = self.side(False)
        f.glance(dict(say=['先休息一下'],to=2,quote=True,worth=0),
                 before=self.ai_during_glance(f, used=True, crisis=True))
        f.drain()
        self.assertEqual(f.texts(), ['先休息一下'])
        self.assertEqual(f.db.execute("SELECT used FROM ai_rounds WHERE chat='10'").fetchone(), (1,))

    def test_group_ai_evidence_excluded_even_after_switch(self):
        f = self.side(False)
        self.choose(f, False, 'yes')
        f.app.controls['background'] = True
        f.script.append(dict(say=[]))
        f.add('大肥鱼，我喜欢折纸，以后叫我蓝莓', '102')
        f.drain()
        self.choose(f, False, 'no')
        cards.compose(f.db, '10', f.now, lambda *_: self.fail('unexpected diary or card request'))
        self.assertFalse(f.db.execute("SELECT 1 FROM biography WHERE uid='102'").fetchone())
        self.assertFalse(f.live.mate.attention._rooms['10'].chains)

    def test_restart_failure_and_exact_gap(self):
        f = self.side(True)
        self.choose(f, True, 'yes')
        f.script.extend([dict(say=['好']), dict(say=['再见','晚安'])])
        f.receipts.append(('failed',''))
        f.feed(1, '以后叫我松子')
        f.end()
        f.start()
        f.advance(1799-f.seconds)
        f.feed(2)
        self.assertEqual(len(f.calls), 1)
        f.advance(3599-f.seconds)
        f.feed(3)
        self.assertEqual(len(f.calls), 2)
        self.assertEqual(len(f.out), 3)
        self.assertFalse(f.inbox._preferences(private.A))

    def test_group_choice_during_call(self):
        f = self.side(False)
        def switch():
            self.choose(f, False, 'yes')
            return dict(say=['不应发出'], ai=False)
        f.script.append(switch)
        for _ in range(2):
            f.add(uid='102')
            f.drain()
        self.assertEqual((len(f.calls), f.sent), (1, []))

    def test_private_choice_during_call(self):
        f = self.side(True)
        def switch():
            self.choose(f, True, 'yes')
            return dict(say=['不应发出'], ai=False)
        f.script.append(switch)
        f.feed(1)
        f.feed(2, '改成真人')
        self.assertEqual((len(f.calls), f.out), (1, []))
        self.assertEqual(other_ai.detail(f.inbox.db, private.A)['choice'], 'yes')

    def test_qq_mark_override(self):
        f = self.side(True)
        self.assertFalse(f.inbox.submit(f.packet(is_bot=True), 1))
        self.choose(f, True, 'no')
        f.script.append(dict(say=['知道了']))
        f.feed(2, is_bot=True)
        self.assertEqual(len(f.out), 1)
        for extra in (dict(is_system=True), dict(is_replay=True), dict(sender=dict(user_id=private.B)),
                      dict(is_self=True), dict(anonymous={}), dict(sender_type='service')):
            self.assertFalse(f.inbox.submit(f.packet(mid='3', is_robot=True, **extra), 1))
        g = self.side(False)
        self.choose(g, False, 'no')
        g.script.append(dict(say=['可以']))
        g.add(uid='102', is_robot=True)
        g.drain()
        self.assertEqual(g.texts(), ['可以'])

    def test_ai_sticker_and_preferences_are_not_collected(self):
        from test_emoji_library import png
        from test_own_stickers import image
        f = self.side(True)
        album = f.stickers()
        self.choose(f, True, 'yes')
        f.script.append(dict(say=['看到了'], keep={'图A':'猫'}))
        f.feed(1, [image(png())])
        f.feed(2, '以后叫我小猫')
        self.assertEqual(f.out, [(private.A,'看到了')])
        self.assertEqual(album.page()['items'], [])
        self.assertFalse(f.inbox._preferences(private.A))

    def test_auto_recheck_and_cooldown(self):
        f = self.side(True)
        for i in range(13):
            f.script.append(dict(say=['转车吗？'], ai=True))
            f.feed(i+1)
        info = lambda: other_ai.detail(f.inbox.db, private.A)
        self.assertEqual(info()['by'], 'her')
        f.advance(1800)
        f.script.append(dict(say=['到站了'], ai=1))
        f.feed(14)
        self.assertLess(f.calls[-1][1].reminder.index('也是个 AI。'), f.calls[-1][1].reminder.index('每次都接得很快'))
        self.assertFalse(info()['is'])
        for i in range(15,23):
            f.script.append(dict(say=['收到'], ai=True))
            f.feed(i)
            self.assertNotIn('每次都接得很快', f.calls[-1][1].text+f.calls[-1][1].reminder)
        f.advance(86400)
        for i in range(23,30):
            f.script.append(dict(say=['收到']))
            f.feed(i)
        self.assertIn('每次都接得很快', f.calls[-1][1].reminder)
        self.assertFalse(info()['is'])

    def test_streak_interruption_recall_and_manual_choice(self):
        f = self.side(False)
        db = f.db
        def exchange(mid, delay=30, direct=True):
            with db:
                other_ai.incoming(db,'10','102','101',mid,f.now+delay,direct=direct)
                turn = other_ai.begin(db,'10','102','101',f.now+delay)
                f.now += delay
                turn.finish(db,f.now,True)
                return turn.check
        with db:
            for interrupt in ('late','other','recall','unclear'):
                for i in range(5):
                    self.assertFalse(exchange(str(i)))
                if interrupt=='other':
                    other_ai.incoming(db,'10','103','101','x',f.now,direct=True)
                elif interrupt=='recall':
                    other_ai.recalled(db,'10','3')
                self.assertFalse(exchange('end',31 if interrupt=='late' else 30,interrupt!='unclear'))
            for i in range(5):
                self.assertFalse(exchange(str(i)))
            other_ai.incoming(db,'10','102','101','6',f.now,direct=True)
            turn = other_ai.begin(db,'10','102','101',f.now)
            self.assertTrue(turn.check)
            self.choose(f, False, 'no')
            raw = dict(say=['好'],ai=True)
            turn.extract(raw)
            self.assertNotIn('ai',raw)
            turn.finish(db,f.now,True)
            self.assertEqual(other_ai.detail(db,'102')['choice'],'no')
            self.choose(f, False, 'auto')
            self.assertFalse(other_ai.detail(db,'102')['is'])

    def test_several_bubbles_are_one_exchange(self):
        """The other side often sends two or three short lines, some of them while she is still typing."""
        for dm in (False, True):
            for early in (False, True):
                with self.subTest(dm=dm, early=early):
                    f = self.side(dm)
                    db, chat, uid, mid = f.inbox.db if dm else f.db, 'chat', '102', iter(range(1, 99))
                    def say(at):
                        with db:
                            other_ai.incoming(db, chat, uid, '1', str(next(mid)), at, direct=True)
                    now, checks = f.now, []
                    say(now)
                    for _ in range(8):
                        with db:
                            turn = other_ai.begin(db, chat, uid, '1', now, mid=str(next(mid)))
                        checks.append(turn.check)
                        if early:
                            say(now+4)
                        with db:
                            turn.finish(db, now+6, True)
                        for at in ((7,) if early else (10, 12, 15)):
                            say(now+at)
                        now += 20
                    self.assertEqual(checks, [False]*6+[True, True])

    def test_only_words_said_while_she_typed(self):
        f = self.side(False)
        now, checks = f.now, []
        for i in range(8):
            with f.db:
                turn = other_ai.begin(f.db, 'chat', '102', '1', now, mid=str(i))
                checks.append(turn.check)
                other_ai.incoming(f.db, 'chat', '102', '1', str(i+1), now+3, direct=True)
                turn.finish(f.db, now+6, True)
            now += 8
        self.assertEqual(checks, [False]*6+[True, True])

    def test_silent_unknown_and_group_person_reopens(self):
        f = self.side(False)
        self.choose(f, False, 'yes')
        f.script.extend([dict(say=[]),dict(say=['我在']),dict(say=['接到了'])])
        for uid in ('102','102','105','102','102'):
            f.add(uid=uid)
            f.drain()
        self.assertEqual(f.texts(), ['我在'])
        self.assertEqual(len(f.calls),2)
        self.assertEqual(f.db.execute('SELECT count(*) FROM notes').fetchone()[0],1)
        p = self.side(True)
        self.choose(p, True, 'yes')
        p.receipts.append(('unknown',''))
        p.script.append(dict(say=['你好']))
        p.feed(1)
        p.feed(2)
        self.assertEqual(len(p.calls),1)

    def test_qq_auto_then_override_and_group_envelope(self):
        from luo import bridge
        f = self.side(False)
        f.add(uid='102',is_robot=True)
        f.drain()
        self.assertFalse(f.calls)
        self.assertEqual(other_ai.detail(f.db,'102')['by'],'qq')
        self.choose(f,False,'no')
        f.script.append(dict(say=['欢迎']))
        f.add(uid='102',sender=dict(user_id='102',role='bot'))
        f.drain()
        self.assertEqual(f.texts(),['欢迎'])
        raw = dict(post_type='message',message_type='group',self_id='999',group_id='10',
                   user_id='102',message_id='5',message='大肥鱼你好',is_bot=True)
        for override in (dict(user_id='999'),dict(sender=dict(user_id='103')),dict(anonymous={}),
                         dict(sub_type='system'),dict(echo='old'),dict(is_replay=True),dict(is_system=True)):
            self.assertIsNone(bridge.normalize(dict(raw,**override),'999',['10']))

    def test_one_group_round_for_mentions_and_same_batch(self):
        f = self.side(False)
        self.choose(f,False,'yes')
        f.script.extend(dict(say=[s]) for s in ('答一次','给真人','重开','又一次'))
        f.add(uid='102')
        f.drain()
        f.add(uid='105')
        f.add(uid='102')
        f.drain()
        self.assertEqual(f.texts(),['答一次','给真人'])
        self.assertNotIn('你俩很容易没完没了',f.calls[-1][1].text+f.calls[-1][1].reminder)
        self.assertIn('群友1也是个 AI。它说的看看就好',f.calls[-1][1].text+f.calls[-1][1].reminder)
        f.add(uid='102')
        f.drain()
        f.add('[CQ:at,qq=102]晚上好','106')
        f.add(uid='102')
        f.drain()
        self.assertEqual(f.texts(),['答一次','给真人'])
        self.assertIsNone(rhythm.closeness(f.db,'102',f.now))

    def test_provider_json_field_is_ephemeral(self):
        from luo import anthropic, model, mate, mate_thread, mate_private
        content = '{"say":["知道了"],"ai":true}'
        results = (model._answer(dict(choices=[dict(message=dict(content=content))])),
                   anthropic._answer(dict(type='message',role='assistant',stop_reason='end_turn',
                                          content=[dict(type='text',text=content)])))
        for thread, raw in zip((mate_thread.Thread, mate_private._Thread),results):
            turn = other_ai.Turn('10','102','101',False,True,0)
            saved = thread(parts=('同样的开始','这轮的话'))
            sent = mate.request(saved,mate.ai_tail(turn,'豆花'))
            self.assertEqual(saved.payload.text.encode(), '同样的开始这轮的话'.encode())
            self.assertEqual(sent.parts[0].encode(),saved.parts[0].encode())
            self.assertEqual(sent.text,''.join(sent.parts))
            self.assertEqual(sent.parts,saved.parts)
            self.assertIn('"ai": true',sent.reminder)
            turn.extract(raw)
            self.assertIs(turn.verdict,True)
            self.assertEqual(raw,dict(say=['知道了']))

    def test_recalled_sixth_exchange_and_old_auto_result(self):
        f = self.side(True)
        db = f.inbox.db
        for i in range(6):
            f.script.append(dict(say=['好']))
            f.feed(i+1)
        with db:
            chat = 'private:'+private.A
            other_ai.incoming(db,chat,private.A,private.OWNER,'7',f.now,direct=True)
            turn = other_ai.begin(db,chat,private.A,private.OWNER,f.now)
            self.assertTrue(turn.check)
            other_ai.recalled(db,chat,'7')
            turn.extract(dict(ai=True))
            turn.finish(db,f.now,True)
            self.assertEqual(db.execute('SELECT positive FROM ai_contacts').fetchone(),(0,))
        for i in range(13):
            f.script.append(dict(say=['好吗？'],ai=True))
            f.feed(i+8)
        self.assertEqual(other_ai.detail(db,private.A)['by'],'her')
        self.choose(f,True,'no')
        self.choose(f,True,'auto')
        self.assertFalse(other_ai.detail(db,private.A)['is'])
