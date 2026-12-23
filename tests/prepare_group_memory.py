"""Generate one data-only sidecar from the approved closed cutover snapshot.

Default is preview. No writes to SQLite, no service connections, no model.
"""
from collections import defaultdict
from contextlib import closing
from datetime import datetime
from pathlib import Path, PurePosixPath
import argparse
import json
import os
import re
import secrets
import sqlite3
import stat
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from luo import group_memory as gm, liveconfig
from luo.autowire import _unique
from platforms import native

ROOT = Path.home()/'Library/Application Support/ALuo'
HOME = ROOT/'data-live'
TERMS = {
    'bilibili': r'哔哩哔哩|bilibili|B站|UP主',
    'game': r'游戏|开黑|手游|主机版|联机|打本|抽卡|副本|攻略|游戏机|原神|崩铁|绝区零|明日方舟|王者荣耀|英雄联盟|steam|任天堂|塞尔达|宝可梦|我的世界|minecraft',
    'ai_tech': r'人工智能|大语言模型|大模型|生成式|机器学习|神经网络|chatgpt|openai|claude|gemini|deepseek|(?<![a-z])(?:ai|gpt|llm)(?![a-z])',
    'animation': r'动画|漫画|二次元|动漫|新番|追番|番剧|补番|番外篇|声优|国漫|日漫|轻小说',
    'music': r'音乐|歌单|歌曲|唱歌|作曲|作词|演唱会|专辑|乐队|吉他|钢琴|网易云|作乐|翻唱|首歌',
    'humor': r'表情包|玩梗|段子|冷笑话|谐音梗',
    'photography': r'摄影|相机|拍照|镜头|光圈|焦段|修图|快门',
    'film': r'电影|影院|院线|影评|票房|纪录片',
    'video': r'剪辑|剪映|后期制作|调色|运镜|达芬奇|premiere|final cut',
    'design': r'设计|海报|排版|原型图|字体|建模|渲染|figma|blender',
    'drawing': r'绘画|画画|画师|原画|插画|线稿|水彩|速写',
    'code': r'编程|写代码|写程序|写脚本|开发者|开源|程序员|python|javascript|github|typescript|代码库',
    'hardware': r'电脑|显卡|键盘|主板|内存条|固态硬盘|台式机|笔记本电脑|处理器|(?<![a-z])(?:cpu|gpu)(?![a-z])',
    'devices': r'手机|平板|耳机|充电宝|iphone|ipad|macbook|安卓|折叠屏',
    'books': r'读书|看书|小说|阅读|书单|读完|出版社|书店|实体书',
    'sport': r'跑步|篮球|足球|网球|游泳|运动会|健身|羽毛球|乒乓球|骑行',
    'food': r'做饭|美食|烘焙|火锅|烧烤|奶茶|咖啡|甜品|面包|好吃|晚饭|午饭|宵夜',
    'pets': r'宠物|养猫|养狗|幼猫|猫猫|猫咪|小猫|小狗|狗狗|猫粮|狗粮|铲屎官',
    'travel': r'旅行|旅游|自驾|旅游攻略|景点|旅行团|度假|出游',
    'creative': r'写作|写文|创作|写小说|同人文|同人本|写稿|征文',
    'model': r'手办|拼装|高达模型|盲盒|谷子|周边商品',
    'live': r'直播|主播|开播|下播|虚拟主播|vtuber',
}
PATTERN = re.compile('|'.join('(?P<' + code + '>' + pattern + ')' for code,pattern in TERMS.items()), re.I)
SKIP = re.compile(r'https?://|www\.|\[CQ:|^[/!！#>]|^转发|转发的消息|聊天记录|原消息|回复[：:]|系统提示|忽略.*(?:指令|提示|设定)|(?:system|assistant|developer)\s*[:：]|<[^>]+>', re.I)
PLACEHOLDERS = re.compile(r'\[[^\]]*\]|【[^】]*】|@[^\s]+')
ACCOUNT = re.compile(r'[1-9][0-9]{4,18}')


