"""Local-only display data. No remote URLs or identity fields enter a model turn."""
import base64
import hashlib
import hmac
import json
import os
import secrets
import stat
from contextlib import closing, ExitStack
from platforms import native
from . import character
from . import storage, owner as owner_info
from . import biography, localtime, relationships, rhythm
import re
import time
from collections import OrderedDict

from . import card_page, qq, member_details, group_memory, topic_trace
from .emoji_library import _load, _dir

def init(db):
    db.execute("""CREATE TABLE IF NOT EXISTS display_media(
        room TEXT,mid TEXT,idx INTEGER,ts INTEGER,body BLOB,
        PRIMARY KEY(room,mid,idx))""")
    db.execute("""CREATE TABLE IF NOT EXISTS display_names(
        room TEXT,uid TEXT,name TEXT,PRIMARY KEY(room,uid))""")

def _search_page(db,archive,room,speaker,ids,term,now,offset):
    # Keep the archive on its own read-only connection. Merge only matching
    # keys and timestamps, and read bodies for the final page.
    source="""FROM archive WHERE room=? AND ts BETWEEN ? AND ?
        AND (?='' OR uid=?) AND instr(lower(body),lower(?))>0"""
    uid=ids.get(speaker,'')
    args=(room,now-60*86400,now,uid,uid,term)
    keys='[]'
    if archive:
        keys=archive.execute(f"""SELECT json_group_array(json_array(mid,stamp))
            FROM (SELECT mid,max(ts) AS stamp {source} GROUP BY mid)""",args).fetchone()[0]
    # A local match wins even if older. For ties, all local messages come
    # first in descending seq order, then archived messages in descending mid order.
    match="""room=:room AND (:speaker='' OR speaker=:speaker)
        AND instr(lower(body),lower(:term))>0"""
    rows=db.execute(f"""WITH old AS (
            SELECT json_extract(value,'$[0]') mid,json_extract(value,'$[1]') ts FROM json_each(:keys)),
        hits AS (
            SELECT seq,ts,NULL AS archived FROM lines WHERE {match}
                AND (mid IS NOT NULL OR seq=(SELECT seq FROM lines WHERE mid IS NULL AND {match}
                    ORDER BY ts,seq LIMIT 1))
                AND NOT EXISTS (
                SELECT 1 FROM withdrawn w WHERE w.room=:room AND w.mid=coalesce(lines.mid,'None'))
            UNION ALL
            SELECT NULL,ts,mid FROM old WHERE NOT EXISTS (
                SELECT 1 FROM withdrawn w WHERE w.room=:room AND w.mid=coalesce(old.mid,'None'))
                AND NOT EXISTS (SELECT 1 FROM lines WHERE mid IS old.mid AND typeof(mid)=typeof(old.mid) AND {match})),
        page AS (SELECT * FROM hits ORDER BY ts DESC,seq DESC,archived DESC LIMIT 30 OFFSET :offset)
        SELECT n.total,p.seq,p.archived,p.ts,l.speaker,l.body FROM (SELECT count(*) total FROM hits) n
        LEFT JOIN page p ON 1 LEFT JOIN lines l ON l.seq=p.seq
        ORDER BY p.ts DESC,p.seq DESC,p.archived DESC""",
        dict(room=room,speaker=speaker,term=term,keys=keys,offset=offset)).fetchall()
    pending=[mid for _,seq,mid,ts,_,_ in rows if seq is None and ts is not None]
    bodies={}
    if pending:
        bodies={mid:(uid,body) for mid,uid,_,body in archive.execute(f"""
            SELECT mid,uid,max(ts),body {source} AND (mid IN (SELECT value FROM json_each(?))
                OR (mid IS NULL AND ?))
            GROUP BY mid""",(*args,json.dumps(pending),None in pending))}
    result=[]
    for _,seq,mid,stamp,who,body in rows:
        if stamp is None:continue
        author,body=bodies[mid] if seq is None else (ids.get(who,''),body)
        result.append((author,stamp,body))
    return rows[0][0],result

