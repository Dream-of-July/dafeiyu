"""One bad moment must not end anything for good. Synthetic peers only."""
from contextlib import closing
import json
from pathlib import Path
import queue
import socket
import sqlite3
import tempfile
import threading
import time
from types import SimpleNamespace as NS
from unittest import TestCase
from unittest.mock import patch

from luo import anthropic, bridge, directory, live, names, onebot, public_reader, qq_broker, qq_policy, research, storage, timeline


BOT, ROOM, PEER = '1000001', '2000001', '1000002'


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
            wire, _ = self.wire()
        with self.assertRaises(TimeoutError):
            wire.sendall(b'\x82'+bytes(8 << 20))

    def test_dropping_the_line_ends_a_write_that_waits(self):
        wire, _ = self.wire()
        threading.Timer(.2, wire.drop).start()
        began = time.monotonic()
        with self.assertRaises(OSError):
            wire.sendall(b'\x82'+bytes(8 << 20))
        self.assertLess(time.monotonic()-began, 3)

    def test_a_waiting_write_does_not_hold_up_the_next_connection(self):
        near, far = socket.socketpair()
        self.addCleanup(far.close)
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
        clock = [time.monotonic()]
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
        for name in ('claude-haiku-4-5', 'claude-sonnet-4-5-20250929', 'claude-3-7-sonnet-20250219', 'claude-sonnet-4-20250514', 'claude-opus-4-1'):
            self.assertTrue(anthropic._NO_EFFORT.match(name), name)
        for name in (anthropic.DEFAULT_MODEL, 'claude-haiku-5-5', 'claude-opus-4-5', 'claude-opus-5-6', 'claude-sonnet-4-6'):
            self.assertFalse(anthropic._NO_EFFORT.match(name), name)
