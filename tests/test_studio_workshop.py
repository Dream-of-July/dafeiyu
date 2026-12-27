"""W6b: the workbench 工坊 routes in luo/studio.py. No model, no QQ, no network beyond 127.0.0.1."""
import http.client
import json
import shutil
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace as Obj
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from luo import devagent, qq_broker, studio  # noqa: E402
from luo.dev_ledger import DevLedger  # noqa: E402
from luo.workshop import Workshop  # noqa: E402

TOOL = '''TOOL = {"title": "<b>标题</b>", "description": "说明 <script>", "params": {}}

def run(args, host):
    return "ok"
'''


def no_model(*a, **k):
    raise AssertionError('no model in these tests')


class FakeBroker:
    def __init__(self):
        self.calls, self.requests, self.granted, self.revoked = [], [], [], []

    def execute(self, action, params=None, ctx=None, *, guard=None, external_read=None):
        self.calls.append(dict(action=action, params=params, ctx=ctx, guard=guard, external_read=external_read))
        return {'status': 'ok', 'data': {'echo': action}}

    def snapshot(self):
        return dict(catalog=dict(total=3, free=1, grant=1, sealed=1), requests=list(self.requests), grants=[], receipts=[])

    def confirm(self, id, allow, scope=None):
        row = next((r for r in self.requests if r['id'] == id), None)
        if not row:
            return False
        self.requests.remove(row)
        self.granted.append((row['action'], allow, scope))
        return True

    def revoke(self, action, scope):
        self.revoked.append((action, scope))
        return True


class Base(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix='ws-studio-'))
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        self.home = self.root / 'home'
        self.home.mkdir(mode=0o700)
        self.s = self.make()

    def make(self, *, workshop=True):
        s = studio.Studio.__new__(studio.Studio)
        s.home = self.home
        s.stop, s.halt = threading.Event(), threading.Event()
        s.mutex = threading.RLock()
        s.csrf = 'test-token'
        s.plan = {'bot': '10001'}
        s.bot = '10001'
        s.threads = []
        s.alarm = ''
        s.live = s.inbox = None
        s.updates = None
        s.forge = Obj(qq=FakeBroker())
        s.workshop = s.dev = None
        if workshop:
            s.workshop = Workshop(self.home)
            s.dev = devagent.DevAgent(s.workshop, generate=no_model, ledger=DevLedger(self.home / 'dev' / 'ledger.json'),
                                      services=lambda info: {'qq': lambda a, p: s._dev_qq(a, p, info)},
                                      harness_root=studio.ROOT)
        self.addCleanup(s.halt.set)
        return s

    def act(self, route, **p):
        return studio.Studio.action(self.s, route, p)

    def refused(self, code, route, **p):
        with self.assertRaises(studio.Problem) as caught:
            self.act(route, **p)
        self.assertEqual(caught.exception.code, code, caught.exception.reason)
        return caught.exception.reason


