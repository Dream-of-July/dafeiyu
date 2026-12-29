"""Static portraits and saved QQ avatars. The index holds only server-generated version tokens."""
import base64
import os
import re
import secrets
import zlib

from platforms import native
from platforms.base import atomic_write
from . import character_jpeg
from .character_data import BUILTINS, DEFAULT

KINDS = ('her', 'face')
QQ = 'qq/'
STATES = ('', *'angry asleep blue drained drowsy focus gentle hush laugh lost pout rest think wake'.split())
MAX_BYTES = 2 * 1024 * 1024
PREFIX = '/api/character-picture/'
BASE = 'base'  # which shipped character a copy looks like until it has pictures of its own
_TOKEN = re.compile('[0-9a-f]{32}')


def _check(valid):
    if not valid:
        raise ValueError('invalid portrait')


def _int(data):
    return int.from_bytes(data, 'little')


def check_webp(data):
    """Check the RIFF framing and the encoded frame, not just an extended canvas."""
    _check(30 <= len(data) <= MAX_BYTES and data[:4] == b'RIFF' and data[8:12] == b'WEBP'
           and _int(data[4:8]) == len(data)-8)
    pos, canvas, frame = 12, None, None
    seen = set()
    while pos < len(data):
        tag = data[pos:pos+4]
        size = _int(data[pos+4:pos+8])
        end = pos + 8 + size
        _check(size and end <= len(data) and tag not in seen)
        chunk = data[pos+8:end]
        if tag == b'VP8X':
            _check(pos == 12 and size == 10 and not chunk[0] & 0xc3 and not _int(chunk[1:4]))
            canvas = (_int(chunk[4:7])+1, _int(chunk[7:10])+1)
        elif tag == b'VP8 ':
            bits = _int(chunk[:3])
            _check(not frame and size > 10 and chunk[3:6] == b'\x9d\x01\x2a'
                   and not bits & 1 and bits & 16 and 0 < bits >> 5 < size-10)
            frame = (_int(chunk[6:8]) & 16383, _int(chunk[8:10]) & 16383)
        elif tag == b'VP8L':
            _check(not frame and size > 5 and chunk[0] == 47 and not chunk[4] & 0xe0 and b'ALPH' not in seen)
            bits = _int(chunk[1:5])
            frame = ((bits & 16383)+1, ((bits >> 14) & 16383)+1)
        else:
            _check(canvas and tag in (b'ALPH', b'ICCP', b'EXIF', b'XMP '))
            if tag == b'ALPH':
                _check(not frame and size > 1 and not chunk[0] & 0xc2)
        seen.add(tag)
        pos = end + size % 2
        _check(pos <= len(data) and (pos == end or not data[end]))
    _check(frame and (not canvas or frame == canvas) and all(1 <= n <= 1400 for n in frame))


