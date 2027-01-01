"""One bad moment must not end anything for good. Synthetic peers only."""
from contextlib import closing, suppress
import http.client
import json
from pathlib import Path
import queue
import re
import select
import socket
import sqlite3
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace as NS
from unittest import TestCase
from unittest.mock import patch

from luo import anthropic, api_profiles, bridge, directory, live, model, musing, names, onebot, public_reader, qq_broker, qq_policy, research, storage, timeline


BOT, ROOM, PEER = '1000001', '2000001', '1000002'


def fill(sock, far):
    """Leave no room to write. Windows takes one send of any size as long as there is some room."""
    limit = sock.gettimeout()
    sock.setblocking(False)
    # A fixed size keeps Windows from making more room later.
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 65536)
    far.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 65536)
    while select.select([], [sock], [], .3)[1]:
        with suppress(BlockingIOError):
            sock.send(bytes(65536))
    sock.settimeout(limit)


def frame(data, op=1, final=True):
    size = len(data)
    head = bytes([size]) if size < 126 else b'\x7e'+size.to_bytes(2,'big') if size < 65536 else b'\x7f'+size.to_bytes(8,'big')
    return bytes([final << 7 | op])+head+data


class Reader:
    def __init__(self, data):
        self.data, self.stop = memoryview(data), threading.Event()

    def take(self, n):
        if not self.data:
            self.stop.set()
            raise EOFError
        out, self.data = bytes(self.data[:n]), self.data[n:]
        return out


