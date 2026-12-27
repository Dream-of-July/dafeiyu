"""User-scoped Windows DPAPI credential files. This module never prints secrets."""
from pathlib import Path
import ctypes as C
from ctypes import wintypes as W
import json
import os
import stat
import sys
import tempfile
import time


NAMES = ('qq', 'model')
MAX_SECRET = 4096
MAX_BLOB = 16384
DOCUMENTS = {'first-run.json', 'subscription.json', 'subscription-host.json'}
MAX_DOCUMENT = 131072


def plain(path, *, directory):
    """Reject links, junctions and other reparse points in managed paths."""
    info = path.lstat()
    kind = stat.S_ISDIR if directory else stat.S_ISREG
    if (not kind(info.st_mode)
            or getattr(info, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
            or not directory and info.st_nlink != 1):
        raise OSError(f'Not a regular managed {"directory" if directory else "file"}: {path.name}')


def atomic_write(path, data):
    from platforms import native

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
        native.replace(pending, path)
    finally:
        pending.unlink(missing_ok=True)


def reread(read, name):
    """Read a stored secret, and try again for a moment: a virus scanner may be holding its file."""
    for pause in (.2, .4, .8):
        try:
            return read(name)
        except OSError:
            time.sleep(pause)
    return read(name)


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
        if name not in NAMES and name not in DOCUMENTS:
            raise ValueError('Unknown credential')
        return self.folder / (name + '.dpapi')

    @staticmethod
    def validate(value):
        if not isinstance(value, str) or not 1 <= len(value) <= MAX_SECRET or not all(
            '!' <= character <= '~' for character in value
        ):
            raise ValueError('Expected a non-empty ASCII access token with no spaces')

    def set(self, name, value):
        if name not in NAMES:
            raise ValueError('Unknown credential')
        self.validate(value)
        self._set(name, value.encode('ascii'))

    def _set(self, name, data):
        from platforms import native
        from platforms.base import atomic_write as write_private

        path = self._path(name)
        with native.directory(self.folder) as parent:
            if not native.private_directory(self.folder, handle=parent):
                raise PermissionError('Windows credentials require a private directory')
            write_private(native, path.name, _dpapi(data, name), parent=parent)

    def get(self, name):
        if name not in NAMES:
            raise ValueError('Unknown credential')
        return self._get(name, MAX_BLOB).decode('ascii')

    def _get(self, name, limit):
        from platforms import native

        path = self._path(name)
        with native.directory(self.folder) as parent:
            if not native.private_directory(self.folder, handle=parent):
                raise PermissionError('Windows credentials require a private directory')
            fd = native.open_file(path.name, parent=parent)
            with os.fdopen(fd, 'rb') as stream:
                native.enforce_private(fd)
                blob = stream.read(limit + 1)
        if not 0 < len(blob) <= limit:
            raise OSError('Invalid protected credential file')
        return _dpapi(blob, name, decrypt=True)

    def set_document(self, name, value):
        if name not in DOCUMENTS or name == 'subscription.json' and not isinstance(value, dict):
            raise ValueError('Invalid subscription record')
        if name == 'subscription-host.json' and (not isinstance(value, str) or len(value) > 128):
            raise ValueError('Invalid subscription host')
        data = json.dumps(value, separators=(',', ':'), allow_nan=False).encode('utf-8')
        if len(data) > MAX_DOCUMENT:
            raise ValueError('Oversized subscription record')
        self._set(name, data)

    def get_document(self, name):
        if name not in DOCUMENTS:
            raise ValueError('Invalid subscription record')
        try:
            return json.loads(self._get(name, MAX_DOCUMENT+4096))
        except FileNotFoundError:
            return None

    def contains(self, name):
        try:
            plain(self._path(name), directory=False)
        except FileNotFoundError:
            return False
        return True

    def delete(self, name):
        if self.contains(name):
            self._path(name).unlink()
