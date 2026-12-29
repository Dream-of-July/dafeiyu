"""Tiny real images used to detect which WIC formats this Windows machine decodes."""
import base64
import threading
import time

_ENCODED = {
    'jp2': (
'AAAADGpQICANCocKAAAAFGZ0eXBqcDIgAAAAAGpwMiAAAAAtanAyaAAAABZpaGRyAAAAEAAAABAAAwcHAAAAAAAPY29scgEA'
    'AAAAABAAAACranAyY/9P/1EALwAAAAAAEAAAABAAAAAAAAAAAAAAABAAAAAQAAAAAAAAAAAAAwcBAQcBAQcBAf9SAAwAAAAB'
    'AAQEBAAB/1wAEEBASEhQSEhQSEhQSEhQ/2QAJQABQ3JlYXRlZCBieSBPcGVuSlBFRyB2ZXJzaW9uIDIuNS4z/5AACgAAAAAA'
    'JwAB/5PB8gEHx9QCBM+0CARPgICAgICAgICAgICA/9k='
    ),
    'heic': (
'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'
    ),
    'avif': (
'AAAAIGZ0eXBhdmlmAAAAAGF2aWZtaWYxbWlhZk1BMUEAAAHSbWV0YQAAAAAAAAAhaGRscgAAAAAAAAAAcGljdAAAAAAAAAAA'
    'AAAAAAAAAAAOcGl0bQAAAAAAAQAAADBpbG9jAQAAAEQAAAIAAQABAAAAAQAAABYAAAAqAAIAAQAAAAEAAAAAAAAAFgAAAEJp'
    'aW5mAAAAAAACAAAAGmluZmUCAAAAAAEAAGF2MDFDb2xvcgAAAAAaaW5mZQIAAAAAAgAAYXYwMUFscGhhAAAAABppcmVmAAAA'
    'AAAAAA5hdXhsAAIAAQABAAAAw2lwcnAAAACdaXBjbwAAABRpc3BlAAAAAAAAACEAAAALAAAAEHBpeGkAAAAAAwgICAAAAAxh'
    'djFDgSAAAAAAABNjb2xybmNseAABAAQABoAAAAAOcGl4aQAAAAABCAAAAAxhdjFDgQAcAAAAADhhdXhDAAAAAHVybjptcGVn'
    'Om1wZWdCOmNpY3A6c3lzdGVtczphdXhpbGlhcnk6YWxwaGEAAAAAHmlwbWEAAAAAAAAAAgABBAECgwQAAgQBBYYHAAAASGlk'
    'YXQSAAoFGBTgphUyC0QAAMtWaAlT4lEgEgAKCDgU4KYQEEBpMhxEAAD1S9r83rfmZ1SErhkkwMhtvIoeVOK2dwyA'
    ),
}
_SAMPLES = {name: base64.b64decode(value) for name, value in _ENCODED.items()}

# Order matches the banners on Windows. JP2 needs a codec Windows does not ship.
LABELS = (
    ('jp2', 'JP2'),
    ('heic', 'HEIC（缺系统解码器）'),
    ('avif', 'AVIF（缺系统解码器）'),
)
ALL_LABELS = [label for _, label in LABELS]


AGAIN = 600  # seconds until a format that failed is tried again: the codec may have been installed since
_lock = threading.Lock()
_results = {}  # decoder: [labels, when to look again, whether a check is running]


def _opens(decode, kind):
    try:
        return bool(decode('still', _SAMPLES[kind], 10))
    except Exception:
        return False


def _check(decode, state, known):
    found = tuple(label for kind, label in LABELS if (known is None or label in known) and not _opens(decode, kind))
    with _lock:
        state[:] = [found, time.monotonic() + AGAIN, False]


def missing(decode):
    """Labels of the formats `decode("still", ...)` cannot open; empty until the first check has ended.

    This never waits. The page and the supervisor ask on every poll, and the supervisor gives
    /health well under a second, while each check starts a sandboxed process."""
    with _lock:
        state = _results.setdefault(decode, [None, 0, False])
        known, again, running = state
        start = not running and known != () and time.monotonic() >= again
        if start:
            state[2] = True
    if start:
        try:
            threading.Thread(target=_check, args=(decode, state, known), name='image-codecs', daemon=True).start()
        except RuntimeError:
            with _lock:
                state[2] = False
    return known or ()
