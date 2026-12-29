"""The owner says she took one member for another. Invented names only."""
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest

from luo.model import ModelError
from luo import cards, directory, mate_tools, memory, names, person
import test_mate_tools


class Fixture(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name)/'chat.sqlite'
        self.db = sqlite3.connect(self.path)
        self.addCleanup(self.db.close)
        with self.db:
            memory.init(self.db, '9')
            names.init(self.db)
            directory.init(self.db)
            cards.init(self.db)
            # Her card is not the plain name, and every alias carries the wrong preferred one.
            for uid, card in (('2', '松果松果住'), ('3', '不是阿桃'), ('4', '石头')):
                self.db.execute('INSERT INTO handles(room,user) VALUES(?,?)', ('10', uid))
                self.db.execute('INSERT INTO display_names(room,uid,name) VALUES(?,?,?)', ('10', uid, card))
            names.set_aliases(self.db, '10', '2', ('阿桃', '松宝', '松姐'), '阿桃')
            self.db.execute("INSERT INTO room_cards(room,ongoing) VALUES('10',?)",
                            (json.dumps([dict(topic='阿桃赶录节目', last_seen=5)], ensure_ascii=False),))
            self.db.execute("INSERT INTO self_diary(room,day,did) VALUES('10','2026-01-02',?)",
                            (json.dumps(['问阿桃现场情况'], ensure_ascii=False),))
        self.code = 'p'+str(self.db.execute("SELECT id FROM handles WHERE user='2'").fetchone()[0])

    def label(self):
        return names.table(self.db, '10', [self.code])[self.code]

    def correct(self, *args, rooms=('10',)):
        with self.db:
            return names.correct(self.db, rooms, *args)


