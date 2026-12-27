"""An opt-in local, reviewed album. No downloads, training or delivery here."""

import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import stat

from platforms import native
from .qq import _image_uri, MAX_STICKER


_INTENTS = ("会心一笑", "得意", "无语", "困", "惊讶", "疑惑", "委屈", "期待", "加油",
            "赞同", "害羞", "围观", "庆祝", "打招呼", "感谢", "可爱")
_ROOM_GAP = 600
_SAME_GAP = 86400
_FILENAME = re.compile(r"[\w-][\w. -]{0,100}\.(?:png|jpe?g|gif|webp)", re.I)


def _schema(db):
    db.execute("""CREATE TABLE IF NOT EXISTS sticker_usage (
        room TEXT NOT NULL, sticker TEXT NOT NULL, stamp INTEGER NOT NULL,
        PRIMARY KEY(room,sticker))""")


def mate_ready(db, room, now, mode):
    """Only acknowledged stickers count. Both room thresholds must be met."""
    if mode == 'lively':
        return True
    limits = {'quiet': (1800, 20), 'normal': (480, 6)}
    if mode not in limits:
        return False
    seconds, messages = limits[mode]
    _schema(db)
    last = db.execute('SELECT max(stamp) FROM sticker_usage WHERE room=?', (room,)).fetchone()[0]
    if last is None:
        return True
    if now-last < seconds:
        return False
    if room.startswith('private:'):
        count = db.execute("""SELECT count(*) FROM (SELECT 1 FROM inbox
            WHERE uid=? AND mid NOT LIKE 'notice.%' AND ts>? AND ts<=? LIMIT ?)""",
            (room.removeprefix('private:'), last, now, messages)).fetchone()[0]
        return count >= messages
    count = db.execute("""SELECT count(*) FROM (SELECT 1 FROM lines
        WHERE room=? AND side='human' AND kind<>'history' AND ts>? AND ts<=? LIMIT ?)""",
        (room, last, now, messages)).fetchone()[0]
    return count >= messages


def cue(words):
    from .chat_style import _cue
    return next((label for label in _INTENTS if label in words), '') or _cue(words)


def short_note(value):
    if isinstance(value, str) and 1 <= len(value.strip()) <= 40:
        return value.strip()
    return ''


class Album:
    """Load a trusted local manifest. Never treat model output as a filename."""

    def __init__(self, root):
        self.root = Path(root).absolute()
        self._items = {}
        try:
            entries = json.loads(self._read("manifest.json", 131072).decode("utf-8"))
        except (OSError, ValueError, RecursionError):
            raise ValueError("无法读取表情清单") from None
        if not isinstance(entries, list) or len(entries) > 512:
            raise ValueError("表情清单必须是最多 512 项的数组")
        for entry in entries:
            if not isinstance(entry, dict) or set(entry) != {"file", "intent", "sha256"}:
                raise ValueError("表情清单字段有误")
            filename, intent, digest = entry["file"], entry["intent"], entry["sha256"]
            if (not isinstance(filename, str) or not _FILENAME.fullmatch(filename)
                    or intent not in _INTENTS or not isinstance(digest, str)
                    or not re.fullmatch("[0-9a-f]{64}", digest)):
                raise ValueError("表情文件名、用途或摘要无效")
            key = "s" + digest[:16]
            if key in self._items:
                raise ValueError("表情内容或短编号重复")
            self._items[key] = (filename, intent, digest)

    def _read(self, filename, limit, *, private=False):
        with native.directory(self.root) as directory:
            fd = native.open_file(filename, parent=directory)
        with os.fdopen(fd, "rb") as source:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > limit:
                raise ValueError("文件类型或大小无效")
            if private and not native.private_file(fd, exact=0o600):
                raise ValueError("文件权限无效")
            data = source.read(limit + 1)
            if len(data) > limit:
                raise ValueError("文件过大")
            return data

    def resolve(self, sticker_id: str) -> str:
        if not isinstance(sticker_id, str) or sticker_id not in self._items:
            return ""
        filename, _, digest = self._items[sticker_id][:3]
        try:
            data = self._read(filename, MAX_STICKER)
            if hashlib.sha256(data).hexdigest() != digest:
                return ""
            return _image_uri({"file_id": sticker_id}, "", lambda room, key: data, limit=MAX_STICKER)
        except (OSError, ValueError):
            return ""

    def _recent(self, db, room, now, mode):
        if not mate_ready(db, room, now, mode):
            return None
        _schema(db)
        return dict(db.execute("SELECT sticker, stamp FROM sticker_usage WHERE room=?", (room,)))

    def available(self, db, room, now, mode, key=None):
        recent = self._recent(db, room, now, mode)
        if recent is None:
            return False
        fresh = self._fresh(recent, now)
        return any(fresh(k) for k in self._items) if key is None else key in self._items and fresh(key)

    def search(self, db, room, words, now, mode, limit=4):
        recent = self._recent(db, room, now, mode)
        if recent is None or not short_note(words) or limit <= 0:
            return []
        fresh = self._fresh(recent, now)
        query = ''.join(words.lower().split())
        chars = set(query)
        pairs = {query[i:i+2] for i in range(len(query)-1)}
        label = cue(words)
        # 会心一笑 is also the v1 compatibility default. It alone does not
        # mean an unrelated picture with a note depicts laughter.
        if label == '会心一笑':
            from .chat_style import _CUES
            laughter = re.compile(dict(_CUES)[label], re.I)
        ranked = []
        for key, item in self._items.items():
            if not fresh(key):
                continue
            intent = item[1]
            note = item[3] if len(item) > 3 else ''
            contains = ''.join((note or intent).lower().split()).__contains__
            score = sum(map(contains, chars)) + 2*sum(map(contains, pairs))
            if intent == label and (label != '会心一笑' or not note or label in note or laughter.search(note)):
                score += 2
            if score:
                ranked.append((-score, key in recent, recent.get(key, 0), key, note, intent))
        result = []
        for _, _, _, key, note, intent in sorted(ranked):
            uri = self.resolve(key)
            if uri:
                result.append(dict(id=key, uri=uri, note=note, intent=intent))
                if len(result) >= limit:
                    break
        return result

    @staticmethod
    def _fresh(recent, now):
        """The same picture waits a day, however often she may send one."""
        return lambda key: key not in recent or now - recent[key] >= _SAME_GAP

    def offer(self, db: sqlite3.Connection, room: str, intent: str, now: int) -> list[dict]:
        """Offer one least-recently-used image, without consuming the slot."""
        if intent not in _INTENTS or not room:
            return []
        _schema(db)
        recent = dict(db.execute("SELECT sticker, stamp FROM sticker_usage WHERE room=?", (room,)))
        if recent and now - max(recent.values()) < _ROOM_GAP:
            return []
        fresh = self._fresh(recent, now)
        matches = [key for key, item in self._items.items() if item[1] == intent and fresh(key)]
        for key in sorted(matches, key=lambda k: (k in recent, recent.get(k, 0))):
            uri = self.resolve(key)
            if uri:
                return [{"id": key, "uri": uri}]
        return []

    def used(self, db: sqlite3.Connection, room: str, sticker_id: str, now: int) -> None:
        """Call only on successful delivery. The caller commits the transaction."""
        if not room or not isinstance(sticker_id, str) or sticker_id not in self._items:
            return
        _schema(db)
        db.execute("""INSERT INTO sticker_usage(room,sticker,stamp) VALUES (?,?,?)
                      ON CONFLICT(room,sticker) DO UPDATE SET stamp=max(stamp, excluded.stamp)""",
                   (room, sticker_id, now))
