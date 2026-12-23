"""Downsample large verified QQ images on the Mac, and lay an animation out as one picture. Do not edit the original."""
import functools
import json
import logging
import tempfile
from pathlib import Path
import subprocess
import base64
import re
import os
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

def readable(blob,seconds=20):
    """The picture as the models take it. Anything unusual is redrawn by the system; b'' if that fails too.

    Phones and chat apps leave bytes after the end of a file, cut the end off, or send HEIC and AVIF."""
    try:
        qq._image_uri({'file_id':'verified'},'',lambda *_:blob)
        return blob
    except (ValueError,IndexError):pass
    result=grid(blob,seconds) or preview(blob)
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

def preview(blob):
    if not isinstance(blob,bytes) or not 24<=len(blob)<=MAX_FILE or not kind(blob):
        return b''
    try:
        with tempfile.TemporaryDirectory(prefix='dfy-preview-') as folder:
            src=Path(folder)/'image'
            out=Path(folder)/'preview.jpg'
            src.write_bytes(blob)
            def run(*args):
                return subprocess.run(['/usr/bin/sips',*args],check=True,timeout=10,capture_output=True,
                                      env={'PATH':'/usr/bin:/bin','HOME':folder,'TMPDIR':folder}).stdout
            dimensions=run('-g','pixelWidth','-g','pixelHeight',str(src))
            w,h=[int(n) for n in re.findall(rb'pixel(?:Width|Height):\s+([0-9]+)',dimensions)]
            if w*h>_PIXELS or max(w,h)>30000 or min(w,h)<=0:return b''
            run('-s','format','jpeg','-s','formatOptions','78','-Z','1280',str(src),'--out',str(out))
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
    """An animation as one JPEG of up to nine moments in order, or b''. The file itself says that it is one."""
    seconds=min(seconds,_SECONDS)
    if seconds<2 or not isinstance(data,bytes) or not 24<=len(data)<=MAX_FILE or not moving(data):return b''
    try:
        with tempfile.TemporaryDirectory(prefix='dfy-preview-') as folder:
            src,out=Path(folder)/'image',Path(folder)/'grid.jpg'
            src.write_bytes(data)
            done=subprocess.run(['/usr/bin/osascript','-l','JavaScript','-e',_GRID,str(src),str(out),str(seconds-_SPARE)],
                                check=True,timeout=seconds,capture_output=True,env={'PATH':'/usr/bin:/bin','HOME':folder,'TMPDIR':folder})
            cells=json.loads(done.stdout).get('cells')
            if not cells:return b''
            note=_MARK+str(int(cells)).encode()
            jpeg=out.read_bytes()
            result=jpeg[:2]+b'\xff\xfe'+(len(note)+2).to_bytes(2,'big')+note+jpeg[2:]
            qq._image_uri({'file_id':'preview'},'',lambda *_:result)
            return result
    except (OSError,ValueError,AttributeError,subprocess.SubprocessError) as e:
        logging.getLogger(__name__).warning('动图没拼成，只能看第一帧：%s',type(e).__name__)
        return b''

def moments(data):
    """How many moments a picture made by grid() shows, else 0."""
    m=re.match(rb'\xff\xd8\xff\xfe..'+_MARK+rb'([2-9])\xff',data[:40],re.S)
    return int(m[1]) if m else 0

def explain(uris):
    """What the model has to know about the animations among the pictures it is given."""
    found=[]
    for i,uri in enumerate(uris,1):
        head,_,body=uri.partition(',')
        if head=='data:image/jpeg;base64' and (n:=moments(base64.b64decode(body[:64]))):
            found.append(f'第{i}张图是一段动图，按时间先后截了{n}格，从左到右、从上到下看。')
    return ''.join(found)+'每张动图里的格子是它自己一段画面的前后，不是拼图或漫画；按动起来的样子理解，别提格子。' if found else ''

@functools.lru_cache(maxsize=8)
def _model_grid(uri):
    # One picture goes to the model several times within a turn and stays in view for the next ones.
    made=grid(base64.b64decode(uri.split(',',1)[1],validate=True))
    if not made:raise LookupError  # Not kept: the next look may have more time.
    return 'data:image/jpeg;base64,'+base64.b64encode(made).decode('ascii')

def model_image(uri):
    if uri.startswith(('data:image/gif;','data:image/webp;','data:image/png;')):
        data=base64.b64decode(uri.split(',',1)[1],validate=True)
        if moving(data):
            try:return _model_grid(uri)
            except LookupError:still=preview(data)
            if still:return 'data:image/jpeg;base64,'+base64.b64encode(still).decode('ascii')
    return uri

