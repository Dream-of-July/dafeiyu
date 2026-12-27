"""Exercise the chat path with an isolated workshop and a recording QQ wire."""
import inspect
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace as NS
import unittest
from unittest.mock import patch
from dataclasses import replace

import test_mate_tools as turns
from luo import qq_policy, workshop, workshop_stub
from mac import fence


def run(args, host):
    nodes = [{"type": "node", "data": {"id": host.context.get("message_id", "31")}}]
    target = {"group_id": args["group_id"]} if "group_id" in args else {}
    return host.qq("send_forward_msg", messages=nodes, **target)


SOURCE = 'TOOL = {"title":"转发","description":"转发本条","params":{}}\n' + inspect.getsource(run)


def forward_catalog(case):
    if 'send_forward_msg' not in qq_policy.snow_catalog.ACTIONS:
        case.enterContext(patch.dict(qq_policy.snow_catalog.ACTIONS,
                                     send_forward_msg=('转发', 'messages:array', 'object')))
        case.enterContext(patch.dict(qq_policy.sdk_shapes.SHAPES, send_forward_msg=(
            {'messages':'array', 'group_id?':'number', 'user_id?':'number'}, {'message_id':'number'})))


class Forward(unittest.TestCase):
    def setUp(self):
        self.fx = turns.ToolTurn()
        self.fx.setUp()
        self.addCleanup(self.fx.doCleanups)
        home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(workshop.Workshop, '_run_git', return_value=(False, '')))
        self.enterContext(patch.object(workshop.Workshop, '_commit', return_value=''))
        self.shop = self.fx.app.workshop = workshop.Workshop(home)
        forward_catalog(self)
        self.shop.write_file('tools/forward.py', SOURCE)
        self.shop.write_file('tests/test_forward.py', '''import unittest
from workshop_testkit import load_tool, FakeHost
class Check(unittest.TestCase):
    def test_send(self):
        host = FakeHost(qq={"send_forward_msg": {"status":"ok"}})
        self.assertEqual(load_tool("forward").run({},host)["status"], "ok")
''')
        if not fence.check():
            # Only execute this test's fixed function, never load workshop files in-process.
            self.shop.run_tests = lambda names: dict(ok=True, output='stub')
            self.shop._spawn = self.launch
        result = self.shop.publish('forward')
        self.assertTrue(result['ok'], result)

    def launch(self, job, *, services, timeout):
        self.assertEqual(Path(job['path']).read_text(), SOURCE)
        channel = NS(request=lambda op, data: services[op](data['action'], data['params']))
        result = run(job['input'], workshop_stub.Host(channel, job['context']))
        return workshop._Run(exit=0, done=dict(ok=True, result=result))

    def test_forward(self):
        for room, target in [('10', {'group_id': 10}), ('', {'user_id': 2})]:
            with self.subTest(room=room):
                ask = replace(self.fx.ask, room=room, raw='[CQ:reply,id=27]转发')
                found = self.fx.collect(turns.lookup(dict(op='ws_forward')), turns.ANSWER, ask=ask)
                value = found.session.events[0]['result']['result']
                self.assertEqual(value['status'], 'ok', value)
                action, params, guard = self.fx.wire.policy_call.call_args.args
                self.assertEqual(action, 'send_forward_msg')
                self.assertEqual(params, dict(target, messages=[dict(type='node', data=dict(id='31'))]))
                self.assertTrue(guard())
                ctx = found.session.workshop_bridge.context()
                self.assertEqual((ctx['message_id'], ctx['sender_id'], ctx['quote_id']), ('31', '2', '27'))
                self.assertEqual(ctx.get('room_id'), room or None)
                for key in ('message_id', 'room_id', 'sender_id', 'quote_id'):
                    self.assertNotIn(key, self.fx.body(0))
                self.assertTrue(found.session.qq_sent)
                self.assertEqual(self.fx.body()['qq_sent'], found.session.send_receipts)
        self.assertEqual(self.fx.wire.policy_call.call_count, 2)

    def test_cross_scope_and_direct(self):
        found = self.fx.collect(turns.lookup(dict(op='ws_forward', group_id=20),
                                turns.action('send_forward_msg')), turns.ANSWER)
        tool, direct = [e['result'] for e in found.session.events]
        self.assertEqual(tool['result']['status'], 'needs_grant', tool)
        self.assertEqual(direct['status'], 'refused')
        self.assertIn('要说的话直接写在回复里', direct['message'])
        self.fx.wire.policy_call.assert_not_called()

    def test_receipt_outlives_model_and_duplicate(self):
        found = self.fx.collect(turns.lookup(dict(op='ws_forward'), dict(op='ws_forward', group_id=10)),
                                turns.ModelError('timeout'))
        self.assertFalse(found.error)
        self.assertIn('转发', found.text)
        self.fx.wire.policy_call.assert_called_once()

    def test_receipt_survives_wall_deadline(self):
        from luo import mate_tools
        # Expire the lookup only after the broker has acknowledged the forward.
        original = mate_tools._Model.generate
        def generate(model, *args):
            if self.fx.wire.policy_call.called:
                model.clock.end = 0
                return turns.ANSWER
            return original(model, *args)

        with patch.object(mate_tools._Model, 'generate', generate):
            found = self.fx.collect(turns.lookup(dict(op='ws_forward')))
        self.assertEqual(found.error, '')
        self.assertIn('转发', found.text)
        self.fx.wire.policy_call.assert_called_once()

    def test_logged_call_and_expiration(self):
        self.fx.collect(turns.lookup(dict(op='ws_forward', group_id=20)), turns.ANSWER)
        runs = self.shop.runs
        row, = runs.recent('forward')
        self.assertEqual((row['version'], row['args'], row['ctx_kind']), (1, {'group_id': 20}, 'group'))
        self.assertEqual(row['qq'][0]['status'], 'needs_grant')
        self.assertEqual(set(row['qq'][0]), {'action', 'status', 'message'})
        self.assertTrue(self.shop.list_tools()[0]['last_run']['failed'])
        self.assertFalse(runs.path.is_relative_to(self.shop.workspace))
        if os.name != 'nt':
            self.assertEqual(runs.path.stat().st_mode & 0o777, 0o600)
        with patch('luo.workshop_runs.time.time', return_value=row['at'] + 3 * 86400):
            self.assertEqual(runs.recent('forward'), [])

    def test_quote_count_and_model_timeout(self):
        ask = replace(self.fx.ask, quote_id='-34567', quote_images=2)
        found = self.fx.collect(turns.lookup(dict(op='ws_forward')), turns.ModelError('http_500'), ask=ask)
        ctx = found.session.workshop_bridge.context()
        self.assertEqual((ctx['quote_id'], ctx['quote_images']), ('-34567', 2))
        self.assertNotIn('-34567', str(self.fx.body()))
        self.assertIn('转发', found.text)

    def test_before_and_after_host_send_with_existing_restrictions(self):
        for name in ('before_turn', 'after_reply'):
            self.shop.write_file(f'hooks/{name}.py', SOURCE)
            self.shop.write_file(f'tests/test_hook_{name}.py', f"""import unittest
from workshop_testkit import load_hook
class T(unittest.TestCase):
    def test_entry(self):
        self.assertTrue(callable(load_hook("{name}").run))
""")
            self.assertTrue(self.shop.publish_hook(name)['ok'])
        found = self.fx.collect(turns.ANSWER)
        bridge = found.session.workshop_bridge
        for name in ('before_turn', 'after_reply'):
            host = bridge.services()['qq']
            self.assertEqual(host('get_group_info', {'group_id': 20})['status'], 'refused')
            self.shop.run_hook(name, {'context': bridge.context()}, services=bridge.services())
            row, = self.shop.runs.recent('hook:' + name)
            self.assertEqual(row['qq'][0]['status'], 'ok' if name == 'before_turn' else 'duplicate')
        self.fx.wire.policy_call.assert_called_once()


