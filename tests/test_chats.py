"""Disposable Studio homes, synthetic identities and in-memory OneBot frames only."""
from concurrent.futures import ThreadPoolExecutor
from email.message import Message
import hashlib
from io import BytesIO
import json
import os
import time
from pathlib import Path
import tempfile
import threading
import unittest
from types import SimpleNamespace as NS
from unittest.mock import Mock, call, patch

from private_permissions import assert_private_file, set_shared_read
from luo import chats, emoji_library, liveconfig, moderation, onebot, phones, private_inbox, qq_faces, selfupdate, studio
from test_private_media import frame

BOT, OWNER, PEER, EXTRA = ('99000000000000000' + str(i) for i in range(4))
OLD, KEPT, NEW = '81001', '81002', '81003'


def save(path, data):
    emoji_library._write(path, json.dumps(data).encode())


class Home(unittest.TestCase):
    def setUp(self):
        self.addCleanup(studio.owner_info.configure, studio.owner_info.name, studio.owner_info.pronoun)
        for attr in ('_path', '_cache'):
            self.enterContext(patch.object(qq_faces, attr, getattr(qq_faces, attr)))
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.choices = self.home / 'private-choices.json'
        self.live = self.home / 'live.json'
        self.binding = dict(enabled=True, send=True, old_sender_stopped=True, bot=BOT, owner=OWNER,
                            rooms=[OLD, KEPT], aliases={OLD:'旧群', KEPT:'保留别名'},
                            url='ws://127.0.0.1:1234', provider=dict(lane='local', consent=True,
                            base='http://127.0.0.1:1234/v1', model='fixture'))
        save(self.live, self.binding)
        directory = self.home / 'directory'
        directory.mkdir(mode=0o700)
        self.roster = directory / 'relationships.json'
        self.policy = self.home / 'moderation-policy.json'
        bound = dict(version=1, bot=BOT, owner=OWNER, rooms=[OLD, KEPT])
        save(self.roster, dict(bound, private_daily=60, contacts={OWNER:'本人', PEER:'联系人'}))
        save(self.policy, dict(bound, enabled=True, protected=[PEER], limits=moderation._CAP))
        self.catalog = self.home / 'emoji-library' / 'catalog.json'
        self.catalog.parent.mkdir(mode=0o700)
        save(self.catalog, dict(version=1, bot=BOT, rooms=[OLD, KEPT], collect=[OLD, KEPT],
                                autoRooms=[OLD, KEPT], protected=[], blocked=[], entries={}))
        self.app = None
        self.addCleanup(self.close)
        self.open()

    def close(self):
        if self.app:
            self.app.shutdown()
            self.app = None

    def open(self):
        # Build the real stores and gates. Only the private queue runs, with a fake model and socket.
        start = threading.Thread.start
        def local(thread):
            if thread.name == 'friend-inbox':
                start(thread)
        with patch.object(studio.Studio, '_open_dev'), patch.object(threading.Thread, 'start', local):
            self.app = app = studio.Studio(self.home)
        app.threads.clear()  # no background workers were started
        self.assertTrue(app.plan)
        app.updates = Mock()
        app.updates.on_probation.return_value = None
        app.updates.restart_now = app.updates.restart
        app.controls.update(mate=False, lookup='off')
        self.model = Mock(return_value=dict(move='pass'))
        app.inbox.pool = lambda: NS(generate=self.model)
        self.socket = Mock()
        self.wire = app.transport._current = onebot._Wire(self.socket, app.halt)
        self.wire.deadline = 0
        app.transport.generation = 1
        self.qq = app.transport._admin_call = Mock(return_value=[])
        return app

    def post(self, route, **payload):
        request = studio.Handler.__new__(studio.Handler)
        request.server = NS(studio=self.app, server_port=18765)
        request.path = '/api/' + route
        request.headers = Message()
        request.headers['Host'] = request._host()
        request.headers['Origin'] = 'http://' + request._host()
        request.headers['X-ALuo'] = self.app.csrf
        request.headers['Content-Type'] = 'application/json'
        data = studio.raw(payload)
        request.headers['Content-Length'] = str(len(data))
        request.rfile = BytesIO(data)
        request.send = Mock()
        request.handle_route(True)
        return request.send.call_args.args[0]

    def error(self, code, route, payload, reason=None):
        with self.assertRaises(studio.Problem) as exc:
            self.post(route, **payload)
        self.assertEqual(exc.exception.code, code)
        if reason:
            self.assertEqual(exc.exception.reason, reason)

    def incoming(self, uid=PEER, mid='1', body='示例', wait=True, nickname='临时联系人'):
        event = dict(post_type='message', message_type='private', sub_type='friend', time=int(time.time()),
                     self_id=BOT, user_id=uid, sender=dict(user_id=uid, nickname=nickname),
                     message_id=mid, message=body)
        self.wire.direct_event = event
        accepted = self.app.transport._incoming_friend(self.wire, event)
        if wait:
            self.app.inbox._q.join()
        return accepted

    def read_friends(self):
        return self.post('chat-choices', kind='friends')

    def identify(self, uid):
        return next(x for x in self.read_friends()['friends'] if x['tail'] == uid[-4:])['id']


