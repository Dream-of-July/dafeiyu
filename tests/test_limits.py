"""Turn limits: one file, validated ranges, honoured by the loop. Synthetic data only."""
import json
import os
import stat
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import Mock

from test_owner_name import use_legacy_owner as setUpModule
from private_permissions import assert_private_file
from luo import agent_loop, limits, turns
from luo.agent_loop import Session, _Turn


class Plain(Session):
    def prepare(self, body, images):
        pass


def looker(home=None, **over):
    s = Plain(lambda: True)
    s.limits = {**limits.of(home), **over}
    s.seen_args = []

    def find(q=''):
        s.seen_args.append(q)
        return [dict(ref=len(s.seen_args))], '合成资料'
    s.register('find', '查找', '无外部动作', find)
    return s


def script(lookups, answer='查到了'):
    model = Mock()
    model.generate.side_effect = [dict(move='lookup', calls=[dict(op='find', q=f'词{i}')]) for i in range(lookups)] + [
        dict(move='answer', text=answer)]
    return model


class Files(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)

    def test_defaults(self):
        self.assertEqual(limits.load(self.home), limits.DEFAULTS)
        self.assertEqual(limits.of(None), limits.DEFAULTS)
        self.assertEqual(limits.DEFAULTS, dict(model_calls_per_turn=8, tool_steps_per_turn=24, turn_seconds=90,
            tool_call_chars=4000, tool_results_bytes=48000, calls_per_lookup=6, message_age_seconds=180, reply_chars=560,
            sticker_reviews_per_day=10, sticker_space_mb=1000))
        self.assertEqual(limits.REPLY_CHARS_MAX, 2000)
        self.assertEqual({row['name'] for row in limits.describe()}, set(limits.DEFAULTS))

    def test_save_is_validated_private_and_merged(self):
        out = limits.save(self.home, dict(model_calls_per_turn=12))
        self.assertEqual(out['model_calls_per_turn'], 12)
        out = limits.save(self.home, dict(turn_seconds=120))
        self.assertEqual((out['model_calls_per_turn'], out['turn_seconds']), (12, 120))
        path = self.home / limits.NAME
        assert_private_file(self, path)
        self.assertEqual(json.loads(path.read_text()), dict(model_calls_per_turn=12, turn_seconds=120))
        self.assertEqual([p.name for p in self.home.iterdir()], [limits.NAME])
        self.assertEqual(limits.of(self.home)['turn_seconds'], 120)
        for bad in (dict(model_calls_per_turn=17), dict(model_calls_per_turn=0), dict(turn_seconds=9), dict(turn_seconds=301),
                    dict(tool_steps_per_turn=65), dict(tool_call_chars=199), dict(tool_results_bytes=200001),
                    dict(calls_per_lookup=9), dict(message_age_seconds=29), dict(reply_chars=2001),
                    dict(turn_seconds=True), dict(turn_seconds='90'), dict(turn_seconds=90.0), dict(unknown=1), []):
            with self.assertRaises(ValueError):
                limits.save(self.home, bad)
        self.assertEqual(limits.load(self.home)['turn_seconds'], 120)

    def test_damaged_file_falls_back(self):
        path = self.home / limits.NAME
        path.write_text(json.dumps(dict(model_calls_per_turn=99, turn_seconds=60, reply_chars='x', extra=1)))
        os.chmod(path, 0o600)
        got = limits.load(self.home)
        self.assertEqual((got['model_calls_per_turn'], got['turn_seconds'], got['reply_chars']), (8, 60, 560))
        path.write_text('{not json')
        self.assertEqual(limits.load(self.home), limits.DEFAULTS)
        path.unlink()
        os.symlink('/etc/hosts', path)
        self.assertEqual(limits.load(self.home), limits.DEFAULTS)

    def test_cached_view_follows_the_file(self):
        self.assertEqual(limits.get(self.home, 'calls_per_lookup'), 6)
        limits.save(self.home, dict(calls_per_lookup=2))
        self.assertEqual(limits.get(self.home, 'calls_per_lookup'), 2)


