"""First binding in a managed Mac workbench. One instance per Studio."""
from contextlib import contextmanager
import os
from pathlib import Path
import secrets
import socket
import sys
import tempfile
import threading
import time

from platforms import native
from platforms.base import atomic_write
from . import bridge, chats, controls, liveconfig, onebot, outside, owner as owner_info
from .studio import Problem, check, raw

_DRAFT = 'setup.json'
_MODEL = {'step': 'model'}
_DEFAULT = 'ws://127.0.0.1:3001/'
_GATEWAY = 'http://127.0.0.1:18766/v1'
_TIMEOUT = 8
_CHANGED = '设置已变化，请重新连接。'
_ERRORS = {
    'unreachable': '连不上 OneBot，请检查程序是否已打开、端口是否正确。',
    'unauthorized': 'OneBot 口令不对，请检查后重试。',
    'wrong_type': '请打开 OneBot 的正向 WebSocket，使用能同时收发的地址。',
    'not_logged_in': 'QQ 还没登录，请先登录再试。',
    'timeout': 'OneBot 响应超时，请稍后重试。',
    'invalid_response': '读不懂 OneBot 返回的资料，请检查连接设置。',
    'too_large': 'OneBot 返回的名单太大，无法载入。',
    'draft': '无法读取首次设置，请检查文件和权限。',
}


class SetupError(Problem):
    def __init__(self, kind):
        self.kind = kind
        super().__init__(_ERRORS[kind], 409)

    def public(self):
        return dict(code=self.kind, message=self.reason)


def _address(url, token):
    try:
        port, path = bridge.parse_url(url)
        if port in (18765, 18766, 18767, 18768):
            raise ValueError
    except ValueError:
        raise Problem('请填写这台 Mac 上的地址，格式是 ws://127.0.0.1:端口/。') from None
    check(os.environ.get('ALUO_TUNNEL') != '1', '隧道模式请使用 Setup.command 完成设置。', 409)
    if path.rstrip('/').lower().endswith(('/api', '/event')):
        raise SetupError('wrong_type')
    check(not token or token not in path.lstrip('/'), '请勿在连接地址中填写口令。')
    return port, path


def _stamp(fd, name):
    try:
        return liveconfig._stamp(fd, name)
    except FileNotFoundError:
        return None


def _draft(fd):
    stamp = _stamp(fd, _DRAFT)
    if stamp is None:
        return {}, None
    doc = chats._read(fd, _DRAFT, 65536)
    if doc != _MODEL:
        if type(doc) is not dict or doc.keys() != {'url', 'token'}:
            raise ValueError
        bridge._token(doc['token'], optional=True)
        _address(doc['url'], doc['token'])
    if stamp != _stamp(fd, _DRAFT):
        raise ValueError
    return doc, stamp


class _Deadline:
    """bridge checks this even on a quiet socket or between fragmented frames."""
    def __init__(self, app):
        self.app = app
        self.end = time.monotonic() + _TIMEOUT
        self.sock = None

    def is_set(self):
        check(not self.app.stop.is_set() and not self.app.halt.is_set(), '服务已关闭', 409)
        left = self.end - time.monotonic()
        if left <= 0:
            raise SetupError('timeout')
        if self.sock is not None and left < .1:
            self.sock.settimeout(left)
        return False


def _query(sock, packets, deadline, action, bot=None):
    deadline.is_set()
    echo = secrets.token_hex(16)
    sock.sendall(onebot._frame(bridge._encode(dict(action=action, params={}, echo=echo))))
    for packet in packets:
        deadline.is_set()
        if type(packet) is not dict:
            raise SetupError('invalid_response')
        # Unsolicited events never enter a chat handler or the directory cache.
        if 'post_type' in packet or 'message_type' in packet or packet.get('echo') != echo:
            continue
        if (packet.get('status') != 'ok' or type(packet.get('retcode')) is not int
                or packet['retcode'] != 0):
            raise SetupError('not_logged_in' if bot is None else 'invalid_response')
        data = packet.get('data')
        if bot is None:
            if not isinstance(data, dict) or data.get('user_id') in (None, '', 0, '0'):
                raise SetupError('not_logged_in')
            bot = bridge._account(data['user_id'])
        if str(packet.get('self_id', bot)) != bot:
            raise SetupError('invalid_response')
        return data
    raise SetupError('wrong_type')


