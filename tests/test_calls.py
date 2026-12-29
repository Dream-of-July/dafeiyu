"""An @ she writes has to reach the person, and nobody else. Fictional people only."""
from types import SimpleNamespace as NS
from unittest import TestCase

from test_owner_name import use_legacy_owner as setUpModule
from luo import bili_card, mate, memory, onebot
import test_mate_live

PEOPLE = {'小明': '102', '小明2': '103', 'Al': '104', '安静': ''}


def at(uid):
    return dict(type='at', data=dict(qq=uid))


def words(text):
    return dict(type='text', data=dict(text=text))


class Reading(TestCase):
    def read(self, *say, people=PEOPLE, strict=False):
        view = NS(lines=(), names={}, by_n=lambda n: None)
        return mate.parse(dict(say=list(say)), view, people=people, strict=strict)

    def test_names(self):
        for said, text, ats in (
                ('@小明，出来', '@小明 出来', (('小明', '102'),)),
                ('＠ 小明2出来', '@小明2 出来', (('小明2', '103'),)),
                ('你问（@小明）呀', '你问@小明 呀', (('小明', '102'),)),
                ('@小明', '@小明', (('小明', '102'),)),
                ('别老@我', '别老@我', ()),
                ('@我干嘛', '@我干嘛', ()),
                ('全体我 @ 不了', '全体我 @ 不了', ()),
                ('@安静 在吗', '安静 在吗', ()),
                ('发到 a@b.example', '发到 a@b.example', ())):
            with self.subTest(said):
                reply, error = self.read(said, strict=True)
                self.assertEqual((error, reply.say, reply.ats), ('', (text,), ats))

    def test_a_name_that_fits_nobody(self):
        for said in ('@路人 出来', '去问 @路人', '@Alice 出来', '@全体成员 起床'):
            self.assertEqual(self.read(said, strict=True), (None, 'at'))
        self.assertEqual(self.read('去问 @路人')[0].say, ('去问 路人',))
        self.assertEqual(self.read('@路人 出来')[0].say, ('出来',))
        self.assertEqual(self.read('@，出来')[0].say, ('，出来',))

    def test_names_that_differ_only_in_capitals(self):
        people = {'Alice': '102', 'alice': '103'}
        for said, uid in (('@alice 出来', '103'), ('@Alice 出来', '102')):
            self.assertEqual([x for _, x in self.read(said, people=people, strict=True)[0].ats], [uid])
        self.assertEqual(self.read('@ALICE 出来', people=people, strict=True), (None, 'at'))
        self.assertEqual(self.read('@ALICE 出来', people={'Alice': '102'}, strict=True)[0].ats, (('ALICE', '102'),))

    def test_everyone_once_and_three_at_most(self):
        people = {name: str(200+i) for i, name in enumerate(('甲一', '乙二', '丙三', '丁四'))}
        reply, _ = self.read('@甲一 @甲一 出来', '@乙二 @丙三 @丁四 也来', people=people)
        self.assertEqual(reply.say, ('@甲一 甲一 出来', '@乙二 @丙三 丁四 也来'))
        self.assertEqual([uid for _, uid in reply.ats], ['200', '201', '202'])

    def test_segments(self):
        reply, _ = self.read('你问@小明 吧', '@小明2 @Al')
        first, second = (mate.spoken(mate.packet(reply, text)) for text in reply.say)
        self.assertEqual(first, [words('你问'), at('102'), words(' 吧')])
        self.assertEqual(second, [at('103'), words(' '), at('104')])
        for message in (first, second, [dict(type='reply', data=dict(id='7')), *first], [at('102')]):
            self.assertEqual(onebot._segments(message, '10'), message)

    def test_an_address_is_not_a_call(self):
        reply, _ = self.read('邮箱 a@tom.com', '@tom 快来', people={'tom': '102'}, strict=True)
        first, second = (mate.spoken(mate.packet(reply, text)) for text in reply.say)
        self.assertEqual(first, [words('邮箱 a@tom.com')])
        self.assertEqual(second, [at('102'), words(' 快来')])

    def test_wire_refuses(self):
        for message in ([at('all')], [at('102'), at('102')], [at(str(n)) for n in range(1, 5)],
                        [dict(type='at', data=dict(qq='102', name='x'))], [words(' ')],
                        [words('a'), words('b')], [at('102'), dict(type='reply', data=dict(id='7'))]):
            with self.assertRaises(ValueError):
                onebot._segments(message, '10')

    def test_a_link_card_keeps_the_call(self):
        url = 'https://www.bilibili.com/video/BV1xx411c7mD'
        sent = []
        def send(message, first):
            sent.append(message)
            return 'sent', str(len(sent))
        build = bili_card._build
        bili_card._build = lambda *a: ({'type': 'json'}, '')
        params, bili_card.card_params = bili_card.card_params, lambda *a: {'x': 1}
        try:
            bili_card.deliver(NS(), NS(), [at('102'), words(' 看这个 '+url)], lambda: True, send, room='10')
            bili_card.deliver(NS(), NS(), [words(url+' '), at('102')], lambda: True, send, room='10')
        finally:
            bili_card._build, bili_card.card_params = build, params
        self.assertEqual(sent, [[at('102'), words(' 看这个')], [{'type': 'json'}], [at('102')], [{'type': 'json'}]])


