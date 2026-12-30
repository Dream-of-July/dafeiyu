"""Offline replay. Run with PYTHONPATH=tests:. python3 tests/test_cache_hits.py."""
import base64
from collections import Counter
from contextlib import closing
import json
from pathlib import Path
import random
import sqlite3
import subprocess
from types import SimpleNamespace as NS
import unittest
from unittest.mock import patch

import cache_sim
from luo import (anthropic, api_profiles, attention, cards, mate_live, mate_thread,
                 memory, model, model_facts, preview_image)

GPT = 'gpt-6.1-terra'
SONNET = 'claude-sonnet-5-5'
FLASH = 'deepseek-v4-flash-vision-exp'
ROOT = Path(__file__).resolve().parents[1]


def photo(i, moving=False):
    # Local JPEG sheet marker, just as handed to the model after grid conversion.
    note = b'\xfe\x00\x10' + preview_image._MARK + b'4\xff' if moving else b''
    data = b'\xff\xd8\xff' + note + i.to_bytes(4, 'big') + b'\xff\xd9'
    return 'data:image/jpeg;base64,' + base64.b64encode(data).decode()


def schedule():
    rng = random.Random(27)
    events = []
    for room, turns, median, p90 in [('10', 144, 7, 53), ('20', 94, 6, 59), ('30', 52, 8, 62)]:
        at = 1798588800
        for i in range(turns):
            if i in (24, 47):
                at += 1800 if i == 24 else 7200
            batch = []
            count = rng.randint(7, 25)
            for j in range(count):
                p = rng.random()
                at += (rng.randint(1, median) if p < .5 else rng.randint(median+1, p90) if p < .9
                       else rng.randint(p90+1, 270) if p < .99 else rng.randint(601, 1200))
                size = rng.choice([2, 3, 4, 5, 7, 8, 10, 12, 18, 24])
                uid = 'self' if j < count-1 and rng.random() < .185 else str(rng.randint(102, 108))
                text = rng.choice(['去码头吹风吗今天应该不会下雨', '看见了那只叼树枝的小鸟', '晚饭想吃点什么要不要去看海'])*3
                batch.append((at, uid, text[:size]))
            events.append((at, room, i, batch))
    return sorted(events)


def picture_schedule():
    """Three overlapping walks. Several photos, stickers and old quotes per minute."""
    for i in range(48):
        for offset, room in enumerate(('10', '20', '30')):
            at = 1798588800 + 15*i + 4*offset
            batch = [(at-j, str(102+(i+j)%7), f'第{i+1}站，看看这边的海鸟。')
                     for j in range(4, -1, -1)]
            yield at, room, i, batch


