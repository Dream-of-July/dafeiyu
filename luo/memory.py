"""Single account SQLite store. A published turn is a receipt, never a draft."""
import json
import re
import sqlite3
from . import musing, names, other_ai
from .turns import norm, overlap, overlap_count


def rows(db, sql, *args):
    return list(_rows(db, sql, *args))


def _rows(db, sql, *args):
    cur = db.execute(sql, args)
    keys = [c[0] for c in cur.description]
    for row in cur:
        yield dict(zip(keys,row))


def first(db, sql, *args):
    result = rows(db,sql,*args)
    return result[0] if result else {}


def init(db: sqlite3.Connection, bot: str):
    for stmt in [
        'CREATE TABLE IF NOT EXISTS owner(id INTEGER PRIMARY KEY CHECK (id=1),bot TEXT NOT NULL)',
        '''CREATE TABLE IF NOT EXISTS lines(
            seq INTEGER PRIMARY KEY, room TEXT, mid TEXT, speaker TEXT, body TEXT,
            ts INTEGER, strand TEXT, side TEXT, kind TEXT, UNIQUE(room,mid))''',
        'CREATE INDEX IF NOT EXISTS ix_time ON lines(room,ts DESC,seq DESC)',
        'CREATE INDEX IF NOT EXISTS ix_line_room ON lines(room)',
        "CREATE INDEX IF NOT EXISTS ix_human_speaker ON lines(room,speaker,ts DESC,seq DESC) WHERE side='human'",
        "CREATE INDEX IF NOT EXISTS ix_self_seen ON lines(room,seq) WHERE side='self' AND kind<>'history'",
        "CREATE INDEX IF NOT EXISTS ix_direct_peer ON lines(room,speaker,seq DESC) WHERE kind IN ('direct','poke')",
        'CREATE INDEX IF NOT EXISTS ix_flow ON lines(room,strand,seq DESC)',
        '''CREATE TABLE IF NOT EXISTS line_links(
            room TEXT,mid TEXT,reply_to TEXT,at TEXT,PRIMARY KEY(room,mid))''',
        '''CREATE TRIGGER IF NOT EXISTS delete_line_links AFTER DELETE ON lines BEGIN
            DELETE FROM line_links WHERE room=OLD.room AND mid=OLD.mid;
        END''',
        '''CREATE TABLE IF NOT EXISTS notes(
            seq INTEGER PRIMARY KEY,room TEXT,strand TEXT,peer TEXT,ts INTEGER,mid TEXT,
            trigger TEXT,topic TEXT,point TEXT,stance TEXT,revision TEXT,pending TEXT,bridge TEXT,move TEXT)''',
        '''CREATE TABLE IF NOT EXISTS withdrawn(
            room TEXT,mid TEXT,ts INTEGER,PRIMARY KEY(room,mid))''',
        '''CREATE TABLE IF NOT EXISTS turn_inputs(
            room TEXT,mid TEXT,head TEXT,ts INTEGER,PRIMARY KEY(room,mid))''',
        'CREATE INDEX IF NOT EXISTS ix_turn_inputs ON turn_inputs(room,head)',
        'CREATE INDEX IF NOT EXISTS ix_notes ON notes(room,strand,seq DESC)',
        'CREATE INDEX IF NOT EXISTS ix_notes_time ON notes(room,ts DESC,seq DESC)',
        'CREATE INDEX IF NOT EXISTS ix_peer ON notes(room,peer,ts DESC)',
        '''CREATE TABLE IF NOT EXISTS pause(
             room TEXT,peer TEXT,until_ts INTEGER,PRIMARY KEY(room,peer))''',
        '''CREATE TABLE IF NOT EXISTS drafts(
             token TEXT PRIMARY KEY,room TEXT,peer TEXT,ts INTEGER,strand TEXT,trigger TEXT,
             route TEXT,payload TEXT,stage TEXT)''',
        '''CREATE TABLE IF NOT EXISTS handles(
            id INTEGER PRIMARY KEY,room TEXT,user TEXT,UNIQUE(room,user))''',
        'CREATE TABLE IF NOT EXISTS sweep(room TEXT PRIMARY KEY,ts INTEGER)',
        'CREATE TABLE IF NOT EXISTS idle(room TEXT,kind TEXT,until_ts INTEGER,PRIMARY KEY(room,kind))',
        'CREATE INDEX IF NOT EXISTS ix_withdrawn_time ON withdrawn(room,ts)',
        'CREATE INDEX IF NOT EXISTS ix_input_time ON turn_inputs(room,ts)',
        'CREATE INDEX IF NOT EXISTS ix_draft_time ON drafts(room,ts)',
        'CREATE INDEX IF NOT EXISTS ix_pause_time ON pause(room,until_ts)',
    ]:
        db.execute(stmt)
    names.init(db)
    from . import cards  # cards reads this module, so it cannot be imported above
    cards.init(db)
    bind(db, bot)


