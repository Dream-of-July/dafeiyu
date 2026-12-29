"""Prompt assembly and host rules for a single mate turn."""

import re
import unicodedata
from dataclasses import dataclass, replace

from . import owner as owner_info
from . import mate_text, model, stickers, turns


_URL = re.compile(r'''(?:[a-z][a-z0-9+.-]*://|www\.)[^\s<>"'“”‘’「」《》【】（）。，！？、；…]+''', re.I)
_REFERENCE = re.compile(rf'{_URL.pattern}|(?:回 *)?#\d+', re.I)
_CODE = re.compile(r'(?<![a-zA-Z0-9_])p\d+(?![a-zA-Z0-9_])')
_IMAGE = re.compile(r'（表情包）|\[图[a-zA-Z]\]|\[视频：(?:图[A-D]){1,3}\]')
_SPEAKER = re.compile(r'^(?:大肥鱼|你)\s*[:：]\s*')
_AT = re.compile(r'^[@＠][^\s，,、。：:！？!?；;【】「」《》]+[\s，,、。：:]*')
_CALL = re.compile(r'(?<![a-zA-Z0-9._/-])[@＠] *')
_NOBODY = re.compile(r'[我你您他她它咱谁不得过了]|一下|$')  # the verb, as in 别@我 or 我 @ 不了
MAX_AT = 3
_EMOJI = '\u2190-\u2bff\ufe0f\U0001f000-\U0001faff'
_WRAPPERS = {'"': '"', "'": "'", '“': '”', '‘': '’', '「': '」', '『': '』'}
_PROTECTED = {'「': '」', '《': '》'}
_INVISIBLE = frozenset('\u034f\u115f\u1160\u17b4\u17b5\u3164\uffa0')
_SIGNALS = ('insult', 'boundary', 'apology', 'disagreement', 'tease')
_GREETING = re.compile(r'(?:早上|中午|下午|晚上|大家|你们?)好[呀啊]?|早安|早[呀啊]?|晚安|哈+|.{1,3}快乐')
_DROP_LEAD = frozenset(('唉', '哎', '诶', '哎哟', '确实', '对', '嗯', '好吧', '怎么了', '怎么啦'))
_SPLIT_LEAD = re.compile(r'哈哈+(?:…+|\.{3,})?|笑死|草|好耶|绷不住了')
_CITED = re.compile(r'[（(]回复?\s*(?=\S)')
_QUESTION = re.compile(r'[?？]|要不要|能不能|可不可以|有没有|是不是|会不会|该不该|好不好|'
                       r'怎么|怎样|为什么|为何|哪[里儿个些]|几点|多少|什么时候|(?:什么|啥|吗)呀$|谁')


@dataclass(frozen=True)
class Reply:
    say: tuple[str, ...]
    to: int | None
    quote: bool
    sticker: str
    react: str
    poke: bool
    need: str
    later: str
    signal: str
    worth: int = 1
    keep: tuple[tuple[str, str], ...] = ()
    ats: tuple[tuple[str, str], ...] = ()  # the name as written after @, and whose account it is
    forward: str = ''  # a message from the chat, passed on as it is
    cites: tuple[tuple[str, int], ...] = ()  # a bubble, and the line it quotes
    visit: dict | None = None


def overlay(app):
    shop = getattr(app, 'workshop', None)
    return shop.overlay().strip() if shop else ''