class Log(unittest.TestCase):
    def test_retention_scope_and_inflight(self):
        from luo.workshop_runs import Runs
        runs = Runs(Path(self.enterContext(tempfile.TemporaryDirectory())))

        def add(i, room='10', uid='2'):
            ctx = dict(kind='group' if room else 'private', room_id=room, sender_id=uid, message_id=str(i),
                       quote_id='1' if i == 9 else '')
            runs.finish(runs.start('demo', ctx), 3, {'i': i}, ctx, '字' * 500, '', 10)
        for i in range(24):
            add(i)
        self.assertEqual([r['args']['i'] for r in runs.recent('demo', 50)], list(range(23, 3, -1)))
        self.assertEqual(len(runs.recent('demo')[0]['result']), 300)
        add(8, '', '2')
        add(8, '20', '3')
        pending = runs.start('demo', dict(room_id='10', message_id='8'))
        runs.erase(room='10', mid='8')
        runs.finish(pending, 1, {}, {}, 'late', '', 0)
        runs.erase(room='10', mid='1')
        rows = runs.recent('demo', 20)
        self.assertEqual(sum(r['args']['i'] == 8 for r in rows), 2)
        self.assertFalse(any(r['args']['i'] == 9 for r in rows))
        runs.erase(sender='2', mid='8')
        runs.erase(room='10')
        self.assertEqual(len(runs.recent('demo')), 1)
        runs.erase(sender='3')
        self.assertEqual(runs.recent('demo'), [])

    def test_hook_filter_and_storage_failure(self):
        from luo.workshop_runs import Runs
        runs = Runs(Path(self.enterContext(tempfile.TemporaryDirectory())))
        for name in ['hook:before_turn', 'hook:after_reply', 'hook:watch']:
            runs.finish(runs.start(name, {}), 1, {}, {}, None, '', 1)
        self.assertEqual(set(runs.latest()), {'hook:watch'})
        runs.finish(runs.start('hook:before_turn', {}), 1, {}, {}, None, 'boom', 2)
        self.assertTrue(runs.latest()['hook:before_turn']['failed'])
        with patch.object(runs, '_db', side_effect=OSError('disk full')):
            runs.finish(runs.start('demo', {}), 1, {}, {}, None, 'error', 0)


