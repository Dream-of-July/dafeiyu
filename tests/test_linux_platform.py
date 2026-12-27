"""Linux platform layer: parsers, hooks, permissions and synthetic media.

The decoder, /proc and network cases need Linux and skip elsewhere: a Mac runs this file
before it takes any change of her own, whatever ffmpeg it has.
All fixtures are synthetic bytes made by ffmpeg lavfi — no real chat data.
"""
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from platforms import linux as native

FFMPEG = shutil.which('ffmpeg')
IS_LINUX = sys.platform.startswith('linux')
ROUTE = (
    'Iface\tDestination\tGateway\tFlags\tRefCnt\tUse\tMetric\tMask\tMTU\tWindow\tIRTT\n'
    'eth0\t00000000\t0101A8C0\t0003\t0\t0\t100\t00000000\t0\t0\t0\n'
    'wlan0\t00000000\t0101A8C0\t0003\t0\t0\t50\t00000000\t0\t0\t0\n'
    'eth0\t0101A8C0\t00000000\t0001\t0\t0\t100\t00FFFFFF\t0\t0\t0\n'
)
ARP = (
    'IP address       HW type     Flags       HW address            Mask     Device\n'
    '192.168.1.1      0x1         0x2         aa:bb:cc:dd:ee:ff     *        wlan0\n'
    '192.168.1.9      0x1         0x0         00:00:00:00:00:00     *        wlan0\n'
)
IP_JSON = '[{"ifname":"wlan0","addr_info":[{"family":"inet","local":"192.168.1.50","prefixlen":24}]}]'


def synthetic(kind):
    with tempfile.TemporaryDirectory() as folder:
        out = Path(folder) / ('sample.' + {'jpeg': 'jpg', 'gif': 'gif', 'webp': 'webp', 'mp4': 'mp4'}[kind])
        if kind == 'jpeg':
            args = ['color=c=red:s=64x48', '-frames:v', '1']
        elif kind == 'gif':
            args = ['testsrc=s=64x48:r=4', '-t', '1']
        elif kind == 'webp':
            args = ['testsrc=s=64x48:r=4', '-t', '1']
        else:
            args = ['testsrc=s=64x48:r=8', '-t', '2', '-pix_fmt', 'yuv420p']
            command = [FFMPEG, '-y', '-f', 'lavfi', '-i', args[0], '-t', '2', '-r', '8',
                       '-pix_fmt', 'yuv420p', str(out)]
            subprocess.run(command, capture_output=True, timeout=20, check=True)
            return out.read_bytes()
        subprocess.run([FFMPEG, '-y', '-f', 'lavfi', '-i', args[0], *args[1:], str(out)],
                       capture_output=True, timeout=20, check=True)
        return out.read_bytes()


class TestParsers(unittest.TestCase):
    def test_route_default_sorted_by_metric(self):
        rows = native._parse_route(ROUTE)
        self.assertEqual(rows[0], (50, 'wlan0', '192.168.1.1'))
        self.assertEqual(len(rows), 2)

    def test_arp(self):
        self.assertEqual(native._parse_arp(ARP), {'192.168.1.1': 'aa:bb:cc:dd:ee:ff'})

    def test_ip_json(self):
        self.assertEqual(native._parse_ip_json(IP_JSON), [('wlan0', '192.168.1.50', 24)])

    def test_identity_stable(self):
        a = native._identity('192.168.1.1', 'aa:bb:cc:dd:ee:ff')
        b = native._identity('192.168.1.1', 'AA:BB:CC:DD:EE:FF')
        self.assertEqual(a, b)
        self.assertEqual(len(a), 32)

    def test_sample_indices_span_full_clip(self):
        self.assertEqual(native._sample_indices(5, 9), [0, 1, 2, 3, 4])
        idx = native._sample_indices(17, 9)
        self.assertEqual(len(idx), 9)
        self.assertEqual((idx[0], idx[-1]), (0, 16))
        self.assertEqual(idx, sorted(set(idx)))

    def test_parse_proc_stat_handles_parens_and_rss(self):
        # Field 3 (state) through field 24 (rss = 256 pages) after the last ')'.
        stat_line = '123 (a (b) c) S 10 20 0 0 0 0 0 0 0 0 0 0 0 0 20 0 1 0 100 9999 256 0'
        self.assertEqual(native._parse_proc_stat(123, stat_line, 4096), (123, 10, 20, 256 * 4096))
        neg_rss = '123 (z) Z 10 20 0 0 0 0 0 0 0 0 0 0 0 0 20 0 1 0 100 9999 -1 0'
        self.assertEqual(native._parse_proc_stat(123, neg_rss, 4096), (123, 10, 20, 0))
        self.assertIsNone(native._parse_proc_stat(123, '123 (bad) S 10 20', 4096))
        self.assertIsNone(native._parse_proc_stat(123, 'no-parens-here', 4096))


