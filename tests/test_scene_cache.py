"""Synthetic group turns, including the bytes of the actual Claude request."""
import json
import os
import random
import sqlite3
import statistics
import threading
import unittest
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import patch

from luo import anthropic, api_profiles, cards, directory, mate, mate_live, memory, model, names, owner, person, scene, studio, video

NOW = 1780290000


class GroupCache(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(':memory:')
        self.addCleanup(self.db.close)
        memory.init(self.db, '101')
        directory.init(self.db)
        self.peer = memory.handle(self.db, '201', '301')
        self.windows = {}
        self.n = 0

    def add(self, count=1, body='', *, kind='listen', who=None, at=None):
        for _ in range(count):
            self.n += 1
            self.db.execute('INSERT INTO lines VALUES(NULL,?,?,?,?,?,?,?,?)',
                            ('201', str(self.n), who or self.peer, body or f'合成消息{self.n}。',
                             at or NOW+self.n, 'sample', 'human', kind))

    def build(self, live=True, **options):
        options.setdefault('seen_seq', self.n)
        if live:
            options['windows'] = self.windows
        return scene.build(self.db, '201', options.pop('now', NOW+self.n), bot='101', **options)

    def prompt(self, view):
        return mate.user(view, card=f'群卡第{self.n}次', people=['甲'], diary='记录',
                         clock=str(self.n), why='合成场景', as_payload=True)

    def test_prefix(self):
        rng = random.Random(14)
        client = anthropic.ClaudeModel(self.db, env={'LUO_ALLOW_REMOTE':'1', 'ANTHROPIC_API_KEY':'test'})
        system = mate.system('大肥鱼', '群聊测试', [])
        requests = {False: [], True: []}
        while self.n < 200:
            seen = self.n
            for _ in range(min(200-self.n, rng.randint(1, 3))):
                self.add(body=f'第{self.n+1}句，' + '今天在公园里散步，看见几只小鸟。'*rng.randint(1, 3))
            before = self.build(False, seen_seq=seen)
            after = self.build(seen_seq=seen, trigger=str(self.n))
            self.assertTrue({x.mid for x in before.lines} <= {x.mid for x in after.lines})
            for live, view in ((False, before), (True, after)):
                requests[live].append(client._request(system, self.prompt(view), [])[0])
        for live, calls in requests.items():
            ratios = [len(os.path.commonprefix((a,b)))/len(b) for a,b in zip(calls, calls[1:])]
            median = statistics.median(ratios)
            print('改后' if live else '改前', len(calls), '次请求，公共前缀占比中位数', round(median, 4))
            if live:
                self.assertGreaterEqual(median, .8)

    def test_render_and_append(self):
        self.add(8, '旧[原图1]'+'长'*200, at=NOW-900)
        self.add(22)
        first = self.build(seen_seq=29)
        self.assertEqual(len(first.settled), 2)
        self.assertTrue(first.settled[1].startswith('（隔了15分钟）'))
        self.assertIn('[图]', first.settled[0])
        self.assertEqual(len(first.lines[0].text), 160)
        self.assertEqual(first.text, '\n'.join((*first.settled, first.recent)))
        self.assertIn(scene._NEW, first.recent)
        self.assertEqual(first.text, self.build(False, seen_seq=29).text)
        self.add(8)
        second = self.build(seen_seq=30)
        self.assertEqual(second.settled[:2], first.settled)
        payload = self.prompt(second)
        self.assertEqual(''.join(payload.parts), payload.text)
        self.assertEqual(payload.parts[:2], self.prompt(first).parts[:2])
        self.assertTrue(payload.text.startswith('【前面的聊天】\n'))
        self.assertIn('【这个群】\n群卡第38次\n\n【在场的人】\n甲\n\n【你自己】\n记录\n\n【群聊】\n'+second.recent, payload.text)
        self.assertNotIn('【前面的聊天】', self.prompt(self.build(False)).text)

    def test_live_sections_and_single_block_fallback(self):
        self.add(30, body='长句'*70)
        self.add(body='保留图片[原图1]')
        view = self.build(image_mids=['31'])
        inputs = dict(live=True, card='群名片', diary='写日记', people=['青芽：画船'],
                      speaker='青芽：慢慢说', temporary='刚办完', facts='找到啦', stickers=['赞'],
                      extra='附加内容', clock='周一', why='合成测试')
        images = ['data:image/gif;base64,R0lGODlh']
        _, full = mate_live._prompt('', view, images, 'UTC', trigger='31', **inputs)
        self.assertEqual(full.parts[1:-2], ('\n\n【前面的聊天】\n'+view.settled[0], '\n'+view.settled[1]))
        self.assertEqual(full.parts[-1], '\n\n【群聊】\n'+view.recent+
            '\n\n【说话的这位】\n青芽：慢慢说\n\n【你自己】\n刚办完\n\n【刚查到的】\n找到啦'
            '\n\n【表情】\n赞\n\n附加内容\n\n【现在】\n周一\n\n【这次】\n合成测试')
        system = 's'*62000
        fitted, short = mate_live._prompt(system, view, images, 'UTC', trigger='31', **inputs)
        self.assertIsNone(short.parts)
        self.assertFalse(fitted.settled)
        self.assertIn('保留图片[图A]', fitted.text)
        self.assertEqual(short.text, full.parts[0]+full.parts[-2]+full.parts[-1].replace(view.recent, fitted.text))
        self.assertLessEqual(len(system.encode())+len(model._with_note(short.text.encode(), images)), 65536)

    def test_catchup_part_limit_keeps_all_text(self):
        self.add(120)
        inputs = dict(live=True, as_payload=True, card='群卡', people=['青芽'], clock='周一', why='合成测试')
        first = mate.user(self.build(limit=120, chars=7500), **inputs)
        self.assertEqual(len(first.parts), 16)
        self.add(4)
        view = self.build(limit=120, chars=7500)
        self.assertEqual(len(view.settled), 14)
        payload = mate.user(view, **inputs)
        self.assertEqual(len(payload.parts), 17)
        self.assertEqual(''.join(payload.parts), payload.text)
        self.assertEqual(payload.text, '【这个群】\n群卡\n\n【前面的聊天】\n'+'\n'.join(view.settled)
                         +'\n\n【在场的人】\n青芽\n\n【群聊】\n'+view.recent+'\n\n【现在】\n周一\n\n【这次】\n合成测试')

    def test_rebuild_from_store(self):
        self.db.execute("INSERT INTO display_names VALUES ('201','301','旧名字')")
        self.add(body='待撤回')
        self.add(body='待清空')
        self.add(28, who=memory.handle(self.db, '201', '302'))
        self.db.execute("INSERT INTO line_links VALUES('201','30','2','[]')")
        self.assertIn('旧名字：待撤回', self.build().settled[0])
        memory.withdraw(self.db, '201', '1', NOW+31)
        self.assertNotIn('待撤回', self.prompt(self.build()).text)
        self.db.execute("UPDATE display_names SET name='新名字'")
        text = self.prompt(self.build()).text
        self.assertNotIn('旧名字', text)
        self.assertIn('新名字：待清空', text)
        self.db.commit()
        person.forget(self.db, '301', '101', '', NOW+32)
        self.assertNotIn('待清空', self.prompt(self.build()).text)

    def test_recent(self):
        self.add(9)
        self.add(body='附图[原图1]')
        self.add(body='转发'*600)
        self.add(33)
        self.db.execute("INSERT INTO line_links VALUES('201','13','9','[]')")
        for options, expected in ((dict(trigger='13'), '合成消息9。'), (dict(image_mids=['10']), '附图[图A]'),
                                  (dict(whole={'11'}), '转发'*600), (dict(seen_seq=14), '合成消息15。')):
            view = self.build(**options)
            self.assertIn(expected, view.recent)
            old = self.build(False, **options)
            self.assertEqual(view.images, old.images)
            for line in old.lines:
                self.assertEqual(view.by_n(line.n), line)
            raw = dict(say=['合成回答'], to=13, quote=True)
            self.assertEqual(mate.parse(raw, view), mate.parse(raw, old))
        view = self.build(image_mids=['10'])
        attached, images, _, _ = video.attach(view, ['photo'], None, 'scope', '10', 'UTC')
        self.assertEqual(images, ['photo'])
        self.assertIn('附图[图A]', attached.recent)
        self.assertEqual(attached.text, '\n'.join((*attached.settled, attached.recent)))

    def test_cut_and_idle(self):
        self.add(40)
        self.build()
        self.add(49)
        self.assertEqual(len(self.build().lines), 89)
        self.add()
        cut = self.build()
        self.assertEqual(cut.lines[0].seq, 41)
        self.assertEqual(len(cut.lines), 50)
        self.add()
        self.assertEqual(self.build().settled, cut.settled)
        self.assertEqual(len(self.build(now=NOW+3000).lines), 15)

    def test_active_across_window_then_quiet(self):
        self.add(20)
        self.build()
        for i in range(1, 6):
            self.add(at=NOW+i*700)
            view = self.build(now=NOW+i*700)
            self.assertEqual(view.lines[0].seq, 1)
        self.add(at=NOW+6000)
        view = self.build(now=NOW+6000, seen_seq=self.n-1)
        self.assertEqual(view.text, self.build(False, now=NOW+6000, seen_seq=self.n-1).text)

    def test_first_talk_after_quiet_hours_keeps_its_start(self):
        # Fifteen older lines hours apart, then the group wakes up.
        for i in range(15):
            self.add(at=NOW-(15-i)*4000)
        self.add(at=NOW)
        view = self.build(now=NOW, seen_seq=self.n-1)
        first = view.lines[0].seq
        for i in range(1, 30):
            seen = self.n
            self.add(at=NOW+i*40)
            following = self.build(now=NOW+i*40, seen_seq=seen)
            self.assertEqual(following.lines[0].seq, first)
        # A new pause lets the start move again, once.
        seen = self.n
        self.add(at=NOW+20000)
        moved = self.build(now=NOW+20000, seen_seq=seen).lines[0].seq
        self.assertGreater(moved, first)
        seen = self.n
        self.add(at=NOW+20040)
        self.assertEqual(self.build(now=NOW+20040, seen_seq=seen).lines[0].seq, moved)

    def test_character_cut_does_not_slide_back(self):
        self.add(40, '长'*160)
        self.build()
        self.add(9, '长'*160)
        view = self.build()
        self.assertEqual(view.lines[0].seq, 25)
        self.assertTrue(4200 <= len(view.text) < 5600)
        self.add(body='长'*160)
        self.assertEqual(self.build().settled, view.settled)

    def test_cut_allows_for_the_last_three_shrinking(self):
        self.add(40, '长'*160)
        self.build()
        self.add(3, '长'*160)
        self.add(3, '长'*600)
        self.build(seen_seq=43)
        self.add(3, '短')
        old, new = self.build(False, seen_seq=46), self.build(seen_seq=46)
        self.assertTrue({x.seq for x in old.lines} <= {x.seq for x in new.lines})

    def test_trigger_outside_the_window_and_its_quote(self):
        self.add(body='一条很早的引用', at=NOW-90000)
        self.add(body='等了很久的问题', at=NOW-80000)
        self.db.execute("INSERT INTO line_links VALUES('201','2','1','[]')")
        self.add(45)
        first = self.build()
        view = self.build(trigger='2')
        self.assertIn('一条很早的引用', view.recent)
        self.assertIn('等了很久的问题', view.recent)
        self.assertEqual(view.by_n(2).reply, 1)
        self.assertEqual(self.build().settled, first.settled)
        self.assertEqual(self.windows, {'201': 3})

    def test_day_and_gap_belong_to_following_block(self):
        self.add(8, at=NOW-1200)
        self.add(20, at=NOW)
        view = self.build(zone='America/Chicago')
        self.assertEqual(view.text, self.build(False, zone='America/Chicago').text)
        self.assertTrue(view.settled[1].startswith('（6月1日）\n（隔了20分钟）'))

    def test_video_in_previous_block_moves_to_recent(self):
        self.add(8)
        self.add(body='视频测试[视频]')
        self.add(24)
        view = self.build()
        store = SimpleNamespace(trim=lambda: None, get=lambda scope, mid: SimpleNamespace(
            films=({1: ['frame']},), positions=()) if mid=='9' else None)
        attached, pictures, _, _ = video.attach(view, [], store, 'group', '33', 'Asia/Shanghai')
        self.assertEqual(pictures, ['frame'])
        self.assertIn('视频测试[视频：图A]', attached.recent)
        self.assertEqual(attached.settled, view.settled[:1])
        self.assertEqual(attached.text, '\n'.join((*attached.settled, attached.recent)))

    def test_burst_and_stable_active_window(self):
        self.add(40)
        first = self.build()
        self.add(49)
        self.build()
        self.add(30, '突发'*100)
        view = self.build(seen_seq=89)
        self.assertEqual((view.lines[0].seq-first.lines[0].seq)%8, 0)
        self.assertEqual(sum(x.new for x in view.lines), 30)
        self.assertEqual(view.recent.count('突发'*60), 30)
        self.assertIn(scene._NEW, view.recent)

    def test_large_unread_batch_survives_until_seen(self):
        self.add(31)
        self.build()
        self.add(150)
        batch = self.build(seen_seq=31)
        self.assertEqual(sum(line.new for line in batch.lines), 150)
        self.assertIn('合成消息32。', batch.recent)
        self.assertIn('合成消息181。', batch.recent)
        following = self.build()
        self.assertTrue(45 <= len(following.lines) < 53)
        self.assertEqual((following.lines[0].seq-1)%8, 0)

    def test_history(self):
        self.add(8)
        self.add(16, kind='history')
        self.add(13)
        view = self.build(seen_seq=8, window=7200, limit=120, chars=7500)
        self.assertEqual(view.text, self.build(False, seen_seq=8).text)
        self.assertIn(scene._AWAY, view.settled[1])
        self.assertIn(scene._BACK+'\n'+scene._NEW, view.recent)


class LiveTurn(unittest.TestCase):
    def worker(self):
        from test_mate_live import Worker
        w = Worker()
        w.setUp()
        self.addCleanup(w.doCleanups)
        with w.db:
            directory.init(w.db)
            w.db.execute("INSERT INTO room_cards(room,vibe) VALUES('10','合成茶会')")
            cards._write_diary(w.db, '10', dict(did=['搭纸桥']), [dict(ts=w.now)], w.now)
            for uid, name, hobby in [('102','青芽','画船'), ('103','橙果','拼图')]:
                memory.handle(w.db, '10', uid)
                w.db.execute("INSERT INTO display_names VALUES('10',?,?)", (uid, name))
                cards.edit(w.db, '10', uid, dict(into=[hobby], note=name+'慢慢说'))
        return w

    def ask(self, w, uid):
        w.now += 60
        w.script.append(dict(say=[]))
        w.add(uid=uid)
        w.drain()
        return w.calls[-1][1]

    def test_alternating_speakers_keep_prefix_through_people(self):
        w = self.worker()
        for i in range(20):
            w.add(f'合成场景第{i}句', uid='102')
        self.ask(w, '103')
        a = self.ask(w, '102')
        b = self.ask(w, '103')
        self.assertEqual(a.text.split('【群聊】')[0].encode(), b.text.split('【群聊】')[0].encode())
        self.assertEqual(a.parts, b.parts[:-1])
        client = anthropic.ClaudeModel(w.db, env={'LUO_ALLOW_REMOTE':'1', 'ANTHROPIC_API_KEY':'test'})
        requests = [client._request(*args)[0] for args in w.calls[-2:]]
        self.assertEqual(requests[0].split('【群聊】'.encode())[0], requests[1].split('【群聊】'.encode())[0])
        self.assertEqual(a.parts[0].split('【群聊】')[0],
                         '【这个群】\n合成茶会\n\n【你自己】\n今天：做了：搭纸桥\n\n【在场的人】\n青芽：爱好：画船\n橙果：爱好：拼图\n\n')
        self.assertTrue(a.parts[1].startswith('\n\n【群聊】\n（接着上面，这些是新的）\n'))
        for payload, name, other in [(a,'青芽','橙果'), (b,'橙果','青芽')]:
            self.assertEqual(payload.text, ''.join(payload.parts))
            self.assertIn('【说话的这位】\n'+name+'：', payload.parts[-1])
            self.assertIn(name+'慢慢说', payload.parts[-1])
            self.assertNotIn(other+'慢慢说', payload.parts[-1])
            self.assertEqual(payload.text.count(other+'慢慢说'), 1)
            self.assertNotIn('爱好：', payload.parts[-1])

    def test_new_speaker_then_rename_hide_withdraw_and_clear(self):
        w = self.worker()
        first = self.ask(w, '102')
        second = self.ask(w, '103')
        self.assertEqual(first.parts, (first.text,))
        self.assertEqual(first.parts[0], second.parts[0])
        self.assertEqual(second.parts[1].split('【在场的人】\n')[1].split('\n\n')[0], '橙果：爱好：拼图')
        self.assertEqual(second.text.count('青芽：爱好：画船'), 1)
        with w.db:
            w.db.execute("UPDATE display_names SET name='春苗' WHERE uid='102'")
        renamed = self.ask(w, '103')
        self.assertNotIn('青芽', renamed.text)
        self.assertIn('春苗：爱好：画船', renamed.parts[-1])
        with w.db:
            cards.hide(w.db, '20', '102')
        self.assertNotIn('画船', self.ask(w, '103').text)
        with w.db:
            cards.hide(w.db, '20', '102', False)
        self.assertIn('画船', self.ask(w, '103').parts[-1])
        with w.db:
            memory.withdraw(w.db, '10', '1', w.now)
        withdrawn = self.ask(w, '103')
        self.assertNotIn('春苗', withdrawn.text)
        self.assertNotIn('画船', withdrawn.text)
        self.assertIn('画船', self.ask(w, '102').text)
        with w.db:
            person.forget(w.db, '102', '999', '101', int(w.now))
        cleared = self.ask(w, '103')
        self.assertNotIn('春苗', cleared.text)
        self.assertNotIn('画船', cleared.text)

    def test_owner_relationship_and_name_hints_only_in_tail(self):
        w = self.worker()
        def engine(room, db):
            e = w.engine(room, db)
            e.cfg = replace(e.cfg, relationship='一起搭过纸桥')
            return e
        w.app.engine = engine
        with w.db:
            names.set_aliases(w.db, '10', '102', ['青叶'])
            cards.edit(w.db, '10', '101', dict(note='合成备注'))
        self.ask(w, '102')
        w.live.mate.last_tool['10'] = (w.now, '刚看完纸船')
        with patch.object(names, 'also', return_value=['合成别名']), patch.object(names, 'notes', return_value=['合成更正']):
            a = self.ask(w, '101')
        b = self.ask(w, '102')
        self.assertEqual(a.parts, b.parts[:-1])
        self.assertIn(owner.verified(), a.parts[-1])
        self.assertIn('【说话的这位】\n群友3：一起搭过纸桥；'+owner.name+'的备注（别说出来）：合成备注', a.parts[-1])
        for word in (names.CHOOSING, '合成别名', '合成更正', '刚看完纸船', '一起搭过纸桥', '合成备注'):
            self.assertIn(word, a.parts[-1])
            self.assertEqual(a.parts[-1].count(word), 1)
        self.assertNotIn('一起搭过纸桥', b.parts[-1])
        self.assertNotIn('合成备注', b.parts[-1])

    def test_eight_cards_by_number_and_retained_note_guard(self):
        w = self.worker()
        with w.db:
            for i in range(3, 11):
                cards.edit(w.db, '10', str(101+i), dict(into=[f'手工{i}号']))
            cards.edit(w.db, '20', '104', dict(note='月光下的纸风车'))
        for i in range(1, 11):
            payload = self.ask(w, str(101+i))
        self.assertEqual(w.live.mate.people_codes['10'], tuple(f'p{i}' for i in range(3,11)))
        self.assertEqual([part.split('【在场的人】\n')[1].split('\n\n')[0] for part in payload.parts[2:]],
                         [f'群友{i}：爱好：手工{i}号' for i in range(3,11)])
        self.assertNotIn('【说话的这位】', payload.parts[-1])
        self.assertNotIn('月光下的纸风车', payload.parts[-1])
        self.assertIn('月光下的纸风车', payload.parts[2])
        self.assertEqual(payload.text.count('月光下的纸风车'), 1)
        w.script.append(dict(say=['月光下的纸风车']))
        corrected = self.ask(w, '111')
        self.assertIn(mate_live._ERRORS['note'], corrected.parts[-1])
        self.assertFalse(w.sent)
        with w.db:
            cards.edit(w.db, '10', '104', dict(into=['搭积木']))
        self.assertIn('群友3：爱好：搭积木', self.ask(w, '111').parts[-1])

    def test_note_only_speaker_still_uses_one_of_the_five_places(self):
        w = self.worker()
        with w.db:
            for i in range(5):
                uid = str(110+i)
                code = memory.handle(w.db, '10', uid)
                cards.edit(w.db, '10', uid, dict(into=[f'合成手工{i}号']))
                w.db.execute("INSERT INTO lines VALUES(NULL,'10',?,?,'合成旧消息',?,'x','human','listen')",
                             ('old'+uid, code, w.now+i))
            cards.edit(w.db, '10', '120', dict(note='先听他说完'))
        payload = self.ask(w, '120')
        self.assertIn('先听他说完', payload.parts[-1])
        self.assertEqual(payload.parts[-1].count('爱好：'), 4)
        self.assertNotIn('合成手工0号', payload.text)

    def test_real_worker_sends_parts_on_next_turn(self):
        from test_mate_live import Worker
        worker = Worker()
        worker.setUp()
        self.addCleanup(worker.doCleanups)
        worker.add()
        for i in range(23):
            worker.add(f'合成补充第{i}句')
        worker.script.append(dict(say=[]))
        worker.drain()
        worker.now += 60
        worker.add()
        worker.script.append(dict(say=[]))
        worker.drain()
        first, second = (call[1] for call in worker.calls)
        self.assertEqual(first.parts, (first.text,))
        self.assertTrue(first.parts[0].startswith('【在场的人】\n群友1：'+owner.verified()+'\n\n【群聊】\n'))
        self.assertEqual(first.text, ''.join(first.parts))
        self.assertEqual(second.parts[:-1], first.parts)
        self.assertEqual(second.text, ''.join(second.parts))
        self.assertIn('合成补充第22句', second.parts[0])
        self.assertNotIn('合成补充第22句', second.parts[-1])


class Transport(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(':memory:')
        self.addCleanup(self.db.close)
        self.parts = ('前段一', '前段二', '末段')
        self.payload = model.TextPayload(''.join(self.parts), parts=self.parts, task='群聊')
        self.plain = model.TextPayload(self.payload.text, task='群聊')
        self.photo = 'data:image/gif;base64,R0lGODlh'
        self.env = dict(LUO_ALLOW_REMOTE='1', LUO_MODEL='m', LUO_BASE_URL='https://api.openai.com/v1')

    def test_claude_and_gateway(self):
        claude = anthropic.ClaudeModel(self.db, env=dict(self.env, ANTHROPIC_API_KEY='k', LUO_INLINE_IMAGES='1'))
        data, reserve = claude._request('固定', self.payload, [self.photo])
        self.assertEqual(reserve, claude._request('固定', self.plain, [self.photo])[1])
        req = json.loads(data)
        self.assertEqual(req['system'], [dict(type='text', text='固定', cache_control=dict(type='ephemeral', ttl='1h'))])
        self.assertEqual(req['messages'], [dict(role='user', content=[
            dict(type='text', text='前段一'),
            dict(type='text', text='前段二', cache_control=dict(type='ephemeral', ttl='1h')),
            dict(type='text', text='末段', cache_control=dict(type='ephemeral', ttl='1h')), dict(type='image', source=dict(type='base64', media_type='image/gif', data='R0lGODlh'))])])
        gateway = model.Model(self.db, env=dict(self.env, LUO_BASE_URL='http://127.0.0.1:18766/v1'))
        parts = json.loads(gateway._request('固定', self.payload, [self.photo])[1])['messages'][1]['content']
        self.assertEqual([p['text'] for p in parts[:-1]], list(self.parts))
        self.assertEqual(parts[-1]['image_url']['url'], self.photo)
        with self.assertRaisesRegex(model.ModelError, 'bad_input'):
            model.TextPayload('缺一段', parts=self.parts)
        with self.assertRaisesRegex(model.ModelError, 'input_too_large'):
            claude._request('固定'*12000, self.payload, [])

    def test_direct_routes(self):
        for style in ('responses', 'messages', 'chat'):
            for custom in (False, True):
                route = dict(model='m', style=style)
                if custom:
                    route['id'] = 'sample'
                paid = api_profiles.PaidModel(SimpleNamespace(meter=self.db), self.env, selection=(route, 'key'))
                def body(payload, images):
                    _, raw, _ = paid._request('固定', payload, images)
                    return api_profiles._paid_request(json.loads(raw), route)
                for images in ([], [self.photo]):
                    req = body(self.payload, images)
                    if custom:
                        self.assertEqual(model._encode(req), model._encode(body(self.plain, images)))
                    elif style == 'chat':
                        self.assertEqual(req['messages'][1:], [dict(role='user', content=p) for p in self.parts]
                                         + ([dict(role='user', content=[dict(type='image_url', image_url=dict(url=self.photo))])] if images else []))
                        self.assertEqual(req['prompt_cache_key'], model._cache_key('m','固定'))
                    elif style == 'responses':
                        self.assertEqual([m['role'] for m in req['input']], ['developer','user','user','user']+['user']*len(images))
                        self.assertEqual([m['content'][-1]['text'] for m in req['input'][1:3]], list(self.parts[:2]))
                        self.assertEqual(req['input'][3]['content'][0]['text'], '末段')
                        self.assertEqual(len(req['input'][3]['content']), 1)
                        self.assertEqual(req['input'][4:], [dict(role='user', content=[dict(type='input_image', image_url=i)]) for i in images])
                    else:
                        self.assertEqual(req['system'][0]['cache_control']['ttl'], '1h')
                        self.assertEqual(req['messages'][0]['content'][2]['cache_control'], dict(type='ephemeral', ttl='1h'))
                        self.assertEqual(str(req).count('cache_control'), 3)
                        content = req['messages'][0]['content']
                        self.assertEqual(content[1:4], [
                            dict(type='text', text='前段一'),
                            dict(type='text', text='前段二', cache_control=dict(type='ephemeral', ttl='1h')),
                            dict(type='text', text='末段', cache_control=dict(type='ephemeral', ttl='1h'))])
                        self.assertEqual([part['type'] for part in content[4:]], ['image'] * len(images))

    def test_receipts_from_two_threads_stay_apart(self):
        db = sqlite3.connect(':memory:', check_same_thread=False, isolation_level=None)
        model.init_ops(db)

        def write(first):
            for n in range(first, first+500):
                model.record_op(db, n, 'a', 'b', 'ok', n, 1, n+1, n)
        threads = [threading.Thread(target=write, args=(n,)) for n in (1, 501)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(db.execute('SELECT count(*),count(cached),sum(prompt!=cached) FROM ops '
                                    'LEFT JOIN ops_cached ON op=ops.rowid').fetchone(), (1000, 1000, 0))

    def test_an_explicit_single_block_wins_over_the_address(self):
        m = model.Model(self.db, env=dict(LUO_MODEL='m', LUO_BASE_URL='http://127.0.0.1:18766/v1'))
        parted, plain = (model.TextPayload('ab', parts=p) for p in (('a', 'b'), None))
        self.assertEqual(m._request('s', parted, [], split=False)[1], m._request('s', plain, [])[1])
        self.assertNotEqual(m._request('s', parted, [])[1], m._request('s', plain, [])[1])

    def test_ops_receipts_beside_the_old_ledger(self):
        self.db.execute("CREATE TABLE ops(ts,lane,task,outcome,prompt,completion,charged)")
        self.db.execute("INSERT INTO ops VALUES(1,'local','群聊','ok',5,1,6)")
        for _ in range(2):
            model.init_ops(self.db)
        pool = studio.Pool(SimpleNamespace(meter=self.db, settings=dict(daily=10, tokens=100000),
                           session=dict(lane='local', model='m', base='http://127.0.0.1:18766/v1')))
        reply = dict(choices=[dict(message=dict(content='{}'))])
        usage = dict(prompt_tokens=200, completion_tokens=10)
        samples = [dict(reply, usage=dict(usage, prompt_tokens_details=dict(cached_tokens=112))),
                   dict(reply, usage=usage), model.ModelError('http_429')]
        with patch.object(model, '_post', side_effect=samples):
            for _ in range(2):
                pool._invoke(pool.client, '固定', self.payload, [])
            with self.assertRaises(model.ModelError):
                pool._invoke(pool.client, '固定', self.payload, [])
        self.assertEqual(self.db.execute('''SELECT charged,ifnull(cached,0) FROM ops
                         LEFT JOIN ops_cached ON op=ops.rowid ORDER BY ops.rowid''').fetchall(),
                         [(6,0), (210,112), (210,0), (0,0)])
        # A version from before this one, after a rollback, fills in exactly seven columns.
        self.db.execute("INSERT INTO ops VALUES(2,'local','群聊','ok',5,1,6)")


if __name__ == '__main__':
    unittest.main()