def system(name, persona, tastes, *, private=False, rules='', poke=True, stickers_on=True, collect=True, grown=None, visit=False) -> str:
    template = mate_text.PRIVATE if private else mate_text.GROUP
    if private and visit:
        template = mate_text.PRIVATE_VISIT
    if not poke or not stickers_on or not collect:
        template = '\n'.join(line for line in template.split('\n')
                             if (poke or not line.startswith('"poke"')) and
                                (stickers_on or not line.startswith('"sticker"')) and
                                (collect or not line.startswith('"keep"')))
    if grown:
        note, examples = grown
        head, tail = template.split(mate_text.EXAMPLES, 1)
        # format() below reads braces, and these lines came out of a chat.
        lines, note = ('\n'.join(examples)+'\n\n' if examples else ''), f'【你最近的心得】\n{note}\n\n' if note else ''
        note, lines = (text.replace('{', '{{').replace('}', '}}') for text in (note, lines))
        template = head + note + mate_text.EXAMPLES + lines + tail.split('\n\n', 1)[1]
    if rules:
        persona += f'\n\n{owner_info.name}定的规矩，照做：\n' + rules + '\n'
    rendered = '；'.join(f"{item['topic']}：{item['stance']}"[:80] for item in tastes)
    return template.format(name=name, persona=persona, tastes=rendered)


def _neutralise(text):
    return ''.join(re.sub(r'^(\s*)【', r'\1〔', line) for line in text.splitlines(keepends=True))


def _sections(*sections):
    return '\n\n'.join(f'【{heading}】\n{body}' if heading else body
                       for heading, body in sections if body.strip())


def _people_lines(people):
    return '\n'.join(' '.join(_neutralise(person).splitlines()) for person in people)


def user(scene, *, clock, why, card='', people=(), diary='', facts='', extra='',
         private=False, as_payload=False, live=False, speaker='', hints=(), temporary='') -> str | model.TextPayload:
    settled = () if private else getattr(scene, 'settled', ())
    group = '这个群', _neutralise(card)
    present = '在场的人', _people_lines(people)
    journal = '你自己', _neutralise(diary)
    chat = ('你们的聊天' if private else '群聊', scene.recent if settled else scene.text)
    end = (
        ('刚查到的', _neutralise(facts)),
        ('', extra),
        ('现在', clock),
        ('这次', why),
    )
    # Separators belong to the following part, including the first history block.
    live = live and not private
    head = _sections(group, journal) if live else ''
    parts = [head] if head else []
    if settled:
        parts.append(('\n\n' if head else '')+'【前面的聊天】\n'+settled[0])
        parts.extend('\n'+part for part in settled[1:])
    if live:
        tail = _sections(chat, ('说话的这位', _people_lines([speaker])), ('', _people_lines(hints)),
                         ('你自己', _neutralise(temporary)), *end)
        for body in (_sections(present), tail):
            if body:
                parts.append(('\n\n' if parts else '')+body)
    else:
        parts.append(('\n\n' if settled else '')+_sections(group, present, journal, chat, *end))
    text = ''.join(parts)
    # A catch-up window can hold fourteen history blocks just before it slides.
    if len(parts) <= 1 or live and len(parts) > model.MAX_TEXT_PARTS:
        parts = None
    return model.TextPayload(text, parts=parts, task='群聊') if as_payload else text


def _urls(text):
    for match in _URL.finditer(text):
        url = match.group()
        for left, right in (('(', ')'), ('[', ']')):
            while url.endswith(right) and url.count(right) > url.count(left):
                url = url[:-1]
        yield url


def _hidden(text):
    # A joiner between two emoji parts is part of one visible emoji.
    joined = re.sub(rf'(?<=[{_EMOJI}])\u200d(?=[{_EMOJI}])', '', text)
    joined = re.sub('\U0001f3f4[\U000e0030-\U000e0039\U000e0061-\U000e007a]{3,6}\U000e007f', '\U0001f3f4', joined)
    return any(_invisible(char) for char in joined)


def _invisible(char):
    kind = unicodedata.category(char)
    if kind == 'Cn' and '\U0001f000' <= char <= '\U0001faff':
        return False  # an emoji newer than this Python's tables
    return kind.startswith('C') or kind in ('Zl', 'Zp') or char in _INVISIBLE


