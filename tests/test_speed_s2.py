"""Byte-for-byte comparisons on synthetic chat stores, with no provider or network."""
from contextlib import ExitStack, closing
import json
import random
import sqlite3
import tempfile
from pathlib import Path
import unittest
from unittest.mock import patch

import speed_s2_reference as old
import test_mate_live
from luo import cards, directory, engine, live, mate_live, memory, names, person, turns

NOW = 1780290000


def encoded(value):
    return json.dumps(value, ensure_ascii=False, separators=(',', ':'), default=str).encode()


def snapshot(db):
    tables = db.execute("SELECT name,sql FROM sqlite_master WHERE type='table' ORDER BY name")
    return {table: encoded(db.execute(f'SELECT * FROM "{table}" ORDER BY ' +
            ('1' if 'WITHOUT ROWID' in sql else 'rowid')).fetchall()) for table, sql in tables}


def original():
    stack = ExitStack()
    for obj, attr, func in ((turns, 'norm', old.norm), (memory, 'cleanup', old.cleanup),
                            (memory, 'init', old.init), (live, '_init', old._init),
                            (cards, 'cleared', old.cleared),
                            (mate_live.MateLive, '_resume', old._resume),
                            (mate_live.MateLive, 'ingest', old.ingest),
                            (memory, '_recall', old._recall), (names, 'known', old.known),
                            (cards, 'compose', old.compose), (engine.Engine, '__init__', old.engine_init),
                            (engine.Engine, '_store', old._store)):
        stack.enter_context(patch.object(obj, attr, func))
    return stack


