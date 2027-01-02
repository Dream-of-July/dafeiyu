"""Offline Bilibili tool, including the actual TLS request and the chat queues."""
from concurrent.futures import Future
from dataclasses import replace
import json
from pathlib import Path
import tempfile
import threading
import time
from types import SimpleNamespace as NS
import unittest
from unittest.mock import patch

import test_public_reader
import test_mate_tools
import test_mate_live
import test_mate_private
from test_owner_name import use_legacy_owner as setUpModule
from luo import bili_text as bt, hearing, model, public_reader as reader
from windows import supervisor

BV = 'BV1234567890'
URL = reader._VIDEO + BV
AUDIO = 'https://a.bilivideo.com/file.m4s?x=abc'
SUB = '//aisubtitle.hdslb.com/1.json'


class Video(unittest.TestCase):
    reply = test_public_reader.Reader.reply

    def setUp(self):
        test_public_reader.Reader.setUp(self)
        home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.app = NS(home=home, controls=dict(watch=True))
        self.ready = self.enterContext(patch.object(hearing, 'ready', return_value='service'))
        self.video = self.enterContext(patch.object(hearing, 'takes_video', return_value=True))
        self.speech = self.enterContext(patch.object(hearing, 'transcribe', return_value='声音正文'))
        self.enterContext(patch.object(bt, '_PAUSE', 0))

    def api(self, **data):
        self.reply(json.dumps(dict(code=0, data=data)), 'application/json')

    def view(self, seconds=99, cid=1, bv=BV):
        self.api(bvid=bv, title='标题', owner=dict(name='作者'), pages=[
            dict(cid=cid, page=1, part='上', duration=seconds),
            dict(cid=cid+1, page=2, part='下', duration=seconds)])

    def subtitles(self, text='字幕正文'):
        self.api(subtitle=dict(subtitles=[dict(lan='en', subtitle_url='//en.hdslb.com/a'),
                                          dict(lan='zh-CN', subtitle_url=SUB)]))
        self.reply(json.dumps(dict(body=[dict(content=text)])), 'application/json')

    def audio(self, seconds=99, url=AUDIO, backups=(), bv=BV):
        self.view(seconds, bv=bv)
        self.api(need_login_subtitle=True, subtitle=dict(subtitles=[]))
        self.api(dash=dict(audio=[dict(bandwidth=90000, baseUrl='https://slow.bilivideo.cn/2'),
                                  dict(bandwidth=66000, base_url=url, backup_url=backups)]))
        self.reply(b'abc', 'audio/mp4', 206, 'Content-Range: bytes 0-2/3\r\n')

    def watch(self, url=URL, **kw):
        return bt.watch(self.app, url, guard=lambda: True, wait=4, **kw)[0]

    def test_public_chinese_and_part_before_any_speech_limit(self):
        self.view(3000)
        self.subtitles()
        result = self.watch(URL+'?p=2')
        self.assertEqual((result['source'], result['part'], result['text']), ('字幕', '下', '字幕正文'))
        self.assertIn('cid=2', self.calls[1])
        self.assertIn('Host: aisubtitle.hdslb.com', self.calls[2])
        self.ready.assert_not_called()
        self.speech.assert_not_called()

    def test_audio_range_cache_and_no_files(self):
        self.audio()
        result = self.watch()
        self.assertEqual(result['source'], '转写')
        self.assertIn('Referer: https://www.bilibili.com/\r\n', self.calls[-1])
        self.assertIn('Range: bytes=0-', self.calls[-1])
        self.assertFalse(any('Cookie:' in call for call in self.calls))
        self.speech.assert_called_once_with(self.app, 'service', b'abc', unittest.mock.ANY,
                                            'm4a', length=99, task='看视频')
        self.app = NS(home=self.app.home, controls=dict(watch=True))
        self.assertEqual(self.watch(), result)
        self.assertEqual(len(self.calls), 4)
        self.assertEqual([p.name for p in self.app.home.iterdir()], ['bili-text.sqlite'])

    def test_a_service_for_short_voices_is_not_sent_a_video(self):
        self.video.return_value = False
        self.view()
        self.api(need_login_subtitle=True, subtitle=dict(subtitles=[]))
        self.assertIn('转不了视频', self.watch()['reason'])
        self.speech.assert_not_called()
        self.assertFalse(any('playurl' in call for call in self.calls))

    def test_one_refusal_is_asked_again(self):
        self.reply(status=403)
        self.view()
        self.subtitles()
        self.assertEqual(self.watch()['text'], '字幕正文')

    def test_b23_uses_only_bvid_and_page(self):
        self.reply(status=302, extra=f'Location: {URL}?p=2&share_source=qq\r\n')
        self.view()
        self.subtitles()
        self.assertEqual(self.watch('https://b23.tv/abcde')['part'], '下')
        self.assertIn('GET /x/web-interface/view?bvid='+BV+' HTTP', self.calls[1])
        self.assertEqual(len(self.calls), 4)

    def test_unapproved_sites_ports_redirects_and_private_dns(self):
        for link in ['https://b23.tv.evil.com/abcde', 'http://b23.tv/abcde', URL+'?next=bad', URL+'?p=0']:
            self.assertFalse(self.watch(link)['available'])
        self.assertEqual(self.calls, [])
        self.reply(status=301, extra='Location: https://example.org/video/'+BV+'\r\n')
        self.assertFalse(self.watch('https://b23.tv/abcde')['available'])
        self.reply(status=302, extra='Location: '+URL+'\r\n')
        self.assertFalse(self.watch()['available'])
        self.assertEqual(len(self.calls), 2)
        self.addresses.append('127.0.0.1')
        self.assertFalse(self.watch()['available'])
        self.assertEqual(len(self.calls), 2)
        self.speech.assert_not_called()

    def test_backup_after_invalid_and_redirect(self):
        self.audio(100, 'https://fakebilivideo.com/1', ['https://a.bilivideo.cn:8080/2',
                   'https://a.bilivideo.com/3', 'https://b.akamaized.net:443/4'])
        sound = self.replies.pop()
        self.reply(status=302, extra='Location: https://evil.org/\r\n')
        self.replies.append(sound)
        self.assertTrue(self.watch()['available'])
        self.assertIn('GET /3 ', self.calls[-2])
        self.assertIn('GET /4 ', self.calls[-1])
        self.assertEqual(len(self.calls), 5)

    def test_size_and_time(self):
        self.reply('x', 'application/json', extra='Content-Length: 1048577\r\n')
        self.assertFalse(self.watch()['available'])
        for header in ('bytes 0-25165823/25165825', 'bytes 1-2/3', 'bytes 0-5/6'):
            self.reply('abc', 'audio/mp4', 206, 'Content-Range: '+header+'\r\n')
            with self.assertRaises(ValueError):
                bt._get('audio', AUDIO, time.monotonic()+5, lambda: True)
        with self.assertRaises(TimeoutError):
            bt._get('audio', AUDIO, time.monotonic()-1, lambda: True)
        self.assertEqual(len(self.calls), 4)
        self.speech.assert_not_called()

    def test_duration_service_budget_and_failure(self):
        self.view(2701)
        self.api(need_login_subtitle=True)
        self.assertIn('45 分 1 秒', self.watch()['reason'])
        self.ready.return_value = None
        self.view()
        self.api(need_login_subtitle=True)
        self.assertIn('没选转写服务', self.watch()['reason'])
        self.speech.assert_not_called()
        self.ready.return_value = 'line'
        for error, reason in [('budget', '今天的额度用完了'), ('bad_response', '转写失败')]:
            self.audio()
            self.speech.side_effect = model.ModelError(error)
            self.assertEqual(self.watch()['reason'], reason)
            self.assertEqual([p.name for p in self.app.home.iterdir()], ['bili-text.sqlite'])

    def test_day_limit_persists_and_rolls_at_utc(self):
        with patch.object(bt.time, 'time', return_value=86400*5-1) as now:
            for i, seconds in enumerate((2700,2700,1800,1)):
                self.app = NS(home=self.app.home, controls=dict(watch=True))
                self.audio(seconds, bv=BV[:-1]+str(i))
                r = self.watch(URL[:-1]+str(i))
                if i < 3:
                    self.assertTrue(r['available'], r)
                else:
                    self.assertIn('今天看得够多', r['reason'])
                    self.assertEqual(len(self.replies),2)
                    self.replies.clear()
            self.assertEqual(self.speech.call_count, 3)
            now.return_value += 1
            self.audio(1, bv=BV[:-1]+'3')
            self.assertTrue(self.watch(URL[:-1]+'3')['available'])

    def test_coalesce_and_keep_paid_result_on_sql_failure(self):
        self.audio()
        gate = threading.Event()
        self.addCleanup(gate.set)
        self.speech.side_effect = lambda *a, **k: gate.wait(3) and '原话'
        with patch.object(bt._Library, 'save', side_effect=bt.sqlite3.OperationalError()):
            def begin():
                return bt.watch(self.app, URL, guard=lambda: True, wait=0)
            r, token = begin()
            self.assertEqual(r, dict(available=False, status='watching'))
            self.assertEqual(begin()[1], token)
            self.assertIsNone(bt.completed(self.app, [token]))
            gate.set()
            self.assertEqual(self.watch()['text'], '原话')
            self.assertEqual(bt.completed(self.app, [token]), '')
        self.assertEqual(self.watch()['text'], '原话')
        with patch.object(bt.storage, 'connect', side_effect=bt.sqlite3.OperationalError()):
            self.assertEqual(self.watch()['text'], '原话')
        self.assertEqual(self.speech.call_count, 1)
        self.assertEqual(len(self.calls), 4)

    def test_concurrency_queue_and_subtitles_bypass(self):
        library = bt._library(self.app)
        gate, entered = threading.Event(), threading.Event()
        self.addCleanup(gate.set)
        def speak(*args, **kwargs):
            entered.set()
            gate.wait(4)
            return '好'
        self.speech.side_effect = speak
        def read():
            return library.read('?',dict(seconds=1),None,lambda: True)
        from concurrent.futures import ThreadPoolExecutor
        with patch.object(bt,'_subtitles',return_value=None) as sub, patch.object(bt,'_sound',return_value=b'a'), ThreadPoolExecutor(4) as pool:
            first = pool.submit(read)
            self.assertTrue(entered.wait(2))
            rest = [pool.submit(read) for _ in range(3)]
            done = test_mate_live.finished(rest,timeout=2,return_when='FIRST_COMPLETED').done
            self.assertEqual(len(done),1)
            self.assertIn('排队',done.pop().result()['reason'])
            self.assertEqual(self.speech.call_count,1)
            sub.return_value = '字幕'
            self.assertEqual(read()['source'],'字幕')
            gate.set()
            self.assertTrue(first.result()['available'])
        self.assertEqual(self.speech.call_count,3)

    def test_queue_time_does_not_spend_network_budget(self):
        class Queue:
            def __enter__(self):
                clock.return_value += 121

            def __exit__(self, *args):
                pass

        self.audio()
        with patch.object(bt.time,'monotonic',return_value=1) as clock, patch.object(bt._library(self.app),'single',Queue()):
            self.assertTrue(self.watch()['available'])

    def test_resume_never_restarts_on_miss(self):
        self.assertFalse(self.watch(resume=((URL,1,'lost'),))['available'])
        self.speech.assert_not_called()
        self.assertFalse(self.calls)

    def test_archive_limit_and_exact_segments(self):
        library = bt._library(self.app)
        for i in range(201):
            library.save((BV,str(i)),dict(available=True,text=str(i)),[(URL,i+1)])
        self.assertIsNone(library.cached((URL,1)))
        self.assertEqual(library.cached((URL,2))['text'],'1')
        original = '甲'*11998+'。'+'乙'*12001+'！'
        result = dict(available=True,text=original)
        chunks = [bt._segment(result,i) for i in range(1,4)]
        self.assertTrue(chunks[0]['text'].endswith('。'))
        self.assertEqual(''.join(c['text'] for c in chunks),original)
        self.assertTrue(all(c['segments']==3 and len(c['text'])<=12000 for c in chunks))

    def test_windows_broker_exact_scope_and_chunks(self):
        for request in [['audio', 'https://x.bilivideo.com.evil.org/a', 0], ['audio', AUDIO, 1],
                        ['audio','https://foo.bilivideo.cn:8443/a',0], ['sub',AUDIO,0],
                        ['player',bt._API+'v2?bvid='+BV+'&cid=3&next=x',0],
                        ['view',reader.public._VIEW+BV+'&cookie=1',0], ['short',URL,0]]:
            with self.assertRaises(ValueError):
                supervisor.network_http('bili',request,5)
        self.assertEqual(self.calls,[])
        self.reply(json.dumps(dict(code=0,data=dict(ok=True))),'application/json')
        self.assertEqual(supervisor.network_http('bili',['player',bt._API+'v2?bvid='+BV+'&cid=3',0],5)[0],200)
        n = bt._CHUNK
        self.reply(b'a'*n,'audio/mp4',206,f'Content-Range: bytes 0-{n-1}/{n+3}\r\n')
        self.reply(b'end','audio/mp4',206,f'Content-Range: bytes {n}-{n+2}/{n+3}\r\n')
        broker = NS(fetch=supervisor.network_http)
        with patch.object(bt.native,'network_broker',return_value=broker,create=True):
            self.assertEqual(bt._get('audio',AUDIO,time.monotonic()+10,lambda:True),b'a'*n+b'end')
        self.assertIn(f'Range: bytes={n}-{2*n-1}',self.calls[-1])


