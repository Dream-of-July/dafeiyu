"""Synthetic QQ policy/transport exercises, no running app."""
from pathlib import Path
from types import SimpleNamespace as NS
import sqlite3
import tempfile
import threading
import unittest

from catalog_mode import EXTENDED, requires_sdk
from luo import memory, snow_catalog, qq_broker, qq_policy as policy, research, studio


GROUP = dict(kind='group', room='42', peer='73', message='900', bot='55', owner='11')
PRIVATE = dict(GROUP, kind='private', room='')


class Targets(unittest.TestCase):
    def setUp(self):
        self.calls, self.members, self.reply = [], set(), {}
        def member(action, p, guard):
            self.assertEqual(action, 'get_group_member_info')
            self.assertIs(p['no_cache'], True)
            return dict(p, role='member') if (p['group_id'], p['user_id']) in self.members else {}
        def call(action, p, guard, **kw):
            self.calls.append((action, p))
            return self.reply
        wire = NS(connected=True, moderation=member, policy_call=call)
        self.app = NS(rooms=['42', '43'], bot='55', july='11', transport=wire, live_allowed=lambda r: True)
        self.broker = qq_broker.Broker(NS(app=self.app))
        self.book = self.broker.grants

    def available(self, action):
        if EXTENDED or action in snow_catalog.ACTIONS:
            return True
        self.assertEqual(self.broker.execute(action, {}, GROUP)['status'], 'unavailable')
        return False

    def test_grants_follow_the_normalized_group(self):
        for action in ('set_group_kick', 'set_group_name', 'rename_group_file', 'set_group_portrait',
                       '_del_group_notice', 'delete_group_file', 'set_group_kick_members'):
            if not self.available(action):
                continue
            self.book.grants[action, '42'] = self.book.grants[action, 'private'] = 1
            ids = [' 73', 74] if action.endswith('members') else 73
            for ctx in (GROUP, PRIVATE):
                for target in (43, '43', ' 43', '0043'):
                    v, d = policy.decide_call(action, dict(group_id=target, user_id=ids), ctx, self.book)
                    self.assertEqual((v, d['scope'], d['params']['group_id']), ('needs_grant', '43', 43))
            self.assertEqual(policy.decide_call(action, dict(group_id=' 42', user_id=ids), GROUP, self.book)[0], 'run')
            self.book.grants[action, '43'] = 1
            self.assertEqual(policy.decide_call(action, dict(group_id=43, user_id=ids), PRIVATE, self.book)[0], 'run')
            for bad in (True, None, [], 0, -3, '4 3', 43.0):
                self.assertEqual(policy.decide_call(action, dict(group_id=bad), GROUP, self.book)[0], 'refused')

    @requires_sdk
    def test_multiple_targets_and_private_ledger(self):
        self.book.grants['delete_friend', 'private'] = 1
        for key in ('user_id', 'peer_id'):
            result = self.broker.execute('delete_friend', {key: ' 74'}, PRIVATE)
            self.assertEqual(result['status'], 'needs_grant')
            self.assertEqual(self.book.pending()[0]['scope'], 'private:74')
        self.broker.confirm(result['request_id'], True)
        self.assertEqual(self.broker.execute('delete_friend', dict(user_id=74), PRIVATE)['status'], 'ok')
        action = 'send_qzone_msg'
        self.book.grants[action, 'private:74'] = 1
        for bad in (['74', None], ['74', ''], [True], []):
            self.assertEqual(policy.decide_call(action, dict(target_uins=bad), PRIVATE, self.book)[0], 'refused')
        p = dict(target_uins=[74, ' 75'])
        v, d = policy.decide_call(action, p, PRIVATE, self.book)
        self.assertEqual((v, d['scope']), ('needs_grant', 'private:75'))
        self.book.grants[action, 'private:75'] = 1
        self.assertEqual(policy.decide_call(action, p, PRIVATE, self.book)[0], 'run')
        self.assertEqual(policy.decide_call('set_group_kick_members', dict(user_id=[73, 'bad']), GROUP, self.book)[0], 'refused')

    def test_room_reads_and_job_initiator(self):
        for action in ('get_group_msg_history', '_get_group_notice', 'get_group_root_files',
                       'get_group_member_info', 'get_group_shut_list', 'get_qun_album_list',
                       'get_group_album_media_list', 'get_essence_msg_list', 'get_group_system_msg'):
            if not self.available(action):
                continue
            for ctx in (GROUP, PRIVATE):
                out = self.broker.execute(action, dict(group_id=43), ctx)
                self.assertEqual(out['status'], 'needs_grant', action)
                self.assertEqual(self.book.pending()[-1]['scope'], '43')
        self.assertFalse(self.calls)
        s = object.__new__(studio.Studio)
        vars(s).update(bot='55', july='11', stop=threading.Event(), halt=threading.Event(),
                       forge=NS(qq=self.broker))
        def job(uid):
            return s._dev_qq('get_group_msg_history', dict(group_id=43, user_id=11),
                             dict(origin=dict(kind='group', room='42', peer=uid)))
        self.assertEqual(job('73')['status'], 'needs_grant')
        self.members.add((43, 73))
        self.assertEqual(job('73')['status'], 'ok')
        self.assertEqual(job('11')['status'], 'ok')
        self.assertEqual(job('74')['status'], 'needs_grant')
        self.app.live_allowed = lambda r: False
        self.assertEqual(job('73')['status'], 'needs_grant')

    def test_group_list_is_count_only_and_global_notices_are_not_room_bound(self):
        self.reply = [dict(group_id=42), dict(group_id=43)]
        self.assertEqual(self.broker.execute('get_group_list', {}, PRIVATE)['data'], {'count': 2})
        self.assertEqual(self.broker.execute('get_group_list', {}, dict(GROUP, peer='11'))['data'], self.reply)
        for action in ('get_group_ignore_add_request', 'get_group_ignored_notifies', 'get_recent_contact'):
            if not self.available(action):
                continue
            self.assertEqual(self.broker.execute(action, dict(group_id=42), GROUP)['status'], 'needs_grant')

    def test_message_room_from_reply_not_caller(self):
        self.reply = dict(group_id=43, message_id=12, raw_message='withheld')
        for action in ('get_msg', 'fetch_ptt_text', 'get_msg_emoji_likes'):
            if not self.available(action):
                continue
            out = self.broker.execute(action, dict(message_id=12, group_id=42), GROUP)
            self.assertEqual(out['status'], 'needs_grant')
            self.assertNotIn('withheld', str(out))
            self.assertEqual(self.book.pending()[-1]['scope'], '43')
        self.reply = dict(messages=[dict(group_id=42), self.reply])
        out = self.broker.execute('get_forward_msg', dict(id='opaque'), GROUP)
        self.assertEqual(out['status'], 'needs_grant')
        self.assertNotIn('withheld', str(self.book.pending()))
        self.members.add((43, 73))
        self.assertEqual(self.broker.execute('get_forward_msg', dict(id='opaque'), GROUP)['status'], 'ok')
        self.reply = dict(messages=[dict(raw_message='withheld')])
        self.assertNotIn('data', self.broker.execute('get_forward_msg', dict(id='opaque'), GROUP))
        self.reply = dict(message_type='private', user_id=74, raw_message='withheld')
        self.assertNotIn('data', self.broker.execute('get_msg', dict(message_id=12), PRIVATE))

    def test_read_from_local_record(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.app.path = Path(tmp.name) / 'chat.sqlite'
        db = sqlite3.connect(self.app.path)
        self.addCleanup(db.close)
        with db:
            memory.init(db, '55')
            db.execute("INSERT INTO lines VALUES(NULL,'43','12','p1','test',0,'12','human','direct')")
        self.reply = dict(raw_message='withheld')
        out = self.broker.execute('get_msg', dict(message_id=12), GROUP)
        self.assertEqual(out['status'], 'needs_grant')
        self.assertEqual(self.book.pending()[0]['scope'], '43')
        self.assertFalse(self.calls)
        self.members.add((43, 73))
        self.assertEqual(self.broker.execute('get_msg', dict(message_id=12), GROUP)['status'], 'ok')

    def test_an_unreadable_store_is_an_unknown_source(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.app.path = Path(tmp.name) / 'chat.sqlite'
        self.app.path.write_bytes(b'not a database, long enough to be read as one' * 40)
        self.reply = dict(raw_message='withheld')
        result = self.broker.execute('get_msg', dict(message_id=12), GROUP)
        self.assertEqual(result, dict(status='refused', message='无法核实返回内容的会话归属'))

    def test_untrusted_embedded_room_and_unscoped_forward_sibling(self):
        self.reply = dict(message_id=22, raw_message='withheld')
        self.assertNotIn('data', self.broker.execute('get_msg', dict(message_id=900), GROUP))
        self.reply = dict(raw_message='withheld', message=[dict(type='json', data=dict(group_id=42))])
        self.assertNotIn('data', self.broker.execute('get_msg', dict(message_id=22), GROUP))
        self.reply = dict(messages=[dict(group_id=42), dict(raw_message='withheld')])
        self.assertNotIn('data', self.broker.execute('get_forward_msg', dict(id='opaque'), GROUP))

    def test_per_peer_actions_cannot_fall_back_to_current_scope(self):
        for ctx in (GROUP, PRIVATE):
            for action in ('send_private_msg', 'delete_friend', 'get_friend_msg_history'):
                if not self.available(action):
                    continue
                verdict, d = policy.decide_call(action, dict(peer_id=74), ctx, self.book)
                self.assertEqual((verdict, d['scope']), ('needs_grant', 'private:74'))
        for action in ('send_like', 'friend_poke', 'set_input_status', 'send_poke'):
            if not self.available(action):
                continue
            # Harmless signs towards the owner stay free, as before; towards anyone else they do not.
            self.assertEqual(policy.decide_call(action, dict(user_id='$owner'), PRIVATE, self.book)[0], 'run')
            self.assertEqual(policy.decide_call(action, dict(user_id=74), PRIVATE, self.book)[0], 'needs_grant')

    def test_foreign_history_does_not_become_local_in_private_chat(self):
        ids = qq_broker._Known(None, None, '73')
        self.book.grants['get_group_msg_history', '43'] = 1
        self.reply = dict(messages=[dict(message_id=777)])
        ctx = dict(PRIVATE, message_ids=ids)
        result = self.broker.execute('get_group_msg_history', dict(group_id=43, user_id=73), ctx)
        self.assertEqual(result['status'], 'ok')
        self.assertNotIn('777', ids)
        self.reply = dict(text='withheld')
        self.assertNotIn('data', self.broker.execute('get_msg', dict(message_id=777), ctx))
        if EXTENDED:
            self.assertNotIn('data', self.broker.execute('get_record_text', dict(message_id=777), ctx))

    def test_private_read_membership_rechecked_without_loading_group_catalog(self):
        self.app.controls = dict(lookup='adaptive')
        self.app.settings = {}
        self.app.private_allowed = lambda uid: True
        self.members.add((43, 73))
        session = research.Tools(self.app, '73', 100, '900', lambda: True)
        self.assertEqual(self.broker.execute('get_group_info', dict(group_id=43), PRIVATE, _session=session)['status'], 'ok')
        self.assertIsNone(session.scopes)
        self.assertTrue(session.recheck())
        self.members.clear()
        self.assertFalse(session.recheck())

    def test_targeted_pending_survives_reload(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name) / 'ledger.json'
        self.broker.grants = policy.Grants(path)
        self.broker.execute('send_group_msg', dict(group_id=43, message='hi'), GROUP)
        self.assertEqual(policy.Grants(path).pending()[0]['scope'], '43')


class Media(unittest.TestCase):
    def test_cq_and_nested_paths_before_grant_or_send(self):
        action = 'send_group_msg'
        book = policy.Grants()
        book.grants[action, 'all'] = 1
        for group in (42, 43):
            for value in ('file:///tmp/x', '%2566ile%253a%252f%252ftmp/x', '&#47;tmp/x', 'a/b',
                          './image', 'local.png', '~user/test', r'C:\folder\image', 'a%2fb', '&sol;tmp&sol;x'):
                for key in ('file', 'url', 'src', 'uri', 'path', 'cover', 'thumb', 'image', 'audio'):
                    segment = dict(type='image', data={key: value})
                    cq = f'prefix[CQ:image,{key}={value}]'
                    for message in (cq, [segment], [dict(type='node', data=dict(content=cq))]):
                        p = dict(message=message, group_id=group)
                        self.assertEqual(policy.decide_call(action, p, GROUP, book)[0], 'refused', key)
        for action in ('send_group_forward_msg', 'upload_forward_msg', 'upload_foward_msg'):
            if not EXTENDED:
                self.assertEqual(policy.decide_call(action, {}, GROUP, book)[0], 'unavailable')
                continue
            self.assertEqual(policy.decide_call(action, dict(messages=[dict(type='node', data=dict(
                content=[dict(type='image', data={'url': 'file:/tmp/x'})]))]), GROUP, book)[0], 'refused')
        for value in ('https://example.invalid/image?data=a%2Fb', 'base64://YQ==', 'abc.image'):
            p = dict(message=f'[CQ:image,file={value}]')
            self.assertEqual(policy.decide_call('send_msg', p, GROUP, book)[0], 'run')
        literal = dict(message='[CQ:image,file=/tmp/x]', auto_escape=True)
        self.assertEqual(policy.decide_call('send_msg', literal, GROUP, book)[0], 'run')
        literal['auto_escape'] = 'false'
        self.assertEqual(policy.decide_call('send_msg', literal, GROUP, book)[0], 'refused')

    def test_false_escape_and_nested_media_data(self):
        for action, p in (('_send_group_notice', dict(image='file:///tmp/x')),
                          ('set_group_portrait', dict(file='..%2Fx')),
                          ('create_flash_task', dict(files=[dict(path='/tmp/x')]))):
            book = policy.Grants()
            book.grants[action, 'all'] = 1
            self.assertEqual(policy.decide_call(action, p, GROUP, book)[0], 'refused' if EXTENDED else 'unavailable')
        for message in ([dict(type='image', data=dict(data='file:///tmp/x'))],
                        [dict(type='node', data=dict(content='[CQ:image,src=../x]'))]):
            p = dict(message=message, auto_escape=True)
            self.assertEqual(policy.decide_call('send_group_msg', p, GROUP, None)[0], 'refused')
        p = dict(message='[CQ:image,file=../x]', auto_escape=True)
        self.assertEqual(policy.decide_call('send_group_forward_msg', p, GROUP, None)[0],
                         'refused' if EXTENDED else 'unavailable')
        p = dict(message='[CQ:image,file=abcdef.image]')
        self.assertEqual(policy.decide_call('send_group_msg', p, GROUP, None)[1]['params']['message'],
                         [dict(type='image', data=dict(file='abcdef.image'))])
