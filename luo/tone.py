"""Tone checks. Audit labels never include message fragments."""
import re

TEMPLATE = '套话抖机灵'
ADVICE = '闲聊给建议'
QUESTION = '结尾追问'
IMAGE = '逐项描述图片'
LENGTH = '接短话太长'
ELLIPSIS = '刻意省略号'

EXCUSE = '能力借口'
REWRITE_CAPABILITY = '若还没试，先尝试对应工具或删掉能力借口。按实际结果说明哪一步失败和接下来怎么办。'
_EXCUSE = re.compile(r'(?:^|我|我这|这功能|能力|功能|搜索|查资料|联网|接口|工具|QQ|看图|识图|网页|链接)'
                     r'(?:都|还|暂时|这边|一直|好像|也|功能){0,3}没(?:有)?(?:调通|接好|接上|接通|接入|连上|配置好)|搜不了|不能搜|没法搜|'
                     r'(?:看不了|不能看|没法看|读不了)(?:这张)?(?:图片?|照片)|图.{0,4}没(?:有)?刷出来|'
                     r'(?:搜索|查资料|识图|看图|网页|QQ|接口|工具).{0,6}(?:未接入|没开通|用不了)',re.I)
_UNWIRED = re.compile(r'(?:搜[索]?|联网|查资料).{0,6}没(?:有)?调通')


def excuse(text, ctx):
    if not isinstance(text,str) or not _EXCUSE.search(text):
        return False
    tried=set(ctx.get('tool_attempts',()))
    for event in ctx.get('tool_results',()):
        if not isinstance(event,dict):continue
        op=event.get('op')
        result=event.get('result')
        if isinstance(result,dict) and (op=='web_search' and result.get('checked_online') is False
                                      or op=='read_page' and result.get('attempted') is False):continue
        if op:tried.add(op)
    if (ctx.get('original_count') or ctx.get('quote_images') or ctx.get('images') or ctx.get('missing_images')
            or any('image' in reason for reason in ctx.get('missing',()))):
        tried.add('image')
    if re.search('搜|联网|查资料',text):return 'web_search' not in tried
    if re.search('看图|图片|识图|图.{0,4}没|看不了.*图|照片|读不了.*图|不能看.*图|没法看.*图',text):
        return not tried.intersection(('image','image_match'))
    if re.search('网页|链接',text):return 'read_page' not in tried
    if re.search('QQ|群资料|群成员|戳',text,re.I):return 'qq_action' not in tried
    return not tried.difference(('reply_delay','groups'))


def unsupported(text,ctx):
    return isinstance(text,str) and (_UNWIRED.search(text) is not None or excuse(text,ctx))


PUNCHLINES = (
    r'主打一个', r'怕不是', r'这是要[^。！？\n]{1,30}吧', r'是真心的[，, ]+别的',
    r'也太[^，。！？\n]{1,16}了吧', r'接着摸(?:鱼)?[了啦啊吧～~。！!]*$', r'吓鱼一跳',
)
_ADVICE = re.compile(r'比如(?=.)|(?:^|[，。！,\s]|我|还是|不)建议(?!书)|先看.{0,16}规定|别先|可以先')
_ASK = re.compile(r'[?？]|[吗嘛呢][。！!～~]*$|怎么|如何|为什么|哪[个里儿些]|多少|几点|多久|能不能|要不要|有没有|是不是|求助|请问|请教|帮我|帮忙|求推荐')
_DETAIL = re.compile(r'[左右上下前后](?:边|面|方|角|侧)|背景|中间|头上|手里|[红黄蓝绿黑白紫粉橙灰]色|戴着?|穿着|拿着|挂着')
_REACTION = re.compile(r'(?:[哈啊嗯哦噢欸哎诶哇草唉嘿嗷好行对呀吧啦耶噗笑]|笑死(?:我了)?|确实|真的|是的|懂了|收到|好家伙|可以|离谱|牛哇|真的嘛|真的吗|卧槽)+[。！!~～？?]*')


def check(text, ctx):
    text = text.strip()
    if not text or _REACTION.fullmatch(text):
        return []
    incoming = ctx.get('direct_text', ctx.get('text','')).strip()
    reasons = [EXCUSE] if excuse(text,ctx) else []
    if any(re.search(pattern,text) for pattern in PUNCHLINES):
        reasons.append(TEMPLATE)
    asked = _ASK.search(incoming) or (ctx.get('route') in ('direct','follow') and
                                      re.search(r'给个建议|出个主意|教教我|推荐一下|你觉得|你怎么看',incoming))
    if not asked:
        if _ADVICE.search(text):
            reasons.append(ADVICE)
        if text.endswith(('？','?')):
            reasons.append(QUESTION)
    if ctx.get('original_count') or ctx.get('quote_images'):
        clauses = re.split(r'[，,。；;！？!?\n]',text)
        if sum(bool(_DETAIL.search(c)) for c in clauses) >= 2:
            reasons.append(IMAGE)
    style = ctx.get('group_style') or {}
    median = style.get('中位字数',style.get('median',0))
    threshold = ctx.get('length_hint') or (median and max(6,2*median))
    if len(incoming)<=12 and threshold and len(text)>threshold:
        reasons.append(LENGTH)
    if len(text)>3 and re.search(r'…|\.{3,}',text):
        reasons.append(ELLIPSIS)
    return reasons


def needs_rewrite(reasons):
    return len(reasons)>=2 or TEMPLATE in reasons or ADVICE in reasons or EXCUSE in reasons


def burst(db,room,strand,ctx):
    line = ctx['direct_text'].strip()
    if (len(line)>12 or _ASK.search(line) or not _REACTION.fullmatch(line)
            or ctx.get('original_count') or ctx.get('missing')):
        return False
    return bool(db.execute("""SELECT 1 FROM notes WHERE room=? AND peer=? AND strand=?
        AND ts BETWEEN ? AND ? LIMIT 1 OFFSET 2""",
        (room,ctx['speaker'],strand,ctx['now']-120,ctx['now'])).fetchone())


class Review:
    """Share the validation retry slot. Only validated packets are candidates."""
    def __init__(self, trace):
        self.trace = trace
        self.first = None
        self.reasons = []

    def assess(self, packet, ctx, attempt):
        reasons = check(packet['text'],ctx) if packet['move']!='pass' else []
        if not attempt and needs_rewrite(reasons):
            self.first, self.reasons = packet, reasons
            return None
        if self.first:
            self.trace.append('语气 · 已重写 · '+ '、'.join(self.reasons)+' → '+('、'.join(reasons) or '无'))
            if needs_rewrite(reasons):
                if ctx['route']=='join':
                    return dict(packet,move='pass',text='')
                if len(reasons)>=len(self.reasons):
                    return self.first
        else:
            self.trace.append('语气 · 未重写 · '+('、'.join(reasons) or '无'))
        return packet

    def fallback(self, ctx, error):
        if not self.first or error=='interrupted':
            return None,error
        self.trace.append('语气 · 重写未取得有效回复 · '+'、'.join(self.reasons))
        if ctx['route']=='join':
            return None,'pass'
        return self.first,''
