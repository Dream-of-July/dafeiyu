"""Poll opt-out public lists separately. Only the chat worker can stage a message."""
from contextlib import closing
import json
import re
import threading
import time
from . import storage, bili_card, public_browse as media, events, emoji_library

class Feed:
    channels=media.CHANNELS
    def __init__(self,studio):
        self.app=studio
        self.path=studio.home/'public-sources.json'
        self.wake=threading.Event()
        self.lock=threading.RLock()
        self.active=set(self.channels)
        self.results={}
        self.updated=self.last=0
        self.running=False
        self.state={}
        if self.path.is_file():
            self.active=set(emoji_library._load(self.path)['active']) & set(self.channels)

    def status(self):
        with self.lock:
            channels=[dict(id=k,name=v,count=len(self.results.get(k,[])) if k in self.active else 0,
                enabled=k in self.active,status=self.state.get(k,'idle')) for k,v in self.channels.items()]
            items=[x for k in self.channels if k in self.active for x in self.results.get(k,[])]
            return dict(channels=channels,items=items,updated=self.updated,refreshing=self.running or self.wake.is_set() or not self.last)

    def toggle(self,k,enabled):
        with self.lock:
            new=(self.active|{k}) if enabled else (self.active-{k})
            emoji_library._write(self.path,json.dumps(dict(active=sorted(new))).encode())
            self.active=new
            if not enabled:
                self.results.pop(k,None)
                self.state.pop(k,None)
            else:self.wake.set()
        # The live scheduler may refresh the feed while holding its own lock.
        self.app.live.revoke()

    def refresh(self):
        with self.lock:
            if not self.running and time.time()-self.last>=15:self.wake.set()

    def run(self):
        while not self.app.halt.wait(1):
            if not self.wake.is_set() and time.time()-self.last<3600:continue
            with self.lock:
                self.running=True
                self.last=int(time.time())
                self.wake.clear()
            asked=missed=0
            for k in self.channels:
                if self.app.halt.is_set():return
                if k not in self.active:continue
                asked+=1
                with self.lock:self.state[k]='正在读取'
                try:
                    rows=media.fetch(k)
                    if self.app.halt.is_set():return
                    if rows is None:
                        missed+=1
                        with self.lock:
                            # What was read before still stands.
                            if k in self.active:self.state[k]='仅公开笔记链接' if k=='xiaohongshu' else 'failed'
                        continue
                    now=int(time.time())
                    items=[]
                    for x in rows[:12]:
                        if x['source']!=self.channels[k] or media._canonical(x['url'])!=x['url']:continue
                        events._item(x,now)
                        items.append(dict(x,ts=now))
                    with self.lock:
                        if k not in self.active:continue
                        self.results[k]=items
                        self.updated=now
                        self.state[k]='ok' if items else ('仅公开笔记链接' if k=='xiaohongshu' else 'empty')
                    if items:
                        with closing(storage.connect(self.app.path,timeout=1)) as db,db:
                            events.ingest(db,[dict(row,tags=[self.channels[k]]) for row in items],now)
                except Exception:
                    with self.lock:self.state[k]='failed'

            with self.lock:
                self.running=False
                if asked and missed==asked:self.last-=3300  # No network at all: ask again in five minutes.

    def available(self,item):
        return any(x['url']==item['url'] and item['source']==x['source'] for x in self.status()['items'])

    def choices(self,text):
        if not isinstance(text,str):return []
        current=self.status()['items']
        for link in events._LINKS.findall(text)[:2]:
            url=media._canonical(link)
            if not url:continue
            matched=next((x for x in current if x['url']==url),None)
            if matched:return [matched]
            if not (('bilibili' in self.active and re.match(r'https://(?:www\.bilibili\.com/video/|b23\.tv/)',url)) or
                    ('xiaohongshu' in self.active and re.match(r'https://(?:www\.(?:xiaohongshu|rednote)\.com/|xhslink\.com/)',url))):
                continue
            detail=media.inspect_link(url)
            if detail and detail['source'] in {self.channels[k] for k in self.active}:return [detail]
        match=re.search(r'B\s*站|哔哩|[Bb]ili|视频|小红书|热门|热榜|新番|有什么好看的|科技新闻',text,re.I)
        if not match:return []
        if re.search(r'B\s*站|哔哩|[Bb]ili|视频',text,re.I):
            current=[x for x in current if x['source']==self.channels['bilibili']]
        elif '小红书' in text:
            current=[x for x in current if x['source']==self.channels['xiaohongshu']]
        terms=events.topic_terms(text)
        return sorted(current,key=lambda x:-len(terms&events.topic_terms(x['title']+' '+x['summary'])))[:3]

def attach(packet,choices,*,videos=()):
    """Allow exactly one server-selected public link. Untrusted link text cannot set the destination."""
    if not packet or packet.get('move') in ('pass','share'):return
    text=packet['text']
    link_pattern=r'https?://|www\.|(?:b23\.tv|xhslink\.com)/'
    if re.search(link_pattern,text,re.I):
        # Accept only a host-known video. Never forward model-supplied query data.
        match=bili_card.video_link(text)
        if not match:raise ValueError('link')
        url,start,stop=match
        if re.search(link_pattern,text[:start]+text[stop:],re.I):raise ValueError('link')
        known=next((v for v in videos if url in (v.get('url'),v.get('short_url'))),None)
        if not known:raise ValueError('link')
        packet.update(text=text[:start]+url+text[stop:],sticker='')
        return
    choice=packet.get('public_index')
    if type(choice) is int and 1<=choice<=len(choices):
        url=choices[choice-1]['url']
        if url and media._canonical(url)==url and len(text)+len(url)<550:
            packet.update(text=text+' '+url,sticker='')
