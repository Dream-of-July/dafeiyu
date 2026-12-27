"""Supervisor-side streams. Never hand a TCP socket or Studio's broker to a tool."""
import base64
from contextlib import ExitStack, closing, suppress
import os
from pathlib import Path
from queue import Empty, Queue
import select
import socket
import threading
import time

from . import workspace, workshop, workshop_job
from .file_service import Files
from .relay import Relays
from .workshop_wire import packet, receive, send, unpack

_SLOTS = threading.BoundedSemaphore(32)


def _relay(local, remote, stop):
    with local, remote:
        try:
            local.settimeout(2)
            remote.settimeout(2)
            left = 32 << 20
            end = time.monotonic()+60
            while left and not stop.is_set() and time.monotonic() < end:
                # Winsock select requires all sockets to have the same provider.
                for source in (local, remote):
                    if not left or not select.select([source], [], [], .01)[0]:
                        continue
                    block = source.recv(min(65536, left))
                    if not block:
                        return
                    left -= len(block)
                    (remote if source is local else local).sendall(block)
        except OSError:
            pass
        finally:
            _SLOTS.release()


def _dial(control, proxy, relays, pid, msg, stop):
    acquired = _SLOTS.acquire(False)
    with ExitStack() as opened:
        if acquired:
            opened.callback(_SLOTS.release)
            try:
                remote = opened.enter_context(proxy.dial(msg['host'], msg['port']))
                local, child = relays.pair()
                opened.enter_context(local)
                with child:
                    handle = child.share(pid)
                    send(control, base64.b64encode(handle).decode())
                    if receive(control, 64) != {'op': 'ack'}:
                        raise ValueError('bad relay acknowledgement')
                threading.Thread(target=_relay, args=(local, remote, stop), daemon=True).start()
                opened.pop_all()
                return
            except (ValueError, OSError, TypeError):
                pass
        send(control, None)


def _prepare(request, home, work):
    if type(request) is not dict or request.keys() != {'job', 'stdin'} or type(request['stdin']) is not str:
        raise ValueError()
    job = request['job']
    if type(job) is not dict or job.get('mode') not in ('tool', 'hook', 'tests', 'python'):
        raise ValueError()
    allowed = {'mode', 'path', 'memory_mb', 'sys_path', 'tests_dir', 'names', 'code', 'module',
               'input', 'context', 'data_files', 'ignore_result'}
    memory = job['memory_mb']
    if job.keys() - allowed or type(memory) is not int or not 0 <= memory <= 65536:
        raise ValueError()
    if job['mode'] in ('tool', 'hook') and 'path' not in job:
        raise ValueError()
    if 'path' in job:
        rel = Path(job['path']).relative_to(home)
        if not rel.parts:
            raise ValueError()
        job['path'] = str(work.joinpath(*(workspace.component(p) for p in rel.parts)))
    job['sys_path'] = [str(work/name) for name in ('tools', 'tests', '.runtime')]
    if job['mode'] == 'tests':
        job['tests_dir'] = str(work/'tests')
    return min(memory or 512, 512)


def _pipe(stack):
    read, write = os.pipe()
    return stack.enter_context(os.fdopen(read, 'rb', 0)), stack.enter_context(os.fdopen(write, 'wb', 0))


