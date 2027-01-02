"""A model-requested read of one public Bilibili part. Audio never touches disk."""
from concurrent.futures import Future
from contextlib import closing
from http.client import HTTPException
import json
import re
import secrets
import sqlite3
import threading
import time
from urllib.parse import parse_qs, urlsplit

from platforms import native
from . import hearing, model, public_reader as reader, storage

_API = 'https://api.bilibili.com/x/player/'
_AUDIO = 24 * 1024 * 1024
_CHUNK = 1024 * 1024
_NETWORK = 120
_WINDOW = 900
_PAUSE = .5
_MISSING = '视频需要登录或已下架'
_FAILED = '没看成，视频读取中断了'
_LIMIT = '今天看得够多了，转写上限是 2 小时'
_LOCK = threading.Lock()
_ERRORS = (ValueError, TypeError, KeyError, IndexError, AttributeError, OSError, HTTPException, RecursionError)


def _target(url, p=None):
    item = reader._item(url, tracking=True)
    if not item or item['host'] != reader._BILI:
        raise ValueError()
    if p is None:
        values = parse_qs(urlsplit(url).query, keep_blank_values=True).get('p', [])
        if values:
            if len(values) != 1 or not re.fullmatch('[1-9][0-9]{0,5}', values[0]):
                raise ValueError()
            p = int(values[0])
    if p is not None and (type(p) is not int or not 1 <= p <= 999999):
        raise ValueError()
    return item['url'], p or (None if item['url'].startswith('https://b23.tv/') else 1)


def _endpoint(kind, url, offset):
    if (type(url) is not str or not re.fullmatch(r'[!-~]{1,2350}', url)
            or any(c in url for c in '\\#@') or type(offset) is not int
            or not 0 <= offset < _AUDIO or offset % _CHUNK or offset and kind != 'audio'):
        raise ValueError('invalid video request')
    p = urlsplit(url)
    host = p.hostname
    if (p.scheme != 'https' or not reader.valid_host(host) or p.netloc not in (host, host+':443')
            or not p.path.startswith('/') or p.path.startswith('//')):
        raise ValueError('invalid video host')
    bv = reader.public._BV
    player = r'\?bvid='+bv+r'&cid=[1-9][0-9]{0,18}'
    if not (kind == 'short' and re.fullmatch(r'https://b23\.tv/[A-Za-z0-9]{5,16}', url)
            or kind == 'view' and re.fullmatch(re.escape(reader.public._VIEW)+bv, url)
            or kind == 'player' and re.fullmatch(re.escape(_API+'v2')+player, url)
            or kind == 'playurl' and re.fullmatch(re.escape(_API+'playurl')+player+r'&fnval=16&qn=16', url)
            or kind == 'sub' and host.endswith('.hdslb.com')
            or kind == 'audio' and host.endswith(('.bilivideo.com', '.bilivideo.cn', '.akamaized.net'))):
        raise ValueError('unapproved video endpoint')
    return p._replace(netloc=host)


def _direct(kind, url, offset, end, guard, *, chunked=False):
    p = _endpoint(kind, url, offset)
    target = p.path + ('?'+p.query if p.query else '')
    audio = (offset, offset+_CHUNK-1 if chunked else _AUDIO-1, _AUDIO) if kind == 'audio' else None
    try:
        status, header, data = reader._send(p, target, end, guard, audio=audio, strict=True)
    except ValueError as exc:
        # Bilibili now and then refuses one request and takes the next.
        if exc.args != ('unsupported',) or time.monotonic()+1 >= end:
            raise
        time.sleep(_PAUSE)
        status, header, data = reader._send(p, target, end, guard, audio=audio, strict=True)
    if kind == 'short':
        if status not in reader._STATUS or not _target(header)[0].startswith(reader._VIDEO):
            raise ValueError('invalid short link')
    elif status != (206 if audio else 200):
        raise ValueError('unexpected status')
    return status, header, data


def broker_fetch(value, end):
    """Supervisor boundary. Never accept arbitrary headers, paths on the API or range ends."""
    if type(value) is not list or len(value) != 3:
        raise ValueError()
    return _direct(*value, end, lambda: True, chunked=True)


