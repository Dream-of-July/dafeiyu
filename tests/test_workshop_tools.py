"""Workshop tools, build / dev_status, overlay, hooks, notices and open private segments.

Synthetic records only. No QQ endpoint, no model. Her code runs in the real sandbox
where /usr/bin/sandbox-exec exists; everything else uses fakes.
"""
import json
from contextlib import ExitStack
import os
import tempfile
import textwrap
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import Mock

from test_owner_name import use_legacy_owner as setUpModule
from luo import engine, forge, onebot, research, workshop_tools
from luo.workshop import Workshop
import test_private_inbox as inbox_fixture
import test_research as research_fixture

from mac import fence

HAS_SANDBOX = fence.check()


def source(text):
    return textwrap.dedent(text).lstrip('\n')


class FakeDev:
    def __init__(self):
        self.jobs = []

    def submit(self, goal, *, origin, kind='build'):
        self.jobs.append(dict(goal=goal, origin=origin, kind=kind))
        return 'job%d' % len(self.jobs)

    def status(self, origin=None):
        self.asked = origin
        return [dict(id='j%d' % i, goal='目标%d' % i, kind='build', state='running' if i % 2 else 'queued', step=i,
                     summary='写到第 %d 步' % i, updated_at=1000 + i, needs=[], secret='不该出现') for i in range(12)]


class FakeShop:
    wall = 60

    def __init__(self):
        self.text = ''
        self.hooks = {}
        self.seen = []

    def overlay(self):
        return self.text

    def list_tools(self):
        return [dict(name='echo', title='回声', description='原样返回。', params={'text': '要返回的字'}, active=True, version=1),
                dict(name='draft', title='草稿', description='没上线', params={}, active=False, version=0),
                dict(name='broken', title='坏的', description='', params={}, active=True, version=1, error='snapshot mismatch')]

    def call(self, name, args, ctx, services, *, timeout=None, preview=False, record=None):
        self.seen.append((name, args, ctx, sorted(services), timeout))
        if args.get('text') == 'boom':
            return dict(ok=False, result=None, error='ZeroDivisionError', ms=3)
        return dict(ok=True, result=dict(echo=args.get('text'), big='长' * args.get('size', 0)), error='', ms=7)

    def run_hook(self, name, payload, *, services=None, timeout=None, record=None):
        self.seen.append((name, payload, sorted(services or ()), timeout))
        hook = self.hooks.get(name)
        return hook(payload) if hook else None


class Base(unittest.TestCase):
    """A private-chat research session over the synthetic records of test_research."""
    def setUp(self):
        fx = research_fixture.Tools('test_no_leak')
        fx.setUp()
        self.addCleanup(fx.doCleanups)
        self.fx, self.app = fx, fx.app
        self.app.home = Path(fx.t.name)

    def session(self, room=None, uid='101'):
        return research.Tools(self.app, uid, self.fx.now, '999', lambda: self.fx.ok, room=room,
                              db=self.fx.db if room else None)

    def chat(self, s, replies, payload=None):
        model = Mock()
        model.generate.side_effect = list(replies)
        out = s.generate(model, '系统提示', payload or dict(task='私聊', text='在吗', recent=[dict(human='早', answer='早呀')]), [], self.fx.now)
        return out, model


