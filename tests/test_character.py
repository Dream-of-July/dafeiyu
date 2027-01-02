"""Offline character migration, rendering and owner controls."""
import base64
from email.message import Message
from io import BytesIO
import json
import tempfile
from types import SimpleNamespace as NS
from unittest.mock import Mock, patch
import unittest
import zlib
from pathlib import Path

import test_mate_live
import test_private_inbox
from private_permissions import assert_private_file
from luo import attention, character, commands, extensions, phones, studio, turns
from luo import cards, devagent, mate, mate_text, owner, self_voice, visits, voice

from test_timezone import MANNER, SHARED

CHANGED = MANNER[:3] + [
    # The examples have to fit every character.
    ('像「老说要把她下锅」「管她叫笨鱼」', '像「老说要跟她绝交」「天天催她起床」'),
    ('"with_her":"管她叫笨鱼"', '"with_her":"天天催她起床"'),
    # A note about a saved picture has to stay true when she becomes somebody else.
    ('什么时候发"}。', '什么时候发"}。画得像你的也照样子写，别写成「我」。'),
    # A picture on its own counts as speaking up.
    ('没说话填 0。', '只发图也照样打，没说话也没发图填 0。'),
    # Sending a sticker is an ordinary way to answer, so she is asked about it every time.
    ('"不想说就空数组"],', '"不想说就空数组"],"sticker":"想配张表情包就写想找什么样的，不想就空着",'),
    ('"sticker"：想发张表情包，就写你想找什么样的，比如「猫猫翻白眼」「装没听见」「恭喜」，会从你存的表情包里翻，不一定翻得到。想发的就是聊天里别人刚发的那张，写那条的编号就行，比如「#12」。发了表情包，文字可以不说；有人等你回话，就顺手也说一句。嘴上说发了、说「喏」，就得真写上这个，没写就是没发。\n', ''),
    ('下面几个多数时候不用写，真想用才加：\n',
     '"sticker"：你跟群友一样爱甩表情包，大概开三次口就有一次带图。两种甩法差不多一半一半：别人说了句离谱的、好笑的、逗你的，光甩一张就是回话，say 空着，别再硬凑一句；或者自己吐槽完、得意完、叹完气，后面跟一张收尾。不用等人来要，也不用说「喏」「给你看」。一次一张，刚发过就先打几句字再说。正经答问题、人家正难受的时候就好好说话。写你想找什么样的，比如「翻白眼」「大笑」「盯着你看」，会从你存的里面翻，不一定翻得到。想发的就是聊天里别人刚发的那张，写那条的编号就行，比如「#12」。嘴上说发了，就得真写上这个。发出去的会在聊天里显示成 [表情：……]，没看到就是没发成，别说发了，补一张就是。\n下面几个多数时候不用写，真想用才加：\n'),
    ('得先在工作台授权一次。\n', '得先在工作台授权一次。\n他让你引用哪条来回，就在这条开头写（回#编号），发出去是引用，括号他看不到。\n')]
FIXTURE = Path(__file__).with_name('fixtures') / 'character_prompts.json'


def prompts():
    inbox = test_private_inbox.TestInbox()
    try:
        inbox.setUp()
        inbox.feed()
        private = inbox.calls[0][0]
    finally:
        inbox.doCleanups()
    def render(**flags):
        return mate.system('大肥鱼', voice.CHARACTER, [], **flags)
    return dict(group=render(), private=render(private=True), visit=render(private=True, visit=True),
                tools=mate_text.TOOLS, cards=cards.SYSTEM,
                visit_cards=cards.SYSTEM+'\n\n'+visits.NOTE.replace('{now}', '2026-12-29'),
                pick=self_voice.PICK, review=self_voice.REVIEW,
                dev=devagent.system_prompt(20), inbox=private)


class Frozen(unittest.TestCase):
    def test_original(self):
        self.addCleanup(owner.configure, owner.name, owner.pronoun)
        owner.configure()
        frozen = FIXTURE.read_text(encoding='utf8')
        # Every sentence changed on purpose since then is listed. The rest must match.
        for old, new in CHANGED:
            old, new = (json.dumps(text, ensure_ascii=False)[1:-1] for text in (old, new))
            self.assertIn(old, frozen)
            frozen = frozen.replace(old, new)
        frozen = json.loads(frozen)
        self.assertEqual(frozen['group'].count(SHARED[0]), 1)
        frozen['group'] = frozen['group'].replace(*SHARED)  # a private share shows its link already
        self.assertEqual(prompts(), frozen)


