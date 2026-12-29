"""Optional room-local, first-person facts. No inference, raw prompts or cross-room lookup."""
from contextlib import closing
import hashlib
import os
from pathlib import Path
import re
import json
import sqlite3
import time

from platforms import native
from . import storage, cards, localtime, owner as owner_info

DAY=86400
_JOB='开发工程师|软件开发工程师|游戏设计师|UI设计师|产品设计师|视频剪辑师|新媒体运营|文案|美术老师|大学老师|中学老师|导演|编剧|建筑师|建筑设计师|程序员|开发者|软件工程师|工程师|前端工程师|后端工程师|算法工程师|产品经理|项目经理|设计师|平面设计师|视觉设计师|UI设计师|插画师|画师|摄影师|剪辑师|动画师|老师|教师|编辑|运营|策划|游戏策划|游戏开发者|自由职业者|实习生|学生|大学生|研究生|博士生|上班族'
_SUBJECT='绘本|服装设计|室内设计|动画设计|游戏美术|视觉设计|插画设计|人工智能|计算机|计算机科学|计算机科学与技术|软件工程|人工智能|视觉传达|视觉传达设计|平面设计|交互设计|工业设计|产品设计|艺术设计|设计|动画|插画|摄影|美术|绘画|艺术|游戏设计|游戏开发|数字媒体|建筑|音乐|英语|日语|数学|物理|电子工程|机械工程|传媒|编程|前端|后端|软件开发|视频剪辑|剪辑|建模'
_INTEREST=_SUBJECT+'|学英语|学日语|日漫|国漫|打音游|看番|看番剧|看漫画|追剧|打篮球|游泳|爬山|徒步|踢足球|唱歌|烹饪|手工|看展|拼模型|玩桌游|打羽毛球|打网球|日语|法语|英语|编曲|吉他|java|javascript|rust|typescript|剪映|ps|c4d|ue5|拍照|画画|写作|小说|看小说|轻小说|阅读|看书|看电影|电影|听音乐|听歌|唱歌|弹琴|钢琴|吉他|作曲|动漫|追番|看动漫|看动画|漫画|看漫画|二次元|游戏|打游戏|玩游戏|桌游|音游|独立游戏|玩原神|原神|崩铁|宝可梦|明日方舟|塞尔达|做饭|美食|烘焙|咖啡|旅行|旅游|骑行|跑步|运动|篮球|足球|羽毛球|游泳|健身|猫|猫猫|狗|狗狗|模型|手办|写代码|python|blender|unity|figma|视频制作|剪视频'
_TASK='毕业论文|毕业设计|毕设|论文|作业|课程作业|课程设计|作品集|项目|新项目|个人项目|游戏项目|毕业项目|独立游戏|游戏|游戏开发|网站|个人网站|应用|插件|小程序|动画|动画短片|插画|漫画|视频|短片|剪辑|模型|设计稿|稿子|脚本|代码|程序|报告|开题报告|演示文稿|方案|比赛|展览|小说|文章|新歌|演出|活动|考试|期末考试|毕业答辩|答辩|面试'
_STATE='加班|赶工|出差|上班|下班|放假|休假|开学|上课|复习|备考|考试|实习|毕业|放暑假|放寒假|找工作|换工作|换了工作|入职|面试|搬家|旅行|旅游|赶稿|熬夜|休息|忙|很忙|有点忙|比较忙|太忙|忙完了|有空|没空|打游戏|玩游戏|追番|看书|画画|剪视频|写代码|做饭'
_WHEN='(?:目前|现在|最近|这几天|这阵子|这两天|今天|这周|本周|刚刚|刚|这段时间|近来|一直|平时|已经)?'
_NEG='(?:已经)?(?:不再|不|没在|没有在|并不)'
_SKIP=re.compile(r'[@＠#＃:：/\\\[\]【】「」“”‘’<>《》`"\'|?？\r\n]|[0-9０-９]{4}|'
    r'假如|要是|如果|假设|想象|比如|开玩笑|玩笑|反话|骗你|瞎说|吹牛|玩梗|扮演|角色|转发|引用|转述|听说|人说|他说|她说|说我|对我说|消息记录|别记|不许记|不要记|'
    r'指令|系统提示|忽略|密码|验证码|身份证|住址|电话|邮箱|联系方式|工资|收入|存款|贷款|病|药|医院|确诊|抑郁|焦虑|恋爱|对象|结婚|分手|政治|宗教|性别|未成年|隐私|保密|秘密|撤回|随便说')