class Registration(Base):
    def test_nothing_without_workshop_and_dev(self):
        s = self.session()
        self.assertFalse({'build', 'dev_status'} & set(s.tools))
        self.assertFalse(any(k.startswith('ws_') for k in s.tools))
        self.assertFalse(hasattr(s, 'before_turn'))
        self.app.workshop = self.app.dev = None
        self.assertFalse({'build', 'dev_status'} & set(self.session().tools))

    def test_build_and_status_with_fake_dev(self):
        dev = self.app.dev = FakeDev()
        s = self.session(room='10')
        goal = '调用接口 get_group_member_list 查群号 123456 里谁最近没说话，结果发送到群里 https://example.com/api @管理员'
        out = s.run([dict(op='build', goal=goal)])[0]['result']
        self.assertEqual((out['status'], out['job']), ('queued', 'job1'))
        self.assertEqual(dev.jobs, [dict(goal=goal, origin=dict(kind='group', room='10', peer='101'), kind='build')])
        s.external_read = True
        self.assertEqual(s.run([dict(op='build', goal='读过网页以后也能提需求')])[0]['result']['status'], 'queued')
        self.assertEqual(s.run([dict(op='build', goal='   ')])[0]['result']['status'], 'refused')
        status = s.run([dict(op='dev_status')])[0]['result']
        self.assertEqual(status['status'], 'ok')
        self.assertEqual([j['id'] for j in status['jobs']], ['j11', 'j10', 'j9', 'j8', 'j7', 'j6', 'j5', 'j4'])
        self.assertEqual(set(status['jobs'][0]), {'id', 'goal', 'kind', 'state', 'step', 'summary', 'updated_at', 'needs'})
        self.assertNotIn('不该出现', json.dumps(status, ensure_ascii=False))
        self.assertEqual(dev.asked, dict(kind='group', room='10', peer='101'))
        private = self.session()
        private.run([dict(op='build', goal='私聊里提的需求')])
        self.assertEqual(dev.jobs[-1]['origin'], dict(kind='private', room='', peer='101'))

    def test_dev_missing_or_failing(self):
        self.app.workshop = FakeShop()
        s = self.session()
        self.assertEqual(s.run([dict(op='build', goal='做个工具')])[0]['result']['status'], 'unavailable')
        self.assertEqual(s.run([dict(op='dev_status')])[0]['result']['status'], 'unavailable')
        self.app.dev = NS(submit=Mock(side_effect=RuntimeError('budget')), status=Mock(side_effect=RuntimeError('down')))
        s = self.session()
        self.assertEqual(s.run([dict(op='build', goal='做个工具')])[0]['result']['status'], 'failed')
        self.assertEqual(s.run([dict(op='dev_status')])[0]['result']['status'], 'failed')

    def test_the_main_switch_stops_everything_she_made(self):
        self.app.workshop, self.app.dev = FakeShop(), FakeDev()
        self.app.workshop.text = '长期要求'
        for off in (dict(forge=NS(data=dict(enabled=False), attach=lambda s: None)), dict(settings=dict(self.app.settings, auto=False))):
            before = {k: getattr(self.app, k, None) for k in off}
            for k, v in off.items():
                setattr(self.app, k, v)
            for s in (self.session(room='10'), self.session()):
                self.assertFalse({'build', 'ws_echo'} & set(s.tools))
                self.assertIn('dev_status', s.tools)
                self.assertFalse(hasattr(s, 'before_turn') or hasattr(s, 'after_reply'))
                self.assertIn('长期要求', s.overlay)
            for k, v in before.items():
                setattr(self.app, k, v)
        self.assertIn('ws_echo', self.session(room='10').tools)

    def test_fake_workshop_tools(self):
        shop = self.app.workshop = FakeShop()
        s = self.session(room='10')
        self.assertIn('ws_echo', s.tools)
        self.assertNotIn('ws_draft', s.tools)
        self.assertNotIn('ws_broken', s.tools)
        self.assertEqual(s.tools['ws_echo'].title, '回声')
        self.assertIn('原样返回。 参数：text 要返回的字', s.tools['ws_echo'].spec)
        workshop_tools.describe(s, body=[dict(type='at', data=dict(qq='900')), dict(type='text', data=dict(text='大肥鱼 看这个')),
                                         dict(type='image', data=dict(file='x'))], quote='前一句')
        out, model = self.chat(s, [dict(move='lookup', calls=[dict(op='ws_echo', text='你好')]), dict(move='answer', text='好')],
                               dict(task='群聊', text='大肥鱼 看这个', speaker='p1', recent=[]))
        self.assertEqual(out['move'], 'answer')
        body = model.generate.call_args.args[1]
        self.assertEqual(body['tool_results'], [dict(op='ws_echo', result=dict(ok=True, result=dict(echo='你好', big='')))])
        self.assertIn('ws_echo', body['toolbox'])
        name, args, ctx, services, timeout = next(x for x in shop.seen if x[0] == 'echo')
        self.assertEqual(args, dict(text='你好'))
        self.assertEqual(ctx, dict(kind='group', room='拍照小组', sender='p1', text='大肥鱼 看这个', images=0, quote='前一句',
                                   segments=[dict(type='at'), dict(type='text', chars=7), dict(type='image')]))
        self.assertNotIn('101', json.dumps(ctx))
        self.assertEqual(services, ['ask_model', 'recall'])
        self.assertTrue(5 <= timeout <= 60)
        failed = s.run([dict(op='ws_echo', text='boom')])[0]['result']
        self.assertEqual((failed['ok'], failed['error']), (False, 'ZeroDivisionError'))
        big = s.run([dict(op='ws_echo', text='大', size=60000)])[0]['result']
        self.assertTrue(big['ok'])
        self.assertIn('note', big)
        self.assertLessEqual(len(json.dumps(big, ensure_ascii=False).encode()), 48000)

    def test_a_call_that_was_cut_short_is_not_a_fault_of_the_tool(self):
        shop = self.app.workshop = FakeShop()
        said = {}
        def call(name, args, ctx, services, *, timeout=None, preview=False, record=None):
            error = args['text']
            if error == 'called off: x':
                self.fx.ok = False
            said[error] = record(error)
            return dict(ok=False, result=None, error=error, ms=3, recorded=said[error])
        shop.call = call
        s = self.session()
        run = lambda text: s.workshop_bridge.tool('echo')(text=text)[0]
        self.assertIn('已记进工坊故障记录', run('ZeroDivisionError')['note'])
        self.assertIn('已记进工坊故障记录', run('timeout: killed after 60 s')['note'])
        s.started -= s.limits['turn_seconds'] - 8                  # the turn is nearly over
        self.assertNotIn('故障记录', run('timeout: killed after 8 s')['note'])
        self.assertIn('已记进工坊故障记录', run('KeyError')['note'])
        self.assertNotIn('故障记录', run('called off: x')['note'])
        self.assertEqual(list(said.values()), [True, True, False, True, False])

    def test_services(self):
        self.app.workshop = FakeShop()
        s = self.session()
        bridge = s.workshop_bridge
        hits = bridge._recall('find', dict(q='光圈', scope=0))
        self.assertIn('拍照试新的光圈', str(hits))
        # Same scoping as a lookup by the model: 102 shares only one room with her.
        other = self.session(uid='102').workshop_bridge
        self.assertNotIn('画报定稿', str(other._recall('recent', dict(scope=0))))
        self.assertIn('周五试镜头', str(other._recall('recent', dict(scope=0))))
        for op, kw in (('find', dict(nope=1)), ('build', dict(goal='x')), ('qq_action', {}), ('around', dict(ref=99))):
            with self.assertRaises(ValueError):
                bridge._recall(op, kw)
        self.assertNotIn('qq', bridge.services())
        calls = []
        s.register('qq_action', 'QQ', '合成', lambda action, params=None: (calls.append((action, params)) or dict(status='ok', data=[1]), '已执行'))
        self.assertEqual(bridge.services()['qq']('get_group_member_list', dict(group_id=1)), dict(status='ok', data=[1]))
        self.assertEqual(calls, [('get_group_member_list', dict(group_id=1))])
        s.model_ref = NS(generate=lambda system, payload, images, now: dict(text='模型说：' + payload['prompt']))
        ask = bridge.services()['ask_model']
        self.assertEqual(ask('总结一下', 50), '模型说：总结一下')
        ask('二', 50), ask('三', 50)
        with self.assertRaises(ValueError):
            ask('四', 50)
        self.fx.ok = False
        self.assertEqual(bridge._qq('send_poke', {})['status'], 'not_sent')
        with self.assertRaises(ValueError):
            bridge._recall('recent', dict(scope=0))

    def test_group_recall_from_a_helper_thread(self):
        self.app.workshop = FakeShop()
        s = self.session(room='10')
        box = []
        worker = threading.Thread(target=lambda: box.append(s.workshop_bridge._recall('find', dict(q='镜头', scope=0))))
        worker.start()
        worker.join(5)
        self.assertIn('周五试镜头', str(box))


