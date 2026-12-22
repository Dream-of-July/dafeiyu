"""Turn limits in one place. Defaults are generous; `<home>/limits.json` overrides them.

Every value is an integer inside a validated range. A missing, unreadable or
out-of-range entry falls back to its default, so a damaged file can never
close the chat loop. `save` is strict and writes atomically with mode 0600.
"""
import json
import os
import secrets
import stat
import threading
import time
from pathlib import Path

NAME = 'limits.json'
# name: (default, minimum, maximum)
RANGES = {
    'model_calls_per_turn': (8, 1, 16),
    'tool_steps_per_turn': (24, 1, 64),
    'turn_seconds': (90, 10, 300),
    'tool_call_chars': (4000, 200, 16000),
    'tool_results_bytes': (48000, 8000, 200000),
    'calls_per_lookup': (6, 1, 8),
    'message_age_seconds': (180, 30, 900),
    'reply_chars': (560, 40, 2000),
}
DEFAULTS = {k: v[0] for k, v in RANGES.items()}
REPLY_CHARS_MAX = RANGES['reply_chars'][2]

_lock = threading.Lock()
_cache = {}  # path -> (checked_at, stamp, values)


def _ok(name, value):
    low, high = RANGES[name][1:]
    return type(value) is int and low <= value <= high


def validate(patch):
    """Strict check for a settings form. Returns a clean copy or raises ValueError."""
    if type(patch) is not dict:
        raise ValueError('limits')
    for name, value in patch.items():
        if name not in RANGES:
            raise ValueError('unknown limit: ' + str(name)[:40])
        if not _ok(name, value):
            low, high = RANGES[name][1:]
            raise ValueError(f'{name} must be an integer from {low} to {high}')
    return dict(patch)


def _read(path):
    try:
        s = os.lstat(path)
        if (not stat.S_ISREG(s.st_mode) or s.st_nlink != 1 or s.st_uid != os.getuid()
                or s.st_size > 4096):
            return None, {}
        with open(path, 'rb') as f:
            data = json.loads(f.read(4097).decode('utf-8'))
        return (s.st_mtime_ns, s.st_size), data if type(data) is dict else {}
    except (OSError, ValueError, RecursionError):
        return None, {}


def load(home):
    """Fresh read. Unknown keys and invalid values are ignored."""
    values = dict(DEFAULTS)
    if home is None:
        return values
    _, data = _read(Path(home) / NAME)
    values.update({k: v for k, v in data.items() if k in RANGES and _ok(k, v)})
    return values


def of(home):
    """Cached view for hot paths. A change on disk is picked up within a second."""
    if home is None:
        return dict(DEFAULTS)
    path = str(Path(home) / NAME)
    now = time.monotonic()
    with _lock:
        hit = _cache.get(path)
        if hit and now - hit[0] < 1:
            return dict(hit[2])
    try:
        s = os.lstat(path)
        stamp = (s.st_mtime_ns, s.st_size)
    except OSError:
        stamp = None
    if hit and hit[1] == stamp:
        values = hit[2]
    else:
        values = load(home) if stamp else dict(DEFAULTS)
    with _lock:
        if len(_cache) > 64:
            _cache.clear()
        _cache[path] = (now, stamp, values)
    return dict(values)


def get(home, name):
    return of(home)[name]


def save(home, patch):
    """Merge a validated patch into limits.json. Returns the effective values."""
    patch = validate(patch)
    base = Path(home)
    path = base / NAME
    with _lock:
        _, data = _read(path)
        stored = {k: v for k, v in data.items() if k in RANGES and _ok(k, v)}
        stored.update(patch)
        body = json.dumps(stored, ensure_ascii=False, sort_keys=True, indent=1).encode()
        temp = base / ('.' + NAME + '.' + secrets.token_hex(8))
        fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        try:
            with os.fdopen(fd, 'wb') as f:
                f.write(body)
                f.flush()
                os.fsync(f.fileno())
            os.replace(temp, path)
        except BaseException:
            try:
                os.unlink(temp)
            except OSError:
                pass
            raise
        _cache.pop(str(path), None)
    return {**DEFAULTS, **stored}


def describe():
    """For a settings form: every limit with its default and range."""
    return [dict(name=k, default=d, minimum=low, maximum=high) for k, (d, low, high) in RANGES.items()]
