"""Offline transfer of only the explicit legacy sticker catalogue and policy."""
import argparse
import collections
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
import sys
import tomllib
import datetime

sys.path.insert(0,str(Path(__file__).resolve().parent.parent))
from luo.emoji_library import Library,_write,_filename,_require,_HASH,_BLOCK,_RESTRICT,_PENDING,_load

def components(blob):
    """Decode only the MessagePack container shape, sticker type and digest."""
    if not isinstance(blob, bytes) or not 1<=len(blob)<=131072:return []
    idx=0
    def take(n):
        nonlocal idx
        if idx+n>len(blob):raise ValueError
        idx+=n
        return blob[idx-n:idx]
    def uint(n):return int.from_bytes(take(n),'big')
    def value(depth=0):
        if depth>9:raise ValueError
        head=uint(1)
        if 0x80<=head<=0x8F or head in (0xde,0xdf):
            n=head-128 if head<144 else uint(2 if head==0xde else 4)
            if n>48:raise ValueError
            rec={}
            for _ in range(n):
                k=value(depth+1)
                if k in (b'type',b'data',b'hash',b'content',b'message',b'emoji') and k in rec:raise ValueError
                v=value(depth+1)
                if k in (b'type',b'data',b'hash',b'content',b'message',b'emoji'):rec[k]=v
            return rec
        if 0x90<=head<=0x9F or head in (0xdc,0xdd):
            n=head-144 if head<160 else uint(2 if head==0xdc else 4)
            if n>128:raise ValueError
            return [value(depth+1) for _ in range(n)]
        if 0xa0<=head<=0xbf:return take(head-160)
        if head in (0xd9,0xda,0xdb):return take(uint(1<<(head-0xd9)))
        if head in (0xc4,0xc5,0xc6):take(uint(1<<(head-0xc4)));return None
        if head<128 or head>=224 or head in (0xc0,0xc2,0xc3):return None
        if head in (0xca,0xcb):take(4 if head==0xca else 8);return None
        if 0xcc<=head<=0xd3:take(1<<((head-0xcc)%4));return None
        raise ValueError
    try:obj=value()
    except (ValueError,TypeError,RecursionError):return []
    return obj if idx==len(blob) and isinstance(obj,list) else []

def intent_for(tags):
    # Match explicit emotion tags, never infer an image's meaning from its path.
    tokens=set(re.split(r'[\s,，、；;|。/]+',tags))
    meanings={
        '会心一笑':'会心一笑 微笑 哈哈 哈哈哈 大笑 偷笑 傻笑 开心 欢笑 咧嘴笑 愉悦 愉快 笑哭 爆笑 搞笑 好笑 笑 嘻嘻 逗乐 乐呵 乐了 喜悦 高兴',
        '得意':'得意 骄傲 自豪 得意洋洋 洋洋得意 得瑟 嘚瑟 沾沾自喜 得意忘形 得意的笑',
        '无语':'无语 无奈 无言以对 语塞 无言 沉默 哑口无言 无言以对 叹气 尴尬 白眼 翻白眼 汗颜',
        '困':'困 困倦 睡觉 眠 眠了 休眠 犯困 打瞌睡 瞌睡 疲惫 困了 打哈欠 哈欠 想睡觉 睡着 睡意朦胧 昏昏欲睡',
    }
    matched=[label for label,terms in meanings.items() if tokens.intersection(terms.split())]
    return matched[0] if len(matched)==1 else ''


