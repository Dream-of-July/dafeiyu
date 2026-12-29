"""Deployment markers and public gates, without a real supervisor or network."""
import ast
from dataclasses import replace
from pathlib import Path
import sys
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from luo import file_read, forge, official, onboarding, outside, preview_image, studio
from platforms import capabilities, native


class Platforms(unittest.TestCase):
    def test_deployments(self):
        for system, marks, name, frames, animation in (
            ('darwin', {}, '', 36, True),
            ('win32', {'native_runtime': object()}, 'Windows', 3, False),
            ('linux', {'edition': ('Docker', ['工具工坊', '自我更新'])}, 'Docker', 3, True),
        ):
            with self.subTest(system), patch.object(sys, 'platform', system), \
                    patch.object(outside, 'enabled', return_value=True), patch.object(outside, 'call') as call:
                app = SimpleNamespace(**marks, stop=threading.Event(), halt=threading.Event(), wiring='missing')
                profile = capabilities.for_app(app)
                mac = system == 'darwin'
                self.assertEqual((profile.setup is not None, profile.update is not None, profile.workshop,
                                  profile.self_update, profile.file_read, profile.sticker_look), (mac,) * 6)
                self.assertEqual((profile.video_frames, profile.animation), (frames, animation))
                self.assertEqual(forge.port(app), name)
                self.assertEqual(forge.Forge.buildable(SimpleNamespace(app=app)), mac)
                setup = onboarding.Onboarding(app)
                self.assertEqual(setup._managed(), mac)
                updates = official.Official()
                self.assertEqual(updates.managed, mac)
                if not mac:
                    self.assertEqual(setup.state(), dict(step='elsewhere', platform=name))
                    self.assertRaises(studio.Problem, setup.connect, '', '')
                    self.assertEqual(file_read.convert('input', 'output', 'x')['code'], 'unsupported')
                    self.assertEqual(updates.state()['phase'], 'idle')
                    self.assertRaises(ValueError, updates.start, '1.5.0')
                call.assert_not_called()

    def test_development_and_marker_precedence(self):
        app = SimpleNamespace()
        with patch.object(sys, 'platform', 'darwin'), patch.object(outside, 'enabled', return_value=False):
            profile = capabilities.for_app(app)
            self.assertTrue(profile.workshop and profile.self_update)
            self.assertFalse(profile.setup or profile.update or profile.file_read)
        with patch.object(sys, 'platform', 'linux'), patch.object(outside, 'enabled', return_value=True):
            self.assertTrue(capabilities.for_app(app).workshop)  # Linux alone is not the Docker edition.
        with patch.object(sys, 'platform', 'darwin'), patch.object(outside, 'enabled', return_value=True):
            app.edition = ('Docker', [])
            self.assertFalse(capabilities.for_app(app).setup)
            app.native_runtime = object()
            self.assertEqual(forge.port(app), 'Windows')
            self.assertFalse(capabilities.for_app(app).workshop)

    def test_media_gates(self):
        from test_moving_pictures import gif, RED, BLUE
        from test_qq_clips import VIDEO
        data = gif([RED, BLUE])
        for system in ('win32', 'linux'):
            with self.subTest(system), patch.object(sys, 'platform', system), \
                    patch.object(native, 'IMAGE_TOOLS', True), \
                    patch.object(native, 'decode_media', create=True, return_value=b'') as decode:
                self.assertEqual(preview_image.look(data), '')
                self.assertEqual(preview_image.preview(data, short=768), b'')
                decode.assert_not_called()
                self.assertEqual(preview_image.grid(data), b'')
                if system == 'linux':
                    decode.assert_called_once_with('grid', data, 8)
                else:
                    decode.assert_not_called()
                decode.reset_mock()
                with self.assertLogs(preview_image.__name__, 'WARNING'):
                    self.assertEqual(preview_image.film(VIDEO, 2), [])
                decode.assert_called_once_with('video', VIDEO, 2)

    def test_missing_decoder(self):
        with patch.object(native, 'IMAGE_TOOLS', False):
            media = capabilities.media()
            self.assertEqual(media.video_frames, 0)
            self.assertFalse(media.animation or media.sticker_look)

    def test_windows_image_labels_follow_actual_decoder(self):
        from platforms import image_codecs
        app = SimpleNamespace(native_runtime=object(), phones=None)
        profile = replace(capabilities.WINDOWS, workshop=True, self_update=True, animation=True)

        def run(decode):
            with patch.object(capabilities, '_windows', return_value=profile), \
                    patch.object(native, 'IMAGE_TOOLS', True), \
                    patch.object(capabilities, 'decoder', return_value=decode):
                capabilities.limits(app)
                for thread in threading.enumerate():
                    if thread.name == 'image-codecs':
                        thread.join(5)
                return capabilities.limits(app)[1]

        def supported(*args):
            return b'\xff\xd8\xff'

        self.assertEqual(run(supported), ['手机访问'])

        calls = []

        def no_jp2(operation, blob, seconds):
            calls.append(operation)
            return b'' if preview_image.kind(blob) == 'jp2' else b'\xff\xd8\xff'

        self.assertEqual(run(no_jp2), ['手机访问', 'JP2'])
        self.assertEqual(len(calls), 3)
        run(no_jp2)
        self.assertEqual(len(calls), 3)

        self.assertEqual(run(lambda *args: b''), ['手机访问'] + image_codecs.ALL_LABELS)

        def broken(*args):
            raise OSError('decoder down')

        self.assertEqual(run(broken), ['手机访问'] + image_codecs.ALL_LABELS)
        self.assertEqual(run(None), ['手机访问'] + image_codecs.ALL_LABELS)
        with patch.object(capabilities, '_windows', return_value=profile), \
                patch.object(native, 'IMAGE_TOOLS', False):
            self.assertEqual(capabilities.limits(app)[1], ['手机访问', '特殊图片格式', '视频画面'])

    def test_image_check_never_holds_up_the_page_and_looks_again(self):
        from platforms import image_codecs
        going, calls = threading.Event(), []

        def slow(operation, blob, seconds):
            calls.append(preview_image.kind(blob))
            going.wait(5)
            return b'\xff\xd8\xff' if installed and calls[-1] != 'jp2' else b''

        def settle():
            going.set()
            for thread in threading.enumerate():
                if thread.name == 'image-codecs':
                    thread.join(5)

        installed = False
        for _ in range(20):  # the supervisor asks again and again while she starts
            self.assertEqual(image_codecs.missing(slow), ())
        self.assertLessEqual(len(calls), 1)
        settle()
        self.assertEqual(image_codecs.missing(slow), tuple(image_codecs.ALL_LABELS))
        self.assertEqual(len(calls), 3)
        installed = True
        with patch.object(image_codecs.time, 'monotonic', return_value=image_codecs.time.monotonic() + image_codecs.AGAIN + 1):
            image_codecs.missing(slow)
            settle()
            self.assertEqual(image_codecs.missing(slow), ('JP2',))
        self.assertEqual(len(calls), 6)

    def test_shared_gates_use_the_declarations(self):
        root = Path(__file__).resolve().parents[1] / 'luo'
        for name in ('studio', 'onboarding', 'official', 'file_read', 'forge', 'chats', 'hearing',
                     'web_search_hosted', 'preview_image', 'avatars', 'exemplars', 'autowire'):
            tree = ast.parse((root / (name + '.py')).read_text(encoding='utf8'))
            for node in ast.walk(tree):
                if isinstance(node, ast.Attribute) and isinstance(node.ctx, ast.Load):
                    self.assertNotIn(ast.unparse(node), ('sys.platform', 'outside.enabled'), name)
                    self.assertNotIn(node.attr, ('native_runtime', 'edition'), name)
                if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == 'getattr':
                    self.assertNotIn(getattr(node.args[1], 'value', None), ('native_runtime', 'edition'), name)