def bind(db, bot):
    names.adopt(db)
    db.execute('INSERT OR IGNORE INTO owner VALUES(1,?)',(bot,))
    if db.execute('SELECT bot FROM owner').fetchone()[0] != bot:
        raise ValueError('use a separate store for each account')


def handle(db,room,uid):
    if db.execute('INSERT OR IGNORE INTO handles(room,user) VALUES(?,?)',(room,uid)).rowcount == 1:
        names.carry(db,room,uid)
    return 'p'+str(db.execute('SELECT id FROM handles WHERE room=? AND user=?',(room,uid)).fetchone()[0])


def cleanup(db, room, now):
    prev = first(db,'SELECT ts FROM sweep WHERE room=?',room)
    if prev and 0 <= now - prev['ts'] < 3600:
        return
    db.execute('INSERT OR REPLACE INTO sweep VALUES(?,?)',(room,now))
    db.execute('DELETE FROM withdrawn WHERE room=? AND ts<?',(room,now-60*86400))
    db.execute('DELETE FROM turn_inputs WHERE room=? AND ts<?',(room,now-60*86400))
    db.execute('DELETE FROM drafts WHERE room=? AND ts<?',(room,now-86400))
    db.execute('DELETE FROM pause WHERE room=? AND until_ts<?',(room,now))
    musing.prune(db, now)
    # The room index ends with rowid (= seq). Two seeks can prove the
    # cap even with gaps. Interleaved rooms still use the exact offset.
    cap = 30000
    possible = db.execute('''SELECT (SELECT max(seq) FROM lines WHERE room=?) -
        (SELECT min(seq) FROM lines WHERE room=?) >= ? OR
        EXISTS(SELECT 1 FROM lines WHERE room=? AND ts<?)''', (room,room,cap,room,now-30*86400)).fetchone()[0]
    if possible:
        _prune(db, 'lines', room, now-30*86400, cap)
    _prune(db, 'notes', room, now-60*86400, 4000)


def _prune(db, table, room, cutoff, cap):
    db.execute(f'DELETE FROM {table} WHERE room=? AND ts<? AND seq<(SELECT max(seq) FROM {table})',(room,cutoff))
    # seq is globally unique. Repeating room outside the subquery can
    # turn a handful of rowid lookups into a scan of the entire room.
    db.execute(f'''DELETE FROM {table} WHERE seq IN (
       SELECT seq FROM {table} WHERE room=? ORDER BY ts DESC,seq DESC LIMIT -1 OFFSET ?)''',
       (room,cap))


def withdrawn(db, room, mid):
    return bool(db.execute('SELECT 1 FROM withdrawn WHERE room=? AND mid=?', (room, mid)).fetchone())


def withdraw(db, room, mid, ts):
    """Keep ids and receipts, but remove retrievable content in one transaction."""
    from . import cards, voice_text
    db.execute('INSERT OR IGNORE INTO withdrawn VALUES(?,?,?)', (room, mid, ts))
    other_ai.recalled(db,room,mid)
    line = first(db, 'SELECT body,ts FROM lines WHERE room=? AND mid=?', room, mid)
    body = line.get('body') or ''
    musing.erase(db, room, (line.get('ts') or ts-240)-60)
    db.execute("UPDATE lines SET body='' WHERE room=? AND mid=?", (room, mid))
    head = first(db, 'SELECT head FROM turn_inputs WHERE room=? AND mid=?', room, mid).get('head', mid)
    db.execute("""UPDATE notes SET topic='',point='',stance='',revision='',pending='',bridge='',move=''
                  WHERE room=? AND (trigger=? OR mid=?)""", (room, head, mid))
    db.execute("DELETE FROM drafts WHERE room=? AND trigger=? AND stage='ready'", (room, head))
    if db.execute("SELECT 1 FROM sqlite_master WHERE name='display_media'").fetchone():
        db.execute('DELETE FROM display_media WHERE room=? AND mid=?', (room, mid))
    cards.withdraw(db, room, mid, voice_text.HEARD.sub(r'\1', body))
    if db.execute("SELECT 1 FROM sqlite_master WHERE name='biography'").fetchone():
        from . import biography
        biography.withdraw(db, room, mid)


