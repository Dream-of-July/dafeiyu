"""Rules of the Windows service that hold without Windows: the broker channel and version choices."""
import base64
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, closing, contextmanager, nullcontext, redirect_stderr, redirect_stdout, suppress
import ctypes
import hashlib
from http.client import HTTPConnection, IncompleteRead
from http.server import BaseHTTPRequestHandler
import io
import json
import os
from pathlib import Path
from queue import Queue
import select
import shutil
import socket
import ssl
import struct
import subprocess
import sys
import tempfile
import threading
import time
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch
from urllib.parse import urlsplit
import zipfile

from luo import avatars, events, liveconfig, preview_image, public_reader, qq_media, studio, tool_runtime
from platforms import native
from windows import desktop, lifecycle, media, package, relay, sandbox, socket_broker, supervisor, worker
from windows.browser import BrowserServer

SOURCES = Path(media.__file__).parent


class Client(socket_broker.SocketClient):
    """The worker's side. It closes at the end what a test only asked for."""

    def _open(self, *args):
        opened = super()._open(*args)
        self.opened.callback(opened[0].close)
        return opened


@contextmanager
def channel(routes={'qq': ('127.0.0.1', 1)}, **options):
    """Both sides in one process. Where sockets cannot be shared with a process, their descriptors stand in."""
    read_request, write_request = os.pipe()
    read_response, write_response = os.pipe()
    with (os.fdopen(read_request, 'rb') as requests, os.fdopen(read_response, 'rb') as received,
          os.fdopen(write_response, 'wb') as responses, ThreadPoolExecutor(8) as threads, ExitStack() as stack):
        if sys.platform != 'win32':
            stack.enter_context(patch.object(socket.socket, 'share', lambda peer, _: b'%d' % os.dup(peer.fileno()),
                                             create=True))
            stack.enter_context(patch.object(socket, 'fromshare', lambda data: socket.socket(fileno=int(data)),
                                             create=True))
        stack.enter_context(patch.object(relay, '_TICK', .05))
        if os.name == 'nt' and os.environ.get('DAFEIYU_TEST_PAIRS') == '1':
            # The containing test already gets its private streams from the real supervisor.
            stack.enter_context(patch.object(relay.Relays, '_place', return_value=None))
        relays = stack.enter_context(closing(relay.Relays()))
        with os.fdopen(write_request, 'wb') as sent, ExitStack() as opened:
            broker = threads.submit(socket_broker.serve_sockets, requests, responses, os.getpid(), routes, relays,
                                    **options)
            broker.add_done_callback(lambda _: responses.close())
            client = Client(sent, received)
            client.opened = opened
            yield client, threads
        broker.result(timeout=5)


class Listener(socket.socket):
    def __init__(self):
        super().__init__(socket.AF_INET, socket.SOCK_STREAM)
        self.bind(('127.0.0.1', 0))
        self.listen()

    def getsockopt(self, *option):
        # macOS does not answer this question.
        return 1 if option == (socket.SOL_SOCKET, socket.SO_ACCEPTCONN) else super().getsockopt(*option)


def connected():
    """Two ends of a real TCP connection."""
    with socket.create_server(('127.0.0.1', 0)) as listener:
        return socket.create_connection(listener.getsockname(), timeout=5), listener.accept()[0]


def read_all(peer):
    data = bytearray()
    while block := peer.recv(65536):
        data += block
    return bytes(data)


# On Windows these cases belong to the unrestricted native sandbox probes.
# Keep the same test classes in this module on the other platforms.
_HostCase = object if sys.platform == 'win32' else unittest.TestCase


class Relaying(_HostCase):
    """The supervisor's copies between a real TCP connection and the worker's end of a local pair."""

    def setUp(self):
        self.enterContext(patch.object(relay, '_TICK', .05))
        self.before = set(threading.enumerate())
        self.relays = self.enterContext(closing(relay.Relays()))
        self.threads = self.enterContext(ThreadPoolExecutor(4))

    def open(self, route=b'Q'):
        """The peer in the network and the socket that the worker gets."""
        peer, remote = connected()
        self.addCleanup(peer.close)
        worker = self.relays.open(route, remote)
        self.addCleanup(worker.close)
        worker.settimeout(5)
        return peer, worker

    def ended(self, others=0):
        until = time.monotonic() + 5
        while len(self.relays.live) > others and time.monotonic() < until:
            time.sleep(.01)
        return len(self.relays.live) == others

    def nothing_left(self):
        self.threads.shutdown()
        self.assertTrue(self.ended())
        self.assertEqual(set(threading.enumerate()) - self.before, set())

    def test_the_worker_gets_a_socket_without_network_addresses(self):
        _, worker = self.open()
        self.assertEqual(worker.family, 1)

    def test_both_directions_carry_much_at_the_same_time(self):
        peer, worker = self.open()
        down, up = os.urandom(5_000_000), os.urandom(4_000_000)
        sending = [self.threads.submit(end.sendall, data) for end, data in ((peer, down), (worker, up))]
        reading = self.threads.submit(read_all, peer)
        received = bytearray()
        while len(received) < len(down) and (block := worker.recv(65536)):
            received += block
        self.assertEqual(received, down)
        for one in sending:
            one.result(timeout=5)
        worker.close()
        self.assertEqual(reading.result(timeout=5), up)
        self.nothing_left()

    def test_the_worker_can_answer_after_the_peer_finished_sending(self):
        peer, worker = self.open()
        peer.sendall(b'question')
        peer.shutdown(socket.SHUT_WR)
        self.assertEqual(read_all(worker), b'question')
        time.sleep(.2)
        answer = os.urandom(3_000_000)
        reading = self.threads.submit(read_all, peer)
        worker.sendall(answer)
        worker.close()
        self.assertEqual(reading.result(timeout=5), answer)
        self.nothing_left()

    def test_what_the_worker_said_arrives_and_then_the_connection_closes(self):
        peer, worker = self.open()
        words = os.urandom(3_000_000)
        saying = self.threads.submit(lambda: (worker.sendall(words), worker.close()))
        time.sleep(.2)
        self.assertEqual(read_all(peer), words)
        saying.result(timeout=5)
        # The peer keeps its side open. The connection ends all the same.
        self.nothing_left()

    def test_a_reset_ends_both_ends(self):
        peer, worker = self.open()
        peer.sendall(b'half')
        self.assertEqual(worker.recv(100), b'half')
        linger = struct.pack('HH' if sys.platform == 'win32' else 'ii', 1, 0)
        peer.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, linger)
        peer.close()
        with suppress(ConnectionError):
            self.assertEqual(worker.recv(100), b'')
        self.assertTrue(self.ended())
        with self.assertRaises(OSError) as refused:
            for _ in range(100):
                worker.sendall(b'x' * 65536)
        self.assertNotIsInstance(refused.exception, TimeoutError)
        self.nothing_left()

    def test_a_slow_reader_holds_the_sender_back(self):
        for turn in (False, True):
            with self.subTest(worker_reads=turn):
                peer, worker = self.open()
                sender, reader = (peer, worker) if turn else (worker, peer)
                sender.settimeout(.5)
                sent = 0
                with self.assertRaises(TimeoutError):
                    while sent < 256 * 1024 * 1024:
                        sent += sender.send(b'x' * 65536)
                self.assertLess(sent, 32 * 1024 * 1024)
                sender.close()
                reader.settimeout(5)
                self.assertEqual(len(read_all(reader)), sent)
                reader.close()
        self.nothing_left()

    def test_silence_ends_nothing_but_a_peer_that_takes_nothing_does_not_stay(self):
        self.enterContext(patch.object(relay, '_STALLED', .2))
        peer, worker = self.open()
        time.sleep(.6)
        for sender, reader in ((peer, worker), (worker, peer)):
            sender.sendall(b'still here')
            self.assertEqual(reader.recv(100), b'still here')
        worker.settimeout(.1)
        with self.assertRaises(OSError):
            while True:
                worker.send(b'x' * 65536)
        worker.close()
        self.nothing_left()

    def test_stopping_ends_quiet_busy_and_stuck_connections(self):
        self.enterContext(patch.object(relay, '_LAST_WORDS', .3))
        quiet, busy, stuck = (self.open() for _ in range(3))

        def flood(end):
            end.settimeout(5)
            with suppress(OSError):
                while True:
                    end.sendall(b'x' * 65536)

        flooding = [self.threads.submit(flood, end) for end in (busy[0], stuck[0])]
        reading = self.threads.submit(lambda: [None for _ in iter(lambda: busy[1].recv(65536), b'')])
        time.sleep(.2)
        self.assertFalse(reading.done())
        started = time.monotonic()
        self.relays.close()
        self.assertLess(time.monotonic() - started, 3)
        self.assertEqual(self.relays.live, set())
        reading.result(timeout=5)
        for end in flooding:
            end.result(timeout=10)
        self.assertEqual(quiet[1].recv(1), b'')
        peer, remote = connected()
        with peer, self.assertRaises(OSError):
            self.relays.open(b'Q', remote)
        self.assertEqual(remote.fileno(), -1)
        self.nothing_left()

    def test_the_last_words_of_a_worker_that_ends_are_not_cut_off(self):
        peer, worker = self.open()
        words = os.urandom(2_000_000)
        worker.settimeout(None)
        self.threads.submit(lambda: (worker.sendall(words), worker.close()))
        reading = self.threads.submit(read_all, peer)
        self.relays.close()
        self.assertEqual(reading.result(timeout=5), words)
        self.nothing_left()

    def test_the_number_of_connections_stays_bounded(self):
        self.enterContext(patch.object(relay, '_MAX_LIVE', 1))
        peer, worker = self.open()
        second, remote = connected()
        with second, self.assertRaises(ConnectionError):
            self.relays.open(b'Q', remote)
        self.assertEqual(remote.fileno(), -1)
        self.open(b'M')  # Another route has places of its own.
        worker.close()
        self.assertTrue(self.ended(others=1))
        peer, worker = self.open()
        peer.sendall(b'again')
        self.assertEqual(worker.recv(100), b'again')


def winsock():
    """The calls of ws2_32 that Python lacks, on a system whose Python has them."""
    def call(name):
        def run(handle, address, _size):
            with socket.socket(fileno=os.dup(handle)) as peer:
                try:
                    if name == 'accept':
                        return peer.accept()[0].detach()
                    getattr(peer, name)(address._obj.path)
                    return 0
                except OSError as error:
                    ctypes.set_errno(error.errno)
                    return ctypes.c_size_t(-1).value if name == 'accept' else -1
        return run
    return NS(**{name: call(name) for name in ('bind', 'connect', 'accept')})