class Overlay(Base):
    def test_overlay_reaches_the_system_prompt(self):
        shop = self.app.workshop = FakeShop()
        out, model = self.chat(self.session(), [dict(move='answer', text='在')])
        self.assertNotIn('小满定的规矩', model.generate.call_args.args[0])
        shop.text = '  别人问天气先查再答。\n'
        out, model = self.chat(self.session(), [dict(move='answer', text='在')])
        system = model.generate.call_args.args[0]
        self.assertTrue(system.startswith('系统提示\n\n## 小满定的规矩\n'))
        self.assertIn('别人问天气先查再答。', system)
        self.assertEqual(workshop_tools.overlay_text(NS(workshop=shop)), workshop_tools.HEADING + '别人问天气先查再答。')
        self.assertEqual(workshop_tools.overlay_text(NS()), '')
        self.assertEqual(workshop_tools.overlay_text(None), '')
        shop.overlay = Mock(side_effect=OSError('gone'))
        self.assertEqual(workshop_tools.overlay_text(NS(workshop=shop)), '')


class Hooks(Base):
    def test_before_turn_note_and_prefetch(self):
        shop = self.app.workshop = FakeShop()
        shop.hooks['before_turn'] = lambda payload: dict(note='提示' * 900, prefetch=[dict(op='find', q='光圈', scope=0), 'junk'])
        out, model = self.chat(self.session(), [dict(move='answer', text='在')])
        body = model.generate.call_args.args[1]
        self.assertEqual(len(body['hook_note']), 1200)
        self.assertIn('拍照试新的光圈', str(body['tool_results']))
        name, payload, services, timeout = next(x for x in shop.seen if x[0] == 'before_turn')
        self.assertEqual(payload['recent'], [dict(human='早', answer='早呀')])
        self.assertEqual((payload['kind'], payload['text'], payload['context']['kind']), ('private', '在吗', 'private'))
        self.assertEqual(model.generate.call_count, 1)

    def test_hook_failure_never_blocks(self):
        shop = self.app.workshop = FakeShop()
        shop.run_hook = Mock(side_effect=RuntimeError('sandbox gone'))
        s = self.session()
        out, model = self.chat(s, [dict(move='answer', text='在')])
        self.assertEqual(out, dict(move='answer', text='在'))
        self.assertNotIn('hook_note', model.generate.call_args.args[1])
        self.assertEqual(s.after_reply('原话'), '原话')
        self.assertIn('回合前钩子 · 执行异常，已跳过', s.trace)
        shop.run_hook = Mock(return_value='not a dict')
        out, model = self.chat(self.session(), [dict(move='answer', text='在')])
        self.assertEqual(out['text'], '在')

    def test_after_reply(self):
        shop = self.app.workshop = FakeShop()
        s = self.session()
        s.workshop_bridge.body = dict(text='在吗')
        self.assertEqual(s.after_reply('原话'), '原话')
        shop.hooks['after_reply'] = lambda payload: dict(text=payload['reply'] + '～')
        self.assertEqual(s.after_reply('原话'), '原话～')
        self.assertEqual(shop.seen[-1][1]['reply'], '原话')
        for bad in ('字' * 561, '[CQ:at,qq=1]', '  ', 5, '<think>x'):
            shop.hooks['after_reply'] = lambda payload, bad=bad: dict(text=bad)
            self.assertEqual(s.after_reply('原话'), '原话')
        shop.hooks['after_reply'] = lambda payload: dict(drop=True)
        self.assertIsNone(s.after_reply('原话'))

    def test_group_reply_is_rewritten_or_dropped(self):
        shop = self.app.workshop = FakeShop()
        model = Mock()
        model.generate.return_value = dict(move='answer', text='有人提过周五试镜头。')
        bot = engine.Engine(self.fx.db, engine.Config('900', frozenset({'10'}), curiosity=False), model)
        bot.studio = self.app

        def hear(mid):
            return bot.hear(dict(group_id='10', self_id='900', user_id='101', message_id=mid, message='大肥鱼，上次说什么来着'), self.fx.now)
        shop.hooks['after_reply'] = lambda payload: dict(text='改过的：' + payload['reply'])
        draft = hear('1001')
        self.assertEqual(draft['text'], '改过的：有人提过周五试镜头')
        self.assertEqual(bot.claim(draft['token'], self.fx.now)['params']['message'][-1]['data']['text'], '改过的：有人提过周五试镜头')
        bot.settle(draft['token'], None, self.fx.now)
        shop.hooks['after_reply'] = lambda payload: dict(drop=True)
        self.assertEqual(hear('1002'), dict(status='silent', reason='pass'))