def group_calls(name=SONNET, *, pictures=False):
    from test_mate_live import Worker
    w = Worker()
    w.setUp()
    try:
        w.model.model = name
        w.app.controls['route'] = 'auto'
        db = w.db
        # Initialize the real group tables and skip only scheduling and outbound QQ.
        w.add(room='10')
        w.step()
        worker = w.live.mate
        worker.attention = attention.Attention(("10","20","30"), rng=random.Random(27))
        engines = {room: w.engine(room, db) for room in ('10', '20', '30')}
        for room in engines:
            db.execute('INSERT INTO room_cards(room,vibe) VALUES(?,?)', (room, '周末约好去海边看船，喜欢拍照和钓鱼。'*7))
            db.execute('INSERT INTO self_diary(room,day,mood) VALUES(?,?,?)',
                       (room, '2026-12-29', '上次去海边很开心，想再去。'*5))
            for n in range(102, 109):
                uid = str(n)
                memory.handle(db, room, uid)
                db.execute('INSERT OR REPLACE INTO display_names VALUES(?,?,?)', (room, uid, '小船'+uid))
                cards.edit(db, room, uid, dict(into=['周末喜欢去码头画画，也喜欢在公园看鸟。'+str(n), '常坐渡轮，养了一只喜欢趴在窗边的猫。'], jokes=['看见船就想到出去旅行，想去江边钓鱼。']))
        worker._guard = lambda turn: not turn.cancel
        worker._finish = lambda *args, **kwargs: None
        # Use the measured system size for both runs, independent of local configuration.
        rules = '这群人常约着去海边画画，先看清是谁在约时间。'*120
        calls = []
        original = mate_thread.Thread.prepare

        def prepare(base, db, view, system, now, **kw):
            candidate = original(base, db, view, system, now, **kw)
            nonlocal reason, requested
            requested = tuple(kw.get('images', ()))
            reason = getattr(candidate, 'reason', '')
            if not reason and len(candidate.parts) == 1:
                if not base.parts:
                    reason = 'cold'
                elif now-base.used > 3300:
                    reason = 'idle'
                elif len(base.parts) >= 30:
                    reason = 'parts'
                elif base.start != kw['start']:
                    reason = 'window'
                elif any(s.line.name != x.name for x in view.lines if (s := base.stamps.get(x.mid))):
                    reason = 'rename'
                else:
                    reason = 'other'
            return candidate

        def generate(system, payload, images, now):
            nonlocal fault
            if any(uri not in images for uri in requested):
                raise AssertionError('missing or changed model-ready picture on this turn')
            action, fault = fault, ''
            calls.append((system, payload, images, now, getattr(payload, 'restart', reason), action))
            if action == 'cancel':
                turn.cancel = 'newer'
            if action in ('timeout', 'bad_response', 'http_500'):
                raise model.ModelError(action)
            return {'say': 42} if action == 'retry' else {'say': []}

        w.model.generate = generate
        reason, requested = '', ()
        with patch.object(mate_thread.Thread, 'prepare', prepare):
            events = picture_schedule() if pictures else schedule()
            for k, (at, room, i, batch) in enumerate(events):
                w.now = at
                for j, (ts, uid, text) in enumerate(batch):
                    mid = f'{room}-{i}-{j}'
                    peer = 'self' if uid == 'self' else memory.handle(db, room, uid)
                    if j == len(batch)-1:
                        if pictures:
                            if i % 4 in (1, 2):
                                text += '[原图1]'
                                photos = [photo(k*3)]
                                if i % 4 == 2:
                                    text += '[原图2 · 商城表情 海风]（表情包）'
                                    # Different people resend the same sticker between photos.
                                    photos.append(photo(9000+int(room), True))
                                worker.pictures[room,mid] = at, tuple(photos)
                            if i % 4 == 3:
                                old = f'{room}-{max(1, i-6)}-{j}'
                                db.execute('INSERT INTO line_links VALUES(?,?,?,?)', (room, mid, old, '[]'))
                        elif i % 3 == 1:
                            text += '[原图1][原图2 · 商城表情 海风][原图3]'
                            worker.pictures[room,mid] = at, tuple(photo(k*3+n, n == 2) for n in range(3))
                        if i % 23 == 6:
                            text += '[合并转发]'+'小船说周末要去码头，带好画笔。'*40
                    db.execute('INSERT INTO lines VALUES(NULL,?,?,?,?,?,?,?,?)',
                               (room, mid, peer, text, ts, 'sample', 'self' if peer == 'self' else 'human', 'listen'))
                if i % 41 == 12:
                    memory.withdraw(db, room, f'{room}-{i-1}-0', at)
                if i == 39:
                    db.execute("UPDATE display_names SET name='帆船' WHERE uid='102' AND room=?", (room,))
                db.commit()
                look = attention.Look(room, 'addressed', mid, (peer,), at, False, at)
                turn = mate_live._Turn(mate_live._Batch(look, 1), peer, mid, speaker=peer, target=mid,
                                       rules=rules, cfg=engines[room].cfg, trigger_text=text)
                if i % 23 == 6:
                    turn.opened.add(mid)
                fault = {4:'cancel', 9:'retry', 14:'timeout', 19:'bad_response', 26:'http_500'}.get(i % 31, '')
                try:
                    worker._look(turn, engines[room])
                    if i % 8 == 3:
                        turn.found = NS(text='虚构的潮汐表显示周六上午有两班船，傍晚停航。'*78, session=None, urls=())
                        worker._look(turn, engines[room])
                except model.ModelError as exc:
                    if exc.code not in ('timeout', 'http_500'):
                        raise
        return calls
    finally:
        w.doCleanups()