class Equivalent(unittest.TestCase):
    def compare(self, run):
        with original():
            expected = run()
        actual = run()
        self.assertEqual(expected[0], actual[0])
        self.assertEqual(expected[1].keys(), actual[1].keys())
        for table in expected[1]:
            self.assertEqual(expected[1][table], actual[1][table], table)

    def test_ingest_and_request(self):
        def run():
            fx = test_mate_live.Worker()
            rng = random.Random(32)
            with ExitStack() as stack:
                stack.callback(fx.doCleanups)
                stack.enter_context(patch('luo.mate_live.random.Random', return_value=rng))
                fx.setUp()
                fx.app.modes = {'10': 'direct', '20': 'direct'}
                with fx.db:
                    peer = memory.handle(fx.db, '10', '101')
                    fx.db.execute("INSERT INTO lines VALUES(NULL,'10','prior',?,'之前',?,'s','human','direct')",
                                  (peer, NOW-180))
                commits = []
                fx.db.set_trace_callback(lambda sql: commits.append(sql) if sql.strip() in ('BEGIN', 'COMMIT') else None)
                for room, uid in [('10','101'), ('20','101'), ('10','102'), ('10','101')]:
                    fx.add('同秒 AbＣ', uid=uid, room=room)
                    fx.step()
                    self.assertFalse(fx.db.in_transaction)
                fx.script.append(dict(say=['收到啦']))
                fx.add('大肥鱼，看看照片')
                fx.drain()
                self.assertTrue(fx.calls)
                requests = [(sys, dict(body), vars(body), images) for sys, body, images in fx.calls]
                return encoded([requests, fx.sent, commits]), snapshot(fx.db)
        self.compare(run)

    def test_compose_recall_and_live_changes(self):
        def run():
            with closing(sqlite3.connect(':memory:')) as db, patch('time.time', return_value=NOW):
                live._init(db, '999')
                directory.init(db)
                out = []
                def ask(system, payload):
                    out.append((system, payload))
                    who = next(iter(json.loads(payload)['people']))
                    return dict(people={who: dict(into=['摄影'], ev=[1])}, room={}, me={})
                def compose(callback=ask):
                    out.append(cards.compose(db, '10', NOW, callback, owner='101', zone='UTC'))
                compose()
                out.append(memory._recall(db, '10', 'p1', '摄影', NOW, set()))
                a = memory.handle(db, '10', '101')
                b = memory.handle(db, '10', '102')
                names.set_aliases(db, '10', '101', ['Alice', 'ALICE'], 'Alice')
                names.set_aliases(db, '20', '101', ['Ａlice', '小甲'], '小甲')
                db.execute("INSERT INTO display_names VALUES('10','102','aLiCe')")
                db.execute("INSERT INTO lines VALUES(NULL,'20','1','p3','别群',?,'s','human','listen')", (NOW,))
                for i in range(502):
                    who = b if i%3 == 2 else a
                    db.execute("INSERT INTO lines VALUES(NULL,'10',?,?,?,?,'s','human','listen')",
                               (str(i),who,'ＡbC Straße 摄影'+str(i),NOW))
                    db.execute("INSERT INTO notes VALUES(NULL,'10','s',?,?,?,? ,?,'观点','支持','','','','')",
                               (who,NOW,str(i),str(i), '摄影' if i%2 else 'STRASSE'))
                def recall():
                    out.append(memory._recall(db,'10',a,'Straße 摄影',NOW,{'501'}))
                recall()
                memory.withdraw(db,'10','500',NOW)
                memory.withdraw(db,'20','1',NOW)
                recall()
                def during(action):
                    def callback(*args):
                        result = ask(*args)
                        action()
                        return result
                    compose(callback)
                during(lambda: names.set_aliases(db,'20','101',['新名字'],'新名字'))
                self.assertEqual(out[-1]['status'], 'stale')
                during(lambda: memory.withdraw(db,'10','1',NOW))
                self.assertEqual(out[-1]['status'], 'unavailable')
                during(lambda: person.forget(db,'102','999','101',NOW))
                self.assertEqual(out[-1]['status'], 'unavailable')
                recall()
                compose()
                self.assertEqual(out[-1]['cursor'], 501)
                compose()
                self.assertEqual(out[-1]['cursor'], 503)
                compose()
                self.assertEqual(out[-1]['status'], 'empty')
                return encoded(out), snapshot(db)
        self.compare(run)

    def test_store_reopens_both_ways(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'fixture.db'
            with original(), closing(sqlite3.connect(path)) as db, db:
                live._init(db, '999')
                db.execute("INSERT INTO lines(room,mid,body,ts) VALUES('10','1','旧库',?)", (NOW,))
                before = snapshot(db)
            with closing(sqlite3.connect(path)) as db, db:
                live._init(db, '999')
                self.assertEqual(snapshot(db), before)
                db.execute("INSERT INTO lines(room,mid,body,ts) VALUES('10','2','新库',?)", (NOW,))
                after = snapshot(db)
            with original(), closing(sqlite3.connect(path)) as db, db:
                live._init(db, '999')
                self.assertEqual(snapshot(db), after)
                self.assertEqual(db.execute('PRAGMA integrity_check').fetchone(), ('ok',))

    def test_schema_change_and_account_are_rechecked(self):
        fx = test_mate_live.Worker()
        self.addCleanup(fx.doCleanups)
        fx.setUp()
        statements = []
        fx.db.set_trace_callback(statements.append)
        for _ in range(3):
            statements.clear()
            fx.add('普通闲聊')
            fx.step()
        self.assertLess(len(statements), 60)
        fx.db.execute('DROP TABLE direct_attack')
        fx.add('新内容')
        fx.step()
        self.assertEqual(fx.db.execute('SELECT * FROM direct_attack').fetchall(), [])
        with fx.db:
            fx.db.execute("UPDATE owner SET bot='998'")
        with self.assertRaisesRegex(ValueError, 'separate store'):
            engine.ingest_engine(fx.live.mate, '10')

    def test_word_scores_and_name_batches(self):
        for value in ('', 'A_a👋中秋', 'ⅠＳＴＲＡẞＥ e\u0301', 'x'*799+'甲乙', '⅝\u030a'):
            for query in ('甲乙', 'A_A', 'ABCdefghijklmnopqrst'):
                self.assertEqual(old.norm(value), turns.norm(value))
                self.assertEqual(len(old.overlap(value) & old.overlap(query)),
                                 turns.overlap_count(value, turns.overlap(query)))
        with closing(sqlite3.connect(':memory:')) as db:
            memory.init(db, '999')
            roster = [str(i) for i in range(501)]
            db.executemany("INSERT INTO aliases VALUES(?,?,?,?, 'seed',?)", [
                ('10','0','z','乙',NOW), ('10','0','a','甲',NOW), ('20','0','Ａ','丙',NOW),
                ('10','500','旧名','旧名',NOW)])
            names._fix_table(db)
            db.execute("INSERT INTO name_fixes VALUES('500','旧名','旧名','新名','',1)")
            expected = {uid:(names.call(db,'10',uid), old.known(db,uid)) for uid in roster}
            self.assertEqual(expected, names.roster_names(db,'10',roster,''))

    def test_retention_ties_expiry_and_links(self):
        def run():
            with closing(sqlite3.connect(':memory:')) as db:
                memory.init(db, '999')
                db.executemany("INSERT INTO lines VALUES(NULL,'10',?,'p1','',?,'s','human','listen')",
                               ((str(i),NOW) for i in range(30001)))
                db.executemany("INSERT INTO notes(room,mid,ts) VALUES('10',?,?)",
                               ((str(i),NOW) for i in range(4001)))
                for room in ('10','20'):
                    db.execute("INSERT INTO line_links VALUES(?,'0','','[]')", (room,))
                    db.execute("INSERT INTO lines(room,mid,ts) VALUES(?,'old',0)", (room,))
                for now in (NOW,NOW+3599,NOW+3600,NOW-1):
                    for room in ('10','20'):
                        memory.cleanup(db,room,now)
                return encoded(db.total_changes), snapshot(db)
        self.compare(run)

    def test_cleanup_takes_the_links_with_the_lines(self):
        with closing(sqlite3.connect(':memory:')) as db:
            memory.init(db, '999')
            db.execute("INSERT INTO lines(room,mid,ts) VALUES('10','old',0),('10','keep',?)", (NOW,))
            db.execute("INSERT INTO line_links VALUES('10','old','','[]'),('10','keep','','[]')")
            memory.cleanup(db, '10', NOW)
            self.assertEqual(db.execute('SELECT mid FROM lines').fetchall(), [('keep',)])
            self.assertEqual(db.execute('SELECT mid FROM line_links').fetchall(), [('keep',)])

    def test_compose_query_budget(self):
        with closing(sqlite3.connect(':memory:')) as db:
            memory.init(db,'999')
            peers = [memory.handle(db,'10',str(i)) for i in range(200)]
            db.executemany("INSERT INTO lines VALUES(NULL,'10',?,?,'摄影',?,'s','human','listen')",
                           ((str(i), peers[i%200], NOW) for i in range(500)))
            queries = []
            db.set_trace_callback(queries.append)
            result = cards.compose(db,'10',NOW,lambda *_: dict(people={},room={},me={}))
            self.assertEqual(result['status'], 'ok')
            self.assertLess(len(queries), 269)
