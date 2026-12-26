"""Offline live turns with a fake WebSocket, HTTP responses and model."""
import base64
import io
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from unittest.mock import patch

import test_conversation_flow as flow
import test_private_inbox as inbox
from test_emoji_library import png
from test_private_media import frame
from luo import directory, live, media_repair, memory, onebot, qq, qq_media


def image(**data):
    return dict(type='image', data=data)


def ref(name):
    return 'https:' + '//' + 'gchat.qpic.cn' + '/gchatpic_new/' + name


def uri(color=0):
    return 'data:image/png;base64,' + base64.b64encode(png(color)).decode()


class ImageRead(unittest.TestCase):
    def setUp(self):
        fx = self.fx = flow.Offline()
        self.addCleanup(fx.doCleanups)
        fx.setUp()
        self.db = fx.db
        directory.init(self.db)
        fx.engine.local_media = True
        self.calls, self.actions = [], []
        fx.engine.model.generate = self.generate
        bot = self.bot = object.__new__(onebot.OneBot)
        bot.bot, bot.rooms = flow.BOT, {flow.ROOM}
        bot.halt, bot.generation = threading.Event(), 1
        self.wire = bot._current = onebot._Wire(SimpleNamespace(sendall=self.send), bot.halt)
        self.wire.deadline = 0
        bot.on_message = fx.live.submit
        fx.live.transport = bot
        fx.engine.resolve_image = bot.resolve_image
        self.reply = b''
        self.fresh = [image(url=ref('fresh'))]
        self.clock = 100.
        self.enterContext(patch.object(onebot.time, 'monotonic', lambda: self.clock))
        self.enterContext(patch.object(qq_media.time, 'sleep'))
        self.net = self.enterContext(patch.object(qq_media.http.client, 'HTTPSConnection'))
        self.net.return_value.getresponse.side_effect = self.response
        self.enterContext(patch.dict(qq_media._MISSES, clear=True))

    def generate(self, system, ctx, images, now):
        self.calls.append((system, ctx, images))
        return dict(move='pass', text='')

    def response(self):
        path = self.net.return_value.request.call_args.args[1]
        data = png(1 if path.endswith('second') else 0)
        return SimpleNamespace(status=403 if path.endswith('stale') else 200, length=len(data),
                               getheader=lambda *a: 'identity', read1=io.BytesIO(data).read)

    def send(self, packet):
        action = frame(packet)['action']
        self.actions.append(action)
        if action == 'get_image':
            request = self.wire.fetch
            request.result = self.reply
        elif action == 'get_msg':
            request = self.wire.thumbnail
            request.result = dict(self.event, message=self.fresh)
        else:
            raise AssertionError('unexpected action')
        request.ready.set()

    def turn(self, mid, *parts):
        before = len(self.calls)
        self.event = dict(group_id=flow.ROOM, self_id=flow.BOT, user_id=flow.USER,
                          message_id=str(mid), time=flow.NOW, post_type='message', message_type='group',
                          message=[dict(type='at', data=dict(qq=flow.BOT)),
                                   dict(type='text', data=dict(text='?')), *parts])
        self.bot._incoming(self.event)
        self.fx.run_all()
        self.assertEqual(len(self.calls), before + 1)
        return self.calls[-1]

    def misses(self):
        self.fx.live.reader = self.db
        return self.fx.live.summary(flow.ROOM)['image_misses']

    def test_verified_refresh_and_stage_counts(self):
        _, ctx, images = self.turn(1, image(file='abc', url=ref('stale')))
        self.assertEqual(self.actions, ['get_image', 'get_msg'])
        self.assertEqual(images, [uri()])
        self.assertEqual(ctx['missing'], [])
        self.assertEqual(ctx['original_count'], 1)
        self.assertEqual(self.misses(), {'reference_http': 1, 'get_image_empty': 1})
        self.misses().clear()
        qq_media.miss(flow.ROOM, 'unexpected detail')
        self.assertEqual(len(self.misses()), 2)
        self.assertFalse(qq_media.misses('other'))

    def test_pictures_of_two_groups_wait_for_each_other_at_the_gateway(self):
        def send(packet):
            request = self.wire.fetch or self.wire.thumbnail
            def answer():
                request.result = b'loaded'
                request.ready.set()
            threading.Timer(.1, answer).start()
        self.wire.files.update({(flow.ROOM, key): 1000 for key in ('one', 'two')})
        calls = [lambda: self.bot.resolve_image(flow.ROOM, 'one'), lambda: self.bot.resolve_image(flow.ROOM, 'two')]
        asks = [lambda: self.bot.thumbnail_message(flow.ROOM, str(n), until=130) for n in (1, 2)]
        with patch.object(self.wire, 'sendall', send), ThreadPoolExecutor(2) as pool:
            for pair in (calls, asks):
                self.assertEqual([f.result(5) for f in [pool.submit(call) for call in pair]], [b'loaded']*2)

    def test_refresh_once_in_segment_order_with_no_file_id(self):
        self.fresh.append(image(url=ref('second')))
        _, ctx, images = self.turn(1, image(), image(url=ref('stale')))
        self.assertEqual(self.actions, ['get_msg'])
        self.assertEqual(images, [uri(), uri(1)])
        self.assertEqual(self.misses()['no_reference'], 1)
        self.assertFalse(ctx['missing'])

    def test_first_three_of_four_expired_images_are_refreshed(self):
        self.fresh = [image(url=ref(name)) for name in ('fresh', 'second', 'third', 'fourth')]
        _, ctx, images = self.turn(1, *(image() for _ in range(4)))
        self.assertEqual(self.actions, ['get_msg'])
        self.assertEqual(images, [uri(), uri(1), uri()])
        self.assertEqual(self.net.return_value.request.call_count, 3)

    def test_successful_paths_do_not_refresh(self):
        self.reply = png(2)
        _, ctx, images = self.turn(1, image(url=ref('fresh')), image(file='abc'))
        self.assertEqual(images, [uri(), uri(2)])
        self.assertEqual(self.actions, ['get_image'])
        self.assertFalse(ctx['missing'])
        self.assertFalse(self.misses())

    def test_reject_wrong_sender_and_no_forward_refresh(self):
        with patch.object(self.bot, 'thumbnail_message', return_value=dict(
                group_id=flow.ROOM, message_type='group', message_id='1', user_id=flow.BOT,
                message=self.fresh, time=flow.NOW)) as read:
            self.assertFalse(self.turn(1, image(file='abc'))[2])
            self.assertFalse(self.turn(2, dict(type='forward', data=dict(content=[image()])))[2])
            self.assertEqual(read.call_count, 1)
        self.net.assert_not_called()

    def test_failed_forward_lookups_still_count_towards_limit(self):
        forward = dict(type='forward', data=dict(content=[image(file=k) for k in 'abc']))
        self.assertFalse(self.turn(1, forward, image(file='d'))[2])
        # Nested IDs have no event grant. None may reach the socket.
        self.assertFalse(self.actions)
        self.assertEqual(self.misses()['no_reference'], qq._MAX_IMAGES)
        self.assertEqual(self.misses()['over_image_limit'], 1)

    def test_timeout_bad_bytes_size_and_image_limit(self):
        self.fresh = []
        self.net.return_value.getresponse.side_effect = TimeoutError()
        self.turn(1, image(url=ref('slow')))
        with patch.object(onebot, 'IMAGE_TIMEOUT', 0), patch.object(self.wire, 'sendall'):
            self.turn(2, image(file='abc'))
        self.turn(3, image(base64='abcd'))
        self.net.return_value.getresponse.side_effect = None
        self.net.return_value.getresponse.return_value = SimpleNamespace(
            status=200, length=33*1024*1024, getheader=lambda *a: 'identity')
        self.turn(4, image(url=ref('large')))
        valid = image(file=uri())
        self.assertEqual(len(self.turn(5, valid, valid, valid, valid)[2]), 3)
        for reason in ('reference_timeout', 'get_image_timeout', 'bad_bytes', 'over_size', 'over_image_limit'):
            self.assertEqual(self.misses().get(reason), 1, reason)

    def test_original_deadline_bounds_get_msg_wait_and_fresh_download(self):
        waits = []
        def send(packet):
            self.send(packet)
            if self.wire.fetch:
                self.clock += onebot.IMAGE_BUDGET - 2
            else:
                self.wire.thumbnail.ready.wait = lambda seconds: waits.append(seconds) or True
        with patch.object(self.wire, 'sendall', send):
            self.assertEqual(self.turn(1, image(file='abc'))[2], [uri()])
        self.assertEqual(waits, [2])
        self.assertLessEqual(self.net.call_args.kwargs['timeout'], 2)

    def test_exhausted_budget_skips_refresh_and_next_lookup(self):
        def expire(packet):
            self.send(packet)
            self.clock += onebot.IMAGE_BUDGET
        with patch.object(self.wire, 'sendall', expire):
            self.assertFalse(self.turn(1, image(file='abc'), image(file='def'))[2])
        self.assertEqual(self.actions, ['get_image'])
        self.net.assert_not_called()

    def test_refresh_consumes_remaining_time_or_loses_permission(self):
        def cut_off(packet):
            self.send(packet)
            if self.wire.thumbnail:
                self.clock += 6
        with patch.object(self.wire, 'sendall', cut_off):
            self.assertFalse(self.turn(1, image())[2])
        def disconnect(packet):
            self.send(packet)
            self.bot.generation += 1
        with patch.object(self.wire, 'sendall', disconnect):
            self.assertFalse(self.turn(2, image())[2])
        self.net.assert_not_called()

    def test_slow_preview_cannot_block_past_turn_deadline(self):
        release, done = threading.Event(), threading.Event()
        def slow(*args):
            try:
                release.wait(2)
                return png()
            finally:
                done.set()
        self.net.return_value.getresponse.side_effect = None
        self.net.return_value.getresponse.return_value = SimpleNamespace(
            status=200, length=qq._MAX_IMAGE+1, getheader=lambda *a: 'identity',
            read1=io.BytesIO(b'x' * (qq._MAX_IMAGE+1)).read)
        with patch('luo.preview_image.preview', slow), patch.object(onebot, 'IMAGE_BUDGET', 1.1):
            start = time.perf_counter()
            try:
                self.assertFalse(self.turn(1, image())[2])
                self.assertLess(time.perf_counter()-start, 1.7)
                self.assertEqual(self.misses()['reference_timeout'], 1)
            finally:
                release.set()
                self.assertTrue(done.wait(1))

    def seed(self, mid, age=10, room=flow.ROOM, status='sent', preview=True, count=1):
        ts = flow.NOW - age
        speaker = memory.handle(self.db, room, '42')
        self.db.execute("INSERT INTO lines VALUES(NULL,?,?,?,?,?,?,'human','direct')",
                        (room, mid, speaker, '[图片未读取]' * count, ts, mid))
        self.db.execute('INSERT INTO live_turns(room,mid,ts,status) VALUES(?,?,?,?)', (room, mid, ts, status))
        directory.remember(self.db, room, mid, ts, [uri(i) for i in range(count)], preview_only=preview)
        return speaker

    def test_next_model_turn_once_preserves_current_images_and_preview(self):
        who = self.seed('10', age=600, count=2)
        self.fx.add(1, '...')
        self.fx.run_all()
        self.assertFalse(self.calls)
        _, ctx, images = self.turn(2, image(file=uri(2)))
        self.assertEqual(images, [uri(2), uri(), uri(1)])
        self.assertEqual(ctx['original_count'], 1)
        note, = ctx['recovered_images']
        self.assertEqual(note['speaker'], who)
        self.assertEqual(note['image_indices'], [2, 3])
        self.assertIn('已加载', note['note'])
        self.assertFalse(self.turn(3)[2])
        self.assertEqual(self.db.execute('SELECT idx FROM display_media WHERE idx>=10 ORDER BY idx').fetchall(),
                         [(10,), (11,)])

    def test_answer_then_background_repair_then_next_model_turn(self):
        self.fresh = []
        self.bot.send = self.fx.send
        def answer(*args):
            self.generate(*args)
            return dict(move='answer', text='测试结果')
        self.fx.engine.model.generate = answer
        self.assertFalse(self.turn(1, image(file='abc'))[2])
        self.assertEqual(len(self.fx.out), 1)
        later = flow.NOW + 10
        item, = media_repair.pending(self.db, flow.ROOM, later)
        fresh = dict(self.event, message=[image(url=ref('fresh'))])
        self.assertTrue(media_repair.recover(self.db, flow.BOT, item, fresh, lambda: True))
        self.fx.engine.model.generate = self.generate
        with patch.object(live, '_now', return_value=later):
            self.assertEqual(self.turn(2)[2], [uri()])
            live._init(self.db, flow.BOT)
            self.assertFalse(self.turn(3)[2])
        self.assertEqual(len(self.fx.out), 1)

    def test_retry_drops_withdrawn_preview(self):
        self.seed('10')
        self.fx.live.app.timeline = SimpleNamespace(withdrawn=lambda r, u, m: bool(self.calls) and m == '10')
        def retry(system, ctx, images, now):
            self.calls.append((system, ctx, images))
            return {} if len(self.calls)==1 else dict(move='pass', text='')
        self.fx.engine.model.generate = retry
        self.fx.add(1, [dict(type='at', data=dict(qq=flow.BOT)), dict(type='text', data=dict(text='?'))])
        self.fx.run_all()
        self.assertEqual([c[2] for c in self.calls], [[uri()], []])
        self.assertIn('recovered_images', self.calls[0][0])
        self.assertNotIn('recovered_images', self.calls[1][1])

    def test_room_age_answer_recall_and_preview_only(self):
        self.seed('10', age=601)
        self.seed('11', room='999')
        self.seed('12', status='silent')
        self.seed('13', preview=False)
        self.seed('14')
        self.fx.live.app.timeline = SimpleNamespace(withdrawn=lambda r, u, m: m == '14')
        self.assertFalse(self.turn(1)[2])

    def test_complete_preview_set_waits_for_space_and_rejects_invalid_bytes(self):
        self.seed('10', count=2)
        self.seed('11')
        self.db.execute("UPDATE display_media SET body=? WHERE mid='11'", (b'x'*64,))
        current = [image(file=uri(i)) for i in (2, 3, 4)]
        self.assertEqual(self.turn(1, *current)[2], [uri(2), uri(3), uri(4)])
        self.assertEqual(self.turn(2)[2], [uri(), uri(1)])
        self.assertFalse(self.turn(3)[2])

    def test_missing_guidance_both_channels(self):
        self.fresh = []
        system, ctx, images = self.turn(1, image())
        self.assertIn('image', ctx['missing'])
        self.assertFalse(images)
        fx = inbox.TestInbox()
        self.addCleanup(fx.doCleanups)
        fx.setUp()
        fx.feed(body=[dict(type='text', data=dict(text='?')), image()])
        self.assertEqual(fx.calls[-1][1]['missing_images'], 1)
        for prompt in (system, fx.calls[-1][0]):
            self.assertIn('先回复文字', prompt)
            self.assertIn('简短说明一次', prompt)
            self.assertIn('不要反复', prompt)
