"""Offline model choices, guardrails, and the settings patch using synthetic input."""
from pathlib import Path
import json
import sqlite3
import subprocess
import sys
import unittest
from unittest.mock import patch
from types import SimpleNamespace
ROOT=Path(__file__).resolve().parent.parent
sys.path.insert(0,str(ROOT))
from luo import engine, rhythm, live, turns, curiosity, studio

NOW=1780290000


class Initiative(unittest.TestCase):
    def setUp(self):
        self.db=sqlite3.connect(':memory:')
        self.addCleanup(self.db.close)
        live._init(self.db,'900')
        rhythm.set_schedule(self.db,[('00:00','chat')])
        self.log=[]
        self.answer=dict(move='pass')
        self.count=0
        self.bot=self.create()

    def create(self,**kwargs):
        bot=engine.Engine(self.db,engine.Config('900',frozenset(['10']),adapt=False,**kwargs),
                          SimpleNamespace(generate=self.generate))
        bot.controls['writer']=False  # Preserve the single-call initiative and bridge baseline.
        return bot

    def generate(self,system,body,images,now):
        self.log.append((system,body))
        return self.answer

    def say(self,text,peer='101',after=0,**extra):
        self.count+=1
        msg=dict(group_id='10',self_id='900',user_id=peer,message_id=str(self.count),
                 message=text,time=NOW+after)
        return self.bot.hear(dict(msg,**extra),NOW+after)

    def start(self):
        # Earlier chat she has already seen; joining is her call from here on.
        self.bot.hear(dict(group_id='10',self_id='900',user_id='102',message_id='start',
                           message='准备去公园赏花',time=NOW-20),NOW-20,backfill=True)
        self.assertEqual(self.log,[])

    def test_three_levels_same_model_choice(self):
        self.start()
        for i,(rate,expected) in enumerate(((.04,'少主动'),(.12,'自然'),(.28,'更主动'))):
            self.bot=self.create(join_rate=rate)
            if i:
                self.bot.hear(dict(group_id='10',self_id='900',user_id='102',message_id='90'+str(i),
                                   message='大家准备好了吗'),NOW+i*700-20,backfill=True)
            with patch.object(turns,'chance',side_effect=AssertionError('不应抽签决定接话')):
                out=self.say('今天阳光正好，适合赏花','101',i*700)
            self.assertEqual(out.get('reason'),'pass')
            prompt,ctx=self.log[-1]
            self.assertEqual(ctx['route'],'join')
            self.assertEqual(ctx['initiative'],expected)
            self.assertIn('initiative',prompt)
            self.assertIn('pass',prompt)
            self.assertTrue(ctx.get('may_bridge'))  # drifting is hers to decide
            self.assertIn('unprompted_24h',ctx['room_facts'])
            self.assertNotIn('moderation_choices',ctx)
            old=len(self.log)
            self.say('花开得正盛','102',i*700+1)
            self.assertEqual(len(self.log),old)

    def test_model_can_choose_to_join(self):
        self.start()
        self.answer=dict(move='react',text='风一吹花瓣就落满公园了')
        out=self.say('我想去公园附近赏花')
        self.assertEqual(out['status'],'draft')
        self.assertEqual(out['route'],'join')
        self.assertEqual(len(self.log),1)

    def test_locks_and_stop(self):
        self.start()
        self.bot=self.create(direct_only=True,join_rate=1)
        self.say('朋友们今天花开了')
        self.bot=self.create(join_rate=0)
        self.say('朋友们今天花开了')
        self.bot=self.create(join_rate=1)
        self.say('今天不要再回我了')
        self.say('大肥鱼，别回了')
        self.say('换个话题吧，出去散步')
        self.say('花开的时候出去散步','102',after=1)
        self.assertEqual(self.log,[])

    def test_people_and_sleep(self):
        self.start()
        self.bot=self.create(join_rate=1)
        self.say([dict(type='at',data=dict(qq='102')),dict(type='text',data=dict(text='今天一起去赏花吧'))])
        self.say('小李，今天一起去赏花吧')
        self.say([dict(type='reply',data=dict(id='1')),dict(type='text',data=dict(text='你说的公园在哪里？'))])
        rhythm.set_schedule(self.db,[('00:00','sleep')])
        self.say('大肥鱼，今天准备去赏花吗？')
        self.assertEqual(self.log,[])

    def test_bridge_is_optional_without_a_random_slot(self):
        self.bot=self.create(bridge_rate=0)
        self.answer=dict(move='answer',text='春天的公园最适合看玉兰',topic='赏花')
        d=self.say('大肥鱼，周末打算去公园看花')
        self.assertTrue(self.bot.claim(d['token'],NOW))
        self.assertTrue(self.bot.settle(d['token'],'999',NOW))
        self.answer=dict(move='bridge',text='公园的玉兰花开了，旁边那家小店也到了卖青团的季节',
                         point='附近小店的青团',bridge='公园赏花和玉兰')
        with patch.object(turns,'chance',side_effect=AssertionError('不应抽签决定转题')):
            out=self.say('公园附近的路上花也开了',after=15)
        self.assertEqual(out.get('move'),'bridge',out)
        self.assertEqual(self.log[-1][1]['route'],'follow')
        self.assertTrue(self.log[-1][1]['may_bridge'])
        self.assertNotIn('优先用 move=bridge',str(self.log[-1][1]))
        self.assertEqual(len(self.log),2)

    def test_guard_question_and_distress(self):
        self.bot=self.create(bridge_rate=1)
        self.answer=dict(move='answer',text='公园的玉兰刚开花')
        d=self.say('大肥鱼，想去公园看看玉兰')
        self.bot.claim(d['token'],NOW)
        self.bot.settle(d['token'],'999',NOW)
        self.answer=dict(move='pass')
        self.say('我今天真的很难受，去不了公园',after=10)
        self.assertFalse(self.log[-1][1]['may_bridge'])
        self.say('公园的玉兰什么时候开呢？',after=15)
        self.assertFalse(self.log[-1][1]['may_bridge'])

    def test_no_ambient_when_budget_is_low(self):
        self.start()
        self.bot=self.create(join_rate=1)
        self.bot.model.usage=lambda now:dict(calls=98,daily_calls=100,charged_tokens=12,daily_tokens=250000)
        self.say('大家一起去公园赏花')
        self.assertFalse(self.log)
        self.say('大肥鱼，公园在哪？')
        self.assertEqual(len(self.log),1)

    def test_private_topics_and_direct_reentry(self):
        self.start()
        self.bot=self.create(join_rate=1)
        self.say('我的手机号码不方便说')
        self.say('还是不要再聊之前的事了')
        self.assertFalse(self.log)
        self.say('大肥鱼，今天先不要插话了')
        self.assertFalse(self.log)
        self.say('我们去公园附近看看')
        self.assertFalse(self.log)
        self.say('大肥鱼，公园现在还有花吗？',after=10)
        self.assertEqual(self.log[-1][1]['route'],'direct')

    def test_bridge_needs_a_real_link(self):
        off=dict(move='bridge',text='我们去研究咖啡豆吧',bridge='换个咖啡豆的话题')
        self.assertTrue(curiosity.validate(off,dict(direct_text='公园的路上有花',own_recent=['公园有玉兰'])))
        self.assertFalse(curiosity.validate(dict(move='pass'),{}))

    def test_focus_and_budget_contention(self):
        import threading
        self.start()
        self.bot=self.create(join_rate=1)
        rhythm.set_schedule(self.db,[('00:00','focus')])
        self.say('今天来看花吧')
        # Focus no longer blocks a look; she sees it in state and decides.
        self.assertEqual(self.log[-1][1]['state']['activity'],'专注')
        self.log.clear()
        self.db.execute("DELETE FROM idle WHERE kind='join'")
        rhythm.set_schedule(self.db,[('00:00','chat')])
        self.bot.model.usage=lambda _:self.fail('不应争用正在结算的模型记录')
        gate=threading.Lock()
        self.bot.studio=SimpleNamespace(meter_gate=gate)
        with gate:self.say('今天来看花吧')
        self.assertFalse(self.log)

    def test_web_roundtrip(self):
        js=r"""
        import assert from 'node:assert/strict';
        import voice from './web/ui-voice.mjs';
        import persona from './web/ui-persona.mjs';
        import {createApp} from './web/ui-store.mjs';

        function open(join) {
          const calls = [];
          const app = createApp({api: async (route, body) => { calls.push([route, body]); return {}; }});
          app.S = {connected: true, settings: {join, bridge: 73, curiosity: false}, controls: {mate: true}};
          app.room = 'room-demo';
          app.open = () => {};
          app.close = () => {};
          return {app, calls};
        }

        const {app, calls} = open(17);
        const rendered = String(voice.view(app).body);
        const options = [...rendered.matchAll(/<input[^>]*value="(\d+)"[^>]*data-change="join"([^>]*)>/g)];
        assert.deepEqual(options.map(m => [Number(m[1]), /\bchecked\b/.test(m[2])]), [[0, false], [4, false], [12, true], [28, false]]);
        assert.equal(app.S.settings.join, 17);
        assert.deepEqual(calls, []);
        assert.doesNotMatch(String(persona.view(app).body), /顺势转题|好奇心|type="range"|settings\.join/);
        persona.actions.edit(app, {dataset: {arg: 'persona'}});
        persona.actions['text-type'](app, {value: '说话克制'});
        await persona.actions['text-save'](app);
        assert.deepEqual(calls, [['settings', {room: 'room-demo', patch: {persona: '说话克制'}}]]);
        assert.equal(app.S.settings.join, 17);

        const variants = [[17, calls[0][1].patch]];
        for (const level of [0, 4, 12, 28]) {
          const {app, calls} = open(level === 12 ? 4 : 17);
          await voice.actions.join(app, {value: String(level)});
          assert.deepEqual(calls, [['settings', {room: 'room-demo', patch: {join: level}}]]);
          variants.push([level, calls[0][1].patch]);
        }
        console.log(JSON.stringify(variants));
        process.exit(0);
        """
        changes=json.loads(subprocess.check_output(['node','--input-type=module','-e',js],cwd=ROOT,text=True))
        self.assertEqual([expected for expected,_ in changes],[17,0,4,12,28])
        for expected,patchrow in changes:
            merged=studio.validate_settings(dict(studio.DEFAULTS,join=17,bridge=73,curiosity=False),patchrow)
            self.assertEqual(merged['join'],expected)
            self.assertEqual(merged['bridge'],73)
            self.assertFalse(merged['curiosity'])


