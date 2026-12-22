"""One optional, text-only group call after the host has validated the plan."""
from contextlib import contextmanager
import re
import time

from . import curiosity, exemplars, public_feed, tone, turns, voice
from .model import ModelError

TIMEOUT = 20
RULES = """可以有脾气：嫌弃、抬杠、损一句、不想干就说不干，不用总顺着人。
别把对方的感受或天气换个说法再说一遍；没有自己的东西可加就不说。
对方只发“？”或质疑一句，不等于你错了：没人指出具体哪里错就不改口，不解释自己刚才猜对猜错。
不懂的词直接问。examples 是你以前说过的话，只学口气和长短，不照搬。
""" + voice.TASTES_RULE + """
只输出 JSON，格式为 {"text": "..."}，不说就把 text 留空。"""


def prompt(cfg, ctx):
    return (f'你是{cfg.name}。\n' + voice.visible_persona(cfg.persona)
            + voice.relationship_for(ctx,cfg.relationship) + voice.OLD_STYLE + '\n' + RULES)


def recent(ctx):
    # threads.project puts the current thread beside "threads", not in "others".
    rows = ctx.get('threads',{}).get('recent',ctx.get('recent',[]))
    return [dict(who=row['who'], said=row['said']) for row in rows[-8:]]


def match(tastes, ctx):
    if not tastes:
        return []
    lines = [row['said'] for row in recent(ctx)] + [ctx.get('text','')]
    text = '\n'.join(lines).casefold()
    return [item for item in tastes if any(
        alias.strip() and alias.strip().casefold() in text
        for alias in re.split(r'[/、]',item['topic']))][:3]


class Payload(dict):
    """Identify this call to the shared meter without adding model inputs."""


def payload(ctx, packet, home, room):
    line = ctx.get('text',ctx.get('direct_text',''))
    intent = dict(label='想表达的意思，不是成稿',text=packet['text'])
    if packet.get('about'):
        intent['about'] = packet['about']
    return Payload(recent=recent(ctx), to=line, intent=intent,
                   examples=exemplars.select(home,room,ctx['now'],line),
                   tastes=ctx.get('tastes',[]), length_hint=ctx.get('length_hint',12))


@contextmanager
def limited(client, gate=None, seconds=TIMEOUT):
    """Bound the provider's own timeout. Never move the SQLite meter to a worker thread."""
    start = time.monotonic()
    if gate is not None and not gate.acquire(timeout=seconds):
        raise TimeoutError()
    previous = getattr(client,'timeout',None)
    try:
        if type(previous) in (int,float):
            remaining = seconds - (time.monotonic()-start) if gate is not None else seconds
            if remaining <= 0:
                raise TimeoutError()
            client.timeout = min(previous,remaining)
        yield
    finally:
        if type(previous) in (int,float):
            client.timeout = previous
        if gate is not None:
            gate.release()


def write(model, cfg, ctx, packet, home, room, limit, trace, *, seconds=TIMEOUT):
    if (packet['move'] in ('pass','share') or not packet['text'] or 'tool_results' in ctx
            or ctx.get('tools_used') or packet.get('public_index')):
        trace.append('writer · 未运行')
        return packet
    def fallback(reason):
        trace.append('writer · 回退原稿 · '+reason)
        return packet

    try:
        body = payload(ctx,packet,home,room)
        body.seconds = seconds  # Metadata for Pool's meter gate, never a model input.
        start = time.monotonic()
        with limited(getattr(model,'delegate',model), seconds=seconds):
            out = model.generate(prompt(cfg,ctx),body,[],ctx['now'])
        if time.monotonic()-start > seconds:
            return fallback('timeout')
        if type(out) is not dict or set(out) != {'text'} or type(out['text']) is not str:
            return fallback('shape')
        text = out['text'].strip()
        if not text:
            if ctx.get('route') == 'direct':
                trace.append('writer · 已运行 · 选择沉默 · 直接回应保留原稿')
                return packet
            trace.append('writer · 已运行 · 选择沉默')
            return dict(packet,move='pass',text='')
        candidate,_ = turns.validate(dict(packet,text=text),ctx,reply_chars=limit)
        if candidate is None or tone.unsupported(text,ctx):
            return fallback('validate')
        if cfg.curiosity and curiosity.validate(candidate,ctx):
            return fallback('curiosity')
        try:
            public_feed.attach(candidate,[])
        except ValueError:
            return fallback('link')
    except TimeoutError:
        return fallback('timeout')
    except ModelError as exc:
        if exc.code in ('timeout','budget'):
            return fallback(exc.code)
        if exc.code in ('invalid_output','incomplete','bad_response','output_limit'):
            return fallback('shape')
        if re.fullmatch(r'http_[1-5][0-9]{2}',exc.code):
            return fallback('error:'+exc.code)
        return fallback('error:ModelError')
    except Exception as exc:
        return fallback('error:'+type(exc).__name__)
    trace.append('writer · 已运行 · '+('已改写' if text != packet['text'] else '未改写'))
    return dict(packet,text=text)
