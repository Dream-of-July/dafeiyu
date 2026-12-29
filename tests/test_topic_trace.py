"""Only temporary synthetic SQLite databases. No services or model."""
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import time
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parent.parent))
from luo import biography, directory, memory

class Trace(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        home=Path(self.tmp.name)
        (home/'directory').mkdir(mode=0o700)
        self.path=home/'directory/search.sqlite'
        self.now=int(time.time())-5
        # Two entries of the same day must stay in one day at any hour (UTC+8).
        since=(self.now+8*3600)%86400
        if since<3600:
            self.now-=since+1
        self.db=db=sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        memory.init(db,'900')
        biography.init(db)
        directory.init(db)
        self.people=directory.Directory(home,'900',['r','s'],'owner')
        self.people.roster={'r':{'members':{'a':{'name':'甲'},'b':{'name':'乙'},'c':{'name':'丙'},'d':{'name':'丁'}}},
                            's':{'members':{'a':{'name':'甲'}}}}
        self.peer=memory.handle(db,'r','a')
        self.other=memory.handle(db,'r','b')
        self.foreign=memory.handle(db,'s','a')
        with sqlite3.connect(self.path) as archive:
            archive.execute('CREATE TABLE source(bot TEXT)')
            archive.execute("INSERT INTO source VALUES('900')")
            archive.execute('CREATE TABLE archive(room TEXT,uid TEXT,mid TEXT,ts INTEGER,body TEXT)')
        archive.close()
        self.path.chmod(0o600)

    def add(self,mid,age,text,peer=None,room='r'):
        self.db.execute('INSERT INTO lines VALUES(NULL,?,?,?,?,?,?,?,?)',
            (room,mid,peer or self.peer,text,self.now-age,'s','human','direct'))

    def archive(self,items):
        db=sqlite3.connect(self.path)
        with db:
            db.executemany('INSERT INTO archive VALUES(?,?,?,?,?)',
                [(room,uid,mid,self.now-age,text) for room,uid,mid,age,text in items])
        db.close()

    def member(self):
        return self.people.member(self.db,'r',self.peer)

    def test_recent_keyword_and_isolation(self):
        self.add('1',60,'昨天用相机练习')
        self.add('other',20,'喜欢音乐',self.other)
        self.add('2',180,'昨天学摄影')
        self.add('3',60,'摄影练习',self.foreign,'s')
        self.archive([('r','a','4',86400*3,'今天练习摄影'),
            ('r','a','1',86400*4,'拍照重复记录'),
            ('r','a','5',61*86400,'今天学修图'),
            ('r','a','6',-5000,'绘画新作品'),
            ('r','b','7',86400*2,'今天写代码'),
            ('s','a','8',86400*6,'今天用相机'),
            ('s','a','9',86400*7,'音乐新专辑')])
        data=self.member()
        self.assertEqual(data['topics'],[{'label':'摄影','keyword':'相机','ts':self.now-60,'days':2}])
        found=self.people.search(self.db,'r',self.peer,data['topics'][0]['keyword'],0)
        self.assertEqual(found['items'][0]['ts'],data['topics'][0]['ts'])
        self.assertIn('memories',data)
        self.assertIn('biography',data)

    def test_archive_only_speaker_and_bot_scope(self):
        self.archive([('r','c','1',100,'我爱玩游戏'),('r','c','2',86400+100,'玩原神'),
                      ('r','900','3',500,'QQ'),('r','c','4',40,'单一提及的演唱会')])
        handle=self.people._people(self.db,'r')[1]['c']
        data=self.people.member(self.db,'r',handle)
        self.assertEqual([t['label'] for t in data['topics']],['游戏'])
        with sqlite3.connect(self.path) as db:
            db.execute("UPDATE source SET bot='901'")
        db.close()
        self.assertFalse(self.people.member(self.db,'r',handle)['topics'])

    def test_recalled_archive_rows_are_absent_from_search_and_topics(self):
        self.add('21',60,'摄影练习')
        self.archive([('r','a','21',60,'摄影练习'),('r','a','22',86400+60,'摄影相机'),
                      ('r','a','23',120,'摄影作品'),('s','a','21',60,'摄影异群')])
        for mid in ('21','22','23'):
            memory.withdraw(self.db,'r',mid,self.now)
        self.assertEqual(self.people.search(self.db,'r',self.peer,'摄影',0)['total'],0)
        self.assertEqual(self.people.search(self.db,'r','','摄影',0)['items'],[])
        self.assertEqual(self.member()['topics'],[])
        self.assertEqual(self.people.search(self.db,'s',self.foreign,'摄影',0)['total'],1)

    def test_recalled_archive_rows_do_not_count_against_topic_limit(self):
        self.archive([('r','a','keep1',1000,'摄影相机'),('r','a','keep2',86400+1000,'摄影练习')]
                     + [('r','a',f'gone{i}',i+1,'游戏') for i in range(500)])
        self.db.executemany('INSERT INTO withdrawn VALUES(?,?,?)',
                            [('r',f'gone{i}',self.now) for i in range(500)])
        self.assertEqual([t['label'] for t in self.member()['topics']],['摄影'])

    def test_cap_and_sensitive(self):
        self.archive([('r','a','o1',10000,'书单'),('r','a','o2',86400+10000,'小说')])
        for i in range(500):
            self.add(str(i),i,'无关内容')
        self.assertFalse(self.member()['topics'])
        for i in range(4):
            self.add('secret'+str(i),20+i,'账号 88888888 密码 abc，摄影和设计')
            self.add('a'+str(i),30+i,'https://example.invalid/游戏?token=abc')
            self.add('b'+str(i),40+i,'[CQ:at,qq=7777777] 音乐')
        self.assertFalse(self.member()['topics'])

    def test_top_four(self):
        for i in range(4):
            self.add('post'+str(i),30+i*86400,'游戏 摄影 音乐 画画 编程 电脑 Python')
        items=self.member()['topics']
        self.assertEqual(len(items),4)
        self.assertTrue(all(set(x)=={'label','keyword','ts','days'} for x in items))
        self.assertEqual(len({x['label'] for x in items}),4)
        self.assertTrue(all(x['days']==4 for x in items))

    def test_single_bio_query(self):
        biography.observe(self.db,'r','a','a1','我喜欢摄影',self.now)
        biography.observe(self.db,'s','b','b1','我喜欢摄影',self.now)
        biography.observe(self.db,'r','b','b2','我最近在加班',self.now-90*86400)
        biography.observe(self.db,'r','c','c1','我是程序员',self.now)
        p=biography.profile(self.db,'r','c',self.now)
        biography.forget(self.db,'r','c',p['background'][0]['id'])
        sql=[]
        self.db.set_trace_callback(sql.append)
        snap={'lines':[]}
        self.people.enrich(self.db,'r',snap)
        flags={x['name']:x['hasBio'] for x in snap['members']}
        self.assertEqual(flags,{'甲':True,'乙':False,'丙':False,'丁':False})
        self.assertEqual(sum('from biography' in s.lower() for s in sql),1)

if __name__=='__main__':
    unittest.main()
