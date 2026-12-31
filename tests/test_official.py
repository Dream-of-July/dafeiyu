"""Offline official updates, using the real release layout and private broker."""
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
import zipfile

from luo import official, outside, studio
from platforms import official_release as feed


def package(version='1.5.0', extra=()):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w', zipfile.ZIP_DEFLATED) as archive:
        archive.writestr('app/luo/__init__.py', f"__version__ = '{version}'\n")
        for name, body in extra:
            archive.writestr(name, body)
    return buf.getvalue()


def release(data=b'zip', version='1.5.0'):
    tag = 'v' + version
    name = 'dafeiyu-' + version.removesuffix('.0') + '.zip'
    base = 'https://github.com/Dream-of-July/dafeiyu/releases/'
    asset = dict(name=name, size=len(data), digest='sha256:' + hashlib.sha256(data).hexdigest(),
                 browser_download_url=base + 'download/' + tag + '/' + name)
    return dict(tag_name=tag, name='新版', body='更新', published_at='2026-01-01', html_url=base+'tag/'+tag,
                assets=[dict(asset, name=name[:-4]+'-windows-x64-preview.zip'), asset])


class Feed(unittest.TestCase):
    def test_versions_and_assets(self):
        info = feed.parse(release(version='1.10.0'), '1.9.0')
        self.assertTrue(info['newer'])
        self.assertFalse(feed.parse(release(version='1.9.1'), '1.10.0')['newer'])
        for tag in ('1.5.0', 'v1.5', 'v01.5.0', 'v1.5.0-alpha', 'v1.5.0+1', 'v1.x.0', 'v1.5.0\n'):
            with self.subTest(tag), self.assertRaises(ValueError):
                feed.parse(dict(release(), tag_name=tag), '1.4.0')
        for change in (dict(prerelease=True), dict(draft=True), dict(assets=release()['assets'][:1])):
            with self.assertRaises(ValueError):
                feed.parse(dict(release(), **change), '1.4.0')
        for change in (dict(digest=None), dict(digest='sha256:0'), dict(size=0), dict(size=True),
                       dict(size=(64 << 20)+1), dict(browser_download_url='https://github.com/a/b')):
            item = release()
            item['assets'][1].update(change)
            with self.assertRaises(ValueError):
                feed.parse(item, '1.4.0')

    def test_stable_latest_unchanged(self):
        item = release()
        with patch.object(feed, 'chunks', return_value=[json.dumps(item).encode()]) as chunks:
            result = feed.latest('1.4.0', beta=False)
            self.assertEqual(result, feed.parse(item, '1.4.0'))
            self.assertIs(result['beta'], False)
            self.assertIs(feed.public(result)['beta'], False)
            self.assertEqual(chunks.call_args.args[0], feed.API)
            chunks.return_value = [json.dumps(dict(item, prerelease=True)).encode()]
            with self.assertRaisesRegex(feed.Invalid, '没有找到正式发布的版本'):
                feed.latest('1.4.0', beta=False)
            for version, newer in [('2.9.0', False), ('2.11.0', True)]:
                chunks.return_value = [json.dumps(release(version=version)).encode()]
                self.assertIs(feed.latest('2.10.0', beta=False)['newer'], newer)

    def test_beta_selects_highest_eligible_numeric_version(self):
        def entry(version, **changes):
            data = dict(release(version=version), draft=False, prerelease=True)
            for asset in data['assets']:
                asset['browser_download_url'] = feed.RELEASES + 'download/v' + version + '/' + asset['name']
            return dict(data, **changes)

        older = entry('2.9.0')
        newest = entry('2.10.0')
        newest['assets'] = newest['assets'][1:]
        invalid = [entry('3.0.0', draft=True), entry('4.0.0', html_url='https://example.com'),
                   entry('5.0.0', assets=17), entry('6.0.0', tag_name='v6.0')]
        for version, change in [('7.0.0', dict(digest=None)), ('8.0.0', dict(size=257<<20)),
                                ('9.0.0', dict(browser_download_url='https://github.com/other'))]:
            data = entry(version)
            for asset in data['assets']:
                asset.update(change)
            invalid.append(data)
        with patch.object(feed, 'chunks', return_value=[json.dumps([newest, *invalid, older]).encode()]) as chunks:
            self.assertEqual(feed.latest('2.0.0', beta=True)['version'], '2.10.0')
            self.assertIs(feed.latest('2.0.0', beta=True)['beta'], True)
            self.assertEqual(feed.latest('2.0.0', windows=True, beta=True)['version'], '2.9.0')
            self.assertEqual(chunks.call_args.args[0], feed.API.removesuffix('/latest') + '?per_page=30')
            stable = entry('2.11.0', prerelease=False)
            chunks.return_value = [json.dumps([older, stable, newest]).encode()]
            for windows in (False, True):
                result = feed.latest('2.10.0', windows=windows, beta=True)
                self.assertEqual(result['version'], '2.11.0')
                self.assertIs(result['beta'], False)
                self.assertFalse(feed.latest('2.12.0', windows=windows, beta=True)['newer'])
            chunks.return_value = [json.dumps(invalid).encode()]
            for windows in (False, True):
                with self.assertRaisesRegex(feed.Invalid, '没有找到正式发布的版本'):
                    feed.latest('2.0.0', windows=windows, beta=True)

    def test_a_beta_comes_before_its_release(self):
        from windows import package
        order = ['2.2.5', '2.3.0-beta.1', '2.3.0-beta.2', '2.3.0-beta.10', '2.3.0', '2.3.1-beta.1', '2.3.1']
        for key in (feed.version_key, package.version_parts):
            self.assertEqual(sorted(reversed(order), key=key), order)
            for bad in ('2.3.0-beta', '2.3.0-beta.0', '2.3.0-beta.01', '2.3.0-beta.1000', '2.3.0-rc.1', '2.3-beta.1'):
                with self.subTest(bad), self.assertRaises(ValueError):
                    key(bad)
        def entry(version, early):
            data = dict(release(version=version), draft=False, prerelease=early)
            for asset in data['assets']:
                asset['browser_download_url'] = feed.RELEASES + 'download/v' + version + '/' + asset['name']
            return data
        beta, final = entry('2.3.0-beta.1', True), entry('2.3.0', False)
        for windows in (False, True):
            info = feed.parse(beta, '2.2.5', windows=windows, beta=True)
            self.assertEqual((info['version'], info['newer'], info['beta']), ('2.3.0-beta.1', True, True))
            self.assertTrue(feed.parse(final, '2.3.0-beta.1', windows=windows)['newer'])
            for data, early in ((beta, False), (dict(beta, prerelease=False), True), (dict(beta, prerelease=False), False)):
                with self.assertRaises(ValueError):
                    feed.parse(data, '2.2.5', windows=windows, beta=early)

    def test_destinations(self):
        for host in ('github.com', 'api.github.com', 'release-assets.githubusercontent.com'):
            feed.validate_url('https://' + host + '/x')
        for url in ('http://github.com', 'file:///x', 'https://evilgithubusercontent.com',
                    'https://github.com.evil.org', 'https://a@github.com', 'https://github.com:999',
                    'https://api.github.com@evil.com'):
            with self.subTest(url), self.assertRaises(ValueError):
                feed.validate_url(url)