class Toolbox(unittest.TestCase):
    def setUp(self):
        self.case = test_mate_tools.ToolTurn()
        self.addCleanup(self.case.doCleanups)
        self.case.setUp()
        self.case.app.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        # Windows does not offer this; the first test says so on every system.
        self.enterContext(patch('platforms.capabilities.windows_host',return_value=False))

    def test_disabled_identical_and_opening_scope(self):
        c = self.case
        ask = replace(c.ask, text=URL, opening=True)
        c.collect(test_mate_tools.ANSWER, ask=ask)
        before = json.dumps(c.body(),ensure_ascii=False)
        c.app.controls['watch'] = False
        c.collect(test_mate_tools.ANSWER, ask=ask)
        self.assertEqual(json.dumps(c.body(),ensure_ascii=False),before)
        self.assertNotIn('watch_video', before)
        c.app.controls['watch'] = True
        with patch.object(bt,'watch') as watch:
            found = c.collect(test_mate_tools.ANSWER,ask=ask)
            self.assertIn('watch_video',found.session.tools)
            watch.assert_not_called()
            with patch('platforms.capabilities.windows_host',return_value=True):
                self.assertNotIn('watch_video',c.collect(test_mate_tools.ANSWER,ask=ask).session.tools)

    def test_watching_is_recorded_before_the_next_model_call(self):
        c = self.case
        c.app.controls['watch'] = True
        tickets = []
        ask = replace(c.ask,text=URL,on_watching=lambda db,items: tickets.extend(items))
        result = dict(available=False,status='watching')
        ticket = (URL,1,'pending')
        with patch.object(bt,'watch',return_value=(result,ticket)) as watch:
            c.collect(test_mate_tools.lookup(dict(op='watch_video',url=URL)),test_mate_tools.ANSWER,ask=ask)
            self.assertEqual(tickets,[ticket])
            self.assertLessEqual(watch.call_args.kwargs['wait'],40)

    def test_opt_out_url_provenance_and_results(self):
        c = self.case
        c.app.controls['watch'] = True
        lookup = test_mate_tools.lookup(dict(op='watch_video',url=URL,**{'from':2}))
        with patch.object(bt,'watch',return_value=(dict(available=True,title='原题',text='https://evil.org/'),None)) as watch:
            for text in ('别上网搜 '+URL, '查查 '+URL[:-1]+'3'):
                s = c.collect(lookup,test_mate_tools.ANSWER,ask=replace(c.ask,text=text)).session
                self.assertNotIn('watch_video',s.attempted)
            watch.assert_not_called()
            c.search.return_value['items'] = [dict(url=URL)]
            found = c.collect(test_mate_tools.lookup(dict(op='web_search',q='星系',fresh=True)),
                              lookup,test_mate_tools.ANSWER)
            s = found.session
            self.assertIn('watch_video',s.attempted)
            self.assertTrue(s.external_read)
            self.assertEqual(s.read_pages[URL]['title'],'原题')
            self.assertEqual(watch.call_args.kwargs['number'],2)
            self.assertNotIn('https://evil.org/',found.urls)


