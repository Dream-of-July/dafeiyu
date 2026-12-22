import json
import sqlite3
import unittest
from threading import RLock
from types import SimpleNamespace
from luo.timeline import channel, key

from luo import controls, threads, turns, memory
from luo.engine import Config, Engine


def line(i, who, body, **kw):
    return dict(mid=str(i), seq=i, ts=i, speaker=who, body=body, **kw)


class Threads(unittest.TestCase):
    def test_priority(self):
        history = [line(1,'p1','雪山路线'), line(2,'p2','橙子价格'), line(3,'p3','电影排期')]
        for reason, who, text, attrs, expected in [
            ('quote','p3','橙子价格',dict(reply_to='1',mentions=['p2']),'t1'),
            ('mention','p3','雪山路线',dict(mentions=['p2']),'t2'),
            ('mention','p3','小乙，怎么走',{},'t2'),
            ('same speaker','p3','雪山路线',{},'t3'),
            ('overlap','p4','雪山路线改了吗',{},'t1'),
            ('new','p4','天气如何',{},'t4')]:
            result = threads.group(history,line(4,who,text,**attrs),{'p2':'小乙'})
            self.assertEqual((result['current'],result['reason']),(expected,reason))

    def test_limits(self):
        for gap in (90,91):
            r=threads.group([line(1,'p1','甲')],line(1+gap,'p1','乙'))
            self.assertEqual(r['reason'],'same speaker' if gap==90 else 'new')
        r=threads.group([line(1,'p1','甲')],line(482,'p2','乙',reply_to='1'))
        self.assertEqual((len(r['threads']),r['reason']),(1,'new'))
        r=threads.group([line(i,f'p{i}','甲') for i in range(1,10)],line(10,'p10','乙'))
        self.assertEqual(len(r['threads']),5)
        self.assertEqual(r['current'],'t10')
        r=threads.group([line(i,'p1','甲') for i in range(1,46)],line(46,'p2','乙',reply_to='6'))
        t=r['threads'][0]
        self.assertEqual((t['first'],t['last'],t['count'],len(t['lines'])),(6,46,41,6))

    def test_budget(self):
        history=[line(i,'p'+str(i%5),'"雪\n'*600) for i in range(1,41)]
        view=threads.project(threads.group(history,line(41,'p1','乙')),41)
        self.assertLessEqual(len(json.dumps(view,ensure_ascii=False)),2600)
        self.assertLessEqual(len(view['recent']),8)
        self.assertTrue(all(len(t['lines'])<=2 for t in view['threads']['others']))

    def test_history_metadata(self):
        db=sqlite3.connect(':memory:')
        memory.init(db,'99')
        scope=channel('12',None)
        peers=[memory.handle(db,'12',str(i)) for i in range(1,7)]
        for i,who in enumerate([*peers[:4],'self',peers[5],peers[5]],1):
            db.execute("INSERT INTO lines VALUES(NULL,'12',?,?,?,?,?,?,?)",
                       (str(i),who,chr(0x4e00+i),i,str(i),'self' if who=='self' else 'human','direct'))
        timeline=SimpleNamespace(lock=RLock(),withdrawn=lambda room,uid,mid:mid=='4',rows={
            key(scope,'3'):dict(parts=[dict(kind='reply',ref=key(scope,'1'))]),
            key(scope,'5'):dict(parts=[dict(kind='at',who=key(scope,'3'))])})
        m=dict(id='6',text='合并内容',reply_to='5',mentions=[])
        view=threads.context(db,'12',7,m,peers[5],'99','助手',timeline)
        self.assertEqual([x['who'] for x in view['recent']],['p1','p3','self'])
        self.assertEqual(view['recent'][1]['reply'],'p1')
        self.assertEqual(view['recent'][2]['@'],['p3'])
        self.assertEqual(view['recent'][2]['at'],'-2s')
        self.assertEqual([t['id'] for t in view['threads']['others']],['t2'])
        db.close()

    def test_validation(self):
        ctx=dict(task='群聊',own_recent=[],threads=dict(current='t2',others=[dict(id='t1')]))
        out=dict(move='answer',text='可以')
        self.assertIsNotNone(turns.validate(out,ctx)[0])
        for value, expected in [('t1','t1'),('t2','t2'),('t99','new')]:
            packet,_=turns.validate(dict(out,thread=value,about='  时间  '),ctx)
            self.assertEqual((packet['thread'],packet['about']),(expected,'时间'))
        for bad in [dict(about=3),dict(about='甲'*101),dict(thread=[])]:
            self.assertIsNone(turns.validate(dict(out,**bad),ctx)[0])

    def test_engine(self):
        class Model:
            def generate(self,system,ctx,*args):
                self.system,self.ctx=system,ctx
                return dict(move='answer',text='下午开门',thread='t1',about='营业时间')
        legacy=dict(controls.DEFAULTS)
        del legacy['threads']
        self.assertTrue(controls.validate(legacy)['threads'])
        for enabled in (False,True):
            model=Model()
            db=sqlite3.connect(':memory:')
            engine=Engine(db,Config('99',frozenset({'12'}),adapt=False,curiosity=False),model)
            engine.controls['writer']=False  # Compare the original planner projections.
            engine.online_until=1000
            engine.controls['threads']=enabled
            engine.hear(dict(group_id=12,user_id=11,message_id=1,message='书店'),100,backfill=True)
            old=memory.context(db,'12','p2','1','几点开门',101,memory.recent(db,'12',101))
            result=engine.hear(dict(group_id=12,user_id=22,message_id=2,
                message='[CQ:reply,id=1][CQ:at,qq=99]几点开门'),101)
            if enabled:
                self.assertEqual(model.ctx['threads']['reason'],'quote')
                self.assertIn('thread',model.system)
            else:
                self.assertNotIn('threads',model.ctx)
                self.assertEqual({k:model.ctx[k] for k in old},old)
                self.assertNotIn(turns.THREAD_GUIDE,model.system)
            claim=engine.claim(result['token'],102)
            self.assertNotIn('营业时间',str(claim))
            self.assertTrue(engine.settle(result['token'],'3',103))
            log=db.execute("SELECT summary FROM lookup_log WHERE mid='3'").fetchone()
            self.assertEqual(bool(log),enabled)
            if enabled:
                self.assertIn('营业时间',log[0])
                self.assertIn('t1',log[0])
            db.close()
