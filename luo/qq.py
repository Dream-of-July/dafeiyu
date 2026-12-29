"""OneBot group messages in, inert data out. No transport, filesystem or network I/O."""

import base64
import hashlib
import json
import re
import sqlite3
from collections.abc import Callable
from itertools import islice
from urllib.parse import urlsplit

from . import format_learning, qq_faces

_MAX_IMAGE = 2_000_000
MAX_STICKER = 6_000_000  # an animation she keeps and sends again; models only ever get a grid of it
_MAX_IMAGES = 3
_MAX_SEGMENTS = 128
_MAX_TEXT = 8192
_NAME = re.compile(r"[a-zA-Z][a-zA-Z0-9_.-]{0,47}")
_ID = re.compile(r"[\w.-]{1,96}")
_TAG = re.compile(r"\[CQ:([\w.-]+)(,[^\[\]]*)?\]")
_LABEL = {"dice": "骰子", "rps": "猜拳", "shake": "抖动", "poke": "戳一戳",
          "anonymous": "匿名", "contact": "名片", "location": "位置",
          "face": "QQ表情", "record": "语音", "voice": "语音", "audio": "语音",
          "video": "视频", "short_video":"视频", "file": "文件", "music": "音乐", "share": "分享",
          "markdown": "Markdown", "market_face": "商城表情", "mface": "商城表情"}


def _id(value) -> str:
    if isinstance(value, bool) or not isinstance(value, (int, str)):
        return ""
    value = str(value)
    return value if _ID.fullmatch(value) and value not in (".", "..") else ""


def _decode(s, param=False):
    # Decode once, after tokenisation. An escaped [CQ:at,...] stays ordinary text.
    if param:
        s = s.replace("&#44;", ",")
    return s.replace("&#91;", "[").replace("&#93;", "]").replace("&amp;", "&")


def _cq(s):
    if len(s) > 2 * _MAX_IMAGE:
        yield {"type": "overflow"}
        return
    start = 0
    for m in _TAG.finditer(s):
        if start < m.start():
            yield {"type": "text", "data": {"text": _decode(s[start:m.start()])}}
        data = {}
        for pair in (m[2] or "").split(",", 65)[1:]:
            key, sep, value = pair.partition("=")
            if not sep or key in data or len(data) >= 64:
                yield {"type": "malformed"}
                break
            data[key] = _decode(value, True)
        else:
            yield {"type": m[1], "data": data}
        start = m.end()
    if start < len(s):
        yield {"type": "text", "data": {"text": _decode(s[start:])}}


def _jpeg_size(b):
    i = 2
    while i + 9 < len(b) and b[i] == 255:
        marker = b[i + 1]
        if marker in (0xC0, 0xC1, 0xC2):
            return int.from_bytes(b[i+7:i+9]), int.from_bytes(b[i+5:i+7])
        n = int.from_bytes(b[i+2:i+4])
        if n < 2 or marker == 0xDA:
            break
        i += 2 + n
    raise ValueError("unsupported JPEG")


class _ImageMiss(ValueError):
    """A fixed reason, or an empty string if the live resolver already counted it."""


