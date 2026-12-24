"""Animations reach the model as a grid of moments. Made-up pictures only."""
import base64
import json
import re
import sqlite3
import struct
import subprocess
import sys
import tempfile
import unittest
import zlib
from pathlib import Path
from unittest.mock import Mock, patch
import test_emoji_library as fixture
from luo import anthropic, model, preview_image, qq_media

RED,GREEN,BLUE,WHITE=(255,0,0),(0,255,0),(0,0,255),(255,255,255)

def gif(frames, size=48, wait=10):
    """frames: a colour, or (colour, hundredths of a second)."""
    # Every pixel is colour 1, so the frames differ only in what colour 1 is.
    bits=nbits=0
    packed=bytearray()
    # Two-bit pixels, and a clear code before the codes would grow wider.
    for i in range(size*size):
        for code in ([4,1] if i%2==0 else [1]):
            bits|=code<<nbits
            nbits+=3
            while nbits>=8:
                packed.append(bits&255)
                bits>>=8
                nbits-=8
    bits|=5<<nbits
    packed+=bits.to_bytes(2,'little')
    blocks=b''.join(bytes([len(packed[i:i+255])])+packed[i:i+255] for i in range(0,len(packed),255))
    out=b'GIF89a'+struct.pack('<HHBBB',size,size,0,0,0)
    for frame in frames:
        colour,delay=frame if isinstance(frame[0],tuple) else (frame,wait)
        out+=b'!\xf9\x04\x04'+struct.pack('<H',delay)+b'\0\0'+b','+struct.pack('<HHHHB',0,0,size,size,0x81)
        out+=bytes((0,0,0))+bytes(colour)+bytes(6)+b'\x02'+blocks+b'\0'
    return out+b';'

def uri(data,kind='gif'):
    return f'data:image/{kind};base64,'+base64.b64encode(data).decode()

def cells(jpeg,cols,rows):
    """The colour in the middle of every cell, in reading order."""
    with tempfile.TemporaryDirectory() as folder:
        a,b=Path(folder)/'a.jpg',Path(folder)/'b.bmp'
        a.write_bytes(jpeg)
        subprocess.run(['/usr/bin/sips','-s','format','bmp',str(a),'--out',str(b)],check=True,capture_output=True)
        d=b.read_bytes()
    start,w,h,depth=struct.unpack('<I',d[10:14])[0],*struct.unpack('<ii',d[18:26]),struct.unpack('<H',d[28:30])[0]//8
    line=(w*depth+3)//4*4
    names={'red':RED,'green':GREEN,'blue':BLUE,'white':WHITE}
    out=[]
    for r in range(rows):
        for c in range(cols):
            x,y=int(w*(c+.5)/cols),int(abs(h)*(r+.5)/rows)
            at=start+(abs(h)-1-y if h>0 else y)*line+x*depth
            got=d[at+2],d[at+1],d[at]
            out.append(min(names,key=lambda n:sum(abs(p-q) for p,q in zip(names[n],got))))
    return out


