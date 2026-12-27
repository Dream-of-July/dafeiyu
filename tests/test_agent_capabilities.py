"""Synthetic turns, real session/broker and HTTP chat-completions client."""
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import sqlite3
import threading
import time
import unittest
from unittest.mock import Mock, patch

import test_backup_route
import test_forge
from luo import engine, harness, memory, public_reader, research, studio, tone, web_lookup, writer


class Chat(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        self.server.requests.append(body)
        if (self.path != '/v1/chat/completions' or body.get('response_format') != {'type':'json_object'}
                or (not self.server.delay and not any('json' in m['content'].lower() for m in body['messages']))):
            self.send_error(400)
            return
        if 'intent' in json.loads(body['messages'][1]['content']):
            time.sleep(self.server.delay)
            result = dict(text='纸船靠岸了')
        else:
            result = dict(move='answer', text='船到了', thread='t1', about='纸船',
                          quote=True, typing_ms=30)
        raw = json.dumps(dict(choices=[dict(index=0, finish_reason='stop',
            message=dict(role='assistant', content=json.dumps(result)))],
            usage=dict(prompt_tokens=83, completion_tokens=22, total_tokens=105))).encode()
        self.send_response(200)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(raw)))
        self.end_headers()
        try:
            self.wfile.write(raw)
        except (BrokenPipeError, ConnectionResetError):
            pass


class RoutedWriter(unittest.TestCase):
    def setUp(self):
        from pair_transport import use_pairs
        use_pairs(self)
        self.server = self.enterContext(ThreadingHTTPServer(('127.0.0.1',0), Chat))
        self.server.requests = []
        self.server.delay = 0
        thread = threading.Thread(target=self.server.serve_forever, args=(.02,), daemon=True)
        thread.start()
        self.addCleanup(self.server.shutdown)
        fx = test_backup_route.Routing()
        self.addCleanup(fx.doCleanups)
        fx.setUp()
        self.app = fx.s
        self.app.session['base'] = f'http://127.0.0.1:{self.server.server_port}/v1'
        self.pool = studio.Pool(self.app)
        db = self.enterContext(closing(sqlite3.connect(':memory:')))
        self.bot = engine.Engine(db,engine.Config('900',frozenset({'42'})),harness.Harness(db,'42',self.pool))
        self.bot.studio = self.app
        self.ctx = dict(task='群聊',route='direct',text='船在哪？',now=int(time.time()),own_recent=[],
                        threads=dict(current='t1',others=[]),curiosity=dict(can_ask=False))

    def test_json_mode(self):
        trace = []
        out, err = self.bot._generate(self.ctx, [], trace=trace)
        self.assertEqual(err, '')
        self.assertEqual(len(self.server.requests), 2)
        self.assertEqual(self.app.meter.execute('SELECT task,outcome FROM ops').fetchall(),
                         [('群聊','ok'),('群聊写稿','ok')])
        self.assertEqual((out['text'],out['thread'],out['about'],out['_typing_ms'],out['_native_quote']),
                         ('纸船靠岸了','t1','纸船',30,True))
        self.assertEqual(self.pool.client.timeout, 45)
        self.assertEqual(trace, ['writer · 已运行 · 已改写'])

    def test_slow_provider(self):
        self.server.delay = 8.15
        start = time.monotonic()
        trace = []
        out, _ = self.bot._generate(self.ctx, [], trace=trace)
        self.assertEqual(out['text'], '纸船靠岸了', trace)
        self.assertGreater(time.monotonic()-start, 8)
        self.assertEqual(self.pool.client.timeout, 45)

    def test_seconds(self):
        self.assertEqual(studio.validate_settings({}, {})['writerSeconds'], 20)
        for n in (5,40):
            self.assertEqual(studio.validate_settings({}, {'writerSeconds':n})['writerSeconds'], n)
        for n in (4,41,True,'20'):
            with self.assertRaises(studio.Problem):
                studio.validate_settings({}, {'writerSeconds':n})
        self.app.settings['writerSeconds'] = 5
        self.server.delay = 5.2
        trace = []
        out, _ = self.bot._generate(self.ctx, [], trace=trace)
        self.assertEqual(out['text'], '船到了')
        self.assertEqual(trace, ['writer · 回退原稿 · timeout'])
        self.assertEqual(self.pool.client.timeout, 45)


def lookup(op, **args):
    return dict(move='lookup', calls=[dict(op=op,**args)])


