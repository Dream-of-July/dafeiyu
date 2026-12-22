"""Opt-in local startup wiring. No secrets in configuration or status output."""
from __future__ import annotations

import json
import os
import re
import stat
import subprocess
import sys

from . import bridge, outside


class _Unavailable(Exception):
    pass


def _require(ok):
    if not ok:
        raise ValueError('invalid local configuration')


def _unique(pairs):
    result = {}
    for key, value in pairs:
        _require(key not in result)
        result[key] = value
    return result


def _private_file(directory, filename, limit):
    # The directory is already open. A symlink, FIFO or hard link cannot be
    # substituted for a regular, owner-only file between inspection and read.
    fd = os.open(filename, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
                 dir_fd=directory)
    try:
        info = os.fstat(fd)
        _require(stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid()
                 and stat.S_IMODE(info.st_mode) == 0o600
                 and info.st_nlink == 1 and 0 < info.st_size <= limit)
        value = os.read(fd, limit + 1)
        _require(len(value) == info.st_size)
        return value
    finally:
        os.close(fd)


def _reference(ref, filename):
    _require(type(ref) is dict)
    if set(ref) == {'file'}:
        _require(ref['file'] == filename)
        return filename
    _require(set(ref) == {'keychain'} and type(ref['keychain']) is dict)
    entry = ref['keychain']
    _require(set(entry) == {'service', 'account'})
    for part in entry.values():
        _require(type(part) is str and 1 <= len(part) <= 128
                 and part.isprintable() and part.strip() == part
                 and not part.startswith('-'))
    return (entry['service'], entry['account'])


def _secret(directory, ref):
    if ref is None:
        return ''
    try:
        if type(ref) is str:
            raw = _private_file(directory, ref, 4098)
        else:
            if sys.platform != 'darwin' or outside.enabled():
                raise _Unavailable()
            # Only fixed system binaries with exact item selectors. No shell,
            # user-provided commands, passwords in argv, or Keychain searches.
            service, account = ref
            raw = subprocess.run(
                ['/usr/bin/security', 'find-generic-password', '-s', service,
                 '-a', account, '-w'],
                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                shell=False, timeout=4, check=True,
            ).stdout
        value = raw.decode('ascii').removesuffix('\n').removesuffix('\r')
        if not re.fullmatch(r'[!-~]{1,4096}', value):
            raise _Unavailable()
        return value
    except (OSError, ValueError, subprocess.SubprocessError):
        raise _Unavailable() from None


def _provider(p):
    _require(type(p) is dict and p.get('consent') is True)
    lane = p.get('lane')
    _require(lane in ('terra', 'claude', 'local'))
    model = p.get('model')
    _require(type(model) is str and re.fullmatch(r'[A-Za-z0-9_.:/-]{1,120}', model))
    if lane == 'local':
        _require(p.keys() <= {'lane', 'model', 'base', 'consent', 'key'})
        base = p.get('base')
        _require(type(base) is str)
        address = re.fullmatch(r'http://127\.0\.0\.1:([1-9][0-9]{0,4})/v1/?', base)
        _require(address and int(address[1]) <= 65535)
    else:
        _require(p.keys() == {'lane', 'model', 'consent', 'key'})
    return _reference(p['key'], 'model.secret') if 'key' in p else None
