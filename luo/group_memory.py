"""Read-only, optional import of operator-approved QQ group history.

All values that enter a prompt are dates, small counts, or labels owned by
this module. Neither free-form card content nor archived text is accepted.
"""
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3

from . import localtime
from .autowire import _private_file, _unique

NAME = 'group-memory.json'
MAX_BYTES = 2 * 1024 * 1024
LABELS = {
    'bilibili': '哔哩哔哩', 'game': '游戏', 'ai_tech': '人工智能',
    'animation': '动画与漫画', 'music': '音乐', 'humor': '玩梗',
    'photography': '摄影', 'film': '电影', 'video': '视频制作',
    'drawing': '绘画', 'design': '设计', 'code': '编程',
    'hardware': '电脑硬件', 'devices': '数码设备', 'books': '阅读与小说',
    'sport': '运动', 'food': '美食', 'pets': '宠物', 'travel': '旅行',
    'creative': '创作与写作', 'model': '模型与手办', 'live': '直播',
}


def key(salt, bot, room, user=''):
    fields = [salt, bot, room, user]
    return hashlib.sha256(json.dumps(fields, separators=(',', ':')).encode()).hexdigest()


def _day(stamp, zone=localtime.DEFAULT):
    return localtime.day(stamp, zone).isoformat()


def _read(db, room, peer, now, identity=None):
    if identity is None and (not isinstance(peer, str) or not re.fullmatch(r'p[1-9][0-9]{0,18}', peer)):
        return None
    try:
        path = next((r[2] for r in db.execute('PRAGMA database_list') if r[1] == 'main'), '')
        if not path:
            return None
        identity = identity or db.execute("""SELECT o.bot,h.user FROM owner o,handles h
            WHERE o.id=1 AND h.room=? AND h.id=?""", (room, peer[1:])).fetchone()
        if not identity:
            return None
        bot, uid = identity
        if Path(path).name != 'chat-' + bot + '.sqlite' or uid == bot:
            return None
        fd = os.open(Path(path).parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            data = json.loads(_private_file(fd, NAME, MAX_BYTES), object_pairs_hook=_unique)
        finally:
            os.close(fd)
        if data.get('v') != 1 or not re.fullmatch('[a-f0-9]{32}', data['salt']):
            return None
        record = data['members'][key(data['salt'], bot, room, uid)]
        fields = ('first', 'last', 'messages', 'days', 'images', 'answered')
        if not all(type(record[x]) is int and record[x] >= 0 for x in fields):
            return None
        if not (0 < record['first'] <= record['last'] <= now and
                max(record['days'], record['images'], record['answered'], 1)
                <= record['messages'] <= 1000000):
            return None
        topics = []
        for code, count, days, stamp in record['topics'][:5]:
            if (code in LABELS and all(type(v) is int for v in (count, days, stamp))
                    and 2 <= days <= count <= record['messages'] and record['first'] <= stamp <= record['last']):
                topics.append((LABELS[code], count, days, stamp))
        card = data['cards'].get(key(data['salt'], bot, room))
        broad = []
        if card and type(card['ts']) is int and 0 < card['ts'] <= now:
            broad = [LABELS[k] for k in card['topics'][:3] if k in LABELS]
        return record, topics, broad
    except (AttributeError, KeyError, TypeError, ValueError, OSError, sqlite3.Error, RecursionError):
        # A missing or damaged optional archive cannot stop normal live replies.
        return None


def profile(db, room, peer, now, identity=None, zone=localtime.DEFAULT):
    """Keep historical participation evidence distinct from live notes."""
    data = _read(db, room, peer, now, identity)
    if not data:
        return []
    row, topics, _ = data
    start, end = _day(row['first'], zone), _day(row['last'], zone)
    span = start if start == end else start + ' 至 ' + end
    facts = [f"{span} 有 {row['days']} 天发言，共 {row['messages']} 条"]
    if row['images']:
        facts.append(f"{row['images']} 条带图")
    if row['answered']:
        facts.append(f"其中 {row['answered']} 条有大肥鱼的对应回复")
    result = [dict(title='旧版本群记录 · 互动', text='，'.join(facts) + '。', ts=row['last'])]
    for label, count, days, stamp in topics:
        result.append(dict(title='旧版本群记录 · 话题',
            text=f"在 {days} 天的 {count} 条发言中提到「{label}」相关词，最近一次在 {_day(stamp, zone)}。", ts=stamp))
    return result


def context(db, room, peer, now, zone=localtime.DEFAULT):
    """Short data-only context for a direct reply to this exact speaker."""
    data = _read(db, room, peer, now)
    if not data or now - data[0]['last'] > 60 * 86400:
        return {}
    row, topics, broad = data
    result = {'来源': '旧版本群发言统计', '上次记录日期': _day(row['last'], zone)}
    if row['answered']:
        result['与大肥鱼有过对话'] = True
    fresh = [label for label, _, _, ts in topics if now - ts <= 30 * 86400]
    if fresh:
        result['此人在本群多次提及的话题（不代表偏好）'] = fresh[:3]
    if broad:
        result['群卡常见话题（全群）'] = broad
    return result