def run(release, home, studio, routes, cancelled):
    request = receive(studio)
    studio.settimeout(920)
    end = time.monotonic()+900
    stop = threading.Event()
    failed = threading.Event()
    done = None
    replies = Queue(maxsize=1)
    output = [bytearray(), bytearray()]
    proxy = workshop.Proxy(None, routes)

    def watch_studio():
        try:
            while not stop.is_set():
                replies.put_nowait(receive(studio))
        except Exception:
            failed.set()

    def reply(timeout):
        deadline = time.monotonic() + timeout
        while not (stop.is_set() or failed.is_set() or cancelled()):
            try:
                return replies.get(timeout=.1)
            except Empty:
                if time.monotonic() >= deadline:
                    raise TimeoutError() from None
        raise ConnectionError()

    def drain(stream, buffer):
        try:
            while block := stream.read(32768):
                buffer.extend(block)
                if sum(map(len, output)) > workshop.MAX_OUTPUT:
                    failed.set()
                    return
        except OSError:
            failed.set()

    def rpc():
        nonlocal done
        try:
            if receive(control, 64) != {'op': 'ready'}:
                raise ValueError()
            client.close()
            send(control, request)
            calls = dials = 0
            while True:
                try:
                    msg = receive(control)
                except ConnectionError:
                    return
                op = msg['op']
                if op == 'dial' and msg.keys() == {'op', 'host', 'port'} and dials < 40:
                    dials += 1
                    _dial(control, proxy, relays, pid, msg, stop)
                elif op == 'call' and calls < 40 and msg.get('service') in ('qq', 'recall', 'ask_model', 'look'):
                    calls += 1
                    send(studio, msg)
                    send(control, reply(310))
                elif op == 'done':
                    done = msg
                    return
                else:
                    raise ValueError()
        except Exception:
            failed.set()

    threading.Thread(target=watch_studio, daemon=True).start()
    with workshop_job.disposable(release, tool=True) as (container, python, work), ExitStack() as stack:
        memory = _prepare(request, home, work)
        before = workshop.stage(home, work)
        workspace.disk_check(work)
        if not (work/'.runtime/workshop_stub.py').is_file() or failed.is_set() or cancelled():
            raise ValueError()
        relays = stack.enter_context(closing(Relays()))
        control, client = map(stack.enter_context, relays.pair())
        control.settimeout(920)
        stdin, writer = _pipe(stack)
        stdout, out = _pipe(stack)
        stderr, err = _pipe(stack)
        args = ['-I', '-S', '-B', '-X', 'utf8', str(python.with_name('workshop_shim.py'))]
        try:
            with container.start(python, args, directory=work, memory=memory, service=True,
                                 stdio=(stdin, out, err)) as (pid, wait):
                stdin.close()
                out.close()
                err.close()
                writer.write(base64.b64encode(client.share(pid)) + b'\n')
                writer.close()
                threads = [threading.Thread(target=rpc, daemon=True)] + [
                    threading.Thread(target=drain, args=(src, buf), daemon=True)
                    for src, buf in zip((stdout, stderr), output)]
                for thread in threads:
                    thread.start()
                code = workshop_job.watch(wait, work, end, cancelled, failed)
            for thread in threads:
                thread.join(1)
            if failed.is_set() or any(thread.is_alive() for thread in threads) or cancelled():
                raise ValueError('incomplete workshop streams')
            if not code:
                if done is None and request['job']['mode'] != 'python':
                    raise ValueError('missing workshop result')
                # Require a live caller after the Job closes, before committing its delta.
                send(studio, dict(op='commit'))
                if reply(5) != {'op': 'commit'}:
                    raise ValueError()
                workshop.sync_back(work, home, before, lambda: failed.is_set() or cancelled())
            result = dict(op='result', exit=code, done=done if not code else None,
                          stdout=output[0].decode('utf8', 'replace'), stderr=output[1].decode('utf8', 'replace'))
        finally:
            stop.set()
            with suppress(OSError):
                control.shutdown(socket.SHUT_RDWR)
    send(studio, result)


class Service:
    def __init__(self, release, home, routes, patches=None):
        self.release, self.home, self.routes = release, home, routes
        self.patches = patches

    def serve(self, peer, action, cancelled):
        def disconnected():
            return cancelled() or bool(select.select([peer], [], [], 0)[0])

        peer.settimeout(10)
        if action == 'tool':
            run(self.release, self.home/'workshop', peer, self.routes, cancelled)
        elif action == 'file':
            meta = receive(peer, 8192)
            if type(meta) is not dict or meta.keys() != {'action', 'index', 'name'}:
                raise ValueError()
            data = unpack(peer, 48 << 20)
            reply, files = Files(self.release).request(data=data, cancelled=disconnected, **meta)
            send(peer, dict(reply=reply, files=list(files)), 24 << 20)
            for body in files.values():
                packet(peer, body, 16 << 20)
        elif action == 'patch' and self.patches is not None:
            request = receive(peer, 4096)
            send(peer, self.patches.command(request, disconnected))
        else:
            raise PermissionError()
