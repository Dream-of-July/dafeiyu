"""Downsample large verified QQ images on the Mac, and lay an animation out as one picture. Do not edit the original."""
import functools
import hashlib
import json
import logging
import threading
import tempfile
import time
from pathlib import Path
import subprocess
import base64
import re
import os
from platforms import capabilities, native
from . import qq

MAX_FILE=32*1024*1024  # A photo straight from a phone, before it is made smaller.
_PIXELS=120_000_000
_BRANDS={b'heic':'heic',b'heix':'heic',b'heim':'heic',b'heis':'heic',b'mif1':'heic',b'hevc':'heics',b'hevx':'heics',b'msf1':'heics',
         b'avif':'avif',b'avis':'avifs'}

def kind(blob):
    """What a file is by its first bytes, whatever its name or its sender says. '' if it is no picture we know."""
    for head,name in ((b'\xff\xd8\xff','jpeg'),(b'\x89PNG\r\n\x1a\n','png'),(b'GIF87a','gif'),(b'GIF89a','gif'),
                      (b'II*\0','tiff'),(b'MM\0*','tiff'),(b'\xff\x0a','jxl'),(b'\0\0\0\x0cJXL \r\n\x87\n','jxl'),
                      (b'\0\0\0\x0cjP  \r\n\x87\n','jp2')):
        if blob.startswith(head):return name
    if blob.startswith(b'RIFF') and blob[8:12]==b'WEBP':return 'webp'
    if blob.startswith(b'BM') and blob[6:10]==bytes(4):return 'bmp'
    return _BRANDS.get(blob[8:12],'') if blob[4:8]==b'ftyp' else ''

_ORIGINALS={}  # what a grid was made from, newest last, so that she can keep the animation itself
_ORIGINALS_LOCK=threading.Lock()

def _remember(made,blob):
    try:qq._image_uri({'file_id':'original'},'',lambda *_:blob,limit=qq.MAX_STICKER)
    except (ValueError,IndexError):return
    with _ORIGINALS_LOCK:
        key=hashlib.sha256(made).digest()
        _ORIGINALS.pop(key,None)
        _ORIGINALS[key]=blob
        while sum(map(len,_ORIGINALS.values()))>24_000_000:
            _ORIGINALS.pop(next(iter(_ORIGINALS)))

def original(data):
    """The animation a grid was made from while it is still at hand, else the same bytes."""
    if not moments(data):return data
    with _ORIGINALS_LOCK:
        return _ORIGINALS.get(hashlib.sha256(data).digest(),data)

def readable(blob,seconds=20):
    """The picture as the models take it. Anything unusual is redrawn by the system; b'' if that fails too.

    Phones and chat apps leave bytes after the end of a file, cut the end off, or send HEIC and AVIF."""
    try:
        qq._image_uri({'file_id':'verified'},'',lambda *_:blob)
        return received(blob)
    except (ValueError,IndexError):pass
    made=grid(blob,seconds)
    if made:_remember(made,blob)
    result=made or preview(blob)
    if not result:
        # Enough to tell the format, nothing of what it shows.
        logging.getLogger(__name__).warning('图片读不了：%d 字节，开头 %s，结尾 %s',len(blob),blob[:16].hex(),blob[-4:].hex())
    return result

def unpack(value):
    """readable() for the base64 text a gateway hands over, whatever type it claims."""
    if len(value)>MAX_FILE*4//3+64:return b''
    encoded=value[9:] if value.startswith('base64://') else value.partition(';base64,')[2]
    try:return readable(base64.b64decode(encoded,validate=True))
    except ValueError:return b''

# sips can convert AVIF inside Seatbelt but may abort when asked for its dimensions.
_SIZE = r"""
ObjC.import('Foundation'); ObjC.import('ImageIO');
function run([from]) {
  const src = $.CGImageSourceCreateWithURL($.NSURL.fileURLWithPath(from), $());
  const p = ObjC.deepUnwrap(ObjC.castRefToObject($.CGImageSourceCopyPropertiesAtIndex(src, 0, $())));
  return JSON.stringify([p.PixelWidth,p.PixelHeight]);
}
"""

def _windows_jpegs(result):
    pictures = []
    while result and len(pictures) < 3:
        size = int.from_bytes(result[:4], 'big')
        if not 24 <= size <= 1024**2 or len(result) < size + 4:
            return []
        picture, result = result[4:size + 4], result[size + 4:]
        if not picture.startswith(b'\xff\xd8\xff'):
            return []
        try:
            qq._image_uri({'file_id':'preview'},'',lambda *_:picture)
        except ValueError:
            return []
        pictures.append(picture)
    return [] if result else pictures