class Moving(unittest.TestCase):
    def setUp(self):
        preview_image._model_grid.cache_clear()

    @unittest.skipUnless(sys.platform == 'darwin', 'Uses macOS image conversion or animation grid tools')
    def test_the_model_sees_more_than_the_first_frame(self):
        seen=base64.b64decode(preview_image.model_image(uri(gif([RED,GREEN,BLUE]))).split(',')[1])
        self.assertEqual(cells(seen,3,1),['red','green','blue'])

    @unittest.skipUnless(sys.platform == 'darwin', 'Uses macOS image conversion or animation grid tools')
    def test_every_moment_is_there_in_order(self):
        grid=preview_image.grid(gif([RED,GREEN,BLUE]))
        self.assertEqual(preview_image.moments(grid),3)
        self.assertEqual(cells(grid,3,1),['red','green','blue'])

    @unittest.skipUnless(sys.platform == 'darwin', 'Uses macOS image conversion or animation grid tools')
    def test_a_long_animation_keeps_its_start_its_end_and_what_is_held(self):
        # The green caption is one frame out of sixty, but it stays up for most of the time.
        grid=preview_image.grid(gif([RED]*40+[(GREEN,600)]+[WHITE]*18+[BLUE],wait=4))
        got=cells(grid,3,3)
        self.assertEqual((got[0],got[-1],len(got)),('red','blue',9))
        self.assertIn('green',got)

    @unittest.skipUnless(sys.platform == 'darwin', 'Uses macOS image conversion or animation grid tools')
    def test_the_model_is_given_the_grid_and_told_what_it_is(self):
        moving=preview_image.model_image(uri(gif([RED,BLUE])))
        plain=uri(preview_image.preview(gif([GREEN])),'jpeg')
        self.assertTrue(moving.startswith('data:image/jpeg;base64,'))
        note=preview_image.explain([plain,moving])
        db=sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        body=model.Model(db,env=dict(LUO_BASE_URL='http://127.0.0.1:9/v1',LUO_MODEL='m'))._request('s',{'a':1},[plain,moving])[1]
        parts=json.loads(body)['messages'][1]['content']
        self.assertEqual([p['type'] for p in parts],['text','image_url','image_url'])  # The gateway takes five parts at most.
        self.assertEqual(parts[0]['text'],'{"a":1}\n\n'+note)
        self.assertEqual(parts[2]['image_url']['url'],moving)
        self.assertIn('第2张图是一段动图，按时间先后截了2格',note)
        self.assertNotIn('第1张',note)
        claude=anthropic.ClaudeModel(db,env=dict(LUO_ALLOW_REMOTE='1'))
        claude.vision_enabled,claude.model,claude.key=True,'m','k'
        body=claude._request('s',{'a':1},[moving,plain,moving])[0]
        parts=json.loads(body)['messages'][0]['content']
        self.assertEqual([p['type'] for p in parts],['text','image','image','image'])
        both=preview_image.explain([moving,plain,moving])
        self.assertTrue(parts[0]['text'].endswith(both))
        self.assertIn('第1张图是一段动图',both)
        self.assertIn('第3张图是一段动图',both)
        self.assertNotIn('第2张',both)
        self.assertEqual(both.count('每张动图里的格子是它自己一段画面的前后'),1)
        self.assertEqual(preview_image.explain([plain]),'')
        self.assertEqual(model._with_note(b'{}',[plain]),b'{}')
        self.assertEqual(model._with_note(b'{}',[moving]).decode(),'{}\n\n'+preview_image.explain([moving]))

    @unittest.skipUnless(sys.platform == 'darwin', 'Uses macOS image conversion or animation grid tools')
    def test_a_still_file_stays_one_picture(self):
        data=gif([RED])
        self.assertEqual(preview_image.grid(data),b'')
        still=base64.b64decode(preview_image.model_image(uri(data)).split(',')[1])
        self.assertEqual((preview_image.moments(still),cells(still,1,1)),(0,['red']))
        jpeg=uri(preview_image.preview(data),'jpeg')
        self.assertEqual(preview_image.model_image(jpeg),jpeg)

    @unittest.skipUnless(sys.platform == 'darwin', 'Uses macOS image conversion or animation grid tools')
    def test_without_the_system_tool_it_is_the_first_frame_as_before(self):
        run=subprocess.run
        def broken(args,**kw):
            if args[0]=='/usr/bin/osascript':raise subprocess.TimeoutExpired(args,5)
            return run(args,**kw)
        with patch.object(preview_image.subprocess,'run',broken):
            still=base64.b64decode(preview_image.model_image(uri(gif([RED,BLUE]))).split(',')[1])
        self.assertEqual(cells(still,1,1),['red'])
        self.assertEqual(preview_image.moments(still),0)

    @unittest.skipUnless(sys.platform == 'darwin', 'Uses macOS image conversion or animation grid tools')
    def test_out_of_time_it_shows_what_it_has(self):
        with patch.object(preview_image,'_SPARE',99):
            some=preview_image.grid(gif([RED]+[GREEN]*40+[BLUE]))
        self.assertEqual(preview_image.moments(some),2)
        self.assertEqual(cells(some,3,1)[:2],['red','green'])

    @unittest.skipUnless(sys.platform == 'darwin', 'Uses macOS image conversion or animation grid tools')
    def test_a_photo_seen_in_passing_keeps_a_readable_short_side(self):
        def png(w,h):
            part=lambda t,d:struct.pack('>I',len(d))+t+d+struct.pack('>I',zlib.crc32(t+d))
            return (b'\x89PNG\r\n\x1a\n'+part(b'IHDR',struct.pack('>IIBBBBB',w,h,8,2,0,0,0))
                    +part(b'IDAT',zlib.compress((b'\0'+bytes(range(256))*(w*3//256+1))[:w*3+1]*h))+part(b'IEND',b''))
        def size(picture):
            with tempfile.TemporaryDirectory() as folder:
                path=Path(folder)/'a'
                path.write_bytes(base64.b64decode(picture.split(',')[1]))
                out=subprocess.run(['/usr/bin/sips','-g','pixelWidth','-g','pixelHeight',str(path)],check=True,capture_output=True)
            return [int(n) for n in re.findall(rb': (\d+)',out.stdout)]
        self.assertEqual(size(preview_image.glimpse(uri(png(1500,2400),'png'))),[768,1229])
        self.assertEqual(size(preview_image.glimpse(uri(png(1080,4800),'png'))),[768,3413])
        self.assertEqual(size(preview_image.glimpse(uri(png(2400,1500),'png'))),[1229,768])
        grid=uri(preview_image.grid(gif([RED,GREEN],size=900)),'jpeg')
        for same in (uri(png(700,2400),'png'),grid,uri(gif([RED,GREEN],size=900))):
            self.assertEqual(preview_image.glimpse(same),same)
        with patch.object(preview_image,'preview',return_value=b''):
            broken=uri(png(1501,2400),'png')
            self.assertEqual(preview_image.glimpse(broken),broken)

    @unittest.skipUnless(sys.platform == 'darwin', 'Requires a successful macOS animation grid to cache')
    def test_one_picture_is_laid_out_once(self):
        picture=uri(gif([RED,BLUE]))
        with patch.object(preview_image,'grid',wraps=preview_image.grid) as made:
            self.assertEqual(preview_image.model_image(picture),preview_image.model_image(picture))
        self.assertEqual(made.call_count,1)

    @unittest.skipUnless(sys.platform == 'darwin', 'Uses macOS image conversion or animation grid tools')
    def test_a_gif_with_one_frame_is_converted_once(self):
        picture,started=uri(gif([RED])),[]
        run=subprocess.run
        def counted(args,**kw):
            started.append(args[0])
            return run(args,**kw)
        with patch.object(preview_image.subprocess,'run',counted):
            first=preview_image.model_image(picture)
            before=len(started)
            self.assertEqual([preview_image.model_image(picture) for _ in range(3)],[first]*3)
        self.assertTrue(first.startswith('data:image/jpeg;'))
        self.assertEqual((before>0,len(started)),(True,before))

    @unittest.skipUnless(sys.platform == 'darwin', 'Uses macOS image conversion or animation grid tools')
    def test_an_animation_that_ran_out_of_time_is_tried_again(self):
        picture,run=uri(gif([RED,BLUE])),subprocess.run
        def slow(args,**kw):
            if args[0]=='/usr/bin/osascript':raise subprocess.TimeoutExpired(args,5)
            return run(args,**kw)
        with patch.object(preview_image.subprocess,'run',slow):preview_image.model_image(picture)
        seen=base64.b64decode(preview_image.model_image(picture).split(',')[1])
        self.assertEqual(preview_image.moments(seen),2)

    @unittest.skipUnless(sys.platform == 'darwin', 'Uses macOS image conversion or animation grid tools')
    def test_a_small_picture_is_not_enlarged(self):
        def size(jpeg):
            with tempfile.TemporaryDirectory() as folder:
                path=Path(folder)/'a.jpg'
                path.write_bytes(jpeg)
                out=subprocess.run(['/usr/bin/sips','-g','pixelWidth','-g','pixelHeight',str(path)],check=True,capture_output=True).stdout
            return [int(line.split()[-1]) for line in out.splitlines()[1:]]
        self.assertEqual(size(preview_image.preview(gif([RED],size=120))),[120,120])
        self.assertEqual(size(preview_image.preview(gif([RED],size=1600))),[1280,1280])
        fx=fixture.Checks()
        fx.setUp()
        self.addCleanup(fx.doCleanups)
        fx.gallery.doc.update(autoRooms=['10'])
        fx.gallery._save()
        fx.reload()
        key,=fx.observe(data=gif([RED,BLUE],size=120),reviewer=fixture.good)
        self.assertEqual(size(base64.b64decode(fx.gallery.resolve(key,'10').split(',')[1])),[120,120])

    def test_damaged_files_are_refused(self):
        good=gif([RED,BLUE])
        for data in (b'',b'GIF89a',good[:40],b'GIF89a'+bytes(400),'text'):
            self.assertEqual(preview_image.grid(data),b'')

    @unittest.skipUnless(sys.platform == 'darwin', 'Uses macOS image conversion or animation grid tools')
    def test_a_large_download_keeps_its_moments(self):
        data=gif([RED,GREEN,BLUE]*40,size=400)
        self.assertGreater(len(data),qq_media.qq._MAX_IMAGE)
        class Reply:
            status,length=200,len(data)
            def __init__(self):self.left=data
            def getheader(self,name,default=None):return default
            def read1(self,n):
                part,self.left=self.left[:n],self.left[n:]
                return part
        class Connection:
            sock=Mock()
            def __init__(self,*a,**k):pass
            def connect(self):pass
            def request(self,*a,**k):pass
            def getresponse(self):return Reply()
            def close(self):pass
        for left,shown in ((30,9),(2.5,0)):  # With little time left it is the first frame, not nothing.
            with self.subTest(left=left),patch.object(qq_media.http.client,'HTTPSConnection',Connection):
                result,reason=qq_media._fetch(('example.invalid','/a'),qq_media.time.monotonic()+left)
                self.assertEqual((reason,preview_image.moments(result)),('',shown))
                self.assertGreater(len(result),24)


class Library(unittest.TestCase):
    @unittest.skipUnless(sys.platform == 'darwin', 'Uses macOS image conversion or animation grid tools')
    def test_a_grid_is_never_collected_as_a_sticker(self):
        fx=fixture.Checks()
        fx.setUp()
        self.addCleanup(fx.doCleanups)
        gallery=fx.gallery
        grid=preview_image.grid(gif([RED,BLUE]))
        self.assertTrue(gallery._candidate('10',gif([RED,BLUE]),1780290000))
        self.assertEqual(gallery._candidate('10',grid,1780290000),'')


if __name__=='__main__':
    unittest.main()
