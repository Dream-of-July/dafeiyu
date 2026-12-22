"""Synthetic groups. No model, transport, or live files."""
from types import SimpleNamespace
import unittest
import test_emoji_library as fixture
from luo import engine, rhythm, live, biography, moderation

class Pipeline(unittest.TestCase):
    def setUp(self):
        fx=fixture.Checks()
        fx.setUp()
        self.addCleanup(fx.doCleanups)
        self.fx=fx
        self.db=fx.db
        self.now=1780290000
        self.calls=[]
        live._init(self.db,'900')
        rhythm.set_schedule(self.db,[('00:00','chat')])
        self.engine=engine.Engine(self.db,engine.Config('900',frozenset({'10','20'}),curiosity=False,july='909'),
            SimpleNamespace(generate=self.generate),album=fx.gallery)
        self.engine.controls['writer']=False  # Single-call planner fixture.
        self.engine.moderator=SimpleNamespace(status=lambda _:dict(available=True))
        self.response=dict(move='react',text='哈哈哈笑死。',signal='tease')
    def generate(self,system,ctx,images,now):
        self.calls.append(ctx)
        return self.response
    def event(self,text,uid='101',room='10',prefix=None):
        self.now+=10
        parts=[dict(type='at',data=dict(qq='900'))] if prefix is None else prefix
        return self.engine.hear(dict(group_id=room,user_id=uid,message_id=str(self.now),self_id='900',
            time=self.now,message_type='group',post_type='message',message=parts+[dict(type='text',data=dict(text=text))]),self.now)
    def test_album_and_background(self):
        k,=self.fx.observe()
        self.fx.gallery.review('10',k,'approved','会心一笑')
        biography.observe(self.db,'10','101','55','我是设计师',self.now)
        d=self.event('哈哈哈这也行')
        self.assertEqual(d.get('text'),'哈哈哈笑死',d)
        self.assertIn('设计师',str(self.calls[-1]['speaker_background']))
        self.assertEqual(d['sticker'],k)
        msg=self.engine.claim(d['token'],self.now)
        self.assertEqual([x['type'] for x in msg['params']['message']],['text','image'])
        self.engine.settle(d['token'],'722',self.now)
        self.assertFalse(self.fx.gallery.offer(self.db,'10','会心一笑',self.now+15))
        self.assertFalse(biography.context(self.db,'20','101',self.now))
    def test_closeness_shapes_the_tone_but_its_number_stays_out(self):
        self.db.execute('INSERT INTO rhythm_person(room,member,stamp,familiar) VALUES(?,?,?,?)', ('10','101',self.now,.4766666))
        self.event('你对我好感度多少')
        state=self.calls[-1]['state']
        self.assertIn('熟人之间省掉客套',state['tone'])
        self.assertNotIn('familiarity',state)
        self.assertNotIn('476',str(self.calls[-1]))
    def test_model_can_pick_unprompted_emotion(self):
        key,=self.fx.observe()
        self.fx.gallery.review('10',key,'approved','围观')
        self.response=dict(move='react',text='前排留个位',sticker_mood='围观')
        d=self.event('今天轮到我来讲那天的故事了')
        self.assertIn('围观',self.calls[-1]['sticker_moods'])
        self.assertEqual(d['sticker'],key)
        self.assertEqual([x['type'] for x in self.engine.claim(d['token'],self.now)['params']['message']],['text','image'])
    def test_model_can_decline_even_on_match(self):
        key,=self.fx.observe()
        self.fx.gallery.review('10',key,'approved','会心一笑')
        self.response.update(sticker_mood='不用')
        self.assertFalse(self.event('哈哈哈这也行')['sticker'])
    def test_note(self):
        self.assertTrue(biography.amend(self.db,'10','101','在准备展览',self.now,''))
        self.event('最近怎么样')
        self.assertIn('准备展览',str(self.calls[-1]['speaker_background']))
        key=biography.profile(self.db,'10','101',self.now)['background'][0]['id']
        self.assertTrue(biography.forget(self.db,'10','101',key))
        self.event('还有呢')
        self.assertNotIn('speaker_background',self.calls[-1])
    def test_second_direct_incident_only(self):
        self.response=dict(move='pass',signal='insult',evidence='傻逼',moderation='mute')
        for who,where in [('101','10'),('102','10'),('101','20'),('909','10'),('909','10')]:
            self.event('你是傻逼',who,where)
            self.assertIsNone(self.engine.management)
        self.event('你是傻逼')
        self.assertIsNotNone(self.engine.management)
        self.assertEqual(moderation._suggest(*self.engine.management[4:]),'mute')
    def test_excluded(self):
        self.response=dict(move='pass',signal='insult',evidence='傻逼',moderation='mute')
        self.event('你是傻逼',prefix=[dict(type='reply',data=dict(id='44')),dict(type='at',data=dict(qq='900'))])
        self.event('他说你是傻逼')
        self.event('你是傻逼')
        self.assertIsNone(self.engine.management)
    def test_audit_on_listen(self):
        self.engine.cfg=engine.Config('900',frozenset({'10'}),curiosity=False,join_rate=0)
        self.event('你就是个傻逼',prefix=[])
        self.assertIsNotNone(self.engine.review)
        self.assertEqual(self.calls,[])
