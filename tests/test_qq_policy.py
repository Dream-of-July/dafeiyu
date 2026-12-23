"""QQ 开放策略：档位、范围、授权账本、限频。纯内存加临时目录，不连接 QQ。"""
import json
import os
import stat
import tempfile
import threading
import unittest
from types import SimpleNamespace as NS
from unittest.mock import patch

from test_owner_name import use_legacy_owner as setUpModule
from catalog_mode import COUNTS, EXTENDED, requires_sdk
from private_permissions import assert_private_file
from luo import qq_broker, qq_policy as policy, snow_catalog


GROUP = dict(kind='group', room='42', peer='73', message='900', message_ids=['901', '902'], bot='55', owner='11')
PRIVATE = dict(kind='private', room='', peer='73', message='900', message_ids=[], bot='55', owner='11')


class Tiers(unittest.TestCase):
    def test_every_catalogued_action_has_a_tier(self):
        self.assertEqual(len(snow_catalog.ACTIONS), COUNTS['total'])
        explicit = policy.SEALED_ACTIONS | policy.GRANT_ACTIONS | set(policy.FREE_WRITES) | policy.MODERATION
        if EXTENDED:
            self.assertLessEqual(explicit, set(snow_catalog.ACTIONS))
        lists = [policy.SEALED_ACTIONS, policy.GRANT_ACTIONS, set(policy.FREE_WRITES), policy.MODERATION]
        self.assertEqual(sum(map(len, lists)), len(explicit), '一个动作只能出现在一张表里')
        for action in snow_catalog.ACTIONS:
            self.assertIn(policy.tier(action), ('free', 'grant', 'sealed'), action)
            # 写入动作必须明确列出，不能靠名字规则猜。
            self.assertTrue(action in explicit or policy.is_read(action), action)
        counts = policy.counts()
        print('\nqq_policy 档位数量', counts)
        self.assertEqual(counts['total'], counts['free'] + counts['grant'] + counts['sealed'])
        self.assertEqual(counts, COUNTS)

    def test_samples(self):
        for action in ('get_cookies', 'get_credentials', 'get_csrf_token', 'get_clientkey', 'get_rkey', 'nc_get_rkey',
                       'send_packet', '.send_packet', 'set_restart', 'clean_cache', 'bot_exit', 'get_login_info',
                       'request_decrypt_key', 'get_online_clients', '.handle_quick_operation'):
            self.assertEqual(policy.tier(action), 'sealed', action)
        for action in ('set_group_kick', 'set_group_admin', '_del_group_notice', 'set_group_leave',
                       'delete_friend', 'delete_group_file', 'delete_custom_face', 'delete_flash_file'):
            self.assertEqual(policy.tier(action), 'grant', action)
        for action in ('set_group_whole_ban', 'set_group_name', 'set_group_portrait', '_send_group_notice',
                       'set_friend_add_request', 'set_group_add_request', 'move_group_file', 'set_qq_profile',
                       'set_qq_avatar', 'send_qzone_msg', 'set_qzone_public_follow', 'click_inline_keyboard_button'):
            self.assertEqual(policy.tier(action), 'free', action)
        for action in ('get_group_member_list', 'get_group_msg_history', 'get_msg', 'get_stranger_info', 'fetch_custom_face',
                       'search_sys_faces', 'can_send_image', 'ocr_image', 'translate_en2zh', 'get_group_file_url',
                       'send_poke', 'group_poke', 'friend_poke', 'set_group_reaction', 'set_msg_emoji_like', 'send_like',
                       'mark_group_msg_as_read', 'set_essence_msg', 'delete_essence_msg', 'set_group_card',
                       'send_group_msg', 'send_private_msg', 'send_msg', 'set_group_ban', 'delete_msg'):
            self.assertEqual(policy.tier(action), 'free', action)

    @requires_sdk
    def test_new_free_writes(self):
        for action in ('set_group_todo complete_group_todo cancel_group_todo add_group_tag delete_group_tag '
                       'create_group_file_folder upload_group_file upload_private_file upload_image_to_qun_album '
                       'upload_video_to_qun_album download_file download_file_stream download_file_image_stream '
                       'download_file_record_stream set_friend_remark set_friends_category set_online_status '
                       'set_diy_online_status set_self_longnick create_collection _mark_all_as_read like_qzone '
                       'unlike_qzone send_ark_share send_group_ark_share share_peer share_group_ex').split():
            self.assertEqual(policy.tier(action), policy.FREE, action)
            self.assertTrue(policy.is_write(action))
            self.assertEqual(policy.decide_call(action, {}, GROUP, None)[0], 'run', action)

    def test_names_outside_the_catalogue(self):
        self.assertEqual(policy.tier('get_new_thing'), 'free')
        self.assertEqual(policy.tier('set_new_thing'), 'grant')
        for name in ('get_new_cookie', 'refresh_login_token', 'get_pskey', 'set_device_name', 'send_raw_packet',
                     '', 'x' * 80, 'a b', None, 7):
            self.assertEqual(policy.tier(name), 'sealed', name)


