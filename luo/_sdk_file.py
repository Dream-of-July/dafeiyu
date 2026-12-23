"""Single offline catalog file. Only the two reviewed byte streams are accepted."""
import hashlib
import json
import os
from pathlib import Path
import stat
import sys

from . import onebot_catalog as baseline

LOCAL = Path(__file__).with_name('_sdk_local.json')
LIMIT = 128 * 1024
ARCHIVE_SHA512 = ('4949d7aaff35c85692c7eb813c7af2423bd4e8f9dce1097f6edde122fa27187e'
                  'b4b5e6a6441940bc00ed30212d76302664db32028c3c5f7d0901cb1cc62a5f07')
# Pin the entire document, including field order, titles and source metadata.
# The migration retains local descriptions that are absent from the archive.
DIGESTS = {
    '819a48f7b3af9712795156f23a9cc6cb30d06cdc64879ef53f81f1dc3cadabb2',  # migration
    '897d55e37e09ffc5b27a99a1930ba85be5b7afcf724d724848fbf6d61807c108',  # offline build
}


def decode(raw):
    if len(raw) > LIMIT:
        raise ValueError('文件过大')
    if hashlib.sha256(raw).hexdigest() not in DIGESTS:
        raise ValueError('内容摘要不匹配')
    data = json.loads(raw.decode('utf-8'))
    if set(data) != {'snow_catalog', 'sdk_shapes'}:
        raise ValueError('目录结构无效')
    catalog, shapes = data['snow_catalog'], data['sdk_shapes']
    if (set(catalog) != {'VERSION', 'SOURCE', 'SHA512', 'ACTIONS'}
            or set(shapes) != {'SOURCE', 'SPEC_DIGEST', 'OPEN_PARAMS', 'ITEMS', 'SHAPES'}
            or catalog['SHA512'] != ARCHIVE_SHA512 or shapes['SPEC_DIGEST'] != baseline.SPEC_DIGEST):
        raise ValueError('版本信息无效')
    actions, fields = catalog['ACTIONS'], shapes['SHAPES']
    if (actions.keys() != fields.keys() or not shapes['ITEMS'].keys() <= actions.keys()
            or not set(shapes['OPEN_PARAMS']) <= actions.keys()):
        raise ValueError('动作与字段目录不一致')
    for name, action in actions.items():
        if (len(action) != 3 or not all(type(v) is str and v for v in action)
                or len(fields[name]) != 2 or not all(type(v) is dict for v in fields[name])):
            raise ValueError('动作声明无效')
        actions[name] = tuple(action)
        fields[name] = tuple(fields[name])
    shapes['OPEN_PARAMS'] = tuple(shapes['OPEN_PARAMS'])
    return catalog, shapes


def _open_windows(path):
    import ctypes
    from ctypes import wintypes
    import msvcrt

    class FileAttributeTagInfo(ctypes.Structure):
        _fields_ = [('FileAttributes', wintypes.DWORD), ('ReparseTag', wintypes.DWORD)]

    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.CreateFileW.argtypes = [
        wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
        wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE,
    ]
    kernel.CreateFileW.restype = wintypes.HANDLE
    kernel.GetFileInformationByHandleEx.argtypes = [
        wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD,
    ]
    kernel.GetFileInformationByHandleEx.restype = wintypes.BOOL
    kernel.GetFileType.argtypes = [wintypes.HANDLE]
    kernel.GetFileType.restype = wintypes.DWORD
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel.CloseHandle.restype = wintypes.BOOL

    generic_read = 0x80000000
    share_read_write_delete = 0x7
    open_existing = 3
    open_reparse_point = 0x00200000
    handle = kernel.CreateFileW(
        os.fsdecode(path), generic_read, share_read_write_delete, None,
        open_existing, open_reparse_point, None,
    )
    if handle == wintypes.HANDLE(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        info = FileAttributeTagInfo()
        file_attribute_tag_info = 9
        if not kernel.GetFileInformationByHandleEx(
            handle, file_attribute_tag_info, ctypes.byref(info), ctypes.sizeof(info)
        ):
            raise ctypes.WinError(ctypes.get_last_error())
        file_attribute_reparse_point = 0x400
        file_type_disk = 1
        if info.FileAttributes & file_attribute_reparse_point or kernel.GetFileType(handle) != file_type_disk:
            raise ValueError('只接受普通文件')
        fd = msvcrt.open_osfhandle(handle, os.O_RDONLY | os.O_BINARY)
    except (OSError, ValueError):
        kernel.CloseHandle(handle)
        raise
    return fd


def load(path=LOCAL):
    try:
        try:
            if sys.platform == 'win32':
                fd = _open_windows(path)
            else:
                fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        except FileNotFoundError:
            return (dict(VERSION=baseline.VERSION, SOURCE=baseline.SOURCE, SHA512='', ACTIONS=baseline.ACTIONS),
                    dict(SOURCE=baseline.SOURCE, SPEC_DIGEST=baseline.SPEC_DIGEST, OPEN_PARAMS=baseline.OPEN_PARAMS,
                         ITEMS=baseline.ITEMS, SHAPES=baseline.SHAPES))
        with os.fdopen(fd, 'rb') as stream:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                raise ValueError('只接受普通文件')
            return decode(stream.read(LIMIT + 1))
    except (OSError, ValueError) as exc:
        raise RuntimeError(f'_sdk_local.json 无效，请用原始 SDK 压缩包重新生成。{exc}') from exc
