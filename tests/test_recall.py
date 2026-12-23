import unittest,threading,time
from unittest.mock import Mock
from luo import recall,onebot

class Recall(unittest.TestCase):
    def setUp(self):
        self.now=int(time.time())
        self.text='你就是个傻逼'
        self.packet=dict(moderation='recall',category='abuse',evidence='傻逼',_repeat=1)
        self.row=dict(group_id=10,user_id=22,time=self.now,message_type='group',message_id=55,message=self.text)
    def test_obvious_only(self):
        self.assertTrue(recall.eligible(self.text,self.packet))
        for s in ['有人说你就是个傻逼','我不是说你是傻逼','请撤回你就是个傻逼','你就是个傻逼吗？','我不同意你','“你就是个傻逼”','我自己是个傻逼','你说的不是傻逼']:
            self.assertFalse(recall.eligible(s,self.packet))
        self.assertFalse(recall.eligible(self.text,dict(self.packet,evidence='别人')))
        self.assertFalse(recall.eligible(self.text,dict(self.packet,category='spam')))
        self.assertFalse(recall.eligible('哈哈哈',dict(self.packet,category='spam',evidence='哈哈哈',_repeat=4)))
        ad='加我微信低价代刷返利领红包'
        self.assertTrue(recall.eligible(ad,dict(self.packet,category='spam',evidence='代刷返利',_repeat=3)))
        self.assertFalse(recall.eligible(ad,dict(self.packet,category='spam',evidence='代刷返利',_repeat=2)))
    def test_no_wrong_group_or_message(self):
        self.assertTrue(recall.verified(self.row,'99','10','22','55',self.now,self.text))
        for patch in [dict(time=self.now-3),dict(group_id=12),dict(user_id=33),dict(message_id=66),
                      dict(message_type='private'),dict(message='转述'),dict(self_id='2'),dict(sender=dict(user_id='88')),
                      dict(message=[dict(type='reply',data=dict(id=1)),dict(type='text',data=dict(text=self.text))])]:
            self.assertFalse(recall.verified(dict(self.row,**patch),'99','10','22','55',self.now,self.text))
    def test_a_review_is_background_work(self):
        import sqlite3
        from types import SimpleNamespace
        seen=[]
        meter=sqlite3.connect(':memory:',check_same_thread=False)
        self.addCleanup(meter.close)
        meter.execute('CREATE TABLE ops(ts,task)')
        app=SimpleNamespace(halt=threading.Event(),controls=dict(moderateRecall=True),meter=meter,
            live=SimpleNamespace(_pending={}),moderator=SimpleNamespace(status=lambda room:dict(available=True)))
        def generate(*args):
            seen.append(pool.background)
            app.halt.set()
            return {}
        pool=SimpleNamespace(client=SimpleNamespace(),generate=generate)
        review=recall.Review(app,lambda:pool)
        review.add(('10','22','55',int(time.time()),self.text,1),lambda:True)
        worker=threading.Thread(target=review.run,daemon=True)
        worker.start();worker.join(5)
        self.assertEqual(seen,[True])
    def test_no_rpc_escape(self):
        bot=object.__new__(onebot.OneBot)
        bot._current=object()
        bot.bot='99';bot.rooms={'10'}
        bot._admin_call=Mock()
        for action,params in [('delete_msg',{'message_id':22}),('set_group_kick',{'group_id':10}),('set_group_ban',dict(group_id=10,user_id=1,duration=-1)),('set_group_ban',dict(group_id=10,user_id=1,duration=601)),('set_group_ban',dict(group_id=11,user_id=1,duration=60)),('set_group_ban',dict(group_id=10,user_id=99,duration=60))]:
            with self.assertRaises(ValueError):bot.moderation(action,params,lambda:True)
        bot._admin_call.assert_not_called()
        bot.thumbnail_message=Mock(return_value=dict(self.row,group_id=11))
        with self.assertRaises(ValueError):bot.verify_recall('10','22','55',self.now,self.text,lambda:True)
        with self.assertRaises(ValueError):bot.recall('10','22','55',self.now,self.text,lambda:True)
        bot._admin_call.assert_not_called()
        bot.thumbnail_message=Mock(return_value=self.row)
        self.assertTrue(bot.verify_recall('10','22','55',self.now,self.text,lambda:True))
        self.assertTrue(bot.recall('10','22','55',self.now,self.text,lambda:True))
        self.assertEqual(bot._admin_call.call_args.args[:3],('delete_msg','10',{'message_id':55}))
        with self.assertRaises(ValueError):bot.recall('10','22','55',self.now,self.text,lambda:True)
        bot._admin_call.assert_called_once()
