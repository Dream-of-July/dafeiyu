"""Slow cross-border image downloads: longer timeouts, backoff retries, logged reasons."""
import io
import time
import unittest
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
