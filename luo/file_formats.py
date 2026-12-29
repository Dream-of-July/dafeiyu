"""Offline document decoders. Executed only by mac/file_worker.py in production."""
import ast
import codecs
import csv
import datetime
from email import policy
from email.parser import BytesParser
import html.parser
import io
import json
from pathlib import Path
import posixpath
import re
import shutil
import stat
import struct
import subprocess
import sys
from urllib.parse import unquote
import xml.etree.ElementTree as ET
import zipfile
import zlib

MAX_FILES = 4096
MAX_MEMBER = 64 << 20
MAX_TOTAL = 256 << 20
MAX_RATIO = 250
MAX_TEXT = 60000
MAX_PARTS = 9999
ERRORS = {
    'damaged': '文件不完整或已损坏，请重新导出再传。',
    'encrypted': '文件有密码，请去掉密码再传。',
    'too_large': '内容太多了，请拆成几份再传。',
    'unsupported': '暂时读不了这种文件，请另存为 PDF 或纯文本再传。',
    'failed': '没能读出这个文件，请再传一次。',
    'timeout': '读这个文件花了太久，请拆成几份再传。',
}


class Problem(Exception):
    def __init__(self, code='damaged', message=None):
        self.result = dict(ok=False, code=code, message=message or ERRORS[code])


def check(condition, code='damaged'):
    if not condition:
        raise Problem(code)


class Output:
    def __init__(self, folder):
        self.folder = folder
        self.parts = []
        self.notes = []
        self.remaining = MAX_TOTAL

    def part(self, label, text='', render=False):
        i = len(self.parts) + 1
        check(i <= MAX_PARTS, 'too_large')
        name = f'{i:04d}.txt' if text else None
        if text:
            data = text.encode('utf8')
            self.remaining -= len(data)
            check(len(data) <= 16 << 20 and self.remaining >= 0, 'too_large')
            (self.folder / name).write_bytes(data)
        part = dict(label=label, text=name, chars=len(text), images=[], render=render)
        self.parts.append(part)
        return part

    def text(self, chunks):
        pending = ''
        for chunk in chunks:
            if len(pending) + len(chunk) < MAX_TEXT:
                pending += chunk
                continue
            whole = pending + chunk
            final = len(whole) - len(whole) % MAX_TEXT
            for i in range(0, final, MAX_TEXT):
                self.part(f'第 {len(self.parts)+1} 段', whole[i:i+MAX_TEXT])
            pending = whole[final:]
        if pending or not self.parts:
            self.part(f'第 {len(self.parts)+1} 段', pending)

    def finish(self, kind, summary=None):
        size = sum(p['chars'] for p in self.parts)
        plain = f'{size:,} 字' + (f'，分成 {len(self.parts)} 段' if len(self.parts) > 1 else '')
        return dict(ok=True, kind=kind, summary=summary or plain,
                    parts=self.parts, notes=self.notes)


def safe_name(name):
    return (name and not re.search(r'[\x00-\x1f\\:]|^/', name)
            and '..' not in name.split('/') and len(name) <= 1024)


def shown(item):
    """Finder writes UTF-8 without saying so, and Windows in Chinese writes GBK. ZipFile reads both as cp437."""
    if item.flag_bits & 2048 or item.filename.isascii():
        return item.filename
    for enc in ('utf-8', 'gb18030'):
        try:
            return item.filename.encode('cp437').decode(enc)
        except UnicodeError:
            pass
    return item.filename