WEBP = 'UklGRiIAAABXRUJQVlA4IBYAAAAwAQCdASoBAAEADsD+JaQAA3AAAAAA'
BUILTIN = 'dafeiyu'


class Characters(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.home = Path(folder.name)
        self.addCleanup(character.configure)
        self.addCleanup(owner.configure, owner.name, owner.pronoun)
        self.open()

    def open(self):
        if hasattr(self, 'app'):
            self.app.shutdown()
        self.app = studio.Studio(self.home)
        self.addCleanup(self.app.shutdown)

    def test_the_owners_name_never_costs_a_character(self):
        key = self.create('dragon', name='自建')
        self.app.action('character-activate', dict(id='dragon'))
        owner.configure('小龙', '他')  # Also a word in the description that came with her.
        with patch.object(studio.liveconfig, 'load', side_effect=lambda home, *, display, secret_reader: (
                display.update(owner_name='小龙', owner_pronoun='他'), ('missing', None))[1]):
            self.open()
        self.assertEqual(owner.name, '小龙')
        view = self.app.action('characters', {})
        self.assertEqual((view['active'], view['health']), ('dragon', ''))
        self.assertIn(key, [c['id'] for c in view['characters']])
        self.app.action('settings', dict(room='', patch=dict(daily=100)))
        self.app.action('character-save', dict(id='dragon', patch=dict(name='新名')))
        for route, body in (('character-save', dict(id='dragon', patch=dict(persona='你很黏小龙。'))),
                            ('settings', dict(room='', patch=dict(persona='你很黏小龙。')))):
            self.assertRaisesRegex(studio.Problem, '与主人的关系', self.app.action, route, body)

    def create(self, source=BUILTIN, **fields):
        return self.app.action('character-create', dict(id=source, patch=fields))['created']

    def switch(self, key):
        return self.app.action('character-activate', dict(id=key))

    def save(self, key, **fields):
        return self.app.action('character-save', dict(id=key, patch=fields))

    def get(self, key):
        result = self.app.action('characters', {})
        return next(c for c in result['characters'] if c['id'] == key)

    def test_calls_and_literal_templates(self):
        calls = ['大肥鱼', '肥鱼', '笨鱼', '死鱼', '这鱼']
        self.assertEqual(self.get(BUILTIN)['calls'], calls)
        for call in calls:
            self.assertTrue(attention.mentioned(call+'呀'))
        name = 'a.+{name}[]'
        key = self.create(name=name, calls=['^小|明$', '鱼{1}'], pronoun='他',
                          examples=[dict(when='问{时间}', say='{owner_name}')], manner='说{persona}')
        self.switch(key)
        for call in (name, '^小|明$', '鱼{1}'):
            self.assertTrue(attention.mentioned(call), call)
            self.assertTrue(turns.called(call+'呀', name))
            self.assertTrue(extensions._asked(call+'戳我'))
        for call in (*calls, 'aaaa', '小', '明', '鱼'):
            self.assertFalse(attention.mentioned(call), call)
            self.assertFalse(turns.called(call+'呀', name))
        self.assertFalse(extensions._asked('小鱼戳我'))
        self.assertTrue(commands.command('@'+name+' #面板'))
        self.assertEqual(mate._clean(name+'：你好', []), '你好')
        for private in (False, True):
            text = mate.system(name, '说明', [], private=private)
            for token in (name, '说{persona}', '问{时间} → {owner_name}'):
                self.assertIn(token, text)
            self.assertNotIn('你性子软', text)
        for text in (devagent.system_prompt(9), cards.SYSTEM, visits.NOTE, self_voice.PICK,
                     self_voice.REVIEW, mate_text.TOOLS):
            self.assertIn(name, text)
            self.assertNotIn('大肥鱼', text)
        self.assertIn('他在群里', mate_text.TOOLS)
        self.assertIn(name, prompts()['inbox'])

    def test_migration_edits_and_legacy_settings(self):
        self.app.shutdown()
        path = self.home / 'preferences.json'
        old = dict(name='大肥鱼', persona='原有设定', relationship='搭档', join=23,
                   tastes=[dict(topic='天气', stance='喜欢雨')])
        (self.home / character.FILE).unlink()
        path.write_text(json.dumps(old))
        self.open()
        self.assertEqual(json.loads(path.read_bytes()), old)
        self.assertEqual(self.get(BUILTIN)['persona'], old['persona'])
        assert_private_file(self, self.home / character.FILE)
        key = self.create(name='甲', persona='设定甲')
        self.switch(key)
        changes = dict(persona='新设定', relationship='新关系', tastes=[dict(topic='饮料', stance='茶')])
        self.app.action('settings', dict(patch=dict(changes, join=30)))
        stored = json.loads(path.read_bytes())
        self.assertEqual(stored['name'], '大肥鱼')
        self.assertLessEqual(stored.keys(), studio.DEFAULTS.keys())
        self.assertEqual(studio.validate_settings(studio.DEFAULTS, stored)['persona'], changes['persona'])
        self.open()
        self.assertEqual(character.id, key)
        self.assertEqual(self.app.settings['name'], '甲')
        for target, wanted in ((BUILTIN, old), (key, changes)):
            self.switch(target)
            for field in character.SHARED:
                self.assertEqual(self.app.settings[field], wanted[field])
                self.assertEqual(self.get(target)[field], wanted[field])
            self.assertEqual(self.app.settings['join'], 30)
        saved = json.loads((self.home / character.FILE).read_bytes())
        self.assertEqual(set(saved['changes'][BUILTIN]), set(character.SHARED))
        self.assertEqual(set(saved['custom'][key]), character.FIELDS | {'id'})

    def test_taste_migration_once_and_old_preferences(self):
        self.app.shutdown()
        path = self.home / character.FILE
        path.unlink()
        row = dict(topic='DeepSeek', stance='喜欢')
        prefs = self.home / 'preferences.json'
        prefs.write_text(json.dumps(dict(name='大肥鱼', tastes=[row])))
        original = prefs.read_bytes()
        self.open()
        self.assertEqual(self.get(BUILTIN)['tastes'], [dict(row, also=['ds'])])
        self.assertEqual(prefs.read_bytes(), original)
        self.save(BUILTIN, tastes=[dict(row, also=[]), dict(topic='求职', stance='想聊')])
        self.open()
        self.assertEqual(attention.taste_words(self.get(BUILTIN)['tastes']), {'deepseek', '求职'})
        saved = json.loads(prefs.read_bytes())
        self.assertEqual(saved['tastes'], [row, dict(topic='求职', stance='想聊')])
        self.assertEqual(studio.validate_settings(studio.DEFAULTS, saved)['tastes'], saved['tastes'])

    def test_v1_migrates_inactive_and_custom_tastes_and_keeps_compound_scores(self):
        topic = 'ds a/ gpt zzz 轻音 动画'
        key = self.create(tastes=[dict(topic=topic, stance='喜欢')])
        self.save(BUILTIN, tastes=[dict(topic='显卡', stance='喜欢')])
        self.switch(key)
        self.app.shutdown()
        path = self.home / character.FILE
        doc = json.loads(path.read_bytes())
        doc['v'] = 1
        path.write_text(json.dumps(doc))
        self.open()
        self.assertEqual(self.get(BUILTIN)['tastes'][0]['also'], ['老黄'])
        self.assertEqual(character.id, key)
        rows = self.get(key)['tastes']
        self.assertEqual(len(rows[0]['also']), 11)
        self.assertEqual(set(rows[0]), {'topic', 'stance', 'also'})
        expected = set('ds deepseek a/ anthropic claude gpt openai oai 绝区零 绝绝 zzz 轻音 轻音少女 k-on 番 动画'.split())
        self.assertEqual(attention.taste_words(character.current()['tastes']), expected)
        rows[0]['stance'] = '很喜欢'
        self.save(key, tastes=rows)
        self.open()
        self.assertEqual(attention.taste_words(character.current()['tastes']), expected)
        rows[0]['also'] = []
        self.save(key, tastes=rows)
        self.open()
        self.assertEqual(attention.taste_words(character.current()['tastes']), {'ds', 'gpt', 'zzz', '轻音', '动画'})

    def told(self):
        return [mate.system(character.name, self.app.settings['persona'], self.app.settings['tastes'], private=private)
                for private in (False, True)]

    def test_nothing_of_the_first_character_follows_another(self):
        """Every text of the program that can reach a model, and what people used to call her."""
        import ast
        words = character.re.compile('下锅|笨鱼|死鱼|这鱼|肥鱼')
        for path in Path(character.__file__).parent.glob('*.py'):
            if path.name in ('character_data.py', 'harness.py', 'studio.py'):  # Its own data, and names of the program.
                continue
            tree = ast.parse(path.read_text(encoding='utf-8'))
            notes = {id(n.body[0].value) for n in ast.walk(tree) if isinstance(n, (ast.Module, ast.FunctionDef, ast.ClassDef))
                     and n.body and isinstance(n.body[0], ast.Expr)}
            for node in ast.walk(tree):
                if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in notes:
                    self.assertNotRegex(node.value, words, f'{path.name}:{node.lineno}')
        card = dict(jokes=['总迟到'], with_her='管她叫笨鱼', into=[], note='', now='', now_until=0)
        with patch.object(cards, '_person', return_value=card), patch.object(cards, 'hidden', return_value=False):
            shown = lambda: cards.people(None, '10', ['102'], 0)
            self.assertEqual(shown(), ['和你的梗：总迟到、管她叫笨鱼'])
            character.configure(character.shipped('dragon'))
            self.assertEqual(shown(), ['和你的梗：总迟到'])
            card['with_her'] = '老管她叫囤囤龙'
            self.assertEqual(shown(), ['和你的梗：总迟到、老管她叫囤囤龙'])
        room = dict(vibe='总拿笨鱼开玩笑', memes=[dict(name='早起', gloss='没人起得来')],
                    ongoing=[dict(topic='大肥鱼的新头像'), dict(topic='去哪玩')])
        with patch.object(cards, '_room_card', return_value=room):
            self.assertEqual(cards.room(None, '10', 0), '群梗：早起（没人起得来）；在聊：去哪玩')
            character.configure()
            self.assertIn('笨鱼', cards.room(None, '10', 0))

    def test_origin_belongs_to_one_character(self):
        self.assertEqual(self.get(BUILTIN)['origin'], '')
        for prompt in self.told():
            self.assertNotIn('的拟人', prompt)
        for key, name in dict(dragon='GPT', lady='Claude', kitten='Gemini').items():
            self.switch(key)
            for prompt in self.told():
                self.assertIn(f'你是 {name} 的拟人', prompt)
        # A copy says nothing of the first one's family, not in her tastes either.
        copy = self.create('kitten', name='小格', calls=['小格'])
        self.switch(copy)
        for prompt in self.told():
            self.assertNotIn('Gemini', prompt)
            self.assertNotIn('自家', prompt)
        self.save(copy, origin='Grok {x}')
        self.open()
        for prompt in self.told():
            self.assertIn('你是 Grok {x} 的拟人', prompt)
            self.assertNotIn('Gemini', prompt)
        for bad in (None, ' Grok', 'x'*21, 'a\nb'):
            with self.subTest(bad=bad), self.assertRaises(studio.Problem):
                self.save(copy, origin=bad)
        # One made before there was an origin.
        saved = json.loads(self.app.characters.path.read_bytes())
        del saved['custom'][copy]['origin']
        self.app.characters.path.write_text(json.dumps(saved), encoding='utf8')
        self.open()
        self.assertEqual(self.app.characters.note, '')
        self.assertEqual(self.get(copy)['origin'], '')

    def test_names_validation_and_builtins(self):
        self.assertEqual(self.get(BUILTIN)['tastes'], [])
        for key in character.BUILTINS.keys() - {BUILTIN}:
            self.assertTrue(self.get(key)['tastes'])
            for row in self.get(key)['tastes']:
                self.assertTrue(row['also'])
        row = dict(topic='DeepSeek', stance='喜欢')
        names = ['  星  ', '词'*20, 'two words', 'a', 'b', 'c', 'd', 'e']
        self.save(BUILTIN, tastes=[dict(row, also=names)])
        expected = [dict(row, also=['星', *names[1:]])]
        self.assertEqual(self.get(BUILTIN)['tastes'], expected)
        for bad in (None, {}, 'abc', [False], [1], [''], [' '], ['词'*21], names+[f'n{i}' for i in range(13)],
                    ['a', ' A '], ['deepseek'], [' DeepSeek '], ['a\nb']):
            with self.subTest(bad=bad), self.assertRaises(studio.Problem):
                self.save(BUILTIN, tastes=[dict(row, also=bad)])
        with self.assertRaises(studio.Problem):
            self.save(BUILTIN, tastes=[dict(row, unknown=['x'])])
        self.open()
        self.assertEqual(self.get(BUILTIN)['tastes'], expected)

    def test_settings_edits_preserve_names_of_surviving_tastes(self):
        first = dict(topic='星空', stance='冬天')
        second = dict(topic='星空', stance='夏天')
        tea = dict(topic='喝茶', stance='红茶')
        self.save(BUILTIN, tastes=[dict(first, also=['猎户']), dict(second, also=['天鹅']),
                                   dict(tea, also=['下午茶'])])
        changed = dict(tea, stance='绿茶')
        fresh = dict(topic='求职', stance='想聊')
        self.app.action('settings', dict(patch=dict(tastes=[changed, second, fresh])))
        self.open()
        self.assertEqual(self.get(BUILTIN)['tastes'], [dict(changed, also=['下午茶']),
                                                       dict(second, also=['天鹅']), fresh])

    def test_live_names_switch_and_do_not_enter_model_input(self):
        row = dict(topic='天文', stance='喜欢')
        self.save(BUILTIN, tastes=[row])
        profile = character.snapshot()
        before = mate.system(character.name, self.app.settings['persona'], self.app.settings['tastes'])
        worker = test_mate_live.Worker()
        self.addCleanup(worker.doCleanups)
        worker.setUp()
        worker.app.characters = self.app.characters
        worker.add('普通的消息')
        worker.step()

        def notices(word):
            worker.live.mate._configure()
            policy = worker.live.mate.attention
            policy.heard(attention.Heard('10', word, 1, word, worker.now, '今天看见'+word+'的新消息'))
            return policy._rooms['10'].pending['glance', word].burst.taste
        self.assertFalse(notices('猎户'))
        self.save(BUILTIN, tastes=[dict(row, also=['猎户', '参宿'])])
        self.assertTrue(notices('参宿'))
        saved = character.snapshot()
        with character.using(saved):
            settings = character.settings(self.app)
            self.assertEqual(settings['tastes'], [row])
            self.assertEqual(mate.system(character.name, settings['persona'], settings['tastes']), before)
        self.assertEqual(self.app.settings['tastes'], [row])
        self.assertEqual(profile.data['tastes'], [row])
        key = self.create(tastes=[dict(row, also=['天鹅'])])
        self.switch(key)
        self.assertFalse(notices('猎户座'))
        self.assertTrue(notices('天鹅'))
        self.switch(BUILTIN)
        self.assertFalse(notices('天鹅座'))
        self.assertTrue(notices('参宿四'))

    def test_corrupt_file_kept_and_defaults_restored(self):
        path = self.home / character.FILE
        self.switch(self.create(name='乙', persona='不是原来的设定'))
        malformed = json.loads(path.read_bytes())
        malformed['custom'][character.id]['persona'] = '\ud800'
        for raw in (b'{', b'[]', json.dumps(malformed).encode()):
            self.app.shutdown()
            path.write_bytes(raw)
            self.open()
            self.assertEqual(self.app.health()['characterHealth'], 'damaged')
            self.assertEqual(character.id, BUILTIN)
            self.assertEqual(self.app.settings['persona'], voice.CHARACTER)
            self.assertIn(raw, [p.read_bytes() for p in self.home.glob('characters.json.damaged-*')])
            self.assertEqual(json.loads(path.read_bytes())['active'], BUILTIN)

    def test_mid_switch_failure_is_atomic_even_after_restart(self):
        self.app.action('settings', dict(patch=dict(persona='原本')))
        key = self.create(name='新名字', persona='更改后', calls=['新称呼'])
        paths = [self.home / character.FILE, self.app.config]
        before = [p.read_bytes() for p in paths]
        with patch.object(studio.moderation, 'save_counts', side_effect=OSError):
            self.assertRaises(studio.Problem, self.switch, key)
        self.assertEqual([p.read_bytes() for p in paths], before)
        for _ in range(2):
            self.assertEqual(self.app.settings['persona'], '原本')
            self.assertEqual(character.id, BUILTIN)
            self.assertTrue(attention.mentioned('肥鱼'))
            self.assertNotIn('新名字', mate_text.GROUP)
            self.open()

    def test_switch_during_real_group_lookup_and_resume(self):
        key = self.create(name='星星', calls=['星'])
        worker = test_mate_live.Worker()
        self.addCleanup(worker.doCleanups)
        worker.setUp()
        seen = []
        def ask():
            self.switch(key)
            return dict(need='查询', to=1)
        def lookup(*args, **kwargs):
            seen.append(mate_text.TOOLS)
            return worker.found(text='合成结果')
        worker.tools(lookup)
        worker.add()
        worker.script.extend([ask, dict(say=['大肥鱼：查到了'])])
        worker.drain()
        self.assertEqual(len(seen), 1)
        self.assertIn('大肥鱼', seen[0])
        self.assertEqual(len(worker.calls), 2)
        self.assertTrue(all('你是大肥鱼' in c[0] for c in worker.calls))
        self.assertEqual(worker.texts(), ['查到了'])
        self.assertEqual(character.id, key)
        worker.add('星星，你在吗')
        worker.script.append(dict(say=['星星：在呀']))
        worker.drain()
        self.assertIn('你是星星', worker.calls[-1][0])
        self.assertEqual(worker.texts()[-1], '在呀')
        def learned():
            return [t['say'] for t in self_voice.turns(worker.db, ['10'], 0, worker.now+1)[0]]
        self.assertEqual(learned(), [['在呀']])
        self.switch(BUILTIN)
        self.assertEqual(learned(), [['查到了']])

    def test_self_voice_v1_same_persona_separate_and_delete(self):
        path = self.home / self_voice.FILE
        persona = voice.CHARACTER
        state = dict(v=1, at=1, note='原心得', add=[], drop=[], past=[], persona=self_voice.key(persona))
        path.write_text(json.dumps(state))
        key = self.create(name='副本')
        self.switch(key)
        self.assertIsNone(self_voice.current(self.app, persona))
        self_voice._save(self.home, dict(state, note='副本心得'))
        assert_private_file(self, path)
        self.open()
        self.assertEqual(self_voice.current(self.app, persona)[0], '副本心得')
        self.switch(BUILTIN)
        self.assertEqual(self_voice.current(self.app, persona)[0], '原心得')
        self.app.action('character-delete', dict(id=key))
        self.assertNotIn(key, json.loads(path.read_bytes())['records'])

    def test_saved_names(self):
        key = self.create(name='薄荷青柠', calls=['青柠糖'])
        for name in ('薄荷青柠', '青柠糖'):
            self.assertTrue(character.about_another(name))
        self.open()
        self.save(key, name='晚风橙', calls=[])
        self.assertFalse(character.about_another('薄荷青柠和青柠糖'))
        self.assertTrue(character.about_another('晚风橙'))
        self.open()
        self.app.action('character-delete', dict(id=key))
        self.assertFalse(character.about_another('晚风橙'))
        self.open()
        self.assertFalse(character.about_another('晚风橙'))

    def test_copy_edit_limit_delete_restore(self):
        original = self.get(BUILTIN)
        patch_data = dict(name='小红', calls=[], pronoun='TA', manner='随和', persona='喜欢散步',
                          tastes=[], examples=[], relationship='老朋友',
                          theme=dict(scene='garden', accent='#aabbcc'))
        self.save(BUILTIN, **patch_data)
        first = self.create()
        second = self.create(first, name='小蓝')
        for field, value in patch_data.items():
            self.assertEqual(self.get(first)[field], value)
        self.assertEqual(self.get(second)['manner'], '随和')
        self.save(second, name='小黄')
        self.switch(second)
        self.assertEqual(character.name, '小黄')
        for op, key in [('delete', second), ('delete', BUILTIN), ('restore', first)]:
            self.assertRaises(studio.Problem, self.app.action, 'character-'+op, dict(id=key))
        self.app.action('character-restore', dict(id=BUILTIN))
        self.assertEqual(self.get(BUILTIN), original)
        self.assertEqual(character.id, second)
        self.app.action('character-delete', dict(id=first))
        for _ in range(19):
            self.create()
        self.assertRaises(studio.Problem, self.create)
        self.assertEqual(len(self.app.action('characters', {})['characters']), 20 + len(character.BUILTINS))

    def test_invalid_fields(self):
        for key, value in [('name', ''), ('name', 'a'*13), ('name', 'a\nb'), ('calls', ['a']*13),
                           ('calls', ['']), ('calls', ['x'*13]), ('pronoun', '它'), ('id', 'bad'),
                           ('theme', dict(scene='../a', accent='#112233')), ('persona', owner.name+'好'),
                           ('examples', [dict(say='漏了条件')]), ('manner', 42), ('tastes', [None])]:
            with self.subTest(key=key):
                self.assertRaises(studio.Problem, self.save, BUILTIN, **{key:value})

    def request(self, path, body=None, *, origin=None, phone=False, csrf=None):
        handler = phones.PhoneHandler if phone else studio.Handler
        req = handler.__new__(handler)
        req.path = path
        host = '127.0.0.1:18765'
        req.server = NS(studio=self.app, server_port=18765, host=host, phones=Mock(desktop='Mac'))
        req.connection = Mock()
        req.headers = Message()
        req.headers['Host'] = host
        req.headers['Origin'] = origin or 'http://'+host
        req.headers['X-ALuo'] = self.app.csrf if csrf is None else csrf
        req.headers['Content-Type'] = 'application/json'
        data = json.dumps(body).encode()
        req.headers['Content-Length'] = str(len(data))
        req.rfile, req.wfile = BytesIO(data), BytesIO()
        req.send_response, req.send_header, req.end_headers = Mock(), Mock(), Mock()
        req.serve(body is not None)
        return (req.send_response.call_args.args[0], dict(c.args for c in req.send_header.call_args_list),
                req.wfile.getvalue())

    def test_real_route_permissions(self):
        key = self.create()
        for route, target in [('character-delete', key), ('character-restore', BUILTIN)]:
            url = '/api/'+route
            for kwargs in [dict(origin='https://foreign.invalid'), dict(phone=True), dict(csrf='bad')]:
                self.assertEqual(self.request(url, dict(id=target), **kwargs)[0], 403)
        self.assertEqual(self.request('/api/characters', {})[0], 200)
        self.assertEqual(self.request('/api/character-delete', dict(id=key))[0], 200)

    def test_picture_type_framing_size_animation_and_paths(self):
        key = self.create()
        fields = dict(id=key, kind='her', state='')
        raw = base64.b64decode(WEBP)
        def riff(chunk):
            return b'RIFF'+(len(chunk)+4).to_bytes(4, 'little')+b'WEBP'+chunk
        canvas = b'VP8X'+bytes([10,0,0,0])+bytes(10)
        large = raw[:26]+(1401).to_bytes(2,'little')+raw[28:]
        for payload in (b'not webp', b'GIF89a'+bytes(50), raw[:-1], raw+bytes(2**21), large,
                        riff(canvas+large[12:]), riff(canvas[:8]+b'\x02'+canvas[9:]+raw[12:]),
                        riff(canvas+b'ANIM'+bytes([6,0,0,0])+bytes(6)+raw[12:]), riff(raw[12:]*2)):
            with self.subTest(header=payload[:30]):
                data = base64.b64encode(payload).decode()
                self.assertRaises(studio.Problem, self.app.action, 'character-put-picture', dict(fields, data=data))
        for change in [dict(id=BUILTIN), dict(id='../x'), dict(kind='../her'), dict(state='a/b'), dict(path='x')]:
            self.assertRaises(studio.Problem, self.app.action, 'character-put-picture', dict(fields, data=WEBP) | change)
        self.assertEqual(self.request('/api/character-picture/../preferences.json')[0], 404)
        self.assertFalse(list(self.home.glob('portrait-*')))

    def test_png_is_taken_as_it_is_and_only_when_whole_and_still(self):
        def chunk(tag, data=b''):
            return len(data).to_bytes(4, 'big')+tag+data+zlib.crc32(tag+data).to_bytes(4, 'big')
        def png(width=2, *extra, tail=b''):
            head = width.to_bytes(4, 'big')+(1).to_bytes(4, 'big')+bytes([8, 6, 0, 0, 0])
            return (b'\x89PNG\r\n\x1a\n'+chunk(b'IHDR', head)+b''.join(extra)
                    + chunk(b'IDAT', zlib.compress(bytes(1+4*width)))+chunk(b'IEND')+tail)
        key = self.create()
        def put(data):
            fields = dict(id=key, kind='her', state='', data=base64.b64encode(data).decode())
            return self.request('/api/character-put-picture', fields)[0]
        good = png()
        broken = bytearray(good)
        broken[-20] ^= 1
        for bad in (good[:-1], good[:-12], bytes(broken), png(tail=b'<script>'), png(1401),
                    png(2, chunk(b'acTL', bytes(8))), b'\x89PNG\r\n\x1a\n'+bytes(60)):
            self.assertEqual(put(bad), 400)
        self.assertEqual(put(good), 200)
        status, headers, body = self.request(self.get(key)['pictures']['her'][''])
        self.assertEqual((status, headers['Content-Type'], body), (200, 'image/png', good))

    def test_every_page_learns_whose_picture_to_show(self):
        def shown():
            return json.loads(self.request('/api/state', dict(room=''))[2])['character']
        self.assertEqual((shown()['id'], shown()['name'], shown()['theme']['scene']), (BUILTIN, '大肥鱼', 'sea'))
        self.app.action('character-activate', dict(id='dragon'))
        self.assertEqual((shown()['name'], shown()['pictures']['her']['asleep']), ('囤囤龙', '/ui-dragon-her-asleep.webp'))

    def test_picture_versions_fallback_and_copy(self):
        key = self.create()
        def picture(kind, state='', *, put=True):
            fields = dict(id=key, kind=kind, state=state)
            if put:
                fields['data'] = WEBP
            route = '/api/character-'+('put' if put else 'remove')+'-picture'
            self.assertEqual(self.request(route, fields)[0], 200)
            return self.get(key)['pictures']
        basic = picture('her')['her']['']
        status, headers, body = self.request(basic)
        self.assertEqual((status, headers['Content-Type'], headers['X-Content-Type-Options']), (200, 'image/webp', 'nosniff'))
        self.assertEqual(body, base64.b64decode(WEBP))
        assert_private_file(self, next(self.home.glob('portrait-*.webp')))
        asleep = picture('her', 'asleep')
        self.assertEqual(asleep['her']['think'], basic)
        self.assertEqual(asleep['face']['asleep'], asleep['her']['asleep'])
        self.assertNotEqual(asleep['her']['asleep'], basic)
        face = picture('face')['face']['']
        self.assertEqual(self.get(key)['pictures']['face']['think'], face)
        other = self.create(key)
        self.assertNotEqual(picture('her')['her'][''], basic)
        self.open()
        self.assertEqual(self.get(other)['pictures']['her'][''], basic)
        self.assertEqual(self.request(basic)[0], 200)
        self.app.action('character-delete', dict(id=other))
        self.assertEqual(self.request(basic)[0], 404)
        after = picture('face', put=False)
        self.assertEqual(after['face']['think'], after['her'][''])
        token = asleep['her']['asleep'].split('/')[-1]
        (self.home / f'portrait-{token}.webp').unlink()
        self.assertEqual(self.get(key)['pictures']['her']['asleep'], after['her'][''])

    def test_every_shipped_character_speaks_as_itself(self):
        names = {key: data['name'] for key, data in character.BUILTINS.items()}
        for key, name in names.items():
            with self.subTest(key=key):
                self.switch(key)
                data = self.get(key)
                self.assertTrue(data['builtin'])
                text = mate.system(character.name, self.app.settings['persona'], self.app.settings['tastes'])
                self.assertIn(data['manner'], text)
                self.assertIn(data['examples'][0]['when'], text)
                for other in names.values():
                    self.assertEqual(other in text, other == name, other)
                for call in data['calls']:
                    self.assertTrue(character.snapshot().calls.search(call+' 在吗'))
        self.switch(BUILTIN)
        self.assertEqual(character.name, '大肥鱼')

    def test_a_copy_looks_like_its_original_until_it_has_pictures(self):
        self.assertEqual(self.get(BUILTIN)['pictures']['her']['asleep'], '/ui-her-asleep.webp')
        self.assertEqual(self.get('dragon')['pictures']['face'][''], '/ui-dragon-face.webp')
        key = self.create('dragon')
        again = self.create(key)
        self.open()
        for copy in (key, again):
            self.assertEqual(self.get(copy)['pictures'], self.get('dragon')['pictures'])
            self.assertEqual(self.get(copy)['uploaded'], dict(her=[], face=[], qq=[]))
        fields = dict(id=key, kind='her', state='')
        self.app.action('character-put-picture', dict(fields, data=WEBP))
        own = self.get(key)['pictures']
        self.assertNotIn('dragon', json.dumps(own))
        self.assertIn('dragon', json.dumps(self.get(again)['pictures']))
        self.app.action('character-remove-picture', fields)
        self.assertEqual(self.get(key)['pictures'], self.get('dragon')['pictures'])
        self.assertRaises(studio.Problem, self.app.action, 'character-put-picture', dict(fields, state='base', data=WEBP))
