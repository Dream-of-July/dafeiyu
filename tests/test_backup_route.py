"""No network, no messaging. Charges are recorded in a throwaway ledger."""
import json,re,sys,unittest,threading,sqlite3,time
from pathlib import Path
from unittest.mock import patch
from types import SimpleNamespace as NS
from luo import anthropic,api_profiles,card_worker,mate_tools,studio,model

class Routing(unittest.TestCase):
    def setUp(self):
        db=sqlite3.connect(':memory:',check_same_thread=False)  # as in the service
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
    def test_a_second_long_call_waits_for_the_first(self):
        self.s.dev_gate,running,most=threading.Lock(),[],[]
        def post(*args,**kw):
            running.append(1);most.append(len(running));time.sleep(.2);running.pop()
            return self.success
        with patch.object(model,'_post',side_effect=post):
            jobs=[threading.Thread(target=self.pool.develop,args=('s',[dict(role='user',content='{}')])) for _ in range(2)]
            for job in jobs:job.start()
            for job in jobs:job.join(5)
        self.assertEqual(most,[1,1])
    def test_a_long_call_that_waited_for_another_is_still_repeated_on_the_backup_key(self):
        clock=[0.0]
        class Held:
            """The other long call ends after 20 seconds."""
            def acquire(self,timeout):clock[0]+=20;return True
            def release(self):pass
        self.s.dev_gate=Held()
        refused=model.ModelError('http_424')
        with patch.object(studio.time,'monotonic',lambda:clock[0]),\
                patch.object(model,'_post',side_effect=[refused,self.success]) as post:
            self.pool.develop('s',[dict(role='user',content='{}')])
        self.assertEqual(post.call_count,2)
    def test_a_lookup_step_gets_only_the_time_that_is_left(self):
        usual=self.pool.client.timeout
        with patch.object(mate_tools,'_SECONDS',2):
            step=mate_tools._Model(self.pool,mate_tools._Clock(lambda:True))
        with patch.object(model,'_post',return_value=self.success) as post:
            self.assertEqual(step.generate('sys',{},[],int(time.time())),{})
        self.assertLess(post.call_args.args[3],2.001)  # A clock that has not moved leaves a rounding error.
        self.assertEqual(self.pool.client.timeout,usual)
    def test_a_failed_paid_line_hands_this_reply_to_the_subscription(self):
        from luo import controls
        self.s.controls=dict(controls.DEFAULTS,paidFirst=True)
        state=dict(available=True,subscription=True,selected='subscription',activeModel=controls.BASE)
        self.s.links.status=lambda:state
        self.assertEqual(self.call(),{})
        self.assertEqual(self.post.call_count,2)
        line=self.pool._dev_default(state)
        self.assertEqual(line[0],'subscription')
        self.assertEqual(self.pool._dev_default(dict(state,selected='api'))[0],'openai')
        state['selected']='blocked'
        self.s.settings['daily']=9
        with self.assertRaisesRegex(model.ModelError,'http_424'):self.call()
    def test_not_switched(self):
        self.s.links.status=lambda:dict(available=True,subscription=True)
        with self.assertRaisesRegex(model.ModelError,'http_424'):self.call()
        self.assertEqual(self.post.call_count,1)


def wait_for(check):
    end=time.monotonic()+5
    while not check():
        if time.monotonic()>end:raise AssertionError('never happened')
        time.sleep(.005)

class Sender:
    """Stands in for the network. A call named in `held` is answered when its event is set."""
    def __init__(self):self.lock,self.now,self.most,self.held,self.seen,self.waits=threading.Lock(),0,0,{},[],{}
    def __call__(self,endpoint,key,body,timeout,*args,**kw):
        text=json.dumps(json.loads(body),ensure_ascii=False)
        name=re.search(r'call-(\w+)',text).group(1)
        with self.lock:
            self.now+=1;self.most=max(self.most,self.now)
            self.seen.append(name);self.waits[name]=timeout
        try:
            if name in self.held and not self.held[name].wait(5):raise AssertionError('held too long')
            if name.startswith('bad'):raise model.ModelError('http_502')
            prompt=10**(len(name)+1)
            if 'anthropic' in endpoint[1]:
                return dict(type='message',role='assistant',stop_reason='end_turn',content=[dict(type='text',text='{}')],
                            usage=dict(input_tokens=prompt,output_tokens=len(name)))
            return dict(choices=[dict(finish_reason='stop',message=dict(role='assistant',content='{}'))],
                        usage=dict(prompt_tokens=prompt,completion_tokens=len(name),total_tokens=prompt+len(name)))
        finally:
            with self.lock:self.now-=1

