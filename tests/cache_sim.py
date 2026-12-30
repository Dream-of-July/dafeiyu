"""Offline Messages prefix-cache simulation using the specified billing rules.

Token counts are estimates, not the provider's tokenizer or measured usage.
Only system and message content blocks are counted (text and inline images).
"""

import hashlib
import json
import re
from collections import Counter


# Han (including extensions), Japanese and Korean writing, and CJK punctuation.
_CJK = re.compile(r'[\u1100-\u11ff\u3000-\u312f\u3130-\u318f\u31a0-\u31bf'
                  r'\u31f0-\u31ff\u3400-\u4dbf\u4e00-\u9fff\uac00-\ud7af'
                  r'\uf900-\ufaff\uff66-\uff9f\U00020000-\U000323af]')
_TTL = {'5m': 300, '1h': 3600}
_SECTION = re.compile(r'^【([^\n】]+)】', re.MULTILINE)


def tokens(block, image_tokens=800):
    """Estimate CJK characters at 1 token, other characters at 1/3.3.

    Round up per text block. Images have a configurable flat token count.
    """
    if block['type'] == 'image':
        return image_tokens
    if block['type'] != 'text':
        raise ValueError(f"unsupported block type: {block['type']}")
    text = block['text']
    cjk = len(_CJK.findall(text))
    return cjk + ((len(text) - cjk) * 10 + 32) // 33


def _blocks(request):
    """Normalize string shorthand and retain roles and message boundaries."""
    def parts(content):
        return [{'type': 'text', 'text': content}] if isinstance(content, str) else content

    for block in parts(request.get('system', [])):
        yield ('system',), block
    for index, message in enumerate(request['messages']):
        for block in parts(message['content']):
            yield ('message', index, message['role']), block


def _canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode()


class Cache:
    """One cache shared by all requests in a chronological replay."""

    def __init__(self, minimum=1024, image_tokens=800):
        self.minimum = minimum
        self.image_tokens = image_tokens
        self.entries = {}  # prefix digest -> (expiration time, original TTL)

    def charge(self, request, at):
        """Return read, written and plain input-token counts at time `at` (seconds)."""
        counts, _ = self._charge(list(_blocks(request)), request['model'], at)
        return counts

    def _charge(self, blocks, model, at):
        digest = hashlib.sha256(_canonical(model) + b'\n')
        keys, ends, markers = [], [], []
        total = 0
        for position, (scope, block) in enumerate(blocks):
            content = {key: value for key, value in block.items() if key != 'cache_control'}
            digest.update(_canonical((scope, content)) + b'\n')
            keys.append(digest.digest())
            total += tokens(block, self.image_tokens)
            ends.append(total)
            control = block.get('cache_control')
            if control is not None:
                ttl = control.get('ttl', '5m')
                if ttl not in _TTL:
                    raise ValueError(f'unsupported cache TTL: {ttl}')
                markers.append((position, _TTL[ttl]))

        if len(markers) > 4:
            raise ValueError('at most four cache markers')
        if any(first[1] < second[1] for first, second in zip(markers, markers[1:])):
            raise ValueError('1h cache markers must precede 5m markers')

        eligible = [(position, ttl) for position, ttl in markers if ends[position] >= self.minimum]
        hit = -1
        for position, _ in reversed(eligible):
            # The marked position itself counts toward the 20-position window.
            for candidate in range(position, max(-1, position - 20), -1):
                entry = self.entries.get(keys[candidate])
                if ends[candidate] >= self.minimum and entry and at < entry[0]:
                    hit = candidate
                    break
            if hit != -1:
                break

        read = ends[hit] if hit != -1 else 0
        if hit != -1:
            _, ttl = self.entries[keys[hit]]
            self.entries[keys[hit]] = (at + ttl, ttl)

        written_end = read
        written_1h = 0
        for position, ttl in eligible:
            if position <= hit:
                continue
            if ttl == _TTL['1h']:
                written_1h += ends[position] - written_end
            written_end = ends[position]
            self.entries[keys[position]] = (at + ttl, ttl)

        return dict(read=read, written=written_end - read, plain=total - written_end), written_1h


def _plain_parts(blocks, cached, image_tokens):
    """Attribute the billed plain suffix to actual prompt sections and images."""
    section = '其他文字'
    for scope, block in blocks:
        size = tokens(block, image_tokens)
        plain = cached == 0
        cached -= min(cached, size)
        if block['type'] == 'image':
            if plain:
                yield '图片', size
        elif scope == ('system',):
            if plain:
                yield 'system', size
        else:
            text = block['text']
            # Keep the heading across transcript blocks. Attribute rounding by
            # differences of cumulative counts within each original block.
            accounted = 0
            for heading in _SECTION.finditer(text):
                if plain:
                    end = tokens(dict(type='text', text=text[:heading.start()]))
                    yield section, end - accounted
                    accounted = end
                section = heading[1]
            if plain:
                yield section, size - accounted