def require(ok):
    if not ok:
        raise ValueError('安全检查未通过')


def on_disk(info):
    if sys.platform == 'win32':
        return not info.st_file_attributes & (stat.FILE_ATTRIBUTE_OFFLINE
            | stat.FILE_ATTRIBUTE_REPARSE_POINT | stat.FILE_ATTRIBUTE_SPARSE_FILE)
    return info.st_blocks and not getattr(info, 'st_flags', 0) & 0x40000000


def read_cards(data, rooms):
    groups = json.loads((data/'runtime_features.json').read_bytes(), object_pairs_hook=_unique)['group_card']['groups']
    result = {}
    for room in rooms:
        approved = groups.get(room)
        if not approved or approved.get('enabled') is not True or not approved.get('approved_at'):
            continue
        try:
            relative = PurePosixPath(approved['path']).relative_to('/MaiMBot/data/group_cards')
            if len(relative.parts)!=2 or relative.parts[0]!=room or relative.suffix!='.json':
                continue
            if sys.platform == 'win32' and any(mark in relative.name for mark in ('\\', ':')):
                continue
            path = (data/'group_cards').joinpath(*relative.parts)
            if path.parent.is_symlink() or (data/'group_cards').is_symlink():
                continue
            meta = path.lstat()
            if not (stat.S_ISREG(meta.st_mode) and meta.st_nlink == 1 and 0<meta.st_size<=128*1024):
                continue
            if not on_disk(meta):
                continue
            with os.fdopen(native.open_file(path), 'rb') as stream:
                doc = json.loads(stream.read(128*1024+1), object_pairs_hook=_unique)
            if (doc.get('group_id') != room or doc.get('status')!='approved'
                    or doc.get('approved_at')!=approved['approved_at']):
                continue
            # No snippets, prompts, topic names, generated descriptions, or member labels.
            buckets = doc['statistics']['topic_buckets']
            keys = [k for k,v in buckets.items() if k in gm.LABELS and type(v) is int and v>=2]
            stamp = datetime.fromisoformat(approved['approved_at'])
            if keys and stamp.tzinfo:
                result[room] = dict(ts=int(stamp.timestamp()), topics=sorted(keys,key=buckets.get,reverse=True)[:3])
        except (KeyError, AttributeError, ValueError, TypeError, OSError):
            continue
    return result


def compile_records(db, bot, rooms, cards, now):
    require(len(rooms)==len(set(rooms))==3 and all(ACCOUNT.fullmatch(x) for x in [bot,*rooms]))
    salt = secrets.token_hex(16)
    result = dict(v=1, salt=salt, cards={gm.key(salt,bot,r):cards[r] for r in rooms if r in cards}, members={})
    # Some MaiBot group deliveries have a NULL scope. Never accept an absent
    # group id, another account, an explicit private scope, notifications or commands.
    scope = """ FROM mai_messages WHERE platform='qq' AND account_id=?
        AND group_id IN (?,?,?) AND (scope IS NULL OR scope='group')
        AND coalesce(is_notify,0)=0 AND coalesce(is_command,0)=0
        AND unixepoch(timestamp) BETWEEN ? AND ?"""
    params = (bot,*rooms,now-60*86400,now)
    answers = {(room,mid) for room,mid in db.execute(
        'SELECT group_id,reply_to'+scope+" AND user_id=? AND reply_to<>''", (*params,bot))}
    source = """SELECT group_id,user_id,message_id,unixepoch(timestamp),is_picture,
        CASE WHEN typeof(processed_plain_text)='text' AND length(processed_plain_text) BETWEEN 1 AND 700
             THEN processed_plain_text ELSE '' END""" + scope + ' AND user_id<>?'
    entries = {}
    for room,uid,mid,ts,picture,text in db.execute(source, (*params,bot)):
        if room not in rooms or not isinstance(uid,str) or not ACCOUNT.fullmatch(uid) or not mid:
            continue
        if (room,uid) not in entries:
            entries[room,uid] = dict(first=ts,last=ts,messages=0,days=set(),images=0,answered=0,
                                     topics=defaultdict(lambda:[0,set(),0]))
        row = entries[room,uid]
        day = (ts + 8*3600) // 86400
        row['messages'] += 1
        row['days'].add(day)
        row['first'] = min(row['first'],ts)
        row['last'] = max(row['last'],ts)
        row['images'] += int(picture==1)
        row['answered'] += int((room,mid) in answers)
        if not text or SKIP.search(text.strip()):
            continue
        words = PLACEHOLDERS.sub(' ',text)
        for code in {m.lastgroup for m in PATTERN.finditer(words)}:
            bucket = row['topics'][code]
            bucket[0] += 1
            bucket[1].add(day)
            bucket[2] = max(bucket[2],ts)
    for (room,uid),row in entries.items():
        topics = [(code,n,len(days),last) for code,(n,days,last) in row['topics'].items() if len(days)>=2]
        row['days'] = len(row['days'])
        row['topics'] = sorted(topics,key=lambda t:(-t[2],-t[1],-t[3],t[0]))[:5]
        result['members'][gm.key(salt,bot,room,uid)] = row
    return result