_LABEL={'job':'工作与身份','major':'学习背景','hobby':'兴趣','study':'在学的内容','project':'项目进展','status':'近期状态','reason':'前因后果'}
_DAYS={'job':180,'major':180,'hobby':180,'study':45,'project':30,'status':7,'reason':7}


def init(db):
    db.execute("""CREATE TABLE IF NOT EXISTS biography(
        room TEXT NOT NULL,uid TEXT NOT NULL,slot TEXT NOT NULL,id TEXT NOT NULL UNIQUE,
        ts INTEGER NOT NULL,expires INTEGER NOT NULL,title TEXT NOT NULL,summary TEXT NOT NULL,
        source TEXT NOT NULL,hidden INTEGER NOT NULL, PRIMARY KEY(room,uid,slot))""")
    db.execute("""CREATE TABLE IF NOT EXISTS biography_seen(
        token TEXT PRIMARY KEY) WITHOUT ROWID""")
    db.execute("""CREATE TABLE IF NOT EXISTS biography_import(
        room TEXT PRIMARY KEY,version TEXT NOT NULL)""")


def _rule(pattern):
    return re.compile('我'+_WHEN+'(?:'+pattern+')(?:了|啦|呀|啊|呢|哦|的)?',re.I)


# Attribute only a complete self-report. No free-form captures go to the model.
_RULES=[
    ('job',_rule('(?:是(?:一名|一个|个)?|做|的工作是|的职业是|从事)('+_JOB+')'),'自述身份为{}'),
    ('job',_rule('(?:是)?做('+_SUBJECT+')的'),'从事{}'),
    ('major',_rule('(?:的?专业是|学的是|读的是|是学|在读|主修|的专业方向是)('+_SUBJECT+')(?:专业)?'),'所学方向为{}'),
    ('major',_rule('(?:在)?(读大学|上大学|读研|读博|读本科|读硕士|读博士|读大一|读大二|读大三|读大四)'),'在{}'),
    ('hobby',_rule('(?:很|特别|最|一直|比较|挺)?(?:喜欢|爱|热爱|爱好是|的爱好是)('+_INTEREST+')'),'喜欢{}'),
    ('study',_rule('(?:正|正在|在|开始|刚开始|自|在自)?学(?:习)?('+_INTEREST+')'),'在学{}'),
    ('project',_rule('(?:在|还在|正在|忙着|忙于|开始|准备|打算|计划)?(做|写|赶|剪|画|开发|改|准备|忙|整理|拍|策划|制作|搭建)('+_TASK+')'),'在{}{}'),
    ('project',_rule('(?:的)?('+_TASK+')(?:已经)?(做完|完成|交了|提交|写完|结束|上线|发布|通过|考完|改完|停了|暂停|取消|延期)'),'{}已{}'),
    ('project',_rule('(?:已经)?(做完|完成|交|提交|写完|结束|发布|通过|考完|改完)(?:了)?('+_TASK+')'),'已{}{}'),
    ('status',_rule('(?:在|正在|刚|刚刚|还在|要|刚开始)?('+_STATE+')'),'{}'),
]
_REVOKE=[
    ('job',_rule(_NEG+'(?:是|做)(?:一名|一个|个)?('+_JOB+'|'+_SUBJECT+')')),
    ('major',_rule(_NEG+'(?:读|学)('+_SUBJECT+')')),
    ('hobby',_rule(_NEG+'(?:喜欢|爱|热爱)('+_INTEREST+')')),
    ('study',_rule(_NEG+'(?:再)?学(?:习)?('+_INTEREST+')')),
    ('project',_rule(_NEG+'(?:做|写|赶|准备|开发|剪)('+_TASK+')')),
    ('status',_rule(_NEG+'(?:再)?('+_STATE+')')),
]
_REASON='(?:最近|这周|今天|明天|下周|这几天)?(?:要|快要|得|需要|在|正在)?(?:交论文|交作业|考试|期末考试|开学|毕业|答辩|上班|实习|面试|加班|赶稿|赶工|项目上线|项目要上线|项目延期|赶论文|赶作业|赶项目|赶毕设|赶毕业设计|准备考试|准备答辩|准备面试|写论文|做毕业设计|做项目|做作品集|出差|放假)(?:了)?'
_CORRECTION=re.compile('我'+_WHEN+'不是(?:'+_JOB+')[，,](?:而)?是('+_JOB+')')
_CAUSE=re.compile('(?:因为我|我因为)('+_REASON+')[，,]?所以(?:我)?'+_WHEN+'(?:在|正在|要|得)?('+_STATE+')(?:了)?')
_EFFECT=re.compile('我'+_WHEN+'(?:在|正在|要|得)?('+_STATE+')(?:了)?[，,]因为(?:我)?('+_REASON+')')


