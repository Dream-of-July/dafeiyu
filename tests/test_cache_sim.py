"""Hand-calculated cache bills; no service calls or real data."""

import random
import unittest

from cache_sim import Cache, _hot_gaps, _private_calls, _synthetic_calls, replay, tokens


def text(value, ttl=None):
    block = dict(type='text', text=value)
    if ttl is not None:
        block['cache_control'] = dict(type='ephemeral')
        if ttl != '5m':
            block['cache_control']['ttl'] = ttl
    return block


def request(*blocks, system=(), model='synthetic-model'):
    return dict(model=model, system=list(system), messages=[dict(role='user', content=list(blocks))])


class CacheSimulation(unittest.TestCase):
    def test_private_threads(self):
        gaps = [40] * 120
        baseline = replay(_private_calls(gaps, threaded=False), Cache())
        live = replay(_private_calls(gaps), Cache())
        self.assertGreaterEqual(live['hit_without_images'], .88)
        self.assertGreater(live['hit_without_images'], baseline['hit_without_images'])

    def test_threaded_hot_room(self):
        hot = _hot_gaps(random.Random(15))
        baseline = replay(_synthetic_calls(hot, threaded=False), Cache())
        live = replay(_synthetic_calls(hot, threaded=True), Cache())
        self.assertGreaterEqual(live['hit_without_images'], .88)
        self.assertGreater(live['hit_without_images'], baseline['hit_without_images'])

    def test_token_estimates(self):
        self.assertEqual(tokens(text('汉字日한あ')), 5)
        self.assertEqual(tokens(text('a' * 33)), 10)
        self.assertEqual(tokens(text('甲' * 3 + 'a' * 4)), 5)
        self.assertEqual(tokens(text('')), 0)
        image = dict(type='image', source=dict(type='base64', data='x' * 10000))
        self.assertEqual(tokens(image), 800)
        self.assertEqual(tokens(image, image_tokens=123), 123)

    def test_marked_prefix_and_plain_suffix(self):
        cache = Cache(minimum=1)
        call = request(text('乙' * 5, '5m'), text('丙' * 2), system=[text('甲' * 10)])
        self.assertEqual(cache.charge(call, 0), dict(read=0, written=15, plain=2))
        self.assertEqual(cache.charge(call, 1), dict(read=15, written=0, plain=2))
        unmarked = request(text('乙' * 5), text('丙' * 2), system=[text('甲' * 10)])
        self.assertEqual(cache.charge(unmarked, 2), dict(read=0, written=0, plain=17))
        # Neither the unmarked system boundary nor the plain suffix was stored.
        self.assertEqual(cache.charge(request(system=[text('甲' * 10, '5m')]), 3),
                         dict(read=0, written=10, plain=0))
        self.assertEqual(cache.charge(request(text('乙' * 5), text('丙' * 2, '5m'),
                                              system=[text('甲' * 10)]), 4),
                         dict(read=15, written=2, plain=0))

    def test_default_ttl_expiration(self):
        cache = Cache(minimum=1)
        call = request(text('甲' * 10, '5m'))
        self.assertEqual(cache.charge(call, 0), dict(read=0, written=10, plain=0))
        self.assertEqual(cache.charge(call, 300), dict(read=0, written=10, plain=0))
        self.assertEqual(cache.charge(call, 599), dict(read=10, written=0, plain=0))
        self.assertEqual(cache.charge(call, 899), dict(read=0, written=10, plain=0))

    def test_renewal_uses_original_ttl(self):
        cache = Cache(minimum=1)
        short = request(text('甲' * 10, '5m'))
        long = request(text('甲' * 10, '1h'))
        self.assertEqual(cache.charge(short, 0), dict(read=0, written=10, plain=0))
        self.assertEqual(cache.charge(long, 299), dict(read=10, written=0, plain=0))
        self.assertEqual(cache.charge(long, 598), dict(read=10, written=0, plain=0))
        self.assertEqual(cache.charge(long, 898), dict(read=0, written=10, plain=0))
        self.assertEqual(cache.charge(short, 4497), dict(read=10, written=0, plain=0))
        self.assertEqual(cache.charge(short, 8097), dict(read=0, written=10, plain=0))

    def test_lookback_boundary(self):
        for distance in (19, 20):
            with self.subTest(distance=distance):
                cache = Cache(minimum=1)
                cache.charge(request(text('甲' * 10, '5m')), 0)
                call = request(text('甲' * 10), *[text('乙') for _ in range(distance-1)],
                               text('丙', '5m'))
                expected = (dict(read=10, written=19, plain=0) if distance == 19 else
                            dict(read=0, written=30, plain=0))
                self.assertEqual(cache.charge(call, 1), expected)

    def test_each_marker_has_its_own_lookback(self):
        cache = Cache(minimum=1)
        cache.charge(request(text('甲' * 10, '5m')), 0)
        call = request(text('甲' * 10), text('乙', '5m'), *[text('丙') for _ in range(20)],
                       text('丁', '5m'))
        self.assertEqual(cache.charge(call, 1), dict(read=10, written=22, plain=0))
        self.assertEqual(cache.charge(call, 2), dict(read=32, written=0, plain=0))

    def test_minimum_length(self):
        cache = Cache()
        too_short = request(text('甲' * 1023, '5m'), text('乙' * 10))
        for at in (0, 1):
            self.assertEqual(cache.charge(too_short, at), dict(read=0, written=0, plain=1033))
        enough = request(text('甲' * 1023, '5m'), text('乙', '5m'), text('丙'))
        self.assertEqual(cache.charge(enough, 2), dict(read=0, written=1024, plain=1))
        self.assertEqual(cache.charge(enough, 3), dict(read=1024, written=0, plain=1))
        self.assertEqual(cache.charge(too_short, 4), dict(read=0, written=0, plain=1033))

    def test_four_markers_and_invalid_fifth(self):
        cache = Cache(minimum=1)
        four = [text('甲', '1h'), text('乙', '1h'), text('丙', '5m'), text('丁', '5m')]
        with self.assertRaises(ValueError):
            cache.charge(request(*four, text('戊', '5m')), 0)
        self.assertEqual(cache.charge(request(*four), 1), dict(read=0, written=4, plain=0))
        self.assertEqual(cache.charge(request(*four), 2), dict(read=4, written=0, plain=0))

    def test_ttl_order(self):
        cache = Cache(minimum=1)
        with self.assertRaises(ValueError):
            cache.charge(request(text('乙', '1h'), system=[text('甲', '5m')]), 0)
        self.assertEqual(cache.charge(request(system=[text('甲', '5m')]), 1),
                         dict(read=0, written=1, plain=0))

    def test_mixed_ttl_cost_and_expiration(self):
        cache = Cache(minimum=1)
        call = request(text('乙' * 20, '5m'), text('丙' * 4), system=[text('甲' * 10, '1h')])
        result = replay([(call, 0), (call, 301), (call, 302)], cache)
        # First: 10*2 + 20*1.25 + 4 = 49
        # After 301s: 10*.05 + 20*1.25 + 4 = 29.5
        # Next: 30*.05 + 4 = 5.5
        self.assertEqual((result['read'], result['written'], result['plain']), (40, 50, 12))
        self.assertEqual(result['hit'], 40/102)
        self.assertEqual(result['cost'], 84)
        self.assertEqual(result['multiplier'], 84/102)

    def test_middle_edit_invalidates_every_later_prefix(self):
        cache = Cache(minimum=1)
        first = request(text('乙乙', '5m'), text('丙丙', '5m'), system=[text('甲甲', '1h')])
        edited = request(text('乙丁', '5m'), text('丙丙', '5m'), system=[text('甲甲', '1h')])
        self.assertEqual(cache.charge(first, 0), dict(read=0, written=6, plain=0))
        self.assertEqual(cache.charge(edited, 1), dict(read=2, written=4, plain=0))
        self.assertEqual(cache.charge(first, 2), dict(read=6, written=0, plain=0))
        self.assertEqual(cache.charge(edited, 3), dict(read=6, written=0, plain=0))

    def test_interleaved_rooms_keep_independent_prefixes(self):
        cache = Cache(minimum=1)
        a = request(text('甲群', '5m'), text('聊天'), system=[text('共同指令', '1h')])
        b = request(text('乙群', '5m'), text('聊天'), system=[text('共同指令', '1h')])
        self.assertEqual(cache.charge(a, 0), dict(read=0, written=6, plain=2))
        self.assertEqual(cache.charge(b, 10), dict(read=4, written=2, plain=2))
        self.assertEqual(cache.charge(a, 20), dict(read=6, written=0, plain=2))
        # A's hit does not extend B's room-specific prefix.
        self.assertEqual(cache.charge(b, 310), dict(read=4, written=2, plain=2))
        self.assertEqual(cache.charge(a, 311), dict(read=6, written=0, plain=2))

    def test_model_role_and_block_boundaries(self):
        cache = Cache(minimum=1)
        original = request(text('甲'), text('乙', '5m'))
        self.assertEqual(cache.charge(original, 0), dict(read=0, written=2, plain=0))
        other_model = request(text('甲'), text('乙', '5m'), model='another-model')
        self.assertEqual(cache.charge(other_model, 1), dict(read=0, written=2, plain=0))
        assistant = request(text('甲'), text('乙', '5m'))
        assistant['messages'][0]['role'] = 'assistant'
        self.assertEqual(cache.charge(assistant, 2), dict(read=0, written=2, plain=0))
        merged = request(text('甲乙', '5m'))
        self.assertEqual(cache.charge(merged, 3), dict(read=0, written=2, plain=0))
        moved = request(text('乙', '5m'), system=[text('甲')])
        self.assertEqual(cache.charge(moved, 4), dict(read=0, written=2, plain=0))

    def test_string_content_and_marker_metadata(self):
        cache = Cache(minimum=1)
        first = request(text('甲', '5m'), system=[text('系统')])
        self.assertEqual(cache.charge(first, 0), dict(read=0, written=3, plain=0))
        shorthand = dict(first, system='系统')
        self.assertEqual(cache.charge(shorthand, 1), dict(read=3, written=0, plain=0))
        plain = dict(model=first['model'], system='系统', messages=[dict(role='user', content='甲')])
        self.assertEqual(cache.charge(plain, 2), dict(read=0, written=0, plain=3))

    def test_images_affect_keys_and_billing(self):
        cache = Cache(minimum=1, image_tokens=8)
        image = dict(type='image', source=dict(type='base64', media_type='image/png', data='AAAA'))
        other = dict(image, source=dict(image['source'], data='BBBB'))
        first = request(text('甲', '5m'), image, text('乙', '5m'), text('丙'))
        changed = request(text('甲', '5m'), other, text('乙', '5m'), text('丙'))
        self.assertEqual(cache.charge(first, 0), dict(read=0, written=10, plain=1))
        self.assertEqual(cache.charge(first, 1), dict(read=10, written=0, plain=1))
        self.assertEqual(cache.charge(changed, 2), dict(read=1, written=9, plain=1))

    def test_replay_image_free_hit_rate_and_plain_sections(self):
        image = dict(type='image', source=dict(type='base64', data='AAAA'))
        head = text('甲' * 10, '5m')
        # A normal turn benefits from the preceding image turn's cache write.
        calls = [(request(head, text('【群聊】\n乙'), image), 0),
                 (request(head, text('【群聊】\n丙')), 1)]
        result = replay(calls, Cache(minimum=1, image_tokens=8))
        # CJK 5 + newline 1/3.3 rounded up = 6 tokens per tail.
        self.assertEqual((result['read'], result['written'], result['plain']), (10, 10, 20))
        self.assertEqual(result['hit'], 10/40)
        self.assertEqual(result['hit_without_images'], 10/16)
        self.assertEqual(result['plain_parts'], {'群聊': 12, '图片': 8})
        self.assertEqual(result['cost'], 33)

    def test_empty_replay(self):
        result = replay([], Cache())
        self.assertEqual((result['hit'], result['cost'], result['multiplier']), (0, 0, 0))
        self.assertEqual(result['plain_parts'], {})


if __name__ == '__main__':
    unittest.main()
