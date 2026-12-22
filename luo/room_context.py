"""Local room summary. Model-facing context contains only codes mapped here, dates and counts."""
from datetime import datetime
import json
import os
from pathlib import Path
import re
import sqlite3
from zoneinfo import ZoneInfo

from . import group_memory
from .autowire import _private_file, _unique
from .memory import rows

NAME = 'room-context.json'
SHAPES = {'tiny_reaction':'简短回应','short_flat':'短句平叙','asks_back':'反问或追问',
          'own_stance_fact':'表达观点或事实','continues_thread':'延续话题',
          'refusal':'拒绝','teases_back':'接梗打趣','longer_answer':'较长回答'}


def _style(db,room,now):
    try:
        path = next((r[2] for r in db.execute('PRAGMA database_list') if r[1]=='main'), '')
        if not path:
            return None
        bot = db.execute('SELECT bot FROM owner WHERE id=1').fetchone()[0]
        if Path(path).name != 'chat-'+bot+'.sqlite':
            return None
        fd = os.open(Path(path).parent,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
        try:
            doc = json.loads(_private_file(fd,NAME,16384),object_pairs_hook=_unique)
        finally:
            os.close(fd)
        if doc['v']!=1 or not re.fullmatch('[a-f0-9]{32}',doc['salt']):
            return None
        row = doc['rooms'][group_memory.key(doc['salt'],bot,room)]
        counts, stamp = row['counts'], row['ts']
        if not (type(stamp) is int and 0<stamp<=now and isinstance(counts,dict) and
                all(k in SHAPES and type(n) is int and 0<=n<=100000 for k,n in counts.items())):
            return None
        total=sum(counts.values())
        if not total:
            return None
        top=sorted((k for k in counts if counts[k]),key=lambda k:-counts[k])[:3]
        return total, {SHAPES[k]:counts[k] for k in top}, stamp
    except (AttributeError, KeyError, TypeError, ValueError, OSError, sqlite3.Error, RecursionError):
        return None


def _snapshot(db,room,now,timezone,peer=None):
    zone=ZoneInfo(timezone)
    start=int(datetime.fromtimestamp(now,zone).replace(hour=0,minute=0,second=0,microsecond=0).timestamp())
    today=db.execute("""SELECT sum(side='human'),sum(side='self'),
                         count(DISTINCT CASE WHEN side='human' THEN speaker END),max(ts)
                         FROM lines WHERE room=? AND ts BETWEEN ? AND ?""",(room,start,now)).fetchone()
    args=[room,now-14*86400,now,now]
    where=''
    if peer is not None:
        where=' AND n.peer=?'
        args.append(peer)
    # A later note on the same topic supersedes its previous pending state.
    pending=rows(db,"""SELECT n.topic,n.pending,n.ts FROM notes n
        WHERE n.room=? AND n.ts BETWEEN ? AND ? AND n.pending<>'' AND n.peer<>''
        AND NOT EXISTS(SELECT 1 FROM notes m WHERE m.room=n.room AND m.strand=n.strand
            AND m.topic=n.topic AND m.ts<=? AND (m.ts>n.ts OR (m.ts=n.ts AND m.seq>n.seq)))"""
        +where+" ORDER BY n.ts DESC,n.seq DESC LIMIT 3",*args)
    return today,pending,_style(db,room,now),zone


def context(db,room,peer,now,timezone):
    """No text from archived or current messages is sent to the model here."""
    if not isinstance(peer,str) or not re.fullmatch(r'p[1-9][0-9]{0,18}',peer):
        peer=''
    today,pending,style,zone=_snapshot(db,room,now,timezone,peer)
    result={}
    if today[3]:
        result['本群今日已有记录']={'群友消息':today[0],'发言人数':today[2],'大肥鱼消息':today[1]}
    if style and style[0]>=10 and now-style[2]<=60*86400:
        result['本群旧版回复样本']={'总条数':style[0],'常见形式计数':style[1]}
    old=group_memory._read(db,room,peer,now)
    if old and old[0]['answered'] and now-old[0]['last']<=60*86400:
        result['本群历史互动']={'旧版有对应回复的发言条数':old[0]['answered']}
    if pending:
        # Never promote untrusted note text into instructions or another person's context.
        result['这位群友有待续记录']=[{'日期':datetime.fromtimestamp(p['ts'],zone).strftime('%m-%d'),
            '类别':next((v for v in group_memory.LABELS.values() if v in (p['topic'] or '')),'未分类')}
            for p in pending[:2]]
    return result


def digest(db,room,now,timezone):
    today,pending,style,zone=_snapshot(db,room,now,timezone)
    result=[]
    if today[3]:
        result.append(dict(title='今日群聊记录',
            text=f'群友 {today[0]} 条，共 {today[2]} 人发言。大肥鱼 {today[1]} 条。',ts=today[3]))
    if pending:
        from .member_details import _text
        for item in pending:
            text=' · '.join(_text(item[k],45) for k in ('topic','pending') if item[k])
            result.append(dict(title='回复记录 · 当时待续',text=text,ts=item['ts']))
    if style:
        total,top,stamp=style
        label='，'.join(f'{k} {v} 条' for k,v in top.items())
        suffix='，样本较少' if total<10 else ''
        result.append(dict(title='旧版群聊节奏',text=f'共 {total} 条样本{suffix}。{label}。',ts=stamp))
    return result
