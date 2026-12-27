"""Run inside the built image as root, with the same capabilities as Compose."""
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
import zipfile

from docker import file_service, supervisor
from docker.broker import Broker, MediaServer
from docker.manager import Manager
from docker.worker import MediaClient
from luo import file_read, outside, preview_image, qq
from platforms import capabilities


def document():
    data = bytearray(b'%PDF-1.4\n')
    offsets = []
    for i, body in enumerate((b'<< /Type /Catalog /Pages 2 0 R >>',
                              b'<< /Type /Pages /Count 1 /Kids [3 0 R] >>',
                              b'<< /Type /Page /Parent 2 0 R /MediaBox [0 0 160 100] /Resources << >> >>'), 1):
        offsets.append(len(data))
        data.extend(str(i).encode()+b' 0 obj\n'+body+b'\nendobj\n')
    xref = len(data)
    data.extend(b'xref\n0 4\n0000000000 65535 f \n')
    for offset in offsets:
        data.extend(b'%010d 00000 n \n' % offset)
    return bytes(data)+b'trailer\n<< /Root 1 0 R /Size 4 >>\nstartxref\n%d\n%%%%EOF\n' % xref


@unittest.skipUnless(sys.platform == 'linux' and os.geteuid() == 0, 'requires the Docker image')
class Container(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.root.chmod(0o711)
        self.manager = Manager(self.root)
        (self.root / 'run').mkdir(mode=0o711)
        (self.root / 'run').chmod(0o711)

    def test_real_file_broker_and_sandbox(self):
        # Probe must deny both socket creation and reading the bootstrap's own file.
        self.assertTrue(file_service.available(self.manager), 'seccomp/Landlock unavailable: keep service off')
        broker = Broker(self.manager, self.manager.BASE)
        broker.files = True
        broker.start()
        self.addCleanup(broker.close)
        from unittest.mock import patch
        self.enterContext(patch.object(outside, '_control', broker.client))
        self.enterContext(patch.object(capabilities, 'DOCKER', capabilities.DOCKER))
        capabilities.activate_docker(3001, True, True)

        def owned(path):
            path.mkdir(mode=0o700)
            os.chown(path, 10001, 10001)
            return path

        dev = owned(owned(self.manager.HOME) / 'dev')
        for i, data in enumerate((document(), b'hello', None)):
            folder = owned(dev / str(i))
            target = owned(folder / 'converted')
            source = folder / 'source'
            if data is None:
                buf = io.BytesIO()
                with zipfile.ZipFile(buf, 'w') as archive:
                    archive.writestr('sample.txt', b'inside')
                data = buf.getvalue()
            supervisor._atomic_private(source, data)
            result = file_read.convert(source, target, 'synthetic')
            self.assertTrue(result['ok'], result)
            if i == 0:
                self.assertEqual(result['kind'], 'pdf')
                self.assertEqual(file_read.render(source, target, 1), ['0001-1.jpg'])
                self.assertEqual(file_read.render(source, target, 2), [])
            elif i == 1:
                self.assertEqual((target / '0001.txt').read_text(), 'hello')
            else:
                child = owned(target / 'item-1')
                self.assertTrue(file_read.member(source, child, 0)['ok'])
                self.assertEqual((child / '0001.txt').read_text(), 'inside')
            for file in target.rglob('*'):
                self.assertEqual(file.stat().st_uid, 10001)
                self.assertFalse(file.stat().st_mode & 0o077)
        self.assertFalse(list((self.root / 'run').iterdir()))

    def test_media_uid(self):
        media = MediaServer(self.manager.BASE)
        media.start()
        self.addCleanup(media.close)
        client = MediaClient(os.dup(media.client.fileno()))
        self.addCleanup(client.control.close)
        path = self.root / 'a.jp2'
        subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', 'testsrc=s=900x2000',
                        '-frames:v', '1', '-c:v', 'jpeg2000', str(path)], timeout=15, check=True)
        data = path.read_bytes()
        self.assertEqual(client.decode('still', data, 10)[4:7], b'\xff\xd8\xff')
        self.assertEqual(min(qq._jpeg_size(client.decode('short', data, 10)[4:])), 768)
        self.assertEqual(json.loads(client.decode('look', data, 8))[:2], [900, 2000])
        clip = (self.manager.BASE / 'tests/fixtures/colours.mov').read_bytes()
        sheets = preview_image._film_sheets(client.decode('film', clip, 20))
        self.assertEqual(sum(map(preview_image.moments, sheets[2])), 18)
