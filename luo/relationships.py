"""Read the pinned binding of previously approved contacts and their preferences."""
from . import group_memory, emoji_library, rhythm
import hashlib
import json
import re
import threading
import time

class Relationships:
    def __init__(self,home,bot,owner,rooms):
        self.home,self.bot,self.owner,self.rooms=home,bot,owner,set(rooms)
        self.path=home/'directory'/'relationships.json'
        self.prefpath=self.path.with_name('preferences-local.json')
        self._pref_lock=threading.Lock()
        self.roster={}
        # What the owner set per person does not depend on the contacts being readable.
        self.prefs=emoji_library._load(self.prefpath) if self.prefpath.exists() else {}
        self.guard=None
        try:
            doc=emoji_library._load(self.path)
            if doc['bot']!=bot or doc['owner']!=owner or doc['private_daily']!=60:
                return
            roster={uid:name for uid,name in doc['contacts'].items() if
                uid!=bot and re.fullmatch('[1-9][0-9]{0,19}',uid) and isinstance(name,str) and name.strip()}
            self.guard=self.stamp()
        except (OSError,ValueError,KeyError,TypeError,AttributeError):
            return
        self.roster=roster

    def stamp(self):
        st=self.path.lstat()
        return st.st_ino,st.st_ctime_ns,st.st_size
    def allowed(self,uid):
        try:return uid in self.roster and self.guard==self.stamp()
        except OSError:return False

    def shared(self,uid):
        if not self.allowed(uid):return []
        try:doc=emoji_library._load(self.home/group_memory.NAME)
        except (OSError,ValueError):return []
        words=[]
        for room in sorted(self.rooms):
            row=doc['members'].get(group_memory.key(doc['salt'],self.bot,room,uid),{})
            if not row or time.time()-row['last']>60*86400:continue
            for key,n,days,ts in row.get('topics',[])[:3]:
                if 2<=days<=n and key in group_memory.LABELS and time.time()-ts<=30*86400:
                    words.append(group_memory.LABELS[key])
        return list(dict.fromkeys(words))[:4]

    def _key(self,room,uid):
        if room not in self.rooms or not uid or uid==self.bot:raise ValueError()
        return self._pref_key(room,uid)

    def _pref_key(self,room,uid):
        return hashlib.sha256(json.dumps([self.bot,room,uid]).encode()).hexdigest()

    def preferences(self,room,uid):
        return self.prefs.get(self._key(room,uid),dict(style='auto',address=''))

    def set(self,room,uid,address,style):
        if not re.fullmatch(r'[\w·-]{0,16}',address) or style not in ('auto','plain','playful') or re.search(r'\d{5,}',address):
            raise ValueError()
        with self._pref_lock:
            new={**self.prefs,self._key(room,uid):dict(address=address,style=style)}
            emoji_library._write(self.prefpath,json.dumps(new).encode())
            self.prefs=new

    def forget(self,uid,rooms):
        # Preferences are keyed by a digest. Recompute only this person's
        # keys, including rooms no longer selected, without granting access.
        with self._pref_lock:
            new=self.prefs.copy()
            for room in self.rooms.union(rooms):
                new.pop(self._pref_key(room,uid),None)
            if new!=self.prefs:
                emoji_library._write(self.prefpath,json.dumps(new).encode())
                self.prefs=new

    def tone(self,room,uid,state):
        prefs=self.preferences(room,uid)
        if prefs['address']:state['address']=prefs['address']
        if not state['available']:return
        if state['emotion'] in ('收敛','不悦','生气','缓和','认真') or '不调侃' in state['tone']:
            state['sticker']=''
            return
        if prefs['style']=='plain':
            state.update(sticker='',tone=state['tone']+'说得直接些，尊重距离，不调侃、不追问。')
        if prefs['style']=='playful' and state['familiarity']>=rhythm.KNOWN:
            state['tone']+='气氛轻松时可以打趣。'

