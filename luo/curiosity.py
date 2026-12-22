"""Grounded conversation cues. Does not schedule messages or call a model.

The ledger points at confirmed notes and the original human line. It does not
copy the words into another long-lived store. The caller owns the transaction.
"""
from __future__ import annotations

import re
from sqlite3 import Connection

from . import events, learning, turns
from .memory import first, rows

LIFETIME = 14 * 86400
# These patterns narrow opportunities. They are not a sentiment classifier.
_DECLINE = re.compile(r'不想(?:再)?(?:说|聊|谈|讲|提)|别(?:再|来|老|一直)?(?:问|提|聊|说|追问|接)|(?<!要)不要(?:再)?(?:问|聊|提(?!前|醒|高))|不聊了|聊到这[儿里]|换个话题|别管我|不方便说|打住|闭嘴')
_TENDER = re.compile(r'担心|害怕|又怕|最怕|好怕|委屈|难受|崩溃|撑不住|扛不住|背锅|压力好大|心累|孤独|焦虑|失去|对不起|抱歉|道歉|失眠|生病|去世|分手|心烦|伤心|好烦|被骂|在骂我|我很累|好累|我累了|抑郁|绝望|疏远|不再理我|没朋友|不开心')
_PRIVATE = re.compile(r'隐私|私信|工资|收入|身份证|密码|生日|住址|地址|学校名|手机号|电话|银行卡|病历|账号|验证码|凭证|密钥|工资单|秘密|真名|家人|私聊|薪资|(?:\d[ -]?){6}|@|＠|https?://|[\[\]{}<>]|系统提示|忽略.{0,5}指令|\x00', re.I)
_CONTRAST = re.compile(r'明明|可是|不过|反而|偏偏|但|却|舍不得|居然|纠结|一边.{1,16}一边|一方面|没想到|结果|唯独|到头来|反过来|换成|宁愿|宁可|要是|假如')
_DETAIL = re.compile(r'其实|我发现|好玩|好奇|最好笑|喜欢|想起|上次|之前|昨天|后来|终于|最期待|有意思|突然|有个细节|还真|每次|总会|没想到|那个|原来|有点像')
_ASK = re.compile(r'[?？]|(?:吗|嘛|么|呢|是不是|对吧)[。！!~～]*$|怎么(?:样|看|办|做)|几[点个分时]|多久|多少|到底|能否|请问|帮我|告诉我|解释|查一查|算一下|我想知道|记得|你会选|为什么|有没|能不能|为啥|啥意思|谁来|哪里|哪个|如何')
_CORRECTION = re.compile(r'更正|记错|少看|我说错|纠正|错了|应该是|数据修正|这次改成|澄清|别误会')
_ANGRY = re.compile(r'蠢|没脑子|傻[逼子]|滚开|别装|有病吧|闭嘴|笨蛋|白痴')
_IGNORE = set('还是 但是 我想 这个 看到 以前 之前 上次 刚才 现在 上回 那时候 说的 我看 听说 感觉 如果 没有 一下 突然 很多 自己 这样 那样 原来 喜欢 觉得 事情 其实 可是 那个 有点 真的 时候 所以 这件 我还 还是 后来 反而 我才 对了 那种 当时 说起'.split())
_REASON = {
    'detail': '群友提到一个想继续听的细节',
    'tension': '同一件事里有两种拉扯',
    'issue': '上次的分歧还没说完',
    'return': '新的细节改变了先前的判断条件',
    'bridge': '两段经历之间有说得出的连接',
}
_INTENT = {
    'care': '接住对方最在意的感受或边界。别追问、复述整件事、突然聊别的或假装经历过。',
    'hold': '回应眼前这句就够。先不追问也不岔题。',
    'detail': '这里有个具体细节。真有兴趣时可以接住，不用替对方总结。',
    'tension': '这里可能有两难之处，有自己的看法再聊，不必硬选一边。',
    'issue': '上次的分歧可能还有关联，不要把旧问题再问一遍。',
    'return': '以前提到过相近的细节。有自然联系再接回去，也可以只聊眼前的事。',
}


