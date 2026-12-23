"""Offline group dialogue. All messages, people and stores are synthetic."""
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

from private_permissions import assert_private_file, set_shared_read
from luo import agent_loop, controls, engine, model, rhythm, studio, tone, turns, voice

NOW = 1780290000


class Writer(unittest.TestCase):
    def setUp(self):
        self.db = self.enterContext(closing(sqlite3.connect(':memory:')))
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.fake = Mock()
        cfg = engine.Config('900', frozenset({'10', '20'}), name='纸鸢', persona='喜欢绕远路。',
                            july='101', relationship='一起做过纸模型。', adapt=False, curiosity=False)
        self.bot = engine.Engine(self.db, cfg, self.fake)
        self.bot.home = self.home
        rhythm.set_schedule(self.db, [('00:00', 'chat')])

    def hear(self, line='纸鸢，橘子汽水好喝吗', mid=1, uid=101, room=10, offset=0):
        return self.bot.hear(dict(group_id=room, user_id=uid, message_id=mid, message=line), NOW+offset)

    def deliver(self, result, mid, offset=0):
        claim = self.bot.claim(result['token'], NOW+offset)
        self.assertTrue(claim)
        self.assertTrue(self.bot.settle(result['token'], str(mid), NOW+offset))
        return claim['params']['message']

    def test_default_writer(self):
        self.fake.generate.side_effect = [dict(move='react', text='我不喜欢太甜的', about='汽水的味道',
                                               quote=True), dict(text='甜得牙疼。')]
        result = self.hear()
        self.assertEqual(result['text'], '甜得牙疼')
        self.assertEqual(self.fake.generate.call_count, 2)
        system, payload, images, _ = self.fake.generate.call_args.args
        self.assertTrue(system.startswith('你是纸鸢。'))
        for part in (self.bot.cfg.persona, self.bot.cfg.relationship, voice.OLD_STYLE, '不用总顺着人',
                     '没人指出具体哪里错就不改口', '不懂的词直接问', '{"text":'):
            self.assertIn(part, system)
        for part in (voice.DIALOGUE, 'move 取', 'moderation', 'sticker_mood', 'JSON 对象', turns.THREAD_GUIDE):
            self.assertNotIn(part, system)
        self.assertEqual(images, [])
        self.assertEqual(set(payload), {'recent','to','intent','examples','tastes','length_hint'})
        self.assertEqual(payload['to'], '纸鸢，橘子汽水好喝吗')
        self.assertEqual(payload['length_hint'], 12)
        self.assertEqual(payload['intent']['about'], '汽水的味道')
        self.assertEqual(payload['intent']['text'], '我不喜欢太甜的')
        self.assertIn('想表达的意思，不是成稿', str(payload['intent']))
        segments = self.deliver(result, 21)
        self.assertEqual([s['type'] for s in segments], ['reply','text'])
        self.assertEqual(segments[1]['data']['text'], '甜得牙疼')
        trace = self.db.execute("SELECT summary FROM lookup_log WHERE mid='1'").fetchone()[0]
        self.assertIn('已改写', trace)
        for text in ('牙疼','太甜','橘子'):
            self.assertNotIn(text, trace)

    def test_off_legacy_prompt_and_review(self):
        self.bot.controls['writer'] = False
        self.fake.generate.side_effect = [dict(move='react',text='主打一个甜'), dict(move='react',text='算了吧。')]
        self.assertEqual(self.hear()['text'], '算了吧')
        self.assertEqual(self.fake.generate.call_count, 2)
        system, ctx = self.fake.generate.call_args_list[0].args[:2]
        expected = voice.old_style(voice.for_turn(self.bot.system, ctx, self.bot.cfg.relationship))
        self.assertEqual(system, expected+'\n'+turns.MISSING_IMAGE_GUIDE+'\n'+turns.THREAD_GUIDE+agent_loop.capabilities())
        self.assertNotIn('tastes', ctx)
        self.assertIn('rewrite_hint', self.fake.generate.call_args.args[1])
        self.assertNotIn('writer', self.db.execute('SELECT summary FROM lookup_log').fetchone()[0])

    def test_silence_and_fallback(self):
        for i, out in enumerate([dict(text=''), TimeoutError(), model.ModelError('timeout'),
                                 model.ModelError('budget'), ValueError(), {}, dict(text=0),
                                 dict(text='长'*561), dict(text='[CQ:image]'), dict(text='https://example.org')]):
            with self.subTest(i=i):
                self.fake.generate.side_effect = [dict(move='answer',text='一杯就够'), out]
                self.assertEqual(self.hear(mid=i+1)['text'], '一杯就够')
        self.fake.generate.side_effect = [dict(move='react',text='我试过'),dict(text=' ')]
        self.assertEqual(self.hear('这杯是新的', mid=55), dict(status='silent',reason='pass'))
        trace = self.db.execute("SELECT summary FROM lookup_log WHERE mid='55'").fetchone()[0]
        self.assertIn('沉默', trace)

    def test_burst_after_receipts(self):
        self.fake.generate.side_effect = [dict(move='react',text=t) if i%2==0 else dict(text=t)
                                          for i,t in enumerate(['甲稿','只喝冰的','乙稿','真不加糖','丙稿','没变'])]
        self.deliver(self.hear(), 81)
        self.assertEqual(self.hear('还是嫌甜',2,offset=1), dict(status='silent',reason='burst_peer'))
        self.assertEqual(self.hear('还喝吗',3,offset=2)['reason'], 'burst_peer')
        self.deliver(self.hear('纸鸢，再想想',4,offset=3), 82, 3)
        self.assertEqual(self.hear('真的么',5,offset=4)['reason'], 'burst_peer')
        self.deliver(self.hear('[CQ:reply,id=82]再试一次',6,offset=5), 83, 5)
        self.assertEqual(self.fake.generate.call_count, 6)

    def test_question_once(self):
        self.fake.generate.side_effect = [dict(move='react', text='很酸'),dict(text='酸掉牙'),
                                          dict(move='answer', text='柠檬'),dict(text='青柠')]
        self.deliver(self.hear(), 80)
        self.deliver(self.hear('什么味道？',2,offset=1), 81, 1)
        self.assertEqual(self.hear('真的么',3,offset=2)['reason'], 'burst_peer')
        self.assertEqual(self.fake.generate.call_count, 4)

    def test_validation_retry_then_only_one_writer(self):
        self.fake.generate.side_effect = [{},dict(move='react',text='我再看看'),dict(text='手滑了')]
        self.assertEqual(self.hear()['text'],'手滑了')
        calls = self.fake.generate.call_args_list
        self.assertEqual(len(calls),3)
        self.assertIn('repair',calls[1].args[1])
        self.assertNotIn('repair',calls[2].args[1])
        self.assertIn('intent',calls[2].args[1])

    def test_actual_lookup_and_pass_skip_writer(self):
        from types import SimpleNamespace
        self.bot.studio = SimpleNamespace(home=self.home,settings={},controls=self.bot.controls,
                                          rooms={'10'},live_allowed=lambda room: True)
        self.fake.delegate.guard = None
        self.fake.generate.side_effect = [dict(move='lookup',calls=[dict(op='reply_delay',seconds=0)]),
                                          dict(move='answer',text='这一轮不等了'),dict(move='pass')]
        self.assertEqual(self.hear()['text'],'这一轮不等了')
        self.assertEqual(self.fake.generate.call_count,2)
        self.assertTrue(self.fake.generate.call_args.args[1]['tool_results'])
        self.assertEqual(self.hear(mid=2)['reason'],'pass')
        self.assertEqual(self.fake.generate.call_count,3)
        logs = self.db.execute('SELECT summary FROM lookup_log').fetchall()
        self.assertEqual(len(logs),2)
        self.assertTrue(all('writer · 未运行' in log for log, in logs))

    def test_final_tone_only_and_nonowner(self):
        self.fake.generate.side_effect = [dict(move='react',text='主打一个甜'), dict(text='建议加冰。')]
        with patch.object(tone,'check',wraps=tone.check) as check:
            self.assertEqual(self.hear('纸鸢，这杯好甜',uid=102)['text'],'建议加冰')
        self.assertEqual(self.fake.generate.call_count,2)
        self.assertEqual(check.call_count,1)
        self.assertEqual(check.call_args.args[0],'建议加冰')
        self.assertNotIn(self.bot.cfg.relationship,self.fake.generate.call_args.args[0])
        trace = self.db.execute('SELECT summary FROM lookup_log').fetchone()[0]
        self.assertNotIn(tone.TEMPLATE,trace)
        self.assertIn(tone.ADVICE,trace)
        self.assertNotIn('加冰',trace)

    def test_previews_sticker_and_group_only(self):
        ctx = dict(task='群聊',route='follow',now=NOW,text='新画的风车',own_recent=[],
                   stickers=[dict(id='wind')],sticker_moods=['开心'])
        self.fake.generate.side_effect = [dict(move='react',text='画得好',sticker='wind',sticker_mood='开心',
                                               typing_ms=30), dict(text='转起来了')]
        packet,err = self.bot._generate(ctx,['image'])
        self.assertEqual(err,'')
        self.assertEqual((packet['text'],packet['sticker'],packet['_mood'],packet['_typing_ms']),
                         ('转起来了','wind','开心',30))
        self.assertEqual([c.args[2] for c in self.fake.generate.call_args_list],[['image'],[]])
        for extra,move in [({},'pass'),({'task':'私聊'},'answer'),({'task':'主动分享'},'share'),
                           ({'tool_results':[{'result':'原样'}]},'answer'),({'tools_used':{'ref':1}},'answer')]:
            self.fake.reset_mock()
            self.fake.generate.side_effect = [dict(move=move,text='按原样')]
            out,err = self.bot._generate(dict(ctx,**extra),[],share=move=='share')
            self.assertEqual(err,'')
            self.assertEqual(out['move'],move)
            self.assertEqual(self.fake.generate.call_count,1)

    def test_charge_timeout_restore_and_exhaustion(self):
        def result(**packet):
            return dict(choices=[dict(message=dict(content=json.dumps(packet)))])
        client = model.Model(self.db,env=dict(LUO_BASE_URL='http://localhost/v1', LUO_MODEL='offline',
                                              LUO_DAILY_CALLS='3'))
        self.bot.model = client
        draft = result(move='react',text='风车坏了')
        with patch('luo.model._post',side_effect=[draft,result(text='轴歪了'),draft]) as post:
            self.assertEqual(self.hear()['text'],'轴歪了')
            self.assertEqual(client.usage(NOW)['calls'],2)
            self.assertEqual(self.hear(mid=2)['text'],'风车坏了')
            self.assertEqual(client.usage(NOW)['calls'],3)
            self.assertEqual([c.args[3] for c in post.call_args_list],[20,20,20])
            self.assertEqual(client.timeout,20)

    def test_studio_pool_timeout_and_single_attempt(self):
        import test_backup_route
        from luo.harness import Harness
        fx = test_backup_route.Routing()
        self.addCleanup(fx.doCleanups)
        fx.setUp()
        self.bot.model = Harness(self.db,'10',fx.pool)
        draft = dict(choices=[dict(message=dict(content=json.dumps(dict(move='react',text='一杯就好'))))])
        with patch('luo.model._post',side_effect=[draft,model.ModelError('http_424')]) as post:
            self.assertEqual(self.hear()['text'],'一杯就好')
        self.assertEqual(post.call_count,2)
        self.assertEqual(fx.pool.billed,2)
        self.assertTrue(19 < post.call_args.args[3] <= 20)
        self.assertEqual(fx.pool.client.timeout,45)
        self.assertEqual(fx.s.meter.execute('SELECT task FROM ops').fetchall(),[('群聊',),('群聊写稿',)])

    def test_tastes_and_recent(self):
        from dataclasses import replace
        from luo import writer
        tastes = [dict(topic=t,stance='不加糖') for t in ('橙汁/橘子','可乐、汽水','冰块','糖','咖啡')]
        self.bot.cfg = replace(self.bot.cfg,tastes=tastes)
        self.fake.generate.side_effect = [dict(move='react',text='我喝过'),dict(text='加冰'),
                                          dict(move='answer',text='别加糖'),dict(text='只加冰块')]
        self.deliver(self.hear('纸鸢，冰块不够了'),80)
        self.hear('[CQ:reply,id=80]橘子汽水能加糖吗',2,offset=1)
        system,main = self.fake.generate.call_args_list[2].args[:2]
        self.assertIn(voice.OLD_STYLE+'\n'+voice.TASTES_RULE,system)
        body = self.fake.generate.call_args.args[1]
        self.assertEqual(main['tastes'],tastes[:3])
        self.assertEqual(body['tastes'],main['tastes'])
        self.assertEqual(body['recent'][-1],dict(who='self',said='加冰'))
        rows = [dict(who='p3',said=str(i)) for i in range(10)]
        self.assertEqual(writer.recent(dict(recent=rows)),rows[-8:])
        ctx = dict(recent=rows, threads=dict(recent=[dict(who='self',said='汽水')],others=[{'said':'咖啡'}]))
        self.assertEqual(writer.match(tastes,ctx),tastes[1:2])
        self.assertEqual(writer.recent(ctx),ctx['threads']['recent'])

    def test_burst_window_room_peer_exemptions_and_off(self):
        self.fake.generate.side_effect = [dict(move='react',text='原稿'),dict(text='无糖'),
                                          dict(move='answer',text='第二稿'),dict(text='还是无糖')]
        self.deliver(self.hear(),81)
        for route in ('follow','group_follow','join'):
            self.assertTrue(turns.burst_peer(self.db,'10','p1',NOW+59,route,'我也喝过'))
            for ending in '？吗呢么':
                self.assertFalse(turns.burst_peer(self.db,'10','p1',NOW+59,route,'你'+ending))
        for room,peer,route,offset in [('10','p1','follow',60),('10','p1','direct',10),
                                       ('20','p1','join',10),('10','p2','follow',10)]:
            self.assertFalse(turns.burst_peer(self.db,room,peer,NOW+offset,route,'我也喝过'))
        self.deliver(self.hear('[CQ:at,qq=900]想清楚了',2,offset=1),82,1)
        self.bot.controls['writer'] = False
        self.fake.generate.side_effect = [dict(move='react',text='都不喝了')]
        self.assertEqual(self.hear('后来改了',3,offset=2)['text'],'都不喝了')

    def test_selection_and_only_answers_leave(self):
        from luo import exemplars
        private = '橘子汽水的配方'
        best = [dict(q=private,a='喝完再说第'+str(i)+'杯的事吧') for i in range(6)]
        short = [dict(q='不相关',a='酸'+str(i)) for i in range(20)]
        items = [dict(q='汽水',a='只有一个重叠不能入选'),dict(q='ABCDEF',a='拉丁字母也不能算分')] + best + short
        path = self.home/'exemplars.json'
        path.write_text(json.dumps(dict(v=1,items=items)))
        path.chmod(0o600)
        first = exemplars.select(self.home,'10',NOW,'ABCDEF橘子汽水')
        self.assertEqual(first[:5],[row['a'] for row in best[:5]])
        self.assertEqual(len(set(first)),8)
        self.assertTrue(all(len(s)<=8 for s in first[5:]))
        self.assertEqual(first,exemplars.select(self.home,'10',NOW+1,'橘子汽水'))
        self.assertNotEqual(first,exemplars.select(self.home,'10',NOW+60,'橘子汽水'))
        self.fake.generate.side_effect = [dict(move='react',text='不喝了'),dict(text='戒糖')]
        self.hear()
        self.assertEqual(self.fake.generate.call_args.args[1]['examples'],first)
        for call in self.fake.generate.call_args_list:
            self.assertNotIn(private,str(call.args))

    def test_bad_file_cache_and_permissions(self):
        from luo import emoji_library, exemplars
        path = self.home/'exemplars.json'
        def read():
            return exemplars.select(self.home,'10',NOW,'冰咖啡')
        self.assertEqual(read(),[])
        row = dict(q='冰咖啡',a='太苦了')
        for bad in ('{','{}','{"v":true,"items":[]}', *[json.dumps(dict(v=1,items=items)) for items in
                     [[row]*6001,[dict(row,q='糖'*81)],[dict(row,a='甜'*41)],[row,{}],[dict(row,a=0)]]]):
            path.write_text(bad)
            path.chmod(0o600)
            self.assertEqual(read(),[])
        path.write_text(json.dumps(dict(v=1,items=[row])))
        with patch.object(emoji_library,'_load',wraps=emoji_library._load) as load:
            self.assertEqual(read(),['太苦了'])
            self.assertEqual(read(),['太苦了'])
            self.assertEqual(load.call_count,1)
            path.write_text(json.dumps(dict(v=1,items=[dict(row,a='不许加糖')])))
            os.utime(path,(NOW,NOW))
            self.assertEqual(read(),['不许加糖'])
            self.assertEqual(load.call_count,2)
            set_shared_read(path, True)
            self.assertEqual(read(),[])
            path.chmod(0o600)
            path.rename(self.home/'other')
            path.symlink_to('other')
            self.assertEqual(read(),[])