class LocalPairs(_HostCase):
    """How Windows makes a pair. The runner uses the real calls, other systems the same steps."""

    def setUp(self):
        self.enterContext(patch.object(relay, 'sys', NS(platform='win32')))
        if sys.platform != 'win32':
            for name, value in (('WinDLL', lambda *_, **__: winsock()), ('get_last_error', ctypes.get_errno),
                                ('WinError', lambda code: OSError(code, os.strerror(code)))):
                self.enterContext(patch.object(ctypes, name, value, create=True))
        place = os.environ['ProgramData'] if sys.platform == 'win32' else '/tmp'  # The usual one can be too long.
        try:
            self.temp, self.shared = (Path(self.enterContext(tempfile.TemporaryDirectory(dir=place))) for _ in range(2))
        except PermissionError:
            if sys.platform == 'win32':
                raise
            self.skipTest('her fence on macOS keeps programs out of /tmp')
        self.enterContext(patch.object(relay.tempfile, 'gettempdir', lambda: str(self.temp)))
        self.enterContext(patch.dict(os.environ, ProgramData=str(self.shared)))

    def works(self, relays):
        near, far = relays.pair()
        with near, far:
            self.assertEqual((near.family, far.family, far.get_inheritable()), (1, 1, False))
            for one, other in ((near, far), (far, near)):
                one.sendall(b'hello')
                self.assertEqual(other.recv(100), b'hello')
            near.shutdown(socket.SHUT_WR)
            self.assertEqual(far.recv(100), b'')
        self.assertEqual(list(relays.folder.iterdir()), [])

    def test_a_pair_needs_a_folder_only_for_a_moment(self):
        (self.temp / 'dafeiyu-link-left').mkdir()
        other = self.temp / 'dafeiyu-link-full'
        other.mkdir()
        (other / 'file').touch()
        with closing(relay.Relays()) as relays:
            self.assertEqual({path.name for path in self.temp.iterdir()}, {relays.folder.name, other.name})
            self.works(relays)
        self.assertEqual(list(self.temp.iterdir()), [other])

    def test_a_chinese_or_long_user_folder_is_no_problem(self):
        for name in ('小鱼', 'x' * 60):
            with self.subTest(name=name):
                folder = self.temp / name
                folder.mkdir()
                with patch.object(relay.tempfile, 'gettempdir', lambda: str(folder)), \
                        closing(relay.Relays()) as relays:
                    self.assertEqual(relays.folder.parent, self.shared)
                    self.works(relays)
        self.assertEqual(list(self.shared.iterdir()), [])

    def test_a_drive_that_cannot_hold_sockets_is_passed_over(self):
        real = relay._local_pair

        def pair(folder):
            if folder.parent == self.temp:
                raise OSError('no socket files here')
            return real(folder)

        with patch.object(relay, '_local_pair', pair), closing(relay.Relays()) as relays:
            self.assertEqual(relays.folder.parent, self.shared)
            self.works(relays)
        with patch.object(relay, '_local_pair', Mock(side_effect=OSError())), \
                self.assertRaisesRegex(OSError, '无法建立本地连接'):
            relay.Relays()
        self.assertEqual([*self.temp.iterdir(), *self.shared.iterdir()], [])

    def test_only_our_own_two_ends_make_a_pair(self):
        real = relay._api

        def api(dll, name, *types):
            call = real(dll, name, *types)

            def connect(handle, address, size):
                self.assertEqual(call(intruder.fileno(), address, size), 0)
                intruder.sendall(bytes(32))
                return call(handle, address, size)

            return connect if name == 'connect' else call

        with closing(relay.Relays()) as relays:
            with socket.socket(1, socket.SOCK_STREAM) as intruder, patch.object(relay, '_api', api), \
                    self.assertRaises(ConnectionError):
                relays.pair()
            self.works(relays)

    def test_an_end_that_does_not_know_our_token_is_refused(self):
        real, ours = relay._api, []
        with closing(relay.Relays()) as relays, ExitStack() as opened:
            stranger, taken = map(opened.enter_context, relays.pair())
            stranger.sendall(bytes(32))

            def api(dll, name, *types):
                call = real(dll, name, *types)

                def accept(*args):
                    ours.append(opened.enter_context(socket.socket(1, socket.SOCK_STREAM, 0, fileno=call(*args))))
                    return taken.detach()

                return accept if name == 'accept' else call

            with patch.object(relay, '_api', api), self.assertRaises(ConnectionError):
                relays.pair()
            self.assertEqual(len(ours), 1)

    def test_a_failed_step_leaves_nothing_behind(self):
        real = relay._api
        with closing(relay.Relays()) as relays:
            for broken, answer in (('bind', -1), ('connect', -1), ('accept', ctypes.c_size_t(-1).value)):
                def api(dll, name, *types):
                    return (lambda *_: answer) if name == broken else real(dll, name, *types)

                with self.subTest(broken=broken), patch.object(relay, '_api', api), self.assertRaises(OSError):
                    relays.pair()
                self.assertEqual(list(relays.folder.iterdir()), [])
            self.works(relays)


class TcpChannel(_HostCase):
    @contextmanager
    def watching(self, shared):
        real = socket.socket.share
        with patch.object(socket.socket, 'share', lambda peer, pid: shared.append(peer.family) or real(peer, pid)):
            yield

    def peer(self):
        near, far = connected()
        self.addCleanup(near.close)
        self.addCleanup(far.close)
        return far

    def test_every_socket_for_the_worker_is_a_local_one(self):
        peers = {}

        def dial(address):
            near, far = connected()
            self.addCleanup(near.close)
            peers[address] = near
            return far

        def accept():
            near, far = connected()
            self.addCleanup(near.close)
            peers['phone'] = near
            return far

        def decode(operation, peer):
            peer.sendall(peer.recv(100).upper())

        shared = []
        routes = {'qq': ('127.0.0.1', 1), 'model': ('model.test', 443)}
        with (Listener() as listener, patch.object(socket_broker, '_connect', dial),
              channel(routes, listener=listener, media=('media.test',), decode=decode,
                      phones=NS(accept=accept)) as (client, _), self.watching(shared)):
            for route, host, address in (('qq', '', routes['qq']), ('model', '', routes['model']),
                                         ('media', 'media.test', ('media.test', 443))):
                with self.subTest(route=route):
                    worker = client.connect(route, host)
                    peers[address].sendall(b'hello')
                    self.assertEqual(worker.recv(100), b'hello')
                    worker.sendall(b'answer')
                    self.assertEqual(peers[address].recv(100), b'answer')
            worker = client.connect('decode', 'still')
            worker.sendall(b'picture')
            self.assertEqual(worker.recv(100), b'PICTURE')
            with socket.create_connection(listener.getsockname(), timeout=5) as browser:
                worker, address = client.accept('workbench')
                self.assertEqual(address, browser.getsockname())
                browser.sendall(b'GET')
                self.assertEqual(worker.recv(100), b'GET')
            worker, address = client.accept('phone')
            self.assertEqual(address, peers['phone'].getsockname())
            self.assertEqual(shared, [1] * 6)

    def test_the_worker_can_use_its_socket_like_a_connection(self):
        with patch.object(socket_broker, '_connect', lambda _: self.peer()), channel() as (client, _):
            worker = client.connect('qq')
            worker.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)  # As http.client does.
            # Neither call exists for this family on Windows.
            with patch.object(socket.socket, 'getpeername', Mock(side_effect=OSError('bad family'))):
                self.assertEqual(worker.getpeername(), '')
                tls = ssl.create_default_context().wrap_socket(worker, server_hostname='a.test',
                                                               do_handshake_on_connect=False)
                self.addCleanup(tls.close)
                self.assertEqual(tls.getpeername(), '')
            for seconds in (3, None):
                tls.settimeout(seconds)
                self.assertGreaterEqual(tls.gettimeout(), 3)
            near, far = connected()
            with near, far, ssl.create_default_context().wrap_socket(
                    far, server_hostname='a.test', do_handshake_on_connect=False) as usual:
                self.assertEqual(usual.getpeername(), near.getsockname())
                usual.settimeout(None)
                self.assertIsNone(usual.gettimeout())

    def test_a_tls_connection_works_through_the_relay(self):
        def context(role):
            # A handshake that needs no certificate. The native tests verify a real host.
            made = ssl.SSLContext(role)
            made.check_hostname = False
            made.verify_mode = ssl.CERT_NONE
            made.maximum_version = ssl.TLSVersion.TLSv1_2
            made.set_ciphers('aNULL:@SECLEVEL=0')
            return made

        near, far = connected()
        data = os.urandom(2_000_000)

        def serve():
            with context(ssl.PROTOCOL_TLS_SERVER).wrap_socket(near, server_side=True) as peer:
                received = bytearray()
                while len(received) < len(data):
                    received += peer.recv(65536)
                peer.sendall(received[::-1])
                self.assertEqual(peer.recv(1), b'')

        with patch.object(socket_broker, '_connect', lambda _: far), channel() as (client, threads):
            serving = threads.submit(serve)
            with context(ssl.PROTOCOL_TLS_CLIENT).wrap_socket(client.connect('qq'), server_hostname='a.test') as peer:
                peer.settimeout(5)
                peer.sendall(data)
                received = bytearray()
                while len(received) < len(data):
                    received += peer.recv(65536)
                self.assertEqual(received, data[::-1])
            serving.result(timeout=5)

    def test_the_workbench_serves_browsers_that_the_supervisor_accepted(self):
        callers = []

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                callers.append(self.client_address)
                self.send_response(200)
                self.end_headers()
                self.wfile.write(self.path.encode('ascii') * 100_000)

            def log_message(self, *args):
                pass

        def page(path):
            with closing(HTTPConnection(*address, timeout=5)) as browser:
                browser.connect()
                own = browser.sock.getsockname()
                browser.request('GET', path)
                self.assertEqual(browser.getresponse().read(), path.encode('ascii') * 100_000)
                self.assertEqual(callers.pop(), own)

        with Listener() as listener, channel(listener=listener) as (client, threads):
            address = listener.getsockname()
            with BrowserServer(client, address[1], Handler) as server, ExitStack() as end:
                end.callback(server.stop.set)
                self.assertEqual(server.server_port, address[1])
                for _ in range(2):  # Studio serves early, stops, and serves again.
                    serving = threads.submit(server.serve_forever, .05)
                    page('/a')
                    server.shutdown()
                    serving.result(timeout=5)
                late = threads.submit(page, '/late')
                time.sleep(.2)
                self.assertFalse(late.done())
                serving = threads.submit(server.serve_forever, .05)
                late.result(timeout=5)
                server.shutdown()
                serving.result(timeout=5)
                server.shutdown()  # Before it serves, as a stop during the start would.
                threads.submit(server.serve_forever, .05).result(timeout=5)

    def test_an_answer_arrives_although_the_request_was_not_read(self):
        with Listener() as listener, channel(listener=listener) as (client, _):
            for _ in range(20):
                with socket.create_connection(listener.getsockname(), timeout=5) as browser:
                    browser.sendall(b'POST and a body')
                    worker, _ = client.accept('workbench')
                    self.assertEqual(worker.recv(4), b'POST')
                    worker.sendall(b'refused')
                    worker.shutdown(socket.SHUT_WR)  # As the server classes end a request.
                    worker.close()
                    self.assertEqual(read_all(browser), b'refused')

    def test_a_crowd_at_the_phone_port_does_not_keep_the_chat_offline(self):
        self.enterContext(patch.object(relay, '_MAX_LIVE', 2))
        with patch.object(socket_broker, '_connect', lambda _: self.peer()), \
                channel(phones=NS(accept=self.peer)) as (client, _):
            for _ in range(2):
                client.accept('phone')
            with self.assertRaises(ConnectionError):
                client.accept('phone')
            client.connect('qq')

    def test_the_worker_gets_an_answer_when_no_thread_can_start(self):
        start = threading.Thread.start

        def refuse(thread):
            if isinstance(getattr(thread._target, '__self__', None), relay._Link):
                raise RuntimeError("can't start new thread")
            start(thread)

        with patch.object(socket_broker, '_connect', lambda _: self.peer()), channel() as (client, _):
            with patch.object(threading.Thread, 'start', refuse), client._request(b'Q', timeout=5) as (_, answer):
                self.assertEqual(answer, b'')
            client.connect('qq')

    def test_a_worker_of_an_older_release_gets_no_network_socket(self):
        with Listener() as listener, channel(listener=listener) as (client, _), \
                client._request(b'W', timeout=5) as (_, answer):  # It took the listener itself.
            self.assertEqual(answer, b'')

    def test_two_downloads_from_one_host_do_not_exclude_each_other(self):
        both = threading.Barrier(2, timeout=5)

        def dial(address):
            both.wait()
            return self.peer()

        with patch.object(socket_broker, '_connect', dial), channel(media=('media.test',)) as (client, threads):
            loads = [threads.submit(client.connect, 'media', 'media.test') for _ in range(2)]
            self.assertTrue(all(load.result(timeout=5) for load in loads))
            with self.assertRaises(ConnectionError):
                client.connect('media', 'other.test')

    def test_pending_downloads_stay_bounded(self):
        go = threading.Event()

        def dial(address):
            go.wait(5)
            return self.peer()

        with patch.object(socket_broker, '_connect', dial), channel(media=('media.test',)) as (client, threads):
            with ThreadPoolExecutor(socket_broker._MAX_MEDIA) as extra:
                try:
                    loads = [extra.submit(client.connect, 'media', 'media.test')
                             for _ in range(socket_broker._MAX_MEDIA)]
                    until = time.monotonic() + 5
                    while client.number < len(loads) and time.monotonic() < until:
                        time.sleep(.01)
                    with self.assertRaises(ConnectionError):
                        client.connect('media', 'media.test')
                finally:
                    go.set()
                self.assertTrue(all(load.result(timeout=5) for load in loads))
            self.assertTrue(client.connect('media', 'media.test'))

    def test_model_calls_at_the_same_moment_all_connect(self):
        together = threading.Barrier(3, timeout=3)

        def dial(address):
            with suppress(threading.BrokenBarrierError):
                together.wait()
                return self.peer()
            raise ConnectionError()

        routes = {'model': ('127.0.0.1', 1)}
        with patch.object(socket_broker, '_connect', dial), channel(routes=routes) as (client, threads):
            calls = [threads.submit(client.connect, 'model') for _ in range(3)]
            self.assertTrue(all(call.result(timeout=5) for call in calls))