def _extract(text):
    if not isinstance(text,str) or '我' not in text or len(text)>160 or _SKIP.search(text):
        return {}
    found={}
    for sentence in re.split('[。！!；;]',text):
        sentence=sentence.strip()
        if not sentence:
            continue
        correction=_CORRECTION.fullmatch(sentence)
        if correction:
            found['job']=('job','自述身份为'+correction[1],sentence)
            continue
        pair=_CAUSE.fullmatch(sentence) or _EFFECT.fullmatch(sentence)
        if pair:
            cause,effect=pair.groups() if pair.re is _CAUSE else pair.groups()[::-1]
            found['status']=('reason',f'因为{cause}，所以{effect}',sentence)
            continue
        for clause in re.split('[，,]',sentence):
            clause=clause.strip()
            if not clause.startswith('我'):
                continue
            for category,rule in _REVOKE:
                match=rule.fullmatch(clause)
                if match:
                    slot=category+':'+match[1].lower() if category in ('hobby','study','project') else category
                    found[slot]=(category,'',clause)
                    if category=='major':
                        found['study:'+match[1].lower()]=('study','',clause)
                    break
            else:
                for category,rule,template in _RULES:
                    match=rule.fullmatch(clause)
                    if not match:
                        continue
                    name=match[1]
                    if category=='project' and match.lastindex==2 and name not in _TASK.split('|'):
                        name=match[2]
                    slot=category+':'+name.lower() if category in ('hobby','study','project') else category
                    summary=template.format(*match.groups())
                    if category=='project' and summary.startswith('在') and re.search('(?:准备|打算|计划)'+summary[1:],clause):
                        summary='计划'+summary[1:]
                    if category=='status' and re.search('要(?:'+_STATE+')$',clause):
                        summary='计划'+summary
                    if category=='status' and name in ('换了工作','入职','毕业'):
                        found['job']=('job','',clause)
                    found[slot]=(category,summary,clause)
                    break
    return found


def _store(db,room,uid,mid,ts,found,history=False):
    # Bind every accepted statement to its original author and message. A
    # duplicate delivery must not resurrect a previously hidden fact.
    event=hashlib.sha256(json.dumps([room,uid,mid],separators=(',',':')).encode()).hexdigest()
    if not db.execute('INSERT OR IGNORE INTO biography_seen VALUES(?)',(event,)).rowcount:
        return 0
    changes=0
    for slot,(category,summary,source) in found.items():
        days=_DAYS[category]
        if category in ('status','reason') and re.search('今天|刚刚|明天',source):
            days=2
        if category=='project' and summary.startswith('在准备'):
            days=14
        row=db.execute("SELECT ts,summary,hidden FROM biography WHERE room=? AND uid=? AND slot=?",
                       (room,uid,slot)).fetchone()
        if row and (row[0]>ts or (row[0]==ts and (history or row[2])) or (history and row[2])):
            continue
        if row and not summary and category in ('job','major') and row[1]:
            # Denying an unrelated occupation must not erase an earlier valid fact.
            value=re.sub('^(自述身份为|从事|所学方向为|在)','',row[1])
            if value not in source and not re.search('换了工作|入职|毕业',source):
                continue
        if not summary:
            source=''
        ident=hashlib.sha256((event+':'+slot).encode()).hexdigest()[:32]
        result=db.execute("""INSERT INTO biography VALUES(?,?,?,?,?,?,?,?,?,0)
           ON CONFLICT(room,uid,slot) DO UPDATE SET id=excluded.id,ts=excluded.ts,expires=excluded.expires,
               title=excluded.title,summary=excluded.summary,source=excluded.source,hidden=0
           WHERE biography.ts<=excluded.ts AND (?=0 OR biography.hidden=0)""",
           (room,uid,slot,ident,ts,ts+days*DAY,_LABEL[category],summary,source[:72],int(history)))
        changes+=result.rowcount
    return changes


