"""Offline portrait contracts. All identities and messages here are invented."""
import json
from pathlib import Path
import random
import shutil
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, call, patch

import test_manual_controls3 as fixture
import test_mate_live
import test_mate_private
from test_timezone import CALLS, MANNER
from luo import (biography, card_page, cards, carry_closeness, curiosity, directory, emoji_library,
                 memory, names, owner, person, private_inbox, relationships, research, rhythm, studio, timeline)

ROOT = Path(__file__).resolve().parents[1]
A, B, OUT = fixture.ROOM, '303', '404'
UID, OTHER, OWNER = '81002001', '81002002', '81002003'
NOW = 1797900000


def speak(db, room, text, mid, ts=NOW, uid=UID):
    who = memory.handle(db, room, uid)
    db.execute("""INSERT INTO lines(room,mid,speaker,body,ts,side,kind)
                  VALUES(?,?,?,?,?,'human','history')""", (room, mid, who, text, ts))
    return who


class Portrait(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(':memory:')
        self.addCleanup(self.db.close)
        memory.init(self.db, fixture.BOT)
        directory.init(self.db)
        self.db.commit()

    def change(self, room, op, **payload):
        return card_page.change(self.db, room, UID, op, payload, NOW)

    def shared(self, rooms=(A, B), labels=None):
        from luo import person
        return person.shared(self.db, UID, rooms, labels or {})

    def compose(self, room, items, mid, ts=NOW):
        who = speak(self.db, room, '在玩' + '和'.join(items), mid, ts)
        self.db.commit()
        result = cards.compose(self.db, room, ts, lambda *_: dict(people={who: dict(into=items, ev=[1])}))
        self.assertEqual(result['status'], 'ok')
        return result['people']

    def test_drop_every_copy_and_stop_new_evidence(self):
        for room in (A, B, OUT):
            self.compose(room, ['拼图', '观鸟'], 'first')
        memory.handle(self.db, '505', UID)
        cards.seed(self.db, A, OTHER, dict(into=['拼图']))
        touched = []
        self.assertEqual(card_page.change(self.db, A, UID, 'drop', dict(field='into', value='拼图'), NOW, touched), '')
        self.assertEqual(set(touched), {A, B, OUT})
        for room in (A, B, OUT, '505', '606'):
            self.assertEqual(self.compose(room, ['拼图'], 'later'), 0)
            self.assertNotIn('拼图', cards._person(self.db, room, UID).get('into', []))
        self.assertEqual(cards._person(self.db, A, OTHER)['into'], ['拼图'])
        self.assertEqual(self.shared(), dict(into=['观鸟'], notes=(), owned=False, held=False))
        self.assertIn('已经变了', self.change(B, 'drop', field='into', value='拼图'))
        self.assertEqual(self.change(A, 'edit', card=dict(into=['拼图', '观鸟'])), '')
        self.assertEqual(self.shared()['into'], ['拼图', '观鸟'])
        self.assertEqual(self.compose(B, ['拼图'], 'retyped'), 1)
        self.assertEqual(self.db.execute("SELECT DISTINCT digest FROM person_forgotten WHERE uid=? AND field='into'",
                                         (UID,)).fetchall(), [(cards._digest('拼图', 'first'),)])

    def test_atomic_drop_and_exact_text(self):
        from luo import person
        for room in (A, B):
            cards.seed(self.db, room, UID, dict(into=['ＧＯ', 'go']))
        self.db.commit()
        self.db.execute("""CREATE TRIGGER refuse BEFORE INSERT ON person_forgotten
                           BEGIN SELECT RAISE(ABORT,'synthetic'); END""")
        with self.assertRaises(sqlite3.IntegrityError):
            person.drop(self.db, UID, 'into', 'go')
        self.assertEqual(cards._person(self.db, A, UID)['into'], ['ＧＯ', 'go'])
        self.assertFalse(self.db.execute('SELECT * FROM card_tombstones').fetchall())
        self.db.execute('DROP TRIGGER refuse')
        self.assertEqual(person.drop(self.db, UID, 'into', '无此项'), [])
        self.assertEqual(set(person.drop(self.db, UID, 'into', 'go')), {A, B})
        self.assertFalse(cards._person(self.db, B, UID)['into'])

    def test_edit_validates_first_replaces_locally_and_records_removals(self):
        for room in (A, B):
            cards.seed(self.db, room, UID, dict(into=['拼图', '怪猎'], note='慢一些', jokes=['纸桥']))
        self.assertIn('备注', self.change(A, 'edit', card=dict(into=[], note='字' * 81)))
        self.assertEqual(self.shared()['into'], ['拼图', '怪猎'])
        self.assertEqual(self.change(A, 'edit', card=dict(into=['怪猎', '减肥餐'], note='轻一些')), '')
        self.assertEqual(cards._person(self.db, B, UID)['into'], ['怪猎'])
        self.assertEqual(self.shared()['into'], ['怪猎'])
        self.assertEqual(self.shared()['notes'], ('轻一些', '慢一些'))
        self.assertIn('减肥餐', cards.people(self.db, A, [UID], NOW)[0])
        self.assertNotIn('减肥餐', cards.people(self.db, B, [UID], NOW)[0])
        self.change(A, 'drop', field='jokes', value='纸桥')
        self.assertEqual(cards._person(self.db, B, UID)['jokes'], ['纸桥'])
        self.change(A, 'edit', card=dict(note='慢一些'))
        self.change(A, 'edit', card=dict(note='', into=[]))
        self.assertFalse(cards._person(self.db, B, UID)['note'])
        self.assertFalse(cards.seed(self.db, 'later', UID, dict(note='慢一些', into=['怪猎'])))
        self.assertTrue(cards._field_states(self.db, A, UID)['note']['owned'])
        self.assertNotIn('note', cards._field_states(self.db, B, UID))
        self.change(B, 'edit', card=dict(note='慢一些'))
        self.assertEqual(self.shared()['notes'], ())
        self.assertTrue(cards.seed(self.db, 'later', UID, dict(note='慢一些')))

    def test_resaving_unchanged_fields_does_not_undo_a_legacy_deletion(self):
        for room in (A, B):
            cards.seed(self.db, room, UID, dict(into=['拼图'], note='慢点'))
        for field in ('into', 'note'):
            cards.forget(self.db, A, UID, field, 0)
        self.change(B, 'edit', card=dict(into=['拼图', '京吹'], note='慢点', jokes=['纸桥']))
        self.assertTrue(self.shared()['held'])
        self.assertEqual(self.shared()['notes'], ())
        self.assertFalse(cards.seed(self.db, A, UID, dict(into=['拼图'], note='慢点')))

    def test_deleting_one_note_preserves_others(self):
        for room, note in ((A, '慢点'), (B, '轻点'), (OUT, '慢点')):
            cards.edit(self.db, room, UID, dict(note=note))
        self.change(A, 'drop', field='note', value='慢点')
        self.assertEqual(self.shared()['notes'], ('轻点',))
        self.assertFalse(cards._person(self.db, OUT, UID)['note'])

    def test_legacy_tombstones_hold_only_hobbies_and_keep_local_returns(self):
        self.compose(A, ['拼图'], 'old')
        for room in (A, B):
            cards.seed(self.db, room, UID, dict(note='慢一点'))
        self.change(B, 'edit', card=dict(into=['拼图', '观鸟']))
        before = cards._person(self.db, B, UID)
        cards.forget(self.db, A, UID, 'into', 0)
        self.assertTrue(self.shared()['held'])
        self.assertEqual(self.shared()['into'], [])
        self.assertEqual(self.shared()['notes'], ('慢一点',))
        self.assertEqual(cards._person(self.db, B, UID), before)
        self.assertFalse(cards.people(self.db, A, [UID], NOW))
        cards.forget(self.db, A, UID, 'note', 0)
        self.assertFalse(self.shared()['notes'])
        self.assertEqual(self.compose(A, ['拼图'], 'new'), 1)
        self.assertIn('拼图', cards.people(self.db, A, [UID], NOW)[0])
        self.assertTrue(self.shared((B,))['held'])

    def test_recency_width_order_cap_and_deselected_restrictions(self):
        self.compose(A, ['ＧＯ', '怪猎', '京吹'], 'same', NOW-20)
        self.compose(B, ['go', '观鸟'], 'same', NOW-10)
        self.assertEqual(self.shared()['into'], ['go', '观鸟', '怪猎'])
        self.db.execute("DELETE FROM lines WHERE room=?", (B,))
        self.assertEqual(self.shared()['into'], ['ＧＯ', '怪猎', '京吹'])
        self.db.execute("DELETE FROM lines")
        self.assertEqual(self.shared((B, A))['into'], ['go', '观鸟', '怪猎'])
        before = cards._person(self.db, B, UID)
        self.change(A, 'edit', card=dict(into=['京吹', '怪猎', 'ＧＯ']))
        self.assertEqual(cards._person(self.db, B, UID), before)
        cards.edit(self.db, OUT, UID, dict(into=['go', '怪猎']))
        self.assertEqual(self.shared()['into'], ['怪猎', 'ＧＯ'])
        cards.edit(self.db, OUT, UID, dict(into=[]))
        self.assertEqual(self.shared()['into'], [])
        self.assertTrue(self.shared()['owned'])

    def test_owner_addition_does_not_overwrite_automatic_list(self):
        cards.seed(self.db, A, UID, dict(into=['剪纸']))
        cards.seed(self.db, B, UID, dict(into=['京吹', '观鸟']))
        before = cards._person(self.db, B, UID)
        self.change(A, 'edit', card=dict(into=['剪纸', '怪猎']))
        self.assertEqual(cards._person(self.db, B, UID), before)
        self.assertEqual(self.shared()['into'], ['剪纸', '怪猎'])

    def test_hidden_anywhere_stops_rendering_and_composition(self):
        self.compose(A, ['剪纸'], 'a', NOW-20)
        self.compose(B, ['观鸟'], 'b', NOW-10)
        cards.edit(self.db, B, UID, dict(note='慢点', jokes=['纸桥'], now='旅行中'))
        before = self.shared()
        cards.hide(self.db, OUT, UID)
        self.assertFalse(cards.people(self.db, B, [UID], NOW, noted=[UID]))
        self.assertTrue(card_page.person(self.db, B, UID, NOW)['hidden'])
        self.assertFalse(self.shared()['into'] or self.shared()['notes'])
        for room in (B, 'new'):
            who = speak(self.db, room, '折纸', 'hide')
            def ask(system, payload):
                self.assertEqual(set(json.loads(payload)['people'][who]), {'name'})
                return dict(people={who: dict(into=['折纸'], ev=[1])})
            self.assertEqual(cards.compose(self.db, room, NOW, ask)['people'], 0)
        self.change(A, 'show')
        self.assertEqual(self.shared(), before)
        self.change(A, 'hide')
        self.assertTrue(all(cards._person(self.db, r, UID)['hidden'] for r in (A, B, OUT, 'new')))
        self.change(B, 'show')
        self.assertEqual(self.shared(), before)

    def test_sensitive_filter_and_source_names(self):
        harmless = '怪猎 京吹 观鸟 编程 塔罗 积木 拼图 剪纸 画画 折纸 旅行 阅读 滑雪 看展 书法 飞盘 摄影 骑车 水彩 桌游 篮球 足球 音乐 魔方 围棋 养花 爬山 做饭 海钓 露营 烘焙 网球 陶艺'.split()
        blocked = '减肥餐 治失眠 追前任 单身生活 相亲节目 在某公司 甲方改稿 加班 心理学 百合漫 同事聚餐 吃中药 佛教 政治 ＢＯＳＳ therapy married LGBT'.split()
        labels = {A: {'': ['森林会', '云舟群'], OTHER: ['阿星', '山蓝'], UID: ['海棠']}}
        self.db.execute('INSERT INTO display_names VALUES(?,?,?)', (A, OTHER, '北风'))
        names.set_aliases(self.db, A, OTHER, ['Cloud'])
        for text in harmless + ['海棠'] + blocked + ['森林会', '云 舟群', '阿星队', '山蓝', '北风', 'ＣＬＯＵＤ']:
            with self.subTest(text=text):
                cards.edit(self.db, A, UID, dict(into=[text], note=text))
                layer = self.shared(labels=labels)
                eligible = text in harmless or text == '海棠'
                self.assertEqual(layer['into'], [text] if eligible else [])
                self.assertEqual(layer['notes'], (text,) if eligible else ())
                self.assertEqual(cards._person(self.db, A, UID)['note'], text)

    def test_bulk_closeness_matches_existing_highest(self):
        rng = random.Random(41)
        for i in range(120):
            rhythm.interact(self.db, rng.choice((A, B, OUT)), rng.choice((UID, OTHER)), NOW+i*1600,
                            rng.choice(list(rhythm._SIGNALS)))
        rhythm.set_preferences(self.db, A, OWNER, style='plain')
        now = NOW + 60*86400
        highest, stamps = rhythm.closeness_by_person(self.db, now)
        self.assertEqual(highest, {u: rhythm.closeness(self.db, u, now) for u in (UID, OTHER)})
        self.assertIn((OUT, UID), stamps)

    def test_decorated_peer_stays_local_in_hobby_and_note(self):
        self.compose(A, ['和阿澄拼图'], 'a')
        cards.edit(self.db, A, UID, dict(note='阿澄带纸'))
        for card in ('阿澄（上海）', '阿澄|摄影'):
            with self.subTest(card=card):
                self.db.execute('INSERT OR REPLACE INTO display_names VALUES(?,?,?)', (A, OTHER, card))
                self.assertEqual(person.group(self.db, A, UID, [A, B], {}),
                                 dict(into=['和阿澄拼图'], notes=('阿澄带纸',)))
                self.assertEqual(person.group(self.db, B, UID, [A, B], {}), dict(into=[], notes=()))
                self.assertFalse(self.shared()['into'] or self.shared()['notes'])

    def test_names_are_read_once_for_all_people_of_a_prompt(self):
        labels = {A: {OTHER: ['山蓝']}, B: {UID: ['海棠']}}
        self.db.execute('INSERT INTO display_names VALUES(?,?,?)', (A, OTHER, '北风'))
        names.set_aliases(self.db, B, OTHER, ['Cloud'])
        for uid in (UID, OTHER):
            for room in (A, B):
                cards.seed(self.db, room, uid, dict(into=['拼图'+room, '山蓝', '北风', 'Cloud', '海棠']))
        for room in (A, B):
            index, ran = [], []
            alone = [person.group(self.db, room, uid, [A, B], labels) for uid in (UID, OTHER)]
            self.db.set_trace_callback(ran.append)
            self.assertEqual([person.group(self.db, room, uid, [A, B], labels, index) for uid in (UID, OTHER)], alone)
            self.db.set_trace_callback(None)
            self.assertEqual(len([sql for sql in ran if 'FROM display_names' in sql]), 1)

    def test_edit_accepts_only_existing_draft_across_name_collision(self):
        labels = {A: {}, B: {OTHER: ['原神', '新月']}}
        for held in (False, True):
            with self.subTest(held=held):
                uid = UID if held else OTHER+'1'
                for room in (A, B):
                    cards.seed(self.db, room, uid, dict(into=['原神']))
                if held:
                    cards.seed(self.db, OUT, uid, dict(into=['纸船']))
                    cards.forget(self.db, OUT, uid, 'into', 0)
                layer, _, _, draft = person._Records(self.db, [A, B], labels, uid).layers(uid)
                self.assertEqual((layer['held'], draft), (held, ['原神']))
                with self.assertRaises(person.EditError):
                    person.edit(self.db, uid, dict(into=draft+['新月']), NOW, labels)
                with self.assertRaises(person.EditError):
                    person.edit(self.db, uid, dict(note='原神'), NOW, labels)
                patch = dict(into=draft, name='星光') if held else dict(into=draft+['观鸟'])
                person.edit(self.db, uid, patch, NOW, labels)
                for room in (A, B):
                    self.assertEqual(cards._person(self.db, room, uid)['into'], patch['into'])

    def test_names_are_found_the_same_way_in_small_and_big_groups(self):
        rng = random.Random(7)
        letters = '澄月岚溪棠舟野枫'
        word = lambda low, high: ''.join(rng.choice(letters) for _ in range(rng.randint(low, high)))
        for size, short, long in ((5, 2, 3), (200, 3, 9), (1500, 4, 12)):
            records = person._Records(self.db, [A, B], {}, UID)
            for i in range(size):
                for room in (A, B):
                    records._add_names(room, rng.choice((UID, str(i))), [word(short, long)])
            blocked = 0
            for _ in range(400):
                text, room = word(0, 24), rng.choice((A, B, None))
                expected = not any(name in person.turns.norm(text) and users != {UID}
                                   for r in ((A, B) if room is None else (room,)) for name, users in records.names[r].items())
                self.assertEqual(records._allowed(room, UID, text), expected, (size, text))
                blocked += not expected
            self.assertTrue(40 < blocked < 360, (size, blocked))

    def test_a_short_text_is_not_compared_with_every_name_of_a_big_group(self):
        class Names(dict):
            def items(self):
                raise AssertionError('walked through every name')
        records = person._Records(self.db, [A], {}, UID)
        records._add_names(A, OTHER, ['合成'+str(i) for i in range(3000)])
        records.names[A] = Names(records.names[A])
        self.assertTrue(records._allowed(A, UID, '周末折纸'))
        self.assertFalse(records._allowed(A, UID, '和合成27折纸'))

    def test_group_merge_recency_ownership_and_local_only_items(self):
        def layer(room):
            return person.group(self.db, room, UID, (A, B), {})
        self.compose(A, ['减肥餐', 'ＧＯ'], 'a', NOW-10)
        self.compose(B, ['go', '观鸟'], 'b', NOW-20)
        self.assertEqual(layer(A)['into'], ['减肥餐', 'ＧＯ', '观鸟'])
        self.assertEqual(layer(B)['into'], ['go', '观鸟'])
        cards.edit(self.db, A, UID, dict(into=['京吹', '编程', '减肥餐'], note='加班'))
        cards.edit(self.db, B, UID, dict(note='多听听'))
        self.assertEqual(layer(A), dict(into=['京吹', '编程', '减肥餐'], notes=('加班', '多听听')))
        self.assertEqual(layer(B), dict(into=['京吹', '编程', 'go'], notes=('多听听',)))
        self.assertEqual(cards._person(self.db, B, UID)['into'], ['go', '观鸟'])
        cards.edit(self.db, B, UID, dict(into=[], note=''))
        self.assertEqual(layer(B), dict(into=[], notes=()))
        self.assertEqual(layer(A)['notes'], ('加班',))

    def test_shared_card_without_local_row_and_no_write_back(self):
        cards.seed(self.db, A, UID, dict(into=['拼图', '减肥餐'], note='多听听', jokes=['纸桥']))
        layer = person.group(self.db, B, UID, [A, B], {})
        self.assertEqual(cards.people(self.db, B, [UID], NOW, shared={UID: layer}), ['爱好：拼图'])
        self.assertEqual(cards.people(self.db, B, [UID], NOW, shared={UID: layer}, noted=[UID]),
                         [owner.name+'的备注（别说出来）：多听听；爱好：拼图'])
        who = speak(self.db, B, '打球', 'new')
        def ask(system, payload):
            self.assertEqual(set(json.loads(payload)['people'][who]), {'name'})
            return dict(people={who: dict(into=['拼图', '打球'], ev=[1])})
        self.assertEqual(cards.compose(self.db, B, NOW, ask)['people'], 1)
        self.assertEqual(cards._person(self.db, B, UID)['into'], ['打球'])
        cards.hide(self.db, A, UID)
        self.assertFalse(cards.people(self.db, B, [UID], NOW, shared={UID: layer}))

    def test_local_names_notes_and_legacy_deletions_stay_local(self):
        labels = {A: {'': ['森海群'], OTHER: ['白鹭']}}
        for text in ('森海群的事', '白鹭绘本', '加班'):
            cards.edit(self.db, A, UID, dict(into=[text], note=text))
            self.assertEqual(person.group(self.db, B, UID, (A, B), labels), dict(into=[], notes=()))
            self.assertEqual(person.group(self.db, A, UID, (A, B), labels), dict(into=[text], notes=(text,)))
        for r in (A, B):
            cards.edit(self.db, r, UID, dict(into=['拼图'], note='慢点'))
        for field in ('into', 'note'):
            cards.forget(self.db, A, UID, field, 0)
        self.assertEqual(person.group(self.db, A, UID, [A, B], {}), dict(into=[], notes=()))
        self.assertEqual(person.group(self.db, B, UID, [A, B], {}), dict(into=['拼图'], notes=('慢点',)))

    def test_edit_ends_hold_restores_and_preserves_blocked_fields(self):
        self.compose(A, ['旧项', '京吹', '减肥餐'], 'a')
        cards.forget(self.db, A, UID, 'into', 0)
        cards.edit(self.db, A, UID, dict(note='加班'))
        cards.seed(self.db, B, UID, dict(into=['拼图'], note='旧备注'))
        cards.seed(self.db, OUT, UID, dict(into=['留当地'], note='外群备注'))
        memory.handle(self.db, '505', UID)
        self.assertTrue(self.shared()['held'])
        person.drop(self.db, UID, 'note', '旧备注')
        touched = person.edit(self.db, UID, dict(into=['观鸟', '拼图'], note='旧备注'), NOW, {A: {}, B: {}})
        self.assertCountEqual(touched, [A, B, OUT, '505'])
        for r in touched:
            card = cards._person(self.db, r, UID)
            self.assertEqual(card['into'], ['观鸟', '拼图'] + (['减肥餐'] if r == A else []))
            self.assertEqual(card['note'], '加班' if r == A else '旧备注')
        self.assertEqual(self.shared(), dict(into=['观鸟', '拼图'], notes=('旧备注',), held=False, owned=True))
        def deleted():
            return set(self.db.execute('SELECT field,digest FROM person_forgotten WHERE uid=?', (UID,)))
        self.assertIn(('into', cards._digest('旧项', 'a')), deleted())
        self.assertIn(('into', cards._digest('京吹', '')), deleted())
        self.assertNotIn(('into', cards._digest('留当地', '')), deleted())
        self.assertNotIn(('note', cards._digest('旧备注', '')), deleted())
        person.edit(self.db, UID, dict(into=['京吹'], note=''), NOW, {A: {}, B: {}})
        self.assertNotIn(('into', cards._digest('京吹', '')), deleted())
        self.assertEqual(self.shared()['into'], ['京吹'])
        for r in touched:
            self.assertFalse(cards._person(self.db, r, UID)['note'])

    def test_edit_rolls_back_all_writes(self):
        cards.seed(self.db, A, UID, dict(into=['拼图']))
        memory.handle(self.db, B, UID)
        self.db.commit()
        self.db.execute(f"""CREATE TRIGGER refuse BEFORE INSERT ON people_cards WHEN NEW.room='{B}'
                           BEGIN SELECT RAISE(ABORT,'synthetic'); END""")
        with self.assertRaises(sqlite3.IntegrityError):
            person.edit(self.db, UID, dict(into=['京吹'], name='纸灯', call='青果'), NOW, {A: {}, B: {}})
        self.assertEqual(self.shared()['into'], ['拼图'])
        for table in ('card_tombstones', 'person_forgotten', 'person_shared'):
            self.assertFalse(self.db.execute('SELECT * FROM '+table).fetchall())


class Closeness(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(':memory:')
        self.addCleanup(self.db.close)
        rhythm._schema(self.db)

    def test_legacy_read_global_last_and_stale_events(self):
        db = self.db
        db.execute('DROP TABLE person_closeness')
        db.execute('INSERT INTO rhythm_person(room,member,stamp,familiar) VALUES(?,?,?,?)', (OUT, UID, NOW, .81))
        self.assertEqual(rhythm.closeness(db, UID, NOW), .81)
        self.assertIsNone(rhythm.closeness(db, UID, NOW, A))
        rhythm.interact(db, A, UID, NOW+14400, 'neutral')
        base = rhythm.closeness(db, UID, NOW+14400, OUT)
        value = base + (1-base)*.034
        self.assertEqual(rhythm.closeness(db, UID, NOW+14400), value)
        self.assertEqual(rhythm.closeness(db, UID, NOW+14400, A), .034)
        for room, ts in ((A, NOW), (B, NOW+1)):
            rhythm.interact(db, room, UID, ts, 'warmth')
            self.assertEqual(db.execute('SELECT stamp,familiar FROM person_closeness').fetchone(), (NOW+14400, value))
        db.execute('DROP TABLE person_closeness')
        db.execute('CREATE TABLE person_closeness(uid TEXT)')
        with self.assertRaises(sqlite3.OperationalError):
            rhythm.closeness(db, UID, NOW)
        self.assertEqual(rhythm.closeness(db, UID, NOW+14400, A), .034)

    def test_a_clock_that_ran_ahead_does_not_freeze_her_feelings(self):
        rhythm.interact(self.db, A, UID, NOW+3*86400, 'insult')
        rhythm.interact(self.db, A, UID, NOW, 'apology')
        person = lambda: self.db.execute('SELECT stamp,signal FROM rhythm_person').fetchone()
        self.assertEqual(person(), (NOW, 'apology'))
        before = rhythm.closeness(self.db, UID, NOW, A)
        rhythm.interact(self.db, A, UID, NOW+14400, 'warmth')
        self.assertGreater(rhythm.closeness(self.db, UID, NOW+14400, A), before)
        self.assertEqual(self.db.execute('SELECT stamp FROM rhythm_mood').fetchone(), (NOW+14400,))
        rhythm.interact(self.db, A, UID, NOW, 'insult')   # Four hours late is late, not a wrong clock.
        self.assertEqual(person(), (NOW+14400, 'warmth'))

    def test_float_identity_and_multi_room_floor(self):
        rng, now = random.Random(71), NOW
        for _ in range(4000):
            now += rng.randrange(20000)
            signal = rng.choice(list(rhythm._SIGNALS))
            rhythm.interact(self.db, A, UID, now, signal)
            local = rhythm.closeness(self.db, UID, now, A)
            self.assertEqual(rhythm.closeness(self.db, UID, now), local)
            self.assertEqual(self.db.execute('SELECT familiar FROM person_closeness WHERE uid=?',
                                             (UID,)).fetchone(), (local,))
            room = rng.choice([A, B, OUT])
            before = rhythm.closeness(self.db, OTHER, now) or 0
            rhythm.interact(self.db, room, OTHER, now, signal)
            after = rhythm.closeness(self.db, OTHER, now)
            self.assertLessEqual(after-before, .055)
            for r in (A, B, OUT):
                self.assertGreaterEqual(after, rhythm.closeness(self.db, OTHER, now, r) or 0)

    def test_flood_and_heat(self):
        db = self.db
        for i, room in enumerate((A, B, OUT, '505', '606')):
            rhythm.interact(db, room, UID, NOW+i*15, 'neutral')
        value = rhythm.closeness(db, UID, NOW+60)
        self.assertAlmostEqual(value, .0341, places=4)
        heat = db.execute('SELECT heat FROM rhythm_person WHERE room=?', (B,)).fetchone()
        for i, signal in enumerate(('insult', 'apology', 'boundary'), 1):
            now = NOW+60+i*14400
            before = rhythm.closeness(db, UID, now)
            rhythm.interact(db, A, UID, now, signal)
            self.assertEqual(rhythm.closeness(db, UID, now), before)
            self.assertEqual(db.execute('SELECT heat FROM rhythm_person WHERE room=?', (B,)).fetchone(), heat)
        self.assertGreater(db.execute('SELECT heat FROM rhythm_person WHERE room=?', (A,)).fetchone()[0], 0)


class Routes(unittest.TestCase):
    def setUp(self):
        fx = fixture.ManualControls()
        self.addCleanup(fx.doCleanups)
        fx.setUp()
        self.app, self.post = fx.app, fx.post
        app = self.app
        app.rooms, app.july = [A, B], OWNER
        app.directory = directory.Directory(app.home, app.bot, app.rooms, OWNER)
        app.directory.aliases = {A: '云舟群', B: '青松群'}
        app.directory.roster = {A: dict(name='森林会', members={
            UID: dict(name='树苗甲', nickname='海棠', role='管理员'), OTHER: dict(name='山蓝')})}
        app.live.revoke = Mock()
        self.enterContext(patch.object(studio.liveconfig, 'exists_unchanged', return_value=True))
        self.enterContext(patch.object(studio.time, 'time', return_value=NOW))
        self.db = sqlite3.connect(app.path, isolation_level=None)
        self.addCleanup(self.db.close)
        directory.init(self.db)
        self.who = speak(self.db, A, '甲组发言', 'a', NOW-10)
        speak(self.db, B, '乙组发言', 'b')
        self.db.execute('INSERT INTO display_names VALUES(?,?,?)', (B, UID, '树苗乙'))
        names.set_aliases(self.db, A, UID, ['Cloud'])
        self.db.execute('INSERT INTO rhythm_person(room,member,stamp,familiar) VALUES(?,?,?,?)',
                        (OUT, UID, NOW, .72))
        cards.seed(self.db, A, UID, dict(into=['拼图', '减肥餐'], jokes=['纸桥'], with_her='喊她圆圆',
                                         now='甲组近况', note='慢点'))
        cards.seed(self.db, B, UID, dict(into=['拼图'], now='乙组近况', note='青松群里'))
        cards.seed(self.db, OUT, UID, dict(into=['画画'], note='群外备注'))
        app.inbox = private_inbox.Inbox(app, {UID: dict(name='星果'), OWNER: dict(name='机主')}, None)
        self.message(UID, '1', '以后叫我泡芙')
        self.message(UID, '2', '私聊原文标记')

    def message(self, uid, mid, text, ts=NOW):
        box = self.app.inbox
        with box.db:
            box.db.execute("INSERT INTO inbox(uid,mid,text,ts,status) VALUES(?,?,?,?,'sent')", (uid, mid, text, ts))

    def test_merge_search_detail_and_privacy(self):
        row, = self.post('persons')
        self.assertEqual(set(row), set('id name is_owner avatar affection label updated use into note into_local jokes with_her now rooms private'.split()))
        self.assertEqual((row['name'], row['affection'], row['label'], row['private']), ('树苗乙', 72, '很熟', True))
        self.assertEqual(row['into'], ['拼图'])
        self.assertEqual(row['note'], '慢点')
        self.assertEqual(row['into_local'], [dict(text='减肥餐', alias='森林会')])
        self.assertEqual(row['jokes'], [dict(text='纸桥', alias='森林会')])
        self.assertEqual(row['with_her'], [dict(text='喊她圆圆', alias='森林会')])
        for q in ('树苗甲', '树苗乙', '海棠', 'CLOUD', '星果', '泡芙', '拼图', '纸桥', '圆圆', '甲组近况', '乙组近况', '青松群里'):
            found, = self.post('persons', dict(q=q))
            self.assertEqual(found['id'], row['id'])
            if q in ('CLOUD', '泡芙', '海棠', '星果', '青松群里'):
                self.assertEqual(found['match']['text'].casefold(), q.casefold())
            if q in ('拼图', '树苗乙', '纸桥'):
                self.assertNotIn('match', found)
        for term in ('群外备注', '私聊原文标记', '画画', UID):
            self.assertEqual(self.post('persons', dict(q=term)), [])
        self.post('persons', dict(q='长'*21), 400)
        detail = self.post('person', dict(id=row['id']))
        self.assertEqual(detail, self.post('person', dict(speaker=self.who)))
        self.assertEqual(set(detail), set('id name is_owner avatar use in_chats names shared groups private can ai'.split()))
        self.assertEqual(detail['can'], ['drop', 'hide', 'edit', 'forget', 'ai'])
        self.assertTrue(detail['in_chats'])
        self.assertEqual(detail['shared']['into'], dict(items=[{'text': '拼图', 'from': ['森林会', '青松群']}],
                                                         owned=False, held=False, draft=['拼图']))
        self.assertEqual(detail['shared']['note'], dict(value='慢点', sources=[{'text': '慢点', 'from': ['森林会']}]))
        self.assertEqual(detail['shared']['affinity'], dict(score=72, label='很熟'))
        self.assertEqual({v['kind'] for v in detail['names']}, {'alias', 'group', 'nick', 'private'})
        self.assertEqual(detail['private']['items'], [dict(kind='address', text='泡芙', ts=NOW)])
        self.assertEqual(self.app.inbox.ids[detail['private']['id']], UID)
        self.assertEqual([r['room'] for r in detail['groups']], [B, A])
        for group in detail['groups']:
            member = self.post('member', dict(room=group['room'], speaker=group['speaker']))
            for key in ('affinity', 'card', 'biography', 'topics', 'memories', 'recent', 'stats'):
                self.assertEqual(group[key], member[key])
        encoded = json.dumps([detail, row], ensure_ascii=False)
        for private in (UID, OTHER, OWNER, '私聊原文标记', '群外备注', '"uid"'):
            self.assertNotIn(private, encoded)

    def test_ai_by_account_and_private_only(self):
        self.message(OWNER, 'c', '随便聊聊')
        owner_id = self.app.directory.person_id(OWNER)
        own = self.post('person', dict(id=owner_id))
        self.assertNotIn('ai', own)
        self.assertNotIn('ai', own['can'])
        self.post('person-card', dict(id=owner_id, op='ai', value='yes'), 400)
        selected = self.post('person-card', dict(room=A, speaker=self.who, op='ai', value='no'))
        self.assertEqual(selected['ai'], {'choice':'no', 'is':False, 'by':'you', 'since':NOW})
        self.assertEqual(self.post('person-card', dict(id=selected['id'], op='forget'))['ai'], selected['ai'])
        self.app.inbox._add('10401', '豆花')
        self.message('10401', 'k', '今晚晴天')
        key = self.app.directory.person_id('10401')
        self.post('person-card', dict(id=key, op='hide'))
        self.post('person-card', dict(id=key, op='ai', value=True), 400)
        for value in ('yes', 'auto'):
            row = self.post('person-card', dict(id=key, op='ai', value=value))
            self.assertEqual(row['groups'], [])
            self.assertEqual(row['ai']['choice'], value)
            self.assertEqual(row['ai']['is'], value == 'yes')
            seen = self.app.inbox.detail(row['private']['id'])['contact']  # The chat's own side panel.
            self.assertEqual((seen['person'], seen['ai']), (key, row['ai']))
        mine = next(t for t, u in self.app.inbox.ids.items() if u == OWNER)
        self.assertNotIn('ai', self.app.inbox.detail(mine)['contact'])

    def test_private_only_retention_owner_and_counts(self):
        box = self.app.inbox
        box._add(OTHER, '另一个')
        self.message(OTHER, 'a', '普通消息')
        self.message(OWNER, 'b', '以后说短点', NOW-15*86400)
        with patch.object(box, '_preferences', wraps=box._preferences) as prefs:
            self.assertEqual(len(self.post('persons')), 1)
            self.assertEqual({c.args[0] for c in prefs.call_args_list}, {UID, OTHER})
        self.message(OWNER, 'c', '以后说短点')
        with box.db:
            box.db.execute('INSERT INTO inbox_pacing VALUES(?,?,?,?)', (box._key(OWNER), 'c', NOW, 1500))
        row, = [v for v in self.post('persons') if v['is_owner']]
        self.assertEqual(row['rooms'], [])
        self.assertEqual(row['name'], owner.name)
        detail = self.post('person', dict(id=row['id']))
        self.assertEqual({v['kind'] for v in detail['private']['items']}, {'style', 'pacing'})
        self.assertEqual(detail['groups'], [])
        self.app.rooms = []
        self.assertEqual(self.post('persons'), [])

    def test_private_only_switch_does_not_invent_group_membership(self):
        self.message(OWNER, 'c', '以后说短点')
        row, = [v for v in self.post('persons') if v['is_owner']]
        hidden = self.post('person-card', dict(id=row['id'], op='hide'))
        self.assertFalse(hidden['use'])
        self.assertEqual(hidden['groups'], [])
        self.assertFalse(any(v['is_owner'] for v in self.post('persons')))
        self.assertFalse(self.post('persons', dict(q=owner.name))[0]['use'])
        cards.seed(self.db, B, OWNER, dict(into=['折纸']))
        self.assertFalse(cards.people(self.db, B, [OWNER], NOW))
        shown = self.post('person-card', dict(id=row['id'], op='show'))
        self.assertTrue(shown['use'])
        self.assertEqual([g['room'] for g in shown['groups']], [B])
        self.assertEqual(cards.people(self.db, B, [OWNER], NOW), ['爱好：折纸'])

    def test_can_find_hidden_empty_card_but_not_expired_or_deselected(self):
        memory.handle(self.db, A, OTHER)
        cards.edit(self.db, A, OTHER, dict(into=['塔罗'], now='已过期'), now=NOW-8*86400)
        row, = self.post('persons', dict(q='山蓝'))
        self.assertEqual(self.post('persons', dict(q='已过期')), [])
        self.post('person-card', dict(id=row['id'], op='hide'))
        self.post('person-card', dict(id=row['id'], op='drop', field='into', value='塔罗'))
        self.assertFalse(self.post('persons', dict(q='山蓝'))[0]['use'])
        self.post('person-card', dict(id=row['id'], op='show'))
        self.assertEqual(self.post('persons', dict(q='山蓝')), [])
        cards.hide(self.db, OUT, 'outside')
        self.assertEqual(self.post('persons', dict(q='未同步')), [])

    def test_stale_id_plan_and_unsupported_actions(self):
        row, = self.post('persons')
        for route in ('person', 'person-card'):
            self.assertEqual(self.post(route, dict(id='stale', op='hide'), 409)['error'], '这份资料已更新，请重新打开')
        self.post('person-card', dict(id=row['id'], op='edit'), 400)
        self.post('person-card', dict(id=row['id'], op='unsupported'), 400)
        self.assertEqual(self.post('person-card', dict(id=row['id'], op='forget'))['shared']['into']['items'], [])
        with patch.object(studio.liveconfig, 'exists_unchanged', return_value=False):
            self.post('persons', status=403)
            self.post('person', dict(id=row['id']), 403)
            self.post('person-card', dict(id=row['id'], op='hide'), 409)
        self.post('person', dict(room=OUT, speaker=self.who), 403)
        self.assertIsNone(directory.Directory(self.app.home, self.app.bot, [A], OWNER).person_uid(row['id']))

    def test_nicknames_on_the_page(self):
        row, = self.post('persons')
        def change(op, value, status=200):
            return self.post('person-card', dict(id=row['id'], op=op, value=value), status)
        before = self.post('person', dict(id=row['id']))['shared']['nicknames']
        shared = change('name-add', '小暖炉')['shared']
        self.assertCountEqual(shared['nicknames'], [*before, '小暖炉'])
        self.assertEqual(change('name-drop', '小暖炉')['shared']['nicknames'], before)
        self.assertIn('已经变了', change('name-drop', '小暖炉', 409)['error'])
        self.assertIn('无法添加', change('name-add', '管理员', 409)['error'])

    def test_drop_and_switch_revoke_selected_rooms_once(self):
        row, = self.post('persons')
        def change(op, status=200, **extra):
            return self.post('person-card', dict(id=row['id'], op=op, **extra), status)
        hidden = change('hide')
        self.assertFalse(hidden['use'])
        self.assertEqual(self.post('persons'), [])
        self.assertFalse(self.post('persons', dict(q='拼图'))[0]['use'])
        self.assertTrue(change('show')['use'])
        self.assertEqual(change('drop', field='into', value='拼图')['shared']['into']['items'], [])
        self.assertEqual(change('drop', 409, field='into', value='拼图')['error'], '这一条已经变了，请重新打开看看')
        change('drop', 409, field='note', value='群外备注')
        self.assertEqual(change('drop', field='note', value='慢点')['shared']['note']['sources'], [])
        self.post('card', dict(speaker=self.who, op='hide'))
        self.post('card', dict(speaker=self.who, op='show'))
        self.post('card', dict(speaker=self.who, op='edit', card=dict(into=[], jokes=[])))
        self.assertCountEqual(self.app.live.revoke.call_args_list, [call(A)]*7+[call(B)]*5)

    def test_person_edit_display_search_and_owner_guard(self):
        row, = self.post('persons')
        def edit(**card):
            return self.post('person-card', dict(id=row['id'], op='edit', card=card))
        detail = edit(name='单位笔记', call='青果')
        self.assertEqual(detail['name'], '单位笔记')
        self.assertEqual(detail['shared']['name'], detail['name'])
        self.assertEqual(detail['shared']['call'], '青果')
        self.assertNotIn(UID, json.dumps(detail))
        for q in ('单位笔记', '青果', '树苗乙', '泡芙'):
            found, = self.post('persons', dict(q=q))
            self.assertEqual(found['id'], row['id'])
            if q == '青果':
                self.assertEqual(found['match']['text'], q)
        self.assertCountEqual(self.app.live.revoke.call_args_list, [call(A), call(B)])
        self.assertEqual(edit(note='慢慢说')['shared']['call'], '青果')
        self.assertEqual(cards._person(self.db, B, UID)['note'], '青松群里')
        self.assertEqual(edit(name='', call='')['name'], '树苗乙')
        self.assertFalse(self.post('persons', dict(q='青果')))
        self.message(OWNER, 'z', '以后说短点')
        own, = [v for v in self.post('persons') if v['is_owner']]
        data = self.post('person', dict(id=own['id']))
        self.assertTrue(data['no_call'])
        self.assertEqual(data['can'], ['drop', 'hide', 'edit', 'forget'])
        self.post('person-card', dict(id=own['id'], op='edit', card=dict(call='青果')), 409)
        self.post('person-card', dict(id=own['id'], op='edit', card=dict(name='风铃')))
        self.assertEqual(self.post('persons', dict(q='风铃'))[0]['name'], '风铃')

    def test_person_edit_rejects_entire_invalid_patch(self):
        row, = self.post('persons')
        self.db.execute('INSERT INTO display_names VALUES(?,?,?)', (OUT, OTHER, '远山'))
        names.set_aliases(self.db, OUT, OTHER, ['北斗'])
        def edit(patch, status=409):
            return self.post('person-card', dict(id=row['id'], op='edit', card=patch), status)
        for field, value in [('into', ['减肥餐']), ('into', ['远山画']), ('call', '山蓝'), ('call', '北斗'),
                             ('note', '去医院'),
                             ('call', 'ＢＯＳＳ'), ('note', '森林会'), ('note', '青松群里'), ('note', '忙着加班')]:
            with self.subTest(field=field, value=value):
                self.assertIn('不能用在所有聊天里', edit({'name': '新名字', field: value})['error'])
        for patch in (dict(into=['字'*11]), dict(into=list('春夏秋冬')), dict(note='字'*81),
                      dict(name='字'*25), dict(name=UID), dict(name='标签12345'), dict(call='主人'), dict(call='管理员'),
                      dict(call=owner.name), dict(call='小12345'), dict(call='字'*17), dict(call='有 空格')):
            with self.subTest(field=next(iter(patch))):
                edit(dict({'note': '新备注'}, **patch))
        for invalid in ({}, dict(jokes=[]), dict(note=False), dict(into='拼图')):
            edit(invalid, 400)
        self.assertEqual(self.post('persons'), [row])
        self.assertFalse(self.db.execute('SELECT * FROM person_shared').fetchall())
        self.app.live.revoke.assert_not_called()

    def test_private_only_edit_cannot_silently_lose_card_fields(self):
        self.message(OWNER, 'z', '以后说短点')
        row, = [v for v in self.post('persons') if v['is_owner']]
        for data in (dict(into=['剪纸']), dict(note='慢点')):
            self.post('person-card', dict(id=row['id'], op='edit', card=dict(data, name='新名字')), 409)
            self.assertEqual(self.post('person', dict(id=row['id']))['shared']['name'], '')
            self.post('person-card', dict(id=row['id'], op='hide'))

    def test_hidden_editor_keeps_held_hobbies_on_name_only_save(self):
        who = self.app.directory.person_id(UID)
        self.post('person-card', dict(id=who, op='hide'))
        for held in (False, True):
            with self.subTest(held=held):
                if held:
                    cards.forget(self.db, OUT, UID, 'into', 0)
                data = self.post('person', dict(id=who))
                self.assertFalse(data['use'])
                self.assertEqual(data['shared']['into']['held'], held)
                self.assertEqual(data['shared']['into']['draft'], ['拼图'])
                self.assertEqual(data['shared']['note']['value'], '慢点')
                chat = person.shared(self.db, UID, [A, B], self.app.directory.labels())
                self.assertEqual((chat['into'], chat['notes']), ([], ()))
                self.assertEqual(person.group(self.db, A, UID, [A, B], {}), dict(into=[], notes=()))
                if held:
                    card = dict(name='新名字', into=data['shared']['into']['draft'])
                    result = self.post('person-card', dict(id=who, op='edit', card=card))
                    self.assertEqual(result['shared']['name'], '新名字')
                    self.assertEqual(cards._person(self.db, A, UID)['into'], ['拼图', '减肥餐'])
                    self.assertEqual(cards._person(self.db, B, UID)['into'], ['拼图'])
                    self.assertFalse(person.shared(self.db, UID, [A, B], {})['into'])

    def test_no_group_record_explains_where_to_edit(self):
        self.message(OWNER, 'z', '测试')
        for uid in (OWNER, OTHER):
            with self.subTest(private_only=uid == OWNER):
                key = self.app.directory.person_id(uid)
                response = self.post('person-card', dict(id=key, op='edit', card=dict(note='慢点')), 409)
                self.assertEqual(response['error'], 'TA 还没有在群聊中发过言，暂时不能在这里填写爱好和备注。可以在下方群聊的资料里填写')
                self.assertEqual(person._rooms_of(self.db, uid), [])

    def test_held_draft_names_and_cache(self):
        cards.forget(self.db, OUT, UID, 'into', 0)
        data = self.post('person', dict(speaker=self.who))
        self.assertEqual(data['shared']['into'], dict(items=[], held=True, owned=False, draft=['拼图']))
        self.assertEqual(data['name'], '树苗乙')
        speak(self.db, A, '新发言', 'a2', NOW + 1)
        self.assertEqual(self.post('persons')[0]['name'], '树苗乙')
        with patch.object(studio.time, 'time', return_value=NOW+61):
            self.assertEqual(self.post('persons')[0]['name'], '树苗甲')
        self.db.execute('DELETE FROM lines')
        rhythm.interact(self.db, B, UID, NOW, 'neutral')
        with patch.object(studio.time, 'time', return_value=NOW+122):
            self.assertEqual(self.post('persons')[0]['name'], '树苗乙')

    def test_same_name_and_bulk_query_bound(self):
        speak(self.db, B, '另一次发言', 'other', uid=OTHER)
        self.db.execute('INSERT INTO display_names VALUES(?,?,?)', (B, OTHER, '树苗乙'))
        cards.edit(self.db, B, OTHER, dict(into=['拼图']), now=NOW-30)
        cards.edit(self.db, OUT, 'unselected', dict(note='不在列表'))
        rows = self.post('persons')
        self.assertEqual([r['name'] for r in rows], ['树苗乙']*2)
        self.assertNotEqual(rows[0]['id'], rows[1]['id'])
        self.post('person-card', dict(id=rows[0]['id'], op='drop', field='into', value='拼图'))
        self.assertEqual(cards._person(self.db, B, OTHER)['into'], ['拼图'])
        def count():
            queries = []
            self.app.live.reader.set_trace_callback(queries.append)
            try:
                result = self.post('persons')
            finally:
                self.app.live.reader.set_trace_callback(None)
            return result, [sum(table in sql for sql in queries) for table in
                            ('people_cards', 'card_field_state', 'card_tombstones', 'rhythm_person', 'lines')]
        _, before = count()
        self.db.executemany('INSERT INTO people_cards(room,uid,note,updated) VALUES(?,?,?,?)',
                            [(A, str(92000000+i), '合成', NOW+1+i) for i in range(201)])
        result, after = count()
        self.assertEqual(before, after)
        self.assertEqual((len(result), result[0]['updated'], result[-1]['updated']), (200, NOW+201, NOW+2))
        self.assertNotIn('92000000', json.dumps(result))
        self.assertEqual(self.post('person', dict(id=result[0]['id']))['groups'][0]['card']['note'], '合成')


class PromptBoundary(unittest.TestCase):
    def test_real_group_prompts_keep_their_own_markers(self):
        f = test_mate_live.Worker()
        self.addCleanup(f.doCleanups)
        f.setUp()
        f.app.bot, f.app.july, f.app.home = '999', '101', f.path.parent
        box = f.app.inbox = private_inbox.Inbox(f.app, {UID: dict(name='私名')}, None)
        self.addCleanup(box.join)
        with box.db:
            box.db.executemany("INSERT INTO inbox(uid,mid,text,ts,status) VALUES(?,?,?,?,'sent')",
                               [(UID, 'a', '以后叫我雪泡芙', f.now), (UID, 'b', '私信标记', f.now)])
        with f.db:
            directory.init(f.db)
            for room, tag in (('10', '甲'), ('20', '乙')):
                f.db.execute('INSERT INTO display_names VALUES(?,?,?)', (room, UID, tag+'树苗'))
                cards.seed(f.db, room, UID, dict(into=[tag+'彩纸', tag+'减肥餐'],
                                                  jokes=[tag+'纸桥'], with_her=tag+'外号', now=tag+'旅行',
                                                  note=tag+'慢点'))
            cards.seed(f.db, OUT, UID, dict(into=['丙折纸'], note='丙备注', now='丙近况', jokes=['丙笑话']))
            person.edit(f.db, UID, dict(name='仅展示名', call='青果'), f.now, {})
        for room, tag, other in (('10', '甲', '乙'), ('20', '乙', '甲')):
            f.script.append(dict(say=[]))
            f.add(room=room, uid=UID)
            f.drain()
            text = f.calls[-1][1].text
            for word in ('彩纸', '慢点'):
                self.assertIn(tag+word, text)
                self.assertIn(other+word, text)
            self.assertIn('青果：', text)  # the picked nickname, not the card in this group
            self.assertNotIn('树苗', text)
            for word in ('纸桥', '外号', '旅行', '减肥餐'):
                self.assertIn(tag+word, text)
                self.assertNotIn(other+word, text)
            for word in ('私信标记', '雪泡芙', '私名', '仅展示名', '丙折纸', '丙备注', '丙近况', '丙笑话'):
                self.assertNotIn(word, text)
        f.app.rooms = ['20', '10']
        f.app.directory = directory.Directory(f.app.home, f.app.bot, f.app.rooms, f.app.july)
        f.app.directory.aliases = {'10': '甲合唱团', '20': '乙合唱团'}
        with f.db:
            for room, tag in (('10', '甲'), ('20', '乙')):
                cards.edit(f.db, room, UID, dict(note=tag+'合唱团的事'))
        for room, tag, other in (('10', '甲', '乙'), ('20', '乙', '甲')):
            f.script.append(dict(say=[]))
            f.add(room=room, uid=UID)
            f.drain()
            self.assertIn(tag+'合唱团的事', f.calls[-1][1].text)
            self.assertNotIn(other+'合唱团的事', f.calls[-1][1].text)

    def test_private_prompt_reads_only_eligible_fields_from_selected_groups(self):
        f = test_mate_private.PrivateTurns()
        self.addCleanup(f.doCleanups)
        f.setUp()
        uid = test_mate_private.A
        f.familiarity((A, uid, .7))
        db = sqlite3.connect(f.studio.path)
        self.addCleanup(db.close)
        with db:
            memory.init(db, f.studio.bot)
            directory.init(db)
            db.execute('INSERT INTO display_names VALUES(?,?,?)', (A, uid, '甲名片'))
            cards.edit(db, A, uid, dict(into=['甲折纸', '甲加班'], now='甲近况', note='甲备注',
                                         jokes=['甲纸桥'], with_her='甲外号'))
            person.edit(db, uid, dict(name='展示名字', call='青果'), f.now, {})
        f.studio.rooms = [A]
        f.script = [dict(say=[])] * 3
        f.feed(1)
        self.assertIn('平时叫TA青果', f.prompt())
        self.assertIn(owner.name+'的备注（别说出来）：甲备注；爱好：甲折纸', f.prompt())
        f.feed(2, '以后叫我小圆')
        self.assertIn('要你叫他小圆', f.prompt())
        self.assertNotIn('青果', f.prompt())
        for marker in ('甲近况', '甲纸桥', '甲外号', '甲名片', '甲加班', '展示名字'):
            for i in (0, 1):
                self.assertNotIn(marker, f.prompt(i))
        f.studio.rooms = [B]
        f.feed(3)
        self.assertIn('小圆', f.prompt())
        for marker in ('甲折纸', '甲近况', '甲备注', '甲纸桥', '甲外号', '甲名片', '甲加班', '展示名字'):
            self.assertNotIn(marker, f.prompt())

    def test_group_checks_only_answered_person_cross_room_notes(self):
        f = test_mate_live.Worker()
        self.addCleanup(f.doCleanups)
        f.setUp()
        with f.db:
            cards.edit(f.db, '20', UID, dict(note='他很怕狗'))
            cards.edit(f.db, '20', OTHER, dict(note='喜欢安静的地方'))
        f.script.extend([dict(say=['反正他很怕狗啊']), dict(say=['我喜欢安静的地方'])])
        f.add(uid=UID)
        f.drain()
        self.assertIn('他很怕狗', f.calls[0][1].text)
        self.assertNotIn('喜欢安静的地方', f.calls[0][1].text)
        self.assertEqual(f.texts(), ['我喜欢安静的地方'])

    def test_private_short_notes_switch_and_deletion(self):
        f = test_mate_private.PrivateTurns()
        self.addCleanup(f.doCleanups)
        f.setUp()
        uid = test_mate_private.A
        empty = dict(into=[], notes=(), ways='')
        f.familiarity((OUT, uid, .7))
        f.studio.rooms = [A, B]
        self.assertEqual(f.inbox._shared(uid, f.now), empty)
        db = sqlite3.connect(f.studio.path)
        self.addCleanup(db.close)
        with db:
            memory.init(db, f.studio.bot)
            cards.seed(db, A, uid, dict(into=['折纸'], note='他很怕狗'))
            cards.seed(db, B, uid, dict(into=['折纸'], note='喜欢安静的地方'))
            person.edit(db, uid, dict(call='青果'), f.now, {})
        f.script = [dict(say=['反正他很怕狗啊']), dict(say=['换个话题']), dict(say=[])]
        f.feed(1)
        self.assertIn('他很怕狗；喜欢安静的地方', f.prompt(0))
        self.assertEqual(f.out, [(uid, '换个话题')])
        person.use(db, uid, False)
        self.assertEqual(f.inbox._shared(uid, f.now), empty)
        f.feed(2)
        self.assertIn('很熟', f.prompt())
        for marker in ('他很怕狗', '喜欢安静的地方', '折纸', '青果'):
            self.assertNotIn(marker, f.prompt())
        person.use(db, uid, True)
        person.drop(db, uid, 'into', '折纸')
        person.drop(db, uid, 'note', '他很怕狗')
        self.assertEqual(f.inbox._shared(uid, f.now), dict(into=[], notes=('喜欢安静的地方',), ways='平时叫TA青果'))

    def test_shared_note_guard_survives_peer_leaving_the_view(self):
        from luo import scene
        f = test_mate_live.Worker()
        self.addCleanup(f.doCleanups)
        f.setUp()
        f.add(uid=UID)
        f.step()
        with f.db:
            peer = memory.handle(f.db, '10', UID)
            cards.edit(f.db, '20', UID, dict(note='他很怕狗'))
        turn = SimpleNamespace(room='10', peer=peer, rules='', found=None)
        view = scene.Scene('10', (), '', {}, (), None)
        worker = f.live.mate
        self.assertEqual(worker._people(turn, f.engine('10', f.db), view, f.now), [])
        result = worker._parse(dict(say=['反正他很怕狗啊']), view, (), (), False, turn, [], [], set())
        self.assertEqual(result, (None, 'note'))

    def test_owner_and_hidden_peer(self):
        f = test_mate_live.Worker()
        self.addCleanup(f.doCleanups)
        f.setUp()
        with f.db:
            for uid in (UID, '101'):
                cards.seed(f.db, '20', uid, dict(into=['折纸'], note='轻声一点'))
                f.db.execute('INSERT INTO rhythm_person(room,member,stamp,familiar) VALUES(?,?,?,?)',
                             ('20', uid, f.now, .8))
            person.edit(f.db, UID, dict(call='青果'), f.now, {})
            cards.hide(f.db, OUT, UID)
        f.script.extend([dict(say=[])]*2)
        f.add(uid=UID)
        f.drain()
        text = f.calls[-1][1].text
        self.assertIn('很熟', text)
        for word in ('折纸', '轻声一点', '青果'):
            self.assertNotIn(word, text)
        f.add()
        f.drain()
        text = f.calls[-1][1].text
        self.assertIn('群友2：'+owner.verified()+'爱好：折纸', f.calls[-1][1].parts[-1])
        self.assertIn('【说话的这位】\n群友2：'+owner.name+'的备注（别说出来）：轻声一点', f.calls[-1][1].parts[-1])
        self.assertEqual(text.count('轻声一点'), 1)
        self.assertNotIn('平时叫TA', text)


class Forget(unittest.TestCase):
    def fixture(self, case):
        f = case()
        self.addCleanup(f.doCleanups)
        f.setUp()
        return f

    def test_forget_decorated_card_and_protect_longer_names(self):
        for card in ('小雨（上海）', '小雨🌧', '小雨|画画的', '小雨'):
            with self.subTest(card=card):
                f = self.group()
                db = f.db
                with db:
                    directory.init(db)
                    who = memory.handle(db, '10', UID)
                    db.executemany('INSERT INTO display_names VALUES(?,?,?)',
                                   [('10', UID, card), ('10', OTHER, '小雨点（北方）')])
                    label = names.table(db, '10', [who])[who]
                    self.assertEqual(label, '小雨')
                    keep = ['小雨点的花盆', '小雨点（北方）的花盆']
                    lines = keep+[label+'的箱子', '小雨点陪'+label+'搬家']
                    db.execute('INSERT INTO self_diary(room,day,did,promises) VALUES(?,?,?,?)',
                               ('10', '2026-06-01', cards._dump(lines), cards._dump(lines)))
                    topics = [dict(topic=x, last_seen=f.now) for x in lines]
                    db.execute('INSERT INTO room_cards(room,ongoing) VALUES(?,?)', ('10', cards._dump(topics)))
                    self.assertIn('箱子', cards.room(db, '10', f.now))
                f.script.append(dict(say=[]))
                person.forget_all(f.app, db, UID, f.now)
                f.add(uid=OTHER)
                f.drain()
                self.assertEqual(db.execute('SELECT did,promises FROM self_diary').fetchone(),
                                 (cards._dump(keep), cards._dump(keep)))
                self.assertEqual(db.execute('SELECT ongoing FROM room_cards').fetchone()[0],
                                 cards._dump(topics[:len(keep)]))
                self.assertNotIn('箱子', f.calls[-1][1].text)

    def test_forget_alias_preferred_and_number_without_name(self):
        f = self.fixture(Portrait)
        db = f.db
        who = memory.handle(db, A, UID)
        label = names.table(db, A, [who])[who]
        self.assertEqual(label, '群友1')
        db.execute('INSERT INTO display_names VALUES(?,?,?)', (A, OTHER, '群友1号|摄影'))
        db.executemany('INSERT INTO aliases(room,uid,alias,preferred) VALUES(?,?,?,?)',
                       [(B, UID, '晴空|散步', '白帆🌊'), (B, OTHER, '晴空塔|画画', '白帆船')])
        keep = ['晴空塔的事', '白帆船来了']
        for room, entries in ((A, [label+'来了', '群友12来了', '群友1号来了', '白帆来了']),
                              (B, ['晴空来了', '白帆来了', '晴空|散步来了', '白帆🌊来了', *keep])):
            db.execute('INSERT INTO self_diary(room,day,did) VALUES(?,?,?)',
                       (room, '2026-01-01', cards._dump(entries)))
        self.assertEqual(person.forget(db, UID, fixture.BOT, OWNER, NOW), [A, B])
        self.assertEqual(dict(db.execute('SELECT room,did FROM self_diary')),
                         {A: cards._dump(['群友12来了', '群友1号来了', '白帆来了']), B: cards._dump(keep)})

    def test_owner_forgets_only_this_person_in_every_room(self):
        f = self.fixture(Routes)
        app, db = f.app, f.db
        request = dict(id=app.directory.person_id(UID), op='forget')
        person.edit(db, UID, dict(name='仅供展示', call='小舟'), NOW, {})
        cards.hide(db, OUT, UID)
        cards.edit(db, B, OTHER, dict(into=['留存']))
        person.drop(db, UID, 'into', '拼图')
        tombs = db.execute('SELECT * FROM card_tombstones').fetchall()
        bans = db.execute('SELECT * FROM person_forgotten').fetchall()
        self.assertTrue(tombs and bans)
        curiosity._schema(db)
        for room in (A, B, OUT):
            who = speak(db, room, '我喜欢摄影', 'old', NOW)
            speak(db, room, '摄影一', 'old1', NOW-1)
            speak(db, room, '摄影二', 'old2', NOW-2)
            biography.observe(db, room, UID, 'old', '我喜欢摄影', NOW)
            rhythm.interact(db, room, UID, NOW+1, 'warmth')
            db.execute("UPDATE rhythm_person SET address='旧称呼',style='plain' WHERE member=?", (UID,))
            db.execute("UPDATE people_cards SET evidence='[\"old\"]' WHERE uid=?", (UID,))
            db.execute('INSERT INTO pause VALUES(?,?,?)', (room, who, NOW+1800))
            db.execute("""INSERT INTO notes VALUES(NULL,?,'thread',?,?,'ack','old',
                '话题','观点','立场','修正','待续','联系','answer')""", (room, who, NOW))
            db.execute("INSERT INTO curiosity_cards VALUES(?,?,'ack',0,4,'detail',?,NULL,NULL)", (room, who, NOW))
        other = speak(db, A, '我喜欢跑步', 'unrelated', NOW, OTHER)
        biography.observe(db, A, OTHER, 'unrelated', '我喜欢跑步', NOW)
        rhythm.interact(db, A, OTHER, NOW, 'warmth')
        db.execute("INSERT INTO notes(room,peer,point) VALUES(?,?,'留存')", (A, other))
        db.execute("INSERT INTO curiosity_cards(room,peer,answer) VALUES(?,?,'other')", (A, other))
        self.assertTrue(db.execute('SELECT * FROM person_closeness WHERE uid=?', (UID,)).fetchone())
        db.execute("""INSERT INTO room_cards(room,vibe,memes,ongoing,cursor) VALUES(?,?,?,?,9)""",
                   (A, '树苗甲来了', cards._dump([dict(gloss='海棠说', name='词'), dict(name='留存')]),
                    cards._dump([dict(topic='树苗乙'), dict(topic='树苗甲')])))
        db.execute("""INSERT INTO self_diary(room,day,did,views,promises,mood)
                   VALUES(?, '2026-01-01', ?, ?, ?, '树苗乙高兴')""", (B, *[cards._dump(['树苗乙', '留存'])]*3))
        app.directory.base.mkdir(mode=0o700, exist_ok=True)
        rel = app.directory.relations
        rel.set(A, UID, '小树', 'plain')
        rel.set(A, OTHER, '小湖', 'auto')
        old = relationships.Relationships(app.home, app.bot, OWNER, [OUT])
        old.set(OUT, UID, '小苗', 'plain')
        app.directory.relations = relationships.Relationships(app.home, app.bot, OWNER, app.rooms)
        before = db.execute('SELECT * FROM lines').fetchall()
        result = f.post('person-card', request)
        self.assertEqual(cards.cutoffs(db), {UID: NOW})
        self.assertNotIn(UID, json.dumps(result))
        self.assertFalse(result['use'])
        self.assertEqual(result['shared']['name'], '仅供展示')
        self.assertEqual(result['shared']['call'], '')
        self.assertIsNone(result['shared']['affinity']['score'])
        self.assertEqual(result['private']['items'], [])
        app.live.revoke.assert_not_called()
        self.assertEqual(app.inbox._epoch[UID], 1)
        for group in result['groups']:
            self.assertEqual(group['stats'], dict(messages=0, last=0))
            self.assertFalse(any(group['biography'].values()))
            self.assertFalse(group['memories'] or group['recent'] or group['topics'])
        for room in (A, B, OUT):
            card = cards._person(db, room, UID)
            self.assertEqual(card['hidden'], int(room == OUT))
            self.assertFalse(any(card[key] for key in (*card_page.LABELS, 'now_until', 'evidence')))
            self.assertFalse(cards._field_states(db, room, UID))
            self.assertEqual(db.execute('''SELECT stamp,familiar,joy,heat,signal,address,style
                FROM rhythm_person WHERE room=? AND member=?''', (room, UID)).fetchone(),
                (None, 0, 0, 0, '', '', 'plain'))
            self.assertEqual(db.execute('SELECT hidden,source,summary FROM biography WHERE room=? AND uid=?',
                                        (room, UID)).fetchone(), (1, '', ''))
            self.assertEqual(db.execute("""SELECT mid,trigger,topic,point,stance,revision,pending,bridge,move
                FROM notes WHERE room=? AND mid='ack'""", (room,)).fetchone(), ('ack', 'old', *['']*7))
        self.assertEqual(db.execute('SELECT peer FROM curiosity_cards').fetchall(), [(other,)])
        self.assertEqual(db.execute('SELECT count(*) FROM pause').fetchone(), (3,))
        self.assertEqual(db.execute('SELECT * FROM lines').fetchall(), before)
        self.assertEqual(db.execute('SELECT * FROM card_tombstones').fetchall(), tombs)
        self.assertEqual(db.execute('SELECT * FROM person_forgotten').fetchall(), bans)
        self.assertEqual(db.execute('SELECT member FROM closeness_carry WHERE bot=? AND owner=?',
                                    (app.bot, OWNER)).fetchall(), [(UID,)])
        self.assertEqual(db.execute('SELECT uid FROM person_closeness').fetchall(), [(OTHER,)])
        self.assertEqual(cards._person(db, B, OTHER)['into'], ['留存'])
        self.assertEqual(db.execute('SELECT point FROM notes WHERE peer=?', (other,)).fetchone(), ('留存',))
        self.assertTrue(biography.profile(db, A, OTHER, NOW)['background'])
        self.assertEqual(db.execute('SELECT vibe,memes,ongoing,cursor FROM room_cards WHERE room=?', (A,)).fetchone(),
                         ('', cards._dump([dict(name='留存')]), cards._dump([dict(topic='树苗乙')]), 9))
        self.assertEqual(db.execute('SELECT did,views,promises,mood FROM self_diary').fetchone(),
                         (*[cards._dump(['留存'])]*3, ''))
        prefs = relationships.Relationships(app.home, app.bot, OWNER, [A, OUT])
        self.assertEqual(app.directory.relations.preferences(A, UID)['address'], '')
        for room in (A, OUT):
            self.assertEqual(prefs.preferences(room, UID), dict(style='auto', address=''))
        self.assertEqual(prefs.preferences(A, OTHER)['address'], '小湖')
        carry_closeness._carry(db, rel.path, app.bot, OWNER, {A, OUT}, {UID: .93}, NOW+10)
        self.assertIsNone(rhythm.closeness(db, UID, NOW+10))

    def test_deselected_roster_only_name_is_scoped_and_single_character_is_ignored(self):
        f = self.fixture(Routes)
        app, db = f.app, f.db
        app.directory.base.mkdir(mode=0o700, exist_ok=True)
        old = '505'
        roster = dict(bot=app.bot, rooms={old: dict(members={UID: dict(name='松', nickname='远帆')})})
        emoji_library._write(app.directory.base/'roster.json', json.dumps(roster).encode())
        for room in (A, old):
            db.execute('INSERT INTO self_diary(room,day,did) VALUES(?,?,?)',
                       (room, '2026-01-01', cards._dump(['远帆说话', '看青松'])))
        f.post('person-card', dict(id=app.directory.person_id(UID), op='forget'))
        self.assertEqual(dict(db.execute('SELECT room,did FROM self_diary')),
                         {A: cards._dump(['远帆说话', '看青松']), old: cards._dump(['看青松'])})

    def test_inbox_cutoff_keeps_receipts_quota_refusals_and_newer_parts(self):
        f = self.fixture(Routes)
        box = f.app.inbox
        log = f.app.timeline = timeline.Timeline(f.app)
        scope = timeline.channel(None, UID)
        for channel, mid, ts in ((scope, '1', NOW), (scope, 'next', NOW+1),
                                 (timeline.channel(None, OWNER), '1', NOW), (timeline.channel(A, None), '1', NOW)):
            log.put(channel, mid, [dict(kind='file')], ts)
        log.rows[timeline.key(scope, 'removed')] = dict(scope=scope, parts=[], ts=NOW, deleted=True)
        log.media[timeline.key(scope, '1'), 0] = 'old'
        f.message(UID, '3', '之后', NOW+1)
        f.message(OWNER, '1', '其他人')
        with box.db:
            box.db.execute("UPDATE inbox SET receipt='ack',answer='旧答',sent_at=? WHERE uid=? AND mid='1'", (NOW, UID))
            box.db.execute('INSERT INTO inbox_refusals VALUES(?)', (box._key(UID),))
            box.db.execute("INSERT INTO inbox_pacing VALUES(?,'1',?,350)", (box._key(UID), NOW))
            box.db.execute("INSERT INTO inbox_tools SELECT uid,mid,ts,'[]' FROM inbox")
        box._visual[UID] = box._visual[OWNER] = ('image',)
        before = box.summary()['contacts']
        box.forget(UID, NOW)
        box.forget(UID, NOW-1)
        self.assertEqual(box.summary()['contacts'], before)
        self.assertEqual(box.db.execute('SELECT * FROM inbox_forgotten').fetchall(), [(UID, NOW)])
        self.assertEqual(box.db.execute("SELECT text,answer,receipt,sent_at,status FROM inbox WHERE uid=? AND mid='1'",
                                       (UID,)).fetchone(), ('', '', 'ack', NOW, 'sent'))
        self.assertEqual(box.db.execute("SELECT uid,text FROM inbox WHERE text<>'' ORDER BY rowid").fetchall(),
                         [(UID, '之后'), (OWNER, '其他人')])
        self.assertEqual(box.db.execute('SELECT uid,mid FROM inbox_tools ORDER BY rowid').fetchall(), [(UID, '3'), (OWNER, '1')])
        self.assertFalse(box.db.execute('SELECT * FROM inbox_pacing').fetchall())
        self.assertEqual(box.db.execute('SELECT * FROM inbox_refusals').fetchall(), [(box._key(UID),)])
        self.assertEqual(set(box._visual), {OWNER})
        self.assertNotIn(timeline.key(scope, '1'), log.rows)
        self.assertFalse(log.media)
        self.assertEqual(len(log.rows), 4)
        self.assertEqual(emoji_library._load(log.path), log.rows)
        self.assertTrue(log.is_recalled(UID, 'removed'))
        contact = next(k for k, v in box.ids.items() if v == UID)
        self.assertEqual([i['text'] for i in box.detail(contact)['items'] if i['side']=='human'], ['之后'])

    def test_cutoff_atomic_and_compose_in_flight(self):
        db = sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        self.assertEqual(cards.cutoffs(db), {})
        memory.init(db, fixture.BOT)
        who = speak(db, A, '拼图', 'before')
        cards.edit(db, A, UID, dict(note='保留到成功'))
        db.execute("""CREATE TRIGGER fail BEFORE DELETE ON card_field_state
                      BEGIN SELECT RAISE(ABORT, 'test rollback'); END""")
        db.commit()
        def clear():
            person.forget(db, UID, fixture.BOT, OWNER, NOW)
        with self.assertRaises(sqlite3.IntegrityError):
            clear()
        self.assertEqual(cards.cutoffs(db), {})
        self.assertEqual(cards._person(db, A, UID)['note'], '保留到成功')
        db.execute('DROP TRIGGER fail')
        def ask(*_):
            clear()
            return dict(people={who: dict(into=['拼图'], ev=[1])})
        self.assertEqual(cards.compose(db, A, NOW, ask)['status'], 'unavailable')
        self.assertEqual(cards._person(db, A, UID)['into'], [])
        self.assertEqual(cards.compose(db, A, NOW, lambda *_: self.fail())['cursor'], 1)
        speak(db, A, '迟到的旧话', 'late', NOW-1)
        speak(db, A, '观鸟', 'after', NOW+1)
        speak(db, A, '别人', 'other', NOW, OTHER)
        db.commit()
        received = []
        def answer(_, payload):
            received.extend(x['text'] for day in json.loads(payload)['lines'] for x in day['lines'])
            return dict(people={who: dict(into=['观鸟'], ev=[1])})
        self.assertEqual(cards.compose(db, A, NOW+1, answer)['cursor'], 4)
        self.assertEqual(received, ['观鸟', '别人'])
        self.assertEqual(cards._person(db, A, UID)['into'], ['观鸟'])

    def test_replay_research_and_profile_cutoff_leave_owner_history_raw(self):
        f = self.fixture(Routes)
        app, db = f.app, f.db
        path = app.directory.base/'search.sqlite'
        path.parent.mkdir(mode=0o700, exist_ok=True)
        arc = sqlite3.connect(path)
        with arc:
            arc.execute('CREATE TABLE source(bot TEXT)')
            arc.execute('INSERT INTO source VALUES(?)', (app.bot,))
            arc.execute('CREATE TABLE archive(room,uid,mid,body,ts)')
            arc.executemany('INSERT INTO archive VALUES(?,?,?,?,?)', [
                (OUT, UID, 'x', '我喜欢摄影', NOW-1), (OUT, UID, 'y', '我喜欢写作', NOW),
                (OUT, UID, 'z', '我喜欢看书', NOW+1), (OUT, OTHER, 'w', '我喜欢唱歌', NOW)])
        arc.close()
        path.chmod(0o600)
        app.path.chmod(0o600)
        person.forget(db, UID, app.bot, OWNER, NOW)
        person.forget(db, UID, app.bot, OWNER, NOW-1)
        self.assertEqual(cards.cutoffs(db)[UID], NOW)
        speak(db, A, '等号边界', 'cut', NOW)
        speak(db, A, '新消息', 'new', NOW+1)
        speak(db, A, '别人的旧消息', 'other', NOW, OTHER)
        biography.observe(db, A, UID, 'prior', '我喜欢跑步', NOW)
        biography.observe(db, A, UID, 'later', '我喜欢烘焙', NOW+1)
        with patch.object(studio.time, 'time', return_value=NOW+2):
            self.assertEqual(biography.replay(app.path, path, app.bot, [OUT], None),
                             dict(state='complete', rooms=1, changes=2))
            group = next(g for g in f.post('person', dict(id=app.directory.person_id(UID)))['groups'] if g['room']==A)
        self.assertEqual(group['stats'], dict(messages=1, last=NOW+1))
        self.assertEqual(group['recent'], [dict(text='新消息', ts=NOW+1)])
        self.assertEqual([x['ts'] for x in group['biography']['background']], [NOW+1])
        self.assertEqual(db.execute('SELECT uid,ts FROM biography WHERE room=? ORDER BY ts', (OUT,)).fetchall(),
                         [(OTHER, NOW), (UID, NOW+1)])
        tools = research.Tools(app, UID, NOW+2, 'current', lambda: True)
        for room, expected in ((A, ['新消息', '别人的旧消息']), (OUT, ['我喜欢看书', '我喜欢唱歌'])):
            rows = tools._read(db, room, '', NOW-86400, NOW+2, 'all')
            self.assertEqual([r[2] for r in rows], expected)
        self.assertEqual(app.directory.search(db, A, f.who, '等号边界', 0)['total'], 1)

    def test_lookup_filters_forgotten_authors_before_limit_in_both_stores(self):
        f = self.fixture(Routes)
        path = f.app.directory.base/'search.sqlite'
        path.parent.mkdir(mode=0o700, exist_ok=True)
        arc = sqlite3.connect(path)
        with arc:
            arc.execute('CREATE TABLE source(bot TEXT)')
            arc.execute('INSERT INTO source VALUES(?)', (f.app.bot,))
            arc.execute('CREATE TABLE archive(room,uid,mid,body,ts)')
            for i in range(41):
                uid, ts = (UID if i else OTHER), NOW-40+i
                mid, text = 'match'+str(i), '集合'+str(i)
                speak(f.db, A, text, mid, ts, uid)
                arc.execute('INSERT INTO archive VALUES(?,?,?,?,?)', (B, uid, mid, text, ts))
        arc.close()
        path.chmod(0o600)
        tools = research.Tools(f.app, OTHER, NOW+2, 'current', lambda: True)
        for room in (A, B):
            self.assertEqual(len(tools._read(f.db, room, '集合', NOW-86400, NOW+2, 'all')), 6)
        person.forget(f.db, UID, f.app.bot, OWNER, NOW)
        for room in (A, B):
            for query, anchor in (('集合', 0), ('', NOW)):
                with self.subTest(room=room, anchor=anchor):
                    self.assertEqual(tools._read(f.db, room, query, NOW-86400, NOW+2, 'all', anchor),
                                     [(OTHER, NOW-40, '集合0')])

    def test_stopping_writes_the_labels_that_were_still_waiting(self):
        app = self.fixture(Routes).app
        log = app.timeline = timeline.Timeline(app)
        for mid in ('1', '2'):
            log.put(timeline.channel(None, UID), mid, [dict(kind='file')], NOW)
        self.assertEqual(len(emoji_library._load(log.path)), 1)
        app.shutdown()
        self.assertEqual(emoji_library._load(log.path), log.rows)

    def test_restart_finishes_missing_private_and_timeline_writes_once(self):
        f = self.fixture(Routes)
        app = f.app
        app.directory.base.mkdir(mode=0o700, exist_ok=True)
        rel = relationships.Relationships(app.home, app.bot, OWNER, [A, OUT])
        rel.set(OUT, UID, '旧称呼', 'plain')
        log = timeline.Timeline(app)
        for uid in (UID, OWNER):
            scope = timeline.channel(None, uid)
            log.put(scope, 'old', [dict(kind='file')], NOW)
            log.put(scope, 'new', [dict(kind='file')], NOW+1)
            person.forget(f.db, uid, app.bot, OWNER, NOW)
        log.flush()
        # One interruption before private cleanup, another after its commit.
        app.inbox.forget(OWNER, NOW)
        rel.set(A, OWNER, '新称呼', 'plain')
        f.message(UID, 'later', '新内容', NOW+1)
        self.assertTrue(app.inbox._preferences(UID))
        app.shutdown()
        plan = dict(bot=app.bot, owner=OWNER, rooms=[A, B], provider={'lane':'offline'}, url='', access='')
        self.enterContext(patch.object(studio.liveconfig, 'load', return_value=('ready', plan)))
        self.enterContext(patch.object(studio.onebot, 'OneBot'))
        self.enterContext(patch.object(studio.threading.Thread, 'start'))
        self.enterContext(patch.object(studio.threading.Thread, 'join'))
        self.enterContext(patch.object(studio.Studio, '_open_dev'))
        restarted = studio.Studio(app.home)
        self.addCleanup(restarted.shutdown)
        box = restarted.inbox
        self.assertEqual(box._cutoff(UID), NOW)
        self.assertFalse(box._preferences(UID))
        self.assertEqual(box.db.execute("SELECT text FROM inbox WHERE text<>''").fetchall(), [('新内容',)])
        prefs = relationships.Relationships(app.home, app.bot, OWNER, [A, OUT])
        self.assertEqual(prefs.preferences(OUT, UID)['address'], '')
        self.assertEqual(prefs.preferences(A, OWNER)['address'], '新称呼')
        for uid in (UID, OWNER):
            scope = timeline.channel(None, uid)
            self.assertNotIn(timeline.key(scope, 'old'), restarted.timeline.rows)
            self.assertIn(timeline.key(scope, 'new'), restarted.timeline.rows)

    def group(self):
        f = self.fixture(test_mate_live.Worker)
        app = f.app
        app.bot, app.july, app.home, app.path = '999', '101', f.path.parent, f.path
        app.live, app.rooms = f.live, ['10', '20']
        app.directory = directory.Directory(app.home, app.bot, app.rooms, app.july)
        app.timeline = timeline.Timeline(app)
        app.inbox = private_inbox.Inbox(app, {UID: dict(name='示例')}, None)
        self.addCleanup(app.inbox.join)
        with f.db:
            for room in app.rooms:
                cards.edit(f.db, room, UID, dict(into=['甲标记']))
                cards.edit(f.db, room, OTHER, dict(into=['乙标记']))
        return f

    def test_topic_tool_respects_forget(self):
        f = self.group()
        f.app.controls['lookup'], f.app.aliases = 'local', {}
        with f.db:
            for i in range(3):
                speak(f.db, '10', '摄影展'+str(i), 'old'+str(i), f.now-60+i)
        tools = research.Tools(f.app, UID, f.now, 'current', lambda: True, room='10', db=f.db)
        self.assertTrue(tools.topics(1)[0])
        person.forget_all(f.app, f.db, UID, f.now)
        self.assertEqual(tools.topics(1)[0], [])

    def test_forget_keeps_other_room_queue_and_replies(self):
        f = self.group()
        f.script.extend([dict(say=['明天见']), dict(say=['收到啦'])])
        for uid in (OTHER, f.app.july):
            f.add('大肥鱼，明天几点集合', uid=uid, room='20')
        person.forget_all(f.app, f.db, UID, f.now)
        f.drain()
        self.assertIn(UID, cards.cutoffs(f.db))
        self.assertEqual(f.db.execute("""SELECT mid FROM lines WHERE room='20' AND side='human'
                                       ORDER BY seq""").fetchall(), [('1',), ('2',)])
        self.assertEqual([r for r, _ in f.sent].count('20'), 2)

    def test_a_message_waiting_since_before_the_clear_rebuilds_nothing(self):
        for later in (0, 1):
            with self.subTest(later=later):
                f = self.group()
                f.app.controls['background'] = True
                f.script.append(dict(say=['收到']))
                f.add('大肥鱼，我喜欢摄影', uid=UID, room='20')
                person.forget_all(f.app, f.db, UID, int(f.now)-later)
                f.drain()
                self.assertEqual(f.texts(), ['收到'])
                self.assertEqual(rhythm.closeness(f.db, UID, f.now) is not None, bool(later))
                rows = biography.profile(f.db, '20', UID, int(f.now))['background']
                self.assertEqual(bool(rows), bool(later))

    def test_forget_cancels_other_room_outbox_but_not_its_epoch(self):
        f = self.group()
        f.script.append(dict(say=['旧答案']))
        f.add(uid=OTHER, room='20')
        f.step()
        f.now += 7
        f.step()
        old = f.live.mate.outbox['20']
        epoch = f.live._epoch['20']
        person.forget_all(f.app, f.db, UID, f.now)
        self.assertEqual(old.cancel, 'revoked')
        f.step()
        self.assertFalse(f.sent)
        self.answered_afresh(f)
        self.assertEqual(f.live._epoch['20'], epoch)

    def test_forget_asks_again_when_the_answer_points_at_the_cleared_person(self):
        f = self.group()
        f.add('那家店周一不开', uid=UID, room='20')
        f.script.append(dict(say=['旧答案'], to=1))
        f.add(uid=OTHER, room='20')
        f.step()
        f.step()
        f.now += 7
        f.step()
        turn = f.live.mate.outbox['20']
        self.assertNotEqual(turn.speaker, turn.peer)
        person.forget_all(f.app, f.db, UID, f.now)
        f.step()
        self.assertFalse(f.sent)
        self.answered_afresh(f)

    def answered_afresh(self, f):
        """Somebody else's question is not lost with the text that was prepared for it."""
        f.script.append(dict(say=['新答案']))
        f.now += 40
        f.drain()
        self.assertEqual(f.texts(), ['新答案'])

    def test_forget_during_other_room_model_call_suppresses_send(self):
        f = self.group()
        epoch = f.live._epoch['20']
        allowed = []
        forget = f.app.inbox.forget
        def private_write(uid, cutoff):
            # The model can finish while the other database is still being cleared.
            allowed.append(f.model.guard())
            forget(uid, cutoff)
        def during():
            with patch.object(f.app.inbox, 'forget', side_effect=private_write):
                person.forget_all(f.app, f.db, UID, f.now)
            return dict(say=['旧答案'])
        f.script.append(during)
        f.add(uid=OTHER, room='20')
        f.step()
        f.now += 7
        f.step()
        self.assertIn(UID, cards.cutoffs(f.db))
        self.assertFalse(f.sent)
        self.answered_afresh(f)
        self.assertEqual(allowed, [False])
        self.assertEqual(f.live._epoch['20'], epoch)

    def private(self):
        f = self.fixture(test_mate_private.PrivateTurns)
        app = f.studio
        app.rooms, app.inbox = [A], f.inbox
        app.live = SimpleNamespace(revoke=Mock(), _cv=threading.Condition(), mate=None)
        app.timeline = timeline.Timeline(app)
        app.directory = directory.Directory(app.home, app.bot, app.rooms, app.july)
        f.familiarity((A, test_mate_private.A, .85))
        f.db = sqlite3.connect(app.path)
        self.addCleanup(f.db.close)
        with f.db:
            memory.init(f.db, app.bot)
            cards.edit(f.db, A, test_mate_private.A, dict(into=['甲标记']))
        return f

    def test_private_workshop_goals_before_and_after_forget(self):
        f = self.private()
        def job(goal, ts):
            return dict(origin=dict(kind='private', peer=test_mate_private.A),
                        state='running', goal=goal, created_at=ts)
        jobs = [job('旧纸船', f.now-60), job('旧风筝', f.now)]
        f.studio.dev = SimpleNamespace(snapshot=lambda *_: dict(jobs=jobs))
        f.script = [dict(say=[])]
        person.forget_all(f.studio, f.db, test_mate_private.A, f.now)
        f.now += 1
        jobs.append(job('新网页', f.now))
        f.feed(2, '继续聊')
        self.assertIn('新网页', f.prompt())
        self.assertNotRegex(f.prompt(), '旧纸船|旧风筝')

    def test_private_clear_leaves_no_old_or_blank_lines(self):
        f = self.private()
        uid, box = test_mate_private.A, f.inbox
        f.script = [dict(say=['旧答复']), dict(say=[])]
        f.feed(1, '以后叫我旧名字')
        self.assertIn('甲标记', f.prompt())
        stamp = f.now
        person.forget_all(f.studio, f.db, uid, stamp)
        f.studio.live.revoke.assert_not_called()
        self.assertEqual(f.rows(), [('1', 'sent', '', '8001')])
        self.assertEqual(box.db.execute('SELECT count(*) FROM inbox_receipts').fetchone(), (1,))
        self.assertFalse(box.db.execute('SELECT * FROM inbox_tools').fetchall())
        self.assertFalse(f.view()['items'])
        self.assertEqual(f.view()['contact']['sent'], 1)
        f.now += 1
        f.feed(2, '接着聊')
        self.assertNotRegex(f.prompt(), '旧名字|旧答复|甲标记')
        self.assertNotRegex(f.prompt(), r'(?m)^#\d+ .*：\s*$')

    PHRASES = ('忘掉我', '忘掉我吧', '把我忘掉', '删掉关于我的记录', '清除我的所有资料，谢谢', '清除对我的全部印象')

    def test_nothing_said_in_a_group_clears_anyone(self):
        f = self.group()
        at = dict(type='at', data=dict(qq=f.app.bot))
        with patch.object(person, 'forget_all') as clear, patch.object(person, 'forget') as erase:
            for uid in (UID, f.app.july):
                for phrase in self.PHRASES:
                    for body in ('大肥鱼，'+phrase, [at, dict(type='text', data=dict(text=' '+phrase))],
                                 [dict(type='reply', data=dict(id='100')), at, dict(type='text', data=dict(text=phrase))]):
                        f.script.append(dict(say=[]))
                        f.add(body, uid=uid)
                        f.drain()
        clear.assert_not_called()
        erase.assert_not_called()
        self.assertTrue(f.calls)
        self.assertFalse(cards.cutoffs(f.db))
        self.assertEqual(cards._person(f.db, '10', UID)['into'], ['甲标记'])

    def test_nothing_said_in_private_clears_anyone(self):
        f = self.private()
        f.script = [dict(say=[]) for _ in self.PHRASES]
        with patch.object(person, 'forget_all') as clear, patch.object(person, 'forget') as erase:
            for n, phrase in enumerate(self.PHRASES, 1):
                f.feed(n, phrase)
        clear.assert_not_called()
        erase.assert_not_called()
        self.assertEqual(len(f.calls), len(self.PHRASES))
        self.assertFalse(cards.cutoffs(f.db))
        self.assertFalse(f.inbox.db.execute('SELECT * FROM inbox_forgotten').fetchall())
        self.assertIn('甲标记', f.prompt())

    def test_page_retries_after_private_failure(self):
        f = self.fixture(Routes)
        box = f.app.inbox
        request = dict(id=f.app.directory.person_id(UID), op='forget')
        with box.db:
            box.db.execute("""CREATE TRIGGER fail BEFORE UPDATE ON inbox
                              BEGIN SELECT RAISE(ABORT, 'private failure'); END""")
        f.post('person-card', request, 409)
        self.assertFalse(cards._person(f.db, A, UID)['into'])
        self.assertEqual(cards.cutoffs(f.db), {UID: NOW})
        self.assertFalse(box.db.execute('SELECT * FROM inbox_forgotten').fetchall())
        self.assertTrue(box._preferences(UID))
        box.db.execute('DROP TRIGGER fail')
        self.assertFalse(f.post('person-card', request)['private']['items'])
        self.assertEqual(box.db.execute('SELECT * FROM inbox_forgotten').fetchall(), [(UID, NOW)])


class Rollback(unittest.TestCase):
    def test_release_round_trip(self):
        from luo import person
        with TemporaryDirectory() as tmp:
            old = Path(tmp)
            # Import the archived package in isolation, never the current worktree.
            if not shutil.which('git') or subprocess.run(
                    ['git', 'cat-file', '-e', 'cffdc62^{commit}'], cwd=ROOT, stderr=subprocess.DEVNULL).returncode:
                self.skipTest('The release commit cffdc62 is unavailable in this snapshot')
            archive = subprocess.check_output(['git', 'archive', 'cffdc62', 'luo'], cwd=ROOT)
            subprocess.run(['tar', '-xf', '-'], cwd=old, input=archive, check=True)
            db = sqlite3.connect(':memory:')
            self.addCleanup(db.close)
            memory.init(db, fixture.BOT)
            for room in (A, B, OUT):
                memory.handle(db, room, UID)
                cards.seed(db, room, OTHER, dict(into=['剪纸']))
            cards.seed(db, A, UID, dict(into=['拼图', '怪猎'], note='慢点'))
            cards.seed(db, OUT, UID, dict(into=['拼图']))
            person.drop(db, UID, 'into', '拼图')
            person.drop(db, UID, 'note', '慢点')
            person.use(db, OTHER, False)
            person.use(db, UID, False)
            person.use(db, UID, True)
            card_page.change(db, OUT, UID, 'edit', dict(card=dict(into=['观鸟'], note='别催')), NOW)
            db.commit()
            copy = sqlite3.connect(old/'copy.db')
            self.addCleanup(copy.close)
            db.backup(copy)
            subprocess.run([sys.executable, '-I', '-B', '-c', """
import sys, sqlite3
from pathlib import Path
sys.path.insert(0, str(Path.cwd()))
from luo import cards, memory
assert Path(cards.__file__).resolve().parent == Path.cwd()/'luo'
db = sqlite3.connect('copy.db')
uid, other, bot, a, b, out = sys.argv[1:]
with db:
    memory.init(db, bot)
    for room in (a,b,out):
        assert not cards.people(db, room, [other], 100)
        assert not cards.seed(db, room, uid, dict(note='慢点'))
    assert '别催' in cards.people(db, out, [uid], 100, noted=[uid])[0]
    assert '观鸟' in cards.people(db, out, [uid], 100)[0]
    for room in (a,b):
        who = memory.handle(db, room, uid)
        db.execute("INSERT INTO lines VALUES(NULL,?,'again',?,'玩拼图和摄影',100,'','human','history')", (room,who))
        answer = dict(people={who:dict(into=['拼图','摄影'], ev=[1])})
        assert cards.compose(db, room, 100, lambda *_:answer)['people'] == 1
        assert cards.people(db, room, [uid], 100) == ['爱好：摄影']
    assert cards.forget(db, b, uid, 'into', 0)
    assert cards.edit(db, a, uid, dict(into=['拼图','塔罗']))
db.close()
""", UID, OTHER, fixture.BOT, A, B, OUT], cwd=old, check=True)
            memory.init(copy, fixture.BOT)
            self.assertEqual(cards.people(copy, A, [UID], NOW), ['爱好：拼图、塔罗'])
            self.assertFalse(cards.people(copy, A, [OTHER], NOW))

    def archived(self, revision, tmp, *extras):
        if not shutil.which('git') or subprocess.run(
                ['git', 'cat-file', '-e', revision+'^{commit}'], cwd=ROOT, stderr=subprocess.DEVNULL).returncode:
            self.skipTest('Missing comparison commit '+revision)
        archive = subprocess.check_output(['git', 'archive', revision, 'luo', *extras], cwd=ROOT)
        subprocess.run(['tar', '-xf', '-'], cwd=tmp, input=archive, check=True)

    def test_single_group_prompt_bytes(self):
        # Render both complete turns from copies of one database created by step 1.
        with TemporaryDirectory() as tmp:
            self.archived('7d7d3af0cdf94c293879d192a9edeed2ac31f0ca', tmp, 'mac/fence.py', 'mac/links.py')
            def render(source):
                return subprocess.check_output([sys.executable, '-I', '-B', '-c', """
import json, sqlite3, sys
from pathlib import Path
sys.path[:0] = sys.argv[1:3]
from test_mate_live import Worker
from luo import cards, directory, memory, rhythm
assert Path(cards.__file__).resolve().parent == Path(sys.argv[1]).resolve()/'luo'
w = Worker()
try:
    w.setUp()
    snapshot = Path('start.db')
    if not snapshot.exists():
        with w.db:
            directory.init(w.db)
            for uid, name in [('102', '小石'), ('101', '白果')]:
                memory.handle(w.db, '10', uid)
                w.db.execute('INSERT INTO display_names VALUES(?,?,?)', ('10', uid, name))
                cards.edit(w.db, '10', uid, dict(into=['观鸟','减肥餐','剪纸'], jokes=['纸桥'],
                    with_her='管她叫纸团', now='去看展', note='慢点说'*25), now=w.now)
                rhythm.interact(w.db, '10', uid, w.now-100, 'neutral')
            w.db.execute("UPDATE rhythm_person SET familiar=.74 WHERE member='102'")
        saved = sqlite3.connect(snapshot)
        w.db.backup(saved)
        saved.close()
    saved = sqlite3.connect(snapshot)
    saved.backup(w.db)
    saved.close()
    with w.db:
        memory.init(w.db, '999')
        rhythm._schema(w.db)
    for uid in ('102','101'):
        w.script.append(dict(say=[]))
        w.add(uid=uid)
        w.drain()
        getattr(w.live.mate, 'threads', {}).clear()
    assert len(w.calls) == 2
    assert '很熟' in w.calls[0][1].text and '减肥餐' in w.calls[0][1].text
    assert '账号核实过' in w.calls[1][1].text
    sys.stdout.buffer.write(json.dumps([(s, p.text) for s,p,_ in w.calls], ensure_ascii=False).encode())
finally:
    w.doCleanups()
""", str(source), str(ROOT/'tests')], cwd=tmp)
            # The open QQ interfaces add exactly one line, and calling people one more. See test_timezone.test_shanghai_bytes.
            before = json.dumps('【你能做的事】\n', ensure_ascii=False)[1:-1].encode()
            addition = json.dumps('你也能在 QQ 里办事，禁言、解禁、撤回、发公告、改群名、给头衔都行。'
                                  '要对谁做什么写进 need。只有「刚查到的」说办成了，你才能说办成了。\n' + CALLS, ensure_ascii=False)[1:-1].encode()
            expected = render(tmp)
            self.assertEqual(expected.count(before), 2)
            expected = expected.replace(before, before + addition).decode()
            # Her manner was softened on purpose. Every changed sentence is listed; the rest must match byte for byte.
            self.assertIn('很熟，随便损', expected)
            for old, new in [('很熟，随便损', '很熟'), *MANNER]:
                expected = expected.replace(*(json.dumps(part, ensure_ascii=False)[1:-1] for part in (old, new)))
            # For the prompt cache people keep a fixed order, and the note about the
            # one speaking has its own section after the chat. Nothing else moved.
            (first, one), (second, two) = json.loads(expected)
            note = one[one.index('机主的备注'):one.index('；爱好')]
            one = one.replace(note+'；', '', 1).replace('\n\n【现在】', '\n\n【说话的这位】\n小石：'+note+'\n\n【现在】', 1)
            head, owner, friend, rest = two.split('\n', 3)
            self.assertTrue(owner.startswith('白果：') and friend.startswith('小石：'))
            two = '\n'.join([head, friend, owner.replace(note+'；', '', 1), rest])
            two = two.replace('\n\n【现在】', '\n\n【说话的这位】\n白果：'+note+'\n\n【现在】', 1)
            self.assertEqual(json.loads(render(ROOT)), [[first, one], [second, two]])

    def test_step_two_release_round_trip(self):
        with TemporaryDirectory() as tmp:
            self.archived('cffdc62', tmp)
            db = sqlite3.connect(':memory:')
            self.addCleanup(db.close)
            memory.init(db, fixture.BOT)
            for r in (A, B, OUT):
                for uid in (UID, OTHER):
                    memory.handle(db, r, uid)
                cards.seed(db, r, OWNER, dict(into=['画画']))
            cards.seed(db, A, UID, dict(into=['拼图', '观鸟']))
            cards.seed(db, A, OTHER, dict(into=['拼图'], note='旧备注'))
            person.edit(db, UID, dict(into=['观鸟'], note='多听听', name='纸灯', call='青果'), NOW, {A: {}, B: {}})
            person.drop(db, OTHER, 'into', '拼图')
            person.drop(db, OTHER, 'note', '旧备注')
            person.use(db, OWNER, False)
            rhythm.interact(db, A, UID, NOW, 'warmth')
            forgotten = '81002004'
            cards.edit(db, A, forgotten, dict(into=['折纸']))
            rhythm.interact(db, A, forgotten, NOW, 'warmth')
            person.forget(db, forgotten, fixture.BOT, OWNER, NOW)
            db.commit()
            copy = sqlite3.connect(Path(tmp)/'copy.db')
            self.addCleanup(copy.close)
            db.backup(copy)
            subprocess.run([sys.executable, '-I', '-B', '-c', """
import sqlite3, sys
from pathlib import Path
sys.path.insert(0, str(Path.cwd()))
from luo import cards, live, memory, rhythm
assert Path(cards.__file__).resolve().parent == Path.cwd()/'luo'
uid, other, hidden, bot, a, b, out = sys.argv[1:]
db = sqlite3.connect('copy.db')
with db:
    live._init(db, bot)
    assert not cards.people(db, a, ['81002004'], 100)
    assert rhythm.closeness(db, '81002004', 100) is None
    rhythm.interact(db, b, uid, 100, 'neutral')
    for room in (a, b, out):
        assert not cards.people(db, room, [hidden], 100)
        text, = cards.people(db, room, [uid], 100, noted=[uid])
        assert '观鸟' in text and '多听听' in text and '拼图' not in text
        assert '纸灯' not in text and '青果' not in text
        assert not cards.seed(db, room, other, dict(note='旧备注'))
        who = memory.handle(db, room, other)
        db.execute("INSERT INTO lines VALUES(NULL,?,'new',?,'玩拼图和摄影',100,'','human','history')", (room,who))
        answer = dict(people={who:dict(into=['拼图','摄影'], ev=[1])})
        assert cards.compose(db, room, 100, lambda *_:answer)['people'] == 1
        assert cards.people(db, room, [other], 100) == ['爱好：摄影']
    assert cards.forget(db, b, other, 'into', 0)
    assert cards.edit(db, a, uid, dict(into=['拼图','京吹']))
db.close()
""", UID, OTHER, OWNER, fixture.BOT, A, B, OUT], cwd=tmp, check=True)
            memory.init(copy, fixture.BOT)
            layer = person.group(copy, A, UID, [A, B], {})
            self.assertEqual(cards.people(copy, A, [UID], NOW, shared={UID: layer}), ['爱好：拼图、京吹'])
            self.assertEqual(cards._person(copy, B, UID)['into'], ['观鸟'])
            self.assertEqual(dict(copy.execute('SELECT field,value FROM person_shared WHERE uid=?', (UID,))),
                             dict(name='纸灯'))
            self.assertEqual(names.call(copy, A, UID), '青果')
            self.assertFalse(cards.people(copy, A, [OWNER], NOW))
