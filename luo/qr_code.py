"""QR codes for short links: bytes, error correction M, versions 1 to 6 (up to 106 bytes).

macOS can draw them too, but only with a graphics device, which the sandbox and virtual Macs may not have."""

# version: (correction bytes per block, blocks, data bytes per block)
_SIZES = {1: (10, 1, 16), 2: (16, 1, 28), 3: (26, 1, 44), 4: (18, 2, 32), 5: (24, 2, 43), 6: (16, 4, 27)}
_MASKS = (lambda x, y: (x+y) % 2, lambda x, y: y % 2, lambda x, y: x % 3, lambda x, y: (x+y) % 3,
          lambda x, y: (x//3 + y//2) % 2, lambda x, y: x*y % 2 + x*y % 3,
          lambda x, y: (x*y % 2 + x*y % 3) % 2, lambda x, y: ((x+y) % 2 + x*y % 3) % 2)
_EXP = [1]
while len(_EXP) < 510:
    _EXP.append(_EXP[-1]*2 ^ (0x11d if _EXP[-1] > 127 else 0))
_LOG = {v: i for i, v in enumerate(_EXP[:255])}


def _times(a, b):
    return _EXP[_LOG[a] + _LOG[b]] if a and b else 0


def _correction(data, n):
    divisor = [1]
    for i in range(n):
        divisor = [a ^ _times(b, _EXP[i]) for a, b in zip(divisor + [0], [0] + divisor)]
    rest = list(data) + [0]*n
    for i in range(len(data)):
        lead = rest[i]
        for j, d in enumerate(divisor):
            rest[i+j] ^= _times(lead, d)
    return rest[-n:]


def _codewords(data, version):
    extra, blocks, size = _SIZES[version]
    bits = f'0100{len(data):08b}' + ''.join(f'{b:08b}' for b in data) + '0000'
    body = [int(bits[i:i+8], 2) for i in range(0, len(bits), 8)]
    body += [(0xec, 0x11)[i % 2] for i in range(blocks*size - len(body))]
    parts = [body[i*size:(i+1)*size] for i in range(blocks)]
    checks = [_correction(p, extra) for p in parts]
    return [b for group in (parts, checks) for column in zip(*group) for b in column]


def _format(mask):
    value = rest = mask  # level M is 00
    for _ in range(10):
        rest = rest << 1 ^ (rest >> 9)*0x537
    return (value << 10 | rest) ^ 0x5412


def _frame(version):
    """The fixed part. None is free for data; the format cells are reserved with 0."""
    n = 17 + 4*version
    cells = [[None]*n for _ in range(n)]
    for i in range(8, n-8):
        cells[6][i] = cells[i][6] = 1 - i % 2
    for cx, cy in ((3, 3), (n-4, 3), (3, n-4)):
        for y in range(max(cy-4, 0), min(cy+5, n)):
            for x in range(max(cx-4, 0), min(cx+5, n)):
                cells[y][x] = int(max(abs(x-cx), abs(y-cy)) not in (2, 4))
    if version > 1:
        for y in range(n-9, n-4):
            for x in range(n-9, n-4):
                cells[y][x] = int(max(abs(x-n+7), abs(y-n+7)) != 1)
    for i in range(9):
        for x, y in ((8, i), (i, 8)):
            if cells[y][x] is None:
                cells[y][x] = 0
    for i in range(8):
        cells[8][n-1-i] = cells[n-1-i][8] = 0
    return cells


def _draw(frame, words, mask):
    n = len(frame)
    cells = [row[:] for row in frame]
    bits = iter(''.join(f'{w:08b}' for w in words))
    up = True
    for right in (*range(n-1, 6, -2), 5, 3, 1):
        for y in (range(n-1, -1, -1) if up else range(n)):
            for x in (right, right-1):
                if frame[y][x] is None:
                    cells[y][x] = int(next(bits, '0')) ^ (not _MASKS[mask](x, y))
        up = not up
    code = _format(mask)
    for i in range(15):
        bit = code >> i & 1
        cells[i + (i > 5) if i < 8 else n-15+i][8] = bit
        cells[8][n-1-i if i < 8 else 15-i - (i > 8)] = bit
    cells[n-8][8] = 1
    return cells


def _penalty(cells):
    n, score = len(cells), 0
    for line in (*cells, *zip(*cells)):
        text = ''.join(map(str, line))
        run = 1
        for a, b in zip(text, text[1:] + ' '):
            if a == b:
                run += 1
                continue
            score += run-2 if run > 4 else 0
            run = 1
        score += 40*sum(text[i:i+11] in ('10111010000', '00001011101') for i in range(n-10))
    for y in range(n-1):
        for x in range(n-1):
            score += 3*(cells[y][x] == cells[y][x+1] == cells[y+1][x] == cells[y+1][x+1])
    dark = sum(map(sum, cells))
    return score + 10*(abs(20*dark - 10*n*n) // (n*n))


def matrix(text):
    """Rows of '0' and '1' without the white border, or [] when the text is too long."""
    data = text.encode('utf8')
    version = next((v for v, (_, blocks, size) in _SIZES.items() if len(data) + 2 <= blocks*size), None)
    if not version:
        return []
    frame, words = _frame(version), _codewords(data, version)
    best = min((_draw(frame, words, mask) for mask in range(8)), key=_penalty)
    return [''.join(map(str, row)) for row in best]
