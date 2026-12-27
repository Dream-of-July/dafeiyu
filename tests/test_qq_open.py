"""Synthetic QQ requests through the real tool loop, broker and group journal."""
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import queue
import sqlite3
import tempfile
import threading
import time
import unittest
from types import SimpleNamespace as NS
from unittest.mock import Mock, patch

from catalog_mode import requires_sdk
from luo import bridge, forge, mate_tools, moderation, onebot, qq_broker, qq_policy, qq_scaffold, research, snow_catalog


class ToolActions(unittest.TestCase):
    def setUp(self):
        home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.db = sqlite3.connect(':memory:')
        self.addCleanup(self.db.close)
        self.writes = []
        self.roster = [dict(user_id=3, nickname='测试甲', card='样例名片')]
        self.messages = {81: 3, 82: 9}
        self.until = {}
        self.role = 'admin'
        self.target = 'member'
        self.wire = NS(connected=True, generation=1, moderation=self.admin, policy_call=self.call)
        self.app = NS(home=home, bot='9', july='1', rooms=['10'], halt=threading.Event(),
                      stop=threading.Event(), controls=dict(lookup='adaptive'), settings={'auto': True},
                      plan=True, paused=False, live_allowed=lambda room: room == '10',
                      aliases={}, timeline=NS(withdrawn=lambda *a: False), transport=self.wire,
                      directory=NS(roster={}), session={'lane': 'local'})
        path = home / 'moderation-policy.json'
        path.write_text(json.dumps(dict(version=1, bot='9', owner='1', enabled=True,
                                        protected=['8'], limits=moderation._CAP)))
        path.chmod(0o600)
        self.mod = self.app.moderator = moderation.Moderator(self.app)
        self.app.forge = forge.Forge(self.app, lambda: None)
        self.broker = self.app.forge.qq

    def admin(self, action, params, guard):
        self.assertTrue(guard())
        uid = params['user_id']
        if action == 'get_group_member_info':
            return dict(params, role=self.role if uid == 9 else self.target,
                        shut_up_timestamp=self.until.get(uid, 0))
        self.assertEqual(action, 'set_group_ban')
        self.writes.append((action, params))
        seconds = params['duration']
        self.until[uid] = int(time.time()) + seconds
        self.mod.notice(dict(post_type='notice', notice_type='group_ban', self_id=9, group_id=10,
                             user_id=uid, operator_id=9, sub_type='ban' if seconds else 'lift_ban',
                             duration=seconds, time=int(time.time())), 1)

    def call(self, action, params, guard, *, room, peer):
        self.assertTrue(guard())
        self.assertEqual(room, '10')
        if action == 'get_group_member_list':
            return self.roster
        if action == 'get_msg':
            mid = params['message_id']
            return dict(message_id=mid, group_id=10, message_type='group',
                        sender=dict(user_id=self.messages[mid]))
        self.assertEqual(action, 'delete_msg')
        self.writes.append((action, params))

    def turn(self, query, *, raw=None, recall=False, text='把测试甲禁言一分钟'):
        ask = mate_tools.Ask('10', '2', '31', '样例', 'p2', text, text, raw=raw)
        action = 'delete_msg' if recall else 'set_group_ban'

        def generate(system, body, images, now):
            results = body['tool_results']
            if not results:
                return dict(move='lookup', calls=[dict(op='snow_docs', q=action),
                                                  dict(op='members', **query)])
            if results[-1]['op'] == 'members':
                result = results[-1]['result']
                if result['status'] == 'ok':
                    params = (dict(message_id=result['message_id']) if recall else
                              dict(user_id=result['user_id'], duration=60))
                    name = results[0]['result']['docs'][0]['action']
                    return dict(move='lookup', calls=[dict(op='qq_action', action=name, params=params)])
            return dict(move='answer', text=results[-1]['result'].get('message', '没有找到对象'))

        return mate_tools.collect(self.app, self.db, NS(generate=generate), ask,
                                  now=int(time.time()), guard=lambda: True)

    def scripted(self, *batches, raw=None, answer='模型声称没有执行', guard=lambda: True, mid='31'):
        ask = mate_tools.Ask('10', '2', mid, '样例', 'p2', '合成请求', '合成请求', raw=raw)
        steps = iter(batches)
        def generate(system, body, images, now):
            calls = next(steps, None)
            if callable(calls):
                calls = calls(body['tool_results'])
            if calls:
                return dict(move='lookup', calls=calls)
            return dict(move='answer', text=answer)
        return mate_tools.collect(self.app, self.db, NS(generate=generate), ask,
                                  now=int(time.time()), guard=guard)

    @staticmethod
    def ban(uid, seconds=90):
        return dict(op='qq_action', action='set_group_ban', params=dict(user_id=uid, duration=seconds))

    def test_requested_mute_ignores_cooling(self):
        self.app.moderation_state = lambda *_: dict(available=True, emotion='平静')
        self.assertEqual(self.run_action(user_id=3, duration=300)['status'], 'ok')
        with patch.object(moderation, '_now', return_value=int(time.time()) + 70):
            self.mod._maintenance()
            self.assertTrue(self.mod._q.empty())
            self.assertTrue(self.mod.status('10')['active'][0]['can_release'])
        self.assertEqual(self.run_action(user_id=3, duration=0, mid='33')['status'], 'ok')
        self.assertEqual([p['duration'] for _, p in self.writes], [300, 0])

    def test_requested_mute_ignores_apology(self):
        self.assertEqual(self.run_action(user_id=3, duration=300)['status'], 'ok')
        packet = dict(_single=True, moderation='release', signal='apology', evidence='抱歉')
        self.assertFalse(self.mod.submit('10', '3', '32', moderation._now(), '抱歉', 'direct',
                                         packet, dict(available=True, emotion='缓和')))
        self.assertTrue(self.mod._q.empty())
        self.assertEqual(self.mod.status('10')['active'][0]['seconds'], 300)

    def test_only_explicit_moderation_targets(self):
        self.messages[31] = 2
        for action, params, field in (
                ('set_group_ban', {}, 'user_id'), ('set_group_ban', dict(userId=3), 'user_id'),
                ('set_group_ban', dict(duration=0), 'user_id'),
                ('delete_msg', {}, 'message_id'), ('delete_msg', dict(id=81), 'message_id')):
            with self.subTest(action=action, keys=list(params)):
                result = self.run_action(action, **params)
                self.assertEqual(result['status'], 'refused')
                self.assertIn(field, result['message'])
        self.assertFalse(self.writes)
        self.assertEqual(self.run_action(user_id='$actor')['status'], 'ok')
        self.assertEqual(self.run_action('delete_msg', message_id='$message')['status'], 'ok')
        self.assertEqual(self.writes[0][1]['user_id'], 2)
        self.assertEqual(self.writes[1][1]['message_id'], 31)

    def test_required_target_in_guide_and_fields(self):
        for action, key in [('set_group_ban', 'user_id'), ('delete_msg', 'message_id')]:
            with self.subTest(action=action):
                template = qq_scaffold.template(action)
                field = next(f for f in template['fields'] if f['name'] == key)
                self.assertEqual((field['required'], field['binding']), (True, ''))
                self.assertIn('必填', template['notice'])
                self.assertIn(key + ' 必填', qq_broker._GUIDE)

    def test_receipts_prefer_group_card_and_hide_accounts(self):
        def member(action, params, guard):
            row = self.admin(action, params, guard)
            if row and params['user_id'] == 3:
                row.update(card='合成名片', nickname='合成昵称')
            return row
        self.wire.moderation = member
        for result in (self.run_action(user_id=3), self.run_action(user_id=3, duration=0, mid='32'),
                       self.run_action('delete_msg', message_id=81, known=[81])):
            self.assertEqual(result['status'], 'ok')
            self.assertIn('合成名片', result['message'])
            self.assertNotIn('合成昵称', result['message'])
        self.app.directory.roster['10'] = dict(members={'4': dict(name='123456789')})
        result = self.run_action(user_id=4)
        self.assertIn('对方', result['message'])
        self.assertNotIn('123456789', result['message'])
        self.assertNotIn('合成名片', self.mod._file.read_text())

    def test_lookup_card_reaches_authoritative_receipt(self):
        found = self.scripted([dict(op='members', q='测试甲')], [self.ban(3)])
        self.assertIn('样例名片', found.text)
        self.assertIn('90 秒', found.text)
        self.assertNotIn('模型声称', found.text)
        self.assertEqual(found.text, found.session.events[-1]['result']['message'])

    def test_mixed_results_keep_other_answer_after_receipts(self):
        self.wire.policy_call = lambda *a, **kw: dict(group_name='合成群名')
        found = self.scripted([self.ban(3), dict(op='qq_action', action='get_group_info')],
                              answer='群名是合成群名。')
        self.assertFalse(found.error)
        self.assertTrue(found.text.startswith(found.session.events[0]['result']['message']))
        self.assertTrue(found.text.endswith('群名是合成群名。'))
        alone = self.scripted([dict(op='snow_docs', q='set_group_ban'), self.ban(4)])
        self.assertEqual(alone.text, alone.session.events[-1]['result']['message'])

    def test_out_of_scope_refusal_and_failed_read_cannot_become_success(self):
        call = self.ban(3)
        call['params']['group_id'] = 11
        found = self.scripted([call], answer='都成功了')
        self.assertIn('当前群', found.text)
        self.assertNotIn('都成功了', found.text)
        self.role = 'member'
        def failed(*args, **kwargs):
            raise OSError()
        self.wire.policy_call = failed
        found = self.scripted([self.ban(3), dict(op='qq_action', action='get_group_info')], answer='都成功了')
        self.assertEqual(found.text, found.session.events[0]['result']['message'])
        self.assertFalse(self.writes)

    def test_success_then_unidentified_reports_both(self):
        found = self.scripted([self.ban(3), dict(op='members', q='不存在的对象')])
        self.assertTrue(found.text.startswith(found.session.events[0]['result']['message']))
        self.assertIn('没找到', found.text)
        self.assertEqual(len(self.writes), 1)

    def test_multiple_mentions_are_explicit(self):
        raw = [dict(type='at', data=dict(qq=n)) for n in (9, 3, 4, 3)]
        found = self.scripted([dict(op='members', source='at')],
                              lambda events: [self.ban(uid) for uid in events[-1]['result']['user_ids']], raw=raw)
        self.assertFalse(found.error)
        self.assertCountEqual([p['user_id'] for _, p in self.writes], [3, 4])
        self.assertEqual(found.text.count('90 秒'), 2)
        self.assertNotIn('问清', found.text)

    def test_a_missing_name_neither_blocks_nor_hides_the_found_one(self):
        found = self.scripted([dict(op='members', q='测试甲'), dict(op='members', q='查无此人')],
                              [self.ban(3), self.ban(5)])
        self.assertEqual([p['user_id'] for _, p in self.writes], [3])
        self.assertIn('90 秒', found.text)
        self.assertIn('没找到', found.text)
        self.writes.clear()
        found = self.scripted([dict(op='members', q='查无此人'), dict(op='members', q='测试甲')],
                              [self.ban(3)], answer='第二个人没找到', mid='32')
        self.assertEqual(len(self.writes), 1)
        self.assertIn('90 秒', found.text)
        self.assertIn('第二个人没找到', found.text)

    def test_every_mentioned_target_fits_in_the_step_limit(self):
        self.app.settings['moderation'] = dict(muteMaxMinutes=10, perPersonDaily=20, perHour=60)
        raw = [dict(type='at', data=dict(qq=n)) for n in range(11, 19)]
        def rest(_):
            done = {p['user_id'] for _, p in self.writes}
            return [self.ban(n) for n in range(11, 19) if n not in done]
        self.scripted([dict(op='snow_docs', q='set_group_ban'), dict(op='members', source='at')],
                      *[rest]*6, raw=raw)
        self.assertCountEqual([p['user_id'] for _, p in self.writes], range(11, 19))

    def test_a_corrected_call_replaces_its_own_refusal_only(self):
        wrong = dict(op='qq_action', action='set_group_ban', params=dict(userId=3, duration=90))
        found = self.scripted([wrong], [self.ban(8)], [self.ban(3)])
        self.assertNotIn('请明确填写', found.text)
        self.assertIn('保护名单', found.text)
        self.assertIn('90 秒', found.text)
        self.target = 'admin'
        found = self.scripted(*[[self.ban(4)]]*6, mid='32')
        self.assertEqual(found.text.count('对方是群主或管理员'), 1)

    def test_deadline_during_or_after_an_unconfirmed_write_says_unknown(self):
        resume = threading.Event()
        self.addCleanup(resume.set)
        def slow(action, params, guard):
            result = self.admin(action, params, guard)
            if action == 'set_group_ban':
                resume.wait(5)
            return result
        self.wire.moderation = slow
        try:
            with patch.object(mate_tools, '_SECONDS', 1.5):
                found = self.scripted([self.ban(3)])
        finally:
            resume.set()
        self.assertEqual(len(self.writes), 1)
        self.assertEqual(found.error, '')
        self.assertIn('结果未知', found.text)
        def lost(action, params, guard):
            result = self.admin(action, params, guard)
            if action == 'set_group_ban':
                raise TimeoutError()
            return result
        self.wire.moderation = lost
        stall = threading.Event()
        self.addCleanup(stall.set)
        try:
            with patch.object(mate_tools, '_SECONDS', 1.5):
                found = self.scripted([self.ban(4)], lambda _: stall.wait(5) and None, mid='32')
        finally:
            stall.set()
        self.assertEqual(found.error, '')
        self.assertIn('结果未知', found.text)

    def test_exact_match_and_miss_recovery(self):
        self.roster.append(dict(user_id=4, card='测试甲追加', nickname='样例名片追加'))
        for i, q in enumerate(('测试甲', '样例名片')):
            with self.subTest(q=q):
                found = self.scripted([dict(op='members', q='查无此人'), dict(op='members', q=q)],
                                      [self.ban(3)], mid=str(31+i))
                self.assertEqual(found.session.events[1]['result'].get('user_id'), '3')
                self.assertIn('90 秒', found.text)
                self.assertNotIn('没找到', found.text)
        self.assertEqual(len(self.writes), 2)

    def test_true_tie_survives_other_lookups(self):
        self.roster.append(dict(user_id=4, card='测试甲'))
        found = self.scripted([dict(op='members', q='测试甲'), dict(op='members', q='查无此人'),
                               dict(op='members', q='样例名片'), self.ban(3)])
        self.assertIn('问清', found.text)
        self.assertEqual(found.session.events[-1]['result']['status'], 'refused')
        self.assertFalse(self.writes)

    def test_miss_then_refused_write_can_retry_after_unique_match(self):
        found = self.scripted([dict(op='members', q='查无此人'), self.ban(3)],
                              [dict(op='members', q='测试甲'), self.ban(3)])
        self.assertEqual(len(self.writes), 1)
        self.assertIn('90 秒', found.text)
        self.assertNotIn('没找到', found.text)

    def test_explicit_mute_can_replace_own_foreign_or_stale_mute(self):
        self.until[3] = int(time.time()) + 400
        self.assertEqual(self.run_action(user_id=3, duration=60)['status'], 'ok')
        self.assertEqual(self.run_action(user_id=3, duration=240, mid='32')['status'], 'ok')
        self.assertEqual(self.run_action(user_id=4, duration=150)['status'], 'ok')
        self.until[4] = 0
        self.assertEqual(self.run_action(user_id=4, duration=80, mid='33')['status'], 'ok')
        self.assertEqual([p['duration'] for _, p in self.writes], [60, 240, 150, 80])
        self.assertCountEqual([o['seconds'] for o in self.mod.status('10')['active']], [240, 80])

    def test_timeout_after_write_preserves_receipt_but_interrupt_drops_it(self):
        resume = threading.Event()
        self.addCleanup(resume.set)
        def stall(events):
            resume.wait(10)
        with patch.object(mate_tools, '_SECONDS', 1.5):
            found = self.scripted([self.ban(3)], stall)
        resume.set()
        self.assertEqual(len(self.writes), 1)
        self.assertEqual(found.error, '')
        self.assertIn('90 秒', found.text)
        interrupted = threading.Event()
        found = self.scripted([self.ban(4)], lambda _: interrupted.set(), guard=lambda: not interrupted.is_set())
        self.assertEqual(len(self.writes), 2)
        self.assertEqual((found.text, found.urls, found.error), ('', (), '中断了'))

    def test_presend_refusal_can_retry_same_request(self):
        def busy(action, params, guard):
            if action == 'set_group_ban':
                raise ValueError('busy')
            return self.admin(action, params, guard)
        self.wire.moderation = busy
        self.assertEqual(self.run_action(user_id=3)['status'], 'refused')
        self.wire.moderation = self.admin
        self.assertEqual(self.run_action(user_id=3)['status'], 'ok')
        self.assertEqual(self.run_action(user_id=3)['status'], 'duplicate')
        self.assertEqual(len(self.writes), 1)
        self.assertEqual([r['status'] for r in self.mod.status('10')['recent']], ['sent', 'blocked'])

    def test_presend_recall_retry_in_same_loop(self):
        def busy(action, params, guard, **kw):
            if action == 'delete_msg':
                self.wire.policy_call = self.call
                raise ValueError('busy')
            return self.call(action, params, guard, **kw)
        self.wire.policy_call = busy
        call = dict(op='qq_action', action='delete_msg', params=dict(message_id=82))
        found = self.scripted([call], [call])
        self.assertEqual([e.get('result', {}).get('status') for e in found.session.events], ['refused', 'ok'])
        self.assertEqual(len(self.writes), 1)

    def test_recall_keeps_legacy_dedup_after_blocked_event_expires(self):
        self.assertEqual(self.run_action('delete_msg', message_id=82)['status'], 'ok')
        self.mod._records[0]['source'] = self.mod._hash('10', 'qq-recall', '82')
        self.mod._records[0]['status'] = 'unknown'
        self.mod._save()
        self.app.moderator = moderation.Moderator(self.app)
        self.assertEqual(self.run_action('delete_msg', message_id=82)['status'], 'unknown')
        self.assertEqual(len(self.writes), 1)

    def test_failed_member_reply_checks_list_once_except_timeout(self):
        for error, rows, absent, count in [(OSError, [], True, 1), (OSError, self.roster, False, 1),
                                           (OSError, [{}], False, 1), (TimeoutError, [], False, 0)]:
            with self.subTest(error=error, absent=absent, rows=len(rows)):
                calls = []
                def lookup(action, params, guard):
                    if params['user_id'] == 3:
                        raise error('unconfirmed')
                    return self.admin(action, params, guard)
                def listing(action, params, guard, **kw):
                    calls.append(action)
                    return rows
                self.wire.moderation, self.wire.policy_call = lookup, listing
                result = self.run_action(user_id=3)
                self.assertEqual(result['status'], 'refused')
                self.assertEqual(calls, ['get_group_member_list'] * count)
                self.assertEqual('不在群' in result['message'], absent)
                self.assertFalse(self.writes)

    @requires_sdk
    def test_group_reads_supply_open_write_arguments(self):
        feed = dict(user=dict(uin=2), id='public')
        comment = dict(user=dict(uin=2), id='comment')
        cases = [
            ('get_doubt_friends_add_request', {}, [dict(flag='sample', group_code='11')], 'set_doubt_friends_add_request',
             lambda d: dict(flag=d[0]['flag'], approve=True)),
            ('get_qzone_public_feeds', {}, dict(feeds=[feed]), 'set_qzone_public_like',
             lambda d: dict(feed=d['feeds'][0])),
            ('get_qzone_public_feed_detail', dict(feed=feed), dict(comments=[comment]), 'reply_qzone_public_feed',
             lambda d: dict(feed=feed, comment=d['comments'][0], content='样例')),
            ('get_qzone_public_comments', dict(feed=feed, cursor=''), dict(comments=[comment]),
             'set_qzone_public_comment_like', lambda d: dict(feed=feed, comment=d['comments'][0])),
            ('get_qzone_msg_list', {}, dict(msglist=[dict(tid='first')]), 'set_qzone_msg_right',
             lambda d: dict(tid=d['msglist'][0]['tid'], ugc_right=1)),
            ('get_qzone_msg_list', dict(target_uin='$self'), dict(msglist=[dict(tid='second')]), 'comment_qzone',
             lambda d: dict(tid=d['msglist'][0]['tid'], content='样例')),
            ('list_filesets', {}, [dict(fileset_id='file')], 'rename_flash_file',
             lambda d: dict(fileset_id=d[0]['fileset_id'], new_name='样例')),
        ]
        for read, params, data, write, bind in cases:
            with self.subTest(read=read, write=write):
                calls = []
                def wire(action, args, guard, **kw):
                    calls.append((action, args))
                    return data if action == read else {}
                self.wire.policy_call = wire
                found = self.scripted([dict(op='qq_action', action=read, params=params)],
                                      lambda events: [dict(op='qq_action', action=write,
                                                          params=bind(events[-1]['result']['data']))])
                self.assertEqual([e['result']['status'] for e in found.session.events], ['ok', 'ok'])
                self.assertEqual([a for a, _ in calls], [read, write])
                self.assertEqual(calls[-1][1], bind(data))
        self.assertFalse(self.broker.grants.pending())

    @requires_sdk
    def test_no_private_feed_messages_or_credentials_in_group(self):
        calls = []
        self.wire.policy_call = lambda *args, **kw: calls.append(args)
        for name, params in [('get_qzone_msg_list', dict(target_uin='$actor')),
                             ('get_qzone_msg_list', dict(targetUin=3)), ('get_qzone_msg_list', dict(user_id=3)),
                             ('get_qzone_msg_list', dict(target_uin=9, uin=3)),
                             ('get_qzone_feeds', {}), ('get_friend_msg_history', {}), ('get_credentials', {})]:
            found = self.scripted([dict(op='qq_action', action=name, params=params)])
            self.assertEqual(found.session.events[0]['result']['status'], 'refused')
        self.assertFalse(calls)

    def test_old_policy_does_not_limit_workbench_and_full_day_survives_reload(self):
        policy = self.app.home / 'moderation-policy.json'
        doc = json.loads(policy.read_text())
        doc['limits'] = dict(seconds=600, per_user=2, global_hour=5)
        policy.write_text(json.dumps(doc))
        self.app.settings['moderation'] = dict(muteMaxMinutes=10, perPersonDaily=20, perHour=60)
        self.mod = self.app.moderator = moderation.Moderator(self.app)
        self.assertEqual(self.mod.status('10')['limits'], dict(seconds=600, per_user=20, global_hour=60))
        now = int(time.time())
        # Fill both retained days. After another hour, a 22-hour-old batch
        # still counts against the target's day but not the hourly allowance.
        self.assertEqual(self.run_action(user_id=3)['status'], 'ok')
        record = self.mod._records.pop()
        for i in range(48 * 60):
            hours = 47 - i // 60
            uid = 3 if hours == 22 and i % 60 < 20 else 100 + i
            self.mod._records.append(dict(record, id=f'{i:032x}', source=self.mod._hash('source', i),
                                          target=self.mod._hash('target', uid), at=now-hours*3600))
        self.mod._save()
        self.mod = self.app.moderator = moderation.Moderator(self.app)
        self.assertTrue(self.mod.status('10')['enabled'])
        self.assertEqual(len(self.mod._records), 48 * 60)
        self.assertIn('每小时', self.run_action(user_id=4)['message'])
        with patch.object(moderation, '_now', return_value=now+3600):
            self.assertEqual(self.run_action(user_id=4)['status'], 'ok')
            self.assertIn('每天', self.run_action(user_id=3, mid='33')['message'])
        with patch.object(moderation, '_now', return_value=now+7200):
            self.assertEqual(self.run_action(user_id=3, mid='33')['status'], 'ok')
        policy.write_text('{}')
        self.assertFalse(self.mod.status('10')['enabled'])
        self.assertFalse(moderation.Moderator(self.app).status('10')['enabled'])
        policy.unlink()
        self.assertFalse(moderation.Moderator(self.app).status('10')['enabled'])

    def test_named_mute(self):
        found = self.turn(dict(q='测试甲'))
        self.assertFalse(found.error)
        self.assertEqual(self.writes, [('set_group_ban', dict(group_id=10, user_id=3, duration=60))])
        self.assertEqual(found.session.events[-1]['result']['status'], 'ok')
        self.assertFalse(self.broker.snapshot()['requests'])

    def check_target(self, source, raw):
        found = self.turn(dict(source=source), raw=raw, text='把他禁言一分钟')
        self.assertFalse(found.error)
        self.assertEqual(found.session.events[-1]['result']['status'], 'ok')
        self.assertEqual(self.writes, [('set_group_ban', dict(group_id=10, user_id=3, duration=60))])

    def test_wire_frames_and_receipts(self):
        # Exercise the production OneBot adapter, including both pending slots.
        wire = object.__new__(onebot.OneBot)
        wire.rooms, wire.bot, wire.halt, wire.generation = ['10'], '9', self.app.halt, 1
        frames = []
        def send(frame):
            pos = {126: 4, 127: 10}.get(frame[1] & 127, 2)
            mask = frame[pos:pos+4]
            row = json.loads(bytes(b ^ mask[i % 4] for i, b in enumerate(frame[pos+4:])))
            pending = wire._current.admin or wire._current.extension_pending
            self.assertEqual(row['echo'], pending.echo)
            action, params = row['action'], row['params']
            frames.append((action, params))
            if wire._current.admin:
                reply = self.admin(action, params, lambda: True)
            else:
                reply = self.call(action, params, lambda: True, room='10', peer='')
            pending.result = (reply,)
            pending.ready.set()
        wire._current = NS(closed=False, lock=threading.RLock(), admin=None, extension_pending=None,
                           sendall=send)
        self.app.transport = wire
        self.assertEqual(self.turn(dict(q='测试甲')).text, '样例名片：已禁言 60 秒。')
        self.assertEqual(self.run_action('delete_msg', message_id=82)['status'], 'ok')
        self.assertEqual([p for a, p in frames if a == 'set_group_ban'],
                         [dict(group_id=10, user_id=3, duration=60)])
        self.assertEqual(frames[-1], ('delete_msg', {'message_id': 82}))
        self.assertIsNone(wire._current.admin)
        self.assertIsNone(wire._current.extension_pending)

    def test_refusal_cannot_be_reported_as_success(self):
        self.role = 'member'
        script = iter([dict(move='lookup', calls=[dict(op='qq_action', action='set_group_ban',
                                                       params=dict(user_id=3))]),
                       dict(move='answer', text='操作成功')])
        ask = mate_tools.Ask('10', '2', '31', '样例', 'p2', '请禁言', '请禁言')
        found = mate_tools.collect(self.app, self.db, NS(generate=lambda *args: next(script)), ask,
                                   now=int(time.time()), guard=lambda: True)
        self.assertEqual(found.text, '对方：我不是这个群的管理员。')
        self.assertFalse(self.writes)

    def test_cross_group_worker_uses_the_existing_grant(self):
        script = iter([dict(move='lookup', calls=[dict(op='qq_action', action='set_group_name',
                                                       params=dict(group_id=11, group_name='新名字'))]),
                       dict(move='answer', text='待授权')])
        ask = mate_tools.Ask('10', '2', '31', '样例', 'p2', '改群名', '改群名')
        found = mate_tools.collect(self.app, self.db, NS(generate=lambda *args: next(script)), ask,
                                   now=int(time.time()), guard=lambda: True)
        self.assertEqual(found.session.events[-1]['result']['status'], 'needs_grant')
        self.assertEqual(self.broker.grants.pending()[0]['scope'], '11')
        self.assertFalse(self.writes)

    def test_mention_ignores_bot(self):
        self.check_target('at', dict(message=[dict(type='at', data=dict(qq='9')),
                                              dict(type='at', data=dict(qq=3))]))

    def test_quote_uses_message_author(self):
        self.check_target('quote', dict(raw_message='[CQ:reply,id=81]'))

    def test_ambiguous_name_blocks_even_a_guessed_write(self):
        self.roster.extend([dict(user_id=i, nickname='填充'*60) for i in range(20, 300)])
        self.roster.append(dict(user_id=4, card='测试甲'))
        found = self.turn(dict(q='测试甲'))
        self.assertIn('问清', found.text)
        self.assertNotIn('user_id', found.session.events[-1]['result'])
        result, _ = found.session.tools['qq_action'].execute('set_group_ban', dict(user_id=3))
        self.assertEqual(result['status'], 'refused')
        self.assertFalse(self.writes)

    def test_quote_recall(self):
        found = self.turn(dict(source='quote'), raw=dict(message=[dict(type='reply', data=dict(id='81'))]),
                          recall=True, text='撤回这条')
        self.assertFalse(found.error)
        self.assertEqual(found.session.events[-1]['result']['status'], 'ok')
        self.assertEqual(self.writes, [('delete_msg', dict(message_id=81))])
        self.assertEqual(self.mod.status('10')['recent'][0]['action'], 'recall')

    def run_action(self, name='set_group_ban', *, mid='31', known=(), **params):
        return self.broker.execute(name, params, dict(room='10', peer='2', bot='9',
                                                     message=mid, message_ids=known))

    def test_self_recall_does_not_need_admin_or_take_quota(self):
        self.app.settings['moderation'] = dict(moderation.DEFAULTS, perHour=1, perPersonDaily=1)
        self.role = 'member'
        self.assertEqual(self.run_action('delete_msg', message_id=82)['status'], 'ok')
        self.role = 'admin'
        self.assertEqual(self.run_action(user_id=3)['status'], 'ok')
        self.messages[83] = 9
        self.assertEqual(self.run_action('delete_msg', message_id=83)['status'], 'ok')
        self.assertEqual([x[0] for x in self.writes], ['delete_msg', 'set_group_ban', 'delete_msg'])

    def test_refusals(self):
        def refused(reason, *args, **params):
            result = self.run_action(*args, **params)
            self.assertEqual(result['status'], 'refused')
            self.assertIn(reason, result['message'])
            self.assertFalse(self.writes)
        for uid in (1, 8, 9):
            refused('保护名单', user_id=uid)
        self.role = 'member'
        refused('我不是这个群的管理员', user_id=3)
        self.role = 'owner'
        for self.target in ('admin', 'owner'):
            refused('群主或管理员', user_id=3)
            refused('群主或管理员', 'delete_msg', message_id=81, known=['81'])
        self.target = 'member'
        refused('当前群聊', 'delete_msg', message_id=81)
        refused('当前群', group_id=11, user_id=3)
        for seconds in (-1, True, 0.5, '0'):
            refused('整数秒', user_id=3, duration=seconds)
        for control, name, params in (
                ('moderateRelease', 'set_group_ban', dict(user_id=3, duration=0)),
                ('moderateMute', 'set_group_ban', dict(user_id=3)),
                ('moderateRecall', 'delete_msg', dict(message_id=82))):
            self.app.controls[control] = False
            refused('关闭', name, **params)
            self.app.controls[control] = True
        self.wire.moderation = lambda a, p, g: self.admin(a, p, g) if p['user_id'] == 9 else {}
        refused('不在群', user_id=3)
        self.mod.toggle(False)
        refused('关闭', user_id=3)

    def test_wrong_group_or_sender_never_recalled(self):
        for row in (dict(group_id=11, message_id=82, user_id=9),
                    dict(group_id=10, message_id=81, user_id=9),
                    dict(group_id=10, message_id=82, user_id=3, sender=dict(user_id=9)),
                    dict(group_id=10, message_id=82, user_id=8)):
            self.wire.policy_call = lambda *a, **kw: row
            result = self.run_action('delete_msg', message_id=82, known=[82])
            self.assertEqual(result['status'], 'refused')
        self.assertFalse(self.writes)

    def test_page_limits_active_and_release(self):
        self.app.settings['moderation'] = dict(moderation.DEFAULTS, muteMaxMinutes=3, perPersonDaily=1)
        result = self.run_action(user_id=3, duration=3600)
        self.assertEqual(result['data']['duration'], 180)
        self.assertIn('180 秒', result['message'])
        active, = self.mod.status('10')['active']
        self.assertEqual((active['seconds'], active['can_release']), (180, True))
        self.assertTrue(self.mod.release('10', active['id']))
        worker = threading.Thread(target=self.mod.run, daemon=True)
        worker.start()
        try:
            self.mod._q.join()
        finally:
            self.app.halt.set()
            worker.join(2)
            self.app.halt.clear()
        self.assertFalse(worker.is_alive())
        self.assertFalse(self.mod.status('10')['active'])
        self.assertEqual([p['duration'] for _, p in self.writes], [180, 0])
        result = self.run_action(user_id=3, mid='32')
        self.assertEqual(result['status'], 'refused')
        self.assertIn('每天', result['message'])
        self.assertEqual(self.run_action(user_id=4)['data']['duration'], 180)
        self.app.settings['moderation']['perHour'] = 3
        self.assertIn('每小时', self.run_action(user_id=5)['message'])
        self.assertEqual(len(self.writes), 3)

    def test_release_foreign_mute(self):
        self.until[3] = int(time.time()) + 500
        self.assertFalse(self.mod.release('10', 'unowned'))
        self.assertEqual(self.run_action(user_id=3, duration=0)['status'], 'ok')
        self.assertEqual(self.writes, [('set_group_ban', dict(group_id=10, user_id=3, duration=0))])

    def test_unknown_mute_and_recall_survive_restart_without_retry(self):
        def no_ack(action, params, guard):
            value = self.admin(action, params, guard)
            if action == 'set_group_ban':
                raise TimeoutError()
            return value
        def no_delete_ack(action, params, guard, **kw):
            value = self.call(action, params, guard, **kw)
            if action == 'delete_msg':
                self.messages.clear()
                raise OSError()
            return value
        self.wire.moderation = no_ack
        self.wire.policy_call = no_delete_ack
        for _ in range(2):
            self.assertEqual(self.run_action(user_id=3)['status'], 'unknown')
            self.assertEqual(self.run_action('delete_msg', message_id=82)['status'], 'unknown')
            self.mod = self.app.moderator = moderation.Moderator(self.app)
        self.assertEqual(len(self.writes), 2)
        self.assertEqual([r['status'] for r in self.mod.status('10')['recent']], ['unknown']*2)
        self.assertFalse(self.mod.status('10')['active'])
        self.assertEqual(self.broker.snapshot()['receipts'][0]['status'], 'unknown')

    def test_parallel_identical_calls_and_receiver_notice(self):
        def from_receiver(packet, generation):
            done = threading.Event()
            def receive():
                deliver(packet, generation)
                done.set()
            threading.Thread(target=receive, daemon=True).start()
            self.assertTrue(done.wait(1), 'receiver blocked behind caller')
        deliver = self.mod.notice
        self.mod.notice = from_receiver
        results = []
        threads = [threading.Thread(target=lambda: results.append(self.run_action(user_id=3)['status']))
                   for _ in range(6)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(2)
        self.assertCountEqual(results, ['ok'] + ['duplicate'] * 5)
        self.assertEqual(len(self.writes), 1)
        self.assertTrue(self.mod.status('10')['active'][0]['can_release'])

    def test_preflight_busy_and_presend_refusal_are_not_missing_or_unknown(self):
        for stage in ('member', 'write'):
            def busy(action, params, guard):
                if (action == 'set_group_ban' and stage == 'write' or
                        action == 'get_group_member_info' and params['user_id'] == 3 and stage == 'member'):
                    raise ValueError('busy')
                return self.admin(action, params, guard)
            self.wire.moderation = busy
            result = self.run_action(user_id=3)
            self.assertEqual(result['status'], 'refused')
            self.assertNotIn('不在群', result['message'])
        self.assertFalse(self.writes)
        self.assertEqual(self.mod.status('10')['recent'][0]['status'], 'blocked')
        self.wire.moderation = self.admin
        self.assertEqual(self.run_action(user_id=3, mid='32')['status'], 'ok')

    def test_timeout_while_waiting_for_admin_slot_cannot_write_late(self):
        entered = threading.Event()
        finished = threading.Event()
        execute = self.mod.execute
        def wait(*args):
            entered.set()
            try:
                return execute(*args)
            finally:
                finished.set()
        self.mod.execute = wait
        self.addCleanup(finished.wait, 3)
        with self.mod._serial, patch.object(mate_tools, '_SECONDS', 1.5):
            found = self.turn(dict(q='样例名片'))
            self.assertTrue(entered.is_set())
            self.assertEqual(found.error, '超时了')
        self.assertTrue(finished.wait(1))
        self.assertFalse(self.writes)

    def test_control_change_after_lookup_cancels_the_write(self):
        def revoke(action, params, guard):
            result = self.admin(action, params, guard)
            if params['user_id'] == 3:
                self.app.controls['moderateMute'] = False
            return result
        self.wire.moderation = revoke
        self.assertEqual(self.run_action(user_id=3)['status'], 'refused')
        self.assertFalse(self.writes)

    def test_auto_mute_does_not_prevent_recall_of_the_same_message(self):
        packet = dict(moderation='mute', signal='insult', evidence='废物', _single=True)
        self.assertTrue(self.mod.submit('10', '3', '81', int(time.time()), '你是个废物', 'direct',
                                        packet, dict(available=True, emotion='生气')))
        self.mod._process(self.mod._q.get_nowait())
        self.assertEqual(self.writes[0][1]['duration'], 120)
        self.assertEqual(self.run_action('delete_msg', message_id=81, known=[81])['status'], 'ok')
        self.assertEqual(self.writes[-1], ('delete_msg', {'message_id': 81}))


OPEN = set("""
    set_group_whole_ban set_group_name set_group_remark set_group_portrait set_group_search
    set_group_add_option set_group_member_invite_policy set_group_member_permissions
    set_group_new_member_history_visibility set_group_anonymous set_group_anonymous_ban
    set_group_special_title set_group_robot_add_option set_group_admin_receive_verify
    set_group_add_request _send_group_notice move_group_file rename_group_file
    rename_group_file_folder trans_group_file create_flash_task rename_flash_file
    set_friend_add_request set_doubt_friends_add_request set_qq_avatar set_qq_profile
    click_inline_keyboard_button send_qzone_msg comment_qzone set_qzone_profile set_qzone_ban
    set_qzone_msg_right comment_qzone_public_feed reply_qzone_public_feed forward_qzone_public_feed
    set_qzone_public_like set_qzone_public_upvote set_qzone_public_follow set_qzone_public_comment_like
""".split())
GATED = set("""
    set_group_kick set_group_kick_members set_group_leave delete_friend set_group_admin
    set_group_admin_permissions delete_group_file delete_group_file_folder delete_group_folder
    del_group_album_media delete_flash_file _del_group_notice delete_custom_face delete_qzone_msg
    delete_qzone_public_comment delete_qzone_public_reply upload_file_stream test_download_stream
""".split())


class ScopeMatrix(unittest.TestCase):
    def setUp(self):
        self.ctx = dict(room='10', bot='9', peer='2', message='31')
        self.calls = []
        def call(action, params, guard, **kw):
            self.calls.append((action, params))
        self.broker = qq_broker.Broker(NS(app=NS(transport=NS(connected=True, policy_call=call))))

    def test_open_in_scope_only_and_local_paths_always_refused(self):
        for name in sorted(OPEN):
            with self.subTest(action=name):
                run = lambda **p: self.broker.execute(name, p, self.ctx)
                self.assertEqual(qq_policy.tier(name), 'free')
                if name not in snow_catalog.ACTIONS:
                    self.assertEqual(run()['status'], 'unavailable')
                    continue
                self.assertEqual(run()['status'], 'ok')
                self.assertEqual(self.calls[-1][0], name)
                if '_group_' in name:
                    self.assertEqual(self.calls[-1][1]['group_id'], 10)
                before = len(self.calls)
                for params, scope in ((dict(group_id=11), '11'), (dict(user_id=7), 'private:7')):
                    if 'user_id' in params and qq_policy.FREE_WRITES[name] == 'group':
                        self.assertEqual(run(**params)['status'], 'ok')
                        self.assertEqual(self.calls[-1][1]['user_id'], 7)
                        before += 1
                        continue
                    self.assertEqual(run(**params)['status'], 'needs_grant')
                    self.assertEqual(self.broker.grants.pending()[-1]['scope'], scope)
                self.assertEqual(run(file='/tmp/local.png')['status'], 'refused')
                self.assertEqual(run(group_id=11, image='file:///tmp/local.png')['status'], 'refused')
                self.assertEqual(len(self.calls), before)

    def test_approval_and_sealed_lists(self):
        self.assertEqual(qq_policy.GRANT_ACTIONS, GATED)
        for name in GATED | qq_policy.SEALED_ACTIONS:
            with self.subTest(action=name):
                want = 'needs_grant' if name in GATED else 'sealed'
                if name not in snow_catalog.ACTIONS:
                    want = 'unavailable'
                result = self.broker.execute(name, {}, self.ctx)
                self.assertEqual(result['status'], want)
                if want == 'needs_grant':
                    self.assertTrue(self.broker.confirm(result['request_id'], True))
                    self.assertEqual(self.broker.execute(name, {}, self.ctx)['status'], 'ok')
                    self.assertEqual(self.calls.pop()[0], name)
                self.assertFalse(self.calls)
        self.assertEqual(qq_policy.tier('new_unknown_write'), 'grant')

    @requires_sdk
    def test_structured_media_and_space_targets(self):
        for name, params in (
                ('create_flash_task', dict(files=[dict(filePath='/tmp/a')])),
                ('create_flash_task', dict(files='abc', thumb_path='file:///tmp/thumb')),
                ('set_qq_avatar', dict(avatar='../x')), ('set_group_portrait', dict(portrait='/tmp/a')),
                ('_send_group_notice', dict(image='~/x')), ('send_qzone_msg', dict(images=['/tmp/a'])),
                ('comment_qzone', dict(images=['file:///tmp/x'])),
                ('reply_qzone_public_feed', dict(content=dict(pics=['/tmp/x'])))):
            with self.subTest(action=name):
                self.assertEqual(self.broker.execute(name, params, self.ctx)['status'], 'refused')
        for field in ('feed', 'comment', 'reply'):
            result = self.broker.execute('reply_qzone_public_feed', {field: dict(user=dict(uin='7'))}, self.ctx)
            self.assertEqual(result['status'], 'needs_grant')
            self.assertEqual(self.broker.grants.pending()[-1]['scope'], 'private:7')
        result = self.broker.execute('click_inline_keyboard_button', dict(data=dict(groupId='11')), self.ctx)
        self.assertEqual(result['status'], 'needs_grant')
        self.assertEqual(self.broker.grants.pending()[-1]['scope'], '11')
        self.assertFalse(self.calls)
        self.assertEqual(self.broker.execute('comment_qzone', dict(target_uin=2), self.ctx)['status'], 'ok')
        self.assertEqual(self.broker.execute('set_qq_profile', dict(user_id=9), self.ctx)['status'], 'ok')

    def test_group_members_and_nested_foreign_groups(self):
        for action in sorted(OPEN.intersection(snow_catalog.ACTIONS)):
            if qq_policy.FREE_WRITES[action] != 'group':
                continue
            with self.subTest(action=action):
                self.assertEqual(self.broker.execute(action, dict(user_id=7), self.ctx)['status'], 'ok')
                result = self.broker.execute(action, dict(user_id=7, data=[dict(groupCode=11)]), self.ctx)
                self.assertEqual(result['status'], 'needs_grant')
                self.assertEqual(self.broker.grants.pending()[-1]['scope'], '11')

    def test_misspelled_member_never_falls_back_to_the_asker(self):
        for action in ('set_group_special_title', 'set_group_admin_receive_verify'):
            if action not in snow_catalog.ACTIONS:
                continue
            for key in ('userId', 'targetUin', 'user'):
                with self.subTest(action=action, key=key):
                    self.calls.clear()
                    result = self.broker.execute(action, {key: 7}, self.ctx)
                    self.assertEqual(result['status'], 'refused')
                    self.assertIn('user_id', result['message'])
                    self.assertFalse(self.calls)

    def test_private_group_change_asks_for_the_group_number(self):
        ctx = qq_policy.Context(kind='private', room='', peer='2', message='31', bot='9', owner='1')
        result = self.broker.execute('set_group_name', dict(group_name='样例'), ctx)
        self.assertEqual(result['status'], 'refused')
        self.assertIn('group_id', result['message'])

    def test_private_join_request_uses_standing_private_grant(self):
        action = 'set_group_add_request'
        ctx = dict(kind='private', peer='2', bot='9', message='31')
        result = self.broker.execute(action, dict(flag='example'), ctx)
        self.assertEqual(result['status'], 'needs_grant')
        self.assertEqual(self.broker.grants.pending()[0]['scope'], 'private')
        self.assertTrue(self.broker.confirm(result['request_id'], True))
        for flag in ('first', 'second'):
            self.assertEqual(self.broker.execute(action, dict(flag=flag), ctx)['status'], 'ok')
        self.assertEqual(self.broker.execute(action, dict(group_id=11, flag='third'), ctx)['status'],
                         'needs_grant')
        self.assertEqual(self.broker.grants.pending()[0]['scope'], '11')

    @requires_sdk
    def test_slash_uuid_only_in_group_file_id(self):
        file_id = '/01234567-89Ab-cdef-0123-456789abcdef'
        for action in ('move_group_file', 'rename_group_file', 'trans_group_file',
                       'get_group_file_url', 'delete_group_file'):
            with self.subTest(action=action):
                run = lambda **p: self.broker.execute(action, p, self.ctx)
                result = run(file_id=file_id)
                if action == 'delete_group_file':
                    self.assertEqual(result['status'], 'needs_grant')
                    self.assertTrue(self.broker.confirm(result['request_id'], True))
                    result = run(file_id=file_id)
                self.assertEqual(result['status'], 'ok')
                self.assertEqual(self.calls[-1][1]['file_id'], file_id)
                for bad in ('/tmp/a', file_id+'/', file_id+'x', file_id[:-1], '//'+file_id, '/'+file_id[1:].replace('-', '')):
                    self.assertEqual(run(file_id=bad)['status'], 'refused')
                for bad in (dict(file=file_id), dict(data=dict(file_id=file_id)), dict(file_id=[file_id])):
                    self.assertEqual(run(**bad)['status'], 'refused')
        self.assertEqual(self.broker.execute('set_qq_avatar', dict(file_id=file_id), self.ctx)['status'], 'refused')


class Gateway(unittest.TestCase):
    """The real client, its reader thread, the broker and the journal. Only the socket is synthetic."""
    NO = dict(status='failed', retcode=1200, data=None, wording='not allowed')

    def setUp(self):
        self.rig = ToolActions()
        self.addCleanup(self.rig.doCleanups)
        self.rig.setUp()
        app = self.app = self.rig.app
        self.frames, self.answers, self.delay = [], {}, {}
        self.packets = queue.Queue()
        self.wire = app.transport = onebot.OneBot('ws://127.0.0.1:1/', 'synthetic', '9', ['10'],
                                                  lambda event: None, app.halt, lambda state: None)
        self.enterContext(patch.object(bridge, '_handshake'))
        self.enterContext(patch.object(bridge, '_events', lambda *a, **kw: iter(self.packets.get, None)))
        self.enterContext(patch.object(self.wire, '_refresh_qq_faces'))
        self.line = onebot._Wire(Mock(), app.halt)
        self.line.out = NS(sendall=self.receive)
        reader = threading.Thread(target=self.wire._read, args=(self.line,), daemon=True)
        self.addCleanup(reader.join, 3)
        self.addCleanup(self.packets.put, None)
        reader.start()
        until = time.monotonic() + 5
        while not self.wire.connected and time.monotonic() < until:
            time.sleep(.005)
        self.assertTrue(self.wire.connected)

    def receive(self, data):
        at = {126: 4, 127: 10}.get(data[1] & 127, 2)
        row = json.loads(bytes(b ^ data[at+i % 4] for i, b in enumerate(data[at+4:])))
        action, params = row['action'], row['params']
        if action == 'get_login_info':
            answer = dict(user_id=9)
        else:
            self.frames.append(action)
            answer = None
        if action == 'get_group_member_info':
            answer = dict(params, role='admin' if params['user_id'] == 9 else 'member', shut_up_timestamp=0)
        elif action == 'get_msg':
            answer = dict(message_id=params['message_id'], group_id=10, message_type='group', sender=dict(user_id=9))
        packet = dict(self.answers.get(action) or dict(status='ok', retcode=0, data=answer), echo=row['echo'])
        timer = threading.Timer(self.delay.get(action, 0), self.packets.put, (packet,))
        self.addCleanup(timer.join, 3)
        timer.start()

    def until_sent(self, action):
        until = time.monotonic() + 5
        while action not in self.frames and time.monotonic() < until:
            time.sleep(.005)
        self.assertIn(action, self.frames)

    def test_chats_that_ask_at_the_same_moment_take_turns(self):
        self.delay['get_group_member_info'] = .1
        with ThreadPoolExecutor(4) as pool:
            members = [pool.submit(research.scope_ok, self.app, '10', uid, lambda: True) for uid in ('3', '4', '5')]
            mute = pool.submit(self.rig.run_action, user_id=6)
            self.assertEqual([check.result(10) for check in members], [True]*3)
            self.assertEqual(mute.result(10)['status'], 'ok')
        self.assertEqual(self.app.moderator.status('10')['role'], 'admin')
        self.assertIsNone(self.line.admin)

    def test_a_turn_that_ended_while_waiting_sends_nothing(self):
        self.delay['get_group_member_info'] = .2
        going = [True]
        with ThreadPoolExecutor(2) as pool:
            first = pool.submit(research.scope_ok, self.app, '10', '3', lambda: True)
            self.until_sent('get_group_member_info')
            second = pool.submit(self.wire._admin_call, 'get_group_shut_list', '10', dict(group_id=10), lambda: going[0])
            going[0] = False
            self.assertTrue(first.result(5))
            self.assertRaises(ValueError, second.result, 5)
        self.assertEqual(self.frames, ['get_group_member_info'])

    def test_a_clear_no_to_a_recall_can_be_asked_again(self):
        self.answers['delete_msg'] = self.NO
        for mid in ('31', '32'):
            result = self.rig.run_action('delete_msg', message_id=77, mid=mid)
            self.assertEqual((result['status'], result['retryable']), ('refused', False))
            self.assertIn('QQ 拒绝了这次操作', result['message'])
        del self.answers['delete_msg']
        self.assertEqual(self.rig.run_action('delete_msg', message_id=77, mid='33')['status'], 'ok')
        self.assertEqual(self.frames.count('delete_msg'), 3)

    def test_a_refused_mute_costs_no_allowance_and_is_not_repeated_in_the_turn(self):
        self.answers['set_group_ban'] = self.NO
        found = self.rig.scripted([self.rig.ban(3)], [self.rig.ban(3)], [self.rig.ban(3)])
        self.assertIn('QQ 拒绝了这次操作', found.text)
        self.assertEqual(self.frames.count('set_group_ban'), 1)
        for mid in ('41', '42'):
            self.assertEqual(self.rig.run_action(user_id=3, mid=mid)['status'], 'refused')
        self.assertFalse(self.app.moderator.status('10')['active'])
        del self.answers['set_group_ban']
        self.assertEqual(self.rig.run_action(user_id=3, mid='43')['status'], 'ok')

    def test_a_refused_write_is_shown_as_not_done_and_may_be_tried_again(self):
        self.answers['set_group_name'] = self.NO
        rename = lambda: self.rig.run_action('set_group_name', group_name='样例')['status']
        self.assertEqual([rename(), rename()], ['failed', 'failed'])
        # The workbench knows this status as "not done". Any other word reads as "result unknown".
        self.assertEqual([r['status'] for r in self.rig.broker.snapshot()['receipts']], ['denied']*2)
        self.assertEqual(self.frames.count('set_group_name'), 2)

    def test_a_timeout_on_the_qq_side_stays_unknown(self):
        for n, wording in enumerate(('request timed out', 'timeout', 'connect ETIMEDOUT', '发送超时')):
            with self.subTest(wording=wording):
                self.answers['set_group_name'] = dict(self.NO, wording=wording)
                rename = lambda: self.rig.run_action('set_group_name', group_name='样例', mid=str(50+n))['status']
                self.assertEqual([rename(), rename()], ['unknown', 'duplicate'])

    def test_sends_and_uploads_get_the_time_they_need(self):
        class Fast(threading.Event):
            def wait(self, timeout=None):  # A second passes in 100 ms.
                return super().wait(timeout and timeout/10)

        class Receipt(onebot._Receipt):
            def __init__(self, room):
                super().__init__(room)
                self.ready = Fast()
        self.enterContext(patch.object(onebot, '_Receipt', Receipt))
        ask = lambda action, params=None: self.wire._admin_call(action, '10', params or {}, lambda: True, extension=True)
        self.delay.update(send_group_msg=.8, get_group_member_info=.8, upload_group_file=1.6)
        self.answers['send_group_msg'] = dict(status='ok', retcode=0, data=dict(message_id=555))
        with ThreadPoolExecutor(1) as pool:
            upload = pool.submit(ask, 'upload_group_file')
            self.until_sent('upload_group_file')
            ask('get_group_info')  # An upload keeps nobody waiting.
            self.assertFalse(upload.done())
            self.assertEqual(self.rig.run_action('send_group_msg', message='样例')['status'], 'ok')
            self.assertIsNone(upload.result(5))
        self.assertFalse(self.line.slow)
        # A check inside a turn keeps the short limit.
        self.assertRaises(TimeoutError, self.wire.moderation, 'get_group_member_info',
                          dict(group_id=10, user_id=3), lambda: True)

    def test_a_lost_line_ends_a_slow_request_at_once(self):
        self.delay['upload_group_file'] = .5
        with ThreadPoolExecutor(1) as pool:
            upload = pool.submit(self.wire._admin_call, 'upload_group_file', '10', {}, lambda: True, extension=True)
            self.until_sent('upload_group_file')
            self.line.drop()
            self.assertRaises(OSError, upload.result, 5)
