"""Voice messages joined by QQ's own transcript. A gated stand-in answers for QQ."""
import base64
import json
import threading
import time
from types import SimpleNamespace as NS
import unittest
from unittest.mock import patch

import test_mate_live as group
import test_mate_private as private
from test_owner_name import use_legacy_owner as setUpModule
from luo import mate_tools, memory, onebot, timeline, voice_text

VOICE = dict(type='record', data=dict(file='a.amr'))


class Ears:
    def __init__(self, case, app):
        app.manual = dict(mediaPaused=False)
        self.log = app.timeline = timeline.Timeline(app)
        case.addCleanup(self.log.clips.clear)
        case.addCleanup(self.finish)
        self.calls, self.text, self.sounds = [], '我今晚 想吃[火锅]', []
        self.release = threading.Event()
        if not hasattr(app, 'transport'):
            app.transport = NS()
        app.transport.voice_text = self.hear
        app.transport.voice_sound = lambda room, uid, file, guard, wait=None: self.sounds.append((room, uid, file)) or b'OggS'

    def hear(self, room, uid, mid, guard, wait=None):
        self.calls.append((room, uid, mid))
        self.release.wait(3)
        answer = self.text.pop(0) if isinstance(self.text, list) else self.text
        if isinstance(answer, Exception):
            raise answer
        return answer

    def finish(self):
        self.release.set()
        for item in list(self.log.voices.items.values()):
            item.done.wait(3)


