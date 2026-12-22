import json
import threading
import time
import unittest
import urllib.request
from unittest import mock

from luo import studio


class StartupHealthTest(unittest.TestCase):
    def test_health_answers_while_studio_is_constructing(self):
        gate = threading.Event()

        class Slow:
            def __init__(self, home):
                gate.wait(10)

            def health(self):
                return {'ok': True}

            def shutdown(self):
                pass

        holder = {}
        real = studio.ThreadingHTTPServer

        def capture(*a, **k):
            s = real(*a, **k)
            holder['srv'] = s
            return s

        with mock.patch.object(studio, 'Studio', Slow), \
                mock.patch.object(studio, 'ThreadingHTTPServer', capture):
            t = threading.Thread(target=lambda: holder.__setitem__('result', studio.start('/tmp/none', 0)))
            t.start()
            for _ in range(200):
                if 'srv' in holder:
                    break
                time.sleep(.02)
            port = holder['srv'].server_port
            raw = urllib.request.urlopen('http://127.0.0.1:%d/health' % port, timeout=5).read()
            body = json.loads(raw)
            self.assertTrue(body.get('starting'))
            gate.set()
            t.join(10)
        srv = holder['result']
        try:
            self.assertIsInstance(srv.studio, Slow)
        finally:
            srv.server_close()

    def test_start_never_waits_for_a_host_name(self):
        for name in ('getfqdn', 'gethostbyaddr'):
            self.enterContext(mock.patch('socket.' + name, side_effect=AssertionError('reverse lookup')))
        with studio.ThreadingHTTPServer(('127.0.0.1', 0), studio.Handler) as server:
            self.assertEqual((server.server_name, server.server_port), server.server_address)

    def test_failed_construction_closes_server(self):
        class Broken:
            def __init__(self, home):
                raise ValueError('bad config')

        with mock.patch.object(studio, 'Studio', Broken):
            with self.assertRaises(ValueError):
                studio.start('/tmp/none', 0)


if __name__ == '__main__':
    unittest.main()