class Corrections(Fixture):
    def test_rejected_name_is_not_reachable_through_group_card(self):
        self.correct('阿桃', '松果')
        with self.db:
            self.db.execute("UPDATE display_names SET name='阿桃' WHERE uid='2'")
        self.assertEqual(names.reachable(self.db, '10', '@阿桃 来看看'), {})
        self.assertEqual(names.reachable(self.db, '10', '@松果 来看看'), {'松果': '2'})

    def test_longer_peer_name_is_not_rewritten(self):
        with self.db:
            names.set_aliases(self.db, '10', '4', ('小阿桃',), '小阿桃')
            self.db.execute("UPDATE self_diary SET did=?", (json.dumps(['问小阿桃', '问阿桃']),))
        self.correct('阿桃', '松果')
        self.assertEqual(json.loads(self.db.execute('SELECT did FROM self_diary').fetchone()[0]),
                         ['问小阿桃', '问松果'])

    def test_only_owner_can_correct_to_a_removed_name(self):
        with self.db:
            self.assertTrue(names.remove(self.db, '2', '松宝'))
            self.assertEqual(names.correct(self.db, ['10'], '阿桃', '松宝', repair=False)[0], 'blocked')
            self.assertEqual(self.label(), '阿桃')
            self.assertEqual(names.add(self.db, '2', '松宝', source='chat')[0], 'blocked')
            self.assertEqual(self.correct('阿桃', '松宝')[0], 'ok')
            self.assertEqual(self.label(), '松宝')

    def test_wrong_preferred_name_goes_everywhere_and_card_need_not_match(self):
        self.assertEqual(self.label(), '阿桃')
        self.assertIn('阿桃', names.mentioned(self.db, '10', '阿桃来了'))
        self.assertEqual(self.correct('阿桃', '松果', '松果的同学'), ('ok', 2))
        self.assertEqual(self.label(), '松果')
        self.assertEqual(names.call(self.db, '10', '2'), '松果')
        self.assertEqual(names.mentioned(self.db, '10', '阿桃来了'), {})
        self.assertEqual(names.mentioned(self.db, '10', '松果和松宝'), {'松果': self.code, '松宝': self.code})
        self.assertIn('松果赶录节目', self.db.execute('SELECT ongoing FROM room_cards').fetchone()[0])
        self.assertIn('问松果现场情况', self.db.execute('SELECT did FROM self_diary').fetchone()[0])
        self.assertEqual(names.notes(self.db, '阿桃在吗', '10'), ['阿桃：松果的同学，跟松果不是同一个人'])
        self.assertEqual(names.notes(self.db, '没提谁', '10'), [])
        self.assertEqual(names.notes(self.db, '阿桃在吗', '20'), [])

    def test_reimported_aliases_do_not_bring_it_back(self):
        self.correct('阿桃', '松果')
        with self.db:
            names.set_aliases(self.db, '10', '2', ('阿桃', '松宝'), '阿桃')
        self.assertEqual(self.label(), '松果')
        self.assertEqual(names.mentioned(self.db, '10', '阿桃'), {})

    def test_can_be_corrected_back(self):
        self.correct('阿桃', '松果')
        self.assertEqual(self.correct('松果', '阿桃')[0], 'ok')
        self.assertEqual(self.label(), '阿桃')
        self.assertIn('阿桃', names.mentioned(self.db, '10', '阿桃'))
        self.assertIn('阿桃赶录节目', self.db.execute('SELECT ongoing FROM room_cards').fetchone()[0])

    def test_nobody_two_people_and_bad_names_change_nothing(self):
        self.assertEqual(self.correct('没这人', '松果')[0], 'unknown')
        for wrong, right in (('阿桃', '阿桃'), ('阿桃', '系统'), ('', '松果')):
            self.assertEqual(self.correct(wrong, right)[0], 'invalid')
        with self.db:
            names.set_aliases(self.db, '10', '4', ('阿桃',))
        self.assertEqual(self.correct('阿桃', '小雨'), ('ambiguous', 2))
        self.assertFalse(names.fixes(self.db))
        self.assertEqual(self.correct('阿桃', '松果')[0], 'ok')  # the right name says which of them
        self.assertEqual(set(names.fixes(self.db)), {'2'})
        self.assertEqual(names.mentioned(self.db, '10', '阿桃').keys(), {'阿桃'})  # now only the other one

    def test_cards_match_the_way_they_are_shown(self):
        with self.db:
            self.db.execute("UPDATE display_names SET name='石头🌰|上班中' WHERE uid='4'")
        self.assertEqual(self.correct('石头', '木头')[0], 'ok')
        self.assertEqual(names.call(self.db, '10', '4'), '木头')

    def test_swapped_arguments_are_named_as_such(self):
        self.assertEqual(self.correct('松果', '阿桃')[0], 'swapped')
        self.assertEqual(self.label(), '阿桃')

    def test_note_follows_the_latest_name(self):
        self.correct('阿桃', '松果', '松果的同学')
        self.correct('松果', '小雨')
        self.assertEqual(names.notes(self.db, '阿桃', '10'), ['阿桃：松果的同学，跟小雨不是同一个人'])

    def test_notes_stay_when_another_member_has_that_very_name(self):
        with self.db:
            names.set_aliases(self.db, '10', '4', ('阿桃',), '阿桃')
        self.assertEqual(self.correct('阿桃', '松果'), ('ok', 0))
        self.assertIn('阿桃赶录节目', self.db.execute('SELECT ongoing FROM room_cards').fetchone()[0])

    def test_clearing_the_person_covers_the_corrected_name(self):
        self.correct('阿桃', '松果', '松果的同学')
        with self.db:
            person.forget(self.db, '2', '9', '1', 1780000000)
        self.assertNotIn('松果', self.db.execute('SELECT ongoing FROM room_cards').fetchone()[0])
        self.assertNotIn('松果', self.db.execute('SELECT did FROM self_diary').fetchone()[0])
        self.assertEqual(names.notes(self.db, '阿桃', '10'), [])
        self.assertEqual(self.label(), '松果')

    def test_right_name_containing_wrong_one(self):
        self.correct('阿桃', '小阿桃')
        self.correct('小阿桃', '阿桃')
        self.correct('阿桃', '阿桃桃')
        self.assertEqual(self.label(), '阿桃桃')
        self.assertIn('"阿桃桃赶录节目"', self.db.execute('SELECT ongoing FROM room_cards').fetchone()[0])