class Package:
    """List from the central directory. Inflate only selected entries, counting actual bytes."""
    def __init__(self, path):
        self.path = path
        self.entries = {}
        self.remaining = MAX_TOTAL
        with path.open('rb') as stream:
            # Bound the directory before ZipFile allocates its list of ZipInfo objects.
            stream.seek(max(0, path.stat().st_size - 65557))
            end = stream.read()
            offset = end.rfind(b'PK\x05\x06')
            check(offset >= 0 and len(end) >= offset + 22)
            count, size = struct.unpack_from('<HI', end, offset + 10)
            check(count <= MAX_FILES and size <= 8 << 20, 'too_large')
            check(b'PK\x06\x07' not in end[max(0, offset-20):offset], 'too_large')
            with zipfile.ZipFile(stream) as archive:
                check(len(archive.filelist) <= MAX_FILES, 'too_large')
                total = 0
                for item in archive.filelist:
                    name = shown(item)
                    check(item.orig_filename == item.filename and safe_name(name))
                    check(stat.S_IFMT(item.external_attr >> 16) in (0, stat.S_IFREG, stat.S_IFDIR))
                    check(not (item.flag_bits & 0x41 or item.compress_type == 99), 'encrypted')
                    total += item.file_size
                    check(item.file_size <= MAX_MEMBER and total <= MAX_TOTAL
                          and item.file_size <= MAX_RATIO * max(1, item.compress_size), 'too_large')
                    if not item.is_dir():
                        check(name not in self.entries)
                        self.entries[name] = item
        self.cache = {}

    def chunks(self, name):
        item = self.entries[name]
        check(item.compress_type in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED), 'unsupported')
        decoder = zlib.decompressobj(-15) if item.compress_type else None
        crc = length = 0
        with self.path.open('rb') as stream:
            stream.seek(item.header_offset)
            header = stream.read(30)
            check(header.startswith(b'PK\x03\x04'))
            flags, method = struct.unpack_from('<HH', header, 6)
            check(not flags & 0x41, 'encrypted')
            check(method == item.compress_type)
            n, extra = struct.unpack_from('<HH', header, 26)
            check(stream.read(n).decode('utf8' if flags & 2048 else 'cp437') == item.filename)
            stream.seek(extra, 1)
            left = item.compress_size
            check(stream.tell() + left <= item._end_offset)
            while left:
                raw = stream.read(min(left, 65536))
                check(raw)
                left -= len(raw)
                while raw:
                    block = decoder.decompress(raw, 65536) if decoder else raw
                    raw = decoder.unconsumed_tail if decoder else b''
                    length += len(block)
                    self.remaining -= len(block)
                    check(length <= MAX_MEMBER and self.remaining >= 0
                          and length <= MAX_RATIO * max(1, item.compress_size), 'too_large')
                    check(length <= item.file_size and not (decoder and decoder.unused_data))
                    crc = zlib.crc32(block, crc)
                    yield block
            check((not decoder or decoder.eof) and length == item.file_size and crc == item.CRC)

    def extract(self, name, path):
        with path.open('wb') as stream:
            for chunk in self.chunks(name):
                stream.write(chunk)

    def read(self, name):
        return b''.join(self.chunks(name))

    def xml(self, name):
        return ET.fromstring(b''.join(checked_xml(self.chunks(name))))

    def relations(self, name):
        if name in self.cache:
            return self.cache[name]
        base, leaf = posixpath.split(name)
        path = posixpath.join(base, '_rels', leaf + '.rels')
        result = {}
        if path in self.entries:
            for rel in self.xml(path):
                link = unquote(rel.get('Target', ''))
                if rel.get('TargetMode', '').lower() == 'external' or ':' in link or link.startswith('//'):
                    continue
                target = posixpath.normpath(posixpath.join(base, link)).lstrip('/')
                if safe_name(target) and target in self.entries:
                    result[rel.get('Id')] = target
        self.cache[name] = result
        return result


def checked_xml(chunks):
    tail = b''
    for block in chunks:
        # Scan before feeding the parser, including split tokens and UTF-16/32.
        sample = tail + block.replace(b'\0', b'').upper()
        check(b'<!DOCTYPE' not in sample and b'<!ENTITY' not in sample)
        tail = sample[-16:]
        yield block


def tag(node):
    return node.tag.rsplit('}', 1)[-1]


def attr(node, key, default=''):
    return next((v for k, v in node.attrib.items() if k.rsplit('}', 1)[-1] == key), default)


def descendants(node, key):
    return (e for e in node.iter() if tag(e) == key)


def text_runs(node):
    return ''.join(e.text or '' for e in descendants(node, 't'))


def paragraphs(root):
    for node in root:
        kind = tag(node)
        if kind == 'p':
            style = next(descendants(node, 'pStyle'), None)
            heading = re.search(r'(?:heading|标题)\s*([1-6])', attr(style, 'val'), re.I) if style is not None else None
            prefix = '#' * int(heading[1]) + ' ' if heading else ''
            if next(descendants(node, 'numPr'), None) is not None or next(descendants(node, 'buChar'), None) is not None:
                prefix += '• '
            runs = {'tab': '\t', 'br': '\n', 'cr': '\n'}
            yield prefix + ''.join((e.text or '') if tag(e) == 't' else runs.get(tag(e), '') for e in node.iter()) + '\n'
        elif kind == 'tbl':
            for row in descendants(node, 'tr'):
                yield '\t'.join(text_runs(cell) for cell in row if tag(cell) == 'tc') + '\n'
        elif kind not in ('fallback', 'Fallback'):
            yield from paragraphs(node)