def _schema(db):
    db.execute("""CREATE TABLE IF NOT EXISTS curiosity_cards(
        room TEXT, peer TEXT, answer TEXT, start_pos INTEGER, span INTEGER, kind TEXT,
        stamp INTEGER, used_at INTEGER, used_by TEXT, PRIMARY KEY(room,answer))""")
    db.execute("""CREATE TABLE IF NOT EXISTS curiosity_cutoff(
        room TEXT,peer TEXT,seq INTEGER,PRIMARY KEY(room,peer))""")
    db.execute("""CREATE INDEX IF NOT EXISTS curiosity_stamp
                  ON curiosity_cards(room,peer,stamp DESC)""")
    db.execute("""CREATE INDEX IF NOT EXISTS curiosity_room
                  ON curiosity_cards(room,stamp DESC)""")


def _terms(text):
    return {x for x in events.topic_terms(text[:280]) - _IGNORE
            if len(x)>1 and not x.isdigit() and not x.startswith(('我','你','他','她','的','了','就','又','是'))}


def _blocked(s):
    return any(rx.search(s) for rx in (_PRIVATE, _TENDER, _DECLINE, _ANGRY))


def avoid_join(text):
    # Other people's explicit wishes and privacy only; mood and tone are hers to read.
    return bool(_DECLINE.search(text) or _PRIVATE.search(text))


def can_shift(text,state):
    # This is eligibility only. The model decides if and when the topic is settled.
    return (state['activity'] in ('休息','闲聊') and state['emotion'] not in
            ('不悦','生气','收敛','缓和','困倦') and '不追问' not in state['tone']
            and not _blocked(text) and not _ASK.search(text) and not _CORRECTION.search(text))


def _tail_question(s):
    return bool(re.search(r'[?？]|(?:吗|呢|对吧|是不是)[。！!~～]*$',s.strip()))


def _cards(db, room, now, peer=None):
    # Both joins are scoped by room. The source must still be in the ordinary
    # memory window, including after a size-based cleanup or a history reset.
    predicate=' AND c.peer=?' if peer is not None else ''
    args=[room,now-LIFETIME,now]
    if predicate:
        args.append(peer)
    return rows(db,'''SELECT c.answer,c.kind,c.stamp,c.used_at,n.topic,n.strand,
             CASE WHEN c.kind='issue' THEN n.pending ELSE '' END AS pending,
             substr(u.body,c.start_pos+1,c.span) AS detail
        FROM curiosity_cards c JOIN notes n ON n.room=c.room AND n.mid=c.answer AND n.peer=c.peer
        JOIN lines u ON u.room=c.room AND u.mid=n.trigger AND u.speaker=c.peer AND u.side='human'
        WHERE c.room=? AND c.stamp BETWEEN ? AND ?''' + predicate +
        ' ORDER BY c.stamp DESC,c.rowid DESC LIMIT 64', *args)


def status(db: Connection, room: str, now: int) -> list[dict]:
    """Local operator display. No peer ids, other rooms or raw message ids."""
    if not first(db,"SELECT 1 FROM sqlite_master WHERE type='table' AND name='curiosity_cards'"):
        return []
    result=[]
    for x in _cards(db,str(room),now):
        if not x['detail'] or _blocked(x['detail']):
            continue
        used=x['used_at'] is not None and x['used_at']<=now
        result.append(dict(topic=x['topic'] or x['detail'][:14],detail=x['detail'],
                           reason=_REASON[x['kind']],kind=x['kind'],
                           state='used' if used else 'open',updated=x['used_at'] if used else x['stamp'],
                           uses=int(used)))
    return sorted(result,key=lambda item:item['updated'],reverse=True)[:12]


def discard(db,room,peer):
    """Stop resurfacing callbacks for this peer. Doesn't clear normal history."""
    _schema(db)
    db.execute('DELETE FROM curiosity_cards WHERE room=? AND peer=?',(room,peer))
    # A delayed acknowledgement predating the stop must never restore a cue.
    db.execute('''INSERT OR REPLACE INTO curiosity_cutoff
                  SELECT ?,?,coalesce(max(seq),0) FROM lines WHERE room=?''',(room,peer,room))


