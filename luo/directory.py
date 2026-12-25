"""Local-only display data. No remote URLs or identity fields enter a model turn."""
import base64
import hashlib
import http.client
import json
import hmac
import os
import secrets
import stat
from contextlib import closing
from platforms import native
from . import storage, owner as owner_info
from . import biography, localtime, relationships, rhythm
import re
import time
from collections import OrderedDict

from . import card_page, qq, member_details, group_memory, topic_trace
from .emoji_library import _load, _dir, _write

def init(db):
    db.execute("""CREATE TABLE IF NOT EXISTS display_media(
        room TEXT,mid TEXT,idx INTEGER,ts INTEGER,body BLOB,
        PRIMARY KEY(room,mid,idx))""")
    db.execute("""CREATE TABLE IF NOT EXISTS display_names(
        room TEXT,uid TEXT,name TEXT,PRIMARY KEY(room,uid))""")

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

def _group_photo(room):
    if not re.fullmatch(r'[1-9][0-9]{0,19}', room):
        raise ValueError('group')
    conn = http.client.HTTPSConnection('p.qlogo.cn', timeout=5)
    try:
        conn.request('GET', f'/gh/{room}/{room}/100')
        with conn.getresponse() as response:
            if response.status != 200:
                raise ValueError('avatar unavailable')
            data = response.read(262145)
            if len(data) > 262144:
                raise ValueError('avatar size')
            qq._image_uri({'file_id':'local'}, room, lambda *_:data)
            return data
    finally:
        conn.close()


def sync_groups(app):
    """Refresh display data only for groups verified by this QQ connection."""
    directory = app.directory
    current = app.chats._current
    with app.chats.reading:
        rows = app.transport.directory('groups', current)
    selected = {r['id']:clean(r['name']) for r in rows if r['id'] in directory.rooms}
    if not current() or not selected:
        return False
    native.private_mkdir(directory.base)
    _dir(directory.base)
    names = dict(directory.group_names)
    names.update({room:dict(name=name) for room,name in selected.items() if name})
    if names != directory.group_names:
        _write(directory.base/'group-names.json', json.dumps(dict(bot=directory.bot, rooms=names)).encode())
        with app.mutex:
            directory.group_names = names
            directory._labels = None
    folder = directory.base/'avatars'
    native.private_mkdir(folder)
    _dir(folder)
    complete = selected.keys() == directory.rooms and all(selected.values())
    for room in selected:
        if not current() or not app.transport.connected:
            return False
        path = folder/hashlib.sha256(('g:'+room).encode()).hexdigest()
        try:
            if path.is_file() and 0 <= time.time()-path.stat().st_mtime < 21600:
                continue
            photo = _group_photo(room)
            if current():
                _write(path, photo)
        except (OSError, ValueError, http.client.HTTPException):
            complete = False
    return complete


def refresh_groups(app):
    delay = 2
    while not app.halt.wait(delay):
        if not app.transport.connected:
            delay = 5
            continue
        try:
            delay = 1800 if sync_groups(app) else 300
        except (OSError, ValueError, http.client.HTTPException):
            delay = 60


class Directory:
    def __init__(self,home,bot,rooms,owner):
        self.base=home/'directory'
        self.bot,self.owner,self.rooms=bot,owner,set(rooms)
        self.salt=secrets.token_bytes(32)
        self.links=OrderedDict()
        self.aliases={}
        self._person_ids={}
        self._labels=None
        self._spoken=None
        self.roster=self._rooms('roster.json')
        self.group_names=self._rooms('group-names.json')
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
                people={'':[clean(roster.get('name')),clean(self.aliases.get(room)),clean(self.group_names.get(room,{}).get('name'))]}
                for uid,info in roster.get('members',{}).items():
                    people[uid]=[clean(info.get('name')),clean(info.get('nickname'))]
                labels[room]={uid:list(dict.fromkeys(filter(None,values))) for uid,values in people.items()}
            self._labels=labels
        return self._labels

    def last_spoken(self,db,rooms,now):
        key=tuple(rooms)
        if self._spoken and self._spoken[0]==key and 0<=now-self._spoken[1]<60:
            return self._spoken[2]
        marks=','.join('?' for _ in rooms)
        stamps={(r,s):ts for r,s,ts in db.execute(f"""SELECT room,speaker,max(ts) FROM lines
            WHERE side='human' AND room IN ({marks}) GROUP BY room,speaker""",key)}
        self._spoken=key,now,stamps
        return stamps

    def link(self,room,kind,key,idx=0):
        token=self._hash(room,kind,key,idx)
        self.links[token]=(room,kind,key,idx)
        self.links.move_to_end(token)
        if len(self.links)>8192:
            self.links.popitem(last=False)
        return '/media/'+token

    def avatar(self,room,who):
        key=hashlib.sha256(who.encode()).hexdigest()
        return self.link(room,'avatars',key) if (self.base/'avatars'/key).is_file() else ''

    def group(self,room,fallback):
        return dict(alias=clean(self.roster.get(room,{}).get('name')) or clean(fallback) or clean(self.group_names.get(room,{}).get('name')) or '群名未同步',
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
            if uid==self.bot:role=name='大肥鱼'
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
        uid=ids.get(speaker,'')
        now=int(time.time())
        local=db.execute("""SELECT mid,speaker,ts,body FROM lines WHERE room=? AND
                (?='' OR speaker=?) AND instr(lower(body),lower(?))>0 ORDER BY ts DESC,seq DESC""",
                (room,speaker,speaker,term)).fetchall()
        matches={mid:(ids.get(k,''),ts,body) for mid,k,ts,body in local}
        path=self.base/'search.sqlite'
        if path.is_file() and not path.is_symlink() and native.private_permissions(path):
            with closing(storage.connect(path.as_uri()+'?immutable=1&mode=ro',uri=True)) as archive:
                archive.execute('PRAGMA trusted_schema=OFF')
                archive.execute('PRAGMA query_only=ON')
                if archive.execute('SELECT bot FROM source').fetchone()==(self.bot,):
                    for mid,author,stamp,body in archive.execute("""SELECT mid,uid,ts,body FROM archive WHERE room=?
                        AND ts BETWEEN ? AND ? AND (?='' OR uid=?) AND instr(lower(body),lower(?))>0
                        ORDER BY ts DESC,mid DESC""",(room,now-60*86400,now,uid,uid,term)):
                        matches.setdefault(mid,(author,stamp,body))
        items=[]
        for author,stamp,body in sorted(matches.values(),key=lambda x:-x[1])[offset:offset+30]:
            p=people.get(byuid.get(author),{})
            items.append(dict(name=p.get('name','昵称未同步'),avatar=p.get('avatar',''),
                              side='self' if author==self.bot else 'human',ts=stamp,text=body))
        return dict(items=items,offset=offset,total=len(matches))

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
                line['body']=re.sub(r'\[原图\d+\]','',line['body']).strip()
                if line['side']=='self':
                    line['basis'].append('从本群已启用的表情中选图，随这条回复一起发出。')
        lines.sort(key=lambda x:x['ts'])
        current['lines']=lines[-180:]
        return people,byuid,members

    def media(self,db,album,token):
        room,kind,key,idx=self.links[token]
        if room not in self.rooms:raise ValueError()
        if kind=='received':
            row=db.execute('SELECT body FROM display_media WHERE room=? AND mid=? AND idx=? AND ts>?',
                (room,key,idx,int(time.time())-14*86400)).fetchone()
            b=row[0] if row else b''
        elif kind=='album':
            uri=album.preview(room,key)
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
