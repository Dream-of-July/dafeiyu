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
    # Equal byte sizes but distinct silhouettes, even after downsampling.
    rows=b''.join(b'\0'+bytes(255 if x==(c+y)%17 else 0 for x in range(17)) for y in range(16))
    return (b'\x89PNG\r\n\x1a\n'+chunk(b'IHDR',struct.pack('!IIBBBBB',17,16,8,0,0,0,0))
            +chunk(b'IDAT',zlib.compress(rows,0))+chunk(b'IEND',b''))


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
        rec=self.gallery.doc['entries'].setdefault(h,dict(file=name,size=len(data),created=100,
            state='pending',intent='',reason=lib._PENDING,**{'from':[]}))
        if 'group:'+room not in rec['from']:rec['from'].append('group:'+room)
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

    def test_first_keep_interrupted_before_catalog_commit(self):
        with tempfile.TemporaryDirectory() as home:
            album = lib.Library(home, self.bot, self.rooms)
            with patch.object(album, '_commit', side_effect=SystemExit):
                with self.assertRaises(SystemExit):
                    album.keep('group:10', png(), '高兴', 100)
            reopened = lib.Library(home, self.bot, self.rooms)
            self.assertEqual(reopened.doc['entries'], {})
            self.assertTrue(any(reopened.root.glob('*.png')))
            reopened.catalog.unlink()
            with self.assertRaises(ValueError):
                lib.Library(home, self.bot, self.rooms)

    def test_only_valid_places_and_bytes(self):
        for room,data,note in [('40',png(),'图'),('group:10',b'junk','图'),('group:10',png(),' '),('group:10',png(),'图'*41)]:
            self.assertFalse(self.gallery.keep(room,data,note,100))
        self.assertEqual(self.gallery.stats()['total'],0)

    def test_approval_and_receipt(self):
        key,=self.pending()
        self.assertFalse(self.gallery.resolve(key))
        self.assertTrue(self.gallery.preview(key).startswith('data:image/png'))
        self.assertEqual(self.gallery.page('group:10','auto')['total'],1)
        self.batch()
        self.assertTrue(self.gallery.resolve(key))
        self.reload()
        self.assertTrue(self.gallery.resolve(key))
        self.assertTrue(self.gallery.available(self.db,'group:20',200,'normal',key))
        self.assertTrue(self.gallery.preview(key))
        self.assertEqual(self.gallery.offer(self.db,'group:10','无语',200)[0]['id'],key)
        self.assertFalse(self.gallery.offer(self.db,'group:10','困',200))
        self.gallery.used(self.db,'group:10',key,210)
        self.assertFalse(self.gallery.offer(self.db,'group:10','无语',220))
        self.assertTrue(self.gallery.offer(self.db,'group:10','无语',90000))
        self.gallery.review(key,'disabled')
        self.reload()
        self.assertFalse(self.gallery.resolve(key))
        self.assertFalse(self.gallery.keep('group:10',png(),'无语',100))
        self.assertEqual(self.gallery.stats('group:10')['disabled'],1)
        self.assertFalse(self.gallery.page('group:10','auto')['total'])
        self.assertTrue(self.gallery.review(key,'approved','')['usable'])
        self.assertTrue(self.gallery.review(key,'approved','困')['usable'])

    def test_no_retry_after_three_missing_answers(self):
        key,=self.pending()
        for attempt in range(1,4):
            self.batch(lambda images:{'图Z':'不要'})
            self.reload()
            self.assertEqual(self.gallery.doc['entries'][self.gallery._keys[key]]['attempts'],attempt)
            self.assertEqual(self.gallery.page('group:10','auto')['total'],int(attempt<3))
            self.assertFalse(self.gallery.resolve(key))
        self.batch(lambda images:self.fail('repeated'))
        self.assertTrue(self.gallery.preview(key))

    def test_origin_is_a_filter_only(self):
        key,=self.pending('20')
        self.batch()
        self.assertTrue(self.gallery.resolve(key))
        self.assertTrue(self.gallery.page('group:20')['items'][0]['mine'])
        self.assertTrue(self.gallery.review(key,'approved','困')['usable'])
        self.assertEqual(self.gallery.stats('group:20')['locked'],0)
        self.assertEqual(self.gallery.stats('group:10')['total'],0)
        self.assertEqual(self.gallery.keep('group:10',png(),'无语',100),key)
        self.assertEqual(self.gallery.page()['items'][0]['from'],['group:20','group:10'])
        self.assertTrue(self.gallery.available(self.db,'group:30',101,'normal',key))

    def test_existing_inactive(self):
        self.gallery.doc.update(blocked=[hashlib.sha256(png()).hexdigest()])
        self.gallery._save();self.reload()
        self.assertFalse(self.gallery.keep('group:10',png(),'无语',100))
        self.assertFalse(self.gallery.stats()['total'])

    def test_guarded_by_digest(self):
        key,=self.pending(reviewer=good)
        h=self.gallery._keys[key]
        p=self.gallery.root/self.gallery.doc['entries'][h]['file']
        assert_private_file(self, p)
        p.write_bytes(png(1))
        self.assertFalse(self.gallery.resolve(key))
        self.assertFalse(self.gallery.offer(self.db,'group:10','无语',200))
        p.unlink()
        p.symlink_to(self.gallery.catalog)
        self.assertFalse(self.gallery.preview(key))

    def test_concurrent_disable(self):
        key,=self.pending()
        def disable(uri):
            self.gallery.review(key,'disabled')
            return good(uri)
        self.batch(disable)
        self.assertFalse(self.gallery.resolve(key))
        self.assertEqual(self.gallery.stats()['disabled'],1)

    def test_removing_makes_room_in_a_full_album(self):
        with patch.object(lib.Library,'_space',return_value=len(png(1))+len(png(2))):
            first=self.gallery.keep('group:10',png(1),'甲',100)
            second=self.gallery.keep('group:10',png(2),'乙',100)
            self.gallery.review(first,'disabled')
            self.gallery.review(second,'disabled')
            self.assertFalse(self.gallery.can_keep('group:10',png(3)))
            self.assertFalse(self.gallery.keep('group:10',png(3),'图',100))
            self.gallery.review(first,'removed')
            self.reload()
            self.assertFalse(self.gallery.keep('group:10',png(1),'图',100))
            self.assertTrue(self.gallery.keep('group:10',png(3),'图',100))
            self.assertTrue(self.gallery.keep('group:10',png(4),'图',100))
            self.assertTrue(self.gallery.preview(second))
            self.assertEqual(self.gallery.stats()['total'],2)

    def files(self):
        return {p.name for p in self.gallery.root.iterdir()}-{'catalog.json','library.json'}

    def test_global_removal_preserves_only_shared_files(self):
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
            rec.update(state='approved',intent='无语',still=True)
        self.gallery._save()
        names={k:hashlib.sha256(data).hexdigest()+'.gif' for k,data in ((key,one),(other,two))}
        self.assertEqual(self.files(),{*names.values(),shared})
        self.gallery.review(key,'removed')
        self.assertFalse(self.gallery.resolve(key))
        with self.assertRaises(ValueError):self.gallery.review(key,'removed')
        self.assertEqual(self.files(),{names[other],shared})
        self.assertTrue(self.gallery.resolve(other))
        self.reload()
        self.assertEqual(self.gallery.page('group:10')['total'],1)
        self.assertFalse(self.gallery.keep('group:10',one,'动图',100))
        self.assertFalse(self.gallery.keep('group:20',one,'动图',100))
        self.assertFalse(self.gallery.resolve(key))
        self.assertFalse(self.gallery.keep('private:20',one,'动图',100))
        self.gallery.review(other,'removed')
        self.assertEqual(self.files(),set())
        self.assertEqual(self.gallery._size(),0)

    def test_a_refused_sticker_stays_refused_after_its_removal(self):
        key,=self.pending()
        rec=self.gallery.doc['entries'][self.gallery._keys[key]]
        rec.update(vision='deny')
        rec.update(reason=lib._DENIED,state='disabled')
        self.gallery._save()
        self.gallery.review(key,'removed')
        self.assertFalse(self.gallery.keep('group:30',png(),'无语',100))
        self.assertFalse(self.gallery.resolve(key))
        self.assertEqual(self.gallery.stats('group:30')['total'],0)

    def test_a_missing_file_is_written_again(self):
        key,=self.pending()
        for name in self.files():(self.gallery.root/name).unlink()
        self.assertEqual(self.gallery.keep('group:30',png(),'无语',100),key)
        self.assertTrue(self.gallery.preview(key))

    def test_a_removal_that_was_not_saved_keeps_the_file(self):
        key,=self.pending()
        with patch.object(self.gallery,'_save',side_effect=OSError),self.assertRaises(OSError):
            self.gallery.review(key,'removed')
        self.assertTrue(self.gallery.preview(key))

    def test_sent_backfill_idempotent_and_failed_save(self):
        a=self.gallery
        one=a.keep('group:10',png(1),'一',100)
        two=a.keep('group:10',png(2),'二',100)
        a.used(self.db,'group:10',one,120)
        a.used(self.db,'group:10',one,130)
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
            a.used(self.db,'group:20',two,800)
        self.assertEqual(a.doc,before)
        self.assertEqual(self.db.execute('SELECT max(stamp) FROM sticker_usage').fetchone()[0],800)
        self.reload()
        self.assertEqual(self.gallery.doc,before)

    def test_eviction_order_and_protections(self):
        a=self.gallery
        now=30*86400
        old=[self.pending(data=png(i))[0] for i in range(7)]
        mine=[a.keep('group:10',png(i),'图',100) for i in range(7,11)]
        def rec(key):return a.doc['entries'][a._keys[key]]
        rec(old[0]).update(sent=2,last=100)
        rec(old[1]).update(sent=1,last=200)
        rec(old[2]).update(sent=1,last=150)
        rec(old[3])['created']=now-14*86400+1
        a.review(old[4],'approved','无语')
        a.review(old[5],'disabled')
        a._working.add(a._keys[old[6]])
        rec(mine[0]).update(sent=10,last=300)
        rec(mine[1]).update(created=now-14*86400+1)
        a.review(mine[2],note='亲手写的')
        a.review(mine[3],'removed')
        with patch.object(a,'_space',return_value=0):
            order=a._evictions(now)
            self.assertEqual(order,[a._keys[k] for k in
                [old[2],old[1],old[0],old[3],mine[0],mine[1],old[4],mine[2]]])
            self.assertEqual(a.trim(),len(order))
            self.assertEqual(set(a._keys),{old[5],old[6],mine[3]})
            self.assertFalse(a.can_keep('group:10',png(11)))
        self.reload()
        self.assertEqual(set(self.gallery._keys),{old[5],old[6],mine[3]})

    def test_space_only_and_keep_is_transactional(self):
        a=self.gallery
        one=a.keep('group:10',png(1),'甲',100)
        two=a.keep('group:10',png(2),'乙',101)
        a.used(self.db,'group:10',one,200)
        before=deepcopy(a.doc)
        files=self.files()
        with patch.object(a,'_space',return_value=a._size()):
            self.assertTrue(a.can_keep('group:10',png(3)))
            self.assertEqual((a.doc,self.files()),(before,files))
            with patch.object(a,'_save',side_effect=OSError):
                self.assertEqual(a.keep('group:10',png(3),'丙',300),'')
            self.assertEqual((a.doc,self.files()),(before,files))
            three=a.keep('group:10',png(3),'丙',300)
            self.assertTrue(three)
            self.assertTrue(a.preview(one))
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
        self.assertEqual(a.stats('group:30')['bytes'],120_000_000)
        self.assertEqual(a.trim(),0)
        lib.limits.save(self.home,dict(sticker_space_mb=100))
        self.assertEqual(a.stats('group:30')['space'],100_000_000)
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
        self.assertTrue(a.can_keep('group:10',png()))
        self.assertEqual(a.keep('group:10',png(),'图',100),'')
        self.assertEqual(a.catalog.read_bytes(),before)
        self.assertEqual(a.stats()['total'],0)
        self.assertEqual(a._keys,{})
        self.assertEqual(self.files(),set())

    def test_no_count_limit(self):
        a=self.gallery
        for i in range(1800):
            h=hashlib.sha256(str(i).encode()).hexdigest()
            g=dict(state='pending',intent='',created=100,reason=lib._PENDING)
            a.doc['entries'][h]=dict(g,legacy=True,file=h+'.png',size=100,**{'from':['group:10']})
        a._save()
        self.assertTrue(a.keep('group:10',png(),'图',100))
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

    def test_migration_is_atomic_and_ordered(self):
        import json
        root=self.home/'migration'
        root.mkdir(mode=0o700)
        folder=root/'emoji-library'
        folder.mkdir(mode=0o700)
        old=folder/'catalog.json'
        pending=dict(state='pending',lock=False,intent='',reason=lib._PENDING,created=100)
        yes=dict(pending,state='approved',intent='无语',reason=lib._AUTO)
        shared=dict(yes,reason=lib._MANUAL)
        removed=dict(pending,state='disabled',removed=True,lock=True)
        locked=dict(pending,lock=True,reason='本群原有的表情限制仍然生效')
        cases=[
            ([removed,removed],dict(mine=True),'removed',False),
            ([removed,shared],dict(mine=True),'disabled',True),
            ([dict(yes,state='disabled',reason=lib._MANUAL),yes],{},'disabled',True),
            ([dict(pending,state='disabled',restore=False),yes],{},'disabled',True),
            ([locked,shared],dict(mine=True,origin_only=True),'approved',False),
            ([locked],dict(mine=True,note='原备注'),'approved',False),
            ([yes],dict(vision='deny'),'disabled',False),
            ([locked,yes],{},'approved',False),
            ([locked,pending],{},'pending',False),
            ([dict(shared,note='手写')],dict(mine=True),'approved',True),
            ([shared],{},'approved',True),
            ([dict(shared,note='群备注')],dict(note='记录备注'),'approved',True),
            ([dict(yes,still=True),yes],dict(frame='f'*64,ext='png'),'approved',False),
            ([dict(yes,still=True),locked],dict(frame='f'*64,ext='png'),'approved',False),
        ]
        entries={}
        for i,(groups,fields,_,_) in enumerate(cases):
            data=png(i)
            h=hashlib.sha256(data).hexdigest()
            lib._write(folder/(h+'.png'),data)
            entries[h]=dict(source='legacy',file=h+'.png',size=len(data),
                            groups=dict(zip(['20','10'],groups)),**fields)
        doc=dict(version=1,bot=self.bot,entries=entries,rooms=self.rooms,protected=['20'],
                 blocked=['e'*64],collect=self.rooms,review=dict(day='2000-01-01',count=4))
        before=json.dumps(doc,ensure_ascii=False,indent=2).encode()
        lib._write(old,before)
        with patch.object(lib,'_write',side_effect=OSError),self.assertRaises(OSError):
            lib.Library(root,self.bot,self.rooms)
        self.assertEqual(old.read_bytes(),before)
        self.assertFalse((folder/'library.json').exists())
        album=lib.Library(root,self.bot,self.rooms)
        self.assertEqual(album.doc,json.loads(album.catalog.read_bytes()))
        self.assertEqual(album.doc['blocked'],doc['blocked'])
        self.assertEqual(album.doc['review'],doc['review'])
        self.assertEqual(set(album.doc),{'version','bot','entries','blocked','review'})
        records=list(album.doc['entries'].values())
        for i,(groups,_,state,manual) in enumerate(cases):
            rec=records[i]
            self.assertEqual(rec['state'],state,i)
            self.assertEqual(bool(rec.get('manual')),manual,i)
            self.assertEqual(rec['from'],['group:20','group:10'][:len(groups)])
            self.assertNotIn('groups',rec)
            self.assertNotIn('origin_only',rec)
            if i:self.assertTrue(rec['legacy'])
        self.assertEqual(set(records[0]),{'state','look','from'})
        self.assertEqual(records[6]['reason'],lib._DENIED)
        self.assertTrue(album._reviewable(list(entries)[6],records[6]))
        self.assertEqual(records[9]['note'],'手写')
        self.assertEqual(records[11]['note'],'记录备注')
        self.assertNotIn('still',records[12])
        self.assertTrue(records[13]['still'])
        for h in list(entries)[1:4]:
            self.assertTrue(album.review('s'+h[:16],'approved')['usable'])
        self.assertEqual(lib.Library(root,self.bot,[]).doc,album.doc)
        self.assertEqual(old.read_bytes(),before)

    def test_shared_search_usage_and_filters(self):
        a=self.gallery
        k=a.keep('group:10',png(),'猫咪',100)
        self.assertEqual(a.keep('private:10',png(),'另一个',101),k)
        self.assertEqual(a.keep('group:10',png(),'再来',102),k)
        self.assertEqual(len(self.files()),1)
        self.assertEqual(a._meta(k)['from'],['group:10','private:10'])
        for place in ('group:20','private:10','group:10'):
            self.assertEqual(a.search(self.db,place,'猫咪',101,'normal')[0]['id'],k)
            a.used(self.db,place,k,101)
            self.assertFalse(a.available(self.db,place,86500,'lively',k))
            self.assertTrue(a.available(self.db,place,86501,'lively',k))
        self.assertEqual(dict(self.db.execute('SELECT room,stamp FROM sticker_usage')),
                         {'10':101,'20':101,'private:10':101})
        other=a.keep('private:10',png(1),'无语',110)
        self.assertEqual(a.search(self.db,'group:20','无语',111,'lively')[0]['id'],other)
        a.review(other,'disabled')
        page=a.page('private:10','approved')
        self.assertEqual((page['total'],page['stats']['total'],page['stats']['disabled']),(1,2,1))
        self.assertEqual(page['places'],[dict(id='private:10',count=2),dict(id='group:10',count=1)])
        self.assertEqual(a.page('group:10')['stats']['bytes'],2*len(png()))
        self.assertEqual(a.page('group:10')['stats']['disabled'],0)
        a.review(k,'removed')
        self.reload()
        self.assertFalse(self.gallery.can_keep('private:20',png()))
        self.assertEqual(self.gallery.page()['places'],[dict(id='private:10',count=1)])

    def test_fill_budget_failed_look_and_recheck(self):
        a=self.gallery
        for i in range(22):self.pending(data=png(i) if i<17 else gif(i))
        def fingerprint(data):
            self.assertFalse(a._lock._is_owned())
            return ''
        with patch.object(lib.preview_image,'look',side_effect=fingerprint) as compute:
            a.fill_looks(lambda:False)
            compute.assert_not_called()
            a.fill_looks()
            self.assertEqual(compute.call_count,20)
            self.reload()
            self.gallery.fill_looks()
            self.gallery.fill_looks()
            self.assertEqual(compute.call_count,22)
            data=gif(30)
            self.assertTrue(self.gallery.can_keep('private:10',data))
            self.assertTrue(self.gallery.keep('private:10',data,'猫',100))
            self.assertEqual(compute.call_count,23)

    def test_visual_merge_rollback_and_manual_priority(self):
        a=self.gallery
        one,two,three=png(),png(1),png(2)
        keys=[self.pending(str(i+10),data=data)[0] for i,data in enumerate((one,two,three))]
        records=list(a.doc['entries'].values())
        records[0].update(manual=True,state='disabled',reason=lib._MANUAL,created=50,sent=3,last=300,note='保留')
        records[1].update(mine=True,state='approved',intent='困',created=90,sent=2,last=290)
        records[2].update(legacy=True,sent=1,created=80)
        a._save()
        before=deepcopy(a.doc)
        files=self.files()
        def look(data):
            return ('10:10:' if data==two else '20:20:')+'f'*64
        with patch.object(lib.preview_image,'look',side_effect=look):
            with patch.object(a,'_save',side_effect=OSError),self.assertRaises(OSError):
                a.fill_looks()
            self.assertEqual(a.doc,before)
            self.assertEqual(self.files(),files)
            self.assertEqual(lib.Library(self.home,self.bot,self.rooms).doc,before)
            a.fill_looks()
        self.reload()
        a=self.gallery
        self.assertEqual(list(a._keys),[keys[1]])
        rec,=a.doc['entries'].values()
        self.assertEqual(self.files(),{rec['file']})
        self.assertEqual((rec['sent'],rec['last'],rec['created'],rec['note']),(6,300,50,'保留'))
        self.assertEqual(rec['from'],['group:10','group:11','group:12'])
        self.assertTrue(rec['manual'] and rec['mine'] and rec['legacy'])
        self.assertEqual(rec['state'],'disabled')
        self.assertFalse(a.resolve(keys[1]))

    def test_visual_bans_and_concurrent_change(self):
        a=self.gallery
        sig='17:16:'+'f'*64
        with patch.object(lib.preview_image,'look',return_value=sig):
            key=a.keep('group:10',png(1),'猫',100)
            digest=a._keys[key]
            a.blocked.add(digest)
            self.assertFalse(a.keep('private:20',png(2),'另一张',101))
            a.blocked.clear()
            a.doc['entries'][digest]['vision']='deny'
            self.assertFalse(a.can_keep('private:20',png(3)))
            del a.doc['entries'][digest]['vision']
        def disable(data):
            self.assertFalse(a._lock._is_owned())
            a.review(key,'disabled')
            return sig
        with patch.object(lib.preview_image,'look',side_effect=disable):
            self.assertFalse(a.keep('private:20',png(4),'撞图',102))
        self.assertEqual(a._meta(key)['from'],['group:10'])

    def test_visual_rank_and_note(self):
        a=dict(size=250,look='17:16:'+'f'*64,created=200,note='小图',state='approved',**{'from':['group:20']})
        b=dict(a,size=200,look='34:32:'+'f'*64,note='大图')
        winner,merged=lib.Library._merge(a,b)
        self.assertIs(winner,b)
        self.assertEqual(merged['note'],'大图')
        b['look']=a['look']
        winner,merged=lib.Library._merge(a,b)
        self.assertIs(winner,a)
        self.assertEqual(merged['note'],'小图')

    def test_visual_limits(self):
        busy=(1<<40)-1
        def sig(w,n):
            return w,100,(busy^n,)
        self.assertTrue(lib._same(sig(100,0),sig(104,255)))
        self.assertFalse(lib._same(sig(100,0),sig(105,0)))
        self.assertFalse(lib._same(sig(100,0),sig(100,511)))

    def test_what_counts_as_the_same_picture(self):
        busy=(1<<40)-1
        def look(*frames,size='20:20'):return size+''.join(f':{f:064x}' for f in frames)
        def same(a,b):return lib._same(lib._signature(a),lib._signature(b))
        self.assertTrue(same(look(busy),look(busy^0xff)))
        self.assertFalse(same(look(busy),look(busy^0x1ff)))
        self.assertFalse(same(look(busy),look(busy,size='20:30')))
        self.assertFalse(same(look(0),look(0)))  # Blank pictures prove nothing.
        moving=look(busy,busy<<50,busy<<90)
        self.assertTrue(same(look(busy^0xf),moving))
        self.assertFalse(same(look(busy^0x1f),moving))
        self.assertFalse(same(moving,look(busy,busy<<50,busy<<140)))

    def test_the_moving_original_replaces_a_still_copy(self):
        a=self.gallery
        busy=(1<<40)-1
        still,moving=png(1),gif(5)
        def look(data):
            return '20:20'+''.join(f':{busy<<s:064x}' for s in ((0,50,90) if data==moving else (0,)))
        with patch.object(lib.preview_image,'look',side_effect=look):
            first=a.keep('group:10',still,'猫',100)
            a.doc['entries'][a._keys[first]].update(sent=3,last=150)
            self.assertFalse(a.seen('private:20',moving))
            k=a.keep('private:20',moving,'猫在动',200)
            self.assertEqual(list(a._keys),[k])
            rec=a.doc['entries'][a._keys[k]]
            self.assertEqual((rec['note'],rec['sent'],rec['created'],sorted(rec['from'])),('猫在动',3,100,['group:10','private:20']))
            self.assertEqual(len(self.files()),1)
            self.assertTrue(a.seen('group:30',still))
            self.assertIn('group:30',a._meta(k)['from'])
            self.assertEqual(a.keep('group:30',still,'别的',300),k)
            self.assertEqual(a._meta(k)['note'],'猫在动')
            a.review(k,'disabled')
            self.assertFalse(a.seen('group:30',still) or a.can_keep('group:30',still))

    @unittest.skipUnless(sys.platform=='darwin','ImageIO')
    def test_imageio_duplicates_and_bans(self):
        a=self.gallery
        first=drawing()
        compressed=drawing(level=9)
        large=drawing(scale=2)
        caption=drawing(caption=True)
        self.assertNotEqual(first,compressed)
        k=a.keep('group:10',first,'猫',100)
        self.assertTrue(a.doc['entries'][a._keys[k]]['look'])
        self.assertEqual(a.keep('private:20',compressed,'猫',101),k)
        self.assertEqual(a.keep('group:30',large,'猫',102),k)
        self.assertEqual(len(self.files()),1)
        self.assertEqual(a._meta(k)['from'],['group:10','private:20','group:30'])
        self.assertNotEqual(a.keep('group:10',caption,'猫',102),k)
        self.assertEqual(len(self.files()),2)
        for state in ('disabled','removed'):
            a.review(k,state)
            self.reload()
            a=self.gallery
            self.assertFalse(a.can_keep('group:30',large))
            self.assertFalse(a.keep('private:10',compressed,'猫',200))
        self.assertEqual(len(self.files()),1)
        self.pending(data=large)
        a.fill_looks()
        self.assertEqual(a.stats()['total'],2)  # A tombstone never deletes a similar old file.
        self.assertFalse(a.keep('group:10',large,'猫',201))

    @unittest.skipUnless(sys.platform=='darwin','ImageIO')
    def test_animation_different_later_frames(self):
        data=[drawing(animation=n) for n in (1,2)]
        signatures=[lib._signature(lib.preview_image.look(d)) for d in data]
        self.assertEqual(len(signatures[0][2]),3)
        self.assertEqual(signatures[0][2][0],signatures[1][2][0])
        self.assertFalse(lib._same(*signatures))
        for d in data:self.pending(data=d)
        self.gallery.fill_looks()
        self.assertEqual(len(self.files()),2)