class Channel(unittest.TestCase):
    def decoding(self, decode, **limits):
        for name, value in limits.items():
            self.enterContext(patch.object(socket_broker, name, value))
        return self.enterContext(channel(decode=decode, media=('media.test',)))

    def test_pictures_wait_for_the_decoder_one_at_a_time(self):
        running, most, done = [], [], []

        def decode(operation, peer):
            running.append(operation)
            most.append(len(running))
            time.sleep(.05)
            running.remove(operation)
            done.append(operation)

        client, threads = self.decoding(decode)
        loads = [threads.submit(client.connect, 'decode', operation) for operation in ('grid', 'still', 'still')]
        self.assertTrue(all(load.result(timeout=5) for load in loads))
        until = time.monotonic() + 5
        while len(done) < 3 and time.monotonic() < until:
            time.sleep(.01)
        self.assertEqual((sorted(done), max(most)), (['grid', 'still', 'still'], 1))

    def test_a_decoder_that_stays_busy_is_refused_and_then_free_again(self):
        go = threading.Event()
        self.addCleanup(go.set)
        client, _ = self.decoding(lambda *_: go.wait(5), _DECODE_WAIT=.5)
        self.assertTrue(client.connect('decode', 'grid'))
        with self.assertRaises(ConnectionError):
            client.connect('decode', 'still')
        go.set()
        self.assertTrue(client.connect('decode', 'still'))

    def test_waiting_pictures_stay_bounded(self):
        go = threading.Event()
        self.addCleanup(go.set)
        client, threads = self.decoding(lambda *_: go.wait(5), _DECODE_WAIT=5, _MAX_DECODES=2)
        self.assertTrue(client.connect('decode', 'grid'))
        waiting = [threads.submit(client.connect, 'decode', 'still') for _ in range(2)]
        until = time.monotonic() + 5
        while client.number < 3 and time.monotonic() < until:
            time.sleep(.01)
        started = time.monotonic()
        with self.assertRaises(ConnectionError):
            client.connect('decode', 'still')
        self.assertLess(time.monotonic() - started, 2)
        go.set()
        self.assertTrue(all(load.result(timeout=5) for load in waiting))

    def test_slow_video_does_not_hold_the_picture_lane_or_queue_more_videos(self):
        go, started, picture = threading.Event(), threading.Event(), threading.Event()
        self.addCleanup(go.set)

        def decode(operation, peer, seconds=None):
            if operation in ('film', 'video'):
                self.assertGreater(seconds, 23)
                self.assertLessEqual(seconds, 24)
                started.set()
                go.wait(5)
            else:
                picture.set()

        client, threads = self.decoding(decode)
        try:
            self.assertTrue(client.connect('decode', 'film:24000'))
            self.assertTrue(started.wait(1))
            with self.assertRaises(ConnectionError):
                client.connect('decode', 'video:24000')
            call = threads.submit(client.connect, 'decode', 'still')
            self.assertTrue(call.result(timeout=1))
            self.assertTrue(picture.wait(1))
            for invalid in ('still:20000', 'film:24001', 'film:0', 'film:-1'):
                with self.assertRaises(ConnectionError):
                    client.connect('decode', invalid)
        finally:
            go.set()

    def test_a_broken_page_answers_at_once(self):
        def http(*request):
            raise IncompleteRead(b'')

        with channel(http=http) as (client, _):
            started = time.monotonic()
            with self.assertRaisesRegex(ConnectionError, 'refused'):
                client.fetch('page', 'https://page.test/', 5)
            self.assertLess(time.monotonic() - started, 3)

    def test_a_choice_reaches_the_supervisor_whole(self):
        fields = dict(rooms=[str(82000+i) for i in range(128)], aliases={str(82000+i): '群'*48 for i in range(128)})
        seen = []

        def choose(argument):
            seen.append(json.loads(argument) if argument else None)
            return len(seen) < 3

        with channel(choose=choose) as (client, _):
            client.choose(fields)
            client.choose()
            with self.assertRaises(OSError):
                client.choose(dict(owner='1'))
        self.assertEqual(seen, [fields, None, dict(owner='1')])
        with channel() as (client, _), self.assertRaises(OSError):
            client.choose()

    def test_a_feed_follows_the_owners_choice_not_the_chat_link_rules(self):
        seen = []

        def send(address, target, end, guard):
            seen.append((address.hostname, target))
            return 200, 'application/xml', b'<rss/>'

        links = 'https://www.reddit.com/r/python/.rss', 'https://feeds.example.com', 'https://a.example.com/rss?spm=1'
        with patch.object(public_reader, '_send', send):
            for link in links:
                self.assertEqual(supervisor.network_http('feed', link, 5)[0], 200)
        self.assertEqual(seen, [('www.reddit.com', '/r/python/.rss'), ('feeds.example.com', '/'),
                                ('a.example.com', '/rss?spm=1')])
        with patch.object(public_reader, '_send', send), self.assertRaises(ValueError):
            supervisor.network_http('feed', 'http://www.example.com/rss', 5)
        self.assertEqual(urlsplit(links[0]), events._url(links[0]))


class Life:
    """A worker that ends after some seconds with a code, or in which something happens then."""

    def __init__(self, test, seconds, end):
        self.test, self.until, self.end = test, test.now + seconds, end

    def wait(self, timeout):
        self.test.now += timeout
        if self.test.now >= self.until:
            if type(self.end) is int:
                return self.end
            if self.end == 'stop':
                self.test.stop()
            elif self.end == 'close':
                self.test.closed.set()
        elif self.end == 'hung':
            self.test.stop()
        raise subprocess.TimeoutExpired('worker', timeout)

    def restarting(self):
        return self.end == 'restart' and self.test.now >= self.until


class Silent:
    """A connection whose packets are dropped. It never becomes writable."""
    def __init__(self):
        if sys.platform == 'win32':  # There an unconnected socket is not writable, and a full one finds room again.
            self.peer = self.other = socket.socket()
            self.fileno = self.peer.fileno
            return
        self.peer, self.other = socket.socketpair()
        self.fileno = self.peer.fileno
        self.peer.setblocking(False)
        while select.select([], [self.peer], [], 0)[1]:
            with suppress(BlockingIOError):
                self.peer.send(bytes(65536))

    def settimeout(self, seconds):
        self.timeout = seconds

    def setblocking(self, flag):
        self.timeout = None if flag else 0

    def connect(self, _):
        if self.timeout == 0:
            raise BlockingIOError()
        time.sleep(self.timeout)
        raise TimeoutError()

    def close(self):
        self.peer.close()
        self.other.close()


class Addresses(unittest.TestCase):
    def dialed(self, *answers):
        """The addresses that the broker tries when the resolver gives these answers."""
        rows = [(socket.AF_INET6 if ':' in ip else socket.AF_INET, socket.SOCK_STREAM, 6, '',
                 (ip, 443, 0, 0) if ':' in ip else (ip, 443)) for ip in answers]
        tried = []

        def attempt(family, *_):
            return Mock(connect=lambda target: tried.append(target[0]) or self.fail_connection())

        with patch.object(socket_broker.socket, 'getaddrinfo', return_value=rows), \
                patch.object(socket_broker.socket, 'socket', attempt), suppress(ConnectionError):
            socket_broker._connect(('api.openai.com', 443))
        return tried

    @staticmethod
    def fail_connection():
        raise ConnectionRefusedError()

    def test_the_answers_of_a_proxy_and_of_nat64_are_used(self):
        self.assertEqual(self.dialed('198.18.0.23'), ['198.18.0.23'])
        self.assertEqual(self.dialed('198.19.255.254'), ['198.19.255.254'])
        self.assertEqual(self.dialed('64:ff9b::a29f:8cf5'), ['64:ff9b::a29f:8cf5'])
        # Some proxies add an address of their own network for IPv6.
        self.assertEqual(self.dialed('fc00::5', '198.18.0.23'), ['198.18.0.23'])

    def test_this_pc_and_the_home_network_are_never_dialed(self):
        for ip in ('127.0.0.1', '::1', '0.0.0.0', '10.0.0.1', '172.16.0.1', '192.168.1.1', '169.254.1.1',
                   '100.64.0.1', '224.0.0.1', 'fe80::1', 'fd00::1', 'fc00::5',
                   '::ffff:192.168.1.1', '::ffff:198.18.0.1', '64:ff9b::c0a8:101', '64:ff9b::7f00:1',
                   '64:ff9b::c612:1', '64:ff9b:1::a29f:8cf5'):
            with self.subTest(ip=ip):
                self.assertEqual(self.dialed(ip), [])
        self.assertEqual(self.dialed('192.168.1.1', '104.18.0.1'), ['104.18.0.1'])

    def test_pages_and_feeds_keep_the_strict_rule(self):
        row = (socket.AF_INET, socket.SOCK_STREAM, 6, '', ('198.18.0.23', 443))
        for operation in ('page', 'feed', 'browse'):
            with self.subTest(operation=operation), \
                    patch.object(socket.socket, 'connect', side_effect=AssertionError('dialed')), \
                    patch.object(socket, 'getaddrinfo', return_value=[row]), \
                    self.assertRaises((ValueError, OSError)):
                supervisor.network_http(operation, 'https://www.example.com/', 5)