class Continuations(unittest.TestCase):
    def fixture(self, cls):
        case = cls()
        self.addCleanup(case.doCleanups)
        case.setUp()
        self.ticket = (URL, 1, 'pending')
        self.future = Future()
        self.asks = []
        return case

    def pending(self, app):
        app.controls.update(watch=True,lookup='adaptive')
        bt._library(app).tickets['pending'] = (time.monotonic()+900,self.future)

    def finish(self, app):
        record = dict(available=True,source='字幕',text='原文不会直接发出去')
        bt._library(app).save((BV,'1'),record,[(URL,1)])
        self.future.set_result(record)

    def group(self):
        c = self.fixture(test_mate_live.Worker)
        c.app.home = c.path.parent
        self.pending(c.app)
        def collect(app,db,m,ask,*,now,guard):
            self.asks.append(ask)
            self.background_guard = guard
            if not ask.video_resume:
                ask.on_watching(db,[self.ticket])
                return c.found(text='还在看',session=NS())
            return c.found(text='存档已经读到')
        c.tools(collect)
        c.add('大肥鱼，里面说了什么 '+URL)
        c.script.extend([dict(need='想看'),dict(say=['还在看'])])
        c.drain()
        self.assertEqual(c.texts(),['还在看'])
        self.assertTrue(c.db.execute("SELECT 1 FROM owed WHERE peer LIKE 'video:%'").fetchone())
        return c

    def test_group_returns_once_and_preserves_original_mid(self):
        c = self.group()
        self.finish(c.app)
        c.script.extend([dict(need='想看'),dict(say=['我读完了'])])
        c.live.mate._due(c.now)
        c.drain()
        self.assertEqual(c.texts(),['还在看','我读完了'])
        self.assertEqual([ask.mid for ask in self.asks],['1','1'])
        self.assertTrue(self.asks[-1].video_resume)
        c.live.mate._due(c.now+10)
        self.assertFalse(c.live.busy())
        self.assertEqual(c.db.execute('SELECT * FROM owed').fetchall(),[])

    def test_group_restart_incomplete_is_failure_without_lookup(self):
        c = self.group()
        c.live.mate.close()
        c.live.mate = None
        del c.app._bili_text
        c.script.append(dict(say=['没看成']))
        c.now += 5
        c.step()
        c.drain()
        self.assertEqual(c.texts(),['还在看','没看成'])
        self.assertIn('没看成',c.calls[-1][1].text)
        self.assertEqual(len(self.asks),1)

    def test_group_withdrawn(self):
        c = self.group()
        c.withdrawn.add(('10','1'))
        self.finish(c.app)
        c.live.mate._due(c.now)
        self.assertFalse(c.live.busy())
        self.assertEqual(c.db.execute('SELECT * FROM owed').fetchall(),[])

    def test_group_background_outlasts_ordinary_message_age(self):
        c = self.group()
        c.now += 240
        self.assertTrue(self.background_guard())
        c.live.revoke('10')
        self.assertFalse(self.background_guard())

    def test_group_expiry(self):
        c = self.group()
        self.finish(c.app)
        c.live.mate._due(c.now+901)
        self.assertFalse(c.live.busy())
        self.assertEqual(c.db.execute('SELECT * FROM owed').fetchall(),[])

    def test_group_revoked_before_completion(self):
        c = self.group()
        c.live.revoke('10')
        self.finish(c.app)
        c.live.mate._due(c.now)
        self.assertFalse(c.live.busy())
        self.assertEqual(c.db.execute('SELECT * FROM owed').fetchall(),[])

    def test_group_mixed_batch(self):
        c = self.group()
        self.finish(c.app)
        from luo import attention
        state = c.live.mate.attention._rooms['10']
        state.pending['addressed','p9'] = attention._Pending('addressed','99','p9',c.now,999,c.now,c.now)
        c.live.mate._due(c.now)
        self.assertTrue(next(t for t in c.live.mate.ready if t.mid=='1').video_resume)

    def private(self):
        c = self.fixture(test_mate_private.PrivateTurns)
        c.stub(during=lambda: c.asks[-1].on_watching(None,[self.ticket]))
        self.pending(c.studio)
        c.script = [dict(need='想看'),dict(say=['还在看'])]
        c.feed(1,'里面说了什么 '+URL)
        self.assertEqual(c.out,[(test_mate_private.A,'还在看')])
        self.assertTrue(c.inbox.video_waiting)
        return c

    def test_private_returns_once_after_restart_from_archive(self):
        from luo import mate_private
        c = self.private()
        c.end()
        self.finish(c.studio)
        del c.studio._bili_text
        c.script = [dict(say=['看完了'])]
        c.start()
        mate_private.resume_videos(c.inbox)
        c.inbox._q.join()
        self.assertEqual([text for uid,text in c.out],['还在看','看完了'])
        self.assertEqual([ask.mid for ask in c.asks],['1','1'])
        self.assertTrue(c.asks[-1].video_resume)
        self.assertEqual(c.rows()[0][2],'还在看\n看完了')
        mate_private.resume_videos(c.inbox)
        self.assertFalse(c.inbox.video_waiting)

    def test_private_switch_off_drops_even_if_reenabled(self):
        from luo import mate_private
        c = self.private()
        c.studio.controls['watch'] = False
        mate_private.resume_videos(c.inbox)
        c.studio.controls['watch'] = True
        self.finish(c.studio)
        mate_private.resume_videos(c.inbox)
        self.assertFalse(c.inbox.video_waiting)
        self.assertEqual(len(c.out),1)

    def test_private_revoked_before_completion(self):
        from luo import mate_private
        c = self.private()
        c.inbox.revoke(test_mate_private.A)
        self.finish(c.studio)
        mate_private.resume_videos(c.inbox)
        self.assertFalse(c.inbox.db.execute('SELECT 1 FROM inbox_video').fetchone())
        self.assertEqual(len(c.out),1)

    def test_private_recall(self):
        from luo import mate_private
        c = self.private()
        c.removed.add((test_mate_private.A,'1'))
        self.finish(c.studio)
        mate_private.resume_videos(c.inbox)
        self.assertFalse(c.inbox.db.execute('SELECT 1 FROM inbox_video').fetchone())
        self.assertEqual(len(c.out),1)
