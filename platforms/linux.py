"""Linux platform services: pure standard-library network, media and process helpers.

No sandbox is installed here by this module alone; a supervisor (for example
the Docker runtime) may register ``fenced`` plus media/network providers
through the ``set_*`` hooks, mirroring ``windows/worker.py``.
"""
from pathlib import Path
import hashlib
import ipaddress
import json
import os
import re
import shutil
import struct
import subprocess
import tempfile
import time

from .base import (
    directory, directory_info, enforce_private, enforce_private_path, lock_exclusive, open_file,
    prepare_database, private_directory, private_file, private_mkdir, private_path, private_permissions,
    private_stat, replace, terminate_group, unlink,
)

INPUT_LIMIT = 48 * 1024 * 1024  # the video limit in luo/qq_clips.py
JPEG_LIMIT = 1024 * 1024

_fenced = None
_media_decoder = None
_network_provider = None

_PRIVATE = tuple(map(ipaddress.ip_network, ('10.0.0.0/8', '172.16.0.0/12', '192.168.0.0/16')))


def set_fenced(value):
    global _fenced
    _fenced = bool(value)


def set_media_decoder(fn):
    global _media_decoder
    _media_decoder = fn


def set_network_provider(fn):
    global _network_provider
    _network_provider = fn


def fenced():
    return bool(_fenced)


def data_home():
    root = Path(os.environ.get('XDG_DATA_HOME') or Path.home() / '.local/share')
    return root / 'dafeiyu/data-live'


def git_executable():
    return shutil.which('git') or ('/usr/bin/git' if os.access('/usr/bin/git', os.X_OK) else None)


def _parse_proc_stat(pid, stat_text, page_size=4096):
    """Parse ``(pid, ppid, pgid, rss_bytes)`` from one ``/proc/<pid>/stat`` line."""
    end = stat_text.rfind(')')
    if end == -1:
        return None
    fields = stat_text[end + 2:].split()
    if len(fields) <= 21:
        return None
    try:
        ppid = int(fields[1])
        pgid = int(fields[2])
        rss_pages = int(fields[21])
    except ValueError:
        return None
    return (int(pid), ppid, pgid, max(0, rss_pages) * page_size)


def _proc_table():
    """(pid, ppid, pgid, VmRSS bytes) for every readable process under /proc."""
    rows = []
    try:
        names = os.listdir('/proc')
    except OSError:
        return rows
    try:
        page_size = os.sysconf('SC_PAGE_SIZE')
    except (AttributeError, OSError, ValueError):
        page_size = 4096
    for name in names:
        if not name.isdigit():
            continue
        try:
            stat_text = Path('/proc', name, 'stat').read_text(errors='replace')
        except OSError:
            continue
        row = _parse_proc_stat(int(name), stat_text, page_size)
        if row is not None:
            rows.append(row)
    return rows


def process_group_rss(pid):
    """Resident bytes of a process and its descendants, plus its process group."""
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return 0
    rows = _proc_table()
    if not rows:
        return 0
    children = {}
    for child, ppid, _pgid, _rss in rows:
        children.setdefault(ppid, []).append(child)
    members = {pid}
    stack = [pid]
    while stack:
        for child in children.get(stack.pop(), ()):
            if child not in members:
                members.add(child)
                stack.append(child)
    group = next((pgid for row, _ppid, pgid, _rss in rows if row == pid), None)
    if group:
        members.update(row for row, _ppid, pgid, _rss in rows if pgid == group)
    return sum(rss for row, _ppid, _pgid, rss in rows if row in members)


def _prefix_from_mask(mask):
    return ipaddress.IPv4Network((0, mask)).prefixlen if isinstance(mask, str) and re.fullmatch(r'\d+\.\d+\.\d+\.\d+', mask) else None


def _hex_ip(value):
    packed = struct.pack('<I', int(value, 16))
    return str(ipaddress.IPv4Address(packed))


