"""User-scoped Windows DPAPI credential files. This module never prints secrets."""
from pathlib import Path
import ctypes as C
from ctypes import wintypes as W
import os
import stat
import sys
import tempfile


NAMES = ('qq', 'model')
MAX_SECRET = 4096
MAX_BLOB = 16384


def plain(path, *, directory):
    """Reject links, junctions and other reparse points in managed paths."""
    info = path.lstat()
    kind = stat.S_ISDIR if directory else stat.S_ISREG
    if (not kind(info.st_mode)
            or getattr(info, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
            or not directory and info.st_nlink != 1):
        raise OSError(f'Not a regular managed {"directory" if directory else "file"}: {path.name}')


def atomic_write(path, data):
    try:
        plain(path, directory=False)
    except FileNotFoundError:
        pass
    stream = tempfile.NamedTemporaryFile(dir=path.parent, prefix='.pending-', delete=False)
    pending = Path(stream.name)
    try:
        with stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(pending, path)
    finally:
        pending.unlink(missing_ok=True)


class _Blob(C.Structure):
    _fields_ = [('size', W.DWORD), ('data', C.c_void_p)]


def _dpapi(data, name, *, decrypt=False):
    if sys.platform != 'win32':
        raise OSError('The credential vault requires Windows DPAPI')
    crypt = C.WinDLL('crypt32', use_last_error=True)
    kernel = C.WinDLL('kernel32', use_last_error=True)
    function = crypt.CryptUnprotectData if decrypt else crypt.CryptProtectData
    function.restype = W.BOOL
    function.argtypes = [C.POINTER(_Blob), C.c_void_p, C.POINTER(_Blob), C.c_void_p,
                         C.c_void_p, W.DWORD, C.POINTER(_Blob)]
    kernel.LocalFree.restype = C.c_void_p
    kernel.LocalFree.argtypes = [C.c_void_p]
    buffer = C.create_string_buffer(data)
    label = C.create_string_buffer(f'Dafeiyu.Windows.Credential.v1:{name}'.encode('ascii'))
    source = _Blob(len(data), C.addressof(buffer))
    entropy = _Blob(C.sizeof(label), C.addressof(label))
    target = _Blob()
    try:
        # CRYPTPROTECT_UI_FORBIDDEN, with the default current-user scope.
        if not function(C.byref(source), None, C.byref(entropy), None, None, 1, C.byref(target)):
            raise OSError('Windows could not unlock or protect the credential')
        return C.string_at(target.data, target.size)
    finally:
        C.memset(buffer, 0, C.sizeof(buffer))
        if target.data:
            C.memset(target.data, 0, target.size)
            kernel.LocalFree(target.data)


class CredentialVault:
    def __init__(self, folder):
        self.folder = Path(folder)
        plain(self.folder, directory=True)

    def _path(self, name):
        if name not in NAMES:
            raise ValueError('Unknown credential')
        return self.folder / (name + '.dpapi')

    @staticmethod
    def validate(value):
        if not isinstance(value, str) or not 1 <= len(value) <= MAX_SECRET or not all(
            '!' <= character <= '~' for character in value
        ):
            raise ValueError('Expected a non-empty ASCII access token with no spaces')

    def set(self, name, value):
        from platforms import native
        from platforms.base import atomic_write as write_private

        path = self._path(name)
        self.validate(value)
        with native.directory(self.folder) as parent:
            if not native.private_directory(self.folder, handle=parent):
                raise PermissionError('Windows credentials require a private directory')
            write_private(native, path.name, _dpapi(value.encode('ascii'), name), parent=parent)

    def get(self, name):
        from platforms import native

        path = self._path(name)
        with native.directory(self.folder) as parent:
            if not native.private_directory(self.folder, handle=parent):
                raise PermissionError('Windows credentials require a private directory')
            fd = native.open_file(path.name, parent=parent)
            with os.fdopen(fd, 'rb') as stream:
                native.enforce_private(fd)
                blob = stream.read(MAX_BLOB + 1)
        if not 0 < len(blob) <= MAX_BLOB:
            raise OSError('Invalid protected credential file')
        return _dpapi(blob, name, decrypt=True).decode('ascii')

    def contains(self, name):
        try:
            plain(self._path(name), directory=False)
        except FileNotFoundError:
            return False
        return True

    def delete(self, name):
        if self.contains(name):
            self._path(name).unlink()
