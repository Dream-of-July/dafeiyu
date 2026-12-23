"""Handle-based file and process operations for native Windows."""
from contextlib import ExitStack, contextmanager
import ctypes as C
from ctypes import wintypes as W
import msvcrt
import os
from pathlib import Path, PureWindowsPath
import stat


_kernel = C.WinDLL('kernel32', use_last_error=True)
_advapi = C.WinDLL('advapi32', use_last_error=True)
_POINTER = C.POINTER(C.c_void_p)
_READ_ATTRIBUTES, _READ_CONTROL = 0x80, 0x20000
_GENERIC_READ, _GENERIC_WRITE = 0x80000000, 0x40000000
_SHARE_READ_WRITE, _SHARE_DELETE = 3, 4
_OPEN, _CREATE_NEW, _OPEN_ALWAYS = 3, 1, 4
_REPARSE, _BACKUP = 0x00200000, 0x02000000
_FILE_ATTRIBUTE_DIRECTORY = 0x10
_broker = None
_sandbox_roots = ()


def set_network_broker(broker):
    global _broker
    if not fenced() or _broker is not None:
        raise PermissionError('an isolated process can install its network broker once')
    _broker = broker


def network_broker():
    return _broker


def _api(dll, name, result, *args):
    function = getattr(dll, name)
    function.restype, function.argtypes = result, args
    return function


def _check(condition):
    if not condition:
        raise C.WinError(C.get_last_error())


class _AttributeTag(C.Structure):
    _fields_ = [('attributes', W.DWORD), ('tag', W.DWORD)]


class _Acl(C.Structure):
    _fields_ = [('revision', W.BYTE), ('reserved', W.BYTE), ('size', W.WORD),
                ('count', W.WORD), ('reserved2', W.WORD)]


class _SecurityAttributes(C.Structure):
    _fields_ = [('size', W.DWORD), ('descriptor', C.c_void_p), ('inherit', W.BOOL)]


_create = _api(_kernel, 'CreateFileW', W.HANDLE, W.LPCWSTR, W.DWORD, W.DWORD,
               C.c_void_p, W.DWORD, W.DWORD, W.HANDLE)
_mkdir = _api(_kernel, 'CreateDirectoryW', W.BOOL, W.LPCWSTR, C.c_void_p)
_attributes = _api(_kernel, 'GetFileInformationByHandleEx', W.BOOL, W.HANDLE,
                   C.c_int, C.c_void_p, W.DWORD)
_file_type = _api(_kernel, 'GetFileType', W.DWORD, W.HANDLE)
_close = _api(_kernel, 'CloseHandle', W.BOOL, W.HANDLE)
_local_free = _api(_kernel, 'LocalFree', C.c_void_p, C.c_void_p)
_current_process = _api(_kernel, 'GetCurrentProcess', W.HANDLE)
_open_token = _api(_advapi, 'OpenProcessToken', W.BOOL, W.HANDLE, W.DWORD, C.POINTER(W.HANDLE))
_token_info = _api(_advapi, 'GetTokenInformation', W.BOOL, W.HANDLE, C.c_int,
                  C.c_void_p, W.DWORD, C.POINTER(W.DWORD))
_sid_text = _api(_advapi, 'ConvertSidToStringSidW', W.BOOL, C.c_void_p, C.POINTER(W.LPWSTR))
_security = _api(_advapi, 'GetSecurityInfo', W.DWORD, W.HANDLE, C.c_int,
                 W.DWORD, _POINTER, _POINTER, _POINTER, _POINTER, _POINTER)
_get_ace = _api(_advapi, 'GetAce', W.BOOL, C.c_void_p, W.DWORD, _POINTER)
_security_descriptor = _api(_advapi, 'ConvertStringSecurityDescriptorToSecurityDescriptorW',
                           W.BOOL, W.LPCWSTR, W.DWORD, _POINTER, C.c_void_p)


def _open(path, access, share, creation, is_dir, attributes=None):
    handle = _create(str(path), access, share, attributes, creation, _REPARSE | (_BACKUP if is_dir else 0), None)
    if handle == W.HANDLE(-1).value:
        raise C.WinError(C.get_last_error())
    try:
        if _file_type(handle) != 1:
            raise ValueError('expected a disk file or directory')
        tag = _AttributeTag()
        _check(_attributes(handle, 9, C.byref(tag), C.sizeof(tag)))
        if (tag.attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT
                or bool(tag.attributes & _FILE_ATTRIBUTE_DIRECTORY) != is_dir):
            raise ValueError('reparse point or unexpected file type')
        return handle
    except BaseException:
        _close(handle)
        raise


