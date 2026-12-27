"""Studio-side Windows workspace and one private supervisor stream per run."""
from contextlib import contextmanager, suppress
import json
import os
import re
import select
import socket
import threading
import time

from platforms import native
from platforms.base import atomic_write
from . import workspace as tree
from .workshop_wire import receive, send, packet, unpack


@contextmanager
def checked(rel):
    from luo.workshop import WorkshopError
    try:
        yield
    except (ValueError, OSError) as error:
        raise WorkshopError(f'workspace {rel}: {error}') from None


class WindowsFiles:
    @staticmethod
    def _parts(rel):
        from luo.workshop import WorkshopError
        if not isinstance(rel, str) or rel.startswith(('/', '~')):
            raise WorkshopError('invalid path')
        with checked(rel):
            return [tree.component(p) for p in rel.split('/') if p not in ('', '.')]

    def _open_dir_and_close(self, parts, *, create=False):
        with checked(parts), tree.parent(self.workspace, parts, create):
            pass

    def _exists(self, rel):
        parts = self._parts(rel)
        try:
            with tree.parent(self.workspace, parts[:-1]):
                self.workspace.joinpath(*parts).lstat()
            return True
        except (ValueError, OSError):
            return False

    def _read_bytes(self, rel, *, limit=512 << 10, internal=False, single_link=False):
        from luo.workshop import WorkshopError
        parts = self._parts(rel)
        if not parts or not internal and parts[0].casefold() == '.git':
            raise WorkshopError('invalid path')
        with checked(rel):
            return tree.read(self.workspace, parts, limit)

    def _write_bytes(self, rel, data, *, internal=False):
        from luo.workshop import MAX_FILE_BYTES, PROTECTED, WorkshopError
        parts = self._parts(rel)
        if not parts or not internal and (parts[0].casefold() in PROTECTED or len(data) > MAX_FILE_BYTES):
            raise WorkshopError('protected path or excessive file size')
        with self._lock, checked(rel), tree.parent(self.workspace, parts[:-1], True) as parent:
            atomic_write(native, parts[-1], data, parent=parent)

    def list_files(self, sub=''):
        from luo.workshop import MAX_LISTED_FILES
        parts = tuple(self._parts(sub))
        found = []
        with checked(sub):
            for rel, size in tree.entries(self.workspace, parts, skip=lambda p: (
                    p[-1].casefold() in ('.git', '__pycache__') or p == ('state', 'tmp'))):
                if size is not None:
                    found.append(dict(path='/'.join(rel), size=size))
                    if len(found) >= MAX_LISTED_FILES:
                        break
        return sorted(found, key=lambda item: item['path'])

    def _data_names(self, folder):
        if not self._exists(folder):
            return []
        with checked(folder), tree.parent(self.workspace, self._parts(folder)):
            return sorted(os.listdir(self.workspace / folder))

    def drop_data(self, kind, name, filename):
        folder = self._data_dir(kind, name)
        self._check_data_filename(filename)
        rel = f'{folder}/{filename}'
        with self._lock, checked(rel), tree.parent(self.workspace, self._parts(folder)) as directory:
            self._read_data(rel)
            native.unlink(tree.component(filename), parent=directory)
        return dict(ok=True, path=rel)

    def _spawn(self, job, *, timeout, services=None, stdin='', hard_timeout=False, guard=None):
        from luo.workshop import _RpcState, _Run
        channel = getattr(native.network_broker(), 'workshop_channel', None)
        if channel is None or guard is not None and not guard():
            return _Run(infra=True, problem='workshop unavailable')
        timeout = self.wall if timeout is None else float(timeout)
        with self._lock:
            self._refresh_runtime()
        started = time.monotonic()
        state = _RpcState(services=services or {})
        finished = threading.Event()
        answer = _Run(infra=True, problem='workshop channel closed')
        try:
            peer = channel()
        except (OSError, ValueError):
            return answer

        def pump():
            nonlocal answer
            try:
                send(peer, dict(job=job, stdin=stdin))
                while True:
                    msg = receive(peer)
                    if msg['op'] == 'call':
                        send(peer, self._answer_call(state, msg))
                    elif msg['op'] == 'commit':
                        send(peer, dict(op='commit'))
                    elif msg['op'] == 'result':
                        done = msg['done']
                        if done and len(json.dumps(done, ensure_ascii=False).encode()) > self.max_rpc_result_bytes + 1024:
                            done = dict(ok=False, error=f'result is larger than {self.max_rpc_result_bytes} bytes')
                        answer = _Run(exit=msg['exit'], stdout=msg['stdout'], stderr=msg['stderr'],
                                      done=done, problem=msg.get('problem', ''))
                        return
                    else:
                        return
            except (OSError, TypeError, ValueError, KeyError):
                pass
            finally:
                finished.set()

        with peer:
            peer.settimeout(920)
            threading.Thread(target=pump, daemon=True).start()
            try:
                while not finished.wait(.05):
                    now = time.monotonic()
                    with state.lock:
                        waiting = now - state.in_service_since if state.in_service_since else 0
                        grace = 0 if hard_timeout else min(self.service_wall, state.service_seconds + waiting)
                    if now - started - grace > timeout:
                        return _Run(timed_out=True, ms=int((now-started)*1000))
                    if guard is not None and not guard():
                        return _Run(infra=True, problem='listener cancelled')
                answer.ms = int((time.monotonic()-started)*1000)
                return answer
            finally:
                with suppress(OSError):
                    peer.shutdown(socket.SHUT_RDWR)


def file_request(action, source, folder, name, index, check):
    with os.fdopen(native.open_file(source), 'rb') as stream:
        data = stream.read((48 << 20)+1)
    check()
    with native.network_broker().workshop_channel('file') as peer:
        peer.settimeout(130)
        send(peer, dict(action=action, name=name, index=index))
        packet(peer, data, 48 << 20)
        end = time.monotonic()+130
        while not select.select([peer], [], [], .05)[0]:
            check()
            if time.monotonic() >= end:
                raise TimeoutError()
        meta = receive(peer, 24 << 20)
        remaining = 256 << 20
        with native.directory(folder) as directory:
            for item in meta['files']:
                if not (item == f'{index:04d}-1.jpg' if action == 'render' else re.fullmatch(r'[0-9]{4}\.txt', item)):
                    raise ValueError()
                check()
                body = unpack(peer, min(remaining, 16 << 20))
                remaining -= len(body)
                atomic_write(native, item, body, parent=directory)
            check()
            if action != 'render' and meta['reply'].get('ok'):
                atomic_write(native, 'manifest.json', json.dumps(meta['reply'], ensure_ascii=False).encode(),
                             parent=directory)
        return meta['reply']


class PatchClient:
    def __init__(self, client):
        self.client = client

    def enabled(self):
        return True

    def call(self, op, **fields):
        if op == 'rollback':
            fields.pop('owner_name', None)
        with self.client.workshop_channel('patch') as peer:
            peer.settimeout(1350)  # the whole suite, then the trial start
            send(peer, dict(op=op, **fields), 4096)
            return receive(peer, 65536)