class Conversation(unittest.TestCase):
    def setUp(self):
        fx = test_forge.Lifecycle()
        self.addCleanup(fx.doCleanups)
        fx.setUp()
        self.app = app = fx.app
        self.now = int(time.time())
        self.db = self.enterContext(closing(sqlite3.connect(':memory:')))
        memory.init(self.db,app.bot)
        peer = memory.handle(self.db,'42','101')
        self.db.execute('INSERT INTO lines VALUES(NULL,?,?,?,?,?,?,?,?)',
                        ('42','1',peer,'看过风车',self.now-100,'1','human','direct'))
        app.timeline = Mock(withdrawn=Mock(return_value=False))
        app.transport.policy_call = Mock(return_value=dict(member_count=8))
        app.browse = Mock(active=set(),status=Mock(return_value=dict(items=[])))
        app.aliases = {}
        app.directory = Mock(base=app.home,roster={'42':{'members':{'101':dict(name='云团',nickname='松枝')}}})
        app.directory.group.return_value = dict(alias='模型小组')
        self.ctx = dict(task='群聊',route='direct',direct_text='你再搜搜看',recent=[dict(who='p1',said='早期风车')])
        self.rows = [dict(title='风车',source='公开书目',url=f'https://example.org/article/{n}') for n in range(3)]
        self.found = dict(backend='openai',items=self.rows,answer='风车利用风力。')
        self.empty = dict(backend='fallback',items=[],answer='',reason='no_key')

    def tools(self, room='42'):
        return research.Tools(self.app,'101',self.now,'9',lambda:True,room=room,db=self.db,merged=True)

    def test_chain(self):
        self.app.forge.example(dict(kind='flow'))
        s = self.tools()
        self.assertTrue(s.flow_program)
        steps = [lookup('web_search',q='风车 原理'),lookup('read_page',ref=1),
                 lookup('qq_action',action='get_group_info'),lookup('find',q='风车',hours=1),
                 lookup('read_page',ref=2),lookup('snow_docs',q='get_status')]
        model = Mock()
        model.generate.side_effect = steps + [dict(move='answer',text='找到风车了')]
        with patch.object(web_lookup,'search',return_value=self.found), patch.object(
                public_reader,'fetch',return_value='p1|html|风车|||公开资料|空气流动|') as fetch:
            out = s.generate(model,'系统',self.ctx,[],self.now)
        self.assertEqual(out['move'],'answer',s.trace)
        self.assertEqual(s.steps,6)
        self.assertEqual(fetch.call_count,2)
        self.app.transport.policy_call.assert_called_once()
        for i,call in enumerate(model.generate.call_args_list):
            system, body = call.args[:2]
            self.assertIn('有人让你查就直接查',system)
            self.assertTrue(all(k in system for k in body['toolbox']))
            self.assertEqual([x['op'] for x in body['tool_results']],[x['calls'][0]['op'] for x in steps[:i]])
        results = model.generate.call_args.args[1]['tool_results']
        self.assertIn('空气流动',str(results[1]))
        self.assertEqual(results[2]['result']['data'],dict(member_count=8))
        self.assertIn('看过风车',str(results[3]))
        self.assertEqual(model.generate.call_args.args[1]['remaining_steps'],0)

    def test_expected(self):
        for room,question,answer in [('42','帮我找一下风车','我想不起来'),(None,'你再搜搜看','搜索没调通'),
                                      ('42','雾轮机是什么？','没听说过这个名字')]:
            s = self.tools(room)
            model = Mock()
            model.generate.side_effect = [dict(move='answer',text=answer),lookup('web_search',q='风车 原理'),
                                          dict(move='answer',text='查过了')]
            body = dict(self.ctx,direct_text=question) if room else dict(task='私聊',text=question,recent=[])
            with patch.object(web_lookup,'search',return_value=self.found) as search:
                out = s.generate(model,'系统',body,[],self.now)
            self.assertEqual(out['text'],'查过了')
            self.assertTrue(model.generate.call_args_list[1].args[1]['search_expected'])
            self.assertIn('先调用 web_search', model.generate.call_args_list[1].args[0])
            self.assertEqual(search.call_count,1)
            self.assertIn('qq_action',model.generate.call_args.args[0])
            self.assertIn('read_page',model.generate.call_args.args[0])

    def prepared(self,question='群里同学刚才提到的那个，帮我查查'):
        s = self.tools()
        s.prepare(dict(self.ctx,direct_text=question,toolbox={}),[])
        return s

    def test_identifiers_and_limits(self):
        s = self.prepared()
        with patch.object(web_lookup,'search',return_value=self.empty) as search:
            for term in ['云 团 松枝 风车 12345678', '北极光 +44 (0) 1234-56789',
                         '星图 sample.person@example.org', '卫星 12345619990000123X','第五个']:
                result = s.run([dict(op='web_search',q=term)])[0]['result']
            self.assertIn('四次', result['reason'])
            self.assertEqual([c.args[0] for c in search.call_args_list],['风车','北极光','星图','卫星'])
            self.assertEqual(self.app.forge.data['lookups'],4)
            self.assertNotIn('云团',str(s.trace))
            self.assertNotIn('12345678',str(s.trace))
        self.assertTrue(s.merged)
        self.assertTrue(s.search_expected)

    def test_explicit_search_reads_online_and_bound_pages(self):
        self.app.browse.status.return_value = dict(items=[dict(source='订阅',title='风车',summary='风车')])
        s = self.prepared()
        with patch.object(web_lookup,'search',return_value=self.found) as search, patch.object(
                public_reader,'fetch',return_value='p1|html|风车|||公开资料|空气流动|') as fetch:
            self.assertTrue(s.run([dict(op='web_search',q='风车')])[0]['result']['checked_online'])
            self.assertFalse(s.run([dict(op='read_page',ref='https://example.org')])[0]['result']['available'])
            for ref in (1,2,3):
                self.assertEqual(s.run([dict(op='read_page',ref=ref)])[0]['result']['available'],ref<3)
            self.assertEqual([call.args[0]['url'] for call in fetch.call_args_list],[r['url'] for r in self.rows[:2]])
            search.assert_called_once()
            self.assertTrue(s.external_read)

    def test_chat_links_are_bound_to_visible_turn(self):
        link='https://example.org/wiki/北京?q=1'
        s=self.prepared('看看 '+link+'&utm_source=chat')
        with patch.object(public_reader,'_send',return_value=(200,'text/html',b'<p>Article</p>')) as send:
            self.assertFalse(s.run([dict(op='read_page',url=link+'2')])[0]['result']['available'])
            self.assertTrue(s.run([dict(op='read_page',ref=link)])[0]['result']['available'])
            self.assertEqual(send.call_args.args[1],'/wiki/%E5%8C%97%E4%BA%AC?q=1')
            self.assertFalse(self.prepared().run([dict(op='read_page',url=link)])[0]['result']['available'])
            send.assert_called_once()
        s=self.tools()
        s.prepare(dict(self.ctx,quote=dict(said=link),toolbox={}),[])
        with patch.object(public_reader,'_send',return_value=(200,'text/html',b'<title>X</title><script>run()</script>')):
            self.assertEqual(s.run([dict(op='read_page',url=link)])[0]['result'],
                             dict(available=False,reason='no_content'))

    def test_only_identifiers_and_opt_out(self):
        with patch.object(web_lookup,'search') as search:
            for text,term in [('先不要搜','风车'),('不许搜','水车'),('请帮我查','云团 QQ 12345678'),
                              ('搜一下','sample@example.org'),('查一查','手机号 １３８００００００００')]:
                s = self.prepared(text)
                result = s.run([dict(op='web_search',q=term)])[0]['result']
                self.assertFalse(result['checked_online'])
                self.assertTrue(result['reason'])
                self.assertFalse(s.attempted)
            s = self.tools()
            s.search_request = '不要搜\n这个词是什么意思'
            s.prepare(dict(self.ctx,toolbox={}),[])
            self.assertFalse(s.search_expected)
            s.run([dict(op='web_search',q='风车')])
            search.assert_not_called()

    def test_qq_result_names_and_retry(self):
        s = self.prepared()
        self.app.transport.policy_call.return_value = dict(nickname='月壤',card='夜灯',real_name='岩桂')
        s.run([dict(op='qq_action',action='get_group_member_info')])
        with patch.object(web_lookup,'search',return_value=self.empty) as search:
            s.run([dict(op='web_search',q='月壤 夜灯 岩桂 Saturn',alt='卫星')])
            s.run([dict(op='web_search',q='saturn')])
            s.run([dict(op='web_search',q='水车',alt='风车')])
            self.assertEqual([c.args[0] for c in search.call_args_list],['Saturn','卫星','水车','风车'])

    def test_web_guards(self):
        for change in ('wire','generation','time','switch'):
            s = self.prepared()
            with patch.object(web_lookup,'search',return_value=self.found),patch.object(public_reader,'fetch') as fetch:
                s.run([dict(op='web_search',q='风车')])
                if change=='wire':s.wire = None
                if change=='generation':s.generation -= 1
                if change=='time':s.started -= s.limits['turn_seconds']
                if change=='switch':self.app.forge.set_search(False)
                self.assertFalse(s.run([dict(op='read_page',ref=1)]))
                self.assertFalse(s.run([dict(op='web_search',q='帆船')]))
                fetch.assert_not_called()

    def test_refusal_or_casual_chat_never_forces_lookup(self):
        for body in [dict(self.ctx,direct_text='不许搜风车'),dict(self.ctx,route='join'),
                     dict(self.ctx,direct_text='你知道吗？')]:
            s = self.tools()
            model = Mock()
            model.generate.return_value = dict(move='answer',text='不知道')
            s.generate(model,'系统',body,[],self.now)
            self.assertFalse(s.search_expected)
            model.generate.assert_called_once()

    def test_excuse_rewrite_once_and_failure(self):
        for room in ('42',None):
            s = self.tools(room)
            model = Mock()
            model.generate.return_value = dict(move='answer',text='我图还没刷出来')
            body = dict(task='群聊' if room else '私聊',text='早上好',recent=[])
            out = s.generate(model,'系统',body,[],self.now)
            self.assertEqual(model.generate.call_count,2)
            self.assertIn('尝试对应工具',model.generate.call_args.args[0])
            self.assertIn(tone.EXCUSE,str(s.trace))
            self.assertEqual(out['move'],'pass')
        s = self.tools()
        model = Mock()
        model.generate.side_effect = [lookup('web_search',q='风车'),dict(move='answer',text='搜索没调通'),
                                      dict(move='answer',text='公开资料没搜到，换个词再试')]
        with patch.object(web_lookup,'search',return_value=self.empty):
            out = s.generate(model,'系统',self.ctx,[],self.now)
        self.assertEqual(out['text'],'公开资料没搜到，换个词再试')
        self.assertEqual(model.generate.call_count,3)

    def test_detector_uses_matching_attempts(self):
        for text in ('接口没接好','没调通','我搜不了','看不了图','图还没刷出来'):
            self.assertIn(tone.EXCUSE,tone.check(text,{}))
        self.assertNotIn(tone.EXCUSE,tone.check('风车的轴没接好',{}))
        tried = dict(tool_results=[dict(op='web_search',result=dict(checked_online=True,items=[]))])
        self.assertNotIn(tone.EXCUSE,tone.check('搜不了',tried))
        self.assertIn(tone.EXCUSE,tone.check('看不了图',tried))
        self.assertNotIn(tone.EXCUSE,tone.check('看不了图',dict(missing=['quoted_image'])))
        self.assertTrue(tone.needs_rewrite([tone.EXCUSE]))

    def test_turn_cap_time_and_no_replay(self):
        self.app.forge.example(dict(kind='flow'))
        s = self.tools()
        s.limits['turn_seconds'] = 75
        s.started -= 31
        model = Mock()
        model.generate.side_effect = [lookup('web_search',q='风车'),dict(move='answer',text='查完了')]
        with patch.object(web_lookup,'search',return_value=self.found) as search:
            s.generate(model,'系统',self.ctx,[],self.now)
            search.assert_called_once()
        s = self.tools()
        s.limits['tool_steps_per_turn'] = 1
        model.generate.side_effect = [lookup('web_search',q='风车'),lookup('read_page',ref=1)]
        with patch.object(web_lookup,'search',return_value=self.found),patch.object(public_reader,'fetch') as fetch:
            out = s.generate(model,'系统',self.ctx,[],self.now)
            self.assertEqual(out['move'],'pass')
            self.assertEqual(s.steps,1)
            fetch.assert_not_called()


class WriterReasons(unittest.TestCase):
    def test_reasons(self):
        from luo.model import ModelError
        cfg = engine.Config('900',frozenset({'42'}))
        ctx = dict(task='群聊',route='direct',now=100,own_recent=[],curiosity=dict(can_ask=False))
        packet = dict(move='answer',text='原稿')
        for reason,result in [('timeout',TimeoutError()),('timeout',ModelError('timeout')),
                              ('budget',ModelError('budget')),('shape',ModelError('invalid_output')),
                              ('shape',dict(move='answer',text='多了字段')),('validate',dict(text='长'*100)),
                              ('curiosity',dict(text='那你呢？')),('link',dict(text='https://example.org')),
                              ('error:RuntimeError',RuntimeError('不得记录这段内容'))]:
            trace = []
            fake = Mock()
            fake.generate.side_effect = [result]
            self.assertIs(writer.write(fake,cfg,ctx,packet,None,'42',60,trace),packet)
            self.assertEqual(trace,['writer · 回退原稿 · '+reason])
