"""Frozen pre-S1 reads and byte comparisons on synthetic chat stores."""
from contextlib import closing
import random
import sqlite3
import time
import unittest
from unittest.mock import patch

import test_manual_controls3 as controls
import test_mate_live
from luo import cards, directory, lookback, memory, model, person, storage, studio
from platforms import native

NOW = 1780290000
A, B, OTHER = controls.ROOM, '303', '404'
UID = '81002001'


def old_init(db):
    db.execute("""CREATE TABLE IF NOT EXISTS display_media(
        room TEXT,mid TEXT,idx INTEGER,ts INTEGER,body BLOB,
        PRIMARY KEY(room,mid,idx))""")
    db.execute("""CREATE TABLE IF NOT EXISTS display_names(
        room TEXT,uid TEXT,name TEXT,PRIMARY KEY(room,uid))""")


def new_init(db):
    memory.init(db, controls.BOT)
    directory.init(db)


def plain_init(db):
    old_init(db)
    db.execute('DROP INDEX IF EXISTS ix_human_speaker')


class Legacy(directory.Directory):
    _spoken = None

    def last_spoken(self,db,rooms,now):
        key=tuple(rooms)
        if self._spoken and self._spoken[0]==key and 0<=now-self._spoken[1]<60:
            return self._spoken[2]
        marks=','.join('?' for _ in rooms)
        stamps={(r,s):ts for r,s,ts in db.execute(f"""SELECT room,speaker,max(ts) FROM lines
            WHERE side='human' AND room IN ({marks}) GROUP BY room,speaker""",key)}
        self._spoken=key,now,stamps
        return stamps

    def search(self,db,room,speaker,term,offset):
        people,byuid,_=self._people(db,room)
        if speaker and speaker not in people:raise ValueError()
        ids={k:u for u,k in byuid.items()}
        uid=ids.get(speaker,'')
        now=int(time.time())
        local=db.execute("""SELECT mid,speaker,ts,body FROM lines WHERE room=? AND
                (?='' OR speaker=?) AND instr(lower(body),lower(?))>0 ORDER BY ts DESC,seq DESC""",
                (room,speaker,speaker,term)).fetchall()
        withdrawn={str(mid) for mid, in db.execute('SELECT mid FROM withdrawn WHERE room=?',(room,))}
        matches={mid:(ids.get(k,''),ts,body) for mid,k,ts,body in local if str(mid) not in withdrawn}
        path=self.base/'search.sqlite'
        if path.is_file() and not path.is_symlink() and native.private_permissions(path):
            with closing(storage.connect(path.as_uri()+'?immutable=1&mode=ro',uri=True)) as archive:
                archive.execute('PRAGMA trusted_schema=OFF')
                archive.execute('PRAGMA query_only=ON')
                if archive.execute('SELECT bot FROM source').fetchone()==(self.bot,):
                    for mid,author,stamp,body in archive.execute("""SELECT mid,uid,ts,body FROM archive WHERE room=?
                        AND ts BETWEEN ? AND ? AND (?='' OR uid=?) AND instr(lower(body),lower(?))>0
                        ORDER BY ts DESC,mid DESC""",(room,now-60*86400,now,uid,uid,term)):
                        if str(mid) not in withdrawn:
                            matches.setdefault(mid,(author,stamp,body))
        items=[]
        for author,stamp,body in sorted(matches.values(),key=lambda x:-x[1])[offset:offset+30]:
            p=people.get(byuid.get(author),{})
            items.append(dict(name=p.get('name','昵称未同步'),avatar=p.get('avatar',''),
                              side='self' if author==self.bot else 'human',ts=stamp,text=body))
        return dict(items=items,offset=offset,total=len(matches))


def old_stored(db, old, room, start, end, bot):
    """What is still on this Mac from one stretch of time, oldest first."""
    rows = {}
    if old:
        rows.update((str(mid), dict(mid=str(mid), uid=str(uid), ts=ts, body=body or '')) for mid, uid, ts, body in old.execute(
            'SELECT mid,uid,ts,body FROM archive WHERE room=? AND ts>=? AND ts<?', (room, start, end)))
    rows.update((mid, dict(mid=mid, uid=uid, ts=ts, body=body or '')) for mid, uid, ts, body in db.execute(
        """SELECT l.mid,CASE WHEN l.side='self' THEN ? ELSE h.user END,l.ts,l.body FROM lines l
           LEFT JOIN handles h ON h.room=l.room AND l.speaker='p'||h.id
           WHERE l.room=? AND l.ts>=? AND l.ts<? ORDER BY l.ts,l.seq""", (bot, room, start, end)))
    return sorted((r for r in rows.values() if r['uid']), key=lambda r: r['ts'])


