"""Local cache of QQ system face names."""

import json
import os
from pathlib import Path
import re
import tempfile
from platforms import native
import threading
import time
import unicodedata

from .schema_routes import _face


_path = None
_cache = (0, {})
_lock = threading.Lock()
_MAX_FACES = 2000


def configure(path):
    global _path, _cache
    with _lock:
        _path = Path(path)
        _cache = (0, {})


def name(face_id) -> str:
    if type(face_id) is int and 0 <= face_id <= 99999:
        face_id = str(face_id)
    if type(face_id) is not str:
        return ''
    return _cache[1].get(face_id, '')


# QQ's own faces have no character. These are the ones an emoji shows without changing the meaning.
_EMOJI = dict(pair.split(':') for pair in """
0:😲 2:😍 5:😭 6:☺️ 7:🤐 8:😴 9:😭 10:😅 11:😡 12:😜 13:😁 14:🙂 15:🙁 16:😎 19:🤮 20:🤭 21:😊 22:🙄 25:😪 26:😱
27:😓 28:😄 31:🤬 32:❓ 33:🤫 34:😵 37:💀 39:👋 46:🐷 49:🤗 53:🎂 56:🔪 59:💩 60:☕ 63:🌹 64:🥀 66:❤️ 67:💔 74:☀️
75:🌙 76:👍 77:👎 78:🤝 79:✌️ 85:😘 89:🍉 96:😰 99:👏 104:🥱 106:🥺 111:🥺 112:🔪 114:🏀 120:✊ 123:🙅 124:👌
129:👋 137:🧨 147:🍭 169:🔫 171:🍵 172:😉 179:🐶 182:😂 187:👻 201:👍 264:🤦 271:🍉 282:🫡 294:🤩 299:🐮 305:😘
319:🫶 320:🎉 326:😡 333:🎆 341:👋 350:🤗 355:✌️ 358:🎲 360:😘 369:🌈 370:🎉 384:🌙 395:😝 419:🚄 428:👌 472:💓 482:🫠
""".split())


def shown(face_id) -> str:
    """What a page writes for a reaction: the emoji itself, a close one, or the face's name."""
    sid = str(face_id)
    if not re.fullmatch('[0-9]{1,6}', sid):
        return ''
    if sid in _EMOJI:
        return _EMOJI[sid]
    title = name(sid)
    if title:
        return f'[{title}]'
    # Everything above QQ's own numbers is a code point.
    char = chr(int(sid)) if 0x203c <= int(sid) <= 0x1faff else ''
    if unicodedata.category(char or ' ') != 'So' and char not in ('‼', '⁉', '〰'):
        return ''
    return char + '\ufe0f' if int(sid) < 0x1f000 else char


def _entry(row):
    try:
        face = _face(row)
    except ValueError:
        return '', ''
    return face['face_id'], face.get('name', '').strip().removeprefix('/').strip()


def load():
    global _cache
    with _lock:
        _cache = (0, {})
        if _path is None:
            return
        try:
            data = json.loads(_path.read_text(encoding='utf-8'))
            at, faces = data['at'], data['faces']
            if type(at) not in (int, float) or not 0 < at < float('inf'):
                return
            if type(faces) is not dict or len(faces) > _MAX_FACES:
                return
            for sid, title in faces.items():
                if not _face({'q_sid': sid, 'q_des': title}).get('name', '').strip():
                    return
            _cache = (at, faces)
        except Exception:
            return


def parse(result) -> dict[str, str]:
    packs = result.get('packs') if type(result) is dict else None
    faces = {}
    if type(packs) is not list:
        return faces
    for pack in packs:
        rows = pack.get('emojis') if type(pack) is dict else None
        if type(rows) is not list:
            continue
        for row in rows:
            sid, title = _entry(row)
            if title:
                faces[sid] = title
                if len(faces) == _MAX_FACES:
                    return faces
    return faces


def refresh(call) -> int:
    global _cache
    path = _path
    if path is None:
        return 0
    temporary = None
    try:
        faces = parse(call())
        if not faces:
            return 0
        with _lock:
            if path is not _path:
                return 0
            at = time.time()
            with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=path.parent,
                                             prefix=f'.{path.name}.', delete=False) as file:
                temporary = file.name
                native.enforce_private(file.fileno())
                json.dump({'at': at, 'faces': faces}, file, ensure_ascii=False)
            native.replace(temporary, path)
            temporary = None
            _cache = (at, faces)
        return len(faces)
    except Exception:
        return 0
    finally:
        if temporary is not None:
            try:
                os.unlink(temporary)
            except OSError:
                pass


def stale(max_age=86400) -> bool:
    at, _ = _cache
    path = _path
    if not at or time.time() - at > max_age:
        return True
    try:
        return path is None or not path.is_file()
    except OSError:
        return True