class Routes(Base):
    def test_state_without_workshop_says_why(self):
        self.s = self.make(workshop=False)
        out = self.act('ws-state')
        self.assertFalse(out['available'])
        self.assertIn('学习功能', out['reason'])
        self.assertFalse(out['updates']['available'])
        self.assertEqual(out['qq']['catalog']['total'], 3)
        self.assertTrue(out['limits']['available'])
        self.assertIn('学习功能未启动', self.refused(409, 'ws-submit', goal='x'))

    def test_submit_cancel_and_job_steps_only_when_opened(self):
        out = self.act('ws-submit', goal='  解析网页正文 <b>  ')
        self.assertIn('已交给她', out['message'])
        job = out['jobs'][-1]
        self.assertEqual((job['goal'], job['label'], job['state']), ('解析网页正文 <b>', '排队中', 'queued'))
        self.assertEqual(self.s.dev._find(job['id'])['origin'], {'kind': 'workbench'})
        with self.s.dev._lock:
            self.s.dev._find(job['id'])['steps'] = [dict(n=1, tool='read_file', args='{}', result='x', ok=True, tokens=3)]
        self.assertEqual(self.act('ws-state')['jobs'][-1]['steps'], [])
        opened = self.act('ws-state', open=[job['id']])['jobs'][-1]
        self.assertEqual((opened['steps_total'], opened['steps'][0]['tool']), (1, 'read_file'))
        self.refused(400, 'ws-state', open='x')
        self.refused(400, 'ws-state', open=['a'] * 6)
        self.assertIn('已取消', self.act('ws-cancel', id=job['id'])['message'])
        self.assertEqual(self.act('ws-state')['jobs'][-1]['label'], '已取消')
        self.refused(409, 'ws-cancel', id=job['id'])
        for goal in ('', '   ', 5, 'x' * 4001):
            self.refused(400, 'ws-submit', goal=goal)
        self.refused(404, 'ws-nothing')

    def test_windows_and_docker_answer_only_permission_requests(self):
        for name, port in (('Windows', dict(native_runtime=object())),
                           ('Docker', dict(edition=('Docker', ['工具工坊', '自我更新'])))):
            with self.subTest(name):
                self.only_permission_requests(name, port)

    def only_permission_requests(self, name, port):
        self.s = self.make(workshop=False)
        for key, value in port.items():
            setattr(self.s, key, value)
        self.s.state = lambda room: 'state'
        broker = self.s.forge.qq
        broker.requests = [dict(id='r1', action='set_group_kick'), dict(id='r2', action='set_group_leave')]
        self.assertEqual([r['id'] for r in self.act('forge-qq')['qq']['requests']], ['r1', 'r2'])
        self.assertEqual(self.act('forge-qq-confirm', id='r1', allow=True), 'state')
        self.assertEqual(self.act('forge-qq-confirm', id='r2', allow=False), 'state')
        self.assertEqual(broker.granted, [('set_group_kick', True, None), ('set_group_leave', False, None)])
        self.act('forge-qq-revoke', action='set_group_kick', scope='42')
        self.assertEqual(broker.revoked, [('set_group_kick', '42')])
        self.s.forge.set_search = Mock()
        self.assertEqual(self.act('forge-search', enabled=False), 'state')
        self.s.forge.set_search.assert_called_once_with(False)
        for route in ('ws-state', 'ws-grant', 'ws-submit', 'forge-request', 'forge-design', 'forge-grant'):
            self.assertIn(name, self.refused(409, route))

    def test_a_job_from_a_phone_is_remembered_as_one(self):
        mac = self.act('ws-submit', goal='在 Mac 上说的')['jobs'][-1]['id']
        phone = self.act('ws-submit', goal='从手机上说的', viewer='phone')['jobs'][-1]['id']
        self.assertNotEqual(mac, phone)
        self.assertEqual([self.s.dev.owner_asked(i) for i in (mac, phone)], [True, False])
        self.assertEqual([self.s.dev.from_phone(i) for i in (mac, phone)], [False, True])

    def test_tools_files_revert_and_overlay(self):
        ws = self.s.workshop
        ws.write_file('tools/echo_text.py', TOOL)
        out = self.act('ws-state')
        tool = next(t for t in out['tools'] if t['name'] == 'echo_text')
        self.assertEqual((tool['title'], tool['path'], tool['active']), ('<b>标题</b>', 'tools/echo_text.py', False))
        self.assertIsInstance(out['hooks'], list)
        self.assertIsInstance(out['files']['available'], bool)
        self.assertIn('tools/echo_text.py', [f['path'] for f in out['files']['items']])
        self.assertEqual(self.act('ws-file', path='tools/echo_text.py')['text'], TOOL)
        self.refused(409, 'ws-file', path='../secret')
        self.refused(409, 'ws-file', path='tools/missing.py')
        self.refused(400, 'ws-file', path='')
        self.refused(409, 'ws-revert', name='echo_text')            # never published
        self.refused(400, 'ws-revert', name='echo_text', kind='other')
        self.refused(400, 'ws-revert', name='echo_text', version='1')
        saved = self.act('ws-overlay', text='说话短一点 <i>')
        self.assertEqual(saved['overlay_default'], '')
        self.assertEqual(saved['overlay'], '说话短一点 <i>')
        self.assertEqual(ws.read_file('prompt_overlay.md'), '说话短一点 <i>')
        if ws._git:  # Windows does not bring it
            ok, log = ws._run_git('log', '--oneline', '-1')
            self.assertTrue(ok and 'prompt_overlay' in log, log)
        self.refused(400, 'ws-overlay', text='字' * 6001)
        self.refused(400, 'ws-overlay', text=None)

    def test_one_switch_stops_everything_and_starts_nothing_old(self):
        self.s.forge.data, self.s.forge.configure = dict(limit=7), Mock()
        dev = self.s.dev
        jobs = [dev.submit(goal, origin=dict(kind='workbench')) for goal in ('第一件事', '第二件事')]
        talking = dev.chats.send('做一个小工具')['id']
        out = self.act('ws-all', on=False)
        self.s.forge.configure.assert_called_once_with(False, 7)
        self.assertFalse(out['settings']['dev_enabled'])
        self.assertEqual({j['id']: j['state'] for j in dev.status()}, dict.fromkeys(jobs, 'cancelled'))
        self.assertEqual(dev.chats.all[talking]['state'], 'stopped')
        self.assertFalse(json.loads((self.home / 'dev' / 'dev-settings.json').read_text())['dev_enabled'])
        out = self.act('ws-all', on=True)
        self.s.forge.configure.assert_called_with(True, 7)
        self.assertTrue(out['settings']['dev_enabled'])
        self.assertEqual({j['state'] for j in dev.status()}, {'cancelled'}, 'nothing that was stopped starts again')
        for bad in ({}, dict(on='no'), dict(on=1)):
            self.refused(400, 'ws-all', **bad)

    def test_dev_config_ranges_and_persistence(self):
        out = self.act('ws-dev-config', dev_enabled=False, dev_tokens=5_000_000, dev_max_steps=60)
        self.assertEqual((out['settings']['dev_enabled'], out['settings']['dev_tokens'], out['settings']['dev_max_steps']),
                         (False, 5_000_000, 60))
        self.assertEqual(out['budget']['limit'], 5_000_000)
        stored = json.loads((self.home / 'dev' / 'dev-settings.json').read_text())
        self.assertEqual(stored, dict(dev_enabled=False, dev_tokens=5_000_000, dev_max_steps=60))
        self.act('ws-dev-config', dev_max_steps=5)
        for bad in (dict(dev_tokens=20_000_001), dict(dev_tokens=-1), dict(dev_tokens=True), dict(dev_max_steps=4),
                    dict(dev_max_steps=201), dict(dev_max_steps=10.0), dict(dev_enabled='yes'), dict(other=1), {}):
            self.refused(400, 'ws-dev-config', **bad)
        self.act('ws-dev-config', dev_tokens=0)
        self.act('ws-dev-config', dev_tokens=20_000_000)
        # A restart applies what was saved.
        fresh = self.make()
        fresh._open_workshop_page()
        settings = fresh.dev.snapshot()['settings']
        self.assertEqual((settings['dev_enabled'], settings['dev_tokens'], settings['dev_max_steps']), (False, 20_000_000, 5))
        # A damaged file is ignored instead of breaking start-up.
        (self.home / 'dev' / 'dev-settings.json').write_text('{"dev_tokens": "lots", "dev_max_steps": 9}')
        self.assertEqual(fresh._ws_dev_saved(), {'dev_max_steps': 9})