def replay(calls, cache):
    """Replay (request, timestamp) pairs in time order.

    Cost is expressed in equivalent uncached input tokens. `multiplier` is
    cost / total input tokens. Image-free hit rate uses the same replay's calls.
    """
    totals = Counter(read=0, written=0, plain=0)
    without_images = Counter(read=0, written=0, plain=0)
    parts = Counter()
    written_1h = 0
    for request, at in calls:
        blocks = list(_blocks(request))
        counts, long_write = cache._charge(blocks, request['model'], at)
        totals.update(counts)
        written_1h += long_write
        if not any(block['type'] == 'image' for _, block in blocks):
            without_images.update(counts)
        for part, size in _plain_parts(blocks, counts['read'] + counts['written'], cache.image_tokens):
            parts[part] += size

    total = sum(totals.values())
    cost = (totals['read'] * .05 + (totals['written'] - written_1h) * 1.25
            + written_1h * 2 + totals['plain'])
    text_total = sum(without_images.values())
    return dict(totals, hit=totals['read'] / total if total else 0,
                cost=cost, multiplier=cost / total if total else 0,
                hit_without_images=without_images['read'] / text_total if text_total else 0,
                plain_parts={part: size for part, size in parts.items() if size})


def _synthetic_calls(gaps, *, interleaved=False, seed=15, threaded=True):
    """Construct real requests with synthetic data in an in-memory database."""
    import base64
    import random
    import sqlite3
    from contextlib import closing

    from luo import anthropic, directory, localtime, mate, mate_thread, memory, scene

    rng = random.Random(seed)
    rooms = ('synthetic-a', 'synthetic-b') if interleaved else ('synthetic-a',)
    names = ('青芽', '方舟', '石榴', '云朵', '竹叶', '松果', '小溪', '木棉')
    hobbies = ('种花', '拼图', '散步', '做饭', '读书', '画画', '骑车', '观鸟')
    sentences = ('今天在公园看到几只小鸟。', '上次说的那件事终于做完了。',
                 '我试了一个新做法，效果还不错。', '周末要不要一起去逛逛？',
                 '刚才差点把东西忘在桌上。', '我还有一个想法想试试看。')
    # Generate a distinct one-pixel GIF for each image turn, without any files.
    def photo(index):
        data = (bytes.fromhex('47494638396101000100800000')
                + (index % (1 << 24)).to_bytes(3, 'big')
                + bytes.fromhex('ffffff2c00000000010001000002024401003b'))
        return 'data:image/gif;base64,' + base64.b64encode(data).decode('ascii')
    gaps = list(gaps)
    image_turns = set(rng.sample(range(len(gaps)), len(gaps) // 10))
    now = 1780290000
    windows, seen, threads = {}, {}, {}
    turns = Counter()
    with closing(sqlite3.connect(':memory:')) as db:
        memory.init(db, 'synthetic-bot')
        directory.init(db)
        client = anthropic.ClaudeModel(db, env={'LUO_ALLOW_REMOTE': '1',
            'ANTHROPIC_API_KEY': 'synthetic', 'LUO_INLINE_IMAGES': '1'})
        system = mate.system('小鱼', '群里的虚构朋友，喜欢轻松地聊天。', [])
        people = {}
        for room in rooms:
            people[room] = {}
            for i, (name, hobby) in enumerate(zip(names, hobbies)):
                uid = f'{room}-person-{i}'
                code = memory.handle(db, room, uid)
                db.execute('INSERT INTO display_names VALUES(?,?,?)', (room, uid, name))
                people[room][code] = f'{name}：爱{hobby}。' + '最近一起讨论过这个话题。' * (i + 1)

        for index, gap in enumerate(gaps):
            now += gap
            room = rooms[index % len(rooms)]
            has_image = index in image_turns
            code = tuple(people[room])[turns[room] % len(names)]
            turns[room] += 1
            mid = f'synthetic-{index}'
            body = f'第{turns[room]}次发言。' + rng.choice(sentences) * rng.randint(1, 4)
            if has_image:
                body += '[原图1]'
            cursor = db.execute('INSERT INTO lines VALUES(NULL,?,?,?,?,?,?,?,?)',
                                (room, mid, code, body, now, 'sample', 'human', 'listen'))
            view = scene.build(db, room, now, bot='synthetic-bot', name='小鱼',
                               seen_seq=seen.get(room, 0), windows=windows, trigger=mid,
                               image_mids=[mid] if has_image else [])
            seen[room] = cursor.lastrowid
            recent = dict.fromkeys(line.who for line in reversed(view.lines[-25:]))
            present = {who: people[room][who] for who in recent}
            inputs = dict(card=f'{room}：闲聊和周末兴趣分享。', diary='最近在和朋友聊日常。',
                          clock=localtime.now_line(now), why='刚收到一条群消息。')
            images = [photo(index)] if has_image else []
            if threaded:
                pending = threads.get(room, mate_thread.Thread()).prepare(db, view, system, now,
                    start=windows[room], people=present, trigger=mid, images=images, **inputs)
                payload = pending.payload
                images = pending.images
            else:
                payload = mate.user(view, people=present.values(), as_payload=True, **inputs)
            raw, _ = client._request(system, payload, images)
            if threaded:
                threads[room] = pending
            yield json.loads(raw), now


def _private_calls(gaps, *, threaded=True):
    """Alternate two synthetic correspondents through the private window and wire encoder."""
    import sqlite3
    import threading
    from contextlib import closing
    from types import SimpleNamespace

    from luo import anthropic, localtime, mate, mate_private, model, private_inbox

    peers = {'peer-a': '青芽', 'peer-b': '木棉'}
    threads = {}
    now = 1780290000
    with closing(sqlite3.connect(':memory:')) as db:
        db.execute("""CREATE TABLE inbox(uid TEXT,mid TEXT,ts INTEGER,text TEXT,status TEXT,
                    answer TEXT DEFAULT '',sent_at INTEGER DEFAULT 0,receipt TEXT)""")
        db.execute('CREATE TABLE inbox_forgotten(uid TEXT,ts INTEGER)')
        box = private_inbox.Inbox.__new__(private_inbox.Inbox)
        box.db, box._sql, box.studio = db, threading.RLock(), SimpleNamespace()
        mate_private.init(box)
        client = anthropic.ClaudeModel(db, env={'LUO_ALLOW_REMOTE': '1', 'ANTHROPIC_API_KEY': 'synthetic'})
        system = mate.system('小鱼', '喜欢和朋友聊日常。', [], private=True)
        for index, gap in enumerate(gaps):
            now += gap
            uid = tuple(peers)[index % 2]
            name = peers[uid]
            mid = str(index+1)
            body = f'第{index//2+1}次散步，今天在公园看见了一只小鸟。'
            job = SimpleNamespace(uid=uid, mid=mid, text=body, images=[], quoted='')
            db.execute("INSERT INTO inbox(uid,mid,ts,text,status) VALUES(?,?,?,?,'thinking')",
                       (uid, mid, now, body))
            prior = threads.get(uid, mate_private._Thread())
            view, _ = mate_private._scene(box, [job], name, {}, now, start=prior.start,
                                          prior=prior if threaded else None)
            args = dict(clock=localtime.now_line(now), why='对方刚发来最后几条。', people=(name,))
            if threaded:
                threads[uid] = prior.prepare(view, system, now, zone=localtime.DEFAULT, epoch=0,
                                             contact=name, **args)
                payload = threads[uid].payload
            else:
                payload = model.TextPayload(mate.user(view, private=True, **args), task='私聊')
            raw, _ = client._request(system, payload, [])
            yield json.loads(raw), now
            db.execute("""UPDATE inbox SET status='sent',answer=?,sent_at=?,receipt=? WHERE uid=? AND mid=?""",
                       (f'第{index//2+1}次了，今天它在做什么呀？', now+2, 'reply-'+mid, uid, mid))


def _hot_gaps(rng):
    hot = [20] * 120
    hot[:40] = [rng.randint(5, 19) for _ in range(40)]
    hot[80:] = [rng.randint(21, 50) for _ in range(40)]
    rng.shuffle(hot)
    return hot


def main():
    import random
    import statistics
    import sys
    from pathlib import Path

    # Direct execution from tests/ must still import the repository's real luo.
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    rng = random.Random(15)
    hot = _hot_gaps(rng)
    intermittent = [rng.randint(120, 600) for _ in range(120)]
    interleaved = [rng.randint(10, 110) for _ in range(120)]
    print('Token 和费用均为估算（图片默认 800 token，按工单规定倍率）。')
    for label, gaps, alternating in (('热闹', hot, False), ('断断续续', intermittent, False),
                                     ('两群交错', interleaved, True)):
        for threaded in (False, True):
            mode = '连续对话' if threaded else '原排法'
            report = replay(_synthetic_calls(gaps, interleaved=alternating, threaded=threaded), Cache())
            print(f'{label} · {mode}（{len(gaps)} 次，间隔中位数 {statistics.median(gaps):g} 秒，10% 带图）'
                  f'：命中率 {report["hit"]:.2%}，无图调用命中率 {report["hit_without_images"]:.2%}，'
                  f'费用 {report["cost"]:.2f}，无缓存的 {report["multiplier"]:.3f} 倍')
            breakdown = '，'.join(f'{name} {size} ({size / report["plain"]:.1%})'
                                  for name, size in sorted(report['plain_parts'].items()))
            print(f'  plain 共 {report["plain"]} token：{breakdown or "无"}')

    gaps = [40] * 120
    for threaded in (False, True):
        mode = '连续对话' if threaded else '原排法'
        report = replay(_private_calls(gaps, threaded=threaded), Cache())
        print(f'两人私聊交错 · {mode}（各 60 次，间隔中位数 {statistics.median(gaps):g} 秒，无图）'
              f'：命中率 {report["hit_without_images"]:.2%}，费用 {report["cost"]:.2f}，'
              f'无缓存的 {report["multiplier"]:.3f} 倍')


if __name__ == '__main__':
    main()
