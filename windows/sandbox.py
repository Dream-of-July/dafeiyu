"""Capability-free Windows AppContainer for one supervised process."""
from contextlib import ExitStack, contextmanager
import ctypes as C
from ctypes import wintypes as W
import os
from pathlib import Path
import subprocess
import sys
import uuid


class StartupInfo(C.Structure):
    _fields_ = [
        ('cb', W.DWORD), ('reserved', W.LPWSTR), ('desktop', W.LPWSTR),
        ('title', W.LPWSTR), ('x', W.DWORD), ('y', W.DWORD), ('x_size', W.DWORD),
        ('y_size', W.DWORD), ('x_chars', W.DWORD), ('y_chars', W.DWORD),
        ('fill', W.DWORD), ('flags', W.DWORD), ('show', W.WORD),
        ('reserved_size', W.WORD), ('reserved_data', C.c_void_p),
        ('stdin', W.HANDLE), ('stdout', W.HANDLE), ('stderr', W.HANDLE),
    ]


class StartupInfoEx(C.Structure):
    _fields_ = [('info', StartupInfo), ('attributes', C.c_void_p)]


class ProcessInfo(C.Structure):
    _fields_ = [
        ('process', W.HANDLE), ('thread', W.HANDLE),
        ('pid', W.DWORD), ('tid', W.DWORD),
    ]


class SecurityCapabilities(C.Structure):
    _fields_ = [
        ('sid', C.c_void_p), ('capabilities', C.c_void_p),
        ('count', W.DWORD), ('reserved', W.DWORD),
    ]


def _api(dll, name, result, *args):
    function = getattr(dll, name)
    function.restype, function.argtypes = result, args
    return function


def _check(ok):
    if not ok:
        raise C.WinError(C.get_last_error())