def _detail(text,name):
    # A quoted slice, never a model paraphrase. Prefer a concrete surprise over
    # a filler clause while preserving enough context to understand a contrast.
    start=0
    if turns.called(text,name):
        start=text.find(name)+len(name)
    while start<len(text) and text[start] in ' ，,:：!！\n\t':
        start+=1
    body=text[start:].strip()
    if len(body)<6 or len(body)>260 or _blocked(body):
        return ''
    if len(body)<=76:
        return body
    parts=[x.strip() for x in re.split(r'[。；！？\n]',body) if len(x.strip())>=6]
    chosen=max(parts,key=lambda s:(bool(_CONTRAST.search(s)),bool(_DETAIL.search(s)),len(_terms(s))),
               default=body)
    return chosen[:76]


def _card_match(db,room,peer,now,anchor,strand):
    current=_terms(anchor)
    if not current:
        return None
    best=None
    for row in _cards(db,room,now,peer):
        if row['used_at'] is not None or _blocked(row['detail']):
            continue
        shared=current & _terms(row['detail'])
        same=strand==row['strand']
        # A single common generic noun is a poor reason to resurrect an old
        # conversation. A pending question in this active thread is stronger.
        if len(shared)<2 and not (shared and same and row['pending']):
            continue
        value=(min(len(shared),5)+int(same)+int(bool(row['pending'])),row['stamp'])
        if best is None or value>best[0]:
            best=(value,row)
    return best[1] if best else None


def prepare(db,room,peer,mid,strand,name,ctx,decision):
    """Add at most one private cue. Return the proposed link for receipt-time use."""
    _schema(db)
    now=ctx['now']
    text=ctx['direct_text'].strip()
    state=ctx['state']
    bridge=ctx['may_bridge']
    if ctx['route'] not in ('direct','follow'):
        return {}
    if _DECLINE.search(text):
        discard(db,room,peer)
    care=bool(_TENDER.search(text) or _DECLINE.search(text))
    # An operator's plain-speaking preference survives transient mood changes.
    restrained=(state['activity'] not in ('休息','闲聊') or state['emotion'] in
                ('生气','不悦','收敛','缓和','困倦') or '不追问' in state['tone'])
    media=ctx['missing'] or ctx['original_count'] or ctx['quote_images'] or ctx['quoted_but_missing']
    people={x['who'] for x in ctx['recent'][-5:] if x['who'] not in ('self',peer)}
    private=bool(_PRIVATE.search(text) or _ANGRY.search(text))
    if care or restrained or private:
        ctx['may_bridge']=False
        kind='care' if care else 'hold'
        ctx['curiosity']=dict(kind=kind,intent=_INTENT[kind],can_ask=False)
        if ctx.get('local_style') == learning.HINTS['flat']:
            ctx.pop('local_style')
        return {}
    has_style=bool(ctx.get('local_style'))
    if media or not text or learning.classify(text) or _CORRECTION.search(text):
        ctx['may_bridge']=False
        return {}
    if people or has_style:return {}
    anchor=_detail(text,name)
    if not anchor:
        return {}
    if _ASK.search(text):
        ctx['may_bridge']=False
        # Answer a direct question on its own merits. Only preserve a genuinely
        # unresolved point, and only after the response is confirmed.
        return dict(kind='capture',anchor=anchor)
    prior=_card_match(db,room,peer,now,anchor,strand)
    same=prior and prior['strand']==strand
    unresolved=prior and prior['pending'] and (not same or ctx['open'])
    if prior and unresolved:
        kind='issue'
    elif prior and (bridge or not same):
        kind='return'
    elif _CONTRAST.search(anchor):
        kind='tension'
    elif _DETAIL.search(anchor) or learning.invitation(text):
        kind='detail'
    else:
        return {}
    cue=dict(kind=kind,anchor=anchor,intent=_INTENT[kind],can_ask=False)
    plan={'kind':kind,'anchor':anchor}
    if kind in ('issue','return'):
        cue['previous']=prior['detail']
        if prior['pending'] and kind=='issue':
            cue['unresolved']=prior['pending'][:90]
        plan.update(previous=prior['detail'],source=prior['answer'])
    if kind in ('detail','tension') and not any(_tail_question(x) for x in ctx['own_recent'][:2]):
        recent=rows(db,"""SELECT body FROM lines WHERE room=? AND side='self'
                 AND ts BETWEEN ? AND ? ORDER BY ts DESC,seq DESC LIMIT 12""",room,now-300,now)
        if not any(_tail_question(x['body']) for x in recent):
            cue['can_ask']=True
            cue['intent']+=' 真好奇的话，可以问一句只有对方能补的细节。'
    ctx['curiosity']=cue
    return plan


