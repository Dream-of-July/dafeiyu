"""Workbench contracts using disposable stores and the in-memory HTTP handler."""
from contextlib import closing
from email.message import Message
import json
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import time
from tempfile import TemporaryDirectory
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch

import test_manual_controls3 as fixture
from luo import __version__, cards, controls, directory, memory, rhythm, studio, timeline

ROOT = Path(__file__).resolve().parents[1]
ROOM = fixture.ROOM


class Workbench(unittest.TestCase):
    def setUp(self):
        fx = fixture.ManualControls()
        self.addCleanup(fx.doCleanups)
        fx.setUp()
        self.app, self.post = fx.app, fx.post
        self.enterContext(patch.object(studio.liveconfig, 'exists_unchanged', return_value=True))
        self.app.live.revoke = Mock()
        self.app.forge.invalidate = Mock()

    def save(self, values, status=200, **extra):
        return self.post('controls', dict(version=controls.version(self.app.controls),
                                          controls=values, **extra), status)

    def test_the_page_names_the_public_version(self):
        self.assertEqual(self.app.state('')['version'], __version__)
        self.assertEqual(self.app.health()['version'], '1.0')  # The installer compares this one with its releases.

    def test_feeling_is_recent_strongest_and_nameless(self):
        db, now = sqlite3.connect(':memory:'), 1_797_900_000
        self.addCleanup(db.close)
        look = lambda later=0, rooms=(ROOM,): rhythm.feeling(db, rooms, now + later)
        self.assertEqual(look(), dict(kind='', mood=''))
        rhythm.interact(db, ROOM, 'one', now, 'warmth')
        self.assertEqual(look(), dict(kind='happy', mood='bright'))
        self.assertEqual(look(rooms=()), dict(kind='', mood='bright'))
        rhythm.interact(db, ROOM, 'two', now + 1, 'tease')
        self.assertEqual(look(1), dict(kind='amused', mood='bright'))
        rhythm.interact(db, ROOM, 'three', now + 2, 'insult')
        self.assertEqual(look(2)['kind'], 'upset')
        rhythm.interact(db, ROOM, 'three', now + 3, 'insult')
        self.assertEqual(look(3), dict(kind='angry', mood='low'))
        self.assertEqual(look(5400)['kind'], 'upset')
        self.assertEqual(look(4 * 3600), dict(kind='', mood=''))
        self.assertEqual(set(self.app.state('')['feeling']), {'kind', 'mood'})

    def test_partial_full_stale_and_invalid(self):
        old = controls.version(self.app.controls)
        self.save(dict(collect=False, stickers='quiet'))
        self.save(dict(lookup='local'))
        self.post('controls', dict(version=old, controls=dict(tone=False)), 409)
        for bad in (dict(typo=True), dict(collect=0), dict(stickers='none'), dict(openaiSlot='0'*32)):
            self.save(bad, 400)
        self.save(dict(controls.visible(self.app.controls), review=False))
        saved = controls.load(self.app.home)
        self.assertEqual((saved['collect'], saved['stickers'], saved['lookup'], saved['review']),
                         (False, 'quiet', 'local', False))
        self.save(dict(mate=False), 400)
        self.assertIs(controls.load(self.app.home)['mate'], True)

    def test_busy_and_revoke_only_on_change(self):
        app = self.app
        with app.meter_gate:
            self.save(dict(controls.visible(app.controls), casual=False, stickers='normal'))
            self.save(dict(writer=False, review=False, recipes=False))
            app.live.revoke.assert_not_called()
            app.forge.invalidate.assert_not_called()
            for i, patch_data in enumerate((dict(lookup='off'), dict(background=False),
                                            dict(moderateRecall=False)), 1):
                self.save(patch_data)
                self.save(patch_data)
                self.assertEqual(app.live.revoke.call_count, i)
                self.assertEqual(app.forge.invalidate.call_count, i)
            for change in (dict(route='subscription'), dict(apiStyle='responses'), dict(apiModel='gpt-6'),
                           dict(apiProvider='anthropic'), dict(retry=False), dict(cooldown=60)):
                self.assertEqual(self.save(change, 409)['error'], '模型正在使用，稍后再保存。')
        with app.meter_gate.background:  # one call of any kind is enough
            self.save(dict(route='subscription'), 409)
        self.save(dict(route='subscription'))
        self.assertEqual(app.live.revoke.call_count, 4)

    def test_settings_limits_and_legacy(self):
        s = self.app.settings
        self.post('settings', dict(patch=dict(join=20, followSeconds=320, share=True, daily=s['daily']+1)))
        self.assertEqual(self.app.settings['followSeconds'], 320)
        self.app.live.revoke.assert_not_called()
        key = next(k for k,v in s['moderation'].items() if v>1)
        for i, edit in enumerate((dict(auto=False), dict(moderation={key:1}), dict(privateDailyLimit=False),
                                  dict(privatePerPersonDaily=1), dict(daily=0), dict(tokens=0)), 1):
            self.post('settings', dict(patch=edit))
            self.post('settings', dict(patch=edit))
            self.assertEqual(self.app.live.revoke.call_count, i)
        self.app.forge.invalidate.assert_called_once()
        self.post('settings', dict(patch=dict(auto=True, tokens=5)))
        self.assertEqual(self.app.live.revoke.call_count, 6)

    def test_history_and_reset(self):
        now = 1766448000
        with patch.object(studio.time, 'time', return_value=now):
            for task, cost in [('群聊',1), ('私聊',2), ('群聊写稿',3), ('整理印象',4), ('其他',5)]:
                self.app.meter.execute('INSERT INTO ops VALUES(?,?,?,?,?,?,?)', (now,'x',task,'ok',0,0,cost))
            self.app.meter.execute('INSERT INTO ops VALUES(?,?,?,?,?,?,?)', (now-1,'x','群聊','ok',0,0,10))
            self.app.meter.commit()
            out = self.post('usage-history', dict(days=3))
            # These rows were written before dollars were recorded, so no amount is invented for them.
            old = dict(usd=None, usd_chat=None, usd_notes=None, usd_other=None, cached=None, cacheable=None)
            self.assertEqual(out, dict(resets_hour_utc=0, days=[
                dict(day='2025-12-21', calls=0, tokens=0, chat=0, notes=0, other=0, unpriced=None, **old),
                dict(day='2025-12-22', calls=1, tokens=10, chat=10, notes=0, other=0, unpriced=10, **old),
                dict(day='2025-12-23', calls=5, tokens=15, chat=6, notes=4, other=5, unpriced=15, **old)]))
            # Recording began part way through today: 300 input tokens before it, then 200 read back out of 250.
            for prompt, cached in ((300,0), (200,200), (50,0)):
                studio.record_op(self.app.meter, now, 'x', '群聊', 'ok', prompt, 0, 0, cached)
            days = self.post('usage-history', dict(days=3))['days']
            self.assertEqual([(d['cached'], d['cacheable']) for d in days], [(None, None), (None, None), (200, 250)])
            for days in (0,31,True,'3'):
                self.post('usage-history', dict(days=days), 400)
            for amount,spent in ((92,92),(93,0),(0,93)):
                usage = dict(calls=amount, daily_calls=100, charged_tokens=spent, daily_tokens=100)
                with patch.object(studio.Pool, 'usage', return_value=usage):
                    state = self.post('state')['usage']
                    self.assertEqual(state['resets_at'], now+86400)
                    self.assertIs(state['quiet'], max(amount,spent)>92)

    def test_looks_and_trigger(self):
        with closing(sqlite3.connect(self.app.path)) as db, db:
            db.executemany('INSERT INTO lookup_log VALUES(?,?,?,?)',
                [(ROOM,str(i),i,'["看了 · 没说"]') for i in range(61)] + [
                 (ROOM,'action',62,'["有人叫她 · 贴了「赞」"]'), (ROOM,'answer',63,'["有人叫她 · 说了"]'),
                 (ROOM,'bad',64,'{'), (ROOM,'bad2',65,'{}'), ('else','other',66,'[]')])
            db.execute("INSERT INTO lines VALUES(NULL,?,'bad','p1','合成',60,'bad','human','direct')",(ROOM,))
            db.execute("INSERT INTO lines VALUES(NULL,?,'out','self','合成',63,'answer','self','direct')",(ROOM,))
            db.execute("INSERT INTO notes(room,mid,trigger) VALUES(?,'out','answer#1')",(ROOM,))
        current = self.post('state')['current']
        self.assertEqual(len(current['looks']), 60)
        self.assertEqual(current['looks'][0], dict(mid='answer',ts=63,said=True,notes=['有人叫她 · 说了']))
        self.assertEqual([r['said'] for r in current['looks'][1:3]], [True,False])
        self.assertEqual(current['lines'][-1]['trigger'], 'answer#1')
        self.assertEqual(current['lines'][-1]['cause'], 'answer')

    def test_people_scoped_opaque_search(self):
        app = self.app
        app.rooms = [ROOM,'extra']
        app.directory = directory.Directory(app.home, fixture.BOT, app.rooms, 'owner')
        with closing(sqlite3.connect(app.path)) as db, db:
            directory.init(db)
            rhythm._schema(db)
            db.executemany('INSERT INTO rhythm_person(room,member,stamp,familiar) VALUES(?,?,?,?)',
                           [(ROOM,'fixture-a',int(time.time()),.425), ('extra','fixture-a',int(time.time()),.9)])
            for i,room in enumerate((ROOM,'extra','outside')):
                uid = 'fixture-'+chr(97+i)
                memory.handle(db,room,uid)
                cards.edit(db,room,uid,dict(into=['折纸'], note='卡片'+chr(65+i)),now=100+i)
            cards.edit(db,ROOM,'hidden',dict(note='隐藏'),now=105)
            cards.hide(db,ROOM,'hidden',True)
        queries = []
        app.live.reader.set_trace_callback(queries.append)
        try:
            people = self.post('people')
        finally:
            app.live.reader.set_trace_callback(None)
        self.assertEqual(sum('FROM rhythm_person' in sql for sql in queries), 1)
        self.assertEqual([r['room'] for r in people], ['extra',ROOM])
        self.assertNotIn('fixture-',json.dumps(people))
        row = people[1]
        member = self.post('member',dict(speaker=row['speaker']))
        self.assertEqual(member['affinity'], dict(score=42,label='常聊'))
        self.assertEqual(row['affection'], member['affinity']['score'])
        self.assertIsNone(people[0]['affection'])
        self.assertEqual(row['avatar'], member['avatar'] or None)
        self.assertEqual(self.post('people',dict(q='卡片A')), [row])
        self.post('people',dict(q='字'*21),400)
        with closing(sqlite3.connect(app.path)) as db, db:
            db.executemany('INSERT INTO people_cards(room,uid,note,updated) VALUES(?,?,?,?)',
                           [(ROOM,'synthetic-'+str(i),'合成',200+i) for i in range(201)])
        limited = self.post('people')
        self.assertEqual(len(limited),200)
        self.assertEqual([limited[0]['updated'],limited[-1]['updated']], [400,201])
        self.assertIsNone(limited[0]['speaker'])
        with patch.object(studio.liveconfig,'exists_unchanged',return_value=False):
            self.post('people',status=403)

    def test_one_state_reads_the_people_of_the_open_group_once(self):
        app = self.app
        app.directory = directory.Directory(app.home, fixture.BOT, app.rooms, 'owner')
        app.timeline = timeline.Timeline(app)
        with closing(sqlite3.connect(app.path)) as db, db:
            directory.init(db)
            who = memory.handle(db,ROOM,'fixture-a')
            db.execute("INSERT INTO display_names VALUES(?,?,'阿澄')",(ROOM,'fixture-a'))
            db.execute("INSERT INTO lines VALUES(NULL,?,'m1',?,'合成',60,'','human','direct')",(ROOM,who))
        real, group = app.directory._people, app.timeline.group
        with patch.object(app.directory,'_people',side_effect=real) as people:
            state = app.state(ROOM)
        self.assertEqual(people.call_count, 1)
        self.assertEqual(state['current']['lines'][-1]['name'], '阿澄')
        # The same names reach the timeline as when it reads them itself.
        seen = []
        with patch.object(app.timeline,'enrich',side_effect=lambda scope,lines,names,private: seen.append(names)):
            group(ROOM,dict(lines=[]),app.live.reader)
            group(ROOM,dict(lines=[]),app.live.reader,app.directory._people(app.live.reader,ROOM))
        self.assertEqual(seen[0], seen[1])
        self.assertIn('阿澄', seen[0].values())

    def test_static_allowlist(self):
        web = self.app.home/'web'
        web.mkdir()
        for name in ('ui-a1-b.mjs','ui-a.css','plan.mjs','profile_gateway.mjs','ui-A.mjs','app.js'):
            (web/name).write_bytes(b'fixture')
        (web/'ui-link.mjs').symlink_to(web/'plan.mjs')
        (web/'ui-dir.css').mkdir()
        with patch.object(studio,'ROOT',self.app.home):
            for path in ('app.js','ui-a1-b.mjs','ui-a.css','plan.mjs','profile_gateway.mjs','ui-A.mjs',
                         'ui-link.mjs','ui-dir.css','ui-none.mjs','ui-a.css?','ui-../x.css','a/ui-a.css'):
                req = studio.Handler.__new__(studio.Handler)
                req.server = NS(studio=self.app,server_port=12345)
                req.headers = Message()
                req.headers['Host'] = '127.0.0.1:12345'
                req.connection, req.send, req.path = Mock(), Mock(), '/'+path
                req.do_GET()
                if path in ('app.js','ui-a1-b.mjs','ui-a.css'):
                    req.send.assert_called_once_with(b'fixture','text/css' if path.endswith('.css') else 'text/javascript')
                else:
                    self.assertEqual(req.send.call_args.kwargs['code'],404,path)

    @unittest.skipUnless((ROOT/'scripts').is_dir(), 'preview is not shipped')
    def test_preview(self):
        from scripts import ui_preview
        files = ui_preview.assets().keys()
        self.assertNotIn('/plan.mjs', files)
        self.assertNotIn('/profile_gateway.mjs', files)


class Release(unittest.TestCase):
    @unittest.skipIf(sys.platform == 'win32', 'Packages a release with mac/manager.py')
    def test_imports_without_scripts(self):
        from mac import manager
        with TemporaryDirectory() as folder:
            dest = Path(folder)
            for rel in manager.contents(ROOT):
                (dest/rel).parent.mkdir(exist_ok=True, parents=True)
                shutil.copyfile(ROOT/rel, dest/rel)
            self.assertFalse((dest/'scripts').exists())
            subprocess.run([sys.executable,'-IB','-c',
                "import sys; sys.path[:0]=['tests','.']; import test_attention, test_capability_check, "
                "test_scene, test_cards, test_tone, test_writer"], cwd=dest, check=True)
            self.assertTrue((dest/'tests/check_ui_routes.mjs').is_file())
            self.assertFalse((dest/'tests/test_ui_routes.mjs').exists())