class Connection(TestCase):
    def setUp(self):
        from pair_transport import use_pairs
        use_pairs(self)

    def run_with(self, *outcomes):
        """What each connection attempt ends with. Returns the attempts made and the states shown."""
        halt, states, tries = threading.Event(), [], []
        wire = onebot.OneBot('ws://127.0.0.1:1/', 'token', BOT, ['2000001'], lambda e: None, halt, states.append)

        def read(_):
            tries.append(1)
            outcome = outcomes[len(tries)-1]
            if outcome is None:
                halt.set()
                return
            raise outcome
        with (patch.object(onebot.socket, 'create_connection', side_effect=lambda *a, **k: socket.socket()),
              patch.object(wire, '_read', read), patch.object(halt, 'wait', lambda seconds: False)):
            wire.run()
        return len(tries), states

    def test_a_gateway_that_is_not_ready_is_asked_again(self):
        for code in ('identity_unverified', 'invalid_handshake', 'overflow', 'invalid_frame'):
            with self.subTest(code=code):
                tries, states = self.run_with(bridge.BridgeError(code), bridge.BridgeError(code), None)
                self.assertEqual(tries, 3)
                self.assertIn(code, states)

    def test_a_wrong_account_or_key_still_stops(self):
        for code in ('identity_mismatch', 'unauthorized'):
            with self.subTest(code=code):
                tries, states = self.run_with(bridge.BridgeError(code), None)
                self.assertEqual(tries, 1)
                self.assertIn(code, states)

    def test_no_account_yet_is_not_a_wrong_account(self):
        for user, code in ((0, 'identity_unverified'), ('', 'identity_unverified'), (1000009, 'identity_mismatch')):
            for packet in (lambda echo: dict(self_id=user, post_type='meta_event'),
                           lambda echo: dict(status='ok', retcode=0, echo=echo, data=dict(user_id=user))):
                with self.subTest(user=user):
                    sent = []
                    wire = onebot.OneBot('ws://127.0.0.1:1/', 'token', BOT, ['2000001'], lambda e: None,
                                         threading.Event(), lambda s: None)
                    link = NS(deadline=0, sendall=sent.append, lock=threading.RLock())
                    with (patch.object(bridge, '_handshake'), patch.object(onebot.secrets, 'token_hex', return_value='e'),
                          patch.object(bridge, '_events', side_effect=lambda *a, **k: iter([packet('e')])),
                          self.assertRaisesRegex(bridge.BridgeError, code)):
                        wire._read(link)

    def test_a_local_clock_that_is_behind_loses_no_message(self):
        now = int(time.time())
        for ahead, heard in ((0, True), (17, True), (400, True), (3600, False)):
            with self.subTest(ahead=ahead):
                got = []
                wire = onebot.OneBot('ws://127.0.0.1:1/', 'token', BOT, ['2000001'], got.append,
                                     threading.Event(), lambda s: None)
                link = NS(deadline=0, since=now, closed=False, sendall=lambda data: None, lock=threading.RLock(), references={}, files={})
                packets = [dict(status='ok', retcode=0, echo='e', data=dict(user_id=int(BOT))),
                           dict(post_type='message', message_type='group', sub_type='normal', self_id=int(BOT),
                                group_id=2000001, user_id=101, message_id=5, time=now+ahead, sender=dict(user_id=101),
                                message=[dict(type='text', data=dict(text='在吗'))])]
                with (patch.object(bridge, '_handshake'), patch.object(onebot.secrets, 'token_hex', return_value='e'),
                      patch.object(wire, '_refresh_qq_faces', lambda: None),
                      patch.object(bridge, '_events', side_effect=lambda *a, **k: iter(packets))):
                    wire._read(link)
                self.assertEqual(len(got), heard)
                self.assertTrue(all(event['time'] <= int(time.time()) for event in got))

    def test_recalls_during_verification_precede_catchup_and_reply(self):
        now = int(time.time())
        order = []
        with tempfile.TemporaryDirectory() as home:
            bot = onebot.OneBot('ws://127.0.0.1:1/', 'token', BOT, [ROOM],
                               lambda e: None,
                               threading.Event(), lambda s: None)
            app = NS(bot=BOT, rooms=[ROOM], home=Path(home), live_allowed=lambda r: True,
                     private_allowed=lambda u: True, inbox=NS(contacts={PEER: {}}))
            bot.timeline = timeline.Timeline(app)
            log = bot.timeline
            self.addCleanup(log.clips.clear)
            def receive(event):
                if event.get('_notice'):
                    order.append(('notice', event['_notice']))
                elif not log.withdrawn(ROOM, None, event['message_id']):
                    order.append(('message', event['message_id']))
            bot.on_message = receive
            bot.catchup = NS(start=lambda wire: order.append(
                ('catchup', log.withdrawn(ROOM, None, '5'), log.is_recalled(PEER, '6'))))
            wire = NS(deadline=0, since=now, closed=False, sendall=lambda data: None,
                      lock=threading.RLock(), references={}, files={})
            message = dict(post_type='message', message_type='group', group_id=ROOM,
                           self_id=BOT, user_id=PEER, message_id='5', time=now, message='在吗')
            recall = dict(post_type='notice', notice_type='group_recall', group_id=ROOM,
                          self_id=BOT, user_id=PEER, message_id='5', time=now)
            private = dict(recall, notice_type='friend_recall', message_id='6')
            private.pop('group_id')
            packets = [message, recall, dict(message, message_id='7'), private,
                       dict(status='ok', retcode=0, echo='e', data=dict(user_id=BOT))]
            with (patch.object(bridge, '_handshake'), patch.object(onebot.secrets, 'token_hex', return_value='e'),
                  patch.object(bot, '_refresh_qq_faces'), patch.object(bridge, '_events', return_value=iter(packets))):
                bot._read(wire)
            self.assertEqual(order, [('notice', 'recall'), ('message', '7'), ('catchup', True, True)])
            restored = timeline.Timeline(app)
            self.addCleanup(restored.clips.clear)
            self.assertTrue(restored.withdrawn(ROOM, None, '5'))
            self.assertTrue(restored.is_recalled(PEER, '6'))

    def test_a_poke_arrives_with_its_words(self):
        # SnowLuma puts the words of a poke in `action`, the field that marks a reply to a call everywhere else.
        now = int(time.time())
        got = []
        with tempfile.TemporaryDirectory() as home:
            bot = onebot.OneBot('ws://127.0.0.1:1/', 'token', BOT, [ROOM], got.append, threading.Event(), lambda s: None)
            app = NS(bot=BOT, rooms=[ROOM], home=Path(home), live_allowed=lambda r: True,
                     private_allowed=lambda u: True, inbox=NS(contacts={PEER: {}}))
            log = bot.timeline = timeline.Timeline(app)
            self.addCleanup(log.clips.clear)
            friend = []
            bot.inbox = app.inbox
            bot._incoming_friend = lambda wire, event: friend.append(event) or True
            wire = NS(deadline=0, since=now, closed=False, sendall=lambda data: None,
                      lock=threading.RLock(), references={}, files={})
            poke = dict(post_type='notice', notice_type='notify', sub_type='poke', group_id=int(ROOM), self_id=int(BOT),
                        user_id=int(PEER), target_id=int(BOT), time=now, action='拍了拍', suffix='的脑袋', action_img_url='')
            private = dict(poke, sender_id=int(PEER), action='戳了戳', suffix='')
            private.pop('group_id')
            packets = [dict(status='ok', retcode=0, echo='e', data=dict(user_id=int(BOT))),
                       poke, dict(poke, user_id=int(PEER)+1, target_id=int(PEER), suffix='<b>x</b>'),
                       dict(poke, notice_type='group_card', sub_type=''),
                       private, dict(private, sender_id=int(BOT), target_id=int(PEER))]
            with (patch.object(bridge, '_handshake'), patch.object(onebot.secrets, 'token_hex', return_value='e'),
                  patch.object(bot, '_refresh_qq_faces'), patch.object(bridge, '_events', return_value=iter(packets))):
                bot._read(wire)
            self.assertEqual([(e['_notice'], str(e['user_id']), e['message'][0]['data']['text']) for e in got],
                             [('poke', PEER, '[拍了拍你的脑袋]')])
            self.assertEqual([e['message'][0]['data']['text'] for e in friend], ['[戳了戳你]'])
            lines = []
            log.enrich(timeline.channel(ROOM, None), lines, {}, False)
            self.assertEqual(sorted(x['parts'][0]['label'] for x in lines),
                             ['群成员 拍了拍 大肥鱼的脑袋', '群成员 拍了拍 群成员'])
            alone = []
            log.enrich(timeline.channel(None, PEER), alone, {}, True)
            self.assertEqual(sorted(x['parts'][0]['label'] for x in alone), ['大肥鱼 戳了戳 对方', '对方 戳了戳 大肥鱼'])

    def wire(self):
        near, far = socket.socketpair()
        self.addCleanup(near.close)
        self.addCleanup(far.close)
        near.settimeout(.4)
        wire = onebot._Wire(near, threading.Event())
        wire.out = near.dup()
        self.addCleanup(wire.out.close)
        wire.out.settimeout(onebot.WRITE_TIMEOUT)
        return wire, far

    def test_a_picture_survives_a_pause_of_the_receiver(self):
        wire, far = self.wire()
        data, got = b'\x82'+bytes(range(256))*6000, bytearray()

        def slow():
            time.sleep(.7)
            while len(got) < len(data):
                got.extend(far.recv(1 << 20))
        reader = threading.Thread(target=slow, daemon=True)
        reader.start()
        wire.sendall(data)
        reader.join(5)
        self.assertEqual(bytes(got), data)

    def test_the_running_connection_gives_a_picture_that_time(self):
        near, far = socket.socketpair()
        self.addCleanup(far.close)
        halt, data, got, limits = threading.Event(), b'\x82'+bytes(3 << 20), bytearray(), []
        wire = onebot.OneBot('ws://127.0.0.1:1/', 'token', BOT, ['2000001'], lambda e: None, halt, lambda s: None)

        def slow():
            time.sleep(.7)
            while len(got) < len(data) and (part := far.recv(1 << 20)):
                got.extend(part)

        def read(link):
            reader = threading.Thread(target=slow, daemon=True)
            reader.start()
            try:
                link.sendall(data)
                reader.join(5)
                limits.append(link.sock.gettimeout())
            finally:
                halt.set()
        with patch.object(onebot.socket, 'create_connection', return_value=near), patch.object(wire, '_read', read):
            wire.run()
        self.assertEqual((len(got), limits), (len(data), [.4]))  # Reading still looks up every 0.4 s.

    def test_a_receiver_that_never_reads_is_given_up(self):
        with patch.object(onebot, 'WRITE_TIMEOUT', .1):
            wire, far = self.wire()
        fill(wire.out, far)
        with self.assertRaises(TimeoutError):
            wire.sendall(b'\x82'+bytes(8 << 20))

    def test_dropping_the_line_ends_a_write_that_waits(self):
        wire, far = self.wire()
        fill(wire.out, far)
        threading.Timer(.2, wire.drop).start()
        began = time.monotonic()
        with self.assertRaises(OSError):
            wire.sendall(b'\x82'+bytes(8 << 20))
        self.assertLess(time.monotonic()-began, 3)

    def test_a_waiting_write_does_not_hold_up_the_next_connection(self):
        near, far = socket.socketpair()
        self.addCleanup(far.close)
        fill(near, far)
        halt, writing, ended = threading.Event(), threading.Event(), []
        wire = onebot.OneBot('ws://127.0.0.1:1/', 'token', BOT, ['2000001'], lambda e: None, halt, lambda s: None)

        def read(link):
            def send():
                with link.lock:
                    writing.set()
                    try:
                        link.sendall(b'\x82'+bytes(8 << 20))
                    except OSError:
                        pass
            threading.Thread(target=send, daemon=True).start()
            writing.wait(5)
            time.sleep(.2)
            ended.append(time.monotonic())
            halt.set()
            raise EOFError
        with patch.object(onebot.socket, 'create_connection', return_value=near), patch.object(wire, '_read', read):
            wire.run()
        self.assertLess(time.monotonic()-ended[0], 3)

    def test_masked_frames_read_back(self):
        for n in (0, 1, 5, 125, 126, 70001):
            data = bytes(i*7 % 256 for i in range(n))
            out = onebot._frame(data)
            start = 2+(0 if n < 126 else 2 if n < 65536 else 8)
            key, body = out[start:start+4], out[start+4:]
            self.assertEqual(bytes(v ^ key[i % 4] for i, v in enumerate(body)), data)

    def test_an_oversized_reply_costs_only_itself(self):
        big = b'{"echo":"big","data":"'+b'x'*3000+b'"}'
        for parts in (frame(big), frame(big[:100], final=False)+frame(big[100:], op=0)):
            reader = Reader(parts+frame(b'{"echo":"next"}'))
            found = []
            with self.assertRaises(EOFError):
                for packet in bridge._events(reader, envelope_limit=2000):
                    found.append(packet)
            self.assertEqual([p['echo'] for p in found if p], ['next'])
        with patch.object(bridge, 'DISCARD_LIMIT', 2500), self.assertRaisesRegex(bridge.BridgeError, 'overflow'):
            list(bridge._events(Reader(frame(big)), envelope_limit=2000))

    def test_half_an_emoji_does_not_spoil_a_packet(self):
        packet = bridge._json(b'{"card":"a\\ud83d","text":"\\ud83d\\ude00"}')
        self.assertEqual(packet['text'], '\U0001f600')
        bridge._encode(packet)


