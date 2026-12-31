"""The manager's notification icon. Only fixed health fields can select a label."""
from contextlib import contextmanager
import ctypes as C
from ctypes import wintypes as W
from pathlib import Path
import socket
import subprocess
import sys
import threading
import time
import webbrowser

from . import supervisor
from .sandbox import _api


STARTING, RUNNING, CRASH, PAUSED = '正在启动', '正在运行', '意外退出，正在重新启动', '已暂停'
SETUP, OFF, WAITING = '还没设置好', 'OneBot 没打开', 'OneBot 开着，QQ 还没连上'
GUIDE = 'https://github.com/Dream-of-July/dafeiyu/blob/main/docs/CONFIG.md#%E6%8E%A5-qq'
SNOWLUMA = 'https://github.com/XingYunStar/snowluma'
DEFAULT_URL = 'ws://127.0.0.1:3001/'
OPEN, HELP, RESTART, EXIT = range(1, 5)
SNOW = 5
NIN_SELECT, NIN_KEYSELECT, WM_CONTEXTMENU = 0x400, 0x401, 0x7b
CLASS = 'Dafeiyu.NotificationArea'
CALLBACK = 0x8001


def detach(root, browser):
    # No console, inherited pipe ends or runtime lock. Keep the executable named in the firewall rule.
    args = [sys.executable, '-I', '-S', '-B', '-X', 'utf8', str(Path(sys.argv[0]).absolute()),
            '--root', str(root), 'start', '--tray-child']
    if not browser:
        args.append('--no-browser')
    subprocess.Popen(args, creationflags=0x08000000, close_fds=True,  # CREATE_NO_WINDOW
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def error(message):
    user = C.WinDLL('user32', use_last_error=True)
    _api(user, 'MessageBoxW', C.c_int, W.HWND, W.LPCWSTR, W.LPCWSTR, W.UINT)(None, message, '大肥鱼', 0x10)


def listening(address):
    try:
        # Windows tries a closed local port three times and needs about 2 s to say so.
        with socket.create_connection(address, timeout=8):
            return True
    except ConnectionRefusedError:
        return False
    except OSError:
        return None  # A timeout does not establish that the port is closed.


class Status:
    def __init__(self, probe=listening):
        self.probe = probe
        self.next = 0
        self.address = self.answer = None

    def read(self, address, health):
        connected = supervisor.connection(health)
        if connected is not None and health.get('paused') is True:
            return PAUSED
        if address is None:
            return SETUP
        if connected:
            self.answer = None
            return RUNNING
        if connected is None or health['wiring'] != 'ready':
            return RUNNING
        # The WebSocket handshake already succeeded in this phase. A generic reconnect
        # after an I/O error tells us nothing about whether a local listener exists.
        if health.get('connection') == 'verifying':
            self.answer = None
            return WAITING
        now = time.monotonic()
        if now >= self.next:
            self.next = now + 15
            self.address, self.answer = address, self.probe(address)
        if self.address != address or self.answer is None:
            return RUNNING
        return WAITING if self.answer else OFF


def menu(state):
    items = [(0, state), (0, None), (OPEN, '打开大肥鱼')]
    if state in (SETUP, OFF, WAITING):
        items.append((SNOW, '打开 SnowLuma 仓库'))
        items.append((HELP, '怎么接 QQ'))
    return items + [(RESTART, '重新启动'), (EXIT, '退出')]


def notify(event, action, popup):
    # NOTIFYICON_VERSION_4 sends these in addition to the raw button events.
    if event in (NIN_SELECT, NIN_KEYSELECT):
        action(OPEN)
    elif event == WM_CONTEXTMENU:
        popup()


def open_browser(url):
    threading.Thread(target=webbrowser.open, args=(url,), daemon=True).start()


def probe_login(url, token, stop):
    """Check loopback WebSocket and QQ login via get_login_info only. Never put token in the reason."""
    from types import SimpleNamespace
    from luo import bridge, onboarding
    from . import first_run
    try:
        port = first_run._port(url, token)
        _, path = bridge.parse_url(url)
    except ValueError:
        return False, 'OneBot 地址或口令格式不正确，请使用本机 ws://127.0.0.1:端口/ 正向 WebSocket 地址。'
    try:
        deadline = onboarding._Deadline(SimpleNamespace(stop=stop, halt=stop))
        with socket.create_connection(('127.0.0.1', port), timeout=2) as sock:
            deadline.sock = sock
            sock.settimeout(.1)
            reader = bridge._Read(sock, deadline)
            bridge._handshake(reader, port, path, token)
            data = onboarding._query(sock, bridge._events(reader), deadline, 'get_login_info')
            bridge._account(data['user_id'])
            return True, ''
    except onboarding.SetupError as error:
        reason = error.reason
    except bridge.BridgeError as error:
        kind = {'unauthorized': 'unauthorized', 'invalid_handshake': 'wrong_type',
                'overflow': 'too_large'}.get(str(error), 'invalid_response')
        reason = onboarding.SetupError(kind).reason
    except onboarding.Problem as error:
        reason = error.reason
    except TimeoutError:
        reason = onboarding.SetupError('timeout').reason
    except EOFError:
        reason = onboarding.SetupError('wrong_type').reason
    except OSError:
        reason = onboarding.SetupError('unreachable').reason
    except (ValueError, KeyError, TypeError, RecursionError, OverflowError):
        reason = onboarding.SetupError('invalid_response').reason
    return False, reason


def saved_login(app):
    """Saved binding's address and vault token, or the first-run draft / default local address."""
    from . import first_run
    binding = app.binding()
    if binding.get('enabled'):
        token = ''
        if binding.get('access'):
            try:
                token = app.vault().get('qq')
            except FileNotFoundError:
                token = ''
        return binding['url'], token
    draft = first_run.Manager(app, None).record()
    return draft.get('url') or DEFAULT_URL, draft.get('token') or ''


@contextmanager
def single_check(root):
    """One precheck dialog per installation. A second click exits quietly instead of stacking dialogs."""
    from hashlib import sha256
    kernel = C.WinDLL('kernel32', use_last_error=True)
    create = _api(kernel, 'CreateMutexW', W.HANDLE, C.c_void_p, W.BOOL, W.LPCWSTR)
    close = _api(kernel, 'CloseHandle', W.BOOL, W.HANDLE)
    release = _api(kernel, 'ReleaseMutex', W.BOOL, W.HANDLE)
    name = 'Local\\Dafeiyu.OneBotPrecheck.' + sha256(str(root).lower().encode('utf-8')).hexdigest()[:16]
    C.set_last_error(0)
    handle = create(None, True, name)
    if not handle:
        yield True  # A failed mutex must not block startup.
        return
    fresh = C.get_last_error() != 183  # ERROR_ALREADY_EXISTS
    try:
        yield fresh
    finally:
        if fresh:
            release(handle)
        close(handle)


class _Prompt:
    """Native modal Win32 prompt with retry, SnowLuma repository and exit buttons. No tkinter needed."""

    def __init__(self, url, reason):
        self.url = url
        self.reason = reason
        self.choice = 'exit'
        self.window = None
        self.fonts = []
        self.user = self.destroy = self.default = None

    def close(self):
        if self.window and self.destroy:
            self.destroy(self.window)
        self.window = None

    def procedure(self, hwnd, message, wparam, lparam):
        if message == 0x111:  # WM_COMMAND
            code = wparam & 0xffff
            if code == 101:
                self.choice = 'retry'
                self.close()
            elif code in (2, 103):  # IDCANCEL, exit button
                self.choice = 'exit'
                self.close()
            elif code == 102:
                open_browser(SNOWLUMA)  # Keep the prompt open for 检验并继续.
            return 0
        if message == 0x10:  # WM_CLOSE
            self.choice = 'exit'
            self.close()
            return 0
        if message == 0x16:  # WM_ENDSESSION
            if wparam:
                self.choice = 'exit'
                self.close()
            return 0
        if message == 0x2:  # WM_DESTROY
            _api(self.user, 'PostQuitMessage', None, C.c_int)(0)
            return 0
        return self.default(hwnd, message, wparam, lparam)

    def run(self):
        user = self.user = C.WinDLL('user32', use_last_error=True)
        gdi = C.WinDLL('gdi32', use_last_error=True)
        kernel = C.WinDLL('kernel32', use_last_error=True)
        self.default = _api(user, 'DefWindowProcW', C.c_ssize_t, W.HWND, W.UINT, W.WPARAM, W.LPARAM)
        self.destroy = _api(user, 'DestroyWindow', W.BOOL, W.HWND)
        set_dpi = _api(user, 'SetThreadDpiAwarenessContext', W.HANDLE, W.HANDLE)
        previous = set_dpi(-4)  # PER_MONITOR_AWARE_V2
        module = _api(kernel, 'GetModuleHandleW', W.HMODULE, W.LPCWSTR)(None)
        proc = C.WINFUNCTYPE(C.c_ssize_t, W.HWND, W.UINT, W.WPARAM, W.LPARAM)

        class WindowClass(C.Structure):
            _fields_ = [('style', W.UINT), ('procedure', proc), ('classExtra', C.c_int), ('windowExtra', C.c_int),
                        ('instance', W.HINSTANCE), ('icon', W.HICON), ('cursor', W.HANDLE), ('brush', W.HBRUSH),
                        ('menu', W.LPCWSTR), ('name', W.LPCWSTR)]

        callback = proc(self.procedure)
        klass = 'Dafeiyu.OneBotPrecheck'
        registered = False
        wc = WindowClass(style=3, procedure=callback, instance=module, brush=16, name=klass)
        try:
            registered = bool(_api(user, 'RegisterClassW', W.ATOM, C.POINTER(WindowClass))(C.byref(wc)))
            if not registered and C.get_last_error() != 1410:  # ERROR_CLASS_ALREADY_EXISTS
                raise C.WinError(C.get_last_error())
            create = _api(user, 'CreateWindowExW', W.HWND, W.DWORD, W.LPCWSTR, W.LPCWSTR, W.DWORD,
                          C.c_int, C.c_int, C.c_int, C.c_int, W.HWND, W.HMENU, W.HINSTANCE, C.c_void_p)
            style = 0x00C80000  # WS_CAPTION | WS_SYSMENU
            self.window = create(0x8, klass, '大肥鱼 · 连接 OneBot', style, -2147483648, -2147483648,
                                 620, 300, None, None, module, None)  # 0x8 = WS_EX_TOPMOST
            if not self.window:
                raise C.WinError(C.get_last_error())
            dpi = _api(user, 'GetDpiForWindow', W.UINT, W.HWND)(self.window) or 96

            def s(value):
                return value * dpi // 96

            def font(height, weight):
                handle = _api(gdi, 'CreateFontW', W.HANDLE, C.c_int, C.c_int, C.c_int, C.c_int, C.c_int,
                              W.DWORD, W.DWORD, W.DWORD, W.DWORD, W.DWORD, W.DWORD, W.DWORD, W.DWORD, W.LPCWSTR)(
                    -s(height), 0, 0, 0, weight, 0, 0, 0, 1, 0, 0, 5, 0, 'Microsoft YaHei UI')
                self.fonts.append(handle)
                return handle

            body, bold = font(14, 400), font(18, 600)
            set_font = _api(user, 'SendMessageW', C.c_ssize_t, W.HWND, W.UINT, W.WPARAM, W.LPARAM)
            controls = [
                ('STATIC', '连接 OneBot 后再进入大肥鱼', 0, 24, 20, 572, 28, bold),
                ('STATIC', self.reason, 0, 24, 56, 572, 52, body),
                ('STATIC', f'当前地址：{self.url}\n点「检验并继续」重新检查。口令有误可先退出，运行 Manage-Dafeiyu.cmd setup 修改。',
                 0, 24, 114, 572, 64, body),
                ('BUTTON', '打开 SnowLuma 仓库', 0x10000, 24, 208, 200, 36, body, 102),
                ('BUTTON', '退出', 0x10000, 352, 208, 100, 36, body, 103),
                ('BUTTON', '检验并继续', 0x10001, 462, 208, 134, 36, body, 101),
            ]
            for kind, text, extra_style, x, y, w, h, face, *ident in controls:
                child = create(0, kind, text, 0x50000000 | extra_style, s(x), s(y), s(w), s(h),
                               self.window, W.HMENU(ident[0] if ident else 0), module, None)
                if not child:
                    raise C.WinError(C.get_last_error())
                set_font(child, 0x30, face, 1)  # WM_SETFONT

            rect = W.RECT(0, 0, s(620), s(256))
            _api(user, 'AdjustWindowRectEx', W.BOOL, C.POINTER(W.RECT), W.DWORD, W.BOOL, W.DWORD)(
                C.byref(rect), style, False, 0x8)
            width, height = rect.right - rect.left, rect.bottom - rect.top
            metrics = _api(user, 'GetSystemMetrics', C.c_int, C.c_int)
            x = max(0, (metrics(0) - width) // 2)
            y = max(0, (metrics(1) - height) // 3)
            _api(user, 'SetWindowPos', W.BOOL, W.HWND, W.HWND, C.c_int, C.c_int, C.c_int, C.c_int, W.UINT)(
                self.window, None, x, y, width, height, 0x40)  # SWP_SHOWWINDOW

            msg = W.MSG()
            get = _api(user, 'GetMessageW', C.c_int, C.POINTER(W.MSG), W.HWND, W.UINT, W.UINT)
            translate = _api(user, 'TranslateMessage', W.BOOL, C.POINTER(W.MSG))
            dispatch = _api(user, 'DispatchMessageW', C.c_ssize_t, C.POINTER(W.MSG))
            while (result := get(C.byref(msg), None, 0, 0)) > 0:
                if msg.message == 0x100 and msg.wParam == 0x1b:  # WM_KEYDOWN, VK_ESCAPE
                    self.choice = 'exit'
                    self.close()
                    continue
                translate(C.byref(msg))
                dispatch(C.byref(msg))
            if result < 0:
                raise C.WinError(C.get_last_error())
        finally:
            self.close()
            if registered:
                _api(user, 'UnregisterClassW', W.BOOL, W.LPCWSTR, W.HINSTANCE)(klass, module)
            delete = _api(gdi, 'DeleteObject', W.BOOL, W.HANDLE)
            for handle in self.fonts:
                if handle:
                    delete(handle)
            self.fonts.clear()
            if previous:
                set_dpi(previous)
        return self.choice


def ask_retry(url, reason):
    return _Prompt(url, reason).run()


def precheck(app, closed, *, login=probe_login, ask=ask_retry):
    """Hold back the tray workbench until OneBot reports a logged-in QQ. Returns True when ready."""
    with single_check(app.root) as fresh:
        if not fresh:
            return False
        while not closed.is_set():
            try:
                url, token = saved_login(app)
            except (OSError, ValueError):
                ok, reason = False, '无法读取本机 OneBot 连接配置，请检查或重新运行设置。'
            else:
                ok, reason = login(url, token, closed)
            if closed.is_set():
                return False
            if ok:
                return True
            if ask(url, reason) == 'exit':
                return False
        return False


class Tray:
    def __init__(self):
        self.state = STARTING
        self.closed = threading.Event()
        self.finished = threading.Event()
        self.changed = threading.Event()
        self.retry = threading.Event()
        self.current = None
        self.lock = threading.Lock()

    def action(self, item):
        if item == EXIT:
            self.closed.set()
        elif item == RESTART:
            with self.lock:
                if self.current:
                    self.current[0].ask_restart()
                    self.current = None
                    self.state = STARTING
                elif self.state == CRASH:
                    self.retry.set()
        elif item in (OPEN, HELP, SNOW):
            open_browser({OPEN: supervisor.ADDRESS, HELP: GUIDE, SNOW: SNOWLUMA}[item])

    def ready(self, process, address):
        with self.lock:
            self.retry.clear()
            self.current = process, address
            self.state = RUNNING if address else SETUP
        self.changed.set()

    def leaving(self, state):
        with self.lock:
            self.current = None
            self.state = state

    def monitor(self):
        status = Status()
        while not self.finished.is_set():
            self.changed.clear()
            current = self.current
            if current:
                process, address = current
                health = process.health()
                if self.current is not current or self.finished.is_set():
                    continue
                state = status.read(address, health)
                with self.lock:
                    if self.current is current:
                        self.state = state
            self.changed.wait(3)

    @contextmanager
    def run(self):
        with window(self):
            threading.Thread(target=self.monitor, daemon=True).start()
            try:
                yield self.closed
            finally:
                self.finished.set()
                self.changed.set()


@contextmanager
def window(icon):
    """All HWND, HICON and popup operations belong to one thread with its own message pump."""
    ready = threading.Event()
    failures = []
    owner = _Window(icon)

    def run():
        try:
            owner.pump(ready)
        except Exception as exc:
            failures.append(exc)
        finally:
            ready.set()
            icon.closed.set()

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    ready.wait()
    if failures:
        raise OSError(str(failures[0])) from failures[0]
    try:
        yield
    finally:
        icon.finished.set()
        if thread.is_alive():
            owner.post(owner.data.window, 0x113, 1, 0)  # Wake the timer immediately, even inside the menu.
        thread.join(5)


class _Data(C.Structure):
    # NOTIFYICONDATAW through hBalloonIcon, including the uTimeout/uVersion union.
    _fields_ = [('size', W.DWORD), ('window', W.HWND), ('id', W.UINT), ('flags', W.UINT),
                ('callback', W.UINT), ('icon', W.HICON), ('tip', W.WCHAR * 128),
                ('state', W.DWORD), ('mask', W.DWORD), ('info', W.WCHAR * 256), ('version', W.UINT),
                ('title', W.WCHAR * 64), ('infoFlags', W.DWORD), ('guid', W.BYTE * 16), ('balloon', W.HICON)]


class _Window:
    def __init__(self, icon):
        self.icon = icon
        self.user = user = C.WinDLL('user32', use_last_error=True)
        shell = C.WinDLL('shell32', use_last_error=True)
        self.shell = _api(shell, 'Shell_NotifyIconW', W.BOOL, W.DWORD, C.POINTER(_Data))
        self.default = _api(user, 'DefWindowProcW', C.c_ssize_t, W.HWND, W.UINT, W.WPARAM, W.LPARAM)
        self.destroy = _api(user, 'DestroyIcon', W.BOOL, W.HICON)
        self.post = _api(user, 'PostMessageW', W.BOOL, W.HWND, W.UINT, W.WPARAM, W.LPARAM)
        self.created = _api(user, 'RegisterWindowMessageW', W.UINT, W.LPCWSTR)('TaskbarCreated')
        self.data = _Data(C.sizeof(_Data), None, 1, 0x87, CALLBACK)  # MESSAGE | ICON | TIP | SHOWTIP
        self.added = False

    def load(self):
        user = self.user
        taskbar = _api(user, 'FindWindowW', W.HWND, W.LPCWSTR, W.LPCWSTR)('Shell_TrayWnd', None)
        dpi = _api(user, 'GetDpiForWindow', W.UINT, W.HWND)(taskbar or self.data.window)
        metric = _api(user, 'GetSystemMetricsForDpi', C.c_int, C.c_int, W.UINT)
        size = metric(49, dpi or 96)  # SM_CXSMICON
        load = _api(user, 'LoadImageW', W.HANDLE, W.HINSTANCE, W.LPCWSTR, W.UINT, C.c_int, C.c_int, W.UINT)
        handle = load(None, str(Path(__file__).with_name('dafeiyu.ico')), 1, size, size, 0x10)
        if not handle:
            raise C.WinError(C.get_last_error())
        old = self.data.icon
        self.data.icon = handle
        if old:
            self.destroy(old)

    def refresh(self, force=False):
        tip = '大肥鱼 · ' + self.icon.state
        if force or not self.added or self.data.tip != tip:
            self.data.tip = tip
            if self.added and self.shell(1, C.byref(self.data)):  # NIM_MODIFY
                return
            self.added = bool(self.shell(0, C.byref(self.data)))  # Explorer may not yet be running.
            if self.added:
                self.data.version = 4
                self.shell(4, C.byref(self.data))  # NIM_SETVERSION

    def popup(self, position):
        user, hwnd = self.user, self.data.window
        handle = _api(user, 'CreatePopupMenu', W.HMENU)()
        if not handle:
            return
        try:
            append = _api(user, 'AppendMenuW', W.BOOL, W.HMENU, W.UINT, C.c_size_t, W.LPCWSTR)
            for command, label in menu(self.icon.state):
                append(handle, 0x800 if label is None else 0 if command else 1, command, label)
            x, y = C.c_short(position).value, C.c_short(position >> 16).value
            if (x, y) == (-1, -1):
                point = W.POINT()
                _api(user, 'GetCursorPos', W.BOOL, C.POINTER(W.POINT))(C.byref(point))
                x, y = point.x, point.y
            _api(user, 'SetForegroundWindow', W.BOOL, W.HWND)(hwnd)
            track = _api(user, 'TrackPopupMenu', W.BOOL, W.HMENU, W.UINT, C.c_int, C.c_int, C.c_int,
                         W.HWND, C.c_void_p)
            track(handle, 2, x, y, 0, hwnd, None)  # TPM_RIGHTBUTTON. Windows sends WM_COMMAND.
            self.post(hwnd, 0, 0, 0)
        finally:
            _api(user, 'DestroyMenu', W.BOOL, W.HMENU)(handle)

    def procedure(self, hwnd, message, wparam, lparam):
        if message == CALLBACK:
            notify(lparam & 0xffff, self.icon.action, lambda: self.popup(wparam))
        elif message == 0x111:  # WM_COMMAND
            self.icon.action(wparam & 0xffff)
        elif message == 0x11:  # WM_QUERYENDSESSION
            return 1
        elif message == 0x16:  # WM_ENDSESSION
            if wparam:
                self.icon.action(EXIT)
                self.shell(2, C.byref(self.data))
                self.icon.finished.wait(4.5)
        elif message == 0x10:  # WM_CLOSE
            self.icon.action(EXIT)
        elif message == 0x113:  # WM_TIMER
            if self.icon.finished.is_set():
                _api(self.user, 'EndMenu', W.BOOL)()
                _api(self.user, 'PostQuitMessage', None, C.c_int)(0)
            else:
                self.refresh()
        elif message == self.created or message in (0x2e0, 0x7e):  # DPI/display change
            if message == self.created:
                self.added = False
            try:
                self.load()
            except OSError:
                pass  # Keep the previous icon.
            self.refresh(True)
        else:
            return self.default(hwnd, message, wparam, lparam)
        return 0

    def pump(self, ready):
        user = self.user
        kernel = C.WinDLL('kernel32', use_last_error=True)
        module = _api(kernel, 'GetModuleHandleW', W.HMODULE, W.LPCWSTR)(None)
        _api(user, 'SetThreadDpiAwarenessContext', W.HANDLE, W.HANDLE)(-4)  # PER_MONITOR_AWARE_V2
        proc = C.WINFUNCTYPE(C.c_ssize_t, W.HWND, W.UINT, W.WPARAM, W.LPARAM)

        class WindowClass(C.Structure):
            _fields_ = [('style', W.UINT), ('procedure', proc), ('classExtra', C.c_int), ('windowExtra', C.c_int),
                        ('instance', W.HINSTANCE), ('icon', W.HICON), ('cursor', W.HANDLE), ('brush', W.HBRUSH),
                        ('menu', W.LPCWSTR), ('name', W.LPCWSTR)]

        # A top-level, never shown window receives broadcasts. A message-only window would miss them.
        wc = WindowClass(procedure=proc(self.procedure), instance=module, name=CLASS)
        if not self.created or not _api(user, 'RegisterClassW', W.ATOM, C.POINTER(WindowClass))(C.byref(wc)):
            raise C.WinError(C.get_last_error())
        create = _api(user, 'CreateWindowExW', W.HWND, W.DWORD, W.LPCWSTR, W.LPCWSTR, W.DWORD,
                      C.c_int, C.c_int, C.c_int, C.c_int, W.HWND, W.HMENU, W.HINSTANCE, C.c_void_p)
        try:
            self.data.window = create(0, CLASS, '大肥鱼', 0x80000000, 0, 0, 0, 0, None, None, module, None)
            if not self.data.window:
                raise C.WinError(C.get_last_error())
            self.load()
            self.refresh()
            if not _api(user, 'SetTimer', C.c_size_t, W.HWND, C.c_size_t, W.UINT, C.c_void_p)(
                    self.data.window, 1, 500, None):
                raise C.WinError(C.get_last_error())
            ready.set()
            msg = W.MSG()
            get = _api(user, 'GetMessageW', C.c_int, C.POINTER(W.MSG), W.HWND, W.UINT, W.UINT)
            translate = _api(user, 'TranslateMessage', W.BOOL, C.POINTER(W.MSG))
            dispatch = _api(user, 'DispatchMessageW', C.c_ssize_t, C.POINTER(W.MSG))
            while (result := get(C.byref(msg), None, 0, 0)) > 0:
                translate(C.byref(msg))
                dispatch(C.byref(msg))
            if result < 0:
                raise C.WinError(C.get_last_error())
        finally:
            if self.data.window:
                self.shell(2, C.byref(self.data))  # NIM_DELETE
                _api(user, 'DestroyWindow', W.BOOL, W.HWND)(self.data.window)
            if self.data.icon:
                self.destroy(self.data.icon)
            _api(user, 'UnregisterClassW', W.BOOL, W.LPCWSTR, W.HINSTANCE)(CLASS, module)
