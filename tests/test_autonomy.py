"""Reproducible incidents in a disposable home, no live service or QQ."""
import json,time,unittest,threading
from unittest.mock import patch
from types import SimpleNamespace as NS
from luo import public_reader as web,reading,forge,research
import test_forge as fixture

B=reading.BILI
URL='https://www.bilibili.com/video/BV17x411w7KC'
WIRE=web._wire('bili','测试混排 42','作者甲',133,'一起看新节目。')
OTHER=web._wire('bili','新标题','作者乙',216,'新的内容')
def program(skip=''):
    d=reading.demo(B)
    return dict(code=d['code'].replace('    parts=[]',skip+'    parts=[]'),tests=d['tests'])

class Loop(unittest.TestCase):
    def setUp(self):
        c=self.c=fixture.Lifecycle();c.setUp();self.addCleanup(c.doCleanups)
        self.app=c.app
        self.app.browse=NS(active={B.split('.')[1]},status=lambda:dict(items=[]))
        self.f=c.f
    def install(self,skip="    if f[4]=='133':return ''\n"):
        i=self.f.design(dict(kind='reader',action=B,title='视频提要',spec='保留视频标题作者时长和简介'))
        self.c.pool.responses.append(program(skip))
        self.f.work_one()
        self.j=j=self.f._get(i)
        self.assertEqual(j['status'],'live',j['note'])
    def session(self):
        return research.Tools(self.app,'101',int(time.time()),'202',lambda:True,room='42')
    def see(self,s=None):
        s=s or self.session()
        body=dict(task='群聊',direct_text='请看看这个 '+URL,toolbox={})
        s.prepare(body,[])
        return body.get('message_extracts',[])
    def status(self):
        return self.f.snapshot()['autonomy']['repairs'][0]
    @patch.object(web,'fetch',return_value=WIRE)
    def test_empty_to_fixed(self,fetch):
        self.install()
        self.assertFalse(self.see())
        self.assertIn(self.status()['status'],('queued','waiting'))
        self.c.pool.responses.append(program())
        self.f.work_one()
        self.assertEqual(self.status()['status'],'fixed',self.status())
        self.assertEqual(self.status()['version'],1)
        self.assertTrue(self.status()['replayed'])
        self.assertGreaterEqual(self.status()['checks'],2)
        self.assertNotIn(URL,json.dumps(self.c.pool.bodies))
        for obj in [self.f.snapshot(),self.c.pool.bodies,self.f.detail(self.f.data['jobs'][0]['id'])]:
            self.assertNotIn('测试混排',str(obj))
        self.assertEqual([a.args[0]['url'] for a in fetch.call_args_list],[URL,URL])
        self.c.reload();self.f=self.c.f
        self.assertIn('测试混排',str(self.see()))
