import http.client
import json
import threading
import unittest
from http.server import HTTPServer
from types import SimpleNamespace

from luo import studio


class HealthWorkshopTools(unittest.TestCase):
    def setUp(self):
        self.app = studio.Studio.__new__(studio.Studio)
        self.app.wiring = 'ready'
        self.app.plan = None
        self.app.transport = SimpleNamespace(connected=True)
        self.app.wsstate = 'connected'
        self.app.paused = False
        self.app.rooms = ['one', 'two']
        self.app.modes = {'one': 'mute'}
        self.app.workshop = None
        from pair_transport import use_pairs
        use_pairs(self)
        self.server = HTTPServer(('127.0.0.1', 0), studio.Handler)
        self.server.studio = self.app
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.close_server)

    def close_server(self):
        self.server.shutdown()
        self.thread.join(timeout=5)
        self.server.server_close()

    def get_health(self):
        conn = http.client.HTTPConnection('127.0.0.1', self.server.server_port, timeout=5)
        try:
            conn.request('GET', '/health')
            response = conn.getresponse()
            self.assertEqual(response.status, 200)
            return json.loads(response.read())
        finally:
            conn.close()

    def assert_health(self, count):
        expected = self.app.health()
        expected['workshop_tools'] = count
        actual = self.get_health()
        self.assertEqual(actual, expected)
        self.assertIs(type(actual['workshop_tools']), int)

    def test_counts_only_active_tools_and_refreshes(self):
        items = [{'name': 'published', 'active': True},
                 {'name': 'draft', 'active': False},
                 {'name': 'damaged', 'active': False}]
        self.app.workshop = SimpleNamespace(list_tools=lambda: items)
        self.assert_health(1)
        items.append({'name': 'another', 'active': True})
        self.assert_health(2)
        items.clear()
        self.assert_health(0)

    def test_missing_workshop_and_read_error_fall_back_to_zero(self):
        self.assert_health(0)
        def fail():
            raise OSError('cannot read workshop')
        self.app.workshop = SimpleNamespace(list_tools=fail)
        self.assert_health(0)

    def test_incomplete_or_broken_listing_falls_back_to_zero(self):
        def broken():
            yield {'active': True}
            raise OSError('listing failed')
        self.app.workshop = SimpleNamespace(list_tools=broken)
        self.assert_health(0)


if __name__ == '__main__':
    unittest.main()