class TcpAddresses(_HostCase):
    def test_silent_and_refused_addresses_hardly_delay_the_one_that_answers(self):
        server = socket.create_server(('127.0.0.1', 0))
        self.addCleanup(server.close)

        class Answering(socket.socket):
            def connect(self, _):
                super().connect(server.getsockname())

        attempts = [Silent(), Mock(connect=Mock(side_effect=ConnectionRefusedError)), Silent(), Answering()]
        names = '2606:4700::1', '2606:4700::2', '2606:4700::3', '104.18.0.1'
        rows = [(socket.AF_INET, socket.SOCK_STREAM, 6, '', (ip, 443)) for ip in names]
        started = time.monotonic()
        with patch.object(socket_broker.socket, 'getaddrinfo', return_value=rows), \
                patch.object(socket_broker.socket, 'socket', lambda *_: attempts.pop(0)):
            peer = socket_broker._connect(('auth.openai.com', 443))
        with peer:
            self.assertEqual((peer.getpeername(), peer.gettimeout()), (server.getsockname(), 3))
        self.assertLess(time.monotonic() - started, 2)

    def test_an_address_that_never_answers_ends_in_time(self):
        attempt = Silent()
        started = time.monotonic()
        row = (socket.AF_INET, socket.SOCK_STREAM, 6, '', ('104.18.0.1', 443))
        with patch.object(socket_broker.socket, 'getaddrinfo', return_value=[row]), \
                patch.object(socket_broker.socket, 'socket', lambda *_: attempt), \
                self.assertRaises(ConnectionError):
            socket_broker._connect(('auth.openai.com', 443), .4)
        self.assertLess(time.monotonic() - started, 2)
        self.assertEqual(attempt.fileno(), -1)

    def test_a_used_port_is_named_in_the_message(self):
        with socket.create_server(('127.0.0.1', 0)) as other:
            port = other.getsockname()[1]
            option = getattr(socket, 'SO_EXCLUSIVEADDRUSE', socket.SO_KEEPALIVE)
            with patch.object(socket_broker.socket, 'SO_EXCLUSIVEADDRUSE', option, create=True), \
                    self.assertRaisesRegex(OSError, f'端口 {port} .*占用.*保留') as refused:
                socket_broker.open_workbench(port)
        # A FailedStart would bring back an older version, which needs the same port.
        self.assertNotIsInstance(refused.exception, supervisor.FailedStart)


class Certificates(unittest.TestCase):
    def test_a_page_whose_root_windows_lacks_is_read_after_windows_fetched_it(self):
        for operation, value, host in (
            ('page', 'https://www.example.com/a', 'www.example.com'),
            ('feed', 'https://feeds.example.com/rss', 'feeds.example.com'),
            ('browse', 'https://www.example.org/', 'www.example.org'),
            ('search', ('wiki', 'space telescope'), 'zh.wikipedia.org'),
            ('search', ('cna', '台北'), 'www.cna.com.tw'),
        ):
            for trusted in (True, False):
                with self.subTest(operation=operation, value=value, trusted=trusted):
                    answers = [ssl.SSLCertVerificationError(), (200, 'text/html', b'')]
                    with patch.object(supervisor, '_network_http', Mock(side_effect=answers)), \
                            patch.object(supervisor, 'fetch_root', return_value=trusted) as root:
                        if trusted:
                            self.assertEqual(supervisor.network_http(operation, value, 5)[0], 200)
                        else:
                            with self.assertRaises(ssl.SSLCertVerificationError):
                                supervisor.network_http(operation, value, 5)
                    root.assert_called_once_with((host, 443), public_reader._public_ip)

    def test_the_hosts_of_the_chosen_model_are_prepared_while_the_service_runs(self):
        login = [('auth.openai.com', 443), ('api.openai.com', 443)]
        for lane, target, expected in (('subscription', ('127.0.0.1', 18766), login),
                                       ('anthropic', ('api.anthropic.com', 443), [('api.anthropic.com', 443)]),
                                       ('local', ('127.0.0.1', 11434), [])):
            asked, ended = Queue(), Queue()

            def keep(addresses, stopping):
                asked.put(list(addresses))
                ended.put(stopping.wait(5))

            @contextmanager
            def opened(*_, **__):
                yield Mock(**{'getsockname.return_value': ('127.0.0.1', 8000)})

            binding = dict(enabled=True, provider=dict(lane=lane))
            with self.subTest(lane=lane), tempfile.TemporaryDirectory() as root, \
                    patch.multiple(supervisor, keep_roots=keep, AppContainer=opened, open_workbench=opened,
                                   grant_read=Mock(),
                                   binding_routes=lambda _: {'model': target}), \
                    patch.object(supervisor.liveconfig, '_validate', return_value=(None, None)), \
                    patch.object(supervisor.gateway, 'serve', side_effect=KeyError('end')), \
                    patch.object(supervisor.native, 'open_file', side_effect=KeyError('end')), \
                    patch('windows.phone.Coordinator'), self.assertRaises((KeyError, OSError)), \
                    supervisor.workbench(Path(root), Mock(root=Path(root), profile='', binding=lambda: binding)):
                pass
            self.assertEqual(asked.get(timeout=5), expected + [(host, 443) for host in (*qq_media._FRIEND, *avatars.HOSTS)])
            self.assertTrue(ended.get(timeout=5))

    def test_fixed_hosts_are_prepared_and_a_failure_is_tried_again(self):
        first, second = ('api.openai.com', 443), ('auth.openai.com', 443)
        answers = {first: [True, True], second: [ConnectionError(), False, False, True, True]}
        asked, pauses = [], []

        def fetch(address):
            asked.append(address)
            answer = answers[address].pop(0)
            if isinstance(answer, Exception):
                raise answer
            return answer

        def wait(pause):
            pauses.append(pause)
            return len(pauses) == 6

        notes = io.StringIO()
        with patch.object(socket_broker, 'fetch_root', fetch), redirect_stderr(notes):
            socket_broker.keep_roots((first, second), Mock(wait=wait))
        self.assertEqual(asked, [first, second, second, second, second, first, second])
        self.assertEqual(pauses, [0, 5, 10, 20, 86400, 86400])
        self.assertEqual(notes.getvalue().count('auth.openai.com'), 1)
        self.assertNotIn('api.openai.com', notes.getvalue())


class Messages(unittest.TestCase):
    """What the owner reads when a start fails. None of these may bring back an older version."""

    def start(self, vault):
        installation = Mock(vault=lambda: vault)
        references = dict(return_value=('model.secret', 'snowluma.secret'))
        with patch.object(supervisor, 'binding_routes', return_value={'qq': ('127.0.0.1', 1)}), \
                patch.object(supervisor.liveconfig, '_validate', **references), \
                patch('windows.credentials.time.sleep'), \
                self.assertRaises(OSError) as refused, supervisor.workbench(Path('release'), installation):
            pass
        self.assertNotIsInstance(refused.exception, supervisor.FailedStart)
        return str(refused.exception)

    def test_a_key_that_windows_cannot_open_is_named(self):
        for error in (OSError('Windows could not unlock or protect the credential'), ValueError('damaged')):
            with self.subTest(error=error):
                self.assertRegex(self.start(Mock(**{'get.side_effect': error})), '模型密钥.*setup')
                answers = ['synthetic-model-key'] + [error] * 4
                self.assertRegex(self.start(Mock(**{'get.side_effect': answers})), 'OneBot 访问令牌.*setup')

    def test_a_missing_sandbox_is_explained_and_nothing_runs_without_it(self):
        dll = Mock(**{'CreateAppContainerProfile.return_value': 0x80070005 - 2**32})
        with patch.object(ctypes, 'WinDLL', Mock(return_value=dll), create=True), \
                patch.object(sandbox, 'sys', Mock(platform='win32')), \
                self.assertRaisesRegex(OSError, '隔离环境.*没有启动.*防火墙.*0x80070005') as refused, \
                sandbox.AppContainer('fixture'):
            self.fail('entered without a sandbox')
        self.assertNotIsInstance(refused.exception, supervisor.FailedStart)