def quoted_calls(provider):
    """A series of questions about the same three sheets, fifteen seconds apart."""
    from test_mate_thread import ThreadTests
    fx = ThreadTests()
    fx.setUp()
    try:
        calls = []
        first = fx.add('看看海里的三艘船[原图1][原图2 · 商城表情 海风][原图3]')
        a = None
        for i in range(12):
            mid = fx.add('第%d次看看船帆。'%i)
            fx.db.execute("INSERT INTO line_links VALUES('10',?,?,'[]')", (mid, first))
            fx.now += 15
            a = fx.send(a, system='港口的画家。'*280, trigger=mid, provider=provider, card='看海。'*100,
                pictures=[first], images=[photo(n, n == 1) for n in range(3)], extra=('第%d次。'%i)+'水面闪着阳光。'*42)
            calls.append((a.system, a.payload, a.images, fx.now, a.reason, ''))
        return calls
    finally:
        fx.doCleanups()


def private_calls():
    calls = []
    original = anthropic.ClaudeModel._request

    def capture(client, system, payload, images):
        calls.append((system, payload, images))
        return original(client, system, payload, images)

    with patch.object(anthropic.ClaudeModel, '_request', capture):
        replay = list(cache_sim._private_calls([40]*120))
    return [(*call, at, 'cold' if len(call[1].parts) == 1 else '', '')
            for call, (_, at) in zip(calls, replay, strict=True)]


# Exercise the gateway's actual converter and WebSocket serialization without starting a server.
_SOCKET = """
import fs from 'node:fs';
import {sockets} from './web/plan_socket.mjs';
const src=fs.readFileSync('web/plan.mjs','utf8');
const fn=name=>src.match(new RegExp('function '+name+'\\\\([\\\\s\\\\S]*?\\\\n}'))[0];
const model='gpt-6.1-terra',chatOutput=1536,devOutput=8000;
function requireOK(ok){if(!ok)throw Error('invalid request')}
const build=eval(fn('convert')+'\\n'+fn('leading')+'\\nbody=>leading(convert(body))');
class Socket{
  constructor(){this.readyState=1;queueMicrotask(()=>this.onopen())}
  send(text){console.log(text);queueMicrotask(()=>this.onmessage({data:'{"type":"response.completed"}'}))}
  close(){}
}
const pool=sockets('wss://invalid',{WebSocket:Socket});
for(const body of JSON.parse(fs.readFileSync(0,'utf8')))await pool.send('fake',build(body));
pool.close();
"""


def wires(calls, routes=None):
    with closing(sqlite3.connect(':memory:')) as db:
        env = dict(LUO_ALLOW_REMOTE='1', LUO_MODEL=GPT, LUO_MAX_OUTPUT='1536',
                   LUO_BASE_URL='http://127.0.0.1:18766/v1', LUO_INLINE_IMAGES='1',
                   ANTHROPIC_API_KEY='synthetic', LUO_CLAUDE_MODEL=SONNET)
        claude = anthropic.ClaudeModel(db, env=env)
        local = model.Model(db, env=env)
        deep = dict(style='chat', id='synthetic', model=FLASH)
        paid = api_profiles.PaidModel(NS(meter=db), env, selection=(deep, 'synthetic'))
        if not routes or 'Claude' in routes:
            yield 'Claude', [json.loads(claude._request(*c[:3])[0]) for c in calls]
        if not routes or 'DeepSeek' in routes:
            yield 'DeepSeek', [api_profiles._paid_request(json.loads(paid._request(*c[:3])[1]), deep) for c in calls]
        if routes and 'WS' not in routes:
            return
        raw = [json.loads(local._request(*c[:3])[1]) for c in calls]
        yield 'OpenAI', [api_profiles._paid_request(req, dict(style='responses', model=GPT)) for req in raw]
        lines = subprocess.check_output(['node', '--input-type=module', '-e', _SOCKET], cwd=ROOT,
                                        input=json.dumps(raw).encode()).splitlines()
        yield 'WS', [json.loads(line) for line in lines]


