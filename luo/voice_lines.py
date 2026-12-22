"""Group phrasing samples. Only anonymous strings enter the turn context."""
import random
import sqlite3
import re
from datetime import datetime
from zoneinfo import ZoneInfo

from . import emoji_library

_SKIP = re.compile(r'[@＠\r\n]|://|www\.|[a-z0-9-]+\.[a-z]{2,}\b|\[(?:CQ:|QQ表情|表情|商城表情|图片|动画表情|动态表情)', re.I)


def validate(lines):
    if type(lines) is not list or len(lines)>80 or not all(
            isinstance(s,str) and 0<len(s)<=40 and s.strip() and s.isprintable() for s in lines):
        raise ValueError('无效的说法样本')
    return [s.strip() for s in lines]


def seed(home):
    if home is None:
        return []
    try:
        data = emoji_library._load(home/'voice-lines.json')
        if (type(data) is not dict or set(data) != {'v','lines'} or
                type(data['v']) is not int or data['v'] != 1):
            return []
        return validate(data['lines'])
    except (OSError, ValueError, RecursionError):
        return []


def room_lines(db, room, now):
    rows = db.execute("""SELECT trim(body) AS phrase FROM lines
        WHERE room=? AND side='human' AND ts BETWEEN ? AND ?
          AND length(trim(body)) BETWEEN 2 AND 14 AND speaker!=''
        GROUP BY phrase HAVING count(DISTINCT speaker)>=4
        ORDER BY count(DISTINCT speaker) DESC, phrase""", (room,now-30*86400,now))
    result = []
    for (phrase,) in rows:
        if phrase.isnumeric() or _SKIP.search(phrase) or not phrase.isprintable():
            continue
        result.append(phrase)
        if len(result)==25:
            break
    return result


def context(db, room, now, timezone, home, cache):
    day = datetime.fromtimestamp(now,ZoneInfo(timezone)).date()
    if room not in cache or cache[room][0]!=day:
        rng = random.Random(f'{room}:{day}')
        own = list(dict.fromkeys(seed(home)))
        rng.shuffle(own)
        local = [s for s in room_lines(db,room,now) if s not in own]
        rng.shuffle(local)
        # Mix both sources: the room's own phrasing must not be crowded out by the seed.
        lines = own[:18]+local[:12]
        lines += [s for s in own[18:]+local[12:]][:30-len(lines)]
        cache[room] = day, lines[:30]
    try:
        sample = db.execute('SELECT median FROM style_samples WHERE room=?',(room,)).fetchone()
    except sqlite3.Error:
        sample = None
    hint = max(8,min(20,round(sample[0]*1.6))) if sample and sample[0] is not None else 12
    return dict(voice_lines=cache[room][1].copy(),length_hint=hint)