def check_png(data, minimum=1):
    """Validate complete chunks and a bounded, single zlib stream of scanlines."""
    _check(57 <= len(data) <= MAX_BYTES and data.startswith(b'\x89PNG\r\n\x1a\n'))
    pos, tags, compressed = 8, set(), bytearray()
    previous = None
    while pos < len(data):
        size = int.from_bytes(data[pos:pos+4], 'big')
        end = pos + 12 + size
        _check(end <= len(data))
        tag, chunk = data[pos+4:pos+8], data[pos+8:end-4]
        _check(int.from_bytes(data[end-4:end], 'big') == zlib.crc32(data[pos+4:end-4]))
        _check(tag.isalpha() and tag not in (b'acTL', b'fcTL', b'fdAT') and (tags or tag == b'IHDR'))
        _check(tag == b'IDAT' or tag not in tags)
        if tag == b'IHDR':
            _check(size == 13)
            w, h = int.from_bytes(chunk[:4], 'big'), int.from_bytes(chunk[4:8], 'big')
            _check(minimum <= w <= 1400 and minimum <= h <= 1400)
            depth, color, compression, filtering, interlace = chunk[8:]
            depths = {0: (1, 2, 4, 8, 16), 2: (8, 16), 3: (1, 2, 4, 8), 4: (8, 16), 6: (8, 16)}
            _check(depth in depths.get(color, ()) and not compression and not filtering and interlace <= 1)
            bits = depth * {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}[color]
        elif tag == b'PLTE':
            _check(tag not in tags and b'IDAT' not in tags and color not in (0, 4)
                   and 0 < size <= 768 and not size % 3 and (color != 3 or size <= 3*(1 << depth)))
        elif tag == b'IDAT':
            _check((tag not in tags or previous == tag) and (color != 3 or b'PLTE' in tags))
            compressed.extend(chunk)
        elif tag == b'IEND':
            _check(not size and end == len(data))
        else:
            _check(tag[:1].islower())
        previous = tag
        tags.add(tag)
        pos = end
    _check(compressed and previous == b'IEND')
    passes = ((0, 0, 8, 8), (4, 0, 8, 8), (0, 4, 4, 8), (2, 0, 4, 4),
              (0, 2, 2, 4), (1, 0, 2, 2), (0, 1, 1, 2)) if interlace else ((0, 0, 1, 1),)
    rows = [1+(len(range(x, w, dx))*bits+7)//8 for x, y, dx, dy in passes if x < w for _ in range(y, h, dy)]
    decoder = zlib.decompressobj()
    try:
        pixels = decoder.decompress(compressed, sum(rows)+1)
    except zlib.error:
        raise ValueError('invalid PNG data') from None
    _check(decoder.eof and not decoder.unused_data and len(pixels) == sum(rows))
    pos = 0
    for stride in rows:
        _check(pixels[pos] <= 4)
        pos += stride


def mime(data):
    if data.startswith(b'\xff\xd8'):
        return 'image/jpeg'
    return 'image/png' if data[:8] == b'\x89PNG\r\n\x1a\n' else 'image/webp'


def check_picture(data, *, for_qq=False):
    _check(len(data) <= MAX_BYTES)
    minimum = 256 if for_qq else 1
    kind = mime(data)
    if kind == 'image/jpeg':
        character_jpeg.validate(data, minimum)
    elif kind == 'image/png':
        check_png(data, minimum)
    else:
        _check(not for_qq)
        check_webp(data)


def decode(text, *, for_qq=False):
    _check(type(text) is str and len(text) <= 4*((MAX_BYTES+2)//3))
    data = base64.b64decode(text, validate=True)
    check_picture(data, for_qq=for_qq)
    return data


def validate_index(index, custom):
    _check(type(index) is dict and index.keys() <= custom.keys() | BUILTINS.keys())
    slots = {kind+'/'+state for kind in KINDS for state in STATES}
    for key, row in index.items():
        allowed = {QQ} if key in BUILTINS else slots | {BASE, QQ}
        _check(type(row) is dict and row.keys() <= allowed and row.get(BASE, DEFAULT) in BUILTINS)
        _check(all(type(v) is str and _TOKEN.fullmatch(v) for v in _versions(row)))


def _versions(row):
    return [version for slot, version in row.items() if slot != BASE]


def _path(home, token):
    _check(_TOKEN.fullmatch(token))
    return home / ('portrait-'+token+'.webp')


def edit(home, row, payload, *, put):
    _check(set(payload) == ({'id', 'kind', 'state'} | ({'data'} if put else set())))
    kind, state = payload['kind'], payload['state']
    _check((kind in KINDS and state in STATES) or (kind == 'qq' and state == ''))
    slot = kind+'/'+state
    if not put:
        row.pop(slot, None)
        return
    data = decode(payload['data'])
    _check(mime(data) != 'image/jpeg')
    store(home, row, slot, data)


def store(home, row, slot, data):
    token = secrets.token_hex(16)
    atomic_write(native, _path(home, token), data)
    row[slot] = token


def read(home, index, token):
    for row in index.values():
        for version in _versions(row):
            if token == version:
                with os.fdopen(native.open_file(_path(home, version)), 'rb') as stream:
                    _check(native.private_file(stream.fileno()))
                    data = stream.read(MAX_BYTES+1)
                check_picture(data)
                return data
    raise ValueError('unknown portrait')


def cleanup(home, old, new):
    def tokens(index):
        return {token for row in index.values() for token in _versions(row)}
    for token in tokens(old) - tokens(new):
        try:
            _path(home, token).unlink(missing_ok=True)
        except OSError:
            pass  # An orphan is never served.


def shipped(key, kind, state):
    return '/ui-' + '-'.join(filter(None, ('' if key == DEFAULT else key, kind, state))) + '.webp'


def view(home, key, row):
    base = key if key in BUILTINS else row.get(BASE, DEFAULT)
    row = {slot: token for slot, token in row.items()
           if slot != BASE and not (path := _path(home, token)).is_symlink() and path.is_file()}
    pictures = {kind: {} for kind in KINDS}
    for state in STATES:
        for kind in KINDS:
            version = (row.get(kind+'/'+state) or row.get(kind+'/')
                       or row.get('her/'+state) or row.get('her/'))
            pictures[kind][state] = PREFIX+version if version else shipped(base, kind, state)
    pictures['qq'] = {'': PREFIX+row[QQ]} if QQ in row else {}
    return dict(pictures=pictures, uploaded={k: [s for s in states if k+'/'+s in row]
                                            for k, states in pictures.items()})
