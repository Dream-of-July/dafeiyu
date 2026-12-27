"""Plain-text user messages, cache accounting and the charge of failed calls. No network outside this machine."""
import json
import socket
import sqlite3
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from unittest import mock

from luo import anthropic, model

NOW = 1780290000
TEXT = '#1 10:00 群友1：早\n【现在】周一 "引号" \\ 斜杠'


def reply(**usage):
    return {'choices': [{'finish_reason': 'stop', 'message': {'content': '{"say":[]}'}}], 'usage': usage}


class TextPayloadTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(':memory:')
        self.addCleanup(self.db.close)
        self.client = model.Model(self.db, env={'LUO_BASE_URL': 'http://127.0.0.1:1/v1', 'LUO_MODEL': 'm'})

    def body(self, client, payload, images=()):
        return json.loads(client._request('系统', payload, list(images))[-2])

    def test_text_is_sent_word_for_word(self):
        payload = model.TextPayload(TEXT, task='群聊')
        self.assertEqual(payload.get('task'), '群聊')
        self.assertEqual(self.body(self.client, payload)['messages'][-1]['content'], TEXT)
        picture = 'data:image/gif;base64,R0lGODlh'
        first, second = self.body(self.client, payload, [picture])['messages'][-1]['content']
        self.assertEqual((first['text'], second['image_url']['url']), (TEXT, picture))
        self.assertEqual(self.body(self.client, dict(task='群聊'))['messages'][-1]['content'], '{"task":"群聊"}')

    def test_claude_gets_the_same_text(self):
        client = anthropic.ClaudeModel(self.db, env={'LUO_ALLOW_REMOTE': '1', 'ANTHROPIC_API_KEY': 'k'})
        self.assertEqual(self.body(client, model.TextPayload(TEXT, task='群聊'))['messages'][0]['content'], TEXT)

    def test_cached_tokens_are_counted_once(self):
        usage = dict(prompt_tokens=900, completion_tokens=20, total_tokens=920)
        answers = [reply(**usage, prompt_tokens_details={'cached_tokens': 640}), reply(**usage),
                   reply(**usage, prompt_tokens_details={'cached_tokens': 'x'})]
        with mock.patch.object(model, '_post', side_effect=answers):
            for _ in answers:
                self.client.generate('系统', model.TextPayload(TEXT), [], NOW)
        row = self.client.usage(NOW)
        self.assertEqual((row['cached_tokens'], row['prompt_tokens'], row['charged_tokens']), (640, 2700, 2760))

    def test_a_failed_claude_call_is_charged_for_what_it_can_have_used(self):
        client = anthropic.ClaudeModel(self.db, env={'LUO_ALLOW_REMOTE': '1', 'ANTHROPIC_API_KEY': 'k', 'LUO_MAX_OUTPUT': '1536'})
        cut = dict(type='message', role='assistant', content=[], stop_reason='max_tokens', usage=dict(input_tokens=50, output_tokens=1500))
        spent = 0
        for outcome, low, high in ((model.ModelError('http_429'), 0, 0), (model.ModelError('http_400'), 0, 0),
                                   (model.ModelError('timeout'), 1, 100), (model.ModelError('http_502'), 1, 100), (cut, 1550, 1550)):
            with mock.patch.object(anthropic, '_post', side_effect=[outcome]), self.assertRaises(model.ModelError):
                client.generate('系统', model.TextPayload(TEXT), [], NOW)
            row = client.usage(NOW)
            self.assertTrue(low <= row['charged_tokens'] - spent <= high, (outcome, row))
            self.assertEqual(row['reserved_tokens'], 0)
            spent = row['charged_tokens']
        self.assertEqual((row['calls'], row['failures'], row['metered_calls']), (5, 5, 1))

    def test_a_refusal_by_her_own_gateway_costs_no_tokens(self):
        marked, asked = [True], []

        class Refuse(BaseHTTPRequestHandler):
            def log_message(self, *args): pass

            def do_POST(self):
                asked.append(self.rfile.read(int(self.headers['Content-Length'])))
                self.send_response(503)
                if marked[0]:
                    self.send_header('X-Not-Sent', '1')
                self.send_header('Content-Length', '2')
                self.end_headers()
                self.wfile.write(b'{}')
        from pair_transport import use_pairs
        use_pairs(self)
        server = HTTPServer(('127.0.0.1', 0), Refuse)
        self.addCleanup(server.server_close)
        threading.Thread(target=server.serve_forever, kwargs=dict(poll_interval=.01), daemon=True).start()
        self.addCleanup(server.shutdown)

        def refused(port):
            client = model.Model(self.db, env={'LUO_BASE_URL': f'http://127.0.0.1:{port}/v1', 'LUO_MODEL': 'm'},
                                 connect=lambda address, timeout, source=None: socket.create_connection(server.server_address, timeout))
            before = client.usage(NOW)['charged_tokens']
            with self.assertRaisesRegex(model.ModelError, 'http_503'):
                client.generate('系统', model.TextPayload(TEXT), [], NOW)
            return client.usage(NOW)['charged_tokens'] - before
        self.assertEqual(refused(18766), 0)
        self.assertGreater(refused(18767), 0)  # another service cannot say so
        marked[0] = False
        self.assertGreater(refused(18766), 0)  # the provider may have worked
        self.assertEqual((len(asked), self.client.usage(NOW)['calls']), (3, 3))

    def test_older_ledger_gains_the_column(self):
        db = sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        db.execute('CREATE TABLE luo_model_usage(day TEXT PRIMARY KEY, calls INTEGER DEFAULT 0)')
        db.execute("INSERT INTO luo_model_usage(day,calls) VALUES('2026-01-01',3)")
        for _ in range(2):
            model.Model(db, env={})
        self.assertEqual(db.execute('SELECT calls,search_calls,cached_tokens FROM luo_model_usage').fetchall(), [(3, 0, 0)])


if __name__ == '__main__':
    unittest.main()
