"""Live releases use ordinary health, never the intentionally disconnected readiness probe."""
import json
import unittest
from unittest.mock import patch

import test_windows_service as service
import test_windows_updates as updates
from windows import lifecycle, supervisor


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