class Preview(unittest.TestCase):
    def setUp(self):
        from luo import devagent, snow_tools
        import test_devagent
        self.enterContext(patch.object(workshop.Workshop, '_run_git', return_value=(False, '')))
        self.enterContext(patch.object(workshop.Workshop, '_commit', return_value=''))
        self.fx = test_devagent.Base()
        self.fx.setUp()
        self.addCleanup(self.fx.doCleanups)
        self.shop = self.fx.shop
        self.shop.run_tests = lambda names: dict(ok=True, output='stub')
        self.dev = self.fx.agent(docs=snow_tools.search)
        job = self.dev._find(self.dev.submit('试用', origin={}))
        self.run_job = devagent._Run(job, [])
        self.shop.write_file('tools/forward.py', SOURCE)
        self.shop.write_file('tests/test_forward.py', 'pass')
        forward_catalog(self)

    def test_three_outcomes_no_effects_and_overrides(self):
        from luo import qq_broker
        from unittest.mock import Mock
        wire = Mock(connected=True)
        broker = self.dev.preview_broker = qq_broker.Broker(NS(app=NS(transport=wire)))

        def spawn(job, *, services, timeout):
            self.assertNotIn('_qq', job['input'])
            self.assertNotIn('_context', job['input'])
            result = run(job['input'], workshop_stub.Host(
                NS(request=lambda op, data: services[op](data['action'], data['params'])), job['context']))
            return workshop._Run(exit=0, done=dict(ok=True, result=result))

        self.shop._spawn = spawn
        trials = [{'_qq': {'send_forward_msg': {'message_id': 7}}},
                  {'group_id': 20}, {'group_id': 'bad'}]
        rows = self.dev._trial(self.run_job, 'forward', False, trials)
        self.assertEqual([r['qq'][0]['result']['status'] for r in rows], ['ok', 'needs_grant', 'refused'])
        self.assertEqual(rows[0]['result']['data'], {'message_id': 7})
        self.assertTrue(rows[0]['result']['simulated'])
        self.assertEqual(rows[0]['context']['kind'], 'group')
        self.assertEqual(rows[2]['result'], broker.execute('send_forward_msg', {'group_id':'bad'}, dict(room='10')))
        out = self.dev._execute(self.run_job, 'call_tool', dict(name='forward', args={},
                                _context={'kind':'private', 'message_id':'456'}))
        self.assertEqual(out['qq'][0]['params']['messages'][0]['data']['id'], '456')
        self.assertEqual(out['result']['status'], 'ok')
        self.assertFalse(broker.done or broker.grants.pending() or broker.limiter.events or wire.mock_calls)
        self.assertFalse(self.fx.qq_calls or self.shop.runs.recent('forward'))

    def test_gate_tools_hooks_listeners_and_read_fixture(self):
        from unittest.mock import Mock
        self.dev._review = Mock(return_value={'pass': True})
        def spawn(job, *, services, **kwargs):
            value = services['qq']('get_msg', {})
            if value['data']:
                value = services['qq']('send_group_msg', {'message':'试用'})
            return workshop._Run(exit=0, done=dict(ok=True, result=value))

        self.shop._spawn = spawn
        for name, declaration in [('sample', ''), ('before_turn', ''), ('watch', 'LISTEN={"title":"监听","groups":["10"]}\n')]:
            hook = name != 'sample'
            folder, prefix = ('hooks', 'hook_') if hook else ('tools', '')
            self.shop.write_file(f'{folder}/{name}.py', declaration + '''TOOL={"title":"试用","description":"试用"}
def run(p,host):
    if host.qq("get_msg")["data"]:
        return host.qq("send_group_msg", message="试用")
''')
            self.shop.write_file(f'tests/test_{prefix}{name}.py', 'pass')
            self.dev._review.reset_mock()
            for trials in ([], [{'_qq': {'get_msg': None}}]):
                out = self.dev._publish(self.run_job, name, hook=hook, trials=trials)
                self.assertFalse(out['ok'])
                self.assertIn('试用没有走到 send_group_msg', out['error'])
                self.dev._review.assert_not_called()
            out = self.dev._publish(self.run_job, name, hook=hook, trials=[{'_qq': {'get_msg': {'data':1}}}])
            self.assertTrue(out['ok'], out)
            self.dev._review.assert_called_once()
        self.assertFalse(self.fx.qq_calls)

    def test_runs_external_and_docs(self):
        self.shop.runs.finish(self.shop.runs.start('forward', {}), 1, {}, {}, '没找到，未发送', '', 1)
        out = self.dev._execute(self.run_job, 'runs', {'name':'ws_forward'})
        self.assertEqual(out['runs'][0]['result'], '没找到，未发送')
        self.assertTrue(self.run_job.external_result and self.run_job.job['external_read'])
        for name, access in [('send_msg','open'), ('get_friend_list','reference')]:
            out = self.dev._execute(self.run_job, 'snow_docs', {'query':name})
            self.assertEqual(out['docs'][0]['route']['access'], access)

    def test_search(self):
        (self.fx.harness / 'luo/engine.py').write_text("""def context():
    return {'kind': 'group', 'module': 'workshop'}

def other():
    return 'workshop'
""")
        for query in ['"kind":', '"context"', 'workshop_context']:
            result = self.dev._tool_search_harness(self.run_job, {'query': query})
            self.assertIn('context', result['found'])
            self.assertEqual(result['total'], 1)
        self.assertIn('相近的', result['found'])

    def test_call_tool_replays_hook_repair_and_verifies_snapshot(self):
        from unittest.mock import Mock
        self.dev._review = Mock(return_value={'pass': True})
        for name, declaration in [('before_turn', ''), ('watch', 'LISTEN={"title":"监听","groups":["10"]}\n')]:
            label = 'hook:' + name
            original = {'text': '测试', 'context': {'kind': 'group', 'room_id': '10'},
                        '_qq': {'send_group_msg': {'status': 'bad'}}, '_look': {'1': 'original'}}
            self.shop.write_file(f'hooks/{name}.py', declaration +
                                 'def run(p,host): return host.qq("send_group_msg", message=p["text"])')
            self.shop.write_file(f'tests/test_hook_{name}.py', 'pass')
            self.shop._record_incident(label, 1, original, original['context'], 'broken')
            incident, = self.shop.incidents()
            self.run_job.job.update(kind='repair', incident=incident, resolved=False)
            seen = []
            def spawn(job, *, services, **kwargs):
                seen.append((job['input'], job['path'], 'look' in services))
                result = services['qq']('send_group_msg', {'message': '测试'})
                return workshop._Run(exit=0, done=dict(ok=True, result=result))
            self.shop._spawn = spawn
            out = self.dev._execute(self.run_job, 'call_tool', dict(name=label, args=original))
            self.assertTrue(out['ok'], out)
            self.assertEqual(out['qq'][0]['action'], 'send_group_msg')
            self.assertEqual(seen[0][0], original)
            self.assertEqual(seen[0][2], bool(declaration))
            out = self.dev._execute(self.run_job, 'publish_hook', dict(name=name))
            self.assertTrue(out['ok'], out)
            self.assertEqual(out['verify']['resolved'], [incident['id']])
            self.assertEqual([item[0] for item in seen], [original] * 3)
            self.assertIn('published/', seen[-1][1].replace(os.sep, '/'))
            self.assertFalse(self.fx.qq_calls or self.shop.runs.recent(label))

    def test_repair_uses_incident_inputs_without_trial_controls_or_live_writes(self):
        original = {'_context': {'kind':'group'}, '_qq': {}, 'x':31}
        self.run_job.job['incident'] = dict(id='probe', tool='forward', args=original, ctx_kind='private')
        self.assertTrue(self.shop.publish('forward')['ok'])
        seen = []
        def spawn(job, *, services, **kwargs):
            seen.append((job['input'], job['context'], services['qq']('send_msg', {'message':'hi'})))
            return workshop._Run(exit=0, done=dict(ok=True, result='ok'))
        self.shop._spawn = spawn
        self.assertTrue(self.dev._verify_repair(self.run_job, 'forward', False)['ok'])
        self.assertEqual(seen[0][:2], (original, {'kind':'private'}))
        self.assertTrue(seen[0][2]['simulated'])
        self.assertFalse(self.fx.qq_calls or self.shop.runs.recent('forward'))


