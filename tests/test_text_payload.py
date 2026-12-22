"""Plain-text user messages and cache accounting. No network."""
import json
import sqlite3
import unittest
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