class Preferences(unittest.TestCase):
    def setUp(self):
        import test_manual_controls3
        self.fx = test_manual_controls3.ManualControls()
        self.addCleanup(self.fx.doCleanups)
        self.fx.setUp()

    def test_migration_and_settings_route(self):
        app = self.fx.app
        old = dict(controls.DEFAULTS)
        del old['writer']
        self.assertTrue(controls.validate(old)['writer'])
        with self.assertRaises(ValueError):
            controls.validate(dict(old,writer=1))
        with patch.object(studio.liveconfig,'exists_unchanged',return_value=True):
            self.fx.post('controls',dict(controls={'writer':False},version=controls.version(app.controls)))
        self.assertFalse(app.controls['writer'])
        controls.save(app,old,controls.version(app.controls))
        self.assertFalse(controls.load(app.home)['writer'])
        state = self.fx.post('state')
        self.assertEqual(state['settings']['tastes'],[])
        self.assertEqual(state['defaults']['tastes'],[])
        self.assertTrue(state['controlDefaults']['writer'])
        self.assertIs(state['controlDefaults']['mate'],True)
        self.assertFalse(state['controls']['writer'])
        row = dict(topic='茶'*20,stance='淡'*80)
        accepted = [row]+[dict(topic='茶',stance='淡')]*59
        state = self.fx.post('settings',dict(patch=dict(tastes=accepted)))
        self.assertEqual(state['settings']['tastes'],accepted)
        self.assertEqual(state['defaults']['tastes'],[])
        for bad in (None, {}, accepted+[row], ['茶'], [{}], [dict(row,extra=True)],
                    [dict(row,topic='茶'*21)], [dict(row,stance='淡'*81)], [dict(row,stance=True)],
                    [dict(row,topic=' /、')], [dict(row,stance=' ')], [dict(row,topic='茶\n水')]):
            self.fx.post('settings',dict(patch=dict(tastes=bad)),status=400)
        self.assertEqual(self.fx.restart().settings['tastes'],accepted)


