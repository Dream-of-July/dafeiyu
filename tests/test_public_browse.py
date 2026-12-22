from pathlib import Path
import json,sys,unittest
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parent.parent))
from luo import public_browse as pb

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

if __name__=='__main__':
    unittest.main()
