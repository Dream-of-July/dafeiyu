"""Synthetic pages and OneBot frames only."""
import json
import threading
import time
import unittest
from types import SimpleNamespace as NS
from unittest.mock import patch

import test_conversation_flow as group
import test_private_inbox as dm
from test_private_media import frame
from luo import bili_card, bridge, onebot, public_reader

URL = 'https://sspai.com/post/12345'
IMAGE = 'https://img.example.org/a.jpg'
ITEM = dict(url=URL, source='网站', title='纸船', summary='折法', cover=IMAGE)


class Delivery(unittest.TestCase):
    def setUp(self):
        self.read = self.enterContext(patch.object(public_reader, '_request', side_effect=OSError()))
        self.sent = []
        self.app = NS(controls={})
        self.allowed = True

    def deliver(self, text=URL, items=(ITEM,), result=('sent','42'), session=None):
        def send(message, first):
            self.sent.append((message, first))
            return ('sent','11') if isinstance(message, str) else result
        return bili_card.deliver(self.app, NS(_admin_call=self.fail), text, lambda:self.allowed,
                                 send, peer=dm.A, items=items, session=session)

    def test_web_prefix_and_receipt(self):
        self.assertEqual(self.deliver('看 '+URL), ('sent','42','11','link_card: sent'))
        self.assertEqual(self.sent[0], ('看',True))
        self.assertEqual(self.sent[1][0].jump_url, URL)
        self.read.assert_not_called()

    def test_selection_and_switch(self):
        for raw in (URL+' '+URL, URL+'，https://example.org', URL+','+URL,
                    URL+' https://www.bilibili.com/video/BV1a12345678',
                    'https://127.0.0.1','https://[::1]/','https://test.local/a','https://user:pass@example.org',
                    'https://@example.org/', 'http://10.0.0.1', 'ftp://example.org', 'file:///example.org',
                    'https://example.org/movie.mp4','https://example.org/blog这段是聊天'):
            self.assertEqual(self.deliver(raw,[dict(ITEM,url=raw)])[-1],'',raw)
            self.assertEqual(self.sent[-1],(raw,True))
        self.app.controls['bili_card']=False
        for raw in (URL,'https://www.bilibili.com/video/BV1a12345678'):
            self.assertEqual(self.deliver(raw)[-1],'')
            self.assertEqual(self.sent[-1],(raw,True))
        self.read.assert_not_called()

    def test_metadata_order_original_target_and_limits(self):
        html = ('<title>网页</title><meta property="og:title" content="头条">'
                '<meta name="description" content="内容"><meta property="og:description" content="摘要">'
                '<meta property="og:image" content="cover.jpg"><meta property="og:url" content="https://other.org">')
        raw = 'http://News.example.org/story?utm_source=abc#part'
        self.read.side_effect = [(302,'/news/post',b''),(200,'text/html',html.encode())]
        self.assertEqual(self.deliver(raw,())[-1],'link_card: sent')
        self.assertEqual(self.sent[-1][0].params(None,dm.A),dict(user_id=int(dm.A),title='头条',desc='摘要',
            jump_url=raw,preview_url='https://news.example.org/news/cover.jpg'))
        self.assertEqual([c.args[0] for c in self.read.call_args_list],
                         ['https://news.example.org/story','https://news.example.org/news/post'])
        self.assertEqual(self.read.call_args_list[0].args[1],self.read.call_args_list[1].args[1])
        self.read.side_effect = [(200,'text/html',html.encode())]*2
        session = NS(read_pages={URL:dict(title='读过的',description='这轮读过的简介')})
        self.deliver(items=[dict(url=URL,title='  已知\n\x01 ' + '甲'*110)],session=session)
        card = self.sent[-1][0]
        self.assertEqual((card.title,card.desc),('已知 '+'甲'*97,'这轮读过的简介'))
        self.deliver(items=(),session=session)
        self.assertEqual(self.sent[-1][0].title,'读过的')
        self.app.browse = NS(status=lambda:dict(items=[dict(ITEM,summary='乙'*150)]))
        self.deliver(items=(),session=session)
        self.assertEqual(self.sent[-1][0].desc,'乙'*100)

    def test_no_title_non_web_or_unsafe_resolution(self):
        for response, items in [((200,'text/html',b'<h1>not title</h1>'),()),
                                ((302,'https://elsewhere.org/',b''),()),
                                ((200,'application/json',b'{"title":"no"}'),[dict(url=URL,title='已知')]),
                                ((200,'text/plain',b'line\ntext'),()),
                                (ValueError('not public'),[dict(url=URL,title='已知')])]:
            self.read.side_effect = [response]
            self.assertIn('link_card: fallback:',self.deliver('看 '+URL,items)[-1])
            self.assertEqual(self.sent[-1],('看 '+URL,True))

    def test_cover_rules_and_description(self):
        for raw in ('http://example.org/p','https://user@example.org/', 'https://@example.org/',
                    'https://127.0.0.1/p','//foo.local/image','https://img.example.org:8443/p',
                    'file:///tmp/a','https://[::1]/','javascript:bad',''):
            html = f'<title>纸船</title><meta property="og:image" content="{raw}">'
            self.read.side_effect = [(200,'text/html',html.encode())]
            self.deliver(items=())
            self.assertEqual(self.sent[-1][0].params(group.ROOM,''),dict(group_id=int(group.ROOM),
                             title='纸船',desc='sspai.com',jump_url=URL))
        for name, expected in [('description','介绍'),('og:site_name','介绍')]:
            html = f'<title>标题</title><meta name="{name}" content="介绍">'
            self.read.side_effect = [(200,'text/html',html.encode())]
            self.deliver(items=())
            self.assertEqual(self.sent[-1][0].desc,expected)

    def test_deadline_and_revocation(self):
        release, finished = threading.Event(), threading.Event()
        def late(*args):
            release.wait(1)
            finished.set()
            return 200,'text/html',b'<title>late</title>'
        self.read.side_effect = late
        with patch.object(bili_card,'_TIMEOUT',.04):
            self.assertEqual(self.deliver(items=())[-1],'link_card: fallback:timeout')
        release.set()
        self.assertTrue(finished.wait(1))
        self.assertEqual(self.sent,[(URL,True)])
        self.sent.clear()
        def prefix(message, first):
            self.sent.append(message)
            self.allowed=False
            return 'sent','33'
        result = bili_card.deliver(self.app,NS(_admin_call=self.fail),'看 '+URL,lambda:self.allowed,prefix,
                                   items=[ITEM],peer=dm.A)
        self.assertEqual(result,('unknown','','33','link_card: fallback:revoked'))
        self.assertEqual(self.sent,['看'])

    def test_bili_stays_on_packet_route(self):
        import test_bili_card as bili
        with patch.object(bili_card,'_build',return_value=(bili_card.CardSegment({}),'')) as build:
            self.assertEqual(self.deliver(bili.URL,[bili.ITEM])[-1],'bili_card: sent')
            build.assert_called_once()
        self.read.assert_not_called()


