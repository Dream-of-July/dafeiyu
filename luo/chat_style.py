"""口语收尾和表情语义。候选仅来自当前群、本轮的 Album.offer。"""
import re

from . import character
from .stickers import _INTENTS
from .turns import chance


_LINK = re.compile(r'://|www\.|\b[a-z0-9-]+\.[a-z]{2,}(?=[/:?#\s。.,，]|$)|\S+@\S+\.\S+', re.I)
_CJK = re.compile(r'[\u3400-\u9fff]')


def finish(text):
    """只去掉短句末尾的一个句点，不动引文、代码、网址、换行或成串标点。"""
    if not isinstance(text, str):
        return text
    body = text.rstrip()
    if (not 2 <= len(body) <= 120 or body[-1] not in '。.'
            or not _CJK.fullmatch(body[-2]) or _LINK.search(body)
            or re.search(r'[\r\n\x60]|^\s*(?:>|引用[：:]|原文[：:])', body)):
        return text
    return body[:-1] + text[len(body):]


# 只在语境明确时选图。先检查原话，再独立检查生成的回复，避免笑声掩盖求助或边界。
_SERIOUS = re.compile(
    r'请问|请教|帮我|能不能帮|咨询|求助|救命|怎么办|怎么[做办用解决处理]|为什么|如何|'
    r'出错|报错|故障|排查|修复|代码|配置|密码|账号|验证码|转账|欠款|借钱|诈骗|'
    r'去世|过世|葬礼|离世|生病|住院|医院|手术|确诊|病情|难受|疼痛|受伤|车祸|急救|'
    r'自杀|自残|不想活|想死|轻生|抑郁|焦虑|崩溃|安慰|难过|伤心|委屈|害怕|不舒服|'
    r'失业|裁员|被辞|被开除|分手|霸凌|报警|律师|侵权|举报|投诉|战争|灾难|事故|'
    r'抱歉|道歉|对不起|不好意思|别再|别[闹笑逗回发]|不许|不要|不想聊|不调侃|闭嘴|打住|'
    r'认真的?|说正事|严肃|说错|你错|错了|说得不对|不同意|不赞同|反对|纠正|吵架|'
    r'讨厌|傻[逼比]|滚开|有病|骂人|生气|很烦|烦死|不开心|不好笑|笑不出来|没什么好笑|'
    r'不[是太]?(?:好笑|可爱|期待|高兴|得意|好玩)|没(?:有)?(?:笑|抽到|中奖)|'
    r'别.{0,8}(?:表情|贴图|图了|调侃|开玩笑)|(?:禁止|停止|取消|不发|不收|不需要|不喜欢).{0,6}(?:表情|贴图)'
)
_SOCIAL_Q = re.compile(
    r'(?:真的(?:假[的哒])?|真的假的|这[也都]行|还有这种操作|你也太厉害了吧|'
    r'不会吧|这么巧|哈哈+|笑死我了|你猜|可爱吧|我厉害吧|啊+|咦+|啥玩意)[啊呀嘛吗呢吧]*[?？!！]+'
)
_BLOCKED = ('收敛', '不悦', '生气', '缓和', '认真', '休息')
_NEGATIVE = ('disagreement', 'insult', 'apology', 'boundary')
# 标签与 stickers._INTENTS 一一对应。优先识别具体社交动作，避免先被泛化的笑声命中。
_CUES = (
    ('困', r'晚安|睡啦|睡了|睡觉去|困死|好困|困了|困得|困到|犯困|打哈欠|睁不开眼|先睡|梦里见|😴|🥱'),
    ('感谢', r'谢谢|多谢|谢啦|谢了|感谢|辛苦啦|辛苦了|感激|感恩|救我狗命|🙏'),
    ('庆祝', r'恭喜|好耶|芜湖|出货了|过关了|通关了|抽到了|中奖啦|终于赢了|成功啦|撒花|🎉|🥳'),
    ('打招呼', r'早安|早上好|早呀|早哇|午安|下午好|晚上好|你好呀|嗨嗨|好久不见|我来啦|冒个泡|^早[呀啊~～！!。]*$|👋'),
    ('加油', r'加油|冲鸭|冲啊|冲冲|祝我好运|稳住|看好你|你可以的|奥利给|💪'),
    ('围观', r'吃瓜|围观|看戏|前排|搬个?小板凳|路过围观|坐看|瓜子|🍿'),
    ('期待', r'好想看|坐等|期待|蹲[个一]|等不及|快让我看看|搓手|迫不及待|等你更新'),
    ('得意', r'得意|嘚瑟|得瑟|拿捏|包在我身上|还得[是靠]我|我[可真]?太强|我厉害吧|我就知道|夸我|那可不|骄傲|哼哼|😎'),
    ('害羞', r'害羞|脸红|夸夸|夸得我|{character}[真好太].{0,2}(?:棒|厉害|可爱)|怪不好意思|🙈'),
    ('委屈', r'(?:{character}|你|我)又输了|小丑竟是我|又是我背锅|我太冤|我冤枉|无辜躺枪|🥺'),
    ('可爱', r'可爱|萌萌|萌死|萌化|小猫咪|小狗狗|软乎乎|毛茸茸|贴贴|🥰'),
    ('无语', r'无语|无言以对|语塞|给我整沉默|沉默了|看沉默了|一时竟|离了个大谱|我竟无法反驳|扶额|😑|🙃'),
    ('惊讶', r'居然|竟然|震惊|天[哪呐]|卧槽|我去[!！]|真的假的|不会吧|这么巧|没想到|好家伙|还有这种操作|😮|😲'),
    ('疑惑', r'疑惑|迷惑|看不懂|什么鬼|啥玩意|这[都也]行|摸不着头脑|满头问号|🤨|❓'),
    ('会心一笑', r'哈{2,}|嘻{2,}|嘿{2,}|笑死|笑不[活动]|笑喷|笑出|笑了|太好笑|绷不住|太逗|乐死|乐了|没绷住|蚌埠住|有被笑到|笑到|好好笑|[😂🤣😆😁]|(?<![a-z])(?:xswl|lol)(?![a-z])'),
    ('赞同', r'确实|说得对|我也觉得|就是就是|说的对|没毛病|有道理|有一说一|同意|赞同|支持|没错|对对|👍'),
)


