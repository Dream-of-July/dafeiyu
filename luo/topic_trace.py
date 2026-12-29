"""Traceable room-local topic labels for the operator. Nothing goes to the model."""
from contextlib import closing
from heapq import merge
import os
import re
import sqlite3
from platforms import native
import time

from . import storage, cards, localtime
from .group_memory import LABELS

# Only literal labels and search terms leave this module. Never return a fragment
# of arbitrary member text or a captured name as a clickable search term.
_TERMS = {
    'bilibili':'哔哩哔哩 bilibili B站 UP主',
    'game':'游戏 开黑 手游 联机 抽卡 原神 崩铁 绝区零 明日方舟 王者荣耀 英雄联盟 Steam 任天堂 塞尔达 宝可梦 Minecraft',
    'ai_tech':'人工智能 大语言模型 大模型 机器学习 神经网络 ChatGPT OpenAI Claude Gemini DeepSeek AI GPT LLM',
    'animation':'动画 漫画 二次元 动漫 新番 追番 番剧 补番 声优 国漫 日漫 轻小说',
    'music':'音乐 歌单 歌曲 唱歌 作曲 作词 演唱会 专辑 乐队 吉他 钢琴 网易云 翻唱',
    'humor':'表情包 玩梗 段子 冷笑话 谐音梗',
    'photography':'摄影 相机 拍照 镜头 光圈 焦段 修图 快门',
    'film':'电影 影院 院线 影评 票房 纪录片',
    'video':'剪辑 剪映 后期制作 调色 运镜 Premiere',
    'design':'设计 海报 排版 原型图 字体 建模 渲染 Figma Blender',
    'drawing':'绘画 画画 画师 原画 插画 线稿 水彩 速写',
    'code':'编程 写代码 写程序 写脚本 开源 程序员 Python JavaScript GitHub TypeScript 代码库',
    'hardware':'电脑 显卡 键盘 主板 内存条 固态硬盘 台式机 笔记本电脑 处理器 CPU GPU',
    'devices':'手机 平板 耳机 充电宝 iPhone iPad MacBook 安卓 折叠屏',
    'books':'读书 看书 小说 阅读 书单 出版社 书店 实体书',
    'sport':'跑步 篮球 足球 网球 游泳 运动会 健身 羽毛球 乒乓球 骑行',
    'food':'做饭 美食 烘焙 火锅 烧烤 奶茶 咖啡 甜品 面包',
    'pets':'宠物 养猫 养狗 幼猫 猫猫 猫咪 小猫 小狗 狗狗 猫粮 狗粮 铲屎官',
    'travel':'旅行 旅游 自驾 景点 旅行团 度假 出游',
    'creative':'写作 创作 写小说 同人文 同人本 写稿 征文',
    'model':'手办 拼装 高达模型 盲盒 周边商品',
    'live':'直播 主播 开播 下播 虚拟主播 VTuber',
}
_INDEX = {term.lower():(key,term) for key,words in _TERMS.items() for term in words.split()}
_TOKEN = re.compile('|'.join(r'(?<![a-z])'+re.escape(k)+r'(?![a-z])' if k.isascii()
                           else re.escape(k) for k in sorted(_INDEX,key=len,reverse=True)), re.I|re.ASCII)
_SKIP = re.compile(r'https?://|www\.|\[CQ:|^[/!！#>]|转发|聊天记录|原消息|回复[：:]|系统提示|'
                   r'忽略.*(?:指令|提示|设定)|<[^>]+>|[＠@]|\d{5}|密码|密钥|账号|验证码|手机号|'
                   r'微信号|身份证|个人信息|住址|银行卡|电话|邮箱|私聊|保密|密码|病历|隐私|token=|bearer ',re.I)
_PLACEHOLDER = re.compile(r'\[[^\]]*\]|【[^】]*】')
_LIMIT = 500


def _archived(path,bot,room,uid,start,end,withdrawn):
    try:
        if (not native.private_path(path) or path.parent.is_symlink()
                or any(os.path.lexists(str(path)+part) for part in ('-wal','-shm','-journal'))):
            return
        with closing(storage.connect(path.absolute().as_uri()+'?immutable=1&mode=ro',uri=True)) as db:
            db.execute('PRAGMA trusted_schema=OFF')
            db.execute('PRAGMA query_only=ON')
            deadline=time.monotonic()+.5
            db.set_progress_handler(lambda:int(time.monotonic()>deadline),2000)
            if db.execute('SELECT bot FROM source LIMIT 2').fetchall()!=[(bot,)]:
                return
            db.create_function('visible_mid',1,lambda mid:str(mid) not in withdrawn)
            yield from db.execute("""SELECT mid,ts,CASE WHEN length(body)<=700 THEN body END FROM archive
                WHERE room=? AND uid=? AND ts BETWEEN ? AND ? AND visible_mid(mid)
                ORDER BY ts DESC,mid DESC LIMIT ?""",
                (room,uid,start,end,_LIMIT))
    except (sqlite3.Error,OSError,ValueError):
        # An absent, locked or unusable old archive must not break live member details.
        return


def topics(db,path,bot,room,uid,now,zone=localtime.DEFAULT):
    if not uid or uid==bot or db.execute('SELECT bot FROM owner WHERE id=1').fetchone()!=(bot,):
        return []
    start=max(now-60*86400, cards.cutoffs(db).get(uid,-1)+1)
    withdrawn={str(mid) for mid, in db.execute('SELECT mid FROM withdrawn WHERE room=?',(room,))}
    local=db.execute("""SELECT mid,ts,CASE WHEN length(body)<=700 THEN body END FROM lines
        WHERE room=? AND side='human' AND speaker=(SELECT 'p'||id FROM handles WHERE room=? AND user=?)
        AND ts BETWEEN ? AND ? AND NOT EXISTS(SELECT 1 FROM withdrawn w WHERE w.room=lines.room AND w.mid=lines.mid)
        ORDER BY ts DESC,seq DESC LIMIT ?""",(room,room,uid,start,now,_LIMIT))
    seen=set()
    groups={}
    with closing(local),closing(_archived(path,bot,room,uid,start,now,withdrawn)) as old:
        for mid,stamp,body in merge(local,old,key=lambda row:row[1],reverse=True):
            if str(mid) in seen:
                continue
            seen.add(str(mid))
            if isinstance(body,str) and type(stamp) is int and not _SKIP.search(body.strip()):
                content=_PLACEHOLDER.sub(' ',body)
                hits=set()
                for match in _TOKEN.finditer(content):
                    code,keyword=_INDEX[match.group().lower()]
                    if code in hits:
                        continue
                    hits.add(code)
                    data=groups.setdefault(code,(keyword,stamp,set(),set()))
                    data[2].add(localtime.day(stamp,zone))
                    data[3].add(content.strip())
            if len(seen)>=_LIMIT:
                break
    result=[]
    for code,(keyword,stamp,days,distinct) in groups.items():
        if len(days)>=2 or len(distinct)>=3:
            result.append((len(days),len(distinct),stamp,code,keyword))
    result.sort(key=lambda x:(-x[0],-x[1],-x[2],x[3]))
    return [dict(label=LABELS[code],keyword=keyword,ts=stamp,days=days)
            for days,_,stamp,code,keyword in result[:4]]
