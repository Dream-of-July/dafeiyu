import test_emoji_library as album
png=album.png
from luo import directory,memory,live,group_memory,qq_media,qq,engine,onebot,turns
from unittest import TestCase
import unittest,sqlite3,time,base64,hashlib
class More(TestCase):
    def test_cq(self):
        c=album.Checks()
        c.setUp()
        try:
            part,=qq._cq('[CQ:image,file=base64://'+base64.b64encode(png()).decode()+',sub_type=1]')
            data=base64.b64decode(qq._image_uri(part['data'],'10',None).split(',',1)[1])
            self.assertEqual(data,png())
            key=c.gallery.keep('group:10',data,'举手',1)
            self.assertTrue(key and c.gallery.resolve(key))
        finally:c.doCleanups()
    def test_only_qq(self):
        for bad in ('file:///etc/file','http://127.0.0.1/download','https://gchat.qpic.cn.bad.net/gchatpic_new/a','https://multimedia.nt.qq.com.cn@other.invalid/download','https://multimedia.nt.qq.com.cn:443/download','https://gchat.qpic.cn/other'):
            self.assertFalse(qq_media.target(bad))
        self.assertTrue(qq_media.target('https://gchat.qpic.cn/gchatpic_new/a'))
        self.assertTrue(qq_media.target('https://multimedia.nt.qq.com.cn/download?appid=abc'))
    def test_lookup(self):
        c=album.Checks()
        c.setUp()
        try:
            db=c.db;live._init(db,'900');directory.init(db)
            m=directory.Directory(c.home,'900',c.rooms,'100')
            m.roster={'10':{'name':'test','members':{'101':{},'100':{}}}}
            sp=memory.handle(db,'10','100')
            profile=m.member(db,'10',sp)
            self.assertTrue(profile['is_july'])
            self.assertEqual(profile['affinity'],dict(score=None,label=''))
            from luo import rhythm
            rhythm.interact(db,'10','100',int(time.time()),'warmth')
            affinity=m.member(db,'10',sp)['affinity']
            self.assertGreater(affinity['score'],0)
            self.assertEqual(affinity['label'],'有过接触')
            with self.assertRaises(ValueError):m.member(db,'20',sp)
            d={'lines':[]}
            m.enrich(db,'10',d)
            self.assertEqual(m.member(db,'10',d['members'][0]['speaker'])['memories'],[])
            img=qq._image_uri({'base64':base64.b64encode(png()).decode()},'10',None)
            directory.remember(db,'10','1',int(time.time()),[img])
            d['lines']=[dict(mid='1',side='human',kind='join',speaker=sp,ts=int(time.time()),body='[原图1]')]
            m.enrich(db,'10',d)
            link=d['lines'][0]['images'][0]
            self.assertEqual(m.media(db,None,link[7:]),(png(),'image/png'))
            self.assertFalse(directory.quoted(db,'20','1'))
            with self.assertRaises(KeyError):m.media(db,None,'x'*64)
        finally:c.doCleanups()
    def test_burst(self):
        self.assertTrue(turns.busy_room([{'side':'self','ts':12}]*8,100))
        self.assertFalse(turns.busy_room([{'side':'self','ts':12}]*7,100))
        self.assertFalse(turns.busy_room([{'side':'self','ts':12}]*8,135))
    def test_stale(self):
        self.assertTrue(live.outdated(7))
        self.assertFalse(live.outdated(6))
if __name__=='__main__':unittest.main()