def preview(blob,short=0):
    """A JPEG of at most 1280 px. With `short`, one whose short side is that long, or b'' if it is not longer now."""
    if not native.IMAGE_TOOLS or not isinstance(blob,bytes) or not 24<=len(blob)<=MAX_FILE or not kind(blob):
        return b''
    decode = capabilities.decoder()
    if short and not capabilities.media().short_side:
        return b''  # A long-side limit makes a tall screenshot unreadable.
    if decode is not None:
        if short and short != 768:
            return b''
        pictures = _windows_jpegs(decode('short' if short else 'still', blob, 10))
        return pictures[0] if len(pictures) == 1 else b''
    try:
        with tempfile.TemporaryDirectory(prefix='dfy-preview-') as folder:
            src=Path(folder)/'image'
            out=Path(folder)/'preview.jpg'
            src.write_bytes(blob)
            def run(*args):
                return native.image_command('still', *args, folder=folder, timeout=10).stdout
            if kind(blob) in ('avif','avifs'):
                dimensions=native.image_command('frames','-l','JavaScript','-e',_SIZE,str(src),folder=folder,timeout=10).stdout
                w,h=json.loads(dimensions)
                if type(w) is not int or type(h) is not int:return b''
            else:
                dimensions=run('-g','pixelWidth','-g','pixelHeight',str(src))
                w,h=[int(n) for n in re.findall(rb'pixel(?:Width|Height):\s+([0-9]+)',dimensions)]
            if w*h>_PIXELS or max(w,h)>30000 or min(w,h)<=0:return b''
            size=('-Z','1280') if max(w,h)>1280 else ()
            if short:
                if min(w,h)<=short:return b''
                size=('--resampleWidth' if w<h else '--resampleHeight',str(short))
            run('-s','format','jpeg','-s','formatOptions','78',*size,str(src),'--out',str(out))
            result=out.read_bytes()
            qq._image_uri({'file_id':'preview'},'',lambda *_:result)
            return result
    except (OSError,ValueError,subprocess.SubprocessError):return b''

# Models read one still per picture, so an animation becomes a grid of moments, read like text.
# ImageIO is part of macOS and hands over every frame whole, also where a GIF only stores the change.
_GRID=r"""
ObjC.import('Foundation'); ObjC.import('ImageIO'); ObjC.import('CoreGraphics');
function run([from, to, limit]) {
  const began = Date.now(), src = $.CGImageSourceCreateWithURL($.NSURL.fileURLWithPath(from), $()), n = Math.min(3000, Number($.CGImageSourceGetCount(src)));
  if (n < 2) return '{}';
  const ends = [];
  let all = 0, w = 0, h = 0;
  for (let i = 0; i < n; i++) {
    const p = ObjC.deepUnwrap(ObjC.castRefToObject($.CGImageSourceCopyPropertiesAtIndex(src, i, $()))) || {};
    const d = p['{GIF}'] || p['{WebP}'] || p['{PNG}'] || {}, wait = Number(d.UnclampedDelayTime ?? d.DelayTime ?? 0);
    ends.push(all += wait < .011 ? .1 : wait); // As browsers and QQ play it.
    if (!i) { w = Number(p.PixelWidth); h = Number(p.PixelHeight); }
  }
  if (!(w > 0 && h > 0 && w * h <= 32e6)) return '{}';
  const cells = [9, 6, 4, 3, 2].find(k => k <= n), cols = cells === 4 ? 2 : Math.min(cells, 3), rows = cells / cols;
  // Even in time, so a caption that is held long is not missed; then the widest gaps between those.
  const picked = new Set([0, n - 1]);
  for (let k = 1; k < cells - 1; k++) picked.add(ends.findIndex(end => end > all * k / (cells - 1)));
  picked.delete(-1);
  while (picked.size < cells) {
    const at = [...picked].sort((a, b) => a - b);
    let best = 0;
    for (let i = 1; i < at.length - 1; i++) if (at[i + 1] - at[i] > at[best + 1] - at[best]) best = i;
    picked.add(Math.floor((at[best] + at[best + 1]) / 2));
  }
  const gap = 8, scale = Math.min(1, (1280 - gap * (cols - 1)) / cols / w, (1280 - gap * (rows - 1)) / rows / h);
  const cw = Math.max(1, Math.round(w * scale)), ch = Math.max(1, Math.round(h * scale)), W = cw * cols + gap * (cols - 1), H = ch * rows + gap * (rows - 1);
  const ctx = $.CGBitmapContextCreate($(), W, H, 8, 0, $.CGColorSpaceCreateDeviceRGB(), $.kCGImageAlphaNoneSkipLast);
  $.CGContextSetRGBFillColor(ctx, .5, .5, .5, 1); $.CGContextFillRect(ctx, $.CGRectMake(0, 0, W, H));
  $.CGContextSetInterpolationQuality(ctx, $.kCGInterpolationHigh);
  // Every frame up to the one drawn has to be decoded, so a long recording of a whole screen takes seconds.
  // Out of time, the moments drawn so far are still worth more than the first one.
  let shown = 0;
  for (const frame of [...picked].sort((a, b) => a - b)) {
    if (shown > 1 && Date.now() - began > limit * 1000) break;
    const i = shown++;
    const box = $.CGRectMake(i % cols * (cw + gap), H - ch - Math.floor(i / cols) * (ch + gap), cw, ch);
    $.CGContextSetRGBFillColor(ctx, 1, 1, 1, 1); $.CGContextFillRect(ctx, box);
    $.CGContextDrawImage(ctx, box, $.CGImageSourceCreateImageAtIndex(src, frame, $()));
  }
  const sheet = $.CGImageCreateWithImageInRect($.CGBitmapContextCreateImage(ctx), $.CGRectMake(0, 0, W, Math.ceil(shown / cols) * (ch + gap) - gap));
  const out = $.CGImageDestinationCreateWithURL($.NSURL.fileURLWithPath(to), $('public.jpeg'), 1, $());
  $.CGImageDestinationAddImage(out, sheet, $({kCGImageDestinationLossyCompressionQuality: .8}));
  return $.CGImageDestinationFinalize(out) ? JSON.stringify({cells: shown}) : '{}';
}
"""
_MARK=b'aluo-moments:'
_SECONDS,_SPARE=8,1.5  # The most an animation may take, and what of it is kept for starting and writing.

