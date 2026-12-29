"""Decide whether to quote the verified current message, never resolve a target."""
import re
from . import character
from .turns import norm

# Keep this independent of platform IDs, prior messages, nicknames and model output.
_OTHER = re.compile(
    r'以前|之前|先前|刚刚|刚才|上(?:一|两|几|个|面|条|句|次|边|回)|前(?:面|一|两|几|条|句|天)|'
    r'昨天|昨晚|历史|原来|当时|最早|先前|过去|第[一二三四五六七八九十0-9]|'
    r'那(?:一|个消息|个信息|条|句|段|则|封|张)|他|她|别人|其他人|对方|群里|别的群|原消息|原文|'
    r'论文|文献|书中|这本书|名言|资料|原著|出处|参考|代码|链接|文章|网页|'
    r'消息(?:id|编号|号)|messageid|\d{4,}')
_NO = re.compile(
    r'不要|不许|不准|不用|不必|不能|不想|不再|不希望|不需要|不可以|不可|不让|'
    r'别|禁止|无需|取消|关闭|停止|避免|没有|没法|没用|无法|不引用|拒绝|只发文字')
_META = re.compile(
    r'为什么|为啥|为何|怎么|咋|如何|什么是|什么意思|什么叫|原理|介绍|教程|说明|解释|教我|'
    r'了解|是否支持|支持吗|有这个功能吗|是.{0,14}功能吗|功能在哪|有没有|之前|不是说|'
    r'说过|提到|比如|例如|假如|假设|如果|能否开发|添加|实现|开发|升级|以后|下次|将来')
_HERE = re.compile(r'本(?:条|句|消息)|这(?:一)?(?:条|句|段|则|封|个消息|个信息|张图)|当前(?:的)?(?:消息|信息|这条)')

def refuses_quote(text):
    """Whether this message plainly asks not to be quoted. What else it means is hers to read."""
    s = norm(text or '')
    return bool(re.search(r'只发文字|别带原文', s)
                or '引用' in s and _NO.search(s.replace('能不能', '能').replace('可不可以', '可以')))

def request_quote(text):
    """True requests this reply, False vetoes a new quote, None leaves it optional."""
    if not isinstance(text,str) or not text:return None
    s=norm(text)
    if not s:return None
    quoted='引用' in s
    if not quoted:
        return False if re.search(r'为什么|为何|为啥|历史消息|上一条消息|只发文字|别带原文',s) else None
    if (_META.search(s) or _OTHER.search(s) or _NO.search(s.replace('能不能','能').replace('可不可以','可以'))
            or re.search(r'[「“『"].{0,80}引用.{0,80}[」”』"]',text)):
        return False
    if _HERE.search(s):return True
    if re.search(r'(?:用|点|按|试试|开启|带上)(?:一下)?(?:qq)?(?:的)?(?:那个|这个|自带|原生|自带的|原生的)?(?:回复)?引用',s):
        return True
    if re.search(r'引用(?:回复|回我|我|一下|答复|消息回)',s):
        return True
    if re.fullmatch(r'(?:'+character.snapshot().pattern+r')?(?:请|帮我|你|能|可以|试试)*(?:回复)?引用(?:一下|试试|吧|呀|吗|呗|谢谢)*',s):
        return True
    return False