def recent(db,room,now):
    return rows(db,'''SELECT * FROM lines WHERE room=? AND ts BETWEEN ? AND ?
                       AND NOT EXISTS (SELECT 1 FROM withdrawn w WHERE w.room=lines.room AND w.mid=lines.mid)
                       ORDER BY ts DESC,seq DESC LIMIT 24''',room,now-1800,now)


def projection(m):
    return {'who':m['speaker'],'said':m['body'][:340]} if m else None


# A single reply may have been generated from several folded input lines.
_VISIBLE_NOTE = """NOT EXISTS (SELECT 1 FROM withdrawn w WHERE w.room=n.room AND w.mid IN (n.trigger,n.mid))
    AND NOT EXISTS (SELECT 1 FROM turn_inputs i JOIN withdrawn w USING(room,mid)
                    WHERE i.room=n.room AND i.head=n.trigger)"""


def _recall(db,room,peer,query,now,visible):
    """Select evidence, then expand the best hit to adjacent turns on that topic."""
    words = overlap(query)
    if not words:
        return []
    scores = {}
    def matches(text):
        if text not in scores:
            scores[text] = overlap_count(text, words)
        return scores[text]

    hits, cards = [], []
    for row in _rows(db,f'''SELECT n.topic,n.stance,n.point,n.revision,n.peer,n.ts,n.pending,n.strand,n.mid,
             l.body human,b.body own FROM notes n
             LEFT JOIN lines l ON n.room=l.room AND n.trigger=l.mid
             LEFT JOIN lines b ON n.room=b.room AND n.mid=b.mid
             WHERE n.room=? AND n.ts BETWEEN ? AND ?
             AND {_VISIBLE_NOTE}
             ORDER BY n.ts DESC,n.seq DESC LIMIT 500''',
             room,now-60*86400,now):
        if row['mid'] in visible:
            continue
        fields = ['topic','human','point','stance','own','pending']
        # Avoid scanning whole long quotes against each character of a long new message.
        content = ' '.join((row[k] or '')[:190] for k in fields)
        matched = matches(content)
        item = {'then':row['ts'],'topic':row['topic'],'from':row['peer'],
                'their_words':(row['human'] or '')[:220], 'my_words':(row['own'] or row['point'])[:200],
                'stance':row['stance'],'revision':row['revision']}
        if matched:
            score = matched + 1.5*matches(row['topic']) + .3*(row['peer']==peer)
            hits.append((score,len(cards)))
        cards.append((row['strand'],item))
    hits.sort(key=lambda x:x[0],reverse=True)
    if not hits:
        return []
    best = hits[0][1]
    strand, anchor = cards[best]
    chosen = [i for _,i in hits[:3]]
    # A counterexample often follows the relevant question without repeating its nouns.
    for pos in (best-1,best+1):
        if 0<=pos<len(cards) and pos not in chosen:
            scope, near = cards[pos]
            if (anchor['topic'] and scope==strand and anchor['topic']==near['topic']
                    and near['from']==anchor['from'] and abs(anchor['then']-near['then'])<=600):
                chosen.append(pos)
    return [cards[i][1] for i in chosen[:5]]


def view_history(db,room,peer,query,now):
    """A strong topic match retrieves the first and most recent declared judgement.

    Corrections by the same person in the following turns are kept separate:
    neither the first statement nor the model's recollection is ground truth.
    """
    candidates=rows(db,f'''SELECT seq,ts,topic,stance,revision,point,strand,mid,trigger FROM notes n
           WHERE room=? AND peer=? AND stance<>'' AND topic<>'' AND ts BETWEEN ? AND ? AND {_VISIBLE_NOTE}
           ORDER BY ts DESC, seq DESC LIMIT 300''',room,peer,now-60*86400,now)
    topics={}
    for n in candidates:
        topics.setdefault(norm(n['topic']),[]).append(n)
    q=norm(query)
    keys=overlap(q)
    def rank(k):
        score=len(overlap(k) & keys)
        return (int(k in q and len(k)>=2),score)
    match=max(topics,key=rank,default='')
    if not match or rank(match)<(0,2):
        return {}
    versions=topics[match]
    focus=[versions[-1],versions[0]] if len(versions)>1 else [versions[0]]
    change=next((x for x in versions if x['revision']),None)
    if change and change not in focus:
        focus.insert(1,change)
    result=[]
    for n in focus:
        trigger=first(db,'SELECT body FROM lines WHERE room=? AND mid=? AND speaker=?',
                      room,n['trigger'],peer)
        entry={'at':n['ts'],'stance':n['stance'],'reason':n['revision'] or n['point'],
               'source':trigger.get('body','')[:160]}
        corrections=rows(db,"""SELECT body FROM lines WHERE room=? AND speaker=? AND side='human'
                          AND strand=? AND (ts>? OR (ts=? AND seq>(
                            SELECT seq FROM lines WHERE room=? AND mid=? AND side='self')))
                          AND ts<=? ORDER BY ts,seq LIMIT 3""",
                         room,peer,n['strand'],n['ts'],n['ts'],room,n['mid'],min(n['ts']+240,now))
        for fix in corrections:
            if re.search(r'更正|漏看|少看|看错|算错|记错了|口误|修正|说错了',fix['body']):
                entry['later_note']=fix['body'][:180]
                break
        result.append(entry)
    return {'topic':versions[0]['topic'],'timeline':result}