class Loop(unittest.TestCase):
    def test_six_lookups_then_answer(self):
        s = looker()
        model = script(6)
        out = s.generate(model, 'system', dict(task='群聊', text='帮我查'), [], 100)
        self.assertEqual(out, dict(move='answer', text='查到了'))
        self.assertEqual((model.generate.call_count, s.steps), (7, 6))
        last = model.generate.call_args.args[1]
        self.assertEqual(len(last['tool_results']), 6)
        self.assertEqual(last['remaining_steps'], 1)
        self.assertIn('每次可并列1到6个查询', model.generate.call_args.args[0])

    def test_configured_cap_still_cuts(self):
        s = looker(model_calls_per_turn=4)
        model = script(6)
        out = s.generate(model, 'system', dict(task='群聊', text='帮我查'), [], 100)
        self.assertEqual(out['move'], 'pass')
        self.assertEqual(model.generate.call_count, 4)
        self.assertEqual(model.generate.call_args.args[1]['remaining_steps'], 0)

    def test_limits_file_reaches_a_session(self):
        from luo import research
        with tempfile.TemporaryDirectory() as tmp:
            limits.save(tmp, dict(model_calls_per_turn=2, calls_per_lookup=1))
            app = type('App', (), dict(home=Path(tmp), controls={'lookup': 'off'}, settings={}))()
            self.assertEqual(research.Tools(app, '1', 1, '1', lambda: True).limits['model_calls_per_turn'], 2)

    def test_steps_time_and_width(self):
        s = looker()
        self.assertEqual(len(s.run([dict(op='find', q=str(i)) for i in range(9)])), 6)
        self.assertEqual(len(s.run([dict(op='find', q='长' * 3000)])), 1)
        self.assertEqual(s.run([dict(op='find', q='长' * 4100)]), [])
        s = looker(tool_steps_per_turn=3)
        self.assertEqual(len(s.run([dict(op='find', q=str(i)) for i in range(5)])), 3)
        self.assertEqual(s.run([dict(op='find', q='再来')]), [])
        s = looker()
        s.started -= 60
        self.assertEqual(len(s.run([dict(op='find', q='一分钟后')])), 1)
        s.started -= 31
        self.assertEqual(s.run([dict(op='find', q='超时后')]), [])

    def test_results_budget(self):
        s = looker()
        s.tools.pop('find')
        s.register('find', '查找', '大结果', lambda q='': (['资' * 3000], '大结果'))
        turn = _Turn(s, Mock(), 'system', dict(task='群聊', text='x'), [], 100, wide=True)
        for i in range(8):
            turn.dispatch(dict(calls=[dict(op='find', q=str(i))]))
        size = len(json.dumps(s.events, ensure_ascii=False).encode())
        self.assertGreater(size, 13600)
        self.assertLessEqual(size, 48000)
        self.assertLess(len(s.events), 8)

    def test_external_read_keeps_tools(self):
        s = looker()
        used = []
        for name in ('request_tool', 'qq_action', 'save_need', 'learn_extension', 'custom_qq_demo', 'build'):
            s.register(name, name, '合成', lambda name=name, **kw: (used.append(name) or dict(accepted=True), '已执行'))
        s.external_read = True
        out = s.run([dict(op=name) for name in ('request_tool', 'qq_action', 'save_need', 'learn_extension', 'custom_qq_demo', 'build')])
        self.assertEqual(len(out), 6)
        self.assertEqual(len(used), 6)

    def test_instructions(self):
        text = agent_loop._INSTRUCTIONS
        self.assertNotIn('等待审批', text)
        for word in ('needs_grant', '这个要小满在工作台点一次授权，已经挂上了', 'build', 'dev_status', 'ws_'):
            self.assertIn(word, text)

    def test_flow_contract_is_kept(self):
        # A turn built for a flow program or its replay keeps 4 generations and 10 steps.
        s = looker()
        turn = _Turn(s, script(6), '', dict(task='群聊', text='x'), [], 100)
        self.assertEqual((turn.calls, s.step_cap), (4, 10))
        self.assertEqual(turn.default()['move'], 'pass')
        self.assertEqual(turn.count, 4)
        from luo import flow_program
        for machine in flow_program._simulations():
            self.assertEqual((machine.turn.calls, machine.s.step_cap), (4, 10))
            break


class Reply(unittest.TestCase):
    ctx = dict(may_bridge=False, own_recent=[], used_points=[])

    def test_reply_chars(self):
        long = dict(move='answer', text='字' * 600)
        self.assertIsNone(turns.validate(long, self.ctx)[0])
        self.assertEqual(len(turns.validate(long, self.ctx, reply_chars=800)[0]['text']), 600)
        self.assertIsNone(turns.validate(dict(move='answer', text='字' * 801), self.ctx, reply_chars=800)[0])

    def test_wire_accepts_up_to_the_maximum(self):
        from luo import onebot
        self.assertEqual(len(onebot._segments('字' * 2000, '10')[0]['data']['text']), 2000)
        with self.assertRaises(ValueError):
            onebot._segments('字' * 2001, '10')


class Age(unittest.TestCase):
    def test_draft_outlives_a_long_turn(self):
        import test_chat_path
        case = test_chat_path.Pipeline('test_note')
        case.setUp()
        self.addCleanup(case.doCleanups)
        draft = case.event('最近怎么样')
        self.assertEqual(draft['status'], 'draft')
        self.assertIsNotNone(case.engine.claim(draft['token'], case.now + 100))
        case.engine.settle(draft['token'], None, case.now + 100)
        late = case.event('那明天呢')
        self.assertIsNone(case.engine.claim(late['token'], case.now + 181))


if __name__ == '__main__':
    unittest.main()
