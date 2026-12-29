"""Validate a single Huffman JPEG up to its actual end marker, including multi-scan files."""
import re

_MARKER = re.compile(b'\xff+([^\xff]|$)')


def _check(condition):
    if not condition:
        raise ValueError('invalid JPEG')


def _tables(marker, body, tables):
    _check(body)
    while body:
        kind, key = divmod(body[0], 16)
        _check(kind <= 1 and key <= 3)
        if marker == 0xdb:
            size = 1 + 64*(kind+1)
            _check(len(body) >= size and all(int.from_bytes(body[i:i+kind+1], 'big')
                                             for i in range(1, size, kind+1)))
        else:
            counts = body[1:17]
            size = 17 + sum(counts)
            _check(17 < size <= 273 and len(body) >= size)
            available = 1
            for count in counts:
                available = 2*available - count
                _check(available > 0)
            _check(kind or max(body[17:size]) <= 11)
        tables.add(body[0])
        body = body[size:]


def _scan_end(data, pos, restart, units, minimum_bits):
    # FF 00 represents a literal FF. A restart is not the end of a scan.
    number = stuffed = 0
    for match in _MARKER.finditer(data, pos):
        _check(match[1])
        code = match[1][0]
        if not code:
            _check(match.end()-match.start() == 2)
            stuffed += 1
            continue
        # Every sequential block needs both a DC and an AC symbol. A DC-only
        # progressive pass still needs at least one bit per block. Count real
        # entropy bytes, excluding stuffed zeroes and restart markers.
        count = min(restart, units) if restart else units
        length = match.start()-pos-stuffed
        _check(length > 0 and length*8 >= count*minimum_bits)
        units -= count
        if not 0xd0 <= code <= 0xd7:
            _check(units == 0)
            return match.start()
        _check(units and restart and code == 0xd0 + number % 8)
        number += 1
        stuffed = 0
        pos = match.end()
    raise ValueError('unfinished JPEG scan')


def validate(data, minimum):
    _check(data.startswith(b'\xff\xd8'))
    pos, restart = 2, 0
    frame, sampling, dc, quantizers, huffman = {}, {}, set(), set(), set()
    while pos < len(data):
        match = _MARKER.match(data, pos)
        _check(match and match[1])
        code, pos = match[1][0], match.end()
        if code == 0xd9:
            _check(frame and dc == frame.keys() and pos == len(data))
            return
        size = int.from_bytes(data[pos:pos+2], 'big')
        _check(size >= 2 and pos+size <= len(data))
        body = data[pos+2:pos+size]
        pos += size
        if code in (0xc0, 0xc1, 0xc2):
            _check(not frame and len(body) >= 9 and body[0] == 8)
            height, width = int.from_bytes(body[1:3], 'big'), int.from_bytes(body[3:5], 'big')
            _check(minimum <= width <= 1400 and minimum <= height <= 1400)
            _check(1 <= body[5] <= 4 and len(body) == 6+3*body[5])
            progressive = code == 0xc2
            for i in range(6, len(body), 3):
                key, factors, table = body[i:i+3]
                _check(key not in frame and table <= 3 and all(1 <= n <= 4 for n in divmod(factors, 16)))
                frame[key] = table
                sampling[key] = divmod(factors, 16)
            max_x, max_y = map(max, zip(*sampling.values()))
        elif code in (0xdb, 0xc4):
            _tables(code, body, quantizers if code == 0xdb else huffman)
        elif code == 0xdd:
            _check(len(body) == 2)
            restart = int.from_bytes(body, 'big')
        elif code == 0xda:
            _check(frame and body and 1 <= body[0] <= len(frame) and len(body) == 4+2*body[0])
            start, end, bits = body[-3:]
            _check(0 <= start <= end <= 63 and (progressive or (start, end, bits) == (0, 63, 0)))
            if progressive:
                high, low = divmod(bits, 16)
                _check((not high or high == low+1) and low <= 13 and (not end if not start else body[0] == 1))
            keys = body[1:-3:2]
            _check(len(set(keys)) == len(keys))
            for key, table in zip(keys, body[2:-3:2]):
                _check(frame.get(key) in quantizers)
                if not start and bits < 16:
                    _check(key not in dc and table >> 4 in huffman)
                    dc.add(key)
                _check(key in dc and (not end or (16 + (table & 15)) in huffman))
            if len(keys) == 1:
                x, y = sampling[keys[0]]
                blocks = 1
            else:
                x = y = 1
                blocks = sum(sampling[k][0]*sampling[k][1] for k in keys)
                _check(blocks <= 10)
            units = ((width*x+8*max_x-1)//(8*max_x))*((height*y+8*max_y-1)//(8*max_y))
            pos = _scan_end(data, pos, restart, units, blocks*(0 if start else 1 if progressive else 2))
        else:
            _check(code == 0xfe or 0xe0 <= code <= 0xef)
    raise ValueError('missing JPEG end')
