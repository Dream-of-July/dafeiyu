"""Run locally with python3.12 -B, uses only fresh in-memory fixtures."""
from pathlib import Path
import json, sqlite3, sys, time, unittest
sys.path.insert(0,str(Path(__file__).resolve().parent.parent))
from luo import curiosity, live, memory, member_details

class Details(unittest.TestCase):
    def setUp(self):
        self.db = db = sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        live._init(db,'99')
        self.now = t = int(time.time())
        db.executemany('INSERT INTO handles VALUES(?,?,?)',
            [(1,'a','123456789'), (2,'a','44444444'), (3,'b','123456789')])
        for room, peer, text in [('a','p1','我喜欢日落'), ('b','p3','别群')]:
            self.add_line(room, '1', peer, text, t-25, 'direct')
            self.add_line(room, '2', 'self', '看夕阳', t-23, 'direct')
            db.execute('INSERT INTO notes VALUES(NULL,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                (room,'1',peer,t-23,'2','1','景色'+text,'看夕阳','傍晚好','','下次去哪里？','','answer'))
            db.execute("INSERT INTO live_turns(room,mid,ts,status,reason,out_id) VALUES(?, '1',?,'sent','direct','2')",(room,t-25))
        self.add_line('a','4','p2','历史 44444444',t-29,'history')
        self.add_line('a','5','self','历史机器人',t-28,'history')
        self.add_line('a','6','p1','我叫 123456789',t-10,'follow')
        db.execute("INSERT INTO live_turns(room,mid,ts,status,reason) VALUES('a','6',?,'failed','http_502')",(t-10,))
        db.execute("INSERT INTO rhythm_person(room,member,stamp,familiar,address,style) VALUES('a','123456789',?,0.8,'小艾','plain')",(t-10,))
        db.execute("INSERT INTO rhythm_person(room,member,stamp,familiar,address,style) VALUES('b','123456789',?,0.8,'别群','plain')",(t-10,))
        db.execute("INSERT INTO style_receipts VALUES('a','2','p1',?,1,'echo',?)",(t-23,t-10))

    def add_line(self, room, mid, speaker, text, ts, kind):
        self.db.execute('INSERT INTO lines VALUES(NULL,?,?,?,?,?,?,?,?)',
            (room,mid,speaker,text,ts,'1','self' if speaker=='self' else 'human',kind))

    def readonly(self):
        self.db.commit()
        self.db.execute("PRAGMA query_only=ON")

    def annotate(self):
        self.readonly()
        current={'room':'a','lines':memory.rows(self.db,"SELECT * FROM lines WHERE room='a'")}
        changes=self.db.total_changes
        self.assertIs(member_details.annotate(self.db,'a',current), current)
        self.assertEqual(changes,self.db.total_changes)
        result={line['mid']:' '.join(line['basis']) for line in current['lines']}
        for text in result.values():
            self.assertTrue(text)
            self.assertNotIn('别群',text)
            self.assertNotIn('123456789',text)
        return result

    def test_memories(self):
        curiosity._schema(self.db)
        self.db.execute("INSERT INTO curiosity_cards VALUES('a','p1','2',0,5,'detail',?,NULL,NULL)",(self.now-23,))
        self.readonly()
        profile=member_details.profile(self.db,'a','p1')
        self.assertEqual(profile['stats'],{'messages':2,'last':self.now-10})
        self.assertEqual(len(profile['recent']),2)
        self.assertEqual(profile['recent'][0]['ts'],self.now-10)
        self.assertNotIn('123456789',json.dumps(profile,ensure_ascii=False))
        text=json.dumps(profile['memories'],ensure_ascii=False)
        for expected in ('小艾','景色','我喜欢日落','重复旧话','原话','互动'):
            self.assertIn(expected,text)
        self.assertNotIn('别群',text)
        self.assertNotIn('历史',text)

    def test_imported_only_and_missing(self):
        self.readonly()
        for peer in ('','p3','p01','p١','self','p1 OR 1','123456789','p'+'9'*200):
            self.assertEqual(member_details.profile(self.db,'a',peer),
                    {'memories':[],'recent':[],'stats':{'messages':0,'last':0}})
        profile=member_details.profile(self.db,'a','p2')
        self.assertEqual(profile['memories'],[])
        self.assertEqual(profile['stats']['messages'],1)
        self.assertNotIn('44444444',str(profile['recent']))

    def test_sent_and_error(self):
        data=self.annotate()
        for mid in ('1','2'):
            self.assertIn('回执',data[mid])
            self.assertIn('景色',data[mid])
        self.assertIn('我喜欢日落',data['2'])
        self.assertIn('502',data['6'])
        self.assertIn('失败',data['6'])
        self.assertIn('导入',data['4'])
        self.assertIn('导入',data['5'])

    def test_looks_are_read_in_order_without_sorting_the_whole_log(self):
        from luo import evolution
        evolution.init(self.db)
        ran = []
        self.db.set_trace_callback(ran.append)
        member_details.looks(self.db, 'a')
        self.db.set_trace_callback(None)
        query = next(sql for sql in ran if 'FROM lookup_log' in sql)
        plan = ' '.join(row[-1] for row in self.db.execute('EXPLAIN QUERY PLAN ' + query))
        self.assertIn('lookup_log_room', plan)
        self.assertNotIn('TEMP B-TREE', plan)
        trim = self.db.execute('EXPLAIN QUERY PLAN DELETE FROM lookup_log WHERE ts<?', (1,)).fetchall()
        self.assertIn('lookup_log_time', trim[0][-1])

    def test_missing_and_unknown(self):
        self.db.execute("UPDATE live_turns SET status='unknown',reason='receipt_unknown',out_id='' WHERE room='a' AND mid='1'")
        self.add_line('a','8','self','无法匹配',self.now,'follow')
        data=self.annotate()
        self.assertNotIn('已发送',data['1'])
        self.assertIn('未确认',data['1'])
        self.assertNotIn('已发送',data['8'])

    def test_account_scope(self):
        self.db.execute("UPDATE notes SET peer='p2' WHERE room='a'")
        data=self.annotate()
        self.assertNotIn('我喜欢日落',data['2'])
        self.assertNotIn('景色',data['1'])
        self.assertNotIn('景色',str(member_details.profile(self.db,'a','p1')))
        self.assertNotIn('景色',str(member_details.profile(self.db,'a','p2')))

    def test_live_snapshot_share(self):
        from types import SimpleNamespace
        self.add_line('a','12','self','太阳',self.now,'share')
        self.db.execute('INSERT INTO notes VALUES(NULL,?,?,?,?,?,?,?,?,?,?,?,?,?)',
            ('a','share-662','',self.now,'12','','新发现','夕阳','傍晚好','','','','share'))
        self.db.execute("INSERT INTO live_turns(room,mid,ts,status,reason,out_id) VALUES('a','share:662',?,'sent','share','12')",(self.now,))
        self.readonly()
        process = live.Live.__new__(live.Live)
        process.reader = self.db
        process.app = SimpleNamespace(july='',settings={'timezone':'Asia/Shanghai'})
        process.summary = lambda room: {'room':room}
        snapshot = process.snapshot('a')
        member_details.annotate(self.db,'a',snapshot)
        line = snapshot['lines'][-1]
        self.assertEqual(line['mid'],'12')
        self.assertEqual(line['status'],'sent')
        self.assertIn('主动分享',str(line['basis']))
        self.assertIn('回执',str(line['basis']))
        self.assertNotIn('触发原话',str(line['basis']))

    def test_retained_memory_link(self):
        self.add_line('a','11','p1','明天呢？',self.now-7,'follow')
        self.add_line('a','12','self','好',self.now,'follow')
        self.db.execute('INSERT INTO notes VALUES(NULL,?,?,?,?,?,?,?,?,?,?,?,?,?)',
            ('a','1','p1',self.now,'12','11','下次见','一起去','','','','','extend'))
        self.db.execute("INSERT INTO live_turns(room,mid,ts,status,reason,out_id) VALUES('a','11',?,'sent','follow','12')",(self.now-7,))
        curiosity._schema(self.db)
        self.db.execute("INSERT INTO curiosity_cards VALUES('a','p1','2',0,5,'detail',?,?,'12')",(self.now-23,self.now))
        self.db.execute("INSERT INTO curiosity_cards VALUES('b','p3','2',0,5,'detail',?,?,'12')",(self.now-23,self.now))
        data = self.annotate()
        for mid in ('11','12'):
            self.assertIn('我喜欢日落',data[mid])
            self.assertIn('一起去',data[mid])

    def test_dont_expose_unwanted_material(self):
        self.db.execute("UPDATE notes SET revision='<think>hidden</think>原观点' WHERE room='a'")
        self.add_line('a','13','p1','user 11111-33333 https://example.test/?key=private_text',self.now,'listen')
        self.readonly()
        text = str(member_details.profile(self.db,'a','p1'))
        self.assertNotIn('hidden',text)
        self.assertNotIn('11111',text)
        self.assertNotIn('private_text',text)

if __name__=='__main__':
    unittest.main()