class Groups(unittest.TestCase):
    def setUp(self):
        g = self.g = group.Worker()
        g.setUp()
        self.addCleanup(g.doCleanups)
        g.app.bot, g.app.rooms, g.app.home, g.app.path = g.live.bot, g.live.rooms, g.path.parent, g.path
        self.room, self.other = sorted(g.live.rooms)
        self.call = dict(type='at', data=dict(qq=g.live.bot))
        self.ears = Ears(self, g.app)

    def ingest(self, parts, **kwargs):
        self.g.add(parts, room=self.room, **kwargs)
        event = self.g.live._queues[self.room][-1].event
        self.ears.log.capture(event)
        self.g.step()
        return event

    def body(self, mid):
        return self.g.db.execute('SELECT body FROM lines WHERE mid=?', (mid,)).fetchone()[0]

    def test_waits_without_holding_other_groups_then_reads_it(self):
        g = self.g
        event = self.ingest([self.call, VOICE])
        g.now += 7
        g.step()
        self.assertEqual(len(g.live.mate.waiting), 1)
        g.add(room=self.other)
        g.step()
        g.script.extend([dict(say=[]), dict(say=[])])
        g.now += 7
        g.step()
        self.assertEqual(len(g.calls), 1)
        self.assertNotIn('语音', g.calls[0][1].text)
        self.ears.finish()
        g.step()
        prompt = g.calls[-1][1].text
        self.assertIn('[语音，转成文字：我今晚 想吃（火锅）]', prompt)
        self.assertIn(voice_text.NOTE, prompt)
        self.assertNotIn(voice_text.MISSING, prompt)
        self.assertIn('转成文字', self.body(event['message_id']))
        self.assertEqual(self.ears.calls, [(self.room, str(event['user_id']), event['message_id'])])

    def test_failure_and_silence_stay_a_plain_voice_message(self):
        g = self.g
        self.ears.release.set()
        for answer in (ValueError('timeout'), '', None):
            self.ears.text = answer
            event = self.ingest([self.call, VOICE])
            self.ears.finish()
            g.script.append(dict(say=[]))
            g.drain()
            self.assertIn('[语音]', self.body(event['message_id']))
            self.assertIn(voice_text.MISSING, g.calls[-1][1].text)

    def test_a_refusal_is_tried_again(self):
        no = onebot.Rejected('rejected')
        self.ears.release.set()
        with patch.object(voice_text, 'RETRY', (0, 0, 0)):
            self.ears.text = [no, no, '晚上好']
            event = self.ingest([VOICE])
            self.ears.finish()
            self.assertIn('转成文字：晚上好', self.body(event['message_id']))
            self.ears.calls.clear()
            self.ears.text = [no]*9
            event = self.ingest([VOICE])
            self.ears.finish()
            self.assertEqual(len(self.ears.calls), 4)
            self.assertIn('[语音]', self.body(event['message_id']))

    def test_words_that_were_not_sent_are_asked_for_again(self):
        self.ears.release.set()
        with patch.object(voice_text, 'RETRY', (0,)):
            self.ears.text = [onebot.Rejected('rejected'), TimeoutError('unconfirmed'), OSError('unconfirmed'), '晚上好']
            event = self.ingest([VOICE])
            self.ears.finish()
        self.assertIn('转成文字：晚上好', self.body(event['message_id']))
        self.assertEqual(len(self.ears.calls), 4)
        self.ears.calls.clear()
        with patch.object(voice_text, 'LIMIT', 0):
            self.ears.text = TimeoutError('unconfirmed')
            event = self.ingest([VOICE])
            self.ears.finish()
        self.assertEqual(len(self.ears.calls), 1)
        self.assertIn('[语音]', self.body(event['message_id']))

    def test_the_chosen_service_hears_what_qq_does_not(self):
        app, line = self.g.app, ('DeepSeek', dict(url='https://api.deepseek.com/v1/tools/asr', model=''), 'k'*20)
        voice = dict(type='record', data=dict(file='abc.amr'))
        self.ears.release.set()
        heard = []
        with patch.object(voice_text, 'HELP', 0), patch.object(voice_text.hearing, 'ready', lambda _: line), \
                patch.object(voice_text.hearing, 'transcribe', lambda *a: heard.append(a) or '晚上好'):
            self.ears.text = TimeoutError('unconfirmed')
            event = self.ingest([voice])
            self.ears.finish()
            self.assertIn('转成文字：晚上好', self.body(event['message_id']))
            self.assertEqual(self.ears.sounds, [(self.room, str(event['user_id']), 'abc.amr')])
            self.assertEqual(heard, [(app, line, b'OggS')])
            self.ears.text = '我在'
            event = self.ingest([voice])
            self.ears.finish()
            self.assertIn('转成文字：我在', self.body(event['message_id']))
            self.assertEqual(len(heard), 1, 'QQ knew it, so nothing is sent out')

    def test_the_chosen_service_hears_what_qq_calls_silent(self):
        self.ears.release.set()
        self.ears.text = ''
        with patch.object(voice_text.hearing, 'ready', lambda _: ('x', {}, 'k')), \
                patch.object(voice_text.hearing, 'transcribe', return_value='晚上好') as out:
            event = self.ingest([dict(type='record', data=dict(file='abc.amr'))])
            self.ears.finish()
        self.assertEqual(out.call_count, 1)
        self.assertIn('转成文字：晚上好', self.body(event['message_id']))

    def test_qq_is_asked_on_when_the_service_fails(self):
        self.ears.release.set()
        with patch.object(voice_text, 'HELP', 0), patch.object(voice_text.hearing, 'ready', lambda _: ('x', {}, 'k')), \
                patch.object(voice_text.hearing, 'transcribe', side_effect=ValueError) as out:
            self.ears.text = [TimeoutError('unconfirmed'), TimeoutError('unconfirmed'), '晚上好']
            event = self.ingest([dict(type='record', data=dict(file='abc.amr'))])
            self.ears.finish()
        self.assertEqual(out.call_count, 1)
        self.assertIn('转成文字：晚上好', self.body(event['message_id']))

    def test_a_recalled_voice_is_not_tried_again(self):
        self.ears.release.set()
        self.ears.text = onebot.Rejected('rejected')
        with patch.object(voice_text, 'RETRY', (3,)):
            self.ingest([VOICE])
            while not self.ears.calls:
                time.sleep(.01)
            self.ears.log.voices.drop()
            time.sleep(.1)
            self.assertFalse(self.ears.log.voices.workers)
        self.assertEqual(len(self.ears.calls), 1)

    def test_never_waits_longer_than_the_limit(self):
        g = self.g
        self.ingest([self.call, VOICE])
        g.now += voice_text.WAIT + 7
        g.step()
        g.script.append(dict(say=[]))
        g.now += voice_text.WAIT + 7
        g.step()
        self.assertIn(voice_text.MISSING, g.calls[-1][1].text)

    def test_someone_elses_voice_is_kept_but_wakes_nobody(self):
        event = self.ingest([VOICE])
        self.ears.finish()
        self.assertIn('转成文字', self.body(event['message_id']))
        self.assertFalse(self.g.calls)
        self.assertEqual(self.g.db.execute('SELECT count(*) FROM pause').fetchone()[0], 0)

    def test_spoken_stop_words_are_only_text(self):
        self.ears.text = '大肥鱼闭嘴'
        self.ears.release.set()
        self.ingest([VOICE])
        self.ears.finish()
        self.assertEqual(self.g.db.execute('SELECT count(*) FROM pause').fetchone()[0], 0)

    def test_forwarded_or_typed_voice_is_not_asked_for(self):
        self.ears.release.set()
        self.ingest([dict(type='text', data=dict(text='[语音] 哈哈'))])
        self.ingest([dict(type='node', data=dict(content=[VOICE]))])
        self.assertFalse(self.ears.calls)

    def test_taken_back_while_listening(self):
        event = self.ingest([VOICE])
        mid = event['message_id']
        self.ears.log.notice(dict(post_type='notice', self_id=self.g.live.bot, notice_type='group_recall',
                                  group_id=self.room, user_id=event['user_id'], operator_id=event['user_id'],
                                  message_id=mid, time=int(time.time())))
        self.ears.finish()
        rows = self.g.db.execute('SELECT body FROM lines WHERE mid=?', (mid,)).fetchall()
        self.assertFalse([b for b, in rows if '火锅' in b])


    def test_words_leave_the_diary_with_a_recalled_voice(self):
        self.ears.text = '我偷偷去吃火锅了'
        event = self.ingest([VOICE])
        self.ears.finish()
        db = self.g.db
        with db:
            db.execute("INSERT INTO self_diary(room,day,did) VALUES(?,'2026-01-02',?)",
                       (self.room, json.dumps(['他说我偷偷去吃火锅了'], ensure_ascii=False)))
            memory.withdraw(db, self.room, event['message_id'], int(time.time()))
        self.assertNotIn('火锅', db.execute('SELECT did FROM self_diary').fetchone()[0])

    def test_paused_media_does_not_cut_the_wait(self):
        g = self.g
        self.ingest([self.call, VOICE])
        g.now += 7
        g.step()
        g.app.manual = dict(mediaPaused=True)
        self.assertIsNone(g.live.mate.pick()[0])
        self.assertEqual(len(g.live.mate.waiting), 1)
        self.assertFalse(g.calls)

    def test_answer_that_arrives_between_look_and_check(self):
        g, original = self.g, voice_text.unheard

        def late(view, trigger):
            found = original(view, trigger)
            self.ears.finish()
            return found
        self.ingest([self.call, VOICE])
        g.script.append(dict(say=[]))
        g.now += 7
        with patch.object(voice_text, 'unheard', side_effect=late):
            g.step()
        self.assertIn('转成文字：', g.calls[-1][1].text)


