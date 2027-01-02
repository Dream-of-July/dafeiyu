"""Read-only, room-scoped member history and evidence for the local workbench."""
import re
import json
import time

from . import character
from . import curiosity, group_memory, learning, localtime, musing, rhythm
from .memory import first, rows


_ROUTES = {
    'direct': '群友直接点名、提及或引用了{character}',
    'follow': '同一位群友接着聊',
    'group_follow': '另一位群友接上了之前的话题',
    'join': '{character}主动参与群里正在聊的话题',
    'share': '{character}主动分享公开内容',
    'addressed': '群友直接点名、提及或引用了{character}',
    'talk': '刚跟{pronoun}聊过的群友又说话了',
    'mention': '群友提到了{character}',
    'missed': '睡醒后补看之前叫{pronoun}的消息',
    'glance': '没人叫{pronoun}，翻群时自己想说',
    'lull': '群里安静了一阵，{pronoun}起了个头',
    'chain': '大家在刷同一句，{pronoun}跟着刷',
}
_MOVES = {'answer': '回答', 'counter': '提出不同看法', 'concede': '认同对方',
          'extend': '补充', 'correct': '纠正', 'bridge': '转到相关话题',
          'react': '回应', 'close': '收尾', 'share': '分享'}
_RESULTS = {'queued': '已排队', 'thinking': '正在准备回复', 'sending': '正在发送，等待回执',
            'unknown': '发送结果未确认', 'failed': '处理失败', 'skipped': '已跳过',
            'silent': '未回复', 'history': '已归入历史记录'}
_REASONS = {
    'seen': '看到了，没有单独回这条',
    'other_target': '消息在回复其他人', 'unclear_target': '无法确认回复对象',
    'other_name': '可能在叫其他人', 'stop': '群友要求暂停对话', 'paused': '对话处于暂停期',
    'closed': '先前话题已收尾', 'listen': '未触发接话', 'cooldown': '主动接话还在冷却',
    'in_flight': '上一条回复还在发送', 'away': '暂时离开', 'empty': '消息为空',
    'unreadable': '内容无法读取', 'pass': '本轮选择不接话', 'invalid': '消息格式无效',
    'duplicate': '消息已处理', 'self': '自己的消息', 'give_space': '给群友留出空间',
    'grouped':'和同一人连续发来的短消息合并处理', 'burst':'两分钟内已回复八次，暂时不再接话', 'stale':'群里已有更多消息，避免接错话',
    'nothing_new': '没有新的内容可补充', 'budget': '本轮超出可用额度',
    'timeout': '模型请求超时', 'transport': '模型连接失败', 'model_error': '模型请求出错',
    'invalid_output': '模型输出未通过检查', 'bad_response': '模型响应格式异常',
    'rejected': '请求被拒绝', 'interrupted': '处理被中断', 'worker_error': '处理过程出错',
    'receipt_unknown': '未取得有效回执', 'send_failed': '发送失败', 'expired': '已超时',
    'disconnected': '连接已断开', 'revoked': '消息已撤回', 'invalid_target': '发送对象无效',
    'invalid_image': '图片不可用', 'images_too_large': '图片过大', 'text_only': '模型仅支持文字',
    'input_too_large': '输入过长', 'output_limit': '输出超出限制', 'not_configured': '模型未配置',
}
_FEEDBACK = {**learning._ISSUES, 'continued': '继续了之前的话题', 'good': '给出了正面回应'}


def _text(value, size=90):
    # Do not send QQ account numbers, signed media URLs or internal handles in excerpts.
    value = ' '.join((value or '').split())
    if re.search(r'<\s*/?\s*(think|thinking|analysis|reasoning)\b', value, re.I):
        return '［内容已隐藏］'
    value = re.sub(r'(?i)(?:\bsk-[\w-]{10,}|\bBearer\s+[\w.~-]+)', '［已隐藏］', value)
    value = re.sub(r'https?://\S+', '［链接］', value, flags=re.I)
    value = re.sub(r'(?<![a-zA-Z0-9_])p[0-9]+(?![a-zA-Z0-9_])', '群友', value)
    value = re.sub(r'\d(?:[ -]?\d){4,}', '＊＊＊', value)
    return value if len(value) <= size else value[:size] + '…'


def _summary(note):
    """The note is about the bot's contribution, not a claim about the member."""
    parts = []
    move = _MOVES.get(note.get('move'))
    if note.get('topic'):
        parts.append('话题「' + _text(note['topic'], 36) + '」')
    if note.get('point'):
        parts.append(character.name + (move or '回应') + '了「' + _text(note['point']) + '」')
    elif move:
        parts.append(character.name+'的回应方式为' + move)
    seen = {note.get('point')}
    for key, label in (('stance', character.name+'的观点'), ('revision', '观点调整'),
                       ('bridge', '话题关联'), ('pending', '当时待续')):
        if note.get(key) and note[key] not in seen:
            parts.append(label + '「' + _text(note[key]) + '」')
            seen.add(note[key])
    return ' · '.join(parts)