def pictures(package, name, tree, out):
    seen = set()
    for node in tree.iter():
        if tag(node) not in ('blip', 'imagedata'):
            continue
        target = package.relations(name).get(attr(node, 'embed') or attr(node, 'id'))
        if not target or target in seen:
            continue
        seen.add(target)
        path = out.folder / 'picture'
        package.extract(target, path)
        if not image_kind(head(path)) or not image(path, out):
            if '有图片没能读出来。' not in out.notes:
                out.notes.append('有图片没能读出来。')


def ordered(package, main, key, prefix, root=None):
    if root is None:
        root = package.xml(main)
    rels = package.relations(main)
    for n, entry in enumerate(descendants(root, key), 1):
        # Presentation slide IDs have both id (number) and r:id (relationship).
        ref = next((v for k, v in entry.attrib.items() if k.endswith('}id')), entry.get('id'))
        target = rels.get(ref, f'{prefix}{n}.xml' if not rels else None)
        check(target in package.entries)
        yield entry, target


def slides(package, out):
    for _, path in ordered(package, 'ppt/presentation.xml', 'sldId', 'ppt/slides/slide'):
        page = package.xml(path)
        lines = list(paragraphs(page))
        for target in package.relations(path).values():
            if target.startswith('ppt/notesSlides/') and target.endswith('.xml'):
                lines.append('备注\n')
                lines.extend(paragraphs(package.xml(target)))
        out.part(f'第 {len(out.parts)+1} 页', ''.join(lines).strip())
        pictures(package, path, page, out)
    check(out.parts)
    return out.finish('slides', f'共 {len(out.parts)} 页')


def rows(out, label, items):
    group = []
    size = end = start = 0
    for number, line in items:
        if group and (number >= start + 500 or size + len(line) > 1000000):
            out.part(f'{label}，第 {start}–{end} 行', ''.join(group))
            group, size = [], 0
        if not group:
            start = number
        group.append(line)
        size += len(line)
        end = number
    if group:
        out.part(f'{label}，第 {start}–{end} 行', ''.join(group))
    else:
        out.part(label)
    return end


def elements(package, path, kind):
    parser = ET.XMLPullParser(events=('start', 'end'))
    stack = []
    for block in checked_xml(package.chunks(path)):
        parser.feed(block)
        for event, node in parser.read_events():
            if event == 'start':
                stack.append(node)
                check(len(stack) <= 256)
            else:
                stack.pop()
                if tag(node) == kind:
                    yield node
                    stack[-1].remove(node)
                    node.clear()
    parser.close()


def date_styles(package):
    if 'xl/styles.xml' not in package.entries:
        return set(), set()
    root = package.xml('xl/styles.xml')
    ids = set(range(14, 23)) | set(range(27, 37)) | set(range(45, 48)) | set(range(50, 59))
    elapsed = {46}
    for fmt in descendants(root, 'numFmt'):
        pattern = re.sub(r'"[^"]*"|\\.', '', fmt.get('formatCode', ''))
        if re.search(r'\[(?:h+|m+|s+)\]', pattern, re.I):
            elapsed.add(int(fmt.get('numFmtId')))
        elif re.search('[ymdhs]', re.sub(r'\[[^]]*\]', '', pattern), re.I):
            ids.add(int(fmt.get('numFmtId')))
    styles = [(i, int(f.get('numFmtId', 0))) for group in descendants(root, 'cellXfs') for i, f in enumerate(group)]
    return ({i for i, number in styles if number in ids},
            {i for i, number in styles if number in elapsed})


def sheet_lines(package, path, strings, dates, elapsed, mac_dates):
    number = 0
    for row in elements(package, path, 'row'):
        number = int(row.get('r', number + 1))
        cells = []
        size = 0
        for cell in row:
            if tag(cell) != 'c':
                continue
            column = 0
            for ch in re.match('[A-Z]*', cell.get('r', ''))[0]:
                column = 26 * column + ord(ch) - 64
                check(column <= 16384, 'too_large')
            cells.extend([''] * (column - len(cells) - 1))
            value = next((x.text or '' for x in cell if tag(x) == 'v'), '')
            kind = cell.get('t', 'n')
            if kind == 'inlineStr':
                value = text_runs(cell)
            elif kind == 's':
                check(0 <= int(value) < len(strings))
                value = strings[int(value)]
            elif kind == 'b':
                value = 'TRUE' if value == '1' else 'FALSE'
            elif kind == 'n' and value and int(cell.get('s', 0)) in elapsed:
                seconds = round(float(value) * 86400)
                hours, rest = divmod(abs(seconds), 3600)
                minutes, seconds_part = divmod(rest, 60)
                value = f"{'-' if seconds < 0 else ''}{hours:02d}:{minutes:02d}:{seconds_part:02d}"
            elif kind == 'n' and value and int(cell.get('s', 0)) in dates:
                days = float(value)
                epoch = datetime.datetime(1904, 1, 1) if mac_dates else datetime.datetime(1899, 12, 30)
                if not mac_dates and 0 < days < 60:
                    days += 1
                date = epoch + datetime.timedelta(days=days)
                value = str(date.date()) if date.time() == datetime.time() else date.isoformat(' ', 'seconds')
            size += len(value)
            check(size <= 1000000, 'too_large')
            cells.append(value)
        yield number, '\t'.join(cells) + '\n'


