"""Bounded FFmpeg contact sheets. Wire format: duration then (pages,page,cells,size,JPEG)*."""
import math
import os
import re
import struct
import subprocess
import time

from platforms.linux import _FILTER_THREADS, _FIT, _jpeg_ok, _remaining, _run


def ceiling(seconds):
    return next(n for until, n in ((5, 6), (15, 9), (60, 18), (180, 27), (3600, 36)) if seconds <= until)


def difference(a, b):
    delta = [x - y for x, y in zip(a, b)]
    peak = max(abs(sum(delta[i:i+3])) for i in range(0, 192, 3))
    return max(sum(map(abs, delta)) / 192, peak * .625 / 3)


def choose(frames, limit):
    if len(frames) <= limit:
        return frames
    picked = [frames[0], frames[-1]]

    def score(frame):
        gaps = [(abs(frame[0] - p[0]), p) for p in picked]
        gap = min(g for g, _ in gaps)
        duplicate = any(difference(frame[1], p[1]) < 5 for g, p in gaps if g == gap)
        return gap * (1 + min(4, frame[2] / 18)) * (.25 if duplicate else 1)

    while len(picked) < limit:
        picked.append(max(frames, key=score))
    return sorted(picked)


def layout(n, w, h):
    best = 0
    for cols in range(1, n + 1):
        rows = math.ceil(n / cols)
        scale = min((1280 - 6*(cols-1))/cols/w, (1280 - 6*(rows-1))/rows/h)
        score = scale * (1 - .02*(rows*cols-n))
        if score > best:
            best = score
            result = cols, rows, max(1, int(w*min(1, scale))), max(1, int(h*min(1, scale)))
    return result