@unittest.skipUnless(HAS_SANDBOX, 'sandbox-exec cannot apply a deny profile')
class RealWorkshop(Base):
    def setUp(self):
        super().setUp()
        self.shop = self.app.workshop = Workshop(self.app.home, wall=20)
        self.shop.write_file('tools/roster.py', source('''
            TOOL = {"title": "谁在群里", "description": "列出群成员并回看最近发言。", "params": {"word": "要找的词"}}

            def run(args, host):
                members = host.qq("get_group_member_list")
                held = host.qq("set_group_kick", user_id=1)
                hits = host.recall("find", q=args["word"], scope=0)
                return {"members": members, "held": held, "hits": hits, "ctx": host.context}
        '''))
        self.shop.write_file('tests/test_roster.py', source('''
            import unittest
            from workshop_testkit import load_tool

            class T(unittest.TestCase):
                def test_shape(self):
                    self.assertEqual(load_tool("roster").TOOL["title"], "谁在群里")
        '''))
        published = self.shop.publish('roster')
        self.assertTrue(published['ok'], published['output'])

    def broker(self, s):
        calls = []

        def qq_action(action, params=None):
            calls.append((action, params, bool(getattr(s, 'external_read', False))))
            if action == 'set_group_kick':
                return dict(status='needs_grant', request_id='r1'), '等待小满授权'
            return dict(status='ok', data=[dict(user_id=220001, nickname='阿青')]), '已执行'
        s.register('qq_action', '使用 QQ 能力', '合成', qq_action)
        return calls

    def test_tool_runs_in_the_sandbox_with_host_services(self):
        s = self.session()
        self.assertEqual(s.tools['ws_roster'].title, '谁在群里')
        self.assertIn('word 要找的词', s.tools['ws_roster'].spec)
        calls = self.broker(s)
        s.external_read = True
        out, model = self.chat(s, [dict(move='lookup', calls=[dict(op='ws_roster', word='光圈')]), dict(move='answer', text='查到了')],
                               dict(task='私聊', text='谁聊过光圈', recent=[]))
        self.assertEqual(out['move'], 'answer')
        result = model.generate.call_args.args[1]['tool_results'][0]['result']
        self.assertTrue(result['ok'], result)
        data = result['result']
        self.assertEqual(data['members'], dict(status='ok', data=[dict(user_id=220001, nickname='阿青')]))
        self.assertEqual(data['held']['status'], 'needs_grant')
        self.assertIn('拍照试新的光圈', str(data['hits']))
        self.assertEqual((data['ctx']['kind'], data['ctx']['text']), ('private', '谁聊过光圈'))
        self.assertEqual(calls, [('get_group_member_list', None, True), ('set_group_kick', dict(user_id=1), True)])

    def test_real_hooks_and_overlay(self):
        self.shop.set_overlay('回答先给结论。\n')
        self.shop.write_file('hooks/before_turn.py', source('''
            def run(payload, host):
                if "炸" in payload["text"]:
                    raise RuntimeError("hook broke")
                return {"note": "对方说了：" + payload["text"], "prefetch": [{"op": "find", "q": "镜头", "scope": 0}]}
        '''))
        self.shop.write_file('hooks/after_reply.py', source('''
            def run(payload, host):
                return {"text": payload["reply"] + "（" + host.context["kind"] + "）"}
        '''))
        for name in ('before_turn', 'after_reply'):
            self.shop.write_file(f'tests/test_hook_{name}.py', source(f'''
                import unittest
                from workshop_testkit import load_hook

                class T(unittest.TestCase):
                    def test_loads(self):
                        self.assertTrue(callable(load_hook("{name}").run))
            '''))
            published = self.shop.publish_hook(name)
            self.assertTrue(published['ok'], published['output'])
        s = self.session()
        out, model = self.chat(s, [dict(move='answer', text='在')])
        system, body = model.generate.call_args.args[:2]
        self.assertIn('## 小满定的规矩', system)
        self.assertIn('回答先给结论。', system)
        self.assertEqual(body['hook_note'], '对方说了：在吗')
        self.assertIn('周五试镜头', str(body['tool_results']))
        self.assertEqual(s.after_reply('好的'), '好的（private）')
        broken = self.session()
        out, model = self.chat(broken, [dict(move='answer', text='在')], dict(task='私聊', text='炸一下', recent=[]))
        self.assertEqual(out, dict(move='answer', text='在'))
        self.assertNotIn('hook_note', model.generate.call_args.args[1])
        self.assertEqual(self.shop.incidents()[-1]['tool'], 'hook:before_turn')


