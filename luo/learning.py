"""Learn one reversible speaking preference per room from confirmed QQ replies.

Only the engine may confirm a delivery. No generated drafts, feedback text or
personal profiles are copied here. Transactions belong to the caller.
"""
from __future__ import annotations

from collections import Counter
import json
import re

from .turns import norm
from .memory import first, rows


DAY=86400
# Only these reversible changes are eligible. Nothing said in a group can extend them.
HINTS={
    'flat':'从对方刚提的小事里挑一处你真在意的，给个有点偏心的判断。说到两难的地方就停，别急着替人想通。',
    'echo':'读一遍用过的理由，挑一个上轮没出现的新条件。确实没有增量时就收住。',
    'interview':'先给一个自己愿意承担的具体判断。别把球丢给对方，这次可以用陈述句收尾。',
    'lecture':'只保留回答所需的那个例子，口语短一点。数字和纠错别省掉。',
    'memory':'回忆时先核对发言人、时间和修正记录，区分原话与推测。没有依据时直说不记得哪一部分。',
}
NEG={
    'flat':r'每次都(?:是|得|要)?我(?:来)?(?:找|起|开)话题|你就不能主动点|你又把天聊死了|你怎么从来不问我|别总等我开口',
    'echo':r'你又在复读|你又复读|别再?复读|别当复读机|别一直重复|你怎么又说一遍|你刚说过了|又把刚才的话说了一遍|你已经说过了|又在重复自己',
    'interview':r'别老反问|怎么又反问|别总问我|别再问我了|你怎么老问|别老问我|别一直问|别句句都问',
    'lecture':r'能不能说短点|能不能说短一点|能不能简短点|你话太多了|别写小作文|你又在说教|别给我上课|你又长篇大论',
    'memory':r'你记错了|你记反了|你把人记错了|你又记串了|我没说过这句话|[这那](?:句话|个)?不是我说的',
}
POS=re.compile(r'这次说清楚了|这个例子好|这回听懂了|这次你记对了|这下我懂了|这就说到点上了|这回说到点上了|这个角度好|这个问题问得好|这句有意思|这梗可以|这就有意思了')
ELAB=re.compile(r'要是|如果|那假如|换个情况|举个例子|可我觉得|但这样|我想到|有个反例|我补充|我刚查了')
AMBIG=re.compile(r'没(?:有)?说(?!过这句话)|没(?:有)?觉得|没(?:有)?嫌|并非|我没这意思|不是在|并不|我(?:自己)?记错了|有人说|他[说问]|她[说问]|转述|引用|不是说你|不是你|如果你|假如你|“|「|『|://|\[|["\x00-\x09]')



def classify(text):
    if not isinstance(text,str) or len(text)>220 or AMBIG.search(text):
        return ''
    clean=norm(text)
    labels=[k for k,rx in NEG.items() if re.search(rx,clean)]
    if len(labels)==1:
        return labels[0]
    if not labels and POS.search(clean) and not re.search(
            r'好(?:像|差|烂|敷衍|不过|难|假|怪|什么|个|才怪)|不对|才怪|错了|但|然而|反了|没听懂|看不懂|不太|并没有|讽刺|阴阳|[?？]',text):
        return 'good'
    return ''


OPENING=re.compile(r'我(?:其实|有点|偏偏|总是|也|一直|倒是|反而|更|又|就|还是|真|宁可|最|现在|自己|突然|可|不太|挺|蛮){0,3}(?:喜欢|想|爱|纠结|觉得|讨厌|舍不得|在乎|在意|发现|怕|更愿意|希望|偏向|嫌|宁愿|心动|怀念|不想|就想)|我.{1,22}(?:可是|但是|反而|却|又怕|又舍不得|偏偏)')
EXCLUDE=re.compile(r'别问|不想聊|别再|别聊|不聊|不想说|别回|别说|不舒服|难受|抱歉|对不起|委屈|撑不住|扛不住|背锅|痛苦|失眠|焦虑|抑郁|生病|去世|伤心|好累|不开心|不高兴|气死|崩溃|救命|骂|没脑子|蠢|[?？]|更正|记错|算错|几点|多少|多久|怎么做|怎么算|求助|请问|能不能帮|为什么|帮我|怎么回事')


def invitation(text):
    return bool(isinstance(text,str) and 9<=len(text)<=180 and not AMBIG.search(text)
                and not EXCLUDE.search(text) and OPENING.search(text) and not classify(text))


_ISSUES = {
    'echo': '重复旧话', 'lecture': '说得太长', 'memory': '记混了细节',
    'interview': '反问太多', 'flat': '没把话接下去',
}
_REASONS = {
    'operator_auto': '已恢复自动学习，从新的回复开始记录反馈。',
    'operator_frozen': '已冻结，保留当前说话习惯，停止记录新反馈。',
    'operator_off': '已关闭，本群恢复默认说话习惯，停止记录新反馈。',
    'operator_rollback': '已手动撤回本次调整，两天内不再自动调整。',
    'post_release_regression': '调整后最近的反馈中仍有至少两人明确不满意，已撤回，暂停学习两天。',
    'cooldown_complete': '两天已过，从新的回复开始观察。',
    'recheck_due': '这次调整已满三十天，恢复默认说话习惯，重新观察。',
}


