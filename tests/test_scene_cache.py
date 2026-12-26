"""Synthetic group turns, including the bytes of the actual Claude request."""
import json
import os
import random
import sqlite3
import statistics
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from luo import anthropic, api_profiles, directory, mate, memory, model, person, scene, studio, video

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
        view = self.build(now=NOW+6000)
        self.assertEqual(view.text, self.build(False, now=NOW+6000).text)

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
        self.assertIsNone(first.parts)
        self.assertTrue(second.parts[0].startswith('【前面的聊天】'))
        self.assertEqual(second.text, ''.join(second.parts))
        self.assertIn('合成补充第22句', second.parts[-1])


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
            dict(type='text', text='前段一'), dict(type='text', text='前段二', cache_control=dict(type='ephemeral')),
            dict(type='text', text='末段'), dict(type='image', source=dict(type='base64', media_type='image/gif', data='R0lGODlh'))])])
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
                    if custom or style == 'chat':
                        self.assertEqual(model._encode(req), model._encode(body(self.plain, images)))
                    elif style == 'responses':
                        self.assertEqual([m['role'] for m in req['input']], ['developer','user','user','user'])
                        self.assertEqual([m['content'][-1]['text'] for m in req['input'][1:3]], list(self.parts[:2]))
                        self.assertEqual(req['input'][-1]['content'][0]['text'], '末段')
                        self.assertEqual(len(req['input'][-1]['content']), 1+len(images))
                    else:
                        self.assertEqual(req['system'][0]['cache_control']['ttl'], '1h')
                        self.assertEqual(req['messages'][0]['content'][2]['cache_control'], dict(type='ephemeral'))
                        self.assertEqual(str(req).count('cache_control'), 2)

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
