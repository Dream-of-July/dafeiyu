"""Only invented room rows and in-memory requests."""
import threading
import unittest
from types import SimpleNamespace

from luo import directory, mate_live, memory, scene, timeline
from test_cache_hits import photo


class Reuse(unittest.TestCase):
    def setUp(self):
        from test_mate_thread import ThreadTests
        self.fx = ThreadTests()
        self.fx.setUp()
        self.addCleanup(self.fx.doCleanups)
        self.send, self.add, self.db = self.fx.send, self.fx.add, self.fx.db

    def link(self, mid, reply='', at='[]'):
        self.db.execute("INSERT OR REPLACE INTO line_links VALUES('10',?,?,?)", (mid, reply, at))

    def continued(self, a, b):
        self.assertEqual(b.reason, '')
        self.assertEqual(b.parts[:-1], a.parts)

    def test_quote_leaves_and_returns(self):
        self.link(self.add('回港'), '1')
        a = self.send()
        self.fx.windows['10'] = 2
        b = self.send(a)
        self.assertIn('回「', self.fx.view.text)
        self.continued(a, b)
        c = self.send(b, trigger='1')
        self.assertIn('回#1', self.fx.view.text)
        self.continued(b, c)
        memory.withdraw(self.db, '10', '1', self.fx.now)
        d = self.send(c)
        self.continued(c, d)
        self.assertIn('#1 撤回了', d.parts[-1])
        self.assertNotIn('撤回了', self.send(d).parts[-1])

    def test_external_quote_loaded_then_edited(self):
        self.link(self.add('白帆'), '1')
        self.fx.windows['10'] = 2
        a = self.send()
        b = self.send(a, trigger='1')
        self.continued(a, b)
        self.assertIn('起航', b.parts[-1])
        self.assertIn('回#1', b.parts[-1])
        self.db.execute("UPDATE lines SET body='离港' WHERE mid='1'")
        self.assertEqual(self.send(a).reason, 'changed')
        self.assertEqual(self.send(a, trigger='1').reason, 'changed')

    def test_budget_omits_quoted_line(self):
        self.link(self.add('桅杆'), '1')
        for _ in range(14):
            self.add('海面')
        a = self.send()
        view = scene.fit(self.fx.view, len(self.fx.view.text.encode())-1, a.zone)
        self.assertNotIn('起航', view.text)
        b = a.prepare(self.db, view, a.system, self.fx.now, start=1, people={}, clock='下午', why='问候')
        self.continued(a, b)

    def test_route_and_link_metadata(self):
        a = self.send()
        self.link('1')
        b = self.send(a)
        self.continued(a, b)
        self.db.execute("UPDATE lines SET kind='direct'")
        c = self.send(b)
        self.continued(b, c)
        self.db.execute("UPDATE lines SET kind='history'")
        self.assertEqual(self.send(c).reason, 'changed')

    def test_at_format_and_order(self):
        self.link('1', at='["999","all"]')
        a = self.send()
        self.link('1', at='[ "999", "all", "999" ]')
        self.continued(a, self.send(a))
        self.link('1', at='["all","999"]')
        self.assertEqual(self.send(a).reason, 'changed')

    def test_legacy_link_materialized(self):
        self.add('船桨')
        key = lambda value: timeline.key(timeline.channel('10', None), value)
        self.fx.timeline = SimpleNamespace(lock=threading.Lock(), withdrawn=lambda *args: False,
            rows={key('2'): dict(parts=[dict(kind='reply', ref=key('1')), dict(kind='at', who=key('999'))])})
        a = self.send()
        self.link('2', '1', '["999"]')
        self.continued(a, self.send(a))

    def test_media_storage_and_late_sheet(self):
        mid = self.add('海鸟[图片未读取]（超时）[视频]')
        a = self.send()
        for marker in ('[原图1]', '[原图2 · 商城表情 海鸟]', '[图C]'):
            with self.subTest(marker=marker):
                self.db.execute("UPDATE lines SET body=? WHERE mid=?", ('海鸟'+marker+'[视频：图A图B]', mid))
                self.continued(a, self.send(a))
        self.db.execute("UPDATE lines SET body='海鸟[原图1][视频]' WHERE mid=?", (mid,))
        b = self.send(a, pictures=[mid], images=[photo(1)])
        self.continued(a, b)
        self.assertIn('海鸟[图A]', b.parts[-1])
        self.assertEqual(b.images, [photo(1)])
        self.db.execute("UPDATE lines SET body='白鸟[原图1][视频]' WHERE mid=?", (mid,))
        self.assertEqual(self.send(b).reason, 'changed')

    def test_retained_source_comparison(self):
        self.db.execute("UPDATE lines SET body='起航[原图1]'")
        self.link('1', at='["999"]')
        self.add('港口')
        a = self.send()
        self.fx.windows['10'] = 2
        self.db.execute("UPDATE lines SET body='起航[图]', kind='follow' WHERE mid='1'")
        self.link('1', at='[ "999" ]')
        b = self.send(a)
        self.continued(a, b)
        self.link('1', at='["all"]')
        self.assertEqual(self.send(b).reason, 'changed')

    def live(self, a):
        worker = SimpleNamespace(db=self.db, app=SimpleNamespace(), windows=self.fx.windows,
            threads={'10': a}, seen={'10': 10000}, unlisted={}, metadata={}, films=None, voices=None,
            _trim=lambda now: None, _line=lambda room, mid: {})
        mid = self.db.execute('SELECT mid FROM lines ORDER BY seq DESC LIMIT 1').fetchone()[0]
        turn = SimpleNamespace(room='10', mid=mid, peer=self.fx.code, opened=set(),
                               watching={}, hearing={}, look=SimpleNamespace(reason='addressed'))
        cfg = SimpleNamespace(bot='999', name='小鱼', july='', timezone=a.zone)
        view, _, _, _ = mate_live.MateLive._scene(worker, turn, cfg, self.fx.now)
        return view, a.prepare(self.db, view, a.system, self.fx.now, start=1, people={}, clock='下午', why='问候')

    def test_live_number_collision_keeps_actions_and_links(self):
        a = self.send()
        mid = self.add('新船', seq=1001)
        self.link(mid, '1')
        view, b = self.live(a)
        self.continued(a, b)
        self.assertEqual(view.by_n(1).mid, '1')
        self.assertEqual(view.by_n(0).mid, mid)
        self.assertIn('回#1', b.parts[-1])
        self.assertIn('#0 ', b.parts[-1])

    def test_live_names_keep_suffix_and_real_rename_resets(self):
        directory.init(self.db)
        self.fx.code = memory.handle(self.db, '10', '124')
        self.add('帆船')
        self.db.executemany("INSERT INTO display_names VALUES('10',?,'青芽')", [('123',), ('124',)])
        a = self.send()
        self.fx.windows['10'] = 2
        self.link(self.add('出港'), at='["124"]')
        view, b = self.live(a)
        self.continued(a, b)
        self.assertIn('青芽2（@青芽2）', view.text)
        self.db.execute("UPDATE display_names SET name='海风' WHERE uid='124'")
        self.assertEqual(self.live(b)[1].reason, 'identity')

    def test_speaker_change(self):
        a = self.send()
        other = memory.handle(self.db, '10', '124')
        self.db.execute("UPDATE lines SET speaker=?", (other,))
        self.assertEqual(self.send(a).reason, 'changed')

    def test_reset_counts_only_obsolete_pictures(self):
        from test_cache_hits import GPT
        mid = self.add('海风[原图1][原图2][原图3]')
        pictures = dict(pictures=[mid], images=[photo(i) for i in range(3)])
        opts = dict(provider=GPT, card='看海。'*100, **pictures)
        a = self.send(**opts)
        for _ in range(3):
            a = self.send(a, extra='帆'*300, **opts)
        self.assertEqual(a.reason, '')
        self.assertEqual(len(a.parts), 4)
        self.assertEqual(a.images, pictures['images'])

    def test_legacy_quote_retained_then_withdrawn(self):
        self.add('小船靠岸')
        self.add('栈桥')
        key = lambda value: timeline.key(timeline.channel('10', None), value)
        self.fx.timeline = SimpleNamespace(lock=threading.Lock(), withdrawn=lambda *args: False,
            rows={key('2'): dict(parts=[dict(kind='reply', ref=key('1'))])})
        a = self.send()
        self.fx.windows['10'] = 3
        self.continued(a, self.send(a))
        self.fx.windows['10'] = 2
        memory.withdraw(self.db, '10', '1', self.fx.now)
        b = self.send(a)
        self.continued(a, b)
        self.assertIn('#1 撤回了', b.parts[-1])
        self.assertNotIn('撤回了', self.send(b).parts[-1])

    def test_first_visible_hint_after_fit(self):
        self.link(self.add('船帆'), '1')
        for _ in range(14):
            self.add('小船')
        self.send()
        view = scene.fit(self.fx.view, len(self.fx.view.text.encode())-1, 'Asia/Shanghai')
        a = self.fx.base.prepare(self.db, view, '固定', self.fx.now, start=2, people={}, clock='下午', why='问候')
        self.assertNotIn('起航', a.payload.text)
        self.fx.windows['10'] = 2
        b = self.send(a, zone=a.zone)
        self.continued(a, b)
        self.assertIn('起航」', b.parts[-1])
        self.assertNotIn('起航', self.send(b, zone=a.zone).parts[-1])

    def test_materialized_legacy_link_outside_window(self):
        self.add('船桨')
        self.add('看海')
        key = lambda value: timeline.key(timeline.channel('10', None), value)
        self.fx.timeline = SimpleNamespace(lock=threading.Lock(), withdrawn=lambda *args: False,
            rows={key('2'): dict(parts=[dict(kind='reply', ref=key('1')), dict(kind='at', who=key('999'))])})
        a = self.send()
        self.fx.windows['10'] = 3
        self.link('2', '1', '["999"]')
        b = self.send(a)
        self.continued(a, b)
        self.link('2', '1', '["all"]')
        self.assertEqual(self.send(b).reason, 'changed')

    def test_simulation_carries_sent_images(self):
        import cache_sim
        calls = list(cache_sim._synthetic_calls([15]*10))
        sheets = [[block for block in request['messages'][0]['content'] if block['type'] == 'image']
                  for request, _ in calls]
        index = next(i for i, batch in enumerate(sheets) if batch)
        self.assertEqual(sheets[index+1], sheets[index])