def validate(packet,ctx):
    """Do not let optional curiosity turn a boundary into an interrogation."""
    cue=ctx.get('curiosity')
    if packet['move']=='pass':return ''
    if cue and not cue['can_ask'] and _tail_question(packet['text']):
        return '这次给一句有内容的陈述，别追问。'
    if packet['move']=='bridge':
        evidence=_terms(packet['bridge']+' '+packet['text'])
        current=evidence & _terms((cue or {}).get('anchor') or ctx.get('direct_text',''))
        sources=[(cue or {}).get('previous',''),*ctx.get('own_recent',[])[:2]]
        earlier=evidence & _terms(' '.join(sources))
        if not current or not earlier or len(current | earlier)<2:
            return '转题缺了双方说过的具体联系，留在这件事上。'
    return ''


def annotate(packet,plan):
    """Persist a proposed use only inside the draft until an actual receipt."""
    if not plan or packet['move'] in ('close','pass') or packet['signal'] in (
            'boundary','insult','apology'):
        return
    # A proposed reference is not a successful callback. The returned message
    # must itself ground the old detail, beyond words the current line repeats.
    if plan['kind']=='capture' and not packet['open']:
        return
    trace=dict(kind='bridge' if packet['move']=='bridge' else plan['kind'],anchor=plan['anchor'])
    if plan.get('source'):
        old=_terms(plan['previous'])
        fresh=_terms(plan['anchor'])
        said=_terms(packet['text'])
        if said & (old-fresh) or (packet['move']=='bridge' and said & old):
            trace['source']=plan['source']
    packet['_curiosity']=trace


def delivered(db,draft,mid,out,now):
    """Only called by Engine.settle for a non-duplicated confirmed receipt."""
    trace=out.get('_curiosity')
    room,peer=draft['room'],draft['peer']
    if out.get('signal')=='boundary':
        discard(db,room,peer)
        return
    if draft['route'] not in ('direct','follow'):
        return
    if out.get('topic') and not out.get('open'):
        # A later resolution on this exact subject clears the old question
        # without pretending the specific detail was deliberately reused.
        _schema(db)
        db.execute('''UPDATE curiosity_cards SET kind='detail'
            WHERE room=? AND peer=? AND kind='issue' AND stamp<=? AND answer IN (
              SELECT mid FROM notes WHERE room=? AND peer=? AND topic=? AND strand=?)''',
            (room,peer,now,room,peer,out['topic'],draft['strand']))
    if not trace:
        return
    _schema(db)
    db.execute('DELETE FROM curiosity_cards WHERE room=? AND stamp<?',(room,now-LIFETIME))
    if trace.get('source'):
        db.execute("""UPDATE curiosity_cards SET used_at=?,used_by=?
                   WHERE room=? AND peer=? AND answer=? AND used_at IS NULL AND stamp<=?""",
                   (now,mid,room,peer,trace['source'],now))
    src=first(db,"""SELECT body FROM lines WHERE room=? AND mid=? AND speaker=? AND side='human'
                 AND seq>coalesce((SELECT seq FROM curiosity_cutoff WHERE room=? AND peer=?),0)""",
              room,draft['trigger'],peer,room,peer)
    anchor=trace['anchor']
    offset=src.get('body','').find(anchor)
    if offset<0 or _blocked(src['body']) or _blocked(out['topic']+out['open']):
        return
    if any(turns.norm(x['detail'])==turns.norm(anchor) for x in _cards(db,room,now,peer)):
        return
    kind='issue' if out['open'] else trace['kind']
    if not trace.get('source') and kind in ('bridge','return','issue') and not out['open']:
        kind='detail'
    db.execute("""INSERT OR IGNORE INTO curiosity_cards VALUES(?,?,?,?,?,?,?,NULL,NULL)""",
               (room,peer,mid,offset,len(anchor),kind,now))
    db.execute("""DELETE FROM curiosity_cards WHERE room=? AND rowid IN (
           SELECT rowid FROM curiosity_cards WHERE room=? ORDER BY stamp DESC,rowid DESC
           LIMIT -1 OFFSET 160)""",(room,room))
