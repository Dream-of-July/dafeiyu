"""What she thought before one reply, for the owner to read in the workbench.

Two things are kept: the few words she writes herself before she answers, and the chain of
thought of a model that hands it out. Neither is ever put into a later prompt.
"""
from collections import deque
import json
import re
import secrets
import sqlite3
import time

KEEP = 14*86400
LONGEST = 12000
_THINK = re.compile(r'<think>(.*?)</think>', re.I | re.S)


def _text(value):
    """Plain words from a string or a list of blocks."""
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        return '\n'.join(filter(None, (_text(x.get('text') or x.get('thinking') or '') for x in value
                                       if isinstance(x, dict))))
    return ''


def _safe(text, key):
    # Check the whole thought before the display limit can cut a credential in two.
    if key and (key in text or key in text.replace('\n', '')):
        return ''
    try:
        text.encode('utf-8')
    except UnicodeError:
        return ''
    return text[:LONGEST]


def _has_think_wrapper(text):
    if not _THINK.search(text):
        return False
    try:
        json.loads(text)
    except (ValueError, RecursionError):
        return True
    return False


def chain(message, key=''):
    """The chain of thought in one chat answer. Keep in step with musing() in web/profile_gateway.mjs."""
    if not isinstance(message, dict):
        return ''
    found = next(filter(None, (_text(message.get(key)).strip()
                               for key in ('reasoning_content', 'reasoning', 'reasoning_details'))), '')
    content = message.get('content')
    if not found and isinstance(content, str) and _has_think_wrapper(content):
        found = '\n'.join(x.strip() for x in _THINK.findall(content)).strip()
    return _safe(found, key)


def claude(blocks, key=''):
    return _safe(_text([b for b in blocks if isinstance(b, dict) and b.get('type') == 'thinking']).strip(), key)


def responses(output, key=''):
    """The words of reasoning items. OpenAI itself leaves them empty unless a summary was asked for."""
    items = [x for x in output if isinstance(x, dict) and x.get('type') == 'reasoning']
    return _safe('\n'.join(filter(None, (_text(x.get('content')) or _text(x.get('summary')) for x in items))).strip(), key)


# An answer stays a plain dict, because many readers accept nothing else. The chain waits here,
# found by the very object it came with, through whatever pool or thread hands that on.
_recent = deque(maxlen=64)


def keep(answer, thoughts):
    if thoughts:
        _recent.append((answer, thoughts))
    return answer


def chain_of(answer):
    return next((thoughts for known, thoughts in reversed(list(_recent)) if known is answer), '')


def note(raw, names=None):
    """What to keep of one answer, or None. Codes that stand for people are read as their names."""
    if not isinstance(raw, dict):
        return None
    def plain(value, size):
        if not isinstance(value, str):
            return ''
        if names:
            value = re.sub(r'(?<![A-Za-z0-9])p[0-9]+(?![A-Za-z0-9])', lambda m: names.get(m[0]) or m[0], value)
        return value.strip()[:size]
    ideas = raw.get('ideas')
    ideas = [plain(x, 200) for x in ideas[:3]] if isinstance(ideas, list) else []
    result = dict(see=plain(raw.get('see'), 400), ideas=list(filter(None, ideas)),
                  chain=plain(chain_of(raw), LONGEST))
    return result if any(result.values()) else None


def init(db, now=None):
    db.execute("""CREATE TABLE IF NOT EXISTS musings(
        id INTEGER PRIMARY KEY, scope TEXT, mid TEXT, ts INTEGER, body TEXT, UNIQUE(scope,mid))""")
    db.execute('CREATE INDEX IF NOT EXISTS musings_time ON musings(ts)')
    if now is not None:
        prune(db, now)


def ready(db):
    return bool(db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='musings'").fetchone())


def prune(db, now):
    try:
        if ready(db):
            db.execute('DELETE FROM musings WHERE ts<?', (now-KEEP,))
    except sqlite3.Error:
        pass  # Optional history must not break processing incoming messages.


def save(db, scope, mid, now, kept):
    """Called inside the caller's transaction."""
    db.execute('DELETE FROM musings WHERE ts<?', (now-KEEP,))
    if kept:
        # A cached workbench id must not start pointing at another thought after erasure.
        ident = secrets.randbits(52) + 1
        db.execute('''INSERT INTO musings(id,scope,mid,ts,body) VALUES(?,?,?,?,?)
                      ON CONFLICT(scope,mid) DO UPDATE SET id=excluded.id,ts=excluded.ts,body=excluded.body''',
                   (ident, scope, mid, now, json.dumps(kept, ensure_ascii=False)))


def ids(db, scope, mids, *, now=None):
    mids = [*dict.fromkeys(mids)]
    if not mids or not ready(db):
        return {}
    now = time.time() if now is None else now
    return dict(db.execute(f"SELECT mid,id FROM musings WHERE scope=? AND ts>=? AND mid IN ({','.join('?'*len(mids))})",
                           (scope, now-KEEP, *mids)))


def read(db, scope, ident, *, now=None):
    now = time.time() if now is None else now
    row = ready(db) and db.execute('SELECT body FROM musings WHERE scope=? AND id=? AND ts>=?', (scope, ident, now-KEEP)).fetchone()
    return json.loads(row[0]) if row else None


def erase(db, scope, since=0, until=None):
    """A withdrawn message may be quoted in every thought that came after it."""
    if ready(db):
        db.execute('DELETE FROM musings WHERE scope=? AND ts>=? AND (? IS NULL OR ts<=?)', (scope, since, until, until))