def workbook(package, out):
    strings = []
    if 'xl/sharedStrings.xml' in package.entries:
        strings = [text_runs(e) for e in elements(package, 'xl/sharedStrings.xml', 'si')]
    dates, elapsed = date_styles(package)
    main = 'xl/workbook.xml'
    root = package.xml(main)
    mac_dates = any(x.get('date1904') in ('1', 'true') for x in descendants(root, 'workbookPr'))
    count = 0
    for entry, path in ordered(package, main, 'sheet', 'xl/worksheets/sheet', root):
        count += 1
        label = entry.get('name', f'表 {count}')[:100]
        if entry.get('state') in ('hidden', 'veryHidden'):
            label += '（隐藏）'
        rows(out, label, sheet_lines(package, path, strings, dates, elapsed, mac_dates))
    check(count)
    return out.finish('sheet', f'共 {count} 张表')


class Body(html.parser.HTMLParser):
    def __init__(self):
        super().__init__()
        self.skip = []
        self.lines = []

    def handle_starttag(self, name, attrs):
        if name in ('script', 'style', 'head', 'template', 'iframe', 'object', 'noscript'):
            self.skip.append(name)
        if not self.skip and name in ('p', 'br', 'div', 'li', 'tr', 'h1', 'h2', 'h3', 'section'):
            self.lines.append('\n')

    def handle_endtag(self, name):
        if self.skip and self.skip[-1] == name:
            self.skip.pop()

    def handle_data(self, text):
        if not self.skip:
            self.lines.append(text)


def html_text(text):
    body = Body()
    body.feed(text)
    body.close()
    return ''.join(body.lines).strip()


def book(package, out):
    container = package.xml('META-INF/container.xml')
    opf = next(descendants(container, 'rootfile')).get('full-path')
    tree = package.xml(opf)
    items = {e.get('id'): e.get('href') for e in descendants(tree, 'item')}
    for ref in descendants(tree, 'itemref'):
        href = unquote(items[ref.get('idref')])
        if ':' in href or href.startswith('/'):
            continue
        name = posixpath.normpath(posixpath.join(posixpath.dirname(opf), href))
        if name in package.entries:
            # Only the HTML parser sees these chapters. A simple HTML5 doctype
            # has no external identifiers or entity declarations.
            data = re.sub(rb'<!doctype[ \t\r\n\f]+html[ \t\r\n\f]*>', b'', package.read(name),
                          count=1, flags=re.I)
            for _ in checked_xml(data[i:i+65536] for i in range(0, len(data), 65536)):
                pass
            out.part(f'第 {len(out.parts)+1} 节', html_text(data.decode('utf-8-sig')))
    check(out.parts)
    return out.finish('book', f'共 {len(out.parts)} 节')


def mail(path, out):
    check(path.stat().st_size <= 32 << 20, 'too_large')
    with path.open('rb') as stream:
        message = BytesParser(policy=policy.default).parse(stream)
    body = message.get_body(preferencelist=('plain', 'html'))
    text = body.get_content() if body is not None else ''
    if body is not None and body.get_content_subtype() == 'html':
        text = html_text(text)
    names = []
    for part in message.walk():
        if part.get_filename() or part.get_content_disposition() == 'attachment':
            names.append((part.get_filename() or '未命名').replace('\\', '/').split('/')[-1][:200])
    if names:
        text += '\n附件：' + '、'.join(names)
    out.text([text])
    return out.finish('mail', '一封邮件')


