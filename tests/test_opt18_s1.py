"""Offline equivalence and measurements for the workbench's narrow reads."""
from contextlib import closing
from email.message import Message
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace as NS
from unittest import TestCase
from unittest.mock import Mock, patch
import hashlib
import json
import sqlite3
import subprocess
import time

import test_manual_controls3 as workbench
import test_private_inbox as private
from test_owner_name import use_legacy_owner as setUpModule
from luo import cards, directory, live, mate_live, memory, rhythm, studio, timeline
from platforms import native


def millis(function, count=100):
    start = time.perf_counter()
    for _ in range(count):
        function()
    return (time.perf_counter() - start) * 1000 / count


class Home(TestCase):
    def test_peek_matches_full_state_and_rendering(self):
        fx = workbench.ManualControls()
        self.addCleanup(fx.doCleanups)
        fx.setUp()
        app = fx.app
        now = int(time.time())
        self.enterContext(patch.object(studio.time, 'time', return_value=now))
        app.rooms = [workbench.ROOM, '102', '103']
        app.live.rooms = tuple(app.rooms)
        app.july = '10001'
        app.directory = directory.Directory(app.home, app.bot, app.rooms, app.july)
        app.timeline = timeline.Timeline(app)
        avatars = app.directory.base / 'avatars'
        native.private_mkdir(app.directory.base)
        native.private_mkdir(avatars)
        (avatars / hashlib.sha256(b'u:10001').hexdigest()).write_bytes(b'fixture')
        with closing(sqlite3.connect(app.path)) as db, db:
            directory.init(db)
            for room in (*app.rooms, '104'):
                owner = memory.handle(db, room, app.july)
                hidden = memory.handle(db, room, '10002')
                cards.hide(db, room, '10002', True)
                db.execute('INSERT INTO display_names VALUES(?,?,?)', (room, app.july, '主人'))
                db.execute('INSERT INTO display_names VALUES(?,?,?)', (room, '10002', '隐藏卡片的人'))
                for i in range(80):
                    db.execute('INSERT INTO lines VALUES(NULL,?,?,?,?,?,?,?,?)',
                               (room, f'old{i}', hidden, '虚构旧消息' * 30, now-3000+i, '', 'human', 'direct'))
                for i in range(9):
                    stamp = now-700+i*60
                    cause = f'c{i}'
                    speaker = owner if i % 2 else hidden
                    db.execute('INSERT INTO lines VALUES(NULL,?,?,?,?,?,?,?,?)',
                               (room, cause, speaker, '虚构触发', stamp, '', 'human', 'direct'))
                    # Two outputs per turn, including an image-only bubble.
                    for j in range(2):
                        mid = f'o{i}-{j}'
                        db.execute('INSERT INTO lines VALUES(NULL,?,?,?,?,?,?,?,?)',
                                   (room, mid, 'self', '[原图1]' if j else '虚构回复', stamp+1+j,
                                    '', 'self', 'direct'))
                        db.execute('INSERT INTO notes(room,mid,trigger) VALUES(?,?,?)',
                                   (room, mid, cause if not j else cause+'#1'))
                        if j:
                            db.execute('INSERT INTO display_media VALUES(?,?,?,?,?)', (room, mid, 0, stamp, b'fake'))
                scope = timeline.channel(room, None)
                app.timeline.rows[timeline.key(scope,'c8')] = dict(scope=scope, ts=now, deleted=True, parts=[])
                app.timeline.rows[timeline.key(scope,'o7-1')] = dict(scope=scope, ts=now, deleted=True, parts=[])
                app.timeline.put(scope, 'c7', [dict(kind='at', who=timeline.key(scope,app.july), label='@')], now)
                # A history bubble and an empty bubble must never count as a turn.
                for mid, kind, body in [('history','history','旧回复'), ('empty','direct','')]:
                    db.execute('INSERT INTO lines VALUES(NULL,?,?,?,?,?,?,?,?)',
                               (room, mid, 'self', body, now, '', 'self', kind))
        full = {r: fx.post('state', {'room': r}) for r in app.rooms}
        narrow = {r: fx.post('home-peek', {'room': r}) for r in app.rooms}
        for r in app.rooms:
            self.assertEqual(len(narrow[r]['turns']), 6)
            self.assertLess(len(studio.raw(narrow[r])), len(studio.raw(full[r])))
        self.assertNotIn('虚构旧消息',json.dumps(narrow,ensure_ascii=False))
        self.assertNotIn('104', narrow)
        # Compare against the original JavaScript selection on the real full
        # state, then render the page through its ordinary entry point.
        script = """
import assert from 'node:assert/strict';
import fs from 'node:fs';
import home, {spoken} from './web/ui-home.mjs';
import {createApp} from './web/ui-store.mjs';
const {full, narrow} = JSON.parse(fs.readFileSync(0, 'utf8'));
const fields = 'mid side kind ts cause trigger recalled body text images parts avatar name'.split(' ');
const project = line => Object.fromEntries(Object.entries(line).filter(([k]) => fields.includes(k)));
const rooms = Object.keys(full);
const reference = new Map();
for (const room of rooms) {
  const turns = spoken(room, full[room].current.lines).sort((a,b) => b.ts-a.ts);
  reference.set(room, {turns});
  const expected = turns.slice(0,6).map(({room, lines, from, ...t}) =>
    ({...t, lines: lines.map(project), ...(from ? {from: project(from)} : {})}));
  assert.deepEqual(narrow[room].turns, expected);
  assert(expected.some(t => t.from?.recalled));
  assert(expected.some(t => t.from?.avatar));
  assert(expected.some(t => t.lines.length === 2 && t.lines[1].images?.length));
}
for (const room of rooms) {
  const app = createApp({api: async (route, {room}) => {
    assert.equal(route, 'home-peek'); return narrow[room];
  }});
  app.S = full[room];
  await home.enter(app);
  const actual = String(home.view(app).body);
  app.peeks = reference;
  assert.equal(String(home.view(app).body), actual);
  assert(actual.includes('撤回了一条消息'));
}
"""
        result = subprocess.run(['node','--input-type=module','-e',script], input=studio.raw(dict(full=full,narrow=narrow)),
                                capture_output=True, cwd=Path(__file__).resolve().parents[1])
        self.assertEqual(result.returncode, 0, result.stderr.decode())
        room = app.rooms[1]
        print(f'home bytes: {len(studio.raw(full[room]))} -> {len(studio.raw(narrow[room]))}')
        for wrong, status in [('104',409),('bad',409),(123,400)]:
            self.assertEqual(fx.post('state',{'room':wrong},status),fx.post('home-peek',{'room':wrong},status))
        for route in ('state','home-peek'):
            req = studio.Handler.__new__(studio.Handler)
            req.path = '/api/'+route
            req.server = NS(studio=app,server_port=18765)
            req.connection = Mock()
            req.headers = Message()
            req.headers['Host'] = '127.0.0.1:18765'
            req.headers['Origin'] = 'http://127.0.0.1:18765'
            req.rfile = BytesIO()
            req.send = Mock()
            req.do_POST()
            self.assertEqual(req.send.call_args.kwargs['code'],403)
            self.assertEqual(req.send.call_args.args[0],{'error':'请重新打开工作台'})


