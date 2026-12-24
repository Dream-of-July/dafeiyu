"""Offline evidence, revocation and retry checks. No live stores or web requests."""
import threading
import time
import unittest
from types import SimpleNamespace as NS
from unittest.mock import Mock, patch
from luo import repair_cycle as rc, reading, forge, public_reader as web

B=reading.BILI
W=web._wire('bili','测时 240','春秋工作室',240,'海边散步和云朵')
V='BV17x411w7KC'
D=reading.demo(B)
WIRE='测时 240 · 作者 春秋工作室 · 时长 240 秒 · 海边散步和云朵'

class Evidence(unittest.TestCase):
    def test_duration_is_bound_to_the_duration_field(self):
        j=dict(action=B,spec=D['spec'])
        for timing in ('5 秒','4 秒','245 秒','9:09','04:60','00:04:01','00:03:60','1240秒',''):
            self.assertIn('时长',rc.failure(j,W,WIRE.replace('240 秒',timing)), timing)
        for timing in ('04:00','4：00','0:04:00','240 秒','240s','4分0秒','4 分 0 秒','4 分钟'):
            self.assertFalse(rc.failure(j,W,WIRE.replace('240 秒',timing)), timing)
        self.assertFalse(rc.failure(j,W,'https://example.invalid'))
        self.assertFalse(rc.failure(j,'',''))
        self.assertTrue(rc.failure(j,W,'   '))

    def test_web_fields_and_wrong_generic_output(self):
        j=dict(action='docs.example.org',spec='保留原标题作者简介和正文')
        w=web._wire('html','散步指南','青苔','', '沿河边走','记得带水')
        whole='散步指南 青苔 沿河边走 记得带水'
        self.assertFalse(rc.failure(j,w,whole))
        for f in whole.split():
            self.assertTrue(rc.failure(j,w,whole.replace(f,'')),f)
        j['spec']='读取公开资料'
        self.assertTrue(rc.failure(j,w,'固定结果'))
        self.assertFalse(rc.failure(j,w,'散步指南'))
        j['spec']='提取评分'
        rating=web._wire('json',extra={'score':'9.5'})
        self.assertTrue(rc.failure(j,rating,'无关'))
        self.assertFalse(rc.failure(j,rating,'评分 9.5'))

    def test_diagnostic_failure_does_not_repeat_each_probe(self):
        with patch.object(rc.tool_runtime,'check',side_effect=rc.tool_runtime.RuntimeFault('模拟')) as batch, \
                patch.object(rc.tool_runtime,'run',return_value='') as run:
            result=rc.diagnose(dict(D,action=B),W)
            self.assertIn('为空',result)
            self.assertNotIn('春秋工作室',result)
            batch.assert_called_once()
            run.assert_called_once_with(D['code'],W)
            self.assertFalse(rc.diagnose(dict(D,action=B),W,lambda:False))
            self.assertEqual(run.call_count,1)


