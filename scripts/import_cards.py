"""Preview or import a JSON array of {room, uid, card} objects into one chat store."""

import argparse
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from luo import cards


def _load(file):
    rows = json.loads(file.read_text(encoding="utf-8"))
    if type(rows) is not list:
        raise ValueError("invalid import file")
    seen = set()
    for row in rows:
        if type(row) is not dict or row.keys() != {"room", "uid", "card"}:
            raise ValueError("invalid import row")
        key = (cards._id(row["room"]), cards._id(row["uid"]))
        if key in seen:
            raise ValueError("duplicate card")
        seen.add(key)
    return rows


def _count(db, rows, apply):
    if apply:
        with db:
            db.execute("BEGIN IMMEDIATE")
            cards.init(db)
            return sum(cards.seed(db, row["room"], row["uid"], row["card"]) for row in rows)
    now = time.time()
    db.execute("BEGIN")
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='people_cards'").fetchone():
        return sum(bool(cards._seed_plan(db, row["room"], row["uid"], row["card"], now))
                   for row in rows)
    # With no card tables, preview the same validation against an empty card store.
    with closing(sqlite3.connect(":memory:")) as empty:
        cards.init(empty)
        return sum(bool(cards._seed_plan(empty, row["room"], row["uid"], row["card"], now))
                   for row in rows)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--home", required=True, type=Path, help="directory containing one chat-*.sqlite")
    parser.add_argument("--file", required=True, type=Path, help="JSON array of room, uid and card objects")
    parser.add_argument("--apply", action="store_true", help="write the cards (default: read-only preview)")
    args = parser.parse_args()
    try:
        stores = [path for path in args.home.glob("chat-*.sqlite") if path.is_file() and not path.is_symlink()]
        if len(stores) != 1:
            parser.exit(1, "Expected one existing chat SQLite store in --home.\n")
        rows = _load(args.file)
        mode = "rw" if args.apply else "ro"
        with closing(sqlite3.connect(stores[0].resolve().as_uri() + "?mode=" + mode, uri=True)) as db:
            changed = _count(db, rows, args.apply)
    except (OSError, sqlite3.Error, ValueError, OverflowError, RecursionError):
        parser.exit(1, "Card import failed. Check the store and JSON format.\n")
    print(json.dumps({"mode": "apply" if args.apply else "preview",
                      "changed": changed, "unchanged": len(rows) - changed}))


if __name__ == "__main__":
    main()
