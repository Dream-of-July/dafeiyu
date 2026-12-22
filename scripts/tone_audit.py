"""Replay group replies locally. Only aggregate detector results leave this script."""
import argparse
from collections import Counter
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import sys

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from luo import tone


def audit(db, limit):
    tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    medians = dict(db.execute('SELECT room,median FROM style_samples')) if 'style_samples' in tables else {}
    counts = Counter()
    total = flagged = 0
    for room,mid,text,route in db.execute("""SELECT room,mid,body,kind FROM lines
            WHERE side='self' ORDER BY ts DESC,seq DESC LIMIT ?""",(limit,)):
        ctx = dict(route=route)
        if 'notes' in tables:
            source = db.execute("""SELECT l.body FROM notes n JOIN lines l
                ON l.room=n.room AND l.mid=n.trigger AND l.side='human'
                WHERE n.room=? AND n.mid=?""",(room,mid)).fetchone()
            if source:
                ctx.update(direct_text=source[0],original_count=source[0].count('[原图'),
                           group_style={'中位字数':medians.get(room,0)})
        reasons = tone.check(text,ctx)
        counts.update(reasons)
        total += 1
        flagged += bool(reasons)
    return dict(counts=counts,flagged_share=flagged/total if total else 0)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('db',type=Path)
    parser.add_argument('-n','--last',type=int,default=100)
    args = parser.parse_args()
    if args.last<1:
        parser.error('N must be positive')
    with closing(sqlite3.connect(args.db.resolve().as_uri()+'?mode=ro',uri=True)) as db:
        print(json.dumps(audit(db,args.last),ensure_ascii=False))
