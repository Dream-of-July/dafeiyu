"""Offline local performance baseline. Run from any directory with Python 3.12.

Only synthetic stores and release trees are created. No sockets or provider calls.
CPU excludes fixture creation and profiling/tracemalloc (separate passes).
SQLite VM steps are a work proxy, not a count of rows visited by the engine.
"""
from __future__ import annotations

import argparse
import base64
import cProfile
from collections import Counter
from contextlib import contextmanager, closing, redirect_stdout
import ctypes
from email.message import Message
import hashlib
import io
import json
import os
from pathlib import Path
import random
import resource
import shutil
import signal
import socket
import sqlite3
import statistics
import struct
import subprocess
import sys
import tempfile
import threading
import time
import tracemalloc
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch
import zlib

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'tests'))

from luo import (biography, cards, devagent, directory, emoji_library, evolution, live,
                 lookback, mate, memory, phones, preview_image, private_inbox, scene, studio,
                 timeline, workshop)
from mac import manager
from platforms import native
import test_catchup
import test_mate_live
import test_mate_private
import test_moving_pictures

NOW = 1780290000
BOT = '999'
ROOMS = ('10', '20', '30')
USERS = tuple(str(100 + i) for i in range(200))
REPEATS = 5
ACTIVE = None
CONNECT = sqlite3.connect


def no_network(*args, **kwargs):
    raise AssertionError('benchmark must not use network sockets')


class Cursor(sqlite3.Cursor):
    def __next__(self):
        row = super().__next__()
        if ACTIVE is not None:
            ACTIVE['returned_rows'] += 1
        return row

    def fetchone(self):
        row = super().fetchone()
        if ACTIVE is not None and row is not None:
            ACTIVE['returned_rows'] += 1
        return row

    def fetchmany(self, *args):
        rows = super().fetchmany(*args)
        if ACTIVE is not None:
            ACTIVE['returned_rows'] += len(rows)
        return rows

    def fetchall(self):
        rows = super().fetchall()
        if ACTIVE is not None:
            ACTIVE['returned_rows'] += len(rows)
        return rows


class Connection(sqlite3.Connection):
    def cursor(self, factory=Cursor):
        return super().cursor(factory)

    def execute(self, sql, parameters=()):
        return self.cursor().execute(sql, parameters)

    def executemany(self, sql, parameters):
        return self.cursor().executemany(sql, parameters)

    def set_progress_handler(self, callback, n):
        # Some application routines install their own cancellation callback.
        if callback and n:
            def progress():
                if ACTIVE is not None:
                    ACTIVE['vm_steps_sampled'] += n
                return callback()
            return super().set_progress_handler(progress, n)
        return super().set_progress_handler(callback, n)


def counted_connect(*args, **kwargs):
    db = CONNECT(*args, **dict(kwargs, factory=Connection))
    def trace(statement):
        if ACTIVE is not None:
            ACTIVE['sql_statements'] += 1
    def progress():
        if ACTIVE is not None:
            ACTIVE['vm_steps_sampled'] += 100
        return 0
    db.set_trace_callback(trace)
    # Install directly to avoid wrapping our own progress counter twice.
    sqlite3.Connection.set_progress_handler(db, progress, 100)
    return db


def usage():
    own = resource.getrusage(resource.RUSAGE_SELF)
    child = resource.getrusage(resource.RUSAGE_CHILDREN)
    out = dict(child_cpu_s=child.ru_utime + child.ru_stime,
               voluntary_context_switches=own.ru_nvcsw,
               involuntary_context_switches=own.ru_nivcsw,
               input_blocks=own.ru_inblock, output_blocks=own.ru_oublock)
    if sys.platform == 'darwin':
        # Darwin proc_pid_rusage RUSAGE_INFO_V2. Includes physical disk I/O
        # and package/interrupt wakeups, which need not equal timer firings.
        data = (ctypes.c_uint64 * 32)()
        call = ctypes.CDLL(None).proc_pid_rusage
        if call(os.getpid(), 2, ctypes.byref(data)) == 0:
            out.update(disk_read_bytes=data[18], disk_written_bytes=data[19],
                       package_idle_wakeups=data[4], interrupt_wakeups=data[5])
    return out


def encoded(value):
    if isinstance(value, bytes):
        return value
    return json.dumps(value, ensure_ascii=False, sort_keys=True,
                      default=str).encode()


