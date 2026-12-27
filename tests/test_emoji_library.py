"""Temporary-only offline checks. No generated test event reaches a service."""
from pathlib import Path
import hashlib,sqlite3,struct,sys,tempfile,unittest,zlib
from unittest.mock import patch
from types import SimpleNamespace as NS
from threading import Event
from copy import deepcopy

sys.path.insert(0,str(Path(__file__).resolve().parent.parent))
from private_permissions import assert_private_file
from luo import emoji_library as lib
from import_emoji import components,intent_for,disposition


def png(c=0):
    def chunk(kind,data):
        return struct.pack('!I',len(data))+kind+data+struct.pack('!I',zlib.crc32(kind+data))
    return (b'\x89PNG\r\n\x1a\n'+chunk(b'IHDR',struct.pack('!IIBBBBB',1,1,8,2,0,0,0))
            +chunk(b'IDAT',zlib.compress(bytes([0,c,c,c])))+chunk(b'IEND',b''))


def gif(c):
    frame=b'\x21\xf9\x04\x00\x0a\x00\x00\x00'+b'\x2c'+struct.pack('<4HB',0,0,1,1,0)+b'\x02\x02\x44\x01\x00'
    return b'GIF89a'+struct.pack('<2H3B',1,1,0x80,0,0)+bytes([0,0,0,c,c,c])+frame*2+b'\x3b'