class Prefix:
    """Automatic prefix cache. Round a shared prefix down to whole provider blocks."""
    def __init__(self, deep):
        self.unit, self.minimum, self.ttl = (64, 64, 3600) if deep else (128, 1024, 600)
        self.entries = {}

    def charge(self, body, at):
        import hashlib
        key = hashlib.sha256(body['model'].encode())
        total = read = 0
        for i, msg in enumerate(body.get('messages') or body['input']):
            content = msg['content']
            if isinstance(content, str):
                content = [dict(type='text', text=content)]
            for j, block in enumerate(content):
                key.update(cache_sim._canonical((i, msg['role'], j, block['type'])))
                if 'text' in block:
                    # Joined custom profiles have no explicit part boundaries.
                    text = block['text']
                    han = 0
                    for start in range(0, len(text), 64):
                        piece = text[start:start+64]
                        key.update(piece.encode())
                        han += len(cache_sim._CJK.findall(piece))
                        end = total + han + ((start+len(piece)-han)*10+32)//33
                        if self.entries.get(key.digest(), 0) > at:
                            read = end
                        self.entries[key.digest()] = at+self.ttl
                    total += cache_sim.tokens(dict(type='text', text=text))
                else:
                    key.update(cache_sim._canonical(block))
                    total += cache_sim.tokens(dict(type='image'))
                    if self.entries.get(key.digest(), 0) > at:
                        read = total
                    self.entries[key.digest()] = at+self.ttl
        return total, read//self.unit*self.unit if read >= self.minimum else 0, 0


def report(calls, routes=None, *, rounds=None):
    print('calls', len(calls), 'system', cache_sim.tokens(dict(type='text', text=calls[0][0])),
          'images', sum(len(c[2]) for c in calls), 'resets', dict(Counter(c[4] for c in calls if c[4])))
    for route, bodies in wires(calls, routes):
        cache = cache_sim.Cache() if route == 'Claude' else Prefix(route == 'DeepSeek')
        total = read = 0
        misses = Counter()
        usd = 0.
        for body, (_, _, _, at, reason, _) in zip(bodies, calls, strict=True):
            if route == 'Claude':
                counts = cache.charge(body, at)
                n, hit, write = sum(counts.values()), counts['read'], counts['written']
            else:
                n, hit, write = cache.charge(body, at)
            total += n
            misses[reason or 'append'] += n-hit
            read += hit
            usd += model_facts.cost(body['model'], n, hit, write, 0, start=at, ttl='1h')
        rounds = rounds or (len(schedule()) if routes else len(calls))
        print(f'{route:9} {read/total:.2%} {total/len(calls):.1f} ${usd/len(calls):.7f}/call '
              f'${usd/rounds:.7f}/round ${usd:.6f} total', dict(misses), flush=True)



