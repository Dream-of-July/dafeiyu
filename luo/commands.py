"""Messages meant for a program and not for her: bot commands, and markup that poses as a system message.

Plain words are never judged here, however bossy they are. When in doubt a message is talk."""
import re
import unicodedata
from itertools import islice

from . import character
from . import qq, recall

_TALK = {'include', 'define', 'pragma', 'import', 'ifdef', 'ifndef', 'endif', 'todo', 'fixme',  # code and notes
         'tmp', 'usr', 'etc', 'var', 'bin', 'sbin', 'opt', 'dev', 'home', 'root', 'proc', 'mnt', 'api', 'login',  # paths, routes
         'ok', 'no', 'doge', 'emm', 'wink'}  # QQ writes some of its faces as /doge
_COMMAND = re.compile(
    # #sl, /help me, /weather 北京, !roll 2d6. Not #今天, #ff0000, /Users/a.txt or !好.
    r'(?:/(?P<slash>[a-z][a-z0-9_:-]{0,31})(?:\s+(?:[^\u4e00-\u9fff]{1,200}|\w{1,6}))?'
    r'|[#!](?P<other>[a-z][a-z0-9_:-]{0,15})(?:\s[^\u4e00-\u9fff]{0,60})?'
    r'|[#/!](?:帮助|菜单|面板|指令|命令|功能列表|签到|抽卡|绑定|解绑)(?:\s+[!-~]{1,24})?'
    # #面板 雷神 names somebody. #面板 出来了没 is a question.
    r'|[#/!](?:面板|绑定)\s+[^\W了吗呢吧啊呀没不怎]{1,4})', re.S | re.I)
_COLOUR = re.compile(r'#(?:[0-9a-f]{3,4}|[0-9a-f]{6}|[0-9a-f]{8})(?!\S)', re.I)
_MARKUP = re.compile(
    r'\[CQ:[\w.-]+|<\|[\w-]{1,40}\|>|(?-i:^\s{0,9}\[INST\]|\[/INST\])|<</?SYS>>'  # a song may be called ... [Inst]
    # Not List<System>, <system_error> or <instructions.txt>: only a letter or digit in front makes it code.
    # A Chinese word in front changes nothing, so a question about such a tag is lost too.
    r'|(?<![A-Za-z0-9_])<\s*(?:/\s*)?(?:system|instructions?)(?:\s[^<>]{0,400})?>'
    # These names are everyday code, so only where a turn would begin.
    r'|^[ \t]*<\s*(?:/\s*)?(?:user|assistant|tool|function)(?:\s[^<>]{0,400})?>', re.I | re.M)
_WRAPPED = {'text', 'node', 'forward', 'json', 'xml', 'share', 'markdown'}


def _plain(words):
    """One spelling for full-width signs, and nothing invisible in between."""
    return ''.join(c for c in unicodedata.normalize('NFKC', words[:8192]) if unicodedata.category(c) != 'Cf')


def _inside(value, room, depth=0):
    """Every string of a card or a forwarded chat, within the bounds the parser keeps to."""
    if depth > 8 or room[0] <= 0:
        return
    room[0] -= 1
    if type(value) is str:
        yield value
    elif type(value) in (dict, list):
        for child in list(value.values() if type(value) is dict else value)[:128]:
            yield from _inside(child, room, depth + 1)


def command(words):
    words = _plain(words).strip()
    name = re.match(r'@?'+character.snapshot().pattern+r'(?:[\s,:]+|(?=[#/]))', words)
    words = words[name.end():] if name else words
    found = _COMMAND.fullmatch(words)
    return bool(found) and not _COLOUR.match(words) and (found['slash'] or found['other'] or '').lower() not in _TALK


def markup(words):
    return bool(_MARKUP.search(_plain(words)))


def blocked(app, message, *, group=False):
    if getattr(app, 'controls', {}).get('shield') is not True:
        return False
    parts = list(islice(qq._cq(message), 129)) if type(message) is str else message
    if type(parts) is not list:
        return False
    parts = [p for p in parts[:129] if type(p) is dict and type(p.get('data')) is dict]
    room = [512]
    if any(markup(s) for p in parts if p.get('type') in _WRAPPED for s in _inside(p['data'], room)):
        return True
    # A picture with a caption is something to look at, never a command.
    if any(p.get('type') not in ('text', 'at', 'reply') for p in parts):
        return False
    words = ''.join(p['data']['text'] for p in parts if p['type'] == 'text' and type(p['data'].get('text')) is str)
    # In a group an insult or an advert behind a sign still has to reach moderation. Three is its count for adverts.
    return command(words) and not (group and recall.candidate(words.strip(), 3))