def disposition(rule,digest,description,state):
    if digest in rule.get('negative_hashes',[]):return 'allow'
    if digest in rule.get('positive_hashes',[]):return 'deny'
    cache=state.get('cache',{}).get(digest,{}).get(rule['id'],{})
    if cache.get('hit') is True:return 'deny'
    if cache.get('hit') is not False:return 'unknown'
    if not any(cache.get('fingerprint')==hashlib.sha256(json.dumps([version,rule],sort_keys=True).encode()).hexdigest()
               for version in (3,4)):return 'unknown'
    if cache.get('path') in ('grid_vlm','visual_cue_vlm','alias_vlm'):return 'allow'
    if cache.get('path') in ('grid_exhausted','alias_description','title_alias','description_no_match'):return 'unknown'
    proof=('vlm_description','emoji',hashlib.sha256(description.encode()).hexdigest())
    return 'allow' if tuple(cache.get('evidence',[]))==proof else 'unknown'


def run(dbpath, apply):
    os.umask(0o077)
    home=Path.home()/'Library/Application Support/ALuo/data-live'
    _require(dbpath.is_file() and not dbpath.is_symlink() and
             not any(os.path.lexists(str(dbpath)+x) for x in ('-journal','-wal','-shm')))
    cfg=tomllib.loads(Path('config/adapter_policy.toml').read_text())
    a,=cfg['adapters']
    _require(a['platform']=='qq' and a['group']['default_action']=='block')
    bot=str(a['account_id'])
    rooms=set(map(str,a['group']['allow_ids']))
    _require(rooms and len(rooms)<=128)
    if apply:
        import fcntl
        lock=os.fdopen(os.open(home/'runtime.lock',os.O_RDWR|os.O_CREAT|os.O_NOFOLLOW,0o600),'r+b')
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        binding=_load(home/'live.json')
        _require(str(binding['bot'])==bot and set(binding['rooms'])==rooms)
    base=Path('runtime/data')
    policy=json.loads((base/'emoji_collection_policy.json').read_text())
    cfg=tomllib.loads(Path('config/bot_config.toml').read_text())
    enabled=cfg['emoji']['steal_emoji'] is True and policy['enabled'] is True
    collection=rooms.intersection(map(str,policy['qq_groups'])) if enabled else set()
    rules=json.loads((base/'owner_rules/rules.json').read_text())
    state=json.loads((base/'owner_rules/state.json').read_text())
    restrictions={g:[x for x in rules if x.get('enabled') is True and x.get('avoid_self') is True
                     and x.get('action')=='notify_owner' and 'emoji' in x.get('kinds',[])
                     and (x.get('groups')=='*' or g in list(map(str,x.get('groups',[]))))] for g in rooms}
    protected={g for g in rooms if restrictions[g]}
    db=sqlite3.connect(dbpath.as_uri()+'?immutable=1&mode=ro',uri=True)
    db.execute('pragma query_only=1')
    db.execute('pragma trusted_schema=off')
    db.setlimit(sqlite3.SQLITE_LIMIT_LENGTH,2**22)
    group_for=collections.defaultdict(set)
    q="""SELECT group_id,raw_content FROM mai_messages
         WHERE platform='qq' AND account_id=? AND group_id IN ("""+','.join('?'*len(collection))+""")
         AND user_id!=? AND LENGTH(raw_content)<=131072 AND instr(raw_content,cast('emoji' as blob))>0"""
    if collection:
        for g,raw in db.execute(q,[bot,*sorted(collection),bot]):
            for part in components(raw):
                if not isinstance(part,dict) or part.get(b'type')!=b'emoji':continue
                h=part.get(b'hash')
                if isinstance(h,bytes) and re.fullmatch(rb'[a-f0-9]{64}',h):group_for[h.decode()].add(str(g))
    active={}
    blocked=set()
    for h,src,dsc,registered,banned,missing,stamp in db.execute(
        "SELECT image_hash,full_path,description,is_registered,is_banned,no_file_flag,register_time FROM images WHERE image_type='EMOJI'"):
        if not isinstance(h,str) or not _HASH.fullmatch(h):continue
        if (registered,banned,missing)!=(1,0,0) or h in active:
            blocked.add(h)
            continue
        active[h]=src,dsc or '',stamp
    db.close()
    if apply:
        library=Library(home,bot,rooms)
        entries=library.doc['entries']
        library.doc.update(rooms=sorted(rooms),collect=sorted(collection),protected=sorted(protected),
                           blocked=sorted(blocked|library.blocked))
    else:entries={}
    counts=collections.Counter(active=len(active),excluded=len(blocked),collecting=len(collection),
                               restricted=len(protected))
    folder=base/'emoji'
    _require(folder.is_dir() and not folder.is_symlink())
    for h,(src,dsc,stamp) in active.items():
        if h in blocked or not src:continue
        p=Path(src)
        if p.parent.as_posix() not in ('emoji','data/emoji','/MaiMBot/data/emoji'):
            counts['untrusted_path']+=1;continue
        learned=bool(_HASH.fullmatch(p.stem))
        scope=group_for.get(h,set()) if learned else rooms
        if not scope:counts['unverified_origin']+=1;continue
        try:
            f=folder/p.name
            info=f.lstat()
            if info.st_flags&0x40000000:counts['cloud_pending']+=1;continue
            _require(stat.S_ISREG(info.st_mode) and info.st_size<=20*1024*1024)
            with os.fdopen(os.open(f,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK),'rb') as stream:
                data=stream.read(20*1024*1024+1)
            _require(hashlib.sha256(data).hexdigest()==h)
        except (ValueError,OSError):
            counts['unavailable']+=1;continue
        try:
            name=_filename(data,h)
        except (ValueError,KeyError):
            # Retain even a non-sendable legacy image without relaxing 1.0's limits.
            counts['oversize_or_incompatible']+=1
            if apply:
                vault=home/'emoji-retained'
                vault.mkdir(mode=0o700,exist_ok=True)
                _write(vault/(h+'.bin'),data)
            continue
        try:
            created=int(datetime.datetime.fromisoformat(stamp).replace(tzinfo=datetime.timezone.utc).timestamp())
        except (ValueError,TypeError,OverflowError):created=0
        intent=intent_for(dsc)
        risky=bool(re.search(r'照片|真人|人脸|人像|自拍|截图|二维码|水印|隐私|联系方式|身份[证卡]|[0-9]{4,}|色情|裸露|血腥|辱骂|性暗示|未成年|写实|政治|暴力|网址|[a-z]+://|@',dsc,re.I))
        groups={}
        for g in scope:
            previous=entries.get(h,{}).get('groups',{}).get(g)
            checks=[disposition(rule,h,dsc,state) for rule in restrictions[g]]
            lock=bool(set(checks)-{'allow'})
            if lock:
                outcome='disabled' if 'deny' in checks else 'pending'
                why=_BLOCK if outcome=='disabled' else _RESTRICT
            elif previous:
                groups[g]=previous
                continue
            elif risky or not intent:
                outcome,why='pending','核对画面内容' if risky else '待指定情绪'
            else:
                outcome,why='approved','原库已注册，情绪已匹配'
            groups[g]=dict(state=outcome,intent=intent,created=created,auto=False,lock=lock,reason=why)
        if apply:_write(library.root/name,data)
        entries[h]=dict(source='legacy',file=name,size=len(data),groups=groups)
        counts['restored']+=1
        counts['approved']+=any(g['state']=='approved' for g in groups.values())
    if apply:
        library._save()
        assert _load(library.catalog)==library.doc
        counts.update({'eligible_rooms':sum(library.stats(room)['approved']>0 for room in rooms)})
    print(json.dumps(dict(counts),sort_keys=True))

if __name__=='__main__':
    p=argparse.ArgumentParser()
    p.add_argument('snapshot',type=Path,help='a closed copy of the MaiBot database')
    p.add_argument('--apply',action='store_true')
    args=p.parse_args()
    try:run(args.snapshot.resolve(),args.apply)
    except Exception as error:
        print('表情迁移未完成',type(error).__name__,getattr(error.__traceback__.tb_next,'tb_lineno',0))
        sys.exit(1)