def moving(data):
    """Whether the file can hold more than one frame."""
    return (data.startswith(b'GIF8') or data.startswith(b'RIFF') and data[12:16]==b'VP8X' and bool(data[20]&2)
            or data.startswith(b'\x89PNG') and b'acTL' in data[:max(data.find(b'IDAT'),0)]
            or kind(data) in ('heics','avifs'))

def grid(data,seconds=_SECONDS):
    """An animation as one JPEG of up to nine moments in order, or nothing. The file itself says that it is one."""
    seconds=min(seconds,_SECONDS)
    if not capabilities.media().animation or seconds<2 or not isinstance(data,bytes) or not 24<=len(data)<=MAX_FILE or not moving(data):return b''
    decode = capabilities.decoder()
    if decode is not None:
        # [4B cells][4B len][jpeg]; anything else falls back to one frame.
        try:
            result = decode('grid', data, int(seconds))
        except Exception:
            return b''
        if not result or len(result) < 8:
            return b''
        cells = int.from_bytes(result[:4], 'big')
        size = int.from_bytes(result[4:8], 'big')
        jpeg = result[8:]
        if not 2 <= cells <= 9 or size != len(jpeg) or not jpeg.startswith(b'\xff\xd8\xff'):
            return b''
        try:
            return _marked(jpeg, _MARK + str(cells).encode())
        except (ValueError, AttributeError):
            return b''
    try:
        with tempfile.TemporaryDirectory(prefix='dfy-preview-') as folder:
            src,out=Path(folder)/'image',Path(folder)/'grid.jpg'
            src.write_bytes(data)
            done=native.image_command('frames','-l','JavaScript','-e',_GRID,str(src),str(out),str(seconds-_SPARE),
                                      folder=folder,timeout=seconds)
            cells=json.loads(done.stdout).get('cells')
            if not cells:return b''
            note=_MARK+str(int(cells)).encode()
            return _marked(out.read_bytes(),note)
    except (OSError,ValueError,AttributeError,subprocess.SubprocessError) as e:
        logging.getLogger(__name__).warning('动图没拼成，只能看第一帧：%s',type(e).__name__)
        return None  # May work with more time. b'' is final, as for a file with one frame.

