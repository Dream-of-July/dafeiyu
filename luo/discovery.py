"""Low-frequency public feed rotation and room-local editorial suggestions.

Only tick() performs network I/O. Call it from a serial worker, with a list
taken from operator configuration. The caller owns the transaction.
"""
from __future__ import annotations

from collections import Counter
from difflib import SequenceMatcher
import hashlib
import http.client
import json
import re
import sqlite3
import unicodedata
import xml.etree.ElementTree as ET
from urllib.parse import unquote

from . import events

HOUR = 3600
DAY = 24 * HOUR
INTERVAL = 2 * HOUR
_MAX_SOURCES = 16
# Stable persona preferences from voice.DEFAULT. These are topical interests,
# never preassigned beliefs or instructions for replying.
_DEFAULTS = (
    ('游戏规则', ('游戏', '桌游', '联赛', '抽签', '赛制', 'game', 'gaming')),
    ('小玩意儿', ('硬件', '设计', '电子', '耳机', '相机', '打印', '积木', 'gadget', 'design')),
    ('日常习惯', ('通勤', '作息', '日常', '习惯', '出行', '夜宵', '生活', 'habit')),
    ('普通人有哪些选择', ('门槛', '报名', '预约', '排队', '退票', '无障碍', '公平', '隐私')),
)


def _label(text):
    return unicodedata.normalize('NFKC', text).casefold()


def _id(value):
    return hashlib.sha256(value.encode('utf-8')).hexdigest()


def validate(sources):
    """Validate the complete administrator allowlist before fetching anything."""
    if type(sources) is not list or len(sources) > _MAX_SOURCES:
        raise ValueError('expected a list of up to 16 public feeds')
    out = {}
    for item in sources:
        if type(item) is not dict or set(item) - {'url', 'tags'}:
            raise ValueError('invalid feed configuration')
        url, tags = item.get('url'), item.get('tags', [])
        if (type(url) is not str or not url.isascii() or any(x in url for x in ('?', '#', '{', '}'))
                or not re.fullmatch(r'https://[A-Za-z0-9.:%_~+/!$&()*=,@;-]+', url)):
            raise ValueError('use a fixed public HTTPS feed without query or fragment')
        try:
            part = events._url(url)
        except ValueError:
            raise ValueError('invalid feed address') from None
        path = unquote(part.path)
        if (part.netloc.lower() not in (part.hostname, part.hostname + ':443')
                or re.search(r'[\x00-\x1f\x7f{}\\]', path)):
            raise ValueError('invalid feed address')
        if type(tags) is not list or len(tags) > 10 or any(
                type(t) is not str or not 1 <= len(t.strip()) <= 24 or
                re.search(r'[\x00-\x1f\x7f]', t) for t in tags):
            raise ValueError('invalid feed tags')
        clean = part._replace(netloc=part.hostname, path=part.path or '/').geturl()
        all_tags = dict.fromkeys(out.get(clean, []) + [t.strip() for t in tags])
        out[clean] = list(all_tags)[:10]
    return [dict(url=url, tags=tags) for url, tags in out.items()]


def _list(db, now, sources):
    db.execute("""CREATE TABLE IF NOT EXISTS discovery_feeds (
                  feed TEXT PRIMARY KEY, attempted INTEGER, success INTEGER,
                  due INTEGER, failures INTEGER, state TEXT, changed INTEGER)""")
    result = []
    for source in sources:
        url = source['url']
        record = db.execute('''SELECT attempted,success,due,failures,state,changed
                               FROM discovery_feeds WHERE feed=?''', (_id(url),)).fetchone()
        last, success, due, errors, state, changed = record or (None,None,0,0,'pending',0)
        result.append(dict(id=_id(url)[:12], host=events._url(url).hostname,
                           last_at=last, success_at=success, next_at=due, due=now >= due,
                           failures=errors, state=state, changed=changed))
    return result


def status(db: sqlite3.Connection, now: int, sources: list[dict]) -> list[dict]:
    """Public host and operator diagnostics. Omit paths, feed bodies and exceptions."""
    return _list(db, now, validate(sources))


