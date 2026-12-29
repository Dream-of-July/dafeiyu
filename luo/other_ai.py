"""Account decisions and per-chat turn receipts. No message text is stored here."""
from contextlib import closing, contextmanager
from dataclasses import dataclass
import json

from . import storage

_CHECK, _LONG = 6, 20  # Quick exchanges in a row before each of the two hints.


def init(db):
    db.execute("""CREATE TABLE IF NOT EXISTS ai_accounts(
        uid TEXT PRIMARY KEY, choice TEXT DEFAULT 'auto', changed INTEGER DEFAULT 0,
        qq INTEGER DEFAULT 0, recognized INTEGER DEFAULT 0, cooldown INTEGER DEFAULT 0,
        revision INTEGER DEFAULT 0)""")
    db.execute("""CREATE TABLE IF NOT EXISTS ai_rounds(
        chat TEXT PRIMARY KEY, latest INTEGER DEFAULT 0, used INTEGER DEFAULT 0)""")
    db.execute("""CREATE TABLE IF NOT EXISTS ai_contacts(
        chat TEXT, uid TEXT, latest INTEGER, positive INTEGER DEFAULT 0, PRIMARY KEY(chat,uid))""")
    db.execute("CREATE INDEX IF NOT EXISTS ai_user ON ai_contacts(uid)")
    db.execute("""CREATE TABLE IF NOT EXISTS ai_streak(
        chat TEXT PRIMARY KEY, uid TEXT, answered INTEGER, refs TEXT)""")


def exclude_table(db, table, key):
    db.execute(f"""CREATE TABLE IF NOT EXISTS {table}_ai(
        {key} TEXT, mid TEXT, PRIMARY KEY({key},mid))""")
    db.execute(f"""CREATE TRIGGER IF NOT EXISTS delete_{table}_ai AFTER DELETE ON {table} BEGIN
        DELETE FROM {table}_ai WHERE {key}=OLD.{key} AND mid=OLD.mid;
        END""")


@contextmanager
def private(box):
    # A standalone inbox has no group database. Studio always has the account store.
    path = box.ai_path
    if path is None:
        with box._sql:
            yield box.db
    else:
        with closing(storage.connect(path.as_uri()+'?mode=rw', uri=True)) as db:
            yield db


def _account(db, uid, owner=''):
    if uid and uid != str(owner):
        row = db.execute('SELECT choice,changed,qq,recognized,cooldown,revision FROM ai_accounts WHERE uid=?',
                         (uid,)).fetchone()
        if row:
            return row
    return 'auto', 0, 0, 0, 0, 0


def detail(db, uid, owner=''):
    choice, changed, qq, recognized, _, _ = _account(db, uid, owner)
    by = 'you' if choice != 'auto' else 'qq' if qq else 'her' if recognized else ''
    return {'choice':choice, 'is':choice == 'yes' or by in ('qq','her'),
            'by':by, 'since':changed if by == 'you' else qq or recognized}


def _became(db, uid, now):
    # Include other chats in which a conversation is already in progress.
    db.execute("""INSERT INTO ai_rounds(chat,latest,used)
        SELECT chat,latest,1 FROM ai_contacts WHERE uid=? AND latest>?
        ON CONFLICT(chat) DO UPDATE SET latest=max(latest,excluded.latest),used=1""", (uid, now-1800))
    db.execute('DELETE FROM ai_streak WHERE uid=?', (uid,))
    db.execute('UPDATE ai_contacts SET positive=0 WHERE uid=?', (uid,))


def choose(db, uid, choice, now):
    if choice not in ('auto', 'yes', 'no'):
        raise ValueError('choice')
    if detail(db,uid)['choice'] == choice:
        return
    db.execute("""INSERT INTO ai_accounts(uid,choice,changed,revision) VALUES(?,?,?,1)
        ON CONFLICT(uid) DO UPDATE SET choice=excluded.choice,changed=excluded.changed,
        recognized=0,cooldown=0,revision=revision+1""", (uid,choice,now))
    db.execute('DELETE FROM ai_streak WHERE uid=?', (uid,))
    db.execute('UPDATE ai_contacts SET positive=0 WHERE uid=?', (uid,))
    if detail(db,uid)['is']:
        _became(db,uid,now)


def mark(db, uid, owner, now):
    if uid != str(owner):
        db.execute("""INSERT INTO ai_accounts(uid,qq) VALUES(?,?)
            ON CONFLICT(uid) DO UPDATE SET qq=excluded.qq,revision=revision+1 WHERE qq=0""", (uid,now))


def incoming(db, chat, uid, owner, mid, ts, *, direct, joins=False, history=False, info=None):
    """Called only for a newly stored line. A receipt can pair with just one next message."""
    info = info or detail(db,uid,owner)
    if info['is']:
        db.execute("""INSERT INTO ai_rounds(chat,latest) VALUES(?,?)
            ON CONFLICT(chat) DO UPDATE SET used=CASE WHEN excluded.latest-latest>=1800 THEN 0 ELSE used END,
            latest=max(latest,excluded.latest)""", (chat,ts))
    elif joins and not history:
        db.execute('UPDATE ai_rounds SET used=0 WHERE chat=?', (chat,))
    if history:
        # Only a line actually between the receipt and the next message can interrupt it.
        db.execute('DELETE FROM ai_streak WHERE chat=? AND answered>0 AND answered<=?', (chat,ts))
    else:
        old = db.execute('SELECT uid,answered,refs FROM ai_streak WHERE chat=?', (chat,)).fetchone()
        if old:
            quick = old[0] == uid and direct and info['choice']=='auto' and not info['is']
            if quick and not old[1]:
                pass  # One more bubble of the same reply, or one sent while she was still typing.
            elif quick and ts-old[1] <= 30:
                _exchange(db,chat,old[2],mid)
            else:
                db.execute('DELETE FROM ai_streak WHERE chat=?', (chat,))
    return info