def _clean(text, names, calls=False):
    text = ' '.join(text.split())
    while text:
        original = text
        text = text.rstrip('。 ').strip()
        if len(text) > 1 and _WRAPPERS.get(text[0]) == text[-1]:
            text = text[1:-1].strip()
        text = _SPEAKER.sub('', text)
        text = _REFERENCE.sub(lambda match: match[0] if _URL.match(match[0]) else ' ', text)
        text = ' '.join(text.split())
        if not calls and text.startswith(('@', '＠')):
            name = next((name for name in names if text.startswith(name, 1)), '')
            text = text[1+len(name):].lstrip(' ，,、。：:') if name else _AT.sub('', text)
        if text == original:
            break
    return text


def _cited(text, scene, to):
    """Split off a leading （回#3） or （回名字）, the way the chat shows her a quote. Returns the text and that line."""
    match = _CITED.match(text)
    if not match:
        return text, None
    rest = text[match.end():]
    if number := re.match(r'#(\d{1,9})[)）]', rest):
        line, end = scene.by_n(int(number[1])), number.end()
    elif start := re.match(r'「([^」]*)」[)）]', rest):
        line, end = None, start.end()
    else:
        name = next((name for name in sorted({*filter(None, scene.names.values()), '你', '我'}, key=len, reverse=True)
                     if rest.startswith((name+'）', name+')'))), '')
        if not name:
            return text, None  # Ordinary brackets.
        end = len(name)+1
        theirs = [x for x in scene.lines if scene.names.get(x.who) == name]
        line = to if to in theirs else theirs[-1] if theirs else None
    return rest[end:].lstrip(' ：:'), line if line and line.who != 'self' else None


def _calls(text, people, called):
    """Settle every @ in a bubble. Returns the text and whether a name fitted nobody.

    A person is called once a turn. After that, and for the empty accounts in
    people, the name stays and the @ goes.
    """
    done, missed = '', False
    names = sorted(people, key=len, reverse=True)
    while match := _CALL.search(text):
        before, rest = text[:match.start()], text[match.end():]
        fits = [name for name in names if rest[:len(name)].casefold() == name.casefold()
                and not (re.match('[a-zA-Z0-9]', rest[len(name):]) and re.search('[a-zA-Z0-9]$', name))]
        fits = [name for name in fits if len(name) == len(fits[0])]
        # Two people may differ only in capitals. Her exact spelling decides, never a guess.
        name = next((name for name in fits if rest.startswith(name)),
                    fits[0] if len({people[name] for name in fits}) == 1 else '')
        if not name:
            if _NOBODY.match(rest):
                done, text = done + before + match[0], rest
                continue
            missed = True
            # Nothing is worse than an @ that looks real and reaches nobody.
            trimmed = '@' + rest if done or before.strip() else _AT.sub('', '@' + rest)
            done, text = done + before, trimmed.removeprefix('@')
            continue
        said, rest = rest[:len(name)], rest[len(name):]
        if before[-1:] in ('(', '（') and rest[:1] in (')', '）'):
            before, rest = before[:-1], rest[1:]
        account = people[name]
        if account and len(called) < MAX_AT and account not in (uid for _, uid in called):
            called.append((said, account))
            said, rest = '@' + said + ' ', rest.lstrip(' ，,、：:')
        done, text = done + before + said, rest
    return (done + text).strip(), missed


def _quote(target, lines):
    """Quote only when somebody else spoke after the target, the way people do."""
    if target is None or target.who == 'self':
        return False
    after = [line for line in lines[lines.index(target)+1:] if line.who not in ('self', target.who)]
    return len(after) >= 2 or bool(after) and lines[-1].ts - target.ts > 40