def clean(s):
    if not isinstance(s,str):
        return ''
    return re.sub(r'[\x00-\x1f\x7f\u202a-\u202e\u2066-\u2069]', '', s).strip()[:80]

def remember(db,room,mid,now,images,uid='',name='',*,preview_only=False):
    if uid and clean(name):
        db.execute('INSERT OR REPLACE INTO display_names VALUES(?,?,?)',(room,uid,clean(name)))
    if images:
        for i,uri in enumerate(images[:3]):
            b = base64.b64decode(uri.partition(',')[2],validate=True)
            if 24<=len(b)<=qq._MAX_IMAGE:
                db.execute('INSERT OR REPLACE INTO display_media VALUES(?,?,?,?,?)',(room,mid,i+10 if preview_only else i,now,b))
        db.execute("""DELETE FROM display_media WHERE rowid IN (
            SELECT rid FROM (SELECT rowid AS rid,
            sum(length(body)) OVER (ORDER BY ts DESC,rowid DESC) AS bytes FROM display_media)
            WHERE bytes>134217728)""")
    db.execute('DELETE FROM display_media WHERE ts<?',(now-14*86400,))

def quoted(db,room,mid):
    r=db.execute('''SELECT d.body FROM display_media d JOIN lines l USING(room,mid)
        WHERE d.room=? AND d.mid=? AND d.idx=0 AND l.side='human' AND d.ts>?''',
        (room,mid,int(time.time())-14*86400)).fetchone()
    return r[0] if r else b''

def _closeness_score(value):
    # Rounded down, so the number never reaches a level before the label does.
    return int(value*100+1e-9) if value is not None else None