def _directory(rows, groups, bot, token):
    if type(rows) is not list:
        raise SetupError('invalid_response')
    if len(rows) > 5000:
        raise SetupError('too_large')
    result, ids, seen = [], {}, set()
    for row in rows:
        fields = ('group_name',) if groups else ('nickname', 'remark')
        if type(row) is not dict or any(row.get(k) is not None and type(row[k]) is not str for k in fields):
            raise ValueError
        uid = bridge._account(row.get('group_id' if groups else 'user_id'))
        if uid in seen:
            raise ValueError
        seen.add(uid)
        if groups:
            count = row.get('member_count', 0)
            if type(count) is not int or count < 0:
                raise ValueError
            name = onebot._directory_name(row.get('group_name'))
            result.append(dict(id=uid, name=name, members=count))
            ids[uid] = name
        else:
            if uid == bot:
                continue
            name = chats._name(row.get('remark')) or chats._name(row.get('nickname')) or '好友'
            opaque = secrets.token_hex(32)
            ids[opaque] = uid
            result.append(dict(id=opaque, name=name, tail=uid[-4:] if len(uid) > 4 else ''))
        if token and (token in name or uid == token or token == result[-1].get('tail')):
            raise ValueError
    return result, ids


def _probe(app, doc):
    token = doc['token']
    port, path = _address(doc['url'], token)
    deadline = _Deadline(app)
    try:
        deadline.is_set()
        with socket.create_connection(('127.0.0.1', port), timeout=min(2, _TIMEOUT)) as sock:
            deadline.sock = sock
            sock.settimeout(.1)
            deadline.is_set()
            reader = bridge._Read(sock, deadline)
            bridge._handshake(reader, port, path, token)
            packets = bridge._events(reader, envelope_limit=3 * 1024 * 1024)
            login = _query(sock, packets, deadline, 'get_login_info')
            bot = dict(id=bridge._account(login['user_id']), name=onebot._directory_name(login.get('nickname')))
            if ((login.get('nickname') is not None and type(login['nickname']) is not str)
                    or token and (token in bot['name'] or token == bot['id'])):
                raise ValueError
            friends, ids = _directory(_query(sock, packets, deadline, 'get_friend_list', bot['id']),
                                      False, bot['id'], token)
            groups, aliases = _directory(_query(sock, packets, deadline, 'get_group_list', bot['id']),
                                          True, bot['id'], token)
            deadline.is_set()
            return dict(bot=bot, friends=friends, groups=groups), ids, aliases
    except PermissionError:
        raise
    except TimeoutError:
        raise SetupError('timeout') from None
    except bridge.BridgeError as exc:
        kind = {'unauthorized': 'unauthorized', 'invalid_handshake': 'wrong_type', 'overflow': 'too_large'}
        raise SetupError(kind.get(str(exc), 'invalid_response')) from None
    except EOFError:
        raise SetupError('wrong_type') from None
    except OSError:
        raise SetupError('unreachable') from None
    except (ValueError, RecursionError, OverflowError):
        raise SetupError('invalid_response') from None


def _publish(home, fd, files, guard):
    """Keep rollback copies private and short-lived. Never replace live.json."""
    with tempfile.TemporaryDirectory(dir=home, prefix='.setup-') as folder:
        stage = Path(folder)
        for name, data in files.items():
            atomic_write(native, stage / name, data)
        undo = {}
        try:
            for name in files:
                guard(check_draft=name != 'live.json')
                target = home / name
                if name != 'live.json' and _stamp(fd, name):
                    backup = stage / (name + '.old')
                    os.link(target, backup, follow_symlinks=False)
                    os.replace(stage / name, target)
                    undo[target] = backup
                else:
                    os.link(stage / name, target)
                    undo[target] = None
                    (stage / name).unlink()  # Private readers require exactly one link.
        except BaseException:
            for target, backup in reversed(undo.items()):
                if backup is None:
                    target.unlink()
                else:
                    os.replace(backup, target)
            raise


