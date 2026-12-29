"""Restore recent failed group thumbnails. No transcript changes or message replay."""
from contextlib import closing
from itertools import islice
import sqlite3
import time
from . import storage, directory,qq,qq_media

MARK='[图片未读取]'

def pending(db,room,now,eligible=lambda item:True):
    rows=db.execute("""SELECT l.room,l.mid,h.user,l.ts,l.body FROM lines l
        JOIN handles h ON h.room=l.room AND l.speaker='p'||h.id
        JOIN live_turns t ON t.room=l.room AND l.mid=t.mid
        WHERE l.room=? AND l.ts BETWEEN ? AND ? AND l.kind!='history'
        AND l.side='human' AND instr(l.body,?)>0
        AND NOT EXISTS(SELECT 1 FROM display_media m WHERE m.room=l.room AND m.mid=l.mid)
        ORDER BY l.ts DESC""",(room,now-3600,now-8,MARK))
    items=((r,m,u,t,s.count(MARK)) for r,m,u,t,s in rows)
    return list(islice((item for item in items if 1<=item[-1]<=qq._MAX_SEGMENTS and eligible(item)),12))

def pending_clips(db,room,now,eligible=lambda item:True):
    rows=db.execute("""SELECT l.room,l.mid,h.user,l.ts FROM lines l
        JOIN handles h ON h.room=l.room AND l.speaker='p'||h.id
        JOIN live_turns t ON t.room=l.room AND l.mid=t.mid
        WHERE l.room=? AND l.ts BETWEEN ? AND ? AND l.kind!='history' AND l.side='human'
        AND (instr(l.body,'[视频')>0 OR instr(l.body,'[语音')>0)
        ORDER BY l.ts DESC""",(room,now-86400,now-8))
    items=((*row,0) for row in rows)
    return list(islice((item for item in items if eligible(item)),8))

def recover_clip(timeline,bot,item,data,guard):
    room,mid,uid,stamp,_=item
    if type(data) is not dict or data.get('message_type')!='group':return False
    sender=data.get('sender') or {}
    if type(sender) is not dict or str(sender.get('user_id',data.get('user_id')))!=uid:return False
    if (str(data.get('group_id'))!=room or str(data.get('message_id'))!=mid or
            str(data.get('user_id',uid))!=uid or str(data.get('self_id',bot))!=bot or uid==bot):return False
    sent=data.get('time')
    if type(sent) is not int or abs((sent//1000 if sent>10**12 else sent)-stamp)>60:return False
    parts=data.get('message')
    if isinstance(parts,str):parts=list(islice(qq._cq(parts),129))
    if type(parts) is not list or len(parts)>128 or not any(type(p) is dict and
            p.get('type') in ('video','short_video','record','voice','audio') for p in parts):return False
    if not guard() or timeline.withdrawn(room,None,mid):return False
    timeline.capture(dict(data,self_id=bot,post_type='message',time=stamp,message=parts))
    return True

def references(data,bot,item):
    room,mid,uid,stamp,n=item
    if type(data) is not dict or data.get('message_type')!='group':return []
    sender=data.get('sender') or {}
    if type(sender) is not dict or str(sender.get('user_id',data.get('user_id')))!=uid:return []
    if (str(data.get('group_id'))!=room or str(data.get('message_id'))!=mid
            or str(data.get('user_id',uid))!=uid or str(data.get('self_id',bot))!=bot
            or uid==bot or not 1<=n<=qq._MAX_SEGMENTS):return []
    sent=data.get('time')
    if type(sent) is not int or abs((sent//1000 if sent>10**12 else sent)-stamp)>60:return []
    body=data.get('message')
    if isinstance(body,str):body=list(islice(qq._cq(body),129))
    if type(body) is not list or len(body)>128:return []
    refs=[qq_media.reference(p['data']) for p in body if type(p) is dict and
            p.get('type') in ('image','mface','market_face','sticker') and type(p.get('data')) is dict]
    first = refs[:qq._MAX_IMAGES]
    return first if len(refs)==n and all(first) else []

def recover(db,bot,item,data,guard):
    room,mid,uid,stamp,n=item
    refs=references(data,bot,item)
    if not refs or not guard():return False
    images=[]
    for ref in refs:
        if not guard():return False
        blob=qq_media.load(ref)
        if not blob:return False
        images.append(qq._image_uri({'file_id':'preview'},room,lambda *_:blob))
    with db:
        db.execute('BEGIN IMMEDIATE')
        if not guard() or not pending(db,room,stamp+10,lambda candidate:candidate==item):return False
        directory.remember(db,room,mid,stamp,images,preview_only=True)
    return True

def worker(app):
    attempts={}
    while not app.halt.wait(9):
        if app.manual['mediaPaused'] or not app.transport.connected or getattr(app.live,'busy',lambda:app.live._pending)():continue
        now=int(time.time())
        attempts={k:v for k,v in attempts.items() if v[0]>now-3600}
        try:
            with closing(storage.connect(app.path,timeout=1)) as db:
                for room in app.rooms:
                    if app.manual['mediaPaused']:break
                    if not app.live_allowed(room):continue
                    timeline=getattr(app,'timeline',None)
                    def eligible(item):
                        last,count=attempts.get(item,(0,0))
                        return (count<2 and last<=now-90 and item[1] not in app.directory.recovered.get(room,{})
                                and not (timeline and timeline.withdrawn(room,None,item[1]))
                                and not (not item[-1] and timeline.has_clip(room,item[1])))
                    clips=pending_clips(db,room,now,eligible) if timeline else []
                    for item in pending(db,room,now,eligible)+clips:
                        if app.manual['mediaPaused']:break
                        if not eligible(item):continue
                        _,count=attempts.get(item,(0,0))
                        gen=app.transport.generation
                        def guard():
                            return (not app.manual['mediaPaused'] and app.live_allowed(room) and app.transport.connected and
                                    app.transport.generation==gen and not app.halt.is_set())
                        if not guard():break
                        attempts[item]=(now,count+1)
                        data=app.transport.thumbnail_message(room,item[1])
                        if item[-1]:recover(db,app.bot,item,data,guard)
                        else:recover_clip(timeline,app.bot,item,data,guard)
                        break
                    else:continue
                    break
        except (OSError,sqlite3.Error,ValueError,TypeError):
            continue