class Versions(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.app = lifecycle.Installation(Path(folder.name) / 'app', create=True)
        self.started, self.pauses = [], []
        self.broken = {}
        self.lives = []
        self.now, self.closed, self.awake = 0, threading.Event(), []

        @contextmanager
        def workbench(folder, installation, **options):
            self.started.append(folder)
            if error := self.broken.get(folder):
                raise error
            try:
                yield Life(self, *(self.lives.pop(0) if self.lives else (1, 'stop'))), 'address'
            finally:
                self.started.append('closed')

        @contextmanager
        def closing():
            yield self.closed

        @contextmanager
        def awake():
            self.awake.append(True)
            yield
            self.awake.append(False)

        def sleep(seconds):
            self.now += seconds

        for owner, name, value in (
            (supervisor, 'workbench', workbench),
            (lifecycle.Installation, '_release', lambda app, reference: reference['version']),
            (lifecycle.Installation, '_bootstrap', lambda *_: None),
            (lifecycle.Installation, '_trial', lambda *_: None),
            (lifecycle, 'time', NS(monotonic=lambda: self.now, sleep=sleep)),
            (lifecycle.desktop, 'closing', closing),
            (lifecycle.desktop, 'awake', awake),
        ):
            change = patch.object(owner, name, value)
            change.start()
            self.addCleanup(change.stop)

    @staticmethod
    def release(version):
        return dict(version=version, manifest=version.replace('.', '')[:1] * 64)

    def start(self, browser=False):
        """Run the console program and return its code and what it said."""
        with redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()) as err, \
                patch.object(lifecycle.webbrowser, 'open') as opened:
            code = self.app.start(browser=browser)
        return code, out.getvalue(), err.getvalue(), opened.call_count

    def versions(self):
        return [entry for entry in self.started if entry != 'closed']

    def test_a_failed_upgrade_returns_to_the_older_version(self):
        old, new = self.release('1.0.0'), self.release('2.0.0')
        self.app._activate(new, old)
        self.broken['2.0.0'] = supervisor.FailedStart('synthetic')
        with redirect_stderr(io.StringIO()), self.app.running():
            self.assertEqual(self.app._state(), dict(active=old, previous=new))
        self.assertEqual(self.app.rollback(), '2.0.0')  # leads forward again

    def test_a_version_that_keeps_exiting_soon_after_an_upgrade_returns_to_the_older_one(self):
        old, new = self.release('1.0.0'), self.release('2.0.0')
        self.app._activate(new, old)
        self.lives = [(5, 1), (5, 1)]
        self.assertEqual(self.start()[0], 0)
        self.assertEqual(self.versions(), ['2.0.0', '2.0.0', '1.0.0'])
        self.assertEqual(self.app._state(), dict(active=old, previous=new))

    def test_a_version_that_ran_is_never_given_up(self):
        old, new = self.release('1.0.0'), self.release('2.0.0')
        self.app._activate(new, old)
        self.lives = [(31, 'stop')]
        self.assertEqual(self.start()[0], 0)
        self.broken['2.0.0'] = supervisor.FailedStart('synthetic')
        with self.assertRaises(supervisor.FailedStart):
            self.start()
        self.broken.clear()
        self.lives = [(5, 1), (5, 1), (5, 1)]
        self.assertEqual(self.start()[0], 0)
        self.assertEqual(set(self.versions()), {'2.0.0'})
        self.assertEqual(self.app._state(), dict(active=new, previous=old))

    def test_one_failed_start_is_tried_again_before_anything_else(self):
        self.app._activate(self.release('2.0.0'), self.release('1.0.0'))
        failed = []

        def release(app, reference):
            if not failed:
                failed.append(True)
                raise PermissionError('a scanner has the file')
            return reference['version']

        with patch.object(lifecycle.Installation, '_release', release), self.app.running():
            pass
        self.assertEqual(self.versions(), ['2.0.0'])

    def test_another_program_on_the_port_does_not_bring_back_an_older_version(self):
        new, old = self.release('2.0.0'), self.release('1.0.0')
        self.app._activate(new, old)
        self.broken['2.0.0'] = OSError('port')
        with self.assertRaisesRegex(OSError, 'port'):
            self.start()
        self.assertEqual(self.started, ['2.0.0'])
        self.assertEqual(self.app._state(), dict(active=new, previous=old))

    def test_a_busy_port_after_a_restart_is_waited_for_without_changing_the_version(self):
        new, old = self.release('2.0.0'), self.release('1.0.0')
        self.app._activate(new, old)
        self.lives = [(5, 'restart'), (5, 'stop')]
        busy = [OSError('port')]*3

        def rest(seconds, stopping):
            busy.pop()
            if not busy:
                self.broken.clear()
            return True

        close = Life.restarting
        def restarting(life):
            if close(life) and busy:
                self.broken['2.0.0'] = busy[-1]
            return close(life)

        with patch.object(Life, 'restarting', restarting), patch.object(lifecycle, 'rest', rest):
            self.assertEqual(self.start()[0], 0)
        self.assertEqual(self.versions(), ['2.0.0']*5)
        self.assertEqual(self.app._state(), dict(active=new, previous=old))

    def test_an_unexpected_exit_is_followed_by_a_new_start(self):
        self.app._activate(self.release('1.0.0'), None)
        runs = []
        self.lives = [(5, 17), (40, 0), (700, 0), (3, 'stop')]
        with patch.object(lifecycle, 'rest', lambda seconds, stopping: (
                runs.append(self.app.running_id.read_bytes()), self.pauses.append(seconds))):
            code, said, warned, opened = self.start(browser=True)
        self.assertEqual((code, opened, self.pauses), (0, 1, [2, 4, 2]))
        self.assertEqual(self.started, ['1.0.0', 'closed']*4)
        self.assertEqual(len(set(runs)), 1)  # a stop request reaches her between two lives too
        self.assertFalse(self.app.running_id.exists())
        self.assertIn('代码 17', warned)
        self.assertIn('代码 0', warned)
        self.assertEqual(self.awake, [True, False])
        self.assertIn('请保持此窗口打开', said)

    def test_a_stop_request_ends_the_pause_and_a_hung_worker(self):
        self.app._activate(self.release('1.0.0'), None)
        self.lives = [(5, 1), (5, 1), (10**6, 'hung')]
        pauses = []

        def rest(seconds, stopping):
            pauses.append(seconds)
            if len(pauses) == 1:
                return True
            self.stop()
            return actual(seconds, stopping)

        actual = lifecycle.rest
        with patch.object(lifecycle, 'rest', rest):
            self.assertEqual(self.start()[0], 0)
        self.assertEqual(len(self.versions()), 2)
        self.lives = [(10**6, 'hung')]
        self.assertEqual(self.start()[0], 0)
        self.assertLess(self.now, 100)

    def test_closing_the_window_ends_her_cleanly(self):
        self.app._activate(self.release('1.0.0'), None)
        self.lives = [(5, 'close')]
        self.assertEqual(self.start()[0], 0)
        self.assertEqual(self.started, ['1.0.0', 'closed'])
        self.assertFalse(self.app.running_id.exists())

    def test_a_restart_from_the_workbench_comes_at_once(self):
        self.app._activate(self.release('1.0.0'), None)
        self.lives = [(5, 'restart'), (5, 'stop')]
        code, _, warned, opened = self.start(browser=True)
        self.assertEqual((code, warned, opened), (0, '', 1))
        self.assertEqual(self.versions(), ['1.0.0']*2)
        self.assertLess(self.now, 15)

    def stop(self):
        self.app.stop_signal.write_bytes(self.app.running_id.read_bytes())

    def test_a_manual_rollback_is_not_undone_by_one_failed_start(self):
        old, new = self.release('1.0.0'), self.release('2.0.0')
        self.app._activate(new, old)
        self.assertEqual(self.app.rollback(), '1.0.0')
        self.broken['1.0.0'] = supervisor.FailedStart('synthetic')
        with self.assertRaises(supervisor.FailedStart), self.app.running():
            self.fail('a version the user left was started')
        self.broken.clear()
        self.lives = [(5, 1), (5, 1), (5, 1)]
        self.assertEqual(self.start()[0], 0)
        self.assertEqual(self.app._state(), dict(active=old, previous=new))
        self.assertEqual(set(self.versions()), {'1.0.0'})
        self.assertEqual(self.app.rollback(), '2.0.0')

    def test_a_stop_file_held_by_another_program_is_read_again(self):
        self.app.stop_signal.write_bytes(b'run')
        with patch.object(Path, 'read_bytes', side_effect=PermissionError):
            self.assertFalse(self.app._stop_requested(b'run'))
        self.assertTrue(self.app._stop_requested(b'run'))

    def test_an_interrupted_change_never_pairs_a_new_key_with_the_old_provider(self):
        binding = self.app.root / 'binding.json'
        binding.write_text(json.dumps(dict(enabled=True, provider='old')), 'utf-8')
        events_seen = []
        credential_dir = self.app.data/'credentials'
        native.private_mkdir(credential_dir, parents=True)
        model, qq = credential_dir/'model.dpapi', credential_dir/'qq.dpapi'
        from platforms.base import atomic_write as write_private
        write_private(native, model, b'old-model')
        write_private(native, qq, b'old-qq')
        old = binding.read_bytes()

        class Vault:
            def set(self, name, value):
                events_seen.append(json.loads(binding.read_bytes()))
                if name == 'qq':
                    raise OSError('synthetic interruption')
                write_private(native, model, b'new-model')

        with patch.object(supervisor, 'binding_routes', lambda doc: {}), \
                patch.object(self.app, 'vault', lambda create: Vault()), self.assertRaises(OSError):
            self.app.configure(dict(enabled=True, provider='new'), dict(model='synthetic', qq='synthetic'))
        self.assertEqual(events_seen, [dict(enabled=False)]*2)
        self.assertEqual(binding.read_bytes(), old)
        self.assertEqual((model.read_bytes(), qq.read_bytes()), (b'old-model', b'old-qq'))


    def test_a_restart_recovers_both_credentials_and_binding_after_a_crash(self):
        old = dict(enabled=True, provider='old')
        self.app._store(old)
        binding = self.app.root/'binding.json'
        folder = self.app.data/'credentials'
        native.private_mkdir(folder, parents=True)
        from platforms.base import atomic_write as write_private
        write_private(native, folder/'model.dpapi', b'old-model')
        original = binding.read_bytes()
        code = """
import os, sys
from pathlib import Path
from unittest.mock import patch
from platforms import native
from platforms.base import atomic_write
from windows import lifecycle, supervisor
if os.name == 'nt' and native.fenced():
    native.set_sandbox_roots(Path(sys.argv[1]).parent)  # As every sandboxed program does when it starts.
app = lifecycle.Installation(Path(sys.argv[1]))
class Vault:
    def set(self, name, value):
        atomic_write(native, app.data/'credentials'/(name + '.dpapi'), b'new-key')
        if name == 'qq':
            os._exit(73)
with patch.object(supervisor, 'binding_routes', lambda doc: {}), patch.object(app, 'vault', lambda **_: Vault()):
    app.configure(dict(enabled=True, provider='new'), dict(model='new-key', qq='new-key'))
"""
        child = subprocess.run([sys.executable, '-B', '-c', code, str(self.app.root)], check=False)
        self.assertEqual(child.returncode, 73)
        self.assertEqual(json.loads(binding.read_bytes()), dict(enabled=False))
        self.assertEqual((folder/'model.dpapi').read_bytes(), b'new-key')
        self.assertTrue((folder/'qq.dpapi').exists())
        restarted = lifecycle.Installation(self.app.root)
        with restarted._session(probe=True), patch.object(supervisor, 'binding_routes', lambda doc: {}):
            self.assertEqual(restarted.binding(), old)
        self.assertEqual(binding.read_bytes(), original)
        self.assertEqual((folder/'model.dpapi').read_bytes(), b'old-model')
        self.assertFalse((folder/'qq.dpapi').exists())


def bundle(folder, version, **changed):
    """A small synthetic release with a runtime."""
    files = {name: b'fixture' for name in package.REQUIRED} | {
        'runtime/python.exe': b'python', 'runtime/python312.zip': b'library', 'runtime/tzdb/Asia/Shanghai': b'zone',
        'runtime/node/node.exe': b'node', 'runtime/media/decode.exe': b'decoder',
        'windows/lifecycle.py': version.encode(), 'luo/liveconfig.py': b'luo',
    } | {name.replace('__', '/').replace('_dot_', '.'): data for name, data in changed.items()}
    path = folder / f'{version}.zip'
    with zipfile.ZipFile(path, 'x') as archive:
        archive.writestr(package.MANIFEST, json.dumps(
            dict(version=version, files={name: package.record(data) for name, data in files.items()})))
        for name, data in files.items():
            archive.writestr(name, data)
    return path, package.digest_file(path)


