"""Slow cross-border image downloads: longer timeouts, backoff retries, logged reasons."""
import gc
import io
import time
import unittest
import weakref
from types import SimpleNamespace as Obj
from unittest.mock import patch

from luo import onebot, qq_media
from test_private_media import CDN, PIXELS


class ImageRetry(unittest.TestCase):
    def setUp(self):
        self.net = self.enterContext(patch.object(qq_media.http.client, 'HTTPSConnection'))
        self.sleep = self.enterContext(patch.object(qq_media.time, 'sleep'))
        self.enterContext(patch.dict(qq_media._MISSES, clear=True))
        self.ref = qq_media.private_reference(dict(url=CDN))

    def good(self):
        return Obj(status=200, length=len(PIXELS), getheader=lambda *a: 'identity',
                   read1=io.BytesIO(PIXELS).read)

    def test_timeouts_are_long_enough(self):
        self.assertGreaterEqual(qq_media.ATTEMPT_TIMEOUT, 30)
        self.assertGreaterEqual(onebot.IMAGE_TIMEOUT, 30)
        self.assertGreaterEqual(qq_media.RETRIES, 2)
        self.assertGreater(onebot.IMAGE_BUDGET, qq_media.ATTEMPT_TIMEOUT)

    def test_slow_network_recovers_with_backoff_and_logs(self):
        self.net.return_value.getresponse.side_effect = [TimeoutError('slow'), TimeoutError('slow'), self.good()]
        with self.assertLogs('luo.qq_media', 'WARNING') as logs:
            self.assertEqual(qq_media.load(self.ref), PIXELS)
        self.assertEqual(self.net.call_count, 3)
        self.assertEqual([c.args[0] for c in self.sleep.call_args_list], list(qq_media.BACKOFF[:2]))
        text = '\n'.join(logs.output)
        self.assertIn('reference_timeout', text)
        self.assertIn('ok after 2 retries', text)
        self.assertNotIn('offpic_new', text)

    def quiet_server(self, stalls):
        """A server that goes quiet, on a clock of its own: a wait lasts as long as the socket's timeout."""
        clock = [1000.0]
        self.enterContext(patch.object(qq_media.time, 'monotonic', lambda: clock[0]))
        self.sleep.side_effect = lambda s: clock.__setitem__(0, clock[0] + s)
        good, tries = self.good, []

        class Connection:
            def __init__(self, host, timeout):
                self.timeout, self.sock = timeout, None
                self.stall = stalls[len(tries)] if len(tries) < len(stalls) else ''
                tries.append(self)

            def wait(self, seconds):
                clock[0] += seconds
                raise TimeoutError('quiet')

            def connect(self):
                if self.stall == 'connect':
                    self.wait(self.timeout)
                self.sock = Obj(settimeout=lambda seconds: setattr(self, 'timeout', seconds))

            def request(self, *a, **kw):
                if self.sock is None:
                    self.connect()

            def getresponse(self):
                if self.stall == 'answer':
                    self.wait(self.timeout)
                return good()

            def close(self):
                pass

        self.net.side_effect = Connection
        return clock, tries

    def test_a_server_that_goes_quiet_leaves_time_for_another_try(self):
        # A group turn has about 20 seconds for its pictures.
        for stalls in (['connect'], ['connect', 'connect'], ['answer']):
            with self.subTest(stalls):
                clock, tries = self.quiet_server(stalls)
                with self.assertLogs('luo.qq_media', 'WARNING'):
                    self.assertEqual(qq_media.load(self.ref, until=clock[0] + 20), PIXELS)
                self.assertEqual(len(tries), 1 + len(stalls))
                self.assertLess(clock[0], 1020)

    def test_a_really_slow_link_is_given_longer_each_time(self):
        clock, tries = self.quiet_server(['connect'] * 3)
        with self.assertLogs('luo.qq_media', 'WARNING'):
            self.assertEqual(qq_media.load(self.ref, until=clock[0] + 60), PIXELS)
        waits = [t.timeout for t in tries[:3]]
        self.assertEqual(waits, sorted(waits))
        self.assertGreater(waits[2], waits[0])

    def addresses(self):
        dialed, refused, errors = [], set(), []

        class Refused(ConnectionRefusedError):
            pass

        def connect(address, *a):
            dialed.append(address[0])
            if address[0] in refused:
                error = Refused()
                errors.append(weakref.ref(error))
                try:
                    raise error
                finally:
                    del error
            return address[0]

        rows = [(0, 0, 0, '', (ip, 443)) for ip in ('192.0.2.1', '192.0.2.1', '192.0.2.2', '192.0.2.3')]
        self.enterContext(patch.object(qq_media.socket, 'getaddrinfo', lambda *a, **kw: rows))
        self.enterContext(patch.object(qq_media.socket, 'create_connection', connect))
        return dialed, refused, errors

    def test_a_download_that_stalls_is_tried_at_another_address(self):
        dialed, _, _ = self.addresses()
        good = self.good

        class Connection:
            sock = Obj(settimeout=lambda seconds: None)

            def __init__(self, host, timeout):
                self.address, self.timeout = (host, 443), timeout

            def connect(self):  # As http.client does.
                self._create_connection(self.address, self.timeout, None)
                if len(dialed) < 3:
                    raise TimeoutError('quiet')

            def request(self, *a, **kw):
                pass

            def getresponse(self):
                return good()

            def close(self):
                pass

        self.net.side_effect = Connection
        with patch.object(qq_media.native, 'network_broker', lambda: None, create=True), \
                self.assertLogs('luo.qq_media', 'WARNING'):
            self.assertEqual(qq_media.load(self.ref), PIXELS)
        self.assertEqual(dialed, ['192.0.2.1', '192.0.2.2', '192.0.2.3'])

    def test_a_refused_address_leaves_nothing_behind(self):
        _, refused, errors = self.addresses()
        refused.add('192.0.2.1')
        self.addCleanup(gc.enable)
        gc.disable()
        self.assertEqual(qq_media._dialer(set())(('host', 443), 4), '192.0.2.2')
        self.assertEqual([error() for error in errors], [None])  # Its traceback would keep the picture in memory.

    def test_another_try_goes_to_another_address(self):
        dialed, refused, _ = self.addresses()
        tried = set()
        for wanted in ('192.0.2.1', '192.0.2.2', '192.0.2.3', '192.0.2.1'):  # The first again when none is left.
            self.assertEqual(qq_media._dialer(tried)(('host', 443), 4), wanted)
        dialed.clear()
        refused.add('192.0.2.1')
        self.assertEqual(qq_media._dialer(set())(('host', 443), 4), '192.0.2.2')
        self.assertEqual(dialed, ['192.0.2.1', '192.0.2.2'])
        refused.update(('192.0.2.2', '192.0.2.3'))
        with self.assertRaises(ConnectionRefusedError):
            qq_media._dialer(set())(('host', 443), 4)

    def test_a_slow_download_keeps_its_long_wait(self):
        clock, tries = self.quiet_server([])
        self.assertEqual(qq_media.load(self.ref), PIXELS)
        self.assertEqual(tries[0].timeout, qq_media.ATTEMPT_TIMEOUT)

    def cut(self):
        reply = self.good()
        reply.read1 = io.BytesIO(PIXELS[:-20]).read
        return reply

    def test_a_download_cut_half_way_is_fetched_again(self):
        self.net.return_value.getresponse.side_effect = [self.cut(), self.good()]
        with self.assertLogs('luo.qq_media', 'WARNING'):
            self.assertEqual(qq_media.load(self.ref), PIXELS)
        self.assertEqual(self.net.call_count, 2)
        self.net.return_value.getresponse.side_effect = lambda: self.cut()
        with self.assertLogs('luo.qq_media', 'WARNING'):
            self.assertEqual(qq_media.load(self.ref, room='12348'), b'')
        self.assertEqual(qq_media.misses('12348'), {'reference_http': 1})

    def test_all_retries_fail_reports_reason(self):
        self.net.return_value.getresponse.side_effect = OSError('down')
        with self.assertLogs('luo.qq_media', 'WARNING') as logs:
            self.assertEqual(qq_media._download(self.ref, time.monotonic() + 100), (b'', 'reference_http'))
        self.assertEqual(self.net.call_count, 1 + qq_media.RETRIES)
        self.assertIn('gave up: reference_http', '\n'.join(logs.output))

    def test_short_budget_skips_retry(self):
        self.net.return_value.getresponse.side_effect = TimeoutError('slow')
        with self.assertLogs('luo.qq_media', 'WARNING') as logs:
            self.assertEqual(qq_media.load(self.ref, until=time.monotonic() + 2.5), b'')
        self.assertEqual(self.net.call_count, 1)
        self.sleep.assert_not_called()
        self.assertIn('retry skipped', '\n'.join(logs.output))

    def test_room_miss_is_counted_and_logged(self):
        with self.assertLogs('luo.qq_media', 'WARNING') as logs:
            qq_media.miss('12348', 'reference_timeout')
        self.assertEqual(qq_media.misses('12348'), {'reference_timeout': 1})
        self.assertIn('reference_timeout', '\n'.join(logs.output))


if __name__ == '__main__':
    unittest.main()