class Application(unittest.TestCase):
    def test_cache_force_failure_and_unmanaged_editions(self):
        for platform, enabled in (('darwin', False), ('win32', True), ('linux', True)):
            with self.subTest(platform), patch.object(sys, 'platform', platform), \
                    patch.object(outside, 'enabled', return_value=enabled), \
                    patch.object(outside, 'call', side_effect=AssertionError), \
                    patch.object(feed, 'latest', return_value=feed.parse(release(), '1.4.0')) as latest, \
                    patch.object(time, 'monotonic', return_value=0) as clock:
                app = official.Official()
                self.assertEqual(app.state()['phase'], 'idle')
                latest.assert_not_called()
                result = app.check()
                self.assertTrue(result['available'])
                self.assertFalse(result['installable'])
                self.assertRaises(ValueError, app.start, '1.5.0')
                clock.return_value = 43199
                self.assertEqual(app.check(), result)
                latest.assert_called_once()
                clock.return_value = 43200
                app.check()
                self.assertEqual(latest.call_count, 2)
                latest.side_effect = OSError('private')
                failure = app.check(force=True)
                self.assertTrue(failure['error'])
                self.assertNotIn('private', failure['error'])
                latest.side_effect = None
                clock.return_value += 299
                self.assertEqual(app.check(), failure)
                clock.return_value += 1
                self.assertEqual(app.check()['error'], '')

    def test_channel_cache_and_inflight_switch(self):
        from platforms import capabilities
        entered, resume = threading.Event(), threading.Event()
        self.addCleanup(resume.set)

        def check(beta=False):
            if beta:
                entered.set()
                resume.wait(5)
            return dict(newer=beta, version='2.0.0' if beta else '1.5.0', beta=beta)

        app = official.Official()
        app.managed = True
        with patch.object(capabilities.BROKER_UPDATE, 'check', side_effect=check) as host:
            self.assertFalse(app.check()['available'])
            self.assertFalse(app.check()['available'])
            host.assert_called_once()
            results = []
            worker = threading.Thread(target=lambda: results.append(app.check(beta=True)))
            worker.start()
            try:
                self.assertTrue(entered.wait(2))
                app.invalidate()
            finally:
                resume.set()
                worker.join(5)
            self.assertEqual(results[0]['version'], '2.0.0')
            self.assertFalse(app.check()['available'])
            self.assertEqual(host.call_count, 3)
            self.assertTrue(app.check(beta=True)['available'])
            self.assertEqual(host.call_count, 4)
            self.assertTrue(app.check(beta=True)['channels'])
            self.assertEqual(host.call_count, 4)

    def test_route_uses_current_channel_and_stable_does_not_downgrade(self):
        from types import SimpleNamespace
        app = studio.Studio.__new__(studio.Studio)
        app.stop = threading.Event()
        app.controls = dict(beta=True)
        app.official = official.Official()
        app.official.managed = True
        handler = studio.Handler.__new__(studio.Handler)
        handler.server = SimpleNamespace(studio=app)
        stable = feed.parse(release(version='2.9.0'), '2.10.0')
        with patch.object(outside, 'call', return_value=stable) as call:
            self.assertTrue(handler._action('update-check', {})['channels'])
            call.assert_called_with('update_check', beta=True)
            handler._action('update-start', {'version': '2.11.0'})
            call.assert_called_with('update_start', version='2.11.0', beta=True)
            app.controls['beta'] = False
            self.assertFalse(handler._action('update-check', {})['available'])
            call.assert_called_with('update_check', beta=False)
            handler._action('update-start', {'version': '2.11.0'})
            call.assert_called_with('update_start', version='2.11.0', beta=False)

    def test_routes_do_not_require_qq_or_hold_mutex_for_check(self):
        from types import SimpleNamespace
        app = studio.Studio.__new__(studio.Studio)
        app.stop = threading.Event()
        app.controls = dict(beta=False)
        app.official = official.Official()
        app.official.managed = True
        handler = studio.Handler.__new__(studio.Handler)
        handler.server = SimpleNamespace(studio=app)
        with patch.object(outside, 'call', return_value=dict(newer=True, modified=True)) as call:
            self.assertTrue(handler._action('update-check', {})['modified'])
            self.assertTrue(handler._action('update-check', {'force': True})['installable'])
            self.assertEqual(call.call_count, 2)
            app.mutex = threading.Lock()
            handler._action('update-start', {'version': '1.5.0'})
            call.assert_called_with('update_start', version='1.5.0', beta=False)
            handler._action('update-state', {})
            call.assert_called_with('update_state')
            for route, args in [('check', {'force': 1}), ('check', {'url': 'x'}), ('state', {'path': ''}),
                                ('start', {}), ('start', {'version': '1.5.0', 'repo': 'x'})]:
                self.assertRaises(studio.Problem, handler._action, 'update-' + route, args)