class Grants(Base):
    def test_saved_decision_survives_restart_before_notify(self):
        from test_devagent import Script, step, finish
        action = 'set_group_name'
        b = self.s.forge.qq = qq_broker.Broker(Obj(app=Obj(home=self.home, rooms=['20001'],
                                                         transport=None, bot='10001')))
        self.s.dev._generate = Script([
            step("qq", action=action, params=dict(group_id=20001, group_name="测试")),
            finish(waiting_grant=action)])
        cid = self.s.dev.chats.send("改群名")["id"]
        self.s.dev.run_once()
        with patch.object(self.s.dev, "notify_grant", side_effect=SystemExit), self.assertRaises(SystemExit):
            self.s._ws_confirm(b.grants.pending()[0]["id"], True)
        restarted = self.make().dev
        self.assertEqual(restarted.chats.get(cid)["state"], "working")
        self.assertEqual(restarted.chats.get(cid)["turn"]["grant_answers"][action], "granted")

    def test_grant_only_wakes_matching_request(self):
        from test_devagent import Script, step, finish
        action = 'set_group_name'
        b = self.s.forge.qq = qq_broker.Broker(Obj(app=Obj(home=self.home, rooms=['20001', '20002'],
                                                         transport=None, bot='10001')))
        chats = self.s.dev.chats
        for room in (20001, 20002):
            self.s.dev._generate = Script([
                step("qq", action=action, params=dict(group_id=room, group_name="测试")),
                finish(waiting_grant=action)])
            chats.send(str(room))
            self.s.dev.run_once()
        first, second = chats.all.values()
        r1, r2 = b.grants.pending()
        self.s._ws_confirm(r1["id"], False)
        self.assertEqual(first["state"], "working")
        self.assertEqual(second["state"], "waiting_grant")
        self.s._ws_confirm(r2["id"], True)
        self.assertEqual(second["state"], "working")
        self.assertEqual(first["turn"]["grant_answers"][action], "denied")

    def test_decision_before_qq_returns_is_not_lost(self):
        from test_devagent import Script, step, finish
        for allow in (True, False):
            with self.subTest(allow=allow):
                s = self.make()
                action = 'set_group_name'
                b = s.forge.qq = qq_broker.Broker(Obj(app=Obj(home=self.home, rooms=['20001', '20002'],
                                                              transport=None, bot='10001')))
                s.dev._generate = script = Script([
                    step("qq", action=action, params=dict(group_id=20001 if allow else 20002, group_name="测试")),
                    finish(waiting_grant=action), step("reply", text="收到")])
                execute = b.execute
                def fast(*args, **kwargs):
                    result = execute(*args, **kwargs)
                    s._ws_confirm(result["request_id"], allow)
                    return result
                b.execute = fast
                cid = s.dev.chats.send("改群名")["id"]
                s.dev.run_once()
                self.assertFalse(b.grants.pending())
                self.assertEqual(s.dev.chats.get(cid)["state"], "working")
                self.assertEqual(s.dev.run_once(), cid)
                self.assertIn("已经授权" if allow else "拒绝", str(script.calls[-1]["messages"]))


    def test_dev_qq_returns_broker_result_and_passes_external_read(self):
        broker = self.s.forge.qq
        qq = self.s.dev._services({'external_read': True, 'job_id': 'j'})['qq']
        self.assertEqual(qq('get_group_list', {}), {'status': 'ok', 'data': {'echo': 'get_group_list'}})
        call = broker.calls[-1]
        self.assertIs(call['external_read'], True)
        self.assertEqual((call['ctx']['kind'], call['ctx']['room'], call['ctx']['peer']), ('private', '', ''))
        self.assertTrue(call['guard']())
        self.s.halt.set()
        self.assertFalse(call['guard']())
        self.s._dev_qq('get_group_list', {}, {})
        self.assertIs(broker.calls[-1]['external_read'], False)
        self.s.forge = Obj()
        self.assertEqual(self.s._dev_qq('get_group_list', {}, {})['status'], 'unavailable')

    def test_real_broker_turns_dev_writes_into_requests_and_grant_wakes_job(self):
        app = Obj(home=self.home, rooms=['20001'], transport=None, bot='10001')
        broker = self.s.forge.qq = qq_broker.Broker(Obj(app=app))
        out = self.s._dev_qq('set_group_name', {'group_id': 20001, 'group_name': '新名字'}, {})
        self.assertEqual(out['status'], 'needs_grant')
        # A read runs (here it reaches the missing transport instead of the grant queue).
        self.assertEqual(self.s._dev_qq('get_group_list', {}, {})['status'], 'unavailable')
        # A free social write has no conversation to land in, so it also becomes a request.
        self.assertEqual(self.s._dev_qq('send_group_msg', {'group_id': 20001, 'message': 'hi'}, {})['status'], 'needs_grant')
        self.assertEqual(self.s._dev_qq('set_group_name', {'group_id': 20001, 'group_name': 'x'}, {'external_read': True})['status'],
                         'refused')
        state = self.act('ws-state')
        rows = {r['action']: r for r in state['qq']['requests']}
        self.assertEqual(set(rows), {'set_group_name', 'send_group_msg'})
        job = self.s.dev.submit('改群名', origin={'kind': 'workbench'})
        with self.s.dev._lock:
            self.s.dev._find(job).update(state='waiting_grant', grant_action='set_group_name')
        out = self.act('ws-grant', request_id=rows['set_group_name']['id'], allow=True, scope='all')
        self.assertIn('撤销', out['message'])
        self.assertEqual(self.s.dev._find(job)['state'], 'queued')
        self.assertIn('set_group_name', self.s.dev._find(job)['resume_note'])
        self.assertEqual([(g['action'], g['scope']) for g in out['qq']['grants']], [('set_group_name', 'all')])
        self.refused(409, 'ws-grant', request_id=rows['set_group_name']['id'], allow=True)   # already decided
        self.refused(400, 'ws-grant', request_id=rows['send_group_msg']['id'], allow=True, scope='20001')
        self.refused(400, 'ws-grant', request_id=rows['send_group_msg']['id'], allow='yes')
        denied = self.act('ws-grant', request_id=rows['send_group_msg']['id'], allow=False)
        self.assertEqual(denied['qq']['requests'], [])
        self.assertEqual(self.act('ws-revoke', action='set_group_name', scope='all')['qq']['grants'], [])
        self.refused(409, 'ws-revoke', action='set_group_name', scope='all')

    def test_open_dev_wires_broker_selfupdate_and_saved_settings(self):
        s = self.make(workshop=False)
        (self.home / 'dev').mkdir(exist_ok=True)
        (self.home / 'dev' / 'dev-settings.json').write_text('{"dev_max_steps": 77}')
        with patch.object(devagent.DevAgent, 'start', lambda self: None):
            s._open_dev()
        self.assertIsNotNone(s.dev)
        self.assertEqual(s.dev.settings['dev_max_steps'], 77)
        self.assertIsNotNone(s.updates)
        self.assertIs(s.dev.updates, s.updates)
        self.assertTrue(any(t.name == 'ws-update-loop' for t in s.threads))
        result = s.dev._services({'external_read': True})['qq']('get_group_list', {})
        self.assertEqual(result['status'], 'ok')
        self.assertIs(s.forge.qq.calls[-1]['external_read'], True)
        s.live = Obj(_pending={('r', 'm'): 1}, _queues={})
        self.assertFalse(s._ws_idle())
        s.live = Obj(_pending={}, _queues={})
        self.assertTrue(s._ws_idle())

    def test_a_refused_request_ends_the_job_that_waits_for_it(self):
        broker = self.s.forge.qq
        broker.requests += [dict(id='r1', action='kick'), dict(id='r2', action='kick')]
        job = self.s.dev.submit('踢人', origin={'kind': 'workbench'})
        self.s.dev._find(job).update(state='waiting_grant', grant_action='kick')
        self.s._ws_confirm('r1', False)
        self.assertEqual(self.s.dev._find(job)['state'], 'waiting_grant')   # asked for another group too
        self.s._ws_confirm('r2', False)
        self.assertEqual(self.s.dev._find(job)['state'], 'failed')
        self.assertIn('没有同意', self.s.dev._find(job)['needs'])

    def test_forge_confirm_also_notifies(self):
        broker = self.s.forge.qq
        broker.requests.append(dict(id='r1', action='kick'))
        seen = []
        self.s.dev.notify_grant = seen.append
        self.s._ws_confirm('r1', True)
        self.assertEqual((seen, broker.granted), (['kick'], [('kick', True, None)]))
        broker.requests.append(dict(id='r2', action='kick'))
        self.s._ws_confirm('r2', False)
        self.assertEqual(seen, ['kick'])
        with self.assertRaises(studio.Problem):
            self.s._ws_confirm('gone', True)


