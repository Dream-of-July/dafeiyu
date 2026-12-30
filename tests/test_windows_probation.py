"""Live releases use ordinary health, never the intentionally disconnected readiness probe."""
import json
import unittest
from unittest.mock import Mock, patch

import test_windows_service as service
import test_windows_updates as updates
from windows import lifecycle, supervisor, updater


def health(online):
    return dict(app='ALuo', fenced=True, wiring='ready', connected=online)


class Baseline(unittest.TestCase):
    setUp = updates.Official.setUp
    chunks = updates.Official.chunks

    def test_unknown_keeps_old_release(self):
        for value in (None, {}, health(1), health(False) | dict(wiring='changed')):
            self.manager.attach(self.restart, health=lambda: value)
            self.manager.install('1.6.0')
            self.manager.job.join(5)
            self.assertEqual(self.manager.state()['phase'], 'failed')
            self.assertIn('QQ', self.manager.state()['reason'])
            self.assertEqual(self.app._state()['active']['version'], '1.5.0')
            self.restart.assert_not_called()

    def test_baseline_survives_restart(self):
        self.manager.attach(self.restart, health=lambda: health(True))
        self.manager.install('1.6.0')
        self.manager.job.join(5)
        self.restart.assert_called_once()
        reopened = type(self.app)(self.app.root)
        self.assertIs(reopened._baseline(reopened._state()), True)

    def test_normal_probe(self):
        with patch.object(supervisor, 'HTTPConnection') as connection:
            client = connection.return_value
            response = client.getresponse.return_value
            response.status = 200
            response.read.return_value = json.dumps(health(True)).encode()
            self.assertEqual(supervisor.health(1234), health(True))
            self.assertNotIn('X-ALuo-Probe', str(client.request.call_args))
            client.close.assert_called_once()


