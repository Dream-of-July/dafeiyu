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
OPEN, HELP, RESTART, EXIT = range(1, 5)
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
        elif item in (OPEN, HELP):
            open_browser(supervisor.ADDRESS if item == OPEN else GUIDE)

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