class TestHooks(unittest.TestCase):
    def tearDown(self):
        native.set_fenced(False)
        native.set_media_decoder(None)
        native.set_network_provider(None)

    def test_hooks(self):
        native.set_fenced(True)
        self.assertTrue(native.fenced())
        native.set_media_decoder(lambda op, data, seconds: b'x')
        self.assertEqual(native.decode_media('still', b'x' * 24, 5), b'x')
        native.set_network_provider(lambda: ('192.168.1.50', 24, 'id'))
        self.assertEqual(native.network(), ('192.168.1.50', 24, 'id'))

    def test_rejects_oversize_and_bad_op(self):
        self.assertEqual(native.decode_media('nope', b'x' * 24, 5), b'')
        self.assertEqual(native.decode_media('still', b'x' * (24 * 1024 * 1024 + 1), 5), b'')
        self.assertEqual(native.decode_media('still', b'short', 5), b'')


class TestDecoderThreadLimits(unittest.TestCase):
    def test_threads_are_limited_per_input_output_and_filter(self):
        commands = []
        jpeg = b'\xff\xd8\xff' + b'0' * 32
        def fake_run(args, deadline, folder):
            if args[0] == 'ffprobe':
                doc = (b'{"format":{"duration":"2"},"streams":[{"duration":"2"}]}'
                       if 'format=duration:stream=duration' in args else
                       b'{"streams":[{"nb_read_frames":"4"}]}' if known_grid else b'{}')
                return subprocess.CompletedProcess(args, 0, stdout=doc, stderr=b'')
            commands.append(args)
            for arg in args:
                if arg.endswith('.jpg') and arg != str(folder / 'input.jpg'):
                    path = Path(arg)
                    if '%' in arg:
                        for idx in (1, 2):
                            Path(arg % idx).write_bytes(jpeg)
                    elif not (fallback and path.name == 'frame1.jpg' and args.count('-i') > 1):
                        path.write_bytes(jpeg)
            (folder / 'frames.txt').write_text('frame:0\nframe:1\n')
            return subprocess.CompletedProcess(args, 0, stdout=b'', stderr=b'')

        with patch.object(native, '_run', side_effect=fake_run), \
                patch.object(native.shutil, 'which', side_effect=lambda name: name):
            for mode in ('still', 'video', 'video_fallback', 'grid', 'grid_unknown'):
                fallback = mode == 'video_fallback'
                known_grid = mode == 'grid'
                with tempfile.TemporaryDirectory() as name:
                    folder = Path(name)
                    if mode == 'still':
                        native._still('ffmpeg', folder, '.jpg', jpeg, 10)
                    elif mode.startswith('video'):
                        native._video('ffmpeg', folder, b'clip', 10)
                    else:
                        native._grid('ffmpeg', folder, b'clip', 10)
        self.assertTrue(commands)
        self.assertTrue(any(args.count('-i') == 3 for args in commands))
        self.assertTrue(any('-filter_complex' in args for args in commands))
        for args in commands:
            with self.subTest(command=args):
                for opt in ('-filter_threads', '-filter_complex_threads'):
                    self.assertIn(opt, args)
                    self.assertEqual(args[args.index(opt) + 1], '1')
                # ffmpeg resets codec options after each input/output file.
                boundary = 0
                for idx, arg in enumerate(args):
                    if arg == '-i' or (arg.endswith('.jpg') and args[idx - 1] == '-y'):
                        options = args[boundary:idx]
                        self.assertIn('-threads', options)
                        self.assertEqual(options[options.index('-threads') + 1], '1')
                        boundary = idx + 2 if arg == '-i' else idx + 1