class Observation(unittest.TestCase):
    setUp = service.Versions.setUp
    release = staticmethod(service.Versions.release)
    start = service.Versions.start
    stop = service.Versions.stop
    versions = service.Versions.versions

    def official_trial(self):
        new, old = self.release('2.0.0'), self.release('1.0.0')
        self.app._activate(new, old, before=False)
        self.app.updates = updater.Manager(self.app)
        # The installation job has just selected its target.
        self.app.updates._save(phase='installing', version=new['version'])
        return new, old

    def test_done_on_first_valid_health_but_not_confirmed_until_ten_minutes(self):
        new, old = self.official_trial()
        observed = []

        def probe():
            if self.now in (1, 599):
                observed.append((self.app.updates.state()['phase'],
                                 self.app._on_trial(self.app._state())))
            return health(False)

        self.lives = [(605, 'stop')]
        with patch.object(service.Life, 'health', create=True, side_effect=probe):
            self.assertEqual(self.start()[0], 0)
        self.assertEqual(observed, [('done', True), ('done', True)])
        self.assertEqual(self.app._state(), dict(active=new, previous=old))
        self.assertFalse(self.app._on_trial(self.app._state()))

    def test_done_then_unhealthy_at_minute_five_reports_rollback_after_restart(self):
        new, old = self.official_trial()
        observed = []

        def probe():
            if self.now == 299:
                observed.append(self.app.updates.state()['phase'])
            return health(False) if self.now < 300 else None

        self.lives = [(605, 'stop')]
        with patch.object(service.Life, 'health', create=True, side_effect=probe):
            self.assertEqual(self.start()[0], 0)
        self.assertEqual(observed, ['done'])
        self.assertEqual(self.app._state(), dict(active=old, previous=new))
        result = self.app.updates.state()
        self.assertEqual(result['phase'], 'failed')
        self.assertEqual(result['reason'], '新版未能启动，已恢复原版本。')
        self.app.updates.rollback(new['version'])
        self.assertEqual(self.app.updates.state(), result)
        reopened = updater.Manager(type(self.app)(self.app.root))
        self.assertEqual(reopened.state()['reason'], result['reason'])
        self.assertEqual(reopened.state()['phase'], 'failed')

    def test_stop_and_restart_during_trial_cannot_keep_a_bad_release(self):
        new, old = self.official_trial()
        self.lives = [(300, 'stop')]
        with patch.object(service.Life, 'health', create=True, return_value=health(False)):
            self.assertEqual(self.start()[0], 0)
        self.assertEqual(self.app.updates.state()['phase'], 'done')
        self.assertTrue(self.app._on_trial(self.app._state()))
        self.app = type(self.app)(self.app.root)
        self.app.updates = updater.Manager(self.app)
        self.lives = [(605, 'stop')]
        with patch.object(service.Life, 'health', create=True, return_value=None):
            self.assertEqual(self.start()[0], 0)
        self.assertEqual(self.app._state(), dict(active=old, previous=new))
        self.assertEqual(self.app.updates.state()['phase'], 'failed')

    def test_worker_restart_keeps_trial_and_existing_rollback_control(self):
        new, old = self.official_trial()
        process = Mock()
        self.lives = [(300, 'restart'), (301, 'stop')]
        with patch.object(service.Life, 'health', create=True, return_value=health(False)):
            self.assertEqual(self.start()[0], 0)
        self.assertEqual(self.versions(), ['2.0.0', '2.0.0'])
        self.assertTrue(self.app._on_trial(self.app._state()))
        self.assertEqual(self.app.updates.state()['phase'], 'done')
        patches = supervisor.patch_manager(self.app, self.app.releases/'2.0.0', process, self.app.updates)
        self.addCleanup(patches.close)
        info = patches.command({'op': 'state'}, lambda: False)
        self.assertEqual(info['previous'], '1.0.0')
        self.assertEqual(info['marker']['to_release'], '2.0.0')
        self.assertEqual(info['marker']['probation_seconds'], 600)
        (self.app.root/'official.json').write_text(json.dumps(new))
        self.assertEqual(patches.command({'op': 'rollback'}, lambda: False),
                         dict(mode='probation', to='1.0.0'))
        process.ask_restart.assert_called_once()
        self.assertEqual(self.app._state(), dict(active=old, previous=new))
        self.assertEqual(self.app.updates.state()['phase'], 'failed')
        self.assertIsNone(patches.command({'op': 'state'}, lambda: False)['marker'])

    def test_old_worker_health_cannot_report_new_version_done(self):
        _, old = self.official_trial()
        process = service.Life(self, 2, 'restart')
        process.reference = old
        with patch.object(service.Life, 'health', create=True, return_value=health(False)) as probe:
            self.app._follow(process, lambda: False)
        probe.assert_not_called()
        self.assertEqual(self.app.updates.state()['phase'], 'installing')
        self.assertTrue(self.app._on_trial(self.app._state()))

    def watch(self, before, after, seconds):
        new, old = self.release('2.0.0'), self.release('1.0.0')
        self.app._activate(new, old, before=before)
        self.lives = [(seconds, 'stop')]
        with patch.object(service.Life, 'health', create=True, return_value=after):
            self.assertEqual(self.start()[0], 0)
        return self.app._state()['active']['version']

    def test_offline_healthy_kept(self):
        self.assertEqual(self.watch(False, health(False), 605), '2.0.0')
        self.assertFalse(self.app._on_trial(self.app._state()))

    def test_qq_never_restored(self):
        self.assertEqual(self.watch(True, health(False), 130), '1.0.0')

    def test_online_restored(self):
        self.assertEqual(self.watch(True, health(True), 605), '2.0.0')
        self.assertFalse(self.app._on_trial(self.app._state()))

    def test_health_silent_even_if_previously_offline(self):
        self.assertEqual(self.watch(False, None, 70), '1.0.0')

    def test_startup_timeout(self):
        self.broken['2.0.0'] = supervisor.SlowStart()
        self.assertEqual(self.watch(False, None, 2), '1.0.0')

    def test_repeated_crashes_during_extended_trial(self):
        self.app._activate(self.release('2.0.0'), self.release('1.0.0'), before=True)
        self.lives = [(45, 1), (45, 1)]
        with patch.object(service.Life, 'health', create=True, return_value=health(True)):
            self.start()
        self.assertEqual(self.versions(), ['2.0.0', '2.0.0', '1.0.0'])

    def test_missing_or_damaged_baseline_is_not_offline(self):
        for data in (None, b'[]', b'{', b'{"connected":false}'):
            self.app._activate(self.release('2.0.0'), self.release('1.0.0'), before=True)
            path = self.app.root/'probation.json'
            if data is None:
                path.unlink()
            else:
                path.write_bytes(data)
            with self.assertRaises(lifecycle.TrialFailed):
                self.app._baseline(self.app._state())

    def test_confirmation_retries_after_write_failure(self):
        original = lifecycle.atomic_write
        attempts = []
        def fail_once(path, data):
            if path == self.app.confirmed and not data.startswith(b'pending:'):
                attempts.append(data)
                if len(attempts) == 1:
                    raise PermissionError()
            return original(path, data)
        with patch.object(lifecycle, 'atomic_write', fail_once):
            self.assertEqual(self.watch(False, health(False), 605), '2.0.0')
        self.assertEqual(len(attempts), 2)
