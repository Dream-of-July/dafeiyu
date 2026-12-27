"""A silent synthetic QuickTime track. No QQ, network, codecs or packages to install."""
import base64
from pathlib import Path
import random
import struct
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

import test_emoji_library as stickers
from test_image_formats import picture
from test_moving_pictures import cells, uri
from test_qq_clips import VIDEO
from test_owner_name import use_legacy_owner as setUpModule
from luo import onebot, preview_image as preview, qq, qq_clips
from mac import fence

_SAMPLE = Path(__file__).with_name('fixtures')/'colours.mov'
_MAC = sys.platform == 'darwin'


def clip(seconds, scenes=36, *, rotate=False):
    # AVAssetWriter, H.264, all keyframes, repeating red/green/blue/white at 480x270.
    # Retiming the sample table and edit list lets the same tiny track cover all durations.
    data = bytearray(_SAMPLE.read_bytes())
    delta = seconds*3600//scenes
    for atom, offset, value in ((b'mvhd',20,seconds*600), (b'tkhd',24,seconds*600),
                                (b'elst',12,seconds*600), (b'mdhd',16,3600),
                                (b'mdhd',20,delta*36), (b'stts',16,delta)):
        struct.pack_into('>I',data,data.index(atom)+offset,value)
    if rotate:
        struct.pack_into('>9i',data,data.index(b'tkhd')+44,0,65536,0,-65536,0,0,270*65536,0,1<<30)
    return bytes(data)