class Bindings(Home):
    def change(self):
        self.close()
        save(self.live, dict(self.binding, rooms=[KEPT, NEW], aliases={KEPT:'保留别名'}))
        return self.open()

    def test_contacts_survive(self):
        self.assertTrue(self.app.private_allowed(PEER))
        app = self.change()
        self.assertTrue(app.inbox.binding_current())
        self.assertTrue(app.private_allowed(PEER))

    def test_pictures_stay_available_after_many_other_links(self):
        app, picture = self.app, lambda uid: hashlib.sha256(('u:'+uid).encode()).hexdigest()
        folder = app.directory.base/'avatars'
        folder.mkdir(mode=0o700, exist_ok=True)
        for uid in (OWNER, PEER, EXTRA):
            (folder/picture(uid)).write_bytes(b'fixture')
        self.close()
        app = self.open()
        self.incoming()
        self.qq.return_value = [dict(user_id=uid, nickname='朋友') for uid in (OWNER, PEER, EXTRA)]
        for ask in (lambda: [c['avatar'] for c in app.inbox.summary()['contacts']],
                    lambda: [f['avatar'] for f in self.read_friends()['friends']],
                    lambda: [app.chats.owner_summary()['avatar']]):
            for i in range(8193):
                app.directory.link(OLD, 'album', str(i))
            shown = ask()
            self.assertTrue(shown and all(shown), shown)
            self.assertEqual([url for url in shown if url.removeprefix('/media/') not in app.directory.links], [])

    def test_moderation_survives(self):
        self.assertTrue(self.app.moderator._intact())
        app = self.change()
        self.assertTrue(app.moderator._intact())
        self.assertTrue(app.moderator._base(NEW))
        self.assertFalse(app.moderator._base(OLD))
        self.assertIn(PEER, app.moderator._protected)

    def test_sticker_sources_name_the_owner_and_a_friend_without_a_name(self):
        from test_emoji_library import png
        self.app.album.keep('private:'+OWNER, png(), '猫咪', 10)
        self.app.album.keep('private:'+PEER, png(1), '小狗', 11)
        self.app.inbox.contacts[PEER]['name'] = ''
        names = {p['id']: p['name'] for p in self.post('album')['places']}
        self.assertEqual(names['private:'+OWNER], studio.owner_info.name)
        self.assertEqual(names['private:'+PEER], '好友')

    def test_album_without_room_and_orphan_sources(self):
        from test_emoji_library import png
        a=self.app.album
        key=a.keep('group:'+OLD,png(),'猫咪',10)
        self.assertEqual(a.keep('private:'+PEER,png(),'同一张',11),key)
        other=a.keep('private:'+EXTRA,png(1),'另一张',12)
        self.assertEqual(a.keep('private:'+PEER,png(1),'图片',13),other)
        a.review(other,'disabled')
        self.assertEqual(self.post('album')['places'][1]['name'],'旧群')
        app=self.change()
        page=self.post('album',state='approved',offset=0,**{'from':'private:'+PEER})
        self.assertEqual(page['total'],1)
        self.assertEqual((page['stats']['approved'],page['stats']['disabled']),(1,1))
        self.assertEqual(page['places'][0],dict(id='private:'+PEER,name='联系人',count=2))
        self.assertEqual({p['name'] for p in page['places'][1:]},{'已移除的好友','已移除的群聊'})
        item,=page['items']
        self.assertEqual(item['from'],['group:'+OLD,'private:'+PEER])
        self.assertTrue(item['usable'])
        self.assertNotIn('protected',page)
        self.assertFalse({'removed','restorable','authorized'} & item.keys())
        token=item['url'].removeprefix('/media/')
        self.assertEqual(app.directory.links[token][0],'')
        self.assertEqual(app.directory.media(None,app.album,token),(png(),'image/png'))
        self.assertEqual(self.post('album',**{'from':'group:'+OLD})['total'],1)
        self.assertEqual(self.post('review-sticker',key=key,state='removed')['state'],'removed')
        with self.assertRaises(ValueError):app.directory.media(None,app.album,token)
        self.assertFalse(app.album.can_keep('private:'+PEER,png()))
        with patch.object(liveconfig,'exists_unchanged',return_value=False):
            self.error(403,'album',{})
            self.error(403,'review-sticker',dict(key=other,state='removed'))

    def test_collection_survives(self):
        from test_emoji_library import png
        old=self.catalog.read_bytes()
        key=self.app.album.keep('group:'+OLD,png(),'猫',100)
        app = self.change()
        self.assertTrue(app.album.resolve(key))
        self.assertEqual(app.album.page('group:'+OLD)['total'],1)
        self.assertEqual(app.album.keep('group:'+NEW,png(),'猫',101),key)
        self.assertEqual(self.catalog.read_bytes(),old)
        self.close()
        save(self.live, self.binding)
        self.assertEqual(self.open().album._meta(key)['from'],['group:'+OLD,'group:'+NEW])

    def test_account_and_policy_guards_still_bind(self):
        for key in ('owner', 'bot'):
            for path in (self.roster, self.policy):
                data = json.loads(path.read_text())
                data[key] = EXTRA
                save(path, data)
            app = self.change()
            self.assertFalse(app.inbox.binding_current())
            self.assertFalse(app.moderator._intact())
            for path in (self.roster, self.policy):
                data = json.loads(path.read_text())
                data[key] = self.binding[key]
                save(path, data)
        app = self.change()
        save(self.policy, json.loads(self.policy.read_text()))
        save(self.roster, json.loads(self.roster.read_text()))
        self.assertFalse(app.moderator._intact())
        self.assertFalse(app.inbox.binding_current())

    def test_partial_and_empty_album_do_not_rewrite_v1(self):
        initial = json.loads(self.catalog.read_text())
        for previous in ([OLD, KEPT], []):
            opt = previous[:1]
            save(self.catalog, dict(initial, rooms=previous, collect=opt, autoRooms=opt))
            album = self.change().album
            self.assertNotIn('collect', album.doc)
            self.assertNotIn('autoRooms', album.doc)
            saved = json.loads(self.catalog.read_text())
            self.assertEqual(previous, saved['rooms'])
            self.assertEqual(saved['autoRooms'], opt)
            self.assertEqual(saved['collect'], opt)