class Directory:
    def __init__(self,home,bot,rooms,owner):
        self.base=home/'directory'
        self.bot,self.owner,self.rooms=bot,owner,set(rooms)
        self.salt=secrets.token_bytes(32)
        self.links=OrderedDict()
        self.aliases={}
        self._person_ids={}
        self._labels=None
        self._room_order=None
        self.roster=self._rooms('roster.json')
        self.archive=self._rooms('history-images.json')
        self.recovered=self._rooms('recovered.json')
        for room,messages in self._rooms('recovered-extra.json').items():
            self.recovered.setdefault(room,{}).update(messages)
        self.relations=relationships.Relationships(home,bot,owner,self.rooms)

    def _rooms(self,filename):
        try:
            doc=_load(self.base/filename)
            if doc['bot']==self.bot:
                return {k:v for k,v in doc['rooms'].items() if k in self.rooms and isinstance(v,dict)}
        except (ValueError,TypeError,KeyError,AttributeError,OSError):
            pass
        return {}

    def _hash(self,*args):
        return hmac.new(self.salt,'\0'.join(map(str,args)).encode(),'sha256').hexdigest()

    def person_id(self,uid):
        identity=self._hash('person',uid)
        self._person_ids[identity]=uid
        return identity

    def person_uid(self,identity):
        return self._person_ids.get(identity) if isinstance(identity,str) else None

    def labels(self):
        """Static names only. Live cards and aliases are read with each portrait."""
        if self._labels is None:
            labels={}
            for room in self.rooms:
                roster=self.roster.get(room,{})
                people={'':[clean(roster.get('name')),clean(self.aliases.get(room))]}
                for uid,info in roster.get('members',{}).items():
                    people[uid]=[clean(info.get('name')),clean(info.get('nickname'))]
                labels[room]={uid:list(dict.fromkeys(filter(None,values))) for uid,values in people.items()}
            self._labels=labels
        return self._labels

    def last_spoken(self,db,rooms,now):
        # Seek past each speaker's entire history to the next speaker's newest line.
        if not rooms:return {}
        values=','.join('(?)' for _ in rooms)
        rows=db.execute(f"""WITH RECURSIVE scope(room) AS (VALUES {values}),
            latest(room,speaker,ts) AS (
                SELECT room,speaker,ts FROM lines WHERE seq IN (
                    SELECT (SELECT seq FROM lines WHERE room=r.room AND side='human' AND speaker IS NOT NULL
                            ORDER BY speaker,ts DESC,seq DESC LIMIT 1) FROM scope r)
                UNION ALL
                SELECT l.room,l.speaker,l.ts FROM latest p JOIN lines l ON l.seq=(
                    SELECT seq FROM lines WHERE room=p.room AND side='human' AND speaker>p.speaker
                    ORDER BY speaker,ts DESC,seq DESC LIMIT 1))
            SELECT * FROM latest
            UNION ALL
            SELECT room,NULL,max(ts) FROM lines WHERE room IN scope
                AND side='human' AND speaker IS NULL GROUP BY room""",tuple(rooms))
        return {(r,s):ts for r,s,ts in rows}

    def link(self,room,kind,key,idx=0):
        if kind=='album':room=''
        token=self._hash(room,kind,key,idx)
        self.links[token]=(room,kind,key,idx)
        self.links.move_to_end(token)
        if len(self.links)>8192:
            self.links.popitem(last=False)
        return '/media/'+token

    def avatar(self,room,who):
        key=hashlib.sha256(who.encode()).hexdigest()
        folder=self.base/'avatars'
        try:
            _dir(self.base)
            with native.directory(folder) as parent:
                if not native.private_directory(folder,handle=parent):return ''
                info=native.private_stat(parent,key,mask=0)
        except (OSError,ValueError):
            return ''
        return self.link(room,'avatars',key,(info.st_mtime_ns,info.st_ino,info.st_size))

    def group(self,room,fallback):
        return dict(alias=clean(self.roster.get(room,{}).get('name')) or clean(fallback) or '群名未同步',
                    avatar=self.avatar(room,'g:'+room))

    def _speakers(self,db,room):
        if room not in self.rooms:
            raise ValueError()
        byuid={uid:'p'+str(i) for i,uid in db.execute('SELECT id,user FROM handles WHERE room=?',(room,))}
        members=self.roster.get(room,{}).get('members',{})
        extra=[x.get('user') for x in self.archive.get(room,{}).values() if isinstance(x,dict)]
        byuid[self.bot]='self'
        for uid in [*members,*extra]:
            if isinstance(uid,str) and uid not in byuid:
                byuid[uid]='m'+self._hash(room,uid)[:20]
        return byuid,members

    def _people(self,db,room):
        byuid,members=self._speakers(db,room)
        names=dict(db.execute('SELECT uid,name FROM display_names WHERE room=?',(room,)))
        out={}
        for uid,speaker in byuid.items():
            info=members.get(uid,{})
            name=clean(names.get(uid)) or clean(info.get('name')) or clean(info.get('nickname'))
            role=clean(info.get('role')) or '成员'
            if uid==self.owner:role=owner_info.name
            if uid==self.bot:role=name=character.name
            if not name or re.fullmatch(r'\d{5,}',name):
                name=owner_info.name if uid==self.owner else '昵称未同步'
            out[speaker]=dict(speaker=speaker,name=name,role=role,is_july=uid==self.owner,
                avatar=self.avatar(room,'u:'+uid))
        return out,byuid,members

    def uid(self,db,room,speaker):
        return next((uid for uid,key in self._people(db,room)[1].items() if key==speaker and uid!=self.bot),None)

    def people(self,db,rooms,term):
        now=int(time.time())
        result=[]
        indexes={}
        closeness=rhythm.closeness_by_room(db,rooms,now)
        marks=','.join('?' for _ in rooms)
        for room,uid in db.execute(f"""SELECT room,uid FROM people_cards
                WHERE hidden=0 AND room IN ({marks}) ORDER BY updated DESC,room,uid""",rooms):
            if uid==self.bot:continue
            if room not in indexes:indexes[room]=self._people(db,room)
            people,mapping,_=indexes[room]
            speaker=mapping.get(uid)
            info=people.get(speaker,{})
            card=card_page.person(db,room,uid,now)
            if not card or card.pop('hidden'):continue
            name=info.get('name')
            if term:
                words=[name or '']
                for k in card_page.LABELS:
                    words.extend(card[k] if isinstance(card[k],list) else [card[k]])
                if not any(term.casefold() in word.casefold() for word in words):continue
            result.append(dict(card,room=room,speaker=speaker,name=name,avatar=info.get('avatar') or None,
                               affection=_closeness_score(closeness.get((room,uid)))))
            if len(result)==200:break
        return result

    def member(self,db,room,speaker,zone=localtime.DEFAULT):
        people,mapping,_=self._people(db,room)
        if speaker not in people or speaker=='self':
            raise ValueError()
        uid=next(uid for uid,key in mapping.items() if key==speaker)
        profile=self.profile(db,room,speaker,uid,int(time.time()),zone=zone)
        return {**people[speaker],**profile,'preferences':self.relations.preferences(room,uid)}

    def profile(self,db,room,speaker,uid,now,zone=localtime.DEFAULT):
        profile=member_details.profile(db,room,speaker,zone=zone)
        if speaker and speaker.startswith('m'):
            profile['memories']=group_memory.profile(db,room,speaker,now,identity=(self.bot,uid),zone=zone)
        profile["biography"]=biography.profile(db,room,uid,now)
        profile["card"]=card_page.person(db,room,uid,now)
        profile["topics"]=topic_trace.topics(db,self.base/'search.sqlite',self.bot,room,uid,now,zone=zone)
        familiar=rhythm.closeness(db,uid,now,room)
        profile['affinity']=dict(score=_closeness_score(familiar),label=rhythm.closeness_label(familiar))
        return profile

    def set_preferences(self,db,room,speaker,address,style,zone=localtime.DEFAULT):
        _,byuid,_=self._people(db,room)
        uid=next((u for u,k in byuid.items() if k==speaker),None)
        self.relations.set(room,uid,address,style)
        return self.member(db,room,speaker,zone=zone)

    def search(self,db,room,speaker,term,offset):
        people,byuid,_=self._people(db,room)
        if speaker and speaker not in people:raise ValueError()
        ids={k:u for u,k in byuid.items()}
        now=int(time.time())
        path=self.base/'search.sqlite'
        with ExitStack() as stack:
            archive=None
            if path.is_file() and not path.is_symlink() and native.private_permissions(path):
                old=stack.enter_context(closing(storage.connect(path.as_uri()+'?immutable=1&mode=ro',uri=True)))
                old.execute('PRAGMA trusted_schema=OFF')
                old.execute('PRAGMA query_only=ON')
                if old.execute('SELECT bot FROM source').fetchone()==(self.bot,):
                    archive=old
            total,rows=_search_page(db,archive,room,speaker,ids,term,now,offset)
        items=[]
        for author,stamp,body in rows:
            p=people.get(byuid.get(author),{})
            items.append(dict(name=p.get('name','昵称未同步'),avatar=p.get('avatar',''),
                              side='self' if author==self.bot else 'human',ts=stamp,text=body))
        return dict(items=items,offset=offset,total=total)

    def enrich(self,db,room,current):
        people,byuid,members=self._people(db,room)
        now=int(time.time())
        active=set()
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='biography'").fetchone():
            active={user for (user,) in db.execute("""SELECT DISTINCT uid FROM biography WHERE room=?
                    AND hidden=0 AND summary<>'' AND ts<=? AND expires>?""",(room,now,now))}
        for uid,speaker in byuid.items():
            people[speaker]['hasBio']=uid!=self.bot and uid in active
        current['members']=[people[byuid[uid]] for uid in dict.fromkeys([*members,*dict(db.execute(
            'SELECT uid,name FROM display_names WHERE room=?',(room,)))]) if uid in byuid]
        lines=current['lines']
        index={x['mid']:x for x in lines}
        for mid,image in self.archive.get(room,{}).items():
            if not isinstance(image,dict) or image.get('user') not in byuid:continue
            if not isinstance(image.get('ts'),int) or not now-14*86400<=image['ts']<=now:continue
            speaker=byuid[image['user']]
            line=index.get(mid)
            if line and (line['speaker']!=speaker or line['kind']!='history'):continue
            if not line:
                line=dict(room=room,seq='a'+mid,mid=mid,ts=image['ts'],speaker=speaker,side='human',
                     status='history',kind='history',body='[图片]',basis=['旧版收到的图片，已核对消息编号和文件内容。仅在本机展示。'])
                lines.append(line)
            line['images']=[self.link(room,'history-media',h) for h in image.get('files',[])[:4]
                             if isinstance(h,str) and re.fullmatch('[0-9a-f]{64}',h)]
        for mid,image in self.recovered.get(room,{}).items():
            line=index.get(mid)
            if (line and line['side']=='human' and line['speaker']==byuid.get(image['user'])
                    and image['ts']==line['ts'] and '[图片未读取]' in line['body']):
                line['images']=[self.link(room,'history-media',h) for h in image['files']]
                line['body']=line['body'].replace('[图片未读取]','',len(line['images'])).strip()
                line['basis'].append('原图超过 2 MB，已按消息编号补取预览。' if image.get('preview') else '原图在事后按本群消息编号补取，未重放。')
        for mid,i in db.execute('SELECT mid,idx FROM display_media WHERE room=? AND ts>? ORDER BY idx',(room,now-14*86400)):
            if mid in index:
                index[mid].setdefault('images',[]).append(self.link(room,'received',mid,i))
                if i>=10:
                    index[mid]['body']=index[mid]['body'].replace('[图片未读取]','',1).strip()
                    if i==10:index[mid]['basis'].append('已核对原群和发送者，补取图片供本机预览，没有重新触发回复。')
        for line in lines:
            line.update(people.get(line['speaker'],{}))
            if line.get('images'):
                line['body']=re.sub(r'\[原图\d+\](?:（表情包）)?','',line['body']).strip()
                if line['side']=='self':
                    line['basis'].append('从本群已启用的表情中选图，随这条回复一起发出。')
        lines.sort(key=lambda x:x['ts'])
        current['lines']=lines[-180:]
        return people,byuid,members

    def media(self,db,album,token):
        room,kind,key,idx=self.links[token]
        if kind!='album' and room not in self.rooms:raise ValueError()
        if kind=='received':
            row=db.execute('SELECT body FROM display_media WHERE room=? AND mid=? AND idx=? AND ts>?',
                (room,key,idx,int(time.time())-14*86400)).fetchone()
            b=row[0] if row else b''
        elif kind=='album':
            uri=album.preview(key)
            if not uri:raise ValueError()
            return base64.b64decode(uri.split(',',1)[1],validate=True),uri[5:].split(';')[0]
        elif kind in ('avatars','history-media') and re.fullmatch('[0-9a-f]{64}',key):
            _dir(self.base)
            folder=self.base/kind
            _dir(folder)
            with native.directory(folder) as parent:
                fd = native.open_file(key, parent=parent)
                try:
                    info = os.fstat(fd)
                    if not stat.S_ISREG(info.st_mode) or info.st_size > qq._MAX_IMAGE:
                        raise ValueError()
                    with os.fdopen(os.dup(fd), 'rb') as file:
                        b=file.read(qq._MAX_IMAGE+1)
                finally:
                    os.close(fd)
            if len(b)>qq._MAX_IMAGE:raise ValueError()
            if kind=='history-media' and hashlib.sha256(b).hexdigest()!=key:raise ValueError()
        else:raise ValueError()
        uri=qq._image_uri({'file_id':'local'},room,lambda *_:b)
        return b,uri[5:].split(';')[0]