def encoding(sample, out):
    if sample.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        return 'utf-16'
    if sample.startswith(codecs.BOM_UTF8):
        return 'utf-8-sig'
    if b'\0' in sample:
        for i, enc in enumerate(('utf-16-be', 'utf-16-le')):
            if sample[i::2].count(0) > len(sample) // 5:
                return enc
        raise Problem('unsupported')
    candidates = {}
    for enc in ('utf-8', 'gb18030', 'big5'):
        try:
            value = codecs.getincrementaldecoder(enc)().decode(sample, final=False)
        except UnicodeError:
            continue
        check(not re.search('[\x00-\x08\x0e-\x1a\x1c-\x1f]', value), 'unsupported')
        if enc == 'utf-8':
            return enc
        # The two legacy encodings overlap. Prefer common characters over private-use glyphs.
        candidates[enc] = sum(1 if ch in '的了是我在有和大中小文件日期姓名金額内容測試繁體簡體中文標題臺灣檔案說明書報價，。' else
                              -3 if '\ue000' <= ch <= '\uf8ff' or '\u3040' <= ch <= '\u30ff' else 0 for ch in value)
    check(candidates, 'unsupported')
    if len(candidates) > 1 and max(candidates.values()) - min(candidates.values()) < 3:  # Too little to tell them apart.
        out.notes.append('文字编码可能没认准，如有乱码请另存为 UTF-8 再传。')
    return max(candidates, key=candidates.get)


def plain(source, name, out, sample):
    enc = encoding(sample, out)
    preview = codecs.getincrementaldecoder(enc)().decode(sample, final=False)
    if re.match(r'(?is)\s*(?:<!doctype\s+html\b|<(?:html|head|body|article|p|div|h1|script|style)\b)', preview):
        def visible():
            parser = Body()
            with source.open(encoding=enc) as stream:
                while block := stream.read(65536):
                    parser.feed(block)
                    yield from parser.lines
                    parser.lines.clear()
            parser.close()
            yield from parser.lines
        out.text(visible())
        return out.finish('web', '一个网页')
    if len(re.findall(r'(?im)^(?:from|to|subject|date|mime-version|content-type|message-id):', preview)) >= 2:
        return mail(source, out)
    suffix = Path(name).suffix.lower()
    with source.open(encoding=enc, newline='') as stream:
        if suffix in ('.tsv', '.csv'):
            reader = csv.reader(stream, delimiter='\t' if suffix == '.tsv' else ',')
            count = rows(out, '表格', ((i, '\t'.join(row) + '\n') for i, row in enumerate(reader, 1)))
            return out.finish('sheet', f'共 {count} 行')

        def chunks():
            tail = ''
            xml = preview.lstrip().startswith('<')
            while block := stream.read(MAX_TEXT):
                check('\0' not in block, 'unsupported')
                if xml:
                    markup = tail + block.upper()
                    check('<!DOCTYPE' not in markup and '<!ENTITY' not in markup)
                    tail = markup[-16:]
                yield block
        out.text(chunks())
    return out.finish('text')


def legacy(source, kind, out):
    check(source.stat().st_size <= MAX_MEMBER, 'too_large')
    if kind == 'rtf':
        # Do not give a rich-text loader embedded objects or external fields.
        data = source.read_bytes()
        if re.search(rb'\\(?:object|objdata|field|filetbl|includepicture|includetext)\b', data, re.I):
            raise Problem('unsupported', '文档里有外部引用，请另存为纯文本再传。')
    if kind == 'doc':
        with source.open('rb') as stream:
            tail = b''
            while block := stream.read(65536):
                sample = (tail + block).replace(b'\0', b'').lower()
                if b'encryptedpackage' in sample or b'encryptioninfo' in sample:
                    raise Problem('encrypted')
                if b'workbook' in sample or b'powerpoint document' in sample or b'\x00B\x00o\x00o\x00k\x00\x00\x00' in tail + block:
                    raise Problem('unsupported', '旧版表格或幻灯片请另存为 XLSX 或 PPTX 再传。')
                if any(key in sample for key in (b'includepicture', b'includetext', b'ddeauto', b'file://', b'objectpool')):
                    raise Problem('unsupported', '文档里有外部引用，请另存为 DOCX 再传。')
                tail = block[-100:]
    with source.open('rb') as stream, (out.folder / 'plain').open('wb') as target:
        result = subprocess.run(['/usr/bin/textutil', '-convert', 'txt', '-format', kind, '-encoding', 'UTF-8',
                                 '-noload', '-nostore', '-stdin', '-stdout'], stdin=stream, stdout=target,
                                stderr=subprocess.PIPE, timeout=90)
        check(result.returncode == 0)
    with (out.folder / 'plain').open(encoding='utf-8-sig') as stream:
        out.text(iter(lambda: stream.read(MAX_TEXT), ''))
    return out.finish('word')


