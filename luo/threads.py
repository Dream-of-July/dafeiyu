"""Bounded, room-local grouping. Only speaker codes enter the projection."""
import json

from . import memory, turns
from .timeline import channel, key


def group(history, current, names=None):
    now = current['ts']
    rows = sorted((x for x in history if now-1800 <= x['ts'] <= now and not x.get('withdrawn')),
                  key=lambda x:(x['ts'],x['seq']))[-40:]
    active = []
    for row in [*rows, current]:
        active = [t for t in active if row['ts']-t['last'] <= 480]
        prior = sorted(((x,t) for t in active for x in t['lines']),
                       key=lambda pair:(pair[0]['ts'],pair[0]['seq']),reverse=True)
        mentions = list(row.get('mentions',()))
        for code,name in (names or {}).items():
            if name and turns.called(row['body'],name) and code not in mentions:
                mentions.append(code)
        target = row.get('reply_to')
        reason = 'quote'
        match = next((t for x,t in prior if x['mid']==target),None)
        if not match:
            reason = 'mention'
            match = next((t for x,t in prior if x['speaker'] in mentions),None)
        if not match:
            reason = 'same speaker'
            match = next((t for x,t in prior if x['speaker']==row['speaker']
                          and row['ts']-x['ts']<=90),None)
        words = turns.overlap(row['body'])
        if not match:
            reason = 'overlap'
            def score(t):
                return max(len(words & x['words']) for x in t['lines'][-6:])
            match = max(active,key=score,default=None)
            if match and score(match)<2:
                match = None
        if not match:
            reason = 'new'
            match = dict(id='t'+str(row['seq']),first=row['ts'],participants=[],lines=[])
        else:
            active.remove(match)
        if row['speaker'] not in match['participants']:
            match['participants'].append(row['speaker'])
        match['last'] = row['ts']
        item = dict(row,words=words,mentions=mentions)
        if target:
            item['reply'] = next((x['speaker'] for x,t in prior if x['mid']==target),'?')
        match['lines'].append(item)
        active.insert(0,match)
    recent = match['lines'][:-1][-8:]
    for t in active:
        t['count'] = len(t['lines'])
        t['lines'] = t['lines'][-6:]
        for x in t['lines']:
            x.pop('words')
    for x in recent:
        x.pop('words',None)
    return dict(current=match['id'],reason=reason,threads=active[:5],recent=recent)


def project(result, now):
    def age(ts):
        delta = now-ts
        return f'-{delta//60}m' if delta>=60 else f'-{delta}s'

    def markers(x):
        return {**({'reply':x['reply']} if 'reply' in x else {}),
                **({'@':x['mentions'][:4]} if x['mentions'] else {})}

    def line(x):
        return dict(memory.projection(x),at=age(x['ts']),**markers(x))

    focus,*rest = result['threads']
    info = dict(current=focus['id'],reason=result['reason'],**markers(focus['lines'][-1]),
                participants=focus['participants'],others=[
                    dict(id=t['id'],participants=t['participants'],last=age(t['last']),
                         lines=[line(x) for x in t['lines'][-2:]]) for t in rest])
    view = dict(recent=[line(x) for x in result['recent']],threads=info)
    # Count escaped JSON too. Reduce previews before discarding any thread.
    for limit in (340,160,96,64,32,16):
        for x in view['recent']:
            x['said'] = x['said'][:limit]
        for t in info['others']:
            for x in t['lines']:
                x['said'] = x['said'][:min(limit,72)]
        if len(json.dumps(view,ensure_ascii=False))<=2600:
            return view
    while len(json.dumps(view,ensure_ascii=False))>2600:
        if info['others']:
            info['others'].pop()
        else:
            view['recent'].pop(0)
    return view


def context(db, room, now, message, peer, bot, name, timeline):
    # Current text is already in the main payload. Keep routing's 24-row window independent.
    rows = memory.rows(db,'''SELECT l.seq,l.mid,l.speaker,l.ts,l.body,n.trigger AS reply_to
        FROM lines l LEFT JOIN notes n ON l.side='self' AND n.room=l.room AND n.strand=l.strand AND n.mid=l.mid
        WHERE l.room=? AND l.ts BETWEEN ? AND ? ORDER BY l.ts DESC,l.seq DESC LIMIT 41''',
        room,now-1800,now)
    current = next(x for x in rows if x['mid']==message['id'])
    # A merged turn stores its continuation rows after the trigger at the same timestamp.
    rows = [x for x in rows if x['seq'] < current['seq']]
    codes = {x['speaker'][1:] for x in rows if x['speaker'].startswith('p')}
    names = {'self':name}
    users = {bot:'self'}
    if codes:
        display = memory.first(db,"SELECT 1 FROM sqlite_master WHERE type='table' AND name='display_names'")
        join = 'LEFT JOIN display_names d ON d.room=h.room AND d.uid=h.user' if display else ''
        for uid,ident,label in db.execute(f"""SELECT h.user,h.id,{'d.name' if display else 'NULL'}
                FROM handles h {join} WHERE h.room=? AND h.id IN ({','.join('?' for _ in codes)})""",
                (room,*codes)):
            users[uid] = 'p'+str(ident)
            if label:
                names[users[uid]] = label
    if timeline:
        rows = [x for x in rows if not timeline.withdrawn(room,None,x['mid'])]
        scope = channel(room,None)
        refs = {key(scope,x['mid']):x['mid'] for x in rows}
        speakers = {key(scope,u):code for u,code in users.items()}
        if hasattr(timeline,'rows'):
            with timeline.lock:
                for x in rows:
                    for part in timeline.rows.get(key(scope,x['mid']),{}).get('parts',()):
                        if part['kind']=='reply':
                            x['reply_to'] = refs.get(part.get('ref'))
                        if part['kind']=='at' and part.get('who') in speakers:
                            x.setdefault('mentions',[]).append(speakers[part['who']])
    current.update(speaker=peer,body=message['text'],reply_to=message['reply_to'],
                   mentions=[users.get(u,'?') for u in message['mentions']])
    return project(group(rows,current,names),now)
