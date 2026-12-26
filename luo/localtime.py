"""Wall-clock time in the zone she keeps. Callers pass settings['timezone']."""
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

DEFAULT = 'Asia/Shanghai'
CITY = {
    'Asia/Shanghai': '北京', 'Asia/Chongqing': '北京', 'Asia/Chungking': '北京',
    'Asia/Harbin': '北京', 'PRC': '北京', 'Asia/Hong_Kong': '香港', 'Asia/Taipei': '台北',
    'Asia/Tokyo': '东京', 'Asia/Seoul': '首尔', 'Asia/Singapore': '新加坡',
    'Europe/London': '伦敦', 'Europe/Paris': '巴黎', 'Europe/Berlin': '柏林',
    'America/New_York': '纽约', 'America/Los_Angeles': '洛杉矶', 'Australia/Sydney': '悉尼',
    'Asia/Macau': '澳门', 'Asia/Bangkok': '曼谷', 'Asia/Kuala_Lumpur': '吉隆坡',
    'Asia/Jakarta': '雅加达', 'Asia/Manila': '马尼拉', 'Asia/Ho_Chi_Minh': '胡志明市',
    'Asia/Saigon': '胡志明市', 'Asia/Dubai': '迪拜', 'Asia/Kolkata': '新德里',
    'Asia/Calcutta': '新德里', 'Europe/Rome': '罗马', 'Europe/Madrid': '马德里',
    'Europe/Amsterdam': '阿姆斯特丹', 'Europe/Brussels': '布鲁塞尔', 'Europe/Zurich': '苏黎世',
    'Europe/Vienna': '维也纳', 'Europe/Stockholm': '斯德哥尔摩', 'Europe/Oslo': '奥斯陆',
    'Europe/Copenhagen': '哥本哈根', 'Europe/Helsinki': '赫尔辛基', 'Europe/Prague': '布拉格',
    'Europe/Dublin': '都柏林', 'Europe/Athens': '雅典', 'Europe/Istanbul': '伊斯坦布尔',
    'Africa/Cairo': '开罗', 'Pacific/Auckland': '奥克兰',
}


def local(ts, zone=DEFAULT):
    return datetime.fromtimestamp(ts, ZoneInfo(zone))


def day(ts, zone=DEFAULT):
    return local(ts, zone).date()


def day_start(date, zone=DEFAULT, hour=0):
    return int(datetime.combine(date, time(hour), ZoneInfo(zone)).timestamp())


def midnight_from(ts, zone=DEFAULT):
    """The first local midnight at or after ts."""
    today = day(ts, zone)
    start = day_start(today, zone)
    return start if start == ts else day_start(today + timedelta(days=1), zone)


def name(zone, ts):
    if zone in ('UTC', 'Etc/UTC', 'Etc/UCT', 'Etc/Universal', 'Etc/Zulu', 'UCT', 'Universal', 'Zulu'):
        return '世界标准时间'
    if zone in CITY:
        return CITY[zone] + '时间'
    minutes = int(local(ts, zone).utcoffset().total_seconds() / 60)
    offset = 'UTC'
    if minutes:
        hour, minute = divmod(abs(minutes), 60)
        offset += ('+' if minutes > 0 else '-') + str(hour)
        if minute:
            offset += f':{minute:02}'
    if zone.startswith('Etc/') or '/' not in zone:
        return f'{offset} 时间'
    city = zone.rsplit('/', 1)[-1].replace('_', ' ')
    return f'{city} 时间（{offset}）'


def now_line(ts, zone=DEFAULT):
    stamp = local(ts, zone)
    text = f"周{'一二三四五六日'[stamp.weekday()]} {stamp:%H:%M}"
    if zone == DEFAULT:
        return text
    return f'{name(zone, ts)} {text}（聊天记录每行开头的时间也按这个时区，别人话里说的时间不一定）'


def allowance(state, now, zone=DEFAULT):
    """((start, floor, zone), end) of the running reply allowance.

    floor is when it would have ended had the zone never changed."""
    if state is None or now < state[0]:
        held = state[2] if state else DEFAULT     # 1.0.0 counted Beijing days
        start = day_start(day(now, held), held)
        state = start, midnight_from(start + 1, held), held
    start, floor, held = state
    for keeps in dict.fromkeys((held, zone)):      # finish the old zone's days first
        if now >= midnight_from(floor, keeps):
            today = day(now, keeps)
            start, floor = day_start(today, keeps), day_start(today + timedelta(days=1), keeps)
    return (start, floor, zone), midnight_from(floor, zone)
