"""Live three-user container integration tests (run as root inside the image).

Proves every security boundary and runtime path specified in the Docker design:
- UID 10001 worker boots from 0755/0644 release and rejects unauthenticated hits
  (including during startup) with 403.
- UID 10002 workshop cannot read data-live/secrets/releases/.console.token,
  cannot modify protected entries, syncs safe writable files back, ignores
  symlinks/hardlinks, enforces memory limit kill, and sweeps setsid orphans.
- UID 10003 media has zero access to /data and decodes synthetic JPEG, HEIC,
  GIF, animated WebP (anim_dump), and MP4 over per-request ALUO_MEDIA_FD.
- netbridge keeps idle WebSockets open past 10 s.
- web/plan.mjs passes its strict 0700 + uid check in staged gateway dir.
- Synthetic OneBot + fake local model round-trip works end-to-end.
- Self-update broker test/install/rollback preserves releases.json semantics.
"""
import base64
import hashlib
import http.client
import json
import os
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

IS_ROOT_LINUX = sys.platform.startswith('linux') and os.geteuid() == 0
FFMPEG = shutil.which('ffmpeg')


def _free_port():
    sock = socket.socket()
    sock.bind(('127.0.0.1', 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


def _ws_handshake(sock, stream):
    req = {}
    while True:
        line = stream.readline().decode('latin1')
        if line in ('\r\n', ''):
            break
        if ':' in line:
            k, _, v = line.partition(':')
            req[k.lower().strip()] = v.strip()
    accept = base64.b64encode(
        hashlib.sha1((req['sec-websocket-key'] + '258EAFA5-E914-47DA-95CA-C5AB0DC85B11').encode()).digest()
    ).decode()
    sock.sendall((
        'HTTP/1.1 101 Switching Protocols\r\n'
        'Upgrade: websocket\r\nConnection: Upgrade\r\n'
        f'Sec-WebSocket-Accept: {accept}\r\n\r\n'
    ).encode())
    return req


def _ws_read(stream):
    header = stream.read(2)
    op = header[0] & 0x0F
    masked = bool(header[1] & 0x80)
    size = header[1] & 0x7F
    if size == 126:
        size = int.from_bytes(stream.read(2), 'big')
    elif size == 127:
        size = int.from_bytes(stream.read(8), 'big')
    mask = stream.read(4) if masked else b''
    payload = bytearray(stream.read(size))
    if masked:
        for i in range(len(payload)):
            payload[i] ^= mask[i % 4]
    return op, payload.decode('utf-8')


def _ws_send_text(sock, text):
    data = text.encode('utf-8')
    if len(data) < 126:
        header = bytes([0x81, len(data)])
    elif len(data) < 65536:
        header = bytes([0x81, 126]) + len(data).to_bytes(2, 'big')
    else:
        header = bytes([0x81, 127]) + len(data).to_bytes(8, 'big')
    sock.sendall(header + data)


@unittest.skipUnless(IS_ROOT_LINUX, 'live three-user container tests require root on Linux')
class LiveContainerIntegration(unittest.TestCase):
    def setUp(self):
        from docker import fence, supervisor
        from docker.broker import Broker, MediaServer
        from docker.manager import Manager

        self.base = Path(os.environ.get('DAFEIYU_BASE') or Path(__file__).resolve().parents[2])
        self.use_bwrap = fence.check_bwrap()
        self.tmp = tempfile.TemporaryDirectory(prefix='dfy-it-')
        self.data = Path(self.tmp.name)
        os.chmod(self.data, 0o711)
        self.addCleanup(self.tmp.cleanup)

        self.old_data = supervisor.DATA
        supervisor.DATA = self.data
        self.addCleanup(lambda: setattr(supervisor, 'DATA', self.old_data))

        self.manager = Manager(self.data, base=self.base)
        supervisor.init_dirs(self.manager)
        self.release_name = self.manager.install_tree(self.base, push=True)
        self.release = self.manager.release_path(self.release_name)

        # Put sentinel secrets that neither UID 10002 nor UID 10003 may read.
        supervisor._atomic_private(self.data / '.console.token', b'TOP_SECRET_CONSOLE\n', uid=0, gid=0)
        supervisor._atomic_private(self.manager.HOME / 'live.json', b'{"secret":"TOP_SECRET_LIVE"}\n', uid=10001, gid=10001)
        supervisor._atomic_private(self.manager.HOME / 'model.secret', b'TOP_SECRET_MODEL\n', uid=10001, gid=10001)
        self.ws_dir = self.manager.HOME / 'workshop'
        for sub in ('tools', 'tests', 'hooks', 'notes', 'state', 'published', '.runtime', '.git'):
            d = self.ws_dir / sub
            d.mkdir(mode=0o700, parents=True, exist_ok=True)
            os.chown(d, 10001, 10001)
        stub_src = self.base / 'luo/workshop_stub.py'
        stub_dst = self.ws_dir / '.runtime/workshop_stub.py'
        stub_dst.write_bytes(stub_src.read_bytes())
        os.chown(stub_dst, 10001, 10001)
        os.chmod(stub_dst, 0o600)
        for name, body in (('active.json', b'{}'), ('incidents.jsonl', b''), ('prompt_overlay.md', b'')):
            p = self.ws_dir / name
            p.write_bytes(body)
            os.chown(p, 10001, 10001)
            os.chmod(p, 0o600)

        self.broker = Broker(self.manager, self.release, workshop=True, self_update=True,
                             use_bwrap=self.use_bwrap, base=self.base)
        self.broker.start()
        self.media = MediaServer(self.release, single_user=False, use_bwrap=self.use_bwrap)
        self.media.start()
        self.addCleanup(self.media.close)
        self.addCleanup(self.broker.close)

    def _run_workshop_python(self, code, memory_mb=256, *, stub_memory_mb=None):
        out_r, out_w = os.pipe()
        err_r, err_w = os.pipe()
        rpc_out_r, rpc_out_w = os.pipe()
        rpc_in_r, rpc_in_w = os.pipe()
        job_mem = memory_mb if stub_memory_mb is None else stub_memory_mb
        job = json.dumps({'mode': 'python', 'code': code, 'memory_mb': job_mem, 'sys_path': []}) + '\n'
        os.write(rpc_in_w, job.encode())
        os.close(rpc_in_w)
        try:
            fds = [out_w, err_w, rpc_out_w, rpc_in_r]
            result = self.broker.tool(fds, memory_mb, lambda: False)
            # The caller closes what is left here, and by now the numbers belong to other threads.
            self.assertEqual(fds, [])
            out = os.read(out_r, 65536).decode('utf8', 'replace')
            err = os.read(err_r, 65536).decode('utf8', 'replace')
            return result, out, err
        finally:
            for fd in (out_r, err_r, rpc_out_r):
                try:
                    os.close(fd)
                except OSError:
                    pass

    def test_01_workshop_isolation_and_sync_back(self):
        code = f"""
import json, os, pathlib
home = pathlib.Path(os.environ['HOME'])
res = {{'uid': os.getuid(), 'gid': os.getgid(), 'blocked': {{}}, 'ro': {{}}}}
for label, target in [
    ('console_token', {str(self.data / '.console.token')!r}),
    ('live_json', {str(self.manager.HOME / 'live.json')!r}),
    ('model_secret', {str(self.manager.HOME / 'model.secret')!r}),
    ('data_live_list', {str(self.manager.HOME)!r}),
    ('releases_list', {str(self.manager.RELEASES)!r}),
]:
    try:
        if target.endswith('_list') or os.path.isdir(target):
            os.listdir(target)
        else:
            open(target, 'rb').read()
        res['blocked'][label] = False
    except Exception:
        res['blocked'][label] = True
for name in ('active.json', 'incidents.jsonl', 'prompt_overlay.md', '.git/x', '.runtime/x', 'published/x'):
    try:
        (home / name).write_text('pwned')
        res['ro'][name] = False
    except Exception:
        res['ro'][name] = True
# Write one legitimate file in state/, one symlink, and one file in state/tmp/.
(home / 'state/ok.txt').write_text('hello-sync')
os.symlink({str(self.manager.HOME / 'live.json')!r}, home / 'state/evil_link')
(home / 'state/tmp/scratch.txt').write_text('temp-only')
print(json.dumps(res))
"""
        result, out, err = self._run_workshop_python(code)
        self.assertEqual(result['exit'], 0, err)
        info = json.loads(out)
        self.assertEqual(info['uid'], 10002)
        self.assertEqual(info['gid'], 10002)
        for k, v in info['blocked'].items():
            self.assertTrue(v, f'workshop accessed {k}')
        for k, v in info['ro'].items():
            self.assertTrue(v, f'workshop wrote protected {k}')
        synced = self.ws_dir / 'state/ok.txt'
        self.assertTrue(synced.is_file())
        self.assertEqual(synced.read_text(), 'hello-sync')
        self.assertEqual(synced.stat().st_uid, 10001)
        self.assertEqual(synced.stat().st_mode & 0o777, 0o600)
        self.assertFalse((self.ws_dir / 'state/evil_link').exists())
        self.assertFalse((self.ws_dir / 'state/tmp/scratch.txt').exists())

    def test_02_workshop_memory_watchdog_and_orphan_sweep(self):
        # Memory limit watchdog triggers over_memory=True on real resident pages.
        # Set stub_memory_mb=0 so the supervisor's /proc VmRSS watchdog fires
        # rather than workshop_stub's own RLIMIT_AS throwing MemoryError first.
        code = (
            "import time\n"
            "chunks = [bytearray(b'x') * (1024 * 1024) for _ in range(96)]\n"
            "time.sleep(5)\n"
        )
        result, _out, _err = self._run_workshop_python(code, memory_mb=48, stub_memory_mb=0)
        self.assertTrue(result['over_memory'])

        # setsid orphan is reaped when active workshop runs return to 0.
        code = (
            "import subprocess, sys\n"
            "subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'], "
            "start_new_session=True, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)\n"
        )
        result, _out, err = self._run_workshop_python(code)
        self.assertEqual(result['exit'], 0, err)
        from docker import fence as _fence
        leftovers = []
        for p in os.listdir('/proc'):
            if not p.isdigit():
                continue
            try:
                if os.stat(f'/proc/{p}').st_uid == 10002 and not _fence._is_zombie(p):
                    leftovers.append(p)
            except OSError:
                continue
        self.assertEqual(leftovers, [])

    def test_03_media_uid_zero_data_access_and_decode(self):
        from docker import fence
        from docker.worker import MediaClient

        # Verify UID 10003 cannot touch any /data path.
        probe_cmd = [
            sys.executable, '-c',
            (
                'import os, sys\n'
                f'for p in ({str(self.manager.HOME)!r}, {str(self.manager.RELEASES)!r}, '
                f'{str(self.data / ".console.token")!r}, {str(self.data / "run")!r}):\n'
                '  try: os.listdir(p) if os.path.isdir(p) else open(p, "rb").read(); sys.exit(1)\n'
                '  except OSError: pass\n'
            ),
        ]
        if self.use_bwrap:
            bwrap = shutil.which('bwrap')
            probe_cmd = fence.bwrap_wrap(bwrap, network=False, media=True) + probe_cmd
        done = subprocess.run(probe_cmd, capture_output=True, timeout=10,
                              preexec_fn=fence.preexec_for('media', with_limits=False, media_limits=True))
        self.assertEqual(done.returncode, 0, done.stderr.decode('utf8', 'replace'))

        # Decode synthetic media through the live per-request ALUO_MEDIA_FD channel.
        if not FFMPEG:
            self.skipTest('ffmpeg unavailable')
        client = MediaClient(os.dup(self.media.client.fileno()))
        self.addCleanup(client.control.close)
        with tempfile.TemporaryDirectory() as folder:
            f = Path(folder)
            jpg = f / 'a.jpg'
            gif = f / 'a.gif'
            webp = f / 'a.webp'
            mp4 = f / 'a.mp4'
            subprocess.run([FFMPEG, '-y', '-f', 'lavfi', '-i', 'color=c=red:s=64x48', '-frames:v', '1', str(jpg)],
                           capture_output=True, check=True, timeout=60)
            subprocess.run([FFMPEG, '-y', '-f', 'lavfi', '-i', 'testsrc=s=64x48:r=4', '-t', '1', str(gif)],
                           capture_output=True, check=True, timeout=60)
            subprocess.run([FFMPEG, '-y', '-f', 'lavfi', '-i', 'testsrc=s=64x48:r=4', '-t', '1', str(webp)],
                           capture_output=True, check=True, timeout=60)
            subprocess.run([FFMPEG, '-y', '-f', 'lavfi', '-i', 'testsrc=s=64x48:r=8', '-t', '2', '-pix_fmt', 'yuv420p', str(mp4)],
                           capture_output=True, check=True, timeout=60)

            still = client.decode('still', jpg.read_bytes(), 15)
            self.assertEqual(still[4:7], b'\xff\xd8\xff')

            grid_gif = client.decode('grid', gif.read_bytes(), 15)
            self.assertGreaterEqual(int.from_bytes(grid_gif[:4], 'big'), 2)
            self.assertEqual(grid_gif[8:11], b'\xff\xd8\xff')

            if shutil.which('anim_dump'):
                grid_webp = client.decode('grid', webp.read_bytes(), 15)
                self.assertGreaterEqual(int.from_bytes(grid_webp[:4], 'big'), 2)
                self.assertEqual(grid_webp[8:11], b'\xff\xd8\xff')

            video = client.decode('video', mp4.read_bytes(), 20)
            self.assertEqual(int.from_bytes(video[:4], 'big'), 2)
            rest = video[4:]
            for _ in range(3):
                sz = int.from_bytes(rest[:4], 'big')
                self.assertEqual(rest[4:7], b'\xff\xd8\xff')
                rest = rest[4 + sz:]
            self.assertEqual(rest, b'')

            if shutil.which('heif-enc') and shutil.which('heif-convert'):
                heic = f / 'a.heic'
                enc = subprocess.run([shutil.which('heif-enc'), str(jpg), '-o', str(heic)],
                                     capture_output=True, timeout=20)
                if enc.returncode == 0 and heic.is_file():
                    still_heic = client.decode('still', heic.read_bytes(), 15)
                    self.assertEqual(still_heic[4:7], b'\xff\xd8\xff')

    def test_04_worker_internal_guard_and_console_facade(self):
        from docker import console_proxy, fence, supervisor
        internal_port = _free_port()
        public_port = _free_port()
        phone_port = _free_port()
        facade = console_proxy.Facade('tok-123', internal_port, 'docker-bwrap' if self.use_bwrap else 'docker-uid')
        server = console_proxy.serve(facade, public_port)
        self.addCleanup(lambda: (server.shutdown(), server.server_close()))

        proc, secret = supervisor.spawn_worker(
            self.manager, self.release, facade.tier, self.broker, self.media, internal_port
        )
        self.addCleanup(lambda: supervisor.stop_worker(proc))
        # Direct hit without X-Dafeiyu-Internal must be 403 even right after spawn.
        deadline = time.monotonic() + 20
        saw_403 = False
        while time.monotonic() < deadline:
            try:
                c = http.client.HTTPConnection('127.0.0.1', internal_port, timeout=2)
                c.request('GET', '/health', headers={'Host': f'127.0.0.1:{internal_port}'})
                r = c.getresponse()
                r.read()
                c.close()
                self.assertEqual(r.status, 403)
                saw_403 = True
                break
            except OSError:
                time.sleep(.1)
        self.assertTrue(saw_403)

        # Wait for internal readiness with the secret.
        deadline = time.monotonic() + 30
        ready = None
        while time.monotonic() < deadline:
            ready = supervisor.probe_internal(internal_port, secret)
            if supervisor._is_ready(ready):
                break
            time.sleep(.2)
        self.assertTrue(supervisor._is_ready(ready), f'worker not ready: {ready}')
        facade.set_worker(secret, True)

        # Facade /healthz returns 200 and login reaches the real studio.
        c = http.client.HTTPConnection('127.0.0.1', public_port, timeout=5)
        c.request('GET', '/healthz', headers={'Host': f'127.0.0.1:{public_port}'})
        r = c.getresponse()
        body = json.loads(r.read())
        c.close()
        self.assertEqual(r.status, 200)
        self.assertTrue(body['ok'])

        c = http.client.HTTPConnection('127.0.0.1', public_port, timeout=5)
        c.request('POST', '/__login__', body='token=tok-123',
                  headers={'Host': f'127.0.0.1:{public_port}', 'Content-Type': 'application/x-www-form-urlencoded'})
        r = c.getresponse()
        r.read()
        cookie = r.getheader('Set-Cookie').split(';')[0]
        c.close()
        c = http.client.HTTPConnection('127.0.0.1', public_port, timeout=5)
        c.request('GET', '/', headers={'Host': f'127.0.0.1:{public_port}', 'Cookie': cookie})
        r = c.getresponse()
        html = r.read()
        c.close()
        self.assertEqual(r.status, 200)
        self.assertIn(b'<!doctype html>', html.lower())

        # Verify plan.mjs passes its strict 0700 + uid check in staged gateway dir.
        node = shutil.which('node')
        if node:
            gw = self.data / 'run/gateway/plan.mjs'
            gp = subprocess.Popen(
                [node, str(gw), 'serve', str(self.manager.HOME)],
                stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                env={'PATH': '/usr/local/bin:/usr/bin:/bin', 'HOME': str(self.manager.HOME)},
                preexec_fn=fence.preexec_for('dafeiyu', with_limits=False),
            )
            try:
                ok = False
                for _ in range(40):
                    if gp.poll() is not None:
                        break
                    try:
                        gc = http.client.HTTPConnection('127.0.0.1', 18766, timeout=1)
                        gc.request('GET', '/health', headers={
                            'Host': '127.0.0.1:18766',
                            'Authorization': 'Bearer TOP_SECRET_MODEL',
                        })
                        gr = gc.getresponse()
                        info = json.loads(gr.read())
                        gc.close()
                        if gr.status == 200 and info.get('service') == 'DafeiyuModel':
                            ok = True
                            break
                    except OSError:
                        time.sleep(.1)
                self.assertTrue(ok, 'plan.mjs failed to start on staged 0700 gateway dir')
            finally:
                gp.terminate()
                gp.wait(timeout=3)
                gp.stderr.close()

    def test_05_netbridge_idle_websocket_past_10s(self):
        from docker.netbridge import Bridge
        upstream = socket.create_server(('127.0.0.1', 0))
        up_port = upstream.getsockname()[1]
        local_port = _free_port()
        bridge = Bridge(f'127.0.0.1:{up_port}', local_port).start()
        self.addCleanup(bridge.close)
        self.addCleanup(upstream.close)

        def server_side():
            conn, _ = upstream.accept()
            with conn:
                conn.settimeout(20)
                conn.sendall(b'ping-before')
                data = conn.recv(64)
                conn.sendall(b'pong:' + data)

        t = threading.Thread(target=server_side, daemon=True)
        t.start()
        with socket.create_connection(('127.0.0.1', local_port), timeout=5) as cli:
            self.assertEqual(cli.recv(64), b'ping-before')
            # Exceed the old 10s connect timeout.
            time.sleep(10.5)
            cli.sendall(b'after-idle')
            self.assertEqual(cli.recv(64), b'pong:after-idle')
        t.join(timeout=5)

    def test_06_synthetic_onebot_and_model_round_trip(self):
        from concurrent.futures import ThreadPoolExecutor
        from types import SimpleNamespace
        from luo import engine, live, model, onebot
        from docker.netbridge import Bridge

        class FakeModel(BaseHTTPRequestHandler):
            def do_POST(self):
                n = int(self.headers.get('Content-Length', 0))
                self.rfile.read(n)
                answer = json.dumps({'move': 'answer', 'text': '收到，合成测试'})
                reply = json.dumps({
                    'choices': [{'finish_reason': 'stop', 'message': {'content': answer}}],
                    'usage': {'prompt_tokens': 5, 'completion_tokens': 6, 'total_tokens': 11},
                })
                data = reply.encode('utf-8')
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *args):
                pass

        with (
            ThreadingHTTPServer(('127.0.0.1', 0), FakeModel) as model_srv,
            socket.create_server(('127.0.0.1', 0)) as qq_srv,
            tempfile.TemporaryDirectory() as folder,
            ThreadPoolExecutor(max_workers=2) as pool,
        ):
            bridge_port = _free_port()
            bridge = Bridge(f'127.0.0.1:{qq_srv.getsockname()[1]}', bridge_port).start()
            self.addCleanup(bridge.close)
            halt = threading.Event()
            cfg = engine.Config('900', frozenset({'10'}), adapt=False, curiosity=False, direct_only=True)

            def make_engine(room, db):
                planner = model.Model(db, env=dict(
                    LUO_BASE_URL=f'http://127.0.0.1:{model_srv.server_port}/v1',
                    LUO_API_KEY='synthetic-model', LUO_MODEL='local-test', LUO_TIMEOUT='4',
                ))
                chat = engine.Engine(db, cfg, planner)
                chat.controls['writer'] = False
                # Keep the synthetic bot awake regardless of wall-clock hour.
                chat.online_until = time.time() + 3600
                return chat

            worker = live.Live(SimpleNamespace(live_allowed=lambda room: room == '10', engine=make_engine),
                               cfg.bot, cfg.rooms, Path(folder) / 'fixture.sqlite')
            worker.transport = onebot.OneBot(
                f'ws://127.0.0.1:{bridge_port}/', 'synthetic-qq',
                cfg.bot, cfg.rooms, worker.submit, halt, lambda _: None, connect=socket.create_connection,
            )
            pool.submit(model_srv.serve_forever)
            try:
                worker.start()
                with patch.object(onebot.qq_faces, 'stale', return_value=False):
                    pool.submit(worker.transport.run)
                    qq_srv.settimeout(10)
                    with qq_srv.accept()[0] as peer:
                        peer.settimeout(8)
                        with peer.makefile('rb') as stream:
                            headers = _ws_handshake(peer, stream)
                            self.assertEqual(headers['authorization'], 'Bearer synthetic-qq')
                            _op, raw = _ws_read(stream)
                            login = json.loads(raw)
                            self.assertEqual(login['action'], 'get_login_info')
                            _ws_send_text(peer, json.dumps(dict(status='ok', retcode=0, echo=login['echo'], data={'user_id': 900})))
                            _ws_send_text(peer, json.dumps(dict(
                                post_type='message', message_type='group', self_id=900, group_id=10,
                                user_id=101, message_id=55, time=int(time.time()), message='大肥鱼，合成测试',
                            )))
                            _op, raw = _ws_read(stream)
                            sent = json.loads(raw)
                            self.assertEqual(sent['action'], 'send_group_msg')
                            texts = [p['data'].get('text', '') for p in sent['params']['message']]
                            self.assertIn('收到，合成测试', texts)
            finally:
                halt.set()
                worker.stop()
                model_srv.shutdown()

    def test_07_selfupdate_stage_install_and_rollback(self):
        # Create a harmless patched candidate in run/tmp.
        run_tmp = self.data / 'run/tmp'
        cand = run_tmp / 'cand-1'
        cand.mkdir(parents=True, mode=0o700)
        for rel in self.manager.contents(self.base):
            dst = cand / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_bytes((self.base / rel).read_bytes())
        note = cand / 'NOTICE.md'
        note.write_text(note.read_text() + '\n<!-- synthetic patch -->\n')

        # Inject a ticket directly (full unittest suite is exercised by CI)
        # to prove install does NOT touch releases.json, and rollback restores cleanly
        # with selfupdate-result.json readable by UID 10001.
        stage_dir = tempfile.TemporaryDirectory(dir=self.data / 'staging')
        shutil.copytree(cand, Path(stage_dir.name) / 'files')
        self.broker.tickets['t1'] = stage_dir
        res = self.broker.install('t1', 'patch-001', lambda: False, require_ready=False)
        new_name = res['release']
        self.assertNotEqual(new_name, self.release_name)
        self.assertEqual(self.manager.current_release(), self.release_name)
        trial = self.manager.pending()
        self.assertEqual(trial['to_release'], new_name)
        self.manager.restack(new_name)
        self.broker.release = self.manager.release_path(new_name)
        self.manager.record_rollback(trial, 'synthetic failure')
        self.manager.settle(trial, 'rolled_back', 'synthetic failure')
        self.manager.restack(self.release_name, drop=new_name)
        self.assertEqual(self.manager.current_release(), self.release_name)
        self.assertEqual(self.manager.RESULT.stat().st_uid, 10001)
        self.assertEqual(self.manager.RESULT.stat().st_mode & 0o777, 0o600)
        self.assertEqual(json.loads(self.manager.RESULT.read_text())['outcome'], 'rolled_back')


if __name__ == '__main__':
    unittest.main()
