"""Local OneBot 11 universal WebSocket for the production group worker.

Identify a connection, read a referenced image or issue one bound reply. There is no generic RPC dispatcher, fallback sender, or retry queue.
"""
from __future__ import annotations

import base64
from dataclasses import dataclass
import hashlib
from itertools import islice
import os
import re
import secrets
import socket
import threading
import time

from . import bili_card, bridge, limits, link_card, preview_image, qq, qq_faces, qq_media, timeline


LOGIN_TIMEOUT = 8.0
RECEIPT_TIMEOUT = 12.0
RELAY_TIMEOUT = 30.0
WRITE_TIMEOUT = 10.0
IMAGE_TIMEOUT = 30.0
IMAGE_BUDGET = 60.0
PING_AFTER = 30.0
DEAD_AFTER = 60.0
ADMIN_WAIT = 13.0
SLOW_TIMEOUT = 60.0
_SLOW = re.compile(r'upload|portrait|avatar|album|qzone|ocr|ptt|record|get_file|get_image|download')


def _admin_wait(action, extension):
    # Short for the internal checks, for the card with its own budget and for gestures that hold up a turn.
    if not extension or action=='send_packet' or re.search('poke|^set_msg_emoji_like',action):return 5.0
    return SLOW_TIMEOUT if _SLOW.search(action) else RECEIPT_TIMEOUT
_FAILED = ('failed', '')
_UNKNOWN = ('unknown', '')


def _directory_name(value):
    if type(value) is not str:
        return ''
    return ''.join(c for c in value if c.isprintable()).strip()[:48].rstrip()