_FILM = r"""
ObjC.import('Foundation'); ObjC.import('AVFoundation'); ObjC.import('CoreMedia');
ObjC.import('ImageIO'); ObjC.import('CoreGraphics');

function ceiling(seconds) {
  return seconds <= 5 ? 6 : seconds <= 15 ? 9 : seconds <= 60 ? 18 : seconds <= 180 ? 27 : 36;
}

// A tiny RGB thumbnail. NSData copies the pixels before the next draw reuses the buffer.
function signature(ctx, image) {
  $.CGContextDrawImage(ctx, $.CGRectMake(0,0,8,8), image);
  const data = $.NSData.dataWithBytesLength($.CGBitmapContextGetData(ctx), 256);
  const encoded = ObjC.unwrap(data.base64EncodedStringWithOptions(0));
  const alphabet = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/';
  let bits = 0, n = 0, pixels = [];
  for (const c of encoded) {
    if (c === '=') break;
    bits = bits << 6 | alphabet.indexOf(c);
    if ((n += 6) >= 8) pixels.push((bits >> (n -= 8)) & 255);
  }
  return pixels;
}

function difference(a,b) {
  let total = 0, peak = 0;
  for (let i=0; i<a.length; i+=4) {
    let light = 0;
    for (let c=0; c<3; c++) {
      const delta = a[i+c]-b[i+c];
      total += Math.abs(delta);
      light += delta;
    }
    peak = Math.max(peak,Math.abs(light)/3);
  }
  // Local changes (a caption or a moving object) can disappear in the overall mean.
  // Judge them by brightness, because low-light grain flickers in single channels.
  return Math.max(total / 192, peak * .625);
}

// Visit both ends first, then bisect every remaining interval in breadth-first order.
function scanOrder(n) {
  const order = [0,n-1], ranges = [[0,n-1]];
  for (const [lo,hi] of ranges) {
    if (hi-lo < 2) continue;
    const mid = Math.floor((lo+hi)/2);
    order.push(mid);
    ranges.push([lo,mid],[mid,hi]);
  }
  return order;
}

// Keep the ends. Prefer big changes, but raise the priority of uncovered time as gaps grow.
function choose(frames, limit) {
  if (frames.length <= limit) return frames;
  const picked = [frames[0],frames[frames.length-1]];
  while (picked.length < limit) {
    let best = 0, next;
    for (const f of frames) {
      const gap = Math.min(...picked.map(p => Math.abs(p.time-f.time)));
      if (!gap) continue;
      const neighbours = picked.filter(p => Math.abs(p.time-f.time) === gap);
      const duplicate = neighbours.some(p => difference(f.pixels,p.pixels) < 5);
      const score = gap * (1 + Math.min(4, f.change / 18)) * (duplicate ? .25 : 1);
      if (score > best) { best = score; next = f; }
    }
    if (!next) break;
    picked.push(next);
  }
  return picked.sort((a,b) => a.time-b.time);
}

const gap = 6;
function layout(n,w,h) {
  let best;
  for (let cols=1; cols<=n; cols++) {
    const rows = Math.ceil(n/cols);
    const scale = Math.min((1280-gap*(cols-1))/cols/w, (1280-gap*(rows-1))/rows/h);
    const score = scale * (1 - .02*(rows*cols-n));
    if (!best || score > best.score) best = {cols,rows,score,scale};
  }
  const {cols,rows,scale} = best;
  const cw = Math.max(1,Math.floor(w*Math.min(1,scale))), ch = Math.max(1,Math.floor(h*Math.min(1,scale)));
  return {cols,cw,ch,W:cols*(cw+gap)-gap,H:rows*(ch+gap)-gap};
}

// A small fixed bitmap font also works without access to the system font server.
function stamp(ctx,x,y,cw,ch,time) {
  const glyphs = ['75557','26227','71747','71717','55711','74717','74757','71111','75757','75717','02020'];
  const t = Math.floor(time), label = Math.floor(t/60)+':'+String(t%60).padStart(2,'0');
  const unit = Math.min(5,Math.floor(Math.max(cw,ch)/86),Math.floor(cw/(4*label.length+3)),Math.floor(ch/9));
  const u = Math.max(1,unit);
  $.CGContextSetRGBFillColor(ctx,0,0,0,.78);
  $.CGContextFillRect(ctx,$.CGRectMake(x,y,(4*label.length+3)*u,9*u));
  $.CGContextSetRGBFillColor(ctx,1,1,1,1);
  for (let i=0; i<label.length; i++) {
    const glyph = glyphs[label[i] === ':' ? 10 : Number(label[i])];
    for (let r=0; r<5; r++) for (let c=0; c<3; c++) {
      if (glyph[r] & (4 >> c)) $.CGContextFillRect(ctx,$.CGRectMake(x+(2+i*4+c)*u,y+(6-r)*u,u,u));
    }
  }
}

function run([from,folder,alternates,scanSeconds]) {
  const scanFrom = Date.now(), budget = Number(scanSeconds)*1000, scanUntil = scanFrom+budget;
  $.NSBundle.bundleWithPath('/System/Library/Frameworks/AVFoundation.framework').load;
  const asset = $.NSClassFromString('AVURLAsset').assetWithURL($.NSURL.fileURLWithPath(from));
  const seconds = Number($.CMTimeGetSeconds(asset.duration));
  if (!(seconds > 0 && Number.isFinite(seconds))) return;
  const g = $.NSClassFromString('AVAssetImageGenerator').assetImageGeneratorWithAsset(asset);
  g.appliesPreferredTrackTransform = true;
  const rgb = $.CGColorSpaceCreateDeviceRGB();
  const bitmap = (w,h) => $.CGBitmapContextCreate($(),w,h,8,w*4,rgb,$.kCGImageAlphaNoneSkipLast);
  const cm = t => $.CMTimeMakeWithSeconds(t,60000);
  let limit = ceiling(seconds);
  const scans = Math.min(144, Math.max(limit*3,Math.ceil(seconds*3)));
  const tiny = bitmap(8,8), samples = [];
  g.maximumSize = $.CGSizeMake(32,32);
  g.requestedTimeToleranceBefore = g.requestedTimeToleranceAfter = cm(.35*seconds/scans);
  for (const i of scanOrder(scans)) {
    if (Date.now() >= scanUntil) break;
    const time = i === 0 ? 0 : seconds*(i+.5)/scans;
    const actual = Ref(), image = g.copyCGImageAtTimeActualTimeError(cm(time),actual,$());
    if (!(Number($.CGImageGetWidth(image)) > 0)) continue;
    const at = Number($.CMTimeGetSeconds(actual[0]));
    if (!(at >= 0 && at < seconds)) continue;
    samples.push({time:at,pixels:signature(tiny,image)});
  }
  // Drawing seeks exactly and costs at least as much per frame as the scan did.
  const now = Date.now(), cost = (now-scanFrom)/Math.max(1,samples.length);
  limit = Math.min(limit,Math.max(3,Math.floor((scanUntil+budget-now)*.6/cost)));
  const frames = [];
  let previous;
  for (const {time:at,pixels} of samples.sort((a,b) => a.time-b.time)) {
    const change = previous ? difference(pixels,previous) : 0;
    previous = pixels;
    const last = frames[frames.length-1];
    if (!last || (at > last.time && difference(pixels,last.pixels) >= 5))
      frames.push({time:at,pixels,change});
  }
  if (!frames.length) return;
  if (frames.length > 1) frames[frames.length-1].time = samples[samples.length-1].time;
  const picked = choose(frames,limit), count = Math.ceil(picked.length/12);
  const plans = [];
  for (let size=count; size>0; size--) {
    const list = choose(picked,size*12);
    for (let page=0; page<size; page++) {
      const cells = list.slice(Math.floor(page*list.length/size), Math.floor((page+1)*list.length/size));
      plans.push({size,page,cells});
    }
    if (alternates !== 'yes') break;
  }
  g.maximumSize = $.CGSizeMake(1280,1280);
  g.requestedTimeToleranceBefore = g.requestedTimeToleranceAfter = cm(0);
  for (const f of picked) {
    // Rounding a frame boundary to our timescale can land on the preceding frame.
    const inside = f.time + Math.min(.0005,(seconds-f.time)/2);
    const image = g.copyCGImageAtTimeActualTimeError(cm(inside),$(),$());
    const w = Number($.CGImageGetWidth(image)), h = Number($.CGImageGetHeight(image));
    if (!(w>0 && h>0)) return;
    for (const p of plans) {
      const i = p.cells.indexOf(f);
      if (i < 0) continue;
      if (i === 0) {
        p.layout = layout(p.cells.length,w,h);
        p.ctx = bitmap(p.layout.W,p.layout.H);
        $.CGContextSetInterpolationQuality(p.ctx,$.kCGInterpolationHigh);
      }
      const {cols,cw,ch,W,H} = p.layout;
      const x = i%cols*(cw+gap), y = H-ch-Math.floor(i/cols)*(ch+gap);
      $.CGContextDrawImage(p.ctx,$.CGRectMake(x,y,cw,ch),image);
      stamp(p.ctx,x,y,cw,ch,f.time);
      if (i+1 === p.cells.length) {
        const name = [p.size,p.page+1,p.cells.length,Math.max(1,Math.round(seconds))].join('-');
        const url = $.NSURL.fileURLWithPath(folder+'/'+name+'.jpg');
        const out = $.CGImageDestinationCreateWithURL(url,$('public.jpeg'),1,$());
        $.CGImageDestinationAddImage(out,$.CGBitmapContextCreateImage(p.ctx),$({kCGImageDestinationLossyCompressionQuality:.8}));
        if (!$.CGImageDestinationFinalize(out)) return;
        p.ctx = null;
      }
    }
  }
}
"""
_FILM_MARK = b'aluo-film:'
_FILM_NOTE = re.compile(rb'\xff\xd8\xff\xfe..'+_FILM_MARK+rb'([1-9]|1[0-2]):([1-9][0-9]{0,11}):([1-3]):([1-3])\xff', re.S)
_VIDEO_MARK = b'dfy-video:'
_VIDEO_NOTE = re.compile(rb'\xff\xd8\xff\xfe..'+_VIDEO_MARK+rb'([1-9][0-9]{0,3}):([1-3]):([1-3])\xff', re.S)
_FILM_SECONDS = 20


