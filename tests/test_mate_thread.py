"""Synthetic group conversations and offline provider requests."""
import hashlib
import json
import sqlite3
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from luo import anthropic, api_profiles, cards, directory, mate, memory, model, person, scene


class LiveThread(unittest.TestCase):
    def setUp(self):
        from test_mate_live import Worker
        self.w = w = Worker()
        w.setUp()
        self.addCleanup(w.doCleanups)
        with w.db:
            directory.init(w.db)
            memory.handle(w.db, '10', '102')
            w.db.execute("INSERT INTO display_names VALUES('10','102','青芽')")
            cards.edit(w.db, '10', '102', dict(into=['划木船']))

    def ask(self, text='小木船', uid='102', room='10', answer=None):
        w = self.w
        w.now += 60
        w.add('大肥鱼，'+text, uid=uid, room=room)
        w.script.append(answer or dict(say=[]))
        w.drain()
        return w.calls[-1][1]

    def test_three_turns(self):
        a, b, c = [self.ask(word) for word in ('小木船', '新船桨', '蓝风帆')]
        self.assertEqual(a.parts, (a.text,))
        self.assertEqual(b.parts[:-1], a.parts)
        self.assertEqual(c.parts[:-1], b.parts)
        self.assertTrue(c.parts[-1].startswith('\n\n【群聊】\n（接着上面，这些是新的）\n'))
        self.assertIn('蓝风帆', c.parts[-1])
        self.assertNotIn('新船桨', c.parts[-1])
        self.assertNotIn('划木船', c.parts[-1])

    def test_provider_prefixes(self):
        db = self.w.db
        env = dict(LUO_ALLOW_REMOTE='1', LUO_MODEL='m', LUO_BASE_URL='https://api.openai.com/v1')
        claude = anthropic.ClaudeModel(db, env=dict(env, ANTHROPIC_API_KEY='synthetic'))
        def request(payload, style, custom=False):
            route = dict(style=style, model='m')
            if custom:
                route['id'] = 'synthetic'
            client = api_profiles.PaidModel(SimpleNamespace(meter=db), env, selection=(route,'synthetic'))
            return api_profiles._paid_request(json.loads(client._request('说明',payload,[])[1]),route)
        calls = [self.ask(word) for word in ('小木船', '新船桨', '蓝风帆')]
        for i, payload in enumerate(calls, 1):
            with self.subTest(i=i, provider='responses'):
                body = request(payload, 'responses')
                self.assertEqual(body['prompt_cache_key'], 'luo-'+hashlib.sha256('m说明'.encode()).hexdigest()[:32])
                self.assertEqual([m['role'] for m in body['input']], ['developer']+['user']*i)
                if i > 1:
                    self.assertEqual(body['input'][:-1], request(calls[i-2],'responses')['input'])
            with self.subTest(i=i, provider='claude'):
                blocks = json.loads(claude._request('说明',payload,[])[0])['messages'][0]['content']
                self.assertEqual([b['text'] for b in blocks], list(calls[-1].parts[:i]))
                self.assertEqual([j for j,b in enumerate(blocks) if 'cache_control' in b], list(range(max(0,i-2),i)))
            with self.subTest(i=i, provider='custom'):
                body = request(payload, 'chat', True)
                self.assertNotIn('prompt_cache_key', body)
                self.assertEqual(len(body['messages']), 2)
                self.assertEqual(body['messages'][1]['content'], payload.text)
                self.assertTrue(calls[-1].text.startswith(payload.text))

    def test_withdrawn(self):
        self.ask('金色桅杆')
        with self.w.db:
            memory.withdraw(self.w.db,'10','1',self.w.now)
        # What was sent stays, so a withdrawal does not cost the cache. It is noted once.
        first = self.w.calls[-1][1]
        second = self.ask('小灯塔')
        self.assertEqual(second.parts[:-1], first.parts)
        self.assertIn('（#1 撤回了，别把内容说出来）', second.parts[-1])
        self.assertNotIn('金色桅杆', second.parts[-1])
        third = self.ask('白浪花')
        self.assertEqual(third.parts[:-1], second.parts)
        self.assertNotIn('撤回了', third.parts[-1])

    def test_withdrawn_then_cleared(self):
        self.ask('金色桅杆')
        with self.w.db:
            memory.withdraw(self.w.db,'10','1',self.w.now)
        self.assertEqual(len(self.ask('小灯塔').parts), 2)
        person.forget(self.w.db,'102','999','101',int(self.w.now))
        self.fresh_without('金色桅杆', '小灯塔')

    def test_cleared(self):
        self.ask('金色桅杆')
        person.forget(self.w.db,'102','999','101',int(self.w.now))
        self.fresh_without('金色桅杆', '划木船')

    def test_renamed(self):
        self.ask()
        with self.w.db:
            self.w.db.execute("UPDATE display_names SET name='白帆' WHERE uid='102'")
        self.assertIn('白帆', self.fresh_without('青芽'))

    def test_hidden_even_after_leaving_roster(self):
        self.ask()
        for n in range(9):
            uid = str(110+n)
            with self.w.db:
                cards.edit(self.w.db,'10',uid,dict(into=[f'手工{n}']))
            self.ask(uid=uid)
        self.assertNotIn('p1', self.w.live.mate.people_codes['10'])
        with self.w.db:
            cards.hide(self.w.db,'20','102')
        self.fresh_without('划木船')

    def fresh_without(self, *words):
        payload = self.ask('晚风', uid='103')
        self.assertEqual(payload.parts, (payload.text,))
        for word in words:
            self.assertNotIn(word, payload.text)
        return payload.text

    def test_retry_follows_what_was_sent(self):
        first = self.ask()
        self.w.script.append(dict(say=42))
        fixed = self.ask('海港')
        self.assertEqual(len(self.w.calls), 3)
        self.assertEqual(self.w.calls[1][1].parts[:-1], first.parts)
        self.assertEqual(fixed.parts[:-1], self.w.calls[1][1].parts)
        self.assertEqual(fixed.text.count('海港'), 1)
        self.assertIn('请用约定的格式回答', fixed.parts[-1])
        self.assertEqual(self.ask('船票').parts[:-1], fixed.parts)

    def test_withdrawal_between_attempts(self):
        self.ask('云朵岛')
        def change():
            with self.w.db:
                memory.withdraw(self.w.db,'10','1',self.w.now)
            return dict(say=42)
        self.w.script.append(change)
        first = self.w.calls[-1][1]
        again = self.ask('小灯塔')
        self.assertEqual(len(self.w.calls), 3)
        self.assertEqual(again.parts[:-2], first.parts)
        self.assertEqual(again.text.count('小灯塔'), 1)
        self.assertIn('撤回了', again.parts[-1])

    def test_cancelled(self):
        first = self.ask()
        def cancel():
            self.w.live.mate.cancel('10')
            return dict(say=[])
        sent = self.ask('潮汐', answer=cancel)
        # The provider has read it already, so the next one continues from there.
        self.assertEqual(sent.parts[:-1], first.parts)
        self.assertEqual(self.w.live.mate.threads['10'].parts, sent.parts)

    def test_unsent(self):
        first = self.ask()
        w = self.w
        def refuse():
            raise model.ModelError('bad_response', unsent=True)
        w.now += 60
        w.script.append(refuse)
        w.add(uid='102')
        w.step()
        w.now += 10
        w.step()
        self.assertEqual(len(w.calls), 2)
        self.assertEqual(w.live.mate.threads['10'].parts, first.parts)

    def test_shared_note_outlives_card(self):
        with self.w.db:
            cards.edit(self.w.db,'20','102',dict(note='月色下的纸风筝'))
        first = self.ask()
        self.assertIn('月色下的纸风筝', first.text)
        with self.w.db:
            cards.edit(self.w.db,'20','102',dict(note='改为新备注'))
        self.w.script.append(dict(say=['月色下的纸风筝']))
        fixed = self.ask(uid='103')
        self.assertIn('说了不该说的', fixed.parts[-1])
        self.assertFalse(self.w.sent)
        self.w.now += 3301
        self.ask(uid='103')
        self.assertNotIn('月色下的纸风筝', self.w.live.mate.threads['10'].notes)

    def test_lookup_without_new_lines(self):
        w = self.w
        w.tools(lambda *a, **kw: w.found(text='纸船明早到港'))
        w.script.append(dict(need='班次',to=1))
        result = self.ask('帮我查班次', answer=dict(say=['明早到']))
        self.assertEqual(len(w.calls),2)
        self.assertEqual(result.parts[:-1],w.calls[0][1].parts)
        self.assertNotIn('【群聊】',result.parts[-1])
        self.assertIn('【刚查到的】\n纸船明早到港',result.parts[-1])
        self.assertEqual(w.texts(),['明早到'])

    def test_rooms(self):
        first = self.ask('松果茶')
        second = self.ask('薄荷茶',room='20')
        self.assertNotIn('松果茶', second.text)
        third = self.ask('果园')
        self.assertEqual(third.parts[:-1], first.parts)
        self.assertNotIn('薄荷茶', third.text)


