from pathlib import Path
import json,socket,sqlite3,sys,tempfile,threading,time,unittest
from types import SimpleNamespace as NS
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parent.parent))
from luo import events, public_browse as pb, public_feed, public_reader

BV='BV1a12345678'
NOTE='123456abcdef123456abcdef'

class Browse(unittest.TestCase):
    def setUp(self):
        pb._EXHIBIT_CACHE=(0.0,None)

    @patch.object(pb,'_request')
    def test_bili(self, read):
        row={'bvid':BV,'title':'标题','desc':'简介'}
        read.return_value=(200,'',json.dumps({'code':0,'data':{'list':[row,row]}}).encode())
        items=pb.fetch('bilibili')
        self.assertEqual(len(items),1)
        read.return_value=(200,'',json.dumps({'code':0,'data':row}).encode())
        self.assertEqual(pb.inspect_link('看 https://www.bilibili.com/video/'+BV+'?foo=secret'),items[0])
        self.assertNotIn('secret',str(read.call_args))
        self.assertIsNone(pb.inspect_link('https://www.bilibili.com/video/BV1b12345678'))
        self.assertFalse(pb.fetch('https://example.invalid'))

    @patch.object(pb,'_request')
    def test_xhs(self, read):
        url='https://www.xiaohongshu.com/explore/'+NOTE
        read.side_effect=[(302,url+'?xsec_token=SECRET',b''),(200,'','<meta property="og:title" content="公开标题"><meta name="description" content="摘要">'.encode())]
        item=pb.inspect_link('https://xhslink.com/a/abcd123')
        self.assertEqual(item['url'],url)
        self.assertEqual(item['summary'],'摘要')
        self.assertNotIn('SECRET',str(read.call_args))

    @patch.object(pb,'_request')
    def test_redirects(self, read):
        read.return_value=(302,'https://127.0.0.1/secret',b'')
        self.assertIsNone(pb.inspect_link('https://b23.tv/abcd123'))
        read.assert_called_once()
        read.reset_mock()
        read.return_value=(302,'https://www.rednote.com/website-login/error?secret=xyz',b'')
        self.assertRaises(ValueError,pb._xhs,30)
        read.assert_called_once()
        read.reset_mock()
        self.assertFalse(pb.fetch('xiaohongshu'))
        self.assertEqual([c.args[0] for c in read.call_args_list],[pb._HOME,pb._SPECIAL])

    @patch.object(pb,'_request')
    def test_link_rejection(self,read):
        for url in ('https://www.bilibili.com.evil/video/'+BV,'http://b23.tv/x123456','https://xhslink.com:8443/a/abcd123','https://user@www.xiaohongshu.com/explore/'+NOTE,'https://localhost/x','https://www.bilibili.com/video/'+BV+'/../x','https://evil.tld?u=https://www.bilibili.com/video/'+BV):
            self.assertIsNone(pb.inspect_link(url))
        read.assert_not_called()

    @patch('socket.getaddrinfo',return_value=[(0,0,0,'',('127.0.0.1',443))])
    @patch('socket.create_connection')
    def test_private_dns(self,conn,dns):
        self.assertFalse(pb.fetch('bilibili'))
        dns.assert_called()
        conn.assert_not_called()

    @patch.object(pb,'_request')
    def test_bad_payload(self,read):
        read.return_value=(200,'',b'<!DOCTYPE a><rss></rss>')
        self.assertFalse(pb.fetch('sspai'))
        self.assertFalse(pb.fetch('bilibili'))
        read.return_value=(200,'','<meta property="og:title" content="登录小红书">'.encode())
        self.assertIsNone(pb.inspect_link('https://www.xiaohongshu.com/explore/'+NOTE))

    @patch('socket.getaddrinfo',return_value=[(0,0,0,'',('1.1.1.1',443))])
    @patch('socket.create_connection')
    @patch('ssl.create_default_context')
    @patch('http.client.HTTPSConnection')
    def test_closed_response(self,conn,context,sock,dns):
        import time
        response=conn.return_value.getresponse.return_value.__enter__.return_value
        response.status=200
        response.getheader.side_effect=lambda k,default='':default
        response.isclosed.side_effect=[False,True]
        response.read1.side_effect=[b'example',OSError('closed socket')]
        self.assertEqual(pb._request(pb._POPULAR,time.monotonic()+2)[2],b'example')
        self.assertEqual(response.read1.call_count,1)

    @patch.object(pb,'_request')
    def test_no_generic_page(self,read):
        read.return_value=(200,'','<meta property="og:title" content="小红书 - 你的生活指南">'.encode())
        self.assertIsNone(pb.inspect_link('https://www.xiaohongshu.com/explore/'+NOTE))

    @patch.object(pb,'_request')
    def test_feed_whitelist(self,read):
        sample="""<rss><channel><item><title>标题</title><link>https://malicious.invalid/lure</link>
                    <pubDate>Thu, 01 Jan 2026 00:00:00 +0000</pubDate></item>
                    <item><title>公开标题</title><link>https://sspai.com/post/123456?utm_source=x</link>
                    <pubDate>Thu, 01 Jan 2026 00:00:00 +0000</pubDate></item></channel></rss>"""
        read.return_value=(200,'',sample.encode())
        result=pb.fetch('sspai')
        self.assertEqual(len(result),1)
        self.assertEqual(result[0]['url'],'https://sspai.com/post/123456')
        read.assert_called_once()

    @patch.object(pb,'_request')
    def test_bangumi(self,read):
        rows=[dict(season_id=12345,episode_id=6789,title='测试节目',published=1,
                   pub_ts=1788880000,pub_index='第1话',delay=0),
              dict(season_id=5678,episode_id=0,title='待播节目',published=0,
                   pub_ts=1789880000,pub_index='第2话',delay=0),
              dict(season_id='https://bad.invalid/',title='伪造',published=0,pub_ts=1789880000)]
        read.return_value=(200,'',json.dumps({'code':0,'result':[{'episodes':rows}]}).encode())
        entries=pb.fetch('bangumi')
        self.assertEqual(len(entries),2)
        self.assertEqual(entries[0]['url'],'https://www.bilibili.com/bangumi/play/ep6789')
        self.assertIn('已更新',entries[0]['summary'])
        self.assertIn('计划',entries[1]['summary'])
        self.assertEqual(pb.inspect_link(entries[0]['url']),entries[0])

    @patch.object(pb,'_request')
    def test_gcores(self,read):
        sample="""<rss><channel><item><title>测试播客</title><link>https://www.gcores.com/radios/123</link>
                 <pubDate>Thu, 01 Jan 2026 00:00:00 +0000</pubDate></item></channel></rss>"""
        read.return_value=(200,'',sample.encode())
        self.assertEqual(pb.fetch('gcores')[0]['url'],'https://www.gcores.com/radios/123')

    @patch.object(pb,'_request')
    def test_official_index(self,read):
        page='<script>START星美术馆</script><div>西岸美术馆</div><div>龙美术馆</div>'
        read.side_effect=[(302,pb._RED,b''),(200,'',page.encode()),(200,'',page.encode())]
        first=pb.fetch('xiaohongshu')[0]
        self.assertEqual(first['source'],pb.CHANNELS['xiaohongshu'])
        self.assertIn('官方专题 · 非热门',first['title'])
        self.assertNotIn('START星美术馆',first['summary'])
        self.assertEqual(first,pb.inspect_link(first['url']))
        self.assertEqual(read.call_count,2)
        self.assertEqual(pb._canonical(pb._SPECIAL+'?fullscreen=true'),pb._SPECIAL)
        self.assertFalse(pb._canonical(pb._SPECIAL+'1'))

    @patch.object(pb,'_request')
    def test_one_index_retry(self,read):
        import time
        page='<div>西岸美术馆</div><div>龙美术馆</div>'.encode()
        read.side_effect=[(302,pb._RED,b''),TimeoutError(),(200,'',page)]
        before=time.monotonic()
        self.assertEqual(len(pb.fetch('xiaohongshu')),1)
        self.assertEqual([r.args[0] for r in read.call_args_list],[pb._HOME,pb._SPECIAL,pb._SPECIAL])
        self.assertLessEqual(read.call_args_list[-1].args[1]-time.monotonic(),5.0)
        self.assertLessEqual(max(r.args[1] for r in read.call_args_list)-before,8.0)

