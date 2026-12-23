"""Owner choices on the real inbox queue with in-memory QQ and model doubles."""
import json
import os
import threading
import time
from unittest.mock import patch

from catalog_mode import requires_sdk
from private_permissions import assert_private_file, set_shared_read
from luo import emoji_library, onebot, private_inbox
from test_chats import BOT, EXTRA, OLD, OWNER, PEER, Home, save


class Friends(Home):
    def test_union_private_names_sorting_and_cached_update(self):
        self.qq.return_value = [dict(user_id=int(PEER), nickname='昵称', remark='A\u202e'),
                                dict(user_id=BOT, nickname='不应显示'),
                                dict(user_id=EXTRA, nickname='B', remark='B'),
                                dict(user_id=OWNER, nickname='Z', remark=OWNER),
                                dict(user_id=PEER, nickname='昵称', remark='A\u202e')]
        other = '990000000000000004'
        self.assertTrue(self.incoming(other))
        self.app.inbox.contacts[other].update(name='联系人'+other, avatar='/media/'+other)
        data = self.read_friends()
        self.assertFalse(data['partial'])
        self.assertTrue(data['others'])
        rows = data['friends']
        self.assertEqual([r['name'] for r in rows], ['Z','A','B','好友'])
        self.assertEqual([r['nick'] for r in rows], ['','昵称','',''])
        self.assertEqual([r['owner'] for r in rows], [True,False,False,False])
        self.assertEqual(len({r['id'] for r in rows}), 4)
        self.assertEqual(rows[1]['tail'], PEER[-4:])
        self.assertEqual(set(rows[0]), {'id','name','nick','owner','on','tail','avatar'})
        self.assertTrue(all(r['on'] for r in rows))
        self.assertFalse(self.choices.exists())
        key = rows[1]['id']
        updated = self.post('chat-friend', id=key, on=False)
        self.assertEqual(updated['friends'][-1], dict(rows[1], on=False))
        for uid in (PEER, OWNER, BOT, EXTRA, other):
            self.assertNotIn(uid, json.dumps([data, updated]))
        self.qq.assert_called_once()
        self.app.updates.restart.assert_not_called()
        self.assertFalse(self.app.private_allowed(PEER))
        self.assertEqual(self.app.inbox.summary()['choices'], dict(others=True, off=1))
        assert_private_file(self, self.choices)
        self.assertEqual(json.loads(self.choices.read_text()), dict(version=1, bot=BOT, others=True, people={PEER:False}))
        self.close()
        self.open()
        self.assertNotEqual(self.identify(PEER), key)
        self.error(409, 'chat-friend', dict(id=key, on=True))
        self.assertFalse(self.app.private_allowed(PEER))

    def test_bad_inputs_and_owner(self):
        owner = self.identify(OWNER)
        self.error(400, 'chat-friend', dict(id=owner, on=False), '无法关闭主人的私聊')
        for p in ({}, dict(others=1), dict(on=True), dict(id=owner, on='false'),
                  dict(id=[], on=False), dict(id=owner, on=False, others=True)):
            self.error(400, 'chat-friend', p)
        self.error(409, 'chat-friend', dict(id=PEER, on=False))
        self.assertFalse(self.choices.exists())
        key = self.identify(PEER)
        self.post('chat-friend', id=key, on=True)
        self.wire.closed = True
        result = self.post('chat-friend', others=False)
        self.assertFalse(result['others'])
        self.assertTrue(all(row['on'] for row in result['friends']))
        self.wire.closed = False
        self.assertTrue(self.app.private_allowed(OWNER))
        self.assertTrue(self.app.private_allowed(PEER))
        self.assertFalse(self.incoming(EXTRA))
        self.assertNotIn(EXTRA, self.app.inbox.contacts)
        self.assertTrue(self.incoming(OWNER))
        self.assertTrue(self.incoming(PEER))

    def test_missing_and_disabled_before_parsing_images_notices_and_storage(self):
        app = self.app
        self.assertEqual(app.inbox.summary()['choices'], dict(others=True, off=0))
        self.assertTrue(self.incoming(EXTRA))
        self.assertIn(EXTRA, app.inbox.contacts)
        self.model.assert_called_once()
        self.model.reset_mock()
        self.assertFalse(self.choices.exists())
        self.post('chat-friend', id=self.identify(PEER), on=False)
        self.post('chat-friend', others=False)
        self.assertFalse(app.private_allowed(PEER))
        self.assertFalse(app.private_allowed(EXTRA))
        before = dict(app.timeline.rows)
        poke = dict(self_id=BOT, user_id=PEER, post_type='notice', notice_type='notify',
                    sub_type='poke', target_id=BOT, time=int(time.time()))
        image = [dict(type='image', data=dict(file='a'*32+'.jpg'))]
        with patch.object(private_inbox, '_read') as read, patch.object(onebot, '_friend_file') as grant, \
                patch.object(private_inbox, '_image') as load, patch.object(app.inbox, '_add') as add:
            self.assertFalse(self.incoming(PEER))
            self.assertFalse(self.incoming(EXTRA, '2', image))
            self.assertFalse(self.incoming('990000000000000005', '3', image))
            app.timeline.notice(poke)
            self.assertFalse(app.transport._notice_trigger(self.wire, poke, poke['time']))
            for effect in (read, grant, load, add, self.model, self.socket.sendall):
                effect.assert_not_called()
        self.assertFalse(self.wire.friend_files)
        self.assertFalse(app.transport._notice_seen)
        self.assertEqual(app.timeline.rows, before)
        self.assertEqual(app.inbox.db.execute('SELECT uid,mid FROM inbox').fetchall(), [(EXTRA, '1')])

    def test_pending_and_queued_work_revoked_even_on_quick_reenable(self):
        for index, change in enumerate((dict(others=False), dict(id=self.identify(PEER), on=False))):
            with self.subTest(index=index):
                entered, release = threading.Event(), threading.Event()
                def generate(*args):
                    entered.set()
                    release.wait(3)
                    return dict(move='answer', text='模拟答复')
                self.model.side_effect = generate
                first, second = str(index*2+1), str(index*2+2)
                self.assertTrue(self.incoming(PEER, first, wait=False))
                try:
                    self.assertTrue(entered.wait(2))
                    self.assertTrue(self.incoming(PEER, second, wait=False))
                    self.post('chat-friend', **change)
                    self.assertFalse(self.app.private_allowed(PEER))
                    self.post('chat-friend', **{k:True if k!='id' else v for k,v in change.items()})
                finally:
                    release.set()
                    self.app.inbox._q.join()
                self.assertTrue(self.app.private_allowed(PEER))
                self.socket.sendall.assert_not_called()
                self.assertEqual(self.app.inbox.db.execute(
                    'SELECT mid,status FROM inbox WHERE mid IN (?,?)', (first,second)).fetchall(), [(first,'skipped')])

    def test_change_during_parse_no_first_contact_created(self):
        self.qq.return_value = [dict(user_id=EXTRA, nickname='临时联系人')]
        key = self.identify(EXTRA)
        read = private_inbox._read
        def change(parts):
            self.post('chat-friend', id=key, on=False)
            self.post('chat-friend', id=key, on=True)
            return read(parts)
        with patch.object(private_inbox, '_read', change):
            self.assertFalse(self.incoming(EXTRA))
        self.assertNotIn(EXTRA, self.app.inbox.contacts)
        self.assertTrue(self.incoming(EXTRA, '2'))

    def test_explicit_legacy_override_never_overrides_personal_refusal(self):
        self.close()
        doc = json.loads(self.roster.read_text())
        del doc['contacts'][PEER]
        save(self.roster, doc)
        app = self.open()
        self.qq.return_value = [dict(user_id=PEER, nickname='旧联系人')]
        self.assertFalse(self.incoming(PEER))
        self.assertNotIn(PEER, app.inbox.contacts)
        row = self.read_friends()['friends'][1]
        self.assertFalse(row['on'])
        self.post('chat-friend', id=row['id'], on=True)
        self.assertTrue(self.incoming(PEER, '2'))
        self.model.assert_called_once()
        self.assertTrue(self.incoming(PEER, '3', '以后不要再回复我'))
        self.post('chat-friend', id=row['id'], on=False)
        self.post('chat-friend', id=row['id'], on=True)
        self.close()
        app = self.open()
        self.assertIn(PEER, app.inbox.contacts)
        self.incoming(PEER, '4')
        self.model.assert_not_called()
        self.assertFalse(app.inbox.db.execute("SELECT 1 FROM inbox WHERE mid='4'").fetchone())
        self.assertTrue(self.incoming(PEER, '5', '恢复私聊'))
        self.assertTrue(self.incoming(PEER, '6'))
        self.model.assert_called_once()

    def test_corrupt_or_insecure_choices_fail_closed_including_after_open(self):
        key = self.identify(PEER)
        default = dict(version=1, bot=BOT, others=True, people={})
        for doc in (dict(default, version=True), dict(default, version=2), dict(default, bot=EXTRA),
                    dict(default, others=0), dict(default, people={PEER:1}), dict(default, people={'invalid':True}),
                    dict(default, people=[]), dict(default, unknown=1), {}, None):
            save(self.choices, doc)
            self.assertFalse(self.app.private_allowed(PEER))
            self.assertTrue(self.app.private_allowed(OWNER))
            self.error(409, 'chat-choices', dict(kind='friends'))
            self.error(409, 'chat-friend', dict(id=key, on=True))
            self.assertEqual(json.loads(self.choices.read_text()), doc)
        save(self.choices, default)
        self.assertTrue(self.app.private_allowed(PEER))
        set_shared_read(self.choices, True)
        self.assertFalse(self.app.private_allowed(PEER))
        self.error(409, 'chat-friend', dict(others=True))
        self.choices.unlink()
        self.choices.symlink_to(self.home / 'missing')
        self.error(409, 'chat-choices', dict(kind='friends'))
        self.assertFalse(self.incoming(PEER))
        self.choices.unlink()
        self.close()
        emoji_library._write(self.choices, b'{')
        self.open()
        self.assertFalse(self.incoming(PEER))
        self.assertTrue(self.incoming(OWNER))
        self.model.assert_called_once()
        self.error(409, 'chat-choices', dict(kind='friends'))
        self.error(409, 'chat-friend', dict(others=False))
        self.assertEqual(self.choices.read_bytes(), b'{')

    def test_failed_private_write_keeps_last_decision(self):
        self.post('chat-friend', others=False)
        before = self.choices.read_bytes()
        with patch.object(os, 'replace', side_effect=OSError):
            self.error(409, 'chat-friend', dict(others=True))
        self.assertEqual(self.choices.read_bytes(), before)
        self.assertFalse(self.app.private_allowed(PEER))
        self.assertFalse(list(self.home.glob('.private-choices.json.*')))

    def test_switch_off_while_waiting_for_database(self):
        box = self.app.inbox
        key = self.identify(PEER)
        reached = threading.Event()
        original = box._allowed
        def observed(job, **kw):
            ok = original(job, **kw)
            if threading.current_thread() is box._thread and ok:
                reached.set()
            return ok
        with patch.object(box, '_allowed', observed):
            with box._sql:
                self.assertTrue(self.incoming(PEER, wait=False))
                self.assertTrue(reached.wait(2))
                self.post('chat-friend', id=key, on=False)
            box._q.join()
        self.assertIsNone(box.db.execute('SELECT 1 FROM inbox').fetchone())
        self.assertFalse(self.app.timeline.rows)
        self.model.assert_not_called()

    def test_others_switch_preserves_owner_and_explicit_on_during_parse(self):
        self.post('chat-friend', id=self.identify(PEER), on=True)
        parse = private_inbox._read
        def change(parts):
            self.post('chat-friend', others=False)
            return parse(parts)
        for uid in (OWNER, PEER):
            self.post('chat-friend', others=True)
            with patch.object(private_inbox, '_read', change):
                self.assertTrue(self.incoming(uid))
        self.assertEqual(self.model.call_count, 2)

    def test_a_choice_can_be_taken_back_when_nobody_remembers_the_person(self):
        self.assertTrue(self.incoming(EXTRA))
        self.post('chat-friend', id=self.identify(EXTRA), on=False)
        self.close()
        self.open()
        with self.app.inbox._sql, self.app.inbox.db:
            self.app.inbox.db.execute('DELETE FROM inbox_people')
        self.close()
        self.open()
        self.assertNotIn(EXTRA, self.app.inbox.contacts)
        key = self.identify(EXTRA)
        self.assertFalse(self.incoming(EXTRA, '2'))
        self.post('chat-friend', id=key, on=True)
        self.assertTrue(self.incoming(EXTRA, '3'))

    def test_a_recall_still_counts_for_somebody_switched_off(self):
        self.assertTrue(self.incoming(PEER, '5', '要收回的话'))
        self.post('chat-friend', id=self.identify(PEER), on=False)
        rows = lambda: self.app.inbox.db.execute('SELECT text FROM inbox WHERE mid=?', ('5',)).fetchone()[0]
        self.assertEqual(rows(), '要收回的话')
        before = len(self.app.timeline.rows)
        notice = dict(post_type='notice', self_id=BOT, user_id=PEER, message_id='5', time=int(time.time()))
        self.app.timeline.notice(dict(notice, notice_type='notify', sub_type='poke', target_id=BOT))
        self.assertEqual(len(self.app.timeline.rows), before)
        self.app.timeline.notice(dict(notice, notice_type='friend_recall'))
        self.assertEqual(rows(), '')
        self.assertTrue(self.app.inbox._recalled(PEER, '5'))

    def test_writes_into_a_closed_private_chat_are_known(self):
        off = lambda action, **params: self.app.forge.qq._switched_off(action, params)
        self.assertFalse(off('send_private_msg', user_id=PEER))
        self.post('chat-friend', id=self.identify(PEER), on=False)
        self.assertTrue(off('send_private_msg', user_id=int(PEER)))
        self.assertTrue(off('send_msg', user_id=PEER))
        self.assertFalse(off('send_msg', user_id=PEER, group_id=OLD))
        self.assertFalse(off('send_private_msg', user_id=OWNER))
        self.assertFalse(off('get_stranger_info', user_id=PEER))

    @requires_sdk
    def test_a_group_turn_cannot_reach_into_a_closed_private_chat(self):
        broker = self.app.forge.qq
        broker.limiter.admit = lambda *_: (True, 0)  # how often is not the question here
        ctx = dict(kind='group', room=OLD, peer=PEER, message='9', bot=BOT, owner=OWNER)
        self.qq.return_value = {}
        self.assertEqual(broker.execute('friend_poke', {}, ctx)['status'], 'ok')
        self.post('chat-friend', id=self.identify(PEER), on=False)
        self.qq.reset_mock()
        for action, params in (('friend_poke', {}), ('upload_private_file', dict(file='https://example.org/a.txt', name='a.txt'))):
            self.assertEqual(broker.execute(action, params, dict(ctx, message='10'))['status'], 'refused')
        self.qq.assert_not_called()
        self.assertEqual(broker.execute('group_poke', {}, dict(ctx, message='11'))['status'], 'ok')

    def test_the_master_switch_is_told_with_the_list(self):
        self.assertTrue(self.read_friends()['accepting'])
        self.app.inbox.toggle(False)
        self.assertFalse(self.read_friends()['accepting'])
