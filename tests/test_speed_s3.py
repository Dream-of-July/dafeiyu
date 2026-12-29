"""Offline speed-32-S3 wire compatibility, invalidation and scoped decoding."""
import gzip
import hashlib
import io
import json
import re
import sqlite3
import tempfile
import threading
import uuid
import unittest
from contextlib import closing, nullcontext
from email.message import Message
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import Mock, patch

from luo import (studio, live, timeline, directory, preview_image, phones, person)
from luo.studio import (Pool, memory, evolution, room_context, card_page, rhythm, mate_live,
                        api_profiles, controls, owner_info, billing, hearing, DEFAULTS,
                        ZONES, SCHEDULE, self_voice, voice, capabilities, __version__, time)
from luo.timeline import key, LABEL, said
from luo import cards, biography, model
from test_moving_pictures import gif, uri, RED, BLUE
import test_studio_workshop

NOW = 1780290000
ROOMS = ['10', '20']
BOT, UID = '999', '101'

# Frozen pre-change algorithms. Keep the old state projection and timeline
# selection together so changes in either would fail the byte comparison.
def old_state(self,room):
    now=int(time.time())
    rooms=[]
    current=None
    recent=[]
    feeling=dict(kind='',mood='')
    if self.live:
        db=self.live.reader
        for r in self.rooms:
            info=self.live.summary(r)
            last=memory.first(db,'SELECT substr(body,1,88) AS body,side,ts,mid FROM lines WHERE room=? ORDER BY ts DESC,seq DESC LIMIT 1',r)
            if last and getattr(self,'timeline',None) and self.timeline.withdrawn(r,None,last['mid']):
                last['body']='消息已撤回'
            rooms.append(dict(info,**self.directory.group(r,self.aliases.get(r,'')),
                              mode=self.modes.get(r,'auto'),preview=last.get('body',''),
                              latest=last.get('ts',0),side=last.get('side','')))
        rooms.sort(key=lambda x:x['last'] or x['latest'],reverse=True)
        selected=room if room in self.rooms else rooms[0]['room']
        current=self._current(selected)
        if getattr(self,'timeline',None):
            for item in rooms:
                if item['room']==selected and current['lines']:
                    last=current['lines'][-1]
                    if last.get('recalled') or last.get('parts') and not last.get('body'):
                        item['preview']=last['parts'][0]['label']
                        item['latest']=last['ts']
                        # The label names who it was. Her name belongs only before her own words.
                        item['side']='system' if last.get('recalled') else last['side']
        current['moderation']=self.moderator.status(selected)
        try:
            current['cooldowns']=[dict(kind=r['kind'],until=r['until_ts']) for r in memory.rows(db,
                "SELECT kind,until_ts FROM idle WHERE room=? AND until_ts>? ORDER BY kind",selected,now)]
        except sqlite3.Error:
            current['cooldowns']=[]
        current['evolution']=evolution.status(db,selected,now)
        bio=self.bio_state['state']
        stopping=self.manual['bioStopped']
        current['backgroundStats']=dict(self.bio_state,state='stopped' if stopping else bio,
            canRun=not self.halt.is_set() and self.controls['background'] and bio!='working',
            canStop=not self.halt.is_set() and not stopping and bio in ('idle','skipped','working'))
        current['backgroundStats'].update(dict(zip(('members','facts'),db.execute("""SELECT count(DISTINCT uid),count(*) FROM biography
             WHERE room=? AND hidden=0 AND summary<>'' AND ts<=? AND expires>?""",(selected,now,now)).fetchone())))
        current['digest']=room_context.digest(db,selected,now,self.settings['timezone'])
        current['notes']=card_page.overview(db,selected,now,self.controls['mate'])
        recent=self.live.recent(now)
        feeling=rhythm.feeling(db,self.rooms,now)
    model_link=self.links.status() if self.links else None
    usage=Pool(self).usage(now,model_link)
    usage.update(resets_at=(now//86400+1)*86400,quiet=mate_live.quiet(usage))
    ops=memory.rows(self.meter,billing.OPERATIONS)
    until=self.online_until if self.online_until>now else 0
    if getattr(self,'without_node',False):
        paid=api_profiles.paid_route(self.home,self.controls)
        if paid:
            model_link.update(available=True,selected='api',activeModel=paid[0]['model'])
    # The installer compares /health with the prefix of its releases, so only the page gets the public number.
    result = dict(self.health(),version=__version__,owner_name=owner_info.name,owner_pronoun=owner_info.pronoun,owner=self.chats.owner_summary(),
                forge=self.forge.snapshot(),modelLink=model_link,now=now,character=self.characters.worn(),settings=self.settings,relation=self.settings['relationship'],
                providers=controls.configured(self.home,self.controls),hearing=hearing.choices(self),apiProfiles=controls.public_profiles(self.home,self.controls),
                controls=controls.visible(self.controls),controlDefaults=controls.visible(controls.DEFAULTS),controlVersion=controls.version(self.controls),defaults=DEFAULTS,zones=ZONES,phases=SCHEDULE,rooms=rooms,current=current,
                session=dict(lane=self.session['lane'],model=self.session.get('model','')),
                fatigue=dict(on=True,value=0,resting=False,until=0),
                mediaPaused=self.manual['mediaPaused'],onlineOverride=dict(until=until),
                schedulePhase=rhythm.effective_phase(self.settings['schedule'],now,self.settings['timezone'],until),
                usage=usage,recent=recent,feeling=feeling,operations=ops,feed=self.feed_state,alarm=self.alarm,
                stickers=len(self.album._items) if self.album else 0,restart=self._restart_info(),
                selfVoice=self_voice.view(self,voice.visible_persona(self.settings['persona'])),
                phones=self.phones.summary() if getattr(self,'phones',None) else dict(on=False,state='off',count=0))

    setup = capabilities.for_app(self).setup
    return setup.public(self, result) if hasattr(setup, 'public') else result


def old_enrich(self,scope,lines,names,private):
    names[key(scope,self.app.bot)]='大肥鱼'
    text='text' if private else 'body'
    byref={key(scope,x.get('_mid' if private else 'mid','')):x for x in lines}
    with self.lock:
        meta={k:r for k,r in self.rows.items() if r['scope']==scope and self._fresh(r)}
        media=dict(self.media)
    removed={k for k,v in meta.items() if v.get('deleted')}
    for h,line in byref.items():
        if h in removed:
            line.update(recalled=True,images=[],parts=[dict(kind='recall',label='消息已撤回')],basis=[])
            line[text]=''
            for k in ('point','topic','stance','revision','pending','evidence','detail'):line.pop(k,None)
            continue
        parts=[]
        for i,s in enumerate(meta.get(h,{}).get('parts',[])):
            kind=s['kind'];part=dict(kind=kind,label=s.get('label',''))
            if kind=='at':part.update(label=names.get(s['who'],s['label']))
            elif kind=='reply':
                target=byref.get(s['ref'])
                if s['ref'] in removed:part.update(label='引用',detail='原消息已撤回')
                elif not target:part.update(label='引用',detail='原消息不在当前记录内')
                else:part.update(label='大肥鱼' if target['side']=='self' else target.get('name') or ('对方' if private else '群友'),
                     detail=target.get(text,'')[:150] or ('[图片]' if target.get('images') else '[非文字消息]'))
            elif kind in ('audio','video'):
                url=media.get((h,i),'')
                part.update(url=url if url and self.clips.present(url) else '',detail=s.get('detail',''))
            else:
                part.update(detail=s.get('detail',''))
                if s.get('link'):part['link']=s['link']
            parts.append(part)
        if not parts and ('[视频]' in line.get(text,'') or '[语音]' in line.get(text,'')):
            kind='video' if '[视频]' in line[text] else 'audio'
            parts.append(dict(kind=kind,label=LABEL[kind],url=''))
        if parts:
            line['parts']=parts
            line[text]=re.sub(r'\[(?:视频|语音|文件|引用消息，未展开|引用|分享|卡片|戳一戳|转发未展开|合并转发)(?:未解析| · [^\]]*)?\]','',line.get(text,'')).strip()
            line[text]=re.sub(r'\[语音，转成文字：([^\]]*)\]',r'转成文字：\1',line[text])
            line[text]=re.sub(r'\[转发的聊天记录：([^\]]*)\]',r'\1',line[text])
            for p in parts:
                if p.get('link'):line[text]=line[text].replace(p['link'],'').strip()
    for h,z in meta.items():
        if not z.get('notice'):continue
        p=z['parts'][0];a=names.get(p['actor'],'对方' if private else '群成员')
        if p['kind']=='recall' and p['ref'] in byref and p['ref'] in removed:
            byref[p['ref']]['parts'][0]['label']=a+' 撤回了一条消息'
            continue
        act,tail=p.get('words') or ('戳了戳','')
        label=(f"{a} {act} {names.get(p['target'],'对方' if private else '群成员')}{tail}" if p['kind']=='poke' else a+' 撤回了一条消息' if p['kind']=='recall' else a+said(p))
        lines.append(dict(side='system',kind='notice',status='notice',mid='notice'+h[:16],seq=h[:16],ts=z['ts'],body='',text='',images=[],basis=[],
                parts=[dict(kind=p['kind'],label=label)]))
    lines.sort(key=lambda x:x['ts'])
    del lines[:-180]



def request(app, route, payload, *, revision=None, manager=None, server=None, cookie=None,
            csrf=None, encoding=None):
    """The real dispatch/auth/serialization path, without binding a socket."""
    handler = phones.PhoneHandler if manager else studio.Handler
    req = handler.__new__(handler)
    req.path = '/api/' + route
    req.server = server or NS(studio=app, server_port=19001)
    req.connection = Mock()
    req.headers = Message()
    host = '127.0.0.1:19001'
    req.headers['Host'] = host
    req.headers['Origin'] = 'http://' + host
    req.headers['X-ALuo'] = app.csrf if csrf is None else csrf
    req.headers['Content-Type'] = 'application/json'
    if revision is not None:
        req.headers['X-ALuo-Revision'] = revision
    if encoding is not None:
        req.headers['Accept-Encoding'] = encoding
    if cookie is not None:
        req.headers['Cookie'] = cookie
    body = studio.raw(payload)
    req.headers['Content-Length'] = str(len(body))
    req.rfile, req.wfile = io.BytesIO(body), io.BytesIO()
    req.send_response, req.send_header, req.end_headers = Mock(), Mock(), Mock()
    req.do_POST()
    headers = dict(call.args for call in req.send_header.call_args_list)
    return req.send_response.call_args.args[0], headers, req.wfile.getvalue()


class State(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.clock = self.enterContext(patch.object(studio.time, 'time', return_value=NOW))
        self.enterContext(patch.object(studio.liveconfig, 'exists_unchanged', return_value=True))
        app = self.app = studio.Studio(self.home)
        self.addCleanup(app.shutdown)
        app.bot, app.rooms, app.july = BOT, ROOMS[:], UID
        app.path = self.home / f'chat-{BOT}.sqlite'
        app.plan = dict(bot=BOT, rooms=ROOMS, owner=UID)
        app.directory = directory.Directory(self.home, BOT, ROOMS, UID)
        app.directory.salt = bytes(range(32))
        app.moderator = NS(status=lambda _: {}, revoke=lambda: None)
        app.transport = NS(connected=True, generation=1)
        app.live = live.Live(app, BOT, ROOMS, app.path, app.transport)
        app.timeline = timeline.Timeline(app)
        self.addCleanup(app.timeline.clips.clear)
        self.snapshots = {}
        self.db = sqlite3.connect(app.path, isolation_level=None)
        self.addCleanup(self.db.close)
        directory.init(self.db)
        biography.init(self.db)
        evolution.init(self.db)

    def compare(self, room, rev='0'):
        before = studio.raw(list(self.db.iterdump()))
        with patch.object(timeline.Timeline, 'enrich', old_enrich):
            expected = studio.raw(old_state(self.app, room))
        status, _, legacy = request(self.app, 'state', {'room': room})
        self.assertEqual((status, legacy), (200, expected))
        status, headers, actual = request(self.app, 'state', {'room': room}, revision=rev)
        self.assertEqual(status, 200)
        if json.loads(actual).get('unchanged'):
            self.assertLessEqual(len(actual), 300)
            self.assertEqual(json.loads(actual)['now'], int(time.time()))
            restored = json.loads(self.snapshots[rev])
            restored['now'] = json.loads(actual)['now']
            self.assertEqual(studio.raw(restored), expected)
        else:
            self.assertEqual(actual, expected)
        self.assertEqual(studio.raw(list(self.db.iterdump())), before)
        self.snapshots[headers['X-ALuo-Revision']] = expected
        return headers['X-ALuo-Revision'], actual

    def speak(self, room, mid, text, uid=UID):
        handle = memory.handle(self.db, room, uid)
        self.db.execute("INSERT INTO lines(room,mid,speaker,body,ts,side,kind) VALUES(?,?,?,?,?,'human','live')",
                        (room, mid, handle, text, NOW))
        self.app.timeline.put(timeline.channel(room, None), mid, [dict(kind='text', label=text)], NOW)

    def test_empty_same_second_cross_group_recall_and_forget(self):
        rev, original = self.compare('10')
        _, same = self.compare('10', rev)
        self.assertTrue(json.loads(same)['unchanged'])
        _, same = self.compare('', rev)
        self.assertTrue(json.loads(same)['unchanged'])
        self.clock.return_value = NOW + 1
        _, same = self.compare('10', rev)
        self.assertEqual(json.loads(same), {'unchanged': True, 'now': NOW+1})
        self.clock.return_value = NOW
        self.speak('10', 'one', '虚构甲')
        self.speak('10', 'two', '虚构乙')
        self.speak('20', 'two', '虚构跨群')
        rev, changed = self.compare('10', rev)
        self.assertIn('虚构乙'.encode(), changed)
        other, changed = self.compare('20', rev)
        self.assertIn('虚构跨群'.encode(), changed)
        self.assertNotEqual(other, rev)
        self.app.live_allowed = lambda _: True
        self.app.timeline.notice(dict(post_type='notice', notice_type='group_recall', self_id=BOT,
                                      group_id='10', user_id=UID, message_id='two', time=NOW))
        rev, changed = self.compare('10', rev)
        self.assertNotIn('虚构乙'.encode(), changed)
        self.assertTrue(next(line for line in json.loads(changed)['current']['lines'] if line['mid']=='two')['recalled'])
        self.compare('20', other)
        self.app.directory.roster['10'] = dict(name='虚构新群名', members={})
        rev, changed = self.compare('10', rev)
        self.assertIn('虚构新群名'.encode(), changed)
        self.assertEqual(request(self.app, 'state', {'room': '99'}, revision=rev)[0], 409)
        cards.seed(self.db, '10', UID, dict(into=['Cloud'], note='虚构备注'))
        cards.seed(self.db, '20', UID, dict(into=['Cloud'], note='跨群备注'))
        for term in ('', 'cloud', 'CLOUD', '无法命中'):
            expected = studio.raw(person.listing(self.app.directory, None, self.app.live.reader, ROOMS, term, NOW))
            self.assertEqual(request(self.app, 'persons', {'q': term})[2], expected)
            status, headers, full = request(self.app, 'persons', {'q': term}, revision='0')
            self.assertEqual((status, full), (200, expected))
            rev = headers['X-ALuo-Revision']
            status, _, small = request(self.app, 'persons', {'q': term}, revision=rev)
            self.assertEqual((status, json.loads(small)), (200, {'unchanged': True}))
        _, headers, full = request(self.app, 'persons', {}, revision='0')
        pid = json.loads(full)[0]['id']
        status, _, _ = request(self.app, 'person-card', {'id': pid, 'op': 'forget'})
        self.assertEqual(status, 200)
        status, _, changed = request(self.app, 'persons', {}, revision=headers['X-ALuo-Revision'])
        self.assertEqual((status, json.loads(changed)), (200, []))
        expected = studio.raw(person.listing(self.app.directory, None, self.app.live.reader, ROOMS, '', NOW))
        self.assertEqual(changed, expected)

    def test_phone_login_csrf_and_gzip(self):
        app = self.app
        manager = phones.Phones(app.home, 19001, clock=lambda: NOW)
        server = NS(studio=app, server_port=19001, host='127.0.0.1:19001', phones=manager)
        token = 'a'*43
        device = dict(id='b'*32, name='iPhone', hash=hashlib.sha256(token.encode()).hexdigest(),
                      host=server.host, added=NOW, seen=NOW)
        manager.on, manager.listener = True, server
        manager.devices, manager.written = [device], {device['id']: NOW}
        opts = dict(manager=manager, server=server, cookie='aluo_phone='+token, csrf=manager.csrf(device))
        status, _, full = request(app, 'state', {}, **opts)
        self.assertEqual(status, 200)
        status, headers, data = request(app, 'state', {}, revision='0', encoding='br, gzip', **opts)
        self.assertEqual((status, headers['Content-Encoding'], gzip.decompress(data)), (200, 'gzip', full))
        self.assertEqual(int(headers['Content-Length']), len(data))
        rev = headers['X-ALuo-Revision']
        status, headers, data = request(app, 'state', {}, revision=rev, encoding='gzip', **opts)
        self.assertEqual((status, json.loads(data)), (200, {'unchanged': True, 'now': NOW}))
        self.assertNotIn('Content-Encoding', headers)
        status, headers, data = request(app, 'state', {}, encoding='gzip;q=0, *;q=1', **opts)
        self.assertEqual((status, data), (200, full))
        self.assertNotIn('Content-Encoding', headers)
        self.assertEqual(request(app, 'state', {}, revision=rev, **dict(opts, csrf='bad'))[0], 403)
        self.assertEqual(request(app, 'state', {'room': '99'}, revision=rev, **opts)[0], 409)
        self.assertEqual(request(app, 'phone-switch', {}, revision=rev, **opts)[0], 403)
        manager.devices.clear()
        self.assertEqual(request(app, 'state', {}, revision=rev, **opts)[0], 401)
        self.assertEqual(request(app, 'state', {}, revision=rev, csrf='bad')[0], 403)


class Workshop(test_studio_workshop.Base):
    def test_workshop_and_chat_pages(self):
        self.enterContext(patch.object(studio.time, 'time', return_value=NOW))
        chats = self.s.dev.chats
        cid = 'a'*24
        chat = chats._new(cid, '虚构对话', None, None, NOW, 1)
        chat['activity'] = ''
        (chats.root/cid).mkdir(mode=0o700)
        chats.all[cid] = chat
        for i in range(100):
            chats.append(chat, 'you' if i%2 == 0 else 'her', text=f'虚构信息{i}')
        chats.save(chat)
        for before in (None, 41, 1):
            p = dict(id=cid, before=before)
            expected = studio.raw(chats.page(cid, before))
            self.assertEqual(request(self.s, 'ws-chat', p)[2], expected)
            status, headers, full = request(self.s, 'ws-chat', p, revision='0')
            self.assertEqual((status, full), (200, expected))
            rev = headers['X-ALuo-Revision']
            status, _, data = request(self.s, 'ws-chat', p, revision=rev)
            self.assertEqual((status, json.loads(data)), (200, {'unchanged': True}))
        p = dict(id=cid)
        status, headers, _ = request(self.s, 'ws-chat', p, revision='0')
        rev = headers['X-ALuo-Revision']
        chats.append(chat, 'you', text='虚构新信息')
        chats.save(chat)
        status, _, updated = request(self.s, 'ws-chat', p, revision=rev)
        self.assertEqual((status, updated), (200, studio.raw(chats.page(cid))))
        self.assertIn('虚构新信息'.encode(), updated)
        for route in ('ws-state',):
            expected = studio.raw(self.s._ws_state(set()))
            self.assertEqual(request(self.s, route, {})[2], expected)
            status, headers, full = request(self.s, route, {}, revision='0')
            self.assertEqual((status, full), (200, expected))
            status, _, data = request(self.s, route, {}, revision=headers['X-ALuo-Revision'])
            self.assertEqual((status, json.loads(data)), (200, {'unchanged': True, 'now': NOW}))
        del chats.all[cid]
        self.assertEqual(request(self.s, 'ws-chat', p, revision=rev)[0], 409)


if __name__ == '__main__':
    unittest.main()