def _exchange(db, chat, refs, mid):
    refs = json.loads(refs)
    if mid not in refs:
        refs.append(mid)
    db.execute('UPDATE ai_streak SET answered=0,refs=? WHERE chat=?', (json.dumps(refs[-_LONG:]),chat))


def recalled(db, chat, mid):
    row = db.execute('SELECT refs FROM ai_streak WHERE chat=?', (chat,)).fetchone()
    if row and mid in json.loads(row[0]):
        db.execute('DELETE FROM ai_streak WHERE chat=?', (chat,))


@dataclass
class Turn:
    chat: str
    uid: str
    owner: str
    ai: bool
    check: bool
    revision: int
    verdict: bool | None = None
    long: bool = False

    def allowed(self, db):
        info = detail(db,self.uid,self.owner)
        return not info['is'] or self.ai and info['by'] != 'qq'

    def extract(self, raw):
        if isinstance(raw, dict):
            value = raw.pop('ai', None)
            if self.check:
                self.verdict = value is True

    def finish(self, db, now, sent, *, recipient=None):
        if not db.in_transaction:
            db.execute('BEGIN IMMEDIATE')
        who = recipient or self.uid
        if sent and not detail(db,who,self.owner)['is']:
            db.execute('UPDATE ai_rounds SET used=0 WHERE chat=?', (self.chat,))
        choice, _, qq, _, _, revision = _account(db,self.uid,self.owner)
        if choice != 'auto' or qq or revision != self.revision or self.uid == str(self.owner):
            return
        if self.check and self.verdict is not None:
            # A recall or interruption during generation invalidates the six exchanges.
            if not self.ai and not _ready(db,self.chat,self.uid):
                return
            if not self.verdict:
                # Two of the same character sound alike to her, so the exchanges go on being counted.
                db.execute("""INSERT INTO ai_accounts(uid,cooldown) VALUES(?,?)
                    ON CONFLICT(uid) DO UPDATE SET recognized=0,cooldown=excluded.cooldown,revision=revision+1""",
                           (self.uid,now+86400))
                db.execute('UPDATE ai_contacts SET positive=0 WHERE uid=?', (self.uid,))
                if self.ai:
                    return
            else:
                db.execute('DELETE FROM ai_streak WHERE uid=? AND chat=?', (self.uid,self.chat))
            if self.verdict and not self.ai:
                if not db.execute('UPDATE ai_contacts SET positive=1 WHERE chat=? AND uid=? AND positive=0',
                                  (self.chat,self.uid)).rowcount:
                    db.execute("""INSERT INTO ai_accounts(uid,recognized) VALUES(?,?)
                        ON CONFLICT(uid) DO UPDATE SET recognized=excluded.recognized,revision=revision+1""",
                               (self.uid,now))
                    _became(db,self.uid,now)
                    return
        if self.ai:
            return
        if sent and who == self.uid:
            db.execute("""INSERT INTO ai_streak VALUES(?,?,?,'[]') ON CONFLICT(chat) DO UPDATE SET
                refs=CASE WHEN uid=excluded.uid THEN refs ELSE '[]' END,uid=excluded.uid,answered=excluded.answered""",
                       (self.chat,self.uid,now))
        else:
            db.execute('DELETE FROM ai_streak WHERE chat=? AND uid=?', (self.chat,self.uid))


def _ready(db, chat, uid, least=_CHECK):
    row = db.execute('SELECT refs FROM ai_streak WHERE chat=? AND uid=? AND answered=0', (chat,uid)).fetchone()
    return bool(row and len(json.loads(row[0])) >= least)


def begin(db, chat, uid, owner, ts, *, missed=False, mid=''):
    """Reserve before generation. Failure, silence and lost receipts need no rollback."""
    if not db.in_transaction:
        db.execute('BEGIN IMMEDIATE')
    info = detail(db,uid,owner)
    check = long = False
    if info['is']:
        if missed or info['by']=='qq' or not db.execute(
                'UPDATE ai_rounds SET used=1 WHERE chat=? AND used=0', (chat,)).rowcount:
            return None
        check = info['by']=='her'
    elif info['choice']=='auto' and uid != str(owner):
        old = db.execute('SELECT answered,refs FROM ai_streak WHERE chat=? AND uid=? AND answered>0', (chat,uid)).fetchone()
        if old and mid:
            # Nothing came since her last bubble, so this reply was sent while she was still typing.
            _exchange(db,chat,old[1],mid)
        check = _account(db,uid,owner)[4] <= ts and _ready(db,chat,uid)
        long = _ready(db,chat,uid,_LONG)
    if uid and uid != str(owner):
        db.execute("""INSERT INTO ai_contacts(chat,uid,latest) VALUES(?,?,?)
            ON CONFLICT(chat,uid) DO UPDATE SET latest=max(latest,excluded.latest)""", (chat,uid,ts))
    return Turn(chat,uid,owner,info['is'],check,_account(db,uid,owner)[5],long=long)