class FakeUpdates:
    def __init__(self):
        self.records, self.calls = {}, []

    def status(self, patch_id):
        return dict(self.records.get(patch_id, {}))

    def all_records(self):
        return self.records

    def pending(self):
        return [dict(id=k, reason='<改>', files=[dict(path='luo/x.py', protected=True, added=1, removed=0)],
                     changed=False, diff='+<script>') for k, v in self.records.items() if v['state'] == 'waiting_owner']

    def history(self):
        return [dict(patch_id='p0', outcome='rolled_back', reason='health', at=1)]

    def approve(self, patch_id, allow):
        self.calls.append(('approve', patch_id, allow))
        self.records[patch_id]['state'] = 'ready' if allow else 'rejected'
        return dict(self.records[patch_id])

    def request(self, patch_id):
        self.calls.append(('request', patch_id))

    def deploy(self, patch_id):
        self.calls.append(('deploy', patch_id))
        self.records[patch_id]['state'] = 'restarting'
        return dict(self.records[patch_id])

    def collect_result(self):
        return None

    def restart_info(self):
        return dict(waiting=dict(patch_id='p9', force_at=9) if self.records.get('p9') else None, probation=None)

    watched = None

    def on_probation(self):
        return self.watched

    def restart_now(self):
        self.calls.append(('restart_now',))
        return self.restart_info()