def open_to_sticker(signal, state):
    """她自己想发图时只看她和对方的状态。聊的内容适不适合配图，由她看着聊天判断。"""
    return (signal in ('neutral', 'warmth', 'tease') and state.get('available') is not False
            and state.get('emotion') not in _BLOCKED and state.get('style') != 'plain'
            and state.get('signal') not in _NEGATIVE and '不调侃' not in (state.get('tone') or ''))


def _allowed(state, text):
    if (not isinstance(text, str) or not text.strip() or len(text) > 90
            or not open_to_sticker('neutral', state) or _LINK.search(text)
            or _SERIOUS.search(text) or '\n' in text):
        return False
    return not re.search('[?？]', text) or bool(_SOCIAL_Q.fullmatch(text.strip()))


def _cue(text):
    return next((label for label, pattern in _CUES if re.search(pattern.replace('{character}', character.snapshot().pattern), text, re.I)), '')


def intent(state, direct_text):
    """召回一种候选情绪，不把既有情绪当成发图许可。"""
    if not _allowed(state, direct_text):
        return ''
    label = _cue(direct_text.strip()) or state.get('sticker')
    return label if label in _INTENTS else ''


def _eligible(option, label):
    # Album.offer 原生返回 {id, uri}。若调用方额外给出审核/权限信息，任何否定都生效。
    return (isinstance(option, dict)
            and isinstance(option.get('id'), str)
            and re.fullmatch(r'[a-zA-Z0-9_-]{1,60}', option['id'])
            and option.get('intent', label) == label and option.get('state', 'approved') == 'approved'
            and not option.get('locked') and not option.get('blocked')
            and all(option.get(k, True) is True for k in ('authorized', 'usable', 'approved')))


def allows_sticker(packet, state, direct_text):
    return (packet.get('move') in ('react', 'extend', 'answer')
            and packet.get('signal', 'neutral') in ('neutral', 'warmth', 'tease')
            and 'public_index' not in packet and _allowed(state, direct_text)
            and _allowed(state, packet.get('text')) and len(packet['text']) <= 56)


def choose(packet, state, direct_text, options, mode='normal', *, selected=None):
    """只返回本轮候选 ID。调用方仍须在实际发送前重新确认授权、冷却和文件。"""
    if mode not in ('normal', 'lively', 'quiet') or not options or not allows_sticker(packet, state, direct_text):
        return ''
    text = packet['text']
    incoming, reply = _cue(direct_text.strip()), _cue(text.strip())
    label = state.get('sticker') or incoming or reply
    if label not in _INTENTS or (not selected and reply and reply != label):
        return ''
    proposed = packet.get('sticker')
    key = next((x['id'] for x in options if _eligible(x, label) and (not proposed or x['id'] == proposed)), '')
    if not key:
        return ''
    if selected==label and mode!='quiet':
        return key
    # 纯社交短答可以配图，普通问答、连续解释或严肃纠错不走自动补图。
    social = packet.get('signal') in ('warmth', 'tease')
    if packet['move'] == 'answer' and (len(text) > 32 or not reply or not (incoming or social)):
        return ''
    if mode == 'quiet':
        return key if proposed and reply and incoming else ''
    if proposed and (reply or incoming == label):
        return key
    if reply and (incoming == reply or social):
        return key
    if not reply:
        return key if mode == 'lively' and packet['move'] == 'react' and social and incoming == label else ''
    # 单边情绪线索按文本稳定抽样，重放同一轮不反复抽签。冷却仍由表情库执行。
    return key if mode == 'lively' or chance(direct_text, text, .45) else ''