class Private(TestCase):
    def test_summary_and_detail_match_per_contact_reads(self):
        fx = private.TestInbox()
        self.addCleanup(fx.doCleanups)
        fx.setUp()
        box, now = fx.inbox, fx.now
        fx.familiarity(('10',private.A,.9),('20',private.A,.8),('10',private.OWNER,.01))
        with closing(sqlite3.connect(fx.studio.path)) as db, db:
            memory.init(db,private.BOT)
            cards.hide(db,'10',private.A,True)
            db.execute('UPDATE rhythm_person SET stamp=? WHERE room=? AND member=?',
                       (now-60*86400,'10',private.A))
            db.execute('INSERT INTO person_closeness VALUES(?,?,?)',(private.A,now-10,.7))
            for i in range(60):
                uid = str(20000+i)
                box._add(uid,'虚构联系人'+str(i))
                if i % 3 != 0:
                    box._legacy.add(box._key(uid))
                if i % 2 == 0:
                    db.execute('INSERT INTO rhythm_person(room,member,stamp,familiar) VALUES(?,?,?,?)',
                               ('20',uid,now-i*86400,i/60))
        with box._sql, box.db:
            for uid,status in [(private.A,'sent'),(private.OWNER,'unknown'),('20000','skipped')]:
                box.db.execute('INSERT INTO inbox(uid,mid,ts,text,status,answer,sent_at) VALUES(?,?,?,?,?,?,?)',
                               (uid,'1',now-30,'虚构消息',status,'虚构回复',now-10))
        def old_read(stamp):
            return {uid: box._closeness(uid,stamp) for uid in box.ids.values()
                    if uid != str(fx.studio.july) and (uid in (private.A,private.OWNER,'20000') or box._key(uid) in box._legacy)}
        with patch.object(box,'_closeness_many',side_effect=old_read):
            old = box.summary()
            before = millis(box.summary,20)
        with patch.object(private.mod.storage,'connect',wraps=private.mod.storage.connect) as connect:
            new = box.summary()
            self.assertEqual(connect.call_count,1)
        self.assertEqual(old,new)
        self.assertEqual(next(c for c in new['contacts'] if box.ids[c['id']]==private.A)['mood'],'很熟')
        self.assertEqual(next(c for c in new['contacts'] if box.ids[c['id']]==private.B)['mood'],'初次接触')
        for contact in old['contacts']:
            with patch.object(box,'_closeness',wraps=box._closeness) as single, patch.object(box,'_closeness_many') as many:
                found = box.detail(contact['id'])
                self.assertEqual(found['contact'],contact)
                self.assertEqual(found['memories'][0]['text'],contact['mood'])
                many.assert_not_called()
                if contact['is_july']:
                    single.assert_not_called()
                else:
                    single.assert_called_once_with(box.ids[contact['id']],now)
        for token,uid in box.ids.items():
            if uid=='20003':
                with self.assertRaisesRegex(ValueError,'联系人不可用'):
                    box.detail(token)
        print(f'private summary ms: {before:.3f} -> {millis(box.summary,20):.3f}')


