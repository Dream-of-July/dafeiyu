"""Offline group turns and real on-disk catalogues, with synthetic pictures only."""
import base64
import hashlib
import json
import sqlite3
import sys
import threading
import unittest
from unittest.mock import patch

import test_emoji_library as fixture
import test_mate_live as worker
from luo import emoji_library as lib, model, onebot, preview_image, qq, stickers, video


def image(data):
    return dict(type='image',data=dict(file='base64://'+base64.b64encode(data).decode()))


class Own(unittest.TestCase):
    def setUp(self):
        self.fx = fixture.Checks()
        self.fx.setUp()
        self.addCleanup(self.fx.doCleanups)
        self.album = self.fx.gallery
        self.db = self.fx.db

    def test_animation_and_grid(self):
        data = fixture.gif(6)
        key = self.album.keep('group:10',data,' 猫猫翻白眼 ',100)
        self.assertTrue(key)
        self.assertEqual(self.album.keep('group:30',data,'改写',101),key)
        self.fx.reload()
        for room in self.fx.rooms:
            self.assertTrue(self.fx.gallery.available(self.db,'group:'+room,101,'lively',key))
            row, = self.fx.gallery.page()['items']
            self.assertEqual((row['mine'],row['note']),(True,'猫猫翻白眼'))
            self.assertEqual(base64.b64decode(self.fx.gallery.resolve(key).split(',')[1]),data)
        with patch.object(preview_image,'moments',return_value=3):
            self.assertFalse(self.album.keep('group:10',fixture.png(),'格子',101))

    def test_scope(self):
        local = self.album.keep('group:20',fixture.png(),'围观',100)
        self.assertTrue(self.album.resolve(local))
        self.assertTrue(self.album.available(self.db,'group:10',100,'normal',local))
        # A second posting adds provenance, never a second file.
        self.assertEqual(self.album.keep('group:10',fixture.png(),'围观',101),local)
        self.assertTrue(self.album.resolve(local))
        self.fx.reload()
        self.assertTrue(self.fx.gallery.available(self.db,'group:30',101,'normal',local))
        self.album = self.fx.gallery
        public = self.album.keep('group:10',fixture.png(1),'猫',101)
        self.album.review(public,'disabled')
        self.album.review(public,'removed')
        for r in ('10','30'):
            self.assertFalse(self.album.keep('group:'+r,fixture.png(1),'覆盖',102))
            self.assertFalse(self.album.resolve(public))
        self.assertFalse(self.album.available(self.db,'group:20',102,'normal',public))
        self.album.blocked.add(hashlib.sha256(fixture.png(2)).hexdigest())
        self.assertFalse(self.album.keep('group:10',fixture.png(2),'猫',100))
        self.assertFalse(lib.Library(self.fx.home,self.fx.bot,['40']).resolve(public))

    def test_picture_once_collected_in_a_protected_room(self):
        key, = self.fx.pending(room='20')
        self.assertEqual(self.album.keep('group:10',fixture.png(),'气鼓鼓的鱼',100),key)
        self.assertTrue(self.album.resolve(key))
        self.assertTrue(self.album.available(self.db,'group:30',100,'normal',key))

    def test_search_and_ack(self):
        a,b,c,d = [self.album.keep('group:10',fixture.png(i),note,100)
                   for i,note in enumerate(('小猫翻白眼','猫翻白眼','猫猫','恭喜中奖'))]
        self.album.used(self.db,'group:10',a,1)
        search = lambda words: [x['id'] for x in self.album.search(self.db,'group:10',words,90000,'lively')]
        self.assertEqual(search('猫翻白眼'),[b,a,c])
        self.assertEqual(search('庆祝'),[d])
        self.assertEqual(search('月亮'),[])
        self.assertEqual(search('哈哈哈'),[])
        self.album.used(self.db,'group:10',b,89999)
        self.assertEqual(search('猫翻白眼'),[a,c])
        self.assertEqual(self.album.search(self.db,'group:10','猫',90000,'normal'),[])

    def test_note_review_and_rollback_format(self):
        key = self.album.keep('group:10',fixture.png(),'举手',1)
        self.album.review(key,'disabled',note='  恭喜  ')
        row = self.album.review(key,'approved')
        self.assertEqual((row['usable'],row['note']),(True,'恭喜'))
        with self.assertRaises(ValueError):
            self.album.review(key,'approved',note='猫'*41)
        doc = json.loads(self.album.catalog.read_text())
        self.assertEqual(doc['version'],2)
        for rec in doc['entries'].values():
            self.assertNotIn('groups',rec)
            if rec['state']=='approved':
                self.assertIn(rec['intent'],stickers._INTENTS)


    def test_pending_conversion_and_untouched_old_record(self):
        key, = self.fx.pending()
        other, = self.fx.pending(data=fixture.png(1))
        doc = json.loads(self.album.catalog.read_bytes())
        h = self.album._keys[other]
        self.fx.reload()
        a = self.fx.gallery
        self.assertEqual(a.page('group:10')['stats']['pending'],2)
        self.assertEqual(a.keep('group:10',fixture.png(),'猫咪',123),key)
        self.assertTrue(a.resolve(key))
        self.assertEqual(json.loads(a.catalog.read_bytes())['entries'][h],doc['entries'][h])
        rec = a.doc['entries'][h]
        self.assertEqual(rec['from'],['group:10'])
        self.assertEqual(a.keep('group:10',fixture.png(1),'笑死',123),other)
        self.assertTrue(a.resolve(other))
        self.assertEqual(a.keep('group:30',fixture.png(1),'重新存',125),other)

    def test_old_review_once_including_already_approved(self):
        first, = self.fx.pending()
        rec = self.album.doc['entries'][self.album._keys[first]]
        rec.update(vision='惊讶',state='approved',intent='惊讶',note='惊讶',reason=lib._AUTO)
        second, = self.fx.pending(data=fixture.png(1))
        self.assertEqual(self.album.page('group:10','auto')['total'],2)
        self.fx.batch(lambda images:{'图A':'无语','图B':'不要'})
        self.fx.reload()
        self.assertTrue(self.fx.gallery.resolve(first))
        self.assertTrue(self.fx.gallery.available(self.db,'group:30',100,'normal',first))
        self.assertNotIn(second,self.fx.gallery._keys)
        row, = self.fx.gallery.page('group:10')['items']
        self.assertEqual((row['mine'],row['note'],row['auto_reviewable']),(True,'无语',False))
        self.fx.batch(lambda images:self.fail('repeated'))

    def test_old_deny_and_invalid_note(self):
        key, = self.fx.pending()
        rec = self.album.doc['entries'][self.album._keys[key]]
        rec.update(vision='deny',state='disabled',reason=lib._DENIED)
        self.album._save()
        self.assertFalse(self.album.keep('group:30',fixture.png(),'不能跨群重收',123))
        self.assertTrue(self.album.page('group:10')['items'][0]['locked'])
        self.fx.batch()
        self.assertNotIn('vision',self.album.doc['entries'][self.album._keys[key]])
        self.assertTrue(self.album.resolve(key))
        self.assertTrue(self.album.available(self.db,'group:30',100,'normal',key))
        for i in range(1,4):self.fx.pending(data=fixture.png(i))
        for n in range(3):
            self.fx.batch(lambda images:{'图A':'空'*41,'图B':'   ','图C':1})
            rows=self.album.page('group:10','pending')['items']
            self.assertEqual(len(rows),3)
            for row in rows:
                self.assertFalse(row['usable'])
                self.assertEqual(row['auto_reviewable'],n<2)

    def test_old_still_only_changes_after_grid(self):
        still = fixture.png(8)
        digest = hashlib.sha256(still).hexdigest()
        lib._write(self.album.root/('still-'+digest+'.png'),still)
        for i,frames in enumerate((0,2)):
            data = fixture.gif(i)
            key, = self.fx.pending(data=data)
            rec = self.album.doc['entries'][self.album._keys[key]]
            rec.update(frame=digest,frame_size=len(still),ext='png',vision='疑惑')
            rec.update(still=True,state='approved',intent='疑惑')
            def resolved():
                return base64.b64decode(self.album.resolve(key).split(',')[1])
            self.assertEqual(resolved(),still)
            original = 'data:image/gif;base64,'+base64.b64encode(data).decode()
            shown = 'data:image/jpeg;base64,'+base64.b64encode(still).decode()
            with patch.object(preview_image,'model_image',return_value=shown) as render, \
                    patch.object(preview_image,'moments',return_value=frames):
                self.fx.batch()
                row = self.album._meta(key)
            render.assert_called_once_with(original)
            self.assertEqual((row['mine'],row['note'],row['still']),(True,'无语',not frames))
            self.assertEqual(resolved(),data if frames else still)
            self.assertTrue(self.album.resolve(key))

    def test_empty_bound_library_can_keep_first_image(self):
        from luo import studio, owner
        self.addCleanup(owner.configure,owner.name,owner.pronoun)
        home = self.fx.home/'new'
        plan = dict(bot='900',rooms=['10'])
        # Stop before transport or background workers can start.
        class Opened(Exception):pass
        def opened(app):
            self.assertIsInstance(app.album,lib.Library)
            self.assertEqual(app.album.stats()['total'],0)
            self.assertTrue(app.album.keep('group:10',fixture.png(),'小猫',100))
            raise Opened()
        with patch.object(studio.liveconfig,'load',return_value=('ready',plan)), patch.object(studio,'Pool',opened):
            with self.assertRaises(Opened):
                studio.Studio(home)
        self.assertEqual(lib.Library(home,'900',['10']).page('group:10')['items'][0]['note'],'小猫')

    def test_review_api(self):
        import test_workbench_v4 as workbench
        wb = workbench.Workbench()
        wb.setUp()
        self.addCleanup(wb.doCleanups)
        app = wb.app
        app.directory.link = lambda *a:'local'
        app.album = lib.Library(app.home,app.bot,app.rooms)
        key = app.album.keep('group:'+workbench.ROOM,fixture.png(),'恭喜',1)
        page = wb.post('album')
        item, = page['items']
        self.assertEqual((page['reviews'],page['stats']['space']),(10,1_000_000_000))
        self.assertGreater(page['stats']['bytes'],0)
        self.assertEqual((item['mine'],item['note']),(True,'恭喜'))
        wb.post('review-sticker',dict(key=key,note='猫'*41),400)
        self.assertEqual(wb.post('review-sticker',dict(key=key,note='猫'))['note'],'猫')
        self.assertFalse(wb.post('review-sticker',dict(key=key,state='disabled'))['usable'])
        self.assertTrue(wb.post('review-sticker',dict(key=key,state='approved'))['usable'])

    def test_note_only_enables_old_entry(self):
        key, = self.fx.pending()
        row = self.album.review(key,'approved',note='猫猫')
        self.assertEqual((row['intent'],row['usable'],row['mine']),('会心一笑',True,False))
        self.assertTrue(self.album.available(self.db,'group:30',100,'normal',key))