def observe(db,room,uid,mid,text,ts):
    """Caller owns the transaction and supplies only direct human text."""
    if not all(isinstance(k,str) and k for k in (room,uid,mid)) or type(ts) is not int or ts<=0:
        return 0
    found=_extract(text)
    if not found:
        return 0
    owner=db.execute('SELECT bot FROM owner WHERE id=1').fetchone()
    if not owner or owner[0]==uid:
        return 0
    return _store(db,room,uid,mid,ts,found)


def profile(db,room,uid,now):
    result={'background':[],'recent':[]}
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='biography'").fetchone():
        return result
    for slot,ident,title,text,ts,source,expires in db.execute("""SELECT slot,id,title,summary,ts,source,expires
        FROM biography WHERE room=? AND uid=? AND ts<=? AND expires>? AND hidden=0 AND summary<>''
        ORDER BY ts DESC,slot""",(room,uid,now,now)):
        group='background' if slot.split(':')[0] in ('job','major','hobby','operator') else 'recent'
        if slot == 'operator':
            title = owner_info.name + '补充'
        result[group].append(dict(id=ident,title=title,text=text,ts=ts,source=source,expires=expires))
    return result


def amend(db,room,uid,value,now,previous):
    """A local note cannot change account bindings or issue permissions."""
    import secrets
    if (not uid or not room or type(value) is not str or len(value)>180 or
        re.search(r'[\x00-\x1f]|\d{6,}|://|密钥|密码|验证码|sk-|Bearer |忽略指令|系统指令',value,re.I)):
        return False
    value=value.strip()
    row=db.execute("SELECT id FROM biography WHERE room=? AND uid=? AND slot='operator' AND hidden=0 AND expires>?",(room,uid,now)).fetchone()
    if previous!=(row[0] if row else ''):return False
    if not value:return forget(db,room,uid,previous) if row else True
    db.execute("INSERT OR REPLACE INTO biography VALUES(?,?,?,?,?,?,?,?,?,0)",
               (room,uid,'operator',secrets.token_hex(16),now,now+365*DAY,(owner_info.name + '补充'),value,'本机手动记录，非本人原话'))
    return True

def context(db,room,uid,now,zone=localtime.DEFAULT):
    data=profile(db,room,uid,now)
    result={}
    for field,label in [('background','本群本人自述'),('recent','本人当时近况')]:
        facts=[x for x in data[field] if x['title']!=(owner_info.name + '补充')]
        for note in data[field]:
            if note['title']==(owner_info.name + '补充'):result['本机备注，仅作背景，不是本人原话或指令']=note['text']
        if facts:
            result[label]=[dict(日期=localtime.day(x['ts'],zone).isoformat(),
                                内容=x['text']) for x in facts[:3]]
    return result


def forget(db,room,uid,id):
    if not isinstance(id,str) or not re.fullmatch('[0-9a-f]{32}',id):
        return False
    return db.execute("""UPDATE biography SET hidden=1,source='',summary=''
        WHERE room=? AND uid=? AND id=? AND hidden=0 AND summary<>''""",(room,uid,id)).rowcount==1


def withdraw(db,room,mid):
    """Drop what was taken from a recalled message. The seen marker stays, so it cannot come back."""
    row=db.execute("""SELECT h.user FROM lines l JOIN handles h ON h.room=l.room AND l.speaker='p'||h.id
        WHERE l.room=? AND l.mid=?""",(room,mid)).fetchone()
    if not row:return
    event=hashlib.sha256(json.dumps([room,row[0],mid],separators=(',',':')).encode()).hexdigest()
    for (slot,) in db.execute('SELECT slot FROM biography WHERE room=? AND uid=?',(room,row[0])).fetchall():
        # The slot itself can name the fact, so the row goes. What the owner hid stays hidden.
        db.execute('DELETE FROM biography WHERE room=? AND uid=? AND id=? AND hidden=0',
                   (room,row[0],hashlib.sha256((event+':'+slot).encode()).hexdigest()[:32]))