if __name__=='__main__':unittest.main()


class HabitsAreHers(unittest.TestCase):
    setUp, create, generate, say = Initiative.setUp, Initiative.create, Initiative.generate, Initiative.say

    def test_single_speaker_and_own_recent_line_reach_the_model(self):
        self.answer=dict(move='pass')
        self.say('今天的云好像棉花糖','101')
        self.assertEqual(self.log[-1][1]['room_facts']['people_talking_5min'],1)

    def test_look_interval_follows_initiative(self):
        for rate,gap in ((.04,600),(.12,180),(.28,75)):
            self.db.execute("DELETE FROM idle")
            self.bot=self.create(join_rate=rate)
            self.log.clear()
            self.say('今天的云好像棉花糖','101',0)
            self.say('像刚出锅的那种','101',gap-1)
            self.assertEqual(len(self.log),1,rate)
            self.say('风一吹就散了','101',gap+1)
            self.assertEqual(len(self.log),2,rate)
            self.count+=10

    def test_feedback_counts_answered_unprompted_lines(self):
        self.bot=self.create(join_rate=.28)
        self.answer=dict(move='react',text='棉花糖味的云')
        d=self.say('今天的云好像棉花糖','101')
        self.assertTrue(self.bot.claim(d['token'],NOW))
        self.assertTrue(self.bot.settle(d['token'],'999',NOW))
        self.answer=dict(move='pass')
        self.say('哈哈哈对','102',30,message=[dict(type='reply',data=dict(id='999')),dict(type='text',data=dict(text='哈哈哈对'))])
        self.db.execute("DELETE FROM idle")
        self.say('明天还会这样吗','103',400)
        facts=self.log[-1][1]['room_facts']['unprompted_24h']
        self.assertEqual(facts,dict(said=1,answered=1))