def good(images):
    return {'图'+letter:'无语' for letter in 'ABCD'[:len(images)]}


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

    def pending(self,room='10',data=None,reviewer=None):
        """Seed a pre-upgrade record without going through today's keep path."""
        data=png() if data is None else data
        h=hashlib.sha256(data).hexdigest()
        key='s'+h[:16]
        name=lib._filename(data,h)
        lib._write(self.gallery.root/name,data)
        rec=self.gallery.doc['entries'].setdefault(h,dict(source='learned',file=name,size=len(data),groups={}))
        locked=room in self.gallery.protected and room not in self.gallery.enabled
        rec['groups'][room]=dict(state='pending',intent='',created=100,lock=locked,
                                 reason=lib._RESTRICT if locked else lib._PENDING,auto=not locked)
        self.gallery._save()
        if reviewer:self.batch(reviewer)
        return [key]

    def batch(self,reviewer=good):
        app=NS(album=self.gallery,controls=dict(collect=True,review=True),halt=Event(),stop=Event(),
               live=NS(_pending={},last_received=0),settings=dict(auto=True,tokens=250000,daily=120),
               transport=NS(connected=True),live_allowed=lambda r:True)
        def generate(system,payload,images,stamp):
            self.assertTrue(pool.guard())
            pool.before_attempt()
            return reviewer(images)
        pool=NS(client=NS(),usage=lambda now:dict(calls=0,charged_tokens=0),generate=generate,billed=0)
        lib.recognize_batch(app,lambda _:pool)

    def test_only_selected_rooms_and_valid_bytes(self):
        for room,data,note in [('40',png(),'图'),('10',b'junk','图'),('10',png(),' '),('10',png(),'图'*41)]:
            self.assertFalse(self.gallery.keep(room,data,note,100))
        self.assertEqual(self.gallery.stats()['total'],0)

    def test_approval_and_receipt(self):
        key,=self.pending()
        self.assertFalse(self.gallery.resolve(key,'10'))
        self.assertTrue(self.gallery.preview('10',key).startswith('data:image/png'))
        self.assertEqual(self.gallery.page('10','auto')['total'],1)
        self.batch()
        self.assertTrue(self.gallery.resolve(key,'10'))
        self.reload()
        self.assertFalse(self.gallery.resolve(key))
        self.assertTrue(self.gallery.resolve(key,'20'))
        self.assertTrue(self.gallery.preview('20',key))
        self.assertEqual(self.gallery.offer(self.db,'10','无语',200)[0]['id'],key)
        self.assertFalse(self.gallery.offer(self.db,'10','困',200))
        self.gallery.used(self.db,'10',key,210)
        self.assertFalse(self.gallery.offer(self.db,'10','无语',220))
        self.assertTrue(self.gallery.offer(self.db,'10','无语',90000))
        self.gallery.review('10',key,'disabled')
        self.reload()
        self.assertFalse(self.gallery.resolve(key,'10'))
        self.assertFalse(self.gallery.keep('10',png(),'无语',100))
        self.assertEqual(self.gallery.stats('10')['disabled'],1)
        self.assertFalse(self.gallery.page('10','auto')['total'])
        self.assertTrue(self.gallery.review('10',key,'approved','')['usable'])
        self.assertTrue(self.gallery.review('10',key,'approved','困')['usable'])

    def test_no_retry_after_three_missing_answers(self):
        key,=self.pending()
        for attempt in range(1,4):
            self.batch(lambda images:{'图Z':'不要'})
            self.reload()
            self.assertEqual(self.gallery.doc['entries'][self.gallery._keys[key]]['attempts'],attempt)
            self.assertEqual(self.gallery.page('10','auto')['total'],int(attempt<3))
            self.assertFalse(self.gallery.resolve(key,'10'))
        self.batch(lambda images:self.fail('repeated'))
        self.assertTrue(self.gallery.preview('10',key))

    def test_locked(self):
        key,=self.pending('20')
        self.batch()
        self.assertFalse(self.gallery.resolve(key,'20'))
        self.assertTrue(self.gallery.page('20')['items'][0]['mine'])
        with self.assertRaises(ValueError):self.gallery.review('20',key,'approved','困')
        self.assertEqual(self.gallery.stats('20')['locked'],1)
        self.assertEqual(self.gallery.stats('10')['total'],0)
        self.assertEqual(self.gallery.keep('10',png(),'无语',100),key)
        self.assertTrue(self.gallery.resolve(key,'10'))
        self.assertFalse(self.gallery.resolve(key,'20'))

    def test_existing_inactive(self):
        self.gallery.doc.update(blocked=[hashlib.sha256(png()).hexdigest()])
        self.gallery._save();self.reload()
        self.assertFalse(self.gallery.keep('10',png(),'无语',100))
        self.assertFalse(self.gallery.stats()['total'])

    def test_guarded_by_digest(self):
        key,=self.pending(reviewer=good)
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
        key,=self.pending()
        def disable(uri):
            self.gallery.review('10',key,'disabled')
            return good(uri)
        self.batch(disable)
        self.assertFalse(self.gallery.resolve(key,'10'))
        self.assertEqual(self.gallery.stats()['disabled'],1)

    def test_removing_makes_room_in_a_full_album(self):
        with patch.object(lib.Library,'_space',return_value=len(png(1))+len(png(2))):
            first=self.gallery.keep('10',png(1),'甲',100)
            second=self.gallery.keep('10',png(2),'乙',100)
            self.gallery.review('10',first,'disabled')
            self.gallery.review('30',second,'disabled')
            self.assertFalse(self.gallery.can_keep('10',png(3)))
            self.assertFalse(self.gallery.keep('10',png(3),'图',100))
            for room in self.rooms:self.gallery.review(room,first,'removed')
            self.reload()
            self.assertFalse(self.gallery.keep('10',png(1),'图',100))
            self.assertTrue(self.gallery.keep('10',png(3),'图',100))
            self.assertTrue(self.gallery.keep('10',png(4),'图',100))
            self.assertTrue(self.gallery.preview('10',second))
            self.assertEqual(self.gallery.stats()['total'],2)

    def files(self):
        return {p.name for p in self.gallery.root.iterdir()}-{'catalog.json'}

    def test_the_last_group_that_removes_a_sticker_takes_its_files_along(self):
        self.gallery.doc.update(collect=['10','30'],autoRooms=['10','30'],protected=[]);self.gallery._save();self.reload()
        # Two animations with one first picture.
        one,two=gif(1),gif(2)
        still=png(9)
        d=hashlib.sha256(still).hexdigest()
        shared='still-'+d+'.png'
        lib._write(self.gallery.root/shared,still)
        key,=self.pending(data=one)
        other,=self.pending(data=two)
        self.pending('30',data=one)
        for rec in self.gallery.doc['entries'].values():
            rec.update(frame=d,frame_size=len(still),ext='png')
            for g in rec['groups'].values():
                g.update(state='approved',intent='无语',still=True,auto=False)
        self.gallery._save()
        names={k:hashlib.sha256(data).hexdigest()+'.gif' for k,data in ((key,one),(other,two))}
        self.assertEqual(self.files(),{*names.values(),shared})
        self.gallery.review('10',key,'removed')
        self.assertEqual(self.files(),{*names.values(),shared})
        self.assertTrue(self.gallery.resolve(key,'30'))
        self.gallery.review('30',key,'removed')
        self.assertEqual(self.files(),{names[other],shared})
        self.assertTrue(self.gallery.resolve(other,'10'))
        self.reload()
        self.assertEqual(self.gallery.page('10')['total'],1)
        self.assertFalse(self.gallery.keep('10',one,'动图',100))
        self.assertEqual(self.gallery.keep('20',one,'动图',100),key)
        self.assertTrue(self.gallery.resolve(key,'20'))
        self.gallery.review('20',key,'removed')
        self.gallery.review('10',other,'removed')
        self.assertEqual(self.files(),set())
        self.assertEqual(self.gallery._size(),0)

    def test_a_refused_sticker_stays_refused_after_its_removal(self):
        self.gallery.doc.update(collect=['10','30'],autoRooms=['10','30'],protected=[]);self.gallery._save();self.reload()
        key,=self.pending()
        rec=self.gallery.doc['entries'][self.gallery._keys[key]]
        rec.update(vision='deny')
        rec['groups']['10'].update(reason=lib._DENIED,state='disabled',lock=True)
        self.gallery._save()
        self.gallery.review('10',key,'removed')
        self.assertFalse(self.gallery.keep('30',png(),'无语',100))
        self.assertFalse(self.gallery.resolve(key,'30'))
        self.assertEqual(self.gallery.stats('30')['total'],0)

    def test_a_missing_file_is_written_again(self):
        self.gallery.doc.update(collect=['10','30'],protected=[]);self.gallery._save();self.reload()
        key,=self.pending()
        for name in self.files():(self.gallery.root/name).unlink()
        self.assertEqual(self.gallery.keep('30',png(),'无语',100),key)
        self.assertTrue(self.gallery.preview('30',key))

    def test_a_removal_that_was_not_saved_keeps_the_file(self):
        key,=self.pending()
        with patch.object(self.gallery,'_save',side_effect=OSError),self.assertRaises(OSError):
            self.gallery.review('10',key,'removed')
        self.assertTrue(self.gallery.preview('10',key))

    def test_sent_backfill_idempotent_and_failed_save(self):
        a=self.gallery
        one=a.keep('10',png(1),'一',100)
        two=a.keep('10',png(2),'二',100)
        a.used(self.db,'10',one,120)
        a.used(self.db,'10',one,130)
        self.db.executemany('INSERT INTO sticker_usage VALUES (?,?,?)',
                            [('30',one,500),('10',two,300),('20',two,200),('10','unknown',600)])
        a.backfill(self.db)
        with patch.object(a,'_save') as save:
            a.backfill(self.db)
            save.assert_not_called()
        self.reload()
        a=self.gallery
        for key,last in [(one,130),(two,300)]:
            rec=a.doc['entries'][a._keys[key]]
            self.assertEqual((rec['sent'],rec['last']),(2,last))
        before=deepcopy(a.doc)
        with patch.object(a,'_save',side_effect=OSError):
            a.used(self.db,'20',two,800)
        self.assertEqual(a.doc,before)
        self.assertEqual(self.db.execute('SELECT max(stamp) FROM sticker_usage').fetchone()[0],800)
        self.reload()
        self.assertEqual(self.gallery.doc,before)

    def test_eviction_order_and_protections(self):
        a=self.gallery
        now=30*86400
        old=[self.pending(data=png(i))[0] for i in range(7)]
        mine=[a.keep('10',png(i),'图',100) for i in range(7,11)]
        def rec(key):return a.doc['entries'][a._keys[key]]
        rec(old[0]).update(sent=2,last=100)
        rec(old[1]).update(sent=1,last=200)
        rec(old[2]).update(sent=1,last=150)
        rec(old[3])['groups']['10']['created']=now-14*86400+1
        a.review('10',old[4],'approved','无语')
        a.review('10',old[5],'disabled')
        a._working.add(a._keys[old[6]])
        rec(mine[0]).update(sent=10,last=300)
        rec(mine[1]).update(created=now-14*86400+1)
        a.review('30',mine[2],note='亲手写的')
        a.review('20',mine[3],'removed')
        with patch.object(a,'_space',return_value=0):
            order=a._evictions(now)
            self.assertEqual(order,[a._keys[k] for k in
                [old[2],old[1],old[0],old[3],mine[0],mine[1],old[4],mine[2]]])
            self.assertEqual(a.trim(),len(order))
            self.assertEqual(set(a._keys),{old[5],old[6],mine[3]})
            self.assertFalse(a.can_keep('10',png(11)))
        self.reload()
        self.assertEqual(set(self.gallery._keys),{old[5],old[6],mine[3]})

    def test_space_only_and_keep_is_transactional(self):
        a=self.gallery
        one=a.keep('10',png(1),'甲',100)
        two=a.keep('10',png(2),'乙',101)
        a.used(self.db,'10',one,200)
        before=deepcopy(a.doc)
        files=self.files()
        with patch.object(a,'_space',return_value=a._size()):
            self.assertTrue(a.can_keep('10',png(3)))
            self.assertEqual((a.doc,self.files()),(before,files))
            with patch.object(a,'_save',side_effect=OSError):
                self.assertEqual(a.keep('10',png(3),'丙',300),'')
            self.assertEqual((a.doc,self.files()),(before,files))
            three=a.keep('10',png(3),'丙',300)
            self.assertTrue(three)
            self.assertTrue(a.preview('10',one))
            self.assertNotIn(two,a._keys)
            self.assertEqual(len(self.files()),2)
        self.reload()
        self.assertEqual(set(self.gallery._keys),{one,three})

    def test_trim_after_lowering_live_limit(self):
        a=self.gallery
        for i in range(3):
            key,=self.pending(data=png(i))
            rec=a.doc['entries'][a._keys[key]]
            rec.update(size=40_000_000,created=i)
        self.assertEqual(a.stats()['space'],1_000_000_000)
        self.assertEqual(a.stats('30')['bytes'],120_000_000)
        self.assertEqual(a.trim(),0)
        lib.limits.save(self.home,dict(sticker_space_mb=100))
        self.assertEqual(a.stats('30')['space'],100_000_000)
        before=deepcopy(a.doc)
        with patch.object(a,'_save',side_effect=OSError),self.assertRaises(OSError):a.trim()
        self.assertEqual(a.doc,before)
        self.assertEqual(len(self.files()),3)
        self.assertEqual(a.trim(),1)
        self.assertEqual(a.stats()['bytes'],80_000_000)
        self.assertEqual(len(self.files()),2)
        self.assertEqual(a.trim(),0)

    def test_shared_frames_count_once_and_survive_batch_deletion(self):
        a=self.gallery
        still=png(9)
        frame=hashlib.sha256(still).hexdigest()
        name='still-'+frame+'.png'
        lib._write(a.root/name,still)
        for i in range(2):
            key,=self.pending(data=gif(i))
            a.doc['entries'][a._keys[key]].update(frame=frame,ext='png',frame_size=len(still))
        self.assertEqual(a.stats()['bytes'],2*len(gif(0))+len(still))
        with patch.object(a,'_space',return_value=len(gif(0))+len(still)-1):
            self.assertEqual(len(a._evictions(100)),2)
        self.batch(lambda images:{'图A':'不要'})
        self.assertIn(name,self.files())
        self.assertEqual(a.stats()['bytes'],len(gif(1))+len(still))
        self.batch(lambda images:{'图A':'不要'})
        self.assertEqual(self.files(),set())
        self.assertEqual(a.stats()['bytes'],0)

    def test_catalogue_size_limit_does_not_orphan_new_file(self):
        a=self.gallery
        a.doc['padding']='x'*(8388608-len(a.catalog.read_bytes())-32)
        a._save()
        before=a.catalog.read_bytes()
        self.assertTrue(a.can_keep('10',png()))
        self.assertEqual(a.keep('10',png(),'图',100),'')
        self.assertEqual(a.catalog.read_bytes(),before)
        self.assertEqual(a.stats()['total'],0)
        self.assertEqual(a._keys,{})
        self.assertEqual(self.files(),set())

    def test_no_count_limit(self):
        a=self.gallery
        for i in range(1800):
            h=hashlib.sha256(str(i).encode()).hexdigest()
            g=dict(state='pending',intent='',created=100,lock=False,reason=lib._PENDING)
            a.doc['entries'][h]=dict(source='legacy',file=h+'.png',size=100,groups={'10':g})
        a._save()
        self.assertTrue(a.keep('10',png(),'图',100))
        self.assertEqual(a.stats()['total'],1801)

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
