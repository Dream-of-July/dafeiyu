"""Offline speech routes and their share of the daily meter."""
from concurrent.futures import ThreadPoolExecutor
import io
import json
from pathlib import Path
import sqlite3
import tempfile
import time
from types import SimpleNamespace as NS
import unittest
from unittest.mock import patch
import wave

from luo import billing, controls, emoji_library, hearing, model, voice_text
from test_hearing import KEY, profile


class Speech(unittest.TestCase):
    def setUp(self):
        home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.app = NS(home=home, controls=dict(controls.DEFAULTS), settings=dict(daily=20, tokens=0, usd=1),
                      session=dict(lane='custom', base='https://api.deepseek.com/v1', key=KEY, model='deepseek-flash'))
        self.open_meter()
        emoji_library._write(home/'openai.secret', KEY.encode())
        rows = [profile(1, 'https://api.siliconflow.cn/v1', 'chat-model'),
                profile(2, 'https://audio.example.test/other', 'whisper-1')]
        for row in rows:
            bound = {k: row[k] for k in ('id', 'format', 'base')}
            emoji_library._write(home/f"profile-{row['slot']}.secret", json.dumps(dict(bound, key=KEY)).encode())
        self.app.controls['apiProfiles'] = rows
        self.lines = hearing.routes(self.app)
        self.real_post = model._post
        self.post = self.enterContext(patch.object(model, '_post', return_value=dict(text='ok')))

    def open_meter(self):
        self.db = self.app.meter = sqlite3.connect(self.app.home/'meter.sqlite', isolation_level=None)
        self.addCleanup(self.db.close)
        model.init_ops(self.db)
        self.client = model.Model(self.db, env={})

    def hear(self, ident='openai', length=60, sound=b'audio', **kwargs):
        return hearing.transcribe(self.app, self.lines[ident], sound, length=length, **kwargs)

    def usage(self):
        return self.client.usage(int(time.time()))

    def bills(self):
        return self.db.execute('SELECT task,outcome,prompt,completion,charged,micros,estimated '
                               'FROM ops JOIN ops_cost ON op=ops.rowid ORDER BY op').fetchall()

    def test_choices_and_requests(self):
        self.assertIsNone(hearing.ready(self.app))
        self.assertEqual(hearing.choices(self.app), [
            dict(id='openai', name='OpenAI', host='api.openai.com', price=4500, video=True),
            dict(id='1'*32, name='p1', host='api.siliconflow.cn', price=0, video=True),
            dict(id='2'*32, name='p2', host='audio.example.test', price=None, video=True),
            dict(id='setup', name='DeepSeek', host='api.deepseek.com', price=1934, video=False)])
        for ident, host, path, name in (
                ('openai', 'api.openai.com', '/v1/audio/transcriptions', 'gpt-transcribe'),
                ('1'*32, 'api.siliconflow.cn', '/v1/audio/transcriptions', 'FunAudioLLM/SenseVoiceSmall'),
                ('2'*32, 'audio.example.test', '/other/audio/transcriptions', 'whisper-1'),
                ('setup', 'api.deepseek.com', '/v1/tools/asr', '')):
            video = hearing.takes_video(self.lines[ident])
            self.assertIs(video, ident != 'setup')
            self.assertEqual(self.hear(ident, kind='m4a' if video else 'ogg'), 'ok')
            endpoint, key, body, timeout = self.post.call_args.args
            self.assertEqual((endpoint, key, timeout), (('https', host, None, path), '', hearing.SECONDS))
            self.assertEqual(self.post.call_args.kwargs['limit'], 2*1024**2)
            self.assertEqual(self.post.call_args.kwargs['auth']['Authorization'], 'Bearer '+KEY)
            self.assertEqual(b'name="model"' in body, bool(name))
            if name:
                self.assertIn(b'name="model"\r\n\r\n'+name.encode()+b'\r\n', body)
                self.assertIn(b'filename="voice.m4a"', body)
        self.assertEqual([row[-2:] for row in self.bills()], [(4500, 0), (0, 0), (4500, 1), (1934, 0)])
        self.assertAlmostEqual(self.usage()['estimated_usd'], .0045)

    def test_limits_before_reservation(self):
        for ident, limit in [('setup', 120), ('1'*32, 3600)]:
            with self.assertRaisesRegex(model.ModelError, 'too_long'):
                self.hear(ident, limit+.01)
        for ident, mb in [('setup', 8), ('1'*32, 50), ('openai', 25)]:
            with self.assertRaisesRegex(model.ModelError, 'too_long'):
                self.hear(ident, sound=bytes(mb*1024**2+1))
        with self.assertRaises(model.ModelError):
            self.hear('setup', kind='m4a')
        self.post.assert_not_called()
        self.assertEqual((self.bills(), self.usage()['calls']), ([], 0))
        self.hear('setup', 120)
        self.hear('1'*32, 3600)
        self.hear('openai', 3601)

    def test_upgrade_keeps_only_the_same_endpoint(self):
        home = self.app.home
        controls._store(home, self.app.controls)
        for chosen, address in [('openai', 'https://api.openai.com/v1/audio/transcriptions'),
                                ('setup', 'https://api.deepseek.com/v1/tools/asr'),
                                ('1'*32, 'https://api.siliconflow.cn/v1/audio/transcriptions'),
                                ('2'*32, 'https://audio.example.test/other/audio/transcriptions')]:
            emoji_library._write(home/'hearing.json', json.dumps(dict(on=chosen, url=address)).encode())
            self.assertEqual(controls.load(home, self.app.session)['hearing'], chosen)
        self.app.controls['apiProfiles'][1]['base'] = 'https://changed.example.test/v1'
        controls._store(home, dict(self.app.controls, hearing='2'*32))
        self.assertEqual(controls.load(home)['hearing'], '')

    def test_watch_side_file(self):
        home = self.app.home
        self.assertIs(controls.load(home)['watch'], False)
        controls._store(home, self.app.controls)
        controls.save(self.app, dict(watch=True), controls.version(self.app.controls))
        self.assertIs(controls.load(home)['watch'], True)
        self.assertNotIn('watch', json.loads((home/'controls.json').read_bytes()))
        self.assertEqual(json.loads((home/'watch.json').read_bytes()), dict(on=True))
        with self.assertRaises(ValueError):
            controls.validate(dict(self.app.controls, watch=1))
        for bad in (b'{"on":1}', b'{}', b'null', b'{'):
            emoji_library._write(home/'watch.json', bad)
            self.assertIs(controls.load(home)['watch'], False)

    def test_provider_duration_and_history(self):
        day = int(time.time()) // 86400 * 86400
        model.record_op(self.db, day-1, 'local', '群聊', 'ok', 10, 1, 11, cached=5)
        for receipt in [dict(duration_ms=1500), dict(duration=10), dict(duration=False, usage=dict(seconds=30, total_tokens=300)),
                        dict(duration=0)]:
            self.post.return_value = dict(text='ok', **receipt)
            self.hear(task='视频转写')
        self.assertEqual(self.bills(), [('视频转写', 'ok', 0, 0, 0, cost, 0) for cost in (113, 750, 2250, 0)])
        usage = self.usage()
        self.assertEqual((usage['usd'], usage['usd_reserved'], usage['unpriced_tokens']), (.003113, 0, 0))
        self.assertEqual(self.db.execute('SELECT count(*) FROM ops_cache_calls').fetchone(), (1,))
        def history():
            return billing.history(self.db, day, day+86400, ())['days'][0]
        row = history()
        self.assertEqual((row['usd_other'], row['cacheable'], row['unpriced']), (.003113, None, None))
        model.record_op(self.db, day+1, 'local', '群聊', 'ok', 30, 2, 32, cached=10)
        self.hear()
        row = history()
        self.assertEqual((row['tokens'], row['unpriced'], row['cached'], row['cacheable']), (32, 32, 10, 30))

    def test_duration_from_audio_and_bytes(self):
        buf = io.BytesIO()
        with wave.open(buf, 'wb') as audio:
            audio.setparams((1, 2, 8000, 0, 'NONE', ''))
            audio.writeframes(bytes(32000))
        self.hear(length=None, sound=buf.getvalue(), kind='wav')
        def page(granule, data):
            return b'OggS\0\0'+granule.to_bytes(8, 'little')+bytes(12)+bytes([1, len(data)])+data
        head = page(0, b'OpusHead\x01\x01'+(312).to_bytes(2, 'little')+bytes(7))
        self.hear(length=None, sound=head+page(48000*3+312, b'frame'))
        with self.assertRaisesRegex(model.ModelError, 'too_long'):
            self.hear('setup', None, head+page(48000*121+312, b'frame'))
        self.hear(length=None, sound=bytes(4096))
        self.assertEqual([r[-2:] for r in self.bills()[:2]], [(150, 0), (225, 0)])
        self.assertGreater(self.bills()[-1][-2], 0)
        self.assertEqual(self.bills()[-1][-1], 1)

    def test_refusal_unsent_and_timeout(self):
        for code, unsent in [('http_429', False), ('transport', True), ('timeout', False)]:
            self.post.side_effect = model.ModelError(code, unsent=unsent)
            with self.assertRaisesRegex(model.ModelError, code):
                self.hear()
        self.assertEqual([r[-2:] for r in self.bills()], [(0, 0), (0, 0), (4500, 1)])
        usage = self.usage()
        self.assertEqual((usage['failures'], usage['usd'], usage['estimated_usd'], usage['usd_reserved']),
                         (3, .0045, .0045, 0))

    def test_connection_failed_before_upload(self):
        self.post.side_effect = self.real_post
        with patch('http.client.HTTPSConnection.connect', side_effect=ConnectionRefusedError), \
                self.assertRaisesRegex(model.ModelError, 'transport'):
            self.hear()
        self.assertEqual(self.bills(), [('语音转写', 'transport', 0, 0, 0, 0, 0)])
        self.assertEqual(self.usage()['usd_reserved'], 0)

    def test_long_transcript_through_http_reader(self):
        self.post.side_effect = self.real_post
        text = 'word '*40000
        response = io.BytesIO(json.dumps(dict(text=text, duration=20)).encode())
        response.status = 200
        with patch('http.client.HTTPSConnection.request'), \
                patch('http.client.HTTPSConnection.getresponse', return_value=response):
            self.assertEqual(self.hear(kind='m4a'), text)
        self.assertEqual(self.bills()[0][-2:], (1500, 0))

    def test_chat_and_speech_share_pending_money(self):
        self.app.settings['usd'] = .01
        chat = model.Model(self.db, env=dict(LUO_BASE_URL='https://api.openai.com/v1',
                           LUO_MODEL='gpt-4o', LUO_ALLOW_REMOTE='1', LUO_DAILY_USD='.01'))
        def post(*args, **kwargs):
            self.assertEqual(self.usage()['usd_reserved'], .009)
            with self.assertRaisesRegex(model.ModelError, 'budget'):
                chat.generate('s', {}, [], int(time.time()))
            return dict(text='ok', duration=10)
        self.post.side_effect = post
        self.hear(length=120)
        self.post.assert_called_once()
        self.assertEqual((self.usage()['usd_reserved'], self.usage()['usd']), (0, .00075))

    def test_voice_budget_uses_the_normal_failure_path(self):
        self.app.settings['daily'] = 0
        self.app.controls['hearing'] = 'openai'
        self.app.transport = NS(voice_sound=lambda *_: b'OggS')
        voices = voice_text.Transcripts(NS(app=self.app))
        with self.assertLogs(voice_text._LOG, level='WARNING') as log:
            self.assertIsNone(voices._send_out(hearing.ready(self.app), NS(sound='voice'), 'room', 'user', lambda: True))
        self.assertIn('budget', log.output[0])
        self.post.assert_not_called()
        self.assertEqual(self.bills(), [])

    def test_budget_and_thread_bound_meter(self):
        self.app.settings['usd'] = .01
        with ThreadPoolExecutor(1) as worker:
            self.assertEqual(worker.submit(self.hear, 'openai', 120).result(), 'ok')
        with self.assertRaisesRegex(model.ModelError, 'budget'):
            self.hear()
        self.post.assert_called_once()
        self.assertEqual((self.usage()['calls'], self.usage()['usd']), (1, .009))
        self.app.settings['daily'] = 1
        with self.assertRaisesRegex(model.ModelError, 'budget'):
            self.hear('1'*32)
        self.post.assert_called_once()

    def test_restart_releases_unsent_only(self):
        with patch.object(model.Model, '_mark_sent', side_effect=SystemExit), self.assertRaises(SystemExit):
            self.hear()
        self.post.assert_not_called()
        self.assertEqual(self.usage()['usd_reserved'], .0045)
        self.db.close()
        self.open_meter()
        self.assertEqual((self.usage()['calls'], self.usage()['usd_reserved']), (0, 0))
        self.post.side_effect = SystemExit
        with self.assertRaises(SystemExit):
            self.hear()
        self.assertEqual(self.db.execute('SELECT tokens,micros,sent FROM luo_model_reservation').fetchone(), (0, 4500, 1))
        self.db.close()
        self.open_meter()
        self.assertEqual((self.usage()['calls'], self.usage()['usd_reserved']), (1, .0045))
