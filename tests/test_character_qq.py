"""Offline account sync. Only synthetic identities, images and OneBot replies."""
import base64
import threading
import time
import unittest
import zlib
from types import SimpleNamespace
from unittest.mock import Mock, patch

import test_character as controls
import test_qq_open
from luo import avatars, character_pictures as pictures, onebot, studio


def encode(data):
    return base64.b64encode(data).decode('ascii')


def chunk(tag, data=b''):
    return len(data).to_bytes(4, 'big')+tag+data+zlib.crc32(tag+data).to_bytes(4, 'big')


def png(w=256, h=256, extra=b'', compressed=None):
    head = w.to_bytes(4, 'big')+h.to_bytes(4, 'big')+bytes([8, 0, 0, 0, 0])
    if compressed is None:
        compressed = zlib.compress(bytes((w+1)*h))
    return (b'\x89PNG\r\n\x1a\n'+chunk(b'IHDR', head)+extra
            +chunk(b'IDAT', compressed)+chunk(b'IEND'))


WORN = png(200)  # What the account wears before anything was changed.


def jpeg(size=256):
    # One grey component, one quantizer and two one-symbol Huffman tables.
    def segment(marker, body):
        return bytes([255, marker])+(len(body)+2).to_bytes(2, 'big')+body
    table = bytes([1])+bytes(16)
    blocks = ((size+7)//8)**2
    return (b'\xff\xd8'+segment(0xdb, b'\0'+b'\1'*64)
            +segment(0xc0, b'\x08'+size.to_bytes(2, 'big')*2+b'\1\1\x11\0')
            +segment(0xc4, b'\0'+table+b'\x10'+table)
            +segment(0xda, b'\1\1\0\0\x3f\0')+bytes(blocks//4)
            +(bytes([(1 << (8-blocks%4*2))-1]) if blocks%4 else b'')+b'\xff\xd9')


class QQ(unittest.TestCase):
    setUp = controls.Characters.setUp
    open = controls.Characters.open
    get = controls.Characters.get
    create = controls.Characters.create
    request = controls.Characters.request
    switch = controls.Characters.switch

    def connect(self):
        self.shapes = {}
        self.enterContext(patch('luo.character_qq.sdk_shapes', SimpleNamespace(SHAPES=self.shapes)))
        self.calls = []
        self.app.bot, self.app.rooms = '87878', ['45454', '56565']
        self.app.transport = SimpleNamespace(connected=True, generation=7, _admin_call=self.call)
        self.app.avatar_worker = Mock()
        self.fetch = self.enterContext(patch.object(avatars, '_fetch', return_value=WORN))
        self.enterContext(patch('luo.character_qq.CARD_INTERVAL', .01))
        self.reply = {}
        self.name = self.get(self.app.characters.active)['name']

    def call(self, action, room, params, guard, **kwargs):
        if not guard():
            raise ValueError('revoked')
        self.calls.append((action, room, params, time.monotonic()))
        result = self.reply.get((action, room), self.reply.get(action))
        if isinstance(result, Exception):
            raise result
        if callable(result):
            return result()
        return result

    def writes(self):
        return [(a, p) for a, _, p, _ in self.calls if a.startswith('set_')]

    def state(self):
        return self.app.action('character-qq-state', {})

    def start(self, data=None, source=None):
        body = dict(avatar=encode(data if data is not None else png()))
        if source is not None:
            body['from'] = source
        return self.app.action('character-to-qq', body)

    def finish(self):
        until = time.monotonic()+3
        while time.monotonic() < until:
            state = self.state()
            if state['phase'] == 'done':
                return state
            time.sleep(.005)
        self.fail(self.state())

    def test_slots(self):
        key = controls.BUILTIN
        fields = dict(id=key, kind='qq', state='')
        self.assertEqual(self.get(key)['pictures']['qq'], {})
        for change in (dict(kind='her'), dict(kind='face'), dict(state='wake')):
            self.assertRaises(studio.Problem, self.app.action, 'character-put-picture',
                              dict(fields, data=controls.WEBP) | change)
        self.app.action('character-put-picture', dict(fields, data=controls.WEBP))
        self.assertEqual(self.get(key)['uploaded']['qq'], [''])
        url = self.get(key)['pictures']['qq']['']
        copy = self.create(key)
        self.open()
        self.assertEqual(self.get(key)['pictures']['qq'], {'': url})
        self.app.action('character-restore', dict(id=key))
        self.assertEqual(self.get(key)['uploaded']['qq'], [])
        self.assertEqual(self.get(copy)['pictures']['qq'], {'': url})
        self.assertEqual(self.request(url)[2], base64.b64decode(controls.WEBP))
        self.app.action('character-delete', dict(id=copy))
        self.assertEqual(self.request(url)[0], 404)
        self.assertFalse(list(self.home.glob('portrait-*')))
        self.app.action('character-put-picture', dict(fields, data=encode(png())))
        self.app.action('character-remove-picture', fields)
        self.assertEqual(self.get(key)['pictures']['qq'], {})
        self.assertFalse(list(self.home.glob('portrait-*')))

    def test_before_qq_slot(self):
        key = self.create()
        self.app.action('character-put-picture', dict(id=key, kind='face', state='', data=controls.WEBP))
        self.open()
        self.assertEqual(self.get(key)['uploaded'], dict(her=[], face=[''], qq=[]))
        self.assertEqual(self.get(key)['pictures']['qq'], {})

    def test_update_only_selected_and_only_nickname(self):
        self.connect()
        self.enterContext(patch('luo.character_qq.CARD_INTERVAL', .05))  # The Windows clock moves in steps of 16 ms.
        self.assertEqual(self.state(), dict(phase='idle', avatar='', nickname='', error='',
                                             cards=dict(total=0, done=0, failed=0)))
        self.reply['get_login_info'] = dict(user_id=87878, nickname='旧名', personal_note='保留')
        self.assertEqual(self.start()['phase'], 'running')
        self.assertEqual(self.finish(), dict(phase='done', avatar='done', nickname='done', error='',
                                             cards=dict(total=2, done=2, failed=0)))
        self.assertEqual(self.writes(), [
            ('set_qq_avatar', dict(file='base64://'+encode(png()))),
            ('set_qq_profile', dict(nickname=self.name)),
            *[('set_group_card', dict(group_id=int(r), user_id=87878, card=self.name)) for r in self.app.rooms]])
        self.assertTrue(all(room in self.app.rooms for _, room, _, _ in self.calls))
        times = [t for a, _, _, t in self.calls if a == 'set_group_card']
        self.assertGreaterEqual(times[1]-times[0], .03)
        self.app.avatar_worker.request_self.assert_called_once_with()

    def test_same(self):
        self.connect()
        self.fetch.return_value = jpeg()
        self.reply.update(get_login_info=dict(user_id=87878, nickname=self.name),
                          get_group_member_info=dict(user_id=87878, card=self.name))
        self.start(jpeg(), 'dragon')
        state = self.finish()
        self.assertEqual((state['avatar'], state['nickname'], state['cards']['done']), ('same', 'same', 2))
        self.assertEqual(self.writes(), [])

    def test_failures_and_unknown_are_independent(self):
        self.connect()
        self.reply['set_qq_avatar'] = onebot.Rejected('87878 platform')
        self.reply['set_group_card', '45454'] = onebot.Rejected('45454 platform')
        self.start()
        state = self.finish()
        self.assertEqual((state['avatar'], state['nickname']), ('failed', 'done'))
        self.assertEqual(state['cards'], dict(total=2, done=1, failed=1))
        self.assertTrue(state['error'])
        self.assertNotRegex(state['error'], r'[0-9a-zA-Z]')
        self.app.avatar_worker.request_self.assert_not_called()
        self.reply.update(set_qq_avatar=TimeoutError(), set_qq_profile=OSError('unconfirmed'),
                          set_group_card=TimeoutError('56565'))
        self.start()
        state = self.finish()
        self.assertEqual((state['avatar'], state['nickname']), ('unknown', 'unknown'))
        self.assertIn('不明', state['error'])
        self.assertNotRegex(state['error'], r'[0-9a-zA-Z]')
        self.assertEqual(state['cards']['done'], 0)
        self.assertEqual(len(self.writes()), 8)

    def test_real_onebot_receipt_classification_over_fake_socket(self):
        self.connect()
        rig = test_qq_open.Gateway()
        self.addCleanup(rig.doCleanups)
        rig.setUp()
        self.app.transport, self.app.bot, self.app.rooms = rig.wire, '9', ['10']
        rig.answers.update(set_qq_avatar=dict(status='failed', retcode=1200, wording='timeout'),
                           set_qq_profile=rig.NO)
        self.start()
        state = self.finish()
        self.assertEqual((state['avatar'], state['nickname']), ('unknown', 'failed'))
        self.assertEqual(state['cards'], dict(total=1, done=1, failed=0))
        self.assertEqual(rig.frames, ['set_qq_avatar', 'set_qq_profile', 'get_group_member_info', 'set_group_card'])

    def test_catalog_media_field_and_required_profile_fields(self):
        self.connect()
        self.shapes.update(set_qq_avatar=({'avatar': 'string'}, {}),
                                 set_qq_profile=({'nickname': 'string', 'personal_note': 'string'}, {}))
        self.start()
        self.assertEqual(self.finish()['nickname'], 'failed')
        self.assertEqual(self.writes()[0], ('set_qq_avatar', dict(avatar='base64://'+encode(png()))))
        self.assertNotIn('set_qq_profile', [a for a, _ in self.writes()])

    def test_reconnection_does_not_replay_or_continue(self):
        self.connect()
        def change():
            self.app.transport.generation += 1
        self.reply['set_qq_avatar'] = change
        self.start()
        self.assertTrue(self.finish()['error'])
        self.assertEqual([a for a, _ in self.writes()], ['set_qq_avatar'])

    def test_latest_request_wins_between_calls(self):
        self.connect()
        entered, release = threading.Event(), threading.Event()
        def block():
            entered.set()
            release.wait(3)
        self.reply['set_qq_avatar'] = block
        try:
            self.start()
            self.assertTrue(entered.wait(1))
            self.switch('dragon')
            self.start(jpeg())
            self.start(png(300))
            self.assertEqual(self.state()['avatar'], '')
            self.assertEqual(len(self.writes()), 1)
        finally:
            release.set()
        self.assertEqual(self.finish()['avatar'], 'done')
        self.assertEqual([a for a, _ in self.writes()], ['set_qq_avatar']*2+['set_qq_profile']+['set_group_card']*2)
        self.assertEqual(self.writes()[2][1], dict(nickname=self.get('dragon')['name']))
        self.assertEqual(self.writes()[1][1]['file'], 'base64://'+encode(png(300)))

    def test_disconnect_pause_restart(self):
        self.assertRaises(studio.Problem, self.start)
        self.connect()
        self.app.transport.connected = False
        self.assertRaises(studio.Problem, self.start)
        self.app.transport.connected = True
        self.app.paused = True
        self.assertRaises(studio.Problem, self.start)
        self.app.paused = False
        self.app.halt.set()
        self.assertRaises(studio.Problem, self.start)
        self.assertEqual(self.state()['phase'], 'idle')
        self.assertEqual(self.calls, [])

    def test_save_from_first_once_and_missing(self):
        self.connect()
        self.fetch.return_value = jpeg(100)
        self.start(source='dragon')
        self.assertEqual(self.finish()['avatar'], 'done')
        url = self.get('dragon')['pictures']['qq']['']
        status, headers, body = self.request(url)
        self.assertEqual((status, headers['Content-Type'], body), (200, 'image/jpeg', jpeg(100)))
        self.fetch.return_value = png()
        self.start(jpeg(), 'dragon')
        self.finish()
        self.assertEqual(self.get('dragon')['pictures']['qq'][''], url)
        self.fetch.side_effect = OSError()
        self.start(png(400), self.create())
        self.assertEqual(self.finish()['avatar'], 'done')

    def test_only_the_picture_from_before_the_first_change_is_kept(self):
        self.connect()
        self.fetch.return_value = jpeg(100)
        self.start(source='dafeiyu')
        self.finish()
        self.app.shutdown()
        self.open()
        self.connect()
        self.fetch.return_value = jpeg()  # One of ours by now, as QQ gives it back.
        self.start(png(300), 'lady')
        self.assertEqual(self.finish()['avatar'], 'done')
        self.assertEqual(self.get('lady')['pictures']['qq'], {})
        self.assertTrue(self.get('dafeiyu')['pictures']['qq'])
        self.app.bot = '98989'
        self.start(png(400), 'lady')
        self.finish()
        self.assertTrue(self.get('lady')['pictures']['qq'], 'another account has a picture of its own')

    def test_a_new_name_leaves_the_picture_alone(self):
        self.connect()
        self.app.action('character-to-qq', {})
        state = self.finish()
        self.assertEqual((state['avatar'], state['nickname'], state['cards']['done']), ('', 'done', 2))
        self.assertNotIn('set_qq_avatar', [a for a, _ in self.writes()])
        self.fetch.assert_not_called()

    def test_concurrent_upload_wins_while_fetching(self):
        self.connect()
        entered, release = threading.Event(), threading.Event()
        def fetch(*args, **kwargs):
            entered.set()
            release.wait(3)
            return jpeg()
        self.fetch.side_effect = fetch
        try:
            self.start(source='dragon')
            self.assertTrue(entered.wait(1))
            self.assertFalse(self.calls)
            self.app.action('character-put-picture', dict(id='dragon', kind='qq', state='', data=controls.WEBP))
        finally:
            release.set()
        self.assertEqual(self.finish()['avatar'], 'done')
        self.assertEqual(self.request(self.get('dragon')['pictures']['qq'][''])[2], base64.b64decode(controls.WEBP))

    def test_sent_again_when_asked_again(self):
        self.connect()
        for _ in range(2):  # It may have been changed on a phone in between.
            self.start()
            self.assertEqual(self.finish()['avatar'], 'done')

    def test_what_was_worn_before_the_first_change_is_never_lost(self):
        self.connect()
        for lost in (dict(return_value=b''), dict(side_effect=OSError()), dict(return_value=jpeg()+b'x')):
            self.fetch.configure_mock(**{'side_effect': None, **lost})
            self.start(source='dragon')
            state = self.finish()
            self.assertEqual((state['avatar'], state['nickname']), ('kept', 'done'))
            self.assertIn('没有更换', state['error'])
        self.fetch.configure_mock(side_effect=None, return_value=WORN)
        self.app.manual['mediaPaused'] = True
        self.start()
        self.assertEqual(self.finish()['avatar'], 'kept')
        self.app.manual['mediaPaused'] = False
        self.assertNotIn('set_qq_avatar', [a for a, _ in self.writes()])
        self.start()  # Nobody was worn before this one, yet the old picture stays.
        self.assertEqual(self.finish()['avatar'], 'done')
        url = self.app.action('characters', {})['before']
        self.assertEqual(self.request(url)[2], WORN)
        self.app.action('character-restore', dict(id='dafeiyu'))
        self.app.shutdown()
        self.open()
        self.connect()
        self.assertEqual(self.app.action('characters', {})['before'], url)
        self.assertEqual(self.request(url)[2], WORN)
        self.app.bot = '98989'
        self.assertEqual(self.app.action('characters', {})['before'], '')

    def test_restoring_a_character_keeps_the_first_picture(self):
        self.connect()
        self.start(source='dafeiyu')
        self.finish()
        url = self.get('dafeiyu')['pictures']['qq']['']
        self.app.action('character-restore', dict(id='dafeiyu'))
        self.assertEqual(self.get('dafeiyu')['pictures']['qq'], {})
        self.assertEqual(self.app.action('characters', {})['before'], url)
        self.assertEqual(self.request(url)[2], WORN)

    def test_changing_it_anyway_is_the_owners_choice(self):
        self.connect()
        self.fetch.return_value = b''
        self.app.action('character-to-qq', dict(avatar=encode(png()), anyway=True))
        self.assertEqual(self.finish()['avatar'], 'done')
        self.start(jpeg())
        self.assertEqual(self.finish()['avatar'], 'done', 'by now it is one of ours')

    def test_a_picture_drawn_for_somebody_else_is_refused(self):
        self.connect()
        self.switch('dragon')
        self.assertRaises(studio.Problem, self.app.action, 'character-to-qq', dict(avatar=encode(png()), id='dafeiyu'))
        self.assertEqual(self.calls, [])

    def test_rename_after_avatar_write(self):
        self.connect()
        for expected, error in [('done', None), ('unknown', OSError()), ('failed', ValueError())]:
            with self.subTest(result=expected):
                self.calls.clear()
                entered, release = threading.Event(), threading.Event()
                def write():
                    entered.set()
                    release.wait(3)
                    if error:
                        raise error
                self.reply['set_qq_avatar'] = write
                try:
                    self.start()
                    self.assertTrue(entered.wait(1))
                    key = self.app.characters.active
                    self.app.action('character-save', dict(id=key, patch=dict(name='小鱼'+expected)))
                    self.app.action('character-to-qq', dict(id=key))
                finally:
                    release.set()
                self.assertEqual(self.finish()['avatar'], expected)
                self.assertEqual([a for a, _ in self.writes()].count('set_qq_avatar'), 1)
                self.assertIn(('set_qq_profile', dict(nickname='小鱼'+expected)), self.writes())

    def test_rename_while_avatar_waits_for_wire(self):
        self.connect()
        entered, release = threading.Event(), threading.Event()
        def wait(action, *args, **kwargs):
            if action == 'set_qq_avatar':
                entered.set()
                release.wait(3)
            return self.call(action, *args, **kwargs)
        self.app.transport._admin_call = wait
        try:
            self.start()
            self.assertTrue(entered.wait(1))
            key = self.app.characters.active
            self.app.action('character-save', dict(id=key, patch=dict(name='晚风鱼')))
            self.app.action('character-to-qq', dict(id=key))
        finally:
            release.set()
        self.assertEqual(self.finish()['avatar'], 'done')
        self.assertEqual([a for a, _ in self.writes()].count('set_qq_avatar'), 1)

    def test_rename_after_avatar_receipt(self):
        self.connect()
        entered, release = threading.Event(), threading.Event()
        def read():
            entered.set()
            release.wait(3)
        self.reply['get_login_info'] = read
        self.reply['set_qq_avatar'] = OSError()
        try:
            self.start()
            self.assertTrue(entered.wait(1))
            key = self.app.characters.active
            self.app.action('character-save', dict(id=key, patch=dict(name='新名字')))
            self.assertEqual(self.app.action('character-to-qq', dict(id=key))['avatar'], 'unknown')
        finally:
            release.set()
        self.assertEqual(self.finish()['avatar'], 'unknown')
        self.assertEqual([a for a, _ in self.writes()].count('set_qq_avatar'), 1)

    def test_a_new_name_meanwhile_does_not_drop_the_picture(self):
        self.connect()
        entered, release = threading.Event(), threading.Event()
        def fetch(*args, **kwargs):
            entered.set()
            release.wait(3)
            return WORN
        self.fetch.side_effect = fetch
        try:
            self.start(source='dragon')
            self.assertTrue(entered.wait(1))
            self.app.action('character-save', dict(id=self.app.characters.active, patch=dict(name='新名字')))
            self.app.action('character-to-qq', dict(id=self.app.characters.active))
        finally:
            release.set()
        self.assertEqual(self.finish()['avatar'], 'done')
        self.assertEqual([p for a, p in self.writes() if a != 'set_group_card'],
                         [dict(file='base64://'+encode(png())), dict(nickname='新名字')])

    def test_reject_bad_input(self):
        self.connect()
        good = jpeg()
        for data in (b'bad', good[:-2], good[:-3]+good[-2:], good+b'junk', good+good, good+b'junk\xff\xd9',
                     good[:2]+good[71:84]+b'\xff\xd9', good[:-258]+b'\xff\xd9',
                     jpeg(255), jpeg(1401), png(255), png(h=1401), png()+b'junk',
                     png(extra=chunk(b'acTL', bytes(8))), png(compressed=b'bad'),
                     png(compressed=zlib.compress(b'\0')), png()[:-4],
                     png(extra=chunk(b'tEXt', bytes(pictures.MAX_BYTES))), base64.b64decode(controls.WEBP)):
            with self.subTest(head=data[:15], size=len(data)):
                self.assertRaises(studio.Problem, self.start, data)
        for body in ({'from': 'dragon'}, {'avatar': 'base64://'+encode(good)}, {'avatar': '!!!!'},
                     {'avatar': encode(good), 'from': 'absent'}, {'avatar': encode(good), 'name': '指定'}):
            self.assertRaises(studio.Problem, self.app.action, 'character-to-qq', body)
        self.assertRaises(studio.Problem, self.app.action, 'character-qq-state', {'id': 'dragon'})
        self.assertEqual(self.calls, [])

    def test_origin_csrf_and_request_limit(self):
        self.connect()
        large = dict(avatar=encode(png(extra=chunk(b'tEXt', b'x'*40000))))
        for route, body in [('character-to-qq', large), ('character-qq-state', {})]:
            for bad in [dict(origin='https://foreign.invalid'), dict(csrf='bad')]:
                self.assertEqual(self.request('/api/'+route, body, **bad)[0], 403)
        self.assertEqual(self.request('/api/character-qq-state', large)[0], 413)
        self.assertEqual(self.request('/api/character-to-qq', large)[0], 200)
        self.assertEqual(self.finish()['avatar'], 'done')