class Queue(unittest.TestCase):
    def setUp(self):
        from dataclasses import replace
        import test_conversation_flow
        self.fx = test_conversation_flow.Offline()
        self.addCleanup(self.fx.doCleanups)
        self.fx.setUp()
        bot = self.fx.engine
        bot.controls.update(writer=True,lookup='off')
        bot.cfg = replace(bot.cfg,direct_only=False)
        bot.model.generate = self.generate

    def generate(self,system,payload,images,now):
        self.fx.calls.append(payload)
        if 'intent' in payload:
            return dict(text='走楼梯')
        return dict(move='react',text='爬上去吧',typing_ms=1)

    def test_newest_waiting_ordinary_lines_only(self):
        fx = self.fx
        lines = ['电梯停了','还有两层','我拿着箱子','门也关了','这下怎么上去']
        for i,line in enumerate(lines):
            fx.add(i+1,line,20-4*i)
        fx.run_all()
        main,body = fx.calls
        self.assertEqual((main['route'],main['text'],main['direct_text']),('join',lines[-1],lines[-1]))
        self.assertEqual(body['to'],lines[-1])
        self.assertEqual([r['said'] for r in body['recent']],lines[:-1])
        self.assertEqual([r[0] for r in fx.db.execute("SELECT body FROM lines WHERE side='human' ORDER BY seq")],lines)
        self.assertEqual(len(fx.out),1)
        trace = fx.db.execute("SELECT summary FROM lookup_log WHERE mid='1'").fetchone()[0]
        self.assertIn('已改写',trace)
        self.assertNotIn('楼梯',trace)
        fx.add(6,'太沉了')
        fx.run_all()
        self.assertEqual(len(fx.calls),2)
        self.assertEqual(fx.db.execute("SELECT status FROM live_turns WHERE mid='6'").fetchone(),('silent',))
        self.assertEqual(fx.db.execute("SELECT kind FROM lines WHERE mid='6'").fetchone(),('burst_peer',))
        self.assertIn('burst_peer',fx.db.execute("SELECT summary FROM lookup_log WHERE mid='6'").fetchone()[0])

    def test_direct_address_survives_and_different_peer_stops_fold(self):
        fx = self.fx
        fx.add(1,fx.engine.cfg.name,2)
        fx.add(2,'还能爬吗',1)
        fx.add(3,'电梯修好了',uid='45678')
        fx.live._run(fx.db,fx.pop())
        main,body = fx.calls
        self.assertEqual((main['route'],body['to']),('direct','还能爬吗'))
        self.assertNotIn('修好了',str(body))
        self.assertEqual(len(fx.out),1)

    def test_waiting_lines_cannot_hide_a_stop_or_answer_an_intermediate_line(self):
        fx = self.fx
        fx.add(1,fx.engine.cfg.name+'，电梯坏了')
        fx.run_all()
        fx.add(2,'我还在门口')
        fx.add(3,'要爬楼吗')
        fx.run_all()
        self.assertEqual(len(fx.calls),2)
        fx.add(4,'先别打扰我')
        fx.add(5,'后来修好了')
        fx.run_all()
        self.assertEqual(len(fx.calls),2)
        self.assertEqual(fx.db.execute("SELECT kind FROM lines WHERE mid='4'").fetchone(),('stop',))
        self.assertEqual(fx.db.execute("SELECT kind FROM lines WHERE mid='5'").fetchone(),('paused',))