def drawing(scale=1,level=0,caption=False,animation=0):
    """Patterned PNG or APNG. A five-row bitmap spells HI across the bottom."""
    def chunk(kind,data):
        return struct.pack('!I',len(data))+kind+data+struct.pack('!I',zlib.crc32(kind+data))
    w,h=17*scale,16*scale
    out=b'\x89PNG\r\n\x1a\n'+chunk(b'IHDR',struct.pack('!IIBBBBB',w,h,8,0,0,0,0))
    if animation:out+=chunk(b'acTL',struct.pack('!II',3,0))
    letters=['10001011111','10001000100','11111000100','10001000100','10001011111']
    for index in range(3 if animation else 1):
        def pixel(x,y):
            if (caption or animation==2 and index) and 10<=y<15 and 3<=x<14:
                return 0 if letters[y-10][x-3]=='1' else 255
            return (x*53+y*17)%220+20
        rows=b''.join(b'\0'+bytes(pixel(x//scale,y//scale) for x in range(w)) for y in range(h))
        if animation:
            out+=chunk(b'fcTL',struct.pack('!IIIIIHHBB',max(0,index*2-1),w,h,0,0,10,100,0,0))
        compressed=zlib.compress(rows,level)
        out+=chunk(b'fdAT',struct.pack('!I',index*2)+compressed) if index else chunk(b'IDAT',compressed)
    return out+chunk(b'IEND',b'')

if __name__=='__main__':
    unittest.main()
