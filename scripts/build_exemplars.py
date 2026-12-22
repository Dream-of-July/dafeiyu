"""Extract anonymous pairs from a standalone, read-only MaiBot snapshot."""
import argparse
from collections import OrderedDict
from contextlib import closing
import json
import os
from pathlib import Path
import re
import sqlite3
import tempfile

_SKIP = re.compile(
    r'[@＠\[\]【】]|://|www\.|[a-z0-9-]+\.[a-z]{2,}(?![a-z])|CQ:|'
    r'好感度|分数|等级|排行|查|搜|画好|在画|生成|工具|记忆|链接|看不到|加载|刷出|'
    r'白饭|米饭|尾巴|头鳍|女仆|抱抱|亲亲|么么|宝宝|贴贴', re.I)


def _clean(text):
    if not isinstance(text, str):
        return ''
    text = text.strip()
    if not text.isprintable() or text.isnumeric() or _SKIP.search(text):
        return ''
    return text


def extract(db, days):
    columns = {row[1] for row in db.execute('PRAGMA table_info(mai_messages)')}
    ref = 'message_id' if 'message_id' in columns else 'id'
    order = 'id' if 'id' in columns else 'rowid'
    scope = "AND (scope IS NULL OR scope='group')" if 'scope' in columns else ''
    # Some snapshots use SQLite DATETIME strings and a separate message id.
    messages = f"""WITH messages AS NOT MATERIALIZED (
        SELECT account_id,group_id,user_id,{order} AS seq,{ref} AS mid,reply_to,
            CASE WHEN typeof(timestamp) IN ('integer','real') THEN timestamp
                 ELSE unixepoch(timestamp) END AS ts,
            processed_plain_text AS body,is_emoji OR is_picture OR is_command OR is_notify AS excluded
        FROM mai_messages WHERE group_id IS NOT NULL AND trim(group_id) NOT IN ('','0') {scope})"""
    # Anchor to the snapshot's last group reply, not the operator's clock.
    last = db.execute(messages+' SELECT max(ts) FROM messages WHERE user_id=account_id').fetchone()[0]
    if last is None:
        return []
    start = last - days*86400
    rows = db.execute(messages+""" SELECT m.account_id,m.group_id,m.user_id=m.account_id,m.ts,m.body,
            m.excluded,q.mid,q.body,q.excluded
        FROM messages m LEFT JOIN messages q ON q.mid=m.reply_to AND q.group_id=m.group_id
            AND q.account_id=m.account_id AND q.user_id<>q.account_id AND q.ts<=m.ts
        WHERE m.ts BETWEEN ? AND ? ORDER BY m.ts,m.seq""", (start-120,last))
    previous, pairs = {}, OrderedDict()
    for account, room, own, stamp, text, excluded, ref, quoted, blocked in rows:
        if own == 0:
            previous[account,room] = (stamp, '' if excluded else _clean(text)[:80])
            continue
        if not own or excluded or stamp < start:
            continue
        answer = _clean(text)
        if not 2 <= len(answer) <= 40:
            continue
        if ref is not None:
            question = '' if blocked else _clean(quoted)[:80]
        else:
            when, question = previous.get((account,room), (0, ''))
            if stamp-when > 120:
                continue
        if question:
            pairs.pop(answer, None)
            pairs[answer] = question
            if len(pairs) > 6000:
                pairs.popitem(last=False)
    return [dict(q=q, a=a) for a,q in reversed(pairs.items())]


def build(snapshot, output, days=30):
    if days < 1 or snapshot.resolve() == output.resolve():
        raise ValueError()
    with closing(sqlite3.connect(snapshot.resolve().as_uri()+'?mode=ro&immutable=1',uri=True)) as db:
        items = extract(db, days)
    with tempfile.NamedTemporaryFile(dir=output.parent, delete=False) as tmp:
        try:
            os.fchmod(tmp.fileno(), 0o600)
            tmp.write(json.dumps(dict(v=1,items=items), ensure_ascii=False, separators=(',',':')).encode())
            tmp.flush()
            os.fsync(tmp.fileno())
            os.replace(tmp.name, output)
        finally:
            Path(tmp.name).unlink(missing_ok=True)
    return len(items)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('snapshot',type=Path)
    parser.add_argument('output',type=Path)
    parser.add_argument('--days',type=int,default=30)
    args = parser.parse_args()
    try:
        count = build(args.snapshot, args.output, args.days)
    except (sqlite3.Error, OSError, ValueError, TypeError, OverflowError):
        print(json.dumps(dict(errors=1)))
        raise SystemExit(1)
    print(json.dumps(dict(items=count)))