def _get(kind, url, end, guard):
    broker = getattr(native, 'network_broker', lambda: None)()
    data = bytearray()
    total = None
    while True:
        offset = len(data)
        _endpoint(kind, url, offset)
        left = end-time.monotonic()
        reader._check(guard, end)

        def request(deadline):
            if broker is None:
                return _direct(kind, url, offset, deadline, guard)
            return broker.fetch('bili', [kind, url, offset], min(12, reader._check(guard, deadline)))

        response = reader.public._bounded(request, None, timeout=min(left, 60 if kind == 'audio' else 12))
        reader._check(guard, end)
        if not response:
            raise ValueError('video unavailable')
        status, header, body = response
        if kind == 'short' and status in reader._STATUS:
            return header
        if kind != 'audio':
            if status != 200 or len(body) > reader._MAX:
                raise ValueError()
            doc = json.loads(body)
            if kind == 'sub':
                return doc['body']
            if type(doc['code']) is not int or doc['code'] != 0:
                raise ValueError()
            return doc['data']
        size = int(header)
        if (status != 206 or not offset < size <= _AUDIO or total not in (None, size)
                or len(body) != min(size-offset, _CHUNK if broker else _AUDIO)):
            raise ValueError('incomplete audio')
        total = size
        data.extend(body)
        if len(data) == size:
            return bytes(data)


def _view(target, get):
    url, p = target
    if url.startswith('https://b23.tv/'):
        url, p = _target(get('short', url), p)
    bv = url[len(reader._VIDEO):]
    row = get('view', reader.public._VIEW+bv)
    if row['bvid'] != bv or row.get('state', 0) != 0 or not row['title']:
        raise ValueError()
    pages = row['pages']
    page = pages[p-1]
    cid, seconds = page['cid'], page['duration']
    if (page['page'] != p or type(cid) is not int or not 0 < cid < 10**19
            or type(seconds) is not int or seconds < 0):
        raise ValueError()
    info = dict(title=row['title'], author=row.get('owner', {}).get('name', ''),
                part=page['part'], parts=len(pages), seconds=seconds)
    return (bv, str(cid)), (url, p), info


def _subtitles(query, get):
    try:
        rows = get('player', _API+'v2'+query)['subtitle']['subtitles']
        rows = sorted(rows, key=lambda x: 'zh' not in x.get('lan', '').lower())
    except _ERRORS:
        return
    for row in rows:
        try:
            url = row['subtitle_url']
            lines = get('sub', 'https:'+url if url.startswith('//') else url)
            text = '\n'.join(line['content'] for line in lines)
            if text.strip():
                return text
        except _ERRORS:
            continue


def _sound(query, get):
    rows = get('playurl', _API+'playurl'+query+'&fnval=16&qn=16')['dash']['audio']
    for row in sorted(rows, key=lambda r: r['bandwidth']):
        backups = row.get('backupUrl') or row.get('backup_url') or []
        for url in [row.get('baseUrl') or row.get('base_url'), *backups]:
            try:
                if isinstance(url, str):
                    return get('audio', 'https:'+url if url.startswith('//') else url)
            except _ERRORS:
                continue
    raise ValueError('no playable audio')


def _failure(reason):
    return dict(available=False, reason=reason)


def _segment(result, number):
    if not result.get('available'):
        return result
    text = result['text']
    parts = []
    start = 0
    while len(text)-start > 12000:
        end = start+12000
        split = max(text.rfind(mark, start, end) for mark in '。！？.!?\n')+1
        if split <= start:
            split = end
        parts.append(text[start:split])
        start = split
    parts.append(text[start:])
    if number > len(parts):
        return _failure('没有这一段')
    return dict(result, text=parts[number-1], segments=len(parts), **{'from': number},
                note='只有声音的文字，没看画面；转写可能有错字')