class Lifecycle(unittest.TestCase):
    def setUp(self):
        clock=patch.object(rc.time,'time',return_value=1000.0)
        self.clock=clock.start()
        self.addCleanup(clock.stop)
        fetch=patch.object(web,'fetch',return_value=W)
        self.fetch=fetch.start()
        self.addCleanup(fetch.stop)
        self.allowed=True
        self.r=rc.Recovery.__new__(rc.Recovery)
        self.r.cases={}
        self.r.next_cleanup=0
        self.r.write=Mock()
        self.old=dict(D,key='custom_test',action=B,kind='reader',origin='',id='old',
                      status='live',version=1,prior='',examples=reading.cases(B),code="def solve(text):\n    return ''")
        self.jobs={'old':self.old}
        self.data={'active':{'custom_test':'old'},'limit':4}
        self.lab=NS(data=self.data,lock=threading.RLock(),app=NS(rooms=['synthetic'],live_allowed=lambda _:self.allowed),
                    _get=self.jobs.get,_live=lambda k:self.jobs.get(self.data['active'].get(k)),
                    _allowed=lambda _:True,reader_enabled=lambda _:self.allowed,enabled=lambda:True,
                    _save=self.r.sync,_guard=lambda j:self.r.current(j),_used=lambda:0,
                    _scope=lambda *_:rc.digest('synthetic'),request=Mock())
        self.r.lab=self.lab
        def rollback(j,*_):
            j['status']='rolled_back'
            del self.data['active'][j['key']]
        self.lab._rollback=rollback
        self.assertTrue(self.r.report(self.old,rc.digest('synthetic'),False,
            {'host':B,'url':web._VIDEO+V},W,lambda:True))
        self.row=self.r.rows[0]
        self.new=dict(self.old,id='new',incident='old',repair='old',version=2,status='testing',note='复验中',
                      code=D['code'],logs=[])
        self.jobs['new']=self.new
        self.row.update(task='new',attempts=1,status='queued',replacement=2)
        self.assertTrue(self.r.current(self.new))

    def replay(self):
        return self.r.replay(self.new,D['code'])

    def test_real_isolated_replay_no_payload_on_timeline(self):
        self.assertEqual(self.replay(),2+len(D['tests']))
        self.assertEqual(self.row['checks'],2)
        self.assertTrue(self.row['replayed'])
        self.assertNotIn('春秋工作室',str(self.r.state()))
        self.assertNotIn(V,str(self.r.state()))
        self.assertEqual(self.fetch.call_args.args[0],dict(host=B,url=web._VIDEO+V))

    def test_bad_previous_scenario_stops_repair(self):
        regression=D['code'].replace('    parts=[]',"    if f[2]=='小猫午睡':return ''\n    parts=[]")
        with self.assertRaises(forge.Refused):
            self.r.replay(self.new,regression)
        self.fetch.assert_not_called()
        self.assertFalse(self.row['replayed'])

    def test_expiry_during_refresh(self):
        def stale(item,guard):
            self.assertTrue(guard())
            self.clock.return_value=1000+rc.TTL
            self.assertFalse(guard())
            return W
        self.fetch.side_effect=stale
        with self.assertRaises(forge.Refused):self.replay()
        self.assertFalse(self.row['replayed'])
        self.r.service()
        self.assertEqual(self.row['status'],'stopped')
        self.assertEqual(self.new['status'],'stopped')
        self.assertFalse(self.r.cases)

    def test_withdrawn_during_refresh(self):
        def withdrawn(item,guard):
            self.allowed=False
            self.assertFalse(guard())
            return W
        self.fetch.side_effect=withdrawn
        with self.assertRaises(forge.Refused):self.replay()
        self.assertFalse(self.row['replayed'])

    def test_video_expiry_and_revision_integrity(self):
        for k,v in (('video','BV18x411w7KC'),('wire',W+'x'),('expires',1000+rc.TTL-1)):
            with patch.dict(self.r.cases['old'],{k:v}):
                self.assertFalse(self.r.current(self.new))
        for k,v in (('version',3),('repair','another'),('key','custom_missing'),('origin','other'),('spec','别的目标')):
            with patch.dict(self.new,{k:v}):
                self.assertFalse(self.r.current(self.new))
        self.data['candidates']={self.old['key']:'other'}
        self.assertFalse(self.r.current(self.new))
        self.fetch.assert_not_called()

    def test_interrupted_refresh_and_retry(self):
        self.fetch.return_value=''
        with self.assertRaises(rc.Later):self.replay()
        self.assertFalse(self.row['replayed'])
        self.fetch.return_value=W
        self.assertGreater(self.replay(),1)

    def test_failed_then_one_delayed_retry(self):
        self.new.update(status='failed',note='未通过')
        self.r.service()
        self.assertEqual(self.row['status'],'waiting')
        self.assertFalse(self.row['task'])
        self.clock.return_value=1299
        self.r.service()
        self.lab.request.assert_not_called()
        self.clock.return_value=1300
        self.data['limit']=0
        self.r.service()
        self.lab.request.assert_not_called()
        def request(*args,**kwargs):
            self.jobs['retry']=dict(self.new,id='retry',version=3,status='queued',logs=[])
            self.row.update(status='queued',task='retry',replacement=3,attempts=2)
            return 'retry'
        self.lab.request.side_effect=request
        self.data['limit']=4
        self.r.service()
        self.assertEqual(self.r.state()[0]['replacement'],3)
        self.jobs['retry']['status']='failed'
        self.r.service()
        self.assertEqual(self.r.state()[0]['status'],'failed')
        self.lab.request.assert_called_once()
        self.assertFalse(self.r.cases)

    def test_approval_then_withdrawal_and_rejected_candidate(self):
        self.new['status']='live'
        self.row.update(replayed=True,checks=2)
        self.data['candidates']={self.new['key']:'new'}
        self.r.publish(self.new)
        self.assertEqual(self.r.state()[0]['status'],'permission')
        with patch.dict(self.new,{'status':'rolled_back'}):
            self.assertEqual(self.r.state()[0]['status'],'stopped')
        self.data['active']=self.data.pop('candidates')
        self.r.sync()
        self.assertEqual(self.row['status'],'fixed')
        self.allowed=False
        self.r.sync()
        self.assertEqual(self.r.state()[0]['status'],'stopped')
        self.assertFalse(self.r.cases)

    def test_missing_links_not_rendered(self):
        self.assertTrue(rc.valid_record(self.row))
        del self.row['task']
        self.assertFalse(rc.valid_record(self.row))
        self.assertEqual(self.r.state(),[])


