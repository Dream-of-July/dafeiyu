import hashlib
import io
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch
import zipfile

from platforms import official_release as feed
from windows import lifecycle, updater
from test_windows_service import bundle, channel


def release(body, version='1.6.0'):
    name = f'dafeiyu-{version.removesuffix(".0")}-windows-x64-preview.zip'
    return dict(tag_name='v'+version, html_url=feed.RELEASES+'tag/v'+version, draft=False, prerelease=False,
                assets=[dict(name=name, size=len(body), digest='sha256:'+hashlib.sha256(body).hexdigest(),
                             browser_download_url=feed.RELEASES+'download/v'+version+'/'+name)])


class Official(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.app = lifecycle.Installation(self.folder/'install', create=True)
        self.trial = self.enterContext(patch.object(self.app, '_trial'))
        self.enterContext(patch.object(self.app, '_shortcuts'))
        self.app.install(*bundle(self.folder, '1.5.0'))
        self.trial.reset_mock()
        self.restart = Mock()
        self.app.updates = self.manager = updater.Manager(self.app)
        self.manager.attach(self.restart)
        self.addCleanup(self.manager.close)
        data = io.BytesIO()
        with zipfile.ZipFile(data, 'w') as out:
            out.write(bundle(self.folder, '1.6.0')[0], 'Dafeiyu/release.zip')
            out.writestr('Dafeiyu/Install-Dafeiyu.cmd', 'never execute')
        self.body = data.getvalue()
        self.doc = release(self.body)
        self.enterContext(patch.object(feed, 'chunks', self.chunks))

    def chunks(self, url, certs, cancelled, seconds):
        if url == feed.API:
            yield json.dumps(self.doc).encode()
        elif url == feed.API.removesuffix('/latest') + '?per_page=30':
            yield json.dumps([self.doc]).encode()
        else:
            self.assertEqual(url, self.doc['assets'][0]['browser_download_url'])
            yield self.body

    def test_only_official_windows(self):
        for change in [dict(prerelease=True), dict(draft=True), dict(html_url='https://example.com'),
                       dict(assets=self.doc['assets']*2), release(b'a', '1.0.23')]:
            self.assertRaises(feed.Invalid, feed.parse, self.doc | change, '1.5.0', windows=True)
        self.assertRaises(feed.Invalid, feed.parse, self.doc, '1.0.234', windows=True)
        for change in [dict(size=True), dict(size=257<<20), dict(name='dafeiyu-1.6.zip'),
                       dict(browser_download_url='https://github.com/elsewhere'), dict(digest=None)]:
            doc = self.doc | dict(assets=[self.doc['assets'][0] | change])
            self.assertRaises(feed.Invalid, feed.parse, doc, '1.5.0', windows=True)

    def test_beta_channel_rechecks_through_broker(self):
        self.doc['prerelease'] = True
        with channel({}, updates=self.manager) as (client, _):
            page = updater.Updates(client)
            with self.assertRaisesRegex(ValueError, '没有找到正式发布的版本'):
                page.check()
            self.assertTrue(page.check(beta=True)['beta'])
            with self.assertRaises(ValueError):
                client.manage('update', 'check')
            for value in (None, 'true', 1):
                for action, fields in [('check', {}), ('install', {'version': '1.6.0'})]:
                    with self.assertRaises(ConnectionError):
                        client.manage('update', action, dict(fields, beta=value))
            self.doc = dict(release(self.body, '1.6.1'), prerelease=True)
            page.install('1.6.0', beta=True)
            self.manager.job.join(5)
            self.assertEqual(page.state()['phase'], 'failed')
            self.assertIn('版本信息有变化', page.state()['reason'])
            self.assertEqual(self.app._state()['active']['version'], '1.5.0')
            self.restart.assert_not_called()
            self.doc = dict(release(self.body), prerelease=True)
            page.install('1.6.0', beta=True)
            self.manager.job.join(5)
            self.assertEqual(page.state()['phase'], 'installing')
            self.assertEqual(self.app._state()['active']['version'], '1.6.0')
            self.restart.assert_called_once()
            self.doc = release(self.body, '1.5.0')
            self.assertFalse(page.check()['newer'])

    def test_managed_update_rechecks_and_keeps_previous(self):
        with channel({}, updates=self.manager) as (client, _), lifecycle.locked(self.app.runtime):
            page = updater.Updates(client)
            info = page.check()
            self.assertTrue(info['newer'])
            self.assertNotIn('download', info)
            self.assertEqual(page.install('1.6.0')['phase'], 'checking')
            self.manager.job.join(5)
            self.restart.assert_called_once()
            self.trial.assert_called_once()
            self.assertEqual(page.state()['phase'], 'installing')
            self.assertEqual(page.state()['received'], len(self.body))
            self.assertEqual(self.app._state()['previous']['version'], '1.5.0')
            self.manager.confirm('1.5.0')
            self.assertEqual(page.state()['phase'], 'installing')
            self.manager.confirm('1.6.0')
            self.assertEqual(page.state()['phase'], 'done')
            self.app._go_back(self.app._state())
            self.assertEqual(page.state()['phase'], 'failed')

    def test_next_update_is_refused_with_reason_while_done_is_on_trial(self):
        with channel({}, updates=self.manager) as (client, _):
            page = updater.Updates(client)
            page.install('1.6.0')
            self.manager.job.join(5)
            self.manager.confirm('1.6.0')
            selected = self.app._state()
            self.assertTrue(page.state()['probation'])
            with self.assertRaisesRegex(ValueError, '正在更新，请稍后再试。'):
                page.install('1.7.0')
            self.assertEqual(page.state()['phase'], 'done')
            self.assertEqual(self.app._state(), selected)
            self.assertTrue(self.app._on_trial(selected))
            self.assertTrue(self.app._release(selected['previous']).is_dir())

    def test_retry_of_a_rolled_back_version_does_not_reuse_the_old_failure(self):
        self.manager.install('1.6.0')
        self.manager.job.join(5)
        self.manager.confirm('1.6.0')
        self.app._go_back(self.app._state())
        self.assertEqual(self.manager.state()['phase'], 'failed')
        entered, resume = threading.Event(), threading.Event()

        def pause_trial(_):
            entered.set()
            resume.wait(5)

        self.trial.side_effect = pause_trial
        self.manager.install('1.6.0')
        try:
            self.assertTrue(entered.wait(5))
            self.assertEqual(self.manager.state()['phase'], 'installing')
        finally:
            resume.set()
            self.manager.job.join(5)
        self.manager.confirm('1.6.0')
        self.assertEqual(self.manager.state()['phase'], 'done')
        self.assertTrue(self.manager.state()['probation'])

    def fail(self, version='1.6.0'):
        self.manager.install(version)
        self.manager.job.join(5)
        self.assertEqual(self.manager.state()['phase'], 'failed')
        self.assertTrue(self.manager.state()['reason'])
        self.assertNotIn('private', self.manager.state()['reason'])
        self.assertEqual(self.app._state()['active']['version'], '1.5.0')
        self.restart.assert_not_called()

    def test_bad_package_wrong_version_and_disk_full(self):
        self.fail('1.7.0')
        with patch.object(updater, '_download', side_effect=OSError(28, 'private')):
            self.fail()
        with patch.object(feed, 'chunks', side_effect=feed.Invalid(feed.NETWORK)):
            self.fail()
        self.body = b'X' * len(self.body)
        self.fail()
        self.body += b'extra'
        self.fail()
        self.doc = release(self.body)
        self.fail()
        self.body = bundle(self.folder, '1.0.127')[0].read_bytes()
        self.doc = release(self.body)
        self.fail()
        self.trial.assert_not_called()

    def test_duplicate_click_and_failed_trial(self):
        gate = threading.Event()
        def fail_trial(_):
            gate.wait(3)
            raise OSError()
        self.trial.side_effect = fail_trial
        self.manager.install('1.6.0')
        try:
            self.assertRaises(ValueError, self.manager.install, '1.6.0')
        finally:
            gate.set()
        self.manager.job.join(5)
        self.assertEqual(self.manager.state()['phase'], 'failed')
        self.assertEqual(self.app._state()['active']['version'], '1.5.0')
