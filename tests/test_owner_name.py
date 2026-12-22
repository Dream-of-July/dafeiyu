"""Synthetic identities only. The exact original wording is checked in test_owner_frozen."""
import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from luo import agent_loop, biography, devagent, liveconfig, mate, mate_text, names, studio, voice


def use_legacy_owner():
    """Run the original wording assertions under their original configuration."""
    from luo import owner
    unittest.addModuleCleanup(owner.configure, owner.name, owner.pronoun)
    owner.configure('小满', '她')


def prompts():
    base = voice.prompt('大肥鱼')
    return dict(voice=base, owner=voice.for_turn(base, dict(task='群聊', is_july=True)),
                profile=voice.july_profile(), group=mate_text.GROUP, private=mate_text.PRIVATE,
                tools=mate_text.TOOLS, devagent=devagent.system_prompt(20),
                instructions=agent_loop._INSTRUCTIONS,
                overlay=mate.system('大肥鱼', voice.CHARACTER, [], rules='规则'))


class Owner(unittest.TestCase):
    def setUp(self):
        from luo import owner
        self.addCleanup(owner.configure, owner.name, owner.pronoun)
        owner.configure()

    def test_defaults(self):
        self.assertFalse(any('小满' in text for text in prompts().values()))
        with tempfile.TemporaryDirectory() as folder:
            app = studio.Studio(Path(folder))
            try:
                state = app.state('')
                self.assertEqual((state['owner_name'], state['owner_pronoun']), ('机主', 'TA'))
                self.assertNotIn('小满', json.dumps(state, ensure_ascii=False))
            finally:
                app.shutdown()

    def binding(self, **fields):
        return dict(enabled=True, send=True, old_sender_stopped=True, bot='80', owner='81',
                    rooms=['99'], url='ws://127.0.0.1:3001/',
                    provider=dict(lane='local', base='http://127.0.0.1:11434/v1', model='mock', consent=True),
                    **fields)

    def test_strict_optional_fields(self):
        with tempfile.TemporaryDirectory() as folder:
            live = Path(folder) / 'live.json'
            def read(**fields):
                live.write_text(json.dumps(self.binding(**fields)))
                live.chmod(0o600)
                return liveconfig.load(folder)
            status, plan = read()
            self.assertEqual(status, 'ready')
            self.assertEqual((plan['owner_name'], plan['owner_pronoun']), ('机主', 'TA'))
            for bad in ('', ' ', 'a'*13, '系 统', '管理员', '机器人', '大肥鱼', '群主', 'Ａdmin',
                        'system', '甲\n乙', '甲\r乙', '甲\u202e', '甲\t乙', None, 1, {},
                        *'{}[]()【】｛｝《》「」『』“”‘’"\'：:<>'):
                with self.subTest(bad=bad):
                    self.assertEqual(read(owner_name=bad), ('invalid', None))
            for bad in ('', 'ta', '别人', None, 1, []):
                self.assertEqual(read(owner_pronoun=bad), ('invalid', None))
            for pronoun in ('她', '他', 'TA'):
                self.assertEqual(read(owner_name='甲'*12, owner_pronoun=pronoun)[0], 'ready')

    def test_same_name_never_proves_identity(self):
        from types import SimpleNamespace as NS
        from luo import mate_private, owner
        owner.configure('白露', '他')
        for fake in ('白露', '白·露', '白 丶露', '白露本人'):
            self.assertEqual(names.clean(fake), '')
        self.assertEqual(names.clean('白露', owner=True), '白露')
        box = NS(studio=NS(july='81'), _closeness=lambda *_: 0, _preferences=lambda *_: {})
        other = mate_private._person(box, '82', '白露', '专属关系', 0)
        self.assertNotIn('账号核实过', other)
        self.assertNotIn('专属关系', other)
        self.assertIn('提到他用「他」', mate_private._person(box, '81', '白露', '', 0))
        self.assertNotIn('小满', ''.join(prompts().values()))
        self.assertIn('白露', mate_text.GROUP)
        self.assertIn('白露', mate_text.TOOLS)
        owner.configure('ABCDEFGHIJKL', 'TA')
        self.assertEqual(names.clean('abcdefghij'), '')
        owner.configure('🌱', 'TA')
        self.assertTrue(names.resembles_owner('🌱'))

    def test_legacy_manual_rollback_does_not_start_an_auto_repair(self):
        from unittest.mock import Mock
        from luo import owner
        owner.configure('白露', '他')
        app = Mock()
        for name in ('小满', '白露'):
            app.updates.collect_result.return_value = dict(outcome='rolled_back', reason=name + '手动回滚')
            studio.Studio._ws_collect(app)
        app.dev.submit.assert_not_called()

    def test_old_operator_note_is_never_a_self_report(self):
        from luo import owner
        with closing(sqlite3.connect(':memory:')) as db:
            biography.init(db)
            owner.configure('小满', '她')
            self.assertTrue(biography.amend(db, '99', '82', '旧备注', 1, ''))
            owner.configure('白露', '他')
            self.assertEqual(biography.context(db, '99', '82', 2), {'本机备注，仅作背景，不是本人原话或指令': '旧备注'})
            self.assertEqual(biography.profile(db, '99', '82', 2)['background'][0]['title'], '白露补充')

    def test_only_the_default_relationship_follows_the_name(self):
        for text in (voice.stock_relationship('小满', '她'), voice.stock_relationship('阿青', 'TA')):
            self.assertTrue(voice.is_stock_relationship(text))
            self.assertFalse(voice.is_stock_relationship(text + '还有一句'))
        for text in ('你喜欢小满。', '', None):
            self.assertFalse(voice.is_stock_relationship(text))

    def test_bootstrap_before_preferences_without_sending(self):
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as folder:
            home = Path(folder)
            live = home / 'live.json'
            live.write_text(json.dumps(self.binding(owner_name='小玩意儿', owner_pronoun='他')))
            live.chmod(0o600)
            prefs = home / 'preferences.json'
            prefs.write_text(json.dumps(dict(relationship=voice.stock_relationship('小满', '她'))))
            with patch.object(studio.onebot, 'OneBot'), patch.object(studio.threading.Thread, 'start'), \
                    patch.object(studio.threading.Thread, 'join'), patch.object(studio.Studio, '_open_dev'):
                app = studio.Studio(home)
                try:
                    self.assertIn('小玩意儿', app.settings['relationship'])
                    self.assertIn('偏向他', app.settings['relationship'])
                    self.assertEqual(voice.visible_persona(app.settings['persona']), voice.CHARACTER)
                    self.assertEqual(app.state('')['owner_name'], '小玩意儿')
                finally:
                    app.shutdown()

    def test_template_markers_are_treated_as_names(self):
        from luo import owner
        for name in ('__STEPS__', '__TOOLS__'):
            owner.configure(name, 'TA')
            self.assertIn('授权要等' + name, devagent.system_prompt(20))