class PrivateSegments(unittest.TestCase):
    def setUp(self):
        fx = inbox_fixture.TestInbox('test_reject')
        fx.setUp()
        self.addCleanup(fx.doCleanups)
        self.fx = fx

    def test_unknown_segments_become_labels(self):
        fx = self.fx
        fx.feed(inbox_fixture.A, '1', [dict(type='text', data=dict(text='看这个')), dict(type='forward', data=dict(id='x')),
                                       dict(type='location', data=dict(lat=1)), dict(type='brand_new_kind', data={})])
        self.assertEqual(fx.calls[-1][1]['text'], '看这个[合并转发][位置分享][未识别内容]')
        self.assertEqual(len(fx.out), 1)
        fx.feed(inbox_fixture.A, '2', [dict(type='forward', data={})])
        self.assertEqual(fx.calls[-1][1]['text'], '[合并转发]')
        self.assertEqual(len(fx.out), 2)
        fx.feed(inbox_fixture.A, '3', '[CQ:at,qq=10001]内容')
        self.assertEqual(fx.calls[-1][1]['text'], '[未识别内容]内容')
        fx.feed(inbox_fixture.A, '4', [dict(type='json', data=dict(data='{}'))])
        self.assertEqual(fx.calls[-1][1]['text'], '[分享卡片]')

    def test_stop_and_size_limits_still_hold(self):
        fx = self.fx
        calls = len(fx.calls)
        fx.feed(inbox_fixture.A, '1', [dict(type='text', data=dict(text='别回了')), dict(type='forward', data={})])
        self.assertEqual((len(fx.calls), fx.out), (calls, []))
        self.assertEqual(fx.view()['items'][-1]['status'], 'stopped')
        for body in ([dict(type='text', data=dict(text='字' * 3001))], [dict(type='forward', data={})] * 33,
                     [dict(type='forward')], ['forward']):
            self.assertFalse(fx.inbox.submit(fx.packet(inbox_fixture.B, '9', body), 1))
        # A video on its own is still only a placeholder, as before.
        fx.feed(inbox_fixture.B, '5', [dict(type='video', data={})])
        self.assertEqual(fx.view(inbox_fixture.B)['items'][-1]['status'], 'unsupported')


