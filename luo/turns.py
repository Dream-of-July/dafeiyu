"""Small deterministic decisions around a single generative turn."""
from __future__ import annotations

import hashlib
import re
import unicodedata
from difflib import SequenceMatcher

from . import character

ACTIONS = {'answer','counter','concede','extend','correct','bridge','react','close','pass','share'}
SIGNALS = {'neutral','warmth','tease','disagreement','insult','apology','boundary'}
THREAD_GUIDE = ('群里可能同时聊几件事。先判断当前消息在接哪条线、哪件事。threads.current 是主机推测，'
                'recent 是该线前文，self 是你，reply 和 @ 指向发言者，others 是其他活跃主线。'
                '只用选中主线的上下文，别串线。指向不清或不是在问你可以 pass。回应事件的关键，别只接末句字面。'
                '在回复 JSON 的 text 前加两个内部字段：thread 填所选主线 id 或 new，'
                'about 用一句话概括所回应的事件或问题（最多 100 字）。不要把这两个字段写入 text。')
MISSING_IMAGE_GUIDE = ('图片未读取时别猜图里有什么，先回复文字。只有对方明显在问这张图时，'
                       '才简短说明一次没看到，不要反复说图片加载不了。')


_NON_ALNUM = re.compile(r'[\W_]+')


def norm(s):
    return _NON_ALNUM.sub('', unicodedata.normalize('NFKC',s).casefold())


def overlap(s):
    s = norm(s)[:800]
    return {s[i:i+2] for i in range(len(s)-1)}


def overlap_count(s, words):
    # Short queries need only a few substring checks, not a set for the whole quote.
    if len(words) <= 12:
        text = norm(s)[:800]
        return sum(word in text for word in words)
    return len(words & overlap(s))


def same(a, b):
    x, y = norm(a), norm(b)
    if not x or not y:
        return False
    if x == y:
        return True
    # A changed date, negation or number can be the whole answer.
    facts = r'\d+|周[一二三四五六日天]|星期[一二三四五六日天]|[昨今明后前]天|[不没无非否]|[一二三四五六七八九十百千万亿]+'
    if re.findall(facts,x) != re.findall(facts,y):
        return False
    return min(len(x),len(y)) >= 10 and SequenceMatcher(None,x,y,autojunk=False).ratio() > .925


def chance(room, mid, rate):
    # Same input gives the same exploration decision for repeatable replays.
    v = hashlib.blake2s(f'{room}/{mid}'.encode(), digest_size=4).digest()
    return int.from_bytes(v,'big') < rate * 2**32


def busy_room(lines,now):
    return sum(x['side']=='self' and 0<=now-x['ts']<120 for x in lines)>=8


BURST_SECONDS = 60


def burst_peer(db,room,peer,now,route,text,*,grouped=False):
    """Called before inserting this turn. Only confirmed sends create notes."""
    if route not in ('follow','group_follow','join'):
        return False
    replies = db.execute("""SELECT trigger FROM notes WHERE room=? AND peer=? AND ts>? AND ts<=?
        ORDER BY ts DESC,seq DESC LIMIT 2""",(room,peer,now-BURST_SECONDS,now)).fetchall()
    if not replies:
        return False
    # In a new folded burst the immediately preceding line is still unanswered.
    if grouped or len(replies)>1 or not text.rstrip().endswith(('？','吗','呢','么')):
        return True
    previous = db.execute("""SELECT mid FROM lines WHERE room=? AND side='human' AND speaker=?
        AND ts<=? AND kind IS NOT 'grouped' ORDER BY ts DESC,seq DESC LIMIT 1""",(room,peer,now)).fetchone()
    return not previous or previous[0]!=replies[0][0]


def called(text, name):
    profile = character.snapshot()
    direct = (profile.calls.pattern if not profile.original_calls and name == profile.data['name']
              else re.escape(name))
    return bool(re.match(r'^\s*[＠@]?(?:'+direct+r')(?:$|[，,：:、。!！?？\s~～啊呀哥你在来觉得帮说看])', text))


def unnamed(plain, name):
    """Normalized words without the name they open with, be it her full name or one of the shorter ones."""
    data = character.current()
    names = {norm(x) for x in ([name, *data['calls']] if name == data['name'] else [name]) if len(x) > 1}
    return next((plain[len(x):] for x in sorted(names, key=len, reverse=True) if x and plain.startswith(x)), plain)


def stop_request(text, name):
    return stopping(text,name) or bool(re.fullmatch(
        r'(?:今天|现在|你|请|先|暂时)*(?:别|不要|不必|不用|不需要)(?:你|再|继续|再来){0,3}'
        r'(?:回复?我?|插话|插嘴|接话|打扰我|跟我聊)(?:了|吧|谢谢)*',unnamed(norm(text), name)))


