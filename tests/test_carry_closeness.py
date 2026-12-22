"""Offline carry-over, restart and reader contracts with temporary fixtures."""

from contextlib import closing
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from luo import carry_closeness, emoji_library, memory, relationships, rhythm, studio


BOT, OWNER = '90001', '90002'
ROOMS = ['91001', '91002']
NOW = 1_800_000_000
DAY = 86400


class CarryCloseness(TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(TemporaryDirectory()))
        self.directory = self.home/'directory'
        self.directory.mkdir(mode=0o700)
        self.file = self.directory/'relationships.json'
        self.chat = self.home/f'chat-{BOT}.sqlite'
        self.db = self.enterContext(closing(sqlite3.connect(self.chat)))
        with self.db:
            memory.init(self.db, BOT)
        self.doc = dict(bot=BOT, owner=OWNER, rooms=ROOMS, private_daily=60, started=NOW-DAY,
                        contacts={'90101':'合成甲', '90102':'合成乙'}, extra={'nested':[0, False, '样例']})

    def scores(self, scores):
        self.doc['affinity'] = {uid:dict(score=score,locked=False) for uid, score in scores.items()}
        emoji_library._write(self.file, json.dumps(self.doc, ensure_ascii=False).encode('utf-8'))

    def handle(self, uid, room=ROOMS[0]):
        with self.db:
            memory.handle(self.db, room, uid)

    def carry(self, now=NOW):
        carry_closeness.run(self.db, self.home, BOT, OWNER, ROOMS, now)

    def rows(self):
        return self.db.execute('SELECT * FROM rhythm_person ORDER BY room,member').fetchall()

    def test_map_points_and_interpolation(self):
        for score, expected in [(-100,0), (-8,0), (0,0), (10,.17), (20,.42), (35,.505),
                                (50,.66), (75,.78), (100,.9), (101,0), (True,0), ('20',0),
                                (None,0), (float('nan'),0), (float('inf'),0)]:
            with self.subTest(score=score):
                self.assertAlmostEqual(carry_closeness._mapped({'score':score}), expected)

    def test_nobody_changes_level_and_the_order_stays(self):
        values = [carry_closeness._mapped({'score':score/10}) for score in range(-1000, 1001)]
        self.assertEqual(values, sorted(values))
        for score, value in zip(range(-1000, 1001), values):
            level = '很熟' if score >= 500 else '常聊' if score >= 200 else '有过接触' if score > 0 else ''
            self.assertEqual(rhythm.closeness_label(value), level, score/10)

    def test_rooms_and_untouched_rows(self):
        outside = '91999'
        self.scores({'90101':50,'90102':20,'90103':100,'90104':-8,'90105':'20',
                     '90106':101,'90107':20,'90108':20,'90109':0,'90110':True,BOT:100})
        self.handle('90101')
        self.handle('90101', outside)
        for uid in ('90103','90104','90105','90106','90107','90109','90110',BOT):
            self.handle(uid)
        self.handle('90108', outside)
        emoji_library._write(self.directory/'roster.json', json.dumps(dict(bot=BOT,rooms={
            ROOMS[1]:dict(members={'90102':{}}), outside:dict(members={'90108':{}}),
        })).encode())
        first = (ROOMS[1],'90101',NOW-900,.13,.8,.6,'tease','示例称呼','plain')
        higher = (ROOMS[0],'90103',NOW-900,.95,.6,.7,'warmth','示例称呼','playful')
        equal = (ROOMS[0],'90107',NOW,.42,.7,.6,'warmth','示例称呼','plain')
        expired = (ROOMS[0],'90101',NOW-3600,.15,.6,.8,'apology','旧称呼','playful')
        with self.db:
            rhythm._schema(self.db)
            self.db.executemany('INSERT INTO rhythm_person VALUES(?,?,?,?,?,?,?,?,?)', [first,higher,equal,expired])

        self.carry()

        rows = {(row[0],row[1]):row for row in self.rows()}
        self.assertEqual(set(rows),{(ROOMS[0],'90101'),(ROOMS[1],'90101'),(ROOMS[1],'90102'),
                                   (ROOMS[0],'90103'),(ROOMS[0],'90107')})
        self.assertEqual(rows[ROOMS[0],'90103'],higher)
        self.assertEqual(rows[ROOMS[0],'90107'],equal)
        for room, elapsed, joy, heat, signal, address, style in [
            (ROOMS[1],900,.8,.6,'tease','示例称呼','plain'),
            (ROOMS[0],3600,.6,.8,'','旧称呼','playful'),
        ]:
            row = rows[room,'90101']
            self.assertEqual(row[2:4],(NOW,.66))
            self.assertAlmostEqual(row[4],joy * .5 ** (elapsed / 2700))
            self.assertAlmostEqual(row[5],heat * .5 ** (elapsed / 5400))
            self.assertEqual(row[6:],(signal,address,style))
        self.assertEqual(rows[ROOMS[1],'90102'][2:],(NOW,.42,0,0,'','','auto'))

    def test_someone_in_no_group_keeps_the_old_score_until_found(self):
        self.scores({'90101':20,'90102':80,'90104':-8})
        self.handle('90101')
        for roster in (None, b'{', json.dumps(dict(bot='99990',rooms={})).encode(),
                       json.dumps(dict(bot=BOT,rooms={ROOMS[0]:dict(members=None)})).encode()):
            with self.subTest(roster=roster):
                if roster is not None:
                    emoji_library._write(self.directory/'roster.json', roster)
                with self.assertLogs(carry_closeness.__name__,level='WARNING') as log:
                    self.carry()
                self.assertEqual(log.output, ['WARNING:luo.carry_closeness:有 1 人不在现在的群里，旧分数先留着，下次启动再看。'])
                self.assertEqual(emoji_library._load(self.file)['affinity'], {'90102':dict(score=80,locked=False)})
                self.assertEqual([row[1:4] for row in self.rows()], [('90101',NOW,.42)])
        emoji_library._write(self.directory/'roster.json', json.dumps(dict(bot=BOT,rooms={ROOMS[1]:dict(members={'90102':{}})})).encode())
        self.carry(NOW + DAY)
        self.assertEqual(emoji_library._load(self.file)['affinity'],{})
        self.assertEqual([row[1:3] for row in self.rows()], [('90101',NOW),('90102',NOW + DAY)])

    def test_unreadable_contacts_do_not_cost_the_preferences(self):
        rel = relationships.Relationships(self.home,BOT,OWNER,ROOMS)
        rel.set(ROOMS[0],'90101','示例称呼','plain')
        self.file.write_bytes(b'{')
        rel = relationships.Relationships(self.home,BOT,OWNER,ROOMS)
        self.assertIsNone(rel.guard)
        rel.set(ROOMS[0],'90102','','playful')
        rel = relationships.Relationships(self.home,BOT,OWNER,ROOMS)
        self.assertEqual(rel.preferences(ROOMS[0],'90101'),dict(address='示例称呼',style='plain'))

    def test_other_fields_and_released_reader(self):
        self.scores({'90101':100})
        self.handle('90101')
        self.carry()
        doc = emoji_library._load(self.file)
        self.assertEqual(doc['affinity'], {})  # Released constructor uses a required key.
        self.assertEqual(doc, {**self.doc, 'affinity':{}})
        state = self.rows(), self.file.lstat(), self.file.read_bytes()
        self.carry(NOW + 10*DAY)
        self.assertEqual((self.rows(),self.file.lstat().st_ino,self.file.read_bytes()),
                         (state[0],state[1].st_ino,state[2]))

    def test_crash_after_commit_retries_only_file_write(self):
        self.scores({'90101':100})
        self.handle('90101')
        original = self.file.read_bytes()

        def crash(*_):
            with closing(sqlite3.connect(self.chat)) as reader:
                self.assertEqual(rhythm.closeness(reader,'90101',NOW), .9)
            raise SystemExit

        with patch.object(emoji_library,'_write',side_effect=crash), self.assertRaises(SystemExit):
            self.carry()
        self.assertEqual(self.file.read_bytes(),original)
        committed = self.rows()
        with closing(sqlite3.connect(self.chat)) as reopened:
            carry_closeness.run(reopened,self.home,BOT,OWNER,ROOMS,NOW + 60*DAY)
        self.assertEqual(self.rows(),committed)
        self.assertEqual(rhythm.closeness(self.db,'90101',NOW + 60*DAY), .45)
        self.assertEqual(emoji_library._load(self.file)['affinity'],{})

    def test_file_failure_logs_once_and_leaves_bytes_unchanged(self):
        self.scores({'90101':20})
        self.handle('90101')
        original = self.file.read_bytes()
        with patch.object(emoji_library,'_write',side_effect=OSError('合成错误细节')), \
                self.assertLogs(carry_closeness.__name__,level='WARNING') as log:
            self.carry()
        self.assertEqual(log.output, ['WARNING:luo.carry_closeness:亲密度迁移未完成，下次启动时重试。'])
        self.assertEqual(self.file.read_bytes(),original)
        self.carry(NOW + DAY)
        self.assertEqual(self.rows()[0][2],NOW)
        self.assertEqual(emoji_library._load(self.file)['affinity'],{})

    def test_sql_failure_rolls_back_all_rows_and_leaves_file(self):
        self.scores({'90101':20,'90102':50})
        self.handle('90101')
        self.handle('90102')
        with self.db:
            rhythm._schema(self.db)
            self.db.execute('''CREATE TRIGGER fixture_failure BEFORE INSERT ON rhythm_person
                WHEN (SELECT count(*) FROM rhythm_person)>0
                BEGIN SELECT RAISE(ABORT,'fixture'); END''')
        original = self.file.read_bytes()
        with self.assertLogs(carry_closeness.__name__,level='WARNING') as log:
            self.carry()
        self.assertEqual(len(log.records),1)
        self.assertEqual(self.file.read_bytes(),original)
        self.assertEqual(self.rows(),[])
        self.db.execute('DROP TRIGGER fixture_failure')
        self.carry(NOW + DAY)
        self.assertEqual([row[2] for row in self.rows()],[NOW + DAY]*2)
        self.assertEqual(emoji_library._load(self.file)['affinity'],{})

    def test_missing_empty_and_wrong_binding_are_noops(self):
        schema = self.db.execute('SELECT name FROM sqlite_master').fetchall()
        self.carry()
        self.assertFalse(self.file.exists())
        for binding, scores in [({}, {}), ({'bot':'99990'},{'90101':100}),
                               ({'owner':'99991'},{'90101':100})]:
            with self.subTest(binding=binding):
                self.doc.update(bot=BOT,owner=OWNER)
                self.doc.update(binding)
                self.scores(scores)
                original = (self.file.lstat().st_ino,self.file.read_bytes())
                self.carry()
                self.assertEqual((self.file.lstat().st_ino,self.file.read_bytes()),original)
        self.assertEqual(self.db.execute('SELECT name FROM sqlite_master').fetchall(),schema)

    def test_studio_pins_rewritten_binding_and_allows_private_chat(self):
        self.scores({'90101':50})
        self.handle('90101')
        plan = dict(bot=BOT, owner=OWNER, rooms=ROOMS, provider={'lane':'offline'}, url='', access='')
        self.enterContext(patch.object(studio.liveconfig,'load',return_value=('ready',plan)))
        self.enterContext(patch.object(studio.liveconfig,'exists_unchanged',return_value=True))
        self.enterContext(patch.object(studio.onebot,'OneBot'))
        self.enterContext(patch.object(studio.threading.Thread,'start'))
        self.enterContext(patch.object(studio.threading.Thread,'join'))
        self.enterContext(patch.object(studio.Studio,'_open_dev'))
        self.enterContext(patch.object(studio.time,'time',return_value=NOW))
        app = studio.Studio(self.home)
        self.addCleanup(app.shutdown)
        app.transport.connected = True
        self.assertEqual(emoji_library._load(self.file)['affinity'],{})
        self.assertEqual(app.directory.relations.guard,app.directory.relations.stamp())
        self.assertTrue(app.private_allowed('90101'))
        self.assertEqual(set(app.inbox.contacts['90101']),{'name','avatar'})
        self.assertEqual(app.inbox._mood('90101'),'很熟')
        emoji_library._write(self.file,self.file.read_bytes())
        self.assertFalse(app.private_allowed('90101'))

    def test_preferences_keep_plain_and_gate_playful(self):
        rel = relationships.Relationships(self.home,BOT,OWNER,ROOMS)
        def state(value):
            return dict(available=True,emotion='平静',tone='自然些。',sticker='得意',familiarity=value,address='')
        rel.set(ROOMS[0],'90101','示例称呼','plain')
        plain = state(.7)
        rel.tone(ROOMS[0],'90101',plain)
        self.assertEqual((plain['address'],plain['sticker']),('示例称呼',''))
        self.assertTrue(plain['tone'].endswith('说得直接些，尊重距离，不调侃、不追问。'))
        rel.set(ROOMS[0],'90101','','playful')
        for value, allowed in [(.349,False), (rhythm.KNOWN,True)]:
            playful = state(value)
            rel.tone(ROOMS[0],'90101',playful)
            self.assertEqual('气氛轻松时可以打趣。' in playful['tone'],allowed)

    def test_read_helpers_without_table_or_stamp_and_with_decay(self):
        self.assertIsNone(rhythm.closeness(self.db,'90101',NOW))
        self.assertEqual(rhythm.closeness_by_room(self.db,ROOMS,NOW),{})
        self.assertIsNone(self.db.execute("SELECT 1 FROM sqlite_master WHERE name='rhythm_person'").fetchone())
        rhythm.set_preferences(self.db,ROOMS[0],'90101',style='plain')
        self.assertIsNone(rhythm.closeness(self.db,'90101',NOW,ROOMS[0]))
        self.db.executemany('INSERT INTO rhythm_person(room,member,stamp,familiar) VALUES(?,?,?,?)', [
            (ROOMS[1],'90101',NOW - 60*DAY,.8), (ROOMS[0],'90102',NOW,0), (ROOMS[0],'90103',NOW,.12),
        ])
        self.assertEqual(rhythm.closeness(self.db,'90101',NOW),.4)
        self.assertEqual(rhythm.closeness(self.db,'90102',NOW,ROOMS[0]),0)
        self.assertEqual(rhythm.closeness_by_room(self.db,ROOMS[:1],NOW),{(ROOMS[0],'90102'):0,(ROOMS[0],'90103'):.12})
        for value, label in [(None,''), (0,''), (.2,'有过接触'), (.35,'常聊'), (.6,'很熟')]:
            self.assertEqual(rhythm.closeness_label(value),label)
