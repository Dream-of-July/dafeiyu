"""An opt-in local, reviewed album. No downloads, training or delivery here."""

import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import stat

from platforms import native
from .qq import _image_uri, _MAX_IMAGE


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
    count = db.execute("""SELECT count(*) FROM (SELECT 1 FROM lines
        WHERE room=? AND side='human' AND kind<>'history' AND ts>? AND ts<=? LIMIT ?)""",
        (room, last, now, messages)).fetchone()[0]
    return count >= messages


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
        filename, _, digest = self._items[sticker_id]
        try:
            data = self._read(filename, _MAX_IMAGE)
            if hashlib.sha256(data).hexdigest() != digest:
                return ""
            return _image_uri({"file_id": sticker_id}, "", lambda room, key: data)
        except (OSError, ValueError):
            return ""

    def mate_moods(self, db, room, now, mode):
        if not mate_ready(db, room, now, mode):
            return []
        _schema(db)
        fresh = self._fresh(dict(db.execute("SELECT sticker, stamp FROM sticker_usage WHERE room=?", (room,))), now)
        return sorted({label for key, (_, label, _) in self._items.items() if fresh(key)})

    @staticmethod
    def _fresh(recent, now):
        """The same picture waits a day, however often she may send one."""
        return lambda key: key not in recent or now - recent[key] >= _SAME_GAP

    def mate_offer(self, db, room, intent, now, mode):
        if not mate_ready(db, room, now, mode):
            return []
        return self._offer(db, room, intent, now, mate=True)

    def offer(self, db: sqlite3.Connection, room: str, intent: str, now: int) -> list[dict]:
        return self._offer(db, room, intent, now, mate=False)

    def _offer(self, db, room, intent, now, *, mate):
        """Offer one least-recently-used image, without consuming the slot."""
        if intent not in _INTENTS or not room:
            return []
        _schema(db)
        recent = dict(db.execute("SELECT sticker, stamp FROM sticker_usage WHERE room=?", (room,)))
        if not mate and recent and now - max(recent.values()) < _ROOM_GAP:
            return []
        fresh = self._fresh(recent, now)
        matches = [key for key, (_, label, _) in self._items.items() if label == intent and fresh(key)]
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
