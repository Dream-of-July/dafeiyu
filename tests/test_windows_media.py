from pathlib import Path
import struct
from types import SimpleNamespace
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch

from luo import preview_image as preview, video
from platforms import capabilities, native
from windows import media
from test_qq_clips import VIDEO
from test_moving_pictures import gif, RED, BLUE
from test_windows_service import compiler

JPEG = b'\xff\xd8\xff\xc0\x00\x11\x08\x00\x10\x00\x10' + bytes(14) + b'\xff\xd9'
FRAME = struct.pack('>I', len(JPEG)) + JPEG


class Media(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(capabilities, 'host', return_value=capabilities.WINDOWS))
        self.enterContext(patch.object(native, 'IMAGE_TOOLS', True))
        self.decode = self.enterContext(patch.object(native, 'decode_media', create=True))
        self.enterContext(patch.object(native, 'network_broker', create=True,
                                       return_value=SimpleNamespace(video_budget=True)))

    def test_independent_manager_capabilities(self):
        broker = SimpleNamespace(sheets=True)
        with patch.object(native, 'network_broker', return_value=broker, create=True):
            self.assertEqual(capabilities._windows().video_frames, 36)
            self.assertIsNone(capabilities._windows().setup)
            broker.sheets = False
            broker.updates = object()
            self.assertEqual(capabilities._windows().video_frames, 3)
            self.assertIs(capabilities._windows().update, broker.updates)
            self.assertFalse(capabilities._windows().workshop or capabilities._windows().self_update)

    def test_sheets_and_fallback(self):
        cell = lambda n: struct.pack('>I', n)+FRAME
        packet = struct.pack('>II', 32, 2)+cell(8)+cell(9)+cell(12)
        self.decode.return_value = packet
        other = {}
        sheets = preview.film(VIDEO, alternatives=other)
        self.assertEqual([preview.moments(j) for j in sheets], [8,9])
        self.assertEqual(other[2], sheets)
        self.assertEqual(preview.moments(other[1][0]), 12)
        for bad in [packet[:-1], packet+b'?', packet[:8]+cell(13)+cell(4)+cell(12), b'', bytes(100)]:
            self.assertEqual(media.sheets(bad), [])
        self.decode.side_effect = [b'',struct.pack('>I', 32)+FRAME*3]
        self.assertEqual([preview.moments(j) for j in preview.film(VIDEO)], [1]*3)

    def test_partial_film_and_two_frame_fallback_keep_the_actual_count(self):
        partial = struct.pack('>III', 32, 1, 1)+FRAME
        choices = {}
        self.decode.return_value = partial
        pictures = preview.film(VIDEO, alternatives=choices)
        self.assertEqual(list(map(preview.moments, pictures)), [1])
        self.assertEqual(choices, {1: pictures})
        self.decode.assert_called_once_with('film', VIDEO, media.VIDEO_SECONDS)

        for count in (1, 2, 3):
            with self.subTest(count=count):
                choices = {}
                self.decode.side_effect = [b'', struct.pack('>I', 32)+FRAME*count]
                pictures = preview.film(VIDEO, alternatives=choices)
                self.assertEqual(len(pictures), count)
                self.assertEqual(set(choices), {1, count})
                self.assertTrue(all(f':{n}:{count}'.encode() in p[:32] for n,p in enumerate(pictures, 1)))

        self.decode.side_effect = [b'', struct.pack('>I', 32)+FRAME+b'bad']
        self.assertEqual(preview.film(VIDEO), [])

    def test_fallback_uses_only_remaining_time_and_never_restarts_after_deadline(self):
        clock = [100.]
        calls = []

        def slow(operation, data, seconds):
            calls.append((operation, seconds))
            clock[0] += 11
            return b'' if operation == 'film' else struct.pack('>I', 32)+FRAME

        with patch.object(preview.time, 'monotonic', lambda: clock[0]):
            self.decode.side_effect = slow
            self.assertEqual(len(preview.film(VIDEO)), 1)
            self.assertEqual(calls, [('film', media.VIDEO_SECONDS), ('video', media.VIDEO_SECONDS-11)])
            calls.clear()

            def hang(operation, data, seconds):
                calls.append((operation, seconds))
                clock[0] += seconds
                return b''

            self.decode.side_effect = hang
            self.assertEqual(preview.film(VIDEO), [])
            self.assertEqual(calls, [('film', media.VIDEO_SECONDS)])
        self.assertEqual(video.wait_seconds(), media.VIDEO_REPLY_WAIT)

    def test_slow_sandbox_decoder_has_a_soft_budget_and_a_hard_stop(self):
        packet = struct.pack('>III', 32, 1, 1)+FRAME
        container = Mock()
        clock = [0]

        def slow(executable, args, *, timeout, stdio, **limits):
            self.assertEqual(args, ['film', '14000', '17000'])
            self.assertEqual(timeout, 18)
            self.assertEqual(limits['memory'], 1024)
            self.assertTrue(limits['service'])
            # A fake decoder that needs 11 seconds of decoding before it can return a picture.
            clock[0] += 11
            if clock[0] > timeout:
                raise subprocess.TimeoutExpired(executable, timeout)
            self.assertLess(clock[0]*1000, int(args[1]))
            stdio[1].write(packet)
            return 0

        container.run.side_effect = slow
        self.assertEqual(media.convert(container, Path('decode.exe'), 'film', VIDEO), packet)
        self.assertEqual(clock[0], 11)
        self.assertEqual(len(media.sheets(packet)), 1)

        def hang(executable, args, *, timeout, stdio, **limits):
            self.assertEqual(args, ['video', '4800', '7200'])
            self.assertEqual(timeout, 8)
            stdio[1].write(struct.pack('>I', 32)+FRAME)
            raise subprocess.TimeoutExpired(executable, timeout)

        container.run.side_effect = hang
        self.assertEqual(media.convert(container, Path('decode.exe'), 'video', VIDEO, timeout=8), b'')
        container.run.reset_mock()
        self.assertEqual(media.convert(container, Path('decode.exe'), 'video', VIDEO, timeout=.5), b'')
        container.run.assert_not_called()

    def test_video_transport_uses_one_deadline_even_if_the_peer_trickles(self):
        packet = struct.pack('>I', 32)+FRAME
        clock = [100.]
        peer = Mock()
        peer.__enter__ = Mock(return_value=peer)
        peer.__exit__ = Mock(return_value=False)
        broker = Mock()
        broker.connect.return_value = peer
        response = bytearray(len(packet).to_bytes(4, 'big')+packet)

        def recv(size):
            block = bytes(response[:size])
            del response[:size]
            return block

        peer.recv.side_effect = recv
        with patch.object(media.time, 'monotonic', lambda: clock[0]):
            self.assertEqual(media.video_request(broker, 'video', VIDEO, 10), packet)
            broker.connect.assert_called_once_with('decode', 'video:10000')
            response.extend(len(packet).to_bytes(4, 'big')+packet)

            def dribble(size):
                clock[0] += 3
                return recv(1)

            peer.recv.side_effect = dribble
            self.assertEqual(media.video_request(broker, 'film', VIDEO, 10), b'')
            self.assertLessEqual(clock[0]-100, 13)

    def test_older_supervisor_keeps_its_original_reply_and_film_budget(self):
        with patch.object(native, 'network_broker', return_value=SimpleNamespace(sheets=True)):
            self.decode.return_value = struct.pack('>III', 32, 1, 1)+FRAME
            self.assertEqual(len(preview.film(VIDEO)), 1)
            self.decode.assert_called_once_with('film', VIDEO, 20)
            self.assertEqual(video.wait_seconds(), 15)

    def test_service_subtracts_transfer_and_cleanup_from_the_process_budget(self):
        container = Mock()
        packet = struct.pack('>III', 32, 1, 1)+FRAME
        peer = Mock()
        request = bytearray(len(VIDEO).to_bytes(4, 'big')+VIDEO)
        clock = [100.]

        def recv(size):
            block = bytes(request[:size])
            del request[:size]
            clock[0] += 1
            return block

        def slow(executable, args, *, timeout, stdio, **limits):
            self.assertEqual(timeout, media.VIDEO_SECONDS-2-media.VIDEO_CLEANUP_SECONDS)
            self.assertLess(int(args[1]), int(timeout*1000))
            clock[0] += 11
            stdio[1].write(packet)
            return 0

        peer.recv.side_effect = recv
        container.run.side_effect = slow
        with patch.object(media, 'AppContainer') as app, patch.object(media.time, 'monotonic', lambda: clock[0]):
            app.return_value.__enter__.return_value = container
            with media.serve(Path('.'), 'test', Mock()) as decode:
                decode('film', peer, media.VIDEO_SECONDS)
        peer.sendall.assert_called_once_with(len(packet).to_bytes(4, 'big')+packet)

    def test_grid_short_and_look(self):
        moving = gif([RED, BLUE])
        pixels = bytes(range(17))*16
        self.decode.side_effect = [struct.pack('>I',2)+FRAME, FRAME, struct.pack('>II',48,48)+pixels*3,
                                   struct.pack('>II',48,48)+pixels[::-1], bytes(280), b'']
        self.assertEqual(preview.moments(preview.grid(moving)), 2)
        self.assertEqual(preview.preview(JPEG,768), JPEG)
        self.assertEqual(preview.look(moving), '48:48'+(':'+'0'*64)*3)
        self.assertEqual(preview.look(JPEG), '48:48:'+'f'*64)
        self.assertEqual(preview.look(moving), '')
        self.assertEqual(preview.preview(JPEG,768), b'')
        self.assertEqual([c.args[0] for c in self.decode.call_args_list], ['grid','short','look','look','look','short'])

    @unittest.skipUnless((Path(media.__file__).parent / 'sheets.h').exists(), 'an installed release has no C++ sources')
    @unittest.skipUnless(compiler(), 'portable C++ checks require clang++ or c++')
    def test_portable_layout_order_dedup_and_stamps(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        path = folder / 'probe.cpp'
        path.write_text(r'''
#include "sheets.h"
#include "picture.h"
#include <cassert>
int main() {
    int reads = 0;
    auto empty = read_on<const int*>(1, [&](const int*&, int64_t&) {
        ++reads;
        return false;
    }, [&] { return reads >= 2; }, false);
    assert(!empty && reads == 2);
    assert(ceiling(5)==6 && ceiling(15)==9 && ceiling(60)==18 && ceiling(180)==27 && ceiling(181)==36);
    assert((scanOrder(5)==std::vector<unsigned>{0,4,2,1,3}));
    assert((animationPicks({10,90,100,110,120},true)==std::vector<unsigned>{0,1,4}));
    assert(animationPicks({1,2,3,4,5,6,7,8,9,10},false).size()==9);
    std::vector<Moment> samples;
    for(int i=0;i<50;++i) samples.push_back({i,{}, {8,8,std::vector<uint8_t>(192,uint8_t(i*5))},0});
    auto picked = selectMoments(samples,18);
    assert(picked.size()==18 && picked.front()->at==0 && picked.back()->at==49);
    for (auto& f : samples) f.tiny.bgr.assign(192,1);
    assert(selectMoments(samples,36).size()==1);
    Sheet s(12,1920,1080,true);
    assert(s.image.w<=1280 && s.image.h<=1280);
    s.put(11, {s.cw,s.ch,std::vector<uint8_t>(3*s.cw*s.ch)},65);
    assert(std::count(s.image.bgr.begin(),s.image.bgr.end(),255)>0);
}
''', encoding='utf8')
        program = folder/'probe'
        subprocess.run([compiler(), '-std=c++17', '-Wall', '-Wextra', '-Werror',
                        '-I', str(Path(media.__file__).parent), str(path), '-o', str(program)], check=True)
        subprocess.run([program], check=True)