class ThreadTests(unittest.TestCase):
    def setUp(self):
        from luo.mate_thread import Thread
        self.base = Thread()
        self.db = sqlite3.connect(':memory:')
        self.addCleanup(self.db.close)
        memory.init(self.db, '999')
        self.code = memory.handle(self.db, '10', '123')
        self.windows = {}
        self.now = 1780290000
        self.add('起航')

    def add(self, body, offset=0, kind='listen', seq=None):
        mid = str(self.db.execute('SELECT count(*) FROM lines').fetchone()[0]+1)
        self.db.execute('INSERT INTO lines VALUES(?,?,?,?,?,?,?,?,?)',
                        (seq,'10',mid,self.code,body,self.now+offset,'x','human',kind))
        return mid

    def send(self, base=None, *, system='固定', trigger='', whole=(), pictures=(), **options):
        self.view = scene.build(self.db, '10', self.now, bot='999', windows=self.windows,
                                seen_seq=10000, trigger=trigger, whole=whole, image_mids=pictures,
                                timeline=getattr(self, 'timeline', None))
        args = dict(people={}, clock='下午', why='问候')
        args.update(options)
        return (base or self.base).prepare(self.db,self.view,system,self.now,start=self.windows['10'],
                                          trigger=trigger,whole=whole,**args)

    def check_reset(self, old, **kwargs):
        fresh = self.send(old, **kwargs)
        self.assertEqual(fresh.parts, self.send(**kwargs).parts)
        self.assertEqual(len(fresh.parts), 1)
        self.assertNotIn('上轮标记', fresh.payload.text)
        return fresh.payload.text

    def test_many_withdrawals(self):
        # Including the first line of the window, one she answered, and her own.
        self.add('雨停了')
        self.add('晚霞')
        self.db.execute("INSERT INTO lines VALUES(NULL,'10','8001','self','好看',?,'x','bot','sent')", (self.now,))
        answer = self.add('我也觉得')
        self.db.execute('INSERT INTO line_links(room,mid,reply_to,at) VALUES(?,?,?,?)', ('10', answer, '3', '[]'))
        a = self.send(extra='上轮标记')
        self.assertTrue(self.view.lines[-1].reply)
        gone = {'1','3','8001'}
        self.timeline = SimpleNamespace(withdrawn=lambda room,uid,mid: mid in gone)
        b = self.send(a, withdrawn=gone.__contains__)
        self.assertEqual([x.text for x in self.view.lines], ['雨停了','我也觉得'])
        self.assertEqual(b.parts[:-1], a.parts)
        self.assertRegex(b.parts[-1], r'（#\d+、#\d+、#\d+ 撤回了')
        self.add('月亮出来了')
        c = self.send(b, withdrawn=gone.__contains__)
        self.assertEqual(c.parts[:-1], b.parts)
        self.assertIn('月亮出来了', c.parts[-1])
        self.assertNotIn('撤回了', c.parts[-1])

    def test_numbers(self):
        a = self.send(extra='上轮标记')
        self.add('另一次',seq=1001)
        self.assertIn('#0 ', self.check_reset(a))

    def test_at(self):
        self.db.execute("""INSERT INTO line_links VALUES('10','1','','["999"]')""")
        a = self.send(extra='上轮标记')
        self.db.execute("""UPDATE line_links SET at='["all"]'""")
        self.assertNotIn('@你', self.check_reset(a))

    def test_quote(self):
        self.add('回应')
        self.db.execute("INSERT INTO line_links VALUES('10','2','1','[]')")
        a = self.send(extra='上轮标记')
        self.db.execute("UPDATE line_links SET reply_to=''")
        self.assertNotIn('回#1', self.check_reset(a))

    def test_edited_beyond_clip(self):
        self.add('长'*610+'旧结尾')
        a = self.send(extra='上轮标记')
        self.db.execute("UPDATE lines SET body=body||'改动' WHERE mid='2'")
        self.check_reset(a)

    def test_held_window_slides(self):
        a = self.send(extra='上轮标记')
        for _ in range(89):
            self.add('海风')
        b = self.send(a)
        self.assertEqual((b.parts[0], b.payload.text.count('起航')), (a.parts[0], 1))

    def test_character_window_slides(self):
        a = self.send(extra='上轮标记')
        for _ in range(50):
            self.add('风'*160)
        # What was sent stays where it is. The rows that slid out are not sent again.
        b = self.send(a)
        self.assertEqual((b.parts[0], b.payload.text.count('起航')), (a.parts[0], 1))

    def test_history_inserted_between_old_lines(self):
        self.now += 30
        self.add('靠岸')
        a = self.send(extra='上轮标记')
        self.add('补看的纸船',-10,'history')
        text = self.check_reset(a)
        self.assertLess(text.index('补看的纸船'), text.index('靠岸'))

    def test_idle(self):
        a = self.send(extra='上轮标记')
        self.now += 3300
        self.assertEqual(self.send(a).parts[:-1], a.parts)
        self.now += 1
        self.check_reset(a)

    def test_a_long_thread_starts_over(self):
        a = self.send(extra='上轮标记')
        for i in range(64):
            longest = len(a.parts)
            a = self.send(a)
            self.assertLessEqual(len(a.parts), model.MAX_TEXT_PARTS)
            if a.reason:
                break
        # It starts over because carrying on would cost more, well before the limit.
        self.assertEqual((a.reason, len(a.parts)), ('cost', 1))
        self.assertGreater(longest, 3)

    def test_characters(self):
        a = self.send(extra='上轮标记'+'字'*10800)
        self.assertLess(len(a.payload.text),11000)
        self.check_reset(a, facts='海'*200)

    def test_bytes_including_image_note(self):
        system = 's'*65000
        a = self.send(system=system, extra='上轮标记'+'字'*80)
        b = self.send(a,system=system)
        self.assertEqual(len(b.parts),2)
        with patch.object(model.preview_image,'explain',return_value='图'*80):
            self.check_reset(a,system=system, images=['synthetic'])

    def test_system(self):
        self.check_reset(self.send(extra='上轮标记'),system='新说明')

    def test_no_new_lines_and_updated_sections(self):
        a = self.send(card='群名片',diary='日记',people={self.code:'松果：爱画画'})
        self.assertEqual(a.parts,(mate.user(self.view, live=True,card='群名片',diary='日记',
                                            people=['松果：爱画画'],clock='下午',why='问候'),))
        b = self.send(a,card='群名片',diary='日记',people={self.code:'松果：爱画画'},
                      facts='纸船资料',speaker='松果',hints=['提示'],temporary='临时',extra='补充')
        self.assertEqual(b.parts[-1], '\n\n【说话的这位】\n松果\n\n提示\n\n【你自己】\n临时\n\n【刚查到的】\n纸船资料'
                         '\n\n补充\n\n只看这一次，上面的「现在」和「这次」都过去了。\n\n【现在】\n下午\n\n【这次】\n问候')
        c = self.send(b,card='新名片',diary='新日记',people={self.code:'松果：爱画画、划船'})
        self.assertTrue(c.parts[-1].startswith('\n\n【在场的人】\n松果：爱画画、划船\n\n【这个群】\n新名片\n\n【你自己】\n新日记'))

    def test_repeated_picture_only_explained_on_wire(self):
        mid = self.add('合成图片[原图1]')
        a = self.send()
        photo = 'data:image/gif;base64,R0lGODlh'
        client = anthropic.ClaudeModel(self.db,env=dict(LUO_ALLOW_REMOTE='1',ANTHROPIC_API_KEY='test',LUO_INLINE_IMAGES='1'))
        with patch.object(model.preview_image, 'explain', side_effect=lambda images:'动图说明' if images else ''):
            b = self.send(a,pictures=[mid], images=[photo])
            self.assertEqual(b.parts[:-1],a.parts)
            self.assertIn('合成图片[图A]',b.parts[-1])
            body = json.loads(client._request('固定',b.payload,[photo])[0])
            blocks = body['messages'][0]['content']
            self.assertEqual(blocks[-2]['text'],b.parts[-1]+'\n\n动图说明')
            self.assertEqual(blocks[-1]['type'],'image')
            c = self.send(b)
            self.assertEqual(c.parts[:-1],b.parts)
            self.assertNotIn('合成图片',c.parts[-1])
            raw = client._request('固定',c.payload,[])[0].decode()
            self.assertNotIn('动图说明',raw)
            self.assertNotIn('base64',raw)

    def test_old_trigger_and_forward(self):
        mid = self.add('长'*300+'尾声')
        forward = self.add('转发'*500+'结束')
        for _ in range(30):
            self.add('水面')
        a = self.send()
        self.assertNotIn('尾声',a.payload.text)
        b = self.send(a,trigger=mid,whole={forward})
        self.assertEqual(b.parts[:-1],a.parts)
        self.assertEqual(b.rows[-1],((mid,2),(forward,3)))
        self.assertIn('长'*300+'尾声',b.parts[-1])
        self.assertIn('转发'*500+'结束',b.parts[-1])
        self.assertNotIn('尾声',self.send(b,trigger=mid).parts[-1])

    def test_old_trigger_outside_window(self):
        mid = self.add('古早的问题',-90000)
        for _ in range(45):
            self.add('新话题')
        a = self.send()
        self.assertNotIn('古早的问题',a.payload.text)
        b = self.send(a,trigger=mid)
        self.assertEqual(b.parts[:-1],a.parts)
        self.assertIn('古早的问题',b.parts[-1])

    def test_day_and_gap(self):
        self.db.execute('UPDATE lines SET ts=?', (self.now-1200,))
        a = self.send()
        self.now += 600
        self.add('第二次')
        b = self.send(a)
        self.assertIn('（隔了30分钟）', b.parts[-1])

    def test_maximum_parts_and_images(self):
        parts = ['文']*32
        payload = model.TextPayload(''.join(parts),parts=parts)
        with self.assertRaises(model.ModelError):
            model.TextPayload('文'*33,parts=parts+['文'])
        client = model.Model(self.db,env=dict(LUO_MODEL='m',LUO_BASE_URL='http://127.0.0.1:18766/v1'))
        raw = client._request('固定',payload,['data:image/gif;base64,R0lGODlh']*4)[1]
        route = dict(style='responses',model='m')
        user = api_profiles._paid_request(json.loads(raw),route)['input']
        self.assertEqual((len(user),len(user[-1]['content'])),(34,4))
        for i in (0,-1):
            body = json.loads(raw)
            blocks = body['messages'][1]['content']
            blocks.insert(i,blocks[i])
            with self.assertRaises(model.ModelError):
                api_profiles._paid_request(body,route)

    def test_development_keys(self):
        for style in ('responses','chat'):
            for custom in (True, False):
                route = dict(model='m',style=style)
                if custom:
                    route['id'] = 'synthetic'
                req = dict(messages=[dict(role='system',content='固定'),dict(role='user',content='合成')],max_tokens=3)
                body = api_profiles._paid_request(req,route,multi=True)
                if custom:
                    self.assertNotIn('prompt_cache_key',body)
                else:
                    self.assertEqual(body['prompt_cache_key'],'luo-'+hashlib.sha256('m固定'.encode()).hexdigest()[:32])
