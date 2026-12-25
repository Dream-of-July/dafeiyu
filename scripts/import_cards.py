"""Preview or import a JSON array into one chat store.

A row is {room, uid, card} for a person, or {room, day, did, mark, mark_ts} for a diary page."""

import argparse
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from luo import cards


def _load(file):
    rows = json.loads(file.read_text(encoding="utf-8"))
    if type(rows) is not list:
        raise ValueError("invalid import file")
    seen = set()
    for row in rows:
        if type(row) is not dict or row.keys() not in ({"room", "uid", "card"}, {"room", "day", "did", "mark", "mark_ts"}):
            raise ValueError("invalid import row")
        key = (cards._id(row["room"]), "day" in row, cards._id(row.get("uid") or row.get("day")))
        if key in seen:
            raise ValueError("duplicate card")
        seen.add(key)
    return rows


def _seed(db, row):
    if "day" in row:
        return cards.seed_day(db, row["room"], row["day"], row["did"], row["mark"], row["mark_ts"])
    return cards.seed(db, row["room"], row["uid"], row["card"])


def _count(db, rows, apply):
    if apply:
        with db:
            db.execute("BEGIN IMMEDIATE")
            cards.init(db)
            return sum(_seed(db, row) for row in rows)
    # The preview does the whole import in a copy that is thrown away. The store stays as it is.
    with closing(sqlite3.connect(":memory:")) as copy:
        cards.init(copy)
        for table, in db.execute("""SELECT name FROM sqlite_master WHERE type='table' AND name IN (
                'people_cards','card_field_state','card_tombstones','person_forgotten','self_diary','diary_marks')""").fetchall():
            columns = [row[1:3] for row in db.execute(f"PRAGMA table_info({table})")]
            names = [row[1] for row in db.execute(f"PRAGMA table_info({table})")]
            copy.executemany(f"""INSERT INTO {table}({','.join(f'"{name}"' for name in names)})
                                 VALUES({','.join('?' * len(names))})""",
                             db.execute(f"""SELECT {','.join(f'"{name}"' for name in names)} FROM {table}"""))
        return sum(_seed(copy, row) for row in rows)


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