def _frame(data, opcode=1):
    """Client frames, including control frames, must be masked."""
    n = len(data)
    if n < 126:
        size = bytes([128 | n])
    elif n < 65536:
        size = b'\xfe' + n.to_bytes(2, 'big')
    else:
        size = b'\xff' + n.to_bytes(8, 'big')
    key = os.urandom(4)
    pad = (key * (n//4 + 1))[:n]
    masked = (int.from_bytes(data,'big') ^ int.from_bytes(pad,'big')).to_bytes(n,'big')
    return bytes([128 | opcode]) + size + key + masked


def _event_time(value, since, now, age=60):
    """Only messages from the current connection, with a real event time."""
    if type(value) not in (str,int) or not re.fullmatch(r'[0-9]{10}|[0-9]{13}',str(value)):
        return None
    stamp = int(value)
    if len(str(value))==13:
        stamp //= 1000
    return min(stamp,now) if max(since,now-age) <= stamp <= now+600 else None


def _mid(value):
    if type(value) in (str, int):
        text = str(value)
        if (re.fullmatch(r'[\w.-]{1,96}', text, re.ASCII) and
                text not in ('.', '..', '-', '0') and not re.fullmatch('-?0+', text)):
            return text
    return ''


@dataclass(frozen=True)
class PrivateSticker:
    # No caller-supplied bytes, filenames or URLs.
    key: str


@dataclass(frozen=True)
class PrivateRelay:
    # Made by the host from a message of this very chat. The model only ever names a line.
    mid: str
    picture: bytes = b''
    file: tuple = ()


def _relay_scope(info, room, mid, *, peer='', bot=''):
    if type(info) is not dict:
        raise ValueError('relay')
    if (info.get('message_id') not in (None, '') and str(info['message_id']) != str(mid)
            or info.get('message_type') not in (None, '') and info['message_type'] != ('group' if room else 'private')
            or info.get('group_id') not in (None, '', 0, '0') and str(info['group_id']) != room):
        raise ValueError('relay')
    if peer:
        sender = info.get('sender')
        if (info.get('peer_id') not in (None, '') and str(info['peer_id']) != peer
                or any(info.get(key) not in (None, '') and str(info[key]) not in (peer, bot)
                       for key in ('user_id', 'target_id'))
                or isinstance(sender, dict) and sender.get('user_id') not in (None, '')
                and str(sender['user_id']) not in (peer, bot)):
            raise ValueError('relay')


def relay(info, room, mid):
    """How to pass on a message this chat already has: by its number, a file by the number QQ gave it. No room is private."""
    _relay_scope(info, room, mid)
    parts = info.get('message')
    if (type(parts) is not list or not parts
            or any(type(p) is not dict or type(p.get('data')) is not dict for p in parts)):
        raise ValueError('relay')
    called = {str(p['data'].get('qq')) for p in parts if p.get('type') == 'at'}
    if 'all' in called or len(called) > 3:
        raise ValueError('relay')  # The same limit as for her own words.
    files = [p['data'] for p in parts if p.get('type') == 'file']
    if not files:
        return {'type':'forward','data':{'id':mid}}
    # QQ does not pass a file on by message number. In the same group its file number is enough.
    part = {'type':'file','data':{'file_id':files[0].get('file_id'),'name':files[0].get('name') or files[0].get('file')}}
    if not room:  # QQ looks a private file up by its fingerprint as well.
        part['data'].update((k,files[0][k]) for k in ('file_size','file_hash') if files[0].get(k))
    return _segments([part],room)[0]


def _segments(value, room):
    """Make a fresh, strict wire representation. Never send a URL or path."""
    if type(value) is str:
        value = [{'type':'text', 'data':{'text':value}}]
    if type(value) is not list or not 1 <= len(value) <= 9:
        raise ValueError('segments')
    calling = any(type(item) is dict and item.get('type') == 'at' for item in value)
    called = set()
    result = []
    kinds = []
    for item in value:
        if (type(item) not in (dict,bili_card.CardSegment) or set(item) != {'type','data'}
                or type(item['data']) is not dict):
            raise ValueError('segment')
        kind, data = item['type'], item['data']
        if kind == 'reply' and set(data) == {'id'} and _mid(data['id']):
            clean = {'id':_mid(data['id'])}
        elif kind == 'text' and set(data) == {'text'}:
            text = data['text']
            if (type(text) is not str or not 1 <= len(text) <= limits.REPLY_CHARS_MAX or not (text.strip() or calling)
                    or '[cq:' in text.lower() or '<think>' in text.lower()
                    or re.search(r'[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]', text)):
                raise ValueError('text')
            clean = {'text':text}
        elif kind == 'at' and set(data) == {'qq'}:
            # One person at a time. "all" is not an account and never gets through.
            uid = bridge._account(data['qq'])
            if uid in called or len(called) >= 3:
                raise ValueError('at')
            called.add(uid)
            clean = {'qq':uid}
        elif kind == 'json' and type(item) is bili_card.CardSegment:
            clean = {'data':data['data']}
        elif kind == 'image' and (set(data) == {'file'} or (
                set(data) == {'file','sub_type','summary'} and type(data['sub_type']) is int
                and data['sub_type'] == 1 and data['summary'] == '[动画表情]')):
            # A reviewed sticker already resolved to bytes by the local album.
            uri = qq._image_uri(data, room, None, incoming=False, limit=qq.MAX_STICKER)
            clean = dict(data, file='base64://' + uri.split(',', 1)[1])
        elif kind == 'file' and {'file_id','name'} <= set(data) <= {'file_id','name','file_size','file_hash'}:
            # Only a number the group already knows. Never a path or an address to upload from.
            name = data['name']
            if (type(data['file_id']) is not str or not re.fullmatch(r'[!-~]{1,256}',data['file_id'])
                    or not re.fullmatch('[0-9]{1,15}',str(data.get('file_size',0)))
                    or type(data.get('file_hash','')) is not str or not re.fullmatch(r'[!-~]{0,256}',data.get('file_hash',''))
                    or type(name) is not str or not 1 <= len(name) <= 255 or not name.isprintable() or re.search(r'[/\\]',name)):
                raise ValueError('file')
            clean = dict(data)
        else:
            raise ValueError('segment')
        result.append({'type':kind,'data':clean})
        kinds.append(kind)
    if calling:
        # Calls sit among the words, so for the order they count as words.
        words = ['text' if kind == 'at' else kind for kind in kinds]
        kinds = [kind for i,kind in enumerate(words) if kind != 'text' or words[i-1:i] != ['text']]
    if kinds not in (['image'], ['file'], ['json'], ['reply','json'], ['text'], ['reply','text'], ['text','image'], ['reply','text','image']):
        raise ValueError('message')
    return result


def _rejected(packet):
    return (packet.get('status') == 'failed' and type(packet.get('retcode')) is int
            and packet['retcode'] not in (0, 1) and packet.get('data') in (None, {}, '')
            and not any(re.search(r'time[ -]?out|timed[ -]?out|超时', str(packet.get(key) or ''), re.I)
                        for key in ('wording', 'message')))


def _ack(packet, room, bot):
    status, code, data = packet.get('status'), packet.get('retcode'), packet.get('data')
    info = data if type(data) is dict else {}
    if type(code) is not int or any(
            key in obj and str(obj[key]) != expected
            for obj in (packet,info)
            for key,expected in (('self_id',bot),('group_id',room),('message_type','group'))):
        return _UNKNOWN
    mid = _mid(info.get('message_id'))
    if status == 'ok' and code == 0 and mid:
        if 'message_id' in packet and _mid(packet['message_id']) != mid:
            return _UNKNOWN
        return ('sent', mid)
    if _rejected(packet) and 'message_id' not in packet and 'message_id' not in info:
        return _FAILED
    return _UNKNOWN


def _private_ack(packet,uid,bot):
    data=packet.get('data')
    for obj in (packet,data if type(data) is dict else {}):
        if obj.get('group_id') not in (None,0,'0') or obj.get('message_type','private')!='private':
            return _UNKNOWN
        if any(str(obj.get(k,uid))!=uid for k in ('target_id','user_id','peer_id')):
            return _UNKNOWN
    clean={k:v for k,v in packet.items() if k not in ('message_type','group_id')}
    if type(data) is dict:
        clean['data']={k:v for k,v in data.items() if k not in ('message_type','group_id')}
    return _ack(clean,uid,bot)


def _file_id(x):
    return (type(x) is str and re.fullmatch(r'[a-zA-Z0-9_-][a-zA-Z0-9_.-]{0,95}',x)
            and '..' not in x)


def _incoming_files(body):
    content = qq._cq(body) if isinstance(body,str) else body
    for part in islice(content,128):
        if not isinstance(part,dict) or part.get('type') not in ('image','mface','market_face','sticker'):
            continue
        data = part.get('data')
        if type(data) is not dict:
            continue
        key = str(data.get('file_id') or data.get('file') or '')
        if _file_id(key):
            yield key


def _image(packet, room, bot):
    data = packet.get('data')
    if (packet.get('status')!='ok' or type(packet.get('retcode')) is not int
            or packet['retcode']!=0 or type(data) is not dict
            or any(key in obj and str(obj[key])!=wanted
                   for obj in (packet,data) for key,wanted in (('group_id',room),('self_id',bot)))):
        return b''
    failure = ''
    for field in ('base64','file','data'):
        value = data.get(field)
        if type(value) is not str or not value:
            continue
        if not value.startswith(('base64://','data:image/')):
            if field != 'base64':
                continue
            value = 'base64://'+value
        try:
            uri=qq._image_uri({'file':value},room,None)
            return base64.b64decode(uri.partition(',')[2],validate=True)
        except (ValueError,TypeError) as exc:
            if picture := preview_image.unpack(value):
                return picture
            failure = str(exc) if isinstance(exc,qq._ImageMiss) else 'bad_bytes'
    ref = qq_media.reference(data)
    if failure and not ref:
        qq_media.miss(room,failure)
        return None
    return ref or b''


def _friend_file(data):
    """Only opaque transport identifiers or QQ digest filenames, never paths."""
    if type(data) is not dict:return ''
    key=data.get('file_id')
    if type(key) in (str,int) and re.fullmatch(r'[1-9][0-9]{4,19}|[A-Za-z0-9_-]{20,256}',str(key)):
        return str(key)
    for value in (key,data.get('file')):
        if type(value) is str and re.fullmatch(r'(?:[0-9a-f]{32}|[0-9a-f]{64})(?:\.(?:png|jpg|jpeg|webp|gif|image))?',value,re.I):
            return value
    return ''


def _friend_result(packet,request,bot,uid,mid,source):
    if type(packet) is not dict or packet.get('echo')!=request.echo or 'post_type' in packet:
        return b''
    data=packet.get('data')
    if (type(data) is not dict or packet.get('status')!='ok'
            or type(packet.get('retcode')) is not int or packet['retcode']!=0):
        return b''
    for obj in (packet,data):
        if (obj.get('message_type','private')!='private' or obj.get('group_id') not in (None,0,'0')
                or any(k in obj and str(obj[k])!=expected for k,expected in (
                    ('self_id',bot),('user_id',uid),('peer_id',uid),('message_id',mid),
                    ('target_id',bot),('file_id',source)))):
            return b''
        if 'sender' in obj and (type(obj['sender']) is not dict or str(obj['sender'].get('user_id'))!=uid):
            return b''
    try:
        uri=qq._image_uri(data,'',None)
        return base64.b64decode(uri.partition(',')[2],validate=True)
    except (ValueError,TypeError):
        for field in ('base64','file','data'):
            value=data.get(field)
            if type(value) is str and value.startswith(('base64://','data:image/')) and (picture:=preview_image.unpack(value)):
                return picture
        return qq_media.private_reference(data) or b''


class _Wire:
    """Share a write lock with the bridge's automatic Pong and Close replies."""
    def __init__(self, sock, halt):
        self.sock = self.out = sock
        self.since = int(time.time())
        self.halt = halt
        self.lock = threading.RLock()
        self.last = time.monotonic()
        self.deadline = self.last + LOGIN_TIMEOUT
        self.probed = False
        self.closed = False
        self.pending = None
        self.admin=None
        self.extension_pending=None
        self.shares=set()
        self.slow={}
        self.private_pending = None
        self.friend_fetch = None
        self.friend_gate = threading.RLock()
        self.friend_files = {}
        self.thumbnail = None
        self.fetch = None
        self.files = {}
        self.references = {}

    def recv(self, n):
        now = time.monotonic()
        if self.deadline:
            if now > self.deadline:
                raise bridge.BridgeError('identity_unverified')
        elif now - self.last > DEAD_AFTER:
            raise ConnectionAbortedError
        elif now - self.last > PING_AFTER and not self.probed:
            self.sendall(_frame(os.urandom(4), 9))
            self.probed = True
        part = self.sock.recv(n)
        if part:
            self.last = time.monotonic()
            self.probed = False
        return part

    def sendall(self, data):
        with self.lock:
            if self.closed or self.halt.is_set():
                raise InterruptedError
            self.out.sendall(data)
            if data[0] == 0x88:
                self.closed = True

    def drop(self):
        self.closed = True
        try:
            self.sock.shutdown(socket.SHUT_RDWR)  # A write that is still waiting ends now.
        except OSError:
            pass
        with self.lock:
            if self.pending:
                self.pending.ready.set()
            if self.admin:self.admin.ready.set()
            if self.extension_pending:self.extension_pending.ready.set()
            for req in self.slow.values():req.ready.set()
            if self.private_pending:
                self.private_pending.ready.set()
            if self.friend_fetch:
                self.friend_fetch.ready.set()
            if self.fetch:
                self.fetch.ready.set()
            if self.thumbnail:self.thumbnail.ready.set()


class Rejected(OSError):
    """QQ answered no. The request had no effect."""


class _Receipt:
    def __init__(self, room):
        self.room = room
        self.echo = secrets.token_hex(16)
        self.ready = threading.Event()
        self.result = _UNKNOWN


class OneBot:
    """Run on a dedicated reader thread. The callback only enqueues work.

    send() runs on the separate serial generation worker. Its guard rechecks
    consent, room state and message age just before bytes leave the process.
    """
    def __init__(self, url, access, bot, rooms, on_message, halt, on_status, *, connect=None):
        bridge.validate(url, access, bot, rooms)
        self.port, self.path = bridge.parse_url(url)
        if self.path.rstrip('/').lower().endswith(('/event', '/api')):
            raise ValueError('universal_ws_required')
        if not callable(on_message) or not callable(on_status):
            raise ValueError('callbacks')
        self.bot, self.rooms = bridge._scope(bot, rooms)
        self._access = access
        self._connect = connect
        self.halt = halt
        self.on_message = on_message
        self.inbox=self.moderator=self.catchup=self._verified_recall=None
        self.on_status = on_status
        self._current = None
        self._runner = threading.Lock()
        self._face_refresh = None
        self.generation = 0

    @property
    def connected(self):
        wire = self._current
        return wire is not None and not wire.closed and not self.halt.is_set()

    def _status(self, code):
        try:
            self.on_status(code)
        except Exception:
            pass

    def _refresh_qq_faces(self):
        if not self.rooms or not qq_faces.stale():
            return
        if self._face_refresh is not None and self._face_refresh.is_alive():
            return
        room = next(iter(self.rooms))
        self._face_refresh = threading.Thread(
            target=qq_faces.refresh,
            args=(lambda: self._admin_call('fetch_sys_faces', room, {}, lambda: self.connected),),
            daemon=True,
        )
        try:
            self._face_refresh.start()
        except RuntimeError:
            pass

    def send(self, room, segments, guard):
        """An attempted write is unknown unless a matching receipt proves otherwise."""
        wire = self._current
        if not wire or not self.connected or not callable(guard):
            return _FAILED
        try:
            room = bridge._account(room)
            if room not in self.rooms:
                return _FAILED
            if type(segments) is link_card.Card:
                return self._send_link(room,'',segments,guard)
            request = _Receipt(room)
            action, wait = 'send_group_msg', RECEIPT_TIMEOUT
            if type(segments) is list and len(segments) == 1 and segments[0].get('type') == 'forward':
                mid = _mid(segments[0]['data']['id'])
                if not mid or set(segments[0]['data']) != {'id'}:
                    return _FAILED
                # A chat record is put together again for the way out.
                action, wait = 'forward_group_single_msg', RELAY_TIMEOUT
                params = {'group_id':int(room), 'message_id':int(mid)}
            else:
                params = {'group_id':int(room), 'message':_segments(segments,room)}
            frame = _frame(bridge._encode(dict(action=action, params=params, echo=request.echo)))
        except (TypeError, ValueError, KeyError, AttributeError, RecursionError):
            return _FAILED
        with wire.lock:
            if self._current is not wire or wire.closed or wire.pending or self.halt.is_set():
                return _FAILED
            try:
                if not guard():
                    return _FAILED
            except Exception:
                return _FAILED
            if self._current is not wire or wire.closed or self.halt.is_set():
                return _FAILED
            wire.pending = request
            try:
                wire.sendall(frame)
            except OSError:
                # A partial frame or a dropped connection does not prove failure.
                wire.drop()
        deadline = time.monotonic() + wait
        while not self.halt.is_set():
            left = deadline - time.monotonic()
            if left <= 0 or request.ready.wait(min(.15,left)):
                break
        with wire.lock:
            if wire.pending is request:
                wire.pending = None
            return request.result

    def send_private(self,uid,text,guard):
        """Only the inbox's single-use grant can supply a native reply target."""
        if type(text) is link_card.Card:
            return self._send_link(None,uid,text,guard)
        wire=self._current
        if (not wire or not self.connected or not self.inbox or type(uid) is not str
                or uid not in self.inbox.contacts or uid==self.bot
                or not (type(text) in (str,PrivateSticker,PrivateRelay) or type(text) is list and len(text)==1
                        and type(text[0]) is bili_card.CardSegment and text[0].get('type')=='json')):
            return _FAILED
        request=_Receipt(uid)
        try:
            target=bridge._account(uid)
            action,wait='send_private_msg',RECEIPT_TIMEOUT
            if type(text) is PrivateRelay:
                if not _mid(text.mid):return _FAILED
                message=None
                if text.picture or text.file:
                    message=_segments([dict(type='image',data=dict(file='base64://'+base64.b64encode(text.picture).decode()))
                                       if text.picture else dict(type='file',data=dict(text.file))],target)
                else:action,wait='forward_friend_single_msg',RELAY_TIMEOUT
            elif type(text) is PrivateSticker:
                from .emoji_library import Library
                album=getattr(getattr(self.inbox,'studio',None),'album',None)
                if not isinstance(album,Library) or type(text.key) is not str:return _FAILED
                uri=album.resolve(text.key)
                if not uri:return _FAILED
                message=_segments([dict(type='image',data=dict(file='base64://'+uri.split(',',1)[1],
                                  sub_type=1,summary='[动画表情]'))],target)
            else:
                message=_segments(text,target)
        except (TypeError,ValueError):
            return _FAILED
        with wire.lock:
            if self._current is not wire or wire.private_pending or wire.closed or self.halt.is_set():
                return _FAILED
            try:
                if not guard():return _FAILED
                grant=self.inbox.claim_reply(uid,text,guard)
                if grant is not True:
                    if type(grant) is not str or not _mid(grant) or message is None:return _FAILED
                    message.insert(0,{'type':'reply','data':{'id':grant}})
                params={'user_id':int(target),**(dict(message_id=int(text.mid)) if message is None else dict(message=message))}
                frame=_frame(bridge._encode(dict(action=action,params=params,echo=request.echo)))
                if self._current is not wire or wire.closed or self.halt.is_set() or not guard():return _FAILED
            except Exception:return _FAILED
            wire.private_pending=request
            try:wire.sendall(frame)
            except OSError:wire.drop()
        request.ready.wait(wait)
        with wire.lock:
            if wire.private_pending is request:wire.private_pending=None
            return request.result

    def extension(self,action,params,room,uid,guard,*,mid=None):
        """Only a verified frame for this interaction. No generic action entry point."""
        from .snow_tools import frame
        if uid==self.bot or not callable(guard) or not guard():raise ValueError('revoked')
        if room is None:
            if not self.inbox or not self.inbox._accepting or uid not in self.inbox.contacts:
                raise ValueError('private')
        elif room not in self.rooms:raise ValueError('scope')
        plan=frame(action,room,uid,params,mid=mid)
        return self._admin_call(plan['action'],room,plan['params'],guard,private_peer=uid if room is None else '',extension=True)

    def voice_text(self,room,uid,mid,guard,wait=None):
        """QQ's own transcript of one voice message that just arrived in this conversation."""
        if uid==self.bot or _mid(mid)!=mid or not mid.lstrip('-').isdigit():raise ValueError('scope')
        data=self._admin_call('fetch_ptt_text',room,dict(message_id=int(mid)),guard,
                              private_peer='' if room else uid,extension=True,patience=wait)
        return data.get('text') if type(data) is dict else ''

    def voice_sound(self,room,uid,file,guard,wait=None):
        """The recording of one voice message that just arrived in this conversation, as Ogg Opus."""
        if uid==self.bot or type(file) is not str or not 1<=len(file)<=512:raise ValueError('scope')
        data=self._admin_call('get_record',room,dict(file=file,out_format='ogg'),guard,
                              private_peer='' if room else uid,extension=True,patience=wait)
        sound=base64.b64decode(data.get('base64') or '',validate=True) if type(data) is dict else b''
        if not sound.startswith(b'OggS'):raise ValueError('sound')
        return sound

    def forwarded(self,room,uid,res,guard):
        """The messages inside a forwarded chat that just arrived in this conversation."""
        data=self._admin_call('get_forward_msg',room,dict(id=res),guard,private_peer='' if room else uid,extension=True)
        return data.get('messages') if type(data) is dict else None

    def _send_link(self,room,peer,card,guard):
        """QQ may refuse a card, for its cover or for its site. A refusal is final, so another try cannot send it twice."""
        self.card_refusal=''
        for attempt in (card,link_card.replace(card,preview_url='')) if card.preview_url else (card,):
            wire=self._current
            claim=link_card.Claim(wire,room,peer,attempt)
            try:
                params=attempt.params(room,peer)
                self._admin_call('send_tuwen_ark',room,params,guard,extension=True,private_peer=peer,share=claim)
            except Rejected as error:
                if claim.mid:return _UNKNOWN
                self.card_refusal=link_card.plain_reason(error)
                if link_card.refused(getattr(self.inbox,'studio',None),error):
                    break
                continue
            except Exception:
                # From the first attempted write onward, loss of the reply proves nothing.
                return _UNKNOWN if claim.since is not None else _FAILED
            else:
                try:return 'sent',claim.find(self,guard)
                except Exception:return 'sent',''
            finally:
                if wire:wire.shares.discard(claim)
        return _FAILED

    def history(self,room,guard,mid='',older=True,*,share=None):
        """A group history page, or the active private share's newest page only."""
        peer=share.peer if share else ''
        params=dict(user_id=int(peer),count=100) if peer else dict(group_id=int(room),count=100)
        if mid:params.update(message_id=int(mid),reverse_order=older)
        action='get_friend_msg_history' if peer else 'get_group_msg_history'
        data=self._admin_call(action,room,params,guard,extension=True,private_peer=peer,share=share)
        rows=data.get('messages') if type(data) is dict else None
        if type(rows) is not list:raise ValueError('history')
        return rows

    def friend_history(self,uid,guard,mid='',older=True):
        box,wire=self.inbox,self._current
        def valid():
            return (box is self.inbox and wire is self._current and box and box._accepting
                    and uid in box.contacts and uid!=self.bot and box.studio.private_allowed(uid) and guard())
        if not valid():raise ValueError('private')
        params=dict(user_id=int(uid),count=100)
        if mid:params.update(message_id=int(mid),reverse_order=older)
        data=self._admin_call('get_friend_msg_history',None,params,valid,extension=True,
                              private_peer=uid,history_wire=wire)
        if not valid() or type(data) is not dict or type(data.get('messages')) is not list:
            raise ValueError('history')
        return data['messages']

    def bound_protocol(self,action,plan,room,uid,mid,guard):
        from . import protocol
        if room not in self.rooms or uid==self.bot or not callable(guard) or not guard():raise ValueError('inactive')
        return protocol.dispatch(self._admin_call,action,plan,room,uid,mid,guard)

    def bound_driver(self,action,plan,room,uid,mid,guard):
        # No caller-supplied wire parameters. Reconstruct exactly the frozen SDK plan.
        from .driver_runtime import bind,links,joins
        if room not in self.rooms or uid==self.bot or not callable(guard) or not guard():raise ValueError('inactive')
        params=bind(action,plan,room,uid,mid)
        origins=links.lineage(joins(action),params)
        params=links.resolve(params,origins,self._admin_call,room,uid,mid,guard)
        return self._admin_call(action,room,params,guard,extension=True)

    def approved_qq(self,ticket):
        """Consume one in-memory approval on the exact connection and original turn."""
        from .qq_broker import _Ticket
        if type(ticket) is not _Ticket:raise ValueError('invalid approval')
        t=ticket.turn
        params=ticket.claim(self)
        return self._admin_call(ticket.action,t.room,params,ticket.valid,extension=True,
                                private_peer=t.uid if t.room is None else '',approval=ticket)

    def _admin_call(self,action,room,params,guard,*,private_peer='',extension=False,approval=None,patience=None,share=None,history_wire=None):
        wire=self._current
        if not wire or not self.connected or not callable(guard):raise ValueError('inactive')
        if approval is not None:
            from .qq_broker import _Ticket
            if (type(approval) is not _Ticket or not extension
                    or not approval.matches(self,action,room,params,private_peer)):
                raise ValueError('invalid approval')
            with approval.broker.lock:
                if approval.broker.issued.get(approval)!='claimed':raise ValueError('invalid approval')
                approval.broker.issued[approval]='used'
            guard=approval.valid
        sending=action=='send_tuwen_ark'
        if sending or share is not None:
            if (type(share) is not link_card.Claim or share.wire is not wire or not extension or approval
                    or (room,private_peer)!=(share.room,share.peer) or type(share.card) is not link_card.Card):
                raise ValueError('invalid share')
            if sending:
                if share.since is not None or type(params) is not dict or params!=share.card.params(room,private_peer):
                    raise ValueError('invalid card request')
            elif (share not in wire.shares or (action,params)!=(
                    ('get_friend_msg_history',dict(user_id=int(private_peer),count=100)) if private_peer else
                    ('get_group_msg_history',dict(group_id=int(room),count=100)))):
                raise ValueError('invalid history')
        card=action=='send_packet'
        if card and (not extension or set(params)!={'cmd','data','rsp'} or params['cmd']!=bili_card.CMD or params['rsp'] is not True):
            raise ValueError('invalid card request')
        if private_peer:
            from .snow_tools import frame
            if room is not None or private_peer==self.bot:raise ValueError('private')
            hearing=(action,*sorted(params)) in (('fetch_ptt_text','message_id'),('get_msg','message_id'),('get_forward_msg','id'),('get_record','file','out_format'))
            if history_wire is not None:
                if (history_wire is not wire or not extension or approval or share or action!='get_friend_msg_history'
                        or params.get('user_id')!=int(private_peer) or params.get('count')!=100
                        or set(params) not in ({'user_id','count'},{'user_id','count','message_id','reverse_order'})
                        or not self.inbox or not self.inbox._accepting or private_peer not in self.inbox.contacts
                        or not self.inbox.studio.private_allowed(private_peer)):
                    raise ValueError('private history')
            elif approval is None and not card and not hearing and share is None:frame(action,None,private_peer,params)
            elif not self.inbox or not self.inbox._accepting or private_peer not in self.inbox.contacts:
                raise ValueError('private')
        elif room not in self.rooms:raise ValueError('inactive')
        req=_Receipt(room)
        req.result=None
        req.peer=private_peer
        req.lookup_mid=params.get('message_id') if action == 'get_msg' else None
        req.share=sending
        slot='extension_pending' if extension else 'admin'
        frame=_frame(bridge._encode(dict(action=action,params=params,echo=req.echo)))
        wait=_admin_wait(action,extension)
        # A gesture is made on the one thread for all groups. It waits no longer for its turn than for its answer.
        until=time.monotonic()+(wait if extension and wait<RECEIPT_TIMEOUT else ADMIN_WAIT)
        if share and not sending:until=share.deadline
        slow=wait>RECEIPT_TIMEOUT
        while True:
            with wire.lock:
                if self._current is not wire or wire.closed or self.halt.is_set():
                    raise ValueError('changed')
                other=None if slow else getattr(wire,slot,None)
                if not other:
                    if not guard():raise ValueError('revoked')
                    if self._current is not wire or wire.closed or self.halt.is_set():
                        raise ValueError('changed')
                    if share is not None:
                        if private_peer:
                            if (not self.inbox._accepting or private_peer not in self.inbox.contacts
                                    or not self.inbox.studio.private_allowed(private_peer)):
                                raise ValueError('private')
                            if sending:
                                grant=self.inbox.claim_reply(private_peer,share.card,guard)
                                if grant is not True and not (type(grant) is str and _mid(grant)):
                                    raise ValueError('private')
                        if not guard() or self._current is not wire or not self.connected:
                            raise ValueError('revoked')
                        if sending:
                            share.since=time.time()
                            wire.shares.add(share)
                    if slow:wire.slow[req.echo]=req
                    else:setattr(wire,slot,req)
                    try:wire.sendall(frame)
                    except OSError:
                        if slow:wire.slow.pop(req.echo,None)
                        else:setattr(wire,slot,None)
                        wire.drop()
                        raise
                    break
            left=until-time.monotonic()
            if left<=0:raise ValueError('busy')
            # Another conversation is waiting for its answer. Its slot is freed just after ready is set.
            if other.ready.wait(min(.25,left)):time.sleep(.005)
        try:
            if share and not sending:patience=max(.001,until-time.monotonic())
            if not req.ready.wait(patience or wait):raise TimeoutError('unconfirmed')
            result=req.result
            if isinstance(result,Rejected):raise result
            if not result or self._current is not wire:raise OSError('unconfirmed')
            if action == 'get_msg':
                _relay_scope(result[0], room, params.get('message_id'), peer=private_peer, bot=self.bot)
            return result[0]
        finally:
            with wire.lock:
                if slow:wire.slow.pop(req.echo,None)
                elif getattr(wire,slot,None) is req:setattr(wire,slot,None)

    def directory(self,kind,guard):
        if kind=='groups':action,field,names='get_group_list','group_id',('group_name',)
        elif kind=='friends':action,field,names='get_friend_list','user_id',('nickname','remark')
        else:raise ValueError('directory')
        # Something else may be asking just now. That is not the same as getting no answer.
        until=time.monotonic()+3
        while getattr(self._current,'admin',None) and time.monotonic()<until:time.sleep(.05)
        # Keep the existing admin scope check. The list requests have no wire parameters.
        rows=self._admin_call(action,next(iter(self.rooms)),{},guard)
        if type(rows) is not list:raise ValueError('directory')
        result=[]
        for row in rows[:5000]:
            if type(row) is not dict:continue
            row={k:v for k,v in row.items() if v is not None}  # Null is the same as absent.
            if any(type(row.get(k,'')) is not str for k in names):continue
            try:
                uid=bridge._account(row.get(field))
            except ValueError:
                continue
            if kind=='groups':
                count=row.get('member_count',0)
                if type(count) is not int or count<0:continue
                result.append(dict(id=uid,name=_directory_name(row.get('group_name')),members=count))
            else:
                result.append(dict(id=uid,nickname=_directory_name(row.get('nickname')),
                                   remark=_directory_name(row.get('remark'))))
        return result

    def moderation(self,action,params,guard):
        keys={'get_group_member_info':{'group_id','user_id','no_cache'},
              'get_group_shut_list':{'group_id'},'set_group_ban':{'group_id','user_id','duration'}}
        if action not in keys or type(params) is not dict or not set(params)<=keys[action]:
            raise ValueError('unsupported')
        room=bridge._account(params.get('group_id'))
        if room not in self.rooms:raise ValueError('scope')
        values=dict(group_id=int(room))
        if action!='get_group_shut_list':
            uid=bridge._account(params.get('user_id'))
            values['user_id']=int(uid)
            if action=='set_group_ban':
                seconds=params.get('duration')
                if uid==self.bot or type(seconds) is not int or not 0<=seconds<=600:
                    raise ValueError('scope')
                values['duration']=seconds
            else:values['no_cache']=True
        return self._admin_call(action,room,values,guard)

    def verify_recall(self,room,uid,mid,ts,raw_text,guard):
        from .recall import verified
        wire=self._current
        def allowed():
            return wire is self._current and 0<=int(time.time())-ts<=60 and guard()
        if (not wire or room not in self.rooms or not re.fullmatch(r'-?[1-9][0-9]{0,18}',mid)
                or uid==self.bot or not allowed()):
            raise ValueError('scope')
        info=self.thumbnail_message(room,mid)
        if not verified(info,self.bot,room,uid,mid,ts,raw_text):raise ValueError('unverified')
        if not allowed():raise ValueError('revoked')
        import hashlib
        self._verified_recall=(wire,room,uid,mid,ts,hashlib.sha256(raw_text.encode()).digest(),time.monotonic())
        return True

    def recall(self,room,uid,mid,ts,raw_text,guard):
        import hashlib
        proof=getattr(self,'_verified_recall',None)
        self._verified_recall=None
        if not proof or proof[:-1]!=(self._current,room,uid,mid,ts,hashlib.sha256(raw_text.encode()).digest()):
            raise ValueError('unverified')
        def allowed():
            return (self._current is proof[0] and time.monotonic()-proof[-1]<3 and 0<=int(time.time())-ts<=30 and guard())
        if not allowed():raise ValueError('expired')
        self._admin_call('delete_msg',room,{'message_id':int(mid)},allowed)
        return True

    def thumbnail_message(self,room,mid,*,until=None):
        """One local read for a missing group image. Never dispatch it as a new event."""
        wire=self._current
        if not wire or room not in self.rooms or not re.fullmatch(r'-?[0-9]{1,19}',mid):return None
        request=_Receipt(room)
        request.result=None
        frame=_frame(bridge._encode(dict(action='get_msg',params={'message_id':int(mid)},echo=request.echo)))
        patience=time.monotonic()+3 if until is None else until
        while True:
            with wire.lock:
                if not self.connected or self._current is not wire:return None
                if until is not None and time.monotonic()>=until:return None
                if not wire.thumbnail:
                    wire.thumbnail=request
                    break
            # another group's picture
            if time.monotonic()>=patience or self.halt.wait(.05):return None
        try:
            wire.sendall(frame)
            wait=IMAGE_TIMEOUT if until is None else min(IMAGE_TIMEOUT,until-time.monotonic())
            if wait<=0 or not request.ready.wait(wait):return None
            return request.result if self._current is wire and self.connected else None
        finally:
            with wire.lock:
                if wire.thumbnail is request:wire.thumbnail=None

    def _incoming_friend(self,wire,event):
        """Grant only after Inbox has checked the real friend, its controls and freshness."""
        if (not self.inbox or self._current is not wire or wire.deadline or not self.connected
                or event.get('post_type')!='message' or event.get('message_type')!='private'
                or event.get('sub_type') not in ('friend','other') or str(event.get('self_id'))!=self.bot):
            return False
        uid,mid=str(event.get('user_id')),_mid(event.get('message_id'))
        gen=self.generation
        sender=event.get('sender',{})
        if (not mid or uid==self.bot or (uid not in self.inbox.contacts and getattr(wire,'direct_event',None) is not event)
                or type(sender) is not dict or str(sender.get('user_id',uid))!=uid
                or str(event.get('target_id',self.bot))!=self.bot or str(event.get('peer_id',uid))!=uid
                or event.get('group_id') not in (None,0,'0') or event.get('anonymous') is not None
                or event.get('temp_source') not in (None,-1,'-1')
                or any(k in event for k in ('action','retcode','echo','group','history'))
                or _event_time(event.get('time'),wire.since,int(time.time())) is None):
            return False
        body=event.get('message')
        if type(body) is not list or len(body)>128:
            return self.inbox.submit(event,gen)
        # Admit before reading image references. The consumer waits on this gate
        # for its grant, never on the websocket write lock.
        with wire.friend_gate:
            if self.inbox.submit(event,gen) is not True:return False
            self._friend_files(wire,gen,uid,mid,body)
        return True

    def _friend_files(self,wire,gen,uid,mid,body):
        with wire.friend_gate:
            grants=[]
            for part in body:
                if type(part) is not dict or part.get('type') not in ('image','mface','sticker','market_face'):
                    continue
                data=part.get('data')
                source=_friend_file(data)
                if source:
                    grants.append(((gen,uid,mid,source),hashlib.sha256(bridge._encode(data)).digest()))
            if not grants:return True
            now=time.monotonic()
            wire.friend_files={k:v for k,v in wire.friend_files.items() if v[0]>now}
            life=limits.RANGES['message_age_seconds'][2]  # No private message may wait longer than that.
            for slot,digest in grants[:3]:
                wire.friend_files.setdefault(slot,(now+life,digest))
            while len(wire.friend_files)>128:
                del wire.friend_files[next(iter(wire.friend_files))]

    def resolve_friend_image(self,uid,mid,data,generation,guard):
        """One receipt, one current friend event. Never borrow a group capability."""
        wire=self._current
        source=_friend_file(data)
        mid=_mid(mid)
        if (not wire or not mid or not source or type(generation) is not int or not callable(guard)
                or type(uid) is not str or uid==self.bot or not self.inbox or uid not in self.inbox.contacts):
            return b''
        def valid():
            try:
                return (self._current is wire and not wire.deadline and self.connected
                        and self.generation==generation and uid in self.inbox.contacts and bool(guard()))
            except Exception:
                return False
        if not valid():return b''
        slot=(generation,uid,mid,source)
        try:digest=hashlib.sha256(bridge._encode(data)).digest()
        except (ValueError,TypeError,RecursionError):return b''
        with wire.friend_gate:
            expires,bound=wire.friend_files.get(slot,(0,None))
            if expires<=time.monotonic() or bound!=digest:return b''
            wire.friend_files[slot]=(expires,None)
        req=_Receipt(uid)
        req.result=None
        frame=_frame(bridge._encode(dict(action='get_image',params={'file':source},echo=req.echo)))
        with wire.lock:
            if wire.friend_fetch or not valid() or expires<=time.monotonic():return b''
            wire.friend_fetch=req
            try:wire.sendall(frame)
            except OSError:wire.drop()
        try:
            if not req.ready.wait(IMAGE_TIMEOUT) or not valid():return b''
            result=_friend_result(req.result,req,self.bot,uid,mid,source)
            if isinstance(result,tuple):
                if result==qq_media.private_reference(data) or not valid():return b''
                result=qq_media.load(result,min(expires,time.monotonic()+IMAGE_TIMEOUT))
            return result if valid() and expires>time.monotonic() else b''
        finally:
            with wire.lock:
                if wire.friend_fetch is req:wire.friend_fetch=None

    def resolve_image(self, room, key, *, until=None):
        """Resolve only a current event's QQ image reference or file ID."""
        wire = self._current
        if not wire or not self.connected or not _file_id(key):
            if room in self.rooms:qq_media.miss(room,'no_reference')
            return b''
        try:
            room = bridge._account(room)
        except ValueError:
            return b''
        if room not in self.rooms:
            return b''
        with wire.lock:
            if (self._current is not wire or wire.closed or self.halt.is_set()
                    or wire.files.get((room,key),0)<=time.monotonic()):
                qq_media.miss(room,'no_reference')
                return b''
            ref,source=wire.references.get((room,key),(None,key))
        cap=time.monotonic()+IMAGE_BUDGET
        until=cap if until is None else min(cap,until)
        if ref:
            data=qq_media.load(ref,until,room=room)
            if data or not _file_id(source):return data
        req = _Receipt(room)
        req.result = b''
        frame = _frame(bridge._encode(dict(action='get_image',params={'file':source},echo=req.echo)))
        while True:
            with wire.lock:
                if (self._current is not wire or wire.closed or self.halt.is_set()
                        or time.monotonic() >= until
                        or wire.files.get((room,key),0) <= time.monotonic()):
                    return b''
                if not wire.fetch:
                    wire.fetch = req
                    try:
                        wire.sendall(frame)
                    except OSError:
                        wire.drop()
                    break
            self.halt.wait(.05)  # another group's picture
        deadline = min(time.monotonic() + IMAGE_TIMEOUT, until)
        while not self.halt.is_set():
            left = deadline - time.monotonic()
            if left <= 0 or req.ready.wait(min(.15,left)):
                break
        with wire.lock:
            if wire.fetch is req:
                wire.fetch = None
            result=req.result
        if not req.ready.is_set():
            qq_media.miss(room,'get_image_timeout')
            return b''
        if isinstance(result,tuple):
            if result!=ref and not self.halt.is_set():
                return qq_media.load(result,until,room=room)
            result=b''
        if result==b'':
            qq_media.miss(room,'get_image_empty')
        return result or b''

    def _notice_trigger(self, wire, packet, stamp):
        """A poke at her or a group recall becomes a light turn trigger. Nothing is sent here:
        the event enters the ordinary inboxes and passes their gates, and she may ignore it."""
        kind = packet.get('notice_type')
        if kind == 'notify':
            kind = packet.get('sub_type')
        if kind not in ('poke','group_recall') or str(packet.get('self_id')) != self.bot:
            return False
        try:
            room = packet.get('group_id')
            room = bridge._account(room) if room not in (None,'',0,'0') else ''
            actor = bridge._account(packet.get('operator_id') if kind == 'group_recall' and packet.get('operator_id')
                                    else packet['sender_id'] if kind == 'poke' and not room and packet.get('sender_id')
                                    else packet.get('user_id') or packet.get('sender_id'))
        except ValueError:
            return False
        if actor == self.bot:
            return False
        if kind == 'poke':
            if str(packet.get('target_id')) != self.bot:
                return False
            label, text, ref = 'poke', '[{}你{}]'.format(*timeline.patted(packet)), stamp
        else:
            ref = _mid(packet.get('message_id'))
            if not room or not ref:
                return False
            own = str(packet.get('user_id')) == actor
            label, text = 'recall', '[撤回了一条消息]' if own else '[撤回了别人的一条消息]'
        if room and room not in self.rooms:
            return False
        # One trigger per person, conversation and kind a minute. Repeats are only shown in the timeline.
        now = time.monotonic()
        seen = self.__dict__.setdefault('_notice_seen', {})
        for key in [k for k, t in seen.items() if now-t > 60]:
            del seen[key]
        slot = room, actor, label
        if slot in seen or len(seen) >= 256:
            return False
        mid = 'notice.'+label+'.'+hashlib.sha256('\0'.join((room,actor,label,str(ref))).encode()).hexdigest()[:20]
        body = [{'type':'text','data':{'text':text}}]
        if room:
            seen[slot] = now
            event = bridge.normalize(dict(post_type='message',message_type='group',self_id=packet.get('self_id'),
                group_id=room,user_id=actor,message_id=mid,time=stamp,message=body,sender={'user_id':actor}),self.bot,self.rooms)
            if not event or wire.deadline or not self.connected:
                return False
            event['_notice'] = label
            self.on_message(event)
            return True
        if not self.inbox or actor not in self.inbox.contacts:
            return False
        event = dict(post_type='message',message_type='private',sub_type='friend',self_id=packet.get('self_id'),
                     user_id=int(actor),message_id=mid,time=stamp,message=body,sender={'user_id':int(actor)},_notice=label)
        wire.direct_event = event
        try:
            if not self._incoming_friend(wire,event):return False
            seen[slot] = now
            return True
        finally:
            wire.direct_event = None

    def _record_notice(self, wire, packet):
        now = int(time.time())
        stamp = _event_time(packet.get('time'), wire.since, now)
        if getattr(self, 'timeline', None):
            # Late recalls still remove the message, without triggering a reply.
            saved = stamp
            if saved is None and packet.get('notice_type') in ('group_recall', 'friend_recall'):
                saved = _event_time(packet.get('time'), 0, now, 86400)
            if saved is not None:
                try:self.timeline.notice(dict(packet, time=saved))
                except Exception:pass
        return stamp

    def _incoming(self, event, *, deliver=None):
        if self.connected:
            try:
                # Only the live, verified inbound path can issue a media capability.
                wire = self._current
                refs={}
                parts=event['message']
                if isinstance(parts,str):
                    decoded=list(islice(qq._cq(parts),129))
                    if len(decoded)<=128 and any(p.get('type') in ('image','mface','market_face','sticker') for p in decoded):
                        parts=event['message']=decoded
                if isinstance(parts,list):
                    for part in parts[:128]:
                        if type(part) is not dict or part.get('type') not in ('image','sticker','mface','market_face'):continue
                        d=part.get('data')
                        if type(d) is not dict:continue
                        ref=qq_media.reference(d)
                        if ref:
                            source=str(d.get('file_id') or d.get('file') or '')
                            unique='img_'+secrets.token_hex(16)
                            refs[unique]=(ref,source if _file_id(source) else '')
                            d['file_id']=unique
                keys = list(_incoming_files(event['message']))
                if keys:
                    with wire.lock:
                        for key in keys:
                            slot = event['group_id'],key
                            wire.files.pop(slot,None)
                            wire.files[slot] = time.monotonic()+180
                            if key in refs:wire.references[slot]=refs[key]
                        while len(wire.files)>128:
                            expired=next(iter(wire.files))
                            wire.references.pop(expired,None)
                            del wire.files[expired]
                if getattr(self,'timeline',None):
                    try:self.timeline.capture(event)
                    except Exception:pass
                (self.on_message if deliver is None else deliver)(event)
            except Exception:
                self._status('consumer_error')

    def _read(self, wire):
        reader = bridge._Read(wire,self.halt)
        bridge._handshake(reader,self.port,self.path,self._access)
        if self.halt.is_set():
            return
        self._status('verifying')
        wire.deadline = time.monotonic()+LOGIN_TIMEOUT
        login = secrets.token_hex(16)
        wire.sendall(_frame(bridge._encode(dict(action='get_login_info',params={},echo=login))))
        deferred = []
        recalls = 0
        faces_due = time.monotonic()+3600
        refused, wrong_clock = [], False

        def event_time(packet):
            nonlocal wrong_clock
            value = packet.get('time')
            stamp = _event_time(value,wire.since,int(time.time()))
            if stamp is not None:
                refused.clear()
                if wrong_clock:
                    wrong_clock = False
                    self._status('connected')
            elif packet.get('post_type')=='message' and not wrong_clock and re.fullmatch(r'[0-9]{10}|[0-9]{13}',str(value)):
                # A backlog arrives at once, and a recall may be late. Refusing every message for a minute means the local clock is wrong.
                refused.append(time.monotonic())
                if len(refused) >= 5 and refused[-1]-refused[0] >= 60:
                    wrong_clock = True
                    self._status('clock_wrong')
            return stamp

        def friend_event(event):
            wire.direct_event = event
            try:
                self._incoming_friend(wire, event)
            except Exception:
                self._status('consumer_error')
            finally:
                wire.direct_event = None

        for packet in bridge._events(reader,envelope_limit=3*1024*1024):
            if self.halt.is_set():
                return
            if not wire.deadline and time.monotonic() >= faces_due:
                faces_due = time.monotonic()+3600
                self._refresh_qq_faces()
            if wire.deadline and time.monotonic() > wire.deadline:
                raise bridge.BridgeError('identity_unverified')
            if type(packet) is not dict:
                continue
            if 'self_id' in packet and str(packet['self_id']) != self.bot:
                # Before QQ has signed in there is no account yet: 0 or nothing is not somebody else's.
                raise bridge.BridgeError('identity_mismatch' if str(packet['self_id'] or 0) != '0' else 'identity_unverified')
            if 'echo' in packet:
                if 'post_type' in packet:
                    continue
                if wire.deadline and packet['echo'] == login:
                    data = packet.get('data')
                    if (packet.get('status') != 'ok' or type(packet.get('retcode')) is not int
                            or packet['retcode'] != 0 or type(data) is not dict or 'user_id' not in data):
                        raise bridge.BridgeError('identity_unverified')
                    if str(data['user_id']) != self.bot:
                        raise bridge.BridgeError('identity_mismatch' if str(data['user_id'] or 0) != '0' else 'identity_unverified')
                    wire.deadline = 0
                    self.generation += 1
                    self._current = wire
                    self._status('connected')
                    self._refresh_qq_faces()
                    # Capture in arrival order before releasing any work to the reply worker.
                    # A later recall in this batch must already be visible when a message is admitted.
                    ready = []
                    for event in deferred:
                        if event.get('post_type') == 'notice':
                            stamp = self._record_notice(wire, event)
                            if stamp is not None:
                                ready.append((event, stamp))
                        elif event.get('message_type') == 'private':
                            ready.append((event, None))
                        else:
                            self._incoming(event, deliver=lambda e: ready.append((e, None)))
                    for event, stamp in ready:
                        if not self.connected:
                            break
                        try:
                            if stamp is not None:self._notice_trigger(wire,event,stamp)
                            elif event.get('message_type') == 'private':friend_event(event)
                            else:self.on_message(event)
                        except Exception:self._status('consumer_error')
                    deferred.clear()
                    recalls = 0
                    if self.catchup:
                        try:self.catchup.start(wire)
                        except Exception:pass
                elif not wire.deadline:
                    with wire.lock:
                        req = wire.pending
                        if req and packet['echo'] == req.echo and not req.ready.is_set():
                            req.result = _ack(packet,req.room,self.bot)
                            req.ready.set()
                        for admin in (wire.admin,getattr(wire,'extension_pending',None),*list(wire.slow.values())):
                            if not admin or packet['echo']!=admin.echo or admin.ready.is_set():continue
                            if getattr(admin,'share',False):
                                admin.result=link_card.receipt(packet,admin.room,admin.peer,self.bot)
                            elif (packet.get('status')=='ok' and type(packet.get('retcode')) is int
                                    and packet['retcode']==0 and str(packet.get('self_id',self.bot))==self.bot):
                                if getattr(admin, 'lookup_mid', None) is not None:
                                    try:
                                        _relay_scope(packet, admin.room, admin.lookup_mid, peer=admin.peer, bot=self.bot)
                                        admin.result=(packet.get('data'),)
                                    except ValueError:
                                        admin.result=Rejected('relay')
                                elif (str(packet.get('group_id',admin.room))==admin.room if admin.room else
                                        'group_id' not in packet and str(packet.get('user_id',admin.peer))==admin.peer):
                                    admin.result=(packet.get('data'),)
                            elif _rejected(packet):
                                admin.result=Rejected('rejected')
                            admin.ready.set()
                        priv=wire.private_pending
                        if priv and packet['echo']==priv.echo and not priv.ready.is_set():
                            priv.result=_private_ack(packet,priv.room,self.bot)
                            priv.ready.set()
                        friend=getattr(wire,'friend_fetch',None)
                        if friend and packet['echo']==friend.echo and not friend.ready.is_set():
                            friend.result=packet
                            friend.ready.set()
                        thumb=wire.thumbnail
                        if thumb and packet['echo']==thumb.echo and not thumb.ready.is_set():
                            if (packet.get('status')=='ok' and type(packet.get('retcode')) is int
                                    and packet['retcode']==0 and str(packet.get('group_id',thumb.room))==thumb.room):
                                thumb.result=packet.get('data')
                            thumb.ready.set()
                        photo = wire.fetch
                        if photo and packet['echo'] == photo.echo and not photo.ready.is_set():
                            photo.result = _image(packet,photo.room,self.bot)
                            photo.ready.set()
                continue
            if packet.get('post_type')=='message_sent':
                if not wire.deadline and self._current is wire and self.connected:
                    for share in tuple(wire.shares):
                        if not share.ready.is_set() and (mid:=share.match(packet,self.bot)):
                            share.mid=mid
                            share.ready.set()
                continue
            wire.since = min(wire.since,int(time.time()))  # The local clock was ahead and has been set right.
            # A poke carries its words in `action`. In any other notice that field means a reply to a call.
            poke = packet.get('notice_type')=='notify' and packet.get('sub_type')=='poke'
            if packet.get('post_type')=='notice' and not any(k in packet for k in ('echo','retcode',*(() if poke else ('action',)))):
                if wire.deadline and packet.get('notice_type') in ('group_recall','friend_recall'):
                    # Recalls have their own bounded allowance, even when the message buffer is full.
                    if recalls >= bridge.MAX_PENDING:
                        raise bridge.BridgeError('overflow')
                    deferred.append(packet)
                    recalls += 1
                    continue
                if not wire.deadline and self._current is wire and self.connected:
                    stamp = self._record_notice(wire, packet)
                    if stamp is not None:
                        try:self._notice_trigger(wire,packet,stamp)
                        except Exception:self._status('consumer_error')
            if packet.get('post_type')=='notice' and packet.get('notice_type')=='group_ban':
                if (not wire.deadline and self._current is wire and self.moderator
                        and str(packet.get('self_id'))==self.bot and str(packet.get('group_id')) in self.rooms
                        and _event_time(packet.get('time'),wire.since,int(time.time())) is not None):
                    try:self.moderator.notice(packet,self.generation)
                    except Exception:self._status('notice_error')
                continue
            if packet.get('message_type')=='private':
                if (self.inbox and packet.get('post_type')=='message'
                        and packet.get('sub_type') in ('friend','other')):
                    stamp = event_time(packet)
                    if stamp is not None:
                        event = dict(packet, time=stamp)
                        if wire.deadline:
                            # Only existing contacts may enter before account verification.
                            if str(packet.get('user_id')) in self.inbox.contacts:
                                if len(deferred) - recalls < bridge.MAX_PENDING:
                                    deferred.append(event)
                                else:
                                    self._status('overflow')
                        elif self._current is wire:
                            friend_event(event)
                continue
            if (packet.get('sub_type') not in (None, 'normal')
                    or packet.get('anonymous') is not None
                    or 'action' in packet or 'retcode' in packet
                    or not _mid(packet.get('message_id'))):
                continue
            # A gateway may deliver a backlog after startup or reconnect.
            # Missing/broken timestamps must never become fresh triggers.
            stamp = event_time(packet)
            if stamp is None:
                continue
            packet['time'] = stamp
            event = bridge.normalize(packet,self.bot,self.rooms)
            if not event:
                continue
            sender=packet.get('sender') or {}
            display=sender.get('card') or sender.get('nickname')
            if isinstance(display,str) and display.strip():
                event['_display']=display[:80]
            if wire.deadline:
                if len(deferred) - recalls < bridge.MAX_PENDING:
                    deferred.append(event)
                else:
                    self._status('overflow')
            else:
                self._incoming(event)

    def run(self):
        if not self._runner.acquire(False):
            raise RuntimeError('already_running')
        delay = 1
        terminal = 'stopped'
        self._status('starting')
        try:
            while not self.halt.is_set():
                started, state = time.monotonic(), 'unreachable'
                try:
                    connect = self._connect or socket.create_connection
                    with connect(('127.0.0.1',self.port),timeout=2) as sock:
                        state = 'reconnecting'
                        sock.settimeout(.4)
                        wire = _Wire(sock,self.halt)
                        try:
                            with sock.dup() as wire.out:
                                wire.out.settimeout(WRITE_TIMEOUT)
                                try:
                                    self._read(wire)
                                finally:
                                    wire.drop()  # Before the copy closes. That would leave a waiting write holding the lock.
                        finally:
                            self._current = None
                            wire.drop()
                except bridge.BridgeError as error:
                    code = str(error)
                    if code in ('unauthorized','identity_mismatch'):
                        terminal = code
                        break
                    state = code
                except (OSError, EOFError):
                    pass
                if self.halt.is_set():
                    break
                if time.monotonic()-started >= 30:
                    delay = 1
                self._status(state)
                self.halt.wait(delay)
                delay = min(30,delay*2)
        finally:
            self._status(terminal)
            self._runner.release()
