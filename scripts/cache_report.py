"""Read the chat ledger without migrating it. Usage: cache_report.py meter.sqlite --hours 24"""
import argparse
from contextlib import closing
from pathlib import Path
import sqlite3
import time


def report(db, hours):
    tables = {name for name, in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    joins = ''
    kind, read = "'other'", '0'
    if 'ops_cache_calls' in tables:
        joins += ' LEFT JOIN ops_cache_calls c ON c.op=o.rowid AND c.ts=o.ts'
        kind = "coalesce(c.kind,'other')"
    if 'ops_cached' in tables:
        joins += ' LEFT JOIN ops_cached r ON r.op=o.rowid'
        read = 'min(coalesce(r.cached,0),coalesce(o.prompt,0))'
    now = int(time.time())
    rows = db.execute(f"""SELECT {kind}, count(*), sum(coalesce(o.prompt,0)), sum({read})
                         FROM ops o {joins} WHERE o.ts BETWEEN ? AND ?
                         GROUP BY 1 ORDER BY 1""", (now-hours*3600, now))
    print(f"{'kind':<14} {'calls':>8} {'prompt':>12} {'missed':>12} {'hit':>8}")
    for label, calls, prompt, cached in rows:
        rate = cached/prompt if prompt else 0
        print(f"{label:<14} {calls:8} {prompt:12} {prompt-cached:12} {rate:8.2%}")


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('file', type=Path)
    parser.add_argument('--hours', type=int, default=24)
    args = parser.parse_args()
    if args.hours <= 0:
        parser.error('--hours must be positive')
    with closing(sqlite3.connect(args.file.resolve().as_uri()+'?mode=ro', uri=True)) as db:
        report(db, args.hours)
