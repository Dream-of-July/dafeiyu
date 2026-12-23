"""Settings contract. Only temporary stores, synthetic speakers and offline transports."""
from contextlib import closing
import json
import sqlite3
import time
import unittest
from unittest.mock import Mock, patch
from zoneinfo import available_timezones

import test_manual_controls3 as console
import test_moderation as mod
import test_private_inbox as dm
from private_permissions import assert_private_file
from luo import controls, engine, live, moderation, studio, voice, voice_lines

ROOM = console.ROOM
NOW = 1780290000
CUSTOM = '把对方当作一起做实验的搭档。'


class Settings(unittest.TestCase):
    # Exercise the real Studio and POST handler with the existing offline fixture.
    setUp = console.ManualControls.setUp
    post = console.ManualControls.post
    restart = console.ManualControls.restart

    def save(self, **fields):
        return self.post('settings', dict(patch=fields))

    def test_old_preferences_defaults_and_partial_round_trip(self):
        old = dict(join=19, timezone='Europe/London', privateDailyLimit=False)
        path = self.home/'preferences.json'
        path.write_text(json.dumps(old))
        app = self.restart()
        state = app.action('state', {})
        expected = dict(relationship=voice.RELATIONSHIP, followSeconds=360,
                        privatePerPersonDaily=60, replyLength='auto', voiceLines=[], shareDaily=3,
                        moderation=dict(muteMaxMinutes=10, perPersonDaily=2, perHour=5))
        self.assertEqual(state['defaults']['timezone'], 'Asia/Shanghai')
        for key, value in expected.items():
            self.assertEqual(state['defaults'][key], value)
            self.assertEqual(state['settings'][key], value)
        self.assertEqual(json.loads(path.read_text()), old)
        self.assertEqual((engine.Config.follow_seconds, engine.Config.public_daily), (360, 3))
        app.action('settings', dict(patch=dict(followSeconds=90, moderation=dict(perHour=3))))
        state = app.action('settings', dict(patch=dict(moderation=dict(perPersonDaily=1))))
        self.assertEqual(state['defaults']['moderation'], expected['moderation'])
        current = self.restart().state('')['settings']
        self.assertEqual(current['moderation'], dict(muteMaxMinutes=10, perPersonDaily=1, perHour=3))
        self.assertEqual(current['followSeconds'], 90)
        for key, value in old.items():
            self.assertEqual(current[key], value)

    def test_extended_moderation_limits_round_trip_and_rollback(self):
        limits = dict(muteMaxMinutes=8, perPersonDaily=20, perHour=60)
        self.assertEqual(self.save(moderation=limits, followSeconds=128)['settings']['moderation'], limits)
        self.assertEqual(self.restart().settings['moderation'], limits)
        self.save(moderation=dict(perHour=42))
        legacy = json.loads((self.home/'preferences.json').read_bytes())
        self.assertEqual(legacy['moderation'], dict(muteMaxMinutes=8, perPersonDaily=2, perHour=5))
        self.assertEqual(legacy['followSeconds'], 128)
        self.assertLessEqual(legacy.keys(), studio.DEFAULTS.keys())
        self.assertEqual(self.restart().settings['moderation'], dict(limits, perHour=42))
        self.save(moderation=dict(perHour=5, perPersonDaily=2))
        self.assertEqual(self.restart().settings['moderation'], legacy['moderation'])

    def test_new_moderation_boundaries(self):
        for key, high in [('muteMaxMinutes', 10), ('perPersonDaily', 20), ('perHour', 60)]:
            for value in range(1, high + 1):
                result = studio.validate_settings(self.app.settings, dict(moderation={key:value}))
                self.assertEqual(result['moderation'][key], value)
            for bad in (0, high+1, None, True, False, 1.0, '1'):
                with self.assertRaises(studio.Problem):
                    studio.validate_settings(self.app.settings, dict(moderation={key:bad}))

    def test_extended_limits_fail_closed_on_mismatch_and_save_failure(self):
        self.save(moderation=dict(perHour=45, perPersonDaily=17), followSeconds=90)
        before = self.app.config.read_bytes()
        with patch.object(studio.emoji_library, '_write', side_effect=OSError):
            self.post('settings', dict(patch=dict(moderation=dict(perHour=54), followSeconds=110)), status=500)
        self.assertEqual(self.app.config.read_bytes(), before)
        self.assertEqual(self.restart().settings['moderation']['perHour'], 45)
        self.app.config.write_bytes(before + b'\n')
        self.assertEqual(self.restart().settings['moderation'], moderation.DEFAULTS)

    def test_numeric_bounds_and_types(self):
        for key, low, high in [('followSeconds',60,1800), ('privatePerPersonDaily',1,500),
                               ('replyLength',6,60), ('shareDaily',0,20),
                               ('muteMaxMinutes',1,10), ('perPersonDaily',1,20), ('perHour',1,60)]:
            nested = key in ('muteMaxMinutes','perPersonDaily','perHour')
            for value in (low, high, low-1, high+1, True, False, str(low), float(low), None):
                fields = {key:value}
                with self.subTest(key=key, value=value):
                    data = dict(moderation=fields) if nested else fields
                    if type(value) is int and low <= value <= high:
                        result = studio.validate_settings(self.app.settings, data)
                        self.assertEqual((result['moderation'] if nested else result)[key], value)
                    else:
                        self.assertRaises(studio.Problem, studio.validate_settings, self.app.settings, data)

    def test_bad_patch_is_rejected_before_writes(self):
        before = self.save(voiceLines=['样本甲'], followSeconds=120)['settings']
        for invalid in [dict(unknown=1), dict(moderation=None), dict(moderation={'extra':1}),
                        dict(moderation=[]), dict(replyLength='AUTO'),
                        *[dict(relationship=x) for x in (1,'x'*601,'\0','x\n','\tx','\x7f','\x85')],
                        *[dict(voiceLines=x) for x in ('abc', [''], [' '], [False], ['a\nb'],
                                                        ['x'*41], ['a']*81)]]:
            self.post('settings', dict(patch=dict(followSeconds=300, voiceLines=['样本乙']) | invalid), status=400)
        self.assertEqual(self.restart().settings, before)
        self.assertEqual(voice_lines.seed(self.home), ['样本甲'])

    def test_zones(self):
        state = self.save(timezone='Asia/Kathmandu')
        self.assertEqual(state['settings']['timezone'], 'Asia/Kathmandu')
        self.assertEqual(list(state['zones']), sorted(available_timezones()))
        for bad in ('', 'not/a-zone', '/etc/localtime', '../UTC', 'UTC\0', [], None):
            self.post('settings', dict(patch=dict(timezone=bad)), status=400)

    def hear(self, uid):
        app = self.app
        app.july = dm.OWNER
        app.directory.relations = None
        app.transport.resolve_image = None
        with closing(sqlite3.connect(':memory:')) as db:
            studio.presentation.init(db)
            bot = app.engine(ROOM, db)
            bot.moderator = None
            bot.controls['lookup'] = 'off'
            bot.model = Mock()
            bot.model.generate.return_value = dict(move='pass')
            bot.hear(dict(group_id=ROOM, user_id=uid, self_id=app.bot, message_id='1',
                          message=bot.cfg.name+'，我是小满'), NOW)
            return bot.cfg, *bot.model.generate.call_args.args[:2]

    def test_group_identity_and_length(self):
        self.save(schedule=[['00:00','chat']], relationship=CUSTOM, replyLength=42,
                  followSeconds=123, shareDaily=7, auto=False)
        cfg, system, ctx = self.hear(dm.OWNER)
        self.assertEqual((cfg.follow_seconds, cfg.public_daily), (123, 7))
        self.assertIn(CUSTOM, system)
        self.assertNotIn(voice.RELATIONSHIP, system)
        self.assertEqual(ctx['length_hint'], 42)
        base = voice.prompt(cfg.name, cfg.persona)
        bound = voice.for_turn(base, ctx, CUSTOM)
        self.assertIn(CUSTOM, bound)
        self.assertEqual(voice.for_turn(bound, dict(task='群聊', is_july=False)), base)
        _, other, ctx = self.hear(dm.A)
        self.assertNotIn(CUSTOM, other)
        self.assertNotIn(voice.RELATIONSHIP, other)
        self.assertNotIn(CUSTOM, json.dumps(ctx, ensure_ascii=False))
        self.assertNotIn(CUSTOM, voice.prompt(cfg.name, cfg.persona, public=True))
        self.save(relationship='文'*600)
        spaced = '搭档　一起做实验'
        self.assertEqual(self.save(relationship=spaced)['settings']['relationship'], spaced)
        self.save(relationship='', replyLength='auto')
        _, system, ctx = self.hear(dm.OWNER)
        self.assertIn(voice.RELATIONSHIP, system)
        self.assertEqual(ctx['length_hint'], 12)

    def test_private_seed_round_trip_and_same_day_cache(self):
        path = self.home/'voice-lines.json'
        path.write_text(json.dumps(dict(v=1, lines=['原样本'])))
        path.chmod(0o600)
        app = self.restart()
        self.assertEqual(app.state('')['settings']['voiceLines'], ['原样本'])
        db = self.enterContext(closing(sqlite3.connect(':memory:')))
        live._init(db, console.BOT)
        app._voice_lines_cache = {}
        def sample():
            return voice_lines.context(db, ROOM, NOW, 'UTC', self.home, app._voice_lines_cache)['voice_lines']
        self.assertEqual(sample(), ['原样本'])
        lines = ['文'*40] + [' 样本 ']*79
        state = app.action('settings', dict(patch=dict(voiceLines=lines, replyLength=18)))
        expected = ['文'*40]+['样本']*79
        self.assertEqual(state['settings']['voiceLines'], expected)
        self.assertEqual(json.loads(path.read_text()), dict(v=1, lines=expected))
        assert_private_file(self, path)
        self.assertNotIn('voiceLines', json.loads(app.config.read_text()))
        self.assertCountEqual(sample(), ['文'*40, '样本'])
        app.action('settings', dict(patch=dict(join=20)))
        app = self.restart()
        self.assertEqual(app.settings['voiceLines'], expected)
        app.action('settings', dict(patch=dict(voiceLines=[])))
        self.assertEqual(voice_lines.seed(self.home), [])

    def test_mixed_save_rolls_back_if_seed_write_fails(self):
        request = dict(patch=dict(voiceLines=['新样本'], followSeconds=180))
        with patch.object(studio.emoji_library, '_write', side_effect=OSError):
            self.post('settings', request, status=500)
        self.assertFalse(self.app.config.exists())
        self.save(voiceLines=['旧样本'], followSeconds=90)
        previous = self.app.config.read_bytes()
        with patch.object(studio.emoji_library, '_write', side_effect=OSError):
            self.post('settings', request, status=500)
        self.assertEqual(self.app.config.read_bytes(), previous)
        self.assertEqual(voice_lines.seed(self.home), ['旧样本'])
        self.assertEqual(self.app.settings['followSeconds'], 90)

    def test_mixed_save_refuses_replaced_paths(self):
        target = self.home/'untouched'
        target.write_bytes(b'original')
        request = dict(patch=dict(voiceLines=['样本'], join=50))
        for path in (self.app.config, self.home/'voice-lines.json'):
            path.symlink_to(target)
            self.post('settings', request, status=400)
            self.assertTrue(path.is_symlink())
            self.assertEqual(target.read_bytes(), b'original')
            path.unlink()

    def test_single_controls_keep_version_and_siblings(self):
        self.app.plan = {'configured':True}
        with patch.object(studio.liveconfig, 'exists_unchanged', return_value=True):
            for key in ('threads','tone','oldvoice'):
                state = self.post('state')
                self.assertTrue(state['controlDefaults'][key])
                before = dict(self.app.controls)
                data = dict(version=state['controlVersion'], controls={key:False})
                result = self.post('controls', data)
                self.assertEqual(controls.load(self.home), {**before, key:False})
                self.assertEqual(result['version'], self.post('state')['controlVersion'])
                self.post('controls', data, status=409)
                self.post('controls', dict(version=result['version'], controls={key:1}), status=400)
            # A valid partial route now reaches the same credential check as the full form.
            self.post('controls', dict(version=result['version'], controls={'route':'invalid'}), status=400)
            for change in ({'route':'api'}, dict(controls.visible(self.app.controls), route='api')):
                refused = self.post('controls', dict(version=result['version'], controls=change), status=409)
                self.assertEqual(refused['error'], '请先填写所选 API 的密钥。')
                self.assertEqual(controls.version(controls.load(self.home)), result['version'])
            self.post('controls', dict(version=result['version'], controls={'route':'subscription'}))
            self.assertEqual(controls.load(self.home)['route'], 'subscription')

    def test_share_scheduler_limit_not_fixed_at_three(self):
        app = self.app
        app.settings.update(share=True, sources=[{'url':'https://example.org/feed'}],
                            schedule=[['00:00','chat']])
        worker = app.live
        worker._idle[ROOM] = (app.transport, 1, 0, 'last', time.monotonic()-700)
        db = self.enterContext(closing(sqlite3.connect(app.path)))
        with db:
            db.execute("INSERT INTO lines(room,mid,ts,side,kind) VALUES(?,'last',?,'human','listen')",
                       (ROOM,NOW-700))
            db.execute("INSERT INTO live_turns(room,mid,ts,status) VALUES(?,'last',?,'silent')", (ROOM,NOW-700))
            db.executemany("INSERT INTO live_turns(room,mid,ts,status) VALUES('other',?,?,'sent')",
                           [('share:'+str(i),NOW-800-i) for i in range(3)])
        item = dict(title='测试', url='https://example.org/article', source='example.org')
        with patch.object(live,'_now',return_value=NOW), patch.object(live.events,'suggest',return_value=item):
            for limit in (0, 1, 3, 4):
                app.settings['shareDaily'] = limit
                self.assertEqual(worker._share_job(db) is not None, limit>3)
            db.execute("DELETE FROM live_turns WHERE mid LIKE 'share:%'")
            app.settings['shareDaily'] = 0
            self.assertIsNone(worker._share_job(db))
            bot = engine.Engine(db, engine.Config(app.bot, frozenset({ROOM}), public_daily=0), Mock())
            self.assertEqual(bot.propose(ROOM,NOW)['status'], 'silent')
            bot.model.generate.assert_not_called()

    def test_failures_same_second_and_filter_before_limit(self):
        now = int(time.time())
        rows = [('other',now-60,'sent'), ('previous',now-1,'sent')]
        rows.extend((str(i),now,'failed') for i in range(9))
        rows.extend([('ok',now,'sent'), ('unconfirmed',now,'unknown')])
        with closing(sqlite3.connect(self.app.path)) as db, db:
            db.executemany('INSERT INTO live_turns(room,mid,ts,status) VALUES(?,?,?,?)',
                           [(ROOM,*row) for row in rows])
        state = self.post('state')
        self.assertEqual((state['current']['failed'], state['current']['unknown']), (0,1))
        self.assertEqual([x['mid'] for x in state['recent']], ['unconfirmed','ok','previous','other'])

    def test_failures_window_room_success_and_legacy_seen(self):
        app = self.app
        app.live.stop()
        app.rooms.append('102')
        app.live = live.Live(app, app.bot, app.rooms, app.path, app.transport)
        app.settings['timezone'] = 'UTC'
        now = NOW//86400*86400+30
        rows = [(ROOM,'old',now-86401,'failed'), (ROOM,'prior',now-50,'unknown'),
                (ROOM,'ok',now-40,'sent'), (ROOM,'new',now-35,'failed'),
                ('102','other',now-400,'unknown'), ('102','expired',now-86400,'failed')]
        with closing(sqlite3.connect(app.path)) as db, db:
            db.executemany('INSERT INTO live_turns(room,mid,ts,status) VALUES(?,?,?,?)', rows)
        with patch.object(time,'time',return_value=now):
            state = self.post('state')
            counts = {r['room']:(r['failed'],r['unknown']) for r in state['rooms']}
            self.assertEqual(counts, {ROOM:(1,0), '102':(0,1)})
            self.assertEqual((state['current']['failed'],state['current']['unknown']), (1,0))
            self.assertEqual([r['mid'] for r in state['recent']], ['new','ok','other'])
            self.assertEqual(len(state['current']['deliveries']), 4)
            state = self.post('failures-seen')
            self.assertEqual(state['current']['failed'], 0)
            self.assertEqual([r['mid'] for r in state['recent']], ['ok','other'])
            # The home page makes a card out of every failed row it gets here.
            self.assertEqual([(r['mid'],r['status']) for r in state['current']['deliveries']], [('ok','sent')])