def context(db,room,peer,strand,query,now,history):
    notes = rows(db,f'''SELECT * FROM notes n WHERE room=? AND strand=? AND ts<=? AND {_VISIBLE_NOTE}
                        ORDER BY ts DESC,seq DESC LIMIT 12''',room,strand,now)
    # Interleaved chat is distinguishable from the target thread. Never drop the actual quote.
    tail, size, visible = [], 0, set()
    for m in history:
        if m['strand']!=strand and len(tail)>=4:
            continue
        if size>=1900 or len(tail)>=10:
            break
        p = projection(m)
        visible.add(m['mid'])
        size += len(p['said'])
        tail.append(p)
    cards = _recall(db,room,peer,query,now,visible)
    recent = [m['body'][:240] for m in history if m['side']=='self' and m['strand']==strand][:4]
    old = [{'topic':n['topic'],'stance':n['stance'],'revision':n['revision']}
           for n in notes if n['stance']][:3]
    origin = {}
    if len(notes)>=6:
        origin = first(db,f'''SELECT n.topic,n.stance,n.point,l.body FROM notes n
                         LEFT JOIN lines l ON l.room=n.room AND l.mid=n.trigger
                         WHERE n.room=? AND n.strand=? AND n.ts<=? AND {_VISIBLE_NOTE} ORDER BY n.ts,n.seq LIMIT 1''',
                         room,strand,now)
        origin['body'] = (origin.get('body') or '')[:160]
    trail=view_history(db,room,peer,query,now)
    return dict(recent=tail[::-1], own_recent=recent, positions=old,
                **({'view_history':trail} if trail else {}),
                origin=origin, used_points=[n['point'] for n in notes if n['point']][:9],
                open=notes[0]['pending'] if notes else '', recall=cards,
                last_move=notes[0]['move'] if notes else '')


def note(db, draft, mid, now):
    out = json.loads(draft['payload'])
    seq = db.execute('INSERT INTO lines VALUES (NULL,?,?,?,?,?,?,?,?)',
               (draft['room'],mid,'self',out['text'],now,draft['strand'],'self',draft['route'])).lastrowid
    if out.get('_character'):
        # Leave a single-character store identical to the previous schema.
        db.execute('''CREATE TABLE IF NOT EXISTS line_character(
            seq INTEGER PRIMARY KEY, character TEXT NOT NULL)''')
        db.execute('''CREATE TRIGGER IF NOT EXISTS delete_line_character AFTER DELETE ON lines BEGIN
            DELETE FROM line_character WHERE seq=OLD.seq;
        END''')
        db.execute('INSERT INTO line_character VALUES(?,?)', (seq,out['_character']))
    if db.execute('SELECT 1 FROM lines_ai WHERE room=? AND mid=?',(draft['room'],draft['strand'])).fetchone():
        db.execute('INSERT INTO lines_ai VALUES(?,?)',(draft['room'],mid))
    else:
        db.execute('INSERT INTO notes VALUES (NULL,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                   (draft['room'],draft['strand'],draft['peer'],now,mid,draft['trigger'],out['topic'],
                    out['point'],out['stance'],out['revision'],out['open'],out['bridge'],out['move']))
    # A recall can arrive while an already claimed send awaits its receipt.
    folded = db.execute('SELECT mid FROM turn_inputs WHERE room=? AND head=?',
                        (draft['room'], draft['trigger'])).fetchall()
    for source in (draft['trigger'], mid, *(row[0] for row in folded)):
        if withdrawn(db, draft['room'], source):
            withdraw(db, draft['room'], source, now)
