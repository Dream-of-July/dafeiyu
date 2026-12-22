import json, sqlite3, sys, tempfile, unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch
from zoneinfo import ZoneInfo
sys.path.insert(0,str(Path(__file__).resolve().parent.parent))
from luo import room_context as rc, memory
import prepare_room_context as prep

class Room(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.dir=Path(self.temp.name)
        db=self.db=sqlite3.connect(self.dir/'chat-12345.sqlite')
        self.addCleanup(db.close)
        memory.init(db,'12345')
        self.room='11111'
        self.peer=memory.handle(db,self.room,'88888')
        self.zone='Asia/Shanghai'
        self.now=t=int(datetime(2026,12,19,0,10,tzinfo=ZoneInfo(self.zone)).timestamp())
        for room,mid,age,who in [('11111','1',800,'p1'),('11111','2',200,'p1'),('11111','3',100,'self'),('22222','1',10,'p1')]:
            db.execute('INSERT INTO lines VALUES(NULL,?,?,?,?,?,?,?,?)',
                (room,mid,who,'原文禁止外传',t-age,'s','self' if who=='self' else 'human','direct'))
        for room,peer,age,topic,open_ in [('11111','p1',200,'旧问题','昨天'),('11111','p1',150,'旧问题',''),('11111','p1',100,'音乐','后来呢'),('11111','p2',50,'摄影','明天'),('22222','p1',25,'跨群','禁止')]:
            db.execute('INSERT INTO notes VALUES(NULL,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                (room,'thread',peer,t-age,str(age),'',topic,'','','',open_,'','answer'))
        db.commit()
        db.execute('PRAGMA query_only=ON')
        for room,amount in [('11111',30),('22222',2),('33333',3)]:
            doc=dict(group_id=room,build_date='2026-12-13',lines=['原文禁止外传'],
                reply_shapes=dict(schema_version=1,counts={'tiny_reaction':amount,'asks_back':1},total=amount+1))
            (self.dir/(room+'.json')).write_text(json.dumps(doc))
        data=prep.compile_shapes(self.dir,'12345',['11111','22222','33333'])
        prep.publish(self.dir,data)
        self.assertNotIn('原文禁止外传',json.dumps(data,ensure_ascii=False))

    def test_today_and_pending(self):
        digest=rc.digest(self.db,self.room,self.now,self.zone)
        self.assertTrue(all(set(x)=={'title','text','ts'} for x in digest))
        self.assertIn('群友 1 条',str(digest))
        self.assertIn('音乐',str(digest))
        self.assertIn('摄影',str(digest))
        self.assertIn('31',str(digest))
        self.assertNotIn('旧问题',str(digest))
        self.assertNotIn('跨群',str(digest))
        self.assertNotIn('原文禁止外传',str(digest))

    def test_user(self):
        with patch.object(rc.group_memory,'_read',return_value=({'answered':3,'last':self.now-900},[],[])):
            ctx=rc.context(self.db,self.room,'p1',self.now,self.zone)
        self.assertIn('音乐',str(ctx))
        self.assertNotIn('后来呢',str(ctx))
        self.assertNotIn('摄影',str(ctx))
        self.assertIn('3',str(ctx))
        self.assertIn('简短回应',str(ctx))
        self.assertNotIn('原文禁止外传',str(ctx))
        self.assertLess(len(str(ctx)),350)
        self.assertNotIn('简短回应',str(rc.context(self.db,'22222','p1',self.now,self.zone)))

    def test_missing(self):
        (self.dir/rc.NAME).write_text('{}')
        with patch.object(rc.group_memory,'_read',return_value=({'answered':0,'last':self.now-900},[],[])):
            ctx=rc.context(self.db,self.room,'p1',self.now,self.zone)
        self.assertNotIn('简短回应',str(ctx))
        self.assertNotIn('历史互动',str(ctx))
        self.assertEqual(rc.digest(self.db,'unknown',self.now,self.zone),[])

    def test_no_peer_and_protected_file(self):
        self.assertNotIn('这位群友有待续记录',rc.context(self.db,self.room,None,self.now,self.zone))
        target=self.dir/rc.NAME
        record=target.read_bytes()
        with self.assertRaises(FileExistsError):
            prep.publish(self.dir,{'invalid':'test'})
        self.assertEqual(record,target.read_bytes())

    def test_mismatched_card(self):
        path=self.dir/'11111.json'
        x=json.loads(path.read_text())
        x['group_id']='22222'
        path.write_text(json.dumps(x))
        with self.assertRaises(ValueError):
            prep.compile_shapes(self.dir,'12345',['11111','22222','33333'])

if __name__=='__main__':
    unittest.main()