@unittest.skipIf(sys.platform == 'win32', 'Mac release manager')
class Local(unittest.TestCase):
    def setUp(self):
        from test_selfupdate import load_manager, fake_tree
        self.temp = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.m = m = load_manager(self.temp / 'ALuo')
        m.prepare(install=True)
        self.source = fake_tree(self.temp / 'source')
        (self.source / 'luo/__init__.py').write_text("__version__ = '1.4.0'\n")
        self.old = m.stage(m.fingerprint(self.source), self.source)
        m.write(m.STATE, [self.old.name])
        self.b = m.broker.Broker(m, self.old, 28123, [])
        self.addCleanup(self.b.close)
        self.b.start()
        self.enterContext(patch.object(outside, '_control', self.b.client))
        updater = m._mac('updater')
        self.open = self.enterContext(patch.object(updater.feed, '_open', side_effect=self.open_fake))
        with patch.object(m, '_mac', return_value=updater):
            self.assertEqual(outside.call('update_state')['phase'], 'idle')
        self.update = self.b.official
        self.data = package()
        self.item = release(self.data)

    def open_fake(self, url, certificates):
        self.assertEqual(certificates, self.m.fence.CERTIFICATES)
        if url == feed.API:
            return io.BytesIO(json.dumps(self.item).encode())
        if url == feed.API.removesuffix('/latest') + '?per_page=30':
            return io.BytesIO(json.dumps([self.item]).encode())
        self.assertEqual(url, self.item['assets'][1]['browser_download_url'])
        return io.BytesIO(self.data)

    def run_update(self, version='1.5.0', **fields):
        result = outside.call('update_start', version=version, **fields)
        self.assertEqual(result['phase'], 'checking')
        self.update.worker.join(10)
        self.assertFalse(self.update.worker.is_alive())
        self.assertFalse(list((self.m.ROOT / 'staging').glob('*')))
        return outside.call('update_state')

    def test_broker_whitelist_and_modified(self):
        for op in ('update_check', 'update_start', 'update_state'):
            for key in ('url', 'repo', 'path'):
                self.assertRaises(ValueError, outside.call, op, **{key: 'x'})
        for version in (None, {}, 'v1.5.0', '1.5.0-beta'):
            self.assertRaises(ValueError, outside.call, 'update_start', version=version)
        self.open.assert_not_called()
        self.item['body'] = '🐟' * 20001
        info = outside.call('update_check')
        self.assertFalse(info['modified'])
        self.assertEqual(len(info['notes']), 20000)
        self.assertEqual(info['current'], '1.4.0')
        self.assertNotIn('download', info)
        self.m.write(self.m.ROOT / 'release-notes.json', {self.old.name: dict(note='selfupdate p')})
        self.assertTrue(outside.call('update_check')['modified'])

    def test_broker_beta_and_recheck(self):
        self.item.update(draft=False, prerelease=True)
        with self.assertRaisesRegex(ValueError, '没有找到正式发布的版本'):
            outside.call('update_check')
        self.open.reset_mock()
        for op, fields in [('update_check', {}), ('update_start', {'version': '1.5.0'})]:
            for value in (None, 1, 'true'):
                with self.assertRaises(ValueError):
                    outside.call(op, beta=value, **fields)
        self.open.assert_not_called()
        self.assertTrue(outside.call('update_check', beta=True)['beta'])
        self.item = dict(release(self.data, '1.5.1'), draft=False, prerelease=True)
        with patch.object(self.m, 'install_tree') as stage:
            outside.call('update_start', version='1.5.0', beta=True)
            self.update.worker.join(10)
            self.assertEqual(self.update.state()['phase'], 'failed')
            self.assertIn('版本信息有变化', self.update.state()['reason'])
            stage.assert_not_called()
        # The accepted beta can be downloaded and staged through the same trusted path.
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, 'w') as archive:
            for path in self.m.contents(self.source):
                data = (self.source / path).read_bytes()
                archive.writestr('app/' + str(path), data.replace(b"'1.4.0'", b"'1.5.0'") if str(path) == 'luo/__init__.py' else data)
        self.data = buf.getvalue()
        self.item = dict(release(self.data), draft=False, prerelease=True)
        with patch.object(self.m, 'warm_release'), patch.object(subprocess, 'Popen') as launch:
            launch.return_value.poll.return_value = None
            self.assertEqual(self.run_update(beta=True)['phase'], 'installing')
            launch.assert_called_once()

    def test_recheck_and_invalid_downloads_never_stage(self):
        with patch.object(self.m, 'install_tree') as stage:
            for version, requested in [('1.5.1', '1.5.0'), ('1.4.0', '1.4.0'), ('1.3.0', '1.3.0')]:
                self.item = release(self.data, version)
                self.assertEqual(self.run_update(requested)['phase'], 'failed')
            self.assertEqual(self.open.call_count, 3)
            for changes in [dict(size=len(self.data)-1), dict(size=len(self.data)+1),
                            dict(digest='sha256:'+'0'*64), dict(digest=None)]:
                self.item = release(self.data)
                self.item['assets'][1].update(changes)
                self.assertEqual(self.run_update()['phase'], 'failed')
            self.data = package('1.5.1')
            self.item = release(self.data)
            self.assertIn('版本号', self.run_update()['reason'])
            stage.assert_not_called()

    def test_observation_busy_and_cancellation(self):
        m = self.m
        with self.b.update, self.assertRaisesRegex(ValueError, '正在安装'):
            outside.call('update_start', version='1.5.0')
        with m.lock('manage.lock'), self.assertRaisesRegex(ValueError, '正在安装'):
            outside.call('update_start', version='1.5.0')
        m.write(m.PENDING, dict(from_release=self.old.name, to_release='1.0-'+'b'*20))
        with self.assertRaisesRegex(ValueError, '观察期'):
            outside.call('update_start', version='1.5.0')
        m.PENDING.unlink()
        wait, entered = threading.Event(), threading.Event()
        self.addCleanup(wait.set)

        def block(url, certificates):
            entered.set()
            wait.wait(5)
            return self.open_fake(url, certificates)

        self.open.side_effect = block
        outside.call('update_start', version='1.5.0')
        self.assertTrue(entered.wait(1))
        with self.assertRaisesRegex(ValueError, '正在更新'):
            outside.call('update_start', version='1.5.0')
        with self.assertRaises(ValueError):
            outside.call('install', ticket='not-issued', patch_id='patch')
        with self.assertRaises(ValueError):
            outside.call('install', path='x')
        self.b.done.set()
        self.update.worker.join(2)
        self.assertIn('取消', self.update.state()['reason'])
        wait.set()

    def test_disconnect_retry_warm_and_handoff(self):
        m = self.m
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, 'w') as archive:
            for path in m.contents(self.source):
                data = (self.source / path).read_bytes()
                archive.writestr('app/' + str(path), data.replace(b"'1.4.0'", b"'1.5.0'") if str(path) == 'luo/__init__.py' else data)
        self.data = buf.getvalue()
        self.item = release(self.data)
        (self.old / 'luo/_sdk_local.json').write_bytes(b'{}')
        self.old = m.stage(m.fingerprint(self.old), self.old)
        self.b.release = self.old
        m.write(m.STATE, [self.old.name])

        class Broken(io.BytesIO):
            def read1(self, size):
                if self.tell():
                    raise ConnectionResetError
                return self.read(10)

        self.open.side_effect = [io.BytesIO(json.dumps(self.item).encode()), Broken(self.data)]
        result = self.run_update()
        self.assertEqual((result['phase'], result['received']), ('failed', 10))
        self.open.side_effect = self.open_fake
        with patch.object(m, 'warm_release', side_effect=m.Failure('fail')), patch.object(subprocess, 'Popen') as launch:
            self.assertEqual(self.run_update()['phase'], 'failed')
            launch.assert_not_called()
        with patch.object(m, 'warm_release') as warm, patch.object(subprocess, 'Popen') as launch:
            launch.return_value.poll.return_value = None
            self.assertEqual(self.run_update()['phase'], 'installing')
            warm.assert_called_once()
            launch.assert_called_once()
            target = warm.call_args.args[0]
            self.assertEqual((target / 'luo/_sdk_local.json').read_bytes(), b'{}')
            args, opts = launch.call_args
            self.assertEqual(args[0][3:], [str(target / 'mac/manager.py'), 'install', '--no-open', '--port', '28123'])
            self.assertTrue(opts['start_new_session'])
            self.assertEqual(opts['env']['ALUO_ROOT'], str(m.ROOT))
            self.assertEqual(m.read(m.STATE), [self.old.name])
            self.assertFalse(m.PENDING.exists())
        m.append_install_log(dict(new=target.name, result='fell_back'))
        again = type(self.update)(self.b)
        self.assertIn('恢复原版本', again.state()['reason'])

    def test_open_instead_of_downgrade_and_repeat_install(self):
        from types import SimpleNamespace
        m = self.m
        with patch.object(m, 'SOURCE', self.source), patch.object(m, 'warm_release') as warm, \
                patch.object(m, 'start', return_value='running') as start, patch.object(m, 'prune'), \
                patch.object(m, 'confirm_stopped'), patch('builtins.print') as output:
            for version in ('1.3.9', '1.4.0', 'missing', '1.10.0'):
                (self.source / 'luo/__init__.py').write_text(f"__version__ = '{version}'\n")
                m.write(m.STATE, [self.old.name])
                m.run(SimpleNamespace(action='install', check=False, port=28123, no_open=True))
                if version == '1.3.9':
                    output.assert_any_call('这台 Mac 上已是 1.4.0，比这个文件夹里的 1.3.9 新')
                    warm.assert_not_called()
                    self.assertEqual(start.call_args.args[0], self.old.name)
                    self.assertEqual(m.read(m.STATE), [self.old.name])
                else:
                    warm.assert_called_once()
                    warm.reset_mock()
            for installed, here, kept in (('2.3.0-beta.2', '2.3.0-beta.1', True), ('2.3.0-beta.2', '2.3.0', False),
                                          ('2.3.0', '2.3.0-beta.2', True)):
                with patch.object(m, 'public_version', side_effect=[installed, here]):
                    m.write(m.STATE, [self.old.name])
                    m.run(SimpleNamespace(action='install', check=False, port=28123, no_open=True))
                self.assertEqual(warm.called, not kept, (installed, here))
                warm.reset_mock()
            (self.source / 'luo/__init__.py').write_text("__version__ = '2.3.0-beta.1'\n")
            self.assertEqual(m.public_version(self.source), '2.3.0-beta.1')