class LegacyPage(person._Page):
    def rooms_for(self, uid):
        rooms = [r for r in self.rooms if uid in self.speakers[r] or r in self.records.cards[uid]]
        if len(rooms) > 1:
            spoken = self.directory.last_spoken(self.db, self.rooms, self.now)
            def order(room):
                stamp = spoken.get((room, self.speakers[room].get(uid)))
                return (stamp is not None, stamp if stamp is not None else self.stamps.get((room, uid), -1))
            rooms.sort(key=order, reverse=True)
        return rooms


def contents(db):
    """Compare every table, including rows with the same timestamp, in a stable order."""
    tables = db.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")
    return {name: sorted(studio.raw(row) for row in db.execute(f'SELECT * FROM "{name}"'))
            for name, in tables}


class Equivalence(unittest.TestCase):
    def setUp(self):
        fx = controls.ManualControls()
        self.addCleanup(fx.doCleanups)
        fx.setUp()
        self.app, self.post = fx.app, fx.post
        self.app.rooms = [A, B]
        self.enterContext(patch.object(studio.liveconfig, 'exists_unchanged', return_value=True))
        self.enterContext(patch.object(time, 'time', return_value=NOW))
        self.db = self.enterContext(closing(sqlite3.connect(self.app.path)))
        directory.init(self.db)
        self.current = self.make(directory.Directory)
        self.path = self.current.base / 'search.sqlite'

    def make(self, cls):
        obj = cls(self.app.home, controls.BOT, self.app.rooms, '500')
        obj.salt = random.Random(32).randbytes(32)
        return obj

    def seed(self):
        with self.db as db:
            for room in (A, B, OTHER):
                peer = memory.handle(db, room, UID)
                other = memory.handle(db, room, '555')
                cards.seed(db, room, UID, dict(into=['摄影'], note='摄影笔记'))
                db.execute('INSERT INTO display_names VALUES(?,?,?)', (room, UID, room+'成员'))
                for i in range(65):
                    who = ('self', peer, other, peer)[i % 4]
                    db.execute('INSERT INTO lines VALUES(NULL,?,?,?,?,?,?,?,?)',
                               (room, str(i), who, f'{room} 图AbC {i}', NOW-20+i//4, '',
                                'self' if who == 'self' else 'human', 'history'))
            for i, bad in enumerate(('p01', 'p1x', 'x1', 'p3', 'p9999')):
                db.execute("INSERT INTO lines VALUES(NULL,?,?,?,?,?,'','human','history')",
                           (A, 'bad'+str(i), bad, '无效', NOW))
        self.peer = memory.handle(self.db, A, UID)
        self.db.commit()

    def same(self, route, **data):
        def read(obj):
            self.app.directory = obj
            return studio.raw(self.post(route, data))
        # Exercise the original query plan as well as the original Python code.
        with self.db:
            self.db.execute('DROP INDEX ix_human_speaker')
        with patch.object(person, '_Page', LegacyPage):
            expected = read(self.make(Legacy))
        with self.db:
            memory.init(self.db, controls.BOT)
        self.assertEqual(expected, read(self.current), (route, data))

    def history(self, old=None):
        args = self.db, old, A, NOW-20, NOW+1, controls.BOT
        with self.db:
            self.db.execute('DROP INDEX ix_human_speaker')
        expected = studio.raw(old_stored(*args))
        with self.db:
            memory.init(self.db, controls.BOT)
        self.assertEqual(expected, studio.raw(lookback.stored(*args)))

    def test_empty_then_new_rows_and_same_second_updates(self):
        self.same('persons')
        self.same('search-history')
        self.history()
        self.seed()
        self.history()
        for stamp in (NOW-1, NOW):
            with self.db as db:
                db.execute("INSERT INTO lines VALUES(NULL,?,?,?,?,?,'','human','history')",
                           (B, str(stamp), memory.handle(db, B, UID), '新图', stamp))
            self.same('persons')
            self.same('person', speaker=self.peer)
            self.same('member', speaker=self.peer)
            self.assertEqual(self.make(Legacy).last_spoken(self.db, [A, B], NOW),
                             self.current.last_spoken(self.db, [A, B], NOW))
        with self.db as db:
            memory.withdraw(db, A, '63', NOW)
            db.execute("UPDATE display_names SET name='新昵称' WHERE uid=?", (UID,))
        self.same('search-history', q='abc')
        self.same('member', speaker=self.peer)
        person.forget(self.db, UID, controls.BOT, '500', NOW, directory=self.current)
        self.same('persons')
        self.same('person', speaker=self.peer)
        self.same('search-history', speaker=self.peer)
        self.app.rooms = [A]
        self.same('persons', q='摄影')

    def test_group_order_after_privacy_and_roster_changes(self):
        self.seed()
        self.same('persons')
        for i, change in enumerate(('recall', 'rename', 'forget')):
            room = (B, A, B)[i]
            with self.db as db:
                peer = memory.handle(db, room, UID)
                db.execute("INSERT INTO lines VALUES(NULL,?,?,?,?,?,'','human','history')",
                           (room, 'new'+str(i), peer, '同一秒', NOW-3+i))
                if change == 'recall':
                    memory.withdraw(db, A, '63', NOW)
                elif change == 'rename':
                    db.execute('UPDATE display_names SET name=? WHERE room=? AND uid=?', ('新昵称', A, UID))
            if change == 'forget':
                person.forget(self.db, UID, controls.BOT, '500', NOW, directory=self.current)
            self.same('person', speaker=self.peer)
            self.same('persons')

    def test_nullable_legacy_fields(self):
        self.seed()
        with self.db as db:
            for i in range(2):
                db.execute("INSERT INTO lines VALUES(NULL,?,NULL,NULL,?,?,'','human','history')",
                           (A, f'编号为空{i}', NOW-i))
        self.same('search-history', q='编号为空')
        self.assertEqual(self.make(Legacy).last_spoken(self.db, [A], NOW),
                         self.current.last_spoken(self.db, [A], NOW))

    def test_reopen_both_directions(self):
        with self.db:
            self.db.execute('DROP INDEX ix_human_speaker')
            old_init(self.db)
        self.seed()
        legacy = self.make(Legacy)
        before = contents(self.db)
        page = studio.raw(legacy.search(self.db, A, '', 'abc', 30))
        for init, obj in ((new_init, self.current), (old_init, legacy)):
            with closing(sqlite3.connect(self.app.path)) as db, db:
                init(db)
                self.assertEqual(db.execute('PRAGMA integrity_check').fetchall(), [('ok',)])
                self.assertEqual(contents(db), before)
                self.assertEqual(studio.raw(obj.search(db, A, '', 'abc', 30)), page)

    def test_paging_archive_precedence_and_recall(self):
        self.seed()
        self.current.base.mkdir(exist_ok=True, mode=0o700)
        with closing(sqlite3.connect(self.path)) as arc, arc:
            arc.execute('CREATE TABLE source(bot TEXT)')
            arc.execute('INSERT INTO source VALUES(?)', (controls.BOT,))
            arc.execute('CREATE TABLE archive(room TEXT,uid TEXT,mid TEXT,ts INTEGER,body TEXT)')
            arc.executemany('INSERT INTO archive VALUES(?,?,?,?,?)', [
                (A, UID, str(i), NOW-20+i%20, f'旧aBc{i}') for i in range(45, 110)] + [
                (A, UID, '83', NOW, '重复ABC'), (A, UID, '62', NOW, '仅归档'),
                (A, UID, None, NOW, '空编号ABC'),
                (B, UID, 'abc', NOW, '别群ABC'), (A, UID, 'early', NOW-60*86400, 'ABC'),
                (A, UID, 'expired', NOW-60*86400-1, 'ABC'), (A, UID, 'future', NOW+1, 'ABC')])
        self.path.chmod(0o600)
        with self.db as db:
            memory.withdraw(db, A, '63', NOW)
            memory.withdraw(db, A, '95', NOW)
        with closing(sqlite3.connect(self.path)) as old:
            self.history(old)
        for speaker in ('', self.peer, 'self'):
            for q in ('aBC', '', '仅归档', '未命中'):
                for offset in (0, 29, 30, 59, 60, 90, 110, 200000):
                    self.same('search-history', speaker=speaker, q=q, offset=offset)
        self.path.chmod(0o644)
        self.same('search-history', q='ABC')
        self.path.chmod(0o600)
        with closing(sqlite3.connect(self.path)) as arc, arc:
            arc.execute("UPDATE source SET bot='wrong'")
        self.same('search-history', q='ABC')


class Turn(unittest.TestCase):
    def replay(self, init):
        fx = test_mate_live.Worker()
        try:
            rng = random.Random(32)
            with patch.object(directory, 'init', init), patch.object(random, 'Random', return_value=rng):
                fx.setUp()
                fx.app.directory = directory.Directory(fx.path.parent, '999', ['10', '20'], '101')
                fx.add('大肥鱼，聊一聊摄影')
                fx.script.append(dict(say=['一起拍照']))
                fx.drain()
                fx.now += 1
                fx.add('大肥鱼，刚才说了什么？')
                fx.script.append(dict(say=['摄影']))
                fx.drain()
                client = model.Model(fx.db, env=dict(LUO_MODEL='fake', LUO_BASE_URL='http://localhost/v1'))
                self.assertEqual(len(fx.calls), 2)
                return [client._request(*call)[1] for call in fx.calls], contents(fx.db)
        finally:
            fx.doCleanups()

    def test_model_requests_and_written_rows(self):
        self.assertEqual(self.replay(plain_init), self.replay(directory.init))
