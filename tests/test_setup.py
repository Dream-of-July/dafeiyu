"""The wizard only ever sees a disposable root and synthetic input."""
import contextlib
import fcntl
import io
import json
import os
from pathlib import Path
import secrets
import stat
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from luo import liveconfig
from mac import setup


class Setup(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / 'ALuo'
        self.home = self.root / 'data-live'
        self.enterContext(patch.dict(os.environ, ALUO_ROOT=str(self.root)))
        self.enterContext(contextlib.chdir(Path(__file__).resolve().parents[1]))
        self.access = secrets.token_urlsafe()
        self.key = secrets.token_urlsafe()
        self.answers = ['98', '76', '阿青', '他', '12 测试甲，34', '']

    def invoke(self, answers=(), hidden=(), args=()):
        output = io.StringIO()
        with patch('builtins.input', side_effect=answers), patch.object(setup.getpass, 'getpass', side_effect=hidden), \
                contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
            result = setup.main(list(args))
        for secret in (self.access, self.key):
            self.assertFalse(secret in output.getvalue(), 'secret in wizard output')
        return result, output.getvalue().strip()

    def check(self, expected):
        code, text = self.invoke(args=['--check'])
        self.assertEqual(text, expected)
        self.assertNotRegex(text, r'\d')
        self.assertEqual(code == 0, expected == 'ready')

    def local(self, extra, *, key=True):
        return self.invoke(self.answers + ['2', 'http://127.0.0.1:11434/v1', 'local-model'] + extra,
                           [self.access, self.key if key else ''])

    def test_local_and_check_command(self):
        self.check('missing')
        self.assertFalse(self.root.exists())
        self.assertEqual(self.local(['是', 'y'])[0], 0)
        self.check('ready')
        status, plan = liveconfig.load(self.home)
        self.assertEqual(status, 'ready')
        self.assertTrue(plan['access'] == self.access and plan['provider']['key'] == self.key)
        self.assertEqual((plan['owner_name'], plan['owner_pronoun']), ('阿青', '他'))
        self.assertEqual((plan['rooms'], plan['aliases']), (['12', '34'], {'12': '测试甲'}))
        self.assertEqual(plan['url'], setup.DEFAULT_URL)
        for path in (self.root, self.home, *self.home.iterdir()):
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o700 if path.is_dir() else 0o600)
        body = (self.home / 'live.json').read_text()
        self.assertFalse(self.access in body or self.key in body)
        before = {f: f.stat().st_mtime_ns for f in self.home.iterdir()}
        done = subprocess.run(['/bin/sh', './Setup.command', '--check'], capture_output=True, text=True, timeout=15)
        self.assertEqual((done.returncode, done.stdout.strip(), done.stderr), (0, 'ready', ''))
        self.assertEqual(before, {f: f.stat().st_mtime_ns for f in self.home.iterdir()})
        (self.home / 'model.secret').chmod(0o644)
        self.check('secret_unavailable')

    def test_subscription_and_optional_defaults(self):
        self.answers[2:4] = ['', '']
        self.assertEqual(self.invoke(self.answers + ['1', 'y', 'y'], [self.access])[0], 0)
        status, plan = liveconfig.load(self.home)
        self.assertEqual(status, 'ready')
        self.assertEqual((plan['owner_name'], plan['owner_pronoun']), ('机主', 'TA'))
        self.assertEqual(plan['provider']['base'], setup.GATEWAY)
        self.assertEqual(setup.controls.load(self.home)['route'], 'subscription')
        self.assertTrue(plan['provider']['key'] and plan['provider']['key'] != self.access)
        kept = json.loads((self.home / 'controls.json').read_text())
        self.assertFalse(set(setup.controls.SIDE) & set(kept), 'an older build refuses the file')
        with patch.object(setup.links, 'find_node', return_value=None):
            self.check('node_missing')
            with patch.object(setup.controls.api_profiles, 'paid_route', return_value=({'model':'fixture'}, self.key)):
                self.check('ready')
        (self.root / 'links.json').write_text('{}')
        self.check('links_invalid')

    def test_pending_and_no_api_key(self):
        self.assertEqual(self.local(['n', 'y'], key=False)[0], 0)
        self.check('cutover_pending')
        self.assertFalse((self.home / 'model.secret').exists())

    def test_a_running_workbench_is_named_before_the_first_question(self):
        self.assertEqual(self.local(['y', 'y'])[0], 0)
        with open(self.home / 'runtime.lock', 'r+b') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            self.assertEqual(self.invoke(), (1, '工作台正在运行，请先停止再设置。'))

    def test_no_or_interrupted_is_clean(self):
        self.assertNotEqual(self.local(['y', 'n'])[0], 0)
        self.assertEqual(self.invoke(self.answers, [KeyboardInterrupt])[0], 130)
        self.assertEqual(self.local(['y', KeyboardInterrupt])[0], 130)
        self.assertFalse(self.root.exists())

    def test_hidden_input_never_falls_back_to_echo(self):
        import warnings
        def unsupported(*args):
            warnings.warn('no terminal', setup.getpass.GetPassWarning)
            self.fail('would continue with echo')
        self.assertEqual(self.invoke(self.answers, unsupported)[0], 1)
        self.assertFalse(self.root.exists())

    def test_second_confirmation_and_timestamped_backup(self):
        self.assertEqual(self.local(['y', 'y'])[0], 0)
        live = self.home / 'live.json'
        original = live.read_bytes()
        self.assertNotEqual(self.invoke(self.answers + ['1', 'y', 'y', 'n'], [self.key])[0], 0)
        self.assertTrue(live.read_bytes() == original)
        self.assertFalse(list(self.home.glob('*.bak')))
        self.assertEqual(self.invoke(self.answers + ['1', 'y', 'y', 'y'], [self.key])[0], 0)
        backup, = self.home.glob('live.json.*.bak')
        self.assertRegex(backup.name, r'\d{8}T\d+Z')
        self.assertTrue(backup.read_bytes() == original)
        self.assertTrue(all(stat.S_IMODE(p.stat().st_mode) == 0o600 for p in self.home.glob('*.bak')))
        self.check('ready')

    def test_interrupt_during_replacement_restores_all_files(self):
        self.assertEqual(self.local(['y', 'y'])[0], 0)
        before = {p: p.read_bytes() for p in self.home.iterdir()}
        replace = os.replace

        def interrupt(src, dst):
            if Path(dst).name == 'live.json' and not str(src).endswith('.bak'):
                raise KeyboardInterrupt
            return replace(src, dst)

        with patch.object(setup.os, 'replace', side_effect=interrupt):
            self.assertEqual(self.invoke(self.answers + ['1', 'y', 'y', 'y'], [self.key])[0], 130)
        self.assertTrue(before == {p: p.read_bytes() for p in self.home.iterdir()})
        self.check('ready')

    def test_invalid_input_and_symlinks_are_closed(self):
        # Each bad answer is asked again; giving up at any point writes nothing.
        self.assertEqual(self.invoke(self.answers[:-1] + ['ws://example.invalid:3001/', EOFError])[0], 130)
        self.assertEqual(self.invoke(
            self.answers + ['2', 'http://example.invalid/v1', setup.GATEWAY, EOFError], [self.access, self.key])[0], 130)
        self.assertFalse(self.root.exists())
        self.root.mkdir(mode=0o700)
        self.home.symlink_to(self.root.parent)
        self.assertNotEqual(self.local(['y', 'y'])[0], 0)
        self.assertFalse((self.root.parent / 'live.json').exists())

    def test_a_wrong_answer_only_costs_that_question(self):
        code, text = self.invoke(
            ['abc', '98', '98', '76', '管理员', '阿青', '它', '他', '群', '12 测试甲，34', 'ws://10.0.0.2:3001/', '',
             '3', '2', 'https://example.invalid/v1', 'http://127.0.0.1:11434/v1', '', 'local-model', 'y', 'y'],
            [self.access, self.key])
        self.assertEqual(code, 0, text)
        plan = liveconfig.load(self.home)[1]
        self.assertEqual((plan['bot'], plan['owner'], plan['owner_name'], plan['rooms']), ('98', '76', '阿青', ['12', '34']))

    def test_no_slip_is_only_found_after_the_last_question(self):
        code, text = self.invoke(
            self.answers[:4] + ['12 一家\u200d人', '12 ' + '名' * 49, ','.join(map(str, range(1, 130))), '12:，12 测试甲，34',
             'ws://127.0.0.1:3001/event', 'ws://127.0.0.1:3001/OneBot/API/', '', '2', 'http://127.0.0.1:99999/v1',
             'http://127.0.0.1:11434/v1', '我的 模型', 'local-model', 'y', 'y'],
            ['abc def', self.access, '密钥', self.access, self.key])
        self.assertEqual(code, 0, text)
        plan = liveconfig.load(self.home)[1]
        self.assertEqual((plan['rooms'], plan['aliases'], plan['provider']['model']),
                         (['12', '34'], {'12': '测试甲'}, 'local-model'))
        self.assertTrue(plan['access'] == self.access and plan['provider']['key'] == self.key)

    def test_an_interrupted_first_installation_can_still_be_set_up(self):
        for folder in (self.root, self.root / 'releases', self.home):
            folder.mkdir(mode=0o700)
        (self.root / 'tmpcut').write_text('[')
        self.assertEqual(self.local(['y', 'y'])[0], 0)
        self.check('ready')
        self.assertTrue((self.root / '.aluo-managed').is_file())
        (self.root / '.aluo-managed').unlink()
        (self.root / 'releases/photos').mkdir()
        self.assertNotEqual(self.local(['y', 'y', 'y'])[0], 0)

    def test_compose_uses_forwarded_port_with_empty_data_directory(self):
        self.root.mkdir(mode=0o700)
        self.home.mkdir(mode=0o700)
        path = self.root / 'links.json'
        import json
        config = {key: str(self.root / key) for key in ('repo','ssh_config','docker_socket','docker')}
        path.write_text(json.dumps(dict(config, kind='compose-tunnel')))
        path.chmod(0o600)
        self.assertEqual(self.local(['y', 'y'])[0], 0)
        self.check('ready')
        self.assertEqual(liveconfig.load(self.home)[1]['url'], 'ws://127.0.0.1:18767/')
        self.assertTrue((self.root / '.aluo-managed').is_file())

    def test_pending_keeps_display_without_reading_credentials(self):
        self.assertEqual(self.local(['n', 'y'])[0], 0)
        display = {}
        with patch.object(liveconfig.private, '_secret') as read:
            self.assertEqual(liveconfig.load(self.home, display=display), ('cutover_pending', None))
            read.assert_not_called()
        self.assertEqual(display, dict(owner_name='阿青', owner_pronoun='他'))