class CacheHits(unittest.TestCase):
    def setUp(self):
        from test_mate_thread import ThreadTests
        self.fx = ThreadTests()
        self.fx.setUp()
        self.addCleanup(self.fx.doCleanups)
        self.send, self.add, self.db = self.fx.send, self.fx.add, self.fx.db

    def test_boundaries(self):
        from dataclasses import replace
        a = self.send()
        self.assertEqual(a.reason, 'cold')
        for reason, changes in [('room', dict(room='20')), ('zone', dict(zone='UTC')),
                                ('system', dict(system='别的')), ('idle', dict(used=a.used-3301)),
                                ('cutoff', dict(reusable=False))]:
            with self.subTest(reason=reason):
                b = self.send(replace(a, **changes))
                self.assertEqual((b.reason, b.parts), (reason, a.parts))
        self.assertFalse(self.send(replace(a, used=a.used-3300)).reason)
        for _ in range(model.MAX_TEXT_PARTS - 1):
            a = self.send(a, card='风'*900)
        self.assertEqual(len(a.parts), model.MAX_TEXT_PARTS)
        self.assertEqual(self.send(a).reason, 'parts')
        large = self.send(extra='帆'*12000)
        self.assertEqual(self.send(large, extra='风'*900).reason, 'cost')
        huge = self.send(extra='帆'*21000)
        self.assertEqual(self.send(huge, facts='海'*1000).reason, 'bytes')

    def test_changes_and_history(self):
        self.fx.now += 30
        self.add('到港')
        a = self.send()
        self.add('旧消息', -10, 'history')
        self.assertEqual(self.send(a).reason, 'history')
        self.db.execute("UPDATE lines SET body='编辑' WHERE mid='2'")
        self.assertEqual(self.send(a).reason, 'changed')
        self.db.execute("INSERT INTO line_links VALUES('10','1','2','[]')")
        b = self.send()
        self.db.execute("UPDATE line_links SET at='[\"999\"]'")
        self.assertEqual(self.send(b).reason, 'changed')
        self.db.execute("UPDATE line_links SET at='[]', reply_to=''")
        self.assertEqual(self.send(b).reason, 'changed')

    def test_slid_then_withdrawn_and_cleared(self):
        a = self.send(extra='旧昵称')
        self.fx.code = memory.handle(self.db, '10', '124')
        for _ in range(92):
            self.add('小船')
        b = self.send(a)
        self.assertNotEqual(a.start, b.start)
        self.assertEqual(b.parts[:-1], a.parts)
        self.assertNotIn('起航', b.parts[-1])
        self.assertIn('1', b.stamps)
        memory.withdraw(self.db, '10', '1', self.fx.now)
        c = self.send(b)
        self.assertIn('#1 撤回了', c.parts[-1])
        self.assertNotIn('起航', c.parts[-1])
        self.db.execute('INSERT INTO person_cutoff VALUES(?,?)', ('123', self.fx.now))
        d = self.send(c)
        self.assertEqual(d.reason, 'cleared')
        self.assertNotIn('旧昵称', d.payload.text)
        self.assertNotIn('起航', d.payload.text)

    def test_slid_identity_and_number(self):
        from luo import directory
        directory.init(self.db)
        self.db.execute("INSERT INTO display_names VALUES('10','123','青芽')")
        a = self.send(people={self.fx.code:'喜欢折纸'})
        self.fx.code = memory.handle(self.db, '10', '124')
        for _ in range(91):
            self.add('船')
        b = self.send(a)
        self.assertEqual(b.parts[:-1], a.parts)
        cards.hide(self.db, '20', '123')
        c = self.send(b)
        self.assertEqual(c.reason, 'identity')
        self.assertNotIn('喜欢折纸', c.payload.text)
        cards.hide(self.db, '20', '123', False)
        self.db.execute("UPDATE display_names SET name='白帆' WHERE uid='123'")
        d = self.send(b)
        self.assertEqual(d.reason, 'identity')
        self.assertNotIn('青芽', d.payload.text)
        self.db.execute("UPDATE display_names SET name='青芽' WHERE uid='123'")
        self.add('新号码', seq=1001)
        self.assertEqual(self.send(b).reason, 'number')

    def test_media_and_query_stay_in_their_part(self):
        mid = self.add('风车[原图1]')
        args = dict(trigger=mid, pictures=[mid], images=[photo(7, True)], facts='风车资料')
        a = self.send(**args)
        b = self.send(a, **args)
        self.assertEqual(b.images, args['images'])
        self.assertEqual(b.payload.image_counts, (1, 0))
        self.assertIn('（图A见上面 #2 的图A）', b.parts[-1])
        self.assertNotIn('风车', b.parts[-1])
        self.assertEqual(b.payload.text.count('风车资料'), 1)
        c = self.send(b, **dict(args, images=[photo(8)]))
        self.assertEqual(c.payload.image_counts, (1, 0, 1))
        self.assertEqual(c.images, [photo(7, True), photo(8)])
        self.assertEqual(c.parts[:-1], b.parts)
        self.assertIn('风车[图A]', c.parts[-1])
        self.assertEqual(self.send(b, provider=GPT).parts[:-1], b.parts)
        self.fx.now += 600
        self.assertEqual(self.send(b, provider=GPT).reason, 'expired')
        self.db.execute('INSERT INTO person_cutoff VALUES(?,?)', ('123', self.fx.now))
        self.fx.code = memory.handle(self.db, '10', '124')
        self.add('下一句')
        d = self.send(c)
        self.assertEqual(d.images, [])
        self.assertNotIn('风车', d.payload.text)

    def test_four_images_and_byte_cap(self):
        a = None
        for i in range(5):
            mid = self.add('海[原图1]')
            a = self.send(a, pictures=[mid], images=[photo(i)])
            self.assertEqual(len(a.images), i+1 if i < 4 else 1)
        self.assertEqual((a.reason, a.images), ('images', [photo(4)]))
        large = 'data:image/jpeg;base64,' + base64.b64encode(b'\xff\xd8\xff'+bytes(3*1024**2)).decode()
        b = self.send(images=[large, large])
        c = self.send(b, images=[large])
        self.assertEqual((c.reason, len(c.images)), ('images', 1))

    def test_current_media_alone_exceeds_budget(self):
        mid = self.add('三张[原图1][原图2][原图3]')
        self.send(pictures=[mid])
        large = 'data:image/jpeg;base64,' + base64.b64encode(b'\xff\xd8\xff'+bytes(3*1024**2)).decode()
        view, count = mate_thread.fit_media(self.fx.view, [large]*3, 'Asia/Shanghai')
        self.assertEqual(count, 2)
        self.assertEqual(view.images, (('A',mid,1), ('B',mid,2)))
        self.assertIn('三张[图A][图B][图]', view.text)
        self.assertNotIn('[图C]', view.recent)

    def test_relabel_and_video(self):
        old = self.add('海鸟[原图1]')
        a = self.send(pictures=[old], images=[photo(1)])
        new = self.add('海风[原图1]')
        b = self.send(a, trigger=new, pictures=[old,new], images=[photo(2),photo(1)])
        self.assertEqual(b.images, [photo(1), photo(2)])
        self.assertIn('（图B见上面 #2 的图A）', b.parts[-1])
        self.assertIn('海风[图A]', b.parts[-1])
        self.assertNotIn('海鸟', b.parts[-1])
        from luo import video
        film = self.add('小船[视频]')
        self.send(trigger=film)
        store = NS(trim=lambda: None, get=lambda scope, mid: NS(
            films=({1: [photo(3)]},), positions=()) if mid==film else None)
        view, images, _, _ = video.attach(self.fx.view, [], store, '10', film, 'Asia/Shanghai')
        def push(base):
            return base.prepare(self.db, view, '固定', self.fx.now, start=1, people={}, trigger=film,
                                images=images, clock='下午', why='问候')
        c = push(b)
        d = push(c)
        self.assertEqual(c.images, [photo(1),photo(2),photo(3)])
        self.assertEqual(d.images, c.images)
        self.assertIn('小船[视频：图A]', c.parts[-1])
        self.assertNotIn('小船', d.parts[-1])
        self.assertIn('（图A见上面 #4 的图A）', d.parts[-1])

    def test_claude_room_prefix(self):
        a = self.send(card='船坞')
        b = self.send(a, card='船坞')
        req = next(wires([('固定', b.payload, [], 0, '', '')], ('Claude',)))[1][0]
        parts = req['messages'][0]['content']
        self.assertEqual(''.join(x['text'] for x in parts), b.payload.text)
        self.assertEqual(parts[0]['text'], '【这个群】\n船坞')
        self.assertEqual(str(req).count('cache_control'), 4)

    def test_lookup_steps(self):
        """Each step of a lookup repeats the last one with one more result before the end."""
        base = dict(task='群聊', text='查一下'*60, toolbox=dict(web_search='搜索'*400))
        found = [dict(op='web_search', result=dict(text='虚构资料'*100, n=i)) for i in range(2)]
        bodies = [dict(base, tool_results=found[:i], remaining_steps=5-i) for i in range(3)]
        pictures = [photo(7)]
        for images in ([], pictures):
            calls = [('固定'*600, model.growing(body), images) for body in bodies]
            for body, (_, payload, _) in zip(bodies, calls):
                self.assertEqual(payload.text, model._encode(body).decode())
                self.assertEqual(payload, body)
            cache = cache_sim.Cache(minimum=1024)
            reqs = next(wires(calls, ('Claude',)))[1]
            sent = [cache.charge(req, 5*i) for i, req in enumerate(reqs)]
            for before, after in zip(sent, sent[1:]):
                self.assertGreaterEqual(after['read'], before['read']+before['written'])
            for req in reqs:
                marks = [b['cache_control'] for b in req['messages'][0]['content'] if 'cache_control' in b]
                self.assertEqual(marks, [dict(type='ephemeral')])
            plain = [sum(x.values()) for x in sent]
            cost = [x['read']*.1+x['written']*1.25+x['plain'] for x in sent]
            self.assertLess(sum(cost[:2]), sum(plain[:2]))
            # Everyone else gets the text whole, as before.
            for route, new in wires(calls, ('DeepSeek', 'WS')):
                texts = [b for m in new[-1].get('messages', new[-1].get('input')) if m['role'] == 'user'
                         for b in ([dict(text=m['content'])] if isinstance(m['content'], str) else m['content'])
                         if 'text' in b and b['text'].startswith('{')]
                if route != 'WS':
                    self.assertEqual(texts[0]['text'].split('\n\n')[0], calls[-1][1].text)

    def test_interleaved_wires(self):
        mid = self.add('波浪[原图1]')
        a = self.send(pictures=[mid], images=[photo(4, True)])
        self.add('看见了吗')
        b = self.send(a)
        calls = [('固定', x.payload, x.images, 0, x.reason, '') for x in (a,b)]
        for route, (old, new) in wires(calls):
            with self.subTest(route=route):
                if route == 'WS':
                    self.assertFalse({'prompt_cache_breakpoint','prompt_cache_options',
                                      'prompt_cache_retention','stream_id','stream'} & new.keys())
                if route == 'Claude':
                    self.assertEqual(old['messages'][0]['content'][-1]['cache_control']['ttl'], '1h')
                    self.assertLessEqual(str(new).count('cache_control'), 4)
                def blocks(req):
                    turns = req.get('messages', req.get('input'))
                    return [b for m in turns if m['role']=='user' for b in m['content']]
                before, after = blocks(old), blocks(new)
                self.assertEqual(after[:-1], before)
                self.assertIn('动图', before[-2]['text'])
                self.assertIn('image', before[-1]['type'])
                self.assertIn('看见了吗', after[-1]['text'])
                self.assertNotIn('动图', after[-1]['text'])

    def test_internal_reason_only(self):
        from luo import studio
        model.init_ops(self.db)
        pool = studio.Pool(NS(meter=self.db, settings=dict(daily=10, tokens=100000),
                              session=dict(lane='local',model='m',base='http://127.0.0.1:18766/v1')))
        result = dict(choices=[dict(message=dict(content='{}'))], usage=dict(prompt_tokens=200,completion_tokens=1))
        with patch.object(model, '_post', return_value=result):
            pool._invoke(pool.client, '固定', self.send().payload, [])
        self.assertEqual(self.db.execute('SELECT reason FROM ops_restart').fetchall(), [('cold',)])
        self.assertEqual(self.db.execute('SELECT task,outcome FROM ops').fetchall(), [('群聊','ok')])

    def test_privacy_rechecked_during_retry(self):
        from luo import person
        from test_mate_thread import LiveThread
        for action in ('clear', 'hide', 'rename', 'withdraw'):
            with self.subTest(action=action):
                fx = LiveThread()
                fx.setUp()
                self.addCleanup(fx.doCleanups)
                fx.ask('旧桅杆')
                def change():
                    with fx.w.db as db:
                        if action == 'clear':
                            person.forget(db,'102','999','101',int(fx.w.now))
                        elif action == 'hide':
                            cards.hide(db,'10','102')
                        elif action == 'rename':
                            db.execute("UPDATE display_names SET name='白帆' WHERE uid='102'")
                        else:
                            memory.withdraw(db,'10','1',fx.w.now)
                    return dict(say=42)
                fx.w.script.append(change)
                result = fx.ask('新船票', uid='103')
                self.assertEqual(len(fx.w.calls), 3)
                self.assertEqual(len(result.parts), 1)
                self.assertIn('新船票', result.text)
                if action != 'rename':
                    self.assertNotIn('划木船', result.text)
                if action in ('clear','withdraw'):
                    self.assertNotIn('旧桅杆', result.text)
                if action == 'rename':
                    self.assertIn('白帆', result.text)
                    self.assertNotIn('青芽', result.text)
                fx.doCleanups()

    def test_attempt_outcomes(self):
        from test_mate_live import Worker
        w = Worker()
        w.setUp()
        self.addCleanup(w.doCleanups)
        w.add(uid='102')
        w.script.append(dict(say=[]))
        w.drain()
        worker, engine = w.live.mate, w.engine('10', w.db)
        worker._finish = lambda *args, **kwargs: None
        worker._guard = lambda t: not t.cancel
        peer = memory.handle(w.db, '10', '102')
        for i, mode in enumerate(('timeout', 'http_500', 'cancel', 'invalid_output', 'unsent', 'ok'), 2):
            w.now += 1
            mid = str(i)
            w.db.execute("INSERT INTO lines VALUES(NULL,'10',?,?,?,?,'x','human','listen')",
                         (mid, peer, '测试'+mid, w.now))
            look = attention.Look('10', 'addressed', mid, (peer,), w.now, False, w.now)
            turn = mate_live._Turn(mate_live._Batch(look,1),peer,mid,speaker=peer,target=mid,cfg=engine.cfg)
            def respond():
                if mode == 'cancel':
                    turn.cancel = 'newer'
                elif mode != 'ok':
                    raise model.ModelError(mode, unsent=mode=='unsent')
                return dict(say=[])
            previous = worker.threads['10'].parts
            w.script.append(respond)
            if mode == 'invalid_output':
                w.script.append(dict(say=[]))
            if mode in ('timeout','http_500','unsent'):
                with self.assertRaises(model.ModelError):
                    worker._look(turn, engine)
            else:
                worker._look(turn, engine)
            parts = worker.threads['10'].parts
            if mode == 'unsent':
                self.assertEqual(parts, previous)
            else:
                self.assertEqual(parts[:-2 if mode == 'invalid_output' else -1], previous)
                self.assertEqual(w.calls[-1][1].parts, parts)
                if mode == 'invalid_output':
                    self.assertEqual(parts[:-1], w.calls[-2][1].parts)


if __name__ == '__main__':
    report(group_calls(), ('Claude',))
    report(group_calls(FLASH), ('DeepSeek',))
    report(group_calls(GPT), ('OpenAI', 'WS'))
    print('Picture-heavy groups')
    for name, routes in ((SONNET, ('Claude',)), (FLASH, ('DeepSeek',)), (GPT, ('OpenAI', 'WS'))):
        report(group_calls(name, pictures=True), routes, rounds=sum(1 for _ in picture_schedule()))
    print('Repeated picture quotes')
    for name, routes in ((SONNET, ('Claude',)), (FLASH, ('DeepSeek',)), (GPT, ('OpenAI', 'WS'))):
        report(quoted_calls(name), routes, rounds=12)
    report(private_calls())
