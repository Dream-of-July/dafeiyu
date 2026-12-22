"""Offline only. No QQ adapter, production data or network."""
from pathlib import Path
import sqlite3
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from luo import chat_style as style, emoji_library, stickers, turns


class StyleTests(unittest.TestCase):
    def setUp(self):
        self.packet = dict(move='react', text='哈哈哈，我也绷不住了', signal='neutral', sticker='')
        self.state = dict(available=True, emotion='平静', tone='口语一点。', sticker='会心一笑')
        self.offered = [dict(id='s0123456789abcdef', uri='data:image/png;base64,')]
        self.key = self.offered[0]['id']

    def pick(self, direct='哈哈哈哈', mode='normal', **changes):
        return style.choose({**self.packet, **changes}, self.state, direct, self.offered, mode)

    def test_finish(self):
        for source, expected in [
                ('行啊。', '行啊'), ('行啊.', '行啊'), ('原来是这样。那倒也行。', '原来是这样。那倒也行'),
                ('这就来。  ', '这就来  '), ('我说“嗯”，你先去吧。', '我说“嗯”，你先去吧')]:
            with self.subTest(source=source):
                self.assertEqual(style.finish(source), expected)
                self.assertEqual(style.finish(expected), expected)

    def test_finish_keeps_content(self):
        for source in ('', '。', '行不行？', '行不行?', '行！', '行!', '行……', '哈。。', '好...',
                       '好？！', '“就这样。”', '他说「我在」。', '原文：喵。', '> 晚安。',
                       '建议用' + chr(96) + 'test' + chr(96) + '试试。', '前半句。\n后半句。',
                       'https://example.org/你好。', '看 https://example.org/ 再说。', 'www.example.org。',
                       'example.org/a.', '3.14', 'v1.0.', 'Good night.', '……', '喵'*120+'。'):
            self.assertEqual(style.finish(source), source)

    def test_full_catalog(self):
        cases = {
            '会心一笑':'哈哈笑喷了', '得意':'还得是我', '无语':'我一时语塞', '困':'睁不开眼了',
            '惊讶':'真的假的？', '疑惑':'这也行？', '委屈':'小丑竟是我自己', '期待':'我坐等后续',
            '加油':'冲鸭', '赞同':'确实有道理', '害羞':'夸得我脸红', '围观':'搬个小板凳',
            '庆祝':'恭喜通关了', '打招呼':'早哇', '感谢':'多谢啦', '可爱':'毛茸茸的太萌了',
        }
        self.assertEqual(set(cases), set(stickers._INTENTS))
        for label, line in cases.items():
            with self.subTest(label=label):
                self.assertEqual(style.intent({}, line), label)
                packet = dict(self.packet, text=line)
                self.assertEqual(style.choose(packet, {'sticker':label}, line, self.offered), self.key)
        self.assertEqual(style.intent({'sticker':'未知'}, '普通闲聊'), '')

    def test_context_veto_even_with_reply_based_recall(self):
        for line in ('哈哈，我在医院', '谢谢你，帮我看看报错', '哈哈请问怎么修', '哈哈，认真的',
                     '为什么会这样？', '哈哈，你说得不对', '哈哈，别发图', '哈哈，别再逗我了',
                     '哈哈，我失业了', '没有笑', '没什么好笑的', '哈哈，真难受', '哈哈，对不起',
                     '哈哈，能不能帮下我', '哈哈，密码忘了', '哈哈，https://example.org', '哈'*100):
            with self.subTest(line=line):
                self.assertEqual(style.intent(self.state, line), '')
                self.assertEqual(self.pick(line, 'lively', sticker=self.key), '')
                self.assertEqual(self.pick(mode='lively', text=line, sticker=self.key), '')

    def test_mood_and_signal_veto(self):
        for state in [{'emotion':e} for e in ('收敛','不悦','生气','认真','缓和','休息')] + [
                {'tone':'说得直接些，不调侃。'}, {'style':'plain'}, {'available':False}]:
            self.assertEqual(style.intent(state,'哈哈'), '')
            self.assertEqual(style.choose(self.packet,state,'哈哈',self.offered,'lively'), '')
        for label in ('insult','apology','disagreement','boundary','other'):
            self.assertEqual(self.pick(mode='lively', signal=label, sticker=self.key), '')
        for move in ('correct','pass','share','close','counter','concede','bridge'):
            self.assertEqual(self.pick(mode='lively', move=move, sticker=self.key), '')
        self.assertEqual(self.pick(mode='lively', public_index=1), '')

    def test_social_answer_after_validation(self):
        ctx = dict(direct_text='哈哈哈哈', stickers=self.offered, own_recent=[])
        packet, reason = turns.validate(dict(self.packet,move='answer',sticker=self.key),ctx)
        self.assertFalse(reason)
        self.assertEqual(style.choose(packet,self.state,ctx['direct_text'],self.offered), self.key)
        self.assertEqual(self.pick('你好，今天几号', 'lively', move='answer'), '')
        self.assertEqual(self.pick('你好，今天几号？', 'lively', move='answer', signal='warmth'), '')

    def test_selection_modes_and_replay(self):
        self.assertEqual(self.pick(), self.key)
        self.assertEqual(self.pick(mode='quiet'), '')
        self.assertEqual(self.pick(mode='quiet', sticker=self.key), self.key)
        self.assertEqual(self.pick(mode='normal', text='还是你会玩', signal='tease'), '')
        self.assertEqual(self.pick(mode='lively', text='还是你会玩', signal='tease'), self.key)
        self.assertEqual(self.pick(mode='lively', text='已经记下了'), '')
        self.assertEqual(self.pick(mode='lively', text='我困了', sticker=self.key), '')
        self.assertEqual(self.pick(mode='invalid'), '')
        samples = ['新回合' + str(i) for i in range(80)]
        picks = [self.pick(t) for t in samples]
        self.assertEqual(picks, [self.pick(t) for t in samples])
        self.assertGreater(picks.count(self.key), 0)
        self.assertLess(picks.count(self.key), len(samples))

    def test_only_offered_matching_ids(self):
        self.assertEqual(self.pick(sticker='sunknown'), '')
        self.assertEqual(style.choose(self.packet,self.state,'哈哈',[],'lively'), '')
        for extra in [dict(state='pending'),dict(state='disabled'),dict(locked=True),dict(authorized=False),
                      dict(usable=False),dict(approved=False),dict(blocked=True),dict(intent='委屈'),dict(id='../x')]:
            self.assertEqual(style.choose(self.packet,self.state,'哈哈',[{**self.offered[0],**extra}],'lively'), '')

    def test_actual_offer_cooldowns_with_memory_only_candidates(self):
        db = sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        db.execute('CREATE TABLE lines(room TEXT, side TEXT, ts INTEGER)')
        album = object.__new__(stickers.Album)
        album._items = {k:('', '会心一笑', '') for k in [self.key,'s0000000000000000']}
        album.resolve = lambda k: 'data:image/png;base64,'
        gallery = object.__new__(emoji_library.Library)
        from threading import RLock
        gallery._lock = RLock()
        gallery._view = lambda room: album
        def choose_at(ts):
            return style.choose(self.packet,self.state,'哈哈',gallery.offer(db,'g','会心一笑',ts),'lively')
        self.assertEqual(choose_at(100), self.key)
        album.used(db,'g',self.key,100)
        self.assertEqual(choose_at(701), '')  # 时间到了，期间仍缺两条本人消息
        db.executemany('INSERT INTO lines VALUES(?,?,?)',[('g','self',110),('g','self',120)])
        self.assertEqual(choose_at(699), '')
        self.assertEqual(choose_at(700), 's0000000000000000')
        del album._items['s0000000000000000']
        self.assertEqual(choose_at(86499), '')
        self.assertEqual(choose_at(86500), self.key)


if __name__ == '__main__':
    unittest.main()

