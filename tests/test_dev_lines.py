"""Development calls, with synthetic credentials and loopback providers only."""
import http.client
import json
import sqlite3
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace as NS
from unittest.mock import patch

from luo import anthropic, api_profiles, controls, model, model_facts, studio

TURNS = [dict(role='user', content='开始'), dict(role='assistant', content='{}'),
         dict(role='user', content='结果')]
GATEWAY = 'http://127.0.0.1:18766/v1'
CLAUDE = 'claude-sonnet-5-5'
CHAT = dict(choices=[dict(finish_reason='stop', message=dict(content='{}'))],
            usage=dict(prompt_tokens=20, completion_tokens=5, prompt_cache_hit_tokens=3))
MESSAGES = dict(type='message', role='assistant', stop_reason='end_turn', content=[dict(type='text', text='{}')],
                usage=dict(input_tokens=10, cache_read_input_tokens=6, cache_creation_input_tokens=4, output_tokens=5))


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_POST(self):
        self.server.calls.append((self.path, self.headers, json.loads(self.rfile.read(int(self.headers['Content-Length'])))))
        status, value = self.server.reply
        self.send_response(status)
        if status == 503:
            self.send_header('X-Not-Sent', '1')
        self.end_headers()
        self.wfile.write(json.dumps(value).encode())