class Sql(TestCase):
    def test_prior_direct_receipt_uses_partial_index(self):
        db = sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        live._init(db,'999')
        db.execute('DROP INDEX ix_direct_peer')
        rows = [('10',str(i),'p1' if i % 20 == 0 else 'p2','虚构消息',i,'','human',
                 'direct' if i % 20 == 0 else 'chat') for i in range(30000)]
        db.executemany('INSERT INTO lines(room,mid,speaker,body,ts,strand,side,kind) VALUES(?,?,?,?,?,?,?,?)',rows)
        db.executemany('INSERT INTO live_turns(room,mid,ts,status,reason) VALUES(?,?,?,?,?)',
                       [('10','20',20,'failed','timeout'),('10','40',40,'skipped','budget'),
                        ('10','60',60,'silent','away'),('20','30002',30002,'failed','expired')])
        db.execute("INSERT INTO lines(room,mid,speaker,body,ts,strand,side,kind) VALUES('20','30002','p1','',30002,'','human','poke')")
        # This is the exact statement currently used by MateLive._diary.
        query = """SELECT t.status,t.reason FROM lines l JOIN live_turns t USING(room,mid)
            WHERE l.room=? AND l.speaker=? AND l.kind IN ('direct','poke') AND l.mid<>?
            ORDER BY l.seq DESC LIMIT 1"""
        args = [('10','p1','60'),('10','p1','0'),('10','missing','0'),('20','p1','0')]
        def result():return [memory.first(db,query,*a) for a in args]
        mate = NS(db=db,last_tool={},app=NS())
        def diary():return [mate_live.MateLive._diary(mate,NS(room=r,peer=p,mid=m),30003) for r,p,m in args]
        old, old_diary = result(), diary()
        before = millis(diary)
        memory.init(db,'999')
        self.assertEqual(result(),old)
        self.assertEqual(diary(),old_diary)
        self.assertEqual(old_diary,['上次对方叫你没回，因为额度用完了','上次对方叫你没回，因为当时不在','','上次对方叫你没回，因为消息过期了'])
        plan = db.execute('EXPLAIN QUERY PLAN '+query,args[0]).fetchall()
        self.assertTrue(any('ix_direct_peer' in row[3] for row in plan),plan)
        self.assertFalse(any('TEMP B-TREE' in row[3] for row in plan),plan)
        print(f'prior diary ms (4 requests): {before:.3f} -> {millis(diary):.3f}; {plan}')

    def test_feeling_matches_single_person_reads(self):
        db = sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        now = 1797900000
        rhythm._schema(db)
        db.executemany('INSERT INTO rhythm_person(room,member,stamp,familiar,joy,heat,signal,style) VALUES(?,?,?,?,?,?,?,?)',
                       [(str(i%3),str(i),now-i*11,.6,(i%10)/10,(i%8)/10,
                         ('tease','warmth','apology','boundary','disagreement','neutral')[i%6],
                         'plain' if i%5==0 else 'auto') for i in range(900)])
        db.execute('INSERT INTO rhythm_person(room,member) VALUES(?,?)',('0','unstamped'))
        db.execute('INSERT INTO rhythm_person(room,member,stamp,heat) VALUES(?,?,?,?)',('0','future',now+1,1))
        db.execute('INSERT INTO rhythm_mood VALUES(1,?,?)',(now,-.12))
        def legacy(rooms, at):
            rhythm._schema(db)
            best = (0,0,'')
            for room,user,stamp in db.execute('SELECT room,member,stamp FROM rhythm_person WHERE stamp>? AND stamp<=?',(at-10800,at)).fetchall():
                if room not in rooms:continue
                _, _, joy, heat, signal, _, style = rhythm._person(db,room,user,at)
                rank, kind = ((6, 'angry') if heat >= .7 else (5, 'upset') if heat >= .18
                              else (3, 'touched') if signal in ('apology', 'boundary')
                              else (2, 'serious') if signal == 'disagreement'
                              else (4, 'amused') if signal == 'tease' and style != 'plain'
                              else (4, 'happy') if signal and joy >= .24 else (0, ''))
                best = max(best,(rank,stamp,kind))
            ambient = rhythm._mood(db,at)[1]
            return dict(kind=best[2],mood='low' if ambient<=-.09 else 'bright' if ambient>=.07 else '')
        for rooms in [(),('0',),('0','1'),('0','1','2')]:
            for delta in (0,1,1799,1800,2700,5400,10800,14400):
                self.assertEqual(rhythm.feeling(db,rooms,now+delta),legacy(rooms,now+delta))
        statements=[]
        db.set_trace_callback(statements.append)
        rhythm.feeling(db,('0','1','2'),now)
        db.set_trace_callback(None)
        self.assertEqual(sum('FROM rhythm_person' in s for s in statements),1)
        print(f'feeling ms: {millis(lambda:legacy(("0","1","2"),now),30):.3f} -> '
              f'{millis(lambda:rhythm.feeling(db,("0","1","2"),now),30):.3f}')
