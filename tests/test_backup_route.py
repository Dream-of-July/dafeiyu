"""No network, no messaging. Charges are recorded in a throwaway ledger."""
import json,re,unittest,threading,sqlite3,time
from pathlib import Path
from unittest.mock import patch
from types import SimpleNamespace as NS
from luo import card_worker,studio,model

class Routing(unittest.TestCase):
    def setUp(self):
        db=sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        db.execute("CREATE TABLE ops(ts,lane,task,outcome,prompt,completion,charged)")
        self.s=NS(session=dict(lane='local',base='http://127.0.0.1:18766/v1',model='gpt-6.1-terra'),
            links=NS(status=lambda:dict(available=True,subscription=False)),
            meter=db,meter_gate=threading.Lock(),stop=threading.Event(),halt=threading.Event(),
            settings=dict(daily=2,tokens=100000))
        self.pool=studio.Pool(self.s)
        self.success=dict(choices=[dict(finish_reason='stop',message=dict(role='assistant',content='{}'))],
                          usage=dict(total_tokens=5,prompt_tokens=3,completion_tokens=2))
    def call(self,code='http_424'):
        with patch.object(model,'_post',side_effect=[model.ModelError(code),self.success]) as post:
            self.post=post
            return self.pool.generate('sys',{},[],int(time.time()))
    def test_a_picture_is_converted_before_the_line_is_taken(self):
        busy=[]
        def convert(uri):
            busy.append(self.s.meter_gate.locked())
            return uri
        with patch.object(studio.preview_image,'model_image',convert),patch.object(model,'_post',return_value=self.success):
            self.pool.client.vision_enabled=True
            self.pool.generate('sys',{},['data:image/jpeg;base64,/9j/'],int(time.time()))
        self.assertEqual(busy,[False])
    def test_bill_both(self):
        self.assertEqual(self.call(),{})
        self.assertEqual(self.pool.billed,2)
        self.assertEqual(self.s.meter.execute('SELECT outcome FROM ops').fetchall(),[('http_424',),('ok',)])
    def test_no_ambiguous_repeat(self):
        for code in ('http_502','http_503'):
            with self.assertRaisesRegex(model.ModelError,code):self.call(code)
            self.assertEqual(self.post.call_count,1)
    def test_recheck_budget(self):
        self.s.settings['daily']=1
        with self.assertRaisesRegex(model.ModelError,'budget'):self.call()
        self.assertEqual(self.post.call_count,1)
    def test_recheck_guard(self):
        self.pool.guard=iter([True,False]).__next__
        with self.assertRaisesRegex(model.ModelError,'interrupted'):self.call()
        self.assertEqual(self.post.call_count,1)
    def test_nothing_goes_to_a_stranger_on_the_gateway_port(self):
        self.s.session['key']='fixture'
        self.pool,down=studio.Pool(self.s),[True]
        self.s.links.down=lambda:down[0]
        with patch.object(model,'_post',return_value=self.success) as post:
            with self.assertRaisesRegex(model.ModelError,'transport'):self.pool.generate('sys',{},[],int(time.time()))
            with self.assertRaisesRegex(model.ModelError,'transport'):self.pool.develop('s',[dict(role='user',content='{}')])
            post.assert_not_called()
            self.assertEqual((self.pool.billed,self.pool.usage(time.time())['calls']),(0,0))
            down[0]=False
            self.assertEqual(self.pool.generate('sys',{},[],int(time.time())),{})
    def long_call(self,**kw):
        with patch.object(model,'_post',return_value=self.success) as post:
            self.pool.develop('只输出 JSON',[dict(role='user',content='{}')],**kw)
        return json.loads(post.call_args.args[2])['max_tokens']
    def test_long_call_uses_the_size_the_gateway_accepts(self):
        gateway=(Path(__file__).resolve().parents[1]/'web/plan.mjs').read_text()
        accepted=int(re.search(r'devOutput=(\d+)',gateway).group(1))
        for cap in (800,4000,card_worker.MAX_OUTPUT,8000):
            self.assertEqual(self.long_call(max_output_tokens=cap),accepted)
        self.s.session['base']='http://127.0.0.1:9/v1'
        self.assertEqual(self.long_call(max_output_tokens=800),800)
    def test_not_switched(self):
        self.s.links.status=lambda:dict(available=True,subscription=True)
        with self.assertRaisesRegex(model.ModelError,'http_424'):self.call()
        self.assertEqual(self.post.call_count,1)