def init(db):
    # Keep the previous installation's data untouched. Only its explicit
    # opt-out or freeze setting is inherited, never an old suggestion.
    for sql in (
        """CREATE TABLE IF NOT EXISTS style_state(
            room TEXT PRIMARY KEY, phase TEXT, issue TEXT, version INTEGER,
            started INTEGER, mode TEXT, delivered INTEGER)""",
        """CREATE TABLE IF NOT EXISTS style_receipts(
            room TEXT, mid TEXT, peer TEXT, sent INTEGER, version INTEGER,
            label TEXT, stamp INTEGER, PRIMARY KEY(room,mid))""",
        """CREATE TABLE IF NOT EXISTS style_changes(
            room TEXT, version INTEGER, stamp INTEGER, phase TEXT, issue TEXT,
            previous TEXT, reason TEXT, summary TEXT, metrics TEXT, PRIMARY KEY(room,version))""",
        "CREATE INDEX IF NOT EXISTS style_sent ON style_receipts(room,sent DESC)",
        "CREATE INDEX IF NOT EXISTS style_recent_labels ON style_receipts(room,version,stamp DESC)",
    ):
        db.execute(sql)


def _state(db, room):
    init(db)
    state = first(db, 'SELECT * FROM style_state WHERE room=?', room)
    if state:
        return state
    mode = 'auto'
    if first(db, "SELECT 1 FROM sqlite_master WHERE type='table' AND name='lesson_state'"):
        legacy = first(db, 'SELECT mode FROM lesson_state WHERE room=?', room)
        if legacy.get('mode') in ('off', 'frozen'):
            mode = legacy['mode']
    return dict(room=room, phase='observe', issue='', version=0, started=0, mode=mode, delivered=0)


def _recent(db, state):
    return rows(db, """SELECT peer,label,stamp FROM style_receipts
        WHERE room=? AND version=? AND label<>'' ORDER BY stamp DESC,rowid DESC LIMIT 80""",
        state['room'], state['version'])


def _metrics(state, samples):
    return dict(delivered=state['delivered'], labels=dict(Counter(x['label'] for x in samples)),
                people=len({x['peer'] for x in samples}))


def status(db, room):
    """Return aggregate counts and decisions only. Never return message or member IDs."""
    s = _state(db, room)
    changes = rows(db, """SELECT version,stamp,phase,issue,previous,reason,summary,metrics
        FROM style_changes WHERE room=? ORDER BY version DESC LIMIT 12""", room)
    for row in changes:
        row['metrics'] = json.loads(row['metrics'])
    return dict(mode=s['mode'], phase=s['phase'], issue=s['issue'], version=s['version'],
                started=s['started'], recipe=HINTS.get(s['issue'], ''),
                canRollback=s['issue'] in HINTS, changes=changes, **_metrics(s, _recent(db, s)))


def _change(db, state, phase, issue, now, reason, *, mode=None, summary=''):
    room, version = state['room'], state['version'] + 1
    metrics = _metrics(state, _recent(db, state))
    db.execute("""INSERT INTO style_changes VALUES(?,?,?,?,?,?,?,?,?)""",
               (room, version, now, phase, issue, state['issue'], reason,
                summary or _REASONS[reason], json.dumps(metrics, separators=(',', ':'))))
    db.execute("""INSERT OR REPLACE INTO style_state VALUES(?,?,?,?,?,?,0)""",
               (room, phase, issue, version, now, mode or state['mode']))
    # No old pending delivery or already counted feedback survives a transition.
    db.execute('DELETE FROM style_receipts WHERE room=?', (room,))
    db.execute('DELETE FROM style_changes WHERE room=? AND version<=?', (room, version - 64))
    return _state(db, room)


def control(db, room, mode, now):
    """The local operator may hold a hint, disable it, or remove it immediately."""
    if mode not in {'off', 'auto', 'frozen', 'rollback'}:
        raise ValueError('mode')
    s = _state(db, room)
    if mode == 'rollback':
        if s['issue']:
            _change(db, s, 'cooldown', '', now, 'operator_rollback')
    elif mode != s['mode']:
        if mode == 'off':
            _change(db, s, 'observe', '', now, 'operator_off', mode='off')
        else:
            _change(db, s, s['phase'], s['issue'], now, 'operator_' + mode, mode=mode)
    return status(db, room)


def _tick(db, s, now):
    if s['mode'] == 'auto':
        if s['phase'] == 'cooldown' and now - s['started'] >= 2 * DAY:
            return _change(db, s, 'observe', '', now, 'cooldown_complete')
        if s['phase'] == 'active' and now - s['started'] >= 30 * DAY:
            return _change(db, s, 'observe', '', now, 'recheck_due')
    return s