def zipped(source, out, action, index, nested=False):
    package = Package(source)
    entries = package.entries
    # What Finder adds for itself is not something anyone put there.
    listed = [n for n in entries if not n.startswith('__MACOSX/') and n.rsplit('/', 1)[-1] != '.DS_Store']
    if action == 'member':
        if index >= len(listed):
            raise Problem('unsupported', f'压缩包里只有 {len(listed)} 个文件。')
        key = listed[index]
        path = out.folder / 'selected'
        package.extract(key, path)
        return decode(path, out, key, 'convert', 0, nested=True)
    if any(n.endswith('.iwa') or n.startswith(('QuickLook/', 'Index/Document')) for n in entries):
        raise Problem('unsupported', '请用 Pages、Numbers 或 Keynote 导出为 DOCX、XLSX 或 PPTX 再传。')
    if 'word/document.xml' in entries:
        name = 'word/document.xml'
        root = package.xml(name)

        def lines():
            previous = ''
            for line in paragraphs(root):
                if previous:
                    yield previous
                previous = line
            yield previous.rstrip('\n')
        out.text(lines())
        pictures(package, name, root, out)
        return out.finish('word')
    if 'xl/workbook.xml' in entries:
        return workbook(package, out)
    if 'ppt/presentation.xml' in entries:
        return slides(package, out)
    if 'META-INF/container.xml' in entries:
        check('META-INF/encryption.xml' not in entries, 'encrypted')
        return book(package, out)
    if 'content.xml' in entries and 'mimetype' in entries:
        check(package.read('mimetype').strip() == b'application/vnd.oasis.opendocument.text', 'unsupported')
        if 'META-INF/manifest.xml' in entries:
            # Older writers put a DOCTYPE here. Nothing else is wanted from it, so it is never parsed.
            check(b'encryption-data' not in package.read('META-INF/manifest.xml'), 'encrypted')
        # Rebuild a text-only ODT. No other members, xlinks, scripts or embedded objects reach textutil.
        root = package.xml('content.xml')
        for parent in root.iter():
            for child in list(parent):
                if tag(child) in ('scripts', 'script', 'object', 'object-ole', 'image', 'plugin'):
                    parent.remove(child)
            for key in list(parent.attrib):
                if key.endswith(('href', 'src')):
                    del parent.attrib[key]
        path = out.folder / 'clean.odt'
        with zipfile.ZipFile(path, 'w') as z:
            z.writestr('mimetype', 'application/vnd.oasis.opendocument.text')
            z.writestr('content.xml', ET.tostring(root, encoding='utf-8', xml_declaration=True))
        return legacy(path, 'odt', out)
    # Exactly one generic archive may surround a document. Its contents are never recursively listed.
    check(not nested, 'too_large')
    lines = []
    size = 0
    for number, key in enumerate(listed, 1):
        line = f'{number}. {key}\t{entries[key].file_size} 字节\n'
        if size + len(line) > MAX_TEXT:
            out.part(f'清单 {len(out.parts)+1}', ''.join(lines))
            lines, size = [], 0
        lines.append(line)
        size += len(line)
    out.part(f'清单 {len(out.parts)+1}', ''.join(lines))
    return out.finish('archive', f'共 {len(listed)} 个文件')


def javascript(script, *args):
    result = subprocess.run(['/usr/bin/osascript', '-l', 'JavaScript', '-e', script, *map(str, args)],
                            input=b'', capture_output=True, timeout=110)
    check(result.returncode == 0)
    return result.stdout.strip()