class Friends(Home):
    """People who write to her privately and are in no list."""
    def setUp(self):
        self.enterContext(patch('luo.mate_private._due', return_value=0))
        self.enterContext(patch('luo.mate.pause_seconds', return_value=0))
        super().setUp()

    def open(self):
        app = super().open()
        app.controls.update(mate=True)
        self.model.side_effect = lambda system, payload, images, now: dict(say=['好'])
        self.sent = []
        app.transport.send_private = lambda uid, text, guard: self.sent.append(uid) or ('sent', str(time.monotonic_ns()))
        return app

    def expire(self, uid, mid):
        """One line that waits too long for its turn."""
        inbox, wall, steady, late = private_inbox, time.time, time.monotonic, [0]
        with patch.object(inbox, 'time', NS(monotonic=lambda: steady()+late[0], sleep=time.sleep)), \
                patch.object(inbox, '_now', lambda: int(wall())+late[0]):
            self.assertTrue(self.incoming(uid, mid, wait=False))
            late[0] = 700
            self.app.inbox._q.join()
        self.assertEqual(self.status(uid, mid), 'skipped')

    def status(self, uid, mid):
        return self.app.inbox.db.execute('SELECT status FROM inbox WHERE uid=? AND mid=?', (uid, mid)).fetchone()[0]

    def restart(self):
        self.close()
        self.open()

    def test_somebody_whose_first_line_waited_too_long_may_still_write_after_a_restart(self):
        self.expire(EXTRA, '1')
        self.restart()
        self.assertTrue(self.app.private_allowed(EXTRA))
        self.assertTrue(self.incoming(EXTRA, '2'))
        self.assertEqual(self.sent, [EXTRA])
        self.assertEqual(self.app.inbox.contacts[EXTRA]['name'], '临时联系人')

    def test_a_line_an_older_release_left_behind_locks_nobody_out(self):
        inbox, now = self.app.inbox, int(time.time())
        with inbox.db:
            inbox.db.execute("INSERT INTO inbox(uid,mid,ts,text,status) VALUES(?,'1',?,'示例','skipped')", (EXTRA, now-600))
            # A roster contact who was removed stays out: this one was answered and is in no list.
            inbox.db.execute("INSERT INTO inbox(uid,mid,ts,text,status) VALUES(?,'1',?,'示例','sent')", (EXTRA+'1', now-600))
        self.restart()
        self.assertTrue(self.incoming(EXTRA, '2'))
        self.assertFalse(self.incoming(EXTRA+'1', '2'))

    def test_an_old_friend_whose_last_line_waited_too_long_is_not_forgotten(self):
        self.assertTrue(self.incoming(EXTRA, '1'))
        inbox, old = self.app.inbox, int(time.time())-14*86400-5
        with inbox.db:
            inbox.db.execute('UPDATE inbox SET ts=? WHERE uid=?', (old, EXTRA))
            inbox.db.execute('UPDATE inbox_people SET ts=? WHERE uid=?', (old, EXTRA))
        self.expire(EXTRA, '2')
        self.assertTrue(self.incoming(PEER, '9'))  # Anybody's line removes what is older than two weeks.
        self.restart()
        self.assertTrue(self.incoming(EXTRA, '3'))

    def test_a_new_nickname_is_used_at_once_and_after_a_restart(self):
        name = lambda: self.app.inbox.contacts[EXTRA]['name']
        self.incoming(EXTRA, '1', nickname='旧昵称')
        self.incoming(EXTRA, '2', nickname='新昵称')
        self.assertEqual(name(), '新昵称')
        for bad in ('', studio.owner_info.name, '快乐20081225号'):
            self.incoming(EXTRA, 'x'+str(len(bad)), nickname=bad)
            self.assertEqual(name(), '新昵称')
        self.restart()
        self.assertEqual(name(), '新昵称')
        # The name from the list of friends stays.
        self.incoming(PEER, '1', nickname='新昵称')
        self.assertEqual(self.app.inbox.contacts[PEER]['name'], '联系人')

    def test_a_group_setting_does_not_drop_a_private_message(self):
        waiting = threading.Event()
        with patch('luo.mate_private._due', side_effect=lambda first, last: waiting.set() or last.queued+.5):
            self.assertTrue(self.incoming(wait=False))
            self.assertTrue(waiting.wait(5))
            self.post('mode', room=OLD, mode='direct')
            self.app.inbox._q.join()
        self.assertEqual((self.status(PEER, '1'), self.sent), ('sent', [PEER]))