class Polling(unittest.TestCase):
    def poll(self,*rounds,active=('bilibili','ithome')):
        """Run the hourly loop over what the sources answer in each round. Returns the feed and the time between rounds."""
        home=Path(self.enterContext(tempfile.TemporaryDirectory()))
        clock,asked,halt=[1_900_000_000],[],threading.Event()
        feed=public_feed.Feed(NS(home=home,halt=halt,path=home/'chat.sqlite',live=NS(revoke=lambda:None)))
        feed.active=set(active)
        def wait(_):
            if len(asked)==len(rounds) and not feed.running and clock[0]-asked[-1]>10:return True
            clock[0]+=60
            return False
        halt.wait=wait
        def fetch(k):
            if k==min(active):asked.append(clock[0])
            return rounds[len(asked)-1][k]
        with patch.object(pb,'fetch',fetch),patch.object(public_feed,'time',NS(time=lambda:clock[0])):
            feed.run()
        return feed,[b-a for a,b in zip(asked,asked[1:])]

    def row(self,k,url):
        return [dict(title='一只猫午睡',url=url,summary='午后的院子',source=pb.CHANNELS[k])]

    def states(self,feed):
        return {c['id']:c['status'] for c in feed.status()['channels'] if c['enabled']}

    def test_no_network_keeps_what_was_read_and_asks_again_soon(self):
        good=dict(bilibili=self.row('bilibili','https://www.bilibili.com/video/'+BV),
                  ithome=self.row('ithome','https://www.ithome.com/0/123/456.htm'))
        gone=dict(bilibili=None,ithome=None)
        feed,gaps=self.poll(good,gone)
        self.assertEqual(self.states(feed),dict(bilibili='failed',ithome='failed'))
        self.assertEqual(len(feed.status()['items']),2)
        self.assertEqual(len(feed.choices('B站有什么好看的')),1)
        feed,gaps=self.poll(good,gone,good)
        self.assertEqual(self.states(feed),dict(bilibili='ok',ithome='ok'))
        self.assertGreaterEqual(gaps[0],3600)
        self.assertLessEqual(gaps[1],360)

    def test_one_source_down_or_empty_does_not_hurry_the_others(self):
        good=dict(bilibili=self.row('bilibili','https://www.bilibili.com/video/'+BV),
                  ithome=self.row('ithome','https://www.ithome.com/0/123/456.htm'))
        feed,gaps=self.poll(good,dict(good,bilibili=None),dict(good,bilibili=[]))
        self.assertEqual(self.states(feed),dict(bilibili='empty',ithome='ok'))
        self.assertEqual(len(feed.status()['items']),1)
        self.assertGreaterEqual(min(gaps),3600)

    def test_a_closed_list_still_says_that_notes_can_be_read(self):
        feed,_=self.poll(dict(xiaohongshu=None),active=('xiaohongshu',))
        self.assertEqual(self.states(feed),dict(xiaohongshu='仅公开笔记链接'))

    @patch.object(pb,'_request')
    def test_failure_is_not_an_empty_list(self,read):
        read.side_effect=socket.gaierror(8,'no network')
        for k in pb.CHANNELS:self.assertIsNone(pb.fetch(k),k)
        read.side_effect=None
        read.return_value=(200,'',json.dumps({'code':-412,'data':None}).encode())
        self.assertIsNone(pb.fetch('bilibili'))
        read.return_value=(200,'',json.dumps({'code':0,'data':{'list':[]}}).encode())
        self.assertEqual(pb.fetch('bilibili'),[])