class Nicknames(Fixture):
    def known(self):
        return names.known(self.db, '2')

    def edit(self, value, add):
        return person.nickname(self.db, '2', value, 'add' if add is True else 'drop' if add is False else add, owner='1')

    def test_wrong_one_removed_and_right_one_added(self):
        self.assertEqual(self.known(), ['阿桃', '松宝', '松姐'])
        self.edit('阿桃', False)
        self.assertEqual(self.known(), ['松宝', '松姐'])
        self.assertEqual(self.label(), '松果松果住')  # nothing chosen: her group card
        self.assertEqual(names.mentioned(self.db, '10', '阿桃'), {})
        self.edit('松果', True)
        self.assertEqual((self.label(), self.known()[0]), ('松果', '松果'))
        self.assertIn('松果', names.mentioned(self.db, '10', '松果在吗'))

    def test_right_one_added_first(self):
        self.edit('松果', True)
        self.assertEqual(self.label(), '阿桃')
        self.edit('阿桃', False)
        self.assertEqual(self.label(), '松果')

    def test_after_a_correction_in_the_chat(self):
        self.correct('阿桃', '松果', '松果的同学')
        self.assertEqual(self.known(), ['松果', '松宝', '松姐'])
        self.edit('松果', False)
        self.assertEqual(self.known(), ['松宝', '松姐'])
        self.assertEqual(self.label(), '松果松果住')
        self.assertIn('松果的同学', names.notes(self.db, '阿桃在吗', '10')[0])
        self.edit('阿桃', True)  # it was hers after all
        self.assertEqual(self.label(), '阿桃')
        self.assertEqual(names.notes(self.db, '阿桃在吗', '10'), [])
        self.assertEqual(self.correct('阿桃', '小雨')[0], 'ok')
        self.assertEqual(self.label(), '小雨')

    def test_nickname_follows_into_another_group(self):
        self.edit('松果', True)
        self.edit('松果', 'use')
        with self.db:
            memory.handle(self.db, '20', '2')
        self.assertEqual(names.call(self.db, '20', '2'), '松果')
        self.assertEqual(names.mentioned(self.db, '20', '松宝来了'), {})  # an imported name of the first group

    def test_she_sees_every_name_with_the_usual_one_first(self):
        self.edit('大福', 'add')
        self.edit('松宝', 'use')
        self.assertRegex(names.ways(self.db, '2', room='10', shown='松宝'), '^平时叫TA松宝，也可以叫.*大福')
        self.edit('大福', 'drop')
        self.assertNotIn('大福', names.ways(self.db, '2'))
        with self.db:
            memory.handle(self.db, '10', '31')
            self.db.execute("INSERT INTO display_names VALUES('10','31','松姐')")
        self.assertNotIn('松姐', names.ways(self.db, '2', room='10'))  # somebody else goes by it here

    def test_one_is_picked(self):
        self.edit('松宝', 'use')
        self.assertEqual((self.label(), self.known()[0]), ('松宝', '松宝'))
        self.assertEqual(person.call(self.db, '2'), '松宝')
        self.assertEqual(set(self.known()), {'阿桃', '松宝', '松姐'})

    def test_removed_one_is_not_learned_again(self):
        self.edit('阿桃', False)
        self.assertEqual(names.add(self.db, '2', '阿桃', source='card', use=False)[0], 'blocked')
        self.assertEqual(names.add(self.db, '2', '小暖炉', source='card', use=False)[0], 'ok')
        self.assertEqual(self.label(), '松果松果住')  # learning a name does not change what she calls them

    def test_earlier_setting_becomes_a_nickname(self):
        with self.db:
            self.db.executemany('INSERT INTO person_shared VALUES(?,?,?,?)', [('2', 'call', '大福', 1), ('77', 'call', '远山', 1)])
            names.adopt(self.db)
        self.assertEqual((self.label(), self.known()[0]), ('大福', '大福'))
        self.assertEqual(self.db.execute('SELECT uid FROM person_shared').fetchall(), [('77',)])  # known from private chat only

    def test_refused(self):
        for value in ('系统', '好', '一个特别特别长的昵称呀', '石头'):
            with self.assertRaises(person.EditError):
                self.edit(value, True)
        with self.assertRaises(person.EditError):
            self.edit('没有过', False)
        self.assertEqual(self.known(), ['阿桃', '松宝', '松姐'])

    def test_she_is_told_who_a_nickname_means(self):
        labels = {self.code: self.label()}
        self.assertEqual(names.also(self.db, '10', '松宝去哪了', labels), ['松宝就是阿桃'])
        self.assertEqual(names.also(self.db, '10', '阿桃去哪了', labels), [])


