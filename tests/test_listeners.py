"""Listener lifecycle, intake and services using only synthetic group messages."""
import hashlib
from pathlib import Path
import runpy
import sys
import tempfile
import threading
import time
import unittest
from types import SimpleNamespace as NS
from unittest.mock import Mock, patch

from mac import fence
from luo import devagent, listeners, moderation, qq_broker, studio, workshop
from luo.workshop_stub import Unavailable
import test_mate_live as mate_fixture
import test_moderation as moderation_fixture
from test_owner_name import use_legacy_owner as setUpModule


SOURCE = 'LISTEN = {"title": "图片提醒", "groups": ["10"]}\ndef run(payload, host):\n    return None\n'


class Published(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.shop = workshop.Workshop(self.home)
        self.enterContext(patch.object(self.shop, 'run_tests', return_value=dict(ok=True, output='passed')))
        self.shop.write_file('tests/test_hook_watch.py', 'pass')

    def publish(self, source=SOURCE, name='watch'):
        self.shop.write_file(f'hooks/{name}.py', source)
        return self.shop.publish_hook(name)

    def test_validation_and_metadata(self):
        for decl in ('dict(title="x", groups=["10"])', '{"title":" ", "groups":["10"]}',
                     repr(dict(title='x'*41, groups=['10'])), '{"title":"x","groups":[]}',
                     '{"title":"x","groups":["10","10"]}', '{"title":"x","groups":[10]}',
                     '{"title":"x","groups":["10a"]}', repr(dict(title='x', groups=list(map(str, range(21)))))):
            out = self.publish(f'LISTEN = {decl}\ndef run(payload, host): pass\n')
            self.assertFalse(out['ok'], out)
            self.assertIn('LISTEN', out['output'])
        for name in ('before_turn', 'after_reply'):
            self.assertFalse(self.publish(name=name)['ok'])
        self.assertTrue(self.publish()['ok'])
        self.assertEqual(self.shop.hook_history('watch')[-1]['title'], '图片提醒')
        self.assertEqual(self.shop.listener_entries['watch']['listen']['groups'], ['10'])
        self.shop.write_file('hooks/watch.py', SOURCE.replace('10', '20'))
        self.assertIn('10', self.shop.listener_groups)
        self.assertNotIn('20', self.shop.listener_groups)
        self.assertTrue(self.publish('def run(payload, host): pass\n')['ok'])
        self.assertFalse(self.shop.listener_groups)

    def test_enable_reports_paused_until_republished(self):
        self.assertTrue(self.publish()['ok'])
        entry = self.shop.listener_entries['watch']
        for _ in range(5):
            self.shop._listener_result('watch', entry, False)
        self.shop.revert_hook('watch', 0)
        self.assertTrue(self.shop.enable('hook', 'watch')['paused'])
        self.assertTrue(self.shop.enable('hook', 'watch')['paused'])
        self.assertNotIn('watch', self.shop.listener_entries)
        self.assertTrue(self.publish()['ok'])
        self.assertIn('watch', self.shop.listener_entries)

    def test_failure_pause_persists_republication_recovers(self):
        self.assertTrue(self.publish()['ok'])
        entry = self.shop.listener_entries['watch']
        failure = workshop._Run(done=dict(ok=False, error='broken'), exit=0)
        success = workshop._Run(done=dict(ok=True, result=None), exit=0)

        def run():
            self.shop.run_hook('watch', {'context': {'kind': 'group'}}, services={},
                               timeout=30, listener_entry=entry, listener_guard=lambda: True)

        with patch.object(self.shop, '_spawn', return_value=failure) as spawn:
            for _ in range(4):
                run()
            self.assertFalse(self.shop.listener_fields('watch', entry)['paused'])
            spawn.return_value = success
            run()
            spawn.return_value = failure
            for _ in range(5):
                run()
            self.assertTrue(self.shop.listener_fields('watch', entry)['paused'])
            self.assertEqual(len(self.shop.incidents()), 1)
            self.assertEqual(spawn.call_count, 10)
            self.assertTrue(spawn.call_args.kwargs['hard_timeout'])
            run()
            self.assertEqual(spawn.call_count, 10)
        reopened = workshop.Workshop(self.home)
        self.assertFalse(reopened.listener_entries)
        self.assertTrue(reopened.hook_history('watch')[-1]['paused'])
        row = studio.Studio._ws_hooks(studio.Studio.__new__(studio.Studio), reopened)[0]
        self.assertEqual(row['title'], '图片提醒')
        self.assertTrue(row['paused'])
        self.assertTrue(self.publish()['ok'])
        self.assertFalse(self.shop.hook_history('watch')[-1]['paused'])
        self.assertIsNot(self.shop.listener_entries['watch'], entry)
        with patch.object(self.shop, '_spawn') as spawn:
            run()
            spawn.assert_not_called()

    def test_preview_fake_look_and_no_dev_charge(self):
        self.assertTrue(self.publish()['ok'])
        dev = devagent.DevAgent.__new__(devagent.DevAgent)
        dev.workshop = self.shop
        dev.ledger = NS(remaining=lambda: 100)
        dev._activity, dev._stopped, dev._job_services = Mock(), Mock(return_value=False), Mock(return_value={})
        dev.ask_model = Mock(side_effect=AssertionError('trial look must not ask the model'))
        def launch(job, **kwargs):
            services = kwargs['services']
            self.assertNotIn('_look', job['input'])
            self.assertNotIn('recall', services)
            out = services['look'](1, '图里有什么', 300)
            return workshop._Run(done=dict(ok=True, result=dict(text=out)), exit=0)
        cases = [{'images': 1, '_look': {'1': '猫'}}, {'images': 1}]
        with patch.object(self.shop, '_spawn', side_effect=launch):
            rows = dev._trial(NS(job={}, writer_line=None), 'watch', True, cases)
        self.assertEqual([row['result']['text'] for row in rows], ['猫', '试用，没有真的看图'])
        self.assertIn('_look', cases[0])
        self.assertNotIn('_look', rows[0]['input'])
        dev.ask_model.assert_not_called()

    def test_fake_host_and_unavailable_service(self):
        runtime = self.shop.workspace / '.runtime'
        with patch.object(sys, 'path', [str(runtime), *sys.path]), patch.dict(sys.modules):
            Fake = runpy.run_path(str(runtime/'workshop_testkit.py'))['FakeHost']
        for value in ('猫', {1: '猫'}, lambda index, prompt, tokens: '猫'):
            host = Fake(look=value)
            self.assertEqual(host.look(1, 'what'), '猫')
            self.assertEqual(host.calls, [('look', 1, ('what', 300))])
        for value in (None, Fake.Unavailable('unavailable')):
            with self.assertRaises(Fake.Unavailable):
                Fake(look=value).look(1, 'what')
        state = workshop._RpcState(services={'look': lambda *a: (_ for _ in ()).throw(Unavailable('no'))})
        result = self.shop._answer_call(state, dict(id=1, service='look', payload=dict(index=1, prompt='what')))
        self.assertEqual(result['kind'], 'unavailable')
        self.shop.write_file('hooks/old_hook.py', 'def run(payload, host): pass\n')
        with patch.object(self.shop, '_spawn', return_value=workshop._Run(done=dict(ok=True, result=None))) as spawn:
            self.shop.run_hook('old_hook', {}, services={'look': lambda *a: 'bad'}, preview=True)
            self.assertNotIn('look', spawn.call_args.kwargs['services'])

    @unittest.skipUnless(fence.check(), 'nested Seatbelt unavailable')
    def test_real_sandbox_state_and_look(self):
        code = SOURCE.replace('    return None', '''
    from pathlib import Path
    p = Path("state/watch/count.txt")
    p.parent.mkdir(exist_ok=True)
    p.write_text(str(int(p.read_text())+1) if p.exists() else "1")
    assert host.look(1, "what") == "cat"
    try:
        host.recall("recent")
    except host.Unavailable:
        pass
    else:
        raise AssertionError("recall exposed")
    return {"ignored": True}''')
        self.assertTrue(self.publish(code)['ok'])
        for _ in range(2):
            entry = self.shop.listener_entries['watch']
            out = self.shop.run_hook('watch', {'images': 1}, services={'look': lambda *a: 'cat'},
                                     timeout=30, listener_entry=entry, listener_guard=lambda: True)
            self.assertIsNone(out)
        self.assertEqual((self.shop.workspace/'state/watch/count.txt').read_text(), '2')
        self.assertFalse(self.shop.incidents())


    @unittest.skipUnless(fence.check(), 'nested Seatbelt unavailable')
    def test_real_sandbox_timeout_includes_host_service(self):
        code = SOURCE.replace('    return None', '    host.look(1, "what")')
        self.assertTrue(self.publish(code)['ok'])
        entry = self.shop.listener_entries['watch']
        def slow(*args):
            time.sleep(2)
            return 'cat'
        self.shop.run_hook('watch', {'images': 1}, services={'look': slow}, timeout=.5,
                           listener_entry=entry, listener_guard=lambda: True)
        self.assertIn('timeout:', self.shop.incidents()[0]['error'])


class Intake(unittest.TestCase):
    def setUp(self):
        self.fixture = mate_fixture.Worker()
        self.addCleanup(self.fixture.doCleanups)
        self.fixture.setUp()
        self.app, self.live = self.fixture.app, self.fixture.live
        home = self.fixture.path.parent
        self.shop = workshop.Workshop(home)
        self.shop.write_file('hooks/watch.py', SOURCE)
        self.shop.write_file('tests/test_hook_watch.py', 'pass')
        self.enterContext(patch.object(self.shop, 'run_tests', return_value=dict(ok=True, output='passed')))
        self.assertTrue(self.shop.publish_hook('watch')['ok'])
        self.listener = listeners.Listeners(self.app, self.shop)
        self.addCleanup(self.listener.stop)
        self.app.listeners = self.listener
        self.app.directory = NS(roster={'10': dict(name='测试群', members={'101': dict(name='甲', role='admin')})})

    def add(self, text='普通消息', **kwargs):
        self.fixture.add(text, **kwargs)
        self.fixture.step()

    def test_ingest_payload_and_filters(self):
        self.add()
        self.assertEqual(len(self.listener.queue), 1)
        item = self.listener.queue.pop()
        self.assertEqual(item.payload, dict(room='10', room_name='测试群', sender='101', sender_name='甲',
            role='admin', text='普通消息', message_id='1', at=self.fixture.now, images=0,
            context=dict(kind='group', room='测试群', sender='甲', text='普通消息',
                         segments=[dict(type='text', chars=4)], images=0)))
        self.assertEqual(self.fixture.db.execute('SELECT count(*) FROM lines WHERE mid="1"').fetchone()[0], 1)
        self.assertTrue(self.live.submit(item.job.event))  # DB checks duplicate even after pending is cleared
        self.fixture.step()
        self.add(room='20')
        self.assertFalse(self.live.submit(dict(item.job.event, user_id='999', message_id='999')))
        hist = dict(item.job.event, message_id='555')
        self.assertTrue(self.live.submit(hist, history=True))
        self.fixture.step()
        self.app.settings['auto'] = False
        self.add()
        self.app.settings['auto'] = True
        self.app.forge = NS(data={'enabled': False})
        self.add()
        self.app.forge.data['enabled'] = True
        self.app.modes['10'] = 'mute'
        self.add()
        self.app.modes.clear()
        self.fixture.withdrawn.add(('10', str(self.fixture.index+1)))
        self.add()
        self.add(_notice='poke')
        self.app.controls['shield'] = True
        self.assertFalse(self.live.submit(dict(item.job.event, message='/help', message_id='700')))
        self.assertFalse(self.listener.queue)

    def test_no_active_listener_does_not_read_ledger_or_enqueue(self):
        self.assertTrue(self.shop.revert_hook('watch', 0)['ok'])
        with patch.object(self.shop, '_load_active', side_effect=AssertionError('intake must not read ledger')):
            self.add()
        self.assertFalse(self.listener.queue)

    def test_picture_positions_and_sender_role_from_event(self):
        png = 'base64://R0lGODlhAQABAIAAAAAAAP///ywAAAAAAQABAAACAUwAOw=='
        self.add([dict(type='image', data={}), dict(type='image', data={'file': png})],
                 sender=dict(user_id='101', nickname='乙', role='member'))
        item = self.listener.queue.pop()
        self.assertEqual(item.payload['images'], 2)
        self.assertEqual(item.payload['sender_name'], '乙')
        self.assertEqual(item.payload['role'], 'member')
        self.assertIsNone(item.pictures[0])
        self.assertTrue(item.pictures[1].startswith('data:image/'))
        self.assertNotIn('base64', str(item.payload))
        self.add(uid='102')
        self.assertNotIn('role', self.listener.queue.pop().payload)

    def test_expired_recalled_connection_and_replaced_version(self):
        self.add()
        item = self.listener.queue.pop()
        with patch.object(self.shop, 'run_hook') as run:
            self.fixture.withdrawn.add(('10', item.payload['message_id']))
            self.listener.run(item)
            self.fixture.withdrawn.clear()
            self.fixture.wire.generation += 1
            self.listener.run(item)
            self.fixture.wire.generation -= 1
            self.app.settings['auto'] = False
            self.listener.run(item)
            self.app.settings['auto'] = True
            self.app.modes['10'] = 'mute'
            self.listener.run(item)
            self.app.modes.clear()
            run.assert_not_called()
            self.assertTrue(self.shop.publish_hook('watch')['ok'])
            self.listener.run(item)
            run.assert_not_called()
            self.add()
            item = self.listener.queue.pop()
            item.queued -= listeners.QUEUE_AGE
            self.listener.run(item)
            self.assertEqual(self.listener.expired, 1)
            run.assert_not_called()
            self.add()
            item = self.listener.queue.pop()
            self.assertTrue(self.shop.revert_hook('watch', 0)['ok'])
            self.listener.run(item)
            run.assert_not_called()

    def test_queue_overflow_and_slow_hook_does_not_hold_intake(self):
        for _ in range(listeners.QUEUE_LIMIT + 1):
            self.add()
        self.assertEqual(len(self.listener.queue), listeners.QUEUE_LIMIT)
        self.assertEqual(self.listener.dropped, 1)
        self.assertEqual(self.listener.queue[0].payload['message_id'], '2')
        self.listener.queue.clear()
        entered, released = threading.Event(), threading.Event()
        self.addCleanup(released.set)
        def slow(*a, **kw):
            entered.set()
            released.wait(3)
        with patch.object(self.shop, 'run_hook', side_effect=slow):
            self.listener.start()
            self.add()
            self.assertTrue(entered.wait(1))
            self.add()
            self.assertEqual(len(self.listener.queue), 1)
            self.assertFalse(released.is_set())
            self.listener.stop()
            released.set()
            self.listener.thread.join(1)
        self.assertFalse(self.listener.thread.is_alive())

    def test_look_limits_and_no_files(self):
        self.add()
        item = self.listener.queue.pop()
        item.pictures = ('data:image/png;base64,synthetic', None, 'picture3', 'picture4')
        item.model = NS(model='fake', generate=Mock(return_value={'text': '猫'}))
        calls = item.model.generate
        def files():
            return {str(p.relative_to(self.shop.workspace)): hashlib.sha256(p.read_bytes()).hexdigest()
                    for p in self.shop.workspace.rglob('*') if p.is_file() and p.name != 'active.json'}
        before = files()
        services = self.listener._services(item, lambda: True, time.monotonic()+30)
        self.assertEqual(services['look'](1, '猫吗'), '猫')
        self.assertEqual(calls.call_args.args[2], [item.pictures[0]])
        self.assertNotIn('recall', services)
        for index in (0, 2, 5):
            with self.assertRaises(Unavailable):
                services['look'](index, 'what')
        for _ in range(3):
            services['look'](3, 'what')
        with self.assertRaises(Unavailable):
            services['look'](3, 'what')
        item.looks = 0
        now = time.time()
        active = self.shop._load_active()
        active['listener_looks'] = [now]*listeners.IMAGE_PER_HOUR
        self.shop._save_active(active)
        with self.assertRaises(Unavailable):
            services['look'](3, 'what')
        reopened = workshop.Workshop(self.shop.home)
        self.assertFalse(listeners.reserve_image(reopened, now))
        active['listener_looks'] = [now-listeners.IMAGE_WINDOW-1]*listeners.IMAGE_PER_HOUR
        self.shop._save_active(active)
        self.assertEqual(services['look'](3, 'what'), '猫')
        with patch.object(listeners.model_facts, 'facts', return_value={'images': False}):
            with self.assertRaises(Unavailable):
                services['look'](3, 'what')
        calls.side_effect = listeners.ModelError('budget')
        with self.assertRaises(Unavailable):
            services['look'](3, 'what')
        self.assertEqual(before, files())
        self.assertNotIn('base64', (self.shop.workspace/'active.json').read_text())
        self.assertEqual(len(self.shop._load_active()['listener_looks']), 2)

    def test_qq_rechecks_guards_for_each_call_and_ask_limit(self):
        self.add()
        item = self.listener.queue.pop()
        name, entry = item.hooks[0]
        guard = lambda: self.listener._valid(item, name, entry)
        broker = Mock()
        self.app.forge = NS(qq=broker)
        item.model = NS(model='fake', generate=Mock(return_value={'text': 'ok'}))
        services = self.listener._services(item, guard, time.monotonic()+30)
        services['qq']('send_group_msg', {'message':'hello'})
        ctx = broker.execute.call_args.args[2]
        self.assertEqual((ctx.room, ctx.peer, ctx.message), ('10', '101', '1'))
        self.assertTrue(broker.execute.call_args.kwargs['room_only'])
        for _ in range(3):
            self.assertEqual(services['ask_model']('what'), 'ok')
        with self.assertRaises(ValueError):
            services['ask_model']('what')
        self.fixture.withdrawn.add(('10', '1'))
        self.assertEqual(services['qq']('send_group_msg', {})['status'], 'not_sent')
        self.fixture.withdrawn.clear()
        self.assertTrue(self.shop.publish_hook('watch')['ok'])
        self.assertEqual(services['qq']('send_group_msg', {})['status'], 'not_sent')
        self.assertEqual(broker.execute.call_count, 1)


class BrokerScope(unittest.TestCase):
    def test_existing_moderation_limits_and_guard(self):
        f = moderation_fixture.TestModerator()
        self.addCleanup(f.doCleanups)
        f.setUp()
        f.app.moderator = f.m
        f.wire.policy_call = lambda action, params, guard, **kw: f.transport(action, params, guard)
        broker = qq_broker.Broker(NS(app=f.app))
        f.app.forge = NS(qq=broker)
        ctx = dict(kind='group', room=moderation_fixture.ROOM, peer=moderation_fixture.USER,
                   message='123', bot=moderation_fixture.BOT, owner=moderation_fixture.OWNER)
        for action in ('set_group_ban', 'send_group_msg'):
            broker.grants.grants[action, 'all'] = 1
        def ban(**args):
            return broker.execute('set_group_ban', args, ctx, guard=lambda: True, room_only=True)
        out = ban(user_id=moderation_fixture.USER, duration=999999)
        self.assertEqual(out['status'], 'ok', out)
        self.assertEqual(out['data']['duration'], moderation._CAP['seconds'])
        self.assertEqual(ban(user_id=moderation_fixture.OWNER, duration=100)['status'], 'refused')
        self.assertEqual(ban(group_id=moderation_fixture.OTHER, user_id=moderation_fixture.USER, duration=100)['status'], 'refused')
        self.assertEqual(broker.execute('send_group_msg', dict(group_id=moderation_fixture.OTHER, message='x'),
                                        ctx, guard=lambda: True, room_only=True)['status'], 'refused')
        broker.grants.grants['get_group_list', 'all'] = 1
        self.assertEqual(broker.execute('get_group_list', dict(group_id=moderation_fixture.ROOM),
                                        ctx, guard=lambda: True, room_only=True)['status'], 'refused')
        self.assertEqual(broker.execute('set_group_ban', dict(user_id=moderation_fixture.USER, duration=1),
                                        ctx, guard=lambda: False, room_only=True)['status'], 'not_sent')
        self.assertEqual(len(f.writes), 1)