class Integration(unittest.TestCase):
    def test_listener_dispatch_context_and_log(self):
        import test_listeners
        fx = test_listeners.Intake()
        fx.setUp()
        self.addCleanup(fx.doCleanups)
        fx.add('普通消息')
        fx.add('[CQ:reply,id=1]引用')
        item = fx.listener.queue.pop()
        with patch.object(fx.shop, '_spawn', return_value=workshop._Run(
                exit=0, done=dict(ok=True, result='监听结果'))) as spawn:
            fx.listener.run(item)
        ctx = spawn.call_args.args[0]['context']
        self.assertEqual((ctx['room_id'], ctx['sender_id'], ctx['message_id'], ctx['quote_id']),
                         ('10', '101', '2', '1'))
        row, = fx.shop.runs.recent('hook:watch')
        self.assertEqual(row['result'], '监听结果')

    def test_real_recall_dispatch(self):
        import time
        from luo import timeline, workshop_runs
        home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        runs = workshop_runs.Runs(home)
        app = NS(home=home, bot='9', rooms=['10'], private_allowed=lambda _: True, live_allowed=lambda _: True,
                 workshop=NS(runs=runs))
        history = timeline.Timeline(app)
        self.addCleanup(history.clips.clear)
        for room in ('10', ''):
            ctx = dict(room_id=room, sender_id='2', message_id='32')
            runs.finish(runs.start('demo', ctx), 1, {}, ctx, 'ok', '', 1)
        event = dict(post_type='notice', user_id='2', self_id='9', message_id='32', time=int(time.time()))
        history.notice(dict(event, notice_type='group_recall', group_id='10'))
        self.assertEqual(len(runs.recent('demo')), 1)
        history.notice(dict(event, notice_type='friend_recall'))
        self.assertFalse(runs.recent('demo'))

    def test_person_and_room_controls_erase_only_matching_rows(self):
        import test_person
        import test_card_page
        from luo.workshop_runs import Runs
        for fixture, group, uid in [(test_person.Routes, test_person.A, test_person.UID),
                                    (test_card_page.CardRoutesTest, test_card_page.fixture.ROOM, '2')]:
            with self.subTest(fixture=fixture.__name__):
                fx = fixture()
                fx.setUp()
                try:
                    ledger = Runs(fx.app.home)
                    fx.app.workshop = NS(runs=ledger)
                    for room, peer in [(group, uid), ('20', '3')]:
                        ctx = dict(room_id=room, sender_id=peer)
                        ledger.finish(ledger.start('demo', ctx), 1, {}, ctx, peer, '', 1)
                    if fixture is test_person.Routes:
                        fx.post('person-card', dict(id=fx.app.directory.person_id(uid), op='forget'))
                    else:
                        fx.post('diary-clear')
                    self.assertEqual([row['result'] for row in ledger.recent('demo')], ['3'])
                finally:
                    fx.app.workshop = None
                    fx.doCleanups()