def _image_uri(data, room, resolve, *, incoming=True, limit=_MAX_IMAGE):
    claimed = ""
    for key in ("file", "url", "base64", "data"):
        s = data.get(key)
        if key=='base64' and isinstance(s,str) and s and not s.startswith(('base64://','data:')):
            s='base64://'+s
        if not isinstance(s, str) or not s.startswith(("base64://", "data:")):
            continue
        if len(s) > 4 * limit // 3 + 64:
            raise _ImageMiss("over_size")
        if s.startswith("base64://"):
            encoded = s[9:]
        else:
            claimed, _, encoded = s[5:].partition(";base64,")
            if not claimed.startswith("image/"):
                raise ValueError("not an image")
        b = base64.b64decode(encoded, validate=True)
        if incoming and b.startswith(b"\xff\xd8\xff\xfe"):
            from . import preview_image
            b = preview_image.received(b)
        break
    else:
        key = _id(data.get("file_id")) or _id(data.get("file"))
        if not resolve or not key or ".." in key:
            raise _ImageMiss("no_reference")
        b = resolve(room, key)
        if not b:
            raise _ImageMiss("")

    if isinstance(b, bytes) and len(b) > limit:
        raise _ImageMiss("over_size")
    if not isinstance(b, bytes) or len(b) < 24:
        raise ValueError("bad bytes")
    if (b.startswith(b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR")
            and b.endswith(b"IEND\xaeB`\x82") and b"IDAT" in b):
        mime, w, h = "image/png", int.from_bytes(b[16:20]), int.from_bytes(b[20:24])
    elif b[:6] in (b"GIF87a", b"GIF89a") and b.endswith(b";") and b"," in b:
        mime, w, h = "image/gif", int.from_bytes(b[6:8], "little"), int.from_bytes(b[8:10], "little")
    elif b.startswith(b"\xff\xd8\xff") and b.endswith(b"\xff\xd9"):
        mime = "image/jpeg"
        w, h = _jpeg_size(b)
    elif (len(b) >= 30 and b[:4] == b"RIFF" and b[8:12] == b"WEBP"
          and int.from_bytes(b[4:8], "little") == len(b)-8):
        mime = "image/webp"
        if b[12:16] == b"VP8X":
            w, h = int.from_bytes(b[24:27], "little")+1, int.from_bytes(b[27:30], "little")+1
        elif b[12:16] == b"VP8L" and b[20] == 0x2F:
            dims = int.from_bytes(b[21:25], "little")
            w, h = (dims & 16383)+1, ((dims >> 14) & 16383)+1
        elif b[12:16] == b"VP8 " and b[23:26] == b"\x9d\x01\x2a":
            w, h = [int.from_bytes(b[i:i+2], "little") & 16383 for i in (26, 28)]
        else:
            raise ValueError("bad webp")
    else:
        raise ValueError("unsupported image")
    if (claimed and claimed != mime) or not (0 < w <= 8192 and 0 < h <= 8192 and w*h <= 16_000_000):
        raise ValueError("invalid image metadata")
    return "data:" + mime + ";base64," + base64.b64encode(b).decode("ascii")


def _tag(value):
    return hashlib.blake2s(value.encode(), digest_size=12).hexdigest()


def _plain(value):
    if not isinstance(value, str) or not 0 < len(value) <= 240 or not value.strip():
        return False
    return not re.search(r"[\x00-\x1f<>]|\[CQ:|://|base64,|(?:token|secret|key)=", value, re.I)


STICKER = "（表情包）"  # behind a picture that QQ shows as a sticker


def is_sticker(kind, data):
    """QQ marks what was sent from the sticker panel. A photo has sub_type 0."""
    return (kind != "image" or bool(data.get("emoji_id")) or str(data.get("sub_type") or "0") not in ("0", "False")
            or "动画表情" in str(data.get("summary") or ""))


def market_face_label(data):
    for key in ("summary", "text", "name"):
        value = data.get(key)
        if not _plain(value):
            continue
        value = value.strip()
        if value.startswith("[") and value.endswith("]"):
            value = value[1:-1].strip()
        if value.strip() and value.isprintable() and "[" not in value and "]" not in value:
            return value[:18].rstrip()
    return ""


def _schema(db):
    db.execute("""CREATE TABLE IF NOT EXISTS qq_formats (
        scope TEXT, kind TEXT, field TEXT, samples TEXT, rollbacks INTEGER,
        PRIMARY KEY(scope,kind))""")
    db.execute("""CREATE TABLE IF NOT EXISTS qq_missing (
        scope TEXT, kind TEXT, misses INTEGER, PRIMARY KEY(scope,kind))""")


def gaps(db: sqlite3.Connection, room: str) -> list[dict]:
    """Only diagnostics. A learned field means a label is readable, not a new action."""
    _schema(db)
    scope = _tag(str(room))
    rows = db.execute("""SELECT kind,misses FROM qq_missing WHERE scope=?
                         ORDER BY misses DESC,kind""", (scope,))
    counts = {name: n for name, n in rows}
    selectors = {s["kind"]:s for s in format_learning.status(db,room)}
    result = []
    for kind in dict.fromkeys([*counts, *selectors]):
        rule = selectors.get(kind,{})
        stage = rule.get("stage","idle")
        status = {"active":"label_only", "idle":"unread"}.get(stage,stage)
        result.append(dict(kind=kind, misses=counts.get(kind, 0), field=rule.get("selector",""),
                           samples=rule.get("samples",0), rollbacks=rule.get("rollbacks",0),
                           status=status, mode=rule.get("mode","auto"), version=rule.get("version",0)))
    return result


def _record_missing(db, room, missing):
    if not missing:
        return
    _schema(db)
    scope = _tag(room)
    kinds = {r[0] for r in db.execute("SELECT kind FROM qq_missing WHERE scope=?", (scope,))}
    for kind in missing:
        if kind not in kinds and len(kinds) >= 160:
            kind = "_other"
        kinds.add(kind)
        db.execute("""INSERT INTO qq_missing VALUES(?,?,1)
                      ON CONFLICT(scope,kind) DO UPDATE SET misses=misses+1""", (scope, kind))


def card_source(data):
    """A first-party share may contribute one canonical link, never the full card."""
    from . import public_reader
    raw=data.get("data",data)
    if isinstance(raw,str) and len(raw)<=16384:
        try:raw=json.loads(raw)
        except (ValueError,RecursionError):return None
    if type(raw) is not dict:return None
    parts=[raw]
    if type(raw.get("meta")) is dict:
        parts.extend(v for v in islice(raw["meta"].values(),8) if type(v) is dict)
    for part in parts:
        for key in ("qqdocurl","jumpUrl","jump_url","url"):
            value=part.get(key)
            if type(value) is str and len(value)<=2048:
                item=public_reader._item(value,tracking=True)
                if item:return item
    return None


def _card(data):
    raw = data.get("data")
    if isinstance(raw, str) and len(raw) <= 16384:
        raw = json.loads(raw)
    if not isinstance(raw, dict):
        return ""
    parts = [raw]
    if isinstance(raw.get("meta"), dict):
        parts.extend(v for v in islice(raw["meta"].values(), 8) if isinstance(v, dict))
    labels = []
    for part in parts:
        for k in ("title", "desc", "prompt", "summary"):
            s = part.get(k)
            if _plain(s) and s not in labels:
                labels.append(s)
    # A title cut inside an emoji leaves half of it, which cannot be stored.
    return " · ".join(labels[:3]).encode("utf-8", "replace").decode()


def parse(raw: dict, bot_id: str, db: sqlite3.Connection, *,
          resolve_image: Callable[[str, str], bytes] | None = None, track_images=False) -> dict:
    """Accept a trusted group event. The caller authorises the room and commits."""
    if (not isinstance(raw, dict) or raw.get("message_type", "group") != "group"
            or raw.get("post_type", "message") != "message"
            or not _id(bot_id) or _id(raw.get("self_id", bot_id)) != str(bot_id)):
        raise ValueError("expected group event for this bot")
    room, user, mid = (_id(raw.get(k)) for k in ("group_id", "user_id", "message_id"))
    if not all((room, user, mid)):
        raise ValueError("missing event identifiers")
    out = dict(room=room, user=user, id=mid, reply_to="", mentions=[], images=[], missing=[])
    body, direct = [], []
    remaining = _MAX_SEGMENTS
    space = _MAX_TEXT

    def gap(kind):
        if kind not in out["missing"]:
            out["missing"].append(kind)

    def put(text, original=False):
        nonlocal space
        if len(text) > space:
            gap("overflow")
        text = text[:space].encode("utf-8", "replace").decode()
        space -= len(text)
        body.append(text)
        if original:
            direct.append(text)

    def read_image(data, index):
        from . import qq_media as _media
        _media.take_reason()
        try:
            if len(out["images"]) >= _MAX_IMAGES:
                raise _ImageMiss("over_image_limit")
            return _image_uri(data, room, resolve_image)
        except ValueError as exc:
            reason = str(exc) if isinstance(exc, _ImageMiss) else "bad_bytes"
            if resolve_image and reason:
                from . import qq_media
                qq_media.miss(room, reason)
            recover = getattr(resolve_image, "recover_image", None)
            if index is None or not recover or reason == "over_image_limit":
                raise
            return _image_uri({"file_id": "refreshed"}, room, lambda *_: recover(index))

    def visit(content, depth=0):
        nonlocal remaining
        def append(text, original=False):
            if depth:
                # Quote content cannot open or close an enclosing forward.
                text = text.replace("[转发「", "［转发「").replace("」]", "」］")
            put(text, original)

        image_index = 0
        if depth > 5:
            gap("forward")
            return
        if isinstance(content, dict):
            content = [content]
        if isinstance(content, str):
            content = _cq(content)
        elif not isinstance(content, list):
            gap("malformed")
            return
        for part in content:
            if not remaining or not space:
                gap("overflow")
                break
            remaining -= 1
            if not isinstance(part, dict):
                gap("malformed")
                continue
            if depth and "type" not in part and ("message" in part or "content" in part):
                visit(part.get("message", part.get("content")), depth+1)
                continue
            kind, d = part.get("type"), part.get("data", {})
            if not isinstance(kind, str) or not _NAME.fullmatch(kind) or not isinstance(d, dict):
                gap("malformed")
                continue
            if kind == "text":
                if isinstance(d.get("text"), str):
                    append(d["text"], not depth)
                else:
                    gap(kind)
            elif kind in ("at", "reply"):
                who = _id(d.get("qq" if kind == "at" else "id"))
                if not who:
                    gap(kind)
                elif depth:
                    append("[提及]" if kind == "at" else "[引用]")
                elif kind == "at":
                    if who not in out["mentions"]:
                        out["mentions"].append(who)
                elif not out["reply_to"] and "reply" not in out["missing"]:
                    out["reply_to"] = who
                else:
                    out["reply_to"] = ""
                    gap("reply")
            elif kind in ("image", "sticker", "mface", "market_face"):
                label = market_face_label(d) if kind in ("mface", "market_face") else ""
                try:
                    picture = read_image(d, None if depth else image_index)
                    out["images"].append(picture)
                    if depth:
                        out.setdefault("forwarded_images", []).append(len(out["images"]))
                except Exception:  # A failed resolver must not discard surrounding text.
                    if track_images:
                        out.setdefault("image_slots", []).append(None)
                    gap("image")
                    from . import qq_media as _media
                    cause = _media.take_reason()
                    why = f"（{_media.describe(cause)}）" if cause else ""
                    append(f"[商城表情 · {label}]" if label else "[图片未读取]" + why)
                else:
                    if track_images:
                        out.setdefault("image_slots", []).append(picture)
                    detail = f" · 商城表情 {label}" if label else ""
                    append(f"[原图{len(out['images'])}{detail}]" + (STICKER if not depth and is_sticker(kind, d) else ""))
                image_index += 1
            elif kind in ("node", "forward"):
                children = d.get("content") or d.get("messages") or d.get("message")
                if children:
                    put("[转发「")
                    visit(children, depth+1)
                    put("」]")
                else:
                    gap("forward")
                    append("[转发未展开]")
            elif kind == "json":
                if not depth and (source:=card_source(d)):
                    out.setdefault("sources",[]).append(source)
                try:
                    title = _card(d)
                except (ValueError, RecursionError):
                    title = ""
                if not title and not depth and (link:=card_source(d)):
                    title=link['host']
                if not title:
                    gap("json")
                append("[卡片" + (" · " + title if title else "未解析") + "]")
            elif kind in _LABEL:
                if kind in ("file", "record", "audio", "voice", "video", "short_video"):
                    gap(kind)
                key = {"face": "id", "dice": "result", "rps": "result", "file": "name",
                       "markdown": "content", "poke": "name"}.get(kind, "title")
                value = d.get(key)
                if isinstance(value, int):
                    value = str(value)
                if kind == "face":
                    value = qq_faces.name(value) or value
                label = value if _plain(value) else ""
                if kind == "share" and isinstance(d.get("url"), str):
                    if not depth and (source:=card_source(d)):
                        out.setdefault("sources",[]).append(source)
                    try:
                        url = urlsplit(d["url"][:2048])
                        if url.scheme in ("http", "https") and _plain(url.hostname):
                            label += " " + url.hostname
                    except ValueError:
                        pass
                if not label and kind in ("share", "face", "music", "markdown"):
                    gap(kind)
                append("[" + _LABEL[kind] + (" · " + label.strip() if label else "") + "]")
            elif kind in ("xml", "malformed", "overflow"):
                gap(kind)
                append(f"[未解析 {kind}]")
            else:
                if not format_learning.safe_kind(kind):
                    gap("untrusted_kind")
                    append("[未解析扩展]")
                    continue
                value = format_learning.observe(db, room, user, mid, kind, d) if not depth else ""
                if not value:
                    gap(kind)
                append(f"[{kind} · {value}]" if value else f"[未解析 {kind}]")

    visit(raw.get("message", raw.get("raw_message")))
    out["text"], out["direct_text"] = "".join(body), "".join(direct)
    _record_missing(db, room, out["missing"])
    return out
