"""Real HTTP requests to disposable loopback endpoints, no live credentials."""
import json
import sqlite3
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from types import SimpleNamespace

from luo import api_profiles


class ProtocolTests(unittest.TestCase):
    def test_official_chat_and_compatible_chat(self):
        for base, limit in [('https://api.openai.com/v1', 'max_completion_tokens'),
                            ('https://example.test/v1', 'max_tokens')]:
            route = dict(id='fixture', base=base, style='chat', model='example')
            body = api_profiles._paid_request(dict(max_tokens=128), route)
            self.assertEqual(body[limit], 128)
            self.assertFalse({'max_tokens', 'max_completion_tokens'} <= body.keys())

    def test_http_requires_exact_lan_destination(self):
        import os
        from unittest.mock import patch
        from urllib.parse import urlsplit
        address = '192.168.1.50:3425'
        base = 'http://' + address
        with patch.dict(os.environ, DAFEIYU_MODEL_HTTP_LAN=address), patch.object(api_profiles.outside, 'enabled', return_value=True):
            self.assertEqual(api_profiles.base_url(base, saving=True), base + '/v1')
            self.assertIsNone(api_profiles._profile_connection(urlsplit(base), 1))
            for url in (base+'0', base+'@example.com', base+'?x', 'http://192.168.1.51:3425'):
                with self.assertRaises(api_profiles.Error):
                    api_profiles.base_url(url, saving=True)
        for bad in ('', '169.254.169.254:3425', '192.168.1.50:18765', '8.8.8.8:3425'):
            with patch.dict(os.environ, DAFEIYU_MODEL_HTTP_LAN=bad):
                self.assertEqual(api_profiles.lan_http(), '')
                with self.assertRaises(api_profiles.Error):
                    api_profiles.base_url(base)

    def test_private_ranges(self):
        import os
        from unittest.mock import patch
        with patch.dict(os.environ, DAFEIYU_MODEL_HTTP_LAN='private'), patch.object(api_profiles.outside, 'enabled', return_value=True):
            for host in ('10.2.3.4', '172.16.0.1', '172.31.255.254', '192.168.50.15'):
                for port in ('', ':80', ':443', ':3425'):
                    target = 'http://' + host + port
                    self.assertEqual(api_profiles.base_url(target, saving=True), target.removesuffix(':80') + '/v1')
            for host in ('172.15.255.255', '172.32.0.0', '192.169.1.1', '11.0.0.1', '169.254.169.254',
                         '8.8.8.8', 'private', '192.168.0.1.example.org', '192.168.1.1@8.8.8.8'):
                with self.assertRaises(api_profiles.Error):
                    api_profiles.base_url('http://' + host)

    def test_three_protocols(self):
        events = []
        reply = '{"say":["ok"]}'
        answers = {
            '/v1/chat/completions': dict(choices=[dict(finish_reason='stop', message=dict(content=reply))],
                                         usage=dict(prompt_tokens=10, completion_tokens=5)),
            '/v1/messages': dict(type='message', role='assistant', stop_reason='end_turn',
                                 content=[dict(type='text', text=reply)], usage=dict(input_tokens=10, output_tokens=5)),
            '/v1/responses': dict(status='completed', output=[dict(type='message', role='assistant',
                                  content=[dict(type='output_text', text=reply)])],
                                  usage=dict(input_tokens=10, output_tokens=5)),
        }

        class Server(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                events.append((self.path, self.headers, json.loads(self.rfile.read(int(self.headers['Content-Length'])))))
                self.send_response(200)
                self.end_headers()
                self.wfile.write(json.dumps(answers[self.path]).encode())

        httpd = HTTPServer(('127.0.0.1', 0), Server)
        self.addCleanup(httpd.server_close)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        self.addCleanup(httpd.shutdown)
        db = sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        for style, path in zip(('chat','messages','responses'), answers):
            with self.subTest(style=style):
                route = dict(id='fixture', base=f'http://127.0.0.1:{httpd.server_port}/v1',
                             model='example', style=style)
                env = dict(LUO_BASE_URL='http://127.0.0.1/v1', LUO_MODEL='example')
                client = api_profiles.PaidModel(SimpleNamespace(meter=db), env, selection=(route,'fixture-key'))
                self.assertEqual(client.generate('system', {'text':'hello'}, [], 1), json.loads(reply))
                actual, headers, body = events[-1]
                self.assertEqual(actual, path)
                self.assertEqual(body['model'], 'example')
                if style == 'messages':
                    self.assertEqual(headers['x-api-key'], 'fixture-key')
                    self.assertTrue(headers['anthropic-version'])
                    self.assertNotIn('Authorization', headers)
                    self.assertEqual(body['system'], 'system')
                else:
                    self.assertEqual(headers['Authorization'], 'Bearer fixture-key')
                if style == 'responses':
                    self.assertEqual(body['instructions'], 'system')
                    self.assertIn('hello', body['input'][0]['content'][-1]['text'])
                else:
                    self.assertIn('hello', str(body['messages'][-1]['content']))
        self.assertEqual(client.usage(1)['actual_tokens'], 45)
        self.assertEqual(len(events), 3)


if __name__ == '__main__':
    unittest.main()
