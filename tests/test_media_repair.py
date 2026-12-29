import sqlite3,unittest,base64
from unittest.mock import patch
from luo import media_repair as repair, directory, memory, live
from test_emoji_library import png

class Media(unittest.TestCase):
    def setUp(self):
        self.db=sqlite3.connect(':memory:')
        self.addCleanup(self.db.close)
        live._init(self.db,'100')
        directory.init(self.db)
        self.now=1780290000
        self.uid='101'
        self.speaker=memory.handle(self.db,'10',self.uid)
        self.db.execute("INSERT INTO lines VALUES(NULL,'10','2',?,'[图片未读取]',?,'2','human','listen')",(self.speaker,self.now))
        self.db.execute("INSERT INTO live_turns(room,mid,ts,status) VALUES('10','2',?,'silent')",(self.now,))
        self.db.commit()
        self.data=dict(group_id=10,message_id=2,message_type='group',sender={'user_id':101},time=self.now,message=[
            dict(type='image',data=dict(url='https://gchat.qpic.cn/gchatpic_new/x'))])
        self.item=('10','2','101',self.now,1)
    def test_validate(self):
        for bad in (dict(group_id=3),dict(message_id=3),dict(message_type='private'),dict(time=self.now-600),
                    dict(sender={'user_id':999}),dict(user_id=3),dict(self_id=9),dict(message=[]),
                    dict(message=[dict(type='image',data=dict(url='http://127.0.0.1/x'))])):
            self.assertFalse(repair.references(dict(self.data,**bad),'100',self.item))
        self.assertEqual(repair.references(self.data,'100',self.item),[('gchat.qpic.cn','/gchatpic_new/x')])
    def test_four_missing_images_repair_only_first_three(self):
        self.db.execute("UPDATE lines SET body=? WHERE mid='2'", (repair.MARK*4,))
        self.db.commit()
        item = ('10', '2', '101', self.now, 4)
        self.data['message'] = [dict(type='image', data=dict(url='https://gchat.qpic.cn/gchatpic_new/'+str(i)))
                                for i in range(4)]
        self.assertEqual(repair.pending(self.db, '10', self.now+100), [item])
        self.assertFalse(repair.references(dict(self.data, message=self.data['message'][:3]), '100', item))
        with patch('luo.qq_media.load', return_value=png()) as load:
            self.assertTrue(repair.recover(self.db, '100', item, self.data, lambda: True))
            self.assertEqual(load.call_count, 3)
        self.assertEqual(self.db.execute('SELECT idx FROM display_media ORDER BY idx').fetchall(),
                         [(10,), (11,), (12,)])

    def test_scope(self):
        self.assertFalse(repair.pending(self.db,'20',self.now+100))
        self.assertFalse(repair.pending(self.db,'10',self.now+90000))
        self.assertEqual(repair.pending(self.db,'10',self.now+100),[self.item])
        with patch('luo.qq_media.load',return_value=png()):
            self.assertFalse(repair.recover(self.db,'100',self.item,self.data,lambda:False))
            self.assertTrue(repair.recover(self.db,'100',self.item,self.data,lambda:True))
            self.assertFalse(repair.recover(self.db,'100',self.item,self.data,lambda:True))
        self.assertEqual(self.db.execute("SELECT body FROM lines").fetchone()[0],'[图片未读取]')
        self.assertEqual(self.db.execute("SELECT body FROM display_media").fetchone()[0],png())
        self.assertFalse(repair.pending(self.db,'10',self.now+100))
        self.assertEqual(self.db.execute("SELECT status FROM live_turns").fetchone()[0],'silent')
        with patch('luo.directory.time.time',return_value=self.now+100):
            self.assertFalse(directory.quoted(self.db,'10','2'))
            from pathlib import Path
            import tempfile
            with tempfile.TemporaryDirectory() as home:
                view=directory.Directory(Path(home),'100',['10'],'101')
                line=dict(mid='2',speaker=self.speaker,kind='listen',side='human',ts=self.now,
                          body='[图片未读取]',basis=[])
                view.enrich(self.db,'10',dict(lines=[line]))
                self.assertEqual(line['body'],'')
                self.assertEqual(len(line['images']),1)
                self.assertEqual(view.media(self.db,None,line['images'][0][7:])[0],png())
    def test_repair_skips_ineligible_clips_before_the_candidate_limit(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from types import SimpleNamespace as NS
        from unittest.mock import Mock
        # The newest eight clips are cached, or recalled. The next ten exhaust
        # their attempts. The oldest still has to get a chance.
        with TemporaryDirectory() as home:
            path=Path(home)/'synthetic.db'
            disk=sqlite3.connect(path)
            try:
                self.db.backup(disk)
                disk.execute("DELETE FROM lines")
                disk.execute("DELETE FROM live_turns")
                for n in range(19):
                    stamp=self.now-100+n
                    disk.execute("INSERT INTO lines VALUES(NULL,'10',?,?,?,?,'s','human','live')",
                                 (str(100+n),self.speaker,'[视频]',stamp))
                    disk.execute("INSERT INTO live_turns(room,mid,ts,status) VALUES('10',?,?,'silent')",
                                 (str(100+n),stamp))
                disk.commit()
            finally:
                disk.close()
            asked=[]
            now=self.now
            def wait(_):
                nonlocal now
                now+=91
                return now>self.now+22*91
            app=NS(path=path, halt=NS(wait=wait,is_set=lambda:False),
                   manual={'mediaPaused':False}, rooms=['10'], live_allowed=lambda room:True,
                   transport=NS(connected=True,generation=1,thumbnail_message=lambda room,mid:asked.append(mid)),
                   live=NS(busy=lambda:False), directory=NS(recovered={}), bot='100',
                   timeline=NS(withdrawn=lambda room,uid,mid:mid=='118',
                               has_clip=lambda room,mid:int(mid)>=111))
            with patch.object(repair.time,'time',side_effect=lambda:now):
                repair.worker(app)
            self.assertEqual(asked,[str(i) for i in range(110,99,-1) for _ in range(2)])
            self.assertNotIn('118',asked)

    def test_thumbnail_is_a_read_and_has_no_other_action(self):
        from luo import onebot
        import threading,json
        halt=threading.Event()
        class Sock:
            def sendall(s,frame):
                n=frame[1]&127
                self.assertLess(n,126)
                self.assertTrue(frame[1]&128)
                mask=frame[2:6]
                msg=json.loads(bytes(v^mask[i%4] for i,v in enumerate(frame[6:])))
                self.assertEqual(msg['action'],'get_msg')
                self.assertEqual(msg['params'],{'message_id':2})
                self.assertEqual(msg['echo'],wire.thumbnail.echo)
                wire.thumbnail.result=self.data
                wire.thumbnail.ready.set()
        obj=object.__new__(onebot.OneBot)
        obj._current=wire=onebot._Wire(Sock(),halt)
        obj.halt=halt
        obj.rooms={'10'}
        self.assertIsNone(obj.thumbnail_message('20','2'))
        self.assertIsNone(obj.thumbnail_message('10','not-a-mid'))
        self.assertEqual(obj.thumbnail_message('10','2'),self.data)
        self.assertIsNone(wire.thumbnail)