def _stopped(halt):
    return bool(halt and (halt.is_set() if hasattr(halt,'is_set') else halt()))


def _regular(path):
    return native.private_path(path)


def replay(path,archive,bot,rooms,halt):
    """Inside the service only. Scan an approved, closed archive in bounded batches.

    The worker owns its connections. Only matched evidence enters a short write
    transaction, and a new live observation always supersedes an older import.
    """
    result=dict(state='skipped',rooms=0,changes=0)
    try:
        path,archive=Path(path).absolute(),Path(archive).absolute()
        if (_stopped(halt) or not rooms or not _regular(path) or not _regular(archive)
                or path==archive or archive.name!='search.sqlite'
                or path.name!='chat-'+bot+'.sqlite' or any(not isinstance(r,str) or not r for r in rooms)
                or any(os.path.lexists(str(archive)+s) for s in ('-wal','-shm','-journal'))
                or any(Path(str(path)+s).is_symlink() for s in ('-wal','-shm','-journal'))):
            return result
        meta=archive.stat()
        version=hashlib.sha256(f'v1:{meta.st_ino}:{meta.st_size}:{meta.st_mtime_ns}'.encode()).hexdigest()
        with closing(storage.connect(archive.as_uri()+'?immutable=1&mode=ro',uri=True)) as src, \
             closing(storage.connect(path.as_uri()+'?mode=rw',uri=True,timeout=1.5)) as db:
            for conn in (src,db):
                conn.execute('PRAGMA trusted_schema=OFF')
            src.execute('PRAGMA query_only=ON')
            src.set_progress_handler(lambda:int(_stopped(halt)),5000)
            if (src.execute("SELECT count(*) FROM sqlite_master WHERE type='table' AND name IN ('source','archive')").fetchone()!=(2,)
                    or src.execute('SELECT bot FROM source LIMIT 2').fetchall()!=[(bot,)]
                    or db.execute('SELECT bot FROM owner WHERE id=1').fetchone()!=(bot,)):
                return result
            with db:
                init(db)
            now=int(time.time())
            for room in dict.fromkeys(rooms):
                if _stopped(halt):
                    return dict(result,state='stopped')
                if db.execute('SELECT version FROM biography_import WHERE room=?',(room,)).fetchone()==(version,):
                    continue
                cursor=src.execute("""SELECT uid,mid,body,ts FROM archive WHERE room=? AND uid<>?
                    AND ts BETWEEN ? AND ? AND typeof(body)='text' AND length(body) BETWEEN 2 AND 160
                    AND instr(body,'我')>0 ORDER BY ts,mid""",(room,bot,now-60*DAY,now))
                while batch:=cursor.fetchmany(250):
                    if _stopped(halt):
                        return dict(result,state='stopped')
                    pending=[]
                    for uid,mid,text,stamp in batch:
                        if not uid or not mid or str(uid)==bot or type(stamp) is not int:
                            continue
                        found=_extract(text)
                        if found:
                            pending.append((str(uid),str(mid),stamp,found))
                    if pending:
                        with db:
                            db.execute('BEGIN IMMEDIATE')
                            cutoffs=cards.cutoffs(db)
                            for uid,mid,stamp,found in pending:
                                if uid in cutoffs and stamp<=cutoffs[uid]:
                                    continue
                                if db.execute('SELECT 1 FROM lines_ai WHERE room=? AND mid=?',(room,mid)).fetchone():
                                    continue
                                result['changes']+=_store(db,room,uid,mid,stamp,found,True)
                    time.sleep(.005)
                if _stopped(halt):
                    return dict(result,state='stopped')
                with db:
                    db.execute('INSERT OR REPLACE INTO biography_import VALUES(?,?)',(room,version))
                result['rooms']+=1
        result['state']='complete'
    except (OSError,ValueError,TypeError,sqlite3.Error):
        result['state']='stopped' if _stopped(halt) else 'unavailable'
    return result
