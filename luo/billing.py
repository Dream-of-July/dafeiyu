"""Chat budgets. Only normalized provider facts and integer microdollars reach SQLite."""
from contextlib import contextmanager
from dataclasses import dataclass, replace
from decimal import Decimal, ROUND_HALF_UP
import json
import sqlite3
import stat
import threading
import time
import uuid
from urllib.parse import urlsplit

from . import model_facts

MILLION = 1000000
OFFICIAL = {'api.openai.com': 'openai', 'api.anthropic.com': 'anthropic', 'api.deepseek.com': 'deepseek'}
GATEWAY = 'http://127.0.0.1:18766/v1'
_LOCK = threading.RLock()
_notes = threading.local()
_pending = {}  # unsent reservations owned by live connections in this process


def default_usd(tokens):
    if tokens == 0:
        return 0
    return max(1, (tokens + 150000) // 300000) / 2


def valid_usd(value):
    return (type(value) in (int, float) and 0 <= value <= 200
            and Decimal(str(value)) * 100 == int(Decimal(str(value)) * 100))


def load_limit(home, tokens):
    path = home / 'daily-usd.json'
    try:
        mode = path.lstat().st_mode
    except FileNotFoundError:
        return default_usd(tokens)
    except OSError:
        return 0
    if stat.S_ISLNK(mode):
        raise ValueError('daily-usd')
    if not stat.S_ISREG(mode):
        return 0
    try:
        doc = json.loads(path.read_bytes())
    except (OSError, ValueError, RecursionError):
        return 0
    value = doc.get('usd') if isinstance(doc, dict) else None
    return value if valid_usd(value) else 0


def share(usage):
    calls = usage['calls'] / usage['daily_calls'] if usage['daily_calls'] else 1
    if usage.get('mode') == 'usd':
        amount = usage.get('usd', 0) + usage.get('usd_reserved', 0)
        cap = usage.get('daily_usd', 0)
    else:
        amount = usage.get('unpriced_tokens', usage.get('charged_tokens', 0))
        cap = usage['daily_tokens']
    return max(calls, amount / cap if cap else 1)


def low(usage, calls):
    if share(usage) >= 1 or usage['daily_calls'] - usage['calls'] < calls:
        return True
    if usage.get('mode') == 'usd':
        return round(usage['daily_usd'] - usage['usd'] - usage['usd_reserved'], 6) < usage['typical_usd']
    return usage['daily_tokens'] - usage.get('unpriced_tokens', usage.get('charged_tokens', 0)) < 24000


def provider(base):
    try:
        return OFFICIAL.get(urlsplit(base).hostname)
    except ValueError:
        return None


@dataclass(frozen=True)
class Line:
    route: str
    model: str
    official: str = None
    entry: dict = None
    profile: str = None

    @property
    def priced(self):
        if self.route not in ('openai', 'anthropic', 'profile'):
            return False
        if self.entry and self.entry.get('pricing'):
            return model_facts.facts(self.model, self.entry)['priced']
        prefixes = {'openai': ('gpt-',), 'anthropic': ('claude-', 'opus-', 'sonnet-', 'haiku-'),
                    'deepseek': ('deepseek-',)}
        return self.model.startswith(prefixes.get(self.official, ())) and model_facts.facts(self.model)['priced']

    def rate(self, now, end=None):
        if self.priced and self.official == 'deepseek' and not self.entry:
            return model_facts.rate(self.model, now, end)

    def quote(self, prompt, output, start, end=None, *, cached=0, written=0, hours=None, searches=0):
        if not self.priced:
            return None
        amount = model_facts.micro_cost(self.model, prompt, cached, written, output, self.entry,
                                       start=start, end=end, ttl='1h', hour_write=hours)
        if amount is not None:
            if searches and self.official == 'openai':
                amount += searches * 10000
            return int(amount.to_integral_value(rounding=ROUND_HALF_UP))

    def actual(self, name, key):
        from .api_profiles import model_id
        if not model_id(name) or key and key in name or name == self.model:
            return self
        return replace(self, model=name, entry=None)


def direct(base, name, profile=None, entry=None):
    family = provider(base)
    route = 'profile' if profile or family == 'deepseek' else family or 'local'
    return Line(route, name, family, entry, profile)


def gateway(result, selected, key, resolve=None):
    from .api_profiles import model_id
    route, name = result.get('route'), result.get('model')
    official = result.get('official')
    if (type(official) is not bool or route not in ('subscription', 'openai', 'anthropic', 'profile')
            or not model_id(name) or key and key in name):
        return Line('local', selected.model)
    if route == 'profile':
        ident = result.get('profile')
        if not ident:
            return Line(route, name)
        if resolve and (ident != selected.profile or name != selected.model):
            selected = resolve(ident, name)
        if ident != selected.profile:
            return Line(route, name)
        line = selected.actual(name, key)
        return replace(line, official=line.official if official else None)
    return Line(route, name, route if official and route != 'subscription' else None)


def writes(usage):
    def count(n):
        return n if type(n) is int and 0 <= n <= 10**10 else 0
    if not isinstance(usage, dict):
        return 0, None
    details = usage.get('prompt_tokens_details') or usage.get('input_tokens_details')
    written = count(usage.get('cache_creation_input_tokens',
                              details.get('cache_write_tokens') if isinstance(details, dict) else None))
    split = usage.get('cache_creation')
    if not isinstance(split, dict):
        return written, None
    short, long = count(split.get('ephemeral_5m_input_tokens')), count(split.get('ephemeral_1h_input_tokens'))
    written = max(written, short + long)
    return written, long if 'ephemeral_1h_input_tokens' in split else written - short


@dataclass(frozen=True)
class Bill:
    line: Line
    micros: int = None
    period: str = None
    estimated: bool = False


def note_receipt(pool, reply, start, system, messages):
    # The worker writes ops synchronously on this thread. Keep its independent
    # development charge untouched, even on a rejected reply with reported usage.
    route = getattr(reply, 'route', None)
    if route in ('subscription', 'openai', 'anthropic'):
        line = Line(route, reply.model, route)
    elif route == 'profile' and pool._gateway():
        line = profile_line(pool, getattr(reply, 'profile', None), reply.model)
    else:
        line = pool.client._line()
        if reply is not None:
            line = line.actual(getattr(reply, 'model', None), pool.key)
    end = time.time()
    band = line.rate(start, end)
    prompt = getattr(reply, 'prompt', 0)
    estimate = not prompt
    if estimate:
        prompt = (96 + len(system.encode()) + len(messages[0]['content'].encode())) // 3
    estimate |= model_facts.cache_price_estimated(line.model, prompt, getattr(reply, 'cached', 0),
                                                  getattr(reply, 'cache_write', 0), line.entry)
    amount = line.quote(prompt, getattr(reply, 'output', 0), start, end,
                        cached=getattr(reply, 'cached', 0), written=getattr(reply, 'cache_write', 0), hours=0)
    _notes.pending = pool.studio.meter, Bill(line, amount, band and band['period'], estimate and amount is not None)


def record(db, op, task, bill):
    if bill is None:
        from . import card_worker, self_voice
        if task not in (card_worker.TASK, self_voice.TASK):
            return
        owner, bill = getattr(_notes, 'pending', (None, None))
        _notes.pending = None, None
        if db is not owner or bill is None:
            return
    from .api_profiles import model_id
    name = bill.line.model if model_id(bill.line.model) else None
    init_ops(db)
    db.execute('INSERT OR REPLACE INTO ops_cost VALUES(?,?,?,?,?,?)',
               (op, bill.micros, bill.line.route, name, bill.period, int(bill.estimated)))


def init_ops(db):
    db.execute("""CREATE TABLE IF NOT EXISTS ops_cost(
        op INTEGER PRIMARY KEY,micros INTEGER,route TEXT,model TEXT,period TEXT,estimated INTEGER)""")


def init(db):
    # Priced tokens include pending priced requests. The difference from charged_tokens
    # automatically includes any usage written by a downgraded client.
    db.execute("""CREATE TABLE IF NOT EXISTS luo_daily_cost(
        day TEXT PRIMARY KEY,spent INTEGER DEFAULT 0,reserved INTEGER DEFAULT 0,
        priced_tokens INTEGER DEFAULT 0,estimated INTEGER DEFAULT 0)""")
    db.execute("""CREATE VIEW IF NOT EXISTS luo_daily_budget AS SELECT u.*,coalesce(c.spent,0) AS spent,
        coalesce(c.reserved,0) AS reserved,coalesce(c.estimated,0) AS estimated,
        max(0,u.charged_tokens-coalesce(c.priced_tokens,0)) AS unpriced_tokens
        FROM luo_model_usage u LEFT JOIN luo_daily_cost c USING(day)""")


    db.execute("""CREATE TABLE IF NOT EXISTS luo_model_reservation(
        id TEXT PRIMARY KEY,day TEXT NOT NULL,tokens INTEGER NOT NULL,micros INTEGER,
        images INTEGER NOT NULL,search INTEGER NOT NULL,sent INTEGER NOT NULL DEFAULT 0)""")
    with _LOCK:
        # Initializing another Model on a live meter must not cancel its requests.
        for ident, owner in list(_pending.items()):
            try:
                owner.execute('SELECT 1')
            except sqlite3.ProgrammingError as exc:
                if 'closed database' in str(exc):
                    _pending.pop(ident)
        abandoned = [row for row in db.execute("""SELECT id,day,tokens,micros,images,search
            FROM luo_model_reservation WHERE sent=0""") if row[0] not in _pending]
        if abandoned:
            with atomic(db):
                for ident, day, tokens, micros, images, search in abandoned:
                    if not db.execute('DELETE FROM luo_model_reservation WHERE id=? AND sent=0', (ident,)).rowcount:
                        continue
                    db.execute("""UPDATE luo_model_usage SET calls=calls-1,reserved_tokens=reserved_tokens-?,
                        charged_tokens=charged_tokens-?,images=images-?,search_calls=search_calls-? WHERE day=?""",
                        (tokens, tokens, images, search, day))
                    if micros is not None:
                        db.execute("UPDATE luo_daily_cost SET reserved=reserved-?,priced_tokens=priced_tokens-? WHERE day=?",
                                   (micros, tokens, day))


def reserve(db, day, tokens, micros, images, search):
    ident = uuid.uuid4().hex
    db.execute('INSERT INTO luo_model_reservation VALUES(?,?,?,?,?,?,0)',
               (ident, day, tokens, micros, images, int(search)))
    _pending[ident] = db
    return ident


def mark_sent(db, ident):
    with atomic(db):
        marked = db.execute('UPDATE luo_model_reservation SET sent=1 WHERE id=? AND sent=0', (ident,)).rowcount
        _pending.pop(ident, None)
    return bool(marked)


def finish(db, ident):
    db.execute('DELETE FROM luo_model_reservation WHERE id=?', (ident,))
    _pending.pop(ident, None)


class MeterConnection(sqlite3.Connection):
    # A legacy worker calls commit() after recording notes. Never let it release
    # a different thread's active savepoint on the same autocommit connection.
    def commit(self):
        with _LOCK:
            super().commit()


@contextmanager
def atomic(db):
    # Serialize threads sharing the connection. SQLite serializes separate writers.
    # Preserve a caller-owned transaction, including its ability to roll back.
    with _LOCK:
        if db.isolation_level is not None and not db.in_transaction:
            db.execute('BEGIN')
        db.execute('SAVEPOINT chat_bill')
        try:
            yield
        except BaseException:
            db.execute('ROLLBACK TO chat_bill')
            raise
        finally:
            db.execute('RELEASE chat_bill')


def usage(db, day, now, line, daily_calls, daily_tokens, daily_usd, max_output):
    with _LOCK:
        cur = db.execute('SELECT * FROM luo_daily_budget WHERE day=?', (day,))
        row = cur.fetchone()
        values = {col[0]: (row[i] if row else 0) for i, col in enumerate(cur.description)}
    values.update(day=day, daily_calls=daily_calls, daily_tokens=daily_tokens, daily_usd=daily_usd,
                  mode='usd' if line.priced else 'tokens', rate=line.rate(now),
                  usd=values.pop('spent') / MILLION, usd_reserved=values.pop('reserved') / MILLION,
                  estimated_usd=values.pop('estimated') / MILLION)
    # The previous 24,000-unit safety margin included the output cap and raw input bytes.
    typical = line.quote(max(1, (24000 - max_output) // 3), max_output, now)
    values.update(typical_usd=(typical or 0) / MILLION, share=share(values))
    return values


def profile_entry(pool, row):
    """Use each profile's own catalog only. Do not reuse prices across slot changes."""
    import hashlib
    from . import api_profiles
    ident, name = row.get('id'), row['model']
    if not ident:
        return None
    entry = pool._dev_entry('profile', ident, name)
    if entry and entry.get('pricing'):
        return entry
    app = pool.studio
    if urlsplit(row.get('base', '')).hostname != 'openrouter.ai':
        return None
    slot = row.get('slot')
    key = (ident, slot, name)
    cached = getattr(app, '_chat_prices', None)
    if cached and cached[0] == key and cached[1] > time.monotonic():
        return cached[2]
    # On first use consult just this configured catalog, never every provider.
    try:
        if ident == 'windows':
            raw = api_profiles._catalog(row, pool.key, connect=pool.client.connect)
        else:
            receipt = hashlib.sha256(slot.encode()).hexdigest()[:24]
            raw = (app.links.rpc('profile-models/'+ident+'/'+receipt) if pool._gateway() else
                   api_profiles.profile_models(app.home, ident, receipt, facts=True))
        entry = model_facts.catalog_entry(raw.get('facts', {}).get(name))
    except Exception:
        entry = None
    entry = entry if entry and entry.get('pricing') else None
    app._chat_prices = key, time.monotonic() + (600 if entry else 60), entry
    return entry


def profile_line(pool, ident, name):
    row = next((p for p in pool.studio.controls['apiProfiles'] if p['id'] == ident), None)
    if not row:
        return Line('profile', name)
    return direct(row['base'], name, ident, profile_entry(pool, dict(row, model=name)))


def selected(pool, status=None):
    app = pool.studio
    if 'route' not in (getattr(app, 'controls', None) or ()):
        return Line('local', pool.model)
    if status is None and getattr(app, 'links', None):
        status = app.links.status()
    status = status or {}
    if status.get('selected') == 'blocked':
        return Line('local', pool.model)
    if status.get('selected') in ('subscription', 'api'):
        status = dict(status, subscription=status['selected'] == 'subscription')
    route, profile, name = pool._dev_default(status)
    name = status.get('activeModel') or name
    if profile:
        return profile_line(pool, profile, name)
    return Line(route, name, route if route in ('openai','anthropic') else None)


def history(db, start, end, notes):
    from datetime import datetime, timezone
    days = [dict(day=datetime.fromtimestamp(ts, timezone.utc).date().isoformat(),
                 calls=0, tokens=0, chat=0, notes=0, other=0,
                 usd=None, usd_chat=None, usd_notes=None, usd_other=None, unpriced=None,
                 cached=None, cacheable=None)
            for ts in range(start, end, 86400)]
    # Input from before cache reads were recorded is left out, or that day would look like a run of misses.
    for day, task, calls, tokens, known, micros, unpriced, cached, cacheable in db.execute("""
            SELECT (ts-?)/86400 AS idx,task,count(*),sum(charged),count(c.micros),sum(c.micros),
                   sum(CASE WHEN lane='speech' THEN NULL WHEN c.micros IS NULL THEN charged ELSE 0 END),sum(r.cached),
                   sum(CASE WHEN lane IS NOT 'speech' AND o.rowid>=(SELECT min(op) FROM ops_cached) THEN prompt END)
            FROM ops o LEFT JOIN ops_cost c ON c.op=o.rowid LEFT JOIN ops_cached r ON r.op=o.rowid
            WHERE ts>=? AND ts<? GROUP BY idx,task""", (start, start, end)):
        row = days[day]
        category = ('chat' if task in ('群聊','群聊写稿','私聊') else 'notes' if task in notes else 'other')
        row['calls'] += calls
        row['tokens'] += tokens
        row[category] += tokens
        if known and row['usd'] is None:
            row.update(usd=0, usd_chat=0, usd_notes=0, usd_other=0)
        if micros is not None:
            row['usd'] += micros
            row['usd_'+category] += micros
        if unpriced is not None:
            row['unpriced'] = (row['unpriced'] or 0) + unpriced
        if cacheable is not None:
            row['cached'] = (row['cached'] or 0) + (cached or 0)
            row['cacheable'] = (row['cacheable'] or 0) + cacheable
    for row in days:
        if row['usd'] is not None:
            for field in ('usd', 'usd_chat', 'usd_notes', 'usd_other'):
                row[field] /= MILLION
    return dict(days=days, resets_hour_utc=0)


OPERATIONS = """SELECT ts,lane,task,outcome,prompt,completion,charged,c.micros/1000000.0 AS usd,
    c.model,c.period,c.route,c.estimated FROM ops o LEFT JOIN ops_cost c ON c.op=o.rowid
    ORDER BY o.rowid DESC LIMIT 20"""
