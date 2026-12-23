"""Temporary-only offline checks. No generated test event reaches a service."""
from pathlib import Path
import base64,hashlib,os,sqlite3,struct,sys,tempfile,unittest,zlib
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parent.parent))
from private_permissions import assert_private_file
from luo import emoji_library as lib,qq
from import_emoji import components,intent_for,disposition


def png(c=0):
    def chunk(kind,data):
        return struct.pack('!I',len(data))+kind+data+struct.pack('!I',zlib.crc32(kind+data))
    return (b'\x89PNG\r\n\x1a\n'+chunk(b'IHDR',struct.pack('!IIBBBBB',1,1,8,2,0,0,0))
            +chunk(b'IDAT',zlib.compress(bytes([0,c,c,c])))+chunk(b'IEND',b''))


def good(_):
    return dict(safe=True,no_person=True,no_sensitive=True,sticker=True,intent='无语')


class Checks(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parent)
        self.addCleanup(self.temp.cleanup)
        self.home=Path(self.temp.name)
        self.db=sqlite3.connect(':memory:')
        self.addCleanup(self.db.close)
        self.bot='900'
        self.rooms=['10','20','30']
        self.gallery=lib.Library(self.home,self.bot,self.rooms)
        self.gallery.doc.update(collect=['10','20'],protected=['20'])
        self.gallery._save()
        self.reload()

    def reload(self):
        self.gallery=lib.Library(self.home,self.bot,self.rooms)

    def observe(self,room='10',kind='image',sub='1',data=None,reviewer=None,**kw):
        data=png() if data is None else data
        part=dict(type=kind,data={'file':'base64://'+base64.b64encode(data).decode(),'sub_type':sub})
        raw={'self_id':self.bot,'post_type':'message','message_type':'group','group_id':room,'user_id':'111',
             'message_id':'330','message':[part]}
        m=qq.parse(raw,self.bot,self.db)
        raw.update(kw)
        return self.gallery.observe(raw,m,100,reviewer)

    def test_only_top_level_authorised(self):
        self.assertFalse(self.observe(room='30'))
        self.assertFalse(self.observe(sub='0'))
        self.assertFalse(self.observe(sub='4'))
        self.assertFalse(self.observe(sub='9'))
        self.assertFalse(self.observe(sub=''))
        self.assertFalse(self.observe(post_type='message_sent'))
        self.assertFalse(self.observe(user_id=self.bot))
        self.assertFalse(self.observe(message_type='private'))
        self.assertFalse(self.observe(message=[{'type':'forward'}]))
        self.assertFalse(self.observe(data=b'junk'))
        self.assertEqual(self.gallery.stats()['total'],0)

    def test_approval_and_receipt(self):
        key,=self.observe()
        self.assertFalse(self.gallery.resolve(key,'10'))
        self.assertTrue(self.gallery.preview('10',key).startswith('data:image/png'))
        self.assertEqual(self.gallery.page('10','auto')['total'],1)
        self.assertTrue(self.gallery.auto_review('10',key,good)['usable'])
        self.reload()
        self.assertFalse(self.gallery.resolve(key))
        self.assertFalse(self.gallery.resolve(key,'20'))
        with self.assertRaises(ValueError): self.gallery.preview('20',key)
        self.assertEqual(self.gallery.offer(self.db,'10','无语',200)[0]['id'],key)
        self.assertFalse(self.gallery.offer(self.db,'10','困',200))
        self.gallery.used(self.db,'10',key,210)
        self.assertFalse(self.gallery.offer(self.db,'10','无语',220))
        self.assertTrue(self.gallery.offer(self.db,'10','无语',90000))
        self.gallery.review('10',key,'disabled')
        self.reload()
        self.assertFalse(self.gallery.resolve(key,'10'))
        self.assertFalse(self.observe())
        self.assertEqual(self.gallery.stats('10')['disabled'],1)
        self.assertFalse(self.gallery.page('10','auto')['total'])
        with self.assertRaises(ValueError):self.gallery.review('10',key,'approved','')
        self.assertTrue(self.gallery.review('10',key,'approved','困')['usable'])

    def test_no_retry_wrong_review(self):
        key,=self.observe()
        def unsafe(uri):return {**good(uri),'no_sensitive':False}
        self.assertFalse(self.gallery.auto_review('10',key,unsafe)['usable'])
        self.assertEqual(self.gallery.page('10','auto')['total'],0)
        self.assertFalse(self.gallery.auto_review('10',key,good)['usable'])

    def test_locked(self):
        key,=self.observe('20')
        self.assertFalse(self.gallery.auto_review('20',key,good)['usable'])
        with self.assertRaises(ValueError):self.gallery.review('20',key,'approved','困')
        self.assertEqual(self.gallery.stats('20')['locked'],1)
        self.assertEqual(self.gallery.stats('10')['total'],0)
        self.assertEqual(self.observe('10',reviewer=good),[key])
        self.assertTrue(self.gallery.resolve(key,'10'))
        self.assertFalse(self.gallery.resolve(key,'20'))

    def test_existing_inactive(self):
        self.gallery.doc.update(blocked=[hashlib.sha256(png()).hexdigest()])
        self.gallery._save();self.reload()
        self.assertFalse(self.observe())
        self.assertFalse(self.gallery.stats()['total'])

    def test_guarded_by_digest(self):
        key,=self.observe(reviewer=good)
        h=self.gallery._keys[key]
        p=self.gallery.root/self.gallery.doc['entries'][h]['file']
        assert_private_file(self, p)
        p.write_bytes(png(1))
        self.assertFalse(self.gallery.resolve(key,'10'))
        self.assertFalse(self.gallery.offer(self.db,'10','无语',200))
        p.unlink()
        p.symlink_to(self.gallery.catalog)
        self.assertFalse(self.gallery.preview('10',key))

    def test_concurrent_disable(self):
        key,=self.observe()
        def disable(uri):
            self.gallery.review('10',key,'disabled')
            return good(uri)
        self.assertFalse(self.gallery.auto_review('10',key,disable)['usable'])
        self.assertEqual(self.gallery.stats()['disabled'],1)

    def test_removing_makes_room_in_a_full_album(self):
        for limit in (dict(_LIMIT=2),dict(_BYTES=len(png(1))+len(png(2)))):
            with self.subTest(limit=limit),patch.multiple(lib,**limit):
                self.gallery.doc['entries'].clear()
                self.gallery._save()
                first,=self.observe(data=png(1))
                second,=self.observe(data=png(2))
                self.assertFalse(self.observe(data=png(3)))
                self.gallery.review('10',first,'disabled')
                self.assertFalse(self.observe(data=png(3)))
                self.gallery.review('10',first,'removed')
                self.reload()
                self.assertFalse(self.observe(data=png(1)))
                self.assertTrue(self.observe(data=png(3)))
                self.assertFalse(self.observe(data=png(4)))
                self.assertTrue(self.gallery.preview('10',second))

    def test_strict_tags_and_provenance(self):
        self.assertEqual(intent_for('笑，得意'),'')
        self.assertEqual(intent_for('没有笑'),'')
        self.assertEqual(intent_for('打哈欠，困倦'),'困')
        d=b'a'*64
        part=b'\x82\xa4type\xa5emoji\xa4hash\xd9\x40'+d
        self.assertEqual(components(b'\x91'+part)[0][b'hash'],d)
        self.assertEqual(components(b'\x91'+part[:-2]),[])
        self.assertEqual(components(b'\x91'+part+b'\x00'),[])
        self.assertEqual(disposition({'id':'example','positive_hashes':['digest']},'digest','',{}),'deny')

if __name__=='__main__':
    unittest.main()