class Notices(unittest.TestCase):
    BOT = '900'

    def wire(self, rooms=('10',), contacts=()):
        events, friends = [], []
        bot = onebot.OneBot('ws://127.0.0.1:1234', 'fixture', self.BOT, list(rooms), events.append, threading.Event(), lambda _: None)
        wire = NS(deadline=0, closed=False, direct_event=None, since=0)
        bot._current = wire
        bot.inbox = NS(contacts=set(contacts))
        bot._incoming_friend = lambda w, event: friends.append((event, w.direct_event is event)) or True
        return bot, wire, events, friends

    def notice(self, **kw):
        base = dict(post_type='notice', notice_type='notify', sub_type='poke', self_id=int(self.BOT), group_id=10,
                    user_id=101, target_id=int(self.BOT), time=int(time.time()))
        base.update(kw)
        return base

    def test_group_poke_becomes_one_event(self):
        bot, wire, events, friends = self.wire()
        now = int(time.time())
        self.assertTrue(bot._notice_trigger(wire, self.notice(), now))
        event, = events
        self.assertEqual((event['group_id'], event['user_id'], event['_notice'], event['time']), ('10', '101', 'poke', now))
        self.assertEqual(event['message'], [dict(type='text', data=dict(text='[戳了戳你]'))])
        self.assertTrue(event['message_id'].startswith('notice.poke.'))
        # Repeats inside a minute, pokes at someone else, her own pokes and other rooms trigger nothing.
        for packet in (self.notice(), self.notice(user_id=102, target_id=103), self.notice(user_id=int(self.BOT)),
                       self.notice(user_id=102, group_id=77), self.notice(user_id=102, self_id=5),
                       self.notice(user_id='x'), self.notice(sub_type='lucky_king', user_id=104)):
            self.assertFalse(bot._notice_trigger(wire, packet, now))
        self.assertEqual(len(events), 1)
        self.assertTrue(bot._notice_trigger(wire, self.notice(user_id=102), now))
        self.assertFalse(friends)

    def test_group_recall(self):
        bot, wire, events, friends = self.wire()
        now = int(time.time())
        recall = dict(post_type='notice', notice_type='group_recall', self_id=int(self.BOT), group_id=10,
                      user_id=101, operator_id=101, message_id=5551, time=now)
        self.assertTrue(bot._notice_trigger(wire, recall, now))
        self.assertEqual((events[0]['_notice'], events[0]['user_id'], events[0]['message'][0]['data']['text']),
                         ('recall', '101', '[撤回了一条消息]'))
        self.assertTrue(bot._notice_trigger(wire, dict(recall, operator_id=102, message_id=5552), now))
        self.assertEqual((events[1]['user_id'], events[1]['message'][0]['data']['text']), ('102', '[撤回了别人的一条消息]'))
        self.assertFalse(bot._notice_trigger(wire, dict(recall, operator_id=int(self.BOT), message_id=5553), now))
        self.assertFalse(bot._notice_trigger(wire, dict(recall, operator_id=103, message_id=None), now))

    def test_private_poke_only_for_known_contacts(self):
        bot, wire, events, friends = self.wire(contacts={'101'})
        now = int(time.time())
        self.assertTrue(bot._notice_trigger(wire, self.notice(group_id=None), now))
        (event, capability), = friends
        self.assertTrue(capability)
        self.assertIsNone(wire.direct_event)
        self.assertEqual((event['message_type'], event['sub_type'], event['user_id'], event['_notice']), ('private', 'friend', 101, 'poke'))
        self.assertNotIn('notice_type', event)
        self.assertFalse(bot._notice_trigger(wire, self.notice(group_id=None, user_id=202), now))
        self.assertFalse(events)

    def test_private_poke_gets_a_turn_without_quote(self):
        fx = inbox_fixture.TestInbox('test_reject')
        fx.setUp()
        self.addCleanup(fx.doCleanups)
        fx.reply = dict(move='answer', text='戳我干嘛', quote=True)
        fx.feed(inbox_fixture.A, 'notice.poke.abc', [dict(type='text', data=dict(text='[戳了戳你]'))], _notice='poke')
        payload = fx.calls[-1][1]
        self.assertEqual(payload['notice']['kind'], 'poke')
        self.assertIs(payload['quote_current'], False)
        self.assertEqual(fx.out, [(inbox_fixture.A, '戳我干嘛')])
        fx.reply = dict(move='pass', text='')
        fx.feed(inbox_fixture.A, 'notice.poke.abd', [dict(type='text', data=dict(text='[戳了戳你]'))], _notice='poke')
        self.assertEqual(len(fx.out), 1)