class Index(unittest.TestCase):
    DAY=86400

    def setUp(self):
        self.db=sqlite3.connect(':memory:')
        self.addCleanup(self.db.close)

    def item(self,n,day,word):
        return dict(title=word+'的消息',summary=word+'今天有新的进展',url=f'https://news.example.org/{n}',
                    source='合成来源',published=day*self.DAY,tags=['合成'])

    def test_old_items_leave_the_index_and_the_rest_keeps_working(self):
        words=['天文馆','植物园','滑雪场','图书馆','水族箱']
        now=100*self.DAY
        old,liked,shared=self.item(1,100,words[0]),self.item(2,100,words[1]),self.item(3,100,words[2])
        self.assertEqual(events.ingest(self.db,[old,liked,shared],now),3)
        key=events._item(shared,now)[0]
        events.mark_shared(self.db,'1',key,now)
        now=113*self.DAY
        self.assertEqual(len(events.observe(self.db,'1',words[1],now)),1)
        for day in (115,116):
            # A feed that still lists the old items does not bring them back.
            now=day*self.DAY
            self.assertEqual(events.ingest(self.db,[old,liked,shared,self.item(4,115,words[3])],now),int(day==115))
        found=lambda word:[e['url'] for e in events.lookup(self.db,word,now)]
        self.assertEqual([found(w) for w in words[:4]],[[],[liked['url']],[],[self.item(4,0,'')['url']]])
        terms=lambda:self.db.execute('SELECT count(DISTINCT event) FROM public_terms').fetchone()[0]
        self.assertEqual(terms(),2)
        # The same news under another address still counts as shared.
        events.observe(self.db,'1',words[3],now)
        events.ingest(self.db,[dict(shared,url='https://news.example.org/9',published=now)],now)
        self.assertIsNone(events.suggest(self.db,'1',now))
        events.ingest(self.db,[dict(self.item(5,0,words[4]),published=now)],now)
        self.assertEqual(events.suggest(self.db,'1',now)['title'],words[4]+'的消息')

    def test_a_large_backlog_goes_in_small_steps(self):
        now=100*self.DAY
        events.ingest(self.db,[self.item(n,100,'天文馆') for n in range(250)],now)
        left=[]
        for _ in range(3):
            now=130*self.DAY
            events.ingest(self.db,[],now)
            left.append(self.db.execute('SELECT count(DISTINCT event) FROM public_terms').fetchone()[0])
        self.assertEqual(left,[150,50,0])

    def test_old_items_and_interests_do_not_multiply(self):
        now=100*self.DAY
        events.ingest(self.db,[],now)
        keys=[f'e{n}' for n in range(2000)]
        self.db.executemany("INSERT INTO public_versions VALUES(?,1,'','','','',?,'[]',?,NULL,NULL)",((k,now,k) for k in keys))
        self.db.executemany('INSERT INTO public_head VALUES(?,1)',((k,) for k in keys))
        self.db.executemany("INSERT INTO event_interest VALUES('1',?,1,?,1)",((k,now) for k in keys[:500]))
        steps=[]
        self.db.set_progress_handler(lambda:steps.append(1),1000)
        events.ingest(self.db,[],now)
        self.assertLess(len(steps),200)  # In thousands. It holds the write lock of the chat database.


