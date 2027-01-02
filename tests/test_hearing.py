"""The speech service for voices QQ does not turn into text."""
import json
import sqlite3
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace as NS
from unittest.mock import patch

from luo import controls, emoji_library, hearing, model

KEY = 'sk-' + 'a'*24


def profile(n, base, name, form='openai'):
    return dict(id=str(n)*32, slot=str(n+4)*32, name=f'p{n}', format=form, base=base, model=name,
                style='messages' if form == 'anthropic' else 'chat')


class Hearing(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.home = Path(folder.name).resolve()
        meter = sqlite3.connect(':memory:', isolation_level=None)
        self.addCleanup(meter.close)
        model.init_ops(meter)
        self.app = NS(home=self.home, controls=dict(controls.DEFAULTS), session=dict(lane='local', base='http://127.0.0.1:18766/v1',
                      key='x'*20, model='gpt-6.1-terra'), meter=meter, settings=dict(daily=20, tokens=10000))

    def add(self, *rows):
        self.app.controls['apiProfiles'] = list(rows)
        for p in rows:
            bound = {k: p[k] for k in ('id', 'format', 'base')}
            emoji_library._write(self.home/f"profile-{p['slot']}.secret", json.dumps(dict(bound, key=KEY)).encode())

    def test_only_services_that_can_hear_are_offered(self):
        self.assertEqual(hearing.choices(self.app), [])
        self.add(profile(1, 'https://api.deepseek.com/v1', 'deepseek-flash'), profile(2, 'https://api.example.com/v1', 'chatty'),
                 profile(3, 'https://api.example.com/v1', 'FunAudioLLM/SenseVoiceSmall'),
                 profile(4, 'https://api.anthropic.com/v1', 'claude-sonnet-5-6', 'anthropic'))
        emoji_library._write(self.home/'openai.secret', KEY.encode())
        self.assertEqual([c['id'] for c in hearing.choices(self.app)], ['openai', '1'*32, '3'*32])
        self.assertNotIn(KEY, json.dumps(hearing.choices(self.app)))
        self.assertIsNone(hearing.ready(self.app), 'nothing leaves until a service is chosen')
        self.app.controls['hearing'] = '3'*32
        self.assertEqual(hearing.ready(self.app)[1], dict(url='https://api.example.com/v1/audio/transcriptions',
                                                          model='FunAudioLLM/SenseVoiceSmall'))
        self.app.manual = dict(mediaPaused=True)
        self.assertIsNone(hearing.ready(self.app))
        self.app.manual = {}
        self.add()
        self.assertIsNone(hearing.ready(self.app), 'a removed connection is off')

    def test_the_connection_from_setup_can_hear_too(self):
        self.app.session = dict(lane='custom', base='https://api.deepseek.com/v1', key=KEY, model='deepseek-flash')
        self.assertEqual(hearing.choices(self.app), [dict(id='setup', name='DeepSeek', host='api.deepseek.com',
                                                         price=1934, video=False)])
        self.app.session = dict(lane='terra', key=KEY, model='gpt-6.1-terra')
        self.assertEqual(hearing.choices(self.app)[0]['host'], 'api.openai.com')

    def test_what_is_sent(self):
        for name in ('', 'gpt-transcribe'):
            line = 'x', dict(url='https://api.example.com/v1/audio', model=name), KEY
            with patch.object(model, '_post', return_value=dict(text='你好')) as post:
                self.assertEqual(hearing.transcribe(self.app, line, b'OggS\0sound'), '你好')
            target, key, body, _ = post.call_args.args
            headers = post.call_args.kwargs['auth']
            self.assertEqual((target, key), (('https', 'api.example.com', None, '/v1/audio'), ''))
            self.assertEqual(headers['Authorization'], 'Bearer ' + KEY)
            mark = headers['Content-Type'].partition('boundary=')[2].encode()
            self.assertTrue(body.startswith(b'--'+mark+b'\r\n') and body.endswith(b'\r\n--'+mark+b'--\r\n'))
            self.assertIn(b'name="file"; filename="voice.ogg"\r\nContent-Type: audio/ogg\r\n\r\nOggS\0sound\r\n', body)
            self.assertEqual(b'name="model"\r\n\r\ngpt-transcribe\r\n' in body, bool(name))
        for reply in ({}, dict(text=None), dict(text='x'+KEY), []):
            with patch.object(model, '_post', return_value=reply), self.assertRaises(model.ModelError):
                hearing.transcribe(self.app, line, b'OggS')

    def test_setup_selection_is_bound_to_the_actual_service(self):
        self.app.session = dict(lane='terra', key=KEY)
        controls.save(self.app, dict(hearing='setup'), controls.version(self.app.controls))
        self.assertEqual(controls.load(self.home, self.app.session)['hearing'], 'setup')
        self.app.session = dict(lane='custom', key=KEY, base='https://api.deepseek.com/v1')
        self.app.controls = controls.load(self.home, self.app.session)
        self.assertEqual(self.app.controls['hearing'], '')
        self.assertIsNone(hearing.ready(self.app))

    def test_what_the_owner_says_is_heard_while_pictures_and_voices_are_paused(self):
        self.app.session = dict(lane='terra', key=KEY, model='gpt-6.1-terra')
        self.assertIsNone(hearing.picked(self.app), 'nothing leaves until a service is chosen')
        self.app.controls['hearing'] = 'setup'
        self.app.manual = dict(mediaPaused=True)
        line = hearing.picked(self.app)
        self.assertIsNone(hearing.ready(self.app))
        with patch.object(model, '_post', return_value=dict(text='你好')) as post:
            hearing.transcribe(self.app, line, b'RIFF', 60, 'wav')
        self.assertIn(b'filename="voice.wav"\r\nContent-Type: audio/wav\r\n\r\nRIFF\r\n', post.call_args.args[2])

    def test_the_choice_is_kept_apart_for_older_versions(self):
        data = dict(controls.DEFAULTS, hearing='1'*32)
        self.assertTrue(controls._store(self.home, data))
        self.assertNotIn('hearing', json.loads((self.home/'controls.json').read_bytes()))
        self.assertEqual(controls.load(self.home)['hearing'], '1'*32)
        with self.assertRaises(ValueError):
            controls.validate(dict(data, hearing='https://x'))


if __name__ == '__main__':
    unittest.main()