class Lines(unittest.TestCase):
    def setUp(self):
        db = sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        self.app = NS(meter=db, settings=dict(daily=2, tokens=10000), stop=threading.Event(), halt=threading.Event(),
                      links=NS(status=lambda: dict(available=True, subscription=False)), controls=dict(controls.DEFAULTS),
                      session=dict(lane='local', base=GATEWAY, model=controls.BASE, key='host-fixture'))
        self.pool = studio.Pool(self.app)

    def server(self):
        from pair_transport import use_pairs
        use_pairs(self)
        server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        server.calls, server.reply = [], (200, CHAT)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        threading.Thread(target=server.serve_forever, args=(.01,), daemon=True).start()
        self.base = 'http://127.0.0.1:%d/v1' % server.server_port
        return server

    def test_paid_and_subscription_spend_are_separate_but_budget_is_combined(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from luo.dev_ledger import DevLedger
        home = Path(self.enterContext(TemporaryDirectory()))
        ledger = DevLedger(home / 'ledger.json')
        ledger.charge(100, reply=NS(usd=.75, subscription=True))
        ledger.charge(100, reply=NS(usd=.5, subscription=False))
        ledger.charge(100, talk=True, reply=NS(usd=.25, subscription=True))
        ledger.charge(100, talk=True, reply=NS(usd=.1, subscription=False))
        spend = DevLedger(ledger.path).spend()
        self.assertEqual((spend['auto']['paid_usd'], spend['auto']['subscription_usd']), (.5, .75))
        self.assertEqual((spend['talk']['paid_usd'], spend['talk']['subscription_usd']), (.1, .25))
        self.assertEqual((spend['auto']['usd'], spend['auto']['left']), (1.25, .375))
        self.assertFalse(spend['subscription'])
        ledger.charge(1, reply=NS(usd=.75, subscription=True))
        self.assertEqual(ledger.remaining(), 0)

    def test_legacy_spend_keeps_mixed_amounts_and_reads_old_writer_updates(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from luo.dev_ledger import DevLedger
        home = Path(self.enterContext(TemporaryDirectory()))
        ledger = DevLedger(home / 'ledger.json', clock=lambda: 0)
        row = dict(tokens=100, calls=1, subscription=True, paid=True,
                   auto=dict(usd=.8, tokens=100, unpriced=0), talk=dict(usd=.2, tokens=0, unpriced=0))
        ledger.path.write_text(json.dumps({'days': {'1970-01-01': row}}))
        self.assertEqual((ledger.spend()['auto']['paid_usd'], ledger.spend()['talk']['paid_usd']), (.8, .2))
        # A subscription-only day can still be split exactly after an older app adds usage.
        row['paid'] = False
        row['auto']['subscription_usd'] = .5
        ledger.path.write_text(json.dumps({'days': {'1970-01-01': row}}))
        ledger.charge(10, reply=NS(usd=.1, subscription=False))
        spend = ledger.spend()['auto']
        self.assertEqual((spend['paid_usd'], spend['subscription_usd']), (.1, .8))

    def test_truncated_paid_chat_counts_provider_usage_without_delivering_content(self):
        responses = dict(status='incomplete', incomplete_details={'reason': 'max_output_tokens'},
                         usage=dict(input_tokens=30, output_tokens=5, input_tokens_details={'cached_tokens': 7}))
        chat = dict(CHAT, choices=[dict(finish_reason='length', message=dict(content='{}'))],
                    usage=dict(prompt_tokens=30, completion_tokens=5, total_tokens=35,
                               prompt_tokens_details=dict(cached_tokens=7)))
        messages = dict(MESSAGES, stop_reason='max_tokens')
        for style, result, counts in [('chat', chat, (35, 30, 5, 7)),
                                       ('responses', responses, (35, 30, 5, 7)),
                                       ('messages', messages, (25, 20, 5, 6))]:
            with self.subTest(style=style):
                client = api_profiles.PaidModel(self.app, dict(LUO_BASE_URL='http://127.0.0.1:9123/v1',
                                                            LUO_MODEL='fixture'),
                                               selection=(dict(model='fixture', style=style), 'fake-key'))
                now = {'chat': 1, 'responses': 86401, 'messages': 172801}[style]
                with patch.object(api_profiles, '_ask', return_value=result) as asked:
                    with self.assertRaisesRegex(model.ModelError, 'incomplete'):
                        client.generate('s', {}, [], now)
                asked.assert_called_once()
                usage = client.usage(now)
                self.assertEqual(tuple(usage[k] for k in ('actual_tokens', 'prompt_tokens', 'completion_tokens', 'cached_tokens')), counts)
                self.assertEqual((usage['calls'], usage['failures'], usage['charged_tokens'], usage['reserved_tokens']), (1, 1, counts[0], 0))

    def test_failed_development_receipt_charged_once(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from luo.devagent import DevAgent, DevLedger
        home = Path(self.enterContext(TemporaryDirectory()))
        dev = DevAgent(NS(home=home), generate=self.pool.develop, services={}, harness_root=home,
                       ledger=DevLedger(home / 'ledger.json'))
        response = dict(model='gpt-6.1-terra', route='openai',
                        usage=dict(prompt_tokens=1200, completion_tokens=800, total_tokens=2000))
        with patch.object(model, '_post', return_value=dict(response, choices=CHAT['choices'])):
            dev._develop('s', TURNS)
        with patch.object(model, '_post', return_value=dict(response, choices=[dict(finish_reason='content_filter')])):
            with self.assertRaisesRegex(model.ModelError, 'incomplete'):
                dev._develop('s', TURNS)
        self.assertEqual(dev.ledger.usage()['calls'], 2)
        auto = dev.ledger.spend()['auto']
        self.assertEqual((auto['tokens'], auto['usd'], auto['unpriced']), (4000, .0104, 0))
        with patch.object(model, '_post', return_value=dict(response, route='subscription', choices=[])):
            with self.assertRaisesRegex(model.ModelError, 'invalid_output') as raised:
                dev._develop('s', TURNS, talk=True)
        self.assertTrue(raised.exception.receipt.subscription)
        self.assertEqual(dev.ledger.spend()['talk']['tokens'], 2000)
        with patch.object(model, '_post', return_value=dict(response, usage=dict(total_tokens=0), choices=[])):
            with self.assertRaisesRegex(model.ModelError, 'invalid_output'):
                dev._develop('s', TURNS)
        self.assertEqual(dev.ledger.spend()['auto']['tokens'], 4000)
        with patch.object(model, '_post', return_value=dict(choices=[])):
            with self.assertRaisesRegex(model.ModelError, 'invalid_output'):
                dev._develop('s', TURNS)
        self.assertEqual(dev.ledger.usage()['calls'], 5)
        self.assertEqual(dev.ledger.spend()['auto']['unpriced'], model.development_estimate('s', TURNS, ''))

    def test_direct_failed_development_receipt(self):
        self.app.home, self.app.without_node = object(), True
        self.app.controls.update(apiProvider='openai', route='api')
        pool = studio.Pool(self.app)
        with patch.object(controls, '_credential', return_value='fixture-key'), \
                patch.object(model, '_post', return_value=dict(MESSAGES, stop_reason='refusal')):
            with self.assertRaisesRegex(model.ModelError, 'incomplete') as raised:
                pool.develop('s', TURNS, line=dict(route='anthropic', model='claude-opus-5-5'))
        receipt = raised.exception.receipt
        self.assertEqual((receipt.route, receipt[1], receipt.cached, receipt.cache_write), ('anthropic', 25, 6, 4))

    def test_an_empty_answer_does_not_spoil_the_next_call(self):
        server = self.server()
        self.app.session.update(base=self.base)
        pool = studio.Pool(self.app)
        turns = [TURNS[0], dict(role='assistant', content=''), TURNS[2]]
        pool.develop('系统', turns)
        self.assertEqual([m['content'] for m in server.calls[-1][2]['messages'][1:]], ['开始', '（空）', '结果'])

    def test_dated_names_keep_their_price(self):
        plain = model_facts.cost('gpt-6.1-terra', 100000, 0, 0, 1000)
        self.assertTrue(plain)
        for name in ('gpt-6.1-terra-2026-12-01', 'gpt-6.1-terra-20261201'):
            self.assertEqual(model_facts.cost(name, 100000, 0, 0, 1000), plain)
        self.assertIsNone(model_facts.cost('gpt-6.1-terra-other', 100000, 0, 0, 1000))
        entry = dict(pricing=dict(prompt=2, input_cache_read=1, completion=4))
        server = self.server()
        self.app.session.update(base=self.base, model='own')
        server.reply = 200, dict(CHAT, model='own-2026-12-01')
        client = studio.Pool(self.app).client
        asked = client.model
        reply = model.complete(client, '系统', TURNS, lookup=lambda r, p, n: entry if n == asked else None)
        self.assertIsNotNone(reply.usd)

    def test_a_price_only_the_catalog_knows_is_read_once(self):
        found = {('profile', 'p', 'special'): dict(pricing=dict(prompt=2, completion=4))}
        def read(old):
            return dict(old, until=time.monotonic()+600, entries=found)
        with patch.object(self.pool, '_dev_catalog', side_effect=read) as catalog:
            self.assertIsNone(self.pool._dev_price('openai', None, 'gpt-6.1-terra'))
            self.pool.dev_line_facts(dict(route='openai', model='gpt-9'))  # asked with the lock held
            catalog.assert_not_called()
            for _ in range(2):
                self.assertEqual(self.pool._dev_price('profile', 'p', 'special'), found['profile', 'p', 'special'])
            catalog.assert_called_once()

    def test_reading_the_catalog_leaves_the_page_usable(self):
        held = []
        app = NS(mutex=threading.Lock())
        app.action = lambda route, p: held.append((route, app.mutex.locked()))
        handler = studio.Handler.__new__(studio.Handler)
        handler.server = NS(studio=app)
        handler._action('ws-chat-lines', {})
        handler._action('ws-chat-line', dict(id='x', line=dict(route='openai', model='m')))
        handler._action('ws-chat-send', dict(text='x', line=None))
        self.assertEqual(held, [('ws-chat-lines', False), ('ws-chat-lines', False), ('ws-chat-line', True), ('ws-chat-send', True)])

    def test_chat_frozen_requests(self):
        env = dict(LUO_BASE_URL='http://127.0.0.1:9123/v1', LUO_MODEL='m', LUO_ALLOW_REMOTE='1',
                   ANTHROPIC_API_KEY='fixture')
        plain = model.Model(self.app.meter, env=env)._request('s', {'x':'y'}, [])[1]
        claude = anthropic.ClaudeModel(self.app.meter, env=env)._request('s', {'x':'y'}, [])[0]
        self.assertEqual(plain, rb'{"model":"m","messages":[{"role":"system","content":"s"},{"role":"user","content":"{\"x\":\"y\"}"}],"response_format":{"type":"json_object"},"max_tokens":768,"stream":false}')
        self.assertEqual(claude, rb'{"model":"claude-sonnet-5-5","max_tokens":768,"stream":false,"output_config":{"effort":"medium"},"system":[{"type":"text","text":"s","cache_control":{"type":"ephemeral","ttl":"1h"}}],"messages":[{"role":"user","content":"{\"x\":\"y\"}"}]}')
        converted = api_profiles._paid_request(json.loads(plain), dict(model='m', style='responses'))
        self.assertEqual(model._encode(converted), r'{"model":"m","input":[{"role":"developer","content":[{"type":"input_text","text":"s"}]},{"role":"user","content":[{"type":"input_text","text":"请按给定字段返回一个 JSON 对象，不使用代码块。下文是需要处理的数据。"},{"type":"input_text","text":"{\"x\":\"y\"}"}]}],"store":false,"stream":false,"max_output_tokens":768,"text":{"format":{"type":"json_object"}},"prompt_cache_key":"luo-f785c3ce1d580c8f22c1db8a14cf1268"}'.encode())

    def test_gateway_selection_and_backup(self):
        line = dict(route='openai', model='gpt-5-mini')
        with patch.object(model, '_post', side_effect=[model.ModelError('http_424'), dict(CHAT, **line)]) as post:
            with self.assertRaisesRegex(model.ModelError, 'http_424'):
                self.pool.develop('s', TURNS, line=line)
            self.assertEqual(post.call_count, 1)
            reply = self.pool.develop('s', TURNS, max_output_tokens=90, line=line)
            body = json.loads(post.call_args.args[2])
            self.assertEqual(body['development'], dict(line=line, max_output_tokens=90))
            self.assertEqual(body['messages'][1:], TURNS)
            self.assertEqual((reply.route, reply.model, reply.subscription), ('openai', 'gpt-5-mini', False))
        with patch.object(model, '_post', side_effect=[model.ModelError('http_424'), dict(CHAT, **line)]) as post:
            self.assertEqual(self.pool.develop('s', TURNS), ('{}', 25))
            self.assertEqual(post.call_count, 2)
            self.assertIsNone(json.loads(post.call_args.args[2])['development']['line'])
        with patch.object(model, '_post') as post:
            for bad in ({}, dict(line, route='other'), dict(line, model='../bad'), dict(line, profile='b'*32)):
                with self.assertRaises(model.ModelError):
                    self.pool.develop('s', TURNS, line=bad)
            with self.assertRaises(model.ModelError):
                self.pool.develop('s', TURNS[:-1])
            post.assert_not_called()

    def test_gateway_not_configured_is_not_a_provider_failure(self):
        server = self.server()
        server.reply = 503, dict(error=dict(code='not_configured'))
        conn = http.client.HTTPConnection('127.0.0.1', server.server_port)
        with self.assertRaisesRegex(model.ModelError, '^not_configured$'):
            model._post(('http','127.0.0.1',18766,'/v1/chat/completions'), 'fixture', b'{}', 3,
                        model.DEV_RESPONSE_BYTES, connection=conn)
        self.assertEqual(server.calls[-1][1]['X-Development'], '1')

    def test_format_rejection_is_local_to_development(self):
        server = self.server()
        route = dict(base=self.base, model='fixture', id='c'*32, style='chat')
        client = api_profiles.PaidModel(self.app, dict(LUO_BASE_URL=self.base, LUO_MODEL='fixture'),
                                        selection=(route,'fake-key'))
        server.reply = 400, dict(error=dict(message='unsupported response_format'))
        with self.assertRaisesRegex(model.ModelError, 'http_400'):
            model.complete(client, 's', TURNS)
        server.reply = 200, CHAT
        client.generate('s', {}, [], 1)
        self.assertEqual(['response_format' in c[2] for c in server.calls], [True,False,True])

    def test_profile_catalog_filtering_and_expiry(self):
        app = self.app
        app.home = object()
        row = dict(id='a'*32, slot='b'*32, model='fallback', name='Demo')
        app.controls.update(apiProfiles=[row], apiProfile=row['id'], route='api')
        self.enterContext(patch.object(controls, 'configured', return_value=dict(openai=True, anthropic=False)))
        self.enterContext(patch.object(api_profiles, 'configured', return_value=True))
        rpc = self.enterContext(patch.object(app.links, 'rpc', create=True))
        rpc.side_effect = [dict(confirmed=dict(api=0), apiOther=['o3','whisper-1']),
            dict(models=['vendor/model','bad name','voice-a','text-embedding-3','image-1','omni-moderation-latest'],
                 facts={'vendor/model':dict(context_length=40960, pricing=dict(prompt='.000003',completion='.000012'))})]
        with patch.object(studio.time, 'monotonic', return_value=10) as clock:
            lines = self.pool.dev_lines()
            self.assertEqual([r['label'] for r in lines], ['fallback','o3','vendor/model'])
            self.assertEqual(lines[0]['same'], dict(route='profile', model='fallback', profile=row['id']))
            self.assertEqual((lines[-1]['context'], lines[-1]['compact_at'], lines[-1]['priced']), (40960,32768,True))
            self.assertEqual(lines[-1]['provider'], 'Demo')
            clock.return_value = 609
            self.assertEqual(self.pool.dev_lines(), lines)
            self.assertEqual(rpc.call_count, 2)
            rpc.side_effect = OSError
            clock.return_value = 611
            self.assertEqual(self.pool.dev_lines(), lines)
            self.assertEqual(rpc.call_count, 4)
            app.controls.update(apiProfiles=[], apiProfile='')
            self.assertEqual([r['label'] for r in self.pool.dev_lines()], [app.controls['apiModel']]*2)

    def test_external_local_input_bytes_and_errors(self):
        server = self.server()
        self.app.session.update(base=self.base, model='local-model')
        pool = studio.Pool(self.app)
        turns = [dict(role='user', content='x' * (4*1024**2-3))]
        reply = pool.develop('中', turns, max_output_tokens=11)
        self.assertEqual((reply, reply.cached, reply.usd), (('{}', 25), 3, None))
        self.assertEqual(server.calls[-1][2]['max_tokens'], 11)
        self.assertNotIn('development', server.calls[-1][2])
        with self.assertRaisesRegex(model.ModelError, 'input_too_large'):
            pool.develop('中x', turns)
        with self.assertRaisesRegex(model.ModelError, 'not_configured'):
            pool.develop('s', TURNS, line=dict(route='openai', model='gpt-6'))
        with self.assertRaisesRegex(model.ModelError, 'input_too_large'):
            pool.client._request('x'*65536, {}, [])
        for issue, expected in [(dict(code='context_length_exceeded'), 'context_too_large'),
                                (dict(message='prompt is too long: 201000 tokens > 200000 maximum'), 'context_too_large'),
                                (dict(message='The input token count exceeds the maximum number of tokens allowed'), 'context_too_large'),
                                (dict(message='The input token count (32000) exceeds the maximum number of tokens allowed (10000)'), 'context_too_large'),
                                (dict(message='max_tokens is too large'), 'http_400'),
                                (dict(message='bad response_format'), 'http_400')]:
            server.reply = 400, dict(error=issue)
            with self.assertRaisesRegex(model.ModelError, '^'+expected+'$'):
                pool.develop('s', TURNS)

    def test_legacy_text_and_large_system_have_the_development_limit(self):
        server = self.server()
        self.app.session.update(base=self.base)
        pool = studio.Pool(self.app)
        self.assertEqual(model.complete(pool.client, 's', 'x'*300000), ('{}',25))
        self.assertEqual(pool.develop('s'*300000, TURNS), ('{}',25))
        with self.assertRaisesRegex(model.ModelError, 'input_too_large'):
            model.complete(pool.client, 's', 'x'*(4*1024**2))
        self.assertEqual(len(server.calls), 2)

    def test_without_node_official_slot_isolated_and_direct_directory(self):
        self.app.home, self.app.without_node = object(), True
        self.app.controls.update(apiProvider='openai', route='api')
        pool = studio.Pool(self.app)
        line = dict(route='anthropic', model='claude-opus-5-5')
        with patch.object(controls, '_credential', side_effect=lambda home,c,provider,**kw: 'fixture-'+provider), \
                patch.object(model, '_post', side_effect=[dict(data=[dict(id='gpt-6')]),
                    dict(data=[dict(id=line['model'], max_input_tokens=700000)]), MESSAGES, CHAT]) as post:
            self.assertEqual(pool.dev_lines()[-1]['context'], 700000)
            result = pool.develop('s', TURNS, line=line)
            self.assertAlmostEqual(result.usd, (10*4+6*.2+4*5+5*20)/1e6)
            pool.develop('s', TURNS)
            self.assertEqual([(c.args[0][1], c.args[1]) for c in post.call_args_list],
                             [('api.'+p+'.com', 'fixture-'+p) for p in ('openai','anthropic','anthropic','openai')])
            self.assertEqual(self.app.controls['apiProvider'], 'openai')

    def test_anthropic_content_prefix_through_marker_rollover(self):
        adjacent = anthropic.development([TURNS[0], TURNS[2]])
        self.assertEqual(len(adjacent), 1)
        self.assertTrue(all('cache_control' in block for block in adjacent[0]['content']))
        before = []
        turns = TURNS[:1]
        for _ in range(6):
            converted = anthropic.development(turns)
            raw = [model._encode(dict(role=m['role'], content=[b['text'] for b in m['content']])) for m in converted]
            self.assertEqual(raw[:len(before)], before)
            self.assertEqual([i for i,m in enumerate(converted) if 'cache_control' in m['content'][-1]],
                             list(range(0,len(converted),2))[-2:])
            before = raw
            turns += TURNS[1:]

    def test_profiles_without_node(self):
        server = self.server()
        row = dict(id='a'*32, slot='b'*32, base=self.base, model='saved', name='example', format='openai', style='chat')
        self.app.controls.update(apiProfiles=[row], route='subscription')
        self.app.without_node, self.app.home = True, None
        pool = studio.Pool(self.app)
        line = dict(route='profile', profile=row['id'], model=CLAUDE)
        with patch.object(api_profiles, 'profile_key', return_value='fixture-profile'):
            for style, result in [('chat', CHAT), ('responses', dict(status='completed', output_text='{}',
                    usage=dict(input_tokens=20, output_tokens=5, input_tokens_details=dict(cached_tokens=6)))),
                    ('messages', MESSAGES)]:
                row.update(style=style, format='anthropic' if style=='messages' else 'openai')
                server.reply = 200, result
                pool.develop('s', TURNS[:1], line=line)
                reply = pool.develop('s', TURNS, line=line)
                self.assertEqual((reply.model, reply.route, reply.prompt, reply.output, reply[1]), (CLAUDE,'profile',20,5,25))
                before, after = server.calls[-2][2], server.calls[-1][2]
                headers = server.calls[-1][1]
                field = 'input' if style=='responses' else 'messages'
                self.assertEqual(model._encode(after[field][:len(before[field])]), model._encode(before[field]))
                self.assertEqual(after['model'], CLAUDE)
                if style == 'messages':
                    self.assertEqual(headers['x-api-key'], 'fixture-profile')
                    self.assertIsNone(headers.get('Authorization'))
                    self.assertEqual((reply.cached, reply.cache_write), (6,4))
                    self.assertAlmostEqual(reply.usd, (10*2+6*.1+4*2.5+5*10)/1e6)
                    self.assertEqual(json.dumps(after).count('cache_control'), 3)
                else:
                    self.assertEqual(headers['Authorization'], 'Bearer fixture-profile')
                    self.assertEqual(after[field][-3:], TURNS)
            self.assertEqual(row['model'], 'saved')
            for wrong in [dict(line, profile='c'*32), dict(route='subscription', model='gpt-6')]:
                with self.assertRaisesRegex(model.ModelError, 'not_configured'):
                    pool.develop('s', TURNS, line=wrong)
        self.assertEqual(len(server.calls), 6)

    def test_native_claude_merge_and_rolling_cache(self):
        self.app.native_runtime = NS(model=object())
        self.app.session.update(lane='claude', model=CLAUDE)
        pool = studio.Pool(self.app)
        with patch.object(model, '_post', return_value=MESSAGES) as post:
            turns = TURNS + TURNS + TURNS + TURNS
            pool.develop('s', turns, line=dict(route='anthropic', model='claude-opus-5-6'))
            body = json.loads(post.call_args.args[2])
            self.assertEqual(body['model'], 'claude-opus-5-6')
            self.assertEqual([m['role'] for m in body['messages']], ['user','assistant']*4+['user'])
            self.assertEqual([b['text'] for m in body['messages'] for b in m['content']], [m['content'] for m in turns])
            self.assertEqual(json.dumps(body).count('cache_control'), 3)
            self.assertEqual(pool.client.model, CLAUDE)
            with self.assertRaisesRegex(model.ModelError, 'not_configured'):
                pool.develop('s', TURNS, line=dict(route='openai', model='gpt-6'))
            post.assert_called_once()

    def test_prices_and_facts(self):
        from luo import model_facts as facts
        for n, price in [(100000,.1), (100001,.5)]:
            self.assertAlmostEqual(facts.cost('claude-haiku-5-5', n, 0, 0, 10), (n+50)*price/1e6)
        self.assertAlmostEqual(facts.cost('claude-haiku-5-5', 15, 1, 0, 2), (14*.10+.01+2*.50)/1e6)
        self.assertAlmostEqual(facts.cost('gpt-6.3-astra', 15, 0, 0, 2), (15*8+2*40)/1e6)
        self.assertAlmostEqual(facts.cost('gpt-6.1-terra', 272001, 1, 0, 2), (272000*2+.10+2*7.5)/1e6)
        self.assertIsNone(facts.cost('gpt-6-unknown', 15, 0, 0, 2))
        self.assertEqual(self.pool.dev_line_facts(dict(route='subscription', model='gpt-6.3-astra')),
                         dict(context=1050000, compact_at=240000, priced=True, subscription=True, model='gpt-6.3-astra', images=True))
        self.assertEqual(facts.facts('unknown')['compact_at'], 102400)
        self.assertEqual(facts.facts('gemini-test',dict(inputTokenLimit=65000))['context'], 65000)
        self.assertTrue(facts.facts('vendor/model',dict(architecture=dict(input_modalities=['text','image'])))['images'])
        self.assertIsNone(facts.cost('vendor/model', 100, 1, 0, 1, dict(pricing=dict(prompt='0.1',completion='0.1'))))
        self.assertAlmostEqual(facts.cost('vendor/model', 100, 1, 2, 1, dict(pricing=dict(
            prompt='0.000001',completion='0.000002',input_cache_write='0.000003',input_cache_read='0.0000001'))),
            (97 + 2 + 6 + .1)/1e6)
        self.assertEqual(facts.facts('unknown', dict(context_length=500000))['compact_at'], 240000)
        self.assertEqual(facts.facts(CLAUDE, dict(max_input_tokens=960000))['context'], 960000)

    def test_directory_shared_cache_and_subscription_cost(self):
        app = self.app
        app.links.status = lambda: dict(available=True, subscription=True, authorized=True, selected='subscription')
        app.links.rpc = self.enterContext(patch.object(app.links, 'rpc', create=True))
        app.links.rpc.return_value = dict(subscription=['gpt-6','bad name','gpt-image-1'], api=[], anthropic=[],
            facts={'subscription':{'gpt-6':dict(context_window=400000, auto_compact_token_limit=150000)},
                   'api':{'gpt-6':dict(pricing=dict(prompt='0.000001', completion='0.000002'))}})
        lines = self.pool.dev_lines()
        self.assertEqual([x['label'] for x in lines], [app.controls['channelModel'], 'gpt-6'])
        self.assertEqual((lines[1]['paid'], lines[1]['context'], lines[1]['compact_at']), (False,400000,150000))
        saved = lines[1]['line']
        self.assertTrue(studio.Pool(app).dev_line_facts(saved)['priced'])
        self.assertEqual(studio.Pool(app).dev_lines(), lines)
        app.links.rpc.assert_called_once()
        with patch.object(model, '_post', return_value=dict(CHAT, route='subscription', model='gpt-6',
                usage=dict(prompt_tokens=20, completion_tokens=5))):
            reply = self.pool.develop('s', TURNS, line=saved)
            self.assertTrue(reply.subscription)
            self.assertAlmostEqual(reply.usd, 30/1e6)
        app.links.rpc.side_effect = OSError
        self.assertEqual(self.pool.dev_lines(refresh=True), lines)
        self.assertEqual(app.links.rpc.call_count, 2)