def measure(operation, *, profile=False, allocate=False):
    global ACTIVE
    ACTIVE = Counter(sql_statements=0, returned_rows=0, vm_steps_sampled=0)
    # Python 3.12's profiler can observe multiple threads. A process-wide
    # monotonic CPU clock avoids subtracting unrelated thread CPU clocks.
    profiler = cProfile.Profile(timer=time.process_time) if profile else None
    before = usage()
    start = time.process_time()
    thread = time.thread_time()
    wall = time.perf_counter()
    if allocate:
        tracemalloc.start()
    if profiler:
        profiler.enable()
    try:
        value = operation()
    finally:
        if profiler:
            profiler.disable()
        peak = tracemalloc.get_traced_memory()[1] if allocate else None
        if allocate:
            tracemalloc.stop()
        elapsed = time.process_time() - start
        thread_elapsed = time.thread_time() - thread
        wall_elapsed = time.perf_counter() - wall
        counters, ACTIVE = dict(ACTIVE), None
    after = usage()
    result = dict(cpu_s=elapsed, main_thread_cpu_s=thread_elapsed,
                  wall_s=wall_elapsed, **counters,
                  **{k: after[k] - before[k] for k in before})
    if allocate:
        result['python_allocation_peak_bytes'] = peak
    if profiler:
        result['profile_top10'] = [
            dict(function=(f'{Path(s.code.co_filename).name}:{s.code.co_firstlineno}:{s.code.co_name}'
                           if hasattr(s.code, 'co_name') else str(s.code)), calls=s.callcount,
                 cumulative_s=s.totaltime, self_s=s.inlinetime)
            for s in sorted(profiler.getstats(), key=lambda s: s.totaltime,
                            reverse=True)[:10]]
    if isinstance(value, dict) and {'bytes', 'equal'} <= value.keys():
        result['poll_replies'] = value
        value = {k: value[k] for k in ('bytes', 'equal')}
    payload = encoded(value)
    result.update(result_bytes=len(payload), result_sha256=hashlib.sha256(payload).hexdigest())
    if isinstance(value, dict) and 'images' in value:
        result['attached_images'] = value['images']
    return result


def deadline(seconds):
    def expired(*args):
        raise TimeoutError('benchmark exceeded 60 seconds')
    signal.signal(signal.SIGALRM, expired)
    signal.setitimer(signal.ITIMER_REAL, seconds)


def benchmark(name, fixture, *, seconds=60, repeats=REPEATS):
    samples, peaks = [], []
    result = dict(case=name, status='ok', samples=[])
    try:
        def sample(run):
            deadline(seconds)
            try:
                samples.append(measure(run, allocate=name == 'idle', profile=name == 'idle'))
            finally:
                signal.setitimer(signal.ITIMER_REAL, 0)
        if name == 'idle':
            # One uninterrupted worker lifetime includes its minute timer.
            with fixture() as run:
                for _ in range(repeats):
                    sample(run)
        else:
            for _ in range(repeats):
                with fixture() as run:
                    sample(run)
        # Python allocation instrumentation affects CPU substantially. Separate
        # it from the timing samples, and profile a single independent replay.
        for i in range(0 if name == 'idle' else repeats):
            with fixture() as run:
                deadline(seconds)
                try:
                    peaks.append(measure(run, allocate=True))
                finally:
                    signal.setitimer(signal.ITIMER_REAL, 0)
        if name == 'idle':
            peaks, profile = samples, samples[0]
        else:
            with fixture() as run:
                deadline(seconds)
                try:
                    profile = measure(run, profile=True)
                finally:
                    signal.setitimer(signal.ITIMER_REAL, 0)
        numeric = {k: statistics.median(s[k] for s in samples)
                   for k in samples[0] if isinstance(samples[0][k], (int, float))}
        numeric['python_allocation_peak_bytes'] = statistics.median(
            p['python_allocation_peak_bytes'] for p in peaks)
        result.update(median=numeric, profile_top10=profile['profile_top10'],
                      allocation_samples=[p['python_allocation_peak_bytes'] for p in peaks],
                      stable_result=len({s['result_sha256'] for s in samples}) == 1)
        if name == 'idle':
            result['minute_totals'] = {k: sum(s[k] for s in samples) for k in (
                'cpu_s', 'wall_s', 'sql_statements', 'returned_rows', 'vm_steps_sampled',
                'voluntary_context_switches', 'involuntary_context_switches',
                *[key for key in ('disk_read_bytes', 'disk_written_bytes', 'package_idle_wakeups',
                                   'interrupt_wakeups') if key in samples[0]])}
    except Exception as exc:
        result.update(status='error', error=f'{type(exc).__name__}: {exc}')
    result['samples'] = samples
    print(json.dumps(result, ensure_ascii=False), flush=True)
    return result


