"""What the console program needs from the Windows desktop: its window, sleep, the clipboard and links."""
from contextlib import ExitStack, contextmanager
import ctypes as C
from ctypes import wintypes as W
import sys
import threading
import time
import uuid

from .sandbox import _api


def interactive():
    """Whether a person can answer. The null device calls itself a terminal too, a console mode it has not."""
    import msvcrt

    try:
        handle = msvcrt.get_osfhandle(sys.stdin.fileno())
    except (AttributeError, OSError, ValueError):
        return False
    kernel = C.WinDLL('kernel32', use_last_error=True)
    mode = W.DWORD()
    return bool(_api(kernel, 'GetConsoleMode', W.BOOL, W.HANDLE, C.POINTER(W.DWORD))(handle, C.byref(mode)))


@contextmanager
def awake():
    """Keep the PC from going to sleep by itself. Waiting for messages does not count as activity."""
    kernel = C.WinDLL('kernel32', use_last_error=True)
    need = _api(kernel, 'SetThreadExecutionState', W.DWORD, W.DWORD)
    need(0x80000001)  # ES_CONTINUOUS | ES_SYSTEM_REQUIRED. The display may still turn off.
    try:
        yield
    finally:
        need(0x80000000)


@contextmanager
def closing():
    """An event that is set when the user closes the console window.

    Windows ends the process when the handler returns, or after 5 s, so the handler waits for the block to finish."""
    asked, finished = threading.Event(), threading.Event()
    handler_type = C.WINFUNCTYPE(W.BOOL, W.DWORD)

    def handle(kind):
        if kind != 2:  # CTRL_CLOSE_EVENT. Ctrl+C stays with Python.
            return False
        asked.set()
        finished.wait(4.5)
        return True

    callback = handler_type(handle)
    kernel = C.WinDLL('kernel32', use_last_error=True)
    register = _api(kernel, 'SetConsoleCtrlHandler', W.BOOL, handler_type, W.BOOL)
    register(callback, True)
    try:
        yield asked
    finally:
        finished.set()
        if not asked.is_set():  # Otherwise Windows is still inside the handler.
            register(callback, False)


def clipboard():
    """The text on the clipboard, or nothing."""
    user = C.WinDLL('user32', use_last_error=True)
    kernel = C.WinDLL('kernel32', use_last_error=True)
    open_clipboard = _api(user, 'OpenClipboard', W.BOOL, W.HWND)
    close = _api(user, 'CloseClipboard', W.BOOL)
    get = _api(user, 'GetClipboardData', W.HANDLE, W.UINT)
    lock = _api(kernel, 'GlobalLock', C.c_void_p, W.HANDLE)
    unlock = _api(kernel, 'GlobalUnlock', W.BOOL, W.HANDLE)
    size = _api(kernel, 'GlobalSize', C.c_size_t, W.HANDLE)
    for _ in range(10):
        if open_clipboard(None):
            break
        time.sleep(.05)  # Another program has it open.
    else:
        return ''
    try:
        data = get(13)  # CF_UNICODETEXT. The clipboard keeps the handle.
        text = lock(data) if data else None
        if not text:
            return ''
        try:
            return C.wstring_at(text, size(data) // 2).partition('\0')[0]
        finally:
            unlock(data)
    finally:
        close()


def shortcut(path, target, arguments, folder, *, icon=None):
    """Write a link with IShellLinkW. WScript.Shell cannot hold names outside the system code page."""
    ole = C.WinDLL('ole32', use_last_error=True)
    initialize = _api(ole, 'CoInitializeEx', C.c_long, C.c_void_p, W.DWORD)
    uninitialize = _api(ole, 'CoUninitialize', None)
    create = _api(ole, 'CoCreateInstance', C.c_long, C.c_void_p, C.c_void_p, W.DWORD, C.c_void_p,
                  C.POINTER(C.c_void_p))

    def identifier(text):
        return C.create_string_buffer(uuid.UUID(text).bytes_le, 16)

    def succeed(result):
        if result < 0:
            raise OSError(f'Windows 无法创建快捷方式（0x{result & 0xffffffff:08X}）')

    def call(item, index, types, *values):
        table = C.cast(item, C.POINTER(C.POINTER(C.c_void_p)))[0]
        return C.WINFUNCTYPE(C.c_long, C.c_void_p, *types)(table[index])(item, *values)

    with ExitStack() as stack:
        if initialize(None, 2) >= 0:  # COINIT_APARTMENTTHREADED. It fails if COM already runs in another mode.
            stack.callback(uninitialize)
        link, file = C.c_void_p(), C.c_void_p()
        succeed(create(identifier('00021401-0000-0000-C000-000000000046'), None, 1,  # ShellLink, in this process
                       identifier('000214F9-0000-0000-C000-000000000046'), C.byref(link)))
        stack.callback(call, link, 2, ())  # Release
        # Positions in the method tables of IShellLinkW and IPersistFile
        succeed(call(link, 20, (W.LPCWSTR,), str(target)))  # SetPath
        succeed(call(link, 11, (W.LPCWSTR,), arguments))  # SetArguments
        succeed(call(link, 9, (W.LPCWSTR,), str(folder)))  # SetWorkingDirectory
        if icon is not None:
            succeed(call(link, 17, (W.LPCWSTR, C.c_int), str(icon), 0))  # SetIconLocation
        succeed(call(link, 0, (C.c_void_p, C.POINTER(C.c_void_p)),
                     identifier('0000010B-0000-0000-C000-000000000046'), C.byref(file)))
        stack.callback(call, file, 2, ())
        succeed(call(file, 6, (W.LPCWSTR, W.BOOL), str(path), True))  # Save
