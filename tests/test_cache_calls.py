"""Offline provider shapes and the private, backwards-compatible call ledger."""
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace as NS
import unittest
from unittest.mock import MagicMock, patch

from luo import anthropic, api_profiles, billing, mate, mate_private, mate_thread, model, studio
from test_cache_hits import photo

TAIL = '\n\n临时提示'
ENV = dict(LUO_BASE_URL=billing.GATEWAY, LUO_MODEL='gpt-6.1-terra', LUO_MAX_OUTPUT='1536',
           LUO_ALLOW_REMOTE='1', LUO_INLINE_IMAGES='1', ANTHROPIC_API_KEY='synthetic')


class Calls(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(':memory:')
        self.addCleanup(self.db.close)
        self.thread = mate_thread.Thread(parts=('【这个群】船\n\n【群聊】\n甲', '乙🐟'), reason='cold',
                                         media=((), (('1', 1, photo(1, True)),)))

    def test_separate_and_size(self):
        for cls in (mate_thread.Thread, mate_private._Thread):
            thread = cls(parts=self.thread.parts, media=self.thread.media)
            sent = mate.request(thread, TAIL)
            self.assertEqual(sent.parts, thread.parts)
            self.assertEqual(sent.text, ''.join(thread.parts))
            self.assertEqual(sent.reminder, TAIL)
            m = model.Model(self.db, env=ENV)
            _, raw, cost = m._request('s', sent, thread.images)
            self.assertEqual(json.loads(raw)['reminder'], TAIL)
            self.assertNotIn(TAIL, str(json.loads(raw)['messages']))
            self.assertEqual(cost, m._request('s', thread.payload, thread.images)[2]+len(TAIL.encode()))
            with self.assertRaisesRegex(model.ModelError, 'input_too_large'):
                m._request('s', mate.request(thread, '云'*22000), [])

    def test_legacy_bytes(self):
        thread = self.thread
        sent = mate.request(thread, TAIL)
        old = thread.payload
        old.parts = (*old.parts[:-1], old.parts[-1]+TAIL)
        old.text += TAIL
        for base in ('https://api.deepseek.com/v1', 'https://example.org/v1'):
            direct = model.Model(self.db, env=dict(ENV, LUO_BASE_URL=base))
            self.assertEqual(direct._request('s', sent, thread.images), direct._request('s', old, thread.images))
        for style in ('chat', 'responses', 'messages'):
            route = dict(model='gpt-6.2-sol', style=style, id='a'*32, base='https://example.org/v1')
            paid = api_profiles.PaidModel(NS(meter=self.db), ENV, selection=(route,'fake'))
            def wire(payload):
                raw = paid._request('s', payload, thread.images)[1]
                return model._encode(api_profiles._paid_request(json.loads(raw), route))
            self.assertEqual(wire(sent), wire(old), route)

    def test_openai_keeps_the_conversation_whole(self):
        """The cache ends with the last user message, and a developer message after it is not stored."""
        direct = model.Model(self.db, env=dict(ENV, LUO_BASE_URL='https://api.openai.com/v1'))
        def wires(thread, tail):
            args = 's', mate.request(thread, tail), thread.images
            yield json.loads(direct._request(*args)[1])['messages']
            for style, key in (('chat','messages'), ('responses','input')):
                route = dict(model='gpt-6.2-sol', style=style)
                paid = api_profiles.PaidModel(NS(meter=self.db), ENV, selection=(route,'fake'))
                body = api_profiles._paid_request(json.loads(paid._request(*args)[1]), route)
                self.assertFalse({'reminder','reminder_at'} & body.keys())
                yield body[key]
        t = self.thread
        nxt = mate_thread.Thread(parts=(*t.parts, '丙'), media=(*t.media, ()))
        for told, plain, later in zip(wires(t,TAIL), wires(t,''), wires(nxt,'')):
            self.assertEqual(told, [*plain, dict(role='developer', content=TAIL)])
            self.assertEqual(later[:len(plain)], plain)

    def test_claude_marks_and_prefix(self):
        route = dict(model='claude-sonnet-5-5', style='messages')
        paid = api_profiles.PaidModel(NS(meter=self.db), ENV, selection=(route,'fake'))
        direct = anthropic.ClaudeModel(self.db, env=ENV)
        def wires(thread, tail):
            args = 's', mate.request(thread, tail), thread.images
            yield json.loads(direct._request(*args)[0])
            yield api_profiles._paid_request(json.loads(paid._request(*args)[1]), route)
        t = self.thread
        nxt = mate_thread.Thread(parts=(*t.parts, '丙'), media=(*t.media, ()))
        for a,b in zip(wires(t,TAIL),wires(nxt,'')):
            before, after = [x['messages'][0]['content'] for x in (a,b)]
            self.assertEqual(before[-1], dict(type='text', text=TAIL))
            self.assertEqual(before[-2]['type'], 'image')
            self.assertIn('cache_control', before[-2])
            self.assertLessEqual(str(a).count('cache_control'),4)
            self.assertEqual([{k:v for k,v in x.items() if k!='cache_control'} for x in before[:-1]],
                             [{k:v for k,v in x.items() if k!='cache_control'} for x in after[:-1]])
        full = mate_thread.Thread(parts=(*t.parts, *('长',)*30))
        for req in wires(full,TAIL):
            blocks = req['messages'][0]['content']
            self.assertLessEqual(len(blocks),32)
            self.assertTrue(''.join(x['text'] for x in blocks).endswith(full.payload.text+TAIL))
            self.assertEqual(blocks[-1], dict(type='text', text=TAIL))
            self.assertEqual([b['text'] for b in blocks if 'cache_control' in b][-2:], ['长','长'])
            self.assertLessEqual(str(req).count('cache_control'),4)

    def test_meter(self):
        model.init_ops(self.db)
        pool = studio.Pool(NS(meter=self.db,settings=dict(daily=10,tokens=100000),
                              session=dict(lane='local',model='m',base=billing.GATEWAY)))
        for details in ({},dict(cached_tokens=0,cache_write_tokens=0),dict(cached_tokens=12,cache_write_tokens=3)):
            result = dict(route='subscription',connection='same',choices=[dict(message=dict(content='{}'))],
                          usage=dict(prompt_tokens=20,completion_tokens=1,prompt_tokens_details=details))
            with patch.object(model, '_post', return_value=result):
                pool._invoke(pool.client, '固定', mate.request(self.thread,TAIL), [])
        self.assertEqual(self.db.execute('SELECT kind,known,written,reminder,restart,connection FROM ops_cache_calls ORDER BY op').fetchall(),
                         [('main',k,w,1,'cold','same') for k,w in ((0,None),(1,0),(1,3))])
        self.assertEqual(self.db.execute('SELECT cached FROM ops_cached').fetchall(),[(12,)])

    def test_quota_without_usage_and_safe_fields(self):
        model.init_ops(self.db)
        pool = studio.Pool(NS(meter=self.db,settings=dict(daily=10,tokens=100000),
                              session=dict(lane='local',model='m',base=billing.GATEWAY)))
        conn = MagicMock(sock=None)
        response = conn.getresponse.return_value.__enter__.return_value
        response.status = 424
        response.read1.side_effect = [b'{}',b'']
        response.getheader.side_effect = {'X-Model-Connection':'other'}.get
        with patch.object(model.http.client,'HTTPConnection',return_value=conn), self.assertRaisesRegex(
                model.ModelError,'http_424'):
            pool._invoke(pool.client, '固定', model.growing(dict(task='群聊',tool_results=[])), [])
        model.record_op(self.db,int(time.time()),'local','群聊','ok',1,1,2,kind='sensitive',restart='sensitive',
                        cache_info=dict(connection='sensitive',written='sensitive'))
        self.assertEqual(self.db.execute('SELECT kind,known,written,restart,connection FROM ops_cache_calls ORDER BY op').fetchall(),
                         [('lookup_step',0,None,None,'other'),('other',0,None,None,None)])

    @unittest.skipUnless((Path(__file__).resolve().parents[1] / 'scripts').is_dir(), 'scripts/ is not shipped')
    def test_report_upgrade_and_expiry(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)/'old file #1.db'
            db = sqlite3.connect(path)
            self.addCleanup(db.close)
            db.execute('CREATE TABLE ops(ts,lane,task,outcome,prompt,completion,charged)')
            now = int(time.time())
            def old():
                db.execute("INSERT INTO ops VALUES(?,'local','群聊','ok',100,1,101)",(now,))
                db.commit()
            def report():
                before = path.read_bytes()
                out = subprocess.check_output([sys.executable,'scripts/cache_report.py',str(path),'--hours','1'],text=True)
                self.assertEqual(before,path.read_bytes())
                return out
            old()
            self.assertRegex(report(),r'other\s+1\s+100\s+100\s+0\.00%')
            model.init_ops(db)
            for ts in (now-15*86400,now):
                model.record_op(db,ts,'local','群聊','ok',200,5,205,150,kind='correction')
            old()
            self.assertEqual(db.execute('SELECT count(*) FROM ops_cache_calls').fetchone(),(1,))
            self.assertEqual(len(db.execute('SELECT * FROM ops').fetchone()),7)
            out = report()
            self.assertRegex(out,r'other\s+2\s+200\s+200\s+0\.00%')
            self.assertRegex(out,r'correction\s+1\s+200\s+50\s+75\.00%')
