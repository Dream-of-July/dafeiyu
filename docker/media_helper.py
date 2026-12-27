"""Media helper: runs as the ``media`` user, stdin bytes in, framed result out."""
import sys
from pathlib import Path

OP_CODES = {'still': 0, 'video': 1, 'grid': 2, 'film': 3, 'short': 4, 'look': 5}
LIMIT = 48 * 1024 * 1024


def main():
    if len(sys.argv) != 3 or sys.argv[1] not in OP_CODES:
        return 2
    here = Path(__file__).resolve().parent
    # Works both from /opt/dafeiyu-media/media_helper.py and docker/media_helper.py.
    root = str(here if (here / 'platforms').is_dir() else here.parent)
    if root not in sys.path:
        sys.path.insert(0, root)
    from docker.isolation import offline
    offline()
    data = sys.stdin.buffer.read(LIMIT + 1)
    if len(data) > LIMIT:
        return 0
    from platforms.linux import decode_media
    result = decode_media(sys.argv[1], data, int(sys.argv[2]))
    sys.stdout.buffer.write(result)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
