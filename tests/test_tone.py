import json
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from luo import agent_loop, controls, engine, model, rhythm, tone, voice


class Tone(unittest.TestCase):
    def test_detectors(self):
        for text in ('主打一个早起','怕不是迟到了','这是要开店吧','困是真心的，别的不好说','这也太慢了吧','那我接着摸'):
            self.assertEqual(tone.check(text,{}),[tone.TEMPLATE])
        for text in ('比如换个颜色','建议再等一天','先看场地规定','别先付款','可以先试一遍'):
            self.assertEqual(tone.check(text,dict(route='direct',direct_text='下雨了')),[tone.ADVICE])
            for q in ('怎么选','帮我看看','这个能用吗？','给个建议'):
                self.assertFalse(tone.check(text,dict(route='direct',direct_text=q)))
        self.assertEqual(tone.check('还准备再来一次？',{}),[tone.QUESTION])
        self.assertFalse(tone.check('还准备再来一次？',dict(text='你呢？')))
        image='左边有只猫，右边是蓝色的球'
        self.assertEqual(tone.check(image,dict(original_count=1)),[tone.IMAGE])
        self.assertFalse(tone.check(image,{}))
        self.assertFalse(tone.check('左边那只好可爱',dict(quote_images=1)))
        ctx=dict(text='嗯',group_style={'中位字数':5})
        self.assertEqual(tone.check('一二三四五六七八九十百',ctx),[tone.LENGTH])
        self.assertFalse(tone.check('一二三四五六七八九十',ctx))
        self.assertFalse(tone.check('一二三四五六七八九十百',dict(ctx,text='长'*20)))
        self.assertEqual(tone.check('我还以为…算了',{}),[tone.ELLIPSIS])
        for text in ('嗯','啊？','草','哈哈','笑死','好家伙','真的吗？','好吧','我也觉得','谢谢建议'):
            self.assertFalse(tone.check(text,dict(group_style={'中位字数':1},original_count=1)))
        self.assertFalse(tone.needs_rewrite([tone.LENGTH]))
        for reasons in ([tone.TEMPLATE],[tone.ADVICE],[tone.LENGTH,tone.IMAGE]):
            self.assertTrue(tone.needs_rewrite(reasons))

    def setUp(self):
        self.db=sqlite3.connect(':memory:')
        self.addCleanup(self.db.close)
        self.now=1780290000
        self.fake=Mock()
        self.bot=engine.Engine(self.db,engine.Config('900',frozenset({'10'}),adapt=False,curiosity=False),self.fake)
        self.bot.controls['writer']=False  # Exercise the legacy tone rewrite path.
        rhythm.set_schedule(self.db,[('00:00','chat')])

    def hear(self):
        return self.bot.hear(dict(group_id='10',self_id='900',user_id='101',message_id='22',message='大肥鱼，下雨了'),self.now)

    def test_counted(self):
        client=model.Model(self.db,env=dict(LUO_BASE_URL='http://localhost/v1',LUO_MODEL='fake'))
        self.bot.model=client
        def result(text):
            return dict(choices=[dict(message=dict(content=json.dumps(dict(move='react',text=text))))])
        with patch('luo.model._post',side_effect=[result('主打一个赶早'),result('哈哈')]):
            self.assertEqual(self.hear()['text'],'哈哈')
        self.assertEqual(client.usage(self.now)['calls'],2)
        audit=self.db.execute('select summary from lookup_log').fetchone()[0]
        self.assertIn(tone.TEMPLATE,audit)
        self.assertIn('已重写',audit)
        self.assertNotIn('赶早',audit)

    def test_budget_and_interrupt(self):
        client=model.Model(self.db,env=dict(LUO_BASE_URL='http://localhost/v1',LUO_MODEL='fake',LUO_DAILY_CALLS='1'))
        self.bot.model=client
        result=dict(choices=[dict(message=dict(content=json.dumps(dict(move='react',text='建议打车'))))])
        with patch('luo.model._post',return_value=result) as post:
            self.assertEqual(self.hear()['text'],'建议打车')
            self.assertEqual(post.call_count,1)
        self.assertEqual(client.usage(self.now)['calls'],1)
        self.bot.model=self.fake
        self.fake.generate.side_effect=[dict(move='react',text='建议打车'),model.ModelError('interrupted')]
        self.assertEqual(self.bot._generate(dict(task='群聊',route='direct',now=self.now,own_recent=[]),[]),
                         (None,'interrupted'))

    def test_selection(self):
        for a,b,want in [('怕不是…要迟到','建议打车','建议打车'),('建议打车','怕不是…要迟到','建议打车'),
                         ('建议打车','怕不是要迟到','建议打车'),('建议打车','','建议打车')]:
            self.fake.reset_mock()
            self.fake.generate.side_effect=[dict(move='react',text=x) for x in (a,b)]
            packet,_=self.bot._generate(dict(task='群聊',route='direct',now=self.now,own_recent=[]),[],retry=True)
            self.assertEqual(packet['text'],want)
            self.assertEqual(self.fake.generate.call_count,2)
            self.assertIn('rewrite_hint',self.fake.generate.call_args.args[1])

    def test_join_and_validation(self):
        self.fake.generate.side_effect=[dict(move='react',text='建议打车')]*2
        packet,_=self.bot._generate(dict(task='群聊',route='join',now=self.now,own_recent=[]),[])
        self.assertEqual(packet['move'],'pass')
        self.fake.reset_mock()
        self.fake.generate.side_effect=[{},dict(move='react',text='建议打车')]
        self.hear()
        self.assertEqual(self.fake.generate.call_count,2)

    def test_off(self):
        old=dict(controls.DEFAULTS)
        old.pop('tone')
        self.assertTrue(controls.validate(old)['tone'])
        self.bot.controls['oldvoice']=False  # Compare the pre-oldvoice prompt exactly.
        self.bot.controls['tone']=False;self.bot.controls['threads']=False
        self.fake.generate.return_value=dict(move='react',text='建议打车。')
        self.assertEqual(self.hear()['text'],'建议打车')
        self.assertEqual(self.fake.generate.call_count,1)
        old_system=voice.for_turn(self.bot.system,{}).replace(voice.TONE_RULES,'')
        self.assertEqual(self.fake.generate.call_args.args[0],old_system+'\n'+engine.turns.MISSING_IMAGE_GUIDE+agent_loop.capabilities())
        self.assertNotIn('burst_brake',self.fake.generate.call_args.args[1])
        self.assertFalse(self.db.execute('select * from lookup_log').fetchall())

    def test_burst(self):
        ctx=dict(speaker='p',now=self.now,direct_text='哈哈')
        for peer,strand,age in [('p','a',10),('p','a',90),('q','a',30),('p','b',30),('p','a',121),('p','a',120)]:
            self.assertFalse(tone.burst(self.db,'10','a',ctx))
            self.db.execute('insert into notes(room,strand,peer,ts) values(?,?,?,?)',('10',strand,peer,self.now-age))
        self.assertTrue(tone.burst(self.db,'10','a',ctx))
        for text in ('哈哈？','几点','周五见'):
            self.assertFalse(tone.burst(self.db,'10','a',dict(ctx,direct_text=text)))

    def test_burst_is_a_hint(self):
        for i in range(3):
            now=self.now-90+30*i
            self.fake.generate.return_value=dict(move='react',text='接话'+str(i))
            result=self.bot.hear(dict(group_id='10',self_id='900',user_id='101',message_id=str(30+i),
                                      message='大肥鱼，话题'+str(i)),now)
            self.assertTrue(self.bot.claim(result['token'],now))
            self.assertTrue(self.bot.settle(result['token'],str(40+i),now))
        self.fake.generate.return_value=dict(move='react',text='好哦')
        result=self.bot.hear(dict(group_id='10',self_id='900',user_id='101',message_id='50',message='哈哈'),self.now)
        self.assertTrue(self.fake.generate.call_args.args[1]['burst_brake'])
        self.assertEqual(result['text'],'好哦')

    @unittest.skipUnless((Path(__file__).resolve().parents[1] / 'scripts').is_dir(), 'scripts/ is not shipped')
    def test_replay(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'test #1.sqlite'
            self.db.execute("insert into lines(side,body,ts) values('self','建议打车',1),('self','怕不是要迟到',2),('human','建议带伞',3)")
            self.db.commit()
            dest=sqlite3.connect(path)
            self.db.backup(dest)
            dest.close()
            before=path.read_bytes()
            out=subprocess.check_output([sys.executable,'-B','scripts/tone_audit.py',str(path),'-n','1'],text=True)
            self.assertEqual(json.loads(out),{'counts':{tone.TEMPLATE:1},'flagged_share':1.0})
            self.assertEqual(before,path.read_bytes())
