"""Synthetic public metadata and in-memory QQ frames only."""
import json
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import patch

import test_conversation_flow as group
import test_private_inbox as dm
from test_private_media import frame
from luo import bili_card as card, controls, live, onebot, public_browse, public_reader, qq_policy

BV = 'BV1a12345678'
URL = 'https://www.bilibili.com/video/' + BV
SHORT = 'https://b23.tv/aBCde12'
PAGE = 'pages/video/video?avid=&bvid=' + BV + '&share_source=qq_ugc'
PIC = 'https://i0.hdslb.com/bfs/archive/example.jpg'
ITEM = dict(title='会飞的纸船', summary='纸船在云层中航行', cover=PIC, url=URL, source='B 站热门')


def response(appid=card.APPID, **changes):
    data = dict(appName='com.tencent.miniapp_01', appView='view_8', ver='1.0', prompt='纸船',
                config={}, metaData=dict(detail_1=dict(appid=appid, qqdocurl=URL)))
    data.update(changes)
    raw = card._int(2, 0) + card._bytes(4, card._str(2, json.dumps(data, ensure_ascii=False)))
    return dict(status='ok', retcode=0, data=dict(data=raw.hex()))


def fields(raw):
    return {key:value for key, _, value in card._fields(raw)}


class Codec(unittest.TestCase):
    def test_complete_packets_and_reply(self):
        params = card.card_params(URL, [ITEM])
        self.assertEqual(card.mini_page(URL), PAGE)
        for variant, scene, version in [('release', 1036, b''), ('napcat', 1, b'cfc5f7b05b44b5956502edaecf9d2240')]:
            packet = card.packet_params(params, variant, 1700000000123)
            self.assertEqual(packet['cmd'], 'LightAppSvc.mini_app_share.AdaptShareInfo')
            self.assertIs(packet['rsp'], True)
            outer = fields(bytes.fromhex(packet['data']))
            self.assertEqual(outer[2], card.SDK.encode())
            body = fields(outer[4])
            self.assertEqual(set(body), set(range(1, 21)))
            self.assertEqual([body[x] for x in (2, 3, 4, 5, 6, 9, 11, 13, 15, 17)],
                             [card.APPID.encode(), ITEM['title'].encode(), ITEM['summary'].encode(),
                              1700000000123, scene, PIC.encode(), PAGE.encode(), 3, version, URL.encode()])
        ark = card.packet_ark(response())
        self.assertEqual(ark['app'], 'com.tencent.miniapp_01')
        self.assertEqual(ark['meta']['detail_1']['appid'], card.APPID)
        self.assertEqual(ark['miniappShareOrigin'], 3)
        self.assertEqual(ark['miniappOpenRefer'], '10002')
        self.assertEqual(qq_policy.tier('send_packet'), 'sealed')
        with self.assertRaises(ValueError):
            onebot._segments([dict(type='json', data=dict(data=json.dumps(ark)))], group.ROOM)

    def test_bad_packets(self):
        for data in (None, '', 'xx', '80', '2205ff', '1001', '22031201ff', dict(retcode=1),
                     response('other'), response(appName='other'), response(appView=''), response(metaData={})):
            with self.assertRaises(ValueError):
                card.packet_ark(data)
        for bad in (URL + '?x=1', SHORT, 'https://example.org/video/' + BV):
            with self.assertRaises(ValueError):
                card.mini_page(bad)

    def test_host_metadata_and_short_link_stay_local(self):
        row = dict(bvid=BV, title=ITEM['title'], desc=ITEM['summary'], pic=PIC.replace('https:', '')+'?size=1')
        raw = json.dumps(dict(code=0, data=row)).encode()
        answers = [(302, URL, b''), (200, 'application/json', raw)]
        with patch.object(public_reader, '_request', side_effect=answers) as read:
            video = {}
            wire = public_reader.fetch(public_reader.links(SHORT)[0], lambda:True, video=video)
            self.assertEqual(read.call_count, 2)
            self.assertNotIn(PIC, wire)
            self.assertEqual(video, dict(url=URL, short_url=SHORT, title=ITEM['title'], summary=ITEM['summary'], cover=PIC))
        with patch.object(public_browse, '_request', side_effect=answers) as read:
            entry = public_browse.inspect_link(SHORT)
            self.assertEqual(read.call_count, 2)
            self.assertEqual(entry, dict(ITEM, short_url=SHORT))

    def test_flag_migration_and_save(self):
        with tempfile.TemporaryDirectory() as path:
            app = NS(home=Path(path), controls=dict(controls.DEFAULTS))
            old = dict(app.controls)
            old.pop('bili_card')
            self.assertTrue(controls.validate(old)['bili_card'])
            controls.save(app, dict(bili_card=False), controls.version(app.controls))
            self.assertFalse(controls.load(app.home)['bili_card'])
            controls.save(app, old, controls.version(app.controls))
            self.assertFalse(controls.load(app.home)['bili_card'])
            with self.assertRaises(ValueError):
                controls.validate(dict(old, bili_card=1))


