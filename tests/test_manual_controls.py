"""Owner's manual controls: clear cooldowns, mark failures handled, dev bonus budget,
cancel or start a queued forge build. Temp files only; no QQ, model or network."""
from pathlib import Path
from types import SimpleNamespace as NS
from contextlib import closing
import shutil, sqlite3, sys, tempfile, threading, time, unittest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from test_owner_name import use_legacy_owner as setUpModule
from luo import devagent, forge, live
from luo.dev_ledger import DevLedger
from luo.workshop import Workshop

DAY = 86400


class Clock:
    def __init__(self, now):
        self.now = now

    def __call__(self):
        return self.now


class LiveControls(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix='manual-'))
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.path = self.dir / 'chat.sqlite'
        self.app = NS(settings={'timezone': 'UTC'}, failures_seen={})
        self.live = live.Live(self.app, '99', ['1001', '1002'], str(self.path))
        self.addCleanup(self.live.stop)

    def write(self, sql, *rows):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.executemany(sql, rows)

    def test_clear_cooldowns_only_for_that_room(self):
        now = int(time.time())
        self.write('INSERT INTO idle VALUES(?,?,?)', ('1001', 'join', now + 600), ('1001', 'share', now + 1800),
                   ('1002', 'join', now + 600))
        self.assertFalse(self.live.control('1001', 'cooldown'))          # not running yet
        self.assertTrue(self.live.start())
        self.assertFalse(self.live.control('9999', 'cooldown'))
        self.assertTrue(self.live.control('1001', 'cooldown'))
        for _ in range(100):
            left = self.live.reader.execute('SELECT room,kind FROM idle ORDER BY room,kind').fetchall()
            if left == [('1002', 'join')]:
                break
            time.sleep(.05)
        self.assertEqual(left, [('1002', 'join')])

    def test_failures_marked_handled_stop_counting(self):
        now = int(time.time())
        self.write("INSERT INTO live_turns(room,mid,ts,status,reason) VALUES(?,?,?,?,?)",
                   ('1001', 'm1', now - 30, 'failed', 'http_502'), ('1001', 'm2', now - 20, 'unknown', 'receipt_unknown'),
                   ('1001', 'm3', now - 5, 'failed', 'http_502'), ('1002', 'm4', now - 20, 'failed', 'x'))
        before = self.live.summary('1001')
        if before['failed'] != 2:          # the test ran across UTC midnight
            self.skipTest('day boundary')
        self.assertEqual((before['failed'], before['unknown']), (2, 1))
        self.app.failures_seen = {'1001': now - 10}
        after = self.live.summary('1001')
        self.assertEqual((after['failed'], after['unknown']), (1, 0))       # only the newer one
        self.assertEqual(self.live.summary('1002')['failed'], 1)           # other rooms untouched


class DevBonus(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix='bonus-'))
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.clock = Clock(DAY * 20000 + 100)

    def test_bonus_is_for_today_only(self):
        ledger = DevLedger(self.dir / 'ledger.json', daily_tokens=1000, clock=self.clock)
        ledger.charge(1000)
        self.assertEqual(ledger.remaining(), 0)
        usage = ledger.set_bonus(500)
        self.assertEqual((usage['limit'], usage['bonus'], usage['remaining']), (1500, 500, 500))
        self.assertEqual(ledger.charge(100), 400)
        self.assertEqual(DevLedger(self.dir / 'ledger.json', daily_tokens=1000, clock=self.clock).remaining(), 400)
        self.assertEqual(ledger.set_bonus(0)['remaining'], 0)
        ledger.set_bonus(500)
        self.clock.now += DAY
        self.assertEqual((ledger.usage()['bonus'], ledger.remaining()), (0, 1000))

    @unittest.skipIf(sys.platform == 'win32', 'Starts the POSIX tool workshop')
    def test_bonus_wakes_jobs_parked_for_the_budget(self):
        ledger = DevLedger(self.dir / 'ledger.json', daily_tokens=10, clock=self.clock)
        ledger.charge(10)
        agent = devagent.DevAgent(Workshop(self.dir / 'home'), generate=lambda *a, **k: None, ledger=ledger,
                                  services=lambda info: {}, harness_root=self.dir, clock=self.clock)
        job_id = agent.submit('x', origin={})
        agent._set(agent._find(job_id), needs=devagent.BUDGET_NEEDS, not_before=self.clock.now + DAY)
        other = agent.submit('y', origin={})
        agent._set(agent._find(other), not_before=self.clock.now + 300, needs='模型出错，5 分钟后再试')
        self.assertEqual(agent.add_bonus(1000)['remaining'], 1000)
        self.assertEqual((agent._find(job_id)['not_before'], agent._find(job_id)['needs']), (0, ''))
        self.assertEqual(agent._find(other)['not_before'], self.clock.now + 300)   # other waits stay


class Stub:
    def __init__(self):
        self.responses = []


class ForgeQueue(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.app = NS(home=Path(tmp.name), bot='100', rooms=['42'], stop=threading.Event(), halt=threading.Event(),
                      paused=False, settings={'auto': True}, controls={'lookup': 'adaptive'}, plan=True,
                      private_allowed=lambda uid: True, live_allowed=lambda room: True,
                      transport=NS(connected=True, generation=1), session={'lane': 'local'},
                      live=NS(_pending={}, last_received=0), inbox=NS(_pending=set(), _accepting=True, contacts={}))
        self.f = self.app.forge = forge.Forge(self.app, Stub)

    def queued(self):
        self.f.request('custom_flip', '翻转文字', '将输入文字逆序输出，空串返回空串',
                       [dict(input='ab', expected='ba'), dict(input='', expected='')])
        return self.f.data['jobs'][-1]

    def test_run_now_and_cancel(self):
        job = self.queued()
        job['retry_after'] = forge.stamp() + 1800
        self.assertGreater(forge.public(job)['waiting_until'], forge.stamp())
        self.f.run_now(job['id'])
        self.assertEqual(job['retry_after'], 0)
        job['resume_at'] = forge.stamp() + 600
        self.f.run_now(job['id'])
        self.assertLessEqual(job['resume_at'], forge.stamp())
        self.f.cancel_job(job['id'])
        self.assertEqual(job['status'], 'stopped')
        self.assertIn('小满手动取消', job['note'])
        with self.assertRaises(forge.Refused):
            self.f.cancel_job(job['id'])
        with self.assertRaises(forge.Refused):
            self.f.run_now(job['id'])
        with self.assertRaises(forge.Refused):
            self.f.cancel_job('nope')


if __name__ == '__main__':
    unittest.main()