@unittest.skipIf(sys.platform == 'win32', 'Mac package checks')
class Archives(unittest.TestCase):
    def setUp(self):
        from mac import updater
        self.u = updater
        self.temp = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()

    def extract(self, data):
        with tempfile.TemporaryDirectory(dir=self.temp) as root:
            return self.u.unpack(io.BytesIO(data), Path(root), lambda: False)

    def test_bad_names_types_and_limits(self):
        for name in ('/absolute', 'app/../x', 'app/dir/../../escape', 'app/./a', 'app//a', 'app\\x',
                     'app/a\\b', 'C:/x', 'app', 'second/x', 'app/LUO/__init__.py'):
            with self.subTest(name), self.assertRaises(ValueError):
                self.extract(package(extra=[(name, 'x')]))
        for kind in (stat.S_IFLNK, stat.S_IFCHR, stat.S_IFBLK, stat.S_IFIFO, stat.S_IFSOCK, stat.S_IFDIR):
            entry = zipfile.ZipInfo('app/evil')
            entry.external_attr = (kind | 0o700) << 16
            with self.subTest(kind), self.assertRaises(ValueError):
                self.extract(package(extra=[(entry, 'x')]))
        with self.assertWarns(UserWarning):
            duplicate = package(extra=[('app/foo', 'x'), ('app/foo', 'y')])
        self.assertRaises(ValueError, self.extract, duplicate)
        encrypted = bytearray(package())
        encrypted[encrypted.index(b'PK\x01\x02')+8] |= 1
        self.assertRaises(ValueError, self.extract, encrypted)
        with patch.object(self.u, 'FILES', 1), self.assertRaises(ValueError):
            self.extract(package(extra=[('app/a', 'x')]))
        with patch.object(self.u, 'EXPANDED', 100), self.assertRaises(ValueError):
            self.extract(package(extra=[('app/a', 'x'*10000)]))

    def test_local_catalog_is_bounded_and_never_overwrites_package(self):
        old, tree = self.temp / 'old', self.temp / 'tree'
        for folder in (old, tree):
            (folder / 'luo').mkdir(parents=True)
        source, target = (folder / 'luo/_sdk_local.json' for folder in (old, tree))
        source.write_bytes(b'local')
        with patch.object(self.u, 'SDK_LIMIT', 4), self.assertRaises(ValueError):
            self.u.carry_sdk(old, tree)
        target.write_bytes(b'new')
        self.u.carry_sdk(old, tree)
        self.assertEqual(target.read_bytes(), b'new')
        source.unlink()
        source.symlink_to(tree)
        target.unlink()
        self.assertRaises(OSError, self.u.carry_sdk, old, tree)


