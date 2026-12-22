"""Review or import aliases into the single account store in a data directory."""

import argparse
from collections import defaultdict
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import sys

if __package__ in (None, ''):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from luo import names


def _read(path):
    entries = json.loads(path.read_text(encoding='utf-8'))
    if not isinstance(entries, list):
        raise ValueError
    proposed, preferred = defaultdict(dict), {}
    for number, entry in enumerate(entries, 1):
        if not isinstance(entry, dict):
            raise ValueError
        room, uid = entry.get('room'), entry.get('uid')
        aliases, label = entry.get('aliases'), entry.get('preferred', '')
        if (not all(isinstance(x, str) and x.strip() for x in (room, uid))
                or not isinstance(label, str) or not isinstance(aliases, list)
                or not all(isinstance(x, str) for x in aliases)):
            raise ValueError
        proposed[(room, uid)].update({a.strip(): (number, i) for i, a in enumerate(aliases, 1) if a.strip()})
        if label.strip():
            preferred[(room, uid)] = label.strip()
            proposed[(room, uid)].setdefault(label.strip(), (number, 0))
    return entries, proposed, preferred


def _import(db, entries, proposed, preferred, apply):
    old_preferred = {}
    bound, locations = defaultdict(set), defaultdict(set)
    rooms = sorted({room for room, _ in proposed})
    if db.execute("SELECT 1 FROM sqlite_master WHERE name='aliases' AND type='table'").fetchone():
        for room in rooms:
            for uid, alias, label in db.execute('SELECT uid,alias,preferred FROM aliases WHERE room=?', (room,)):
                if label:
                    old_preferred[room, uid] = label
                bound[room, names._alias_key(alias)].add(uid)
    stored = set(bound)
    for (room, uid), aliases in proposed.items():
        for alias, position in aliases.items():
            key = room, names._alias_key(alias)
            bound[key].add(uid)
            locations[key].add(position)
    conflicts = {key for key in locations if len(bound[key]) > 1}
    accepted = 0
    for (room, uid), aliases in proposed.items():
        good = [alias for alias in aliases if (room, names._alias_key(alias)) not in conflicts]
        accepted += len(good)
        if apply and good:
            label = preferred.get((room, uid))
            names._add_aliases(db, room, uid, good,
                               label if label in good else old_preferred.get((room, uid), ''), 'seed')
            if label in good:
                db.execute('UPDATE aliases SET preferred=? WHERE room=? AND uid=?', (label, room, uid))
    return dict(entries=len(entries), accepted=accepted, skipped=sum(len(locations[k]) for k in conflicts),
                applied=apply, conflicts=[dict(input=sorted(locations[k]), existing=k in stored)
                                          for k in sorted(conflicts, key=lambda k: min(locations[k]))])


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--home', required=True, type=Path)
    parser.add_argument('--file', required=True, type=Path)
    parser.add_argument('--apply', action='store_true')
    args = parser.parse_args(argv)
    stores = [p for p in args.home.glob('chat-*.sqlite') if p.is_file() and not p.is_symlink()]
    if len(stores) != 1:
        parser.error('expected exactly one chat-*.sqlite store in --home')
    try:
        entries, proposed, preferred = _read(args.file)
    except (OSError, ValueError):
        parser.error('could not read a valid alias import array')
    mode = 'rw' if args.apply else 'ro'
    try:
        with closing(sqlite3.connect(stores[0].resolve().as_uri() + '?mode=' + mode, uri=True)) as db, db:
            if args.apply:
                db.execute('BEGIN IMMEDIATE')
                names.init(db)
            result = _import(db, entries, proposed, preferred, args.apply)
    except sqlite3.Error:
        parser.error('could not access the account store or apply aliases')
    # Conflict locations are [record, alias] offsets (one-based; zero is preferred).
    print(json.dumps(result, ensure_ascii=False))


if __name__ == '__main__':
    main()