def _descriptor(handle, flags):
    try:
        return msvcrt.open_osfhandle(handle, flags | os.O_BINARY)
    except BaseException:
        _close(handle)
        raise


def set_sandbox_roots(*paths):
    """Anchor private opens to directories already pinned by the supervisor."""
    global _sandbox_roots
    if not fenced() or _sandbox_roots:
        raise PermissionError('sandbox roots may only be installed once')
    roots = tuple(Path(os.path.abspath(path)) for path in paths)
    handles = []
    try:
        for root in roots:
            handles.append(_open(root, _READ_ATTRIBUTES, _SHARE_READ_WRITE, _OPEN, True))
    except BaseException:
        for handle in handles:
            _close(handle)
        raise
    # Keep the handles open for the process lifetime. The kernel closes them.
    _sandbox_roots = tuple(zip(roots, handles))


@contextmanager
def _ancestors(path):
    path = Path(os.path.abspath(path))
    if len(path.drive) != 2 or not path.drive.endswith(':'):
        raise ValueError('expected a local volume')
    parents = list(reversed(path.parents))
    if _sandbox_roots:
        anchors = [root for root, _ in _sandbox_roots if path.is_relative_to(root)]
        if not anchors:
            raise PermissionError('private paths must stay within the isolated data or program directory')
        parents = [parent for parent in parents if parent.is_relative_to(anchors[0])]
    with ExitStack() as stack:
        for parent in parents:
            handle = _open(parent, 0, _SHARE_READ_WRITE, _OPEN, True)
            stack.callback(_close, handle)
        yield path


class _Directory:
    def __init__(self, path, fd):
        self.path, self.fd = path, fd


@contextmanager
def directory(path):
    with _ancestors(path) as pinned:
        handle = _open(pinned, _READ_ATTRIBUTES | _READ_CONTROL, _SHARE_READ_WRITE, _OPEN, True)
        fd = _descriptor(handle, os.O_RDONLY)
        try:
            yield _Directory(pinned, fd)
        finally:
            os.close(fd)


def _child(parent, name):
    part = PureWindowsPath(name)
    if (part.anchor or len(part.parts) != 1 or part.name == '..' or part.is_reserved()
            or ':' in part.name or part.name.endswith((' ', '.'))):
        raise ValueError('expected a regular directory entry')
    return parent.path / part.name


def directory_info(handle):
    return os.fstat(handle.fd)


def open_file(path, flags=os.O_RDONLY, *, parent=None, mode=0o600, nonblocking=True):
    access_mode = flags & (os.O_WRONLY | os.O_RDWR)
    access = _GENERIC_WRITE if access_mode == os.O_WRONLY else _GENERIC_READ
    if access_mode == os.O_RDWR:
        access |= _GENERIC_WRITE
    creation = _OPEN
    if flags & os.O_CREAT:
        creation = _CREATE_NEW if flags & os.O_EXCL else _OPEN_ALWAYS
    if flags & ~(os.O_RDONLY | os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_EXCL):
        raise ValueError('unsupported secure file flags')
    with ExitStack() as stack:
        target = _child(parent, path) if parent is not None else stack.enter_context(_ancestors(path))
        attributes = stack.enter_context(_private_attributes(False)) if flags & os.O_CREAT else None
        handle = _open(target, access | _READ_CONTROL, _SHARE_READ_WRITE | _SHARE_DELETE,
                       creation, False, attributes)
        return _descriptor(handle, access_mode)


@contextmanager
def _token():
    handle = W.HANDLE()
    _check(_open_token(_current_process(), 8, C.byref(handle)))
    try:
        yield handle
    finally:
        _close(handle)


def _information(token, kind):
    size = W.DWORD()
    _token_info(token, kind, None, 0, C.byref(size))
    _check(size.value)
    result = C.create_string_buffer(size.value)
    _check(_token_info(token, kind, result, size.value, C.byref(size)))
    return result


def fenced():
    with _token() as token:
        return bool(W.DWORD.from_buffer(_information(token, 29)).value)


def _sid(pointer):
    value = W.LPWSTR()
    _check(_sid_text(pointer, C.byref(value)))
    try:
        return value.value
    finally:
        _local_free(C.cast(value, C.c_void_p))


def _identities():
    with _token() as token:
        user = _information(token, 1)
        user_sid = _sid(C.c_void_p.from_buffer(user).value)
        permitted = {user_sid, 'S-1-5-18', 'S-1-5-32-544'}
        app = _information(token, 31)
        app_sid = C.c_void_p.from_buffer(app).value
        if app_sid:
            permitted.add(_sid(app_sid))
        return user_sid, permitted


