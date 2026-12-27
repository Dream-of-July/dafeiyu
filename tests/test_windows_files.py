import importlib.util
import io
import zipfile
import json
from pathlib import Path
import subprocess
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

from luo import file_formats, file_read
from platforms import capabilities
from windows import file_service, file_worker
from test_windows_media import JPEG


def package(entries):
    data = io.BytesIO()
    with zipfile.ZipFile(data, 'w', zipfile.ZIP_DEFLATED) as archive:
        for name, value in entries.items():
            archive.writestr(name, value)
    return data.getvalue()


def pdf_data():
    data = b'%PDF-1.4\n'
    offsets = []
    for i, item in enumerate([b'<< /Type /Catalog /Pages 2 0 R >>',
                              b'<< /Type /Pages /Count 1 /Kids [3 0 R] >>',
                              b'<< /Type /Page /Parent 2 0 R /MediaBox [0 0 200 100] /Resources << >> >>'], 1):
        offsets.append(len(data))
        data += f'{i} 0 obj\n'.encode()+item+b'\nendobj\n'
    table = len(data)
    data += b'xref\n0 4\n0000000000 65535 f \n'+b''.join(f'{n:010d} 00000 n \n'.encode() for n in offsets)
    return data+f'trailer\n<< /Size 4 /Root 1 0 R >>\nstartxref\n{table}\n%%EOF\n'.encode()


class Files(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.worker = file_service.Files(self.folder)
        spec = importlib.util.spec_from_file_location('isolated_formats', file_formats.__file__)
        self.formats = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.formats)

    def convert(self, data, action='convert', index=0):
        source = self.folder/'input'
        source.write_bytes(data)
        manifest = file_worker.convert(self.formats, source, self.folder, action, index, '.txt')
        return file_service._collect(json.dumps(manifest).encode(), self.folder)

    def test_actions(self):
        manifest, files = self.convert('正文'.encode())
        self.assertTrue(manifest['ok'])
        self.assertEqual(files['0001.txt'].decode(), '正文')
        archive = package({'document.txt': '中文', 'two.txt': 'two'})
        self.assertEqual(self.convert(archive)[0]['kind'], 'archive')
        self.assertEqual(self.convert(archive, 'member', 1)[1]['0001.txt'], b'two')
        self.assertFalse(self.convert(archive, 'member', 2)[0]['ok'])
        self.assertFalse(self.convert(package({'../bad': 'bad'}))[0]['ok'])
        self.assertFalse(self.convert(package({'payload': 'x'*100000}))[0]['ok'])
        count = (2).to_bytes(4, 'big')
        self.assertEqual(len(file_service._pdf(count, 0)[0]['parts']), 2)
        self.assertEqual(file_service._pdf(count+JPEG, 2)[1], {'0002-1.jpg': JPEG})
        self.assertRaises(ValueError, file_service._pdf, count+JPEG, 3)
        self.assertRaises(ValueError, file_service._pdf, count+b'junk', 1)

    def test_no_path_or_broker_and_no_process_after_cancellation(self):
        with patch.object(self.worker, '_run', side_effect=AssertionError):
            for action, data, index, name in [('render', b'pdf', 0, ''), ('member', b'a', -1, ''),
                                               ('convert', self.folder, 0, ''), ('convert', b'x', 0, 'x.secret'),
                                               ('open', b'x', 0, ''), ('render', b'x', True, '')]:
                self.assertFalse(self.worker.request(action, data, name, index)[0]['ok'])
            self.assertFalse(self.worker.request('convert', b'a', cancelled=lambda: True)[0]['ok'])
        self.assertFalse(capabilities.WINDOWS.file_read or capabilities.WINDOWS.workshop)
        with patch.object(capabilities, 'host', return_value=capabilities.WINDOWS):
            self.assertEqual(file_read.convert('a', 'b', 'c')['code'], 'unsupported')

    def test_timeout_and_untrusted_outputs(self):
        wait = Mock(side_effect=subprocess.TimeoutExpired('worker', .1))
        self.assertRaises(TimeoutError, file_service._wait, wait, time.monotonic()+100, lambda: wait.called)
        for name in ['../input', '0002.txt', 'input', 'a:secret']:
            part = dict(text=name, images=[], render=False, label='part', chars=0)
            raw = json.dumps(dict(ok=True, kind='text', summary='', notes=[], parts=[part])).encode()
            self.assertRaises(ValueError, file_service._collect, raw, self.folder)
        self.assertRaises(ValueError, file_service._collect, bytes((4<<20)+1), self.folder)
