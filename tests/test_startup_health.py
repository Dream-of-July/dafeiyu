import json
import socket
import threading
import time
from pathlib import Path
import unittest
import urllib.request
from unittest import mock

from luo import studio


class StartupHealthTest(unittest.TestCase):
    def test_health_answers_while_studio_is_constructing(self):
        from pair_transport import use_pairs
        use_pairs(self)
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

    def test_a_connection_that_never_speaks_is_closed(self):
        from pair_transport import use_pairs
        use_pairs(self)
        self.assertEqual(studio.Handler.timeout, 12)
        server = studio.ThreadingHTTPServer(('127.0.0.1', 0), studio.Handler)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        threading.Thread(target=server.serve_forever, args=(.02,), daemon=True).start()
        with mock.patch.object(studio.Handler, 'timeout', .2):
            for said in (b'', b'GET / HTTP/1.1\r\nHost: '):
                with socket.create_connection(server.server_address, timeout=3) as quiet:
                    if said:
                        quiet.sendall(said)
                    self.assertEqual(quiet.recv(1), b'')

    @unittest.skipUnless((Path(__file__).resolve().parents[1]/'mac/links.py').is_file(), 'mac/ is not shipped')
    def test_a_tunnel_that_is_late_once_does_not_stop_the_start(self):
        import test_chats
        home = test_chats.Home('setUp')
        self.addCleanup(home.doCleanups)
        home.setUp()
        home.close()
        asked = []

        def ensure(live):
            asked.append(live)
            raise OSError('not ready')
        link = mock.Mock(key=None, model=None, ensure=ensure)
        work, init = [], threading.Thread.__init__

        def note(thread, *args, target=None, **kw):
            work.append(target)
            init(thread, *args, target=target, **kw)
        with (mock.patch('luo.macos_link.for_binding', return_value=link),
              mock.patch('luo.outside.enabled', return_value=True),
              mock.patch.object(threading.Thread, '__init__', note)):
            app = home.open()
            home.close()
        self.assertTrue(asked)
        # QQ is only listened to once a tunnel was built, which includes the check of the old sender.
        self.assertIn(app._listen, work)
        self.assertNotIn(app.transport.run, work)

    def test_start_never_waits_for_a_host_name(self):
        from pair_transport import use_pairs
        use_pairs(self)
        for name in ('getfqdn', 'gethostbyaddr'):
            self.enterContext(mock.patch('socket.' + name, side_effect=AssertionError('reverse lookup')))
        with studio.ThreadingHTTPServer(('127.0.0.1', 0), studio.Handler) as server:
            self.assertEqual((server.server_name, server.server_port), server.server_address)

    def test_failed_construction_closes_server(self):
        from pair_transport import use_pairs
        use_pairs(self)
        class Broken:
            def __init__(self, home):
                raise ValueError('bad config')

        with mock.patch.object(studio, 'Studio', Broken):
            with self.assertRaises(ValueError):
                studio.start('/tmp/none', 0)


if __name__ == '__main__':
    unittest.main()