class Sending(TestCase):
    def setUp(self):
        self.w = test_mate_live.Worker('setUp')
        self.w.setUp()
        self.addCleanup(self.w.doCleanups)
        with self.w.db:
            self.w.db.execute('CREATE TABLE IF NOT EXISTS display_names(room TEXT,uid TEXT,name TEXT,PRIMARY KEY(room,uid))')
            for uid, name in (('101', '青芽'), ('102', '白帆'), ('103', '石头'), ('104', '石头')):
                memory.handle(self.w.db, '10', uid)
                self.w.db.execute("INSERT INTO display_names VALUES('10',?,?)", (uid, name))

    def ask(self, *answers):
        self.w.script.extend(answers)
        self.w.add()
        self.w.drain()

    def test_somebody_quiet_for_a_long_time(self):
        self.ask(dict(say=['@白帆 出来玩']))
        self.assertEqual(self.w.sent[-1][1], [at('102'), words(' 出来玩')])
        self.assertEqual(self.w.db.execute("SELECT body FROM lines WHERE side='self'").fetchall(), [('@白帆 出来玩',)])

    def test_asks_again_when_unclear(self):
        self.ask(dict(say=['@石头 出来']), dict(say=['哪个石头呀']))
        self.assertIn('对不上人', str(getattr(self.w.calls[-1][1], 'text', self.w.calls[-1][1])))
        self.assertEqual(self.w.texts(), ['哪个石头呀'])

    def test_never_reaches_someone_who_asked_for_quiet(self):
        with self.w.db:
            code = memory.handle(self.w.db, '10', '102')
            columns = [row[1] for row in self.w.db.execute('PRAGMA table_info(pause)')]
            values = dict(room='10', peer=code, until_ts=self.w.now+9999)
            self.w.db.execute(f"INSERT INTO pause({','.join(columns)}) VALUES({','.join('?'*len(columns))})",
                              [values.get(c, 0) for c in columns])
        self.ask(dict(say=['@白帆 出来玩']))
        self.assertEqual(self.w.sent[-1][1], [words('白帆 出来玩')])

    def test_somebody_she_looked_up(self):
        session = NS(qq_checked={'105'}, qq_names={'105': '远山', '106': '近水'})
        found = self.w.live.mate if self.w.live.mate else None
        if not found:
            self.ask(dict(say=['在']))
            found = self.w.live.mate
        turn = NS(room='10', found=NS(session=session))
        found.db = self.w.db
        people = found._callable(turn, dict(say=['@远山 有人找你']), NS(names={}), '')
        self.assertEqual(people, {'远山': '105'})