class Scope(unittest.TestCase):
    def decide(self, action, params=None, ctx=GROUP, grants=None, **kw):
        return policy.decide_call(action, params or {}, ctx, grants, **kw)

    def test_defaults_and_aliases(self):
        verdict, detail = self.decide('group_poke')
        self.assertEqual((verdict, detail['params']), ('run', dict(group_id=42, user_id=73)))
        self.assertEqual(self.decide('set_group_card', dict(card='新名片'))[1]['params'],
                         dict(card='新名片', group_id=42, user_id=55))
        if EXTENDED:
            self.assertEqual(self.decide('set_essence_msg', dict(message_id='$message'))[1]['params'], dict(message_id=900))
        self.assertEqual(self.decide('get_group_member_info', dict(user_id='$owner'))[1]['params'],
                         dict(user_id=11, group_id=42))
        self.assertEqual(self.decide('send_like', {}, PRIVATE)[1]['params'], dict(user_id=73))
        for bad in (dict(group_id='abc'), dict(user_id=True), dict(message_id='1 OR 1'), 'text', [1]):
            self.assertEqual(self.decide('group_poke', bad)[0], 'refused', bad)
        # 管理类动作不替她补对象。
        self.assertNotIn('user_id', self.decide('set_group_kick')[1]['params'])

    def test_same_action_free_in_scope_grant_elsewhere(self):
        cases = [
            ('upload_group_file', {}, dict(group_id=43)),
            ('upload_private_file', {}, dict(user_id=11)),
            ('set_group_todo', {}, dict(message_id=12345)),
            ('set_friends_category', {}, dict(uin=99)),
            ('like_qzone', {}, dict(target_uin=99)),
            ('send_group_ark_share', {}, dict(group_id=43)),
            ('share_peer', {}, dict(user_id=99)),
            ('send_ark_share', {}, dict(phone_number='123')),
            ('send_group_msg', dict(message='hi'), dict(group_id=43, message='hi')),
            ('send_msg', dict(message='hi'), dict(message_type='private', user_id=73, message='hi')),
            ('group_poke', dict(user_id=99), dict(group_id=43, user_id=99)),
            ('set_group_reaction', dict(message_id=901, code='76'), dict(message_id=555, code='76')),
            ('set_essence_msg', dict(message_id=902), dict(message_id=12345)),
            ('set_group_card', dict(card='我'), dict(card='他', user_id=73)),
            ('send_like', {}, dict(user_id=99)),
            ('mark_group_msg_as_read', {}, dict(group_id=43)),
            ('send_group_forward_msg', dict(messages=[dict(type='node', data=dict(id='901'))]),
             dict(messages=[dict(type='node', data=dict(id='777'))])),
        ]
        targets = {
            'upload_group_file': '43', 'upload_private_file': 'private:11', 'set_group_todo': '42',
            'set_friends_category': 'private:99', 'like_qzone': 'private:99', 'send_group_ark_share': '43',
            'share_peer': '42', 'send_ark_share': '42', 'send_group_msg': '43', 'send_msg': 'private:73',
            'group_poke': '43', 'set_group_reaction': '42', 'set_essence_msg': 'all', 'set_group_card': '42',
            'send_like': 'private:99', 'mark_group_msg_as_read': '43', 'send_group_forward_msg': '42',
        }
        for action, inside, outside in cases:
            with self.subTest(action=action):
                if not EXTENDED and action not in snow_catalog.ACTIONS:
                    self.assertEqual(self.decide(action, inside)[0], 'unavailable')
                    self.assertEqual(self.decide(action, outside)[0], 'unavailable')
                    continue
                self.assertEqual(self.decide(action, inside)[0], 'run')
                verdict, detail = self.decide(action, outside)
                self.assertEqual((verdict, detail['kind'], detail['scope']), ('needs_grant', 'cross_scope', targets[action]))
                grants = policy.Grants()
                grants.grants[action, 'all'] = 1
                self.assertEqual(self.decide(action, outside, grants=grants)[0], 'run')
        self.assertEqual(self.decide('send_private_msg', dict(message='hi'), PRIVATE)[0], 'run')
        self.assertEqual(self.decide('send_private_msg', dict(message='hi', user_id=99), PRIVATE)[0], 'needs_grant')
        self.assertEqual(self.decide('send_private_msg', dict(user_id=73, message='hi'))[0], 'needs_grant')

    @requires_sdk
    def test_extended_file_and_message_scope(self):
        self.assertEqual(self.decide('upload_private_file', {}, PRIVATE)[1]['params'], dict(user_id=73))
        self.assertEqual(self.decide('upload_private_file', dict(user_id=11), PRIVATE)[0], 'needs_grant')
        self.assertEqual(self.decide('upload_group_file', dict(file='/tmp/file'))[0], 'refused')
        self.assertEqual(self.decide('set_essence_msg', {}, PRIVATE)[0], 'refused')

    def test_reads_require_verified_room_or_private_peer(self):
        for action in ('get_group_member_list', 'get_group_msg_history'):
            self.assertEqual(self.decide(action, dict(group_id=42))[0], 'run')
            verdict, detail = self.decide(action, dict(group_id=43))
            self.assertEqual((verdict, detail['scope']), ('needs_grant', '43'))
        self.assertEqual(self.decide('get_stranger_info', dict(user_id=99))[0], 'run')
        self.assertEqual(self.decide('get_msg', dict(message_id=5))[0], 'refused')
        self.assertEqual(self.decide('get_msg', dict(message_id=901))[0], 'run')

    @requires_sdk
    def test_private_history_peer(self):
        self.assertEqual(self.decide('get_friend_msg_history', {}, PRIVATE)[0], 'run')
        self.assertEqual(self.decide('get_friend_msg_history', dict(user_id=99), PRIVATE)[0], 'needs_grant')
        self.assertEqual(self.decide('get_friend_msg_history', dict(user_id=73))[0], 'needs_grant')

    def test_local_paths_are_not_sent(self):
        for value in ('/etc/passwd', 'file:///Users/x/config.json', '~/secret', 'C:\\x', '../up'):
            message = [dict(type='image', data=dict(file=value))]
            self.assertEqual(self.decide('send_group_msg', dict(message=message))[0], 'refused', value)
        for value in ('https://example.org/a.png', 'base64://aGk=', 'abcdef.image'):
            message = [dict(type='image', data=dict(file=value))]
            self.assertEqual(self.decide('send_group_msg', dict(message=message))[0], 'run', value)
        if EXTENDED:
            self.assertEqual(self.decide('ocr_image', dict(image='file:///etc/hosts'))[0], 'refused')

    def test_links_into_this_computer_or_the_home_network_are_not_sent(self):
        def send(link):
            return self.decide('send_group_msg', dict(message=[dict(type='image', data=dict(file=link))]))

        for host in ('127.0.0.1:18767', '127.1', '2130706433', '0x7f000001', '0177.0.0.1', '0.0.0.0', '[::1]',
                     '[::ffff:127.0.0.1]', 'localhost:3000', 'LOCALHOST.', '%6c%6f%63alhost', 'ⓛocalhost',
                     '127。0。0。1', 'user@127.0.0.1', '192.168.1.1', '10.0.0.2', '172.16.3.4', '169.254.169.254',
                     '100.64.1.1', '[fe80::1]', '[fd00::1]', 'router', 'nas.local', 'box.lan',
                     'host.docker.internal:18765', 'router.home.arpa', '127.0.0.1.nip.io', 'a..b'):
            with self.subTest(host=host):
                verdict, detail = send(f'http://{host}/a.png')
                self.assertEqual(verdict, 'refused')
                self.assertIn('公网', json.dumps(detail, ensure_ascii=False))
        for link in ('http://example.org:8080/a.png?from=127.0.0.1', 'HTTPS://I0.HDSLB.COM/bfs/a.jpg',
                     'https://multimedia.nt.qq.com.cn/download?appid=1406&rkey=x', 'https://8.8.8.8/a.png',
                     'https://[2606:4700:4700::1111]/a.png', 'https://例子.中国/图.png',
                     'https://my_bucket.s3.amazonaws.com/a.jpg', 'https://localhost.example.org/a.png'):
            with self.subTest(link=link):
                self.assertEqual(send(link)[0], 'run')

    def test_moderation_is_never_direct(self):
        grants = policy.Grants()
        grants.grants['set_group_ban', 'all'] = grants.grants['delete_msg', 'all'] = 1
        for action, params in (('set_group_ban', dict(user_id=73, duration=60)), ('delete_msg', dict(message_id=901))):
            verdict, detail = self.decide(action, params, grants=grants)
            self.assertEqual((verdict, detail['route']), ('run', 'moderation'))
            self.assertEqual(self.decide(action, dict(params, group_id=43), grants=grants)[0], 'refused')
            self.assertEqual(self.decide(action, params, PRIVATE, grants=grants)[0], 'refused')

    def test_external_read(self):
        grants = policy.Grants()
        grants.grants['set_group_kick', '42'] = grants.grants['send_group_msg', 'all'] = 1
        name = dict(group_name='新名')
        self.assertEqual(self.decide('set_group_name', name, grants=grants)[0], 'run')
        self.assertEqual(self.decide('set_group_name', name, grants=grants, external_read=True)[0], 'run')
        self.assertEqual(self.decide('set_group_kick', dict(user_id=1), grants=grants, external_read=True),
                         ('refused', '本轮读过外部网页，管理类动作留到下一轮'))
        self.assertEqual(self.decide('set_group_kick', dict(user_id=1), external_read=True)[0], 'refused')
        self.assertEqual(self.decide('send_group_msg', dict(group_id=43, message='x'), grants=grants,
                                     external_read=True)[0], 'refused')
        for action in ('get_group_member_list', 'group_poke', 'send_group_msg'):
            self.assertEqual(self.decide(action, dict(message='x') if 'msg' in action else {}, external_read=True)[0], 'run')
        self.assertEqual(self.decide('get_cookies', external_read=True)[0], 'sealed')