class Dripping(unittest.TestCase):
    def test_a_server_that_drips_gives_its_slot_back(self):
        from pair_transport import use_pairs
        use_pairs(self)
        server=socket.create_server(('127.0.0.1',0))
        self.addCleanup(server.close)
        port,halt=server.getsockname()[1],threading.Event()
        self.addCleanup(halt.set)
        def drip(peer):
            with peer:
                try:
                    peer.recv(4096)
                    peer.sendall(b'HTTP/1.1 200 OK\r\nX-A: ')
                    while not halt.wait(.05):peer.sendall(b'a')
                except OSError:pass
        def serve():
            while True:
                try:threading.Thread(target=drip,args=(server.accept()[0],),daemon=True).start()
                except OSError:return
        threading.Thread(target=serve,daemon=True).start()
        connect=socket.socket.connect
        dns=[(socket.AF_INET,socket.SOCK_STREAM,0,'',('93.184.216.34',443))]
        plain=lambda ctx,sock,**kw:sock
        slots=threading.BoundedSemaphore(3)
        with (patch.object(pb,'_TIME',.5),patch.object(pb,'_SLOTS',slots),
              patch.object(socket,'getaddrinfo',return_value=dns),
              patch.object(socket,'create_connection',lambda *a,**k:self.connected(connect,port)),
              patch.object(socket.socket,'connect',lambda sock,_:connect(sock,('127.0.0.1',port))),
              patch.object(pb.ssl.SSLContext,'wrap_socket',plain)):
            item=public_reader._item('https://slow.example.org/a')
            self.assertFalse(public_reader.read_article(item,lambda:True)['available'])
            self.assertIsNone(pb.fetch('bilibili'))
            until=time.monotonic()+3
            while slots._value<3 and time.monotonic()<until:time.sleep(.02)
        self.assertEqual(slots._value,3)

    @staticmethod
    def connected(connect,port):
        sock=socket.socket()
        connect(sock,('127.0.0.1',port))
        return sock

    def test_a_cut_answer_is_a_timeout_and_never_a_short_page(self):
        near,far=socket.socketpair()
        with near,far:
            far.sendall(b'half')
            with self.assertRaises(TimeoutError):
                with pb._cut(near,time.monotonic()+.1):
                    self.assertEqual(near.recv(9),b'half')
                    self.assertEqual(near.recv(9),b'')

    def test_a_cut_is_a_timeout_even_if_the_clock_reads_early(self):
        near,far=socket.socketpair()
        with near,far,patch.object(pb.time,'monotonic',return_value=5.):
            with self.assertRaises(TimeoutError):
                with pb._cut(near,5.05):
                    self.assertEqual(near.recv(9),b'')


if __name__=='__main__':
    unittest.main()
