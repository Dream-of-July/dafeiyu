"""Owner background and schedule controls, using only temporary data and stub I/O."""
from contextlib import closing
from datetime import datetime
from email.message import Message
from io import BytesIO
from pathlib import Path
import json
import sqlite3
import tempfile
import threading
import time
import unittest
from types import SimpleNamespace as NS
from unittest.mock import Mock, patch
from zoneinfo import ZoneInfo

from private_permissions import assert_private_file
from luo import biography, emoji_library, evolution, fatigue, live, media_repair, rhythm, studio
from luo.engine import Config, Engine


ROOM = '101'
BOT = '202'


def epoch(day, clock, zone='UTC'):
    return int(datetime.fromisoformat(day+'T'+clock).replace(tzinfo=ZoneInfo(zone)).timestamp())


class ManualControls(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        app = self.app = studio.Studio(self.home)
        self.addCleanup(app.shutdown)
        app.rooms, app.bot = [ROOM], BOT
        app.path = self.home/f'chat-{BOT}.sqlite'
        app.directory = NS(base=self.home, group=lambda *_: {}, avatar=lambda *_: '', enrich=lambda *_: None, recovered={})
        app.moderator = NS(status=lambda _: {}, revoke=lambda: None)
        app.live_allowed = lambda _: True
        app.share_allowed = lambda _: True
        app.transport = NS(connected=True, generation=1, thumbnail_message=Mock(return_value={}))
        app.live = live.Live(app, BOT, [ROOM], app.path, app.transport)
        with closing(sqlite3.connect(app.path)) as db, db:
            biography.init(db)
            evolution.init(db)

    def post(self, route, data=None, status=200):
        # Use the real POST dispatch and status mapping with an in-memory request.
        app = self.app
        request = studio.Handler.__new__(studio.Handler)
        request.path = '/api/'+route
        request.server = NS(studio=app, server_port=18765)
        request.connection = Mock()
        body = json.dumps({'room': ROOM, **(data or {})}).encode()
        request.rfile = BytesIO(body)
        request.headers = Message()
        request.headers['Host'] = '127.0.0.1:18765'
        request.headers['Origin'] = 'http://127.0.0.1:18765'
        request.headers['X-ALuo'] = app.csrf
        request.headers['Content-Type'] = 'application/json'
        request.headers['Content-Length'] = str(len(body))
        request.send = Mock()
        request.do_POST()
        request.send.assert_called_once()
        sent = request.send.call_args
        self.assertEqual(sent.kwargs.get('code', 200), status, route)
        return sent.args[0]

    def restart(self):
        self.app.shutdown()
        self.app = studio.Studio(self.home)
        self.addCleanup(self.app.shutdown)
        return self.app

    def test_stop_running_replay_and_run_again(self):
        app = self.app
        entered, acknowledge, idle = threading.Event(), threading.Event(), threading.Event()
        original_wait = app._bio_wake.wait
        halted = []

        def wait(seconds):
            idle.set()
            return original_wait(seconds)

        def replay(*args):
            entered.set()
            if not acknowledge.wait(3):
                return {'state': 'unavailable'}
            # Completion can race the stop request after the last replay checkpoint.
            halted.append(args[-1]())
            return {'state': 'complete'}

        with patch.object(app._bio_wake, 'wait', side_effect=wait), patch.object(biography, 'replay', side_effect=replay) as work:
            worker = threading.Thread(target=app._background, daemon=True)
            app.threads.append(worker)
            worker.start()
            try:
                self.assertTrue(entered.wait(2))
                self.post('bio-run', status=409)
                stopped = self.post('bio-stop')['current']['backgroundStats']
                self.assertEqual(stopped['state'], 'stopped')
                self.assertFalse(stopped['canRun'])
                self.post('bio-run', status=409)
                self.post('bio-stop', status=409)
                acknowledge.set()
                self.assertTrue(idle.wait(2))
                self.assertEqual(app.bio_state['state'], 'stopped')
                self.assertEqual(halted, [True])

                for expected_runs in (2, 3):
                    idle.clear()
                    self.post('bio-run')
                    self.assertTrue(idle.wait(2))
                    self.assertEqual(app.bio_state['state'], 'complete')
                    self.assertEqual(work.call_count, expected_runs)
                self.assertEqual(halted, [True, False, False])
                self.post('bio-stop', status=409)
            finally:
                acknowledge.set()
                app.shutdown()
                worker.join(2)
            self.assertFalse(worker.is_alive())

    def test_stopped_replay_persists_and_worker_skips_it(self):
        self.post('bio-stop')
        app = self.restart()
        self.assertEqual(app.bio_state['state'], 'stopped')
        assert_private_file(self, self.home/'manual-controls.json')
        with (
            patch.object(app._bio_wake, 'wait', side_effect=lambda _: app.halt.set()),
            patch.object(biography, 'replay') as work,
        ):
            app._background()
        work.assert_not_called()

    def test_paused_workers_skip_media_and_sticker_work(self):
        app = self.app
        self.assertTrue(self.post('media-pause', {'paused': True})['mediaPaused'])
        album = Mock(spec=emoji_library.Library)
        app.album = album
        with (
            patch.object(app.halt, 'wait', side_effect=[False, True]),
            patch.object(media_repair, 'pending') as pending,
        ):
            media_repair.worker(app)
        pending.assert_not_called()
        app.transport.thumbnail_message.assert_not_called()
        with (
            patch.object(app.halt, 'wait', side_effect=[False, True]),
            patch.object(emoji_library, 'recognize_batch') as recognize,
        ):
            app._reviews()
        recognize.assert_not_called()
        album.trim.assert_not_called()
        album.fill_looks.assert_not_called()

        # The chat engine keeps the same album and chat remains enabled.
        with closing(sqlite3.connect(app.path)) as db:
            app.directory.relations = None
            app.transport.resolve_image = Mock()
            engine = app.engine(ROOM, db)
            self.assertIs(engine.album, album)
        self.assertFalse(app.paused)
        app.album = None
        self.assertTrue(self.restart().state('')['mediaPaused'])

    def test_resume_workers_and_pause_before_next_media_item(self):
        app = self.app
        self.post('media-pause', {'paused': True})
        self.assertFalse(self.post('media-pause', {'paused': False})['mediaPaused'])
        item = (ROOM, '303', '404', 0, 1)
        def pause_after_item(*_):
            self.post('media-pause', {'paused': True})

        with (
            patch.object(app.halt, 'wait', side_effect=[False, False, True]),
            patch.object(media_repair, 'pending', return_value=[item]) as pending,
            patch.object(media_repair, 'recover', side_effect=pause_after_item),
        ):
            media_repair.worker(app)
        pending.assert_called_once()
        app.transport.thumbnail_message.assert_called_once_with(ROOM, item[1])

        self.post('media-pause', {'paused': False})
        app.album = Mock(spec=emoji_library.Library)
        app.live.last_received = 0
        with (
            patch.object(app.halt, 'wait', side_effect=[False, True]),
            patch.object(emoji_library, 'recognize_batch') as recognize,
        ):
            app._reviews()
        recognize.assert_called_once_with(app, studio.Pool)
        app.album.trim.assert_called_once_with()
        app.album.fill_looks.assert_called_once()

    def test_fatigue_switch_in_polled_state(self):
        first = self.post('state')
        self.assertEqual(first['fatigue'],dict(on=True,value=0,resting=False,until=0))
        with patch.object(studio.liveconfig,'exists_unchanged',return_value=True):
            self.post('controls',dict(controls=dict(fatigue=False),version=first['controlVersion']))
        state = self.post('state')
        self.assertFalse(state['controls']['fatigue'])
        self.assertEqual(state['fatigue'],dict(on=False,value=0,resting=False,until=0))
        self.assertFalse(self.restart().state('')['fatigue']['on'])

    def test_beta_switch_invalidates_inflight_and_persists(self):
        from luo import outside
        app = self.app
        app.official.managed = True
        entered, resume = threading.Event(), threading.Event()
        results = []
        handler = studio.Handler.__new__(studio.Handler)
        handler.server = NS(studio=app)

        def check_update():
            return handler._action('update-check', {})

        def update(op, beta):
            if beta:
                entered.set()
                resume.wait(5)
            return dict(newer=beta, beta=beta, version='2.0.0' if beta else '1.5.0')

        def switch(value):
            state = self.post('state')
            with patch.object(studio.liveconfig, 'exists_unchanged', return_value=True):
                self.post('controls', dict(controls=dict(beta=value), version=state['controlVersion']))

        with patch.object(outside, 'call', side_effect=update) as call:
            self.assertFalse(self.post('state')['controls']['beta'])
            self.assertFalse(app.official.check()['available'])
            switch(True)
            worker = threading.Thread(target=lambda: results.append(check_update()))
            worker.start()
            try:
                self.assertTrue(entered.wait(2))
                switch(False)
                switch(True)
            finally:
                resume.set()
                worker.join(5)
            self.assertTrue(results[0]['available'])
            self.assertTrue(check_update()['available'])
            self.assertEqual(call.call_count, 3)
            self.assertTrue(check_update()['available'])
            self.assertEqual(call.call_count, 3)
            switch(False)
            self.assertFalse(check_update()['available'])
            self.assertEqual(call.call_count, 4)
        self.assertFalse(self.restart().state('')['controls']['beta'])

    def test_online_override_durations_expiry_and_live_away(self):
        app = self.app
        zone = 'Asia/Tokyo'
        day = [['00:00','sleep'], ['08:30','free'], ['20:00','focus']]
        now = epoch('2026-12-19', '02:00', zone)
        with patch.object(time, 'time', return_value=now):
            self.post('settings', {'patch': {'schedule': day, 'timezone': zone, 'share': True}})
            turn = live._Turn({'group_id': ROOM, 'message_id': '303'}, False, now, time.monotonic(),
                              app.live._epoch[ROOM], app.transport, 1, share={'test': True})
            self.assertEqual(app.live._blocked(turn), 'away')
            for hours, expected in ((1, now+3600), (3, now+10800), ('next', epoch('2026-12-19', '08:30', zone))):
                state = self.post('online-override', {'hours': hours})
                self.assertEqual(state['onlineOverride']['until'], expected)
                self.assertEqual(state['schedulePhase'], 'chat')
                self.assertEqual(app.live._blocked(turn), '')
            self.post('online-override', {'hours': 0})
            self.assertEqual(app.live._blocked(turn), 'away')
            self.post('online-override', {'hours': 1})
        with patch.object(time, 'time', return_value=now+3600):
            turn.received = now+3600
            state = self.post('state')
            self.assertEqual(state['onlineOverride']['until'], 0)
            self.assertEqual(state['schedulePhase'], 'sleep')
            self.assertEqual(app.live._blocked(turn), 'away')
            self.assertEqual(app.online_until, now+3600)
            self.assertEqual(self.restart().online_until, now+3600)

    def test_fatigue_reset_ends_the_rest(self):
        now = epoch('2026-12-19', '12:00', 'Asia/Shanghai')
        with patch.object(time, 'time', return_value=now):
            meter = fatigue.meter(self.app)
            meter.at, meter.points = now, fatigue.TOP
            self.assertTrue(self.post('state')['fatigue']['resting'])
            state = self.post('fatigue-reset')
            self.assertEqual(state['fatigue'], dict(on=True, value=0, resting=False, until=0))
            self.assertFalse(meter.blocked(now))
        self.post('fatigue-reset', {'value': 50}, status=400)

    def test_boundary_wraps_midnight_and_handles_daylight_saving(self):
        zone = 'Europe/London'
        day = [['01:30','chat'], ['08:30','sleep']]
        self.assertEqual(rhythm.next_boundary(day, epoch('2026-03-28', '22:00', zone), zone),
                         epoch('2026-03-29', '02:00', zone))
        before_second = datetime(2026,10,25,1,15,tzinfo=ZoneInfo(zone),fold=1)
        second_boundary = before_second.replace(minute=30)
        self.assertEqual(rhythm.next_boundary(day, int(before_second.timestamp()), zone),
                         int(second_boundary.timestamp()))
        self.assertEqual(rhythm.next_boundary(day, epoch('2026-12-19', '08:30', zone), zone),
                         epoch('2026-12-20', '01:30', zone))

    def test_engine_uses_override_for_share_and_reverts_at_expiry(self):
        now = epoch('2026-12-19', '02:00')
        with closing(sqlite3.connect(':memory:')) as db:
            engine = Engine(db, Config(BOT, frozenset({ROOM}), timezone='UTC'), model=Mock())
            rhythm.set_schedule(db, [['00:00','sleep']])
            self.assertEqual(engine.propose(ROOM, now)['reason'], 'away')
            engine.online_until = now+3600
            self.assertEqual(engine.propose(ROOM, now)['reason'], 'give_space')
            self.assertEqual(engine.propose(ROOM, now+3600)['reason'], 'away')

    def test_bad_input_and_unavailable_controls(self):
        for hours in (None, -1, 2, True, 1.0, '1', 'later', []):
            with self.subTest(hours=hours):
                self.post('online-override', {'hours': hours}, status=400)
        for paused in (None, 0, 1, 'false'):
            with self.subTest(paused=paused):
                self.post('media-pause', {'paused': paused}, status=400)
        self.post('bio-run', {'extra': True}, status=400)
        self.post('bio-stop', {'extra': True}, status=400)
        self.app.controls['background'] = False
        self.post('bio-run', status=409)
        self.restart()
        self.post('bio-run', status=409)
        self.post('media-pause', {'paused': True}, status=409)