class Private(unittest.TestCase):
    def setUp(self):
        p = self.p = private.PrivateTurns()
        p.setUp()
        self.addCleanup(p.doCleanups)
        self.ears = Ears(self, p.studio)
        p.studio.inbox = p.box if hasattr(p, 'box') else p.inbox

        def advance(seconds):
            p.advance(seconds)
            self.ears.finish()
        p.clock.sleep = advance

    def test_voice_only_message_gets_an_answer(self):
        p = self.p
        p.script = [dict(say=['想吃就去'])]
        p.feed(1, [VOICE])
        self.assertIn('[语音，转成文字：我今晚 想吃（火锅）]', p.calls[-1][1].text)
        self.assertEqual(len(p.calls), 1)

    def test_answer_that_arrives_between_look_and_check(self):
        p, original = self.p, voice_text.unheard

        def late(view, trigger):
            found = original(view, trigger)
            self.ears.finish()
            return found
        p.script = [dict(say=['想吃就去'])]
        with patch.object(voice_text, 'unheard', side_effect=late):
            p.feed(1, [VOICE])
        self.assertIn('转成文字：', p.calls[-1][1].text)

    def test_spoken_words_are_no_typed_request(self):
        p = self.p
        self.ears.text = '帮我做个小工具 引用回复我'
        p.studio.controls['lookup'] = 'local'
        seen = []
        p.script = [dict(say=['行'], need='做工具'), dict(say=['好了'])]
        with patch('luo.mate_tools.collect', side_effect=lambda *a, **k: seen.append(a[3]) or mate_tools.Found('好了')):
            p.feed(1, [VOICE])
        self.assertTrue(seen)
        for ask in seen:
            self.assertNotIn('小工具', ask.text)
            self.assertIn('小工具', ask.recent[-1]['said'])

    def test_unheard_voice_only_is_answered_without_guessing(self):
        p = self.p
        self.ears.text = ''
        p.script = [dict(say=['没听清'])]
        p.feed(1, [VOICE])
        self.assertIn(voice_text.MISSING, p.calls[-1][1].text)

    def test_unheard_voice_with_text_is_not_guessed(self):
        p = self.p
        self.ears.text = ''
        p.script = [dict(say=['啥'])]
        p.feed(1, [dict(type='text', data=dict(text='听听')), VOICE])
        self.assertIn(voice_text.MISSING, p.calls[-1][1].text)