def png(width, height, n=0):
    def chunk(kind, data):
        return (struct.pack('!I', len(data)) + kind + data
                + struct.pack('!I', zlib.crc32(kind + data)))
    rng = random.Random(n)
    if width <= 32:
        rows = b''.join(b'\0' + rng.randbytes(width * 3) for _ in range(height))
    else:
        row = bytes(range(256)) * (width * 3 // 256 + 1)
        rows = (b'\0' + row[:width * 3]) * height
    return (b'\x89PNG\r\n\x1a\n'
            + chunk(b'IHDR', struct.pack('!2I5B', width, height, 8, 2, 0, 0, 0))
            + chunk(b'IDAT', zlib.compress(rows)) + chunk(b'IEND', b''))


def copy_seed(src, dest):
    if sys.platform == 'darwin':
        clone = ctypes.CDLL(None).clonefile
        if clone(os.fsencode(src), os.fsencode(dest), 0) == 0:
            return
    shutil.copyfile(src, dest)


def seed(path):
    with closing(CONNECT(path)) as db, db:
        live._init(db, BOT)
        directory.init(db)
        biography.init(db)
        evolution.init(db)
        for room in ROOMS:
            handles = [memory.handle(db, room, uid) for uid in USERS]
            for i, uid in enumerate(USERS):
                db.execute('INSERT OR REPLACE INTO display_names VALUES(?,?,?)',
                           (room, uid, f'虚构成员{i}'))
                cards.seed(db, room, uid, dict(into=['摄影', '设计'], note='喜欢讨论合成照片'))
            for day in range(20):
                cards.seed_day(db, room, f'2026-05-{day+1:02}', ['虚构日记：散步和摄影'])
            size = 33334 if room == '10' else 33333
            recent = {'10': 6273, '20': 4102, '30': 1600}[room]
            def rows():
                for i in range(size):
                    fresh = i >= size - recent
                    if fresh:
                        stamp = NOW - 259200 + (i - size + recent) * 259199 // recent
                        body = f'虚构消息{i}，今天聊摄影和合成图片。'
                    else:
                        stamp = NOW - 29*86400 + i * 26*86400 // (size-recent)
                        body = f'虚构消息{i}，早期摄影资料。' + '历史资料'*125
                    who = 'self' if i % 50 == 0 else handles[i % 200]
                    yield (room, f'{room}-{i}', who, body, stamp,
                           f'topic{i%30}', 'self' if who == 'self' else 'human', 'listen')
            db.executemany('INSERT INTO lines VALUES(NULL,?,?,?,?,?,?,?,?)', rows())
            db.executemany('INSERT INTO notes VALUES(NULL,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                           [(room, f'topic{i%30}', handles[i % 200], NOW-i*60, f'{room}-{size-i-1}',
                             f'{room}-{size-i-2}', '摄影和设计', '合成印象', '喜欢', '', '', '', '')
                            for i in range(900)])
        db.execute('PRAGMA user_version=1')
    os.chmod(path, 0o600)


