"""Shared familiarity and room-local reactions. Caller owns the SQLite transaction."""

from datetime import datetime
import re
import sqlite3
from zoneinfo import ZoneInfo


CLOSE = .6
KNOWN = .35

# Activities describe conversational availability, never real-world experiences.
_PHASES = {
    "sleep": ("睡觉", "不接话。"),
    "wake": ("刚醒", "语气慢一点，别急着另开话题。"),
    "focus": ("专注", "捡最重要的一点说透，少铺垫。"),
    "free": ("休息", "口语一点，可以接个具体例子。"),
    "chat": ("闲聊", "有精力追一下分歧，给别人留一句话的空。"),
    "late": ("准备休息", "说得轻一点，别硬开下一场辩论。"),
}
_DEFAULT = (
    ("00:30", "late"), ("01:30", "sleep"), ("08:30", "wake"),
    ("09:30", "focus"), ("12:00", "free"), ("14:00", "focus"),
    ("18:30", "free"), ("20:00", "chat"),
)
# Per person: familiarity gain, positive affect, global mood impulse.
_SIGNALS = {
    "neutral": (.034, 0, 0),
    "warmth": (.055, .32, .08),
    "tease": (.035, .12, .03),
    "disagreement": (.034, 0, 0),
    "insult": (0, -.30, -.11),
    "apology": (0, 0, .03),
    "boundary": (0, 0, 0),
}


def _schema(db):
    db.execute("""CREATE TABLE IF NOT EXISTS rhythm_person(
        room TEXT NOT NULL, member TEXT NOT NULL, stamp INTEGER,
        familiar REAL DEFAULT 0, joy REAL DEFAULT 0, heat REAL DEFAULT 0,
        signal TEXT DEFAULT '', address TEXT DEFAULT '', style TEXT DEFAULT 'auto',
        PRIMARY KEY(room, member))""")
    db.execute("""CREATE TABLE IF NOT EXISTS person_closeness(
        uid TEXT PRIMARY KEY NOT NULL, stamp INTEGER NOT NULL, familiar REAL NOT NULL)""")
    db.execute("""CREATE TABLE IF NOT EXISTS rhythm_mood(
        id INTEGER PRIMARY KEY CHECK(id=1), stamp INTEGER, value REAL)""")
    db.execute("""CREATE TABLE IF NOT EXISTS rhythm_day(
        clock TEXT PRIMARY KEY, phase TEXT NOT NULL)""")


def set_schedule(db: sqlite3.Connection, entries) -> None:
    """Set local clock transitions. The last phase spans midnight. [] resets."""
    rows = list(entries)
    for clock, phase in rows:
        if not re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", clock) or phase not in _PHASES:
            raise ValueError("无效的本地时间或活动")
    if len({clock for clock, _ in rows}) != len(rows):
        raise ValueError("同一时刻只能有一种活动")
    _schema(db)
    db.execute("DELETE FROM rhythm_day")
    db.executemany("INSERT INTO rhythm_day(clock,phase) VALUES (?,?)", rows)


def _phase(day, clock):
    return next((phase for start, phase in reversed(day) if start <= clock), day[-1][1])


def effective_phase(entries, now, timezone, online_until=0):
    if now < online_until:
        return "chat"
    clock = datetime.fromtimestamp(now, ZoneInfo(timezone)).strftime("%H:%M")
    return _phase(sorted(entries or _DEFAULT), clock)


def next_boundary(entries, now, timezone):
    """Return the next local schedule transition as an epoch second."""
    day = sorted(entries or _DEFAULT)
    starts = {clock for clock, _ in day}
    zone = ZoneInfo(timezone)
    previous = datetime.fromtimestamp(now, zone)
    # Walk real minutes so repeated times occur twice and skipped times
    # take effect when the local clock jumps past them.
    for ts in range(now - now % 60 + 60, now + 2 * 86400, 60):
        local = datetime.fromtimestamp(ts, zone)
        clock = local.strftime("%H:%M")
        if clock in starts or (local.utcoffset() != previous.utcoffset()
                              and _phase(day, clock) != _phase(day, previous.strftime("%H:%M"))):
            return ts
        previous = local
    raise ValueError("找不到下一个作息时段")


def set_preferences(db: sqlite3.Connection, room: str, user: str, *,
                    address: str | None = None, style: str | None = None) -> None:
    """Use an explicitly given name and/or style, never an inferred demographic."""
    if address is not None and not re.fullmatch(r"[\w·-]{0,16}", address):
        raise ValueError("称呼限定为十六字以内的名称")
    if style is not None and style not in ("auto", "plain", "playful"):
        raise ValueError("未知互动偏好")
    _schema(db)
    db.execute("INSERT OR IGNORE INTO rhythm_person(room,member) VALUES (?,?)",
               (room, user))
    db.execute("""UPDATE rhythm_person SET address=coalesce(?,address),
               style=coalesce(?,style) WHERE room=? AND member=?""",
               (address, style, room, user))


