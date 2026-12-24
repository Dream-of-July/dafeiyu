"""Fully local test doubles, including the socket, verifier and image response."""
import base64
import io
import json
import threading
import time
import unittest
from types import SimpleNamespace as Obj
from unittest.mock import patch

from luo import onebot,qq_media,bridge

BOT,UID,OTHER,ROOM,MID='12345','12346','12347','12348','317'
FILE='b'*32+'.jpg'
PNG='iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+aE6sAAAAASUVORK5CYII='
PIXELS=base64.b64decode(PNG)
CDN='https://c2cpicdw.qpic.cn/offpic_new/0/12345-abc/0?x=123'


def frame(data):
    n=2 if data[1]&127<126 else 4 if data[1]&127==126 else 10
    return json.loads(bytes(x^data[n+i%4] for i,x in enumerate(data[n+4:])))


class PrivateMedia(unittest.TestCase):
    def setUp(self):
        net=patch.object(qq_media.http.client,'HTTPSConnection',side_effect=AssertionError('no network'))
        self.net=net.start()
        self.addCleanup(net.stop)
        self.accept=True
        self.guard=True
        self.saved=[]
        self.data=dict(file=FILE)
        self.event=dict(self_id=BOT,message_type='private',post_type='message',user_id=UID,sub_type='friend',
                        message_id=MID,time=int(time.time()),message=[dict(type='image',data=self.data)])
        self.response={'base64':PNG}
        self.after=lambda:None
        self.transport=onebot.OneBot('ws://127.0.0.1:1234','local',BOT,[ROOM],lambda x:None,threading.Event(),lambda s:None)
        self.transport.inbox=Obj(contacts={UID:{},OTHER:{}},submit=lambda p,g:self.accept)
        self.transport.generation=1
        self.wire=onebot._Wire(Obj(sendall=self.send),self.transport.halt)
        self.wire.deadline=0
        self.wire.since=self.event['time']
        self.transport._current=self.wire

    def send(self,b):
        request=frame(b)
        self.saved.append(request)
        req=self.wire.friend_fetch
        self.after()
        req.result=dict(status='ok',retcode=0,data=self.response,echo=request['echo'])
        req.ready.set()

    def admit(self):
        return self.transport._incoming_friend(self.wire,self.event)

    def resolve(self,uid=UID,mid=MID,data=None,generation=1):
        return self.transport.resolve_friend_image(uid,mid,self.data if data is None else data,generation,lambda:self.guard)

    def test_private_cdn(self):
        self.assertEqual(qq_media.private_reference(dict(url=CDN)),('c2cpicdw.qpic.cn','/offpic_new/0/12345-abc/0?x=123'))
        self.assertIsNone(qq_media.reference(dict(url=CDN)))
        self.assertIsNotNone(qq_media.private_reference(dict(file=CDN.replace('offpic_new','offpic'))))
        for bad in ('http://c2cpicdw.qpic.cn/offpic_new/x','https://c2cpicdw.qpic.cn/other/0',
                    CDN.replace('qpic.cn','qpic.cn.attacker.test'),CDN.replace('qpic.cn','qpic.cn:443'),
                    CDN.replace('c2c','a@c2c'),CDN.replace('/0/','/../'),CDN.replace('/0/','/%2e%2e/'),
                    'https://multimedia.nt.qq.com.cn/download-not-allowed','https://127.0.0.1/offpic/0',
                    'file:///tmp/abc','https://example.test/x',CDN+'#fragment'):
            self.assertIsNone(qq_media.private_reference(dict(url=bad)))
        for ref in (None,(),('localhost','/download'),('c2cpicdw.qpic.cn','/offpic/../../local')):
            self.assertEqual(qq_media.load(ref),b'')
        self.net.assert_not_called()

    def test_network_limits_without_network(self):
        ref=qq_media.private_reference(dict(url=CDN))
        for code,n,expected in ((200,len(PIXELS),PIXELS),(302,5,b''),(200,33*1024*1024,b'')):
            reply=Obj(status=code,length=n,getheader=lambda *a:'identity',read1=io.BytesIO(PIXELS).read)
            self.net.side_effect=None
            self.net.return_value.getresponse.return_value=reply
            self.assertEqual(qq_media.load(ref),expected)
            self.net.assert_called_with('c2cpicdw.qpic.cn',timeout=qq_media.CONNECT_TIMEOUTS[0])
            self.net.return_value.sock.settimeout.assert_called_with(qq_media.ATTEMPT_TIMEOUT)

    def test_retry_transient_only(self):
        ref=qq_media.private_reference(dict(url=CDN))
        good=Obj(status=200,length=len(PIXELS),getheader=lambda *a:'identity',read1=io.BytesIO(PIXELS).read)
        self.net.side_effect=None
        self.net.return_value.getresponse.side_effect=[TimeoutError('slow'),good]
        with patch.object(qq_media.time,'sleep'):
            self.assertEqual(qq_media.load(ref),PIXELS)
        self.assertEqual(self.net.call_count,2)
        self.net.reset_mock()
        self.net.return_value.getresponse.side_effect=None
        self.net.return_value.getresponse.return_value=Obj(status=302,length=5,getheader=lambda *a:'identity',read1=io.BytesIO(b'').read)
        self.assertEqual(qq_media.load(ref),b'')
        self.assertEqual(self.net.call_count,1)
        self.net.reset_mock()
        self.net.return_value.getresponse.side_effect=OSError('down')
        with patch.object(qq_media.time,'sleep'):
            self.assertEqual(qq_media.load(ref),b'')
        self.assertEqual(self.net.call_count,1+qq_media.RETRIES)
        self.net.reset_mock()
        self.assertEqual(qq_media.load(ref,until=time.monotonic()+0.5),b'')
        self.net.assert_not_called()

    def test_bound_single_consumption(self):
        self.assertFalse(self.resolve())
        self.assertTrue(self.admit())
        self.assertFalse(self.resolve(OTHER))
        self.assertFalse(self.resolve(mid='318'))
        self.assertFalse(self.resolve(generation=2))
        self.assertFalse(self.resolve(data=dict(file=FILE,url=CDN)))
        self.assertFalse(self.resolve(data=dict(file='a'*32+'.jpg')))
        self.assertFalse(self.saved)
        self.assertEqual(self.resolve(),PIXELS)
        self.assertTrue(self.admit())
        self.assertFalse(self.resolve())
        self.assertEqual(len(self.saved),1)
        self.assertEqual(self.saved[0]['action'],'get_image')
        self.assertEqual(self.saved[0]['params'],{'file':FILE})
        self.assertFalse(self.wire.files)
        self.assertFalse(self.wire.references)

    def test_file_id_only(self):
        self.data.clear()
        self.data['file_id']='fid_'+('x'*150)
        self.admit()
        self.assertEqual(self.resolve(),PIXELS)

    def test_rejected_untrusted_input(self):
        self.accept=False
        self.assertFalse(self.admit())
        self.assertFalse(self.resolve())
        self.accept=True
        for field in ('file','file_id'):
            for bad in ('file:///private/a','../folder','secret.json','/x','data:','http://localhost',
                        'a\\b.png','a'*32+'.txt'):
                self.data.clear()
                self.data[field]=bad
                self.admit()
                self.assertFalse(self.resolve())
        self.event['message']='[CQ:image,file='+FILE+']'
        self.admit()
        self.assertFalse(self.resolve(data={'file':FILE}))
        self.assertFalse(self.saved)

    def test_wrong_envelope_never_grants(self):
        for changes in (dict(user_id='99999'),dict(self_id=OTHER),dict(group_id=ROOM),dict(group={}),
                        dict(history=True),dict(anonymous={}),dict(sender={'user_id':OTHER}),
                        dict(temp_source=0),dict(peer_id=OTHER),dict(target_id=OTHER),
                        dict(time=self.wire.since-1),dict(post_type='message_sent')):
            with patch.dict(self.event,changes):
                self.assertFalse(self.admit())
        self.assertFalse(self.wire.friend_files)
        self.assertFalse(self.saved)

    def test_disconnect_during_fetch(self):
        self.admit()
        self.after=lambda:setattr(self.wire,'closed',True)
        self.assertFalse(self.resolve())
        self.assertIsNone(self.wire.friend_fetch)

    def test_no_group_mapping(self):
        self.wire.files[ROOM,FILE]=time.monotonic()+60
        self.wire.references[ROOM,FILE]=(None,FILE)
        self.assertFalse(self.resolve())
        self.assertFalse(self.saved)

    def test_receipt_scope(self):
        for k,v in (('group_id',ROOM),('message_type','group'),('user_id',OTHER),('self_id',OTHER),
                    ('file_id','other'),('message_id','318'),('peer_id',OTHER)):
            self.response={'base64':PNG,k:v}
            self.wire.friend_files.clear()
            self.admit()
            self.assertFalse(self.resolve())
        self.net.assert_not_called()

    def test_reply_location(self):
        self.response=dict(url='https://127.0.0.1/anything')
        self.admit()
        self.assertFalse(self.resolve())
        self.net.assert_not_called()
        self.response=dict(file=CDN)
        self.wire.friend_files.clear()
        self.admit()
        with patch.object(qq_media,'load',return_value=PIXELS) as load:
            self.assertEqual(self.resolve(),PIXELS)
            load.assert_called_once()
            self.assertEqual(load.call_args.args[0],qq_media.private_reference(self.response))

    def test_revoke_and_reconnect(self):
        self.admit()
        self.guard=False
        self.assertFalse(self.resolve())
        self.assertFalse(self.saved)
        self.guard=True
        self.after=lambda:setattr(self.transport,'generation',2)
        self.assertFalse(self.resolve())
        self.assertFalse(self.resolve(generation=2))

    def test_expired(self):
        self.admit()
        with patch.object(onebot.time,'monotonic',return_value=time.monotonic()+905):
            self.assertFalse(self.resolve())
        self.assertFalse(self.saved)

    def test_every_picture_can_be_fetched_as_long_as_the_message_may_wait(self):
        pictures = [dict(file=c*32+'.jpg') for c in 'abc']
        self.event['message'] = [dict(type='image',data=data) for data in pictures]
        self.admit()
        with patch.object(onebot.time,'monotonic',return_value=time.monotonic()+895):
            self.assertEqual([self.resolve(data=data) for data in pictures],[PIXELS]*3)
        self.assertEqual([request['params'] for request in self.saved],pictures)

    def test_real_dispatch_mocked_reader(self):
        ready=threading.Event()
        result=[]
        sent=[]
        self.wire.sock.sendall=lambda b:(sent.append(frame(b)),ready.set())
        self.transport._current=None
        self.transport.generation=0
        def packets(*args,**kwargs):
            self.assertEqual(sent[0]['action'],'get_login_info')
            ready.clear()
            yield dict(status='ok',retcode=0,data=dict(user_id=BOT),echo=sent[0]['echo'])
            yield self.event
            worker=threading.Thread(target=lambda:result.append(self.resolve()),daemon=True)
            worker.start()
            self.assertTrue(ready.wait(1))
            yield dict(status='ok',retcode=0,echo='wrong',data=dict(base64='broken'))
            yield dict(status='ok',retcode=0,echo=sent[-1]['echo'],data=dict(base64=PNG))
            worker.join(1)
            self.assertFalse(worker.is_alive())
        # A refresh of the face list after login would pass for the request this test waits for.
        with patch.object(bridge,'_handshake',return_value=None),patch.object(bridge,'_events',side_effect=packets), \
                patch.object(onebot.qq_faces,'stale',return_value=False):
            self.transport._read(self.wire)
        self.assertEqual(result,[PIXELS])


if __name__=='__main__':
    unittest.main()
