"""Give Windows test fixtures owner-only inherited permissions."""
import ctypes as C
from ctypes import wintypes as W
import os
from pathlib import Path
import sys
import unittest

from platforms import windows as native


def prepare_test_files():
    # Elevated Windows runners may default to owning new objects as the
    # Administrators group. Fixtures are supposed to belong to this user.
    access = 8 | 128  # TOKEN_QUERY | TOKEN_ADJUST_DEFAULT
    token = W.HANDLE()
    native._check(native._open_token(native._current_process(), access, C.byref(token)))
    try:
        owner = native._information(token, 1)
        set_information = native._api(native._advapi, 'SetTokenInformation', W.BOOL,
                                      W.HANDLE, C.c_int, C.c_void_p, W.DWORD)
        native._check(set_information(token, 4, owner, C.sizeof(C.c_void_p)))
    finally:
        native._close(token)
    temporary = Path(os.environ['RUNNER_TEMP']) / 'dafeiyu-private-tests'
    native.private_mkdir(temporary)
    os.environ['TMP'] = os.environ['TEMP'] = str(temporary)


if __name__ == '__main__':
    prepare_test_files()
    unittest.main(module=None)