class SelfUpdateAndLimits(Base):
    def wait(self):
        for t in getattr(self.s, '_ws_threads', []):
            t.join(5)

    def test_updates_link_patches_to_jobs(self):
        for meta in (dict(id='p1', job_id='j1', job='old'), dict(id='p2', job='j2')):
            folder = self.s.dev.dir / 'patches' / meta['id']
            folder.mkdir(parents=True)
            (folder / 'meta.json').write_text(json.dumps(meta), encoding='utf-8')
        patches = self.act('ws-state')['updates']['patches']
        self.assertEqual({p['id']: p['job'] for p in patches}, {'p1': 'j1', 'p2': 'j2'})

    def test_the_page_reads_the_update_records_once(self):
        u = self.s.updates = FakeUpdates()
        u.status = lambda patch_id: self.fail('the whole file again for every patch')
        for number in range(12):
            folder = self.s.dev.dir / 'patches' / ('p%d' % number)
            folder.mkdir(parents=True)
            (folder / 'meta.json').write_text(json.dumps(dict(id=folder.name, job_id='j')), encoding='utf-8')
        u.records = dict(p3=dict(state='kept', test=dict(ok=True, passed=7)))
        reads = []
        u.all_records = lambda: reads.append(1) or u.records
        patches = {p['id']: p for p in self.act('ws-state')['updates']['patches']}
        self.assertEqual((patches['p3']['state'], patches['p4']['state'], len(reads)), ('kept', '', 1))

    def test_a_patch_that_went_stale_is_made_again_by_its_job(self):
        from luo import selfupdate
        u = self.s.updates = FakeUpdates()
        redone = []
        self.s.dev.redo_patch = redone.append
        def stale(patch_id, allow=True):
            u.records[patch_id] = dict(state='refused', reason=selfupdate.STALE + '，……luo/x.py')
            return u.records[patch_id]
        u.records = {'p1': dict(state='waiting_owner')}
        u.approve = stale
        self.s._ws_approve_and_deploy('p1')
        self.assertEqual(redone, ['p1'])
        u.tick = lambda: None
        u.advance = lambda owner_asked: stale('p2') and 'p2'
        self.s.halt.wait = lambda seconds, rounds=iter([False, True]): next(rounds)
        self.s._ws_update_loop()
        self.assertEqual(redone, ['p1', 'p2'])
        u.records, u.request = {'p4': dict(state='tests_failed')}, stale
        self.act('ws-update-request', patch_id='p4')                        # she asked for the test herself
        self.wait()
        self.assertEqual(redone.pop(), 'p4')
        u.records = {'p3': dict(state='refused', reason='路径无效')}
        self.s._ws_redo('p3')
        self.s._ws_redo(None)
        self.assertEqual(redone, ['p1', 'p2'])

    def test_restart_button(self):
        u = self.s.updates = FakeUpdates()
        self.s._ws_idle = lambda: True
        self.assertIsNone(self.act('ws-state')['updates']['restart']['waiting'])
        self.assertEqual(self.act('ws-restart')['message'], '正在重启，约半分钟后恢复')
        u.records = {'p9': dict(state='restarting')}
        self.s._ws_idle = lambda: False
        info = self.act('ws-state')['updates']['restart']
        self.assertEqual((info['waiting']['patch_id'], info['busy']), ('p9', True))
        self.assertIn('进入新版本', self.act('ws-restart')['message'])
        self.assertIn('会放弃', self.act('ws-restart')['message'])
        self.assertEqual(u.calls.count(('restart_now',)), 3)
        # The supervisor does not restart a release it is still watching. Asking anyway would restart her unasked later.
        u.watched = dict(patch_id='p9')
        self.assertIn('10 分钟后', self.refused(409, 'ws-restart'))
        self.assertEqual(u.calls.count(('restart_now',)), 3)

    def test_absent_selfupdate_degrades(self):
        out = self.act('ws-state')
        self.assertFalse(out['updates']['available'])
        self.assertIn('尚未就绪', self.refused(409, 'ws-restart'))
        for route in ('ws-update-approve', 'ws-update-deploy', 'ws-update-request'):
            self.assertIn('尚未就绪', self.refused(409, route, patch_id='p1', allow=True))

    def test_approve_runs_in_background_then_deploys(self):
        u = self.s.updates = FakeUpdates()
        u.records = {'p1': dict(state='waiting_owner'), 'p2': dict(state='waiting_owner'), 'p3': dict(state='ready')}
        state = self.act('ws-state')['updates']
        self.assertTrue(state['available'])
        self.assertEqual([x['id'] for x in state['pending']], ['p1', 'p2'])
        self.assertEqual(state['history'][0]['outcome'], 'rolled_back')
        self.assertIn('正在跑全量测试', self.act('ws-update-approve', patch_id='p1', allow=True)['message'])
        self.wait()
        self.assertEqual(u.calls[:2], [('approve', 'p1', True), ('deploy', 'p1')])
        self.assertIn('已拒绝', self.act('ws-update-approve', patch_id='p2', allow=False)['message'])
        self.refused(409, 'ws-update-approve', patch_id='p2', allow=True)
        self.refused(400, 'ws-update-approve', patch_id='p2', allow='yes')
        self.refused(400, 'ws-update-approve', patch_id='../x', allow=True)
        self.act('ws-update-deploy', patch_id='p3')
        self.wait()
        self.assertEqual(u.calls[-1], ('deploy', 'p3'))
        self.refused(409, 'ws-update-deploy', patch_id='p2')

    def test_rolled_back_update_becomes_a_dev_job(self):
        u = self.s.updates = FakeUpdates()
        u.collect_result = lambda: dict(patch_id='p9', outcome='rolled_back', reason='健康检查失败')
        self.s._ws_collect()
        job = self.s.dev.snapshot()['jobs'][-1]
        self.assertIn('健康检查失败', job['goal'])
        self.assertEqual((job['kind'], job['origin']), ('build', {'kind': 'selfupdate', 'patch': 'p9'}))
        u.collect_result = lambda: dict(patch_id='p8', outcome='kept')
        self.s._ws_collect()
        u.collect_result = lambda: dict(patch_id='p7', outcome='aborted', reason='版本已被手动更换')
        self.s._ws_collect()
        u.collect_result = lambda: dict(patch_id='p6', outcome='rolled_back', reason='小满手动回滚')
        self.s._ws_collect()
        self.assertEqual(len(self.s.dev.snapshot()['jobs']), 1)

    def test_bonus_route(self):
        self.assertIn('临时加 1,000,000', self.act('ws-bonus', tokens=1_000_000)['message'])
        self.assertEqual(self.s.dev.ledger.usage()['bonus'], 1_000_000)
        self.assertIn('撤销', self.act('ws-bonus', tokens=0)['message'])
        self.assertIn('2000 万', self.refused(400, 'ws-bonus', tokens=30_000_000))
        self.refused(400, 'ws-bonus', tokens='1')

    def test_group_controls(self):
        seen = []
        s = self.s
        s.rooms = ['1001', '1002']
        s.live = Obj(control=lambda room, mode: seen.append((room, mode)) or True)
        s.state = lambda room: dict(room=room)
        s.failures_seen = {}
        self.assertEqual(self.act('cooldown-clear', room='1001'), dict(room='1001'))
        self.assertEqual(seen, [('1001', 'cooldown')])
        self.refused(400, 'cooldown-clear', room='9999')
        self.act('failures-seen', room='')
        self.assertEqual(sorted(s.failures_seen), ['1001', '1002'])
        stored = json.loads((self.home / 'failures-seen.json').read_text())
        self.assertEqual(stored, s.failures_seen)
        before = s.failures_seen['1002']
        time.sleep(1.1)
        self.act('failures-seen', room='1001')
        self.assertGreater(s.failures_seen['1001'], before)
        self.assertEqual(s.failures_seen['1002'], before)
        s.live = None
        self.refused(409, 'cooldown-clear', room='1001')

    def test_rollback_retry_and_fault_routes(self):
        u = self.s.updates = FakeUpdates()
        outs = [dict(mode='probation', to='1.0-old'), dict(mode='stack', to='1.0-prev'), ValueError('没有更早的 1.0 版本可以回退')]
        def rollback_now():
            out = outs.pop(0)
            if isinstance(out, Exception):
                raise out
            return out
        u.rollback_now = rollback_now
        self.assertIn('看门狗正在退回 1.0-old', self.act('ws-rollback')['message'])
        self.assertIn('退回上一版 1.0-prev', self.act('ws-rollback')['message'])
        self.assertIn('没有更早', self.refused(409, 'ws-rollback'))
        self.s.updates = None
        self.assertIn('尚未就绪', self.refused(409, 'ws-rollback'))
        dev = self.s.dev
        job = dev.submit('x', origin={})
        dev._set(dev._find(job), state='failed')
        self.assertIn('重新排队', self.act('ws-retry', id=job)['message'])
        self.refused(409, 'ws-retry', id='nope')
        dev._repairs['sig'] = dict(tool='t', attempts=3, needs_human='看', incidents=[])
        self.assertIn('重置次数', self.act('ws-repair', signature='sig', op='retry')['message'])
        self.assertEqual(dev._repairs['sig']['attempts'], 0)
        self.assertIn('处理完', self.act('ws-repair', signature='sig', op='resolve')['message'])
        self.refused(409, 'ws-repair', signature='sig', op='resolve')
        self.refused(400, 'ws-repair', signature='sig', op='boom')
        self.refused(409, 'ws-incident', id='nope')

    def test_limits_route_and_absence(self):
        out = self.act('ws-state')['limits']
        names = [r['name'] for r in out['ranges']]
        self.assertIn('model_calls_per_turn', names)
        for name,low,high in [('sticker_reviews_per_day',0,5000),('sticker_space_mb',100,20480)]:
            self.assertIn(name,names)
            for value in (low,high):
                saved=self.act('ws-limits',patch={name:value})
                self.assertEqual(saved['limits']['values'][name],value)
            for value in (low-1,high+1):
                self.refused(400,'ws-limits',patch={name:value})
        saved = self.act('ws-limits', patch={'model_calls_per_turn': 10})
        self.assertEqual(saved['limits']['values']['model_calls_per_turn'], 10)
        self.assertIn('下一轮', saved['message'])
        self.refused(400, 'ws-limits', patch={'model_calls_per_turn': 999})
        self.refused(400, 'ws-limits', patch={'nope': 1})
        self.refused(400, 'ws-limits', patch={})
        import luo
        kept = luo.limits
        del luo.limits
        try:
            with patch.dict(sys.modules, {'luo.limits': None}):
                self.assertFalse(self.act('ws-state')['limits']['available'])
                self.assertIn('尚未就绪', self.refused(409, 'ws-limits', patch={'model_calls_per_turn': 9}))
        finally:
            luo.limits = kept