class Onboarding:
    def __init__(self, app):
        self.app = app
        self.lock = app.__dict__.setdefault('_onboarding_lock', threading.Lock())
        self.error = None
        self._forget()

    def _forget(self):
        self.bot = self.stamp = None
        self.ids, self.aliases = {}, {}

    def _managed(self):
        a = self.app
        return (sys.platform == 'darwin' and outside.enabled() and getattr(a, 'native_runtime', None) is None
                and getattr(a, 'edition', None) is None and not a.stop.is_set() and not a.halt.is_set())

    def _missing(self, fd):
        check(self._managed() and self.app.wiring == 'missing' and not getattr(self.app, 'plan', None)
              and _stamp(fd, 'live.json') is None, _CHANGED, 409)

    @contextmanager
    def _operation(self, *, model=False):
        check(self._managed(), '当前无法进行首次设置。', 403)
        check(self.lock.acquire(False), '正在处理另一个设置请求，请稍后重试。', 409)
        try:
            with liveconfig._directory(self.app.home) as (fd, _):
                if model:
                    check(self._pending(fd), _CHANGED, 409)
                else:
                    self._missing(fd)
                yield fd
        except SetupError as exc:
            self.error = exc.public()
            raise
        except (OSError, ValueError, TypeError, KeyError, RecursionError, OverflowError):
            raise Problem('无法读写首次设置，请检查文件和权限。', 409) from None
        finally:
            self.lock.release()

    def _pending(self, fd):
        a = self.app
        return (self._managed() and a.wiring == 'ready' and getattr(a, 'plan', None)
                and _draft(fd)[0] == _MODEL and liveconfig.exists_unchanged(a.home, a.plan))

    def _model_ready(self, status):
        a = self.app
        if getattr(a, 'without_node', False):
            return bool(controls.api_profiles.paid_route(a.home, a.controls))
        return (status and status.get('available') and
                (status.get('selected') in ('api', 'subscription')
                 or not status.get('selected') and status.get('subscription')))

    def state(self):
        a = self.app
        if a.wiring == 'missing':
            if getattr(a, 'native_runtime', None) is not None:
                return dict(step='elsewhere', platform='Windows')
            if getattr(a, 'edition', None) is not None:
                return dict(step='elsewhere', platform=a.edition[0])
        if not self._managed() or a.wiring not in ('missing', 'ready'):
            return None
        with self.lock:
            try:
                with liveconfig._directory(a.home) as (fd, _):
                    if a.wiring == 'ready':
                        if not self._pending(fd):
                            return None
                        status = a.links.status() if getattr(a, 'links', None) else None
                        if self._model_ready(status):
                            if self._pending(fd):
                                native.unlink(_DRAFT, parent=fd)
                            return None
                        return dict(step='model', url=a.plan['url'], saved_token=False,
                                    bot=dict(id=a.plan['bot'], name=''), error=None)
                    self._missing(fd)
                    doc, stamp = _draft(fd)
                    if self.stamp != stamp:
                        self._forget()
                    return dict(step='people' if doc.get('url') and not self.error else 'qq',
                                url=doc.get('url', _DEFAULT), saved_token=bool(doc.get('token')),
                                bot=dict(self.bot) if self.bot else None, error=self.error)
            except (OSError, ValueError, Problem, RecursionError):
                if a.wiring != 'missing' or os.path.lexists(a.home / 'live.json'):
                    return None
                return dict(step='qq', url=_DEFAULT, saved_token=False, bot=None, error=SetupError('draft').public())

    def connect(self, url, token):
        with self._operation() as fd:
            self._forget()
            self.error = None
            check(type(url) is str)
            url = url.strip() or _DEFAULT
            if url.startswith('ws://localhost:'):
                url = 'ws://127.0.0.1:' + url[len('ws://localhost:'):]
            try:
                bridge._token(token, optional=True)
            except ValueError:
                raise SetupError('unauthorized') from None
            _address(url, token)
            stamp = _stamp(fd, _DRAFT)
            def guard():
                self._missing(fd)
                check(_stamp(fd, _DRAFT) == stamp, _CHANGED, 409)
            atomic_write(native, _DRAFT, raw(dict(url=url, token=token)), parent=fd, before_replace=guard)
            return self._read(fd, restart=True)

    def probe(self):
        with self._operation() as fd:
            return self._read(fd, restart=False)

    def _read(self, fd, restart):
        self._forget()
        self.error = None
        doc, stamp = _draft(fd)
        check('url' in doc, '请先填写 OneBot 地址。', 409)
        try:
            result, ids, aliases = _probe(self.app, doc)
        except PermissionError:
            self._missing(fd)
            check(_stamp(fd, _DRAFT) == stamp, _CHANGED, 409)
            if restart:
                return self._restart()
            raise SetupError('unreachable') from None
        self._missing(fd)
        check(_stamp(fd, _DRAFT) == stamp, _CHANGED, 409)
        self.bot, self.stamp = dict(result['bot']), stamp
        self.ids, self.aliases = ids, aliases
        return result

    def _restart(self):
        try:
            outside.call('restart')
        except (OSError, ValueError, RuntimeError):
            raise Problem('设置已保存，请手动重新启动工作台。', 409) from None
        return dict(restarting=True)

    def save(self, owner, name, pronoun, groups, sole):
        with self._operation() as fd:
            doc, stamp = _draft(fd)
            check(self.bot and self.stamp == stamp, _CHANGED, 409)
            check(sole is True, '请先确认这个 QQ 号没有其他机器人在运行。')
            check(type(owner) is str and type(name) is str and type(pronoun) is str)
            check(type(groups) is list and 1 <= len(groups) <= liveconfig.MAX_ROOMS
                  and all(type(g) is str and g in self.aliases for g in groups)
                  and len(set(groups)) == len(groups), f'请选择 1 到 {liveconfig.MAX_ROOMS} 个群。')
            try:
                uid = bridge._account(self.ids.get(owner, owner.strip()))
                name = name.strip() or owner_info.DEFAULT_NAME
                pronoun = pronoun.strip() or owner_info.DEFAULT_PRONOUN
                owner_info.validate(name, pronoun)
            except ValueError:
                raise Problem('请检查主人的 QQ 号、称呼和代词。') from None
            check(uid != self.bot['id'], '主人和她不能用同一个 QQ 号。')
            key = secrets.token_urlsafe(32)
            check(key != doc['token'], '请重试。', 409)
            provider = dict(lane='local', base=_GATEWAY, model=liveconfig.MODELS['terra'],
                            consent=True, key={'file': 'model.secret'})
            live = dict(enabled=True, send=True, old_sender_stopped=True, bot=self.bot['id'], owner=uid,
                        owner_name=name, owner_pronoun=pronoun, rooms=groups, url=doc['url'], provider=provider,
                        aliases={g:self.aliases[g] for g in groups if self.aliases[g]})
            files = {'model.secret': key.encode('ascii')}
            if doc['token']:
                live['access'] = {'file': 'snowluma.secret'}
                files['snowluma.secret'] = doc['token'].encode('ascii')
            liveconfig._validate(live)
            def guard(*, check_draft=True):
                self._missing(fd)
                if check_draft:
                    check(_stamp(fd, _DRAFT) == stamp, _CHANGED, 409)
                else:
                    check(_draft(fd)[0] == _MODEL, _CHANGED, 409)
            # The short publication must finish before Studio releases runtime.lock on shutdown.
            with self.app.mutex:
                guard()
                # controls.load can also migrate hearing.json. Only the main file belongs here.
                options = (controls.validate(chats._read(fd, 'controls.json', 8388608))
                           if _stamp(fd, 'controls.json') else controls.DEFAULTS)
                if options['route'] != 'subscription':
                    options = {k:v for k,v in options.items() if k not in controls.APART}
                    files['controls.json'] = raw(dict(options, route='subscription'))
                files[_DRAFT] = raw(_MODEL)
                files['live.json'] = raw(live)
                try:
                    _publish(self.app.home, fd, files, guard)
                except OSError:
                    # Linking and undoing a backup changes ctime even on a complete rollback.
                    restored, current = _draft(fd)
                    if restored == doc and current and current[:2] == stamp[:2]:
                        self.stamp = current
                    raise
                self._forget()
            return self._restart()

    def finish(self):
        with self._operation(model=True) as fd:
            native.unlink(_DRAFT, parent=fd)
            return dict(finished=True)

    def reset(self):
        with self._operation() as fd:
            if _stamp(fd, _DRAFT):
                native.unlink(_DRAFT, parent=fd)
            self._forget()
            self.error = None
            return dict(step='qq')