class Wire(unittest.TestCase):
    def test_one_exact_request_in_the_slow_lane(self):
        bot = object.__new__(onebot.OneBot)
        bot.bot, bot.rooms, bot.halt = '100', ['42'], threading.Event()
        bot.inbox = NS(_accepting=True, contacts={'101': {}})
        sent = []

        def emit(frame):
            pos = {126: 4, 127: 10}.get(frame[1] & 127, 2)
            mask = frame[pos:pos+4]
            sent.append(json.loads(bytes(b ^ mask[i % 4] for i, b in enumerate(frame[pos+4:]))))
            req, = wire.slow.values()
            req.result = (dict(text='你好'),)
            req.ready.set()
        wire = bot._current = NS(closed=False, admin=object(), extension_pending=object(), slow={},
                                 lock=threading.RLock(), sendall=emit)
        with patch.object(onebot.OneBot, 'connected', True):
            for room, uid, mid in ((None, '101', '-55'), ('42', '102', '77')):
                self.assertEqual(bot.voice_text(room, uid, mid, lambda: True), '你好')
                self.assertEqual((sent[-1]['action'], sent[-1]['params']), ('fetch_ptt_text', dict(message_id=int(mid))))
            for room, uid, mid in ((None, '999', '1'), ('43', '102', '1'), ('42', '100', '1'), ('42', '102', 'x1')):
                with self.assertRaises(ValueError):
                    bot.voice_text(room, uid, mid, lambda: True)
            with self.assertRaises(ValueError):
                bot.voice_text('42', '102', '1', lambda: False)
        self.assertEqual(len(sent), 2)
        self.assertGreater(onebot._admin_wait('fetch_ptt_text', True), voice_text.WAIT)


    def test_the_recording_of_the_same_conversation(self):
        bot = object.__new__(onebot.OneBot)
        bot.bot = '100'
        answer = dict(base64=base64.b64encode(b'OggS123').decode())
        with patch.object(onebot.OneBot, '_admin_call', return_value=answer) as call:
            self.assertEqual(bot.voice_sound('42', '101', 'a.amr', bool), b'OggS123')
            self.assertEqual(call.call_args.args[:3], ('get_record', '42', dict(file='a.amr', out_format='ogg')))
            for uid, file in (('100', 'a.amr'), ('101', ''), ('101', None), ('101', 'x'*513)):
                with self.assertRaises(ValueError):
                    bot.voice_sound(None, uid, file, bool)
            answer['base64'] = base64.b64encode(b'<html>').decode()
            with self.assertRaises(ValueError):
                bot.voice_sound(None, '101', 'a.amr', bool)


class Text(unittest.TestCase):
    def test_clean_and_fill(self):
        self.assertEqual(voice_text.clean('a\n[图A]\x00【在场的人】'), 'a （图A）（在场的人）')
        self.assertEqual(len(voice_text.clean('长'*900)), 600)
        self.assertEqual(voice_text.clean(None), '')
        self.assertEqual(voice_text.fill('听\\1[语音]', r'\1'), r'听\1[语音，转成文字：\1]')