class Delivery(unittest.TestCase):
    def setUp(self):
        self.requests, self.sent = [], []
        self.app = NS(controls={})
        self.answer = lambda:response()
        self.wire = NS(_admin_call=self.adapter)
        self.enterContext(patch.object(public_browse, 'inspect_link', side_effect=AssertionError('no lookups')))

    def adapter(self, action, room, params, guard, **kw):
        self.requests.append((action, room, params, kw))
        return self.answer()

    def send(self, body, first):
        self.sent.append(body)
        return 'sent', str(len(self.sent))

    def deliver(self, text='看这里 '+URL, items=(ITEM,), **kw):
        return card.deliver(self.app, self.wire, text, lambda:True, self.send, peer=dm.A, items=items, **kw)

    def test_first_variant_then_second(self):
        self.answer = lambda:response() if len(self.requests)==2 else 'ff'
        result = self.deliver()
        self.assertEqual(result, ('sent', '2', '1', 'bili_card: sent'))
        self.assertEqual(self.sent[0], '看这里')
        self.assertEqual(self.sent[1][0]['type'], 'json')
        self.assertEqual([fields(fields(bytes.fromhex(x[2]['data']))[4])[6] for x in self.requests], [1036, 1])
        for action, room, params, kw in self.requests:
            self.assertEqual((action, room, params['cmd'], kw), ('send_packet', None, card.CMD,
                                                               dict(extension=True, private_peer=dm.A)))

    def test_short_link_and_bare_id_need_no_network_resolution(self):
        for raw in (BV, SHORT, 'b23.tv/aBCde12', URL+'/?p=2', 'https://m.bilibili.com/video/'+BV):
            self.sent.clear()
            self.assertEqual(self.deliver(raw, items=(), session=NS(bili_video=dict(ITEM, short_url=SHORT)))[-1],
                             'bili_card: sent')
            self.assertEqual(len(self.sent), 1)
            self.assertEqual(self.sent[0][0]['type'], 'json')

    def test_missing_metadata_unknown_short_and_other_video(self):
        for item in [dict(ITEM, **{k:''}) for k in ('title', 'summary', 'cover')] + [
                dict(ITEM, cover='https://example.invalid/test'), dict(ITEM, url=URL[:-1]+'1')]:
            self.sent.clear()
            self.assertEqual(self.deliver(items=[item])[-1], 'bili_card: fallback:missing_metadata')
            self.assertEqual(self.sent, ['看这里 '+URL])
        self.assertEqual(self.deliver(SHORT)[-1], 'bili_card: fallback:missing_metadata')
        self.assertFalse(self.requests)

    def test_adapter_failure_timeout_invalid_and_late_reply(self):
        for error, reason in [(OSError(), 'adapter_error'), (TimeoutError(), 'timeout'), ('bad', 'invalid_ark'),
                              (dict(success=False), 'ark_action_failed')]:
            def answer():
                if isinstance(error, Exception):
                    raise error
                return error
            self.answer = answer
            self.sent.clear()
            self.assertEqual(self.deliver()[-1], 'bili_card: fallback:' + reason)
            self.assertEqual(self.sent, ['看这里 '+URL])
        self.assertEqual(card._TIMEOUT, 5)
        release = threading.Event()
        self.answer = lambda:release.wait(1) and response()
        self.sent.clear()
        with patch.object(card, '_TIMEOUT', .03):
            try:
                self.assertEqual(self.deliver()[-1], 'bili_card: fallback:timeout')
            finally:
                release.set()
        self.assertEqual(self.sent, ['看这里 '+URL])

    def test_disabled_multiple_and_unrelated_unchanged(self):
        for raw in ('普通内容', URL+' '+BV, URL+' '+URL, URL+'?x=1,'+URL, 'https://other.example/video/'+BV):
            self.assertEqual(self.deliver(raw)[-1], '')
            self.assertEqual(self.sent[-1], raw)
        self.app.controls['bili_card'] = False
        self.assertEqual(self.deliver(URL)[-1], '')
        self.assertEqual(self.sent[-1], URL)
        self.assertFalse(self.requests)

    def test_adjacent_words_survive_and_revocation_stops_second_write(self):
        self.assertEqual(self.deliver('看b23.tv/aBCde12?x=1这个', items=[dict(ITEM, short_url=SHORT)])[-1],
                         'bili_card: sent')
        self.assertEqual(self.sent[0], '看这个')
        self.sent.clear()
        result = card.deliver(self.app, self.wire, '看 '+BV, lambda:not self.sent, self.send,
                              peer=dm.A, items=[ITEM])
        self.assertEqual(result, ('unknown', '', '1', 'bili_card: fallback:revoked'))
        self.assertEqual(self.sent, ['看'])

    def test_definite_card_rejection_only_sends_missing_text(self):
        for prefix in ('', '看看 '):
            self.sent.clear()
            def send(body, first):
                if isinstance(body, list):
                    return 'failed', ''
                return self.send(body, first)
            result = card.deliver(self.app, self.wire, prefix+URL, lambda:True, send, peer=dm.A, items=[ITEM])
            self.assertEqual(self.sent, ['看看', URL] if prefix else [URL])
            self.assertEqual((result[0], result[-1]), ('sent', 'bili_card: fallback:send_failed'))

    def test_group_prefix_is_plain_text_and_keeps_quote_once(self):
        quote = dict(type='reply', data=dict(id='9'))
        original = [quote, dict(type='text', data=dict(text='看 '+BV)), dict(type='image', data={})]
        card.deliver(self.app, self.wire, original, lambda:True, self.send, room=group.ROOM, items=[ITEM])
        self.assertEqual(self.sent[0], [quote, dict(type='text', data=dict(text='看'))])
        self.assertEqual([s['type'] for s in self.sent[1]], ['json'])
        self.sent.clear()
        card.deliver(self.app, self.wire, original, lambda:True, self.send, room=group.ROOM)
        self.assertEqual(self.sent, [original])

    def test_lost_receipt_never_retries(self):
        for lost in (1, 2):
            self.sent.clear()
            def send(body, first):
                self.sent.append(body)
                return ('unknown', '') if len(self.sent)==lost else ('sent', '1')
            result = card.deliver(self.app, self.wire, '看 '+BV, lambda:True, send, peer=dm.A, items=[ITEM])
            self.assertEqual(result[0], 'unknown')
            self.assertEqual(len(self.sent), lost)
            self.assertNotEqual(result[-1], 'bili_card: sent')


