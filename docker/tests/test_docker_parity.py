"""Offline tests of Docker manager handoff, with a synthetic OneBot only."""
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import socket
import sys
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'tests'))

from docker import supervisor
from docker.broker import Broker
from docker.manager import Manager
from docker.netbridge import Bridge
from luo import liveconfig, onboarding, outside, studio
from platforms import capabilities, linux
import test_onboarding as fixtures


class Binding(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.manager = Manager(self.root)
        self.home = self.manager.HOME
        self.home.mkdir(mode=0o700)
        self.app = SimpleNamespace(home=self.home, stop=threading.Event(), halt=threading.Event(),
                                   wiring='missing', plan=None, mutex=threading.RLock(), links=None,
                                   edition=('Docker', []))
        self.enterContext(patch.object(capabilities, 'DOCKER', capabilities.DOCKER))
        self.enterContext(patch.dict(os.environ, ALUO_TUNNEL='0'))
        capabilities.activate_docker(3001, True)
        self.o = onboarding.Onboarding(self.app)

    def test_fixed_target(self):
        with patch.dict(os.environ, {}, clear=True):
            specs, default = supervisor.bridge_specs(self.home)
            self.assertTrue(default)
            self.assertEqual(specs[0], ('host.docker.internal:3001', 3001))
            self.assertIsNone(supervisor.setup_port(specs, []))
            other = SimpleNamespace(local_port=3001, host='other', port=3001)
            self.assertIsNone(supervisor.setup_port(specs, [other]))
            (self.home / 'live.json').write_text('{}')
            self.assertEqual(supervisor.bridge_specs(self.home)[0][0][0], '')
            os.environ['DAFEIYU_ONEBOT_UPSTREAM'] = 'napcat:3100'
            specs, default = supervisor.bridge_specs(self.home)
            self.assertFalse(default)
            self.assertEqual(supervisor.setup_port(specs, [SimpleNamespace(
                local_port=3001, host='napcat', port=3100)]), 3001)
            self.assertIsNone(supervisor.setup_port([('napcat:3100', 18766), specs[1]], []))

    def test_port_read_only_existing_and_duplicate(self):
        with patch('socket.create_connection') as connect, patch.object(outside, 'call') as call:
            for port in (80, 11434, 18765, 18769, 65535):
                self.assertRaises(studio.Problem, self.o.connect, f'ws://127.0.0.1:{port}/', 'token')
                self.assertRaises(OSError, capabilities.DOCKER.setup.connect, port, 2)
            with patch('platforms.base.atomic_write', side_effect=PermissionError):
                self.assertRaises(studio.Problem, self.o.connect, '', 'token')
            with self.o.lock:
                self.assertRaises(studio.Problem, self.o.connect, '', 'token')
            fixtures.private(self.home / 'live.json', {'enabled': False})
            self.assertRaises(studio.Problem, self.o.connect, '', 'token')
            self.assertFalse((self.home / 'setup.json').exists())
            call.assert_not_called()
            connect.assert_not_called()

    def test_full_handoff_and_rebuild(self):
        self.server = self.enterContext(socket.create_server(('127.0.0.1', 0)))
        self.server.settimeout(6)
        with socket.create_server(('127.0.0.1', 0)) as local:
            port = local.getsockname()[1]
        bridge = Bridge(f'127.0.0.1:{self.server.getsockname()[1]}', port).start()
        self.addCleanup(bridge.close)
        restarts = []
        broker = Broker(self.manager, ROOT, single_user=True, setup_port=port,
                        on_restart=lambda: restarts.append(1))
        broker.start()
        self.addCleanup(broker.close)
        self.enterContext(patch.object(outside, '_control', broker.client))
        capabilities.activate_docker(port, True)
        url = f'ws://127.0.0.1:{port}/'
        self.assertEqual(self.o.state()['step'], 'qq')
        self.assertRaises(ValueError, outside.call, 'setup', probe=port)
        with ThreadPoolExecutor(1) as pool:
            peer = pool.submit(fixtures.Setup.serve, self)
            response = self.o.connect(url, fixtures.TOKEN)
            peer.result(7)
        self.assertNotIn(fixtures.TOKEN, json.dumps([response, self.o.state()]))
        self.assertRaises(ValueError, outside.call, 'setup', probe=port + 1)
        args = (response['friends'][0]['id'], '', '', ['234'])
        self.assertRaises(studio.Problem, self.o.save, *args, False)
        self.assertEqual(self.o.save(*args, True), {'restarting': True})
        self.assertRaises(studio.Problem, self.o.save, *args, True)
        self.assertEqual(restarts, [1])
        self.app.wiring, self.app.plan = liveconfig.load(self.home)
        self.assertEqual(self.app.wiring, 'ready')
        self.assertEqual(self.app.plan['access'], fixtures.TOKEN)
        self.assertEqual(self.o.state()['step'], 'model')
        self.assertEqual(self.o.finish(), {'finished': True})
        self.assertIsNone(self.o.state())
        self.assertTrue(all(p.stat().st_mode & 0o777 == 0o600 for p in self.home.iterdir()))
        before = {p.name: p.read_bytes() for p in self.home.iterdir()}
        initial, _ = self.manager.sync_base(ROOT)
        new = Manager(self.root)
        source = self.root / 'new-image'
        import shutil
        shutil.copytree(new.release_path(initial), source)
        with (source / 'docker/worker.py').open('a') as stream:
            stream.write('\n# synthetic image change\n')
        with patch.object(supervisor, 'CONFIG', self.root / 'config'), patch.dict(os.environ, {
                'DAFEIYU_BOT_QQ': '999999', 'DAFEIYU_OWNER_QQ': '123456', 'DAFEIYU_ROOMS': '11111',
                'DAFEIYU_MODEL_LANE': 'subscription'}):
            supervisor.import_config(new)
        self.assertNotEqual(new.sync_base(source)[0], initial)
        self.assertEqual({p.name: p.read_bytes() for p in new.HOME.iterdir()}, before)
        self.assertTrue(liveconfig.exists_unchanged(new.HOME, self.app.plan))


class Updates(unittest.TestCase):
    def test_beta_is_ignored(self):
        from platforms import official_release as feed
        from luo import official
        self.enterContext(patch.object(capabilities, 'DOCKER', capabilities.DOCKER))
        capabilities.activate_docker(None, True)
        with patch('sys.platform', 'linux'):
            app = official.Official()
        doc = dict(tag_name='v99.0.0', html_url=feed.RELEASES + 'tag/v99.0.0',
                   draft=False, prerelease=False, assets=[])
        with patch.object(feed, 'chunks', return_value=[json.dumps(doc).encode()]) as chunks:
            result = app.check(beta=True)
            self.assertFalse(result['channels'])
            self.assertFalse(result['beta'])
            self.assertTrue(result['available'])
            self.assertEqual(chunks.call_args.args[0], feed.API)
            self.assertEqual(app.check(), result)
            chunks.assert_called_once()


    def test_source_release_without_mac_asset_and_no_install(self):
        from platforms import official_release as feed
        from luo import official
        self.enterContext(patch.object(capabilities, 'DOCKER', capabilities.DOCKER))
        capabilities.activate_docker(None, True)
        with patch('sys.platform', 'linux'):
            app = official.Official()
        doc = dict(tag_name='v99.0.0', html_url=feed.RELEASES + 'tag/v99.0.0',
                   draft=False, prerelease=False, assets=[])
        with patch.object(feed, 'chunks', return_value=[json.dumps(doc).encode()]):
            result = app.check()
        self.assertTrue(result['available'])
        self.assertFalse(result['installable'])
        self.assertIn('docker compose up -d --build', result['notes'])
        self.assertRaisesRegex(ValueError, 'docker compose', app.start, '99.0.0')
        self.assertEqual(app.state()['phase'], 'idle')
        self.assertFalse(linux.Updates.parse(doc, '99.0.1')['newer'])
        for change in (dict(html_url='https://example.com'), dict(draft=True),
                       dict(prerelease=True), dict(tag_name='v099.0.0')):
            self.assertRaises(ValueError, linux.Updates.parse, dict(doc, **change), '1.5.0')
        for args in ({'side_effect': OSError('private')}, {'return_value': [b'x' * (1 + (2 << 20))]}):
            with patch.object(feed, 'chunks', **args):
                failure = app.check(force=True)
                self.assertFalse(failure['installable'] or failure['available'])
                self.assertEqual(failure['error'], feed.NETWORK)


class Media(unittest.TestCase):
    def setUp(self):
        from luo import preview_image
        self.preview = preview_image
        self.enterContext(patch.object(capabilities, 'DOCKER', capabilities.DOCKER))
        capabilities.activate_docker(3001, True)
        self.enterContext(patch.object(capabilities, 'host', return_value=capabilities.DOCKER))
        self.enterContext(patch.object(capabilities, 'native', linux))
        self.enterContext(patch.object(preview_image, 'native', linux))
        self.enterContext(patch.object(linux, 'IMAGE_TOOLS', True))

    def test_single_user_and_decoder_failure(self):
        from docker.broker import MediaServer
        from test_moving_pictures import gif, RED, BLUE
        server = MediaServer(ROOT, single_user=True)
        self.addCleanup(server.close)
        for op in ('film', 'look', 'short'):
            self.assertEqual(server.decode(op, bytes(30)), b'')
        with patch.object(linux, '_media_decoder', return_value=b'bad'):
            self.assertEqual(self.preview.look(gif([RED, BLUE])), '')
            self.assertEqual(self.preview.preview(gif([RED, BLUE]), 768), b'')
        for bad in (bytes(8), b'\0\0\0\x02\x04\x01\x01\0\0\0\x18' + bytes(24),
                    b'\0\0\0\x02\x01\x01\x0d\0\0\0\x18' + bytes(24)):
            self.assertEqual(self.preview._film_sheets(bad), {})

    def test_signature_and_film_stamp(self):
        import base64
        from test_moving_pictures import gif, RED, BLUE
        from docker import film
        pixels = base64.b64encode(bytes(range(17, 0, -1))*16).decode()
        with patch.object(linux, '_media_decoder', return_value=json.dumps([64, 48, [pixels]*3]).encode()):
            self.assertEqual(self.preview.look(gif([RED, BLUE])), '64:48:' + ':'.join(['f'*64]*3))
        canvas = bytearray([128])*(150*90*3)
        film.stamp(canvas, 150, 0, 0, 150, 90, 65)
        self.assertIn(255, canvas)
        self.assertEqual(canvas[:150*3], bytes([128])*450)
        self.assertEqual([film.ceiling(n) for n in (5, 15, 60, 180, 300)], [6, 9, 18, 27, 36])

    def test_media_channel_carries_budget(self):
        from docker.broker import MediaServer
        from docker.worker import MediaClient
        server = MediaServer(ROOT)
        server.start()
        self.addCleanup(server.close)
        client = MediaClient(os.dup(server.client.fileno()))
        self.addCleanup(client.control.close)
        with patch.object(server, 'decode', return_value=b'fixture') as run:
            self.assertEqual(client.decode('film', bytes(32), 2), b'fixture')
            run.assert_called_once_with('film', bytes(32), 2)

    def test_live_synthetic(self):
        import shutil
        import subprocess
        from luo import qq
        from test_film import clip
        from test_moving_pictures import gif, RED, BLUE
        if not all(shutil.which(name) for name in ('ffmpeg', 'ffprobe')):
            self.skipTest('requires ffmpeg and ffprobe')
        for seconds, count in ((5, 6), (15, 9), (60, 18), (180, 27), (300, 36)):
            choices = {}
            pages = self.preview.film(clip(seconds, rotate=seconds == 15), alternatives=choices)
            self.assertEqual(sum(map(self.preview.moments, pages)), count)
            self.assertEqual(sorted(choices), list(range(1, (count+11)//12 + 1)))
            for size, sheets in choices.items():
                self.assertEqual(len(sheets), size)
                self.assertTrue(all(1 <= self.preview.moments(p) <= 12 and max(qq._jpeg_size(p)) <= 1280
                                    for p in sheets))
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'synthetic.jp2'
            subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', 'testsrc=s=960x2880',
                            '-frames:v', '1', '-c:v', 'jpeg2000', str(path)], timeout=15, check=True)
            blob = path.read_bytes()
        self.assertEqual(self.preview.kind(blob), 'jp2')
        self.assertEqual(qq._jpeg_size(self.preview.preview(blob, 768)), (768, 2304))
        self.assertEqual(max(qq._jpeg_size(self.preview.preview(blob))), 1280)
        self.assertRegex(self.preview.look(blob), r'^960:2880:[0-9a-f]{64}$')
        animation = gif([RED, BLUE])
        self.assertEqual(self.preview.preview(animation, 768), b'')
        self.assertRegex(self.preview.look(animation), r'^48:48(:[0-9a-f]{64}){3}$')


class Files(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.out = self.home / 'out'
        self.out.mkdir()
        self.dest = self.home / 'dest'
        self.dest.mkdir()

    def test_no_escape_or_ambiguous_request(self):
        from docker.file_service import paths
        path = self.home / 'dev/uploads/test'
        source, folder = path / 'source', path / 'converted'
        paths(self.home, str(source), str(folder), 'convert', 'a.txt', 0)
        for s, d, action, name, index in (
                (path / '../source', folder, 'convert', '', 0),
                (self.home / 'source', folder, 'convert', '', 0),
                (path / 'x.secret', folder, 'convert', '', 0),
                (source, folder, 'convert', 'a.SECRET', 0),
                (source, folder, 'render', '', 0), (source, folder, 'render', '', True),
                (source, folder, 'render', '', 10000), (source, folder, 'member', '', 1),
                (source, self.home / 'dev', 'convert', '', 0)):
            self.assertRaises(ValueError, paths, self.home, str(s), str(d), action, name, index)

    def test_private_publication_rejects_links_and_undoes_partial_output(self):
        from docker.file_service import directory, publish
        uid = os.getuid()
        (self.out / 'manifest.json').write_text(json.dumps(dict(ok=True, parts=[
            dict(text='0001.txt', images=['0001-1.jpg'])])))
        (self.out / '0001.txt').write_text('synthetic')
        path = self.out / '0001-1.jpg'
        with directory(self.dest, (), uid) as target:
            def save():
                return publish(target, self.out, 'convert', 0, lambda: None, owner=uid, recipient=uid)
            path.symlink_to(self.out / '0001.txt')
            self.assertRaises(OSError, save)
            self.assertFalse(list(self.dest.iterdir()))
            path.unlink()
            os.link(self.out / '0001.txt', path)
            self.assertRaises(ValueError, save)
            path.unlink()
            with path.open('wb') as f:
                f.truncate((16 << 20)+1)
            self.assertRaises(ValueError, save)
            path.write_bytes(b'\xff\xd8\xff' + bytes(60))
            self.assertTrue(save()['ok'])
            self.assertEqual((self.dest / '0001.txt').read_text(), 'synthetic')
            self.assertRaises(FileExistsError, save)

    def test_cancellation_and_closed_entry(self):
        from docker import file_service
        from docker.broker import Refused
        self.enterContext(patch.object(capabilities, 'DOCKER', capabilities.DOCKER))
        capabilities.activate_docker(3001, True, True)
        self.assertTrue(capabilities.DOCKER.file_read)
        self.assertFalse(capabilities.DOCKER.workshop or capabilities.DOCKER.self_update)
        capabilities.activate_docker(3001, False, True)
        self.assertFalse(capabilities.DOCKER.file_read or capabilities.DOCKER.short_side)
        manager = Manager(self.home)
        broker = Broker(manager, ROOT, single_user=True)
        self.addCleanup(broker.close)
        req = dict(source=str(manager.HOME / 'dev/source'), folder=str(manager.HOME / 'dev/converted'),
                   action='convert', name='fixture.txt', index=0)
        self.assertRaises(Refused, broker.dispatch, dict(op='file', **req), [], lambda: False)
        self.assertRaises(ValueError, file_service.convert, manager, lambda: True, **req)

    def test_pdf_adapter_limits_and_render(self):
        from docker.file_worker import pdf_backend
        from luo import file_formats as formats
        from subprocess import CompletedProcess
        with patch.object(formats, 'javascript', pdf_backend), patch('subprocess.run') as run:
            def synthetic(cmd, **kwargs):
                if cmd[0].endswith('pdftotext'):
                    Path(cmd[-1]).write_bytes(b'page one\fpage two\f')
                if cmd[0].endswith('pdftoppm'):
                    (self.out / 'page.jpg').write_bytes(b'\xff\xd8\xff')
                return CompletedProcess(cmd, 0, b'Pages: 2\n', b'')
            run.side_effect = synthetic
            source = self.home / 'source'
            source.write_bytes(b'%PDF-1.4')
            doc = formats.convert_file(source, self.out, 'a.pdf')
            self.assertEqual(len(doc['parts']), 2)
            self.assertEqual((self.out / '0002.txt').read_text(), 'page two')
            self.assertFalse(formats.convert_file(source, self.out, '', 'render', 3)['ok'])
            self.assertEqual(formats.convert_file(source, self.out, '', 'render', 2)['images'], ['0002-1.jpg'])
