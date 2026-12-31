"""Tray decisions and the installed manager's supervision, without a Windows desktop."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, nullcontext, redirect_stderr, redirect_stdout
import io
import os
from pathlib import Path
import socket
import subprocess
import tempfile
import threading
import unittest
from unittest.mock import MagicMock, Mock, patch

from luo import bridge, onboarding
from windows import lifecycle, supervisor, tray
from test_local_connection import websocket_read, websocket_send, websocket_upgrade
from test_windows_service import bundle


HEALTH = dict(app='ALuo', fenced=True, wiring='ready', connected=False)
LOCAL = ('127.0.0.1', 3001)


class Status(unittest.TestCase):
    def test_only_known_facts_and_fixed_text(self):
        probe = Mock(return_value=True)
        status = tray.Status(probe)
        for bad in (None, [], {}, dict(HEALTH, app='other'), dict(HEALTH, fenced=1),
                    dict(HEALTH, connected=0), dict(HEALTH, wiring='changed')):
            self.assertEqual(status.read(LOCAL, bad), '正在运行')
        self.assertEqual(status.read(None, dict(HEALTH, wiring='disabled')), '还没设置好')
        self.assertEqual(status.read(LOCAL, dict(HEALTH, connected=True)), '正在运行')
        self.assertEqual(status.read(LOCAL, dict(HEALTH, paused=True)), '已暂停')
        self.assertEqual(status.read(LOCAL, dict(HEALTH, connection='verifying')), 'OneBot 开着，QQ 还没连上')
        probe.assert_not_called()
        self.assertEqual(status.read(LOCAL, dict(HEALTH, paused=1, connection='arbitrary')), 'OneBot 开着，QQ 还没连上')
        probe.assert_called_once_with(LOCAL)

    def test_port_attempts_are_empty_local_and_spaced_even_across_restarts(self):
        with (patch.object(tray.socket, 'create_connection') as dial,
              patch.object(tray.time, 'monotonic', side_effect=[0, 14.99, 15, 31])):
            dial.side_effect = [ConnectionRefusedError(), nullcontext(), TimeoutError()]
            status = tray.Status()
            self.assertEqual(status.read(LOCAL, HEALTH), 'OneBot 没打开')
            self.assertEqual(status.read(LOCAL, HEALTH), 'OneBot 没打开')
            self.assertEqual(status.read(LOCAL, HEALTH), 'OneBot 开着，QQ 还没连上')
            self.assertEqual(status.read(LOCAL, HEALTH), '正在运行')
            self.assertEqual(dial.call_count, 3)
            for call in dial.call_args_list:
                self.assertEqual(call.args, (LOCAL,))

    def test_native_menu_model_and_one_action_per_notification(self):
        for state in ('正在运行', '正在启动', '意外退出，正在重新启动', '已暂停',
                      '还没设置好', 'OneBot 没打开', 'OneBot 开着，QQ 还没连上'):
            bad = state in ('还没设置好', 'OneBot 没打开', 'OneBot 开着，QQ 还没连上')
            help_item = ['打开 SnowLuma 仓库', '怎么接 QQ'] if bad else []
            items = tray.menu(state)
            self.assertEqual([label for _, label in items], [state, None, '打开大肥鱼', *help_item, '重新启动', '退出'])
            self.assertEqual(items[0][0], 0)
            if bad:
                self.assertEqual(items[3][0], tray.SNOW)
                self.assertEqual(items[4][0], tray.HELP)
        action = Mock()
        for event in (0x201, 0x202, tray.NIN_SELECT):  # down, up, then the shell's activation
            tray.notify(event, action, self.fail)
        action.assert_called_once_with(tray.OPEN)
        action.reset_mock()
        tray.notify(tray.NIN_KEYSELECT, action, self.fail)
        action.assert_called_once_with(tray.OPEN)
        popup = Mock()
        for event in (0x205, tray.WM_CONTEXTMENU):
            tray.notify(event, self.fail, popup)
        popup.assert_called_once_with()
        with patch.object(tray, 'open_browser') as opened:
            icon = tray.Tray()
            icon.action(tray.OPEN)
            icon.action(tray.HELP)
            icon.action(tray.SNOW)
            self.assertEqual([c.args[0] for c in opened.call_args_list], [
                supervisor.ADDRESS, 'https://github.com/Dream-of-July/dafeiyu/blob/main/docs/CONFIG.md#%E6%8E%A5-qq',
                'https://github.com/XingYunStar/snowluma'])

    def test_shell_restart_tooltip_and_session_end(self):
        window = tray._Window.__new__(tray._Window)
        window.icon = tray.Tray()
        window.created = 0xc002
        window.data = tray._Data()
        window.added = False
        window.shell, window.load = Mock(return_value=True), Mock()
        window.refresh()
        self.assertEqual(window.data.tip, '大肥鱼 · 正在启动')
        window.icon.leaving(tray.CRASH)
        window.refresh()
        window.procedure(1, window.created, 0, 0)
        self.assertEqual(window.data.tip, '大肥鱼 · 意外退出，正在重新启动')
        self.assertEqual(window.procedure(1, 0x11, 0, 0), 1)
        window.procedure(1, 0x16, 0, 0)
        self.assertFalse(window.icon.closed.is_set())
        window.icon.finished.set()
        window.procedure(1, 0x16, 1, 0)
        self.assertTrue(window.icon.closed.is_set())
        self.assertEqual([c.args[0] for c in window.shell.call_args_list], [0, 4, 1, 0, 4, 2])

    def test_a_slow_health_reply_cannot_block_exit_or_replace_a_new_state(self):
        icon = tray.Tray()
        waiting, release = threading.Event(), threading.Event()

        def health():
            waiting.set()
            release.wait(15)
            return HEALTH

        with patch.object(tray.socket, 'create_connection') as dial:
            icon.ready(Mock(health=health), LOCAL)
            thread = threading.Thread(target=icon.monitor, daemon=True)
            thread.start()
            try:
                self.assertTrue(waiting.wait(10))
                icon.leaving(tray.CRASH)
                icon.action(tray.EXIT)
                self.assertTrue(icon.closed.is_set())
            finally:
                icon.finished.set()
                release.set()
                thread.join(10)
            self.assertFalse(thread.is_alive())
            self.assertEqual(icon.state, '意外退出，正在重新启动')
            dial.assert_not_called()


class Manager(unittest.TestCase):
    def setUp(self):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.root = Path(folder).resolve() / '小鱼 & test'
        self.app = lifecycle.Installation(self.root, create=True)
        self.enterContext(patch.object(lifecycle.desktop, 'awake', nullcontext))
        self.enterContext(patch.object(lifecycle.desktop, 'closing', side_effect=AssertionError))
        self.enterContext(patch.object(lifecycle.desktop, 'interactive', side_effect=AssertionError))
        self.enterContext(patch.object(lifecycle, 'sys', Mock(platform='win32', executable=tray.sys.executable)))
        self.box = self.enterContext(patch.object(tray, 'error'))
        self.opened = self.enterContext(patch.object(lifecycle.webbrowser, 'open'))
        self.icon = tray.Tray()
        self.precheck = self.enterContext(patch.object(tray, 'precheck', return_value=True))
        self.window = self.enterContext(patch.object(tray, 'window', return_value=nullcontext()))
        self.enterContext(patch.object(tray, 'Tray', return_value=self.icon))
        self.enterContext(redirect_stderr(io.StringIO()))

    def command(self, *args):
        return lifecycle.command_line(['--root', str(self.root), 'start', *args])

    def test_failure_is_shown_once_with_the_console_text(self):
        self.assertEqual(self.command('--tray-child'), 1)
        self.box.assert_called_once_with('启动没有完成：还没有安装大肥鱼')
        self.opened.assert_not_called()

    def test_installed_links_use_the_managers_copy_of_the_icon(self):
        menu = self.root.parent / 'menu'
        menu.mkdir()
        archive = bundle(self.root.parent, '1.0.0', windows__tray_dot_py=b'tray',
                         runtime__media__dafeiyu_dot_ico=b'icon')
        with (patch.object(self.app, '_start_menu', return_value=menu),
              patch.dict(os.environ, SystemRoot='C:/Windows'),
              patch.object(lifecycle.desktop, 'shortcut') as link, patch.object(self.app, '_trial')):
            self.app.install(*archive)
        folder, remove, start = link.call_args_list
        self.assertEqual(folder.args[1:], start.args[1:])
        self.assertEqual(folder.kwargs, start.kwargs)
        self.assertEqual(folder.args[2], f'/d /s /c ""{self.root / lifecycle.MANAGER}" start --tray"')
        self.assertNotIn('--tray', remove.args[2])
        path = self.root / 'bootstrap' / self.app._state()['active']['manifest'] / 'windows/dafeiyu.ico'
        self.assertEqual(start.kwargs['icon'], path)
        self.assertEqual(path.read_bytes(), b'icon')

    def test_detach_failure_does_not_pause_or_launch_a_second_time(self):
        with patch.object(tray.subprocess, 'Popen', side_effect=OSError('synthetic')) as spawn:
            self.assertEqual(self.command('--tray'), 1)
        spawn.assert_called_once()
        self.box.assert_called_once_with('启动没有完成：synthetic')
        self.window.assert_not_called()

    def test_a_second_start_only_opens_the_workbench(self):
        with lifecycle.locked(self.app.runtime), patch.object(lifecycle, 'workbench_open', return_value=True):
            self.assertEqual(self.command('--tray-child'), 0)
        self.opened.assert_called_once_with(supervisor.ADDRESS)
        self.window.assert_not_called()
        self.box.assert_not_called()
        self.precheck.assert_not_called()

    def test_tray_does_not_serve_or_open_the_workbench_when_precheck_fails(self):
        with (patch.object(lifecycle.Installation, '_serve') as serve,
              patch.object(lifecycle, 'workbench_open', return_value=False)):
            self.precheck.return_value = False
            self.assertEqual(self.command('--tray-child'), 0)
        serve.assert_not_called()
        self.precheck.assert_called_once()
        self.assertEqual(self.precheck.call_args.args[0].root, self.root)
        self.assertIs(self.precheck.call_args.args[1], self.icon.closed)
        self.window.assert_not_called()
        self.opened.assert_not_called()

    def test_console_start_does_not_run_the_onebot_precheck(self):
        self.app._activate(dict(version='1.0.0', manifest='a'*64), None)

        @contextmanager
        def closing():
            yield threading.Event()

        process = Mock(restarting=Mock(return_value=False))
        with (patch.object(lifecycle.desktop, 'closing', side_effect=closing),
              patch.object(lifecycle.Installation, '_session', return_value=nullcontext(Mock(return_value=False))),
              patch.object(lifecycle.Installation, '_serve', return_value=nullcontext((process, supervisor.ADDRESS))),
              patch.object(lifecycle.Installation, '_follow', return_value=0),
              patch.object(lifecycle, 'rest', return_value=False), redirect_stdout(io.StringIO())):
            self.assertEqual(self.command('--no-browser'), 0)
        self.precheck.assert_not_called()

    def test_opening_the_link_twice_during_a_slow_start_is_no_error(self):
        with (lifecycle.locked(self.app.runtime), patch.object(lifecycle.time, 'sleep'),
              patch.object(lifecycle, 'workbench_open', side_effect=[False, False, False, True])):
            self.assertEqual(self.command('--tray-child'), 0)
        self.opened.assert_called_once_with(supervisor.ADDRESS)
        self.box.assert_not_called()

    def test_a_maintenance_task_that_never_ends_is_reported_once(self):
        with (lifecycle.locked(self.app.runtime), patch.object(lifecycle, 'STARTUP', 0),
              patch.object(lifecycle, 'workbench_open', return_value=False)):
            self.assertEqual(self.command('--tray-child'), 1)
        self.box.assert_called_once()
        self.opened.assert_not_called()

    def test_links_of_an_older_version_are_renewed_once(self):
        manager = self.root / 'bootstrap/generation/windows'
        manager.mkdir(parents=True)
        (manager / 'dafeiyu.ico').write_bytes(b'icon')
        link = self.root / lifecycle.SHORTCUTS[0]
        with (patch.object(lifecycle, '__file__', str(manager / 'lifecycle.py')),
              patch.object(self.app, '_shortcuts') as renew):
            link.unlink(missing_ok=True)
            self.app._renew_shortcuts()
            link.write_bytes('Manage-Dafeiyu.cmd" start --tray"'.encode('utf-16-le'))
            self.app._renew_shortcuts()
            renew.assert_not_called()
            link.write_bytes('Manage-Dafeiyu.cmd" start"'.encode('utf-16-le'))
            self.app._renew_shortcuts()
            renew.assert_called_once_with(manager)

    def test_the_launcher_does_not_pass_handles_or_take_the_lock(self):
        with patch.object(tray.subprocess, 'Popen') as spawn:
            self.assertEqual(self.command('--tray', '--no-browser'), 0)
        argv, = spawn.call_args.args
        self.assertEqual(argv[0], tray.sys.executable)
        self.assertIn(str(self.root), argv)
        self.assertIn('--no-browser', argv)
        self.assertIn('--tray-child', argv)
        self.assertEqual(spawn.call_args.kwargs, dict(creationflags=0x08000000, close_fds=True,
                                                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                                     stderr=subprocess.DEVNULL))
        self.window.assert_not_called()

    def test_menu_restart_crash_and_exit_share_one_icon_and_session(self):
        runs, pauses = [], []
        self.app._activate(dict(version='1.0.0', manifest='a'*64), None)

        @contextmanager
        def serve(app, stopping):
            runs.append(app.running_id.read_bytes())
            process = Mock(restarting=Mock(return_value=False), health=Mock(return_value=HEALTH))
            def wait(seconds):
                if len(runs) == 1:
                    self.icon.action(tray.RESTART)
                    process.ask_restart.assert_called_once_with()
                    process.restarting.return_value = True
                    raise subprocess.TimeoutExpired('worker', seconds)
                if len(runs) == 2:
                    return 17
                self.icon.action(tray.EXIT)
                self.assertTrue(stopping())
                return 0
            process.wait = wait
            yield process, supervisor.ADDRESS

        def rest(seconds, stopping):
            pauses.append((seconds, self.icon.state))
            return not stopping()

        with patch.object(lifecycle.Installation, '_serve', serve), patch.object(lifecycle, 'rest', rest):
            self.assertEqual(self.command('--tray-child'), 0)
        self.assertEqual(len(runs), 3)
        self.assertEqual(len(set(runs)), 1)
        self.assertEqual(pauses, [(2, '意外退出，正在重新启动')])
        self.assertFalse(self.app.running_id.exists())
        self.window.assert_called_once()
        self.opened.assert_called_once_with(supervisor.ADDRESS)
        self.box.assert_not_called()


class Precheck(unittest.TestCase):
    def test_real_websocket_login_sends_only_get_login_info(self):
        seen = []
        with socket.create_server(('127.0.0.1', 0)) as server, ThreadPoolExecutor(max_workers=1) as pool:
            server.settimeout(10)
            url = f'ws://127.0.0.1:{server.getsockname()[1]}/'

            def serve():
                with server.accept()[0] as peer, peer.makefile('rb') as stream:
                    peer.settimeout(5)
                    headers = websocket_upgrade(peer, stream)
                    seen.append(headers.get('authorization'))
                    request = websocket_read(stream)
                    seen.append(request['action'])
                    websocket_send(peer, dict(status='ok', retcode=0, echo=request['echo'],
                                              data={'user_id': 12345}))
                    peer.settimeout(.3)
                    try:
                        extra = stream.read(1)
                    except OSError:
                        extra = b''
                    seen.append(extra)

            job = pool.submit(serve)
            try:
                ok, reason = tray.probe_login(url, 's3cr3t-token', threading.Event())
            finally:
                job.result(10)
        self.assertEqual((ok, reason), (True, ''))
        self.assertEqual(seen, ['Bearer s3cr3t-token', 'get_login_info', b''])

    def test_probe_never_dials_remote_reserved_or_credential_urls(self):
        token = 'super-secret-token'
        with patch.object(tray.socket, 'create_connection') as dial:
            for url in ('ws://example.test:3001/', 'ws://127.0.0.1:8000/', 'ws://127.0.0.1:18766/',
                        'ws://127.0.0.1:3001/?x=y', f'ws://127.0.0.1:3001/{token}', 'http://127.0.0.1:3001/'):
                ok, reason = tray.probe_login(url, token, threading.Event())
                self.assertFalse(ok)
                self.assertNotIn(token, reason)
            dial.assert_not_called()

    def test_probe_error_reasons_are_fixed_and_never_leak_token(self):
        token = 'super-secret-token'
        with (patch.object(tray.socket, 'create_connection', return_value=MagicMock()) as dial,
              patch.object(bridge, '_Read'), patch.object(bridge, '_events'), patch.object(bridge, '_handshake'),
              patch.object(onboarding, '_query') as query):
            cases = [
                (onboarding.SetupError('unauthorized'), 'OneBot 口令不对，请检查后重试。'),
                (onboarding.SetupError('not_logged_in'), 'QQ 还没登录，请先登录再试。'),
                (bridge.BridgeError('unauthorized'), 'OneBot 口令不对，请检查后重试。'),
                (TimeoutError(), 'OneBot 响应超时，请稍后重试。'),
                (OSError('boom'), '连不上 OneBot，请检查程序是否已打开、端口是否正确。'),
                (ValueError(f'bad {token}'), '读不懂 OneBot 返回的资料，请检查连接设置。'),
            ]
            for error, expected in cases:
                query.side_effect = error
                ok, reason = tray.probe_login('ws://127.0.0.1:3001/', token, threading.Event())
                self.assertFalse(ok)
                self.assertEqual(reason, expected)
                self.assertNotIn(token, reason)
            dial.return_value = MagicMock()
            dial.return_value.__enter__.return_value = MagicMock()
            query.side_effect = None
            with patch.object(bridge, '_handshake', side_effect=ConnectionRefusedError()):
                ok, reason = tray.probe_login('ws://127.0.0.1:3001/', token, threading.Event())
            self.assertFalse(ok)
            self.assertEqual(reason, '连不上 OneBot，请检查程序是否已打开、端口是否正确。')

    def test_probe_dials_only_the_saved_local_port(self):
        with (patch.object(tray.socket, 'create_connection', return_value=MagicMock()) as dial,
              patch.object(bridge, '_Read'), patch.object(bridge, '_events'), patch.object(bridge, '_handshake'),
              patch.object(onboarding, '_query', return_value={'user_id': 77})):
            ok, _ = tray.probe_login('ws://127.0.0.1:3123/sock', '', threading.Event())
        self.assertTrue(ok)
        self.assertEqual(dial.call_args.args[0], ('127.0.0.1', 3123))

    def test_saved_login_reads_vault_or_draft_without_inventing_tokens(self):
        from windows import first_run
        app = Mock()
        app.binding.return_value = dict(enabled=True, url='ws://127.0.0.1:3111/', access={'file': 'snowluma.secret'})
        vault = app.vault.return_value
        vault.get.return_value = 'saved'
        self.assertEqual(tray.saved_login(app), ('ws://127.0.0.1:3111/', 'saved'))
        vault.get.assert_called_with('qq')
        vault.get.side_effect = FileNotFoundError()
        self.assertEqual(tray.saved_login(app), ('ws://127.0.0.1:3111/', ''))

        app.binding.return_value = {'enabled': False}
        with patch.object(first_run.Manager, 'record', return_value={'url': 'ws://127.0.0.1:3222/', 'token': 'draft'}):
            self.assertEqual(tray.saved_login(app), ('ws://127.0.0.1:3222/', 'draft'))
        with patch.object(first_run.Manager, 'record', return_value={}):
            self.assertEqual(tray.saved_login(app), (tray.DEFAULT_URL, ''))

    def test_precheck_loop_retry_exit_close_and_duplicate_mutex(self):
        app = Mock(root=Path('root-for-test'))
        app.root = Path('root-for-test')
        closed = threading.Event()
        with (patch.object(tray, 'single_check', return_value=nullcontext(True)),
              patch.object(tray, 'saved_login', return_value=('ws://127.0.0.1:3001/', 'tok'))):
            login = Mock(side_effect=[(False, 'r1'), (False, 'r2'), (True, '')])
            ask = Mock(side_effect=['retry', 'retry'])
            self.assertTrue(tray.precheck(app, closed, login=login, ask=ask))
            self.assertEqual(login.call_count, 3)
            self.assertEqual(ask.call_count, 2)
            self.assertEqual(ask.call_args_list[0].args, ('ws://127.0.0.1:3001/', 'r1'))

            login = Mock(return_value=(False, 'r'))
            self.assertFalse(tray.precheck(app, closed, login=login, ask=Mock(return_value='exit')))
            self.assertEqual(login.call_count, 1)

            def stopping_login(url, token, stop):
                closed.set()
                return False, 'r'

            ask = Mock()
            self.assertFalse(tray.precheck(app, closed, login=stopping_login, ask=ask))
            ask.assert_not_called()
            closed.clear()

        with patch.object(tray, 'single_check', return_value=nullcontext(False)):
            login = Mock()
            self.assertFalse(tray.precheck(app, closed, login=login, ask=Mock()))
            login.assert_not_called()

        if tray.sys.platform == 'win32':
            root = Path('mutex-test')
            with tray.single_check(root) as first, tray.single_check(root) as second:
                self.assertTrue(first)
                self.assertFalse(second)

    def test_prompt_buttons_and_window_close_actions(self):
        prompt = tray._Prompt('ws://127.0.0.1:3001/', 'reason')
        prompt.window = 123
        prompt.destroy = Mock(return_value=True)
        with patch.object(tray, 'open_browser') as opened:
            self.assertEqual(prompt.procedure(123, 0x111, 102, 0), 0)
            opened.assert_called_once_with('https://github.com/XingYunStar/snowluma')
            self.assertEqual(prompt.choice, 'exit')  # Still the default; window stays open.
            self.assertEqual(prompt.window, 123)
            prompt.destroy.assert_not_called()
            self.assertEqual(prompt.procedure(123, 0x111, 101, 0), 0)
            self.assertEqual(prompt.choice, 'retry')
            self.assertIsNone(prompt.window)

        other = tray._Prompt('ws://127.0.0.1:3001/', 'reason')
        other.window = 124
        other.destroy = Mock(return_value=True)
        other.procedure(124, 0x10, 0, 0)
        self.assertEqual(other.choice, 'exit')
        self.assertIsNone(other.window)