class Wire(unittest.TestCase):
    """Drive the real dispatch loop with an in-memory server, including ack/echo races."""
    def setUp(self):
        import queue
        from luo import link_card
        self.enterContext(patch.object(link_card,'_ECHO_WAIT',.01))
        self.enterContext(patch.object(onebot,'RECEIPT_TIMEOUT',.25))
        self.enterContext(patch.object(onebot.qq_faces,'stale',return_value=False))
        self.enterContext(patch.object(bridge,'_handshake'))
        self.enterContext(patch.object(public_reader,'_request',side_effect=OSError()))
        self.frames, self.received, self.mode = [], [], 'echo'
        self.events = queue.Queue()
        self.enterContext(patch.object(bridge,'_events',return_value=iter(self.events.get,None)))
        self.connected = threading.Event()
        self.bot = onebot.OneBot('ws://127.0.0.1:1234','fake',group.BOT,[group.ROOM],self.received.append,
             threading.Event(),lambda status:self.connected.set() if status=='connected' else None)
        self.bot.inbox = NS(contacts={dm.A:{}}, _accepting=True, studio=NS(private_allowed=lambda uid:uid==dm.A),
                            claim_reply=lambda uid,text,guard:guard())
        self.socket = onebot._Wire(NS(sendall=self.emit,shutdown=lambda *_:None),self.bot.halt)
        self.reader = threading.Thread(target=self.bot._read,args=(self.socket,),daemon=True)
        self.reader.start()
        self.addCleanup(self.stop)
        self.assertTrue(self.connected.wait(1))

    def stop(self):
        self.events.put(None)
        self.reader.join(1)
        self.assertFalse(self.reader.is_alive())
        self.assertFalse(self.received)
        self.assertFalse(self.socket.shares)

    def row(self, **kw):
        params = self.card
        target = (dict(message_type='group',group_id=params.get('group_id')) if 'group_id' in params
                  else dict(message_type='private',target_id=dm.A))
        ark = dict(meta=dict(news=dict(jumpUrl=params['jump_url'])))
        return dict(dict(target,post_type='message_sent',time=int(time.time()),self_id=self.bot.bot,
                         user_id=self.bot.bot,sender=dict(user_id=self.bot.bot),message_id=88,
                         message=[dict(type='json',data=dict(data=json.dumps(ark)))]),**kw)

    def emit(self, raw):
        request = frame(raw)
        action, params = request['action'], request['params']
        reply = dict(status='ok',retcode=0,data=None,echo=request['echo'])
        if action=='get_login_info':
            self.events.put(dict(reply,data=dict(user_id=self.bot.bot)))
            return
        self.frames.append((action,params))
        if action=='send_tuwen_ark':
            self.card = params
            if self.mode in ('echo','contradiction') or self.mode=='cover' and 'preview_url' not in params:
                self.events.put(self.row())
            if (self.mode in ('fail','absent','contradiction','timeout','reset','async')
                    or self.mode=='cover' and 'preview_url' in params):
                reply.update(status='failed',retcode=1 if self.mode=='async' else 1404,
                             wording={'absent':'Action not found','timeout':'timed out','reset':'ECONNRESET'}.get(self.mode,'error'))
            elif self.mode=='partial':
                raise BrokenPipeError()
            elif self.mode=='drop':
                self.socket.drop()
                return
            elif self.mode=='lost':
                return
        elif action.endswith('_msg_history'):
            if self.mode=='slow':
                return
            rows = [self.row()] if self.mode=='history' else []
            rows.extend([self.row(message_id=71,user_id=dm.B,sender=dict(user_id=dm.B)),
                         self.row(message_id=72,sender=dict(user_id=dm.B)),
                         self.row(message_id=73,time=int(time.time())-30),
                         self.row(message_id=74,group_id='999'),
                         self.row(message_id=75,message=[dict(type='text',data=dict(text=URL))]),
                         self.row(message_id=76,message=[dict(type='json',data=dict(data=dict(jumpUrl=URL+'/')))])])
            reply['data'] = dict(messages=rows)
        else:
            reply['data'] = dict(message_id=100+len(self.frames))
        self.events.put(reply)

    def deliver(self, private, words=''):
        self.frames.clear()
        text = words+URL
        guard = lambda:True
        if private:
            return bili_card.deliver(NS(),self.bot,text,guard,
                lambda msg,first:self.bot.send_private(dm.A,msg,guard),peer=dm.A,items=[ITEM])
        original = [dict(type='reply',data=dict(id='7')),dict(type='text',data=dict(text=text))]
        return bili_card.deliver(NS(),self.bot,original,guard,
            lambda msg,first:self.bot.send(group.ROOM,msg,guard),room=group.ROOM,items=[ITEM])

    def actions(self):
        return [a for a,_ in self.frames]

    def test_echo_history_and_no_id(self):
        for private in (False,True):
            target = dict(user_id=int(dm.A)) if private else dict(group_id=int(group.ROOM))
            history = 'get_friend_msg_history' if private else 'get_group_msg_history'
            for self.mode in ('echo','history','miss'):
                with self.subTest(private=private,mode=self.mode):
                    expected = ('unknown','','','link_card: unconfirmed') if self.mode=='miss' else (
                        'sent','88','88','link_card: sent')
                    self.assertEqual(self.deliver(private),expected)
                    self.assertEqual(self.card,dict(target,title='纸船',desc='折法',jump_url=URL,preview_url=IMAGE))
                    self.assertEqual(self.actions(),['send_tuwen_ark']+([] if self.mode=='echo' else [history]))
                    if self.mode!='echo':
                        self.assertEqual(self.frames[-1][1],dict(target,count=100))
            self.assertEqual(self.deliver(private,'看 '),('sent','101','101','link_card: unconfirmed'))
            if not private:
                self.assertEqual(self.frames[0][1]['message'][0],dict(type='reply',data=dict(id='7')))

    def test_rejections_and_unknowns(self):
        for private in (False,True):
            send = 'send_private_msg' if private else 'send_group_msg'
            for self.mode in ('absent','fail'):
                # Once with the page's cover and once with QQ's own picture. Then the link as text.
                note = 'link_card: fallback:send_failed:1404_'+('Action_not_found' if self.mode=='absent' else 'error')
                self.assertEqual(self.deliver(private),('sent','103','103',note))
                self.assertEqual(self.actions(),['send_tuwen_ark','send_tuwen_ark',send])
                self.assertNotIn('preview_url',self.card)
                self.assertEqual(self.deliver(private,'看 '),('sent','104','101',note))
                self.assertEqual(self.actions(),[send,'send_tuwen_ark','send_tuwen_ark',send])
                self.assertEqual(self.frames[-1][1]['message'],[dict(type='text',data=dict(text=URL))])
            for self.mode in ('timeout','lost','reset','async','contradiction'):
                self.assertEqual(self.deliver(private,'看 '),('unknown','','101','link_card: unconfirmed'))
                self.assertEqual(self.actions(),[send,'send_tuwen_ark'])

    def test_a_refused_cover_does_not_cost_the_card(self):
        for private in (False,True):
            self.mode = 'cover'
            self.assertEqual(self.deliver(private),('sent','88','88','link_card: sent'))
            self.assertEqual(self.actions(),['send_tuwen_ark']*2)

    def test_partial_frame(self):
        self.mode='partial'
        self.assertEqual(self.deliver(False)[0],'unknown')
        self.assertEqual(self.actions(),['send_tuwen_ark'])

    def test_disconnect(self):
        self.mode='drop'
        self.assertEqual(self.deliver(True)[0],'unknown')
        self.assertEqual(self.actions(),['send_tuwen_ark'])

    def test_history_budget(self):
        from luo import link_card
        self.mode='slow'
        self.assertEqual(link_card._CLAIM_TIMEOUT,4)
        start=time.monotonic()
        # Room for a busy machine to get as far as the history, and no other limit that could end it first.
        with patch.object(link_card,'_CLAIM_TIMEOUT',.8), patch.object(onebot,'RECEIPT_TIMEOUT',30):
            self.assertEqual(self.deliver(True)[0],'unknown')
        self.assertLess(time.monotonic()-start,3)
        self.assertEqual(self.actions(),['send_tuwen_ark','get_friend_msg_history'])

    def test_scoped_action_only(self):
        from luo import link_card
        card=link_card.Card(URL,'纸船','摘要')
        params=card.params(group.ROOM,'')
        claim=link_card.Claim(self.socket,group.ROOM,'',card)
        for data, token in [(params,None),(dict(params,user_id=1),claim),(dict(params,group_id=123),claim),
                            (dict(params,extra='x'),claim),(dict(params,preview_url='http://localhost/'),claim)]:
            with self.assertRaises(ValueError):
                self.bot._admin_call('send_tuwen_ark',group.ROOM,data,lambda:True,extension=True,share=token)
        for uid in (self.bot.bot,dm.B):
            self.assertEqual(self.bot.send_private(uid,card,lambda:True),('failed',''))
        self.assertEqual(self.bot.send('555',card,lambda:True),('failed',''))
        self.assertEqual(self.bot.send(group.ROOM,card,lambda:False),('failed',''))
        self.bot.inbox.studio.private_allowed=lambda uid:False
        self.assertEqual(self.bot.send_private(dm.A,card,lambda:True),('failed',''))
        self.assertFalse(self.frames)

    def test_group_settles_original_draft(self):
        c = group.Offline()
        self.addCleanup(c.doCleanups)
        c.setUp()
        c.live.transport = self.bot
        c.engine.public = NS(choices=lambda text:[ITEM])
        c.engine.model.generate = lambda *args:dict(move='answer',text='看纸船',public_index=1)
        self.mode='history'
        c.add(1,'大肥鱼')
        c.run_all()
        self.assertEqual(c.db.execute("SELECT mid,body FROM lines WHERE side='self'").fetchall(),
                         [('88','看纸船 '+URL)])
        log = c.db.execute("SELECT summary FROM lookup_log WHERE mid='1'").fetchone()[0]
        self.assertEqual(json.loads(log)[0],'link_card: sent')
        self.assertNotIn(URL,log)

    def test_private_answer_and_grant(self):
        c=dm.TestInbox()
        self.addCleanup(c.doCleanups)
        c.setUp()
        self.bot.inbox=c.inbox
        c.studio.browse=NS(status=lambda:dict(items=[ITEM]))
        c.wire.send_private=self.bot.send_private
        c.wire._admin_call=self.bot._admin_call
        c.reply=dict(move='answer',text='看 '+URL,quote=True)
        c.feed()
        self.assertEqual(self.actions(),['send_private_msg','send_tuwen_ark'])
        self.assertEqual(self.frames[0][1]['message'][0],dict(type='reply',data=dict(id='1')))
        self.assertEqual(c.inbox.db.execute('SELECT answer,receipt FROM inbox').fetchone(),('看 '+URL,'88'))
        self.assertIn('link_card: sent',c.view()['items'][-1]['basis'])
        from luo.link_card import Card
        self.assertEqual(self.bot.send_private(dm.A,Card(URL,'标题','简介'),lambda:True),('failed',''))

    def test_mate_private_receipts_and_next_turn(self):
        import test_mate_private
        from luo import mate_private
        for self.mode in ('history','miss'):
            with self.subTest(mode=self.mode):
                self.frames.clear()
                c=test_mate_private.PrivateTurns()
                try:
                    c.setUp()
                    c.stub()
                    url='https://example.org/test'
                    c.studio.browse=NS(status=lambda:dict(items=[dict(ITEM,url=url)]))
                    self.bot.inbox=c.inbox
                    c.wire.send_private=self.bot.send_private
                    c.wire._admin_call=self.bot._admin_call
                    c.script=[dict(need='核实示例'),dict(say=['结果 '+url]),dict(say=[])]
                    c.feed(1)
                    answer='结果'+('\n' if self.mode=='history' else ' ')+url
                    self.assertEqual(c.rows(),[('1','sent',answer,'101')])
                    self.assertEqual(mate_private._receipts(c.inbox,dm.A,'1'),
                                     ['101','88'] if self.mode=='history' else ['101'])
                    c.feed(2,'刚才分享了什么')
                    self.assertIn(url,c.prompt())
                finally:
                    c.doCleanups()

    def test_disconnected_before_write_can_fall_back(self):
        self.socket.closed=True
        sent=[]
        def send(message, first):
            if isinstance(message,list):
                sent.append(message)
                return 'sent','49'
            return self.bot.send(group.ROOM,message,lambda:True)
        original=[dict(type='text',data=dict(text=URL))]
        result=bili_card.deliver(NS(),self.bot,original,lambda:True,send,room=group.ROOM,items=[ITEM])
        self.assertEqual(result,('sent','49','49','link_card: fallback:send_failed'))
        self.assertEqual(sent,[original])
        self.assertEqual(self.frames,[])

    def test_mate_group_trace_keeps_link_receipt(self):
        import test_mate_live
        c=test_mate_live.Worker()
        self.addCleanup(c.doCleanups)
        c.setUp()
        self.bot.rooms={'10'}
        c.wire.send=self.bot.send
        c.wire._admin_call=self.bot._admin_call
        c.app.browse=NS(status=lambda:dict(items=[ITEM]))
        c.tools(lambda *a,**kw:c.found(text='查到了',urls=(URL,),session=NS(allowed=lambda:True)))
        c.add()
        c.script.extend([dict(need='合成检索'),dict(say=['结果 '+URL])])
        c.drain()
        log=c.db.execute("SELECT summary FROM lookup_log WHERE mid='1'").fetchone()[0]
        self.assertIn('link_card: sent',json.loads(log))
        self.assertEqual(c.db.execute("SELECT body FROM lines WHERE side='self'").fetchall(),[('结果 '+URL,)])

    def test_daily_item_without_feed(self):
        from luo import live
        c=group.Offline()
        self.addCleanup(c.doCleanups)
        c.setUp()
        c.live.transport=self.bot
        c.live.app.share_allowed=lambda room:True
        c.live.app.settings=dict(share=True,schedule=[['00:00','chat']])
        job=live._Turn(dict(group_id=group.ROOM,message_id='share:demo'),False,group.NOW,
                       time.monotonic(),0,self.bot,1,share=ITEM)
        packet,error=live.turns.validate(dict(move='share',text='一起看 '+URL),
                                        dict(own_recent=[],used_points=[]),share=True)
        self.assertFalse(error)
        packet.update(key='demo',revision_id=1)
        def propose(*args):
            return c.engine._stage(group.ROOM,'',group.NOW,'demo',job.key[1],'share',packet)
        with patch.object(c.live,'_propose',side_effect=propose):
            c.live._run(c.db,job)
        self.assertEqual(self.actions(),['send_group_msg','send_tuwen_ark'])
        self.assertEqual(self.card['title'],ITEM['title'])


class ToolMetadata(unittest.TestCase):
    def test_read_page_kept_on_this_session(self):
        import test_mate_tools as tools
        c=tools.ToolTurn()
        self.addCleanup(c.doCleanups)
        c.setUp()
        c.page.return_value=dict(available=True,title='纸船',description='折法',links=[])
        found=c.collect(tools.lookup(dict(op='web_search',q='纸船')),
                        tools.lookup(dict(op='read_page',ref=1)),tools.ANSWER)
        self.assertEqual(found.session.read_pages,{tools.SOURCE:dict(title='纸船',description='折法')})
        self.assertNotIn('send_tuwen_ark',found.session.tools)