class Installing(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name).resolve()
        self.menu = self.folder / 'Roaming' / 'Microsoft/Windows/Start Menu/Programs'
        self.menu.mkdir(parents=True)
        self.enterContext(patch.dict(os.environ, SystemRoot='C:/Windows', APPDATA=str(self.folder / 'Roaming')))
        self.enterContext(patch.object(lifecycle.Installation, '_trial', lambda *_: None))
        self.links = self.enterContext(patch.object(lifecycle.desktop, 'shortcut', side_effect=self.link))
        self.app = lifecycle.Installation(self.folder / '小鱼' / 'app', create=True)

    @staticmethod
    def link(path, target, arguments, folder):
        path.write_bytes(arguments.encode('utf-16-le'))

    def install(self, version, *, upgrade=False, **changed):
        return self.app.install(*bundle(self.folder, version, **changed), upgrade=upgrade)

    def names(self, folder):
        return {entry.name for entry in (self.app.root / folder).iterdir()}

    def script(self):
        return (self.app.root / lifecycle.MANAGER).read_bytes().decode('utf-8')

    def test_updates_keep_two_versions_and_one_python(self):
        self.install('1.0.0')
        python, = (name for name in self.names('bootstrap') if name.startswith('python-'))
        self.assertEqual({entry.name for entry in (self.app.root / 'bootstrap' / python).iterdir()},
                         {'python.exe', 'python312.zip'})
        for leftover in ('releases/.stage-1', 'bootstrap/.manager-1', '.probe-1'):
            (self.app.root / leftover).mkdir()
        self.install('1.0.1', upgrade=True)
        self.install('1.0.2', upgrade=True)
        state = self.app._state()
        self.assertEqual((state['active']['version'], state['previous']['version']), ('1.0.2', '1.0.1'))
        self.assertEqual(self.names('releases'), {'1.0.2', '1.0.1'})
        self.assertEqual(self.names('bootstrap'), {python, state['active']['manifest']})
        self.assertFalse((self.app.root / '.probe-1').exists())
        self.assertEqual(self.app.rollback(), '1.0.1')
        self.assertEqual(self.names('bootstrap'), {python, state['previous']['manifest']})
        self.assertIn(f"bootstrap/{python}/python.exe", self.script())
        self.assertIn(f"bootstrap/{state['previous']['manifest']}/run.py", self.script())
        self.install('1.0.3', upgrade=True, runtime__python_dot_exe=b'newer python')
        self.assertNotIn(python, self.names('bootstrap'))

    def test_a_running_manager_is_not_removed(self):
        self.install('1.0.0')
        mine = self.app.root / 'bootstrap' / self.app._state()['active']['manifest'] / 'windows/lifecycle.py'
        with patch.object(lifecycle, '__file__', str(mine)):
            self.install('1.0.1', upgrade=True)
        self.assertTrue(mine.is_file())

    def test_files_held_by_a_scanner_do_not_end_an_installation(self):
        rename, replace, remove = Path.rename, os.replace, lifecycle.shutil.rmtree
        held = {}

        def busy(action):
            def attempt(source, *args, **options):
                held[str(source)] = held.get(str(source), 0) + 1
                if held[str(source)] == 1 and not options.get('ignore_errors'):
                    raise PermissionError(13, 'held')
                return action(source, *args, **options)
            return attempt

        with patch.object(Path, 'rename', busy(rename)):
            self.install('1.0.0')
            (self.app.releases / '1.0.0' / 'web/index.html').write_bytes(b'damaged')
            self.app.install(self.folder / '1.0.0.zip', package.digest_file(self.folder / '1.0.0.zip'))
        self.assertGreaterEqual(len(held), 4)
        self.assertEqual((self.app.releases / '1.0.0' / 'web/index.html').read_bytes(), b'fixture')
        with patch.object(lifecycle.shutil, 'rmtree', busy(remove)):
            self.app.uninstall()
        self.assertFalse(self.app.releases.exists())

    def test_a_link_that_cannot_be_created_does_not_end_an_installation(self):
        self.links.side_effect = OSError('synthetic')
        with redirect_stderr(io.StringIO()) as said:
            self.assertEqual(self.install('1.0.0'), '1.0.0')
        self.assertIn(str(self.app.root / lifecycle.MANAGER), said.getvalue())
        self.assertEqual(self.app._state()['active']['version'], '1.0.0')

    def test_links_start_her_and_the_start_menu_forgets_only_this_installation(self):
        self.install('1.0.0')
        self.assertEqual([call.args[0] for call in self.links.call_args_list],
                         [self.app.root / 'Dafeiyu.lnk', self.app.root / 'Uninstall-Dafeiyu.lnk',
                          self.menu / 'Dafeiyu.lnk'])
        first, _, menu = self.links.call_args_list
        self.assertEqual(first.args[1:], menu.args[1:])
        self.assertIn(f'"{self.app.root / lifecycle.MANAGER}" start', menu.args[2])
        # Windows keeps 259 characters. Without the rest, PowerShell only reports a missing bracket.
        self.assertLess(len(self.links.call_args_list[1].args[2]), 260)
        self.app.uninstall()
        self.assertFalse((self.menu / 'Dafeiyu.lnk').exists())
        self.install('1.0.1')
        self.link(self.menu / 'Dafeiyu.lnk', None, 'another installation', None)
        self.app.uninstall()
        self.assertTrue((self.menu / 'Dafeiyu.lnk').exists())

    def test_the_program_can_be_opened_after_an_installation_by_an_administrator(self):
        # mkdtemp admits only its creator. On Windows that is the group of administrators.
        with patch.object(tempfile, 'mkdtemp', side_effect=AssertionError):
            self.install('1.0.0')

    def test_an_older_release_gets_the_manager_it_was_built_with(self):
        self.install('1.0.0')
        self.install('1.0.1', upgrade=True, windows__desktop_dot_py=b'only in the newer release')
        self.assertEqual(self.app.rollback(), '1.0.0')
        manager = self.app.root / 'bootstrap' / self.app._state()['active']['manifest']
        self.assertEqual((manager / 'windows/lifecycle.py').read_bytes(), b'1.0.0')
        self.assertFalse((manager / 'windows/desktop.py').exists())
        self.assertEqual(self.app.rollback(), '1.0.1')
        with patch.object(self.app, '_place', side_effect=OSError('synthetic')), redirect_stderr(io.StringIO()):
            self.assertEqual(self.app.rollback(), '1.0.0')
        self.assertEqual(self.app._state()['active']['version'], '1.0.0')

    def test_a_manager_that_an_older_version_installed_brings_the_files_that_one_did_not_know(self):
        root = Path(lifecycle.__file__).parents[1]
        app = self.folder / 'older'
        release = app / 'releases' / '1.1.0'
        for folder in ('windows', 'platforms', 'luo'):
            (release / folder).mkdir(parents=True)
            for file in (root / folder).glob('*.py'):
                shutil.copyfile(file, release / folder / file.name)
        (release / 'release.json').write_bytes(b'synthetic manifest')
        (app / 'releases' / '.stage-left').mkdir()
        manager = app / 'bootstrap' / (hashlib.sha256(b'synthetic manifest').hexdigest() + '-0123456789ab')
        # What the manager of the first Windows builds copies, whatever the release contains.
        known = [f'windows/{name}.py' for name in ('lifecycle', 'package', 'credentials', 'sandbox', 'socket_broker',
                                                  'supervisor', 'gateway', 'media', 'phone')]
        known += ['platforms/__init__.py', 'platforms/windows.py', 'platforms/base.py', 'platforms/macos.py']
        for name in (*known, *(f'luo/{file.name}' for file in (release / 'luo').iterdir())):
            (manager / name).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(release / name, manager / name)
        (manager / 'run.py').write_bytes(lifecycle.ENTRY)
        for _ in range(2):
            done = subprocess.run([sys.executable, '-I', '-S', '-B', '-X', 'utf8', str(manager / 'run.py'), '--help'],
                                  capture_output=True, encoding='utf-8')
            self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual({file.name for file in (manager / 'windows').glob('*.py')},
                         {file.name for file in (root / 'windows').glob('*.py')})

    def test_a_damaged_manager_is_replaced_and_new_files_reach_the_disk_first(self):
        did, sync, write = [], os.fsync, lifecycle.atomic_write
        with patch.object(os, 'fsync', lambda fd: (did.append('sync'), sync(fd))), \
                patch.object(lifecycle, 'atomic_write', lambda path, data: (did.append(path.name), write(path, data))):
            self.install('1.0.0')
        manager = self.app.root / 'bootstrap' / self.app._state()['active']['manifest']
        written = did[:did.index(lifecycle.MANAGER)]
        self.assertEqual(written.count('sync'), sum(file.is_file() for file in (self.app.root / 'bootstrap').rglob('*')))
        (manager / 'windows/lifecycle.py').write_bytes(b'')
        self.app.install(self.folder / '1.0.0.zip', package.digest_file(self.folder / '1.0.0.zip'))
        self.assertFalse(manager.exists())
        self.assertIn(f'bootstrap/{manager.name}-', self.script())

    def test_nothing_follows_the_command_in_the_script_that_a_rollback_replaces(self):
        self.install('1.0.0')
        lines = self.script().split('\r\n')
        run = lines.index(':run')
        self.assertLess(max(i for i, line in enumerate(lines) if 'uninstall' in line), run)
        self.assertTrue(lines[run+1].endswith(
            'else if errorlevel 2 (exit /b 2) else if errorlevel 1 (exit /b 1) else if errorlevel 0 exit /b 0'), lines[run+1])
        self.assertEqual(lines[run+2], ':broken')  # where a negative code of a crash leads
        self.assertEqual([line for line in lines[run+2:] if 'python' in line], [])
        # Only an uninstallation that came to its end may remove the manager.
        remove = next(i for i, line in enumerate(lines) if 'uninstall --launcher-cleanup' in line)
        self.assertEqual(lines[remove-3:remove], [
            'if /i "%~1"=="--no-pause" if /i "%~2"=="uninstall" goto remove',
            'if /i not "%~1"=="uninstall" goto run', ':remove'])
        self.assertEqual(lines[remove+1:remove+4],
                         ['if errorlevel 3 goto broken', 'if not errorlevel 0 goto broken', 'if errorlevel 1 exit /b 1'])
        self.assertRegex(lines[remove+4], r'^for /l .*rd /s /q "%~dp0bootstrap"')  # A file may be held for a moment.

    def test_a_missing_picture_decoder_does_not_stop_her_but_a_changed_one_does(self):
        self.install('1.0.0')
        reference = self.app._state()['active']
        decoder = self.app.releases / '1.0.0' / 'runtime/media/decode.exe'
        decoder.unlink()
        self.app._release(reference)
        decoder.write_bytes(b'changed')
        with self.assertRaises(ValueError):
            self.app._release(reference)
        decoder.unlink()
        self.app.install(self.folder / '1.0.0.zip', package.digest_file(self.folder / '1.0.0.zip'))
        self.assertEqual(decoder.read_bytes(), b'decoder')
        (decoder.parents[1] / 'python.exe').unlink()
        with self.assertRaises(FileNotFoundError):
            self.app._release(reference)

    def test_a_moved_user_folder_keeps_its_sandbox(self):
        (self.folder / 'moved').mkdir()
        (self.folder / 'user').symlink_to(self.folder / 'moved', target_is_directory=True)
        before = lifecycle.Installation(self.folder / 'moved' / 'app', create=True)
        after = lifecycle.Installation(self.folder / 'user' / 'app')
        self.assertEqual(after.root, before.root)
        name = str(self.folder / 'user' / 'app').casefold()
        self.assertEqual(after.profile, hashlib.sha256(os.fsencode(name)).hexdigest()[:32])
        # The links must lead to the same sandbox, also when an update writes them again.
        self.app = after
        with redirect_stderr(io.StringIO()):
            self.install('1.0.0')
        given = self.folder / 'user' / 'app'
        for call in self.links.call_args_list:
            self.assertEqual(call.args[3], given)
        self.assertIn(f'"{given / lifecycle.MANAGER}" start', self.links.call_args_list[-1].args[2])
        after.uninstall()
        self.assertFalse((self.menu / 'Dafeiyu.lnk').exists())