def profile(db, room, speaker, zone=localtime.DEFAULT):
    """Only look up identities via the exact handle in the selected room."""
    result = dict(memories=[], recent=[], stats=dict(messages=0, last=0))
    if not isinstance(speaker, str) or not re.fullmatch(r'p[1-9][0-9]{0,18}', speaker):
        return result
    person = first(db, 'SELECT user FROM handles WHERE room=? AND id=?', room, speaker[1:])
    if not person:
        return result
    result['stats'] = first(db, """SELECT count(*) AS messages,coalesce(max(ts),0) AS last
        FROM lines WHERE room=? AND speaker=? AND side='human'""", room, speaker)
    result['recent'] = [dict(text=_text(x['body'], 160), ts=x['ts'])
        for x in rows(db, """SELECT body,ts FROM lines
            WHERE room=? AND speaker=? AND side='human' AND body<>''
            ORDER BY ts DESC,seq DESC LIMIT 5""", room, speaker)]
    now = int(time.time())
    tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}

    def add(title, text, stamp):
        if text:
            result['memories'].append(dict(title=title, text=text, ts=int(stamp or 0)))

    if 'rhythm_person' in tables:
        stamp, familiar, _, _, _, address, style = rhythm._person(db, room, person['user'], now)
        facts = []
        if address:
            facts.append('称呼「' + _text(address, 30) + '」')
        if style == 'plain':
            facts.append('直说，少调侃和追问')
        elif style == 'playful':
            facts.append('聊得熟时可以打趣')
        if stamp:
            facts.append('本群互动较熟悉' if familiar >= rhythm.KNOWN else '本群互动还不多')
        add('称呼与互动习惯', ' · '.join(facts), stamp)
    pause = first(db, 'SELECT until_ts FROM pause WHERE room=? AND peer=? AND until_ts>?',
                  room, speaker, now)
    if pause:
        add('对话边界', '群友要求暂停，暂不主动接话。', pause['until_ts'] - 1800)
    if 'curiosity_cards' in tables:
        for card in curiosity._cards(db, room, now, speaker):
            if not card['detail'] or curiosity._blocked(card['detail']):
                continue
            used = card['used_at'] is not None and card['used_at'] <= now
            add('记下的原话' + (' · 已提起' if used else ''), _text(card['detail']), card['stamp'])
    if 'style_receipts' in tables:
        for receipt in rows(db, """SELECT label,stamp FROM style_receipts
                WHERE room=? AND peer=? AND label<>'' ORDER BY stamp DESC LIMIT 8""", room, speaker):
            label = _FEEDBACK.get(receipt['label'])
            if label:
                add('反馈 · 自动归类', label, receipt['stamp'])
    # Notes outlive lines. Keep older summaries after retention but reject a conflicting sender.
    for note in rows(db, """SELECT n.* FROM notes n
            LEFT JOIN lines u ON u.room=n.room AND u.mid=n.trigger
            WHERE n.room=? AND n.peer=? AND (u.mid IS NULL OR (u.side='human' AND u.speaker=n.peer))
            ORDER BY n.ts DESC,n.seq DESC LIMIT 20""", room, speaker):
        add('互动摘要', _summary(note), note['ts'])
    result['memories'].extend(group_memory.profile(db, room, speaker, now, zone=zone))
    result['memories'].sort(key=lambda item: item['ts'], reverse=True)
    return result


def _basis(line, turn, note):
    own = line['side'] == 'self'
    if line['kind'] == 'history':
        return ['本群导入的历史消息。', '未保留原回复依据和发送回执。' if own else '导入时未触发新版回复。']
    reason = turn.get('reason') or ''
    route = _ROUTES.get(line['kind']) or _ROUTES.get(reason)
    if route: route = character.render(route)
    basis = [route] if route else []
    if own and line['kind'] != 'share':
        quote = _text(note.get('source'))
        basis.append('触发原话「' + quote + '」' if quote else '未找到可核对的触发原话。')
    if note.get('used_detail'):
        basis.append('这次提及了之前记下的原话「' + _text(note['used_detail']) + '」')
    detail = _summary(note)
    if detail:
        basis.append(detail)
    elif own or turn.get('status') == 'sent':
        basis.append('没有可核对的回复摘要。')
    status = turn.get('status')
    if status == 'sent':
        if turn.get('out_id') and (not own or turn['out_id'] == line['mid']):
            basis.append('已发送，收到 QQ 消息回执。')
        else:
            basis.append('未匹配到这条回复的发送回执。')
    elif status:
        label = _REASONS.get(reason)
        if re.fullmatch(r'http_[0-9]{3}', reason):
            label = '模型请求返回 HTTP ' + reason[-3:]
        basis.append(_RESULTS.get(status, '处理状态不详') + (' · ' + label if label else ''))
    else:
        hint = _REASONS.get(line['kind'])
        if hint:
            basis.append(hint)
        basis.append('未找到这条回复的发送回执。' if own else '没有可核对的处理记录。')
    return basis


def _lookup_notes(raw):
    try:
        items=json.loads(raw)
    except (TypeError,ValueError,RecursionError):
        return None
    if isinstance(items,list) and all(isinstance(x,str) for x in items):
        return items