class Ledger(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.path = os.path.join(self.dir.name, 'qq-grants.json')

    def test_upgrade_drops_only_obsolete_requests(self):
        with open(self.path, 'w') as file:
            json.dump(dict(version=1, pending=[dict(action='upload_group_file', scope='42', id='old'),
                                               dict(action='send_group_msg', scope='all', id='outside'),
                                               dict(action='set_group_name', scope='42', id='renamed'),
                                               dict(action='set_group_admin', scope='42', id='admin')]), file)
        self.assertEqual([row['id'] for row in policy.Grants(self.path).pending()], ['outside', 'admin'])

    def test_request_decide_persist_revoke(self):
        g = policy.Grants(self.path)
        self.assertFalse(os.path.exists(self.path))
        self.assertFalse(g.allowed('set_group_name', '42'))
        rid = g.request('set_group_name', '42', '想改群名', dict(group_id=42, group_name='新名'))
        self.assertTrue(rid)
        self.assertEqual(g.request('set_group_name', '42', '又想改', {}), rid)
        self.assertNotEqual(g.request('set_group_name', '43'), rid)
        assert_private_file(self, self.path)
        row = next(r for r in g.pending() if r['id'] == rid)
        self.assertEqual((row['action'], row['scope'], row['asked'], row['sample']['group_name']),
                         ('set_group_name', '42', 2, '新名'))
        # 待办不过期：重新加载后仍在。
        g = policy.Grants(self.path, clock=lambda: 10**10)
        self.assertEqual(len(g.pending()), 2)
        self.assertFalse(g.decide('nope', True))
        self.assertFalse(g.decide(rid, 'yes'))
        self.assertTrue(g.decide(rid, True))
        self.assertFalse(g.decide(rid, True))
        self.assertTrue(g.allowed('set_group_name', '42'))
        self.assertFalse(g.allowed('set_group_name', '43'))
        self.assertEqual(g.request('set_group_name', '42'), '')
        g = policy.Grants(self.path)
        self.assertTrue(g.allowed('set_group_name', '42'))
        self.assertEqual([(x['action'], x['scope']) for x in g.list()], [('set_group_name', '42')])
        self.assertFalse(g.revoke('set_group_name', 'all'))
        self.assertTrue(g.revoke('set_group_name', '42'))
        self.assertFalse(policy.Grants(self.path).allowed('set_group_name', '42'))

    def test_a_request_that_was_not_saved_is_not_kept(self):
        g = policy.Grants(self.path)
        first = g.request('set_group_name', '42')
        with patch.object(g, '_save', side_effect=OSError(28, 'full')):
            with self.assertRaises(OSError):
                g.request('set_group_name', '43')
            self.assertEqual(g.request('set_group_name', '42'), first)   # that one is on disk
        self.assertEqual([row['scope'] for row in g.pending()], ['42'])
        self.assertTrue(g.request('set_group_name', '43'))

    def test_a_decision_that_was_not_saved_did_not_happen(self):
        full = patch.object(policy, 'atomic_write', side_effect=OSError(28, 'full'))
        g = policy.Grants(self.path)
        rid = g.request('set_group_kick', '42')
        for allow in (True, False):
            with full, self.assertRaises(OSError):
                g.decide(rid, allow)
            self.assertFalse(g.allowed('set_group_kick', '42'))
            self.assertEqual([row['id'] for row in g.pending()], [rid])
        self.assertTrue(g.decide(rid, True))
        with full, self.assertRaises(OSError):
            g.revoke('set_group_kick', '42')
        self.assertTrue(g.allowed('set_group_kick', '42'))
        self.assertTrue(g.revoke('set_group_kick', '42'))   # The second click really writes it.
        self.assertFalse(policy.Grants(self.path).allowed('set_group_kick', '42'))

    def test_allowing_everywhere_settles_the_other_requests_for_it(self):
        g = policy.Grants(self.path)
        rid, *_ = [g.request('set_group_kick', room) for room in ('42', '43', '44')]
        other = g.request('set_group_name', '43')
        self.assertTrue(g.decide(rid, True, scope='all'))
        self.assertEqual([row['id'] for row in g.pending()], [other])
        self.assertEqual([row['id'] for row in policy.Grants(self.path).pending()], [other])

    def test_scope_all_and_denial(self):
        now = [1000]
        g = policy.Grants(self.path, clock=lambda: now[0])
        rid = g.request('set_group_kick', '42')
        self.assertTrue(g.decide(rid, True, scope='all'))
        self.assertTrue(all(g.allowed('set_group_kick', s) for s in ('42', '43', 'private', 'all')))
        action = 'delete_friend' if EXTENDED else 'set_friend_add_request'
        rid = g.request(action, 'private')
        self.assertTrue(g.decide(rid, False))
        self.assertEqual(g.request(action, 'private'), '')
        self.assertFalse(g.allowed(action, 'private'))
        now[0] += policy.DENY_COOLDOWN + 1
        self.assertTrue(g.request(action, 'private'))

    def test_pending_cap(self):
        g = policy.Grants()
        ids = {g.request('set_group_name', str(1000 + i)) for i in range(policy.PENDING_CAP)}
        self.assertEqual(len(ids), policy.PENDING_CAP)
        self.assertEqual(g.request('set_group_name', '9999'), '')
        self.assertEqual(len(g.pending()), policy.PENDING_CAP)

    def test_sealed_survives_a_forged_ledger(self):
        forged = dict(version=1, pending=[dict(id='x', action='send_packet', scope='all')],
                      grants=[dict(action='get_cookies', scope='all', at=1), dict(action='send_packet', scope='42', at=1),
                              dict(action='set_group_name', scope='../../etc', at=1),
                              dict(action='set_group_name', scope='42', at=1)])
        with open(self.path, 'w') as handle:
            json.dump(forged, handle)
        g = policy.Grants(self.path)
        self.assertEqual([(x['action'], x['scope']) for x in g.list()], [('set_group_name', '42')])
        self.assertFalse(g.pending())
        g.grants['get_cookies', 'all'] = 1          # 即使内存里被塞进一条
        self.assertFalse(g.allowed('get_cookies', 'all'))
        for action in ('get_cookies', 'send_packet'):
            self.assertEqual(policy.decide_call(action, {}, GROUP, g)[0],
                             'sealed' if action in snow_catalog.ACTIONS else 'unavailable')
            with self.assertRaises(ValueError):
                g.request(action, 'all')
        with open(self.path, 'w') as handle:
            handle.write('{broken')
        self.assertFalse(policy.Grants(self.path).allowed('set_group_name', '42'))


class Data(unittest.TestCase):
    def test_secrets_stripped_everything_else_kept(self):
        raw = dict(user_id=73, nickname='阿青', raw_message='晚上吃什么', url='https://example.org/a.png?rkey=abc',
                   cookies='uin=1; skey=zzz', token='zzz', nested=[dict(card='青', pskey='zzz', p_skey='zzz', bkn=5,
                   access_token='zzz', clientkey='zzz', csrf_token='zzz', role='admin')])
        clean = policy.strip_secrets('get_group_member_info', raw)
        self.assertEqual(clean, dict(user_id=73, nickname='阿青', raw_message='晚上吃什么',
                                     url='https://example.org/a.png?rkey=abc', nested=[dict(card='青', role='admin')]))
        self.assertEqual(policy.strip_secrets('fetch_emoji_like', dict(cookie='page2', token='z')), dict(cookie='page2'))
        self.assertEqual(policy.strip_secrets('get_msg', dict(cookie='page2')), {})

    def test_fit(self):
        small = dict(a=[1, 2, 3])
        self.assertEqual(policy.fit(small), (small, ''))
        big = dict(members=[dict(user_id=i, nickname='成员' * 20) for i in range(2000)], total=2000)
        data, note = policy.fit(big)
        self.assertLessEqual(len(json.dumps(data, ensure_ascii=False).encode()), policy.SIZE_CAP)
        self.assertEqual(data['total'], 2000)
        self.assertEqual(data['members'][0], big['members'][0])
        self.assertIn(f"members 保留前 {len(data['members'])}/2000 项", note)
        self.assertEqual(len(big['members']), 2000, '不改调用方的数据')
        text, note = policy.fit('字' * 100000)
        self.assertTrue(note and len(text.encode()) <= policy.SIZE_CAP)

    def test_rate_limits_are_data(self):
        now = [0.0]
        limiter = policy.RateLimiter(clock=lambda: now[0])
        self.assertEqual(limiter.admit('group_poke', '42', '73'), (True, 0))
        ok, wait = limiter.admit('send_like', '42', '73')
        self.assertEqual((ok, wait), (False, 60))
        self.assertTrue(limiter.admit('group_poke', '42', '74')[0])
        self.assertTrue(limiter.admit('group_poke', '43', '73')[0])
        now[0] = 61
        self.assertTrue(limiter.admit('group_poke', '42', '73')[0])
        self.assertEqual(limiter.admit('get_group_info', '42'), (True, 0))
        for i in range(27):
            self.assertTrue(limiter.admit('set_group_reaction', '42', 'm%d' % i)[0], i)
        self.assertFalse(limiter.admit('set_group_reaction', '42', 'next')[0])     # 每群每小时 30
        now[0] += 3601
        self.assertTrue(limiter.admit('set_group_reaction', '42', 'next')[0])
        defaults = policy.DEFAULT_LIMITS['social']
        self.assertEqual((defaults['per_target'], defaults['per_room'], defaults['per_day']),
                         ((1, 60), (30, 3600), (300, 86400)))
        tight = policy.RateLimiter({'social': dict(actions=('group_poke',), per_day=(2, 86400))}, clock=lambda: 0)
        self.assertEqual([tight.admit('group_poke', str(i), '1')[0] for i in range(3)], [True, True, False])
        self.assertTrue(tight.admit('send_like', '1', '1')[0])


class Execution(unittest.TestCase):
    """Broker.execute 配一个只记账的假传输层。"""
    def setUp(self):
        self.calls = []
        self.reply = {}
        def policy_call(action, params, guard, *, room=None, peer=''):
            self.calls.append((action, params, room, peer))
            if isinstance(self.reply, Exception):
                raise self.reply
            return self.reply
        wire = NS(connected=True, rooms=['42'], policy_call=policy_call)
        self.broker = qq_broker.Broker(NS(app=NS(transport=wire, rooms=['42'], bot='55', july='11')))

    def test_free_read_returns_real_data_without_secrets(self):
        self.reply = [dict(user_id=73, nickname='阿青', card='青', last_sent_time=1700000000, token='zzz')]
        out = self.broker.execute('get_group_member_list', {}, GROUP)
        self.assertEqual(out, dict(status='ok', data=[dict(user_id=73, nickname='阿青', card='青',
                                                           last_sent_time=1700000000)]))
        self.assertEqual(self.calls, [('get_group_member_list', dict(group_id=42), '42', '')])

    def test_needs_grant_is_immediate_and_idempotent(self):
        out = self.broker.execute('set_group_kick', dict(user_id=99), GROUP)
        self.assertEqual(set(out), {'status', 'request_id', 'message'})
        self.assertEqual((out['status'], out['message']), ('needs_grant', '已在工作台挂出授权待办，小满点一次后长期可用'))
        self.assertEqual(self.broker.execute('set_group_kick', dict(user_id=98), GROUP)['request_id'], out['request_id'])
        self.assertFalse(self.calls)
        self.assertTrue(self.broker.confirm(out['request_id'], True))
        self.assertEqual(self.broker.execute('set_group_kick', dict(user_id=99), GROUP)['status'], 'ok')
        self.assertEqual(self.broker.execute('set_group_kick', dict(user_id=99), dict(GROUP, room='43'))['status'],
                         'needs_grant')
        self.assertEqual(len(self.calls), 1)

    def test_sealed(self):
        self.broker.grants.grants['get_cookies', 'all'] = 1
        self.assertEqual(self.broker.execute('get_cookies', {}, GROUP)['status'], 'sealed')
        self.assertFalse(self.calls)

    def test_unknown_receipt_is_not_retried(self):
        self.reply = TimeoutError('unconfirmed')
        self.assertEqual(self.broker.execute('group_poke', dict(user_id=74), GROUP)['status'], 'unknown')
        self.reply = {}
        self.broker.limiter = policy.RateLimiter()      # 即使限频窗口已过
        self.assertEqual(self.broker.execute('group_poke', dict(user_id=74), GROUP)['status'], 'duplicate')
        self.assertEqual(len(self.calls), 1)
        # 传输层明确没发出（ValueError）时可以再提。
        self.reply = ValueError('revoked')
        self.assertEqual(self.broker.execute('group_poke', dict(user_id=75), GROUP)['status'], 'not_sent')
        self.reply = {}
        self.broker.limiter = policy.RateLimiter()
        self.assertEqual(self.broker.execute('group_poke', dict(user_id=75), GROUP)['status'], 'ok')

    @requires_sdk
    def test_concurrent_identical_writes_send_once(self):
        results = []
        threads = [threading.Thread(target=lambda: results.append(
            self.broker.execute('set_essence_msg', dict(message_id=901), GROUP)['status'])) for _ in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(sorted(results), ['duplicate'] * 7 + ['ok'])
        self.assertEqual(len(self.calls), 1)


if __name__ == '__main__':
    unittest.main()
