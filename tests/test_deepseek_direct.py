"""Offline validation of the direct DeepSeek chat route."""
import json
import sqlite3
import unittest
from contextlib import closing
from types import SimpleNamespace

from luo import liveconfig, studio


class DirectChat(unittest.TestCase):
    def test_fixed_endpoint_and_chat_format(self):
        provider = dict(lane='custom', style='chat', model='deepseek-flash', consent=True,
                        key={'file': 'model.secret'}, base='https://api.deepseek.com/v1')
        doc = dict(enabled=True, send=True, old_sender_stopped=True, bot='900001',
                   owner='101001', rooms=['100001'], url='ws://127.0.0.1:3001/', provider=provider)
        self.assertEqual(liveconfig._validate(doc), ('model.secret', None))
        for change in (dict(base='https://example.com/v1'), dict(style='responses'),
                       dict(model='other'), dict(consent=False)):
            with self.subTest(change=change), self.assertRaises(ValueError):
                liveconfig._validate(dict(doc, provider={**provider, **change}))
        with closing(sqlite3.connect(':memory:')) as meter:
            app = SimpleNamespace(settings=studio.DEFAULTS, meter=meter,
                                  session=dict(provider, key='dummy'))
            client = studio.Pool(app).client
            endpoint, body, _ = client._request('JSON', {'task': 'test'}, [])
            self.assertEqual(endpoint, ('https', 'api.deepseek.com', None, '/v1/chat/completions'))
            self.assertEqual(json.loads(body)['model'], provider['model'])

    def test_profile_switch_restore_and_key_binding(self):
        import tempfile
        from pathlib import Path
        from unittest.mock import patch
        from luo import controls, api_profiles
        session = dict(lane='custom', base='https://api.deepseek.com/v1',
                       model='deepseek-flash', key='dummy-test-value')
        draft = dict(name='alternate', model='other', format='openai',
                     style='chat', base=session['base'])
        with self.assertRaises(ValueError):
            studio.direct_draft(session, dict(draft, base='https://example.com/v1'), True)
        with tempfile.TemporaryDirectory() as td, closing(sqlite3.connect(':memory:')) as db:
            app = SimpleNamespace(session=session, controls=dict(controls.DEFAULTS), links=None,
                                  meter=db, settings=studio.DEFAULTS, home=Path(td), plan=True)
            profile = studio.direct_draft(session, draft, True)
            saved = controls.edit_profile(app, dict(version=controls.version(app.controls), op='save', profile=profile))
            self.assertEqual(studio.Pool(app).model, session['model'])
            controls.save(app, dict(apiProfile=saved['id'], route='api'), saved['version'])
            app.controls = controls.load(app.home)
            client = studio.Pool(app).client
            self.assertIsInstance(client, api_profiles.PaidModel)
            selected, body, _ = client._request('JSON', {'task':'test'}, [])
            with patch.object(api_profiles, '_fetch', return_value={'choices':[{'finish_reason':'stop','message':{'content':'{}'}}]}) as fetch:
                client._send(selected, body, 1)
                self.assertEqual(fetch.call_args.args[2]['model'], 'other')
            self.assertEqual(selected[1], session['key'])
            controls.save(app, dict(apiProfile='', route='auto'), controls.version(app.controls))
            self.assertEqual(studio.Pool(app).model, session['model'])