def _parse_route(text):
    """Default routes from /proc/net/route as (metric, iface, gateway) rows."""
    rows = []
    for line in text.splitlines()[1:]:
        fields = line.split()
        if len(fields) < 8:
            continue
        iface, destination, gateway, flags, _refcnt, _use, metric, mask = fields[:8]
        try:
            if int(destination, 16) != 0 or int(mask, 16) != 0 or not int(flags, 16) & 0x2:
                continue
            rows.append((int(metric), iface, _hex_ip(gateway)))
        except ValueError:
            continue
    return sorted(rows)


def _parse_arp(text):
    """IPv4 -> MAC from /proc/net/arp."""
    found = {}
    for line in text.splitlines()[1:]:
        fields = line.split()
        if len(fields) >= 4 and re.fullmatch(r'(?:[0-9a-fA-F]{1,2}:){5}[0-9a-fA-F]{1,2}', fields[3]):
            mac = ':'.join(part.zfill(2).lower() for part in fields[3].split(':'))
            if mac != '00:00:00:00:00:00':  # still being looked up
                found[fields[0]] = mac
    return found


def _parse_ip_json(text):
    """(iface, address, prefixlen) rows from ``ip -4 -j addr`` output."""
    rows = []
    try:
        doc = json.loads(text)
    except (TypeError, ValueError):
        return rows
    for entry in doc if isinstance(doc, list) else []:
        for addr in entry.get('addr_info', []) if isinstance(entry, dict) else []:
            if addr.get('family') == 'inet' and addr.get('local'):
                rows.append((str(entry.get('ifname', '')), str(addr['local']), int(addr.get('prefixlen', 24))))
    return rows


def _iface_addresses():
    """(iface, ip, prefixlen) via SIOCGIFADDR/SIOCGIFNETMASK, else ``ip -4 -j addr``."""
    rows = []
    try:
        import fcntl
        import socket
        probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            ifaces = []
            try:
                ifaces = [line.split(':', 1)[0].strip().split('@')[0]
                          for line in Path('/proc/net/dev').read_text().splitlines()[2:] if ':' in line]
            except OSError:
                pass
            for iface in ifaces:
                if not iface or len(iface) >= 16:
                    continue
                def query(request):
                    packed = struct.pack('256s', iface.encode())
                    return fcntl.ioctl(probe.fileno(), request, packed)
                try:
                    ip = socket.inet_ntoa(query(0x8915)[20:24])
                    mask = socket.inet_ntoa(query(0x891B)[20:24])
                    prefix = _prefix_from_mask(mask)
                    if prefix is not None:
                        rows.append((iface, ip, prefix))
                except OSError:
                    continue
        finally:
            probe.close()
    except (OSError, ImportError):
        rows = []
    if not rows:
        try:
            out = subprocess.run(['ip', '-4', '-j', 'addr'], capture_output=True, timeout=3,
                                 env={'PATH': '/usr/bin:/bin:/usr/sbin:/sbin'}).stdout
            rows = _parse_ip_json(out.decode('utf8', 'replace'))
        except Exception:
            rows = []
    return rows


def _identity(gateway, mac):
    mac = (mac or '').lower()
    if mac and re.fullmatch(r'(?:[0-9a-f]{1,2}:){5}[0-9a-f]{1,2}', mac):
        canonical = ':'.join(part.zfill(2) for part in mac.split(':'))
        return hashlib.sha256(f'{gateway} {canonical}'.encode()).hexdigest()[:32]
    return ''