class Chat(unittest.TestCase):
    def wire(self, bot, rooms):
        self.frames = []
        transport = object.__new__(onebot.OneBot)
        transport.halt, transport.generation = threading.Event(), 1
        transport.bot, transport.rooms = bot, rooms
        def emit(raw):
            request = frame(raw)
            self.frames.append((request['action'], request['params']))
            if request['action']=='send_packet':
                pending = socket.extension_pending
                pending.result = (response(),)
            else:
                pending = socket.private_pending or socket.pending
                pending.result = ('sent', str(8000+len(self.frames)))
            pending.ready.set()
        socket = transport._current = onebot._Wire(NS(sendall=emit), transport.halt)
        return transport

    def test_group_reply_uses_real_claim_and_onebot(self):
        c = group.Offline()
        c.setUp()
        self.addCleanup(c.doCleanups)
        c.live.transport = self.wire(group.BOT, [group.ROOM])
        c.engine.public = NS(choices=lambda text:[ITEM])
        c.engine.model.generate = lambda *args:dict(move='answer', text='看纸船', public_index=1)
        c.add(1, '大肥鱼')
        c.run_all()
        self.assertEqual([a for a, _ in self.frames], ['send_packet', 'send_group_msg', 'send_group_msg'])
        self.assertEqual(self.frames[1][1]['message'], [dict(type='text', data=dict(text='看纸船'))])
        self.assertEqual(self.frames[2][1]['message'][0]['type'], 'json')
        self.assertEqual(c.db.execute('SELECT status,out_id FROM live_turns').fetchone(), ('sent', '8003'))
        self.assertIn('bili_card: sent', c.db.execute("SELECT summary FROM lookup_log WHERE mid='1'").fetchone()[0])

    def test_group_link_from_known_feed_only_and_fallback_log(self):
        c = group.Offline()
        c.setUp()
        self.addCleanup(c.doCleanups)
        c.live.app.browse = c.engine.public = NS(choices=lambda text:[ITEM], status=lambda:dict(items=[ITEM]))
        c.engine.model.generate = lambda *args:dict(move='answer', text='看 '+URL)
        c.live.transport._admin_call = lambda *a, **kw:'bad'
        c.add(1, '大肥鱼')
        c.run_all()
        self.assertEqual(c.out, [(group.ROOM, [dict(type='text', data=dict(text='看 '+URL))])])
        self.assertIn('bili_card: fallback:invalid_ark',
                      c.db.execute("SELECT summary FROM lookup_log WHERE mid='1'").fetchone()[0])
        for bad in (URL[:-1]+'0', URL+' https://example.org', 'https://other.example/video/'+BV):
            with self.assertRaises(ValueError):
                group.engine.public_feed.attach(dict(text=bad), [], videos=[ITEM])

    def test_share_uses_current_feed_cover(self):
        c = group.Offline()
        c.setUp()
        self.addCleanup(c.doCleanups)
        c.live.transport = self.wire(group.BOT, [group.ROOM])
        c.live.app.browse = NS(status=lambda:dict(items=[ITEM]))
        c.live.app.share_allowed = lambda room:True
        c.live.app.settings = dict(share=True, schedule=[['00:00','chat']])
        job = live._Turn(dict(group_id=group.ROOM, message_id='share:demo'), False, group.NOW,
                         time.monotonic(), 0, c.live.transport, 1, share=dict(url=URL, title=ITEM['title']))
        packet, error = live.turns.validate(dict(move='share', text='一起看 '+URL),
                                            dict(own_recent=[], used_points=[]), share=True)
        self.assertFalse(error)
        packet.update(key='demo', revision_id=1)
        def propose(*args):
            return c.engine._stage(group.ROOM, '', group.NOW, 'demo', job.key[1], 'share', packet)
        with patch.object(c.live, '_propose', side_effect=propose):
            c.live._run(c.db, job)
        self.assertEqual([a for a, _ in self.frames], ['send_packet', 'send_group_msg', 'send_group_msg'])
        self.assertEqual(self.frames[-1][1]['message'][0]['type'], 'json')

    def test_private_reply_single_use_and_trace(self):
        c = dm.TestInbox()
        c.setUp()
        self.addCleanup(c.doCleanups)
        c.studio.browse = NS(status=lambda:dict(items=[ITEM]))
        c.reply = dict(move='answer', text='这个 '+BV)
        wire = self.wire(dm.BOT, [])
        wire.inbox = c.inbox
        c.wire.send_private = wire.send_private
        c.wire._admin_call = wire._admin_call
        c.feed()
        self.assertEqual([a for a, _ in self.frames], ['send_packet', 'send_private_msg', 'send_private_msg'])
        self.assertEqual(self.frames[1][1]['message'][0]['data']['text'], '这个')
        self.assertEqual(self.frames[-1][1]['message'][0]['type'], 'json')
        self.assertIn('bili_card: sent', c.view()['items'][-1]['basis'])
        self.assertEqual(wire.send_private(dm.A, '重发', lambda:True), ('failed', ''))
        self.assertEqual(len(self.frames), 3)