def sent(data):
    """The request inside a masked client frame."""
    at = {126: 4, 127: 10}.get(data[1] & 127, 2)
    key = data[at:at+4]
    return json.loads(bytes(b ^ key[i % 4] for i, b in enumerate(data[at+4:])))


class Line(TestCase):
    """One live connection. The far end is this test: ``answer`` gets each request and returns its reply, or None."""
    def setUp(self):
        self.answer = lambda request: dict(data=None)
        self.packets, self.asked, self.states, self.heard = queue.Queue(), [], [], []
        self.halt = threading.Event()
        self.bot = onebot.OneBot('ws://127.0.0.1:1/', 'token', BOT, [ROOM], self.heard.append, self.halt, self.states.append)
        self.enterContext(patch.object(bridge, '_handshake'))
        self.enterContext(patch.object(bridge, '_events', lambda *a, **k: iter(self.packets.get, None)))
        self.enterContext(patch.object(onebot.qq_faces, 'stale', return_value=False))
        self.reader = threading.Thread(target=lambda: self.bot._read(onebot._Wire(NS(sendall=self.take, shutdown=lambda _: None), self.halt)))
        self.reader.start()
        self.addCleanup(self.reader.join, 5)
        self.addCleanup(self.packets.put, None)
        self.addCleanup(self.halt.set)
        self.until(lambda: self.bot.connected)

    def take(self, data):
        request = sent(data)
        if request['action'] == 'get_login_info':
            reply = dict(data=dict(user_id=int(BOT)))
        else:
            self.asked.append(request['action'])
            reply = self.answer(request)
        if reply is not None:
            self.packets.put(dict(dict(status='ok', retcode=0, echo=request['echo']), **reply))

    def until(self, ready):
        end = time.monotonic()+5
        while not ready():
            self.assertLess(time.monotonic(), end)
            time.sleep(.005)

    def read(self, *packets):
        for packet in packets:
            self.packets.put(bridge._json(json.dumps(packet).encode()))
        self.until(self.packets.empty)
        # The reader is done with the last one once it has answered this.
        self.assertEqual(self.ask('get_group_list'), None)

    def ask(self, action, extension=False):
        return self.bot._admin_call(action, ROOM, {}, lambda: True, extension=extension)

    def event(self, mid, message='在吗', **more):
        return dict(dict(post_type='message', message_type='group', sub_type='normal', self_id=int(BOT), group_id=int(ROOM),
                         user_id=int(PEER), message_id=mid, time=int(time.time()), message=message,
                         sender=dict(user_id=int(PEER), nickname='合成昵称')), **more)

    def recall(self, mid, **more):
        return dict(dict(post_type='notice', notice_type='group_recall', self_id=int(BOT), group_id=int(ROOM), user_id=int(PEER),
                         operator_id=int(PEER), message_id=mid, time=int(time.time())), **more)

    def app(self, **more):
        """A home with a chat database, and the page's record of what was shown."""
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        home = Path(tmp.name)
        app = NS(**dict(dict(home=home, path=home/'chat.sqlite', bot=BOT, rooms=(ROOM,), july='', transport=self.bot, inbox=None,
                             moderator=None, live_allowed=lambda room: True, controls={}), **more))
        with closing(storage.connect(app.path)) as db, db:
            live._init(db, BOT)
        app.timeline = self.bot.timeline = timeline.Timeline(app)
        return app

    def broker(self, app):
        broker = qq_broker.Broker(NS(app=app))
        context = qq_policy.Context(kind='group', room=ROOM, peer=PEER, message='5', bot=BOT)
        return broker, lambda action, **params: broker.execute(action, params, context)

    def together(self, *calls):
        """Start the calls one shortly after the other. Returns their results in that order."""
        found, threads = {}, []
        for i, call in enumerate(calls):
            threads.append(threading.Thread(target=lambda i=i, call=call: found.update({i: call()})))
            threads[-1].start()
            time.sleep(.05)
        for thread in threads:
            thread.join(10)
        return [found.get(i) for i in range(len(calls))]

    def test_an_action_that_takes_six_seconds_is_reported_as_done(self):
        class SixSeconds(threading.Event):
            def wait(self, timeout=None):
                return timeout >= 6 and super().wait(5)
        plain = onebot._Receipt

        def receipt(room):
            made = plain(room)
            made.ready = SixSeconds()
            return made
        self.answer = lambda request: dict(data=dict(done=True))
        with patch.object(onebot, '_Receipt', receipt):
            for action in ('send_group_msg', 'get_group_member_list', 'get_msg_emoji_likes', 'set_group_name', 'upload_group_file'):
                self.assertEqual(self.ask(action, extension=True), dict(done=True), action)
            # Checks inside a turn, the card and a gesture may not hold it up that long.
            for action, extension in (('get_group_member_info', False), ('set_msg_emoji_like', True), ('group_poke', True)):
                with self.assertRaises(TimeoutError, msg=action):
                    self.ask(action, extension=extension)
        self.assertEqual(onebot._admin_wait('send_packet', True), 5)

    def test_a_gesture_does_not_wait_long_behind_a_slow_request(self):
        clock, slow = [time.monotonic()], onebot._Receipt(ROOM)

        def wait(timeout):
            clock[0] += timeout
        slow.ready = NS(wait=wait, set=lambda: None, is_set=lambda: False)
        self.bot._current.extension_pending = slow
        with patch.object(onebot.time, 'monotonic', lambda: clock[0]):
            for action, seconds in (('set_msg_emoji_like', 5), ('group_poke', 5), ('get_group_info', onebot.ADMIN_WAIT)):
                began = clock[0]
                with self.assertRaisesRegex(ValueError, 'busy'):
                    self.ask(action, extension=True)
                self.assertAlmostEqual(clock[0]-began, seconds, places=3, msg=action)
        self.assertFalse(self.asked)

    def later(self, seconds=.3, **data):
        """Answer every request a moment later, like a gateway that is busy with another one."""
        def answer(request):
            reply = dict(status='ok', retcode=0, echo=request['echo'], data=dict(data, message_id=request['params'].get('message_id')))
            threading.Timer(seconds, self.packets.put, [reply]).start()
        self.answer = answer

    def test_two_conversations_that_ask_at_once_both_get_their_answer(self):
        app = self.app()
        self.later(group_id=int(ROOM), user_id=int(PEER), role='member')
        asks = [lambda: self.ask('get_group_member_info', extension=True)['role']]*3
        self.assertEqual(self.together(*asks), ['member']*3)
        member = lambda: research.scope_ok(app, ROOM, PEER, lambda: True)
        self.assertEqual(self.together(member, member), [True, True])

    def test_several_pictures_wait_for_each_other(self):
        self.later(group_id=int(ROOM))
        until = time.monotonic()+8
        reads = [lambda n=n: (self.bot.thumbnail_message(ROOM, str(n), until=until if n != 2 else None) or {}).get('message_id')
                 for n in range(1, 5)]
        self.assertEqual(self.together(*reads), [1, 2, 3, 4])

    def test_a_group_picture_waits_for_the_one_before_it(self):
        def answer(request):
            reply = dict(status='ok', retcode=0, echo=request['echo'], data=dict(file=request['params']['file']))
            threading.Timer(.2, self.packets.put, [reply]).start()
        self.answer = answer
        wire = self.bot._current
        for n in range(3):
            wire.files[ROOM, f'pic{n}.jpg'] = time.monotonic()+60
        with patch.object(onebot, '_image', lambda packet, room, bot: packet['data']['file'].encode()):
            found = self.together(*(lambda n=n: self.bot.resolve_image(ROOM, f'pic{n}.jpg') for n in range(3)))
        self.assertEqual(found, [b'pic0.jpg', b'pic1.jpg', b'pic2.jpg'])

    def test_a_refusal_is_told_as_one_and_may_be_tried_again(self):
        broker, run = self.broker(self.app())
        no = dict(status='failed', retcode=1400, data=None, wording='not an administrator')
        self.answer = lambda request: no
        self.assertEqual([run('send_group_msg', message='合成')['status'] for _ in range(2)], ['failed']*2)
        self.assertNotIn('unknown', [r['status'] for r in broker.snapshot()['receipts']])
        # These may have had an effect all the same.
        for reply in (dict(no, wording='Request timed out'), dict(no, retcode=1), dict(no, status='async'), dict(no, data=dict(message_id=7))):
            self.answer = lambda request: reply
            words = '第%d句' % len(self.asked)
            self.assertEqual([run('send_group_msg', message=words)['status'] for _ in range(2)], ['unknown', 'duplicate'], reply)

    def test_a_locked_database_is_an_answer_and_not_a_crash(self):
        app = self.app()
        _, run = self.broker(app)
        self.answer = lambda request: dict(data=dict(message_id=123, message_type='group', group_id=int(ROOM)))
        self.assertEqual(run('get_msg', message_id=123)['status'], 'ok')
        with patch('luo.qq_scope.storage.connect', side_effect=sqlite3.OperationalError('database is locked')):
            self.assertEqual(run('get_msg', message_id=123)['status'], 'ok')

    def test_a_late_recall_still_takes_the_text_away(self):
        app, now = self.app(), int(time.time())
        with closing(storage.connect(app.path)) as db, db:
            db.executemany("INSERT INTO lines(room,mid,ts,speaker,side,body,kind) VALUES(?,?,?,'p1','human','合成内容','listen')",
                           [(ROOM, mid, now-90000) for mid in ('11', '12', '13')])
        late = [self.recall(11, time=now-90), self.recall(12, time=now-90000),
                self.recall(13, time=now-90, notice_type='notify', sub_type='poke', target_id=int(BOT))]
        self.read(*late)
        with closing(storage.connect(app.path)) as db:
            texts = dict(db.execute('SELECT mid,body FROM lines'))
        self.assertEqual(texts, {'11': '', '12': '合成内容', '13': '合成内容'})
        self.assertTrue(timeline.Timeline(app).withdrawn(ROOM, None, '11'))
        # Nobody gets an answer to something that old, and an old poke is not shown either.
        self.assertFalse(self.heard)
        self.assertEqual([row['parts'][0]['kind'] for row in app.timeline.rows.values() if row.get('parts')], ['recall'])
        self.read(self.recall(14))
        self.assertEqual([e['_notice'] for e in self.heard], ['recall'])

    def test_a_card_cut_inside_an_emoji_does_not_stop_the_record(self):
        app = self.app()
        inner = dict(app='x', prompt='合成标题\ud83d')
        for mid, card in ((21, dict(type='json', data=dict(data=json.dumps(inner)))), (22, dict(type='share', data=dict(title=inner['prompt'])))):
            self.read(self.event(mid, [card]), self.event(mid+100), self.recall(mid+100))
            again = timeline.Timeline(app)
            self.assertTrue(again.withdrawn(ROOM, None, str(mid+100)))
            shown = again.rows[timeline.key(timeline.channel(ROOM, None), mid)]['parts'][0]['detail']
            self.assertEqual(shown, '合成标题?')

    def test_half_an_emoji_costs_neither_the_message_nor_the_member_list(self):
        self.read(self.event(31, '你好\ud83d', sender=dict(user_id=int(PEER), card='阿青\ud83d', nickname='青')))
        event = self.heard[0]
        with closing(sqlite3.connect(':memory:')) as db:
            db.execute('CREATE TABLE display_names(room,uid,name)')
            db.execute('INSERT INTO display_names VALUES(?,?,?)', (ROOM, PEER, directory.clean(event['_display'])))
        self.assertEqual(names.clean(event['_display']), '阿青')
        _, run = self.broker(self.app())
        members = json.dumps([dict(user_id=int(PEER), nickname='青\ud83d', card='')]).encode()
        self.answer = lambda request: dict(data=bridge._json(members))
        self.assertEqual(run('get_group_member_list')['status'], 'ok')

    def test_a_clock_that_was_ahead_and_is_set_right_loses_nothing(self):
        self.bot._current.since += 120
        self.read(self.event(41))
        self.assertEqual([e['message_id'] for e in self.heard], ['41'])

    def test_a_wrong_clock_is_said(self):
        clock = [float(int(time.monotonic())+1)]  # Whole seconds: five steps of 15 are then exactly a minute apart.
        with patch.object(onebot.time, 'monotonic', lambda: clock[0]):
            old = int(time.time())-300
            # What was missed while the line was down comes at once.
            self.read(*(self.event(mid, time=old) for mid in range(1, 9)), self.event(50))
            self.assertEqual(len(self.heard), 1)
            self.read(self.event(51, time=old))
            clock[0] += 61
            self.read(self.event(52, time=old), self.event(53))  # Two stragglers prove nothing either.
            for mid in range(54, 60):  # A recall that comes late says nothing about the clock.
                clock[0] += 15
                self.read(self.recall(mid, time=old))
            for mid in range(60, 65):
                self.assertNotIn('clock_wrong', self.states)
                clock[0] += 15
                self.read(self.event(mid, time=old))
            self.assertEqual(self.states[-1], 'clock_wrong')
            self.read(self.event(70))
            self.assertEqual(self.states[-1], 'connected')
        self.assertEqual(self.states.count('clock_wrong'), 1)