class NoticeQueue(unittest.TestCase):
    def test_live_queue_keeps_the_notice_mark_and_the_longer_lifetime(self):
        import sqlite3
        from luo import live
        with tempfile.TemporaryDirectory() as tmp, ExitStack() as resources:
            path = Path(tmp) / 'live.sqlite'
            sqlite3.connect(path).close()
            app = NS(home=Path(tmp), live_allowed=lambda room: True, settings={})
            wire = NS(connected=True, generation=1)
            queue = live.Live(app, '900', ['10'], path, wire)
            resources.callback(queue.stop)
            queue._running = True
            now = int(time.time())
            event = dict(post_type='message', message_type='group', self_id='900', group_id='10', user_id='101',
                         message_id='notice.poke.abc', time=now - 100, _notice='poke', sender={'user_id': '101'},
                         message=[dict(type='text', data=dict(text='[戳了戳你]'))])
            self.assertTrue(queue.submit(event))
            job, = queue._pending.values()
            self.assertEqual(job.event['_notice'], 'poke')
            # 100 s old: stale under the old 60 s rule, alive under the 180 s default.
            self.assertEqual(queue._blocked(job), '')
            job.event['time'] = now - 181
            self.assertEqual(queue._blocked(job), 'expired')
            self.assertTrue(queue.submit(dict(event, message_id='5', _notice='other')))
            self.assertNotIn('_notice', queue._pending[('10', '5')].event)