def _person(db, room, user, now):
    row = db.execute("""SELECT stamp,familiar,joy,heat,signal,address,style
        FROM rhythm_person WHERE room=? AND member=?""", (room, user)).fetchone()
    return _person_at(row, now)


def _person_at(row, now):
    stamp, familiar, joy, heat, signal, address, style = row or (
        None, 0., 0., 0., "", "", "auto")
    elapsed = max(0, now - stamp) if stamp is not None else 0
    familiar = _decay_familiarity(familiar, elapsed)
    joy *= .5 ** (elapsed / 2700)
    heat *= .5 ** (elapsed / 5400)
    return stamp, familiar, joy, heat, signal if elapsed < 1800 else "", address, style


def _decay_familiarity(familiar, elapsed):
    return familiar * .5 ** (elapsed / (60 * 86400))


def _stamped_rows(db, where, params, now):
    try:
        rows = db.execute("""SELECT room,member,stamp,familiar FROM rhythm_person
            WHERE stamp IS NOT NULL AND """ + where, params)
    except sqlite3.OperationalError as exc:
        if str(exc) == 'no such table: rhythm_person':
            return
        raise
    for room, user, stamp, familiar in rows:
        yield room, user, stamp, _decay_familiarity(familiar, max(0, now - stamp))


def _closeness_rows(db, where, params, now):
    for room, user, _, value in _stamped_rows(db, where, params, now):
        yield room, user, value


def _shared_rows(db, now, user=None):
    where, params = ('', ()) if user is None else (' WHERE uid=?', (user,))
    try:
        rows = db.execute('SELECT uid,stamp,familiar FROM person_closeness' + where, params)
    except sqlite3.OperationalError as exc:
        if str(exc) == 'no such table: person_closeness':
            return
        raise
    for uid, stamp, familiar in rows:
        yield uid, stamp, _decay_familiarity(familiar, max(0, now - stamp))


def _shared_base(db, user, now):
    """The highest decayed score and the newest stamp may come from different rooms."""
    scores = [(stamp, value) for _, _, stamp, value in _stamped_rows(db, 'member=?', (user,), now)]
    scores.extend((stamp, value) for _, stamp, value in _shared_rows(db, now, user))
    return max((v for _, v in scores), default=None), max((s for s, _ in scores), default=None)


def closeness_by_person(db, now):
    """Read the existing maximum and the stamps used when no recent lines remain."""
    highest, stamps = {}, {}
    for room, user, stamp, value in _stamped_rows(db, '1', (), now):
        stamps[room, user] = stamp
        highest[user] = max(highest.get(user, value), value)
    for user, _, value in _shared_rows(db, now):
        highest[user] = max(highest.get(user, value), value)
    return highest, stamps


def closeness(db, user, now, room=None):
    """Read the decayed value in one room, or the highest across rooms."""
    if room is None:
        return _shared_base(db, user, now)[0]
    return max((value for _, _, value in _closeness_rows(
        db, 'room=? AND member=?', (room, user), now)), default=None)


def closeness_by_room(db, rooms, now):
    """Read stamped values for a room-scoped people list in one query."""
    marks = ','.join('?' for _ in rooms)
    return {(room, user): value for room, user, value in
            _closeness_rows(db, f'room IN ({marks})', tuple(rooms), now)}


def closeness_label(value):
    value = value or 0
    if value >= CLOSE:
        return '很熟'
    if value >= KNOWN:
        return '常聊'
    return '有过接触' if value > 0 else ''


def _mood(db, now):
    stamp, value = db.execute(
        "SELECT stamp,value FROM rhythm_mood WHERE id=1").fetchone() or (now, 0.)
    return stamp, value * .5 ** (max(0, now - stamp) / 2400)