class Gate(Base):
    def test_http_routes_need_the_page_token_and_serve_assets(self):
        from pair_transport import use_pairs
        use_pairs(self)
        srv = studio.ThreadingHTTPServer(('127.0.0.1', 0), studio.Handler)
        srv.studio = self.s
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        port = srv.server_port
        host = '127.0.0.1:%d' % port

        def post(headers, body=b'{}'):
            c = http.client.HTTPConnection('127.0.0.1', port, timeout=10)
            c.request('POST', '/api/ws-state', body=body, headers={'Host': host, 'Content-Type': 'application/json', **headers})
            r = c.getresponse()
            return r.status, json.loads(r.read() or b'{}')

        self.assertEqual(post({})[0], 403)
        self.assertEqual(post({'Origin': 'http://' + host, 'X-ALuo': 'wrong'})[0], 403)
        self.assertEqual(post({'Origin': 'http://evil.example', 'X-ALuo': 'test-token'})[0], 403)
        status, out = post({'Origin': 'http://' + host, 'X-ALuo': 'test-token'})
        self.assertEqual(status, 200)
        self.assertTrue(out['available'])
        for path, kind in (('/ui-main.mjs', 'javascript'), ('/ui-kit.css', 'css')):
            c = http.client.HTTPConnection('127.0.0.1', port, timeout=10)
            c.request('GET', path, headers={'Host': host})
            r = c.getresponse()
            self.assertEqual(r.status, 200)
            self.assertIn(kind, r.getheader('Content-Type'))
            r.read()
        c = http.client.HTTPConnection('127.0.0.1', port, timeout=10)
        c.request('GET', '/workshop.js', headers={'Host': host})
        r = c.getresponse()
        self.assertEqual(r.status, 404)
        r.read()


if __name__ == '__main__':
    unittest.main()
