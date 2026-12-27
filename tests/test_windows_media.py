from pathlib import Path
import struct
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from luo import preview_image as preview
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

    def test_independent_manager_capabilities(self):
        from types import SimpleNamespace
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
#include <cassert>
int main() {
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