def network(*, cancelled=lambda: False, rank=lambda ip, identity: (), run=None):
    """(address, prefix length, identity of the network), or None without a usable one."""
    if _network_provider is not None:
        try:
            observed = _network_provider()
        except TypeError:
            try:
                observed = _network_provider(cancelled=cancelled, rank=rank)
            except Exception:
                return None
        except Exception:
            return None
        return observed
    try:
        if cancelled():
            return None
        try:
            routes = _parse_route(Path('/proc/net/route').read_text())
        except OSError:
            routes = []
        try:
            arp = _parse_arp(Path('/proc/net/arp').read_text())
        except OSError:
            arp = {}
        if not arp:
            try:
                out = subprocess.run(['ip', 'neigh'], capture_output=True, timeout=3,
                                     env={'PATH': '/usr/bin:/bin:/usr/sbin:/sbin'}).stdout.decode('utf8', 'replace')
                for line in out.splitlines():
                    fields = line.split()
                    if 'lladdr' in fields:
                        idx = fields.index('lladdr')
                        if idx + 1 < len(fields):
                            mac = fields[idx + 1].lower()
                            if re.fullmatch(r'(?:[0-9a-f]{1,2}:){5}[0-9a-f]{1,2}', mac):
                                arp[fields[0]] = ':'.join(part.zfill(2) for part in mac.split(':'))
            except Exception:
                pass
        addresses = {}
        for iface, ip, prefix in _iface_addresses():
            try:
                addresses.setdefault(iface, []).append((ip, prefix))
            except Exception:
                continue
        found = []
        for order, (metric, iface, gateway) in enumerate(routes):
            for ip, prefix in addresses.get(iface, []):
                try:
                    address = ipaddress.IPv4Address(ip)
                except ValueError:
                    continue
                if address.is_loopback or address.is_link_local or address.is_unspecified:
                    continue
                if not any(address in block for block in _PRIVATE):
                    continue
                identity = _identity(gateway, arp.get(gateway, ''))
                found.append((rank(str(address), identity), metric, order, str(address), prefix, identity))
        return min(found)[3:] if found else None
    except Exception:
        return None


def image_command(kind, *args, folder, timeout):
    raise OSError('Native image conversion is not configured')


def _env(folder):
    return {'PATH': os.environ.get('PATH', '/usr/bin:/bin'), 'HOME': str(folder), 'TMPDIR': str(folder),
            # The decoders run below a cap on address space. Each thread's own heap would reserve 64 MB of it.
            'MALLOC_ARENA_MAX': '2', 'LC_ALL': 'C'}


def _remaining(deadline):
    left = deadline - time.monotonic()
    if left <= 0:
        raise TimeoutError('media decode deadline exceeded')
    return left


def _run(args, deadline, folder):
    if Path(args[0]).name in ('ffmpeg', 'ffprobe'):
        args = list(args)
        if '-i' not in args:
            args[1:1] = ['-max_pixels', '32000000', '-protocol_whitelist', 'file']
        for i in reversed([i for i, arg in enumerate(args) if arg == '-i']):
            args[i:i] = ['-max_pixels', '32000000', '-protocol_whitelist', 'file']
    return subprocess.run(args, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=_remaining(deadline),
                          env=_env(folder), cwd=str(folder), stdin=subprocess.DEVNULL)


def _sample_indices(total, limit=9):
    """Evenly spaced frame indices spanning 0..total-1."""
    if total <= 0:
        return []
    if total <= limit:
        return list(range(total))
    return sorted({round(i * (total - 1) / (limit - 1)) for i in range(limit)})


def _is_heic(data):
    return len(data) >= 12 and data[4:8] == b'ftyp' and data[8:12] in {
        b'heic', b'heix', b'heim', b'heis', b'mif1', b'hevc', b'hevx', b'msf1'}


def _is_animated_webp(data):
    return (len(data) >= 21 and data[:4] == b'RIFF' and data[8:12] == b'WEBP'
            and ((data[12:16] == b'VP8X' and bool(data[20] & 2)) or b'ANIM' in data[:4096]))


def _jpeg_ok(path):
    try:
        if path.stat().st_size > JPEG_LIMIT or path.stat().st_size < 24:
            return False
        with path.open('rb') as stream:
            return stream.read(3) == b'\xff\xd8\xff'
    except OSError:
        return False


# JPEG has no transparency, and black writing on a sticker needs a light ground.
_WHITE = 'format=rgba,split[a][b];[a]drawbox=c=white:t=fill:replace=1[w];[w][b]overlay=format=auto'
_FIT = "scale='min(1280,iw)':'min(1280,ih)':force_original_aspect_ratio=decrease"
_FILTER_THREADS = ('-filter_threads', '1', '-filter_complex_threads', '1')