_PDF = r"""
ObjC.import('Foundation'); ObjC.import('AppKit'); ObjC.import('PDFKit');
function run([from, folder, number]) {
  const doc = $.PDFDocument.alloc.initWithData($.NSData.dataWithContentsOfFile(from));
  if (doc.isLocked) return 'encrypted';
  const count = Number(doc.pageCount), n = Number(number);
  if (!count || count > 9999 || n > count) return String(count);
  if (!n) {
    for (let i=0; i<count; i++) {
      const page = doc.pageAtIndex(i);
      const s = ObjC.unwrap(page.string) || '';
      if (s.trim() && !$(s).writeToFileAtomicallyEncodingError(folder+'/'+(i+1)+'.page',false,4,$()))
        return 'error';
    }
  } else {
    const page = doc.pageAtIndex(n-1), rect = page.boundsForBox(1);
    const rotated = Number(page.rotation) % 180 !== 0;
    const w = rotated ? rect.size.height : rect.size.width, h = rotated ? rect.size.width : rect.size.height;
    const scale = 1600 / Math.max(w,h);
    const W = Math.ceil(w*scale), H = Math.ceil(h*scale);
    if (!(W>0 && H>0 && W<=1601 && H<=1601)) return 'error';
    const bitmap = $.NSBitmapImageRep.alloc.initWithBitmapDataPlanesPixelsWidePixelsHighBitsPerSampleSamplesPerPixelHasAlphaIsPlanarColorSpaceNameBytesPerRowBitsPerPixel(
        $(), W,H,8,4,true,false,$.NSDeviceRGBColorSpace,0,0);
    const context = $.NSGraphicsContext.graphicsContextWithBitmapImageRep(bitmap);
    const ctx = context.CGContext;
    $.CGContextSetRGBFillColor(ctx,1,1,1,1);
    $.CGContextFillRect(ctx,$.CGRectMake(0,0,W,H));
    $.CGContextScaleCTM(ctx,scale,scale);
    page.drawWithBoxToContext(1, ctx);
    const data = bitmap.representationUsingTypeProperties(3, $({NSImageCompressionFactor:.85}));
    if (!data.writeToFileAtomically(folder+'/page.jpg',false)) return 'error';
  }
  return String(count);
}
"""


def pdf(source, out, number, nested=False):
    result = javascript(_PDF, source, out.folder, number)
    if result == b'encrypted':
        raise Problem('encrypted', '这个 PDF 有密码，去掉密码再传。')
    count = int(result)
    check(0 < count <= MAX_PARTS, 'too_large' if count > MAX_PARTS else 'damaged')
    if number:
        check(number <= count)
        name = f'{number:04d}-1.jpg'
        (out.folder / 'page.jpg').rename(out.folder / name)
        return dict(ok=True, images=[name])
    scanned = shown = 0
    for n in range(1, count+1):
        file = out.folder / f'{n}.page'
        text = file.read_text(encoding='utf8') if file.exists() else ''
        scanned += not text
        part = out.part(f'第 {n} 页' + ('' if text else '（无文字）'), text, True)
        if nested and not text and shown < 4:
            # Pages of a file inside an archive cannot be asked for later, so the first ones come along.
            javascript(_PDF, source, out.folder, n)
            name = f'{n:04d}-1.jpg'
            (out.folder / 'page.jpg').rename(out.folder / name)
            part['images'].append(name)
            shown += 1
    if scanned:
        out.notes.append(f'有 {scanned} 页没有文字，可能是扫描件。'
                         + (f'这里附了前 {shown} 页的画面，其余的要把这份 PDF 单独传来看。' if 0 < shown < scanned else ''))
    return out.finish('pdf', f'共 {count} 页')


_STILL = r"""
ObjC.import('Foundation'); ObjC.import('ImageIO'); ObjC.import('CoreGraphics');
function run([from, to]) {
  const src = $.CGImageSourceCreateWithURL($.NSURL.fileURLWithPath(from), $());
  const opts = $.NSMutableDictionary.alloc.init;
  opts.setObjectForKey($(true), ObjC.castRefToObject($.kCGImageSourceCreateThumbnailFromImageAlways));
  opts.setObjectForKey($(true), ObjC.castRefToObject($.kCGImageSourceCreateThumbnailWithTransform));
  opts.setObjectForKey($(2000), ObjC.castRefToObject($.kCGImageSourceThumbnailMaxPixelSize));
  const image = $.CGImageSourceCreateThumbnailAtIndex(src, 0, opts);
  const w = Number($.CGImageGetWidth(image)), h = Number($.CGImageGetHeight(image));
  if (!(w>0 && h>0 && w<=2000 && h<=2000)) return 'error';
  const ctx = $.CGBitmapContextCreate($(),w,h,8,0,$.CGColorSpaceCreateDeviceRGB(),$.kCGImageAlphaNoneSkipLast);
  const box = $.CGRectMake(0,0,w,h);
  $.CGContextSetRGBFillColor(ctx,1,1,1,1); $.CGContextFillRect(ctx,box);
  $.CGContextDrawImage(ctx,box,image);
  const out = $.CGImageDestinationCreateWithURL($.NSURL.fileURLWithPath(to),$('public.jpeg'),1,$());
  $.CGImageDestinationAddImage(out,$.CGBitmapContextCreateImage(ctx),$());
  return $.CGImageDestinationFinalize(out) ? 'ok' : 'error';
}
"""


