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


def gif(c):
    frame=b'\x21\xf9\x04\x00\x0a\x00\x00\x00'+b'\x2c'+struct.pack('<4HB',0,0,1,1,0)+b'\x02\x02\x44\x01\x00'
    return b'GIF89a'+struct.pack('<2H3B',1,1,0x80,0,0)+bytes([0,0,0,c,c,c])+frame*2+b'\x3b'


def good(_):
    return dict(safe=True,no_person=True,no_sensitive=True,sticker=True,intent='无语')


class Checks(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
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

    def files(self):
        return {p.name for p in self.gallery.root.iterdir()}-{'catalog.json'}

    def test_the_last_group_that_removes_a_sticker_takes_its_files_along(self):
        self.gallery.doc.update(collect=['10','30'],autoRooms=['10','30'],protected=[]);self.gallery._save();self.reload()
        # Two animations with one first picture.
        one,two=gif(1),gif(2)
        still=png(9)
        with patch.object(lib.preview_image,'moments',return_value=''),patch.object(lib.preview_image,'preview',return_value=still):
            key,=self.observe(data=one,reviewer=good)
            other,=self.observe(data=two,reviewer=good)
            self.assertEqual(self.observe('30',data=one,reviewer=good),[key])
            shared='still-'+hashlib.sha256(still).hexdigest()+'.png'
            names={k:hashlib.sha256(d).hexdigest()+'.gif' for k,d in ((key,one),(other,two))}
            self.assertEqual(self.files(),{*names.values(),shared})
            self.gallery.review('10',key,'removed')
            self.assertEqual(self.files(),{*names.values(),shared})
            self.assertTrue(self.gallery.resolve(key,'30'))
            self.gallery.review('30',key,'removed')
            self.assertEqual(self.files(),{names[other],shared})
            self.assertTrue(self.gallery.resolve(other,'10'))
            self.reload()
            self.assertEqual(self.gallery.page('10')['total'],1)
            # A group that never had it may still collect it, looks at it anew and can send it.
            self.gallery.doc.update(collect=['10','20','30'],autoRooms=['10','20','30']);self.gallery._save();self.reload()
            self.assertFalse(self.observe('10',data=one))
            seen=[]
            self.assertEqual(self.observe('20',data=one,reviewer=lambda uri:seen.append(uri) or good(uri)),[key])
            self.assertEqual(len(seen),1)
            self.assertTrue(self.gallery.resolve(key,'20'))
            self.gallery.review('20',key,'removed')
            self.gallery.review('10',other,'removed')
        self.assertEqual(self.files(),set())
        self.assertEqual(self.gallery._size(),0)

    def test_a_refused_sticker_stays_refused_after_its_removal(self):
        self.gallery.doc.update(collect=['10','30'],autoRooms=['10','30'],protected=[]);self.gallery._save();self.reload()
        key,=self.observe(reviewer=lambda uri:{**good(uri),'safe':False})
        self.gallery.review('10',key,'removed')
        self.observe('30',reviewer=lambda uri:self.fail('asked again'))
        self.assertFalse(self.gallery.resolve(key,'30'))
        self.assertEqual(self.gallery.stats('30')['locked'],1)

    def test_a_missing_file_is_written_again(self):
        self.gallery.doc.update(collect=['10','30'],protected=[]);self.gallery._save();self.reload()
        key,=self.observe()
        for name in self.files():(self.gallery.root/name).unlink()
        self.observe('30')
        self.assertTrue(self.gallery.preview('30',key))

    def test_a_removal_that_was_not_saved_keeps_the_file(self):
        key,=self.observe()
        with patch.object(self.gallery,'_save',side_effect=OSError),self.assertRaises(OSError):
            self.gallery.review('10',key,'removed')
        self.assertTrue(self.gallery.preview('10',key))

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