def _still(ffmpeg, folder, source_suffix, data, deadline, fit=_FIT):
    source = folder / ('input' + source_suffix)
    source.write_bytes(data)
    current = source
    if _is_heic(data):
        heif = shutil.which('heif-convert')
        if heif:
            converted = folder / 'converted.jpg'
            try:
                _run([heif, str(source), str(converted)], deadline, folder)
            except Exception:
                pass
            if converted.is_file() and converted.stat().st_size:
                current = converted
            else:
                multi = sorted(folder.glob('converted-*.jpg'))
                if multi and multi[0].stat().st_size:
                    current = multi[0]
    out = folder / 'still.jpg'
    with current.open('rb') as stream:
        photo = stream.read(3) == b'\xff\xd8\xff'
    # A photo has no transparency either, and the ground at its full size takes several times the memory.
    _run([ffmpeg, '-v', 'error', *_FILTER_THREADS, '-threads', '1', '-i', str(current), '-frames:v', '1',
          '-threads', '1', '-vf', fit if photo else f'{_WHITE},{fit}', '-q:v', '4', '-y', str(out)], deadline, folder)
    if not _jpeg_ok(out):
        return b''
    return out.read_bytes()


def _video(ffmpeg, folder, data, deadline):
    source = folder / 'input.mp4'
    source.write_bytes(data)
    probe = shutil.which('ffprobe')
    if not probe:
        return b''
    try:
        shown = _run([probe, '-v', 'error', '-threads', '1', '-select_streams', 'v:0', '-show_entries',
                      'format=duration:stream=duration', '-of', 'json', str(source)], deadline, folder)
        doc = json.loads(shown.stdout)
        duration = float(doc['format']['duration'])
        # The sound may go on after the last picture.
        pictured = min(duration, float(doc['streams'][0].get('duration') or duration))
    except Exception:
        return b''
    if not 1 <= duration <= 3600:
        return b''
    fractions = (0.1, 0.5, 0.9)
    outputs = [folder / f'frame{idx}.jpg' for idx in range(len(fractions))]
    cmd = [ffmpeg, '-v', 'error', *_FILTER_THREADS]
    for fraction in fractions:
        cmd += ['-threads', '1', '-ss', f'{pictured * fraction:.3f}', '-i', str(source)]
    for idx, out in enumerate(outputs):
        cmd += ['-threads', '1', '-map', f'{idx}:v:0', '-frames:v', '1', '-vf', _FIT, '-q:v', '4', '-y', str(out)]
    pictures = []
    try:
        _run(cmd, deadline, folder)
    except Exception:
        pass
    if all(_jpeg_ok(out) for out in outputs):
        pictures = [out.read_bytes() for out in outputs]
    else:
        for idx, fraction in enumerate(fractions):
            out = outputs[idx]
            if _jpeg_ok(out):
                pictures.append(out.read_bytes())
                continue
            # Few pictures a second can leave nothing after this point, so look further back.
            for at in (pictured * fraction / 2, 0):
                _run([ffmpeg, '-v', 'error', *_FILTER_THREADS, '-threads', '1', '-ss', f'{at:.3f}', '-i', str(source),
                      '-threads', '1', '-frames:v', '1', '-vf', _FIT, '-q:v', '4', '-y', str(out)], deadline, folder)
                if _jpeg_ok(out):
                    break
            else:
                return b''
            pictures.append(out.read_bytes())
    result = int(round(duration)).to_bytes(4, 'big')
    for picture in pictures:
        result += len(picture).to_bytes(4, 'big') + picture
    return result