def parse(raw, scene, *, own=(), sources='', max_chars=300, stickers_on=False, attached=(),
          allow_need=True, allow_echo=False, people=None, strict=False) -> tuple[Reply | None, str]:
    if not isinstance(raw, dict):
        return None, 'shape'
    say = raw.get('say', [])
    if isinstance(say, str):
        say = [say]
    if not isinstance(say, list) or any(not isinstance(text, str) for text in say):
        return None, 'shape'
    say = [part for text in say for part in re.split(r'[\r\n]+', text)]

    names = sorted(filter(None, scene.names.values()), key=len, reverse=True)
    allowed_urls = set(_urls(sources))
    lines = tuple(scene.lines)
    human = [turns.norm(line.text) for line in lines if line.who != 'self']
    recent = set(human[-6:])
    repeated = {}
    for line in lines[-10:]:
        if line.who != 'self':
            repeated.setdefault(turns.norm(line.text), set()).add(line.who)
    previous = {turns.norm(text) for text in own}
    bubbles, ats, cites = [], [], []
    to = raw.get('to')
    target = scene.by_n(to) if type(to) is int else None
    seen = set()
    for text in say:
        if any(code in scene.names for code in _CODE.findall(text)):
            return None, 'code'
        if _IMAGE.search(text):
            return None, 'marker'
        if _hidden(text):
            return None, 'text'
        if any(url not in allowed_urls for url in _urls(text)):
            return None, 'link'
        text, cited = _cited(text.strip(), scene, target)
        text = _clean(text, names, people is not None)
        if people is not None:
            text, missed = _calls(text, people, ats)
            if missed and strict:
                return None, 'at'
        if len(text) > max_chars:
            return None, 'long'
        normal = turns.norm(text)
        if not text or (len(normal) >= 3 and normal in previous):
            continue
        if (not allow_echo and normal in recent and len(normal) >= 3 and not _GREETING.fullmatch(normal)
                and len(repeated.get(normal, ())) < 2):
            continue
        key = normal or text
        if key not in seen and len(bubbles) < 3:
            seen.add(key)
            bubbles.append(text)
            if cited:
                cites.append((text, cited.n))

    def choice(field, allowed):
        value = raw.get(field)
        return value if isinstance(value, str) and value in allowed else ''

    def short(field):
        value = raw.get(field)
        return value.strip()[:120] if isinstance(value, str) else ''

    keep = raw.get('keep')
    sent = str(raw.get('sticker') or '').strip()
    if isinstance(keep, dict) and len(keep) == 1 and sent.startswith('#') and sent in attached and not set(keep) & set(attached):
        keep = {sent: next(iter(keep.values()))}  # An earlier picture has lost its letter. She means the one she is sending.
    saved = tuple((tag, note) for tag, value in keep.items()
                  if tag in attached and isinstance(value, str) and (note := stickers.short_note(value.strip()[:40])))[:2] if isinstance(keep, dict) else ()
    return Reply(tuple(bubbles), target.n if target else None, _quote(target, lines),
                 stickers.short_note(raw.get('sticker')) if stickers_on else '', choice('react', mate_text.REACTS), raw.get('poke') is True,
                 short('need') if allow_need else '', short('later'), choice('signal', _SIGNALS),
                 worth if type(worth := raw.get('worth')) is int and 0 <= worth <= 3 else 1, saved, tuple(ats),
                 forward[:12] if isinstance(forward := raw.get('forward'), str) else '', tuple(cites),
                 raw.get('visit') if type(raw.get('visit')) is dict else None), ''


def _outside_quotes(text, index):
    ends = []
    for char in text[:index]:
        if ends and char == ends[-1]:
            ends.pop()
        elif char in _PROTECTED:
            ends.append(_PROTECTED[char])
    return not ends


def echo(reply, scene):
    humans = [x for x in scene.lines if x.who != 'self' and not getattr(x, 'away', False)]
    recent = {turns.norm(line.text) or line.text for line in humans[-20:]}
    return any((turns.norm(text) or text) in recent for text in reply.say)


