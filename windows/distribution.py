"""Assemble the per-user Windows workbench installer bundle."""
import argparse
from pathlib import Path
import shutil
import tempfile

from . import package
from .lifecycle import BOOTSTRAP


def build(source, version, destination):
    package.version_parts(version)
    if destination.exists():
        raise FileExistsError(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='.distribution-', dir=destination.parent) as temporary:
        bundle = Path(temporary) / 'bundle'
        module = bundle / 'bootstrap' / 'windows'
        module.mkdir(parents=True)
        for name in BOOTSTRAP:
            shutil.copyfile(source / 'windows' / name, module / name)
        (module.parent / 'run.py').write_text(
            'from windows.lifecycle import command_line\nraise SystemExit(command_line())\n', encoding='ascii',
        )
        checksum = package.build(source, version, bundle / 'release.zip')
        for label, action in (('Install', 'install'), ('Upgrade', 'upgrade')):
            command = f'-E -s -B "%~dp0bootstrap/run.py" %* {action} "%~dp0release.zip" --sha256 {checksum}'
            lines = [
                '@echo off', 'setlocal DisableDelayedExpansion', 'where py.exe >nul 2>nul',
                'if errorlevel 1 (', f'  python {command}', ') else (', f'  py -3 {command}', ')',
                'exit /b %errorlevel%',
            ]
            (bundle / f'{label}-Dafeiyu.cmd').write_bytes(('\r\n'.join(lines) + '\r\n').encode('ascii'))
        bundle.rename(destination)


def main():
    parser = argparse.ArgumentParser(description='Build the Windows workbench installer bundle')
    parser.add_argument('version')
    parser.add_argument('destination', type=Path)
    parser.add_argument('--source', type=Path, default=Path(__file__).resolve().parents[1])
    args = parser.parse_args()
    build(args.source, args.version, args.destination)


if __name__ == '__main__':
    main()