class Reading(TestCase):
    def test_numbers_she_came_to_read_stay(self):
        text = '该机将于 2026-01-05 20:00 开售，售价 4999-6999 元，上代在 2024-2025 年卖出，比分 3-2 1-0 2-2 4-1'
        clean = public_reader._clean(text, 3000)
        for part in ('2026-01-05 20:00', '4999-6999', '2024-2025', '3-2 1-0 2-2 4-1'):
            self.assertIn(part, clean)

    def test_phone_numbers_still_go(self):
        for number in ('12345678901', '138 0013 8000', '138-0013-8000', '+86 13800138000', '010-88886666',
                       '(021)88886666', '+1 (415) 555-0100'):
            self.assertFalse(any(c.isdigit() for c in public_reader._clean('电话 '+number+' 找他', 3000)), number)


class Effort(TestCase):
    def test_only_models_that_accept_it_get_an_effort_setting(self):
        for name in ('claude-haiku-4-5', 'claude-sonnet-4-5-20250929', 'claude-3-7-sonnet-20250219', 'claude-sonnet-4-20250514', 'claude-opus-4-1',
                     'claude-opus-4-1-20250805'):
            self.assertTrue(anthropic._NO_EFFORT.match(name), name)
        for name in (anthropic.DEFAULT_MODEL, 'claude-haiku-5-5', 'claude-opus-4-5', 'claude-opus-5-6', 'claude-sonnet-4-6'):
            self.assertFalse(anthropic._NO_EFFORT.match(name), name)

    def test_the_gateway_uses_the_same_rule(self):
        gateway = (Path(__file__).resolve().parents[1] / 'web/plan.mjs').read_text('utf-8')
        self.assertEqual(re.search(r'noEffort=/\^(.+)/;', gateway).group(1), anthropic._NO_EFFORT.pattern)

    def test_the_request_carries_it_only_then(self):
        db = sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        for name, effort in ((anthropic.DEFAULT_MODEL, dict(effort='medium')), ('claude-haiku-4-5', None)):
            client = anthropic.ClaudeModel(db, env=dict(LUO_ALLOW_REMOTE='1', ANTHROPIC_API_KEY='k', LUO_CLAUDE_MODEL=name))
            self.assertEqual(json.loads(client._request('s', {}, [])[0]).get('output_config'), effort)