def preview_script(key):
    # Reuse the exact sampling logic used by video.Previews, without importing
    # its QQ, platform or application dependencies into this sandbox.
    tree = ast.parse(Path(__file__).with_name('preview_image.py').read_text(encoding='utf8'))
    for node in tree.body:
        if isinstance(node, ast.Assign) and getattr(node.targets[0], 'id', None) == key:
            return ast.literal_eval(node.value)
    raise Problem('failed')


def head(path):
    with path.open('rb') as stream:
        return stream.read(65536)


def image_kind(data):
    return (data.startswith((b'\xff\xd8\xff', b'\x89PNG\r\n\x1a\n', b'GIF87a', b'GIF89a', b'II*\0',
                             b'MM\0*', b'8BPS')) or
            data.startswith(b'BM') and b'\0' in data[2:14] or
            data.startswith(b'RIFF') and data[8:12] == b'WEBP' or
            data[4:8] == b'ftyp' and data[8:12] in (b'heic', b'heix', b'hevc', b'hevx', b'mif1',
                                                     b'msf1', b'avif', b'avis'))


def image(path, out):
    data = head(path)
    part = out.parts[-1]
    name = f"{len(out.parts):04d}-{len(part['images'])+1}.jpg"
    dest = out.folder / name
    try:
        if (data.startswith(b'GIF') or b'acTL' in data[:1000] or data[12:16] == b'VP8X'
                or data[8:12] in (b'hevc', b'hevx', b'msf1', b'avis')):
            if json.loads(javascript(preview_script('_GRID'), path, dest, 8)).get('cells'):
                part['images'].append(name)
                return True
        if javascript(_STILL, path, dest) != b'ok':
            return False
    except (Problem, ValueError):
        return False
    part['images'].append(name)
    return True


def audio(out):
    out.notes.append('还不能听录音')
    return out.finish('audio', '一段录音')


def video(source, out, sample):
    path = out.folder / ('clip.mov' if sample[8:12] == b'qt  ' else 'clip.mp4')
    shutil.copyfile(source, path)
    javascript(preview_script('_FILM'), path, out.folder, 'no', 15)
    part = out.part('视频画面')
    for image_path in sorted(out.folder.glob('*-*-*-*.jpg')):
        name = f"0001-{len(part['images'])+1}.jpg"
        image_path.rename(out.folder / name)
        part['images'].append(name)
    if not part['images']:
        out.notes.append('没能取出视频画面，请试试另存为 MP4。')
    return out.finish('video', '一段视频')


def decode(source, out, name, action, index, nested=False):
    sample = head(source)
    if not sample:
        raise Problem('damaged', '文件是空的，请检查后再传。')
    if sample.lstrip().startswith(b'%PDF-'):
        check(action != 'member')
        return pdf(source, out, index if action == 'render' else 0, nested)
    check(action != 'render')
    if sample.startswith((b'PK\x03\x04', b'PK\x05\x06')):
        return zipped(source, out, action, index, nested)
    check(action != 'member')
    if sample.startswith(b'{\\rtf'):
        return legacy(source, 'rtf', out)
    if sample.startswith(b'\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1'):
        return legacy(source, 'doc', out)
    if image_kind(sample):
        out.part('图片')
        check(image(source, out))
        return out.finish('image', '一张图片')
    if (sample.startswith((b'ID3', b'fLaC', b'OggS', b'#!AMR', b'caff', b'\xff\xfb', b'\xff\xf1', b'\xff\xf9'))
            or sample[8:12] in (b'WAVE', b'AIFF', b'AIFC', b'M4A ', b'M4B ')
            or sample[4:8] == b'ftyp' and b'soun' in sample and b'vide' not in sample):
        return audio(out)
    if sample[4:8] in (b'ftyp', b'moov', b'mdat', b'wide'):
        check(8 <= int.from_bytes(sample[:4], 'big') <= source.stat().st_size)
        return video(source, out, sample)
    return plain(source, name, out, sample)


def convert_file(source, folder, name, action='convert', index=0):
    try:
        return decode(source, Output(folder), name, action, index)
    except Problem as exc:
        return exc.result
    except subprocess.TimeoutExpired:
        code = 'timeout'
    except MemoryError:
        code = 'too_large'
    except Exception:
        code = 'damaged'
    return dict(ok=False, code=code, message=ERRORS[code])


if __name__ == '__main__':
    src, dest, operation, number, suffix = sys.argv[1:]
    manifest = convert_file(Path(src), Path(dest), 'file' + suffix, operation, int(number))
    (Path(dest) / 'manifest.json').write_text(json.dumps(manifest, ensure_ascii=False), encoding='utf8')