class Transport(unittest.TestCase):
    def setUp(self):
        self.bot = onebot.OneBot('ws://127.0.0.1:1234', '', BOT, [OLD], Mock(), threading.Event(), Mock())
        self.socket = Mock()
        self.wire = self.bot._current = onebot._Wire(self.socket, self.bot.halt)
        self.wire.deadline = 0

    def test_relay_explicit_scope_conflicts(self):
        self.bot.inbox = NS(_accepting=True, contacts={PEER: {}})
        message = [dict(type='file', data=dict(file_id='fixture', name='fixture.zip'))]
        def send(raw):
            req = self.wire.extension_pending
            req.result = (response,)
            req.ready.set()
        self.socket.sendall.side_effect = send
        for room, peer, conflicts in (
                (None, PEER, [dict(message_id=2), dict(message_type='group'),
                              dict(peer_id=EXTRA), dict(user_id=EXTRA), dict(sender=dict(user_id=EXTRA))]),
                (OLD, '', [dict(message_id=2), dict(message_type='private'), dict(group_id=NEW)])):
            for conflict in conflicts:
                with self.subTest(room=room, conflict=conflict):
                    response = dict(message=message, **conflict)
                    with self.assertRaises(ValueError):
                        self.bot._admin_call('get_msg', room, dict(message_id=1), lambda: True,
                                             private_peer=peer, extension=True)
            response = dict(message=message)
            info = self.bot._admin_call('get_msg', room, dict(message_id=1), lambda: True,
                                        private_peer=peer, extension=True)
            self.assertEqual(onebot.relay(info, room, '1')['type'], 'file')

    def test_relay_scope_in_get_msg_response_envelope(self):
        for room, peer, conflict in ((None, PEER, dict(peer_id=EXTRA)),
                                     (OLD, '', dict(message_type='private')),
                                     (OLD, '', dict(message_id=2))):
            with self.subTest(conflict=conflict):
                bot = onebot.OneBot('ws://127.0.0.1:1234', '', BOT, [OLD], Mock(), threading.Event(), Mock())
                wire = onebot._Wire(Mock(), bot.halt)
                bot._refresh_qq_faces = Mock()
                req = onebot._Receipt(room)
                req.peer, req.lookup_mid, req.result = peer, 1, None
                def packets(*args, **kwargs):
                    yield dict(echo='a'*32, status='ok', retcode=0, data=dict(user_id=BOT))
                    wire.extension_pending = req
                    yield dict(echo=req.echo, status='ok', retcode=0,
                               data=dict(message=[]), **conflict)
                with patch.object(onebot.bridge, '_handshake'), patch.object(onebot.bridge, '_events', packets), patch.object(
                        onebot.secrets, 'token_hex', return_value='a'*32):
                    bot._read(wire)
                self.assertIsInstance(req.result, onebot.Rejected)

    def test_deferred_friend_messages_recall_bound_and_failed_login(self):
        for outcome in ('ok', 'bad', 'disconnect'):
            with self.subTest(outcome=outcome):
                bot = onebot.OneBot('ws://127.0.0.1:1234', '', BOT, [OLD], Mock(), threading.Event(), Mock())
                wire = onebot._Wire(Mock(), bot.halt)
                bot._refresh_qq_faces = Mock()
                recalled, captured = set(), []
                def submit(event, generation):
                    self.assertIs(wire.direct_event, event)
                    if event['message_id'] in recalled:
                        return False
                    captured.append(event['message_id'])
                    return True
                bot.inbox = NS(contacts={PEER: {}}, submit=submit)
                bot.timeline = NS(notice=lambda event: recalled.add(event['message_id']))
                event = dict(post_type='message', message_type='private', sub_type='friend',
                             self_id=BOT, user_id=PEER, sender=dict(user_id=PEER),
                             message='示例消息', time=wire.since)
                def packets(*args, **kwargs):
                    for mid in range(1, onebot.bridge.MAX_PENDING + 3):
                        yield dict(event, message_id=mid)
                    yield dict(post_type='notice', notice_type='friend_recall', self_id=BOT,
                               user_id=PEER, message_id=1, time=wire.since)
                    self.assertEqual(captured, [])
                    self.assertIsNone(getattr(wire, 'direct_event', None))
                    if outcome != 'disconnect':
                        yield dict(echo='a'*32, status='ok', retcode=0,
                                   data=dict(user_id=BOT if outcome == 'ok' else EXTRA))
                with patch.object(onebot.bridge, '_handshake'), patch.object(onebot.bridge, '_events', packets), patch.object(
                        onebot.secrets, 'token_hex', return_value='a'*32):
                    if outcome == 'bad':
                        with self.assertRaises(onebot.bridge.BridgeError):
                            bot._read(wire)
                    else:
                        bot._read(wire)
                self.assertEqual(captured, list(range(2, onebot.bridge.MAX_PENDING+1)) if outcome == 'ok' else [])
                self.assertIsNone(getattr(wire, 'direct_event', None))

    def test_send_timeout_is_unknown_in_both_chats(self):
        for wording in ('发送消息超时', 'request timed out', 'timeout'):
            packet = dict(status='failed', retcode=1200, wording=wording, data=None)
            self.assertEqual(onebot._ack(packet, OLD, BOT), ('unknown', ''))
            self.assertEqual(onebot._private_ack(packet, PEER, BOT), ('unknown', ''))
        packet = dict(status='failed', retcode=1200, wording='rejected', data=None)
        self.assertEqual(onebot._ack(packet, OLD, BOT), ('failed', ''))
        self.assertEqual(onebot._private_ack(packet, PEER, BOT), ('failed', ''))

    def test_exact_frames_and_scope(self):
        sent = []
        def send(data):
            packet = frame(data)
            sent.append((packet['action'], packet['params']))
            req = self.wire.admin
            req.result = ([],)
            req.ready.set()
        self.socket.sendall.side_effect = send
        for kind in ('groups', 'friends'):
            self.assertEqual(self.bot.directory(kind, lambda: True), [])
        for kind in ('get_group_list', 'get_friend_list', 'send_private_msg', '', None, [], {}):
            self.assertRaises(ValueError, self.bot.directory, kind, lambda: True)
        self.assertRaises(ValueError, self.bot.directory, 'groups', lambda: False)
        self.assertRaises(ValueError, self.bot._admin_call, 'get_group_list', NEW, {}, lambda: True)
        self.assertEqual(sent, [('get_group_list', {}), ('get_friend_list', {})])

    def test_sanitized_bounded_lists(self):
        self.bot._admin_call = Mock()
        answer = self.bot._admin_call
        for kind in ('groups', 'friends'):
            for invalid in (None, {}, 'error'):
                answer.return_value = invalid
                self.assertRaises(ValueError, self.bot.directory, kind, lambda: True)
        hostile = ' \x00\x85\u061c\u200e甲\u202e\u2069乙\n '
        answer.return_value = [None, {}, dict(group_id=True), dict(group_id='01'), dict(group_id=1, group_name=[]),
                               dict(group_id=1, member_count=-2), dict(group_id=1, member_count=True),
                               dict(group_id=int(OLD), group_name=hostile, member_count=6, extra='ignore')]
        self.assertEqual(self.bot.directory('groups', lambda: True), [dict(id=OLD, name='甲乙', members=6)])
        answer.return_value = [0, {}, dict(user_id=None), dict(user_id=1, remark={}), dict(user_id=PEER, nickname=hostile,
                               remark='长'*100, phone=EXTRA)]
        self.assertEqual(self.bot.directory('friends', lambda: True),
                         [dict(id=PEER, nickname='甲乙', remark='长'*48)])
        answer.return_value = [dict(group_id=1, group_name=None, member_count=None, user_id=1, nickname='甲', remark=None)]
        self.assertEqual(self.bot.directory('groups', lambda: True), [dict(id='1', name='', members=0)])
        self.assertEqual(self.bot.directory('friends', lambda: True), [dict(id='1', nickname='甲', remark='')])
        answer.return_value = [dict(group_id=i, user_id=i) for i in range(1, 5002)]
        for kind in ('groups', 'friends'):
            rows = self.bot.directory(kind, lambda: True)
            self.assertEqual(len(rows), 5000)
            self.assertEqual(rows[-1]['id'], '5000')