class Choosing(unittest.TestCase):
    binding = dict(enabled=True, send=True, old_sender_stopped=True, owner='101', bot='900', rooms=['10', '11'],
                   aliases={'10': '甲'}, url='ws://127.0.0.1:3001', access=dict(file='snowluma.secret'),
                   provider=dict(lane='subscription', consent=True, model=liveconfig.MODELS['terra']))

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.app = lifecycle.Installation(Path(folder.name) / 'app', create=True)
        self.app._store(self.binding)

    def test_groups_and_owner_are_kept_for_the_next_start(self):
        chosen = dict(rooms=['11', '12'], aliases={'12': '乙'}, owner='102', owner_name='小满', owner_pronoun='他')
        self.app.choose(chosen)
        self.assertEqual(self.app.binding(), self.binding | chosen)
        self.app.choose(dict(rooms=['11'], owner='101'))
        kept = {name: value for name, value in self.binding.items() if name != 'aliases'}
        self.assertEqual(self.app.binding(), kept | dict(rooms=['11']))

    def test_the_sandbox_can_change_nothing_else(self):
        before = (self.app.root / 'binding.json').read_bytes()
        for bad in (dict(url='ws://127.0.0.1:9'), dict(self.binding), dict(rooms=['11'], owner='900'), dict(rooms=[]),
                    dict(rooms=['x'], owner='101'), ['rooms'], 'rooms', None):
            with self.subTest(bad=bad), self.assertRaises((ValueError, KeyError, TypeError)):
                self.app.choose(bad)
        self.assertEqual((self.app.root / 'binding.json').read_bytes(), before)

    def test_a_release_uses_its_own_model_names(self):
        for lane, own in (('terra', 'terra'), ('claude', 'claude'), ('subscription', 'terra')):
            provider = dict(lane=lane, consent=True, model='model-of-another-release')
            if lane != 'subscription':
                provider['key'] = dict(file='model.secret')
            self.app._store(self.binding | dict(provider=provider))
            self.assertEqual(self.app.binding()['provider']['model'], liveconfig.MODELS[own])
        local = dict(lane='local', consent=True, model='mine', base='http://127.0.0.1:1234/v1')
        self.app._store(self.binding | dict(provider=local))
        self.assertEqual(self.app.binding()['provider'], local)

    def test_a_worker_uses_its_own_model_name_with_the_manager_of_another_release(self):
        provider = dict(self.binding['provider'], model='model-of-another-release')
        payload = json.dumps([self.binding | dict(provider=provider), {}, {}, 8000]).encode()

        class Opened(Exception):
            pass

        start = Mock(side_effect=Opened)
        with (tempfile.TemporaryFile() as sent, tempfile.TemporaryFile() as responses, ExitStack() as stack):
            responses.write(len(payload).to_bytes(4, 'big') + payload)
            responses.seek(0)
            for owner, name, value in (
                (worker.Path, 'cwd', lambda: self.app.root), (worker, 'reset_tzpath', lambda _: None),
                (sys, 'path', list(sys.path)), (sys, 'stdin', NS(buffer=responses)), (sys, 'stdout', NS(buffer=sent)),
                (native, 'fenced', lambda: True), (native, 'set_sandbox_roots', lambda *_: None),
                (native, 'private_folders', lambda: None),
                (native, 'set_network_broker', lambda _: None), (native, 'enable_image_tools', lambda _: None),
                (studio, 'start', start),
            ):
                stack.enter_context(patch.object(owner, name, value, create=True))
            with self.assertRaises(Opened):
                worker.main()
        written = json.loads((self.app.root / 'live.json').read_bytes())
        self.assertEqual(written, self.binding)
        server = start.call_args.kwargs['listener']
        self.assertEqual((server.func, server.args[1]), (BrowserServer, 8000))


class Window(unittest.TestCase):
    def test_windows_waits_for_her_when_the_window_is_closed(self):
        handlers = []

        def register(handler, add):
            (handlers.append if add else handlers.remove)(handler)

        with (patch.object(desktop.C, 'WinDLL', Mock(), create=True),
              patch.object(desktop.C, 'WINFUNCTYPE', desktop.C.CFUNCTYPE, create=True),
              patch.object(desktop, '_api', lambda *_: register), ThreadPoolExecutor(1) as threads):
            with desktop.closing() as asked:
                handler, = handlers
                self.assertFalse(handler(0))  # Python turns Ctrl+C into KeyboardInterrupt
                self.assertFalse(asked.is_set())
                answer = threads.submit(handler, 2)
                self.assertTrue(asked.wait(2))
                time.sleep(.1)
                self.assertFalse(answer.done())  # Windows ends the process as soon as it returns.
            self.assertTrue(answer.result(1))
            handlers.clear()
            with desktop.closing():
                self.assertEqual(len(handlers), 1)
            self.assertEqual(handlers, [])


