"""Synthetic local events, receipts and masked frames. No model, QQ or network."""
import unittest
from unittest.mock import patch
import test_dm_live as live
from luo.quote import refuses_quote, request_quote

ASK='你能回复我这一个消息吗？用QQ的那个回复引用功能。'
A,B=live.A,live.B

class QuotePolicy(unittest.TestCase):
    def test_a_short_name_stops_her_too(self):
        from luo import character, mate_live, private_inbox, turns
        self.addCleanup(character.configure)
        character.configure(character.shipped('dragon'))
        for text in ('囤囤龙，别回了','囤囤，别回了','别回了'):
            self.assertEqual(private_inbox._boundary(text),'quiet',text)
        self.assertTrue(mate_live._stop('囤囤，别回了',character.name,'1',[],'',False,(),False))
        self.assertFalse(mate_live._stop('别回了',character.name,'1',[],'',False,(),False))
        self.assertFalse(turns.stop_request('囤囤乐别回了',character.name))

    def test_intent(self):
        for text in (ASK,'请引用这条消息','引用回复一下我','用原生引用回复我','只要引用我现在发的这一条',
                     '你能不能用 QQ 的引用功能回我一下','引用本条','引用回复','把这句话引用一下','能引用我这条吗？'):
            self.assertIs(request_quote(text),True,text)
        for text in ('为什么不能引用回复？','怎么引用回复？','这是引用回复功能吗','QQ的引用功能怎么用',
                     '为什么呢？你自己把这个功能加上呗。','别引用我这条消息','不要用QQ的那个引用功能回复我',
                     '请引用上一条','引用刚才那句','引用他发的那条','引用历史记录','帮我引用消息 ID 12345',
                     '他刚才说“引用回复一下我”','你不是说可以引用吗','请别再引用','引用上面的消息',
                     '引用一下这本书','禁止引用回复','请解释引用功能','不要引用我之前的话'):
            self.assertIs(request_quote(text),False,text)
        for text in ('好吧','你在吗','正常的消息','你能回复我这一个消息吗？','看一下这条信息','',None):
            self.assertIsNone(request_quote(text),text)

    def test_only_a_plain_no_overrules_her(self):
        for text in ('别引用我这条消息','请别再引用','禁止引用回复','不要引用我之前的话','只发文字就行'):
            self.assertTrue(refuses_quote(text),text)
        for text in ('请引用上一条','引用他发的那条','请引用这条回复我，解释一下第二步','引用功能怎么用','别闹','',None):
            self.assertFalse(refuses_quote(text),text)