class Hint(unittest.TestCase):
    def test_only_for_words_that_correct_a_name(self):
        for text in ('记错了，阿桃是松果的同学，不是松果本身', '你认错人了', '以后别叫她阿桃', '记忆里面的也记得改'):
            self.assertTrue(names.hint(text), text)
        for text in ('晚上吃什么', '帮我查一下天气', ''):
            self.assertEqual(names.hint(text), '')

    def test_member_wording(self):
        self.assertTrue(names.hint('你叫错了，叫我松果', owner=False))
        self.assertTrue(names.hint('不是阿桃，是松果', owner=False, known=['阿桃']))
        self.assertEqual(names.hint('不是今天，是明天', owner=False, known=['阿桃']), '')


class Tool(test_mate_tools.ToolTurn):
    def setUp(self):
        super().setUp()
        self.names = Fixture()
        self.names.setUp()
        self.addCleanup(self.names.doCleanups)
        self.db = self.names.db
        self.app.path = self.names.path

    def fix(self, uid):
        ask = mate_tools.Ask('10', uid, '31', '样例', 'p2', '阿桃是松果的同学，不是松果本人', '改名字')
        return self.collect(test_mate_tools.lookup(dict(op='fix_name', wrong='阿桃', right='松果', about='松果的同学')),
                            test_mate_tools.ANSWER, ask=ask)

    def test_owner_fixes_it_within_the_turn(self):
        result = self.fix('1')
        self.assertIn('fix_name', result.session.tools)
        self.assertEqual(self.body()['tool_results'][0]['result']['status'], 'ok')
        self.assertEqual(self.names.label(), '松果')

    def test_member_fixes_the_name_but_not_what_she_wrote_down(self):
        self.fix('4')
        self.assertEqual(self.names.label(), '松果')
        self.assertIn('阿桃赶录节目', self.db.execute('SELECT ongoing FROM room_cards').fetchone()[0])

    def test_a_finished_change_is_not_reported_as_failed(self):
        ask = mate_tools.Ask('10', '4', '31', '样例', 'p2', '阿桃是松果的同学，不是松果本人', '改名字')
        result = self.collect(test_mate_tools.lookup(dict(op='fix_name', wrong='阿桃', right='松果')),
                              ModelError('http_500'), ask=ask)
        self.assertEqual((result.error, result.text), ('', '改好了，以后按新名字认'))

    def test_member_cannot_rename_the_owner(self):
        with self.db:
            self.db.execute("INSERT INTO handles(room,user) VALUES('10','1')")
            names.set_aliases(self.db, '10', '1', ('阿桃',), '阿桃')
            names.set_aliases(self.db, '10', '2', ())
        self.fix('4')
        self.assertFalse(names.fixes(self.db))

    def test_another_name_for_the_same_person(self):
        ask = mate_tools.Ask('10', '4', '31', '样例', 'p2', '大福也是阿桃', '记下叫法')
        self.collect(test_mate_tools.lookup(dict(op='fix_name', wrong='阿桃', right='大福', also=True)),
                     test_mate_tools.ANSWER, ask=ask)
        self.assertEqual(self.names.label(), '阿桃')
        self.assertIn('大福', names.mentioned(self.db, '10', '大福呢'))


# Only the cases above, not the inherited ones.
for _name in dir(test_mate_tools.ToolTurn):
    if _name.startswith('test_'):
        setattr(Tool, _name, None)
del _name

if __name__ == '__main__':
    unittest.main()
