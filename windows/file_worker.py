"""Isolated document entry. No broker, credentials, inherited environment or user path."""
from pathlib import Path
import json
import sys


def convert(formats, source, output, action, index, suffix):
    # Only in-process converters are available in the single-process job.
    def unsupported(*args, **kwargs):
        raise formats.Problem('unsupported')

    formats.legacy = formats.pdf = formats.video = unsupported
    formats.image = lambda *args: False
    return formats.convert_file(source, output, 'file'+suffix, action, index)


def main():
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from platforms import native
    if not native.fenced():
        raise PermissionError()
    import file_formats
    action, index, suffix = sys.argv[1:]
    folder = Path.cwd()
    result = convert(file_formats, folder/'input', folder, action, int(index), suffix)
    raw = json.dumps(result, ensure_ascii=False, allow_nan=False).encode()
    if len(raw) > 4 << 20:
        raise ValueError()
    sys.stdout.buffer.write(raw)


if __name__ == '__main__':
    try:
        main()
    except Exception:
        raise SystemExit(1) from None
