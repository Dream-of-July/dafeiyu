"""Local frame-level exercises. Every socket is an in-memory synthetic receiver."""
import json
import threading
import time
import unittest
from types import SimpleNamespace as NS
from unittest.mock import patch

from test_owner_name import use_legacy_owner as setUpModule
from catalog_mode import EXTENDED, requires_sdk
from luo import agent_loop,onebot,qq_broker as broker,qq_policy as policy,timeline


class Checks(unittest.TestCase):
    def setUp(self):
        self.calls=[]
        self.reply={}
        self.s=agent_loop.Session(lambda:True)
        s=self.s
        self.w=object.__new__(onebot.OneBot)
        w=self.w
        w.halt=threading.Event()
        w.generation=3
        w.bot='100000'
        w.rooms=['110001','110002']
        w._current=NS(closed=False,lock=threading.RLock(),extension_pending=None,sendall=self.send,
                      drop=lambda:setattr(w._current,'closed',True))
        s.room='110001'
        s.uid='220001'
        s.mid='330001'
        s.question='请帮忙设置群名片'
        s.merged=s.external_read=s.observing=False
        s.generation=3
        s.wire=w
        s.mode='adaptive'
        s.now=int(time.time())
        w.inbox=NS(_accepting=True,contacts={s.uid:dict(name='guest')})
        self.app=s.app=NS(bot=w.bot,rooms=w.rooms,transport=w,halt=w.halt,stop=threading.Event(),paused=False,
             timeline=NS(lock=threading.RLock(),rows={}),inbox=w.inbox,july='110000',controls={'lookup':'adaptive'},
             private_allowed=lambda u:u in w.inbox.contacts,live_allowed=lambda r:r in w.rooms)
        self.lab=NS(app=self.app,epoch=9)
        self.b=broker.Broker(self.lab)
        self.b.attach(s,s.room,9)

    def send(self,frame):
        i={126:4,127:10}.get(frame[1]&127,2)
        key=frame[i:i+4]
        req=self.w._current.extension_pending
        row=json.loads(bytes(b^key[j%4] for j,b in enumerate(frame[i+4:])))
        assert req.echo==row['echo']
        self.calls.append((row['action'],row['params']))
        if self.reply is ...:raise OSError('synthetic disconnect')
        req.result=(self.reply,)
        req.ready.set()

    def run_it(self,action,**params):
        out=self.s.run([dict(op='qq_action',action=action,params=params)])
        return out[0]['result'] if out else None

    def test_free_read_returns_real_data(self):
        self.reply=[dict(user_id=220001,nickname='阿青',card='青',token='never',role='member'),
                    dict(user_id=220002,nickname='小白',cookies={'skey':'never'},role='admin')]
        out=self.run_it('get_group_member_list')
        self.assertEqual(self.calls,[('get_group_member_list',{'group_id':110001})])
        self.assertEqual(out['status'],'ok')
        self.assertEqual([m['nickname'] for m in out['data']],['阿青','小白'])
        self.assertEqual(out['data'][1]['role'],'admin')
        self.assertNotIn('never',json.dumps(out,ensure_ascii=False))
        self.assertFalse(self.b.snapshot()['requests'])

    def test_free_write_in_current_room(self):
        out=self.run_it('group_poke',user_id=220002)
        self.assertEqual(out['status'],'ok')
        self.assertEqual(self.calls,[('group_poke',{'group_id':110001,'user_id':220002})])
        self.assertEqual(self.b.snapshot()['receipts'][0]['status'],'confirmed')
        # 同一个人 60 秒内只戳一次，换个人可以。
        action='send_poke' if EXTENDED else 'group_poke'
        if not EXTENDED:
            self.s.seen.clear()  # allow the same group_poke through to the host limiter
        self.assertEqual(self.run_it(action,user_id=220002)['status'],'rate_limited')
        self.assertEqual(self.run_it(action,user_id=220003)['status'],'ok')
        self.assertEqual(len(self.calls),2)

    def test_what_was_not_sent_is_not_counted(self):
        poke=lambda:self.b.execute('group_poke',dict(user_id=220002),self.ctx())['status']
        with patch.object(self.w,'_admin_call',side_effect=ValueError('busy')):
            self.assertEqual([poke(),poke()],['not_sent','not_sent'])
        self.assertEqual(poke(),'ok')
        self.assertEqual(poke(),'rate_limited')
        self.assertEqual(len(self.calls),1)

    def test_an_unknown_result_still_counts(self):
        poke=lambda:self.b.execute('group_poke',dict(user_id=220002),self.ctx())['status']
        with patch.object(self.w,'_admin_call',side_effect=TimeoutError('unconfirmed')):
            self.assertEqual([poke(),poke()],['unknown','rate_limited'])

    def test_repeating_one_message_does_not_use_up_the_others(self):
        say=lambda text:self.b.execute('send_group_msg',dict(message=text),self.ctx())['status']
        self.assertEqual([say('一样') for _ in range(13)],['ok']+['duplicate']*12)
        self.assertEqual(say('不一样'),'ok')

    def test_every_private_chat_has_its_own_allowance(self):
        rule=policy.DEFAULT_LIMITS['social']['per_room'][0]
        private=lambda uid,n:self.b.execute('send_like',dict(user_id=uid),
            dict(kind='private',room='',peer=str(uid),message=str(n),bot='100000'))['status']
        with patch.object(self.w,'_admin_call',return_value={}):
            self.assertEqual({private(220100+n,n) for n in range(rule+1)},{'ok'})

    def ctx(self):
        return dict(kind='group',room='110001',peer='220001',message='330001',bot='100000')

    def test_grant_revoked_while_waiting_for_wire(self):
        action, scope = 'set_group_name', '110002'
        params = dict(group_id=int(scope), group_name='测试')
        self.b.grants.grants[action,scope] = 1
        def release(delay):
            self.assertTrue(self.b.revoke(action,scope))
            self.w._current.extension_pending = None
            return True
        self.w._current.extension_pending = NS(ready=NS(wait=release))
        self.assertEqual(self.b.execute(action,params,self.ctx())['status'],'not_sent')
        self.assertFalse(self.calls)
        self.b.grants.grants[action,scope] = 1
        self.assertEqual(self.b.execute(action,params,self.ctx())['status'],'ok')
        self.assertEqual(self.calls,[(action,params)])

    def test_guard_rechecks_the_second_target_too(self):
        action = 'set_group_name'
        for scope in ('110002','110003'):
            self.b.grants.grants[action,scope] = 1
        def release(delay):
            self.assertTrue(self.b.revoke(action,'110003'))
            self.w._current.extension_pending = None
            return True
        self.w._current.extension_pending = NS(ready=NS(wait=release))
        params = dict(group_id=110002, group_ids=[110003], group_name='测试')
        self.assertEqual(self.b.execute(action,params,self.ctx())['status'],'not_sent')
        self.assertFalse(self.calls)

    def test_rich_message_to_current_room(self):
        self.reply=dict(message_id=777)
        message=[dict(type='music',data=dict(type='163',id='28949129')),dict(type='dice',data={})]
        out=self.run_it('send_group_msg',message=message)
        self.assertEqual(out,dict(status='ok',data=dict(message_id=777)))
        self.assertEqual(self.calls,[('send_group_msg',{'group_id':110001,'message':message})])
        out=self.run_it('send_group_msg',group_id=110002,message='hi')
        self.assertEqual(out['status'],'needs_grant')
        self.assertEqual(self.b.snapshot()['requests'][0]['scope_id'],'110002')
        self.assertEqual(self.run_it('send_group_msg',message=[dict(type='file',data=dict(file='/etc/hosts'))])['status'],'refused')
        self.assertEqual(len(self.calls),1)

    def test_grant_once_then_standing(self):
        started=time.monotonic()
        out=self.run_it('set_group_name',group_id=110002,group_name='新群名')
        self.assertLess(time.monotonic()-started,1)
        self.assertEqual(out['status'],'needs_grant')
        self.assertIn('小满点一次后长期可用',out['message'])
        self.assertFalse(self.calls)
        entry=self.b.snapshot()['requests'][0]
        self.assertEqual((entry['id'],entry['action'],entry['scope_id']),(out['request_id'],'set_group_name','110002'))
        self.assertGreater(entry['until'],time.time()+10*365*86400)
        self.assertTrue(all(type(entry[k]) is str and entry[k] for k in ('title','scope','notice')))
        self.assertEqual(self.run_it('set_group_name',group_id=110002,group_name='另一个名字')['request_id'],out['request_id'])
        self.assertEqual(len(self.b.snapshot()['requests']),1)
        self.assertFalse(self.b.confirm(entry['id'],1))
        self.assertTrue(self.b.confirm(entry['id'],True))
        self.assertFalse(self.b.confirm(entry['id'],True))
        for name in ('第一次','第二次'):
            self.assertEqual(self.run_it('set_group_name',group_id=110002,group_name=name)['status'],'ok')
        self.assertEqual([c[1]['group_name'] for c in self.calls],['第一次','第二次'])
        self.assertEqual(self.b.snapshot()['grants'][0]['action'],'set_group_name')
        self.assertFalse(self.b.snapshot()['requests'])
        self.assertTrue(self.b.revoke('set_group_name','110002'))
        self.assertEqual(self.run_it('set_group_name',group_id=110002,group_name='第三次')['status'],'needs_grant')
        self.assertEqual(len(self.calls),2)

    def test_a_full_disk_is_told_and_nothing_runs(self):
        with patch.object(self.b.grants,'_save',side_effect=OSError(28,'full')):
            out=self.run_it('set_group_name',group_id=110002,group_name='新群名')
        self.assertEqual(out['status'],'unavailable')
        self.assertIn('存不下来',out['message'])
        self.assertFalse(self.calls)
        self.assertFalse(self.b.snapshot()['requests'])
        self.assertEqual(self.run_it('set_group_name',group_id=110002,group_name='再试一次')['status'],'needs_grant')

    def test_grant_approved_between_decision_and_request(self):
        rid = self.b.grants.request('set_group_kick', '110001')
        request = self.b.grants.request
        def approve(*args):
            self.b.confirm(rid, True)
            return request(*args)
        with patch.object(self.b.grants, 'request', side_effect=approve):
            out = self.run_it('set_group_kick', user_id=220002)
        self.assertEqual(out['status'], 'ok')
        self.assertEqual(len(self.calls), 1)

    def test_deny_cooldown_is_distinct_from_full_queue(self):
        rid = self.b.grants.request('set_group_kick', '110001')
        self.b.confirm(rid, False)
        with patch.object(policy, 'PENDING_CAP', 1):
            self.b.grants.request('set_group_admin', '110001')
            denied = self.b.execute('set_group_kick', dict(user_id=220002), self.ctx())
            full = self.b.execute('set_group_kick', dict(group_id=110002, user_id=220002), self.ctx())
        self.assertIn('没有同意', denied['message'])
        self.assertIn('待办已满', full['message'])
        self.assertFalse(self.calls)

    def test_unbound_media_result_needs_message_source(self):
        with patch.object(self.w, '_admin_call', return_value=dict(file='sample')):
            result = self.run_it('get_image', file='unknown.image')
        self.assertEqual(result['status'], 'refused')
        self.assertIn('先读', result['message'])

    def test_refused_grant(self):
        out=self.run_it('set_group_kick',user_id=220002)
        self.assertTrue(self.b.confirm(out['request_id'],False))
        self.assertEqual(self.b.snapshot()['receipts'][0]['status'],'denied')
        self.assertEqual(self.run_it('set_group_kick',user_id=220003)['status'],'denied')
        self.assertFalse(self.b.snapshot()['requests'])
        self.assertFalse(self.calls)

    def test_sealed_never_runs(self):
        self.b.grants.grants[('get_cookies','all')]=1
        for a in ('get_cookies','get_credentials','send_packet','.send_packet','get_csrf_token','set_restart','clean_cache','get_login_info'):
            self.assertEqual(self.run_it(a)['status'],'unavailable' if not EXTENDED and 'packet' in a else 'sealed',a)
        self.assertFalse(self.calls)
        self.assertFalse(self.b.snapshot()['requests'])

    @requires_sdk
    def test_unknown_receipt_is_not_retried(self):
        self.reply=...
        out=self.run_it('set_essence_msg')
        self.assertEqual(out['status'],'unknown')
        self.assertNotIn('synthetic',str(out))
        self.assertEqual(self.calls,[('set_essence_msg',{'message_id':330001})])
        self.assertEqual(self.b.snapshot()['receipts'][0]['status'],'unknown')
        self.reply={}
        self.w._current.closed=False
        self.s.seen.clear()
        self.assertEqual(self.run_it('set_essence_msg')['status'],'duplicate')
        self.assertEqual(self.b.execute('set_essence_msg',{},dict(room='110001',peer='220001',message='330001'))['status'],'duplicate')
        self.assertEqual(len(self.calls),1)
        self.reply=...
        self.assertEqual(self.run_it('get_group_info')['status'],'failed')

    def test_external_read_blocks_grant_tier_only(self):
        self.b.grants.grants[('set_group_kick','110001')]=1
        tool=self.s.tools['qq_action'].execute
        self.s.external_read=True
        out,_=tool('set_group_kick',dict(user_id=220002))
        self.assertEqual(out,dict(status='refused',message='本轮读过外部网页，管理类动作留到下一轮'))
        self.assertEqual(tool('send_group_msg',dict(group_id=110002,message='x'))[0]['status'],'refused')
        self.assertFalse(self.calls)
        self.assertEqual(tool('get_group_info')[0]['status'],'ok')
        self.assertEqual(tool('group_poke')[0]['status'],'ok')
        self.assertEqual(tool('set_group_name',dict(group_name='x'))[0]['status'],'ok')
        self.s.external_read=False
        self.assertEqual(tool('set_group_kick',dict(user_id=220002))[0]['status'],'ok')

    def test_moderation_stays_on_existing_path(self):
        for action,params in (('set_group_ban',dict(user_id=220002,duration=60)),('delete_msg',{})):
            out=self.run_it(action,**params)
            self.assertEqual(out['status'],'unavailable')  # no Moderator attached
        self.b.grants.grants[('set_group_ban','all')]=1
        self.assertEqual(self.run_it('set_group_ban',group_id=110002,user_id=1,duration=60)['status'],'refused')
        self.assertFalse(self.calls)

    def test_abort(self):
        for target,attr,new in [(self.app,'paused',True),(self.s,'room','110002'),(self.s,'mid','330002'),
                                (self.s,'uid','200099'),(self.w,'generation',4),(self.s,'guard',lambda:False)]:
            old=getattr(target,attr)
            setattr(target,attr,new)
            self.s.seen.clear()
            self.assertIsNone(self.run_it('group_poke'))
            setattr(target,attr,old)
        self.app.timeline.rows[timeline.key(timeline.channel(self.s.room,self.s.uid),self.s.mid)]={'deleted':True}
        self.s.seen.clear()
        self.assertIsNone(self.run_it('group_poke'))
        self.assertFalse(self.calls)

    @requires_sdk
    def test_private_conversation(self):
        self.s.room=None
        self.s.tools.clear()
        self.b.attach(self.s,self.s.uid,9)
        self.reply=dict(messages=[dict(message_id=5,raw_message='你好')])
        out=self.run_it('get_friend_msg_history',count=5)
        self.assertEqual(out['data']['messages'][0]['raw_message'],'你好')
        self.assertEqual(self.calls[-1],('get_friend_msg_history',{'count':5,'user_id':220001}))
        self.assertEqual(self.run_it('get_friend_msg_history',user_id=220002)['status'],'needs_grant')
        self.reply={}
        self.assertEqual(self.run_it('send_private_msg',message='hi')['status'],'ok')
        self.assertEqual(self.calls[-1],('send_private_msg',{'message':'hi','user_id':220001}))
        self.assertEqual(self.run_it('set_essence_msg')['status'],'refused')
        self.assertEqual(self.run_it('send_group_msg',group_id=110001,message='hi')['status'],'needs_grant')
        self.assertEqual(len(self.calls),2)
        # 本轮读到的私聊消息可以接着回应。
        self.assertEqual(self.run_it('set_msg_emoji_like',message_id=5,emoji_id='76')['status'],'ok')

    @requires_sdk
    def test_message_scope_and_history(self):
        self.assertEqual(self.run_it('set_msg_emoji_like',message_id=999,emoji_id='76')['status'],'needs_grant')
        self.reply=dict(messages=[dict(message_id=999,raw_message='早')])
        self.run_it('get_group_msg_history')
        self.reply={}
        self.s.seen.clear()
        self.assertEqual(self.run_it('set_msg_emoji_like',message_id=999,emoji_id='76')['status'],'ok')
        self.assertEqual(self.calls[-1],('set_msg_emoji_like',{'message_id':999,'emoji_id':'76'}))

    def test_large_result_is_trimmed_with_note(self):
        self.reply=dict(messages=[dict(message_id=i,raw_message='字'*200) for i in range(400)])
        out=self.run_it('get_group_msg_history')
        self.assertEqual(out['status'],'ok')
        self.assertIn('截断',out['note'])
        self.assertLessEqual(len(json.dumps(out['data'],ensure_ascii=False).encode()),policy.SIZE_CAP)
        self.assertGreater(len(out['data']['messages']),10)

    def test_module_level_execute(self):
        ctx=dict(kind='group',room='110001',peer='220001',message='330001',bot='100000',owner='110000')
        self.reply=dict(group_id=110001,group_name='测试群',member_count=3)
        self.assertEqual(broker.execute('get_group_info',{},ctx),dict(status='ok',data=self.reply))
        self.assertEqual(broker.execute('get_cookies',{},ctx)['status'],'sealed')
        self.assertEqual(broker.execute('get_group_info',{},dict(ctx,room='999999'))['status'],'not_sent')
        self.assertEqual(len(self.calls),1)

if __name__=='__main__':unittest.main()