def interact(db: sqlite3.Connection, room: str, user: str, now: int, signal: str) -> None:
    """Apply one deduplicated direct human message. Ignore stale updates."""
    if signal not in _SIGNALS:
        raise ValueError("未知互动信号")
    _schema(db)
    stamp, familiar, joy, heat, previous, _, style = _person(db, room, user, now)
    if stamp is not None and now < stamp:
        if stamp - now <= 86400:
            return
        stamp = now  # The clock ran ahead and was set right.
    base, last = _shared_base(db, user, now)
    base = base or 0.
    gain, cheer, impulse = _SIGNALS[signal]
    # A flood earns no more familiarity than the same time spent at a normal pace.
    credit = 1. if stamp is None else min(1., (now - stamp) / 14400)
    familiar += (1 - familiar) * credit * gain
    joy = max(0., min(1., joy + cheer))
    if signal == "insult":
        heat = min(1., heat + .42)
    elif signal == "apology" and previous != "apology":
        heat *= .55
    elif signal == "boundary":
        style = "plain"
    db.execute("""INSERT INTO rhythm_person
        (room,member,stamp,familiar,joy,heat,signal,style)
        VALUES (?,?,?,?,?,?,?,?) ON CONFLICT(room,member) DO UPDATE SET
        stamp=excluded.stamp, familiar=excluded.familiar, joy=excluded.joy,
        heat=excluded.heat, signal=excluded.signal, style=excluded.style""",
        (room, user, now, familiar, joy, heat, signal, style))
    credit = 1. if last is None else min(1., max(0, now - last) / 14400)
    shared = base + (1 - base) * credit * gain
    db.execute("""INSERT INTO person_closeness(uid,stamp,familiar) VALUES(?,?,?)
        ON CONFLICT(uid) DO UPDATE SET stamp=excluded.stamp, familiar=excluded.familiar""",
        (user, max(now, last or 0), shared))
    if impulse:
        stamp, value = _mood(db, now)
        if now >= stamp or stamp - now > 86400:
            value = max(-.35, min(.35, value + impulse))
            db.execute("INSERT OR REPLACE INTO rhythm_mood VALUES (1,?,?)", (now, value))


def state(db: sqlite3.Connection, room: str, user: str, now: int,
          timezone: str = "Asia/Shanghai", online_until: int = 0) -> dict:
    """Read a snapshot without refreshing last-seen times or creating user rows."""
    _schema(db)
    day = db.execute("SELECT clock,phase FROM rhythm_day").fetchall()
    phase = effective_phase(day, now, timezone, online_until)
    activity, pace = _PHASES[phase]
    _, familiar, joy, heat, signal, address, style = _person(db, room, user, now)
    _, ambient = _mood(db, now)
    mood = "安静" if ambient <= -.09 else "轻快" if ambient >= .07 else "平常"
    tone = [pace]
    sticker = ""
    if phase == "sleep":
        emotion = "休息"
    else:
        if mood == "安静":
            tone.append("收一点，别迁怒。")
        elif mood == "轻快" and heat < .18 and signal not in ("boundary", "apology"):
            tone.append("说轻松些。")
        if style == "plain":
            tone.append("直说，不调侃，不追问。")
        elif familiar < KNOWN:
            tone.append("还不熟，别自来熟。")
        elif heat < .18 and signal not in ("apology", "disagreement"):
            tone.append("可以打趣一句，别拿对方开刀。" if style == "playful"
                        else "熟人之间省掉客套。")
        if signal == "boundary":
            emotion = "收敛"
            tone.append("尊重界限，给对方空间。")
        elif signal == "apology":
            emotion = "缓和"
            tone.append("接住道歉，不必马上装没事。")
        elif heat >= .7:
            emotion = "生气"
            tone.append("直说哪里过界，说完停手，不回骂。")
        elif heat >= .18:
            emotion = "不悦"
            tone.append("简短讲清理由，别阴阳怪气。")
        elif signal == "disagreement":
            emotion = "认真"
            tone.append("就论点反驳或修正，别质疑动机。")
        elif signal == "tease" and familiar >= KNOWN and style != "plain":
            emotion, sticker = "被逗乐", "无语"
            tone.append("接梗就好，别变成人身评价。")
        elif joy >= .24:
            emotion = "愉快"
            sticker = "得意" if familiar >= KNOWN and style == "playful" else "会心一笑"
        elif phase == "late":
            emotion, sticker = "困倦", "困"
        else:
            emotion = "平静"
    return dict(available=phase != "sleep", activity=activity, tone="".join(tone),
                emotion=emotion, mood=mood, familiarity=round(familiar, 4),
                sticker="" if style == "plain" else sticker, address=address)


def feeling(db: sqlite3.Connection, rooms, now: int) -> dict:
    """The strongest feeling people in these groups left her with lately. Names nobody."""
    _schema(db)
    best = (0, 0, '')
    for room, *row in db.execute(
            """SELECT room,stamp,familiar,joy,heat,signal,address,style
               FROM rhythm_person WHERE stamp>? AND stamp<=?""",
            (now - 10800, now)).fetchall():
        if room not in rooms:
            continue
        stamp, _, joy, heat, signal, _, style = _person_at(row, now)
        rank, kind = ((6, 'angry') if heat >= .7 else (5, 'upset') if heat >= .18
                      else (3, 'touched') if signal in ('apology', 'boundary')
                      else (2, 'serious') if signal == 'disagreement'
                      else (4, 'amused') if signal == 'tease' and style != 'plain'
                      else (4, 'happy') if signal and joy >= .24 else (0, ''))
        best = max(best, (rank, stamp, kind))
    ambient = _mood(db, now)[1]
    return dict(kind=best[2], mood='low' if ambient <= -.09 else 'bright' if ambient >= .07 else '')