def _public_item(item, host, now):
    # Never allow a feed entry to write to a caller-specified key or impersonate
    # another source. Article links are references only, never additional feeds.
    raw = {k: item[k] for k in ('url','title','summary','tags','published') if k in item}
    if 'published' not in raw:
        raise ValueError('missing public date')
    raw['source'] = host
    u = events._url(raw['url'])
    if re.search(r'(^|[&;])(access_token|token|password|api_?key|secret|signature)=',
                 unquote(u.query), re.I):
        raise ValueError('non-public article link')
    raw['url'] = u._replace(fragment='').geturl()
    events._item(raw, now)
    return raw


def tick(db: sqlite3.Connection, now: int, sources: list[dict]) -> dict:
    """Fetch at most one due feed. No user input, room lookup or model call."""
    feeds = validate(sources)
    if not feeds:
        return dict(state='disabled', host='', changed=0, next_at=None)
    queue = _list(db, now, feeds)
    index = min(range(len(feeds)), key=lambda i: queue[i]['next_at'])
    old = queue[index]
    if not old['due']:
        return dict(state='idle', host='', changed=0, next_at=old['next_at'])
    feed = feeds[index]
    errors, changed, success = 0, 0, old['success_at']
    try:
        fetched = events.fetch_feed(feed['url'], now, tags=tuple(feed['tags']))
        valid = []
        for item in fetched[:64]:
            try:
                valid.append(_public_item(item, old['host'], now))
            except (TypeError, KeyError, ValueError):
                continue
        if not valid:
            # Treat an unrecognised format or a feed with no usable items as a
            # failed read. Otherwise an incompatible source could look healthy.
            raise ValueError('empty feed')
        changed = events.ingest(db, valid, now)
        state = 'updated' if changed else 'unchanged'
        success = now
    except (OSError, ValueError, http.client.HTTPException, ET.ParseError,
            RecursionError, OverflowError):
        state = 'failed'
        errors = min(1000, old['failures']+1)
    due = now + min(DAY, INTERVAL * 2 ** min(4, errors))
    db.execute('INSERT OR REPLACE INTO discovery_feeds VALUES(?,?,?,?,?,?,?)',
               (_id(feed['url']), now, success, due, errors, state, changed))
    queue[index]['next_at'] = due
    return dict(state=state, host=old['host'], changed=changed, failures=errors,
                next_at=min(q['next_at'] for q in queue))


