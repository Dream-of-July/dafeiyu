"""One file per invocation. Load the image's trusted code before restricting filesystem access."""
import json
from pathlib import Path
import re
import socket
import subprocess
import sys

if __name__ == '__main__':
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from docker import isolation
from luo import file_formats as formats
from platforms.linux import decode_media


def pdf_backend(script, source, folder, number):
    """Supply the page files expected by file_formats.pdf, including nested PDFs."""
    formats.check(script == formats._PDF, 'unsupported')
    opts = dict(stdin=subprocess.DEVNULL, capture_output=True, timeout=25)
    info = subprocess.run(['/usr/bin/pdfinfo', str(source)], **opts)
    if b'password' in info.stderr.lower():
        return b'encrypted'
    match = re.search(rb'^Pages:\s+(\d+)', info.stdout, re.M)
    formats.check(not info.returncode and match)
    count = int(match[1])
    formats.check(0 < count <= formats.MAX_PARTS and 0 <= number <= count, 'too_large')
    if number:
        result = subprocess.run(['/usr/bin/pdftoppm', '-f', str(number), '-l', str(number),
                                 '-singlefile', '-scale-to', '1600', '-jpeg', str(source),
                                 str(folder / 'page')], **opts)
        formats.check(not result.returncode and (folder / 'page.jpg').is_file())
    else:
        text = folder / 'pages'
        result = subprocess.run(['/usr/bin/pdftotext', '-enc', 'UTF-8', str(source), str(text)], **opts)
        formats.check(not result.returncode)
        pages = text.read_bytes().split(b'\f', count)
        formats.check(len(pages) >= count)
        for i, page in enumerate(pages[:count], 1):
            if page.strip():
                (folder / f'{i}.page').write_bytes(page)
    return match[1]


def image(path, out):
    if path.stat().st_size > 32 << 20:
        return False
    data = path.read_bytes()
    jpeg = decode_media('still', data, 10)[4:]
    if not jpeg:
        return False
    names = out.parts[-1]['images']
    name = f'{len(out.parts):04d}-{len(names)+1}.jpg'
    (out.folder / name).write_bytes(jpeg)
    names.append(name)
    return True


def unsupported(*args):
    raise formats.Problem('unsupported')


def main():
    source, out = map(Path, sys.argv[1:3])
    action, number, suffix = sys.argv[3:]
    isolation.offline()
    isolation.single_file(source, out)
    if action == 'probe':
        try:
            socket.socket().close()
            return 1
        except PermissionError:
            pass
        try:
            Path(__file__).read_bytes()
            return 1
        except PermissionError:
            return int(source.read_bytes() != b'probe')
    formats.javascript = pdf_backend
    formats.image = image
    formats.legacy = formats.video = unsupported
    result = formats.convert_file(source, out, 'file'+suffix.lower(), action, int(number))
    (out / 'manifest.json').write_text(json.dumps(result, ensure_ascii=False), encoding='utf8')
    return 0


if __name__ == '__main__':
    sys.exit(main())
