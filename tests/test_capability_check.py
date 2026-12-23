"""The CLI never needs a real installation, external network or QQ account."""
from contextlib import closing, ExitStack, redirect_stdout
import io
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from luo import bridge, liveconfig, memory, model, onebot, public_reader

if (Path(__file__).resolve().parents[1] / 'scripts').is_dir():
    from scripts import capability_check as check
from test_private_media import frame


@unittest.skipUnless((Path(__file__).resolve().parents[1] / 'scripts').is_dir(), 'scripts/ is not shipped')
class CapabilityCheck(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.names = ['model','writer','notes','web_search','page_read','web_search_cn','image_read','qq_transport',
                      'qq_read','history','memory','bilibili_card']

    def test_offline_cli(self):
        result = subprocess.run([sys.executable,'-B','scripts/capability_check.py','--home',str(self.home)],
                                check=True,capture_output=True,text=True)
        self.assertEqual(result.stderr,'')
        lines = result.stdout.splitlines()
        self.assertEqual([x.split()[0] for x in lines],self.names)
        for line in lines:
            if line.startswith('web_search'):
                self.assertRegex(line,r'^web_search(?:_cn)? ok fallback:no_key fake [0-9]+ms$')
            else:self.assertRegex(line,r'^[a-z_]+ ok fake [0-9]+ms$')
        self.assertEqual(list(self.home.iterdir()),[])

    def test_failure_redaction_and_exit(self):
        output = io.StringIO()
        with patch.object(check.Check,'image',side_effect=RuntimeError('不应写出 12345678')),redirect_stdout(output):
            self.assertEqual(check.main(['--home',str(self.home)]),1)
        self.assertEqual(len(output.getvalue().splitlines()),12)
        self.assertIn('image_read fail check_error ',output.getvalue())
        self.assertNotIn('不应写出',output.getvalue())
        self.assertNotIn('12345678',output.getvalue())

    def test_unconfigured_live_never_starts_network(self):
        with patch.object(check,'liveconfig') as config,patch.object(public_reader,'_send') as send,\
                patch.object(model,'_post') as post,redirect_stdout(io.StringIO()) as output:
            config.load.return_value = ('missing',None)
            self.assertEqual(check.main(['--home',str(self.home),'--live']),1)
            self.assertEqual(output.getvalue().count('binding_unavailable'),11)
            post.assert_not_called()
            send.assert_not_called()
        self.assertEqual(list(self.home.iterdir()),[])

    def test_live_with_synthetic_wal_and_in_memory_qq(self):
        bot = '999000111'
        chat = self.home/('chat-'+bot+'.sqlite')
        db = self.enterContext(closing(sqlite3.connect(chat)))
        db.execute('PRAGMA journal_mode=WAL')
        memory.init(db,bot)
        peer = memory.handle(db,'42','101')
        db.execute('INSERT INTO lines VALUES(NULL,?,?,?,?,?,?,?,?)',
                   ('42','1',peer,'私人回归样本',int(time.time()),'1','human','direct'))
        db.commit()
        before = chat.read_bytes(),Path(str(chat)+'-wal').read_bytes()
        meter = self.enterContext(closing(sqlite3.connect(self.home/'meter.sqlite')))
        meter.execute('CREATE TABLE ops(ts,lane,task,outcome,prompt,completion,charged)')
        plan = dict(bot=bot,rooms=['42'],provider=dict(lane='local',base='http://127.0.0.1/v1',model='offline'),
                    url='ws://127.0.0.1:1234',access='')
        self.enterContext(patch.object(liveconfig,'load',return_value=('ready',plan)))
        self.enterContext(patch.object(liveconfig,'exists_unchanged',return_value=True))
        self.enterContext(patch.object(public_reader,'_send',side_effect=check._fake_page))
        post = self.enterContext(patch.object(model,'_post',side_effect=check._fake_post))
        socket = self.enterContext(patch.object(onebot.socket,'create_connection')).return_value.__enter__.return_value
        socket.dup.return_value.__enter__.return_value = socket
        self.enterContext(patch.object(bridge,'_handshake'))
        actions = []
        def events(reader,**kwargs):
            for data in [dict(user_id=bot),dict(good=True,online=True)]:
                end = time.monotonic()+2
                while socket.sendall.call_count<=len(actions) and time.monotonic()<end:
                    time.sleep(.002)
                request = frame(socket.sendall.call_args.args[0])
                actions.append(request['action'])
                yield dict(status='ok',retcode=0,echo=request['echo'],data=data)
            reader.stop.wait(3)
        self.enterContext(patch.object(bridge,'_events',side_effect=events))
        with redirect_stdout(io.StringIO()) as output:
            self.assertEqual(check.main(['--home',str(self.home),'--live']),0,output.getvalue())
        self.assertEqual(actions,['get_login_info','get_status'])
        self.assertEqual(output.getvalue().count('ok verified'),10)
        for name in ('web_search','web_search_cn'):
            self.assertIn(name+' ok fallback:no_key ',output.getvalue())
        self.assertEqual(post.call_count,4)
        for call in post.call_args_list:
            self.assertNotIn('私人回归样本',call.args[2].decode())
        self.assertNotIn(bot,output.getvalue())
        self.assertNotIn('私人回归样本',output.getvalue())
        self.assertEqual(meter.execute('SELECT count(*) FROM ops').fetchone(),(3,))
        self.assertEqual((chat.read_bytes(),Path(str(chat)+'-wal').read_bytes()),before)
        self.assertFalse((self.home/'runtime.lock').exists())

    def test_three_page_attempts_and_chinese_probe(self):
        items=[dict(url=f'https://example.org/story/{n}') for n in range(4)]
        with ExitStack() as stack:
            probe=check.Check(self.home,False,stack)
            with patch.object(check.web_lookup,'search',return_value=dict(backend='openai',items=items)) as search:
                self.assertEqual(probe.search(),(True,'openai'))
                self.assertEqual(probe.search(check._TOPIC_CN),(True,'openai'))
                self.assertRegex(search.call_args.args[0],r'[\u3400-\u9fff]')
            shell=b'<title>Empty</title><script>load()</script>'
            with patch.object(public_reader,'_send',side_effect=[(200,'text/html',shell)]*2+[
                    (200,'text/html',b'<article><p>Text.</p></article>')]) as send:
                self.assertTrue(probe.page()[0])
                self.assertEqual([c.args[1] for c in send.call_args_list],['/story/0','/story/1','/story/2'])
            with patch.object(public_reader,'_send',return_value=(200,'text/html',shell)) as send:
                self.assertEqual(probe.page(),(False,'no_content'))
                self.assertEqual(send.call_count,3)
