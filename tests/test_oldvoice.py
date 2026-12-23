import hashlib
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

from private_permissions import set_shared_read
from luo import agent_loop, controls, engine, rhythm, tone, turns, voice, voice_lines


class OldVoice(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(':memory:')
        self.addCleanup(self.db.close)
        self.now = 1780290000
        self.model = Mock()
        self.model.generate.return_value = dict(move='react', text='风筝跑了')
        self.bot = engine.Engine(self.db, engine.Config('900', frozenset({'10'}),
                                 name='bot', persona='fixture', adapt=False), self.model)
        self.bot.controls['writer'] = False  # Frozen single-call prompts.
        rhythm.set_schedule(self.db, [('00:00','chat')])

    def hear(self):
        result = self.bot.hear(dict(group_id='10', self_id='900', user_id='101',
                                    message_id='22', message='bot，风好大'), self.now)
        self.assertEqual(result['text'], '风筝跑了')
        return result, *self.model.generate.call_args.args[:2]

    def test_off(self):
        old = dict(controls.DEFAULTS)
        old.pop('oldvoice')
        self.assertTrue(controls.validate(old)['oldvoice'])
        with self.assertRaises(ValueError):
            controls.validate(dict(old, oldvoice=1))
        self.bot.controls['oldvoice'] = False
        _, system, ctx = self.hear()
        self.assertNotIn('voice_lines', ctx)
        self.assertNotIn('length_hint', ctx)
        guides = '\n'+turns.MISSING_IMAGE_GUIDE+'\n'+turns.THREAD_GUIDE+agent_loop.capabilities()
        self.assertTrue(system.endswith(guides))
        # Frozen before the oldvoice change, with and without curiosity.
        for prompt, digest in [
            (system.removesuffix(guides), '8a02fc1af58902fb6917fb2baf57d32f45ad5cc85da9ebe03cf0932ebf4203ed'),
            (voice.prompt('bot','fixture'), 'dc3d815078281f161edae275d2e654ab9280a37867be8dc03484f787b5830423')]:
            self.assertEqual(hashlib.sha256(prompt.encode()).hexdigest(), digest)

    def test_group_and_note(self):
        result, system, ctx = self.hear()
        self.assertIn(voice.OLD_STYLE, system)
        for part in (*voice.TONE_RULES.strip().splitlines(), '争论时一轮','带细节的反例',
                     '讨论久了','留气口','例外给别人反驳','本次新增论据'):
            self.assertNotIn(part, system)
        for part in ('别换个说法复读旧论据','普通反应、接梗和应声','tool_need','moderation_choices',
                     'original_count','quote 布尔值','sticker_mood','public_index','share 只用于',
                     'room_facts','initiative','只输出一个 JSON','can_ask',turns.THREAD_GUIDE,
                     turns.MISSING_IMAGE_GUIDE):
            self.assertIn(part, system)
        self.assertEqual(ctx['voice_lines'], [])
        self.assertEqual(ctx['length_hint'], 12)
        self.assertTrue(self.bot.claim(result['token'], self.now))
        self.bot.settle(result['token'], '23', self.now)
        self.assertEqual(self.db.execute('SELECT move,topic,point,stance FROM notes').fetchone(),
                         ('react','','',''))

    def test_style_without_tone_review(self):
        self.bot.controls['tone'] = False
        _, system, ctx = self.hear()
        self.assertIn(voice.OLD_STYLE,system)
        self.assertIn('length_hint',ctx)
        self.assertNotIn(voice.TONE_RULES,system)

    def test_seed(self):
        with tempfile.TemporaryDirectory() as folder:
            home = Path(folder)
            path = home/'voice-lines.json'
            self.assertEqual(voice_lines.seed(home), [])
            for value in ('{', '[]', '{"v":true,"lines":["abc"]}', '{"v":2,"lines":[]}',
                          *[json.dumps(dict(v=1,lines=x)) for x in (['山'*41],['河']*81,[4],[' '],'ab')]):
                path.write_text(value)
                path.chmod(0o600)
                self.assertEqual(voice_lines.seed(home), [])
            lines = ['山'*40] + ['风车'+str(i) for i in range(79)]
            path.write_text(json.dumps(dict(v=1,lines=lines)))
            self.assertEqual(voice_lines.seed(home), lines)
            self.assertEqual(len(voice_lines.context(self.db,'10',self.now,'UTC',home,{})['voice_lines']),30)
            self.insert('纸船')
            self.insert('风车')
            path.write_text(json.dumps(dict(v=1,lines=['风车','风车'])))
            mixed = voice_lines.context(self.db,'10',self.now,'UTC',home,{})
            self.assertEqual(mixed['voice_lines'], ['风车','纸船'])
            set_shared_read(path, True)
            self.assertEqual(voice_lines.seed(home), [])

    def insert(self, body, n=4, room='10', side='human', age=1):
        self.db.executemany('INSERT INTO lines(room,speaker,body,ts,side) VALUES(?,?,?,?,?)',
                            [(room,str(i),body,self.now-age,side) for i in range(n)])

    def test_filters(self):
        for body in ('啊','长'*15,'https://a.cn','www.a.cn','a.co','@云','[CQ:face,id=2]',
                     '１２３','[QQ表情 · 风]','[表情]','[图片未读取]'):
            self.insert(body)
        self.insert('风吹',3)
        self.insert('风吹',3)
        self.insert('风吹',5,room='11')
        self.insert('风吹',5,side='self')
        self.insert('风吹',5,age=30*86400+1)
        self.insert('纸船')
        self.insert('雨'*14,5)
        self.assertEqual(voice_lines.room_lines(self.db,'10',self.now), ['雨'*14,'纸船'])

    def test_daily(self):
        for i in range(26):
            self.insert('纸鸢'+str(i), 4+i)
        cache = {}
        def sample(now, cache):
            return voice_lines.context(self.db,'10',now,'UTC',None,cache)['voice_lines']
        first = sample(self.now,cache)
        self.assertEqual(len(first),25)
        self.assertNotIn('纸鸢0',first)
        self.assertEqual(first,sample(self.now,{}))
        self.insert('新风车',32)
        self.assertEqual(first,sample(self.now+1,cache))
        self.assertIn('新风车',sample(self.now+86400,cache))

    def test_hint(self):
        for median, expected in [(1,8),(9,14),(24,20)]:
            self.db.execute('INSERT OR REPLACE INTO style_samples VALUES(?,?,?,?,?,?)',
                            ('10',self.now,20,median,0,0))
            ctx = voice_lines.context(self.db,'10',self.now,'UTC',None,{})
            self.assertEqual(ctx['length_hint'],expected)
            self.assertFalse(tone.check('云'*expected,ctx))
            self.assertEqual(tone.check('云'*(expected+1),ctx),[tone.LENGTH])