class Owner(Home):
    def pick(self, uid=EXTRA):
        self.qq.return_value = [dict(user_id=u, nickname='朋友') for u in (OWNER, PEER, EXTRA)]
        return self.identify(uid)

    def owners(self):
        return [json.loads(p.read_text())['owner'] for p in (self.live, self.roster, self.policy)]

    def test_everything_follows_the_new_owner(self):
        app = self.app
        self.assertEqual(app.chats.owner_summary(), dict(tail=OWNER[-4:], avatar=''))
        self.post('chat-friend', id=self.pick(), on=False)
        epoch = app.inbox._epoch[PEER]
        def restart():
            self.assertFalse(app.private_allowed(OWNER))
            self.assertGreater(app.inbox._epoch[PEER], epoch)
        app.updates.restart.side_effect = restart
        self.assertEqual(self.post('chat-owner', id=self.pick(), name='小满', pronoun='他'), dict(restarting=True))
        app.updates.restart.assert_called_once_with()
        self.assertEqual(self.owners(), [EXTRA]*3)
        self.assertEqual(json.loads(self.live.read_text()),
                         dict(self.binding, owner=EXTRA, owner_name='小满', owner_pronoun='他'))
        self.close()
        app = self.open()
        self.assertEqual((app.july, studio.owner_info.name, studio.owner_info.pronoun), (EXTRA, '小满', '他'))
        self.assertTrue(self.incoming(EXTRA))
        self.assertTrue(app.private_allowed(EXTRA))  # turned off before, but the owner always gets an answer
        self.assertTrue(app.private_allowed(PEER))
        self.assertTrue(app.moderator._intact())
        self.assertEqual(app.moderator._protected, {BOT, EXTRA, PEER})
        self.assertEqual([f['owner'] for f in self.read_friends()['friends']].count(True), 1)

    def test_only_the_name(self):
        self.assertEqual(self.post('chat-owner', name='小满', pronoun='她'), dict(restarting=True))
        self.assertEqual(self.owners(), [OWNER]*3)

    def test_words_of_a_built_in_character_may_be_the_name(self):
        self.assertTrue(any('小猫' in text for text in studio.character.SHIPPED_PERSONAS))
        self.assertEqual(self.post('chat-owner', name='小猫', pronoun='她'), dict(restarting=True))

    def test_refusals_change_nothing(self):
        before = self.live.read_bytes(), self.roster.read_bytes(), self.policy.read_bytes()
        name, pronoun = studio.owner_info.name, studio.owner_info.pronoun
        self.error(409, 'chat-owner', dict(id=OWNER, name='小满', pronoun='她'), '名单过期了，请重新打开再选')
        for bad in (dict(name='小满'), dict(name='', pronoun='她'), dict(name='管理员', pronoun='她'), dict(name='小满', pronoun='它'),
                    dict(name=1, pronoun='她'), dict(name='小满', pronoun=['她']), dict(name='长'*13, pronoun='她'),
                    dict(name='小满', pronoun='她', owner=EXTRA)):
            self.error(400, 'chat-owner', bad)
        self.app.settings['persona'] = '你叫大肥鱼，和小满很熟。'
        self.error(400, 'chat-owner', dict(name='小满', pronoun='她'))
        self.assertEqual(self.post('chat-owner', name=name, pronoun=pronoun), dict(restarting=False))
        self.app.updates.on_probation.return_value = 'x'
        self.error(409, 'chat-owner', dict(name='阿树', pronoun='她'))
        self.app.updates.restart.assert_not_called()
        self.assertEqual(before, (self.live.read_bytes(), self.roster.read_bytes(), self.policy.read_bytes()))

    def test_a_half_written_change_is_taken_back(self):
        who, write, failed = self.pick(), emoji_library._write, []
        def broken(path, data):
            if path == self.policy and not failed:
                failed.append(path)
                raise OSError
            write(path, data)
        with patch.object(emoji_library, '_write', broken):
            self.error(409, 'chat-owner', dict(id=who, name='小满', pronoun='他'))
        self.app.updates.restart.assert_called_once_with()
        self.assertEqual(self.owners(), [OWNER]*3)
        self.assertEqual(json.loads(self.live.read_text()), self.binding)

    def test_files_that_disagree_are_repaired_and_unreadable_ones_named(self):
        save(self.policy, dict(json.loads(self.policy.read_text()), owner=EXTRA))
        name, pronoun = studio.owner_info.name, studio.owner_info.pronoun
        set_shared_read(self.policy, True)
        self.error(409, 'chat-owner', dict(name='小满', pronoun='她'), '无法读取 moderation-policy.json，请修复后再更换主人')
        self.app.updates.restart.assert_not_called()
        set_shared_read(self.policy, False)
        self.assertEqual(self.post('chat-owner', name=name, pronoun=pronoun), dict(restarting=True))
        self.assertEqual(self.owners(), [OWNER]*3)

    def test_no_persona_with_the_new_name_before_the_restart(self):
        self.post('chat-owner', name='小满', pronoun='他')
        self.error(409, 'settings', dict(patch=dict(persona='你叫大肥鱼，和小满很熟。')), '正在重新启动，请稍后再更改')
        self.close()
        self.assertEqual(self.open().july, OWNER)


