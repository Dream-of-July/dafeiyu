"""Assemble the per-user Windows installer with a private Python runtime."""
import argparse
from importlib import metadata
from importlib.resources import files
from pathlib import Path
import os
import shutil
import subprocess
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
    for item in metadata.files('tzdata'):
        if item.name.startswith('LICENSE'):
            shutil.copyfile(item.locate(), destination / 'tzdb' / item.name)


def copy_node(destination):
    executable = shutil.which('node.exe')
    if not executable:
        raise OSError('Build the native installer with the existing Node.js runtime on PATH')
    node = Path(executable)
    destination.mkdir()
    shutil.copyfile(node, destination / 'node.exe')
    shutil.copyfile(node.with_name('LICENSE'), destination / 'LICENSE')


def build_decoder(source, destination, temporary):
    destination.mkdir()
    system = Path(os.environ['SystemRoot']) / 'System32' / 'cmd.exe'
    script = source / 'windows' / 'build-media.cmd'
    subprocess.run(f'cmd.exe /d /s /c ""{script}""', executable=system, cwd=temporary,
                   check=True, timeout=240)
    shutil.copyfile(Path(temporary) / 'openjpeg-2.5.4' / 'LICENSE', destination / 'OpenJPEG-LICENSE.txt')
    for executable in ('decode.exe', 'pdf.exe'):
        (Path(temporary) / executable).replace(destination / executable)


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
        copy_node(runtime / 'node')
        build_decoder(source, runtime / 'media', temporary)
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
                # Explorer runs a file inside a zip without the files next to it.
                r'if not exist "%~dp0python\python.exe" goto incomplete',
                f'"%~dp0python/python.exe" {command}', 'exit /b %errorlevel%',
                ':incomplete',
                'echo 请先把整个压缩包解压到一个文件夹，再双击其中的这个文件。& pause & exit /b 1',
            ]
            (bundle / f'{label}-Dafeiyu.cmd').write_bytes(('\r\n'.join(lines) + '\r\n').encode('utf-8'))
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