class Base:
    def __init__(self, folder):
        self.folder = folder
        self.seed = folder / 'seed.sqlite'
        seed(self.seed)
        self.photo = png(1600, 1200)
        self.gif = test_moving_pictures.gif([(255, 0, 0), (0, 255, 0), (0, 0, 255)], size=128)
        self.album_home = folder / 'album'
        self.album_home.mkdir(mode=0o700)
        lib = emoji_library.Library(self.album_home, BOT, ROOMS)
        self.stickers = [png(17, 16, i) for i in range(300)]
        # Construct a valid on-disk catalogue directly. Signatures are synthetic
        # and distinct, so fixture creation needs no 300 native decoder launches.
        for i, data in enumerate(self.stickers):
            digest = hashlib.sha256(data).hexdigest()
            filename = digest + '.png'
            (lib.root / filename).write_bytes(data)
            (lib.root / filename).chmod(0o600)
            signature = hashlib.sha256(f'fixture{i}'.encode()).hexdigest()
            lib.doc['entries'][digest] = dict(file=filename, size=len(data), **{
                'from': ['group:' + ROOMS[i%3]], 'created': NOW-i,
                'look': '17:16:' + signature, 'mine': True, 'note': '摄影合成笑脸',
                'state': 'approved', 'intent': '会心一笑', 'reason': '虚构数据'})
        lib._reindex()
        lib._save()

    def query_plans(self):
        # Source cardinalities plus the real SQLite plan help interpret VM
        # steps; they do not claim an exact sqlite3_stmt_scanstatus count.
        statements = {
            'last_spoken': ("SELECT room,speaker,max(ts) FROM lines WHERE side='human' "
                            "AND room IN (?,?,?) GROUP BY room,speaker", ROOMS),
            'search': ("SELECT mid,speaker,ts,body FROM lines WHERE room=? AND "
                       "(?='' OR speaker=?) AND instr(lower(body),lower(?))>0 "
                       "ORDER BY ts DESC,seq DESC", ('10', '', '', '早期摄影资料')),
            'lookback': ("SELECT l.mid,CASE WHEN l.side='self' THEN ? ELSE h.user END,l.ts,l.body "
                         "FROM lines l LEFT JOIN handles h ON h.room=l.room AND l.speaker='p'||h.id "
                         "WHERE l.room=? AND l.ts>=? AND l.ts<? ORDER BY l.ts,l.seq",
                         (BOT, '10', NOW-3*86400, NOW)),
        }
        with closing(CONNECT(self.seed)) as db:
            return {name: [row[3] for row in db.execute('EXPLAIN QUERY PLAN '+sql, args)]
                    for name, (sql, args) in statements.items()}

    @contextmanager
    def db(self, mutate=False):
        with tempfile.TemporaryDirectory(dir=self.folder) as tmp:
            path = Path(tmp) / 'chat-999.sqlite'
            if mutate:
                copy_seed(self.seed, path)
            else:
                path = self.seed
            with closing(sqlite3.connect(path)) as db:
                yield db

    @contextmanager
    def worker(self, cls=test_mate_live.Worker):
        fx = cls()
        try:
            original_live = live.Live
            with patch.object(live, 'Live', side_effect=lambda app, bot, rooms, path, transport:
                              original_live(app, bot, ROOMS, path, transport)):
                fx.setUp()
            with closing(CONNECT(self.seed)) as src:
                src.backup(fx.db)
            fx.live.mate = None
            fx.index = 1000000
            fx.app.modes = dict.fromkeys(ROOMS, 'direct')
            fx.app.rooms = ROOMS
            fx.app.directory = directory.Directory(fx.path.parent, BOT, ROOMS, USERS[0])
            yield fx
        finally:
            fx.doCleanups()

    @contextmanager
    def group(self, count=1, answer=None, catch=False, cold=False, picture=False):
        with self.worker(test_catchup.Missed if catch else test_mate_live.Worker) as fx:
            if not cold and not catch:
                fx.add('虚构预热闲聊')
                fx.step()
            if catch:
                fx.known()
                rows = [fx.row(2000000+i, 3500-i*5) for i in range(500)]
                def run():
                    fx.open(rows)
                    fx.drain()
                    return fx.stored()
            elif answer is None:
                def run():
                    for i in range(count):
                        fx.now += 1
                        fx.add('虚构普通闲聊，摄影样本', uid=USERS[i%200])
                        fx.step()
                    return fx.db.execute('SELECT count(*) FROM lines').fetchone()
            else:
                fx.script.append(answer)
                def run():
                    body = '大肥鱼，请看合成照片'
                    if picture:
                        body += '[CQ:image,file=base64://'+base64.b64encode(self.photo).decode()+']'
                    fx.add(body)
                    fx.drain()
                    assert fx.calls, 'group model boundary was not reached'
                    return dict(prompt=fx.calls[0][1].text, images=len(fx.calls[0][2]), sent=fx.sent)
            yield run

    @contextmanager
    def private(self):
        fx = test_mate_private.PrivateTurns()
        try:
            fx.setUp()
            with fx.inbox.db:
                # Store ordinary historical receipts in the actual inbox schema.
                rows = []
                for i in range(1000):
                    stamp = NOW-15*86400+i*600 if i < 980 else NOW-(1000-i)*90
                    rows.append((test_mate_private.A, str(i), stamp, '虚构私聊摄影'+str(i)+'摄影资料'*15,
                                 'sent', '虚构收到', stamp, str(10000+i)))
                fx.inbox.db.executemany('INSERT INTO inbox VALUES(?,?,?,?,?,?,?,?)', rows)
            fx.script = [dict(say=['虚构收到'])]
            fx.studio.settings['privateDailyLimit'] = False
            def run():
                fx.feed(1000000, '虚构私聊摄影问题')
                assert fx.calls, 'private model boundary was not reached'
                return dict(prompt=fx.prompt(), sent=fx.out)
            yield run
        finally:
            fx.doCleanups()

    @contextmanager
    def parse_reply(self):
        with self.db() as db:
            view = scene.build(db, '10', NOW, bot=BOT)
            raw = dict(say=['虚构回复，收到摄影资料。', '下一张图也很好。'], to=1, quote=True)
            def run():
                parsed, reason = mate.parse(raw, view)
                assert parsed is not None, reason
                parsed = mate.shape(parsed, view, rng=random.Random(1))
                return [mate.spoken(mate.packet(parsed, bubble, first=i==0))
                        for i, bubble in enumerate(parsed.say)]
            yield run

    @contextmanager
    def memory_case(self, case):
        with self.db(mutate=case == 'compose') as db:
            if case == 'compose':
                # Deterministic answer with evidence from the synthetic batch.
                def answer(system, payload):
                    doc = json.loads(payload)
                    lines = [line for day in doc['lines'] for line in day['lines']]
                    human = next(line for line in lines if line['who'] in doc['people'])
                    own = next(line for line in lines if line['who'] == 'self')
                    return dict(people={human['who']: dict(into=['摄影'], ev=[human['n']])},
                                room=dict(vibe='讨论摄影', ev=[human['n']]),
                                me=dict(did=[dict(text='讨论摄影', ev=[own['n']])], ev=[own['n']]))
                def run():
                    result = cards.compose(db, '10', NOW, answer, zone='UTC')
                    assert result.get('status') == 'ok' and result.get('people'), result
                    return result
                yield run
            elif case == 'recall':
                peer = db.execute("SELECT 'p'||id FROM handles WHERE room='10' LIMIT 1").fetchone()[0]
                yield lambda: memory._recall(db, '10', peer, '摄影和设计', NOW, set())
            elif case == 'early':
                obj = directory.Directory(self.folder, BOT, ROOMS, USERS[0])
                yield lambda: obj.search(db, '10', '', '早期摄影资料', 0)
            elif case == 'archive':
                with tempfile.TemporaryDirectory(dir=self.folder) as tmp:
                    home = Path(tmp)
                    path = home/'directory'/'search.sqlite'
                    path.parent.mkdir()
                    with closing(CONNECT(path)) as archive, archive:
                        archive.execute('CREATE TABLE source(bot TEXT)')
                        archive.execute('INSERT INTO source VALUES(?)', (BOT,))
                        archive.execute('CREATE TABLE archive(room TEXT,uid TEXT,mid TEXT,ts INTEGER,body TEXT)')
                        archive.executemany('INSERT INTO archive VALUES(?,?,?,?,?)', [
                            (ROOMS[i%3], USERS[i%200], f'{ROOMS[i%3]}-{i}' if i<1000 else f'old-{i}',
                             NOW-58*86400+i*200, '虚构早期摄影资料'+str(i)+'摄影资料'*20)
                            for i in range(10000)])
                    path.chmod(0o600)
                    obj = directory.Directory(home, BOT, ROOMS, USERS[0])
                    with patch.object(directory.time, 'time', return_value=NOW):
                        def run():
                            result = obj.search(db, '10', '', '早期摄影资料', 0)
                            assert result['total'] > 30000, 'synthetic archive did not participate'
                            return result
                        yield run
            elif case == 'lookback':
                yield lambda: lookback.stored(db, None, '10', NOW-3*86400, NOW, BOT)

    @contextmanager
    def sticker(self, case):
        with tempfile.TemporaryDirectory(dir=self.folder) as tmp:
            home = Path(tmp)
            shutil.copytree(self.album_home / 'emoji-library', home / 'emoji-library')
            album = emoji_library.Library(home, BOT, ROOMS)
            with self.db() as db:
                if case == 'search':
                    yield lambda: album.search(db, 'group:10', '摄影笑脸', NOW, 'normal')
                elif case == 'duplicate':
                    yield lambda: album.keep('group:10', self.stickers[0], '摄影笑脸', NOW)
                else:
                    yield lambda: album.keep('group:10', png(17, 16, 500), '摄影笑脸', NOW)

    @contextmanager
    def image(self, moving=False):
        data = self.gif if moving else self.photo
        def run():
            result = preview_image.grid(data) if moving else preview_image.preview(data, short=640)
            if not result:
                raise RuntimeError('native decoder unavailable or returned no image')
            return result
        yield run

    @contextmanager
    def app(self):
        with tempfile.TemporaryDirectory(dir=self.folder) as tmp:
            home = Path(tmp)
            shutil.copytree(self.album_home / 'emoji-library', home / 'emoji-library')
            path = home / 'chat-999.sqlite'
            copy_seed(self.seed, path)
            path.chmod(0o600)
            app = studio.Studio(home)
            try:
                app.bot, app.rooms, app.july = BOT, list(ROOMS), USERS[0]
                app.path = path
                app.plan = dict(bot=BOT, rooms=list(ROOMS), owner=USERS[0])
                app.directory = directory.Directory(home, BOT, ROOMS, USERS[0])
                app.moderator = NS(status=lambda _: {}, revoke=lambda: None)
                app.transport = NS(connected=True, generation=1)
                app.live = live.Live(app, BOT, ROOMS, path, app.transport)
                app.album = emoji_library.Library(home, BOT, ROOMS)
                with patch.object(studio.time, 'time', return_value=NOW):
                    scope = timeline.channel('10', None)
                    doc = {timeline.key(scope, f'10-{33333-i}'):
                           dict(scope=scope, ts=NOW-i, notice=False,
                                parts=[dict(kind='text', label='虚构时间线内容'*9)])
                           for i in range(960)}
                    location = home/('timeline-'+timeline.key(BOT)[:16]+'.json')
                    location.write_bytes(encoded(doc))
                    location.chmod(0o600)
                    app.timeline = timeline.Timeline(app)
                for i in range(1000):
                    studio.record_op(app.meter, NOW-i*500, 'fake', '群聊', 'ok', 42, 12, 0)
                yield app
            finally:
                app.shutdown()

    @contextmanager
    def endpoint(self, route, mobile=False, poll=False):
        with self.app() as app, patch.object(studio.liveconfig, 'exists_unchanged', return_value=True), patch.object(studio.time, 'time', return_value=NOW):
            chat_id = 'a'*24
            if route in ('ws-state', 'ws-chat'):
                # Exercise the available workshop branch using its supported
                # no-git mode, without spawning a git process or committing.
                with patch.object(native, 'git_executable', return_value=None), \
                        patch.object(workshop, 'REAL_GIT', ()), \
                        patch.object(shutil, 'which', return_value=None):
                    app.workshop = workshop.Workshop(app.home)
                app.dev = devagent.DevAgent(app.workshop, generate=no_network,
                    ledger=devagent.DevLedger(app.home/'dev'/'ledger.json'),
                    services={}, harness_root=ROOT, clock=lambda: NOW)
                chats = app.dev.chats
                chat = chats._new(chat_id, '虚构工作台对话', None, None, NOW, 1)
                chat['activity'] = ''
                (chats.root/chat_id).mkdir(mode=0o700)
                chats.all[chat_id] = chat
                for i in range(100):
                    chats.append(chat, 'you' if i%2 == 0 else 'her', text=f'虚构工作台消息{i}'*4)
                chats.save(chat)
            payload = dict(room='10')
            if route == 'member':
                payload['speaker'] = app.live.reader.execute(
                    'SELECT \'p\'||id FROM handles WHERE room=? AND user=?', ('10', USERS[0])).fetchone()[0]
            elif route == 'ws-chat':
                payload['id'] = chat_id
            elif route in ('inbox', 'private'):
                uid = USERS[0]
                app.inbox = private_inbox.Inbox(app, {uid: {'name': '虚构联系人'}}, no_network)
                with app.inbox.db:
                    app.inbox.db.executemany('INSERT INTO inbox VALUES(?,?,?,?,?,?,?,?)', [
                        (uid, str(i), NOW-7*86400+i*500, '虚构私聊摄影'+str(i)+'摄影资料'*15,
                         'sent', '虚构收到', NOW-7*86400+i*500, str(10000+i))
                        for i in range(1000)])
                if route == 'private':
                    payload['id'] = next(iter(app.inbox.ids))
            payload.update({'usage-history': dict(days=14), 'search-history': dict(q='摄影', offset=0),
                            'person': dict(id=app.directory.person_id(USERS[0])),
                            'album': dict(state='all', offset=0)}.get(route, {}))
            encoded_payload = encoded(payload)
            server = NS(studio=app, server_port=19001, host='127.0.0.1:19001')
            host = server.host
            token = 'a'*43
            if mobile:
                manager = server.phones = phones.Phones(app.home, 19001, clock=lambda: NOW)
                manager.on, manager.listener = True, server
                device = dict(id='b'*32, name='iPhone', hash=hashlib.sha256(token.encode()).hexdigest(),
                              host=host, added=NOW, seen=NOW)
                manager.devices = [device]
                manager.written = {device['id']: NOW}
            def run():
                request = (phones.PhoneHandler if mobile else studio.Handler).__new__(
                    phones.PhoneHandler if mobile else studio.Handler)
                request.path = '/' if route == 'index' else '/health' if route == 'health' else '/api/'+route
                request.server, request.connection = server, Mock()
                request.headers = Message()
                request.headers['Host'] = host
                request.headers['Origin'] = 'http://' + host
                request.headers['X-ALuo'] = manager.csrf(device) if mobile else app.csrf
                if mobile:
                    request.headers['Cookie'] = 'aluo_phone=' + token
                request.headers['Content-Type'] = 'application/json'
                request.headers['Content-Length'] = str(len(encoded_payload))
                request.rfile, request.wfile = io.BytesIO(encoded_payload), io.BytesIO()
                request.request_version, request.command = 'HTTP/1.1', 'POST'
                request.send_response = Mock()
                request.send_header = Mock()
                request.end_headers = Mock()
                if route in ('index', 'health'):
                    request.do_GET()
                else:
                    request.do_POST()
                code = request.send_response.call_args.args[0]
                value = request.wfile.getvalue()
                if code != 200:
                    raise RuntimeError(f'{route} HTTP {code}: {value[:300]!r}')
                return value
            if poll:
                def repeat():
                    replies, timings = [], []
                    for _ in range(5):
                        started = time.process_time()
                        replies.append(run())
                        timings.append(time.process_time()-started)
                    return dict(bytes=[len(x) for x in replies],
                                equal=[x == replies[0] for x in replies], cpu_s_per_call=timings)
                yield repeat
            else:
                yield run

    @contextmanager
    def startup(self):
        with tempfile.TemporaryDirectory(dir=self.folder) as tmp:
            home = Path(tmp)
            copy_seed(self.seed, home/'chat-999.sqlite')
            apps = []
            def run():
                app = studio.Studio(home)
                apps.append(app)
                app.live = live.Live(app, BOT, ROOMS, home/'chat-999.sqlite')
                return app.health()
            try:
                yield run
            finally:
                for app in apps:
                    app.shutdown()

    @contextmanager
    def idle(self):
        with self.app() as app:
            # Wait for the real group worker's initial database scan to finish
            # before observing five idle windows with disconnected QQ.
            app.transport.connected = False
            ready = threading.Event()
            original_wait = app.live._cv.wait
            def wait(timeout=None):
                ready.set()
                return original_wait(timeout)
            app.live._cv.wait = wait
            app.live.start()
            try:
                if not ready.wait(20) or app.live._phase == 'error':
                    raise RuntimeError('offline worker did not enter idle state')
                yield lambda: (time.sleep(12), app.live.busy())[1]
            finally:
                app.live.stop()

    @contextmanager
    def install(self, case):
        with tempfile.TemporaryDirectory(dir=self.folder) as tmp:
            root = Path(tmp)
            source = root / 'source'
            for group in ('luo', 'web', 'mac', 'platforms', 'tests'):
                folder = source/group
                folder.mkdir(parents=True)
                suffix = '.py' if group != 'web' else '.js'
                for i in range(60):
                    (folder/f'file{i}{suffix}').write_bytes(b'# synthetic release\n' * 1000)
            for name in ('luo/__init__.py', 'luo/studio.py', 'luo/live.py', 'luo/liveconfig.py',
                         'luo/onebot.py', 'mac/manager.py', 'mac/run.sh', 'web/index.html',
                         'web/app.js', 'web/style.css', 'web/sea.svg', *manager.COMMANDS):
                (source/name).write_text('# synthetic release\n')
            manager.set_root(root/'install')
            manager.RELEASES.mkdir(parents=True)
            release = manager.fingerprint(source)
            if case == 'verify':
                manager.stage(release, source)
                yield lambda: str(manager.release(release).name)
            elif case == 'copy':
                yield lambda: str(manager.stage(release, source).name)
            else:
                names = ['1.0-'+f'{i:020x}' for i in range(300)]
                for name in names:
                    dest = manager.RELEASES/name
                    dest.mkdir()
                    for i in range(12):
                        (dest/f'file{i}').write_bytes(b'x'*1024)
                manager.STATE.write_text(json.dumps(names[:5]))
                def run():
                    manager.prune()
                    return len(list(manager.RELEASES.iterdir()))
                yield run