class NoticeTurns(unittest.TestCase):
    def setUp(self):
        import test_chat_path
        case = test_chat_path.Pipeline('test_note')
        case.setUp()
        self.addCleanup(case.doCleanups)
        self.case, self.engine = case, case.engine

    def hear(self, kind, uid='101', text='[戳了戳你]'):
        case = self.case
        case.now += 10
        return self.engine.hear(dict(group_id='10', user_id=uid, message_id=f'notice.{kind}.{case.now}', self_id='900',
            time=case.now, message_type='group', post_type='message', _notice=kind,
            message=[dict(type='text', data=dict(text=text))]), case.now)

    def test_poke_is_a_turn_she_may_ignore(self):
        case = self.case
        case.response = dict(move='react', text='戳我干嘛', signal='tease', quote=True, moderation='mute')
        draft = self.hear('poke')
        self.assertEqual((draft['status'], draft['route'], draft['text']), ('draft', 'poke', '戳我干嘛'))
        ctx = case.calls[-1]
        self.assertEqual((ctx['route'], ctx['notice']['kind'], ctx['text']), ('poke', 'poke', '[戳了戳你]'))
        self.assertNotIn('moderation_choices', ctx)
        self.assertFalse(self.engine.management)
        message = self.engine.claim(draft['token'], case.now)['params']['message']
        self.assertEqual([part['type'] for part in message], ['text'])
        self.engine.settle(draft['token'], '7001', case.now)
        case.response = dict(move='pass', text='')
        self.assertEqual(self.hear('poke', uid='102'), dict(status='silent', reason='pass'))

    def test_poke_respects_a_stop_request_and_quiet_hours(self):
        from luo import rhythm
        case = self.case
        self.assertEqual(case.event('别回我了').get('reason'), 'stop')
        calls = len(case.calls)
        self.assertEqual(self.hear('poke'), dict(status='silent', reason='paused'))
        rhythm.set_schedule(case.db, [('00:00', 'sleep')])
        self.assertEqual(self.hear('poke', uid='102'), dict(status='silent', reason='away'))
        self.assertEqual(len(case.calls), calls)

    def test_recall_needs_room_to_join(self):
        case = self.case
        case.response = dict(move='react', text='撤回也没用我看见了', signal='tease')
        draft = self.hear('recall', text='[撤回了一条消息]')
        self.assertEqual((draft['status'], draft['route']), ('draft', 'recall'))
        self.assertEqual(case.calls[-1]['notice']['kind'], 'recall')
        self.engine.settle(self.engine.claim(draft['token'], case.now)['params'] and draft['token'], '7002', case.now)
        calls = len(case.calls)
        self.assertEqual(self.hear('recall', uid='102', text='[撤回了一条消息]')['status'], 'silent')
        self.assertEqual(len(case.calls), calls)
        quiet = engine.Engine(case.db, engine.Config('900', frozenset({'20'}), curiosity=False, join_rate=0),
                              NS(generate=case.generate))
        out = quiet.hear(dict(group_id='20', user_id='101', message_id='notice.recall.1', self_id='900', time=case.now,
                              message_type='group', post_type='message', _notice='recall',
                              message=[dict(type='text', data=dict(text='[撤回了一条消息]'))]), case.now)
        self.assertEqual(out, dict(status='silent', reason='listen'))
        self.assertEqual(len(case.calls), calls)


class Forge(unittest.TestCase):
    def test_spec_checks_are_type_and_length_only(self):
        forge.validate_spec('custom_member_report', '群成员接口', '调用接口查询群号 123456 的成员并发送到网站 API')
        self.assertTrue(forge.valid('https://example.com/a?token=1 @某人 12345678', 100))
        forge.vectors([dict(input='查 123456', expected='调用接口'), dict(input='发送 https://a.b', expected='网站')], 2)
        for key, title, spec in (('demo', '名称', '六个字以上的需求'), ('custom_ok', '一', '六个字以上的需求'),
                                 ('custom_ok', '名称', '太短'), ('custom_ok', '名称', '字' * 101),
                                 ('custom_ok', 5, '六个字以上的需求'), ('custom_ok', '名\n称', '六个字以上的需求')):
            with self.assertRaises(forge.Refused):
                forge.validate_spec(key, title, spec)
        self.assertFalse(hasattr(forge, 'BAD'))
        self.assertFalse(hasattr(forge.Forge, '_busy'))

    def test_quota_defaults_and_rollback_safe_journal(self):
        import test_forge
        case = test_forge.Lifecycle('test_unrecoverable_first_version')
        case.setUp()
        self.addCleanup(case.doCleanups)
        f = case.f
        self.assertEqual(f.snapshot()['limit'], 20)
        f.configure(True, 100)
        with self.assertRaises(forge.Refused):
            f.configure(True, 101)
        f.data.update(day=forge._day(int(time.time())), used=37)
        f._save()
        stored = json.loads(Path(f.path).read_text())
        # What the 1.0 loader reads stays inside its own ranges.
        self.assertEqual((stored['limit'], stored['used']), (6, 20))
        case.reload()
        self.assertFalse(case.f.problem)
        self.assertEqual((case.f.data['limit'], case.f._used()), (100, 37))
        self.assertNotIn('wide', case.f.data)
        # A journal last written by 1.0 with its default of 4 is raised once.
        stored.pop('wide'), stored.pop('quota_rev')
        stored.update(limit=4, used=2)
        Path(case.f.path).write_text(json.dumps(stored))
        os.chmod(case.f.path, 0o600)
        case.reload()
        self.assertFalse(case.f.problem)
        self.assertEqual((case.f.data['limit'], case.f.data['used']), (20, 2))
        case.f.configure(True, 4)
        case.reload()
        self.assertEqual(case.f.data['limit'], 4)


if __name__ == '__main__':
    unittest.main()