class Transport(unittest.TestCase):
    def test_redirects_and_default_proxy(self):
        from unittest.mock import Mock
        from urllib.request import Request
        with self.assertRaises(feed.Invalid):
            feed._Redirect().http_error_302(Request(feed.API), io.BytesIO(), 302, '', {'Location': 'https://evil.org'})
        with self.assertRaises(feed.Invalid):
            feed._Redirect().http_error_302(Request(feed.API), io.BytesIO(), 302, '', {'Location': 'http://github.com'})
        empty, fallback = Mock(), Mock()
        empty.cert_store_stats.return_value = {'x509_ca': 0}
        with patch.object(feed.ssl, 'create_default_context', side_effect=[empty, fallback]) as contexts, \
                patch.object(feed.request, 'ProxyHandler') as proxy, patch.object(feed.request, 'build_opener') as build:
            opener = build.return_value
            opener.open.return_value.status = 200
            feed._open(feed.API, ('bundle',))
            proxy.assert_called_once_with()
            contexts.assert_called_with(cafile='bundle')
            self.assertIs(build.call_args.args[-1]._context, fallback)
            self.assertEqual(opener.open.call_args.kwargs['timeout'], 20)
            self.assertEqual(opener.open.call_args.args[0].get_header('User-agent'), 'Release-Updater/1.0')

    def test_missing_issuer_retries_with_verification_but_wrong_host_does_not(self):
        from unittest.mock import Mock
        for code in (20, 62):
            bad = feed.ssl.SSLCertVerificationError()
            bad.verify_code = code
            context = Mock()
            context.cert_store_stats.return_value = {'x509_ca': 1}
            with patch.object(feed.ssl, 'create_default_context', return_value=context) as contexts, \
                    patch.object(feed, '_request', side_effect=[feed.error.URLError(bad), 'valid']):
                if code == 20:
                    self.assertEqual(feed._open(feed.API, ('bundle',)), 'valid')
                    contexts.assert_called_with(cafile='bundle')
                else:
                    self.assertRaises(feed.error.URLError, feed._open, feed.API, ('bundle',))
                    contexts.assert_called_once_with()

    def test_deadline_even_if_headers_stall(self):
        wait = threading.Event()
        with patch.object(feed, '_open', side_effect=lambda *_: (wait.wait(5), io.BytesIO())[1]):
            try:
                with self.assertRaisesRegex(feed.Invalid, '超时'):
                    list(feed.chunks(feed.API, (), lambda: False, .05))
            finally:
                wait.set()