class Provider(TestCase):
    """The routes that work without the gateway, against a provider on this machine."""
    def setUp(self):
        self.asked, self.answer, self.pause = [], None, 0
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args): pass

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
                owner.asked.append((self.path, body))
                status, reply = owner.answer(body)
                data = json.dumps(reply).encode()
                self.send_response(status)
                self.send_header('Content-Length', str(len(data)))
                self.end_headers()
                if owner.pause:  # a first piece, then silence
                    time.sleep(owner.pause)
                    self.wfile.write(data[:5])
                    self.wfile.flush()
                    owner.quiet.wait(5)
                    return
                self.wfile.write(data)
        self.quiet = threading.Event()
        from pair_transport import use_pairs
        use_pairs(self)
        self.server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.server.daemon_threads = True
        self.addCleanup(self.server.server_close)
        threading.Thread(target=self.server.serve_forever, kwargs=dict(poll_interval=.01), daemon=True).start()
        self.addCleanup(self.server.shutdown)
        self.addCleanup(self.quiet.set)
        self.db = sqlite3.connect(':memory:')
        self.addCleanup(self.db.close)
        self.enterContext(patch.object(api_profiles, '_no_format', set()))

    def client(self, style='chat', **route):
        route = dict(id='a'*32, base=f'http://127.0.0.1:{self.server.server_port}/v1', model='m', style=style) | route
        env = dict(LUO_ALLOW_REMOTE='1', LUO_BASE_URL='https://api.openai.com/v1', LUO_MODEL='m')
        return api_profiles.PaidModel(NS(meter=self.db), env, selection=(route, 'vendor-key-1'))

    @staticmethod
    def reply(style, text, cut=False):
        if style == 'chat':
            return dict(choices=[dict(finish_reason='length' if cut else 'stop', message=dict(role='assistant', content=text))],
                        usage=dict(prompt_tokens=50, completion_tokens=9, total_tokens=59, prompt_tokens_details=dict(cached_tokens=40)))
        if style == 'responses':
            return dict(status='incomplete' if cut else 'completed', output_text=text,
                        incomplete_details=dict(reason='max_output_tokens') if cut else None,
                        usage=dict(input_tokens=50, output_tokens=9, total_tokens=59, input_tokens_details=dict(cached_tokens=40)))
        return dict(type='message', role='assistant', content=[dict(type='text', text=text)], stop_reason='max_tokens' if cut else 'end_turn',
                    usage=dict(input_tokens=10, cache_read_input_tokens=40, output_tokens=9))

    def test_a_provider_without_json_mode_is_asked_once_more_and_remembered(self):
        for style, field in (('chat', 'response_format'), ('responses', 'text')):
            with self.subTest(style=style):
                self.asked.clear()
                self.answer = lambda body: ((400, dict(error=dict(message="'response_format' of type 'json_object' is not supported")))
                                            if field in body else (200, self.reply(style, '{"say":["好"]}')))
                client = self.client(style, model=style)
                for total in (2, 3):
                    self.assertEqual(client.generate('s', {}, [], 1), dict(say=['好']))
                    self.assertEqual([field in body for _, body in self.asked], [True, False, False][:total])
        usage = client.usage(1)
        self.assertEqual((usage['calls'], usage['failures'], usage['charged_tokens'], usage['cached_tokens']), (4, 0, 4*59, 4*40))

    def test_models_that_think_at_length_are_told_to_be_brief(self):
        cases = json.loads((Path(__file__).parent/'fixtures'/'thinking_models.json').read_text(encoding='utf-8'))
        plain = dict(messages=[dict(role='system', content='s'), dict(role='user', content='u')], max_tokens=1536, stream=False)
        for base, name, extra in cases:
            with self.subTest(model=name, base=base):
                route = dict(id='a'*32, base=base, model=name, style='chat')
                self.assertEqual(api_profiles.thinking(route), extra)
                self.assertTrue(api_profiles.model_id(name))
                self.assertEqual(api_profiles.base_url(base), base)
                cap = 'max_completion_tokens' if 'xiaomimimo' in base else 'max_tokens'
                sent = api_profiles._paid_request(dict(plain), route)
                self.assertEqual(sent, {**{k: v for k, v in plain.items() if k != 'max_tokens'}, 'model': name, cap: 1536, **(extra or {})})
                # Work on her own tools keeps the usual depth.
                self.assertEqual(api_profiles._paid_request(dict(plain), route, long=True, multi=True).keys() & (extra or {}).keys(), set())

    def test_any_other_refusal_is_final(self):
        self.answer = lambda body: (400, dict(error=dict(message='context length exceeded')))
        with self.assertRaisesRegex(model.ModelError, 'http_400'):
            self.client().generate('s', {}, [], 1)
        self.assertEqual(len(self.asked), 1)

    def test_the_object_is_found_inside_prose_a_fence_or_thoughts(self):
        cases = {'好的：\n```json\n{"say":["a}b"]}\n```\n以上。': dict(say=['a}b']), '<think>{"say":[]}</think>\n{"say":["x"]}': dict(say=['x']),
                 '结果 {坏} 是 {"say":[{"a":1}]}，完': dict(say=[{'a': 1}]), '{"say":["```{}```"]}': dict(say=['```{}```'])}
        for text, wanted in cases.items():
            for style in ('chat', 'responses', 'messages'):
                with self.subTest(text=text, style=style):
                    self.answer = lambda body: (200, self.reply(style, text))
                    self.assertEqual(self.client(style).generate('s', {}, [], 1), wanted)
        self.answer = lambda body: (200, self.reply('chat', '你好呀'))
        with self.assertRaisesRegex(model.ModelError, 'invalid_output'):
            self.client().generate('s', {}, [], 1)
        self.assertEqual(self.client().generate('输出{"move":"answer","text":""}', {}, [], 1), dict(move='answer', text='你好呀'))

    def test_the_thoughts_of_a_model_come_along(self):
        chat, claude, other = (self.reply(style, '{"say":["好"]}') for style in ('chat', 'messages', 'responses'))
        chat['choices'][0]['message']['reasoning_content'] = '先想想'
        claude['content'].insert(0, dict(type='thinking', thinking='先想想'))
        other['output'] = [dict(type='reasoning', content=[dict(type='reasoning_text', text='先想想')])]
        think = self.reply('chat', '<think>先想想</think>{"say":["好"]}')
        for style, answer in (('chat', chat), ('messages', claude), ('responses', other), ('chat', think)):
            with self.subTest(style=style):
                self.answer = lambda body: (200, answer)
                found = self.client(style).generate('s', {}, [], 1)
                self.assertEqual((found, musing.chain_of(found)), (dict(say=['好']), '先想想'))
                self.assertIs(type(found), dict)  # Many readers accept nothing else.
        chat['choices'][0]['message']['reasoning_content'] = 'vendor-key-1'
        self.answer = lambda body: (200, chat)
        self.assertEqual(musing.chain_of(self.client().generate('s', {}, [], 1)), '')

    def test_only_a_long_step_keeps_the_text_of_a_cut_reply(self):
        for style in ('chat', 'responses', 'messages'):
            with self.subTest(style=style):
                self.answer = lambda body: (200, self.reply(style, '{"tool":"write","args":{"a":{}', cut=True))
                client = self.client(style)
                self.assertEqual(model.complete(client, 's', 'text'), ('{"tool":"write","args":{"a":{}', 59))
                with self.assertRaisesRegex(model.ModelError, 'incomplete'):
                    client.generate('s', {}, [], 1)

    def test_a_step_that_only_thought_is_empty_and_not_a_broken_line(self):
        self.answer = lambda body: (200, self.reply('chat', None, cut=True))
        self.assertEqual(model.complete(self.client(), 's', 'text'), ('', 59))
        with self.assertRaisesRegex(model.ModelError, 'incomplete'):
            self.client().generate('s', {}, [], 1)

    def test_only_claude_itself_gets_an_effort_and_a_cache_mark(self):
        self.answer = lambda body: (200, self.reply('messages', '{}'))
        saved = self.client('messages')
        official = self.client('messages', model=anthropic.DEFAULT_MODEL)
        del official.selection[0]['id']
        for client, effort in ((saved, None), (official, dict(effort='medium'))):
            client.generate('固定', {}, [], 1)
            model.complete(client, '固定', 'text')
            (_, chat), (_, step) = self.asked[-2:]
            system = [dict(type='text', text='固定', cache_control=dict(type='ephemeral', ttl='1h'))] if effort else '固定'
            self.assertEqual((chat['system'], chat.get('output_config'), step.get('output_config')), (system, effort, effort))
            self.assertNotIn('cache_control', str(chat['messages']))  # used once, only a group thread is stored
            self.assertEqual(step['system'], [dict(type='text', text='固定', cache_control=dict(type='ephemeral'))] if effort else '固定')
            self.assertNotIn('cache_control', str(step['messages']))

    def test_claude_ends_at_its_deadline_and_reuses_the_instructions_of_a_long_step(self):
        client = anthropic.ClaudeModel(self.db, env=dict(LUO_ALLOW_REMOTE='1', ANTHROPIC_API_KEY='k', LUO_TIMEOUT='2'))
        client._connect = lambda address, timeout, source=None: socket.create_connection(self.server.server_address, timeout)
        self.answer = lambda body: (200, self.reply('messages', '{"ok":1}'))
        with patch.object(http.client, 'HTTPSConnection', http.client.HTTPConnection):
            self.assertEqual(client.generate('固定', {}, [], 1), dict(ok=1))
            self.assertEqual(model.complete(client, '固定', 'text'), ('{"ok":1}', 59))
            (path, chat), (_, step) = self.asked
            self.assertEqual((path, chat['system']), ('/v1/messages', [dict(type='text', text='固定', cache_control=dict(type='ephemeral', ttl='1h'))]))
            self.assertEqual(step['system'], [dict(type='text', text='固定', cache_control=dict(type='ephemeral'))])
            self.assertEqual(step['messages'], [dict(role='user', content='text')])
            self.pause = 1.7
            began = time.monotonic()
            with self.assertRaisesRegex(model.ModelError, 'timeout'):
                client.generate('固定', {}, [], 1)
            self.assertLess(time.monotonic()-began, 3)
