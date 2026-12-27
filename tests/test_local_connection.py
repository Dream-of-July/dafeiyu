"""One real loopback WebSocket and model HTTP round trip with synthetic data."""
import base64
from concurrent.futures import ThreadPoolExecutor
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
from queue import Queue
import socket
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from luo import engine, live, model, onebot

FIXTURE_PNG = 'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGP4f0AAAASRAdBxCfwnAAAAAElFTkSuQmCC'


def websocket_read(stream):
    op, size = stream.read(2)
    if op != 0x81 or not size & 0x80:
        raise AssertionError('expected a masked text frame')
    count = size & 127
    if count in (126, 127):
        count = int.from_bytes(stream.read(2 if count == 126 else 8), 'big')
    mask = stream.read(4)
    return json.loads(bytes(value ^ mask[i % 4] for i, value in enumerate(stream.read(count))))


def websocket_send(sock, doc):
    packet = json.dumps(doc, ensure_ascii=False).encode('utf-8')
    length = len(packet)
    prefix = bytes([length]) if length < 126 else b'\x7e' + length.to_bytes(2, 'big')
    sock.sendall(b'\x81' + prefix + packet)


def websocket_upgrade(peer, stream):
    assert stream.readline() == b'GET / HTTP/1.1\r\n'
    headers = {}
    while (line := stream.readline()) != b'\r\n':
        field, value = line.decode('ascii').split(':', 1)
        headers[field.lower()] = value.strip()
    # RFC 6455 handshake with this connection's key.
    data = (headers['sec-websocket-key'] + '258EAFA5-E914-47DA-95CA-C5AB0DC85B11').encode()
    accepted = base64.b64encode(hashlib.sha1(data).digest())
    peer.sendall(b'HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\n'
                 b'Connection: Upgrade\r\nSec-WebSocket-Accept: ' + accepted + b'\r\n\r\n')
    return headers


class Loopback(unittest.TestCase):
    def test_received_message_round_trip(self):
        from pair_transport import use_pairs
        use_pairs(self)
        requests = Queue()

        class ModelEndpoint(BaseHTTPRequestHandler):
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
                requests.put((self.path, self.headers['Authorization'], body))
                answer = json.dumps({'move': 'answer', 'text': '收到，合成测试'})
                reply = json.dumps({'choices': [{'message': {'content': answer}}],
                                    'usage': {'prompt_tokens': 5, 'completion_tokens': 6, 'total_tokens': 11}})
                wire = reply.encode('utf-8')
                self.send_response(200)
                self.send_header('Content-Length', str(len(wire)))
                self.end_headers()
                self.wfile.write(wire)

            def log_message(self, *args):
                pass

        with (
            ThreadingHTTPServer(('127.0.0.1', 0), ModelEndpoint) as endpoint,
            socket.create_server(('127.0.0.1', 0)) as qq,
            tempfile.TemporaryDirectory() as folder,
            ThreadPoolExecutor(max_workers=2) as threads,
        ):
            qq.settimeout(10)
            halt = threading.Event()
            cfg = engine.Config('900', frozenset({'10'}), adapt=False, curiosity=False, direct_only=True)

            def make_engine(room, db):
                planner = model.Model(db, env=dict(
                    LUO_BASE_URL=f'http://127.0.0.1:{endpoint.server_port}/v1',
                    LUO_API_KEY='synthetic-model', LUO_MODEL='local-test', LUO_TIMEOUT='4',
                ))
                chat = engine.Engine(db, cfg, planner)
                chat.controls['writer'] = False
                return chat

            worker = live.Live(
                SimpleNamespace(live_allowed=lambda room: room == '10', engine=make_engine),
                cfg.bot, cfg.rooms, Path(folder) / 'fixture.sqlite',
            )
            worker.transport = onebot.OneBot(
                f'ws://127.0.0.1:{qq.getsockname()[1]}/', 'synthetic-qq',
                cfg.bot, cfg.rooms, worker.submit, halt, lambda _: None, connect=socket.create_connection,
            )
            endpoint_worker = threads.submit(endpoint.serve_forever)
            try:
                worker.start()
                # The clock is the real one here. She must be awake at any hour the test runs.
                with (patch.object(onebot.qq_faces, 'stale', return_value=False),
                      patch.object(live.rhythm, 'effective_phase', return_value='chat')):
                    transport_worker = threads.submit(worker.transport.run)
                    with qq.accept()[0] as peer:
                        peer.settimeout(8)
                        with peer.makefile('rb') as stream:
                            headers = websocket_upgrade(peer, stream)
                            self.assertEqual(headers['authorization'], 'Bearer synthetic-qq')
                            login = websocket_read(stream)
                            self.assertEqual(login['action'], 'get_login_info')
                            websocket_send(peer, dict(status='ok', retcode=0, echo=login['echo'], data={'user_id': 900}))
                            websocket_send(peer, dict(
                                post_type='message', message_type='group', self_id=900, group_id=10,
                                user_id=101, message_id=55, time=int(time.time()), message='大肥鱼，合成测试',
                            ))
                            sent = websocket_read(stream)
                            self.assertEqual(sent['action'], 'send_group_msg')
                            self.assertEqual(sent['params']['group_id'], 10)
                            self.assertIn('收到，合成测试', [part['data'].get('text') for part in sent['params']['message']])
                            websocket_send(peer, dict(
                                status='ok', retcode=0, echo=sent['echo'], data={'message_id': 56},
                            ))
                            deadline = time.monotonic() + 5
                            row = None
                            while time.monotonic() < deadline:
                                row = worker.reader.execute(
                                    "SELECT status,out_id FROM live_turns WHERE room='10' AND mid='55'"
                                ).fetchone()
                                if row == ('sent', '56'):
                                    break
                                time.sleep(.02)
                            self.assertEqual(row, ('sent', '56'))
                            route, authorization, body = requests.get_nowait()
                            self.assertEqual((route, authorization, body['model']),
                                             ('/v1/chat/completions', 'Bearer synthetic-model', 'local-test'))
                            self.assertIn('合成测试', body['messages'][-1]['content'])
                            halt.set()
                    transport_worker.result(timeout=5)
            finally:
                halt.set()
                worker.stop()
                worker.join(5)
                endpoint.shutdown()
                endpoint_worker.result(timeout=5)
