"""One local delay, before the existing reply claim. Never sends anything."""
import re
from . import character
import time
import unicodedata

MAX_MS = 3000
AUTO = -1
AUTO_PER_CHAR_MS = 120
AUTO_MIN_MS = 600
GUIDE = (
    '可以在本轮最终回复的 JSON 中加 typing_ms（0 到 3000 毫秒）。如果 toolbox 列出 reply_delay，也可用它。'
    '模拟打字只是发送前在本机短暂停顿，不需要 QQ 权限，不改变 QQ 输入状态，不能让对方看到正在输入。'
    '普通对话不必设置。有新消息排队或本轮即将过期时可能缩短或跳过。'
    '不额外发送消息，不设置全局开关。只有明确的本会话偏好记录才表示以后也适用。'
)


def _number(value, maximum):
    # Reject bool, NaN, infinities, strings and unbounded integers.
    return type(value) in (int, float) and 0 <= value <= maximum


def attach(session):
    def reply_delay(seconds):
        if not session.allowed():
            return None
        if not _number(seconds, 3):
            return dict(accepted=False, reason='秒数须为 0 到 3 之间的数字'), '秒数无效'
        ms = round(seconds * 1000)
        session.reply_delay_ms = ms
        return (dict(accepted=True, typing_ms=ms, scope='仅本轮最终回复', local_only=True,
                     qq_permission_required=False, qq_typing_indicator=False, sends_message=False,
                     note='只安排本机等待。未发消息，排队或临近过期时会缩短。'),
                f'本轮计划等待 {ms} 毫秒' if ms else '本轮不额外等待')
    session.register('reply_delay', '模拟打字',
        'seconds 填 0 到 3 的数字，可带小数，0 取消。本轮最终回复前本地等待，无需 QQ 授权，'
        '不显示正在输入，不另发消息，不累计。也可直接在最终回复中设置 typing_ms。', reply_delay)


def resolve(text, result, session=None, preference=None):
    """The last explicit request wins. Never accumulate per-model or per-tool delays."""
    for ms in (result.get('typing_ms'), getattr(session, 'typing_ms', None),
               getattr(session, 'reply_delay_ms', None)):
        if _number(ms, MAX_MS):
            return round(ms)
    if preference == AUTO:
        return estimate(text)
    return preference if type(preference) is int and 0 <= preference <= MAX_MS else 0


def estimate(text):
    """Auto typing time: 120 ms per visible character, 600..3000 ms.
    Emoji-only, punctuation-only, empty or very short replies get the floor."""
    s = ''.join(text.split()) if type(text) is str else ''
    if not s or all(unicodedata.category(c)[0] in 'SPCM' for c in s):
        return AUTO_MIN_MS
    return max(AUTO_MIN_MS, min(MAX_MS, AUTO_PER_CHAR_MS * len(s)))


def wait(ms, guard, busy, queued, age):
    """Return actual elapsed milliseconds or None if the pending reply was canceled."""
    if not _number(ms, MAX_MS) or not ms:
        return 0
    start = time.monotonic()
    # Both inboxes reject a stale turn at 60 s. Leave time for the original checks.
    from . import limits
    cutoff = limits.DEFAULTS['message_age_seconds']-2
    until = min(start+ms/1000, queued+cutoff, start+cutoff-age)
    while True:
        if not guard():
            return None
        remaining = until-time.monotonic()
        if remaining <= 0 or busy():
            return max(0, round((time.monotonic()-start)*1000))
        time.sleep(min(.1, remaining))


def preference(text):
    """Explicit ongoing instructions only. Caller verifies a fresh plain owner DM."""
    if type(text) is not str or not 1 <= len(text) <= 80:
        return None
    s = re.sub(r'[ \t,，]', '', unicodedata.normalize('NFKC', text)).rstrip('。!')
    s = re.sub(r'^(?:'+character.snapshot().pattern+r')?(?:请)?(?:你)?', '', s)
    if re.fullmatch(r'(?:以后|今后|从现在起|从现在开始)?(?:请)?(?:你)?(?:回复我?(?:时|前)?)?'
                    r'(?:(?:别再?|不要再?|不用再?|不需要再?|取消|关闭|关掉)(?:给我)?(?:模拟打字(?:的?延迟)?|打字延迟|回复延迟|延迟回复)(?:了)?'
                    r'|恢复(?:默认|正常)回复速度|忘掉我的回复节奏)', s):
        return 0
    m = re.fullmatch(r'(?:以后|今后|从现在起|从现在开始|每次)(?:请)?(?:你)?(?:都)?(?:每次)?'
                     r'(?:(?:给我)?(?:回(?:复)?我?(?:的?消息)?|发消息)(?:的?时候|时|前)?)?'
                     r'(?:都)?(?:请)?(?:给我)?(.+?)(?:吧)?', s)
    if not m:
        return None
    action = m[1]
    if re.fullmatch(r'(?:(?:加上?|开启|启用|打开|用|来|设置)(?:一个|一点|点)?)?'
                    r'(?:模拟(?:一下)?打字(?:的?延迟)?|打字延迟|回复延迟)',action):
        return AUTO
    if action in ('慢一点','慢点','稍微慢一点','稍微慢点') and '回' in s:
        return AUTO
    n = re.fullmatch(r'(?:打字延迟|回复延迟|延迟|停顿|等)(?:设为|设置为)?'
                     r'([0-3](?:\.[0-9]{1,3})?|[一二两三半])秒(?:再回(?:复)?我?)?',action)
    if n and ('回' in s or '打字' in s):
        value = {'半':.5,'一':1,'二':2,'两':2,'三':3}.get(n[1])
        seconds = float(n[1]) if value is None else value
        if _number(seconds,3):
            return round(seconds*1000)
    return None


def label(mode):
    if mode == AUTO:
        return '仅本私聊模拟打字，按回复长度短暂停顿'
    return f'仅本私聊发送前等待 {mode/1000:g} 秒'


def note(elapsed):
    if not elapsed:
        return '本轮跳过额外等待，未设置 QQ 输入状态'
    return f'本机等待 {elapsed} 毫秒，未设置 QQ 输入状态'