class Console(unittest.TestCase):
    """What a person sees and types in the window."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.app = lifecycle.Installation(Path(folder.name) / 'app', create=True)
        self.stored = {}
        vault = NS(set=self.stored.__setitem__)
        self.enterContext(patch.object(lifecycle.Installation, 'vault', lambda app, create: vault))
        self.interactive = self.enterContext(patch.object(lifecycle.desktop, 'interactive', return_value=True))
        self.enterContext(patch.object(lifecycle.sys, 'platform', 'win32'))

    def setup(self, *answers, secrets=(), clipboard=''):
        answers, secrets, self.asked = iter(answers), iter(secrets), []
        with (patch('builtins.input', lambda prompt: (self.asked.append(prompt), next(answers))[1]),
              patch.object(lifecycle, 'getpass', lambda prompt: next(secrets)),
              patch.object(lifecycle.desktop, 'clipboard', return_value=clipboard),
              redirect_stdout(io.StringIO()) as said):
            self.app.setup()
        self.assertEqual((list(answers), list(secrets)), ([], []))
        return said.getvalue()

    def test_a_wrong_answer_is_asked_again_at_once(self):
        said = self.setup('我', '101', '101', '900', '甲,10', '10，11', 'http://127.0.0.1:3001', 'ws://localhost:3001/',
                          '7', '3', 'localhost', 'http://localhost:1234/v1', 'my model', 'my-model', 'y',
                          secrets=['', ' synthetic-token '])
        doc = self.app.binding()
        self.assertEqual((doc['owner'], doc['bot'], doc['rooms'], doc['url']),
                         ('101', '900', ['10', '11'], 'ws://127.0.0.1:3001/'))
        self.assertEqual(doc['provider'], dict(lane='local', consent=True, model='my-model',
                                               base='http://127.0.0.1:1234/v1'))
        self.assertEqual(self.stored, dict(qq='synthetic-token'))
        self.assertEqual(said.count('请'), 8)  # the introduction and seven corrections
        for jargon in ('account', 'url', 'invalid', 'Error'):
            self.assertNotIn(jargon, said)

    def test_a_pasted_key_arrives_from_the_clipboard(self):
        said = self.setup('101', '900', '10', 'ws://127.0.0.1:3001', '1', 'y', clipboard='synthetic-key\r\n',
                          secrets=['', 'two words', '\x16', ''])
        self.assertEqual(self.stored, dict(model='synthetic-key'))
        self.assertIn('已收到 13 个字符', said)
        self.assertNotIn('synthetic-key', said)
        self.assertEqual(self.app.binding()['provider']['key'], dict(file='model.secret'))

    def test_every_kind_of_model_service_can_be_set_up(self):
        first = '101', '900', '10', 'ws://127.0.0.1:3001'
        self.setup(*first, '2', 'y', secrets=['synthetic-key', ''])
        self.assertEqual(self.app.binding()['provider']['lane'], 'claude')
        self.setup(*first, '4', '2', 'http://api.example.com', 'https://api.example.com/v1', 'model-x', 'y',
                   secrets=['synthetic-key', ''])
        self.assertEqual(self.app.binding()['provider']['style'], 'responses')
        self.setup(*first, '5', 'y', secrets=[''])
        self.assertEqual(self.app.binding()['provider']['lane'], 'subscription')

    def test_a_running_copy_is_noticed_before_the_first_question(self):
        with lifecycle.locked(self.app.runtime), self.assertRaisesRegex(OSError, '正在运行'):
            self.setup()
        self.assertEqual(self.asked, [])

    def command(self, *args, answer=''):
        with (redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()) as err,
              patch('builtins.input', side_effect=[answer]*2) as asked,
              patch.object(lifecycle.webbrowser, 'open') as opened):
            code = lifecycle.command_line(['--root', str(self.app.root), *args])
        return code, out.getvalue() + err.getvalue(), asked.call_count, opened.call_count

    def test_results_and_errors_stay_on_the_screen(self):
        with patch.object(lifecycle.Installation, 'install', return_value='1.0.0'):
            code, said, waits, _ = self.command('install', 'x.zip', '--sha256', 'x')
            self.assertEqual((code, waits), (0, 1))
            self.assertIn('已安装版本 1.0.0', said)
            self.assertEqual(self.command('--no-pause', 'install', 'x.zip', '--sha256', 'x')[2], 0)
        code, said, waits, _ = self.command('rollback')
        self.assertEqual((code, waits), (1, 1))
        self.assertIn('回退没有完成：没有可以恢复的旧版本', said)
        self.interactive.return_value = False
        self.assertEqual(self.command('rollback')[2], 0)
        self.assertEqual(self.command('status')[::2], (0, 0))

    def test_uninstalling_asks_once(self):
        with patch.object(lifecycle.Installation, 'uninstall') as uninstall:
            self.assertEqual(self.command('uninstall')[0::2], (1, 1))
            uninstall.assert_not_called()
            code, said, asked, _ = self.command('uninstall', answer='y')
            self.assertEqual((code, asked), (0, 1))
            self.assertIn(f'聊天数据、设置和凭据保留在 {self.app.root}', said)
            self.interactive.return_value = False
            self.assertEqual(self.command('uninstall')[::2], (0, 0))
            self.assertEqual(uninstall.call_count, 2)
            self.interactive.return_value = True
            with patch.object(lifecycle, 'run', side_effect=KeyboardInterrupt):
                self.assertEqual(self.command('uninstall')[0], 1)  # The script removes the manager after 0.
                self.assertEqual(self.command('start')[0], 0)

    def test_opening_her_twice_shows_the_page(self):
        health = dict(app='ALuo', fenced=True)
        self.enterContext(patch.object(supervisor, '_fetch', lambda port, path: (200, json.dumps(health))))
        self.app._store(Choosing.binding)
        with patch.object(lifecycle.desktop, 'awake', nullcontext), \
                patch.object(lifecycle.desktop, 'closing', lambda: nullcontext(threading.Event())), \
                lifecycle.locked(self.app.runtime):
            self.assertEqual(self.command('start'), (0, '', 0, 1))
            health['app'] = 'another program'
            code, said, _, opened = self.command('start')
        self.assertEqual((code, opened), (1, 0))
        self.assertIn('启动没有完成：大肥鱼正在运行', said)


class Readiness(unittest.TestCase):
    def ready(self, answer, **options):
        """Run the check on a clock of its own and return the seconds it took."""
        now = [0]

        def wait(timeout):
            now[0] += timeout
            raise subprocess.TimeoutExpired('worker', timeout)

        def fetch(port, path):
            return answer(now[0], path)

        clock = NS(monotonic=lambda: now[0], sleep=lambda seconds: now.__setitem__(0, now[0] + seconds))
        with patch.object(supervisor, 'time', clock), patch.object(supervisor, '_fetch', fetch):
            try:
                supervisor._ready(1, wait, offline=False, **options)
            except supervisor.SlowStart:
                return 'slow', now[0]
        return 'ready', now[0]

    def test_a_slow_start_gets_its_time(self):
        def working(until):
            def answer(now, path):
                if path == '/':
                    return 200, b'<script src="/app.js">'
                return 200, json.dumps(dict(starting=True) if now < until else dict(app='ALuo', fenced=True)).encode()
            return answer

        def silent(now, path):
            raise ConnectionRefusedError

        self.assertEqual(self.ready(working(90))[0], 'ready')
        result, seconds = self.ready(working(10**6))
        self.assertEqual((result, round(seconds)), ('slow', 120))
        result, seconds = self.ready(silent)
        self.assertEqual((result, round(seconds)), ('slow', 40))
        self.assertLess(self.ready(silent, stopping=lambda: True)[1], 1)

    def test_a_gateway_that_does_not_start_is_tried_again_beside_her(self):
        tries, opened, waited = [], threading.Event(), []

        @contextmanager
        def gateway():
            tries.append(True)
            if len(tries) < 3:
                raise (OSError, KeyError)[len(tries) - 1]('synthetic')
            opened.set()
            yield

        class Event(threading.Event):
            def wait(self, timeout=None):
                if timeout == 60:
                    waited.append(timeout)
                    return super().wait(.01)
                return super().wait(timeout)

        with patch.object(supervisor.threading, 'Event', Event), redirect_stderr(io.StringIO()) as said, \
                supervisor.keep_open(gateway):
            self.assertTrue(opened.wait(5))
        self.assertEqual((len(tries), waited), (3, [60, 60]))
        self.assertEqual(said.getvalue().count('订阅网关没有启动'), 1)

    def test_a_gateway_that_takes_long_does_not_hold_back_a_stop(self):
        ready = threading.Event()

        @contextmanager
        def gateway():
            ready.wait(5)
            yield

        with self.assertRaises(supervisor.SlowStart), \
                supervisor.keep_open(gateway, stopping=lambda: ready.set() or True):
            self.fail('the worker was started after a stop')


class Limits(unittest.TestCase):
    def job(self, **options):
        """The limits as they are handed to Windows."""
        kernel = Mock()
        with patch.object(ctypes, 'WinDLL', Mock(return_value=kernel), create=True), \
                tool_runtime._windows_job(7, **options):
            limits = kernel.SetInformationJobObject.call_args.args[2]._obj
        basic = limits.BasicLimitInformation
        seconds = basic.PerProcessUserTimeLimit / 10**7 if basic.LimitFlags & 2 else None
        return seconds, limits.ProcessMemoryLimit >> 20, basic.ActiveProcessLimit, bool(basic.LimitFlags & 0x2000)

    def test_the_decoder_has_its_own_limits_and_small_tools_keep_theirs(self):
        started = []

        @contextmanager
        def start(container, executable, args, *, directory, stdio=None, **limits):
            started.append(self.job(kill_on_close=True, **limits))
            yield 1, lambda timeout: started.append(timeout) or 0

        with tempfile.TemporaryDirectory() as folder, patch.object(sandbox.AppContainer, 'start', start):
            container = object.__new__(sandbox.AppContainer)
            media.convert(container, Path(folder) / 'decode.exe', 'still', b'II*\0' + bytes(64))
            container.run(Path(folder) / 'tool.exe', [], directory=folder)
        self.assertEqual(started, [(None, 1024, 1, True), 8, (2, 96, 1, True), 10])
        self.assertEqual(self.job(), (2, 96, 1, False))
        self.assertEqual(self.job(service=True), (None, 512, 1, False))

    def test_a_clip_that_the_chat_accepts_is_decoded(self):
        container = Mock(**{'run.return_value': 1})
        clip = b'\0\0\0\x18ftypisom' + bytes(48 * 1024 * 1024 - 12)
        media.convert(container, Path('decode.exe'), 'video', clip)
        container.run.assert_called_once()
        media.convert(container, Path('decode.exe'), 'video', clip + b'\0')
        container.run.assert_called_once()
        source = SOURCES / 'media.cpp'
        if source.exists():
            self.assertTrue(f'MaxInput = {media.INPUT_LIMIT >> 20} * 1024 * 1024' in source.read_text('utf-8'))


def compiler():
    # Without the developer tools /usr/bin/clang++ only opens a dialog that offers to install them.
    if sys.platform == 'win32' or sys.platform == 'darwin' and subprocess.run(
            ['/usr/bin/xcode-select', '-p'], capture_output=True).returncode:
        return None
    return shutil.which('clang++') or shutil.which('c++')


@unittest.skipUnless((SOURCES / 'picture.h').exists(), 'an installed release has no C++ sources')
@unittest.skipUnless(compiler(), 'needs a C++ compiler; on Windows test_windows_install runs the whole decoder')
class Decoder(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.folder = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.folder.cleanup)
        source = Path(cls.folder.name) / 'probe.cpp'
        source.write_text(r'''
#include <cstdio>
#include <cstdlib>
#include <string>
#include "picture.h"
int main(int, char** argv) {
    if (std::string(argv[1]) == "upright") {
        std::vector<uint8_t> pixels(std::string(argv[6]).size() / 2);
        for (size_t i = 0; i < pixels.size(); ++i) pixels[i] = uint8_t(std::stoi(std::string(argv[6]).substr(i * 2, 2), nullptr, 16));
        for (uint8_t value : upright(pixels, atoi(argv[2]), atoi(argv[3]), atoi(argv[4]), atoi(argv[5]))) printf("%02x", value);
        return 0;
    }
    // Frames of 30 a second after a key frame at 0; two reads bring no picture.
    std::vector<int64_t> frames;
    for (int i = 0; i < atoi(argv[2]); ++i) frames.push_back(i * 333'333);
    const int budget = atoi(argv[4]);
    int reads = 0;
    const int64_t* seen = read_on<const int64_t*>(atoll(argv[3]), [&](const int64_t*& sample, int64_t& time) {
        const int at = reads++ - 2;
        if (at >= 0 && at < int(frames.size())) time = *(sample = &frames[at]);
        return at >= int(frames.size());
    }, [&] { return reads >= budget; });
    printf("%d %d", seen ? int(seen - frames.data()) : -1, reads);
}
''', 'utf-8')
        cls.program = Path(cls.folder.name) / 'probe'
        subprocess.run([compiler(), '-std=c++17', '-Wall', '-Wextra', '-Werror', '-I', str(Path(media.__file__).parent),
                        str(source), '-o', str(cls.program)], check=True)

    def probe(self, *args):
        return subprocess.run([self.program, *map(str, args)], check=True, capture_output=True, text=True).stdout

    def test_a_photo_is_turned_the_way_its_tag_says(self):
        # EXIF: the side of the upright picture where the first stored row and the first stored column belong.
        sides = {1: 'top left', 2: 'top right', 3: 'bottom right', 4: 'bottom left',
                 5: 'left top', 6: 'right top', 7: 'right bottom', 8: 'left bottom', 0: 'top left', 9: 'top left'}
        width, height = 3, 2
        stored = [[bytes([row, column, 7]) for column in range(width)] for row in range(height)]
        for orientation, side in sides.items():
            across = height if orientation in (5, 6, 7, 8) else width
            down = width + height - across
            place = {}
            for row in range(height):
                for column in range(width):
                    spot = {}
                    for name, at in zip(side.split(), (row, column)):
                        spot['y' if name in ('top', 'bottom') else 'x'] = (
                            at if name in ('top', 'left') else (down if name == 'bottom' else across) - 1 - at)
                    place[spot['y'], spot['x']] = stored[row][column]
            expected = b''.join(place[y, x] for y in range(down) for x in range(across))
            got = self.probe('upright', width, height, 3, orientation, b''.join(map(b''.join, stored)).hex())
            self.assertEqual(got, expected.hex(), orientation)

    def test_what_is_transparent_shows_white(self):
        # Premultiplied BGRA: nothing, black writing, its soft edge, and a solid colour.
        got = self.probe('upright', 2, 2, 4, 1, '00000000' '000000ff' '00000080' '102030ff')
        self.assertEqual(got, 'ffffff' '000000' '7f7f7f' '102030')

    def test_a_far_key_frame_does_not_stop_short_of_the_wanted_moment(self):
        self.assertEqual(self.probe('read', 250, 204 * 333_333, 10_000), '204 207')
        self.assertEqual(self.probe('read', 100, 204 * 333_333, 10_000), '99 103')  # The clip ends before it.
        self.assertEqual(self.probe('read', 250, 204 * 333_333, 50), '47 50')  # Out of time.
        self.assertEqual(self.probe('read', 250, 204 * 333_333, 1), '0 3')  # Even then one picture.


class Pictures(unittest.TestCase):
    def test_a_moving_gif_without_a_still_goes_out_as_its_first_picture(self):
        for table in (0, 0x81):  # The colours of the first picture, for all pictures or for itself.
            colours = bytes(range(12))
            frame = (b'!\xf9\x04\x04\x0a\0\0\0,' + bytes(4) + b'\x01\0\x01\0' + bytes([table])
                     + (colours if table else b'') + b'\x02\x02\x4c\x01\0')
            head = (b'GIF89a\x01\0\x01\0' + bytes([0 if table else 0x81, 0, 0]) + (b'' if table else colours)
                    + b'!\xff\x0bNETSCAPE2.0\x03\x01\0\0\0')
            moving = head + frame * 3 + b';'
            for data, sent in ((moving, head + frame + b';'), (head + frame + b';',) * 2, (head[:20], head[:20])):
                uri = 'data:image/gif;base64,' + base64.b64encode(data).decode()
                with patch.object(preview_image, 'preview', return_value=b''), \
                        patch.object(preview_image, 'grid', return_value=b''):
                    self.assertEqual(base64.b64decode(preview_image.model_image(uri).partition(',')[2]), sent)

    def test_without_image_tools_no_folder_is_created(self):
        clip = b'\0\0\0\x18ftypisom' + bytes(64)
        with patch.object(preview_image.native, 'IMAGE_TOOLS', False), \
                patch.object(preview_image.tempfile, 'TemporaryDirectory', side_effect=AssertionError):
            self.assertEqual(preview_image.film(clip), [])
            self.assertEqual(preview_image.preview(b'\0\0\0\x18ftypheic' + bytes(64)), b'')
            self.assertEqual(preview_image.grid(b'GIF89a' + bytes(64)), b'')


if __name__ == '__main__':
    unittest.main()
