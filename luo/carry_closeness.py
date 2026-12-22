"""Carry the frozen affinity scores into the chat database once at startup."""

import json
import logging

from . import emoji_library, rhythm


def _mapped(entry):
    score = entry.get('score') if isinstance(entry, dict) else None
    if type(score) not in (int, float) or not 0 < score <= 100:
        return 0.
    # One piece per old level, so that nobody lands in another level. The lower ends
    # sit a little above rhythm.KNOWN and rhythm.CLOSE, because familiarity decays.
    if score < 20:
        return .34 * (score / 20)
    if score < 50:
        return .42 + .17 * ((score - 20) / 30)
    return .66 + .24 * ((score - 50) / 50)


def _members(db, path, bot, rooms):
    members = {(room, uid) for room, uid in db.execute('''
        SELECT room,user FROM handles UNION SELECT room,member FROM rhythm_person''') if room in rooms}
    try:
        roster = emoji_library._load(path.with_name('roster.json'))
        if roster['bot'] == bot:
            members.update([(room, uid) for room, info in roster['rooms'].items() if room in rooms
                            for uid in info.get('members') or ()])
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        pass  # Whoever is only named there keeps the old score until it can be read.
    return members


def _carry(db, path, bot, owner, rooms, scores, now):
    """Return the people whose old score is dealt with. The others are in none of the groups."""
    with db:
        db.execute('BEGIN IMMEDIATE')
        db.execute('''CREATE TABLE IF NOT EXISTS closeness_carry(
            bot TEXT NOT NULL, owner TEXT NOT NULL, member TEXT NOT NULL, PRIMARY KEY(bot,owner,member))''')
        before = {row[0] for row in db.execute('SELECT member FROM closeness_carry WHERE bot=? AND owner=?', (bot, owner))}
        rhythm._schema(db)
        done = {uid for uid, mapped in scores.items() if uid == bot or not mapped}
        for room, uid in _members(db, path, bot, rooms):
            if uid == bot or uid in before or not (mapped := scores.get(uid)):
                continue
            done.add(uid)
            _, familiar, joy, heat, signal, _, _ = rhythm._person(db, room, uid, now)
            if mapped <= familiar:
                continue
            db.execute('''INSERT INTO rhythm_person(room,member,stamp,familiar,joy,heat,signal)
                VALUES(?,?,?,?,?,?,?) ON CONFLICT(room,member) DO UPDATE SET
                stamp=excluded.stamp, familiar=excluded.familiar, joy=excluded.joy,
                heat=excluded.heat, signal=excluded.signal''', (room, uid, now, mapped, joy, heat, signal))
        # Commit the markers with the rows. A retry after a failed file write must
        # leave the original timestamps in place so familiarity keeps decaying.
        db.executemany('INSERT OR IGNORE INTO closeness_carry VALUES(?,?,?)', [(bot, owner, uid) for uid in done])
    return done | before


def _stamp(path):
    state = path.lstat()
    return state.st_ino, state.st_ctime_ns, state.st_size


def run(db, home, bot, owner, rooms, now):
    """Run on an idle chat connection before the private binding is pinned."""
    path = home/'directory'/'relationships.json'
    try:
        try:
            stamp = _stamp(path)
            doc = emoji_library._load(path)
        except FileNotFoundError:
            return
        if doc.get('bot') != bot or doc.get('owner') != owner:
            return
        scores = doc.get('affinity', {})
        if scores == {}:
            return
        done = _carry(db, path, bot, owner, set(rooms), {uid: _mapped(entry) for uid, entry in scores.items()}, now)
        if _stamp(path) != stamp:
            raise ValueError('relationship file changed during carry-over')
        doc['affinity'] = {uid: entry for uid, entry in scores.items() if uid not in done}
        if doc['affinity']:
            logging.getLogger(__name__).warning('有 %d 人不在现在的群里，旧分数先留着，下次启动再看。', len(doc['affinity']))
        if len(doc['affinity']) == len(scores):
            return
        emoji_library._write(path, json.dumps(doc).encode('utf-8'))
    except Exception:
        logging.getLogger(__name__).warning('亲密度迁移未完成，下次启动时重试。')
