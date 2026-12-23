"""Assemble the per-user Windows installer with a private Python runtime."""
import argparse
from importlib.resources import files
from pathlib import Path
import shutil
import sys
import tempfile

from . import package
from .lifecycle import ENTRY, bootstrap_files


def copy_runtime(destination):
    original = Path(sys.executable).parent
    if sys.platform != 'win32' or not (original / 'DLLs').is_dir():
        raise OSError('Build the native installer with the official Windows Python distribution')
    ignores = shutil.ignore_patterns('__pycache__', 'site-packages', 'test', 'tests', 'idlelib',
                                     'tkinter', 'ensurepip', '*.pyc')
    for directory in ('DLLs', 'Lib'):
        shutil.copytree(original / directory, destination / directory, ignore=ignores)
    for path in original.iterdir():
        if path.suffix.lower() == '.dll' or path.name in ('python.exe', 'LICENSE.txt'):
            shutil.copyfile(path, destination / path.name)
    raw_zones = files('tzdata') / 'zoneinfo'
    shutil.copytree(raw_zones, destination / 'tzdb',
                    ignore=shutil.ignore_patterns('__pycache__', '*.py', '*.pyc'))


def build(source, version, destination):
    package.version_parts(version)
    if destination.exists():
        raise FileExistsError(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='.distribution-', dir=destination.parent) as temporary:
        bundle = Path(temporary) / 'bundle'
        bootstrap = bundle / 'bootstrap'
        runtime = bundle / 'python'
        copy_runtime(runtime)
        for name in bootstrap_files(source):
            target = bootstrap / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source / name, target)
        (bootstrap / 'run.py').write_bytes(ENTRY)
        checksum = package.build(source, version, bundle / 'release.zip', runtime=runtime)
        for label, action in (('Install', 'install'), ('Upgrade', 'upgrade')):
            command = f'-I -S -B -X utf8 "%~dp0bootstrap/run.py" %* {action} "%~dp0release.zip" --sha256 {checksum}'
            lines = [
                '@echo off', 'setlocal DisableDelayedExpansion', 'chcp 65001 >nul',
                f'"%~dp0python/python.exe" {command}', 'exit /b %errorlevel%',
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