def looks(db,room):
    result=[]
    if not first(db,"SELECT 1 FROM sqlite_master WHERE type='table' AND name='lookup_log'"):
        return result
    for mid,ts,raw,status in db.execute("""SELECT l.mid,l.ts,l.summary,t.status FROM lookup_log l
            LEFT JOIN live_turns t ON t.room=l.room AND t.mid=l.mid
            WHERE l.room=? ORDER BY l.ts DESC,l.rowid DESC""",(room,)):
        notes=_lookup_notes(raw)
        if not notes or not isinstance(mid,str) or type(ts) is not int:continue
        if notes[0].startswith('群聊主线 · '):continue  # Per-output annotation, not another look.
        outcome=notes[0].rsplit(' · ',1)[-1]
        said=status=='sent' or outcome in ('说了','戳了一下') or outcome.startswith('贴了「')
        result.append(dict(mid=mid,ts=ts,said=said,notes=notes))
        if len(result)==60:break
    return result


def annotate(db, room, current):
    """Enrich the snapshot with batch reads. No prompts, drafts or inferred motives."""
    lines = current.get('lines', [])
    ids = [x['mid'] for x in lines if x.get('room', room) == room and x['kind'] != 'history']
    turns, sent, notes, logs = {}, {}, {}, {}
    if ids:
        marks = ','.join('?' for _ in ids)
        for t in rows(db, f"""SELECT mid,out_id,status,reason,ms,model FROM live_turns
                WHERE room=? AND (mid IN ({marks}) OR out_id IN ({marks}))""", room, *ids, *ids):
            turns[t['mid']] = t
            if t['out_id']:
                sent[t['out_id']] = t
        outputs = set(ids)
        outputs.update(sent)
        marks = ','.join('?' for _ in outputs)
        if first(db,"SELECT 1 FROM sqlite_master WHERE type='table' AND name='lookup_log'"):
            for mid,summary in db.execute(f"SELECT mid,summary FROM lookup_log WHERE room=? AND mid IN ({marks})",(room,*outputs)):
                logs[mid]=_lookup_notes(summary) or []
        if first(db,"SELECT 1 FROM sqlite_master WHERE type='table' AND name='reply_audit'"):
            for mid,pic,background,reason,tool in db.execute(f"""SELECT mid,picture,background,reason,tool
                  FROM reply_audit WHERE room=? AND mid IN ({marks})""",(room,*outputs)):
                extra=logs.setdefault(mid,[])
                if background:extra.append('已提供发言者的本群背景作为参考')
                if tool:extra.append('使用了本群学习的查找方式')
                if not pic:extra.append('没有配图 · '+reason)
        for n in rows(db, f"""SELECT n.*,u.body AS source FROM notes n
                LEFT JOIN lines u ON u.room=n.room AND u.mid=n.trigger
                WHERE n.room=? AND n.mid IN ({marks})
                  AND (u.mid IS NULL OR (u.side='human' AND u.speaker=n.peer))""", room, *outputs):
            notes[n['mid']] = n
        if notes and first(db, "SELECT 1 FROM sqlite_master WHERE type='table' AND name='curiosity_cards'"):
            # Match the confirmed reuse marker to this answer, and independently
            # validate the original excerpt against the same room, peer and lifetime.
            now = int(time.time())
            for card in rows(db, f"""SELECT c.used_by,c.peer,substr(u.body,c.start_pos+1,c.span) AS detail
                    FROM curiosity_cards c
                    JOIN notes n ON n.room=c.room AND n.mid=c.answer AND n.peer=c.peer
                    JOIN lines u ON u.room=c.room AND u.mid=n.trigger AND u.speaker=c.peer AND u.side='human'
                    WHERE c.room=? AND c.stamp BETWEEN ? AND ? AND c.used_at BETWEEN c.stamp AND ?
                      AND c.used_by IN ({marks})""", room, now-curiosity.LIFETIME, now, now, *outputs):
                n = notes.get(card['used_by'])
                if n and n['peer'] == card['peer'] and card['detail'] and not curiosity._blocked(card['detail']):
                    n['used_detail'] = card['detail']

    minds = musing.ids(db, room, [x.get('cause') or x['mid'] for x in lines if x['kind'] != 'history'])
    for line in lines:
        if line.get('room', room) != room:
            line['basis'] = []
            continue
        mid = line['mid']
        if mind := minds.get(line.get('cause') or mid):
            line['mind'] = mind
        if line['side'] == 'self':
            note = notes.get(mid, {})
            turn = sent.get(mid, {})
            if note.get('trigger') and turn.get('mid') != note['trigger']:
                turn = {}
            if turn.get('status') == 'sent' and turn['out_id'] == mid:
                line.update({key: turn[key] for key in ('status','reason','out_id','ms','model')})
        else:
            turn = turns.get(mid, {})
            note = notes.get(turn.get('out_id'), {})
            if note.get('trigger') != mid or note.get('peer') != line['speaker']:
                note = {}
        line['basis'] = _basis(line, turn, note)
        if line['side']=='self' and turn.get('mid'):
            line['basis'].extend(logs.get(turn['mid'],[]))
        line['basis'].extend(logs.get(mid,[]))
    return current