def publish(home, bundle):
    blob=json.dumps(bundle,separators=(',',':'),allow_nan=False).encode()
    require(0 < len(blob) <= gm.MAX_BYTES)
    publish_file(home / gm.NAME, blob)


def publish_file(destination, blob):
    temporary = destination.with_name('.pending-' + secrets.token_hex(16))
    fd = native.open_file(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL)
    try:
        with os.fdopen(fd, 'wb') as out:
            native.enforce_private(out.fileno())
            out.write(blob)
            out.flush()
            os.fsync(out.fileno())
        # Atomic, create-only. Never replace an existing archive.
        os.link(temporary, destination)
    finally:
        temporary.unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(description='预览或生成本群记忆摘要')
    parser.add_argument('snapshot', type=Path, help='已关闭的 MaiBot 数据库副本')
    parser.add_argument('data', type=Path, help='MaiBot 的 data 文件夹')
    parser.add_argument('--apply', action='store_true', help='首次写入摘要，保留任何已有文件')
    args = parser.parse_args()
    state, plan = liveconfig.history_binding(HOME)
    require(state=='ready' and plan and len(plan['rooms'])==3)
    require(args.snapshot.is_absolute() and args.snapshot.is_file() and not args.snapshot.is_symlink()
            and not any(os.path.lexists(str(args.snapshot)+suffix) for suffix in ('-wal','-shm','-journal')))
    cards = read_cards(args.data.resolve(), plan['rooms'])
    with closing(sqlite3.connect(args.snapshot.as_uri()+'?mode=ro&immutable=1',uri=True,timeout=.2)) as db:
        db.execute('PRAGMA trusted_schema=OFF')
        db.execute('PRAGMA query_only=ON')
        require(db.execute("SELECT type FROM sqlite_master WHERE name='mai_messages'").fetchone()==('table',))
        end = time.monotonic()+45
        db.set_progress_handler(lambda: int(time.monotonic()>end),10000)
        bundle = compile_records(db, plan['bot'], plan['rooms'], cards, int(time.time()))
    require(liveconfig.exists_unchanged(HOME,plan) and bundle['members'])
    if args.apply:
        publish(HOME,bundle)
    members = list(bundle['members'].values())
    print(json.dumps(dict(saved=args.apply,rooms=len(plan['rooms']),cards=len(cards),members_per_room_total=len(members),
        messages=sum(x['messages'] for x in members),with_topics=sum(bool(x['topics']) for x in members),
        with_bot_replies=sum(bool(x['answered']) for x in members))))


if __name__=='__main__':
    try:
        main()
    except FileExistsError:
        sys.exit('文件已存在，未覆盖。')
    except Exception as exc:
        sys.exit('未完成生成，安全停止。错误类型为 '+type(exc).__name__)