@contextmanager
def _private_attributes(is_dir, app_sid=None):
    owner, identities = _identities()
    if app_sid is not None:
        if not app_sid.startswith('S-1-15-2-') or not all(part.isdecimal() for part in app_sid.split('-')[1:]):
            raise ValueError('invalid application identity')
        identities.add(app_sid)
    flags = 'OICI' if is_dir else ''
    aces = ''.join(f'(A;{flags};FA;;;{sid})' for sid in sorted(identities))
    descriptor = C.c_void_p()
    label = f'S:(ML;{flags};NW;;;LW)' if app_sid else ''
    _check(_security_descriptor(f'O:{owner}D:P{aces}{label}', 1, C.byref(descriptor), None))
    attributes = _SecurityAttributes(C.sizeof(_SecurityAttributes), descriptor, False)
    try:
        yield C.byref(attributes)
    finally:
        _local_free(descriptor)


def private_mkdir(path, *, parents=False, app_sid=None):
    path = Path(path)
    if any(path == root for root, _ in _sandbox_roots):
        if not private_directory(path):
            raise PermissionError('sandbox data directory has an unexpected ACL')
        return
    if parents and not path.parent.exists():
        private_mkdir(path.parent, parents=True)
    with _ancestors(path) as target, _private_attributes(True, app_sid) as attributes:
        if not _mkdir(str(target), attributes):
            error = C.get_last_error()
            if error != 183:
                raise C.WinError(error)
    if not private_directory(path, app_sid=app_sid):
        raise PermissionError('directory is not private to the Windows account')


def prepare_database(path):
    fd = open_file(path, os.O_RDWR | os.O_CREAT)
    try:
        enforce_private(fd)
    finally:
        os.close(fd)


def _private_acl(fd, app_sid=None):
    user_sid, permitted = _identities()
    permitted.add('S-1-3-4')
    if app_sid:
        permitted.add(app_sid)
    owner, dacl, descriptor = C.c_void_p(), C.c_void_p(), C.c_void_p()
    result = _security(msvcrt.get_osfhandle(fd), 1, 5, C.byref(owner), None,
                       C.byref(dacl), None, C.byref(descriptor))
    try:
        if result:
            raise C.WinError(result)
        if not owner.value or _sid(owner) != user_sid or not dacl.value:
            return False
        for index in range(_Acl.from_address(dacl.value).count):
            ace = C.c_void_p()
            _check(_get_ace(dacl, index, C.byref(ace)))
            kind, flags = C.string_at(ace, 2)
            if kind == 1:  # a deny ACE cannot grant access
                continue
            if kind != 0:
                return False
            holder = _sid(ace.value + 8)
            if holder not in permitted and not (holder == 'S-1-3-0' and flags & 8):
                return False
        return True
    finally:
        if descriptor.value:
            _local_free(descriptor)


def private_file(fd, *, exact=None, mask=0o077):
    info = os.fstat(fd)
    return stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and _private_acl(fd)


def private_stat(parent, name, *, exact=None, mask=0o077):
    fd = open_file(name, parent=parent)
    try:
        if not private_file(fd):
            raise ValueError('invalid private file ACL')
        return os.fstat(fd)
    finally:
        os.close(fd)


def private_path(path, *, exact=None, mask=0o077, info=None):
    fd = open_file(path)
    try:
        return private_file(fd)
    finally:
        os.close(fd)


def private_permissions(path):
    return private_path(path)


def private_directory(path, *, mask=0o077, handle=None, app_sid=None):
    if handle is not None:
        return _private_acl(handle.fd, app_sid)
    with directory(path) as pinned:
        return _private_acl(pinned.fd, app_sid)


def enforce_private(fd):
    if not private_file(fd):
        raise PermissionError('file is not private to the Windows account')


def enforce_private_path(path):
    if not private_path(path):
        raise PermissionError('file is not private to the Windows account')


def lock_exclusive(fd):
    os.lseek(fd, 0, os.SEEK_SET)
    msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)


def replace(source, target, *, parent=None):
    if parent is not None:
        source, target = _child(parent, source), _child(parent, target)
    os.replace(source, target)


def unlink(path, *, parent=None):
    os.unlink(_child(parent, path) if parent is not None else path)


def data_home():
    return Path(os.environ['LOCALAPPDATA']) / 'Dafeiyu/data-live'


def terminate_group(process, signal):
    # Windows supervisors must terminate their job, not search for PIDs.
    process.terminate_job()


def image_command(kind, *args, folder, timeout):
    raise OSError('Native image conversion is not configured')


def network(*, cancelled, rank, run=None):
    return None  # Phone access needs a trustworthy native network identity.