class TimedResult(unittest.TextTestResult):
    def startTest(self, test):
        self.started = time.perf_counter(), time.process_time(), usage()['child_cpu_s']
        super().startTest(test)

    def stopTest(self, test):
        wall, cpu, child = self.started
        self.timings.append(dict(test=test.id(), wall_s=time.perf_counter()-wall,
                                 cpu_s=time.process_time()-cpu,
                                 child_cpu_s=usage()['child_cpu_s']-child))
        super().stopTest(test)


def timing_tests():
    # Narrow offline modules. The installation/fence/network suites require
    # separate process or port access and are intentionally outside this run.
    modules = ['test_mate_live', 'test_mate_private', 'test_catchup', 'test_scene_cache',
               'test_emoji_library', 'test_moving_pictures', 'test_private_inbox',
               'test_mate_thread', 'test_room_context', 'test_group_memory',
               'test_mate', 'test_scene', 'test_member_details', 'test_topic_trace',
               'test_biography', 'test_recall', 'test_card_page', 'test_card_worker',
               'test_carry_closeness', 'test_chat_path',
               # chat_retries creates a git repository; flow_program spawns
               # a worker with cwd outside the fixture. Keep both outside
               # this restricted benchmark rather than modifying their tests.
               'test_conversation_flow', 'test_name_fix',
               'test_review_memory', 'test_review_scope', 'test_voice_text',
               'test_cache_sim', 'test_pacing', 'test_threads']
    suite = unittest.defaultTestLoader.loadTestsFromNames(modules)
    original_popen = subprocess.Popen
    def guarded_popen(command, *args, **kwargs):
        if not isinstance(command, (list, tuple)) or str(command[0]) not in (
                '/usr/bin/sips', '/usr/bin/osascript'):
            raise AssertionError('test timing forbids non-image subprocesses')
        return original_popen(command, *args, **kwargs)
    TimedResult.timings = []
    with patch.object(subprocess, 'Popen', guarded_popen), redirect_stdout(sys.stderr):
        result = unittest.TextTestRunner(stream=sys.stderr, resultclass=TimedResult).run(suite)
    print(json.dumps(dict(type='test_timings', modules=modules, tests=result.testsRun,
                          failures=len(result.failures), errors=len(result.errors),
                          skipped=len(result.skipped), top20=sorted(result.timings,
                              key=lambda item: item['wall_s'], reverse=True)[:20]), ensure_ascii=False))
    return int(not result.wasSuccessful())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--case', action='append', help='run named case(s) only')
    parser.add_argument('--tests', action='store_true', help='time the offline test subset')
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix='dfy-speed-') as tmp, \
            patch.object(socket.socket, 'connect', no_network), \
            patch.object(socket.socket, 'connect_ex', no_network), \
            patch.object(socket.socket, 'bind', no_network), \
            patch.object(socket, 'getaddrinfo', no_network), \
            patch.object(sqlite3, 'connect', counted_connect):
        if args.tests:
            with patch.dict(os.environ, {'HOME': tmp, 'TMPDIR': tmp}), patch.object(sqlite3, 'connect', CONNECT):
                return timing_tests()
        base = Base(Path(tmp))
        with closing(CONNECT(':memory:')) as db:
            scanstatus = db.execute("SELECT sqlite_compileoption_used('ENABLE_STMT_SCANSTATUS')").fetchone()[0]
        print(json.dumps(dict(type='fixture', chat_rows=100000, groups=3, people=200,
                              stickers=300, chat_bytes=base.seed.stat().st_size,
                              repeats=REPEATS, sqlite=sqlite3.sqlite_version,
                              python=sys.version, timing='process_time; children separate',
                              scans='returned rows and sampled VM steps; exact visited rows unavailable',
                              scanstatus_compile_option=scanstatus,
                              idle='5 x 12 seconds; process CPU includes workers'),
                         ensure_ascii=False), flush=True)
        print(json.dumps(dict(type='query_plans', plans=base.query_plans())), flush=True)
        cases = {
            'group_cold_sweep': lambda: base.group(cold=True),
            'group_one': lambda: base.group(), 'group_500': lambda: base.group(500),
            'catchup': lambda: base.group(catch=True),
            'group_prepare': lambda: base.group(answer=dict(say=[])),
            'group_prepare_image': lambda: base.group(answer=dict(say=[]), picture=True),
            'group_reply': lambda: base.group(answer=dict(say=['虚构回答'])),
            'private_turn': base.private, 'parse_packet': base.parse_reply,
            **{f'memory_{name}': lambda n=name: base.memory_case(n)
               for name in ('compose','recall','early','archive','lookback')},
            **{f'sticker_{name}': lambda n=name: base.sticker(n) for name in ('search','duplicate','new')},
            'image': base.image, 'animation': lambda: base.image(True),
            'startup': base.startup, 'idle': base.idle,
            **{f'install_{name}': lambda n=name: base.install(n) for name in ('verify','copy','prune')},
        }
        for route in ('health', 'index', 'state', 'home-peek', 'inbox', 'private', 'persons', 'person', 'member',
                      'people', 'search-history', 'usage-history', 'album', 'ws-state', 'ws-chat', 'forge-qq'):
            cases['desktop_' + route] = lambda r=route: base.endpoint(r)
            if route != 'health':
                cases['phone_' + route] = lambda r=route: base.endpoint(r, True)
        cases['poll_state_desktop'] = lambda: base.endpoint('state', poll=True)
        cases['poll_state_phone'] = lambda: base.endpoint('state', True, poll=True)
        for route in ('persons', 'ws-state', 'ws-chat', 'forge-qq'):
            cases['poll_' + route] = lambda r=route: base.endpoint(r, poll=True)
        bad = set(args.case or ()) - set(cases)
        if bad:
            parser.error(f'unknown cases {sorted(bad)}')
        results = [benchmark(name, fixture) for name, fixture in cases.items()
                   if not args.case or name in args.case]
        print(json.dumps(dict(type='summary', cases=len(results),
                              errors=[r['case'] for r in results if r['status'] != 'ok'])), flush=True)
        return int(any(r['status'] != 'ok' for r in results))


if __name__ == '__main__':
    raise SystemExit(main())
