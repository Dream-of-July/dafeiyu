"""A forwarded chat as one line of text: who said what, oldest first.

QQ sends only a number for it. It is opened when she wants to read it, with a few of its pictures and none of
its videos. The words belong to other people at another time, so they never count
as typed by the person who forwarded them."""
import re
import time

from . import commands, qq, qq_faces, qq_media

SIZE = 1500    # characters of one forwarded chat
DEPTH = 3      # a chat inside a chat inside a chat
FETCHES = 4    # requests for one message
PICTURES = 3   # pictures she looks at. The rest stay a label.
INNER = 8      # seconds after which no inner chat is opened: one request takes up to 12
TOTAL = 16     # seconds for everything, less than she waits
_ID = re.compile(r'[\w+/=.:-]{1,256}', re.ASCII)
_KIND = {'video': '[视频]', 'short_video': '[视频]', 'record': '[语音]', 'audio': '[语音]', 'voice': '[语音]',
         'file': '[文件]', 'json': '[分享]', 'share': '[分享]', 'xml': '[分享]', 'music': '[音乐分享]',
         'location': '[位置]', 'markdown': '[卡片]', 'reply': ''}


def _res(data):
    value = next((v for k in ('id', 'res_id', 'forward_id') if (v := data.get(k))), '')
    return str(value) if type(value) in (str, int) and _ID.fullmatch(str(value)) else ''


def number(message):
    """What to ask QQ for. Only a real top-level segment that came without its contents."""
    for part in message if type(message) is list else ():
        if type(part) is dict and part.get('type') == 'forward' and type(part.get('data')) is dict:
            data = part['data']
            return '' if data.get('content') or data.get('messages') or data.get('message') else _res(data)
    return ''


def _name(node):
    sender = node.get('sender') if type(node.get('sender')) is dict else {}
    name = next((v for v in (sender.get('card'), sender.get('nickname')) if type(v) is str and v.strip()), '')
    return re.sub(r'\d{5,}', '…', re.sub(r'[\s：:｜]+', ' ', name)).strip()[:20] or '某人'


def picture(data, room, until):
    """One picture as a data URI, or nothing."""
    try:
        ref = qq_media.reference(data) if room else qq_media.private_reference(data)
        raw = qq_media.load(ref, until, room=room) if ref else b''
        return qq._image_uri({'file_id': 'forward'}, '', lambda *_: raw) if raw else ''
    except Exception:
        return ''  # Old pictures are often gone. The words are still worth reading.


class _Shielded(Exception):
    pass


def read(app, fetch, res, room, look=None):
    """The text and its pictures. fetch(id) gives the messages of one forwarded chat, look(data, until) one picture."""
    left, tries, pictures, start = [FETCHES], [PICTURES], [], time.monotonic()
    shield = getattr(app, 'controls', {}).get('shield') is True

    def safe(text):
        # The parts were checked one by one. Joined and cleaned they can read differently.
        if shield and commands.markup(''.join(c for c in text if c.isprintable())):
            raise _Shielded()
        return text

    def load(which):
        left[0] -= 1
        nodes = fetch(which)
        nodes = [n for n in nodes[:200] if type(n) is dict] if type(nodes) is list else []
        # One by one: the check reads a limited number of values.
        if any(commands.blocked(app, [dict(type='forward', data=dict(content=[n]))], group=bool(room)) for n in nodes):
            raise _Shielded()
        return nodes

    def words(message, depth):
        out = []
        for part in message[:64] if type(message) is list else ():
            kind, data = (part.get('type'), part.get('data')) if type(part) is dict else ('', None)
            if type(kind) is not str or type(data) is not dict:
                continue
            if kind == 'text':
                out.append(data['text'][:SIZE] if type(data.get('text')) is str else '')
            elif kind == 'at':
                name = data.get('name')
                out.append('@' + (re.sub(r'\d{5,}', '…', name.lstrip('@'))[:20] if type(name) is str and name else '某人') + ' ')
            elif kind == 'face':
                out.append(f"[表情 {qq_faces.name(data.get('id')) or ''}]".replace(' ]', ']'))
            elif kind in ('image', 'sticker', 'mface', 'market_face'):
                uri = ''
                if look and tries[0] and time.monotonic() < start + TOTAL - 1:
                    tries[0] -= 1
                    uri = look(data, start + TOTAL)
                if uri:
                    pictures.append(uri)
                out.append(f'[图{len(pictures)}]' if uri else '[图片]')
            elif kind == 'forward':
                inner = _res(data)
                try:
                    chat = lines(load(inner), depth+1) if (
                        inner and depth < DEPTH and left[0] > 0 and time.monotonic() < start + INNER) else ''
                except _Shielded:
                    raise
                except Exception:
                    chat = ''  # The outer chat is still worth reading.
                out.append(f'[里面又转发了：{chat}]' if chat else '[又一段转发，没打开]')
            else:
                try:
                    title = qq._card(data) if kind == 'json' else data.get('title') or data.get('name') or ''
                except (ValueError, RecursionError):
                    title = ''
                label = _KIND.get(kind, '[其他消息]')
                out.append(label[:-1] + ' ' + title[:80] + ']' if label and type(title) is str and title else label)
        return safe(''.join(out)).strip()

    def lines(nodes, depth):
        out, size = [], 0
        for i, node in enumerate(nodes):
            line = _name(node) + '：' + (words(node.get('message', node.get('content')), depth) or '[空]')
            if out and size + len(line) > SIZE - 40:
                out.append(f'后面还有{len(nodes)-i}条')
                break
            out.append(line)
            size += len(line) + 3
        return ' ｜ '.join(out)

    try:
        text = safe(lines(load(res), 1))
    except _Shielded:
        return '', []
    # A line that did not fit may have taken its picture along.
    return text, pictures[:next((n for n in range(len(pictures)) if f'[图{n+1}]' not in text), len(pictures))]
