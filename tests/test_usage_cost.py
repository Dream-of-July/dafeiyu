"""Offline daily-budget contracts. No network or user data."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime
import json
from pathlib import Path
import sqlite3
import tempfile
import threading
from types import SimpleNamespace as NS
import unittest
from unittest.mock import MagicMock, patch

from luo import (anthropic, api_profiles, billing, card_worker, controls, mate_live, model,
                 model_facts as facts, studio, web_search_hosted)
from test_web_search_hosted import response


def stamp(day, clock='10:00:00'):
    return int(datetime.fromisoformat(day+'T'+clock+'+08:00').timestamp())


NOW = stamp('2027-01-04')
OFF = stamp('2027-01-03')
BASE = 'https://api.openai.com/v1'
DS = 'https://api.deepseek.com/v1'
CHAT = dict(choices=[dict(finish_reason='stop', message=dict(content='{}'))],
            usage=dict(prompt_tokens=1000, completion_tokens=100, total_tokens=1100))


class Rates(unittest.TestCase):
    def test_openai(self):
        for name, plain, cached, write, output, tier in (
            ('6.3-astra',8,.4,10,40,True), ('6.2-astra',8,.4,10,40,True), ('6-astra',10,1,12.5,50,True),
            ('6.1-sol',2,.1,2.5,10,True), ('6.2-sol',2,.1,2.5,10,True), ('6-sol',2,.2,2.5,10,True),
            ('6.1-terra',1,.05,1.25,5,True), ('6-luna',.1,.01,.125,.5,True),
            ('5.6-sol',5,.5,5,30,True), ('5.6-terra',2,.2,2,12,True), ('5.6-luna',.2,.02,.2,1.2,True),
            ('5.4',2.5,.25,2.5,15,True), ('5.4-mini',.75,.075,.75,4.5,False),
            ('5.4-nano',.2,.02,.2,1.25,False), ('5.2',1.75,.175,1.75,14,False),
            ('5.1',1.25,.125,1.25,10,False), ('4.1',2,.5,2,8,False), ('4.1-mini',.4,.1,.4,1.6,False),
            ('4o',2.5,1.25,2.5,10,False), ('4o-mini',.15,.075,.15,.6,False)):
            for count in (272000,272001):
                high = tier and count > 272000
                expected = ((plain*(count-300)+cached*200+write*100)*(2 if high else 1)
                            + output*110*(1.5 if high else 1))
                self.assertAlmostEqual(facts.cost('gpt-'+name,count,200,100,110,start=NOW)*1e6,expected,places=7)
        self.assertIsNone(facts.cost('gpt-6.9-other',100,0,0,1,start=NOW))

    def test_claude_and_dev(self):
        for name, price, read, out, count in (
            ('opus-5-5',4,.2,20,1000), ('opus-5-6',4,.2,20,1000),
            ('sonnet-5-5',2,.1,10,1000), ('sonnet-5-6',2,.1,10,1000),
            ('haiku-5-5',.1,.01,.5,100000), ('haiku-5-5',.5,.05,2.5,100001)):
            name = 'claude-'+name
            base = (count-300)*price + 200*read + 40*out
            for ttl, factor in [('5m',1.25),('1h',2)]:
                self.assertAlmostEqual(facts.cost(name,count,200,100,40,ttl=ttl)*1e6,base+100*price*factor)
            dev = model.DevReply('',count+40,model=name,route='anthropic',prompt=count,cached=200,
                                 cache_write=100,output=40)
            self.assertAlmostEqual(dev.usd*1e6,base+125*price)

    def test_development_ledger_keeps_legacy_prices(self):
        for name in ('gpt-4o','gpt-5.4','deepseek-flash'):
            reply = model.DevReply('',1100,model=name,route='openai',prompt=1000,cached=0,
                                   cache_write=0,output=100)
            self.assertIsNone(reply.usd)
        self.assertEqual(facts.development_cost('gpt-4o',1000,0,0,100,dict(
            pricing=dict(prompt=.000002,completion=.000004))),.0024)

    def test_deepseek_band_and_boundaries(self):
        for name in ('deepseek-flash','deepseek-v4-flash','deepseek-v4-flash-vision-exp','deepseek-v4-pro'):
            self.assertEqual(facts.facts(name)['context'],1000000)
            for start, factor in [(OFF,1),(NOW,2)]:
                expected = (200*.022+700*.66+50*1.98 if name.endswith('pro') else 200*.003+700*.15+50*.6)
                self.assertAlmostEqual(facts.cost(name,1000,200,100,50,start=start)*1e6,expected*factor)
        rate = lambda t: facts.rate('deepseek-flash',t)
        for edge, before, after in [('09:00','off','peak'),('12:00','peak','off'),
                                    ('14:00','off','peak'),('18:00','peak','off')]:
            at = stamp('2027-01-04',edge)
            self.assertEqual((rate(at-1)['period'],rate(at-1)['until'],rate(at)['period']),(before,at,after))
        for day in ('2027-01-01','2027-02-05','2027-02-08','2027-02-09','2027-02-10','2027-02-11',
                    '2027-02-12','2027-04-05','2027-05-03','2027-05-04','2027-05-05','2027-06-09',
                    '2027-09-15','2027-10-01','2027-10-04','2027-10-05','2027-10-06','2027-10-07',
                    '2027-02-06','2027-02-07','2027-02-14','2027-01-02','2028-01-01'):
            self.assertEqual(rate(stamp(day))['period'],'off',day)
        self.assertEqual(rate(stamp('2028-01-03','03:00'))['period'],'peak')
        self.assertEqual(rate(stamp('2026-12-30','03:00'))['period'],'off')
        for a,b in [('08:59','09:00'),('11:59','12:00'),('08:00','19:00'),('13:00','18:00')]:
            self.assertEqual(facts.cost('deepseek-flash',1000000,0,0,0,
                start=stamp('2027-01-04',a),end=stamp('2027-01-04',b)),.30)

    def test_modes_and_catalog(self):
        for base in ('https://api.openai.com.invalid/v1','https://x.test/api.openai.com','http://localhost/v1'):
            self.assertFalse(billing.direct(base,'gpt-4o','id').priced)
        self.assertTrue(billing.direct('https://API.OPENAI.COM:443/path','gpt-4o').priced)
        self.assertFalse(billing.direct(BASE,'gpt-6.9').priced)
        self.assertFalse(billing.direct(BASE,'deepseek-flash').priced)
        self.assertFalse(billing.Line('subscription','gpt-4o','openai').priced)
        line = billing.direct('https://openrouter.ai/api/v1','vendor/name','id',
                              dict(pricing=dict(prompt=.000002,completion=.000006,input_cache_read=.000001)))
        self.assertEqual(line.quote(100,10,NOW,cached=50),210)
        self.assertEqual(line.quote(100,10,NOW,written=2),260)


class Days(unittest.TestCase):
    def test_a_day_without_any_price_is_unknown_and_not_zero(self):
        db = sqlite3.connect(':memory:', isolation_level=None)
        self.addCleanup(db.close)
        model.init_ops(db)
        day = NOW // 86400 * 86400
        free = billing.Line('subscription', 'gpt-6.1-terra')
        model.record_op(db, day+9, 'gateway', '群聊', 'ok', 1000, 200, 1200, bill=billing.Bill(free))
        row, = billing.history(db, day, day+86400, set())['days']
        self.assertEqual((row['calls'], row['tokens'], row['usd'], row['unpriced']), (1, 1200, None, 1200))


class Ledger(unittest.TestCase):
    def setUp(self):
        self.db = self.enterContext(closing(sqlite3.connect(':memory:',isolation_level=None,check_same_thread=False)))
        model.init_ops(self.db)
        self.app = NS(meter=self.db,dev=None,settings=dict(daily=30,tokens=100000,usd=1),
                      session=dict(lane='local',base=billing.GATEWAY,model='gpt-6.1-terra',key='fixture-host'),
                      controls=dict(controls.DEFAULTS),meter_gate=model.CallGate(),
                      links=NS(status=lambda:dict(subscription=True,available=True)),halt=threading.Event(),
                      stop=threading.Event(),home=Path(self.enterContext(tempfile.TemporaryDirectory())))

    def client(self,base=BASE,name='gpt-4o',db=None,**env):
        return model.Model(db or self.db,env=dict(LUO_BASE_URL=base,LUO_MODEL=name,LUO_ALLOW_REMOTE='1',**env))

    def test_zero_upgrade(self):
        home = self.app.home
        self.assertEqual(billing.load_limit(home, 0), 0)
        self.assertEqual(billing.load_limit(home, 1), .5)
        with patch.object(model, '_post', return_value=CHAT) as post:
            with self.assertRaisesRegex(model.ModelError, 'budget'):
                self.client(LUO_DAILY_TOKENS=0).generate('s', {}, [], NOW)
            post.assert_not_called()
        app = studio.Studio(home)
        self.addCleanup(app.shutdown)
        app._save_settings(dict(tokens=0))
        self.assertEqual(billing.load_limit(home, 0), .5)

    def test_active_budget(self):
        usage = dict(calls=2, daily_calls=10, mode='usd', usd=.1, usd_reserved=.2, daily_usd=1,
                     typical_usd=.01, unpriced_tokens=100000, daily_tokens=100000)
        for u, ratio in ((usage, .3), (dict(usage, mode='tokens', usd=1, unpriced_tokens=1000), .2)):
            with self.subTest(mode=u['mode']):
                self.assertAlmostEqual(billing.share(u), ratio)
                self.assertFalse(mate_live.quiet(u))
                self.assertFalse(billing.low(u, 2))
                self.assertTrue(billing.low(dict(u, calls=10), 2))
                self.assertTrue(mate_live.quiet(dict(u, calls=10)))

    def test_damaged_limit(self):
        home = self.app.home
        path = home/'daily-usd.json'
        for content in (b'[]', b'{}', b'null', b'{"usd":true}', b'{"usd":-1}', b'{"usd":0.001}', b'\xff', b'{'):
            with self.subTest(content=content):
                path.write_bytes(content)
                self.assertEqual(billing.load_limit(home, 250000), 0)
                self.assertEqual(path.read_bytes(), content)
        with patch.object(Path, 'read_bytes', side_effect=PermissionError):
            self.assertEqual(billing.load_limit(home, 250000), 0)
        app = studio.Studio(home)
        self.addCleanup(app.shutdown)
        self.assertEqual(app.state('')['usage']['daily_usd'], 0)
        app._save_settings(dict(daily=100))
        self.assertEqual(path.read_bytes(), b'{')
        app._save_settings(dict(usd=1.25))
        self.assertEqual(billing.load_limit(home, 0), 1.25)
        path.unlink()
        path.symlink_to(home/'missing')
        with self.assertRaises(ValueError):
            billing.load_limit(home, 0)

    def test_zero_and_mixed_caps(self):
        a = self.client(LUO_DAILY_TOKENS=0, LUO_DAILY_USD=.5)
        b = self.client('https://relay.test/v1',LUO_DAILY_USD=0)
        with patch.object(model,'_post',return_value=CHAT):
            for client in (a,b):
                self.assertEqual(client.generate('s',{},[],NOW),{})
                self.assertFalse(mate_live.quiet(client.usage(NOW)))
            usage = a.usage(NOW)
            self.assertEqual((usage['charged_tokens'],usage['unpriced_tokens'],usage['usd']),(2200,1100,.0035))
            self.assertEqual(usage['share'],2/120)
            a.daily_usd = b.daily_tokens = 0
            for client in (a,b,self.client(LUO_DAILY_CALLS=0),self.client('https://relay.test/v1',LUO_DAILY_CALLS=0)):
                with self.assertRaisesRegex(model.ModelError,'budget'):
                    client.generate('s',{},[],NOW)
                self.assertTrue(mate_live.quiet(client.usage(NOW)))
        used = dict(usage,daily_tokens=2000,daily_usd=1,usd=.75,usd_reserved=.05)
        self.assertEqual(model.share(used),.8)
        self.assertFalse(mate_live.quiet(dict(used,usd=.92,usd_reserved=0)))
        self.assertTrue(mate_live.quiet(dict(used,usd=.921,usd_reserved=0)))
        self.assertTrue(billing.low(dict(used,usd=.999,usd_reserved=0),2))
        self.assertFalse(billing.low(dict(used,mode='tokens',daily_tokens=25100),2))
        self.assertTrue(billing.low(dict(used,mode='tokens',daily_tokens=25099),2))

    def test_missing_cache_prices_keep_dollar_budget(self):
        entry = dict(pricing=dict(prompt=.000001, completion=.000002))
        row = dict(id='p', model='vendor/example', base='https://example.test/v1', style='chat')
        c = api_profiles.PaidModel(self.app, dict(LUO_ALLOW_REMOTE='1', LUO_MODEL=row['model'],
            LUO_BASE_URL=row['base'], LUO_MAX_OUTPUT='768', LUO_DAILY_USD='.01', LUO_DAILY_TOKENS='0'),
            selection=(row,'fixture'))
        c.price_entry = lambda row: entry
        for day, detail in enumerate((dict(cached_tokens=500), dict(cache_write_tokens=500))):
            now = NOW + day*86400
            reply = dict(CHAT, usage=dict(CHAT['usage'], prompt_tokens_details=detail))
            with patch.object(api_profiles,'_ask',return_value=reply) as ask:
                c.generate('s',{},[],now)
                self.assertEqual(c.bill.micros,1200)
                self.assertTrue(c.bill.estimated)
                self.assertEqual(c.usage(now)['unpriced_tokens'],0)
                with self.assertRaisesRegex(model.ModelError,'budget'):
                    for _ in range(20):
                        c.generate('s',{},[],now)
                self.assertLess(ask.call_count,20)
                usage = c.usage(now)
                self.assertEqual(usage['unpriced_tokens'],0)
                self.assertAlmostEqual(usage['usd'],ask.call_count*.0012)
                self.assertEqual(usage['estimated_usd'],usage['usd'])

    def test_responses_total_only(self):
        row = dict(id='p', model='vendor/example', base='https://example.test/v1', style='responses')
        c = api_profiles.PaidModel(self.app, dict(LUO_ALLOW_REMOTE='1', LUO_MODEL=row['model'],
            LUO_BASE_URL=row['base']), selection=(row,'fixture'))
        with patch.object(api_profiles,'_ask',return_value=dict(status='completed',output_text='{}',
                usage=dict(total_tokens=1100))):
            c.generate('s',{},[],NOW)
        usage = c.usage(NOW)
        self.assertEqual((usage['actual_tokens'],usage['charged_tokens']),(1100,1100))

    def test_restart_releases_only_unsent_holds(self):
        path = self.app.home/'restart.sqlite'
        def open_client():
            return self.client(db=sqlite3.connect(path,isolation_level=None),LUO_DAILY_USD='.02')
        day = model._day(NOW)
        c = open_client()
        with patch.object(model,'_post',return_value=CHAT):
            c.generate('s',{},[],NOW)
        c._reserve(day,1000,now=NOW)
        active = open_client()
        self.assertEqual(active.usage(NOW)['usd_reserved'],c.usage(NOW)['usd_reserved'])
        active.db.close()
        c.db.close()
        c = open_client()
        u = c.usage(NOW)
        self.assertEqual((u['usd'],u['usd_reserved'],u['calls'],u['charged_tokens']),(.0035,0,1,1100))
        def interrupted(*args):
            self.assertEqual(c.db.execute('SELECT sent FROM luo_model_reservation').fetchone(),(1,))
            raise SystemExit
        with patch.object(model,'_post',side_effect=interrupted),self.assertRaises(SystemExit):
            c.generate('s',{},[],NOW)
        held = c.usage(NOW)['usd_reserved']
        c.db.close()
        c = open_client()
        self.assertEqual(c.usage(NOW)['usd_reserved'],held)
        self.assertGreater(held,0)
        self.assertEqual(c.usage(NOW+86400)['usd_reserved'],0)
        c.db.close()

    def test_legacy_reservations_remain_and_unsent_tokens_are_released(self):
        path = self.app.home/'legacy.sqlite'
        day = model._day(NOW)
        c = self.client(db=sqlite3.connect(path,isolation_level=None),LUO_DAILY_USD='.02')
        c._reserve(day,1000,now=NOW)
        # Simulate the old schema, whose aggregate holds have no send status.
        c.db.execute('DROP TABLE luo_model_reservation')
        legacy = c.usage(NOW)
        c.db.close()
        c = self.client(db=sqlite3.connect(path,isolation_level=None),LUO_DAILY_USD='.02')
        self.assertEqual(c.usage(NOW),legacy)
        token = self.client('https://relay.test/v1',db=c.db)
        token._reserve(day,4000,images=1,search_cap=5,now=NOW)
        c.db.close()
        c = self.client(db=sqlite3.connect(path,isolation_level=None),LUO_DAILY_USD='.02')
        self.assertEqual(c.usage(NOW),legacy)
        c.db.close()

    def test_development_reservation_route_is_carried_to_gateway(self):
        messages = [dict(role='user',content='request')]
        pool = studio.Pool(self.app)
        routes = []
        def post(endpoint,key,body,*args,**kwargs):
            routes.append(json.loads(body)['reserved_route'])
            if len(routes)==1:
                self.app.links.status = lambda:dict(available=True,subscription=False,selected='api',activeModel='gpt-4o')
                raise model.ModelError('http_424')
            return dict(CHAT,route='openai',model='gpt-4o')
        with patch.object(model,'_post',side_effect=post):
            pool.develop('s',messages)
            model.complete(pool.client,'s','legacy dev')
        self.assertEqual(routes,['subscription','openai','openai'])

    def test_gateway_reservation_is_carried_to_host(self):
        self.app.settings.update(usd=0)
        pool = studio.Pool(self.app)
        def post(endpoint,key,body,*args):
            self.assertEqual(json.loads(body)['reserved_route'],'subscription')
            self.app.links.status = lambda:dict(available=True,subscription=False,selected='api',activeModel='gpt-4o')
            raise model.ModelError('http_424')
        with patch.object(model,'_post',side_effect=post) as send:
            with self.assertRaisesRegex(model.ModelError,'budget'):
                pool.generate('s',{},[],NOW)
            self.assertEqual(send.call_count,1)

    def test_reservation_concurrency_and_rollover(self):
        dbs = [self.enterContext(closing(sqlite3.connect(self.app.home/'meter.sqlite',
               isolation_level=None,check_same_thread=False))) for _ in range(12)]
        clients = [self.client(db=db,LUO_DAILY_USD='.03',LUO_MAX_OUTPUT=1000) for db in dbs]
        start = 86400-1
        day = model._day(start)
        def reserve(c):
            try:
                c._reserve(day,4000,now=start)
                return True
            except model.ModelError as exc:
                self.assertEqual(exc.code,'budget')
                return False
        with ThreadPoolExecutor(12) as executor:
            ok = list(executor.map(reserve,clients))
        self.assertEqual(sum(ok),2)  # (3000 / 3) * 2.5 + 1000 * 10 = 12500 microdollars each
        self.assertEqual(clients[0].usage(start)['usd_reserved'],.025)
        for c, granted in zip(clients,ok):
            if granted:
                c._settle(day,4000,0,1100,1000,100)
        self.assertEqual(clients[0].usage(start)['usd'],.007)
        self.assertEqual(clients[0].usage(start)['usd_reserved'],0)
        self.assertEqual(clients[0].usage(start+1)['usd'],0)
        self.assertEqual(clients[0].usage(start+1)['calls'],0)

    def test_shared_direct_client_keeps_each_reservation(self):
        c = self.client()
        both = threading.Barrier(2,timeout=3)
        first = threading.Event()
        def send(*_):
            first.set()
            both.wait()
            return CHAT
        def request(n):
            if n > 10:
                self.assertTrue(first.wait(3))
            c.generate('s'*n,{},[],NOW)
        with patch.object(c,'_send',side_effect=send),ThreadPoolExecutor(2) as executor:
            list(executor.map(request,[10,3010]))
        u = c.usage(NOW)
        self.assertEqual((u['usd_reserved'],u['unpriced_tokens'],u['usd']),(0,0,.007))

    def test_gateway_424_checks_the_paid_cap_before_retry(self):
        app = self.app
        app.controls.update(apiModel='gpt-4o')
        pool = studio.Pool(app)
        def switch(*_):
            app.links.status = lambda:dict(available=True,subscription=False,selected='api',activeModel='gpt-4o')
            raise model.ModelError('http_424')
        app.settings.update(usd=0)
        with patch.object(studio.time,'time',return_value=NOW),patch.object(model,'_post',side_effect=switch) as send:
            with self.assertRaisesRegex(model.ModelError,'budget'):
                pool.generate('s',{},[],NOW)
            self.assertEqual(send.call_count,1)
        self.assertEqual(pool.usage(NOW)['calls'],1)
        app.settings.update(usd=1)
        app.links.status = lambda:dict(available=True,subscription=True,selected='subscription')
        attempts = iter((switch,lambda *_:dict(CHAT,model='gpt-4o',route='openai',official=True)))
        with patch.object(studio.time,'time',return_value=NOW),patch.object(model,'_post',side_effect=lambda *a:next(attempts)(*a)):
            pool.generate('s',{},[],NOW)
        u = pool.usage(NOW)
        self.assertEqual((u['calls'],u['unpriced_tokens'],u['usd'],u['usd_reserved']),(3,0,.0035,0))

    def test_gateway_switch_old_gateway_and_subscription(self):
        pool = studio.Pool(self.app)
        def post(*_):
            self.assertEqual(pool.usage(NOW)['usd_reserved'],0)
            return dict(CHAT,route='openai',official=True,model='gpt-4o')
        with patch.object(studio.time,'time',return_value=NOW), patch.object(model,'_post',side_effect=post):
            pool.generate('s',{'task':'群聊'},[],NOW)
        self.assertEqual(pool.usage(NOW)['usd'],.0035)
        self.assertEqual(pool.usage(NOW)['unpriced_tokens'],0)
        self.app.links.status = lambda:dict(subscription=False,selected='api',activeModel='gpt-4o')
        self.assertEqual(pool.usage(NOW)['mode'],'usd')
        for result in (CHAT,dict(CHAT,route='subscription',official=False,model='gpt-4o'),
                       dict(CHAT,route='openai',official=True,model='gpt-unknown')):
            with patch.object(studio.time,'time',return_value=NOW), patch.object(model,'_post',return_value=result):
                pool.generate('s',{},[],NOW)
        row = pool.usage(NOW)
        self.assertEqual((row['usd_reserved'],row['unpriced_tokens'],row['usd']),(0,3300,.0035))
        self.assertEqual(self.db.execute('SELECT route,model,micros FROM ops_cost ORDER BY op LIMIT 1').fetchone(),
                         ('openai','gpt-4o',3500))

    def test_failures(self):
        c = self.client()
        for exc in (model.ModelError('http_400'),model.ModelError('transport',unsent=True),
                    model.ModelError('timeout'),model.ModelError('invalid_output')):
            if exc.code == 'invalid_output':
                exc.meter = 1100,1000,0,0,100
            with patch.object(c,'_send',side_effect=exc), self.assertRaises(model.ModelError):
                c.generate('s',{},[],NOW)
            if exc.code == 'timeout':
                self.assertGreater(c.bill.micros,0)
                self.assertTrue(c.bill.estimated)
            elif exc.code == 'invalid_output':
                self.assertEqual(c.bill.micros,3500)
            else:
                self.assertEqual(c.bill.micros,0)
        with patch.object(c,'_send',return_value=dict(CHAT,choices=[])), self.assertRaises(model.ModelError):
            c.generate('s',{},[],NOW)
        u = c.usage(NOW)
        self.assertEqual((u['failures'],u['usd_reserved']),(5,0))
        self.assertAlmostEqual(u['usd'],u['estimated_usd']+.007)
        with patch.object(c,'_send',return_value=dict(choices=CHAT['choices'])):
            c.generate('s',{},[],NOW)
        self.assertEqual(c.usage(NOW)['estimated_usd']*1e6,2*c.bill.micros)

    def test_server_error_with_private_body_and_meter(self):
        conn = MagicMock(sock=None)
        response = conn.getresponse.return_value.__enter__.return_value
        response.status = 502
        response.read1.side_effect = [json.dumps(dict(model='gpt-4o',error=dict(message='private'),
            usage=dict(prompt_tokens=1000,completion_tokens=0))).encode(),b'']
        c = self.client(name='gpt-4o-mini')
        with patch.object(model.http.client,'HTTPSConnection',return_value=conn), self.assertRaises(model.ModelError) as exc:
            c.generate('s',{},[],NOW)
        self.assertEqual(exc.exception.code,'http_502')
        self.assertNotIn('private',repr(vars(exc.exception)))
        self.assertEqual((c.bill.line.model,c.bill.micros,c.bill.estimated),('gpt-4o',2500,False))
        self.assertEqual(c.usage(NOW)['usd_reserved'],0)

    def test_failed_gateway_usage_keeps_original_error(self):
        conn = MagicMock(sock=None)
        response = conn.getresponse.return_value.__enter__.return_value
        response.status = 502
        response.read1.side_effect = [b'{}',b'']
        receipt = dict(route='openai',model='gpt-4o',official=True,usage=CHAT['usage'])
        response.getheader.side_effect = {'X-Model-Usage':json.dumps(receipt)}.get
        pool = studio.Pool(self.app)
        with patch.object(model.http.client,'HTTPConnection',return_value=conn), \
             patch.object(studio.time,'time',return_value=NOW), self.assertRaisesRegex(model.ModelError,'http_502'):
            pool.generate('s',{},[],NOW)
        u = pool.usage(NOW)
        self.assertEqual((u['failures'],u['usd'],u['estimated_usd'],u['unpriced_tokens']),(1,.0035,0,0))

    def test_gateway_actual_profile_and_period_switch(self):
        app = self.app
        row = dict(id='a'*32,model='deepseek-flash',base=DS)
        app.controls.update(apiProfile=row['id'],apiProfiles=[row])
        app.links.status = lambda:dict(selected='subscription')
        p = studio.Pool(app)
        self.assertEqual(p.usage(NOW)['mode'],'tokens')
        result = dict(CHAT,route='profile',model=row['model'],profile=row['id'],official=True)
        with patch.object(model,'_post',return_value=result),patch.object(studio.time,'time',return_value=NOW):
            p.generate('s',{},[],NOW)
        self.assertEqual(p.usage(NOW)['usd'],.00042)
        self.assertFalse(billing.gateway(dict(result,official=False),billing.direct(DS,row['model'],row['id']),'').priced)
        start = stamp('2027-01-04','08:59:59')
        c = self.client(DS,'deepseek-flash')
        with patch.object(model.time,'monotonic',side_effect=[1,3]),patch.object(model,'_post',return_value=CHAT):
            c.generate('s',{},[],start)
        self.assertEqual((c.bill.period,c.bill.micros),('peak',420))

    def test_claude_direct_and_split(self):
        c = anthropic.ClaudeModel(self.db,env=dict(LUO_ALLOW_REMOTE='1',ANTHROPIC_API_KEY='fixture'))
        usage = dict(input_tokens=1000,output_tokens=100,cache_read_input_tokens=500,
                     cache_creation_input_tokens=200)
        reply = dict(type='message',role='assistant',stop_reason='end_turn',content=[dict(type='text',text='{}')],
                     usage=usage)
        for split, price in [(None,3850),(dict(ephemeral_5m_input_tokens=50,ephemeral_1h_input_tokens=150),3775)]:
            usage['cache_creation'] = split
            with patch.object(anthropic,'_post',return_value=reply):
                c.generate('s',{},[],NOW)
            self.assertEqual(c.bill.micros,price)

    def test_windows_docker_and_openrouter(self):
        app = self.app
        row = dict(model='deepseek-flash',base=DS,style='chat',id='p')
        app.session = dict(lane='custom',key='fixture',**row)
        app.native_runtime = NS(model=object())
        for windows in (True,False):
            if not windows:
                app.native_runtime = None
                app.without_node = True
                app.session = dict(lane='local',model='fixture',base=billing.GATEWAY)
            with patch.object(api_profiles,'paid_route',return_value=(row,'fixture')), \
                 patch.object(api_profiles,'_ask',return_value=CHAT), patch.object(studio.time,'time',return_value=NOW):
                pool = studio.Pool(app)
                pool.generate('s',{},[],NOW)
                self.assertEqual(pool.usage(NOW)['rate']['period'],'peak')
        self.assertEqual(pool.usage(NOW)['usd'],.00084)
        row.update(base='https://openrouter.ai/api/v1',slot='c'*32,model='vendor/example')
        with patch.object(api_profiles,'paid_route',return_value=(row,'fixture')), \
             patch.object(api_profiles,'profile_models',return_value=dict(facts={row['model']:dict(
                 pricing=dict(prompt=.000001,completion=.000002))})), patch.object(api_profiles,'_ask',return_value=CHAT), \
             patch.object(studio.time,'time',return_value=NOW):
            pool = studio.Pool(app)
            pool.generate('s',{},[],NOW)
            self.assertEqual(pool.usage(NOW)['usd'],.00204)

    def test_profile_uses_actual_catalog_rate(self):
        app = self.app
        row = dict(model='vendor/alias',base='https://openrouter.ai/api/v1',style='chat',id='p',slot='c'*32)
        app.without_node = True
        catalog = {'vendor/alias':dict(pricing=dict(prompt=.000001,completion=.000002)),
                   'vendor/real':dict(pricing=dict(prompt=.000002,completion=.000007))}
        with patch.object(api_profiles,'paid_route',return_value=(row,'fixture')), \
             patch.object(api_profiles,'profile_models',return_value=dict(facts=catalog)), \
             patch.object(api_profiles,'_ask',return_value=dict(CHAT,model='vendor/real')), \
             patch.object(studio.time,'time',return_value=NOW):
            pool = studio.Pool(app)
            pool.generate('s',{},[],NOW)
            self.assertEqual(pool.usage(NOW)['usd'],.0027)

    def test_search_and_notes(self):
        app = self.app
        app.session = dict(lane='terra',model='gpt-4o',key='fixture')
        app.settings.update(searchModel='',searchDaily=10)
        def guard():return True
        guard.app = app
        result = response()
        result['output'].append(result['output'][0])
        with patch.object(controls,'openai_api',return_value=(BASE,'gpt-4o','slot','fixture')), \
             patch.object(model,'_post',return_value=result),patch.object(studio.time,'time',return_value=NOW):
            web_search_hosted.search('北京',guard)
        meter = studio.Pool(app)
        self.assertEqual(meter.usage(NOW)['usd'],.020423)
        with patch.object(model,'_post',return_value=CHAT),patch.object(studio.time,'time',return_value=NOW):
            worker = card_worker.Worker(app,studio.NotePool,None)
            worker._ask(NOW)('system','body')
            history = studio.Studio._usage_history(app,1)['days'][0]
        self.assertEqual((history['usd_notes'],history['usd_other'],history['usd']),(.0035,.020423,.023923))
        self.assertEqual(meter.usage(NOW)['calls'],1)
        self.assertEqual(meter.usage(NOW)['usd'],.020423)

    def test_settings_and_old_writer(self):
        home = self.app.home
        (home/'preferences.json').write_text('{"tokens":6000000}')
        app = studio.Studio(home)
        self.addCleanup(app.shutdown)
        self.assertEqual(app.state('')['usage']['daily_usd'],10)
        self.assertFalse((home/'daily-usd.json').exists())
        self.assertEqual([billing.default_usd(n) for n in (250000,450000,6000000)],[.5,1,10])
        for bad in (True,None,'1',.001,-1,200.01,float('nan')):
            with self.assertRaises(studio.Problem):
                app._save_settings(dict(usd=bad))
        app._save_settings(dict(usd=1.25))
        prefs = json.loads(app.config.read_bytes())
        self.assertLessEqual(prefs.keys(),studio.DEFAULTS.keys())
        self.assertNotIn('usd',prefs)
        self.assertEqual(billing.load_limit(home,0),1.25)
        meter = self.client(db=app.meter)
        with patch.object(model,'_post',return_value=CHAT):
            meter.generate('s',{},[],NOW)
        model.record_op(app.meter,NOW,'local','群聊','ok',1000,100,1100,bill=meter.bill)
        with closing(sqlite3.connect(home/'meter.sqlite')) as old,old:
            old.execute('UPDATE luo_model_usage SET charged_tokens=charged_tokens+7,calls=calls+1')
            for when in (NOW,NOW-86400):
                old.execute('INSERT INTO ops VALUES(?,?,?,?,?,?,?)',(when,'local','群聊','ok',7,0,7))
        self.assertEqual(self.client(db=app.meter).usage(NOW)['unpriced_tokens'],7)
        with patch.object(studio.time,'time',return_value=NOW):
            before, current = app._usage_history(2)['days']
        self.assertIsNone(before['usd'])
        self.assertEqual((current['usd'],current['usd_chat'],current['unpriced']),(.0035,.0035,7))
        self.assertEqual([op['usd'] for op in app.state('')['operations']],[None,None,.0035])