def screen_clip(kind):
    """One JPEG per sample in a tiny QuickTime track, with a deterministic bitmap font."""
    w,h,n = 240,144,60
    seconds = 300 if kind == 'pages' else 60
    rng = random.Random(23)
    glyphs = ('75557','26227','71747','71717','55711','74717','74757','71111','75757','75717')
    header = picture('bmp',w,h)[:54]
    with tempfile.TemporaryDirectory() as folder:
        paths = [Path(folder)/f'{i}.bmp' for i in range(n)]
        for i,path in enumerate(paths):
            rows = [bytearray([244])*w for _ in range(h)]
            if kind == 'pages':
                # The page heading and the numbers in the right column change.
                for y in range(6,h-10,13):
                    digits = f'{i+1:02}' if y == 6 else f'{y:04}    123456    {rng.randrange(10000):04}'
                    for x,d in enumerate(digits):
                        if d == ' ':
                            continue
                        for r,bits in enumerate(glyphs[int(d)]):
                            for c in range(3):
                                if int(bits) & (4 >> c):
                                    left = 6+10*x+2*c
                                    for dy in (0,1):
                                        rows[y+r*2+dy][left:left+2] = bytes(2)
            elif kind == 'walk':
                x = (w-14)*i//(n-1)
                for row in rows[50:64]:
                    row[x:x+14] = bytes(14)
            elif kind == 'noise':
                rows = [rng.choices(range(170,207),k=w) for _ in rows]
            else:
                rows = [bytearray([150])*w for _ in range(h)]
            pixels = bytes(v for row in reversed(rows) for v in row)
            rgb = bytearray(3*len(pixels))
            rgb[0::3] = rgb[1::3] = rgb[2::3] = pixels
            if kind == 'grain':
                # Low light: the hue of each area flickers at a steady brightness.
                drift = [[rng.randint(-6,6) for _ in range(8)] for _ in range(8)]
                for i in range(len(pixels)):
                    d = drift[i//w*8//h][i%w*8//w]
                    rgb[3*i] += d
                    rgb[3*i+2] -= d
            path.write_bytes(header+rgb)
        subprocess.run(['/usr/bin/sips','-s','format','jpeg',*paths,'--out',folder],
                       capture_output=True,check=True,timeout=12)
        frames = [path.with_suffix('.jpg').read_bytes() for path in paths]

    def pack(*values):
        return struct.pack('>'+str(len(values))+'I',*values)
    def atom(tag,body):
        return pack(len(body)+8)+tag+body
    # Reuse the fixture's movie header, replacing the sample description and tables.
    track = bytearray(clip(seconds))
    struct.pack_into('>II',track,track.index(b'tkhd')+80,w<<16,h<<16)
    offset = track.index(b'avc1')+4
    desc = bytearray(track[offset:offset+78])
    struct.pack_into('>HH',desc,24,w,h)
    desc[42:74] = bytes(32)
    table = (atom(b'stsd',pack(0,1)+atom(b'jpeg',desc))+
             atom(b'stts',pack(0,1,n,seconds*3600//n))+
             atom(b'stsc',pack(0,1,1,n,1))+
             atom(b'stsz',pack(0,0,n,*map(len,frames)))+
             atom(b'stco',pack(0,1,track.index(b'mdat')+4)))
    moov = track[track.index(b'moov')-4:track.index(b'stbl')-4]+atom(b'stbl',table)
    for tag in (b'moov',b'trak',b'mdia',b'minf'):
        i = moov.index(tag)-4
        moov[i:i+4] = pack(len(moov)-i)
    return bytes(track[:track.index(b'mdat')-4]+atom(b'mdat',b''.join(frames))+moov)


def timed_cells(data, clock=''):
    """Observe the actual stamps drawn by JXA, without OCR or sleeping in tests."""
    probe = """
const draw = stamp;
stamp = function(...args) {
  console.log('stamp=' + args[5]);
  draw(...args);
};
"""
    run = subprocess.run
    times = []
    def observe(*args,**kwargs):
        result = run(*args,**kwargs)
        times.extend(float(line[6:]) for line in result.stderr.splitlines() if line.startswith(b'stamp='))
        return result
    with patch.object(preview,'_FILM',clock+preview._FILM+probe), patch.object(subprocess,'run',observe):
        sheets = preview.film(data)
    return sum(map(preview.moments,sheets)), times


class Containers(unittest.TestCase):
    @unittest.skipUnless(_MAC,'requires sips')
    def test_only_received_jpeg_markers_are_neutralised(self):
        jpeg = picture('jpeg')
        for note in (b'aluo-film:12:300:1:3', b'aluo-moments:9'):
            marked = preview._marked(jpeg,note)
            stored = qq._image_uri({'file_id':'preview'},'',lambda *_:marked)
            self.assertTrue(preview.explain([stored]))
            for source,received in (
                    ('download',preview.readable(marked)),
                    ('inline',base64.b64decode(qq._image_uri({'file':stored},'',None).split(',')[1]))):
                with self.subTest(note=note,source=source):
                    self.assertEqual(qq._jpeg_size(received),qq._jpeg_size(jpeg))
                    self.assertEqual(preview.moments(received),0)
                    self.assertFalse(preview.explain([uri(received,'jpeg')]))
            self.assertTrue(preview.moments(marked))
            # Normalising a local, already stored image is not an inbound decoding step.
            parts = onebot._segments([dict(type='image',data=dict(file=stored))],'')
            self.assertTrue(base64.b64decode(parts[0]['data']['file'][9:]) == marked)

    def test_video_brands_only_and_fixed_types(self):
        for brand, mime in ((b'qt  ','quicktime'),(b'3gp6','3gpp'),(b'3g2a','3gpp2'),
                            (b'hvc1','mp4'),(b'hev1','mp4'),(b'MSNV','mp4'),(b'mp4v','mp4')):
            data = VIDEO.replace(b'isom',brand)
            self.assertEqual(qq_clips._mime('video',data),'video/'+mime)
            self.assertFalse(qq_clips._mime('audio',data))
            self.assertFalse(qq_clips._mime('video',data[:16]))
        self.assertEqual(qq_clips._LIMIT['video'],48*1024**2)
        self.assertGreaterEqual(qq_clips.ClipStore()._max_bytes,3*qq_clips._LIMIT['video'])
        self.assertGreater(qq_clips._DEADLINE['video'],qq_clips._DEADLINE['audio'])

    def test_private_failure_log_and_no_webm_decode(self):
        with patch.object(subprocess,'run',side_effect=FileNotFoundError('sensitive')) as run:
            for data in (b'\x1aE\xdf\xa3webm' + bytes(12),b'broken', VIDEO):
                with self.assertLogs(preview.__name__,'WARNING') as logs:
                    self.assertEqual(preview.film(data,2),[])
                self.assertEqual(len(logs.records),1)
                self.assertNotRegex(logs.records[0].getMessage(),r'sensitive|\d|https?')
            self.assertEqual(run.call_count,int(preview.native.IMAGE_TOOLS))

    @unittest.skipUnless(_MAC,'requires JXA')
    def test_timeout_kills_child_and_recovers_finished_sheet(self):
        jpeg = base64.b64encode(picture('jpeg')).decode()
        js = """ObjC.import('Foundation');
        function run([from,folder]) {
          const jpeg = $.NSData.alloc.initWithBase64EncodedStringOptions('%s',0);
          jpeg.writeToFileAtomically(folder+'/3-1-12-61.jpg',true);
          $.NSThread.sleepForTimeInterval(30);
        }""" % jpeg
        with tempfile.TemporaryDirectory() as folder, patch.object(tempfile,'tempdir',folder), \
                patch.object(preview,'_FILM',js), self.assertLogs(preview.__name__,'WARNING') as logs:
            start = time.monotonic()
            result = preview.film(VIDEO,1.5)
            self.assertLess(time.monotonic()-start,4)
            self.assertEqual(list(Path(folder).iterdir()),[])
        self.assertEqual(list(map(preview.moments,result)),[12])
        self.assertIn('超时',logs.output[0])

    def test_only_app_and_tests_get_decoder(self):
        root = Path.cwd()
        rule = '(global-name "com.apple.coremedia.videodecoder")'
        for profile in (fence.app_profile(root,root),fence.test_profile(root,root)):
            self.assertEqual(profile.count(rule),1)
        for profile in (fence._base(),fence.tool_profile(root)):
            self.assertNotIn(rule,profile)


@unittest.skipUnless(_MAC,'requires AVFoundation')
class Decode(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # Test the system directly. A bug in film() must fail the tests, never turn them into skips.
        probe = """
        ObjC.import('Foundation'); ObjC.import('AVFoundation'); ObjC.import('CoreMedia'); ObjC.import('CoreGraphics');
        function run([path]) {
          $.NSBundle.bundleWithPath('/System/Library/Frameworks/AVFoundation.framework').load;
          const a = $.NSClassFromString('AVURLAsset').assetWithURL($.NSURL.fileURLWithPath(path));
          const g = $.NSClassFromString('AVAssetImageGenerator').assetImageGeneratorWithAsset(a);
          const im = g.copyCGImageAtTimeActualTimeError($.CMTimeMake(0,600),$(),$());
          return Number($.CGImageGetWidth(im)) > 0;
        }"""
        result = subprocess.run(['/usr/bin/osascript','-l','JavaScript','-e',probe,str(_SAMPLE)],
                                capture_output=True,timeout=8)
        if result.stdout.strip() != b'true':
            raise unittest.SkipTest('system video decoder unavailable')

    def test_counts_and_full_span_with_fewer_slots(self):
        for seconds, count in ((5,6),(15,9),(60,18),(180,27),(300,36)):
            with self.subTest(seconds=seconds):
                choices = {}
                sheets = preview.film(clip(seconds),20,alternatives=choices)
                self.assertEqual(sum(map(preview.moments,sheets)),count)
                self.assertEqual(len(sheets),(count+11)//12)
                self.assertTrue(all(max(qq._jpeg_size(p))<=1280 for p in sheets))
                self.assertEqual(sorted(choices),list(range(1,len(sheets)+1)))
                if seconds == 300:
                    for slots in (1,2,3):
                        pages = choices[slots]
                        self.assertEqual(len(pages),slots)
                        self.assertEqual(cells(pages[0],3,4)[0],'red')
                        self.assertEqual(cells(pages[-1],3,4)[-1],'white')
                        self.assertEqual(sum(map(preview.moments,pages)),slots*12)
                    note = preview.explain([uri(p,'jpeg') for p in sheets])
                    for text in ('第2张图','300秒','12帧','时间','第2/3张','同一段视频','没有声音','听到','别提格子'):
                        self.assertIn(text,note)

    def test_slow_scan_preserves_both_ends_and_reserves_drawing_time(self):
        # Advance the scan clock by two seconds per check without slowing the test.
        clock = 'let elapsed = 0; Date.now = () => (elapsed += 2000);\n'
        n,times = timed_cells(clip(300),clock)
        self.assertGreaterEqual(n,3)
        self.assertLessEqual(n,6)
        self.assertEqual(len(times),n)
        self.assertEqual(times,sorted(times))
        self.assertEqual(times[0],0)
        self.assertGreater(times[-1],290)

    def test_expensive_seeks_leave_time_to_draw_one_full_span(self):
        # Every check costs .6 s, as with one keyframe in minutes of video.
        clock = 'let elapsed = 0; Date.now = () => (elapsed += 600);\n'
        n,times = timed_cells(clip(300),clock)
        self.assertGreaterEqual(n,3)
        self.assertLessEqual(n,10)
        self.assertEqual(times[0],0)
        self.assertGreater(times[-1],290)

    def test_changing_text_pages_cover_five_minutes(self):
        n,times = timed_cells(screen_clip('pages'))
        self.assertGreater(n,1)
        self.assertEqual(len(times),n)
        self.assertEqual(times,sorted(times))
        self.assertLessEqual(max(b-a for a,b in zip([0]+times,times+[300])),25)

    def test_small_moving_square_and_static_noise(self):
        for kind in ('walk','noise','grain'):
            with self.subTest(kind=kind):
                n = sum(map(preview.moments,preview.film(screen_clip(kind))))
                self.assertGreater(n,0)
                if kind == 'walk':
                    self.assertGreaterEqual(n,8)
                else:
                    self.assertLessEqual(n,3)

    def test_variable_frame_rate_uses_chosen_frame(self):
        data = bytearray(clip(4,4))
        # Green and white start just after a tick on the generator's 60000 Hz clock.
        durations = (90002,89999,90001,89998)
        struct.pack_into('>II',data,data.index(b'mdhd')+16,90000,36*90000)
        runs = [(1,d) for d in durations]+[(32,90000)]
        start = data.index(b'stts')-4
        data[start:start+24] = (struct.pack('>I4sII',16+8*len(runs),b'stts',0,len(runs))+
                                b''.join(struct.pack('>II',*pair) for pair in runs))
        for tag in (b'moov',b'trak',b'mdia',b'minf',b'stbl'):
            at = data.index(tag)-4
            struct.pack_into('>I',data,at,struct.unpack_from('>I',data,at)[0]+8*(len(runs)-1))
        sheet, = preview.film(bytes(data))
        self.assertEqual(preview.moments(sheet),4)
        self.assertEqual(cells(sheet,2,2),['red','green','blue','white'])

    def test_cuts_static_portrait_rotation_and_sticker_exclusion(self):
        for rotated in (False,True):
            sheet, = preview.film(clip(5,4,rotate=rotated),8)
            self.assertEqual(preview.moments(sheet),4)
            self.assertEqual(cells(sheet,2,2),['red','green','blue','white'])
            w,h = qq._jpeg_size(sheet)
            self.assertEqual(w<h,rotated)
            self.assertGreaterEqual(max(w,h),600)
        still, = preview.film(clip(5,1,rotate=True),8)
        self.assertEqual(qq._jpeg_size(still),(270,480))
        self.assertEqual(preview.moments(still),1)
        fx = stickers.Checks()
        fx.setUp()
        self.addCleanup(fx.doCleanups)
        self.assertFalse(fx.gallery.keep('group:10',still,'截图',int(time.time())))

    def test_real_clip_to_group_and_private_model_inputs(self):
        import test_mate_live as group
        import test_mate_private as private
        from luo import timeline
        video = dict(type='video',data=dict(file='base64://'+base64.b64encode(clip(5,4)).decode()))

        def check(calls):
            _, prompt, images = calls[-1]
            self.assertIn('[视频：图A]',prompt.text)
            self.assertIn('没有声音',preview.explain(images))
            self.assertEqual(cells(base64.b64decode(images[0].split(',')[1]),2,2),
                             ['red','green','blue','white'])

        g = group.Worker()
        g.setUp()
        try:
            room = sorted(g.live.rooms)[0]
            g.app.bot, g.app.rooms, g.app.home = g.live.bot,g.live.rooms,g.path.parent
            log = g.app.timeline = timeline.Timeline(g.app)
            self.addCleanup(log.clips.clear)
            g.add([dict(type='at',data=dict(qq=g.live.bot)),video],room=room)
            event = g.live._queues[room][-1].event
            log.capture(event)
            g.step()
            item = log.films.get(timeline.channel(room,None),event['message_id'])
            self.assertTrue(item.done.wait(10))
            g.script.append(dict(say=[]))
            g.drain()
            check(g.calls)
        finally:
            g.doCleanups()

        p = private.PrivateTurns()
        p.setUp()
        self.addCleanup(p.doCleanups)
        log = p.studio.timeline = timeline.Timeline(p.studio)
        self.addCleanup(log.clips.clear)
        def advance(seconds):
            p.advance(seconds)
            item = log.films.get(timeline.channel(None,private.A),'1')
            if item:
                item.done.wait(10)
        p.clock.sleep = advance
        p.script = [dict(say=[])]
        p.feed(1,[video])
        check(p.calls)

    def test_damaged_and_truncated(self):
        for broken in (VIDEO,clip(5)[:1024],clip(5)[:-480]):
            with self.assertLogs(preview.__name__,'WARNING'):
                self.assertEqual(preview.film(broken,4),[])

    @unittest.skipUnless(fence.check(),'nested Seatbelt unavailable')
    def test_real_profiles_and_avif(self):
        tree = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            tmp, home = root/'run/tmp',root/'data-live'
            tmp.mkdir(parents=True)
            home.mkdir()
            (tmp/'image.avif').write_bytes(picture('avif'))
            (tmp/'sample.mov').write_bytes(clip(5,4))
            for profile, enabled in ((fence.app_profile(root,tree),True),
                                     (fence.test_profile(tree,tmp),True),(fence.tool_profile(tmp),False)):
                code = """
import ctypes,os
from pathlib import Path
lib = ctypes.CDLL(None)
port = ctypes.c_uint.in_dll(lib,'bootstrap_port')
target = ctypes.c_uint()
result = lib.bootstrap_look_up(port,b'com.apple.coremedia.videodecoder',ctypes.byref(target))
assert (result != 1100) == %r  # BOOTSTRAP_NOT_PRIVILEGED
""" % enabled
                if enabled:
                    code += """
from luo import preview_image as p
tmp = Path(os.environ['TMPDIR'])
assert p.readable((tmp/'image.avif').read_bytes()).startswith(b'\\xff\\xd8')
assert list(map(p.moments,p.film((tmp/'sample.mov').read_bytes(),10))) == [4]
"""
                done = subprocess.run([fence.EXEC,'-p',profile,sys.executable,'-B','-c',code],
                                      cwd=tree if enabled else tmp,env=fence.env(home,tmp),
                                      capture_output=True,timeout=18)
                self.assertEqual(done.returncode,0,done.stderr.decode(errors='replace')[-500:])


if __name__ == '__main__':
    unittest.main()