class Turns(unittest.TestCase):
    def setUp(self):
        w = self.w = worker.Worker()
        w.setUp()
        self.addCleanup(w.doCleanups)
        self.album = w.app.album = lib.Library(w.path.parent,'999',['10','20'])

    def send_images(self, *parts):
        self.w.add([dict(type='text',data=dict(text='大肥鱼，看图')),*parts])

    def test_attached_only_and_silent(self):
        w = self.w
        self.send_images(image(fixture.png()),dict(type='node',data=dict(content=[image(fixture.png(1))])),
                         image(fixture.png(2)))
        w.step()
        w.live.mate.pictures.clear()
        w.script.append(dict(keep={'图Z':'没附','图B':'转发','图A':' 普通图 ','图C':'第三张'}))
        w.drain()
        self.assertEqual(len(w.calls[0][2]),3)
        self.assertEqual({x['note'] for x in self.album.page()['items']},{'普通图','第三张'})
        self.assertFalse(w.sent)

    def test_passes_a_picture_on_as_it_is(self):
        w = self.w
        w.app.controls.update(stickers='off',collect=False)
        self.send_images(image(fixture.png(5)),image(fixture.png(6)))
        w.script.append(dict(say=['喏'],forward='图B'))
        w.drain()
        # The picture goes first. If QQ refuses it, 喏 is not said.
        self.assertEqual([x for _,x in w.sent],[[image(fixture.png(6))],[dict(type='text',data=dict(text='喏'))]])
        self.assertEqual(self.album.stats()['total'],0)
        self.assertEqual(w.db.execute("SELECT count(*) FROM display_media d JOIN lines l USING(room,mid) WHERE l.side='self'").fetchone(),(1,))
        line = w.db.execute("SELECT seq%1000 FROM lines WHERE mid='1'").fetchone()[0]
        w.now += 60
        w.add('大肥鱼，转发刚才第一张')
        w.script.append(dict(forward=f'#{line}',sticker=f'#{line}'))
        w.drain()
        self.assertEqual(w.sent[-1][1],[image(fixture.png(5))])
        self.assertEqual(len(w.sent),3)

    def test_passes_the_animation_on_and_never_its_grid(self):
        w = self.w
        data = fixture.gif(6)
        self.send_images(image(data))
        w.script.append(dict(forward='图A'))
        w.drain()
        self.assertEqual(w.sent[-1][1],[image(data)])
        w.now += 60
        self.send_images(image(data))
        w.step()
        # A big animation is kept as a grid, and what it was made from is only in memory.
        grid = b'\xff\xd8\xff\xfe\0\x20'+preview_image._MARK+b'6'+b'\xff'*30
        self.assertEqual(preview_image.moments(grid),6)
        w.db.execute('UPDATE display_media SET body=? WHERE mid=?',(grid,str(w.index)))
        w.db.commit()
        w.script.extend([dict(say=['喏'],forward='图A'),dict(say=['动图找不到了'])])
        w.drain()
        self.assertEqual(w.texts()[-1],'动图找不到了')
        self.assertEqual(len(w.sent),2)

    def relaying(self, *messages):
        """Lines the group already has, and QQ's own record of them."""
        w = self.w
        known, asked = {}, []
        for parts in messages:
            w.add(parts,uid='102')
            known[str(w.index)] = dict(group_id=10,message_id=w.index,message=parts)
        def call(action,room,params,guard,**kw):
            self.assertEqual((action,room,kw),('get_msg','10',dict(extension=True)))
            self.assertTrue(guard())
            asked.append(params['message_id'])
            return known[str(params['message_id'])]
        w.wire._admin_call = call
        def send(room,segments,guard):
            self.assertTrue(guard())
            if segments[0]['type']!='forward':
                segments = onebot._segments(segments,room)
            w.sent.append((room,segments))
            return w.receipts.popleft() if w.receipts else ('sent',str(8000+len(w.sent)))
        w.wire.send = send
        w.drain()
        return known, asked

    def ask(self, *answers):
        w = self.w
        w.now += 60
        w.add('大肥鱼，转发一下')
        w.script.extend(answers)
        w.drain()

    def line(self, mid):
        return '#%d' % self.w.db.execute('SELECT seq%1000 FROM lines WHERE mid=?',(mid,)).fetchone()[0]

    def test_passes_any_message_on(self):
        w = self.w
        w.script.extend([dict(say=[])]*9)
        text = lambda words: dict(type='text',data=dict(text=words))
        known,_ = self.relaying([text('明天八点集合')],[dict(type='record',data=dict(file='a.amr'))],
                      [dict(type='json',data=dict(data='{"prompt":"卡片"}'))],[text('看'),image(fixture.png(5))],
                      [dict(type='file',data=dict(file='表.xlsx',file_id='/abc-1',url='https://example.test/x',name='表.xlsx',size=9))])
        w.script.clear()
        for mid in '1234':
            self.ask(dict(say=['喏'],forward=self.line(mid)))
            self.assertEqual([x for _,x in w.sent[-2:]],[[dict(type='forward',data=dict(id=mid))],[text('喏')]])
        self.ask(dict(forward=self.line('5')))
        self.assertEqual(w.sent[-1][1],[dict(type='file',data=dict(file_id='/abc-1',name='表.xlsx'))])
        self.assertEqual([x for x, in w.db.execute("SELECT body FROM lines WHERE side='self' AND body LIKE '[转发%' ORDER BY seq")],
                         ['[转发的消息]']*4+['[转发的文件]'])
        self.assertEqual(self.album.stats()['total'],0)

    def test_does_not_claim_what_did_not_go_out(self):
        w = self.w
        w.script.extend([dict(say=[])]*9)
        text = [dict(type='text',data=dict(text='明天八点集合'))]
        known,asked = self.relaying(text,[dict(type='at',data=dict(qq='all'))],text,text)
        w.script.clear()
        known['3']['group_id'] = 20
        for mid in '23':
            self.ask(dict(say=['转好了'],forward=self.line(mid)),dict(say=['转不了'+mid]))
        w.withdrawn.add(('10','4'))
        self.ask(dict(say=['转好了'],forward='#4'),dict(say=['撤回啦']))
        self.assertNotIn(4,asked)
        w.receipts.append(('failed',''))
        self.ask(dict(say=['转好了'],forward=self.line('1')))
        self.assertEqual([x[0]['type'] for _,x in w.sent],['text']*3+['forward'])
        self.assertNotIn('转好了',str(w.sent))
        self.assertIn('转发没成功',w.db.execute('SELECT summary FROM lookup_log ORDER BY ts DESC,rowid DESC').fetchone()[0])

    def test_a_message_withdrawn_while_waiting_stays_unsent(self):
        w = self.w
        w.script.extend([dict(say=[])]*9)
        text = [dict(type='text',data=dict(text='明天八点集合'))]
        file = [dict(type='file',data=dict(file='a.zip',name='a.zip',file_id='/abc'))]
        self.relaying(file,text)
        w.script.clear()
        real = w.wire._admin_call
        for mid in '12':
            def call(action,room,params,guard,**kw):
                answer = real(action,room,params,guard,**kw)
                w.withdrawn.add(('10',mid))  # Taken back right after QQ was asked.
                return answer
            w.wire._admin_call = call
            self.ask(dict(say=['喏'],forward=self.line(mid)))
        self.assertEqual(list(w.sent),[])

    def test_forward_on_the_wire(self):
        import test_bili_card as cards
        chat = cards.Chat()
        wire = chat.wire('999',['10'])
        self.assertEqual(wire.send('10',[dict(type='forward',data=dict(id='-12'))],lambda:True),('sent','8001'))
        self.assertEqual(chat.frames,[('forward_group_single_msg',dict(group_id=10,message_id=-12))])
        file = dict(file_id='/abc',name='a.zip')
        self.assertEqual(wire.send('10',[dict(type='file',data=file)],lambda:True)[0],'sent')
        self.assertEqual(chat.frames[-1],('send_group_msg',dict(group_id=10,message=[dict(type='file',data=file)])))
        for part in (dict(type='forward',data=dict(id='1',group_id=20)),dict(type='forward',data=dict(id='x y')),
                     dict(type='forward',data={}),dict(type='file',data=dict(file,url='file:///etc/hosts')),
                     dict(type='file',data=dict(file,name='../a')),dict(type='file',data=dict(name='a.zip'))):
            self.assertEqual(wire.send('10',[part],lambda:True),('failed',''))
        self.assertEqual(wire.send('20',[dict(type='forward',data=dict(id='1'))],lambda:True),('failed',''))
        self.assertEqual(len(chat.frames),2)

    def test_says_so_when_the_picture_is_gone(self):
        w = self.w
        for words in ('#999','那张猫',12):
            count = len(w.sent)
            w.now += 60
            w.add('大肥鱼，转发一下')
            w.script.extend([dict(say=['转好了'],forward=words),dict(say=['找不到了'+str(words)])] if words!=12
                            else [dict(say=['啥图'],forward=words)])
            w.drain()
            self.assertEqual(len(w.sent),count+1)
        self.send_images(image(fixture.png(5)))
        w.step()
        w.withdrawn.add(('10',str(w.index)))
        w.script.extend([dict(say=['转好了'],forward='图A'),dict(say=['被撤回啦'])])
        w.drain()
        self.assertFalse(any(part['type']=='image' for _,parts in w.sent for part in parts))
        self.assertNotIn('转好了',w.texts())

    def test_limits_and_collect_off(self):
        w = self.w
        self.send_images(*(image(fixture.png(i)) for i in range(3)))
        w.script.append(dict(say=['收到'],keep={'图A':'甲','图B':'乙','图C':'丙'}))
        w.drain()
        self.assertEqual(w.texts(),['收到'])
        self.assertEqual(self.album.stats()['total'],2)
        w.app.controls['collect']=False
        self.send_images(image(fixture.png(4)))
        w.script.append(dict(keep={'图A':'不存'}))
        w.drain()
        self.assertNotIn('"keep"',w.calls[-1][0])
        self.assertEqual(self.album.stats()['total'],2)

    def test_told_when_she_already_has_it(self):
        w = self.w
        self.send_images(image(fixture.png()))
        w.script.append(dict(say=['存啦'],keep={'图A':'猫'}))
        w.drain()
        self.send_images(image(fixture.png()))
        w.script.extend([dict(say=['又存啦'],keep={'图A':'猫'}),dict(say=['这张我早有了'])])
        w.drain()
        self.assertEqual(w.texts(),['存啦','这张我早有了'])
        self.assertIn('早就存过',w.calls[-1][1].text)
        self.assertEqual(self.album.stats()['total'],1)

    def test_told_before_she_says_it_is_saved(self):
        w = self.w
        self.album.blocked.add(hashlib.sha256(fixture.png()).hexdigest())
        self.send_images(image(fixture.png()))
        w.script.extend([dict(say=['存啦'],keep={'图A':'猫'}),dict(say=['这张存不了诶'])])
        w.drain()
        self.assertEqual(w.texts(),['这张存不了诶'])
        self.assertIn('存不进去',w.calls[-1][1].text)
        # Nothing to say means nothing to correct.
        self.send_images(image(fixture.png()))
        w.script.append(dict(keep={'图A':'猫'}))
        w.drain()
        self.assertEqual((len(w.calls),self.album.stats()['total']),(3,0))

    @unittest.skipUnless(preview_image.native.IMAGE_TOOLS and sys.platform=='darwin','Uses the macOS grid tools')
    def test_large_animation_is_kept_and_sent_whole(self):
        import test_moving_pictures as moving
        w = self.w
        data = moving.gif([moving.RED,moving.GREEN,moving.BLUE]*10,size=400)
        self.assertGreater(len(data),qq._MAX_IMAGE)
        made = preview_image.readable(data)
        self.assertGreater(preview_image.moments(made),1)
        self.assertEqual(preview_image.original(made),data)
        self.send_images(image(fixture.png()))
        w.step()
        pictures = w.live.mate.pictures  # as the QQ download leaves it: the grid, not the animation
        for key,(at,_) in list(pictures.items()):
            pictures[key] = at,(qq._image_uri({'file_id':'x'},'10',lambda *_:made),)
        w.script.append(dict(say=['存啦'],keep={'图A':'三色闪灯'+'长'*60}))
        w.drain()
        item, = self.album.page('group:10')['items']
        self.assertEqual(len(item['note']),40)
        kept = self.album.resolve(item['id'])
        self.assertEqual(base64.b64decode(kept.split(',')[1]),data)
        part = image(data)
        self.assertEqual(onebot._segments([part],'10'),[part])
        with patch.object(preview_image,'_ORIGINALS',{}):
            self.assertEqual(preview_image.original(made),made)
            self.assertFalse(self.album.can_keep('group:10',made))

    def test_failure_recall_and_cancel(self):
        w = self.w
        def fail():
            raise model.ModelError('budget')
        def withdraw():
            w.withdrawn.add(('10',str(w.index)))
            return dict(keep={'图A':'撤回'})
        def cancel():
            w.live.mate.cancel('10')
            return dict(keep={'图A':'取消'})
        for i,answer in enumerate((fail,withdraw,cancel)):
            self.send_images(image(fixture.png(i)))
            w.script.append(answer)
            w.step()
            w.now += 10
            w.step()
            self.assertEqual(self.album.stats()['total'],0)
        self.assertEqual(len(w.calls),3)

    def test_pick_and_claim_recheck(self):
        w = self.w
        key = self.album.keep('group:10',fixture.png(),'猫咪翻白眼',1)
        def pick():
            self.thread = w.live.mate.threads['10']
            return dict(pick=1)
        w.script.extend([dict(sticker='翻白眼'),pick])
        w.add()
        w.step()
        w.now += 7
        w.step()
        self.assertEqual(w.calls[-1][1]['task'],'挑表情')
        self.assertEqual(len(w.calls[-1][2]),1)
        self.assertIs(self.thread,w.live.mate.threads['10'])
        self.album.review(key,'disabled')
        w.drain()
        self.assertFalse(w.sent)
        self.assertFalse(w.db.execute('SELECT 1 FROM sticker_usage').fetchone())

    def test_group_sends_from_other_group_and_private(self):
        w=self.w
        for i,place in enumerate(('group:20','private:20')):
            data=fixture.png(i)
            key=self.album.keep(place,data,'猫咪'+str(i),1)
            w.script.extend([dict(sticker='猫咪'+str(i)),dict(pick=1)])
            w.add()
            w.drain()
            self.assertEqual(w.sent[-1][1][0]['data']['file'],image(data)['data']['file'])
            self.assertEqual(w.db.execute('SELECT room FROM sticker_usage WHERE sticker=?',(key,)).fetchone()[0],'10')
        self.assertEqual(len(w.sent),2)

    def test_pick_errors_preserve_speech(self):
        w = self.w
        self.album.keep('group:10',fixture.png(),'小猫',1)
        def error():
            raise model.ModelError('budget')
        w.add()
        w.script.extend([dict(say=['好呀'],sticker='小猫'),error])
        w.drain()
        self.assertEqual(w.calls[-1][1]['task'],'挑表情')
        self.assertEqual(w.texts(),['好呀'])
        # Nothing fits. She is told before she speaks, so 喏 never goes out alone.
        for i,result in enumerate((dict(pick=0),dict(pick=2),dict(pick=True))):
            w.add()
            w.script.extend([dict(say=['喏'],sticker='小猫'),result,dict(say=['没找着'+str(i)],sticker='小猫')])
            w.drain()
            self.assertIn('没翻到能发的表情包',w.calls[-1][1].text)
            self.assertIn('这次没有表情包可发',w.calls[-1][1].text)
            self.assertEqual(w.texts()[1:],['没找着'+str(n) for n in range(i+1)])

    def test_sends_the_picture_just_posted(self):
        w = self.w
        key = self.album.keep('group:20',fixture.png(),'小猫',1)
        for i in range(8):
            self.album.keep('group:20',fixture.png(20+i),'小猫'+str(i),2)
        for i in range(2):  # Asked twice on one day, sent twice.
            self.send_images(image(fixture.png()))
            w.script.append(dict(say=['喏'],sticker='图A',keep={'图A':'小猫'}))
            w.drain()
            self.assertEqual(len(w.calls),i+1)
            self.assertEqual(w.sent[-1][1][0]['data']['file'],image(fixture.png())['data']['file'])
        self.assertEqual(w.texts(),['喏','喏'])
        self.assertEqual([x for x, in w.db.execute('SELECT sticker FROM sticker_usage')],[key])

    def test_sends_a_new_picture_only_after_saving_it(self):
        w = self.w
        self.album.keep('group:10',fixture.png(9),'小狗',1)
        self.send_images(image(fixture.png()))
        w.script.extend([dict(say=['喏'],sticker='图A'),dict(say=['拿去'],sticker='图A',keep={'图A':'小猫'})])
        w.drain()
        self.assertIn('还没存过',w.calls[1][1].text)
        self.assertEqual(w.texts(),['拿去'])
        self.assertEqual(w.sent[-1][1][0]['data']['file'],image(fixture.png())['data']['file'])
        self.assertEqual(self.album.stats()['total'],2)
        w.app.controls['collect'] = False
        self.send_images(image(fixture.png(1)))
        w.script.extend([dict(say=['喏'],sticker='图A'),dict(say=['我没有这张'])])
        w.drain()
        self.assertIn('没翻到能发的表情包',w.calls[-1][1].text)
        self.assertEqual((w.texts()[-1],self.album.stats()['total']),('我没有这张',2))

    def test_an_earlier_picture_is_meant_by_its_line(self):
        """The follow-up carries no picture any more: 你怎么不发, 快发."""
        w = self.w
        self.album.keep('group:20',fixture.png(9),'小狗',1)
        self.send_images(image(fixture.png()))
        w.script.append(dict(say=['好可爱']))
        w.drain()
        w.live.mate.pictures.clear()
        w.add('大肥鱼快发')
        w.script.append(dict(say=['喏'],sticker='#1',keep={'图A':'小猫'}))
        w.drain()
        self.assertEqual(w.calls[-1][1].image_counts[-1],0)
        self.assertEqual(w.sent[-1][1][0]['data']['file'],image(fixture.png())['data']['file'])
        self.assertEqual([x['note'] for x in self.album.page()['items']][:1],['小猫'])
        w.withdrawn.add(('10','1'))
        w.add('大肥鱼再发一次')
        w.script.extend([dict(say=['喏'],sticker='#1'),dict(say=['那张没了'])])
        w.drain()
        self.assertEqual(w.texts()[-1],'那张没了')

    def test_a_refused_or_unknown_picture_is_never_sent(self):
        w = self.w
        self.album.keep('group:10',fixture.png(9),'小狗',1)
        key = self.album.keep('group:10',fixture.png(),'小猫',1)
        self.album.review(key,'disabled')
        for tag in ('图A','图Z'):
            self.send_images(image(fixture.png()))
            w.script.extend([dict(say=['喏'],sticker=tag,keep={}),dict(say=['不给'+tag[-1]])])
            w.drain()
        self.assertEqual(w.texts(),['不给A','不给Z'])
        self.assertEqual(len(w.sent),2)

    def test_a_question_does_not_stop_a_sticker(self):
        w = self.w
        self.album.keep('group:10',fixture.png(),'小猫',1)
        w.add('大肥鱼，能不能帮我发个小猫的表情包？')
        w.script.extend([dict(sticker='小猫'),dict(pick=1)])
        w.drain()
        self.assertEqual(w.sent[-1][1][0]['type'],'image')

    def test_animation_wire_and_history(self):
        w = self.w
        data = fixture.gif(4)
        self.album.keep('group:10',data,'猫猫摇头',1)
        w.script.extend([dict(sticker='摇头'),dict(pick=1)])
        w.add()
        w.drain()
        part = image(data)
        self.assertEqual(onebot._segments([part],'10'),[part])
        part['data'].update(sub_type=1,summary='[动画表情]')
        self.assertEqual(w.sent,[('10',[part])])
        self.assertEqual(w.db.execute("SELECT body FROM lines WHERE side='self'").fetchone(),('[表情：猫猫摇头]',))
        part['data']['sub_type']=True
        with self.assertRaises(ValueError):
            onebot._segments([part],'10')


    def test_video_slot_and_malformed_keep(self):
        w = self.w
        data = fixture.gif(9)
        self.send_images(image(data))
        attach = video.attach
        def with_video(*args):
            from dataclasses import replace
            view,images,used,missing = attach(*args)
            view = replace(view,images=tuple(('B',mid,i) for _,mid,i in view.images))
            return view,['data:image/png;base64,'+base64.b64encode(fixture.png()).decode(),*images],used,missing
        w.script.append(dict(keep={'图A':'视频','图B':'原图','图C':'没有'},say=['看见啦']))
        with patch.object(video,'attach',with_video):
            w.drain()
        item, = self.album.page('group:10')['items']
        self.assertEqual(item['note'],'原图')
        self.assertEqual(base64.b64decode(self.album.resolve(item['id']).split(',')[1]),data)
        self.send_images(image(fixture.png(5)),image(fixture.png(6)),image(fixture.png(7)))
        w.script.append(dict(keep={'图A':5,'图B':' '*8,'图C':['长']},say=['也看到了']))
        w.drain()
        self.assertEqual(w.texts(),['看见啦','也看到了'])
        self.assertEqual(self.album.stats()['total'],1)

    def test_no_automatic_collection_or_own_message(self):
        w = self.w
        sticker = image(fixture.png())
        sticker['data'].update(summary='[动画表情]',sub_type=1)
        self.send_images(sticker)
        w.script.append(dict(say=['看完了']))
        w.drain()
        self.assertEqual(len(w.calls[0][2]),1)
        self.assertEqual(self.album.stats()['total'],0)
        self.assertIn('"keep"',w.calls[0][0])
        self.assertIn('这次没有表情包可发。',w.calls[0][1].text)
        w.add('[CQ:reply,id=8001]大肥鱼，再看看')
        w.script.append(dict(keep={'图A':'自己发的'}))
        w.live.mate.pictures.clear()
        with w.db:
            w.db.execute("DELETE FROM display_media WHERE mid='1'")
            w.db.execute("UPDATE lines SET body='[原图1]' WHERE mid='8001'")
            w.db.execute("INSERT INTO display_media VALUES('10','8001',0,?,?)",(int(w.now),fixture.png(8)))
        w.drain()
        self.assertEqual(w.calls[-1][1].image_counts[-1],0)
        self.assertEqual(self.album.stats()['total'],0)

    def test_recalled_photo_from_another_peer(self):
        w = self.w
        w.add([image(fixture.png())],uid='102')
        w.add('大肥鱼，这图呢')
        def answer():
            w.withdrawn.add(('10','1'))
            return dict(keep={'图A':'已被撤回'})
        w.script.append(answer)
        w.drain()
        self.assertEqual(len(w.calls[0][2]),1)
        self.assertEqual(self.album.stats()['total'],0)

    def test_pick_second_and_recheck_cooldown(self):
        w = self.w
        for i in range(6):
            self.album.keep('group:10',fixture.png(i),'小猫'+str(i),1)
        w.script.extend([dict(sticker='小猫'),dict(pick=2)])
        w.add()
        w.drain()
        _,payload,images = w.calls[-1]
        self.assertEqual((len(images),len(payload['notes'])),(4,4))
        self.assertEqual(payload['sticker'],'小猫')
        self.assertEqual(w.sent[0][1][0]['data']['file'],image(fixture.png(int(payload['notes'][1][-1])))['data']['file'])
        w.script.extend([dict(sticker='小猫'),dict(pick=1)])
        w.add()
        w.step()
        w.now += 10
        w.step()
        key = w.live.mate.outbox['10'].bubbles[0]['sticker']
        self.album.used(w.db,'group:10',key,w.now)
        w.db.commit()
        w.drain()
        self.assertEqual(len(w.sent),1)


    def test_picker_uses_chat_pool_and_daily_ledger(self):
        from luo.studio import Pool, CallGate
        w = self.w
        self.album.keep('group:10',fixture.png(),'猫猫',1)
        app = w.app
        app.settings.update(daily=2,tokens=250000)
        app.meter = sqlite3.connect(':memory:')
        self.addCleanup(app.meter.close)
        app.meter.row_factory = sqlite3.Row
        app.meter.execute('CREATE TABLE ops(ts,lane,task,outcome,prompt,completion,charged)')
        app.meter_gate = CallGate()
        app.session = dict(lane='local',base='http://127.0.0.1:18766/v1',model='synthetic')
        app.stop,app.halt = threading.Event(),threading.Event()
        app.links = None
        w.model = Pool(app)
        def answer(**data):
            return dict(choices=[dict(message=dict(content=json.dumps(data)))],
                        usage=dict(prompt_tokens=101,completion_tokens=19,total_tokens=120))
        with patch.object(model,'_post',side_effect=[answer(sticker='猫'),answer(pick=1)]) as post:
            w.add()
            w.drain()
            self.assertEqual(post.call_count,2)
            self.assertEqual([tuple(r) for r in app.meter.execute('SELECT lane,task,charged FROM ops')],
                             [('local','群聊',120),('local','挑表情',120)])
            self.assertEqual(w.model.usage(w.now)['calls'],2)
            self.assertEqual(len(w.sent),1)