def plan(db, room, peer, mid, now, *, context=None):
    """Attach at most one existing cue. No assignment, replay or model call."""
    s = _tick(db, _state(db, room), now)
    if s['mode'] == 'off' or s['phase'] == 'cooldown':
        return None
    if context is not None and s['issue'] == 'flat':
        if (not invitation(context.get('direct_text', '')) or context.get('missing')
                or context.get('original_count') or context.get('quote_images')
                or context.get('quoted_but_missing')
                or context.get('state', {}).get('emotion') in ('生气', '不悦', '收敛', '困倦')):
            return None
    return dict(version=s['version'], hint=HINTS.get(s['issue'], ''))


def delivered(db, room, peer, mid, stamp, decision):
    """Register a real outbound receipt, at most once and only for its original style."""
    if (not isinstance(decision, dict) or type(decision.get('version')) is not int
            or not peer or not mid or str(mid) == '0'):
        return
    s = _tick(db, _state(db, room), stamp)
    if (s['mode'] != 'auto' or s['phase'] == 'cooldown' or s['version'] != decision['version']
            or stamp < s['started']):
        return
    # Confirmed IDs are retained for deduplication, never as training text.
    db.execute('DELETE FROM style_receipts WHERE room=? AND sent<?', (room, stamp - 7 * DAY - 360))
    inserted = db.execute("""INSERT OR IGNORE INTO style_receipts
        VALUES(?,?,?,?,?,NULL,NULL)""", (room, mid, peer, stamp, s['version']))
    if inserted.rowcount:
        db.execute("""INSERT INTO style_state VALUES(?,?,?,?,?,?,1)
            ON CONFLICT(room) DO UPDATE SET delivered=delivered+1""",
            (room, s['phase'], s['issue'], s['version'], s['started'], s['mode']))


def _evaluate(db, s, now, label):
    # Neither a lack of replies, a factual disagreement nor a longer conversation
    # is evidence for changing the group's style.
    if label not in NEG:
        return
    recent = [x for x in _recent(db, s) if 0 <= now - x['stamp'] <= 7 * DAY]
    if s['phase'] == 'active':
        bad = [x for x in recent[:6] if x['label'] in NEG]
        if len({x['peer'] for x in bad}) >= 2:
            _change(db, s, 'cooldown', '', now, 'post_release_regression')
        return
    same = [x for x in recent if x['label'] == label]
    people = len({x['peer'] for x in same})
    if len(same) >= 3 and people >= 2 and now - same[-1]['stamp'] >= 1800:
        summary = f"近七天，{people} 位群友共 {len(same)} 次指出{_ISSUES[label]}，已调整本群的表达方式。"
        _change(db, s, 'active', label, now, 'repeated_' + label, summary=summary)


def _has_lines(db):
    return bool(first(db, "SELECT 1 FROM sqlite_master WHERE type='table' AND name='lines'"))


def _continued(db, room, mid, text):
    if (not isinstance(text, str) or not 10 <= len(text) <= 220 or AMBIG.search(text)
            or not ELAB.search(text)):
        return False
    if not _has_lines(db):
        return False
    from .events import topic_terms
    old = first(db, "SELECT body FROM lines WHERE room=? AND mid=? AND side='self'", room, mid)
    return bool(old and len(topic_terms(old['body']) & topic_terms(text)) >= 2)


def observe(db, room, peer, text, reply_to, now):
    """Consume at most one response to an acknowledged turn by the same peer."""
    s = _tick(db, _state(db, room), now)
    if s['mode'] != 'auto' or s['phase'] == 'cooldown':
        return ''
    # Unquoted follow-ups must refer to the most recent tracked reply in this
    # room. A quote can instead identify an earlier reply to the same person.
    params = [room, s['version'], now - 360, now]
    sql = """SELECT mid,peer,label FROM style_receipts
             WHERE room=? AND version=? AND sent BETWEEN ? AND ?"""
    if reply_to:
        sql += ' AND mid=?'
        params.append(str(reply_to))
    prev = first(db, sql + ' ORDER BY sent DESC,rowid DESC LIMIT 1', *params)
    if not prev or prev['peer'] != peer or prev['label'] is not None:
        return ''
    mid = prev['mid']
    if not reply_to and _has_lines(db):
        # A later group interjection or proactive post is not a learning
        # receipt. Do not credit its reaction to an older direct response.
        last = first(db, """SELECT mid FROM lines WHERE room=? AND side='self'
                     AND ts BETWEEN ? AND ? ORDER BY ts DESC,seq DESC LIMIT 1""",
                     room, now - 360, now)
        if last and last['mid'] != mid:
            return ''
    label = classify(text)
    if not label and _continued(db, room, mid, text):
        label = 'continued'
    # No more than one counted signal per speaker per ten minutes.
    if label and first(db, """SELECT 1 FROM style_receipts WHERE room=? AND peer=?
                 AND stamp>? AND label<>'' LIMIT 1""", room, peer, now - 600):
        label = ''
    used = db.execute("""UPDATE style_receipts SET label=?,stamp=?
        WHERE room=? AND mid=? AND version=? AND label IS NULL""",
        (label, now, room, mid, s['version']))
    if used.rowcount and label:
        _evaluate(db, s, now, label)
        return label
    return ''