def _marked(jpeg, note):
    result = jpeg[:2] + b'\xff\xfe' + (len(note)+2).to_bytes(2,'big') + note + jpeg[2:]
    qq._image_uri({'file_id':'preview'},'',lambda *_:result)
    return result


def _film_sheets(data):
    import struct
    duration = int.from_bytes(data[:4], 'big')
    if not 0 < duration <= 3600:
        return {}
    pos, sheets = 4, {}
    while pos < len(data):
        if len(data)-pos < 7:
            return {}
        size, page, count, length = struct.unpack_from('!BBBI', data, pos)
        pos += 7
        if not (1 <= page <= size <= 3 and page == len(sheets.get(size, []))+1
                and 1 <= count <= 12 and 24 <= length <= 1024**2 and pos+length <= len(data)):
            return {}
        pictures = _windows_jpegs(data[pos-4:pos+length])
        if len(pictures) != 1:
            return {}
        note = _FILM_MARK + f'{count}:{duration}:{page}:{size}'.encode()
        sheets.setdefault(size, []).append(_marked(pictures[0], note))
        pos += length
    return {size: pages for size, pages in sheets.items() if len(pages) == size or size == max(sheets)}


def film(data, seconds=None, *, alternatives=None):
    """Ordered sheets. Optionally draw shorter, full-span selections in the same decode pass."""
    from .qq_clips import _mime
    log = logging.getLogger(__name__)
    profile = capabilities.media()
    frame_limit = profile.video_frames
    if not frame_limit:
        log.warning('视频画面未读取：此系统暂不支持')
        return []
    limit = _FILM_SECONDS
    if profile.supervisor_binding:
        from windows.media import VIDEO_SECONDS, video_budget_available

        if video_budget_available():
            limit = VIDEO_SECONDS
    seconds = limit if seconds is None else min(seconds, limit)
    until = time.monotonic() + seconds
    mime = _mime('video', data) if isinstance(data,bytes) else ''
    suffix = {'video/mp4':'.mp4', 'video/quicktime':'.mov', 'video/3gpp':'.3gp', 'video/3gpp2':'.3g2'}.get(mime)
    if not suffix:
        log.warning('视频画面未读取：格式或大小不支持')
        return []
    decode = capabilities.decoder()
    if decode is not None:
        if frame_limit > 3:
            if profile.supervisor_binding:
                from windows.media import sheets
                pictures = sheets(decode('film', data, seconds), alternatives)
                if pictures:
                    return pictures
                seconds = max(0, until - time.monotonic())
                frame_limit = 3
                if seconds < 1:
                    log.warning('视频画面未读取：系统解码失败')
                    return []
            else:
                sheets = _film_sheets(decode('film', data, seconds))
                if not sheets:
                    log.warning('视频画面未读取：系统解码失败')
                    return []
                if alternatives is not None:
                    alternatives.update(sheets)
                return sheets[max(sheets)]
        result = decode('video', data, seconds)
        length = int.from_bytes(result[:4], 'big')
        frames = _windows_jpegs(result[4:]) if 0 < length <= 3600 else []
        if not frames or (not profile.supervisor_binding and len(frames) != frame_limit):
            log.warning('视频画面未读取：系统解码失败')
            return []
        count = len(frames)
        pictures = [_marked(frame, _VIDEO_MARK + f'{length}:{page}:{count}'.encode())
                    for page, frame in enumerate(frames, 1)]
        if alternatives is not None:
            alternatives.update({1: [_marked(frames[count//2], _VIDEO_MARK + f'{length}:1:1'.encode())],
                                 count: pictures})
        return pictures
    sheets = {}
    reason = '无法解码'
    try:
        with tempfile.TemporaryDirectory(prefix='dfy-preview-') as folder:
            src = Path(folder)/('clip'+suffix)
            src.write_bytes(data)
            try:
                # run kills and reaps the child on timeout. Only complete JPEGs survive the check below.
                remaining = max(0,until-time.monotonic())
                subprocess.run(['/usr/bin/osascript','-l','JavaScript','-e',_FILM,str(src),folder,
                                'yes' if alternatives is not None else 'no',str(remaining/2)],
                               timeout=remaining, capture_output=True,
                               env={'PATH':'/usr/bin:/bin','HOME':folder,'TMPDIR':folder})
            except subprocess.TimeoutExpired:
                reason = '取帧超时'
            for path in sorted(Path(folder).glob('*.jpg')):
                size, page, count, length = map(int,path.stem.split('-'))
                note = _FILM_MARK + f'{count}:{length}:{page}:{size}'.encode()
                try:
                    picture = _marked(path.read_bytes(),note)
                except ValueError:
                    continue
                sheets.setdefault(size,[]).append(picture)
    except (OSError, ValueError, subprocess.SubprocessError):
        reason = '系统取帧失败'
    if not sheets or reason == '取帧超时':
        log.warning('视频画面未读取：%s',reason)
    if alternatives is not None:
        # A partial sheet set still requires the original capacity. Never pass it off as a
        # smaller selection spanning the whole clip.
        alternatives.update((n,pics) for n,pics in sheets.items() if len(pics)==n or n==max(sheets))
    return sheets.get(max(sheets, default=0), [])


def moments(data):
    """How many moments a picture made by grid() or film() shows, else 0."""
    if _VIDEO_NOTE.match(data):
        return 1
    m = _FILM_NOTE.match(data) or re.match(rb'\xff\xd8\xff\xfe..'+_MARK+rb'([2-9])\xff',data[:40],re.S)
    return int(m[1]) if m else 0


def received(data):
    """Only local grids may carry a trusted leading JPEG comment. Keep its length intact."""
    return data[:6]+b'_'+data[7:] if moments(data) else data


def explain(uris):
    """Explain animations and silent video sheets only to the model reading them."""
    found, films = [], []
    for i,uri in enumerate(uris,1):
        head,_,body = uri.partition(',')
        if head != 'data:image/jpeg;base64':
            continue
        data = base64.b64decode(body[:64])
        if marker := _FILM_NOTE.match(data):
            count,length,page,size = map(int,marker.groups())
            part = f'（同一段视频的第{page}/{size}张）' if size > 1 else ''
            films.append(f'第{i}张图来自一段{length}秒的视频{part}，按时间先后截了{count}帧，角上标了时间，从左到右、从上到下看。')
        elif marker := _VIDEO_NOTE.match(data):
            length, page, size = map(int,marker.groups())
            part = f'（同一段视频的第{page}/{size}张）' if size > 1 else ''
            films.append(f'第{i}张图来自一段{length}秒的视频{part}，只包含一帧画面。')
        elif n := moments(data):
            found.append(f'第{i}张图是一段动图，按时间先后截了{n}格，从左到右、从上到下看。')
    note = ''.join(found)+'每张动图里的格子是它自己一段画面的前后，不是拼图或漫画；按动起来的样子理解，别提格子。' if found else ''
    if films:
        note += ''.join(films)+'同一个视频标记下的几张图连起来看。只有画面，没有声音，不能说自己听到了什么，别提格子。'
    return note


@functools.lru_cache(maxsize=8)
def _model_grid(uri):
    # One picture goes to the model several times within a turn and stays in view for the next ones.
    data=base64.b64decode(uri.split(',',1)[1],validate=True)
    made=grid(data)
    if made==b'':made=preview(data)
    if not made:raise LookupError  # Not kept: the next look may have more time.
    return 'data:image/jpeg;base64,'+base64.b64encode(made).decode('ascii')

@functools.lru_cache(maxsize=8)
def glimpse(uri):
    """A photo as it is seen in passing. Grids and film sheets are read cell by cell, so they keep their size."""
    data=base64.b64decode(uri.split(',',1)[1],validate=True)
    made=b'' if moments(data) or moving(data) else preview(data,768)
    return 'data:image/jpeg;base64,'+base64.b64encode(made).decode('ascii') if made else uri

def _first_frame(data):
    """A GIF cut off after its first picture. It takes no system tool, so it works when that one just failed."""
    at=13+(3<<(data[10]&7)+1 if data[10]&128 else 0)
    while data[at] in b'!,':
        picture=data[at:at+1]==b','
        at+=11+(3<<(data[at+9]&7)+1 if data[at+9]&128 else 0) if picture else 2
        while data[at]:at+=data[at]+1
        at+=1
        if picture:return data[:at]+b';'
    return data

def model_image(uri):
    if uri.startswith(('data:image/gif;','data:image/webp;','data:image/png;')):
        data=base64.b64decode(uri.split(',',1)[1],validate=True)
        if moving(data):
            try:return _model_grid(uri)
            except LookupError:still=preview(data)
            if still:return 'data:image/jpeg;base64,'+base64.b64encode(still).decode('ascii')
            if data.startswith(b'GIF8'):  # OpenAI refuses the whole request when a GIF moves.
                try:return 'data:image/gif;base64,'+base64.b64encode(_first_frame(data)).decode('ascii')
                except IndexError:pass
    return uri


_LOOK = r"""
ObjC.import('Foundation'); ObjC.import('ImageIO'); ObjC.import('CoreGraphics');
function run([from]) {
  const src = $.CGImageSourceCreateWithURL($.NSURL.fileURLWithPath(from), $());
  const n = Number($.CGImageSourceGetCount(src)), ends = [];
  if (!(n > 0 && n <= 3000)) return '';
  let total = 0, w, h;
  for (let i = 0; i < n; i++) {
    const p = ObjC.deepUnwrap(ObjC.castRefToObject($.CGImageSourceCopyPropertiesAtIndex(src,i,$())));
    if (!i) { w = Number(p.PixelWidth); h = Number(p.PixelHeight); }
    if (!(w > 0 && h > 0 && w*h <= 32e6)) return '';
    const d = p['{GIF}'] || p['{WebP}'] || p['{PNG}'] || {};
    const wait = Number(d.UnclampedDelayTime ?? d.DelayTime ?? 0);
    ends.push(total += wait < .011 ? .1 : wait);
  }
  const frames = n === 1 ? [0] : [0, ends.findIndex(end => end > total/2), n-1];
  const ctx = $.CGBitmapContextCreate($(),17,16,8,17,$.CGColorSpaceCreateDeviceGray(),$.kCGImageAlphaNone);
  const box = $.CGRectMake(0,0,17,16), pictures = [];
  $.CGContextSetInterpolationQuality(ctx,$.kCGInterpolationMedium);
  for (const index of frames) {
    const image = $.CGImageSourceCreateImageAtIndex(src,index,$());
    if (!(Number($.CGImageGetWidth(image)) > 0)) return '';
    $.CGContextSetGrayFillColor(ctx,1,1);
    $.CGContextFillRect(ctx,box);
    $.CGContextDrawImage(ctx,box,image);
    const data = $.NSData.dataWithBytesLength($.CGBitmapContextGetData(ctx),272);
    pictures.push(ObjC.unwrap(data.base64EncodedStringWithOptions(0)));
  }
  return JSON.stringify([w,h,pictures]);
}
"""


def look(data):
    """ImageIO dimensions and one horizontal difference hash per sampled frame."""
    if (not capabilities.media().sticker_look or not isinstance(data,bytes)
            or not 24<=len(data)<=MAX_FILE or not kind(data)):
        return ''
    try:
        decode = capabilities.decoder()
        if decode is not None:
            if capabilities.media().supervisor_binding:
                from windows.media import signature
                w,h,frames = signature(decode('look',data,_SECONDS))
            else:
                w,h,frames=json.loads(decode('look',data,_SECONDS))
        else:
            with tempfile.TemporaryDirectory(prefix='dfy-look-') as folder:
                src=Path(folder)/'image'
                src.write_bytes(data)
                result=native.image_command('frames','-l','JavaScript','-e',_LOOK,str(src),
                                            folder=folder,timeout=_SECONDS)
            w,h,frames=json.loads(result.stdout)
        if not (type(w) is type(h) is int and w>0 and h>0 and len(frames) in (1,3)):return ''
        parts=[str(w),str(h)]
        for frame in frames:
            pixels=base64.b64decode(frame,validate=True)
            if len(pixels)!=272:return ''
            bits=0
            for i in range(272):
                if i%17!=16:bits=(bits<<1) | (pixels[i]>pixels[i+1])
            parts.append(f'{bits:064x}')
        return ':'.join(parts)
    except (OSError,ValueError,TypeError,subprocess.SubprocessError):
        return ''