def _context(db, room, now):
    # All matches stay in this process. Never store or quote private text in
    # cards, feed tags, public versions or fetch parameters.
    seen, tags, local, own = {}, {}, Counter(), Counter()
    for key, version, ts, score, raw in db.execute(
            '''SELECT i.event,i.revision,i.seen,i.score,v.tags FROM event_interest i
               JOIN public_versions v USING(event,revision)
               WHERE room=? AND i.seen BETWEEN ? AND ? ORDER BY i.seen DESC LIMIT 96''',
            (room, now-30*DAY, now)):
        seen[key] = version
        for tag in json.loads(raw):
            term = _label(tag)
            tags[term] = max(tags.get(term, 0), score * 0.5 ** ((now-ts)/(7*DAY)))
    tables = {r[0] for r in db.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name IN ('lines','notes')")}
    if 'lines' in tables:
        for text, stamp in db.execute(
                """SELECT body,ts FROM lines WHERE room=? AND side='human'
                   AND ts BETWEEN ? AND ? AND kind<>'history'
                   ORDER BY ts DESC,seq DESC LIMIT 96""", (room, now-7*DAY, now)):
            stripped = re.sub(r'https?://\S+|\[[^\]]{0,300}\]', ' ', text[:400])
            weight = .5 ** ((now-stamp)/(2*DAY))
            for term in events.topic_terms(stripped):
                local[term] += weight
    if 'notes' in tables:
        for text, stamp in db.execute(
                """SELECT topic,ts FROM notes WHERE room=? AND stance<>'' AND topic<>''
                   AND ts BETWEEN ? AND ? ORDER BY ts DESC,seq DESC LIMIT 48""",
                (room, now-30*DAY, now)):
            for term in events.topic_terms(text):
                own[term] += .5 ** ((now-stamp)/(7*DAY))
    return seen, tags, local, own


def _excerpt(text, left, right):
    start = max(0, left-16)
    end = min(len(text), start+64, max(left+16, right+8))
    return ('…' if start else '') + text[start:end] + ('…' if end<len(text) else '')


def _change(before, title, summary):
    if not before:
        return ''
    old, new = (before[1], summary) if before[1]!=summary else (before[0], title)
    edits = [x for x in SequenceMatcher(None,old,new,autojunk=False).get_opcodes() if x[0]!='equal']
    if not edits:
        return ''
    _, a, b, c, d = max(edits, key=lambda item: item[2]-item[1]+item[4]-item[3])
    return f'上次「{_excerpt(old,a,b)}」 · 这次「{_excerpt(new,c,d)}」'


def _overlap(terms, profile):
    common = [profile[t] for t in terms if profile[t] >= .15]
    # A handful of common characters/words should not create a topical bridge.
    return min(5, sum(common)) if len(common)>=2 else 0


def _connection(title, summary, raw_tags, context):
    _, tags, local, own = context
    terms = events.topic_terms(' '.join([title,summary] + raw_tags))
    match = max(raw_tags, key=lambda tag: tags.get(_label(tag),0), default='')
    if tags.get(_label(match),0) >= .15:
        return 'related', 8+tags[_label(match)], f'和本群聊过的公开内容同属「{match}」'
    weight = _overlap(terms, local)
    if weight:
        return 'related', 6+weight, '和本群最近讨论的细节有交集'
    weight = _overlap(terms, own)
    if weight:
        return 'interest', 4+weight, '与我在本群表达过看法的主题有关'
    for interest, words in _DEFAULTS:
        if terms.intersection(words) or any(len(w)>2 and w[0]>='一' and w in title+summary for w in words):
            return 'interest', 3, f'我平时就关注{interest}'
    return 'new', 1, '公开源的新内容，还没看到本群对此有明确兴趣'


def cards(db: sqlite3.Connection, room: str, now: int, limit: int = 8) -> list[dict]:
    """Read local suggestions only. Never marks content seen or shared."""
    if type(limit) is not int or not 1 <= limit <= 32:
        raise ValueError('expected 1–32 suggestions')
    events._init(db)
    context = _context(db, room, now)
    candidates = []
    for key,v,title,summary,url,source,published,raw,opinion,sig in db.execute(
            '''SELECT v.event,v.revision,v.title,v.summary,v.url,v.source,v.published,
                      v.tags,v.opinion,v.fingerprint
               FROM public_head h JOIN public_versions v USING(event,revision)
               WHERE v.published BETWEEN ? AND ?
               AND NOT EXISTS (SELECT 1 FROM event_interest i
                               JOIN public_versions past ON i.event=past.event AND i.revision=past.revision
                               WHERE i.room=? AND i.seen<=? AND past.fingerprint=v.fingerprint)
               AND NOT EXISTS (SELECT 1 FROM event_shared s WHERE s.room=?
                               AND s.fingerprint=v.fingerprint)
               ORDER BY v.published DESC,v.event LIMIT 512''', (now-3*DAY, now, room, now, room)):
        tags = json.loads(raw)
        kind, quality, reason = _connection(title, summary, tags, context)
        prior, change = None, ''
        if v > 1:
            old = context[0].get(key)
            prior = db.execute('''SELECT title,summary,opinion FROM public_versions
                                  WHERE event=? AND revision=?''', (key, old or v-1)).fetchone()
            change = _change(prior,title,summary)
            if old and change:
                kind, quality, reason = 'update', 20, '本群上次聊过这件事，公开材料后来有变动'
            elif old:
                continue  # Reverted to the public text the room already saw.
        card = dict(key=key, revision=v, title=title, summary=summary, url=url, source=source,
                    tags=tags, published=published, kind=kind, reason=reason, change=change,
                    opinion=opinion or '', previous_opinion=(prior[2] or '') if prior else '')
        # Within the same type of connection, prefer recent material.
        priority = {'update':3,'related':2,'interest':1,'new':0}[kind]
        rank = (priority, quality * .5**((now-published)/DAY), published, key)
        candidates.append((rank, sig, card))
    result, seen, novel = [], set(), False
    for _,sig,card in sorted(candidates, key=lambda x:x[0], reverse=True):
        if sig in seen or (card['kind']=='new' and novel):
            continue
        result.append(card)
        seen.add(sig)
        if card['kind']=='new':
            novel = True
        if len(result) >= limit:
            break
    return result
