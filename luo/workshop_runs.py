"""Short-lived chat diagnostics. The database is outside the sandbox and its Git tree."""
from contextlib import closing, contextmanager
import json
import os
import sqlite3
import stat
import threading
import time
import weakref

from . import storage


AGE = 3 * 86400
LIMIT = 20


class Run:
    def __init__(self, name, ctx):
        self.name = name
        self.room, self.sender, self.mid, self.quote = (
            str(ctx.get(key) or '') for key in ('room_id', 'sender_id', 'message_id', 'quote_id'))
        self.calls = []
        self.deleted = False

    def services(self, services):
        handler = (services or {}).get('qq')
        if not handler:
            return services

        def qq(action, params):
            row = dict(action=action, status='unknown', message='')
            self.calls.append(row)
            try:
                result = handler(action, params)
            except Exception as exc:
                row.update(status='failed', message=str(exc)[:500])
                raise
            if isinstance(result, dict):
                row.update(status=result.get('status', 'unknown'), message=str(result.get('message') or '')[:500])
            return result
        return dict(services, qq=qq)


class Runs:
    def __init__(self, home):
        self.path = home / 'workshop-runs.sqlite3'
        self.lock = threading.Lock()
        self.pending = weakref.WeakSet()

    @contextmanager
    def _db(self):
        from platforms import native
        fd = native.open_file(self.path, os.O_CREAT | os.O_RDWR, nonblocking=False)
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise OSError('invalid run log')
            if stat.S_IMODE(info.st_mode) != 0o600:
                native.enforce_private(fd)
        finally:
            os.close(fd)
        with closing(storage.connect(self.path, timeout=.15)) as db, db:
            db.execute('PRAGMA secure_delete=ON')
            db.execute('''CREATE TABLE IF NOT EXISTS runs (
                id INTEGER PRIMARY KEY, name TEXT, at REAL, bad INTEGER,
                room TEXT, sender TEXT, mid TEXT, quote TEXT, body TEXT)''')
            db.execute('CREATE INDEX IF NOT EXISTS by_name ON runs(name,id)')
            db.execute('CREATE INDEX IF NOT EXISTS by_time ON runs(at)')
            cutoff = time.time() - AGE
            if db.execute('SELECT 1 FROM runs WHERE at <= ? LIMIT 1', (cutoff,)).fetchone():
                db.execute('DELETE FROM runs WHERE at <= ?', (cutoff,))
            yield db

    def expire(self):
        try:
            if self.path.exists():
                with self.lock, self._db():
                    pass  # Opening the ledger prunes expired entries even during idle periods.
        except (OSError, sqlite3.Error):
            pass

    def start(self, name, ctx):
        run = Run(name, ctx)
        with self.lock:
            self.pending.add(run)
        return run

    def finish(self, run, version, args, ctx, result, error, ms):
        if run.name in ('hook:before_turn', 'hook:after_reply') and not (error or run.calls):
            return
        try:
            if run.calls and isinstance(result, dict) and 'status' in result and 'data' in result:
                result = {k: v for k, v in result.items() if k != 'data'}
            text = result if isinstance(result, str) else json.dumps(result, ensure_ascii=False)
            bad = bool(error or any(item['status'] != 'ok' for item in run.calls))
            row = dict(at=time.time(), version=version, ctx_kind=ctx.get('kind'), args=args, qq=run.calls,
                       result=text[:300] if result is not None else '', error=error[:4000], ms=ms)
            data = json.dumps(row)
            with self.lock:
                if run.deleted:
                    return
                with self._db() as db:
                    db.execute('INSERT INTO runs VALUES(NULL,?,?,?,?,?,?,?,?)',
                               (run.name, row['at'], bad, run.room, run.sender, run.mid, run.quote, data))
                    db.execute('''DELETE FROM runs WHERE id IN (
                        SELECT id FROM runs WHERE name=? ORDER BY id DESC LIMIT -1 OFFSET ?)''', (run.name, LIMIT))
        except Exception:
            pass  # Diagnostics must never interrupt a turn.

    def recent(self, name, limit=5):
        try:
            if self.path.exists():
                with self.lock, self._db() as db:
                    return [json.loads(body) for body, in db.execute(
                        'SELECT body FROM runs WHERE name=? ORDER BY id DESC LIMIT ?',
                        (name, min(LIMIT, max(0, int(limit)))))]
        except (OSError, sqlite3.Error, ValueError, TypeError):
            pass
        return []

    def latest(self):
        try:
            if self.path.exists():
                with self.lock, self._db() as db:
                    return {name: dict(at=at, failed=bool(bad)) for name, at, bad in db.execute(
                        'SELECT name,at,bad FROM runs WHERE id IN (SELECT max(id) FROM runs GROUP BY name)')}
        except (OSError, sqlite3.Error):
            pass
        return {}

    def erase(self, *, room='', sender='', mid=''):
        room, sender, mid = str(room or ''), str(sender or ''), str(mid or '')
        if not (room or sender):
            return
        # A private recall matches that peer only. Clearing a person covers all rooms.
        fields = {}
        if room or mid:
            fields['room'] = room
        if sender:
            fields['sender'] = sender
        where = [f'{key}=?' for key in fields]
        values = list(fields.values())
        if mid:
            where.append('(mid=? OR quote=?)')
            values.extend([mid, mid])
        try:
            with self.lock:
                for run in self.pending:
                    if (all(getattr(run, k) == v for k, v in fields.items())
                            and (not mid or mid in (run.mid, run.quote))):
                        run.deleted = True
                if self.path.exists():
                    with self._db() as db:
                        db.execute('DELETE FROM runs WHERE ' + ' AND '.join(where), values)
        except (OSError, sqlite3.Error):
            pass


def erase(app, **scope):
    runs = getattr(getattr(app, 'workshop', None), 'runs', None)
    if runs is not None:
        runs.erase(**scope)
