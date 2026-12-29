import json
from contextlib import closing
import random
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from luo import character
from luo.attention import Attention, Heard, taste_words
from luo.memory import init

if (Path(__file__).resolve().parents[1] / 'scripts').is_dir():
    from scripts.attention_replay import replay


NOON = datetime(2026, 1, 8, 12, tzinfo=ZoneInfo('Asia/Shanghai')).timestamp()


class AttentionTests(unittest.TestCase):
    def policy(self, *, rooms=('r',), level='自然', tastes=()):
        return Attention(rooms, level=level, tastes=tastes, rng=random.Random(2))

    def line(self, policy, offset, text='甲乙丙丁戊己庚辛', *, peer='p1', room='r', **flags):
        stamp = NOON + offset
        policy.heard(Heard(room, str(offset), int(offset * 100), peer, stamp, text, **flags))

    def due(self, policy, offset, **flags):
        return policy.due(NOON + offset, **flags)

    def test_crisis_overrides_frequency_but_not_stop_sleep_or_mute(self):
        for block in ('', 'stop', 'sleep', 'off'):
            with self.subTest(block=block):
                policy = self.policy()
                for i in range(4):
                    policy.spoke('r', NOON - 70 + i, ('p1',), unprompted=True)
                if block == 'stop':
                    policy.stop('r', 'p1', NOON + 60)
                self.line(policy, 0, crisis=True)
                looks = self.due(policy, 7, awake=block != 'sleep', optional_ok=False,
                                 modes={'r': 'off' if block == 'off' else 'direct'})
                self.assertEqual([(x.reason, x.optional) for x in looks], [] if block else [('talk', False)])

    def test_other_target_cannot_replace_addressed_message(self):
        for also_addressed in (False, True):
            policy = self.policy()
            self.line(policy, 0, '大肥鱼，问个问题', addressed=True)
            self.line(policy, 1, '问另一位群友', other_target=True, addressed=also_addressed)
            look, = self.due(policy, 8)
            self.assertEqual(look.mid, '1' if also_addressed else '0')

    def test_quoting_the_thing_she_asked_about_answers_her(self):
        for asked,quoting in ((True,True),(True,False),(False,True)):
            with self.subTest(asked=asked,quoting=quoting):
                policy = self.policy()
                self.line(policy, 0, '大肥鱼，这是真的吗', addressed=True)
                look, = self.due(policy, 5)
                policy.spoke('r', NOON + 8, ('p1',), question=asked)
                policy.looked('r', NOON + 8, 'said', look=look, seen=0, answered=('p1',))
                self.line(policy, 13, '这个', other_target=True, quoting=quoting)
                self.line(policy, 19, '对')
                looks = self.due(policy, 26)
                self.assertEqual([(x.reason, x.mid) for x in looks],
                                 [('talk', '19')] if asked and quoting else [])

    def test_called_window_renews_with_each_reply(self):
        policy = self.policy()
        for i in range(6):
            at = i * 80
            self.line(policy, at, addressed=i == 0)
            look, = self.due(policy, at + 6)
            self.assertEqual(look.reason, 'talk' if i else 'addressed')
            policy.spoke('r', NOON + at + 10, ('p1',))
            policy.looked('r', NOON + at + 10, 'said', seen=i * 8000)

    def test_answers_keep_going_until_other_target_or_gap(self):
        for other in (True, False):
            policy = self.policy()
            policy.spoke('r', NOON, ('p1',), question=True, unprompted=True)
            for at in (100, 190, 350, 510):
                self.line(policy, at, '嗯')
                look, = self.due(policy, at + 6, optional_ok=False)
                self.assertEqual((look.reason, look.optional), ('talk', False))
                policy.spoke('r', NOON + at + 8, ('p1',))
                policy.looked('r', NOON + at + 8, 'said', seen=at * 100)
            if other:
                self.line(policy, 530, other_target=True)
            self.line(policy, 580 if other else 691)
            self.assertEqual(self.due(policy, 700, optional_ok=False), [])

    def test_chain_needs_three_and_expires_on_time_or_topic_change(self):
        for count, later, at, expected in ((2,0,9,False), (3,0,23,False), (3,3,10,False), (3,2,22,True)):
            with self.subTest(count=count, later=later, at=at):
                policy = self.policy()
                for i in range(count):
                    self.line(policy, i, '跟刷', peer=f'p{i}')
                for i in range(later):
                    self.line(policy, 3+i, f'新{i}', peer='p2')
                self.assertEqual([x.reason for x in self.due(policy, at)], ['chain'] if expected else [])

    def test_held_glance_preserves_future_mention(self):
        policy = self.policy(tastes=[{'topic': '天文'}])
        self.line(policy, 0, '今天想记录天文活动')
        self.line(policy, 11, '提到肥鱼了', peer='p2')
        glance, = self.due(policy, 12)
        self.assertEqual(glance.reason, 'glance')
        policy.looked('r', NOON + 13, 'pass', look=glance, seen=1100, held=True)
        self.assertEqual(self.due(policy, 16)[0].reason, 'mention')

    def test_trigger_waits(self):
        cases = (
            ('addressed', '甲乙丙丁戊', dict(addressed=True), 3),
            ('addressed', '甲乙丙，', dict(addressed=True), 6),
            ('addressed', '', dict(addressed=True, image=True), 6),
            ('addressed', '', dict(addressed=True, notice='poke'), 2),
            ('talk', '甲乙丙丁戊', {}, 4),
            ('talk', '甲乙…', {}, 6),
            ('mention', '想问肥鱼这件事', {}, 5),
            ('glance', '今天的天文讲座', {}, 12),
        )
        for reason, body, flags, wait in cases:
            with self.subTest(reason=reason, body=body):
                policy = self.policy(tastes=[{'topic': '天文'}])
                if reason == 'talk':
                    policy.spoke('r', NOON - 20, ('p1',))
                self.line(policy, 0, body, **flags)
                self.assertEqual(self.due(policy, wait - .01), [])
                look, = self.due(policy, wait)
                self.assertEqual((look.reason, look.mid, look.due, look.since),
                                 (reason, '0', NOON + wait, NOON))
                self.assertEqual(look.optional, reason == 'glance')

    def test_her_question_keeps_listening(self):
        policy = self.policy()
        for offset in (-90, -60, -30, 0):  # her fourth turn in four minutes is a question
            policy.spoke('r', NOON + offset, ('p1',), question=offset == 0)
        self.line(policy, 90, '猫')
        look, = self.due(policy, 96)
        self.assertEqual((look.reason, look.optional), ('talk', False))
        policy.looked('r', NOON + 97, 'pass', look=look)
        self.line(policy, 100, '两只都是')
        self.assertEqual(self.due(policy, 104), [])

    def test_question_to_the_room_is_answered_once(self):
        policy = self.policy()
        policy.spoke('r', NOON, (), question=True, unprompted=True)
        self.line(policy, 40, '火锅', peer='p7')
        look, = self.due(policy, 46)
        self.assertEqual((look.reason, look.peers, look.optional), ('talk', ('p7',), False))
        policy.looked('r', NOON + 47, 'pass', look=look)
        self.line(policy, 60, '别的事情', peer='p8')
        self.assertEqual(self.due(policy, 64.5), [])

    def test_picture_and_line_typed_during_her_reply_reach_her(self):
        policy = self.policy()
        policy.spoke('r', NOON, ('p1',))
        self.line(policy, 5, '', image=True)
        self.assertEqual(self.due(policy, 11)[0].reason, 'talk')
        policy = self.policy()
        policy.spoke('r', NOON, ('p1',))
        self.line(policy, -2, '还有一句没说完')
        look, = self.due(policy, 3)
        policy.looked('r', NOON + 4, 'pass', look=look)
        self.line(policy, 20, '这才是回你的')
        self.assertEqual(self.due(policy, 24)[0].reason, 'talk')

    def test_everybody_who_called_is_listed(self):
        policy = self.policy()
        for offset, peer in ((0, 'p1'), (1, 'p2'), (2, 'p1'), (2.5, 'p3')):
            self.line(policy, offset, peer=peer, addressed=True)
        look, = self.due(policy, 6)
        self.assertEqual(look.asks, (('p2', '1'), ('p1', '2'), ('p3', '2.5')))
        self.assertEqual(look.peers, ('p2', 'p1', 'p3'))

    def test_lines_the_model_saw_do_not_fire_again(self):
        policy = self.policy()
        self.line(policy, 0, addressed=True)
        look, = self.due(policy, 3)
        self.line(policy, 4, addressed=True)
        self.line(policy, 5, peer='p2', addressed=True)
        policy.spoke('r', NOON + 8, ('p1',))
        policy.looked('r', NOON + 8, 'said', look=look, seen=500, answered=('p1',))
        look, = self.due(policy, 9)
        self.assertEqual((look.peers, look.asks), (('p2',), (('p2', '5'),)))

    def test_one_look_for_the_whole_night(self):
        policy = self.policy()
        policy.due(NOON - 1, awake=False)
        for offset, peer in ((0, 'p1'), (60, 'p2'), (120, 'p3')):
            self.line(policy, offset, peer=peer, addressed=True)
        policy.due(NOON + 200)
        policy.spoke('r', NOON + 210, ('p3',))
        looks = []
        for offset in range(220, 1400, 5):
            for look in self.due(policy, offset):
                looks.append(look)
                policy.looked('r', NOON + offset, 'said', look=look)
        missed = [look for look in looks if look.reason == 'missed']
        self.assertEqual([look.asks for look in missed], [(('p1', '0'), ('p2', '60'))])

    def test_room_modes(self):
        policy = self.policy(rooms=('r', 'q'))
        for room in ('r', 'q'):
            policy.spoke(room, NOON - 5, ('p1',))
            self.line(policy, 0, room=room)
            self.line(policy, 0.5, peer='p2', room=room, addressed=True)
        looks = self.due(policy, 5, modes={'r': 'direct', 'q': 'off'})
        self.assertEqual([(look.room, look.reason, look.peers) for look in looks], [('r', 'addressed', ('p2',))])
        self.assertIsNone(policy._rooms['q'].lull)
        self.assertEqual(self.due(policy, 60, modes={'r': 'direct'}), [])

    def test_calm_keeps_running_conversations_only(self):
        policy = self.policy()
        self.line(policy, 0, addressed=True)
        self.due(policy, 4)
        policy.spoke('r', NOON + 5, ('p1',), question=True)
        policy.looked('r', NOON + 5, 'said', seen=0)
        self.line(policy, 20, '那就周六下午好了')
        self.line(policy, 21, '大肥鱼今天天文讲座好玩', peer='p2')
        self.line(policy, 22, '天文讲座真的很好玩啊', peer='p3')
        looks = self.due(policy, 40, modes={'r': 'calm'})
        self.assertEqual([(look.reason, look.peers) for look in looks], [('talk', ('p1',))])
        self.assertEqual([p.reason for p in policy._rooms['r'].pending.values()], [])
        self.assertIsNone(policy._rooms['r'].lull)

    def test_noise_and_blocked_mention_prefixes(self):
        for body, flags in (
            ('天文讲座，想问肥鱼', dict(ignorable=True)),
            ('天文讲座，想问肥鱼', dict(notice='recall')),
            ('要摸大肥鱼', {}), ('想钓肥鱼', {}), ('想飞笨鱼', {}),
            ('想炸死鱼', {}), ('想烤这鱼', {}),
        ):
            with self.subTest(body=body, flags=flags):
                policy = self.policy(tastes=[{'topic': '天文'}])
                self.line(policy, 0, body, **flags)
                self.assertEqual(self.due(policy, 45), [])

    def test_rearm_uses_latest_mid_and_original_cap(self):
        for reason, flags, body, wait, cap in (
            ('addressed', dict(addressed=True), '甲', 6, 12),
            ('talk', {}, '甲乙，', 6, 15),
            ('mention', {}, '肥鱼', 5, 15),
        ):
            with self.subTest(reason=reason):
                policy = self.policy()
                if reason == 'talk':
                    policy.spoke('r', NOON - 20, ('p1',))
                for offset in range(0, cap, wait - 2):
                    self.line(policy, offset, body if offset == 0 else '乙，', **flags)
                self.assertEqual(self.due(policy, cap - .01), [])
                look, = self.due(policy, cap)
                self.assertEqual((look.reason, look.mid, look.since),
                                 (reason, str(offset), NOON))

    def test_talk_window_target_and_faces(self):
        for age, question, body, other, expected in (
            (45, False, '甲乙丙丁戊', False, True),
            (46, False, '甲乙丙丁戊', False, False),
            (300, True, '👍🏽', False, True),
            (301, True, '甲', False, False),
            (10, False, '甲', False, False),
            (10, False, '👩‍🔬 👍🏽', False, False),
            (10, False, '1️⃣ 2️⃣', False, False),
            (10, False, '[CQ:face,id=1][表情 · 微笑]', False, False),
            (10, True, '甲乙丙丁戊', True, False),
        ):
            with self.subTest(age=age, question=question, body=body):
                policy = self.policy()
                policy.spoke('r', NOON - age, ('p1',), question=question)
                self.line(policy, 0, body, other_target=other)
                looks = self.due(policy, 6)
                self.assertEqual([look.reason for look in looks], ['talk'] if expected else [])

    def test_her_interjection_does_not_turn_the_next_lines_into_a_dialogue(self):
        for between, called, expected in ((0, False, ['talk']), (2, False, ['talk']), (3, False, []),
                                          (3, True, ['talk'])):
            with self.subTest(between=between, called=called):
                policy = self.policy()
                if called:
                    self.line(policy, -100, addressed=True)
                    look, = self.due(policy, -95)
                    policy.looked('r', NOON - 94, 'said', look=look)
                policy.spoke('r', NOON - 20, ('p1',), unprompted=not called)
                for index in range(between):
                    self.line(policy, -15 + index, '戊己庚辛', peer=f'p{index + 2}')
                self.line(policy, 0, '甲乙丙丁戊')
                self.assertEqual([look.reason for look in self.due(policy, 4)], expected)

    def test_uncalled_quips_stop_after_one_follow_up(self):
        policy = self.policy()
        policy.spoke('r', NOON - 5, ('p1',), unprompted=True)
        self.line(policy, 0, '甲乙丙丁戊')
        look, = self.due(policy, 4)
        self.assertEqual(look.reason, 'talk')
        policy.spoke('r', NOON + 5, ('p1',))
        policy.looked('r', NOON + 5, 'said', look=look)
        self.line(policy, 10, '己庚辛壬癸')
        self.assertEqual(self.due(policy, 20), [])
        self.line(policy, 30, '甲乙丙丁戊', addressed=True)
        look, = self.due(policy, 33)
        self.assertEqual(look.reason, 'addressed')
        policy.spoke('r', NOON + 34, ('p1',))
        policy.looked('r', NOON + 34, 'said', look=look)
        self.line(policy, 40, '己庚辛壬癸')
        self.assertEqual([look.reason for look in self.due(policy, 44)], ['talk'])

    def test_talk_pass_closes_until_addressed(self):
        policy = self.policy()
        policy.spoke('r', NOON - 10, ('p1',))
        self.line(policy, 0)
        look, = self.due(policy, 4)
        policy.looked('r', NOON + 4, 'pass', look=look)
        self.line(policy, 10)
        self.assertEqual(self.due(policy, 16), [])
        self.line(policy, 20, addressed=True)
        look, = self.due(policy, 23)
        policy.looked('r', NOON + 23, 'said')
        self.line(policy, 30)
        self.assertEqual([look.reason for look in self.due(policy, 34)], ['talk'])

    def test_talk_pass_clears_followup_queued_during_look(self):
        policy = self.policy()
        policy.spoke('r', NOON - 20, ('p1',))
        self.line(policy, 0)
        self.due(policy, 4)
        self.line(policy, 5, '甲乙丙丁戊')
        policy.looked('r', NOON + 6, 'pass')
        self.assertEqual(self.due(policy, 9), [])

    def test_talk_does_not_retarget_to_someone_elses_line(self):
        policy = self.policy()
        policy.spoke('r', NOON - 20, ('p1',))
        self.line(policy, 0)
        self.line(policy, 1, other_target=True)
        look, = self.due(policy, 5)
        self.assertEqual((look.reason, look.mid), ('talk', '0'))

    def test_four_turns_require_score_and_optional_permission(self):
        for body, expected in (('甲乙丙丁戊己庚辛', []), ('今天想记录天文活动', ['talk'])):
            policy = self.policy(tastes=[{'topic': '天文'}])
            self.line(policy, -170, addressed=True)
            look, = self.due(policy, -165)
            policy.looked('r', NOON - 165, 'said', look=look)
            for offset in (-164, -140, -120, -100):
                policy.spoke('r', NOON + offset, ('p1',))
            self.line(policy, 0, body)
            self.assertEqual(self.due(policy, 4, optional_ok=False), [])
            looks = self.due(policy, 5)
            self.assertEqual([look.reason for look in looks], expected)
            self.assertTrue(all(look.optional for look in looks))

    def test_chain_is_distinct_normalised_and_rate_limited(self):
        policy = self.policy()
        for index in range(5):
            offset = index * 30
            text = f'Ｋ{index}！'
            self.line(policy, offset, text)
            self.line(policy, offset + 1, text)
            self.assertEqual(self.due(policy, offset + 2), [])
            self.line(policy, offset + 2, text, peer='p3')
            self.line(policy, offset + 3, f'k {index}', peer='p2')
            self.assertEqual(self.due(policy, offset + 5.99), [])
            looks = self.due(policy, offset + 9)
            self.assertEqual([look.reason for look in looks], ['chain'] if index < 4 else [])
            if looks:
                self.assertLessEqual(looks[0].due, NOON + offset + 9)
                policy.looked('r', NOON + offset + 9, 'pass')
        self.line(policy, 200, 'k0')
        self.line(policy, 201, 'k0', peer='p2')
        self.line(policy, 201, 'k0', peer='p3')
        self.assertEqual(self.due(policy, 207), [])

    def test_chain_rearm_stops_at_cap_and_text_only_wins_once(self):
        policy = self.policy()
        self.line(policy, 0, '红蓝')
        self.line(policy, 1, '红蓝！', peer='p2')
        self.line(policy, 1, '红蓝', peer='p3')
        for at in (3, 5, 7, 8):
            self.line(policy, at, '红蓝', peer='p2')
            self.assertEqual(self.due(policy, at), [])
        look, = self.due(policy, 9)
        self.assertEqual((look.reason, look.mid, look.since), ('chain', '8', NOON + 1))
        policy.looked('r', NOON + 9, 'pass')
        self.line(policy, 86400, '红蓝')
        self.line(policy, 86401, '红蓝！', peer='p2')
        self.line(policy, 86401, '红蓝！', peer='p3')
        self.assertEqual(self.due(policy, 86407), [])

    def test_glance_uses_burst_and_same_person_settle(self):
        policy = self.policy()
        for offset in (0, 6, 12, 18, 24, 30, 36):
            self.line(policy, offset, '甲乙丙丁戊己庚辛壬癸子丑')
            self.assertEqual(self.due(policy, offset), [])
        self.assertEqual(self.due(policy, 39.99), [])
        look, = self.due(policy, 40)
        self.assertEqual((look.reason, look.due, look.since), ('glance', NOON + 40, NOON))

    def test_glance_context_score(self):
        for extra, flags, game, expected in (
            ('', {}, False, ['glance']),
            ('', {}, True, []),
            ('这段提到痔', {}, False, []),
            ('', dict(card=True), False, []),
            ('', dict(other_target=True), False, []),
        ):
            with self.subTest(extra=extra, flags=flags, game=game):
                policy = self.policy()
                if game:
                    self.line(policy, -1, '来不来', peer='p2')
                self.line(policy, 0, '今天好累呀我要早点休息' + extra, **flags)
                self.assertEqual([look.reason for look in self.due(policy, 12)], expected)

    def test_glance_uses_settle_percentile_clipped_to_eight_and_eighteen(self):
        for gap, wait in ((2, 8), (33, 18)):
            with self.subTest(gap=gap):
                policy = self.policy(tastes=[{'topic': '天文'}])
                for offset in (-4*gap, -3*gap, -2*gap, -gap):
                    self.line(policy, offset, '甲')
                self.line(policy, 0, '今天想记录天文活动')
                self.assertEqual(self.due(policy, wait - .01), [])
                look, = self.due(policy, wait)
                self.assertEqual((look.reason, look.due), ('glance', NOON + wait))

    def test_glance_counts_distinct_people_and_penalises_targeted_exchanges(self):
        for peer, targeted, expected in (
            ('p2', False, []), ('p3', False, ['glance']), ('p3', True, []),
        ):
            with self.subTest(peer=peer, targeted=targeted):
                policy = self.policy()
                self.line(policy, -3, '甲', peer='p2', other_target=targeted)
                self.line(policy, -2, '乙', peer=peer, other_target=targeted)
                self.line(policy, 0)
                self.assertEqual([look.reason for look in self.due(policy, 12)], expected)

    def test_glance_scores_another_chain_only_with_three_people(self):
        for participants, expected in ((2, []), (3, ['glance'])):
            with self.subTest(participants=participants):
                policy = self.policy()
                for i in range(participants):
                    self.line(policy, i, '红蓝', peer=f'p{i + 1}')
                looks = self.due(policy, 10)
                self.assertEqual([x.reason for x in looks], ['chain'] if participants == 3 else [])
                if looks:
                    policy.looked('r', NOON + 10, 'pass', look=looks[0])
                self.line(policy, 60, '甲乙丙丁戊己', peer='p4')
                self.assertEqual([look.reason for look in self.due(policy, 72)], expected)

    def test_glance_threshold_depends_on_unanswered_and_own_turn_share(self):
        for people_lines, unprompted, expected in (
            (8, False, ['glance']), (8, True, []), (0, False, []),
        ):
            with self.subTest(people_lines=people_lines, unprompted=unprompted):
                policy = self.policy(tastes=[{'topic': '天文'}])
                for i in range(people_lines):
                    self.line(policy, -600 + i, '甲')
                self.due(policy, -100)
                policy.spoke('r', NOON - 90, (), unprompted=unprompted)
                self.line(policy, 0, '今天想聊天文')
                self.assertEqual([look.reason for look in self.due(policy, 12)], expected)

    def test_optional_gaps_after_pass_and_speech(self):
        for reason, expected in (('chain', 20), ('glance', 45)):
            with self.subTest(reason=reason):
                policy = self.policy(tastes=[{'topic': '天文'}])
                self.line(policy, -3, addressed=True)
                self.due(policy, 0)
                policy.looked('r', NOON, 'pass')
                if reason == 'chain':
                    self.line(policy, 1, '红蓝')
                    self.line(policy, 2, '红蓝', peer='p2')
                    self.line(policy, 3, '红蓝', peer='p3')
                else:
                    self.line(policy, 10, '今天想记录天文活动')
                self.assertEqual(self.due(policy, expected - .01), [])
                self.assertEqual([look.reason for look in self.due(policy, expected)], [reason])
        policy = self.policy(tastes=[{'topic': '天文'}])
        for i in range(6):
            self.line(policy, -60 + i, '甲')
        policy.spoke('r', NOON, ())
        self.line(policy, 10, '今天想记录天文活动')
        self.assertEqual(self.due(policy, 74.99), [])
        self.assertEqual([look.reason for look in self.due(policy, 75)], ['glance'])

    def test_lull_requires_human_volume_and_only_once_in_silence(self):
        policy = self.policy()
        for offset in range(15):
            self.line(policy, offset, '甲', ignorable=(offset == 14))
        self.assertEqual(self.due(policy, 5000), [])
        self.line(policy, 5100, '甲')
        self.assertEqual(self.due(policy, 6599), [])
        look, = self.due(policy, 9900)
        self.assertEqual((look.reason, look.mid), ('lull', '5100'))
        policy.looked('r', NOON + 9900, 'pass')
        self.assertEqual(self.due(policy, 12000), [])

    def test_lull_is_limited_to_two_daily_and_shanghai_hours(self):
        policy = self.policy()
        for offset in range(15):
            self.line(policy, offset, '甲')
        for offset in (14, 4900, 9800):
            if offset != 14:
                self.line(policy, offset, '甲')
            looks = self.due(policy, offset + 4800)
            self.assertEqual([look.reason for look in looks], ['lull'] if offset < 9800 else [])
            if looks:
                policy.looked('r', NOON + offset + 4800, 'pass')
        policy = self.policy()
        for offset in range(15):
            self.line(policy, 11 * 3600 + 29 * 60 + offset, '甲')
        self.assertEqual(self.due(policy, 13 * 3600), [])
        self.assertEqual(self.due(policy, 22 * 3600), [])

    def test_priority_clears_settled_triggers_only_and_preserves_room_order(self):
        policy = self.policy(rooms=('r', 's'))
        policy.spoke('r', NOON - 20, ('p1',))
        self.line(policy, 0, peer='p1')
        self.line(policy, 1, '肥鱼在这里吗', peer='p2')
        self.line(policy, 2, peer='p3', addressed=True)
        self.line(policy, 5, peer='p4', addressed=True)
        self.line(policy, 2, room='s', addressed=True)
        first, second = self.due(policy, 6, optional_ok=False)
        self.assertEqual((first.reason, first.mid, first.peers), ('addressed', '2', ('p1', 'p2', 'p3')))
        self.assertEqual(second.room, 's')
        self.assertEqual(self.due(policy, 8), [])
        policy.looked('r', NOON + 8, 'said', look=first)
        look, = self.due(policy, 8)
        self.assertEqual((look.mid, look.peers), ('5', ('p4',)))

    def test_stop_exempts_only_addressed_and_is_scoped(self):
        policy = self.policy()
        self.line(policy, 0, '肥鱼', peer='p1')
        self.line(policy, 1, '肥鱼', peer='p2')
        policy.stop('r', 'p1', NOON + 30)
        self.line(policy, 2, '肥鱼', peer='p1')
        look, = self.due(policy, 6)
        self.assertEqual((look.reason, look.peers), ('mention', ('p2',)))
        policy.looked('r', NOON + 6, 'pass')
        policy.stop('r', until=NOON + 40)
        self.line(policy, 10, '肥鱼', peer='p1')
        self.line(policy, 10, '肥鱼', peer='p2', addressed=True)
        look, = self.due(policy, 16)
        self.assertEqual((look.reason, look.peers), ('addressed', ('p2',)))

    def test_failure_retries_once_and_lost_look_expires(self):
        policy = self.policy()
        self.line(policy, 0, addressed=True)
        first, = self.due(policy, 3, optional_ok=False)
        policy.looked('r', NOON + 4, 'failed', look=first)
        self.assertEqual(policy.next_at(), NOON + 29)
        self.assertEqual(self.due(policy, 28.99), [])
        retry, = self.due(policy, 29)
        self.assertEqual((retry.reason, retry.mid, retry.peers), (first.reason, first.mid, first.peers))
        policy.looked('r', NOON + 29, 'failed', look=retry)
        self.assertEqual(self.due(policy, 60), [])
        self.line(policy, 70, addressed=True)
        self.due(policy, 73)
        self.line(policy, 74, addressed=True)
        self.assertEqual(self.due(policy, 192.99), [])
        self.assertEqual([look.mid for look in self.due(policy, 193)], ['74'])

    def test_missed_after_waking_and_too_old(self):
        policy = self.policy()
        self.due(policy, 0, awake=False)
        self.line(policy, 1, addressed=True)
        self.assertEqual(self.due(policy, 10, awake=False), [])
        self.assertEqual(self.due(policy, 100, optional_ok=False), [])
        self.assertEqual(self.due(policy, 159.99, optional_ok=False), [])
        look, = self.due(policy, 1000, optional_ok=False)
        self.assertEqual((look.reason, look.mid, look.optional), ('missed', '1', False))
        policy.looked('r', NOON + 1000, 'pass')
        self.due(policy, 1100, awake=False)
        self.line(policy, 1101, addressed=True)
        self.assertEqual(self.due(policy, 40000), [])
        self.assertEqual(self.due(policy, 40900), [])

    def test_addressed_while_awake_keeps_its_original_priority_after_sleep(self):
        policy = self.policy()
        self.line(policy, 0, addressed=True)
        self.assertEqual(self.due(policy, 1, awake=False), [])
        look, = self.due(policy, 10, optional_ok=False)
        self.assertEqual((look.reason, look.mid, look.due), ('addressed', '0', NOON + 3))

    def test_taste_aliases_have_latin_boundaries(self):
        old = [{'topic': 'DeepSeek、Claude，绝绝 轻音/动画'}, {'topic': '显卡 求职 oai'}]
        words = taste_words(character.migrate_tastes(old))
        self.assertTrue({'ds', 'a/', 'anthropic', 'gpt', 'openai', 'zzz', '番', '老黄', 'offer', '面试'} <= set(words))
        for body, expected in (('汉字ds就在这里', True), ('这是一段cards内容', False)):
            policy = self.policy(tastes=character.migrate_tastes([{'topic': 'DeepSeek'}]))
            self.line(policy, 0, body)
            self.assertEqual(bool(self.due(policy, 12)), expected)

    def test_migrated_taste_scores(self):
        # Scores captured from the pre-migration Attention with identical lines.
        for topic, body, expected in (
            ('DeepSeek', 'ds', 1.9), ('DeepSeek', 'CARDS', .4),
            ('a/', 'a/', 1.9), ('a/', 'CLAUDE', 1.9), ('a/', 'anthropic', 1.9),
            ('A/模型', 'Claude', 1.9), ('A/模型', 'a/', 1.9), ('ba/模型', 'Claude', .4),
            ('claude', 'A/', 1.9), ('claude', 'anthropic', 1.9),
            ('oai', 'GPT', 1.9), ('oai', 'OpenAI', 1.9),
            ('绝绝', '绝区零', 1.9), ('绝绝', 'ZZZ', 1.9),
            ('轻音', 'K-ON', 1.9), ('轻音', '轻音少女', 1.9),
            ('动画', '番', 1.9), ('番', '动画', .4), ('番', '番', .4),
            ('显卡', '老黄', 1.9), ('求职', 'offer', 1.9), ('求职', '面试', 1.9),
            ('ds a/ gpt zzz 轻音 动画', '番', 1.9),
        ):
            with self.subTest(topic=topic, body=body):
                tastes = character.migrate_tastes([dict(topic=topic, stance='喜欢')])
                policy = self.policy(tastes=tastes)
                self.line(policy, 0, '今天看见'+body+'的新消息')
                room = policy._rooms['r']
                self.assertEqual(policy._score(room, room.pending['glance', 'p1'], NOON+12), expected)

    def test_other_names_are_literal_and_only_explicit(self):
        self.assertEqual(taste_words([dict(topic='DeepSeek')]), {'deepseek'})
        tastes = [dict(topic='显卡', also=['x.y', 'a+b', '星', '[.*]', 'dS', 'two words', 'ß'])]
        for body, expected in (
            ('X.Y', True), ('xey', False), ('a+b', True), ('aaab', False), ('星', True),
            ('[.*]', True), ('老黄', False), ('DS', True), ('_ds', False), ('ds9', False),
            ('cds', False), ('ds_', False), ('two words', True), ('words', False),
            ('ß', True), ('ss', False),
        ):
            with self.subTest(body=body):
                policy = self.policy(tastes=tastes)
                self.line(policy, 0, '今天看见'+body+'的新消息')
                self.assertEqual(bool(self.due(policy, 12)), expected)

    def test_daily_refill_and_evening_budget(self):
        # Drain the bucket as each whole unit appears so the capacity does not
        # discard the refill being measured.
        for level, total in (('自然', 140), ('更主动', 220), ('少主动', 50)):
            with self.subTest(level=level):
                policy = self.policy(level=level, tastes=[{'topic': '天文'}])
                start = -12 * 3600
                self.due(policy, start)
                spent = evening = 0
                for offset in range(start + 12, start + 86400, 90):
                    self.line(policy, offset - 12, '今天想讨论天文活动')
                    for look in self.due(policy, offset):
                        self.assertTrue(look.optional)
                        spent += 1
                        evening += offset >= 6 * 3600
                        policy.looked('r', NOON + offset, 'pass')
                self.due(policy, start + 86400, optional_ok=False)
                self.assertAlmostEqual(spent + policy.snapshot('r')['bucket'] - 8, total, delta=2)
                self.assertGreater(evening, 0)

    def test_bucket_threshold_and_budget_recover_after_a_busy_afternoon(self):
        policy = self.policy(level='少主动', tastes=[{'topic': '天文'}])
        for i in range(6):
            offset = 7200 + i * 50
            self.line(policy, offset, '今天想记录天文活动')
            look, = self.due(policy, offset + 12)
            policy.looked('r', NOON + offset + 12, 'pass', look=look)
        self.assertLess(policy.snapshot('r')['bucket'], 2.8)
        self.line(policy, 7500, '今天好累呀我要早点休息')
        self.assertEqual(self.due(policy, 7512), [])
        self.line(policy, 21600, '今天有点累啊')
        self.assertEqual([look.reason for look in self.due(policy, 21612)], ['glance'])
        self.assertGreater(policy.snapshot('r')['bucket'], 8.8)

    def test_sleep_does_not_refill_and_snapshot_has_counts_only(self):
        policy = self.policy()
        self.due(policy, 0, awake=False)
        self.due(policy, 3600, awake=False)
        self.due(policy, 7200)
        self.assertEqual(policy.snapshot('r')['bucket'], 8)
        self.line(policy, 7201, '仅用于测试的内容', addressed=True)
        self.due(policy, 7204)
        policy.looked('r', NOON + 7204, 'pass')
        snap = policy.snapshot('r')
        self.assertEqual(snap['counts']['addressed'], 1)
        self.assertEqual((snap['last_reason'], snap['last_outcome']), ('addressed', 'pass'))
        self.assertNotIn('仅用于测试的内容', str(snap))
        self.due(policy, 12 * 3600)
        self.assertEqual(snap['counts']['addressed'], 1)
        self.assertEqual(policy.snapshot('r')['counts']['addressed'], 0)

    @unittest.skipUnless((Path(__file__).resolve().parents[1] / 'scripts').is_dir(), 'scripts/ is not shipped')
    def test_replay_cli_counts_and_filters_read_only(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / 'test snapshot.sqlite'
            with closing(sqlite3.connect(path)) as db, db:
                init(db, 'synthetic-bot')
                db.executemany('INSERT INTO lines VALUES(NULL,?,?,?,?,?,?,?,?)', (
                    ('fixture-A', 'm1', 'p1', '仅用于测试的内容', NOON, 's1', 'human', 'direct'),
                    ('fixture-B', 'm2', 'p2', '甲乙丙丁戊', NOON, 's2', 'human', 'direct'),
                    ('fixture-A', 'm3', 'p3', '甲乙丙丁戊', NOON + 86400, 's3', 'human', 'direct'),
                ))
            before = path.read_bytes()
            cmd = [sys.executable, '-B', 'scripts/attention_replay.py', str(path),
                   '--room', 'fixture-A', '--day', '2026-01-08']
            result = subprocess.run(cmd, check=True, capture_output=True, text=True)
            counts = json.loads(result.stdout)
            self.assertEqual(counts['reasons'], {'addressed': 1})
            self.assertEqual(counts['hours'], {'12': 1})
            self.assertEqual(counts['hour_reasons'], {'12': {'addressed': 1}})
            self.assertNotIn('fixture-A', result.stdout)
            self.assertNotIn('仅用于测试的内容', result.stdout)
            self.assertEqual(path.read_bytes(), before)

    @unittest.skipUnless((Path(__file__).resolve().parents[1] / 'scripts').is_dir(), 'scripts/ is not shipped')
    def test_fifty_thousand_events_are_bounded_and_replay_is_under_five_seconds(self):
        with sqlite3.connect(':memory:') as db:
            init(db, 'synthetic-bot')
            db.executemany('INSERT INTO lines VALUES(NULL,?,?,?,?,?,?,?,?)',
                           (('r', str(i), f'p{i}' if i % 5 else 'self', f'示例{i}', NOON + i, '',
                             'human' if i % 5 else 'self', 'direct' if i % 10 == 1 else 'listen')
                            for i in range(50_000)))
            db.executemany('INSERT INTO notes(room,mid,peer) VALUES(?,?,?)',
                           (('r', str(i), f'p{i - 1}') for i in range(0, 50_000, 5)))
            start = time.process_time()  # Other programs on this computer do not count.
            counts = replay(db)
            elapsed = time.process_time() - start
        self.assertLess(elapsed, 5)
        self.assertEqual(sum(counts['reasons'].values()), sum(counts['hours'].values()))

        policy = self.policy()
        for i in range(50_000):
            self.line(policy, i / 10, f'样本{i}', peer=f'p{i}', addressed=True)
            self.due(policy, i / 10, awake=False)
        room = policy._rooms['r']
        self.assertLessEqual(len(room.people), 512)
        self.assertLessEqual(len(room.chains), 512)
        self.assertLessEqual(len(room.gaps), 60)
        self.assertLessEqual(len(room.missed), 512)
        self.assertLessEqual(len(room.pending), 3072)


if __name__ == '__main__':
    unittest.main()