def shape(reply, scene, *, rng) -> Reply:
    if echo(reply, scene):
        return replace(reply, quote=False)
    if sum(map(len, reply.say)) > 40 or any(_URL.search(text) for text in reply.say):
        return reply

    names = tuple(filter(None, scene.names.values()))
    bubbles, cites = [], []
    for index, text in enumerate(reply.say):
        cited = dict(reply.cites).get(text)
        head, comma, tail = text.partition('，')
        parts = (text,)
        if comma and tail.strip() and _outside_quotes(text, len(head)):
            head, tail = head.strip(), tail.strip()
            crosses_name = any(name in text and name not in head and name not in tail for name in names)
            if not crosses_name:
                if head in _DROP_LEAD and not any(name in head for name in names):
                    parts = (tail,)
                elif len(bubbles) + len(reply.say) - index < 3:
                    if _SPLIT_LEAD.fullmatch(head) or (
                            len(reply.say) == 1 and '，' not in tail and min(len(head), len(tail)) >= 3):
                        parts = (head, tail)
        for part in parts:
            if (len(part) > 4 and part.endswith('呀')
                    and _outside_quotes(part, len(part)-1)
                    and not any(_outside_quotes(part, ask.start()) for ask in _QUESTION.finditer(part))
                    and not any(part.endswith(name) for name in names)):
                part = part[:-1].rstrip()
            bubbles.append(part)
            if cited:
                cites.append((part, cited))
                cited = None
    return replace(reply, say=tuple(bubbles), cites=tuple(cites))


def leaks(reply, notes, rules='') -> bool:
    """Whether a bubble repeats a stretch of a private note, wording and all."""
    said = [turns.norm(text) for text in reply.say]
    said.append(''.join(said))  # Cut into two bubbles, a note is still read as one.
    if rules:
        # parse() has already judged the links, and "https://www." alone is twelve characters.
        spoken, kept = ''.join(_URL.sub(' ', text) for text in reply.say), _URL.sub(' ', rules)
        for text, source in ((spoken, kept), (turns.norm(spoken), turns.norm(kept))):
            if any(text[i:i+12] in source for i in range(len(text)-11)):
                return True
    for note in map(turns.norm, notes):
        size = min(8, len(note))
        if size >= 4 and any(note[i:i+size] in text for text in said for i in range(len(note)-size+1)):
            return True
    return False


def unprompted(reply, join, *, rng) -> Reply:
    """Hold back an interjection nobody asked for, by her own rating and the owner's dial.

    The rating sorts lines only roughly, so this mostly controls how often she cuts in.
    """
    if join >= 20:
        keep = reply.worth >= 1
    else:
        keep = reply.worth >= 2 or join > 7 and reply.worth == 1 and rng.random() < 1/3
    return reply if keep else replace(reply, say=(), sticker='', forward='', poke=False, need='', later='')


def _placed(names):
    """Where _calls() put an @. The same letters in an address are only text."""
    names = '|'.join(re.escape('@' + name) for name in sorted(names, key=len, reverse=True))
    return f'({names})(?= |$)'


def packet(reply, bubble, *, first=True) -> dict:
    called = [[name, uid] for name, uid in reply.ats if re.search(_placed([name]), bubble)]
    return dict(move='answer' if reply.to is not None else 'react', text=bubble,
                topic='', point='', stance='', revision='', open='', bridge='',
                signal=reply.signal if first else '', sticker='', **({'_at': called} if called else {}))


def spoken(packet) -> list:
    """The words as QQ segments, with every settled @ turned into a real one."""
    text, called = packet['text'], dict(packet.get('_at') or ())
    if not called:
        return [dict(type='text', data=dict(text=text))]
    segments = []
    for part in re.split(_placed(called), text):
        uid = called.pop(part[1:], '') if part.startswith('@') else ''
        if uid:
            segments.append(dict(type='at', data=dict(qq=uid)))
        elif part:
            segments.append(dict(type='text', data=dict(text=part)))
    return segments


def pause_seconds(text, rng) -> float:
    visible = sum(not char.isspace() and not _invisible(char)
                  and unicodedata.category(char) not in ('Mn', 'Me') for char in text)
    return max(1.5, min(9.0, 1.2 + 0.28 * visible + 1.5 * rng.random()))