def stopping(text, name):
    plain = norm(text)
    plain = re.sub(r'(?:晚安|我睡了|拜拜|回聊)$','',plain)
    plain = unnamed(plain, name)
    if re.fullmatch(r'(?:好|行|嗯|那|今天|请|你|先|咱们|暂时)*(?:别继续了|别再说了|先停一下|到这吧|不聊了)(?:你|请|先)*(?:别回(?:我|复)?|不用回(?:我|复)?|不要回(?:我|复)?)(?:了|吧|谢谢)*',plain):
        return True
    return bool(re.fullmatch(r'(?:行了|行|好了|算了|今天|今晚|就|先|请|你|咱们|咱|我|这题|这个|那|暂时)*(?:别回(?:我)?了|别再回了|先别回|不要回了|别接了|闭嘴|打住|别说了|聊到这[儿里]?|到这[里儿]?|不聊(?:这[个事题]?)?了|停一下|先停|别跟我说话)(?:吧|了|哈|谢谢|睡了|我去睡了)*', plain))


def validate(out, ctx, *, share=False, reply_chars=560):
    if not isinstance(out,dict) or not isinstance(out.get('move'),str) or out['move'] not in ACTIONS:
        return None, '输出需要合法 move'
    move = out['move']
    if move!='pass' and (move=='share') != share:
        return None, '当前不能这样开启话题'
    packet = {'move':move}
    if ctx.get('task')=='群聊' and 'threads' in ctx and not share:
        info = ctx['threads']
        thread,about = out.get('thread','new'),out.get('about','')
        if not isinstance(thread,str) or not isinstance(about,str) or len(about.strip())>100:
            return None,'thread 和 about 需要简短字符串'
        known = {info['current'],*(t['id'] for t in info['others'])}
        packet['thread'] = thread.strip() if thread.strip() in known else 'new'
        packet['about'] = ' '.join(about.split())
    if type(out.get('public_index')) is int and not share:packet['public_index']=out['public_index']
    for key, limit in [('text',reply_chars),('topic',55),('point',135),('open',135),('stance',160),
                       ('revision',160),('bridge',120),('signal',20),('evidence',80),('sticker',60)]:
        value = out.get(key)
        if value is None:
            value = ''
        if not isinstance(value,str) or len(value.strip())>limit:
            return None, f'{key} 需要简短字符串'
        packet[key] = value.strip()
    text = packet['text']
    if move!='pass' and (not text or '[cq:' in text.lower() or '\x00' in text or '<think>' in text.lower()):
        return None, '只给干净、完整的一条消息'
    if move=='bridge' and (not ctx['may_bridge'] or not packet['bridge']):
        return None, '先回应原题，暂时不要主动切题'
    if move in ('bridge','counter','extend','concede') and not packet['point']:
        return None,'缺少本轮新增的具体内容'
    if packet['stance'] and packet['topic'] and not packet['revision']:
        old = next((x for x in ctx.get('positions',[]) if norm(x['topic'])==norm(packet['topic'])),None)
        if old and norm(old['stance'])!=norm(packet['stance']):
            return None,'同一争点若修正立场，请写明具体变化，延续原判断时不要重填 stance'
    if packet['signal'] not in SIGNALS:
        packet['signal']='neutral'
    if packet['signal'] in ('insult','apology','boundary') and (
            not packet['evidence'] or packet['evidence'] not in ctx.get('direct_text','')):
        packet['signal']='neutral'
    if move=='pass':
        return packet,''
    if packet['signal'] in ('disagreement','insult','apology','boundary') or packet['sticker'] not in {x['id'] for x in ctx.get('stickers',[])} or move in ('correct','answer','share','close'):
        packet['sticker']=''
    if move == 'close':
        packet['open']=''
    if norm(text) and norm(text)==norm(ctx.get('direct_text','')) and len(norm(text))>=5:
        return None, '不要复述对方刚刚发的内容'
    for old in ctx['own_recent']:
        if (norm(text)==norm(old) if move in ('answer','correct') else same(text,old)):
            return None,'这句刚说过，换实质内容或沉默'
    if move in ('bridge','counter','extend','concede') and any(same(packet['point'],p) for p in ctx['used_points']):
        return None,'这个论据已说过，换一个角度或沉默'
    if text.endswith(('?','？')) and len(ctx['own_recent']) >= 2 and all(
            s.endswith(('?','？')) for s in ctx['own_recent'][:2]):
        return None,'别连续追问，先给自己的判断'
    return packet, ''