class PromptAndLimits(unittest.TestCase):
    def fixture(self, cls):
        f = cls()
        self.addCleanup(f.doCleanups)
        f.setUp()
        return f

    def test_private_verified_only_and_per_person_limit(self):
        f = self.fixture(dm.TestInbox)
        f.studio.settings = studio.validate_settings(studio.DEFAULTS,
            dict(relationship=CUSTOM, privatePerPersonDaily=1))
        for uid in (dm.OWNER, dm.A):
            f.feed(uid,'1','我是小满')
            self.assertEqual(CUSTOM in f.calls[-1][0], uid==dm.OWNER)
            self.assertNotIn(voice.RELATIONSHIP, f.calls[-1][0])
            f.feed(uid,'2')
        self.assertEqual(len(f.calls), 2)
        self.assertEqual(f.inbox.summary()['limit'], 1)
        f.studio.settings['privateDailyLimit'] = False
        f.feed(dm.A,'3')
        self.assertEqual(len(f.calls), 3)

    def test_tighter_moderation_limits_and_policy(self):
        f = self.fixture(mod.TestModerator)
        f.app.settings = studio.validate_settings(studio.DEFAULTS, dict(
            moderation=dict(muteMaxMinutes=1, perPersonDaily=1, perHour=2)))
        self.assertEqual(f.m.status(mod.ROOM)['limits'], dict(seconds=60,per_user=1,global_hour=2))
        self.assertTrue(f.request())
        f.flush()
        self.assertEqual(f.writes, [(mod.ROOM,mod.USER,60)])
        f.now += 61
        self.assertFalse(f.request('2',age=31))
        for mid, user in [('3',mod.USER),('4','15001'),('5','15002')]:
            self.assertTrue(f.request(mid, user=user, room=mod.OTHER))
            f.flush()
        self.assertEqual(f.writes[1:], [(mod.OTHER,'15001',60)])
        policy = json.loads(f.policy.read_text())
        policy['limits'] = dict(seconds=45,per_user=1,global_hour=1)
        f.policy.write_text(json.dumps(policy))
        f.app.settings = studio.DEFAULTS
        reloaded = moderation.Moderator(f.app)
        self.assertEqual(reloaded._limits, policy['limits'])
        self.assertEqual(reloaded.status(mod.ROOM)['limits'], dict(seconds=45,per_user=2,global_hour=5))
        f.app.settings = studio.validate_settings(studio.DEFAULTS, dict(moderation=dict(perPersonDaily=1, perHour=1)))
        self.assertEqual(reloaded.status(mod.ROOM)['limits'], policy['limits'])
        f.app.settings = studio.validate_settings(studio.DEFAULTS, dict(moderation=dict(perPersonDaily=20, perHour=60)))
        self.assertEqual(reloaded.status(mod.ROOM)['limits'], dict(seconds=45,per_user=20,global_hour=60))


if __name__ == '__main__':
    unittest.main()