def _tile_frames(ffmpeg, frames, folder, deadline):
    """Scale, pad and tile sampled image files into a single JPEG in one ffmpeg call."""
    cells = len(frames)
    if cells < 2:
        return b''
    cols = 3 if cells >= 3 else cells
    rows = -(-cells // cols)
    out = folder / 'grid.jpg'
    cmd = [ffmpeg, '-v', 'error', *_FILTER_THREADS]
    filters = []
    labels = []
    for idx, frame in enumerate(frames):
        cmd += ['-threads', '1', '-i', str(frame)]
        # Unique pad names per input because _WHITE uses split/drawbox/overlay.
        filters.append(
            f'[{idx}:v]format=rgba,split[a{idx}][b{idx}];'
            f'[a{idx}]drawbox=c=white:t=fill:replace=1[w{idx}];'
            f'[w{idx}][b{idx}]overlay=format=auto,'
            f'scale=426:426:force_original_aspect_ratio=decrease,'
            f'pad=426:426:(ow-iw)/2:(oh-ih)/2,setsar=1,format=rgba[v{idx}]'
        )
        labels.append(f'[v{idx}]')
    filters.append(
        f'{"".join(labels)}concat=n={cells}:v=1:a=0,'
        f'tile={cols}x{rows}:margin=8:padding=8[out]'
    )
    cmd += ['-filter_complex', ';'.join(filters), '-threads', '1', '-map', '[out]',
            '-frames:v', '1', '-q:v', '4', '-y', str(out)]
    try:
        _run(cmd, deadline, folder)
    except Exception:
        return b''
    return out.read_bytes() if _jpeg_ok(out) else b''


def _grid(ffmpeg, folder, data, deadline):
    source = folder / 'input.bin'
    source.write_bytes(data)
    if _is_animated_webp(data):
        dump = shutil.which('anim_dump')
        if not dump:
            return b''
        work = folder / 'dump'
        work.mkdir()
        try:
            _run([dump, '-folder', str(work), str(source)], deadline, work)
        except Exception:
            return b''
        found = sorted(p for p in work.rglob('*') if p.is_file() and p.suffix.lower() in {'.png', '.jpg', '.jpeg', '.webp'})
        if len(found) < 2:
            return b''
        frames = [found[i] for i in _sample_indices(len(found), 9)]
        jpeg = _tile_frames(ffmpeg, frames, folder, deadline)
        return len(frames).to_bytes(4, 'big') + len(jpeg).to_bytes(4, 'big') + jpeg if jpeg else b''

    probe = shutil.which('ffprobe')
    total = 0
    if probe:
        try:
            shown = _run([probe, '-v', 'error', '-threads', '1', '-count_frames', '-select_streams', 'v:0',
                          '-show_entries', 'stream=nb_read_frames', '-of', 'json', str(source)],
                         deadline, folder)
            total = int(json.loads(shown.stdout)['streams'][0]['nb_read_frames'])
        except Exception:
            total = 0
    if total >= 2:
        indices = _sample_indices(total, 9)
        cells = len(indices)
        cols = 3 if cells >= 3 else cells
        rows = -(-cells // cols)
        expr = '+'.join(f'eq(n\\,{idx})' for idx in indices)
        out = folder / 'grid.jpg'
        meta = folder / 'frames.txt'
        try:
            _run([ffmpeg, '-v', 'error', *_FILTER_THREADS, '-threads', '1', '-i', str(source), '-threads', '1', '-vf',
                  f"select='{expr}',{_WHITE},scale=426:426:force_original_aspect_ratio=decrease,"
                  f"pad=426:426:(ow-iw)/2:(oh-ih)/2,setsar=1,format=rgba,"
                  f"metadata=mode=add:key=dfy:value=1,metadata=mode=print:file=frames.txt,"
                  f"tile={cols}x{rows}:margin=8:padding=8",
                  '-fps_mode', 'vfr', '-frames:v', '1', '-q:v', '4', '-y', str(out)],
                 deadline, folder)
        except Exception:
            return b''
        if not _jpeg_ok(out) or not meta.is_file():
            return b''
        actual = sum(1 for line in meta.read_text(errors='ignore').splitlines()
                     if line.startswith('frame:'))
        if actual < 2:
            return b''
        jpeg = out.read_bytes()
        return min(actual, cells).to_bytes(4, 'big') + len(jpeg).to_bytes(4, 'big') + jpeg

    # Unknown length: sample by time with a hard cap on extracted frames, then tile in one call.
    frames_dir = folder / 'frames'
    frames_dir.mkdir()
    try:
        _run([ffmpeg, '-v', 'error', *_FILTER_THREADS, '-threads', '1', '-i', str(source), '-threads', '1', '-vf',
              f'fps=2,{_WHITE},scale=426:426:force_original_aspect_ratio=decrease',
              '-frames:v', '45', '-y', str(frames_dir / 'f%03d.jpg')], deadline, folder)
    except Exception:
        return b''
    found = sorted(frames_dir.glob('*.jpg'))
    if len(found) < 2:
        return b''
    frames = [found[i] for i in _sample_indices(len(found), 9)]
    jpeg = _tile_frames(ffmpeg, frames, folder, deadline)
    return len(frames).to_bytes(4, 'big') + len(jpeg).to_bytes(4, 'big') + jpeg if jpeg else b''


def _inspect(folder, source, deadline, *, frames=False):
    probe = shutil.which('ffprobe')
    if not probe:
        raise ValueError
    entries = 'format=duration:stream=width,height,duration:stream_side_data=rotation'
    args = [probe, '-v', 'error', '-threads', '1', '-select_streams', 'v:0']
    if frames:
        args += ['-read_intervals', '%+#3001']
        entries += ':frame=duration_time,pkt_duration_time'
    result = _run(args + ['-show_entries', entries, '-of', 'json', str(source)], deadline, folder)
    doc = json.loads(result.stdout)
    stream = doc['streams'][0]
    w, h = stream['width'], stream['height']
    if not (0 < min(w, h) and max(w, h) <= 30000 and w*h <= 32_000_000):
        raise ValueError
    return stream, doc


def _look(ffmpeg, folder, source, deadline):
    import base64
    stream, doc = _inspect(folder, source, deadline, frames=True)
    frames = doc['frames']
    if not 1 <= len(frames) <= 3000:
        return b''
    times, total = [], 0
    for frame in frames:
        wait = float(frame.get('duration_time', frame.get('pkt_duration_time', 0)))
        total += .1 if wait < .011 else wait
        times.append(total)
    indices = [0] if len(frames) == 1 else [
        0, next(i for i, end in enumerate(times) if end > total/2), len(frames)-1]
    unique = sorted(set(indices))
    expr = '+'.join(f'eq(n\\,{idx})' for idx in unique)
    pixels = _run([ffmpeg, '-v', 'error', *_FILTER_THREADS, '-threads', '1', '-i', str(source),
                   '-threads', '1', '-vf', f"select='{expr}',{_WHITE},scale=17:16:flags=area,format=gray",
                   '-fps_mode', 'passthrough', '-frames:v', str(len(unique)), '-f', 'rawvideo', 'pipe:1'],
                  deadline, folder).stdout
    if len(pixels) != len(unique)*272:
        return b''
    samples = {idx: base64.b64encode(pixels[n*272:(n+1)*272]).decode() for n, idx in enumerate(unique)}
    return json.dumps([stream['width'], stream['height'], [samples[i] for i in indices]]).encode()


def _extended(operation, ffmpeg, folder, data, suffix, deadline):
    source = folder / ('input.mp4' if operation == 'film' else 'input' + suffix)
    source.write_bytes(data)
    if operation == 'look':
        return _look(ffmpeg, folder, source, deadline)
    stream, doc = _inspect(folder, source, deadline)
    if operation == 'film':
        from docker.film import film
        return film(ffmpeg, folder, source, stream, float(doc['format']['duration']), deadline)
    w, h = stream['width'], stream['height']
    if min(w, h) <= 768 or max(w, h)*768 > min(w, h)*8192:
        return b''
    fit = "scale='if(lt(iw,ih),768,-1)':'if(lt(iw,ih),-1,768)'"
    jpeg = _still(ffmpeg, folder, suffix, data, deadline, fit)
    return len(jpeg).to_bytes(4, 'big') + jpeg if jpeg else b''


def _local_decode(operation, data, seconds):
    ffmpeg = shutil.which('ffmpeg')
    if not ffmpeg:
        return b''
    deadline = time.monotonic() + max(1, min(int(seconds), 20))
    suffix = '.bin'
    if data[:3] == b'\xff\xd8\xff':
        suffix = '.jpg'
    elif data[:8] == b'\x89PNG\r\n\x1a\n':
        suffix = '.png'
    elif data[:6] in (b'GIF87a', b'GIF89a'):
        suffix = '.gif'
    elif data[:4] == b'RIFF' and data[8:12] == b'WEBP':
        suffix = '.webp'
    elif data.startswith(b'\x00\x00\x00\x0cjP  \r\n\x87\n'):
        suffix = '.jp2'
    elif _is_heic(data):
        suffix = '.heic'
    try:
        with tempfile.TemporaryDirectory(prefix='dfy-media-') as name:
            folder = Path(name)
            if operation in ('film', 'short', 'look'):
                return _extended(operation, ffmpeg, folder, data, suffix, deadline)
            if operation == 'still':
                jpeg = _still(ffmpeg, folder, suffix, data, deadline)
                return len(jpeg).to_bytes(4, 'big') + jpeg if jpeg else b''
            if operation == 'video':
                return _video(ffmpeg, folder, data, deadline)
            if operation == 'grid':
                return _grid(ffmpeg, folder, data, deadline)
    except Exception:
        return b''
    return b''


def decode_media(operation, data, seconds):
    if operation not in ('still', 'video', 'grid', 'film', 'short', 'look') or not isinstance(data, (bytes, bytearray)):
        return b''
    data = bytes(data)
    if not 24 <= len(data) <= INPUT_LIMIT or not seconds or seconds < 1:
        return b''
    if _media_decoder is not None:
        try:
            result = _media_decoder(operation, data, seconds)
        except Exception:
            return b''
        return result if isinstance(result, (bytes, bytearray)) else b''
    return _local_decode(operation, data, min(seconds, 20))


IMAGE_TOOLS = bool(shutil.which('ffmpeg'))


class Setup:
    """The browser can only use the manager's already-bound OneBot bridge."""

    def __init__(self, port):
        self.port = port

    def save_connection(self, fd, draft, data, guard):
        from .base import atomic_write
        from . import native
        from luo import bridge
        if draft != 'setup.json' or bridge.parse_url(json.loads(data)['url'])[0] != self.port:
            raise ValueError
        atomic_write(native, draft, data, parent=fd, before_replace=guard)

    def connect(self, port, timeout):
        import socket
        from luo import outside
        if port != self.port or outside.call('setup', probe=port) != {'ok': True}:
            raise OSError
        return socket.create_connection(('127.0.0.1', self.port), timeout=timeout)

    def allow_port(self):
        # A failed bridge is never replaced by a browser-selected listener.
        raise OSError

    def publish(self, home, fd, files, guard):
        from luo import liveconfig, outside
        stamp = liveconfig._stamp(fd, 'setup.json')
        guard()
        if outside.call('setup', stamp=list(stamp), binding=json.loads(files['live.json'])) != {'ok': True}:
            raise OSError

    def restart(self):
        from luo import outside
        outside.call('restart')


class Updates:
    """Compose builds the checked-out sources. No binary asset is installed here."""
    channels = False
    command = 'git pull --ff-only && docker compose up -d --build'
    reason = '容器内不能安装更新。请在宿主机备份数据后运行 ' + command

    @staticmethod
    def parse(data, current):
        from . import official_release as feed
        if not isinstance(data, dict) or data.get('draft') or data.get('prerelease'):
            raise ValueError
        tag = data['tag_name']
        if not isinstance(tag, str) or not tag.startswith('v') or data['html_url'] != feed.RELEASES + 'tag/' + tag:
            raise ValueError
        version = tag[1:]
        return dict(current=current, version=version, beta=False, newer=feed.version_key(version) > feed.version_key(current),
                    url=data['html_url'], title=str(data.get('name') or tag)[:512],
                    notes=Updates.reason + '\n\n' + str(data.get('body') or '')[:20000],
                    published_at=str(data.get('published_at') or '')[:64])

    def check(self, beta=False):
        from . import official_release as feed
        from luo import __version__
        result = dict(installable=False, command=self.command, reason=self.reason, newer=False)
        try:
            body = bytearray()
            for chunk in feed.chunks(feed.API, (), lambda: False, 60):
                body.extend(chunk)
                if len(body) > 2 << 20:
                    raise ValueError
            result.update(self.parse(json.loads(body), __version__))
        except (ValueError, OSError, TypeError, KeyError, RecursionError):
            result['error'] = feed.NETWORK
        return result

    def install(self, version, beta=False):
        raise ValueError(self.reason)

    def state(self):
        return dict(phase='idle', version='', received=0, total=0, installable=False,
                    reason=self.reason, command=self.command)
