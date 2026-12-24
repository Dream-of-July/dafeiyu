"""The owner says she took one member for another. Invented names only."""
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest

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


class Hint(unittest.TestCase):
    def test_only_for_words_that_correct_a_name(self):
        for text in ('记错了，阿桃是松果的同学，不是松果本身', '你认错人了', '以后别叫她阿桃', '记忆里面的也记得改'):
            self.assertTrue(names.hint(text), text)
        for text in ('晚上吃什么', '帮我查一下天气', ''):
            self.assertEqual(names.hint(text), '')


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

    def test_member_has_no_such_tool(self):
        result = self.fix('2')
        self.assertNotIn('fix_name', result.session.tools)
        self.assertNotIn('fix_name', self.body(0)['toolbox'])
        self.assertEqual(self.names.label(), '阿桃')


# Only the cases above, not the inherited ones.
for _name in dir(test_mate_tools.ToolTurn):
    if _name.startswith('test_'):
        setattr(Tool, _name, None)
del _name

if __name__ == '__main__':
    unittest.main()