@unittest.skipUnless(IS_LINUX, 'live /proc checks are Linux-only')
class TestLiveLinux(unittest.TestCase):
    def test_private_file_permissions(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'secret'
            path.write_bytes(b'x')
            os.chmod(path, 0o600)
            self.assertTrue(native.private_path(path, exact=0o600))
            os.chmod(path, 0o644)
            self.assertFalse(native.private_path(path, exact=0o600))
            self.assertTrue(native.git_executable() is None or Path(native.git_executable()).is_file())

    def test_process_group_rss_self_tree(self):
        if 'DAFEIYU_TEST_STAT' in os.environ:
            # The trusted shim captured the live stat of this same PID.
            pid = str(os.getpid())
            row = os.environ['DAFEIYU_TEST_STAT']
            self.assertEqual(row.split()[0], pid)
            self.enterContext(patch.object(os, 'listdir', return_value=[pid]))
            self.enterContext(patch.object(Path, 'read_text', return_value=row))
        self.assertGreater(native.process_group_rss(os.getpid()), 0)

    def test_network_shape(self):
        seen = native.network()
        if seen is not None:
            ip, prefix, identity = seen
            self.assertTrue(0 <= prefix <= 32)
            self.assertTrue(len(identity) in (0, 32))

    def test_iface_addresses_parses_proc_net_dev(self):
        if 'DAFEIYU_TEST_DEV' in os.environ:
            # Parse the actual loopback record. Supply just the two ioctl
            # replies since even an unconnected IPv4 datagram is forbidden.
            import fcntl
            import socket
            probe = socket.socket(socket.AF_UNIX)
            self.addCleanup(probe.close)
            def query(fd, request, packed):
                self.assertEqual(fd, probe.fileno())
                self.assertEqual(packed.split(b'\0')[0], b'lo')
                ip = {0x8915: '127.0.0.1', 0x891B: '255.0.0.0'}[request]
                return bytes(20) + socket.inet_aton(ip)
            self.enterContext(patch.object(Path, 'read_text', return_value=os.environ['DAFEIYU_TEST_DEV']))
            self.enterContext(patch.object(socket, 'socket', return_value=probe))
            self.enterContext(patch.object(fcntl, 'ioctl', query))
        rows = native._iface_addresses()
        names = {name for name, _ip, _prefix in rows}
        self.assertIn('lo', names)


@unittest.skipUnless(IS_LINUX and FFMPEG and shutil.which('ffprobe'), 'needs Linux with ffmpeg and ffprobe')
class TestDecodeMedia(unittest.TestCase):
    def test_still_jpeg(self):
        result = native.decode_media('still', synthetic('jpeg'), 10)
        self.assertEqual(int.from_bytes(result[:4], 'big'), len(result) - 4)
        self.assertEqual(result[4:7], b'\xff\xd8\xff')

    def test_video_three_frames(self):
        result = native.decode_media('video', synthetic('mp4'), 10)
        self.assertIn(int.from_bytes(result[:4], 'big'), (2,))
        rest = result[4:]
        for _ in range(3):
            size = int.from_bytes(rest[:4], 'big')
            self.assertTrue(rest[4:7] == b'\xff\xd8\xff')
            rest = rest[4 + size:]
        self.assertEqual(rest, b'')

    def make(self, suffix, *args):
        with tempfile.TemporaryDirectory() as folder:
            out = Path(folder) / ('made' + suffix)
            subprocess.run([FFMPEG, '-v', 'error', '-f', 'lavfi', *args, str(out)], timeout=20, check=True)
            return out.read_bytes()

    def pixels(self, jpeg, *, at='0:0'):
        done = subprocess.run([FFMPEG, '-v', 'error', '-i', 'pipe:0', '-vf', f'crop=1:1:{at}', '-frames:v', '1',
                               '-f', 'rawvideo', '-pix_fmt', 'gray', 'pipe:1'], input=jpeg, capture_output=True, timeout=20)
        return done.stdout[0]

    def test_a_transparent_picture_gets_a_light_ground_and_is_not_enlarged(self):
        data = self.make('.png', '-i', 'color=c=black@0.0:s=64x48,format=rgba,drawbox=x=16:y=12:w=32:h=24:c=black:t=fill:replace=1',
                         '-frames:v', '1')
        jpeg = native.decode_media('still', data, 10)[4:]
        self.assertGreater(self.pixels(jpeg), 240)
        self.assertLess(self.pixels(jpeg, at='32:24'), 16)
        size = subprocess.run(['ffprobe', '-v', 'error', '-show_entries', 'stream=width,height', '-of', 'csv=p=0', '-'],
                              input=jpeg, capture_output=True, timeout=20).stdout
        self.assertEqual(size.strip(), b'64,48')

    def test_a_large_photo_is_scaled_without_drawing_on_it_first(self):
        data = self.make('.jpg', '-i', 'color=c=red:s=4000x3000', '-frames:v', '1')
        with patch.object(native, '_run', wraps=native._run) as run:
            jpeg = native.decode_media('still', data, 10)[4:]
        self.assertNotIn('overlay', ' '.join(map(str, run.call_args.args[0])))
        size = subprocess.run(['ffprobe', '-v', 'error', '-show_entries', 'stream=width,height', '-of', 'csv=p=0', '-'],
                              input=jpeg, capture_output=True, timeout=20).stdout
        self.assertEqual(size.strip(), b'1280,960')

    def test_videos_with_few_pictures_or_longer_sound_are_read(self):
        for name, args in (
            ('sound goes on', ['-i', 'testsrc=s=64x48:r=8:d=2', '-f', 'lavfi', '-i', 'sine=d=6', '-c:a', 'aac']),
            ('one picture a second', ['-i', 'testsrc=s=64x48:r=1:d=2']),
        ):
            with self.subTest(name):
                result = native.decode_media('video', self.make('.mp4', *args), 10)
                self.assertEqual(result.count(b'\xff\xd8\xff'), 3)

    def test_grid_gif(self):
        result = native.decode_media('grid', synthetic('gif'), 10)
        self.assertGreaterEqual(int.from_bytes(result[:4], 'big'), 2)
        self.assertEqual(int.from_bytes(result[4:8], 'big'), len(result) - 8)
        self.assertTrue(result[8:11] == b'\xff\xd8\xff')

    def test_video_uses_single_ffmpeg_call(self):
        clip = synthetic('mp4')
        calls = []
        real_run = native._run

        def spy(args, deadline, folder):
            calls.append(Path(args[0]).name)
            return real_run(args, deadline, folder)

        with patch.object(native, '_run', side_effect=spy):
            result = native.decode_media('video', clip, 10)
        self.assertEqual(int.from_bytes(result[:4], 'big'), 2)
        rest = result[4:]
        for _ in range(3):
            size = int.from_bytes(rest[:4], 'big')
            self.assertEqual(rest[4:7], b'\xff\xd8\xff')
            rest = rest[4 + size:]
        self.assertEqual(rest, b'')
        self.assertEqual(calls.count('ffmpeg'), 1, f'expected 1 ffmpeg call, got {calls}')

    def test_grid_gif_uses_single_ffmpeg_call(self):
        for frame_count, expected_cells in ((2, 2), (4, 4), (12, 9)):
            with tempfile.TemporaryDirectory() as folder:
                out = Path(folder) / 'sample.gif'
                subprocess.run(
                    [FFMPEG, '-y', '-f', 'lavfi', '-i', 'testsrc=s=64x48:r=4',
                     '-frames:v', str(frame_count), str(out)],
                    capture_output=True, timeout=20, check=True,
                )
                clip = out.read_bytes()
            calls = []
            real_run = native._run

            def spy(args, deadline, folder):
                calls.append(Path(args[0]).name)
                return real_run(args, deadline, folder)

            with patch.object(native, '_run', side_effect=spy):
                result = native.decode_media('grid', clip, 10)
            self.assertEqual(int.from_bytes(result[:4], 'big'), expected_cells)
            self.assertEqual(int.from_bytes(result[4:8], 'big'), len(result) - 8)
            self.assertEqual(result[8:11], b'\xff\xd8\xff')
            self.assertEqual(calls.count('ffmpeg'), 1, f'frame_count={frame_count} calls={calls}')

    def test_tile_frames_single_ffmpeg_call(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            frames = []
            for idx, size in enumerate(('64x48', '48x64', '32x32', '80x40')):
                path = root / f'f{idx}.jpg'
                subprocess.run(
                    [FFMPEG, '-y', '-f', 'lavfi', '-i', f'color=c=blue:s={size}',
                     '-frames:v', '1', str(path)],
                    capture_output=True, timeout=20, check=True,
                )
                frames.append(path)
            calls = []
            real_run = native._run

            def spy(args, deadline, folder_arg):
                calls.append(Path(args[0]).name)
                return real_run(args, deadline, folder_arg)

            with patch.object(native, '_run', side_effect=spy):
                jpeg = native._tile_frames(FFMPEG, frames, root, time.monotonic() + 10)
            self.assertEqual(jpeg[:3], b'\xff\xd8\xff')
            self.assertEqual(calls.count('ffmpeg'), 1, f'expected 1 ffmpeg call, got {calls}')

    def test_grid_rejects_inflated_ffprobe_and_bounds_ffmpeg_threads(self):
        with tempfile.TemporaryDirectory() as folder:
            one_frame = Path(folder) / 'one.gif'
            subprocess.run(
                [FFMPEG, '-y', '-f', 'lavfi', '-i', 'color=c=red:s=32x32',
                 '-frames:v', '1', str(one_frame)],
                capture_output=True, timeout=20, check=True,
            )
            clip = one_frame.read_bytes()
        real_run = native._run
        ffmpeg_cmds = []

        def fake_run(args, deadline, folder_arg):
            if Path(args[0]).name == 'ffprobe':
                return subprocess.CompletedProcess(args, 0, stdout=b'{"streams":[{"nb_read_frames":"4"}]}', stderr=b'')
            if Path(args[0]).name == 'ffmpeg':
                ffmpeg_cmds.append(list(args))
            return real_run(args, deadline, folder_arg)

        with patch.object(native, '_run', side_effect=fake_run):
            self.assertEqual(native.decode_media('grid', clip, 10), b'')
        self.assertTrue(ffmpeg_cmds)
        self.assertIn('-threads', ffmpeg_cmds[0])
        idx = ffmpeg_cmds[0].index('-threads')
        self.assertEqual(ffmpeg_cmds[0][idx + 1], '1')

    def test_grid_webp_with_anim_dump(self):
        encoders = subprocess.run([FFMPEG, '-hide_banner', '-encoders'], capture_output=True,
                                  text=True, timeout=10).stdout
        if 'libwebp' not in encoders and 'webp' not in encoders:
            self.skipTest('ffmpeg has no WebP encoder to build a fixture')
        if not shutil.which('anim_dump'):
            self.skipTest('anim_dump is not installed')
        result = native.decode_media('grid', synthetic('webp'), 10)
        self.assertGreaterEqual(int.from_bytes(result[:4], 'big'), 2)
        self.assertEqual(int.from_bytes(result[4:8], 'big'), len(result) - 8)
        self.assertEqual(result[8:11], b'\xff\xd8\xff')

    def test_grid_webp_without_anim_dump(self):
        encoders = subprocess.run([FFMPEG, '-hide_banner', '-encoders'], capture_output=True,
                                  text=True, timeout=10).stdout
        if 'libwebp' not in encoders and 'webp' not in encoders:
            self.skipTest('ffmpeg has no WebP encoder to build a fixture')
        from unittest.mock import patch
        real_which = shutil.which
        with patch.object(native.shutil, 'which', side_effect=lambda name, *a, **kw: None if name == 'anim_dump' else real_which(name, *a, **kw)):
            result = native.decode_media('grid', synthetic('webp'), 10)
        self.assertEqual(result, b'')

    @unittest.skipUnless(shutil.which('heif-enc') and shutil.which('heif-convert'), 'libheif tools required')
    def test_still_heic(self):
        with tempfile.TemporaryDirectory() as folder:
            jpg = Path(folder) / 'a.jpg'
            subprocess.run([FFMPEG, '-y', '-f', 'lavfi', '-i', 'color=c=blue:s=64x48',
                            '-frames:v', '1', str(jpg)], capture_output=True, timeout=20, check=True)
            heic = Path(folder) / 'a.heic'
            done = subprocess.run([shutil.which('heif-enc'), str(jpg), '-o', str(heic)],
                                  capture_output=True, timeout=20)
            if done.returncode or not heic.is_file():
                self.skipTest('heif-enc could not build a fixture')
            result = native.decode_media('still', heic.read_bytes(), 10)
            self.assertEqual(int.from_bytes(result[:4], 'big'), len(result) - 4)
            self.assertEqual(result[4:7], b'\xff\xd8\xff')


if __name__ == '__main__':
    unittest.main()
