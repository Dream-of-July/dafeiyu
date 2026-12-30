"""QQ face fixtures with local caches and simulated transport responses."""

from contextlib import closing
import json
from pathlib import Path
import sqlite3
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import test_private_inbox as inbox_fixture
from private_permissions import assert_private_file
from luo import bridge, onebot, private_inbox, qq, qq_faces


CATALOG = {'packs': [{'emojis': [{'q_sid': '14', 'q_des': '/微笑'}]}]}
MARKET = {'type': 'mface', 'data': {'summary': '[狗头]'}}


class QQFacesTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / 'qq-faces.json'
        for attr in ('_path', '_cache'):
            self.enterContext(patch.object(qq_faces, attr, getattr(qq_faces, attr)))
        qq_faces.configure(self.path)

    def test_parse_validates_rows_and_caps_the_catalog(self):
        rows = [
            {'q_sid': '14', 'q_des': '/微笑'},
            {'q_sid': '15', 'q_des': 'Hello World'},
            {'q_sid': '16', 'q_des': '/'},
            {'q_sid': 17, 'q_des': '/微笑'},
            {'q_sid': '123456', 'q_des': '微笑'},
            {'q_sid': '18', 'q_des': '<tag>'},
            {'q_sid': '19', 'q_des': '长' * 19},
            {'q_sid': '20'},
            None,
        ]
        self.assertEqual(qq_faces.parse({'packs': [None, {'emojis': rows}]}),
                         {'14': '微笑', '15': 'Hello World'})
        rows = [{'q_sid': str(i), 'q_des': '微笑'} for i in range(2001)]
        result = qq_faces.parse({'packs': [{'emojis': rows}]})
        self.assertEqual(len(result), 2000)
        self.assertNotIn('2000', result)

    def test_cache_round_trip_and_corrupt_file(self):
        qq_faces.load()
        self.assertEqual(qq_faces.name('14'), '')
        self.assertEqual(qq_faces.refresh(lambda: CATALOG), 1)
        assert_private_file(self, self.path)
        self.assertEqual(json.loads(self.path.read_text())['faces'], {'14': '微笑'})
        qq_faces.configure(self.path)
        qq_faces.load()
        self.assertEqual(qq_faces.name(14), '微笑')
        self.path.write_text('{', encoding='utf-8')
        qq_faces.load()
        self.assertEqual(qq_faces.name(14), '')
        self.assertTrue(qq_faces.stale())

    def test_stale_tracks_age_and_missing_files(self):
        with patch.object(qq_faces.time, 'time', return_value=100000) as clock:
            self.assertTrue(qq_faces.stale())
            qq_faces.refresh(lambda: CATALOG)
            self.assertFalse(qq_faces.stale())
            clock.return_value += 86400
            self.assertFalse(qq_faces.stale())
            clock.return_value += 1
            self.assertTrue(qq_faces.stale())
            self.assertFalse(qq_faces.stale(max_age=90000))
            self.path.unlink()
            self.assertTrue(qq_faces.stale(max_age=90000))

    def test_failed_refresh_preserves_last_good_cache(self):
        self.assertEqual(qq_faces.refresh(lambda: CATALOG), 1)
        saved = self.path.read_bytes()

        def fail():
            raise TimeoutError()

        self.assertEqual(qq_faces.refresh(fail), 0)
        self.assertEqual(qq_faces.refresh(lambda: {'packs': 'garbage'}), 0)
        with patch.object(qq_faces.os, 'replace', side_effect=OSError):
            self.assertEqual(qq_faces.refresh(
                lambda: {'packs': [{'emojis': [{'q_sid': '15', 'q_des': '好'}]}]}), 0)
        self.assertEqual(list(self.path.parent.iterdir()), [self.path])
        self.assertEqual(self.path.read_bytes(), saved)
        self.assertEqual(qq_faces.name('14'), '微笑')

    def test_transport_refresh_is_single_flight_and_skips_fresh_cache(self):
        transport = onebot.OneBot('ws://127.0.0.1:1/', '', '100', ['200'],
                                  lambda event: None, threading.Event(), lambda status: None)
        entered, release = threading.Event(), threading.Event()

        def receive(*args):
            entered.set()
            release.wait(2)
            return CATALOG

        with patch.object(transport, '_admin_call', side_effect=receive) as call:
            transport._refresh_qq_faces()
            worker = transport._face_refresh
            try:
                self.assertTrue(worker.daemon)
                self.assertTrue(entered.wait(2))
                transport._refresh_qq_faces()
                self.assertIs(transport._face_refresh, worker)
            finally:
                release.set()
                worker.join(2)
            self.assertFalse(worker.is_alive())
            transport._refresh_qq_faces()
            self.assertIs(transport._face_refresh, worker)
            call.assert_called_once()
            self.assertEqual(call.call_args.args[:3], ('fetch_sys_faces', '200', {}))

    def test_a_long_connection_refreshes_the_names(self):
        transport = onebot.OneBot('ws://127.0.0.1:1/', '', '100', ['200'],
                                  lambda event: None, threading.Event(), lambda status: None)
        clock, asked = [100000.0], []

        def receive(action, *args):
            asked.append(clock[0])
            if len(asked) == 1:
                raise TimeoutError()
            return CATALOG

        def packets(*args, **kwargs):
            yield dict(status='ok', retcode=0, data=dict(user_id=100), echo='e')
            transport._face_refresh.join(2)
            for _ in range(60*30):
                clock[0] += 60
                yield dict(post_type='meta_event', self_id=100)
                transport._face_refresh.join(2)

        wire = SimpleNamespace(deadline=0, since=0, sendall=lambda data: None, lock=threading.RLock())
        with (patch.object(bridge, '_handshake'), patch.object(bridge, '_events', packets),
              patch.object(onebot.secrets, 'token_hex', return_value='e'),
              patch.object(transport, '_admin_call', side_effect=receive),
              patch.object(onebot.time, 'monotonic', side_effect=lambda: clock[0]),
              patch.object(qq_faces.time, 'time', side_effect=lambda: clock[0])):
            transport._read(wire)
        self.assertEqual(qq_faces.name(14), '微笑')
        # Refused at login, asked again an hour later, then once the names are a day old.
        self.assertEqual([round((at-100000)/3600) for at in asked], [0, 1, 26])

    def group(self, *segments):
        with closing(sqlite3.connect(':memory:')) as db:
            return qq.parse(dict(group_id='200', user_id='300', message_id='1',
                                 message=list(segments)), '100', db)

    def test_group_face_known_and_unknown(self):
        qq_faces.refresh(lambda: CATALOG)
        result = self.group({'type': 'face', 'data': {'id': 14}},
                            {'type': 'face', 'data': {'id': '119'}})
        self.assertEqual(result['text'], '[QQ表情 · 微笑][QQ表情 · 119]')

    def test_group_market_face_images_and_fallbacks(self):
        unread = self.group(MARKET)
        self.assertEqual(unread['text'], '[商城表情 · 狗头]')
        self.assertEqual(unread['missing'], ['image'])
        self.assertEqual(unread['images'], [])
        read = self.group({'type': 'market_face', 'data': {
            'summary': '[狗头]', 'file': inbox_fixture.PNG,
        }})
        self.assertEqual(read['text'], '[原图1 · 商城表情 狗头]（表情包）')
        self.assertEqual(read['missing'], [])
        self.assertEqual(len(read['images']), 1)
        self.assertEqual(self.group({'type': 'mface', 'data': {}})['text'], '[图片未读取]')
        self.assertEqual(self.group({'type': 'mface', 'data': {
            'file': inbox_fixture.PNG,
        }})['text'], '[原图1]（表情包）')

    def test_market_label_checks_plain_text_fallback_and_length(self):
        data = {'summary': '[CQ:face,id=14]', 'text': '<tag>', 'name': '[' + '长' * 19 + ']'}
        self.assertEqual(qq.market_face_label(data), '长' * 18)

    def test_private_face_variants(self):
        qq_faces.refresh(lambda: CATALOG)
        body = [{'type': 'face', 'data': data} for data in ({'id': '14'}, {'id': 119}, {})]
        self.assertEqual(private_inbox._read(body), ('[表情 · 微笑][表情 · 119][表情]', []))
        self.assertEqual(private_inbox._read('[CQ:face,id=14]'), ('[表情 · 微笑]', []))

    def test_private_market_face_overflow_uses_label(self):
        image = {'type': 'image', 'data': {}}
        text, images = private_inbox._read([image, image, MARKET])
        self.assertEqual(text, '[商城表情 · 狗头]')
        self.assertEqual(len(images), 2)

    def test_private_market_face_after_image_resolution(self):
        inbox = inbox_fixture.TestInbox()
        self.addCleanup(inbox.doCleanups)
        inbox.setUp()
        inbox.feed(body=[MARKET])
        self.assertEqual(inbox.calls[-1][1]['text'], '[商城表情 · 狗头]')
        self.assertEqual(inbox.calls[-1][1]['missing_images'], 1)
        inbox.feed(mid='2', body=[{'type': 'market_face', 'data': {
            'summary': '[狗头]', 'file': inbox_fixture.PNG,
        }}])
        self.assertEqual(inbox.calls[-1][1]['text'], '[图片]'+qq.STICKER)
        self.assertEqual(inbox.calls[-1][1]['images'], 1)
        self.assertEqual(inbox.calls[-1][1]['recent'][0]['human'], '[商城表情 · 狗头]')