class _Library:
    def __init__(self, app):
        self.app = app
        self.path = app.home/'bili-text.sqlite'
        self.lock = threading.RLock()
        self.admit = threading.BoundedSemaphore(3)
        self.single = threading.Lock()
        self.jobs = {}
        self.parts = {}
        self.tickets = {}
        self.unsaved = {}
        self.aliases = {}
        with closing(storage.connect(self.path)) as db, db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS videos(bvid TEXT,cid TEXT,record TEXT,ts INTEGER,PRIMARY KEY(bvid,cid));
                CREATE TABLE IF NOT EXISTS links(url TEXT,p INTEGER,bvid TEXT,cid TEXT,PRIMARY KEY(url,p));
                CREATE TABLE IF NOT EXISTS usage(day INTEGER PRIMARY KEY,seconds INTEGER);
            """)

    def cached(self, target=None, key=None):
        with self.lock:
            key = self.aliases.get(target, key)
            if key in self.unsaved:
                return self.unsaved[key]
        with closing(storage.connect(self.path)) as db:
            if target:
                key = db.execute(
                    'SELECT bvid,cid FROM links WHERE url=? AND p=?', (target[0], target[1] or 0)).fetchone()
            if not key:
                return
            row = db.execute('SELECT record FROM videos WHERE bvid=? AND cid=?', key).fetchone()
            return json.loads(row[0]) if row else None

    def save(self, key, result, targets):
        with closing(storage.connect(self.path)) as db, db:
            db.execute('INSERT OR REPLACE INTO videos VALUES(?,?,?,?)',
                       (*key, json.dumps(result, ensure_ascii=False), time.time_ns()))
            db.executemany('INSERT OR REPLACE INTO links VALUES(?,?,?,?)',
                           [(url, p or 0, *key) for url, p in targets])
            db.execute('DELETE FROM videos WHERE rowid IN (SELECT rowid FROM videos ORDER BY ts DESC,rowid DESC LIMIT -1 OFFSET 200)')
            db.execute('DELETE FROM links WHERE (bvid,cid) NOT IN (SELECT bvid,cid FROM videos)')

    def charge(self, day, seconds):
        with closing(storage.connect(self.path)) as db, db:
            db.execute('DELETE FROM usage WHERE day<?', (day,))
            db.execute('INSERT OR IGNORE INTO usage VALUES(?,0)', (day,))
            return db.execute('UPDATE usage SET seconds=seconds+? WHERE day=? AND seconds+?<=7200',
                              (seconds, day, seconds)).rowcount

    def read(self, query, info, get, guard):
        text = _subtitles(query, get)
        if text:
            return dict(info, available=True, source='字幕', text=text)
        seconds = info['seconds']
        if not seconds:
            return _failure(_MISSING)
        if seconds > 2700:
            return _failure(f'视频太长了，时长 {seconds//60} 分 {seconds%60} 秒，转写上限是 45 分钟')
        if not self.admit.acquire(False):
            return _failure('还有两个视频在排队，请稍后再试')
        try:
            with self.single:
                if not guard():
                    return _failure(_FAILED)
                line = hearing.ready(self.app)
                if not line:
                    return _failure('没有公开字幕，还没选转写服务')
                if not hearing.takes_video(line):
                    return _failure('没有公开字幕，现在选的语音识别服务转不了视频')
                with closing(storage.connect(self.path)) as db:
                    used = db.execute('SELECT seconds FROM usage WHERE day=?',(int(time.time())//86400,)).fetchone()
                if used and used[0]+seconds > 7200:
                    return _failure(_LIMIT)
                try:
                    sound = _sound(query, get)
                except _ERRORS:
                    return _failure('没取到声音')
                if not guard():
                    return _failure(_FAILED)
                day = int(time.time())//86400
                if not self.charge(day, seconds):
                    return _failure(_LIMIT)
                try:
                    text = hearing.transcribe(self.app, line, sound, 300, 'm4a', length=seconds, task='看视频')
                    if not isinstance(text, str) or not text.strip():
                        return _failure('转写失败')
                    return dict(info, available=True, source='转写', text=text)
                except model.ModelError as exc:
                    if exc.code == 'budget':
                        self.charge(day, -seconds)
                        return _failure('今天的额度用完了')
                    return _failure('转写失败')
                except Exception:
                    return _failure('转写失败')
                finally:
                    del sound
        finally:
            self.admit.release()

    def start(self, target, guard):
        with self.lock:
            if target in self.jobs:
                future, guards, token = self.jobs[target]
                guards.append(guard)
                return future, token
            future, guards, token = Future(), [guard], secrets.token_hex(12)
            self.jobs[target] = future, guards, token
            try:
                threading.Thread(target=self.run, args=(target, future, guards), daemon=True,
                                 name='bili-text').start()
            except RuntimeError:
                self.jobs.pop(target)
                future.set_result(_failure(_FAILED))
            return future, token

    def run(self, target, future, guards):
        remaining = _NETWORK
        expires = time.monotonic()+_WINDOW
        def active():
            if not enabled(self.app) or time.monotonic()>expires:
                return False
            for check in guards:
                try:
                    if check():
                        return True
                except Exception:
                    continue
            return False

        def get(kind, url):
            # Time spent waiting for the single speech slot is not network time.
            nonlocal remaining
            start = time.monotonic()
            try:
                return _get(kind, url, min(expires, start+remaining), active)
            finally:
                remaining -= time.monotonic()-start

        key = None
        result = _failure(_MISSING)
        try:
            key, canonical, info = _view(target, get)
            with self.lock:
                prior = self.parts.get(key)
                if prior:
                    prior[1].extend(guards)
                else:
                    self.parts[key] = future, guards
            if prior:
                result = prior[0].result()
            else:
                query = f'?bvid={key[0]}&cid={key[1]}'
                result = self.cached(key=key) or self.read(query, info, get, active)
            if result.get('available'):
                with self.lock:
                    try:
                        self.save(key, result, {canonical, target})
                    except (sqlite3.Error, OSError):
                        self.unsaved[key] = result
                        self.aliases.update({canonical: key, target: key})
        except Exception:
            pass  # Never expose a signed audio URL or a provider exception.
        finally:
            with self.lock:
                future.set_result(result)
                self.jobs.pop(target)
                if key in self.parts and self.parts[key][0] is future:
                    self.parts.pop(key)
                self.tickets = {k:v for k,v in self.tickets.items() if v[0] > time.monotonic()}


def enabled(app):
    return bool(app.controls.get('watch', False) and not getattr(app, 'manual', {}).get('mediaPaused'))


def _library(app):
    with _LOCK:
        if not hasattr(app, '_bili_text'):
            app._bili_text = _Library(app)
        return app._bili_text


def watch(app, url, *, guard, wait, p=None, number=1, resume=()):
    """Return the model result and, only on timeout, a private continuation handle."""
    try:
        target = _target(url, p)
        if type(number) is not int or number < 1 or not enabled(app) or not guard():
            raise ValueError()
        library = _library(app)
        cached = library.cached(target)
        if cached:
            return _segment(cached, number), None
        if resume:
            return _failure(_FAILED), None
        future, token = library.start(target, guard)
        try:
            return _segment(future.result(timeout=max(0, min(wait, 40))), number), None
        except TimeoutError:
            with library.lock:
                library.tickets[token] = time.monotonic()+_WINDOW, future
            return dict(available=False, status='watching'), (*target, token)
    except (ValueError, sqlite3.Error, OSError):
        return _failure('视频链接、分 P 或存档不可用'), None


def completed(app, tickets):
    """None while pending, empty string for success, or a safe failure. Never restart work."""
    try:
        return _completed(_library(app), tickets)
    except (ValueError, sqlite3.Error, OSError):
        return _FAILED


def _completed(library, tickets):
    reason = ''
    for url, p, token in tickets:
        entry = library.tickets.get(token)
        if entry:
            if not entry[1].done():
                return None
            result = entry[1].result()
        else:
            result = library.cached((url, p)) or _failure(_FAILED)
        reason = reason or result.get('reason', '')
    return reason


def links(tickets):
    return tuple(url+(f'?p={p}' if p and p != 1 else '') for url, p, _ in tickets)