@unittest.skipUnless((Path(__file__).resolve().parents[1] / 'scripts').is_dir(), 'scripts/ is not shipped')
class Builder(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.snapshot = self.home/'invented #1.db'
        self.output = self.home/'exemplars.json'
        self.db = self.enterContext(closing(sqlite3.connect(self.snapshot)))
        self.db.execute("""CREATE TABLE mai_messages(id INTEGER PRIMARY KEY,user_id TEXT,account_id TEXT,
            group_id TEXT,timestamp DATETIME,reply_to TEXT,processed_plain_text TEXT,
            is_emoji INTEGER,is_picture INTEGER,is_command INTEGER,is_notify INTEGER)""")

    def put(self, line, offset, *, own=False, room='a', reply='', flag=None, account='bot'):
        flags = [int(i==flag) for i in range(4)]
        return self.db.execute('INSERT INTO mai_messages VALUES(NULL,?,?,?,?,?,?,?,?,?,?)',
            ('peer' if not own else account,account,room,NOW+offset,reply,line,*flags)).lastrowid

    def test_cli_pair_filter_private_mode_and_counts(self):
        self.put('太早的问题',-31*86400)
        self.put('太早的答复',-31*86400+1,own=True)
        ref = self.put('早先的问题',0)
        self.put('刚才的问题',150)
        self.put('别群的干扰',151,room='b')
        self.put('别的账号',151,account='other')
        self.put('回答第一句',152,own=True,reply=ref)
        self.put('回答第二句',153,own=True,reply='missing')
        self.put('回答第二句',154,own=True)
        self.put('过了两分钟',271,own=True)
        self.put('不该配对',272,own=True,room='b')
        self.put('无群号',273,room=None)
        self.put('不该收录',274,own=True,room=None)
        self.put('题'*85,280)
        self.put('刚好两分钟',400,own=True)
        self.put('背景',401)
        for line in ['短','超'*41,'https://example.org','www.example.org','@某位','[CQ:face,id=1]',
                     '[一幅画]','【语音】','１２３','正在查','等级排行','刚刚画好','在画了','加载中',
                     '看不到','搜到啦','米饭团','尾巴呢','亲亲','白饭','好感度','记忆','贴贴','刷出来了']:
            self.put(line,402,own=True)
        for i in range(4):
            self.put('非文字'+str(i),403,own=True,flag=i)
        self.put('[图片]',404)
        self.put('危险的前文',405,own=True)
        self.db.commit()
        before = self.snapshot.read_bytes()
        run = subprocess.run([sys.executable,'-B','scripts/build_exemplars.py',str(self.snapshot),
                              str(self.output),'--days','30'],text=True,capture_output=True,check=True)
        self.assertEqual(json.loads(run.stdout),{'items':3})
        self.assertEqual(run.stderr,'')
        self.assertEqual(self.snapshot.read_bytes(),before)
        assert_private_file(self, self.output)
        data = json.loads(self.output.read_text())
        self.assertEqual(data['v'],1)
        self.assertCountEqual(data['items'],[dict(q='早先的问题',a='回答第一句'),dict(q='刚才的问题',a='回答第二句'),
                                             dict(q='题'*80,a='刚好两分钟')])

    def test_datetime_read_only_and_scope(self):
        from scripts import build_exemplars
        self.put('原来的话',0)
        self.put('第二句',1)
        self.put('答复原话',2,own=True,reply='x1')
        self.put('私聊内容',3)
        self.put('私聊回复',4,own=True)
        self.db.execute('ALTER TABLE mai_messages ADD COLUMN message_id TEXT')
        self.db.execute('ALTER TABLE mai_messages ADD COLUMN scope TEXT')
        self.db.execute("UPDATE mai_messages SET timestamp=datetime(timestamp,'unixepoch'),message_id='x'||id")
        self.db.execute("UPDATE mai_messages SET scope='private' WHERE id>3")
        self.db.commit()
        with patch.object(build_exemplars.sqlite3,'connect',wraps=sqlite3.connect) as connect:
            self.assertEqual(build_exemplars.build(self.snapshot,self.output),1)
            self.assertIn('mode=ro',connect.call_args.args[0])
            self.assertTrue(connect.call_args.kwargs['uri'])
        self.assertEqual(json.loads(self.output.read_text())['items'],[dict(q='原来的话',a='答复原话')])
        with self.assertRaises(ValueError):
            build_exemplars.build(self.snapshot,self.snapshot)

    def test_newest_six_thousand_unique_answers(self):
        from scripts import build_exemplars
        self.put('一共几级台阶',0)
        self.db.executemany("""INSERT INTO mai_messages VALUES(NULL,'bot','bot','a',?,NULL,?,0,0,0,0)""",
                            [(NOW+1,'台阶'+str(i)) for i in range(6001)])
        items = build_exemplars.extract(self.db,30)
        self.assertEqual(len(items),6000)
        self.assertEqual((items[0]['a'],items[-1]['a']),('台阶6000','台阶1'))