class AppContainer:
    def __init__(self, name=None):
        self.persistent = name is not None
        self.name = 'Dafeiyu.' + (name if name is not None else uuid.uuid4().hex)

    def __enter__(self):
        if sys.platform != 'win32':
            raise OSError('AppContainer requires Windows')
        userenv = C.WinDLL('userenv', use_last_error=True)
        advapi = C.WinDLL('advapi32', use_last_error=True)
        self.kernel = C.WinDLL('kernel32', use_last_error=True)
        self.close = _api(self.kernel, 'CloseHandle', W.BOOL, W.HANDLE)
        self.free_sid = _api(advapi, 'FreeSid', C.c_void_p, C.c_void_p)
        self.delete_profile = _api(userenv, 'DeleteAppContainerProfile', C.c_long, W.LPCWSTR)
        create = _api(
            userenv, 'CreateAppContainerProfile', C.c_long,
            W.LPCWSTR, W.LPCWSTR, W.LPCWSTR, C.c_void_p, W.DWORD, C.POINTER(C.c_void_p),
        )
        self.sid = C.c_void_p()
        result = create(self.name, 'Dafeiyu isolation', 'Dafeiyu AppContainer', None, 0, C.byref(self.sid))
        if self.persistent and result & 0xffffffff == 0x800700b7:
            derive = _api(userenv, 'DeriveAppContainerSidFromAppContainerName', C.c_long,
                          W.LPCWSTR, C.POINTER(C.c_void_p))
            result = derive(self.name, C.byref(self.sid))
        if result != 0:
            raise OSError('Windows 无法创建隔离环境，大肥鱼因此没有启动。请安装最新的 Windows 更新，并确认 '
                          f'Windows 防火墙服务（mpssvc）正在运行，然后重试（错误代码 0x{result & 0xffffffff:08x}）')
        return self

    def __exit__(self, exc_type, exc, traceback):
        self.free_sid(self.sid)
        if self.persistent:
            return
        result = self.delete_profile(self.name)
        if result != 0 and exc is None:
            raise OSError(f'DeleteAppContainerProfile failed: 0x{result & 0xffffffff:08x}')

    def sid_string(self):
        advapi = C.WinDLL('advapi32', use_last_error=True)
        convert = _api(advapi, 'ConvertSidToStringSidW', W.BOOL, C.c_void_p, C.POINTER(W.LPWSTR))
        free = _api(self.kernel, 'LocalFree', C.c_void_p, C.c_void_p)
        value = W.LPWSTR()
        _check(convert(self.sid, C.byref(value)))
        try:
            return value.value
        finally:
            free(C.cast(value, C.c_void_p))

    @contextmanager
    def _inheritable_streams(self, streams):
        import msvcrt

        process = _api(self.kernel, 'GetCurrentProcess', W.HANDLE)()
        duplicate = _api(
            self.kernel, 'DuplicateHandle', W.BOOL,
            W.HANDLE, W.HANDLE, W.HANDLE, C.POINTER(W.HANDLE), W.DWORD, W.BOOL, W.DWORD,
        )
        with ExitStack() as stack:
            handles = []
            for stream in streams:
                handle = W.HANDLE()
                _check(duplicate(process, msvcrt.get_osfhandle(stream.fileno()), process,
                                 C.byref(handle), 0, True, 2))
                stack.callback(self.close, handle)
                handles.append(handle.value)
            yield (W.HANDLE * 3)(*handles)

    @contextmanager
    def _startup(self, handles):
        initialize = _api(
            self.kernel, 'InitializeProcThreadAttributeList', W.BOOL,
            C.c_void_p, W.DWORD, W.DWORD, C.POINTER(C.c_size_t),
        )
        update = _api(
            self.kernel, 'UpdateProcThreadAttribute', W.BOOL,
            C.c_void_p, W.DWORD, C.c_size_t, C.c_void_p, C.c_size_t, C.c_void_p, C.c_void_p,
        )
        delete = _api(self.kernel, 'DeleteProcThreadAttributeList', None, C.c_void_p)
        size = C.c_size_t()
        count = 1 if handles is None else 2
        initialize(None, count, 0, C.byref(size))
        _check(size.value)
        attributes = C.create_string_buffer(size.value)
        _check(initialize(attributes, count, 0, C.byref(size)))
        try:
            capabilities = SecurityCapabilities(self.sid, None, 0, 0)
            security_capabilities_attribute = 0x00020009
            _check(update(
                attributes, 0, security_capabilities_attribute,
                C.byref(capabilities), C.sizeof(capabilities), None, None,
            ))
            startup = StartupInfoEx()
            startup.info.cb = C.sizeof(startup)
            startup.attributes = C.cast(attributes, C.c_void_p)
            if handles is not None:
                handle_list_attribute = 0x00020002
                _check(update(attributes, 0, handle_list_attribute,
                              C.byref(handles), C.sizeof(handles), None, None))
                startup.info.flags = 0x100  # STARTF_USESTDHANDLES
                startup.info.stdin, startup.info.stdout, startup.info.stderr = handles
            yield startup
        finally:
            delete(attributes)

    @contextmanager
    def start(self, executable, args, *, directory, stdio=None, service=False, memory=None, processes=1):
        executable = Path(executable)
        directory = Path(directory)
        if not executable.is_absolute() or not directory.is_absolute():
            raise ValueError('absolute paths are required')
        # Windows uses the account profile paths to initialize an AppContainer.
        # Pass only these OS paths and an explicit system search path.
        root = os.environ['SystemRoot']
        paths = {
            name: os.environ[name]
            for name in ('APPDATA', 'HOMEDRIVE', 'HOMEPATH', 'LOCALAPPDATA',
                         'ProgramData', 'ProgramFiles', 'ProgramFiles(x86)', 'SystemDrive',
                         'SystemRoot', 'USERPROFILE', 'WINDIR')
            if name in os.environ
        }
        paths.update(PATH=str(Path(root) / 'System32'), TEMP=str(directory), TMP=str(directory))
        entries = (f'{name}={paths[name]}\0' for name in sorted(paths, key=str.casefold))
        environment = C.create_unicode_buffer(''.join(entries))
        command = C.create_unicode_buffer(subprocess.list2cmdline([str(executable), *args]))
        proc = ProcessInfo()
        create_process = _api(
            self.kernel, 'CreateProcessW', W.BOOL,
            W.LPCWSTR, W.LPWSTR, C.c_void_p, C.c_void_p, W.BOOL, W.DWORD,
            C.c_void_p, W.LPCWSTR, C.POINTER(StartupInfoEx), C.POINTER(ProcessInfo),
        )
        wait = _api(self.kernel, 'WaitForSingleObject', W.DWORD, W.HANDLE, W.DWORD)
        resume = _api(self.kernel, 'ResumeThread', W.DWORD, W.HANDLE)
        terminate = _api(self.kernel, 'TerminateProcess', W.BOOL, W.HANDLE, W.UINT)
        exit_code = _api(self.kernel, 'GetExitCodeProcess', W.BOOL, W.HANDLE, C.POINTER(W.DWORD))
        create_suspended = 0x4
        unicode_environment = 0x400
        extended_startup = 0x80000
        no_window = 0x08000000
        if stdio is not None and len(stdio) != 3:
            raise ValueError('stdio requires stdin, stdout and stderr')
        with ExitStack() as stack:
            handles = stack.enter_context(self._inheritable_streams(stdio)) if stdio is not None else None
            startup = stack.enter_context(self._startup(handles))
            _check(create_process(
                str(executable), command, None, None, handles is not None,
                create_suspended | unicode_environment | extended_startup | no_window,
                environment, str(directory), C.byref(startup), C.byref(proc),
            ))
        try:
            from luo.tool_runtime import _windows_job
            # Assign while suspended so no child code can run before the process limit.
            with _windows_job(proc.process, kill_on_close=True, service=service, memory=memory,
                              processes=processes):
                _check(resume(proc.thread) != 0xffffffff)

                def wait_for_exit(timeout):
                    if not 0 < timeout <= 120:
                        raise ValueError('a bounded timeout is required')
                    result = wait(proc.process, int(timeout * 1000))
                    if result == 0x102:
                        raise subprocess.TimeoutExpired(str(executable), timeout)
                    _check(result == 0)
                    code = W.DWORD()
                    _check(exit_code(proc.process, C.byref(code)))
                    return code.value

                yield proc.pid, wait_for_exit
        finally:
            if wait(proc.process, 0) == 0x102:
                terminate(proc.process, 1)
                wait(proc.process, 5000)
            self.close(proc.thread)
            self.close(proc.process)

    def run(self, executable, args, *, directory, timeout=10, stdio=None, **limits):
        with self.start(executable, args, directory=directory, stdio=stdio, **limits) as (_, wait):
            return wait(timeout)