class Windows(Home):
    """There the supervisor stores the binding and restarts her."""
    def setUp(self):
        super().setUp()
        self.supervisor = Mock()
        self.app.updates = None
        self.app.native_runtime = NS(choose=self.supervisor)
        self.qq.return_value = [dict(group_id=int(NEW), group_name='新群')]

    def test_groups_are_handed_over_before_the_restart(self):
        self.post('chat-choices', kind='groups')
        self.assertEqual(self.post('chat-groups', chosen=[KEPT, NEW]), dict(restarting=True))
        chosen = dict(rooms=[KEPT, NEW], aliases={KEPT:'保留别名', NEW:'新群'})
        self.assertEqual(self.supervisor.mock_calls, [call(dict(chosen, owner=OWNER)), call()])
        self.assertEqual(json.loads(self.live.read_text()), self.binding | chosen)

    def test_the_owner_is_handed_over_with_every_kind_of_model_service(self):
        doc = dict(self.binding, provider=dict(lane='subscription', consent=True, model=liveconfig.MODELS['terra']))
        save(self.live, doc)
        self.app.plan = NS(document=lambda: None)
        with patch.object(type(self.app.chats), '_check'), patch.object(type(self.app.chats), '_current', return_value=True):
            self.assertEqual(self.post('chat-owner', name='小满', pronoun='他'), dict(restarting=True))
        self.assertEqual(self.supervisor.mock_calls, [
            call(dict(rooms=[OLD, KEPT], aliases=self.binding['aliases'], owner=OWNER, owner_name='小满', owner_pronoun='他')),
            call()])

    def test_a_refusal_changes_nothing(self):
        self.post('chat-choices', kind='groups')
        before = self.live.read_bytes()
        self.supervisor.side_effect = OSError
        self.error(409, 'chat-groups', dict(chosen=[NEW]), '无法保存群聊名单，请检查配置')
        self.assertEqual(self.live.read_bytes(), before)
        self.assertTrue(self.app.live_allowed(OLD))
        self.supervisor.assert_called_once()

    def test_a_change_that_could_not_be_written_is_taken_back_there_too(self):
        self.post('chat-choices', kind='groups')
        before = self.live.read_bytes()
        write = chats.atomic_write
        def full(module, name, data, *, before_replace=None, **how):
            if name != 'live.json':
                return write(module, name, data, before_replace=before_replace, **how)
            before_replace()
            raise OSError('no space left')
        with patch.object(chats, 'atomic_write', full):
            self.error(409, 'chat-groups', dict(chosen=[NEW]), '无法保存群聊名单，请检查配置')
            first, back = self.supervisor.mock_calls
            self.assertEqual((first.args[0]['rooms'], back.args[0]), ([NEW], dict(rooms=[OLD, KEPT], aliases=self.binding['aliases'], owner=OWNER)))
            self.assertEqual(self.live.read_bytes(), before)
            self.assertTrue(self.app.live_allowed(OLD))
            self.supervisor.side_effect = [None, OSError]
            self.error(409, 'chat-groups', dict(chosen=[NEW]), '无法保存群聊名单，但重新启动后可能会生效。请在重新启动后核对')

    def test_an_answer_that_came_too_late_is_taken_back_there_too(self):
        self.post('chat-choices', kind='groups')
        self.supervisor.side_effect = [TimeoutError, None]
        self.error(409, 'chat-groups', dict(chosen=[NEW]), '无法保存群聊名单，请检查配置')
        self.assertEqual([c.args[0]['rooms'] for c in self.supervisor.mock_calls], [[NEW], [OLD, KEPT]])

    def test_a_half_written_change_of_the_owner_is_taken_back_there_too(self):
        write, failed = emoji_library._write, []
        def broken(path, data):
            if path == self.policy and not failed:
                failed.append(path)
                raise OSError
            write(path, data)
        self.qq.return_value = [dict(user_id=EXTRA, nickname='朋友')]
        who = self.identify(EXTRA)
        with patch.object(emoji_library, '_write', broken):
            self.error(409, 'chat-owner', dict(id=who, name='小满', pronoun='他'))
        first, back, restart = self.supervisor.mock_calls
        self.assertEqual((first.args[0]['owner'], back.args[0]['owner'], restart), (EXTRA, OWNER, call()))
        self.assertNotIn('owner_name', back.args[0])
        self.assertEqual(json.loads(self.live.read_text()), self.binding)


