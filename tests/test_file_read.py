"""Synthetic documents only. The worker can be tested without a second Seatbelt."""
import io
import json
import os
from pathlib import Path
import stat
import struct
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

from luo import file_formats as formats, file_read, outside
from mac import broker, fence


def package(files, compression=zipfile.ZIP_DEFLATED):
    data = io.BytesIO()
    with zipfile.ZipFile(data, 'w', compression) as z:
        for name, body in files.items():
            z.writestr(name, body)
    return data.getvalue()


class Documents(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.source = self.root / 'original'

    def read(self, data, name='wrong.jpg', action='convert', index=0):
        self.out = Path(tempfile.mkdtemp(dir=self.root))
        self.source.write_bytes(data)
        return formats.convert_file(self.source, self.out, name, action, index)

    def body(self, result):
        return ''.join((self.out / part['text']).read_bytes().decode()
                       for part in result['parts'] if part['text'])

    def test_text(self):
        for enc in ('utf-8-sig', 'utf-16', 'gb18030', 'big5'):
            text = '測試檔案，繁體中文。\r\n' if enc == 'big5' else '文件内容，大肥鱼。\r\n'
            doc = self.read(text.encode(enc))
            self.assertEqual(doc['kind'], 'text')
            self.assertEqual(self.body(doc), text)
        for body in (b'{"a":2}', b'1\n00:00:01 --> 00:00:02\nx', b'print(1)\n'*50000):
            doc = self.read(body, 'x.pdf')
            self.assertEqual(self.body(doc), body.decode())
        self.assertGreater(len(doc['parts']), 1)
        self.assertFalse(self.read(b'')['ok'])
        self.assertTrue(self.read('標題'.encode('big5'))['notes'])
        self.assertEqual(self.read('姓名,金额\n小满,300\n'.encode('gb18030'))['notes'], [])

    def test_delimited(self):
        rows = '日期,金额\n' + '今天,1\n'*500
        result = self.read(rows.encode('gb18030'), 'x.csv')
        self.assertEqual(result['kind'], 'sheet')
        self.assertIn('1–500', result['parts'][0]['label'])
        self.assertIn('日期\t金额', self.body(result))
        self.assertEqual(self.read(b'a\tb\n', 'x.tsv')['kind'], 'sheet')

    def test_archive(self):
        data = package({'one': 'hello', 'dir/two.txt': 'two'})
        doc = self.read(data)
        self.assertEqual(doc['kind'], 'archive')
        self.assertIn('dir/two.txt', self.body(doc))
        self.assertNotIn('hello', self.body(doc))
        self.assertEqual(self.body(self.read(data, action='member', index=1)), 'two')
        self.assertFalse(self.read(data[:-10])['ok'])

    def test_archive_names(self):
        """Windows in Chinese writes GBK and Finder UTF-8, both without the flag. A GBK character may end in a backslash."""
        for enc, name in (('gb18030', '乗車.txt'), ('utf-8', '说明书.txt')):
            fake = name.encode(enc).decode('cp437')
            data = io.BytesIO()
            with patch.object(zipfile.ZipInfo, '_encodeFilenameFlags', lambda z: (z.filename.encode('cp437'), 0)):
                with zipfile.ZipFile(data, 'w') as z:
                    z.writestr('__MACOSX/._x', 'x')
                    z.writestr('.DS_Store', 'x')
                    z.writestr(fake, '里面')
            doc = self.read(data.getvalue())
            self.assertEqual(self.body(doc).split('\t')[0], '1. ' + name)
            self.assertEqual(self.body(self.read(data.getvalue(), action='member', index=0)), '里面')

    def test_bad_zip(self):
        link = zipfile.ZipInfo('link')
        link.external_attr = (stat.S_IFLNK | 0o777) << 16
        for key in ('../x', '/tmp/x', 'C:\\a', 'a\\..\\b', link):
            self.assertFalse(self.read(package({key: 'one'}))['ok'])
        self.assertEqual(self.read(package({'x': b'a'*2000000}))['code'], 'too_large')
        for limit in ('MAX_FILES', 'MAX_MEMBER', 'MAX_TOTAL'):
            with patch.object(formats, limit, 1):
                self.assertEqual(self.read(package({'one': 'ab', 'two': 'cd'}))['code'], 'too_large')
        data = package({'x': package({'y': package({'z': 'no'})})})
        self.assertFalse(self.read(data, action='member')['ok'])

    def test_xml(self):
        for enc in ('utf-8', 'utf-16'):
            xml = '<!DOCTYPE a [<!ENTITY x "abc"><!ENTITY y "&x;&x;">]><a>&y;</a>'
            self.assertEqual(self.read(package({'word/document.xml': xml.encode(enc)}))['code'], 'damaged')
            self.assertEqual(self.read(xml.encode(enc))['code'], 'damaged')

    def test_word(self):
        doc = self.read(package({'word/document.xml': '''<document><body>
          <p><pPr><pStyle val="Heading1"/></pPr><r><t>标题</t></r></p>
          <p><pPr><numPr/></pPr><r><t>列表</t></r></p>
          <tbl><tr><tc><p><r><t>甲</t></r></p></tc><tc><p><r><t>乙</t></r></p></tc></tr></tbl>
          </body></document>''', 'word/vbaProject.bin': b'ignored'}))
        self.assertEqual(doc['kind'], 'word')
        self.assertIn('标题', self.body(doc))
        self.assertIn('甲\t乙', self.body(doc))
        self.assertIn('列表', self.body(doc))

    def test_xlsx(self):
        sheet = ('<worksheet><sheetData><row r="1"><c t="s"><v>0</v></c>'
                 '<c r="C1" t="inlineStr"><is><t>内联</t></is></c>'
                 '<c s="1"><v>45292</v></c><c><f>1+1</f><v>2</v></c></row>'
                 + ''.join(f'<row r="{i}"><c><v>{i}</v></c></row>' for i in range(2, 50001))
                 + '</sheetData></worksheet>')
        doc = self.read(package({
            'xl/workbook.xml': '<workbook><sheets><sheet name="销售" state="hidden" id="a"/></sheets></workbook>',
            'xl/_rels/workbook.xml.rels': '<rels><r Id="a" Target="/xl/worksheets/sheet2.xml"/></rels>',
            'xl/styles.xml': '<style><cellXfs><xf/><xf numFmtId="14"/></cellXfs></style>',
            'xl/sharedStrings.xml': '<sst><si><t>日期</t></si></sst>',
            'xl/worksheets/sheet2.xml': sheet}))
        self.assertEqual(len(doc['parts']), 100)
        self.assertIn('销售（隐藏），第 1–500 行', doc['parts'][0]['label'])
        self.assertTrue(self.body(doc).startswith('日期\t\t内联\t2024-01-01\t2\n'))
        self.assertTrue(self.body(doc).endswith('50000\n'))

    def test_xlsx_elapsed_time(self):
        styles = ('<style><numFmts><numFmt numFmtId="164" formatCode="[hh]:mm:ss"/>'
                  '<numFmt numFmtId="165" formatCode="[mm]:ss"/>'
                  '<numFmt numFmtId="166" formatCode="[ss]"/>'
                  '<numFmt numFmtId="167" formatCode="&quot;[h]&quot;hh:mm:ss"/></numFmts>'
                  '<cellXfs>' + ''.join(f'<xf numFmtId="{n}"/>' for n in (46, 164, 165, 166, 14, 21, 167))
                  + '</cellXfs></style>')
        values = (1.5, -1.5, 1.5, 1.5, 45292, .5, .5)
        cells = ''.join(f'<c r="{chr(65+i)}1" s="{i}"><v>{value}</v></c>' for i, value in enumerate(values))
        doc = self.read(package({
            'xl/workbook.xml': '<workbook><sheet name="时长"/></workbook>',
            'xl/styles.xml': styles,
            'xl/worksheets/sheet1.xml': f'<worksheet><sheetData><row r="1">{cells}</row></sheetData></worksheet>'}))
        self.assertEqual(self.body(doc), '36:00:00\t-36:00:00\t36:00:00\t36:00:00\t2024-01-01'
                                          '\t1899-12-31 12:00:00\t1899-12-31 12:00:00\n')

    def test_pptx(self):
        doc = self.read(package({
            'ppt/presentation.xml': '<p xmlns:r="urn:r"><sldId id="1" r:id="b"/><sldId id="2" r:id="a"/></p>',
            'ppt/_rels/presentation.xml.rels': '<r><x Id="a" Target="slides/slide1.xml"/><x Id="b" Target="slides/slide2.xml"/></r>',
            'ppt/slides/slide1.xml': '<s><p><t>后</t></p></s>',
            'ppt/slides/slide2.xml': '<s><p><t>先</t></p><tbl><tr><tc><t>格</t></tc></tr></tbl><blip embed="x"/></s>',
            'ppt/slides/_rels/slide2.xml.rels': '<r><x Id="x" Target="file:///secret" TargetMode="External"/>'
                                               '<x Id="y" Target="../notesSlides/n.xml"/></r>',
            'ppt/notesSlides/n.xml': '<n><p><t>讲稿</t></p></n>'}))
        self.assertEqual(doc['kind'], 'slides')
        self.assertEqual(len(doc['parts']), 2)
        self.assertEqual(self.body(doc), '先\n格\n备注\n讲稿后')
        self.assertEqual(doc['parts'][0]['images'], [])

    def test_web_book_mail(self):
        page = '<html><head><style>bad</style></head><body>正文<script>bad</script><img src="file:///no"></body></html>'
        for kind, data in [('web', page.encode()), ('book', package({
                'META-INF/container.xml': '<root><rootfile full-path="O/book.opf"/></root>',
                'O/book.opf': '<package><item id="i" href="a.xhtml"/><spine><itemref idref="i"/></spine></package>',
                'O/a.xhtml': page}))]:
            doc = self.read(data)
            self.assertEqual(doc['kind'], kind)
            self.assertEqual(self.body(doc), '正文')
        from email.message import EmailMessage
        message = EmailMessage()
        message['Subject'] = 'hello'
        message.set_content(page, subtype='html')
        message.add_attachment(b'private', maintype='text', subtype='plain', filename='note.txt')
        doc = self.read(message.as_bytes())
        self.assertEqual(doc['kind'], 'mail')
        self.assertEqual(self.body(doc), '正文\n附件：note.txt')

    def test_epub_html5_doctype_and_entity_guard(self):
        files = {
            'META-INF/container.xml': '<root><rootfile full-path="O/book.opf"/></root>',
            'O/book.opf': '<package><item id="i" href="a.xhtml"/><spine><itemref idref="i"/></spine></package>',
            'O/a.xhtml': '',
        }
        page = '<html><body><p>章节文字</p></body></html>'
        for doctype in ('<!DOCTYPE html>', '<?xml version="1.0"?>\n<!doctype HTML >'):
            doc = self.read(package({**files, 'O/a.xhtml': doctype + page}))
            self.assertTrue(doc['ok'], doc)
            self.assertEqual(self.body(doc), '章节文字')
        for doctype in ('<!DOCTYPE html SYSTEM "file:///no">', '<!DOCTYPE html [<!ENTITY x "bad">]>',
                        '<!DOCTYPE html><!ENTITY x "bad">'):
            self.assertEqual(self.read(package({**files, 'O/a.xhtml': doctype + page}))['code'], 'damaged')
        self.assertEqual(self.read(package({**files, 'O/a.xhtml': page,
            'O/book.opf': '<!DOCTYPE html>' + files['O/book.opf']}))['code'], 'damaged')

    def test_encrypted_old_and_audio(self):
        data = bytearray(package({'a': 'data'}))
        data[data.index(b'PK\x01\x02')+8] |= 1
        self.assertEqual(self.read(data)['code'], 'encrypted')
        for key, code in [('Workbook', 'unsupported'), ('PowerPoint Document', 'unsupported'),
                          ('EncryptedPackage', 'encrypted')]:
            self.assertEqual(self.read(b'\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1'+key.encode('utf-16-le'))['code'], code)
        for name in ('Document', 'CalculationEngine', 'Slide'):
            self.assertEqual(self.read(package({f'Index/{name}.iwa': 'test'}))['code'], 'unsupported')
        import wave
        data = io.BytesIO()
        with wave.open(data, 'wb') as sound:
            sound.setparams((1, 1, 8000, 10, 'NONE', 'none'))
            sound.writeframes(b'\x80'*10)
        result = self.read(data.getvalue())
        self.assertEqual((result['kind'], result['parts'], result['notes']), ('audio', [], ['还不能听录音']))

    def test_lies_and_truncation(self):
        data = bytearray(package({'word/document.xml': '<p><t>word</t></p>'}))
        struct.pack_into('<I', data, data.index(b'PK\x01\x02')+24, 2)
        self.assertEqual(self.read(data)['code'], 'damaged')
        with patch.object(formats, 'MAX_MEMBER', 8):
            self.assertEqual(self.read(data)['code'], 'too_large')
        for data in (b'PK\x03\x04', b'\x00\x01bad', package({'xl/workbook.xml': '<w>'})):
            self.assertFalse(self.read(data)['ok'])

    def test_no_external_resources(self):
        with patch.object(subprocess, 'run', side_effect=AssertionError()) as run:
            data = package({'word/document.xml': '<d><p><t>ok</t><blip embed="a"/></p></d>',
                            'word/_rels/document.xml.rels': '<r><x Id="a" Target="https://example.invalid/foo"/></r>'})
            self.assertEqual(self.body(self.read(data)), 'ok')
            self.assertFalse(self.read(br'{\rtf1{\field INCLUDEPICTURE "file:///no"}}')['ok'])
            run.assert_not_called()


def pdf_data(count):
    objects = ['<< /Type /Catalog /Pages 2 0 R >>',
               f'<< /Type /Pages /Count {count} /Kids [' + ' '.join(f'{n+5} 0 R' for n in range(count)) + '] >>',
               '<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>']
    text = 'BT /F1 16 Tf 10 20 Td (sample) Tj ET'
    objects.append(f'<< /Length {len(text)} >>\nstream\n{text}\nendstream')
    for i in range(count):
        content = '/Contents 4 0 R' if i else ''
        objects.append('<< /Type /Page /Parent 2 0 R /MediaBox [0 0 200 100] '
                       '/Resources << /Font << /F1 3 0 R >> >> ' + content + ' >>')
    data = '%PDF-1.4\n'
    offsets = ['0000000000 65535 f \n']
    for i, body in enumerate(objects, 1):
        offsets.append(f'{len(data):010d} 00000 n \n')
        data += f'{i} 0 obj\n{body}\nendobj\n'
    at = len(data)
    data += f'xref\n0 {len(offsets)}\n' + ''.join(offsets)
    return (data + f'trailer\n<< /Size {len(offsets)} /Root 1 0 R >>\nstartxref\n{at}\n%%EOF\n').encode()


def png():
    import zlib
    def chunk(tag, body):
        return struct.pack('>I', len(body)) + tag + body + struct.pack('>I', zlib.crc32(tag+body))
    return (b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', 16, 16, 8, 2, 0, 0, 0))
            + chunk(b'IDAT', zlib.compress((b'\0'+b'\xff\0\0'*16)*16)) + chunk(b'IEND', b''))


@unittest.skipUnless(sys.platform == 'darwin', 'macOS media tools')
class Native(unittest.TestCase):
    setUp = Documents.setUp
    read = Documents.read
    body = Documents.body

    def test_pdf(self):
        data = pdf_data(200)
        doc = self.read(data)
        self.assertEqual(doc['kind'], 'pdf')
        self.assertEqual(len(doc['parts']), 200)
        self.assertIsNone(doc['parts'][0]['text'])
        self.assertTrue(doc['parts'][1]['render'])
        self.assertEqual(self.body(doc).count('sample'), 199)
        image = self.read(data, action='render', index=2)
        self.assertEqual(image['images'], ['0002-1.jpg'])
        self.assertTrue((self.out / '0002-1.jpg').read_bytes().startswith(b'\xff\xd8\xff'))
        self.assertFalse(self.read(b'%PDF-1.4 broken')['ok'])

    def test_scanned_pdf_in_an_archive_comes_with_its_first_pages(self):
        blank = pdf_data(6).replace(b' Tj', b'   ')
        self.assertIn('（无文字）', self.read(blank)['parts'][0]['label'])
        doc = self.read(package({'a.pdf': blank}), action='member', index=0)
        self.assertEqual([p['images'] for p in doc['parts']],
                         [['0001-1.jpg'], ['0002-1.jpg'], ['0003-1.jpg'], ['0004-1.jpg'], [], []])
        self.assertTrue((self.out / '0004-1.jpg').read_bytes().startswith(b'\xff\xd8\xff'))
        self.assertIn('单独传', ''.join(doc['notes']))
        # Only the first page of this one is blank.
        words = self.read(package({'a.pdf': pdf_data(6)}), action='member', index=0)
        self.assertEqual([len(p['images']) for p in words['parts']], [1, 0, 0, 0, 0, 0])

    def test_locked_pdf(self):
        self.source.write_bytes(pdf_data(2))
        dest = self.root / 'locked.pdf'
        formats.javascript("""
ObjC.import('Foundation'); ObjC.import('PDFKit');
function run([source, out]) {
  const pdf = $.PDFDocument.alloc.initWithData($.NSData.dataWithContentsOfFile(source));
  return pdf.writeToFileWithOptions(out, $({PDFDocumentOwnerPasswordOption:'a',PDFDocumentUserPasswordOption:'b'}));
}
""", self.source, dest)
        self.assertIn(b'/Encrypt', dest.read_bytes())
        self.assertEqual(self.read(dest.read_bytes())['code'], 'encrypted')

    def test_image_and_embedded(self):
        for data in (png(), package({'word/document.xml': '<d><p><t>x</t><blip embed="i"/></p></d>',
                                     'word/_rels/document.xml.rels': '<r><x Id="i" Target="media/p.png"/></r>',
                                     'word/media/p.png': png()})):
            doc = self.read(data)
            self.assertEqual(doc['parts'][0]['images'], ['0001-1.jpg'])
            self.assertTrue((self.out / '0001-1.jpg').read_bytes().startswith(b'\xff\xd8\xff'))

    def test_legacy(self):
        for kind in ('rtf', 'doc', 'odt'):
            with self.subTest(kind=kind):
                data = subprocess.check_output(['/usr/bin/textutil', '-convert', kind, '-format', 'txt',
                                                '-stdin', '-stdout'], input=b'fixture')
                if kind == 'odt':
                    with zipfile.ZipFile(io.BytesIO(data)) as z:
                        locked = {n: z.read(n) for n in z.namelist() if not n.endswith('/')}
                    self.assertIn(b'<!DOCTYPE', locked['META-INF/manifest.xml'])
                    locked['META-INF/manifest.xml'] += b'<manifest:encryption-data/>'
                    self.assertEqual(self.read(package(locked))['code'], 'encrypted')
                result = self.read(data)
                self.assertEqual(result['kind'], 'word')
                self.assertIn('fixture', self.body(result))


class Isolation(unittest.TestCase):
    def setUp(self):
        from types import SimpleNamespace
        Documents.setUp(self)
        self.home = self.root / 'data'
        self.dev = self.home / 'dev'
        self.out = self.dev / 'output'
        self.out.mkdir(parents=True)
        self.source = self.dev / 'original'
        self.source.write_bytes(b'fake')
        self.release = Path(__file__).resolve().parents[1]
        self.manager = SimpleNamespace(HOME=self.home, fence=fence, Failure=RuntimeError,
                                       links=SimpleNamespace(stop=lambda _: None))
        self.service = broker.Broker(self.manager, self.release, 18765, [])
        self.addCleanup(self.service.close)

    def test_no_broker_and_cancel(self):
        with patch.object(outside, '_control', None):
            self.assertEqual(file_read.convert(self.source, self.out, 'a')['code'], 'unsupported')
            self.assertEqual(file_read.render(self.source, self.out, 2), [])
            with self.assertRaises(file_read.Cancelled):
                file_read.convert(self.source, self.out, 'a', cancelled=lambda: True)
        with broker._FILE_LOCK, self.assertRaises(broker.Refused):
            self.service.file(str(self.source), str(self.out), 'convert', '', 0, lambda: True)

    def test_queue_cancellation(self):
        import threading
        self.service.start()
        event = threading.Event()
        with patch.object(outside, '_control', self.service.client), patch.object(sys, 'platform', 'darwin'):
            with broker._FILE_LOCK:
                timer = threading.Timer(.1, event.set)
                timer.start()
                with self.assertRaises(file_read.Cancelled):
                    file_read.convert(self.source, self.out, 'a', cancelled=event.is_set)
                timer.join()
        self.assertFalse(list(self.out.iterdir()))

    def test_paths(self):
        (self.dev / 'link').symlink_to(self.source)
        (self.dev / 'dirlink').symlink_to(self.out)
        (self.dev / 'private.secret').write_text('hidden')
        os.mkfifo(self.dev / 'pipe')
        for path, directory in [('link', False), ('dirlink', True), ('private.secret', False), ('pipe', False),
                                ('../original', False), ('dirlink/x', False), ('original', True), ('output', False)]:
            with self.assertRaises((OSError, ValueError)), broker._dev_entry(self.home, str(self.dev/path), directory):
                self.fail('forbidden path')
        with self.assertRaises(ValueError), broker._dev_entry(self.home, str(self.root/'other'), False):
            self.fail('outside dev')
        os.link(self.source, self.dev/'hard')
        with self.assertRaises(ValueError), broker._dev_entry(self.home, str(self.source), False):
            self.fail('hard link')

    def test_publish(self):
        stage = self.root / 'stage'
        stage.mkdir()
        doc = formats.convert_file(self.source, stage, 'a')
        manifest = stage / 'manifest.json'
        manifest.write_text(json.dumps(doc))
        (stage / 'extra').write_text('skip')
        with broker._dev_entry(self.home, str(self.out), True) as fd:
            def publish():
                return broker._publish(fd, stage, 'convert', 0, lambda: False)
            text = stage / '0001.txt'
            text.unlink()
            text.symlink_to(self.source)
            with self.assertRaises((OSError, ValueError)):
                publish()
            text.unlink()
            with text.open('wb') as stream:
                stream.truncate((16 << 20)+1)
            with self.assertRaises(ValueError):
                publish()
            self.assertEqual(list(self.out.iterdir()), [])
            text.write_text('fake')
            (self.out / text.name).symlink_to(self.source)
            with self.assertRaises(OSError):
                publish()
            self.assertEqual(self.source.read_bytes(), b'fake')
            (self.out / text.name).unlink()
            publish()
        self.assertEqual(sorted(x.name for x in self.out.iterdir()), ['0001.txt', 'manifest.json'])

    def test_watchdog(self):
        import time
        from unittest.mock import Mock
        for seconds, memory, code in ((-1, 0, 'timeout'), (60, (1 << 30)+1, 'too_large')):
            child = Mock(pid=123)
            child.poll.return_value = None
            f = Mock()
            f._group_footprint.return_value = memory
            with patch.object(broker, 'kill_group') as kill:
                self.assertEqual(broker._watch_file(child, f, 'm', time.monotonic()+seconds, lambda: False), code)
                kill.assert_called_once_with(child)
                f.sweep.assert_called_once_with('m')

    def test_oversize_and_deadline(self):
        with patch.object(broker, 'FILE_LIMIT', 1):
            result = self.service.file(str(self.source), str(self.out), 'convert', '', 0, lambda: False)
        self.assertEqual(result['code'], 'too_large')
        self.assertEqual(json.loads((self.out/'manifest.json').read_text()), result)
        (self.out/'manifest.json').unlink()
        with patch.object(broker, 'FILE_SECONDS', 0):
            result = self.service.file(str(self.source), str(self.out), 'convert', '', 0, lambda: False)
        self.assertEqual(result['code'], 'timeout')
        self.assertEqual(json.loads((self.out/'manifest.json').read_text()), result)

    @unittest.skipUnless(fence.check(), 'sandbox-exec cannot apply a deny profile')
    def test_stop_worker_group(self):
        import time
        from unittest.mock import Mock
        # A synthetic worker that would otherwise hold up all later conversions.
        script = self.root/'luo/file_formats.py'
        script.parent.mkdir()
        script.write_text('import time; time.sleep(30)')
        self.service.release = self.root
        for cause in ('timeout', 'memory', 'cancel'):
            with self.subTest(cause=cause):
                output = self.dev / cause
                output.mkdir()
                until = time.monotonic() + .2
                cancelled = lambda: cause == 'cancel' and time.monotonic() > until
                limit = .3 if cause == 'timeout' else 5
                usage = (1 << 30)+1 if cause == 'memory' else 0
                monitor = Mock(return_value=usage)
                with patch.object(broker, 'FILE_SECONDS', limit), patch.object(fence, '_group_footprint', monitor):
                    def run():
                        return self.service.file(str(self.source), str(output), 'convert', '', 0, cancelled)
                    if cause == 'cancel':
                        with self.assertRaises(broker.Refused):
                            run()
                        self.assertFalse(list(output.iterdir()))
                    else:
                        self.assertEqual(run()['code'], 'timeout' if cause == 'timeout' else 'too_large')
                with self.assertRaises(ProcessLookupError):
                    os.killpg(monitor.call_args.args[0], 0)

    def test_policy(self):
        sb = fence.file_profile(self.source, self.out, self.release/'luo/file_formats.py')
        self.assertIn('(deny default)', sb)
        self.assertNotIn('(allow network', sb)
        self.assertNotIn('(subpath "/usr")', sb)
        self.assertNotIn('(subpath "'+str(self.home)+'")', sb)
        self.assertNotIn('process-exec* (subpath', sb)
        self.assertIn('(literal "/usr/bin/osascript")', sb)

    @unittest.skipUnless(fence.check(), 'sandbox-exec cannot apply a deny profile')
    def test_seatbelt(self):
        script = self.root / 'probe.py'
        script.write_text('''
import os, socket, sys, subprocess
from pathlib import Path
source, out, home = map(Path, sys.argv[1:])
assert source.read_bytes() == b'fake'
for cmd in (['/usr/bin/osascript', '-l', 'JavaScript', '-e', '1+2'],
            ['/usr/bin/textutil', '-convert', 'txt', '-format', 'txt', '-stdin', '-stdout']):
    p = subprocess.run(cmd, input=b'abc', capture_output=True)
    assert p.returncode == 0, p.stderr
(out/'ok').write_bytes(b'ok')
def denied(fn):
    try: fn()
    except PermissionError: return
    raise AssertionError(fn.__code__.co_firstlineno)
denied(lambda: source.write_bytes(b'no'))
denied(lambda: (out/'fake.secret').read_bytes())
denied(lambda: (source.parent/'other').read_bytes())
denied(lambda: home.iterdir().__next__())
denied(lambda: (home/'x').write_bytes(b'no'))
denied(lambda: subprocess.run(['/usr/bin/true']))
denied(lambda: subprocess.run([sys.executable, '-c', 'pass']))
with socket.socket(type=socket.SOCK_DGRAM) as sock:
    denied(lambda: sock.sendto(b'x', ('127.0.0.1', 9)))
''')
        (self.out/'fake.secret').write_text('private')
        (self.dev/'other').write_text('private')
        policy = fence.file_profile(self.source, self.out, script)
        p = subprocess.run([sys.executable, '-ISB', str(self.release/'mac/file_worker.py'), str(script),
                            self.source, self.out, self.home], input=policy.encode(), capture_output=True,
                           cwd=self.out, timeout=15, env=dict(HOME=str(self.out), TMPDIR=str(self.out)))
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual((self.out / 'ok').read_bytes(), b'ok')

    @unittest.skipUnless(fence.check(), 'sandbox-exec cannot apply a deny profile')
    def test_real_broker(self):
        from test_image_formats import picture
        sheet = '<worksheet><sheetData>' + ''.join(
            f'<row><c><v>{i}</v></c></row>' for i in range(50000)) + '</sheetData></worksheet>'
        workbook = package({'xl/workbook.xml': '<workbook><sheet name="销售"/></workbook>',
                            'xl/worksheets/sheet1.xml': sheet})
        self.service.start()
        with patch.object(outside, '_control', self.service.client):
            for codec in ('heic', 'avif'):
                with self.subTest(codec=codec):
                    folder = self.dev / codec
                    folder.mkdir()
                    self.source.write_bytes(picture(codec))
                    result = file_read.convert(self.source, folder, 'file.txt')
                    self.assertEqual(result.get('kind'), 'image', result)
            for kind, data in [('text', b'text'), ('video', quicktime(picture('jpeg'))), ('sheet', workbook), ('pdf', pdf_data(200)), ('image', png()),
                               ('word', br'{\rtf1 test}'), ('archive', package({'a': 'text'}))]:
                with self.subTest(kind=kind):
                    folder = self.dev / kind
                    folder.mkdir()
                    self.source.write_bytes(data)
                    result = file_read.convert(self.source, folder, 'f.txt')
                    self.assertEqual(result.get('kind'), kind, result)
                    self.assertEqual(json.loads((folder/'manifest.json').read_text()), result)
                    if kind == 'sheet':
                        self.assertEqual(len(result['parts']), 100)
                        self.assertTrue((folder / '0100.txt').read_text().endswith('49999\n'))
                    if kind == 'video':
                        self.assertEqual(result['parts'][0]['images'], ['0001-1.jpg'])
                    if kind == 'pdf':
                        self.assertEqual(sum(p['chars'] > 0 for p in result['parts']), 199)
                        self.assertEqual(file_read.render(self.source, folder, 2), ['0002-1.jpg'])
                        with patch.object(subprocess, 'Popen', side_effect=AssertionError()):
                            self.assertEqual(file_read.render(self.source, folder, 2), ['0002-1.jpg'])
                    if kind == 'archive':
                        self.assertEqual(file_read.member(self.source, self.out, 0)['kind'], 'text')


def quicktime(jpeg, brand=b'qt  '):
    """Two seconds of Motion JPEG. Build even the sample tables locally."""
    def ints(*numbers):
        return struct.pack('>'+'I'*len(numbers), *numbers)

    def atom(key, content):
        return ints(8+len(content)) + key + content

    header = atom(b'ftyp', brand + ints(0) + brand)
    matrix = ints(65536, 0, 0, 0, 65536, 0, 0, 0, 1 << 30)
    movie = atom(b'mvhd', ints(0, 0, 0, 600, 1200, 65536, 1 << 24) + bytes(8) + matrix + bytes(24) + ints(2))
    track = atom(b'tkhd', ints(7, 0, 0, 1, 0, 1200) + bytes(16) + matrix + ints(64 << 16, 48 << 16))
    media = atom(b'mdhd', ints(0, 0, 0, 600, 1200, 0))
    handler = atom(b'hdlr', ints(0) + b'mhlrvide' + bytes(13))
    description = (bytes(6) + b'\0\1' + bytes(16) + struct.pack('>HH', 64, 48)
                   + ints(72 << 16, 72 << 16, 0) + b'\0\1' + bytes(32) + b'\0\x18\xff\xff')
    table = (atom(b'stsd', ints(0, 1) + atom(b'jpeg', description))
             + atom(b'stts', ints(0, 1, 2, 600)) + atom(b'stsc', ints(0, 1, 1, 2, 1))
             + atom(b'stsz', ints(0, len(jpeg), 2)) + atom(b'stco', ints(0, 1, len(header)+8)))
    data = atom(b'dinf', atom(b'dref', ints(0, 1)+atom(b'url ', ints(1))))
    info = atom(b'minf', atom(b'vmhd', ints(1, 0, 0)) + data + atom(b'stbl', table))
    return header + atom(b'mdat', jpeg*2) + atom(b'moov', movie + atom(b'trak', track + atom(b'mdia', media+handler+info)))


def webp():
    # Lossless VP8L with a single-symbol Huffman tree per channel.
    bits = [0, 0, 0]
    for value in (0, 255, 0, 255, 0):
        bits.extend([1, 0, 1] + [value >> i & 1 for i in range(8)])
    body = b'\x2f' + bytes(4) + sum(b << i for i, b in enumerate(bits)).to_bytes((len(bits)+7)//8, 'little')
    chunk = b'WEBPVP8L'+struct.pack('<I', len(body))+body+bytes(len(body)%2)
    return b'RIFF'+struct.pack('<I', len(chunk))+chunk


@unittest.skipUnless(sys.platform == 'darwin', 'macOS image and video tools')
class Media(unittest.TestCase):
    setUp = Documents.setUp
    read = Documents.read

    def test_formats(self):
        from test_image_formats import picture
        from test_moving_pictures import gif, RED, GREEN, BLUE, cells
        psd = (b'8BPS\0\1' + bytes(6) + struct.pack('>HIIHH', 3, 16, 16, 8, 3) + bytes(14+16*16*3))
        for kind in ('jpeg', 'tiff', 'bmp', 'psd', 'webp', 'gif'):
            with self.subTest(kind=kind):
                blob = {'psd': psd, 'webp': webp(), 'gif': gif([RED, GREEN, BLUE]*4)}.get(kind)
                result = self.read(blob or picture(kind), 'x.pdf')
                self.assertEqual(result.get('kind'), 'image', result)
                image = (self.out / '0001-1.jpg').read_bytes()
                self.assertTrue(image.startswith(b'\xff\xd8\xff'))
                if kind == 'gif':
                    self.assertEqual(cells(image, 3, 3)[::8], ['red', 'blue'])

    @unittest.skipUnless(fence.check(), 'sips cannot encode AVIF in a nested sandbox')
    def test_avif(self):
        from test_image_formats import picture
        self.assertEqual(self.read(picture('avif'))['kind'], 'image')

    @unittest.skipUnless(fence.check(), 'sips cannot encode HEIC in a nested sandbox')
    def test_heic(self):
        from test_image_formats import picture
        self.assertEqual(self.read(picture('heic'))['kind'], 'image')

    def test_exif(self):
        from test_image_formats import picture
        data = picture('jpeg', 2200, 1100)
        offset = data.index(b'Exif') - 4
        data = data[:offset] + data[offset+2+int.from_bytes(data[offset+2:offset+4], 'big'):]
        exif = b'Exif\0\0II*\0\x08\0\0\0' + struct.pack('<HHHIII', 1, 274, 3, 1, 6, 0) + b'GPS-private'
        doc = self.read(data[:2] + b'\xff\xe1' + struct.pack('>H', len(exif)+2) + exif + data[2:])
        path = self.out / doc['parts'][0]['images'][0]
        self.assertNotIn(b'GPS-private', path.read_bytes())
        size = subprocess.check_output(['/usr/bin/sips', '-g', 'pixelWidth', '-g', 'pixelHeight', str(path)])
        self.assertIn(b'pixelHeight: 2000', size)
        self.assertIn(b'pixelWidth: 1000', size)

    @unittest.skipUnless(fence.check(), 'video decoder unavailable in nested sandbox')
    def test_movies(self):
        from test_image_formats import picture
        for brand in (b'qt  ', b'mp42'):
            with self.subTest(brand=brand):
                doc = self.read(quicktime(picture('jpeg'), brand))
                self.assertEqual(doc.get('kind'), 'video', doc)
                self.assertEqual(doc['parts'][0]['images'], ['0001-1.jpg'])