class Quotes(unittest.TestCase):
    setUp=live.DynamicInbox.setUp
    start=live.DynamicInbox.start
    end=live.DynamicInbox.end
    event=live.DynamicInbox.event
    read=live.DynamicInbox.read

    def generate(self,system,payload,images,now):
        self.system=system
        self.calls.append(payload)
        self.before()
        return self.answer

    def run_frames(self,*batch,answer=None):
        self.answer=answer or dict(move='answer',text='这样就好')
        sent=[];decode=live.frame
        def capture(raw):
            packet=decode(raw)
            if packet['action']=='send_private_msg':sent.append(packet['params'])
            return packet
        with patch.object(live,'frame',capture):
            self.read(*batch)
        return sent

    def test_current_only_text_same_envelope_dedupe(self):
        event=self.event(A,'-1245',ASK)
        sent=self.run_frames(event,event)
        self.assertEqual(sent,[dict(user_id=int(A),message=[
            dict(type='reply',data={'id':'-1245'}),dict(type='text',data={'text':'这样就好'})])])
        self.assertEqual(len(self.calls),1)
        self.assertIn('"quote"',self.system)
        self.assertNotIn('-1245',str(self.calls))
        self.assertEqual(self.calls[0]['quote_current'],True)
        self.assertIsNone(self.i._reply)
        self.assertEqual(self.t.send_private(A,'这样就好',lambda:True),('failed',''))

    def test_choice_and_negative_override(self):
        events=['接着说','为什么不能引用我这条','请别引用','引用前一条','用QQ的引用功能回复我']
        sent=self.run_frames(*(self.event(A,str(i+1),text) for i,text in enumerate(events)),
            answer=dict(move='answer',text='好呀',quote=True,reply_to='secret'))
        self.assertEqual([x['message'][0]['type'] for x in sent],['reply','text','text','text','reply'])
        self.assertEqual(sent[0]['message'][0]['data']['id'],'1')
        self.assertNotIn('secret',str(sent))
        for i,val in enumerate([1,'1','true',{'id':'7777'}]):
            s=self.run_frames(self.event(B,str(i+1)),answer=dict(move='answer',quote=val,text='你好'))
            self.assertEqual(s[0]['message'],[dict(type='text',data={'text':'你好'})])
        self.assertFalse(self.run_frames(self.event(A,'6',ASK),answer=dict(move='pass',quote=True,text='')))
        self.assertFalse(self.run_frames(self.event(A,'7',ASK),answer=dict(move='answer',text='[CQ:reply,id=333]')))
        self.assertFalse(self.run_frames(self.event(A,'8','别回了')))
        self.before=lambda:self.i.revoke(A)
        self.assertFalse(self.run_frames(self.event(A,'9',ASK)))

    def test_quoted_peer_or_self_resolves_only_same_contact(self):
        def quoted(mid,text='这句是什么意思'):
            return [dict(type='reply',data={'id':mid,'text':'不可信内容'}),dict(type='text',data={'text':text})]
        sent=self.run_frames(self.event(A,'123','合成的前文'),self.event(B,'9',quoted('123')),
            self.event(A,'124',quoted('123',ASK)),self.event(A,'125',quoted('8001')),
            self.event(A,'126',quoted('123','别回了')))
        self.assertEqual(len(sent),4)
        self.assertNotIn('合成的前文',str(self.calls[1]))
        self.assertNotIn('不可信内容',str(self.calls))
        self.assertEqual(self.calls[2]['quoted'],{'side':'human','text':'合成的前文'})
        self.assertEqual(self.calls[3]['quoted'],{'side':'self','text':'这样就好'})
        self.assertEqual(sent[2]['message'][0]['data']['id'],'124')
        self.assertNotIn('8001',str(self.calls))

    def test_ticket_cannot_substitute_or_reuse(self):
        original=self.t.send_private
        def check(uid,text,guard):
            for args in ((B,text,guard),(uid,text+'!',guard),(uid,text,lambda:True),(uid,[dict(type='reply',data={'id':'100'})],guard)):
                self.assertEqual(original(*args),('failed',''))
            receipt=original(uid,text,guard)
            self.assertEqual(original(uid,text,guard),('failed',''))
            return receipt
        self.t.send_private=check
        result=self.run_frames(self.event(A,'340',ASK))
        self.assertEqual(len(result),1)
        self.assertEqual(result[0]['message'][0]['data'],{'id':'340'})

    def test_recall_before_send_or_quote(self):
        removed=set()
        self.s.timeline=live.Obj(is_recalled=lambda uid,mid:(uid,mid) in removed,
            capture=lambda *args,**kw:None,quoted=lambda *args:None)
        self.before=lambda:removed.add((A,'1'))
        self.assertFalse(self.run_frames(self.event(A,'1',ASK)))
        self.before=lambda:None
        self.assertTrue(self.run_frames(self.event(A,'2','合成已撤回文字')))
        removed.add((A,'2'))
        body=[dict(type='reply',data=dict(id='2')),dict(type='text',data=dict(text='这是什么'))]
        self.run_frames(self.event(A,'3',body))
        self.assertTrue(self.calls[-1]['quoted']['unavailable'])
        self.assertNotIn('合成已撤回文字',str(self.calls[-1]))

    def test_timeline_receipt_and_display_only(self):
        captured=[];quotes=[];rows=[]
        def private(uid,items):
            rows.extend((uid,item['_mid']) for item in items)
            items[0]['parts']=[{'kind':'video','label':'本地视频'}]
        self.s.timeline=live.Obj(
            capture=lambda packet,uid:captured.append((uid,packet['message_id'])),
            quoted=lambda *args:quotes.append(args),private=private)
        media=[self.event(A,str(i+1),[dict(type=kind,data={})]) for i,kind in enumerate(('video','file','record','audio'))]
        event=self.event(A,'9',ASK)
        self.assertEqual(self.run_frames(*media),[])
        self.assertFalse(self.calls)
        sent=self.run_frames(event,event,self.event(A,'10','[CQ:video,file=sample]'),
            answer=dict(move='answer',text='我只能发文字，无法引用'))
        self.assertEqual(len(sent),1)
        self.assertNotIn('只能发文字',str(sent))
        self.assertEqual(captured,[(A,str(i)) for i in (1,2,3,4,9,10)])
        self.assertEqual(quotes,[(None,A,'8001','9')])
        token=next(k for k,u in self.i.ids.items() if u==A)
        detail=self.i.detail(token)['items']
        self.assertEqual(rows,[(A,str(i)) for i in (1,2,3,4,9,8001,10)])
        self.assertEqual(detail[0]['parts'][0]['kind'],'video')
        self.assertFalse(any('_mid' in item for item in detail))

if __name__=='__main__':unittest.main()
