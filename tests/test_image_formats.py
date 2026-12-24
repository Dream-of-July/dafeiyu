"""Files as phones and chat apps really send them, made here by the system. No network."""
import base64
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from luo import onebot, preview_image, qq, qq_media, studio


def picture(kind, width=64, height=48):
    with tempfile.TemporaryDirectory() as folder:
        ppm, png, out = (Path(folder)/n for n in ('a.bmp', 'a.png', 'out.'+kind))
        row = b''.join(bytes((x*3 % 256, 90, 200)) for x in range(width))
        row += bytes(-len(row) % 4)
        body = row*height
        ppm.write_bytes(b'BM'+(54+len(body)).to_bytes(4, 'little')+bytes(4)+(54).to_bytes(4, 'little')
                        +(40).to_bytes(4, 'little')+width.to_bytes(4, 'little')+height.to_bytes(4, 'little')
                        +(1).to_bytes(2, 'little')+(24).to_bytes(2, 'little')+bytes(24)+body)
        if kind == 'bmp':
            return ppm.read_bytes()
        subprocess.run(['/usr/bin/sips', '-s', 'format', kind, str(ppm), '--out', str(out)], check=True, capture_output=True)
        return out.read_bytes()


def shown(blob):
    """What the model gets, checked the strict way."""
    return qq._image_uri({'file_id': 'x'}, '', lambda *_: blob).partition(';')[0]


class Formats(unittest.TestCase):
    @unittest.skipUnless(sys.platform == 'darwin', 'Uses the macOS sips image conversion fixture')
    def test_an_ordinary_picture_is_not_touched(self):
        for kind in ('jpeg', 'png', 'gif'):
            blob = picture(kind)
            self.assertIs(preview_image.readable(blob), blob)

    @unittest.skipUnless(sys.platform == 'darwin', 'Uses the macOS sips image conversion fixture')
    def test_formats_a_phone_sends(self):
        for kind, name in (('heic', 'heic'), ('avif', 'avif'), ('tiff', 'tiff'), ('bmp', 'bmp'), ('jp2', 'jp2')):
            # Inside the fence sips reads these two but cannot make them.
            if kind in ('avif', 'jp2') and studio.fenced():
                continue
            with self.subTest(kind=kind):
                blob = picture(kind)
                self.assertEqual(preview_image.kind(blob), name)
                self.assertEqual(shown(preview_image.readable(blob)), 'data:image/jpeg')

    @unittest.skipUnless(sys.platform == 'darwin', 'Uses the macOS sips image conversion fixture')
    def test_bytes_after_the_end_and_a_missing_end(self):
        for kind in ('jpeg', 'png', 'gif'):
            blob = picture(kind)
            for odd in (blob+b'\0', blob+b'extra'*40, blob[:-1 if kind == 'gif' else -2]):
                with self.subTest(kind=kind, size=len(odd)-len(blob)):
                    with self.assertRaises(ValueError):
                        shown(odd)
                    self.assertEqual(shown(preview_image.readable(odd)), 'data:image/jpeg')

    @unittest.skipUnless(sys.platform == 'darwin', 'Uses the macOS sips image conversion fixture')
    def test_a_large_photo(self):
        blob = picture('jpeg', 9000, 6000)
        with self.assertRaises(ValueError):
            shown(blob)
        self.assertEqual(shown(preview_image.readable(blob)), 'data:image/jpeg')

    def test_what_is_no_picture_stays_out_and_leaves_only_its_format_in_the_log(self):
        for blob in (b'<svg xmlns="http://www.w3.org/2000/svg"/>'+bytes(40), b'%PDF-1.7 '+bytes(400), b'',
                     b'\xff\xd8\xff\xe0'+b'private words '*40):
            with self.assertLogs('luo.preview_image', 'WARNING') as log:
                self.assertEqual(preview_image.readable(blob), b'')
            self.assertNotIn('private', ''.join(log.output))

    @unittest.skipUnless(sys.platform == 'darwin', 'Uses the macOS sips image conversion fixture')
    def test_download_and_gateway_use_it(self):
        blob = picture('heic')
        with patch.object(qq_media.http.client, 'HTTPSConnection') as net:
            answer = net.return_value.getresponse.return_value
            answer.status, answer.length = 200, len(blob)
            answer.getheader.return_value = 'identity'
            answer.read1.side_effect = [blob, b'']
            got = qq_media.load(('gchat.qpic.cn', '/gchatpic_new/x'))
        self.assertEqual(shown(got), 'data:image/jpeg')
        for claimed in ('base64://', 'data:image/png;base64,'):
            packet = dict(status='ok', retcode=0, data=dict(file=claimed+base64.b64encode(blob).decode()))
            self.assertEqual(shown(onebot._image(packet, '10', '9')), 'data:image/jpeg')


if __name__ == '__main__':
    unittest.main()
