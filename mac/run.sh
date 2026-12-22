#!/bin/sh
set -eu
umask 077
cd -P "$(dirname "$0")"
# Double-clicking from Finder may omit Homebrew and python.org from PATH.
for candidate in /opt/homebrew/bin/python3 /usr/local/bin/python3 \
    /Library/Frameworks/Python.framework/Versions/Current/bin/python3 \
    "$(command -v python3 || true)" python3.14 python3.13 python3.12 python3.11; do
    [ -n "$candidate" ] || continue
    if [ "$candidate" = /usr/bin/python3 ] && [ "$(uname -s)" = Darwin ]; then
        /usr/bin/xcode-select -p >/dev/null 2>&1 || continue
    fi
    # Only a Python in one of these places can run inside the sandbox (_BIN in fence.py).
    if "$candidate" -I -B -c 'import os, sys
homes = ("/usr/", "/opt/homebrew/", "/Library/Developer/", "/Library/Frameworks/Python.framework/", "/Applications/Xcode.app/")
sys.exit(sys.version_info < (3, 11) or not all(
    os.path.realpath(p).startswith(homes) for p in (sys.executable, sys.base_prefix)))' >/dev/null 2>&1; then
        if [ "${1:-}" = setup ]; then
            shift
            exec "$candidate" -I -B ./setup.py "$@"
        fi
        exec "$candidate" -I -B ./manager.py "$@"
    fi
done
if [ "${1:-}" = setup ] && [ "${2:-}" = --check ]; then
    printf '%s\n' python_missing
    exit 1
fi
printf '%s\n' '需要从 python.org 或 Homebrew 安装的 Python 3.11 或更高版本（pyenv、uv、conda 的用不了）。装好后再双击原来的命令。' >&2
exit 1