# Only the fixture supervisor substitutes transport. The real Studio, broker,
# installer and restored supervisor all run from their respective releases.
OFFLINE = """
import io
def fixture(url, certificates):
    root = Path(os.environ['ALUO_ROOT'])
    return io.BytesIO((root / ('latest.json' if url == feed.API else 'fixture.zip')).read_bytes())
feed._open = fixture
"""


class Installation(unittest.TestCase):
    def test_real_switch_rollback_and_failed_start(self):
        if sys.platform != 'darwin':
            self.skipTest('Mac release manager')
        from mac import fence
        if not fence.check():
            self.skipTest('sandbox-exec cannot apply a deny profile')
        from test_selfupdate import APP, SLOW, free_port, load_manager
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        m = load_manager(tmp / 'ALuo')
        self.port = free_port()
        self.assertNotIn(self.port, fence.HOST_PORTS)
        source = tmp / 'source'
        for rel in m.contents(APP):
            (source / rel).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(APP / rel, source / rel)
        with (source / 'mac/updater.py').open('a') as out:
            out.write(OFFLINE)
        version = source / 'luo/__init__.py'
        version.write_text("__version__ = '1.4.0'\n")
        env = dict(os.environ, ALUO_ROOT=str(m.ROOT), HOME=str(tmp), TMPDIR=str(tmp))

        def cli(action):
            done = subprocess.run([sys.executable, '-I', '-B', str(source / 'mac/manager.py'),
                                   action, '--no-open', '--port', str(self.port)],
                                  env=env, cwd=source, capture_output=True, text=True, timeout=210*SLOW)
            self.assertEqual(done.returncode, 0, done.stderr)
            return done.stdout

        self.addCleanup(cli, 'stop')
        cli('install')
        old = m.current_release()
        marker = m.HOME / 'offline-fixture'
        marker.write_bytes(b'kept')
        before = m.HOME.stat()
        for broken in (False, True):
            with zipfile.ZipFile(m.ROOT / 'fixture.zip', 'w', zipfile.ZIP_DEFLATED) as archive:
                for rel in m.contents(source):
                    body = (source / rel).read_bytes()
                    if rel == Path('luo/__init__.py'):
                        body = b"__version__ = '1.5.0'\n"
                    if broken and rel == Path('luo/studio.py'):
                        body = b"if __name__ == '__main__': raise SystemExit(7)\n"
                    archive.writestr('dafeiyu-1.5/' + rel.as_posix(), body)
            m.write(m.ROOT / 'latest.json', release((m.ROOT / 'fixture.zip').read_bytes()))
            checked = self.post('update-check', {'force': True})
            self.assertTrue(checked['available'], checked)
            self.assertTrue(checked['installable'])
            self.post('update-start', {'version': '1.5.0'})
            state = {}
            end = time.monotonic() + 210*SLOW
            while time.monotonic() < end:
                try:
                    state = self.post('update-state', {})
                    if state['phase'] in ('done', 'failed'):
                        break
                except (OSError, ValueError):
                    pass
                time.sleep(.2)
            self.assertEqual(state.get('phase'), 'failed' if broken else 'done', state)
            self.assertTrue(m.healthy(self.port))
            self.assertTrue(os.path.samestat(before, m.HOME.stat()))
            self.assertEqual(marker.read_bytes(), b'kept')
            self.assertFalse(m.PENDING.exists())
            if not broken:
                new = m.current_release()
                self.assertNotEqual(new, old)
                self.assertEqual(m.read(m.STATE), [old, new])
                self.assertEqual(m.public_version(m.release(new)), '1.5.0')
                self.assertIn('这台 Mac 上已是 1.5.0', cli('install'))
                self.assertEqual(m.current_release(), new)
                cli('rollback')
                self.assertEqual(self.post('update-state', {})['phase'], 'idle')
            else:
                self.assertIn('恢复原版本', state['reason'])
                self.assertEqual(json.loads((m.ROOT / 'install.log').read_text().splitlines()[-1])['result'], 'fell_back')
            self.assertEqual(m.current_release(), old)
            self.assertEqual(m.read(m.STATE), [old])
            self.assertTrue(m.healthy(self.port))

    def post(self, route, params):
        import http.client
        import re
        conn = http.client.HTTPConnection('127.0.0.1', self.port, timeout=5)
        try:
            conn.request('GET', '/')
            page = conn.getresponse().read()
            match = re.search(rb'<meta name="token" content="([^"]+)">', page)
            if not match:
                raise ValueError('starting')
            conn.request('POST', '/api/'+route, json.dumps(params),
                         {'Origin': 'http://127.0.0.1:'+str(self.port), 'X-ALuo': match[1].decode(),
                          'Content-Type': 'application/json'})
            response = conn.getresponse()
            result = json.loads(response.read())
            self.assertEqual(response.status, 200, result)
            return result
        except http.client.HTTPException as exc:
            raise OSError from exc
        finally:
            conn.close()