class TwoAtOnce(unittest.TestCase):
    def setUp(self):
        db=sqlite3.connect(':memory:',isolation_level=None,check_same_thread=False,cached_statements=0)  # as in the service
        self.addCleanup(db.close)
        db.execute("CREATE TABLE ops(ts,lane,task,outcome,prompt,completion,charged)")
        self.s=NS(session=dict(lane='local',base='http://127.0.0.1:18766/v1',model='gpt-6.1-terra'),links=None,
            meter=db,meter_gate=studio.CallGate(),stop=threading.Event(),halt=threading.Event(),
            settings=dict(daily=100,tokens=10**8))
        self.sender=self.enterContext(patch.object(model,'_post',new_callable=Sender))
        self.results={}
        self.threads=[]
        self.addCleanup(lambda:[t.join(6) for t in self.threads])
    def start(self,name,pool=None,**kw):
        pool=pool or studio.Pool(self.s)
        def run():
            try:self.results[name]=pool.generate('call-'+name,dict(task=name),[],int(time.time()),**kw)
            except Exception as e:self.results[name]=getattr(e,'code',type(e).__name__)
        t=threading.Thread(target=run,daemon=True)
        self.threads.append(t)
        t.start()
        return t
    def hold(self,*names):
        for name in names:
            event=self.sender.held[name]=threading.Event()
            self.addCleanup(event.set)
    def background(self,**more):
        pool=studio.Pool(self.s)
        pool.background=True
        vars(pool).update(more)
        return pool
    def sent(self,*names):wait_for(lambda:set(names)<=set(self.sender.seen))
    def ops(self):
        return {r[0]:r[1:] for r in self.s.meter.execute('SELECT task,outcome,prompt,completion,charged FROM ops')}

    def test_two_calls_overlap_and_each_pays_for_itself(self):
        clients=dict(a=None,bb=anthropic.ClaudeModel(self.s.meter,env=dict(ANTHROPIC_API_KEY='k',LUO_CLAUDE_MODEL='claude-sonnet-4-5',
                                                                         LUO_ALLOW_REMOTE='1')),
                     ccc=api_profiles.PaidModel(self.s,dict(LUO_BASE_URL='https://api.openai.com/v1',LUO_MODEL='gpt-5-mini',LUO_API_KEY='k',
                         LUO_ALLOW_REMOTE='1'),selection=(dict(id='fixture',base='https://api.openai.com/v1',model='gpt-5-mini',style='chat'),'k')))
        for first,second in (('a','bb'),('bb','ccc'),('ccc','a')):
            self.s.meter.execute('DELETE FROM ops');self.sender.seen.clear()
            pools={}
            for name in (first,second):
                pool=pools[name]=studio.Pool(self.s)
                if clients[name]:pool.client=clients[name]
            self.hold(first,second)
            self.start(first,pools[first]);self.sent(first)
            self.start(second,pools[second]);self.sent(first,second)  # sent while the first is still open
            self.sender.held[second].set()
            wait_for(lambda:second in self.ops())
            self.assertNotIn(first,self.ops())
            self.sender.held[first].set()
            wait_for(lambda:first in self.ops())
            for name in (first,second):
                prompt,output=10**(len(name)+1),len(name)
                self.assertEqual(self.ops()[name],('ok',prompt,output,prompt+output))
                self.assertEqual((pools[name].billed,pools[name].reported),(1,prompt+output))
        for t in self.threads:t.join(5)
        row=studio.Pool(self.s).usage(time.time())
        self.assertEqual((row['calls'],row['reserved_tokens'],row['charged_tokens']),(6,0,2*(101+1002+10003)))
        self.assertEqual(self.sender.most,2)

    def test_a_third_call_waits_for_a_place(self):
        self.hold('a','b')
        for name in 'abc':self.start(name);name!='c' and self.sent(name)
        wait_for(lambda:self.s.meter_gate.waiting)
        self.assertEqual(self.sender.seen,['a','b'])
        self.sender.held['b'].set()
        self.sent('c')
        self.sender.held['a'].set()
        for t in self.threads:t.join(5)
        self.assertEqual((self.sender.most,self.results),(2,dict(a={},b={},c={})))

    def test_daily_limits_hold_with_many_threads(self):
        for daily,tokens,most in ((7,10**8,7),(100,None,3)):
            with self.subTest(daily=daily,tokens=tokens):
                pool=studio.Pool(self.s)
                self.s.meter.execute('DELETE FROM luo_model_usage')
                self.sender.seen.clear();self.results.clear()
                if tokens is None:  # Room for three until one of them is answered.
                    tokens=3*pool.client._request('call-a00',dict(task='a00'),[])[2]
                    self.sender.held={f'a{i:02}':threading.Event() for i in range(12)}
                self.s.settings.update(daily=daily,tokens=tokens)
                peak=[]
                real=model.Model._reserve
                def reserve(client,day,amount,images=0,**kw):
                    real(client,day,amount,images,**kw)
                    peak.append(client.usage(time.time())['charged_tokens'])
                with patch.object(model.Model,'_reserve',reserve),patch.object(self.s,'meter_gate',threading.Semaphore(12)):
                    ts=[self.start(f'a{i:02}') for i in range(12)]  # more than the gate would let through
                    wait_for(lambda:len(self.results)+self.sender.now==12)
                    for event in self.sender.held.values():event.set()
                    for t in ts:t.join(5)
                self.assertEqual(sorted(map(str,self.results.values())),['budget']*(12-most)+['{}']*most)
                self.assertEqual(len(self.sender.seen),most)
                self.assertLessEqual(max(peak),tokens)

    def test_a_refusal_is_not_hidden_by_a_write_of_the_other_call(self):
        client=studio.Pool(self.s).client
        client.daily_calls=0
        stop,granted,switch=threading.Event(),[],sys.getswitchinterval()
        def write():
            while not stop.is_set():self.s.meter.execute("INSERT INTO ops VALUES(1,'','','',0,0,0)")
        writers=[threading.Thread(target=write,daemon=True) for _ in range(2)]
        sys.setswitchinterval(1e-6)
        try:
            for t in writers:t.start()
            for _ in range(3000):
                try:client._reserve('2026-01-01',1)
                except model.ModelError:continue
                granted.append(1)
        finally:
            stop.set()
            for t in writers:t.join(5)
            sys.setswitchinterval(switch)
        self.assertEqual(granted,[])

    def test_background_work_never_takes_both_places(self):
        self.hold('job')
        self.start('job',self.background());self.sent('job')
        self.start('job2',self.background())
        for name in ('p','q'):  # Replies keep going through the other place.
            self.start(name).join(5)
            self.assertEqual(self.results.get(name),{})
        self.assertEqual(self.sender.seen,['job','p','q'])
        self.sender.held['job'].set()
        self.sent('job2')

    def test_replies_go_before_background_work(self):
        self.hold('a','b','c')
        for name in 'ab':self.start(name);self.sent(name)
        job=self.background()
        self.start('job',job)
        self.start('c')
        wait_for(lambda:self.s.meter_gate.waiting)
        self.sender.held['a'].set();self.sent('c')
        self.assertNotIn('job',self.sender.seen)
        self.sender.held['b'].set()
        self.sent('job')

    def test_a_waiting_reply_keeps_its_turn_between_two_tries(self):
        self.hold('a','job','c')
        self.start('a');self.sent('a')
        self.start('job',self.background());self.sent('job')
        self.start('job2',self.background())
        reply=studio.Pool(self.s)
        def guard():  # asked every half second, outside the line; the first job ends meanwhile
            if 'job' not in self.results:
                self.sender.held['job'].set()
                wait_for(lambda:'job' in self.results)
                time.sleep(.1)
            return True
        reply.guard=guard
        self.start('c',reply);self.sent('c')
        self.assertEqual(self.sender.seen,['a','job','c'])
        self.sender.held['c'].set();self.sent('job2')
        self.sender.held['a'].set()
        for t in self.threads:t.join(5)
        gate=self.s.meter_gate
        self.assertEqual((gate.used,gate.jobs,gate.waiting),(0,0,0))

    def test_a_waiting_share_makes_room_as_soon_as_somebody_writes(self):
        self.hold('job')
        quiet=[True]
        self.start('job',self.background());self.sent('job')
        share=self.start('share',self.background(guard=lambda:quiet[0]))
        time.sleep(.05)
        self.assertNotIn('share',self.results)
        quiet[0]=False
        share.join(2)
        self.assertEqual((self.results.get('share'),self.sender.seen),('interrupted',['job']))
        self.assertEqual((self.s.meter_gate.used,self.s.meter_gate.jobs),(1,1))

    def test_a_failed_call_leaves_the_other_alone(self):
        self.hold('a','bad')
        pool=studio.Pool(self.s)
        self.start('a',pool);self.sent('a')
        self.start('bad',pool,seconds=3);self.sent('a','bad')
        self.assertLessEqual(self.sender.waits['bad'],3)
        self.assertEqual((self.sender.waits['a'],pool.client.timeout),(45,45))
        pool.guard=lambda:False
        self.sender.held['bad'].set()
        self.threads[1].join(5)
        self.assertEqual(self.results,dict(bad='http_502'))
        self.sender.held['a'].set()
        self.threads[0].join(5)
        self.assertEqual(self.results['a'],{})
        self.assertEqual({k:v[0] for k,v in self.ops().items()},dict(a='ok',bad='http_502'))
        self.assertEqual(self.ops()['a'][1:],(100,1,101))
        self.assertFalse(self.s.meter_gate.locked())
        self.assertEqual(pool.usage(time.time())['reserved_tokens'],0)

    def test_a_reply_that_runs_out_of_time_in_the_line_gives_nothing_back_it_did_not_take(self):
        self.hold('a','b')
        for name in 'ab':self.start(name);self.sent(name)
        self.start('late',seconds=.05).join(5)
        self.assertEqual(self.results['late'],'TimeoutError')
        gate=self.s.meter_gate
        self.assertEqual((gate.used,gate.waiting),(2,0))

    def test_a_call_that_could_not_be_settled_was_still_sent(self):
        pool,free=studio.Pool(self.s),[]
        pool.no_charge=lambda:free.append(1)
        with patch.object(model.Model,'_settle',side_effect=sqlite3.OperationalError('disk I/O error')):
            self.start('a',pool).join(5)
        reserve=pool.usage(time.time())['charged_tokens']
        self.assertGreater(reserve,0)
        self.assertEqual((self.results,free,pool.billed),(dict(a='OperationalError'),[],1))
        self.assertEqual(self.ops()['a'][1:],(0,0,reserve))

    def test_one_call_is_as_before(self):
        pool=studio.Pool(self.s)
        self.start('a',pool).join(5)
        self.assertEqual((self.results,self.ops()),(dict(a={}),dict(a=('ok',100,1,101))))
        self.s.settings['daily']=1
        pool.no_charge=lambda:self.results.update(free=True)
        self.start('b',pool).join(5)
        self.assertEqual((self.results['b'],self.results['free'],pool.billed,len(self.ops())),('budget',True,1,1))

class Places(unittest.TestCase):
    def test_saving_the_model_needs_both_places(self):
        gate=studio.CallGate()
        for place in (gate,gate.background):
            with place:
                self.assertTrue(gate.locked())
                self.assertFalse(gate.everything.acquire(blocking=False))
        self.assertTrue(gate.everything.acquire(blocking=False))
        self.assertFalse(gate.acquire(blocking=False) or gate.background.acquire(blocking=False))
        gate.everything.release()
        self.assertFalse(gate.locked())
        self.assertEqual((gate.used,gate.jobs,gate.waiting),(0,0,0))