class Groups(Home):
    def read(self):
        self.qq.return_value = [dict(group_id=int(OLD), group_name='B', member_count=3),
                                dict(group_id=NEW, group_name='A'), dict(group_id='81004', group_name='\n')]
        return self.post('chat-choices', kind='groups')

    def test_read_save_reopen_and_preserve_references(self):
        self.close()
        self.binding.update(access=dict(file='snowluma.secret'), owner_pronoun='TA', owner_name='示例')
        self.binding['provider']['key'] = dict(file='model.secret')
        # Empty placeholders for file stamps. The secret resolver is never invoked.
        for name in ('model.secret', 'snowluma.secret'):
            (self.home/name).touch(mode=0o600)
        save(self.live, self.binding)
        with patch.object(liveconfig.private, '_secret', return_value=''):
            app = self.open()
        data = self.read()
        self.assertEqual(data['max'], 128)
        self.assertEqual([r['id'] for r in data['groups'][:2]], [OLD, KEPT])
        self.assertEqual(data['groups'][0], dict(id=OLD, name='B', members=3, on=True, gone=False, avatar=''))
        self.assertEqual(data['groups'][1], dict(id=KEPT, name='保留别名', members=0, on=True, gone=True, avatar=''))
        self.assertFalse(any(x['on'] or x['gone'] for x in data['groups'][2:]))
        epoch = app.inbox._epoch[PEER], app.live._epoch[OLD], app.moderator._epoch[OLD]
        def restart():
            self.assertFalse(app.private_allowed(PEER))
            self.assertFalse(app.live_allowed(OLD))
            self.assertTrue(all(x>y for x,y in zip((app.inbox._epoch[PEER], app.live._epoch[OLD],
                                                    app.moderator._epoch[OLD]), epoch)))
        app.updates.restart.side_effect = restart
        with patch.object(liveconfig.private, '_secret', side_effect=AssertionError):
            self.assertEqual(self.post('chat-groups', chosen=[NEW, KEPT, '81004']), dict(restarting=True))
        app.updates.restart.assert_called_once_with()
        expected = dict(self.binding, rooms=[KEPT, NEW, '81004'], aliases={KEPT:'保留别名', NEW:'A'})
        self.assertEqual(json.loads(self.live.read_text()), expected)
        assert_private_file(self, self.live)
        self.close()
        with patch.object(liveconfig.private, '_secret', return_value=''):
            app = self.open()
        self.assertTrue(app.private_allowed(PEER))
        self.assertTrue(app.moderator._base(NEW))
        from test_emoji_library import png
        self.assertTrue(app.album.keep('group:'+NEW,png(),'新图',100))

    def test_validate_noop_cache_and_expiry(self):
        before = self.live.stat()
        self.error(400, 'chat-groups', dict(chosen=[]), '至少选择一个群聊')
        for bad in (NEW, [OLD]*2, [1], [True], ['01'], ['-1'], [{}], [''], [str(i+1) for i in range(129)]):
            self.error(400, 'chat-groups', dict(chosen=bad))
        for p in ({}, dict(kind='all'), dict(kind='friends', action='other')):
            self.error(400, 'chat-choices', p)
        self.error(409, 'chat-groups', dict(chosen=[NEW]), '名单过期了，请重新打开再选')
        self.assertEqual(self.post('chat-groups', chosen=[KEPT, OLD]), dict(restarting=False))
        self.read()
        self.qq.return_value = []
        self.post('chat-choices', kind='groups')
        self.error(409, 'chat-groups', dict(chosen=[NEW]))
        self.read()
        with patch.object(time, 'monotonic', return_value=time.monotonic()+601):
            self.error(409, 'chat-groups', dict(chosen=[NEW]), '名单过期了，请重新打开再选')
        self.app.updates.restart.assert_not_called()
        self.assertTrue(os.path.samestat(self.live.stat(), before))
        self.assertEqual(self.post('chat-groups', chosen=[KEPT]), dict(restarting=True))

    def test_full_capacity_keeps_order_and_writes_real_restart_request(self):
        added = [str(82000+i) for i in range(126)]
        self.qq.return_value = [dict(group_id=r, group_name='新群') for r in reversed(added)]
        with patch.object(self.app.directory, 'avatar', return_value='/media/'+'a'*64):
            result = self.post('chat-choices', kind='groups')
        self.assertTrue(all(not r['avatar'] for r in result['groups'] if not r['on']))
        self.app.updates = selfupdate.SelfUpdate(self.home, self.home, manager=NS(ROOT=self.home))
        with patch.object(selfupdate.outside, 'enabled', return_value=False):
            # An installed update that waits for a quiet moment comes along, once.
            self.app.updates._write(self.app.updates.path, dict(self.app.updates._load(), patches=dict(u1=dict(state='restarting', updated=time.time()))))
            self.assertEqual(self.post('chat-groups', chosen=added+[KEPT, OLD]), dict(restarting=True))
            self.assertTrue(self.app.updates._load()['patches']['u1'].get('asked'))
        self.assertTrue((self.home/'restart.request').is_file())
        result = json.loads(self.live.read_text())
        self.assertEqual(result['rooms'], [OLD, KEPT]+added)
        self.assertEqual(result['aliases'], {**self.binding['aliases'], **dict.fromkeys(added, '新群')})

    def test_external_change_during_staging_wins(self):
        self.read()
        external = dict(self.binding, send=False)
        with patch.object(os, 'fsync', side_effect=lambda _: self.live.write_bytes(studio.raw(external))):
            self.error(409, 'chat-groups', dict(chosen=[NEW]))
        self.assertEqual(json.loads(self.live.read_text()), external)
        self.app.updates.restart.assert_not_called()

    def test_preflight_failure_and_interrupted_write(self):
        self.read()
        before = self.live.read_bytes()
        restart = self.app.updates
        for missing in (None, NS(), NS(restart=None)):
            self.app.updates = missing
            self.error(409, 'chat-groups', dict(chosen=[NEW]))
        self.app.updates = restart
        for failure in (patch.object(os, 'replace', side_effect=OSError),
                        patch.object(os, 'fsync', side_effect=OSError),
                        patch.object(liveconfig, '_validate', side_effect=ValueError)):
            with failure:
                self.error(409, 'chat-groups', dict(chosen=[NEW]))
            self.assertEqual(self.live.read_bytes(), before)
            self.assertTrue(liveconfig.exists_unchanged(self.home, self.app.plan))
            self.assertFalse(list(self.home.glob('.live.json.*')))
        restart.restart.assert_not_called()
        restart.restart.side_effect = OSError
        self.error(409, 'chat-groups', dict(chosen=[NEW]), '群聊名单已保存，请手动重新启动')
        self.assertFalse(self.app.live_allowed(OLD))

    def test_not_while_a_new_release_is_watched(self):
        self.read()
        before = self.live.read_bytes()
        self.app.updates.on_probation.return_value = dict(patch_id='u1')
        self.error(409, 'chat-groups', dict(chosen=[NEW]), '正在检查新版本的运行情况，请在 10 分钟后再更改群聊')
        self.assertEqual(self.live.read_bytes(), before)
        self.assertTrue(self.app.live_allowed(OLD))
        self.app.updates.restart.assert_not_called()

    def test_docker_restarts_without_a_self_update(self):
        self.app.edition, self.app.updates = ('Docker', ['工具工坊', '自我更新']), None
        self.read()
        with patch.object(chats.outside, 'call') as call:
            self.assertEqual(self.post('chat-groups', chosen=[KEPT, NEW]), dict(restarting=True))
        call.assert_called_once_with('restart')
        self.assertEqual(json.loads(self.live.read_text())['rooms'], [KEPT, NEW])

    def test_an_older_release_still_accepts_the_new_groups(self):
        self.read()
        old = [json.loads(p.read_text()) for p in (self.roster, self.policy)]
        self.post('chat-groups', chosen=[KEPT, NEW])
        new = [json.loads(p.read_text()) for p in (self.roster, self.policy)]
        self.assertEqual(new, [dict(doc, rooms=[KEPT, NEW]) for doc in old])
        for path in (self.roster, self.policy):
            assert_private_file(self, path)

    def test_two_reads_and_a_busy_line_take_turns(self):
        asked, inside = [], threading.Event()
        def reply(action, *_):
            self.assertFalse(inside.is_set())
            inside.set()
            time.sleep(.05)
            inside.clear()
            asked.append(action)
            return []
        self.qq.side_effect = reply
        self.wire.admin = object()
        free = threading.Timer(.2, lambda: setattr(self.wire, 'admin', None))
        free.start()
        self.addCleanup(free.join)
        with ThreadPoolExecutor(2) as pool:
            groups, friends = pool.map(lambda kind: self.app.action('chat-choices', dict(kind=kind)), ('groups', 'friends'))
        self.assertCountEqual(asked, ['get_group_list', 'get_friend_list'])
        self.assertFalse(friends['partial'])
        self.assertIsNone(self.wire.admin)

    def test_serialized_requests(self):
        self.read()
        barrier = threading.Barrier(2)
        def apply(room):
            barrier.wait(2)
            try:
                return self.app.action('chat-groups', dict(chosen=[room]))['restarting']
            except studio.Problem as exc:
                return exc.code
        with ThreadPoolExecutor(2) as pool:
            self.assertCountEqual(pool.map(apply, [KEPT, NEW]), [True, 409])
        self.app.updates.restart.assert_called_once()
        self.assertIn(json.loads(self.live.read_text())['rooms'], ([KEPT], [NEW]))

    def test_reread_guard_and_mutex(self):
        def reply(action, room, params, guard):
            self.assertFalse(self.app.mutex._is_owned())
            self.assertTrue(guard())
            return []
        self.qq.side_effect = reply
        for kind in ('friends','groups'):
            self.post('chat-choices', kind=kind)
        def replaced(*args):
            save(self.live, self.binding)
            return []
        self.qq.side_effect = replaced
        self.error(409, 'chat-choices', dict(kind='groups'))
        self.error(409, 'chat-friend', dict(others=False))
        self.error(409, 'chat-groups', dict(chosen=[KEPT]))
        self.assertFalse(self.choices.exists())
        self.app.updates.restart.assert_not_called()

    def test_unavailable_and_partial(self):
        self.wire.closed = True
        for kind in ('groups','friends'):
            self.error(409, 'chat-choices', dict(kind=kind), '未连接 QQ。请连接后重试。')
        self.qq.assert_not_called()
        self.wire.closed = False
        self.qq.side_effect = TimeoutError()
        self.error(409, 'chat-choices', dict(kind='groups'), '无法载入群聊列表，请稍后重试')
        result = self.read_friends()
        self.assertTrue(result['partial'])
        self.assertEqual(len(result['friends']), 2)
        self.assertTrue(self.post('chat-friend', others=False)['partial'])
        with patch.object(self.app.inbox, 'contacts', {}):
            self.error(409, 'chat-choices', dict(kind='friends'))
        self.assertTrue({'chat-choices','chat-groups','chat-friend'} <= phones.ALLOWED)