def stamp(canvas, width, x, y, cw, ch, seconds):
    glyphs = ('75557','26227','71747','71717','55711','74717','74757','71111','75757','75717','02020')
    label = '%d:%02d' % divmod(int(seconds), 60)
    unit = max(1, min(5, max(cw, ch)//86, cw//(4*len(label)+3), ch//9))
    width_px = min(cw, (4*len(label)+3)*unit)
    y += max(0, ch-9*unit)
    shade = bytes(int(i*.22) for i in range(256))
    for row in range(min(ch, 9*unit)):
        start = ((y+row)*width+x)*3
        end = start + width_px*3
        canvas[start:end] = canvas[start:end].translate(shade)
        r = row//unit - 2
        if 0 <= r < 5:
            for i, char in enumerate(label):
                bits = int(glyphs[10 if char == ':' else int(char)][r])
                for col in range(3):
                    at = start + (2+i*4+col)*unit*3
                    if bits & (4 >> col) and at+3*unit <= end:
                        canvas[at:at+3*unit] = b'\xff'*(3*unit)


def scan(ffmpeg, folder, source, duration, deadline):
    # Keep actual display times (including sparse and variable-rate tracks), never a synthetic fps.
    n = min(144, max(ceiling(duration)*3, math.ceil(duration*3)))
    select = f"select='isnan(prev_selected_t)+gt(floor(t*{n}/{duration}),floor(prev_selected_t*{n}/{duration}))'"
    graph = (f'[0:v:0]{select},{_FIT},setsar=1,metadata=mode=add:key=dfy:value=1,'
             'metadata=mode=print:key=dfy:file=times.txt,split[photo][small];'
             '[small]scale=8:8:flags=area,format=rgb24[sig]')
    opts = ['-threads', '1', '-frames:v', str(n), '-fps_mode', 'passthrough']
    cmd = [ffmpeg, '-v', 'error', *_FILTER_THREADS, '-threads', '1', '-i', str(source),
           '-filter_complex', graph, '-map', '[photo]', *opts, '-q:v', '4', 'scan%03d.jpg',
           '-map', '[sig]', *opts, '-f', 'rawvideo', 'signatures']
    _run(cmd, deadline, folder)
    samples = (folder / 'signatures').read_bytes()
    times = re.findall(r'pts_time:([^\s]+)', (folder / 'times.txt').read_text())
    frames = []
    previous = None
    for i, at in enumerate(times[:n]):
        t, pixels = float(at), samples[i*192:(i+1)*192]
        path = folder / f'scan{i+1:03d}.jpg'
        if not 0 <= t < duration or len(pixels) != 192 or not _jpeg_ok(path):
            continue
        change = difference(previous, pixels) if previous else 0
        previous = pixels
        if not frames or t > frames[-1][0] and difference(frames[-1][1], pixels) >= 5:
            frames.append((t, pixels, change, path))
        elif len(frames) > 1 and t > frames[-1][0] and i == len(times)-1:
            frames[-1] = (t, pixels, change, path)
    return frames


def sheet(ffmpeg, folder, cells, w, h, deadline):
    cols, rows, cw, ch = layout(len(cells), w, h)
    width, height = cols*(cw+6)-6, rows*(ch+6)-6
    cmd = [ffmpeg, '-v', 'error', '-y', *_FILTER_THREADS, '-threads', '1']
    for i, cell in enumerate(cells):
        path = folder / f'cell{i:02d}.jpg'
        path.unlink(missing_ok=True)
        os.link(cell[3], path)
    out = folder / 'sheet.jpg'
    raw = folder / 'canvas.rgb'
    raw.unlink(missing_ok=True)
    _run(cmd + ['-i', 'cell%02d.jpg', '-threads', '1', '-vf',
                f'scale={cw}:{ch},format=rgb24,tile={cols}x{rows}:nb_frames={len(cells)}:padding=6',
                '-frames:v', '1', '-f', 'rawvideo', raw.name], deadline, folder)
    canvas = bytearray(raw.read_bytes())
    if len(canvas) != width*height*3:
        raise ValueError
    for i, cell in enumerate(cells):
        stamp(canvas, width, i%cols*(cw+6), i//cols*(ch+6), cw, ch, cell[0])
    raw.write_bytes(canvas)
    out.unlink(missing_ok=True)
    _run(cmd + ['-f', 'rawvideo', '-pix_fmt', 'rgb24', '-s', f'{width}x{height}', '-i', raw.name,
                '-threads', '1', '-frames:v', '1', '-q:v', '4', out.name], deadline, folder)
    if not _jpeg_ok(out):
        raise ValueError
    return out.read_bytes()


def film(ffmpeg, folder, source, stream, duration, deadline):
    w, h = stream['width'], stream['height']
    if any(int(side.get('rotation', 0)) % 180 for side in stream.get('side_data_list', [])):
        w, h = h, w
    if not 0 < duration <= 3600:
        return b''
    pictured = min(duration, float(stream.get('duration') or duration))
    if not 0 < pictured <= duration:
        return b''
    try:
        frames = scan(ffmpeg, folder, source, pictured, time.monotonic()+_remaining(deadline)*.65)
    except subprocess.TimeoutExpired:
        # Reserve time for a full-span fallback on expensive long GOPs.
        frames = []
        for i, fraction in enumerate((0, .5, .95)):
            at = pictured * fraction
            path = folder / f'fallback{i}.jpg'
            _run([ffmpeg, '-v', 'error', *_FILTER_THREADS, '-threads', '1', '-ss', str(at),
                  '-i', str(source), '-threads', '1', '-frames:v', '1', '-vf', _FIT, str(path)], deadline, folder)
            if _jpeg_ok(path):
                frames.append((at, b'', 0, path))
    if not frames:
        return b''
    picked = choose(frames, ceiling(duration))
    result = bytearray(struct.pack('!I', max(1, math.floor(duration+.5))))
    for pages in range(math.ceil(len(picked)/12), 0, -1):
        selection = choose(picked, pages*12)
        for page in range(pages):
            cells = selection[page*len(selection)//pages:(page+1)*len(selection)//pages]
            try:
                jpeg = sheet(ffmpeg, folder, cells, w, h, deadline)
            except (OSError, ValueError, subprocess.TimeoutExpired):
                return bytes(result)
            result.extend(struct.pack('!BBBI', pages, page+1, len(cells), len(jpeg)))
            result.extend(jpeg)
    return bytes(result)