class ForgeRecovery(unittest.TestCase):
    """Real scheduler and isolated execution, fake responses and temporary home."""
    def setUp(self):
        import test_autonomy as fixture
        self.fixture=fixture
        self.case=fixture.Loop()
        self.case.setUp()
        self.addCleanup(self.case.doCleanups)
        fetch=patch.object(web,'fetch',return_value=fixture.WIRE)
        self.fetch=fetch.start()
        self.addCleanup(fetch.stop)

    def test_retry_after_delayed_failure_and_restart(self):
        c=self.case
        c.install()
        self.assertFalse(c.see())
        faulty=self.fixture.program("    if f[4]=='133':return '不相关的固定文本'\n")
        c.c.pool.responses.extend([faulty,faulty,self.fixture.program()])
        c.f.work_one()
        c.f.work_one()
        self.assertEqual(c.status()['status'],'waiting')
        self.assertEqual(c.f._used(),3)
        c.c.reload()
        c.f=c.c.f
        c.f.work_one()
        self.assertEqual(c.f._used(),3)
        later,today=time.time()+301,forge._day(time.time())
        with patch.object(rc.time,'time',return_value=later):
            c.f.work_one()
            self.assertEqual(c.status()['status'],'fixed',c.status())
            self.assertEqual(c.status()['replacement'],3)
            self.assertEqual(c.status()['checks'],2)
            # Past midnight the daily count starts again.
            self.assertEqual(c.f._used(),4 if forge._day(later)==today else 1)
        self.assertFalse(c.f.recovery.cases)
        self.assertNotIn(self.fixture.WIRE,str(c.c.pool.bodies))

    def test_public_fault_cannot_fall_back_to_an_unverified_repair(self):
        c=self.case
        c.install("    if f[4]=='133':return str(1 // 0)\n")
        with self.assertRaises(forge.Refused):
            c.f.invoke(c.j['key'],c.j['version'],self.fixture.WIRE,reader_fault=lambda:False)
        self.assertEqual(c.j['status'],'rolled_back')
        self.assertEqual(len(c.f.data['jobs']),1)
        self.assertFalse(c.f.probes)
        self.fetch.assert_not_called()


if __name__=='__main__':unittest.main()
