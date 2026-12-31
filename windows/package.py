"""Build and verify explicit, local Windows release packages."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import zipfile

from .credentials import plain


MANIFEST = 'release.json'
MAX_MANIFEST = 1024 * 1024
NODE = 'runtime/node/node.exe'
ICON = 'runtime/media/dafeiyu.ico'  # Older updaters only accept Python files under windows/.
MAX_NODE = 120 * 1024 * 1024
MAX_FILE = 64 * 1024 * 1024
MAX_TOTAL = 256 * 1024 * 1024
MAX_FILES = 4096
# Virus scanners distrust this small program that few PCs have seen. Without it only some pictures are missing.
OPTIONAL = {'runtime/media/decode.exe', 'runtime/media/pdf.exe'}
REQUIRED = {'windows/worker.py', 'platforms/windows.py', 'luo/studio.py', 'web/index.html', 'LICENSE'}
INSTALLED_TESTS = ('test_backup_route', 'test_image_reason', 'test_qq_clips')
TEST_FILES = frozenset(f'tests/{name}.py' for name in INSTALLED_TESTS)
DIGEST = re.compile(r'[0-9a-f]{64}')
VERSION = re.compile(r'(0|[1-9][0-9]{0,5})\.(0|[1-9][0-9]{0,5})\.(0|[1-9][0-9]{0,5})(?:-beta\.([1-9][0-9]{0,2}))?')
RESERVED = re.compile(r'(?i:CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|CLOCK\$|(?:COM|LPT)[0-9¹²³])')


def version_parts(version):
    parts = VERSION.fullmatch(version) if isinstance(version, str) else None
    if not parts:
        raise ValueError('Expected a version such as 1.0.0 or 1.1.0-beta.1')
    return *map(int, parts.groups()[:3]), int(parts[4] or 1000)  # A beta comes before its release.


def acceptance_file(name):
    # Keep the full shared suite separate from the three installed smoke tests. Older managers
    # accept runtime data, but reject additional top-level tests in a new release.
    # Only the offline benchmark's code and synthetic scenes, never saved results.
    return (name in {'mac/fence.py', 'bench/gateway.py', 'bench/proxy.py', 'bench/run_all.py',
                     'bench/run_dafeiyu.py', 'bench/run_dsh.py', 'bench/run_maibot.py',
                     'bench/score.py', 'bench/scenes.json'} or
            re.fullmatch(r'tests/(?:[a-zA-Z0-9_]+\.(?:py|cjs|mjs)|fixtures/[a-zA-Z0-9_-]+\.(?:json|svg|mjs|mov))',
                         name) is not None)


def included(name):
    return (
        name in {'LICENSE', 'NOTICE.md', 'windows/plan-worker.mjs'} or name in TEST_FILES
        or name.startswith(('luo/', 'web/', 'platforms/', 'runtime/'))
        or name.startswith('windows/') and name.count('/') == 1 and name.endswith('.py')
    ) and name != 'luo/_sdk_local.json' and not name.lower().endswith(('.secret', '.dpapi', '.pyc'))


def safe_name(name):
    if not isinstance(name, str) or not included(name) or len(name) > 220:
        raise ValueError('Unexpected release file')
    parts = name.split('/')
    if any(
        not part or part.endswith((' ', '.')) or re.search(r'[<>:"\\|?*\x00-\x1f]', part)
        or RESERVED.fullmatch(part.split('.')[0])
        for part in parts
    ):
        raise ValueError('Invalid Windows release path')
    return parts


def source_file(root, name):
    return _source(root, safe_name(name))


def _source(root, parts):
    current = root
    for directory in parts[:-1]:
        current /= directory
        plain(current, directory=True)
    path = current / parts[-1]
    plain(path, directory=False)
    return path


def digest_file(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def build(source, version, output, *, runtime=None):
    version_parts(version)
    entries = subprocess.run(
        ['git', '-C', str(source), 'ls-files', '-z'], capture_output=True, check=True,
    ).stdout.decode('utf-8').split('\0')
    files = {}
    with zipfile.ZipFile(output, 'x', compression=zipfile.ZIP_DEFLATED) as archive:
        sources = {name: source_file(source, name) for name in set(filter(included, entries))}
        # Both halves of the shortcut must be present even in a local installer build.
        sources['windows/tray.py'] = source_file(source, 'windows/tray.py')
        sources[ICON] = _source(source, ['windows', 'dafeiyu.ico'])
        for name in filter(acceptance_file, entries):
            sources['runtime/acceptance/' + name] = _source(source, name.split('/'))
        if runtime is not None:
            for file in runtime.rglob('*'):
                if file.is_file():
                    name = 'runtime/' + file.relative_to(runtime).as_posix()
                    safe_name(name)
                    if name.casefold().startswith('runtime/acceptance/'):
                        raise ValueError('runtime cannot supply acceptance tests')
                    plain(file, directory=False)
                    sources[name] = file
        for name, file in sorted(sources.items()):
            data = file.read_bytes()
            files[name] = record(data)
            archive.writestr(name, data)
        manifest = {'version': version, 'files': files}
        validate(manifest)
        archive.writestr(MANIFEST, json.dumps(manifest, sort_keys=True).encode('utf-8'))
    return digest_file(output)


def record(data):
    return {'size': len(data), 'sha256': hashlib.sha256(data).hexdigest()}


def validate(manifest):
    if not isinstance(manifest, dict) or manifest.keys() != {'version', 'files'}:
        raise ValueError('Invalid release manifest')
    version_parts(manifest['version'])
    files = manifest['files']
    if not isinstance(files, dict) or len(files) > MAX_FILES or not REQUIRED <= files.keys():
        raise ValueError('Missing or excessive release files')
    seen = set()
    total = 0
    for name, entry in files.items():
        safe_name(name)
        folded = name.casefold()
        if (folded in seen or not isinstance(entry, dict) or entry.keys() != {'size', 'sha256'}
                or type(entry['size']) is not int or not 0 <= entry['size'] <= (MAX_NODE if name == NODE else MAX_FILE)
                or not isinstance(entry['sha256'], str) or not DIGEST.fullmatch(entry['sha256'])):
            raise ValueError('Invalid or duplicate release entry')
        seen.add(folded)
        total += entry['size']
    if total > MAX_TOTAL:
        raise ValueError('Release exceeds its size limit')


def read_manifest(raw):
    if not 0 < len(raw) <= MAX_MANIFEST:
        raise ValueError('Invalid release manifest size')
    manifest = json.loads(raw)
    validate(manifest)
    return manifest


def extract(package, expected, destination):
    expected = expected.lower()
    if not DIGEST.fullmatch(expected):
        raise ValueError('Expected the Windows package SHA-256')
    with package.open('rb') as source:
        if (package.stat().st_size > MAX_TOTAL
                or hashlib.file_digest(source, 'sha256').hexdigest() != expected):
            raise ValueError('Release package checksum mismatch')
        source.seek(0)
        with zipfile.ZipFile(source) as archive:
            infos = archive.infolist()
            names = {entry.filename: entry for entry in infos}
            if (len(infos) != len(names) or len(infos) > MAX_FILES + 1 or MANIFEST not in names
                    or names[MANIFEST].file_size > MAX_MANIFEST):
                raise ValueError('Invalid release archive')
            raw = archive.read(MANIFEST)
            manifest = read_manifest(raw)
            if names.keys() != manifest['files'].keys() | {MANIFEST}:
                raise ValueError('Archive does not match its manifest')
            for name, entry in manifest['files'].items():
                info = names[name]
                if (info.file_size != entry['size'] or stat.S_ISLNK(info.external_attr >> 16)
                        or info.orig_filename != name):
                    raise ValueError('Invalid archive member')
                target = destination.joinpath(*safe_name(name))
                target.parent.mkdir(parents=True, exist_ok=True)
                try:
                    with archive.open(info) as read, target.open('xb') as write:
                        shutil.copyfileobj(read, write)
                    intact = target.stat().st_size == entry['size'] and digest_file(target) == entry['sha256']
                except OSError:
                    if name not in OPTIONAL:
                        raise
                    target.unlink(missing_ok=True)
                    continue
                if not intact:
                    raise ValueError('Release file checksum mismatch')
            (destination / MANIFEST).write_bytes(raw)
    return {'version': manifest['version'], 'manifest': hashlib.sha256(raw).hexdigest()}


def verify(folder, release):
    plain(folder, directory=True)
    manifest_path = folder / MANIFEST
    plain(manifest_path, directory=False)
    with manifest_path.open('rb') as stream:
        raw = stream.read(MAX_MANIFEST + 1)
    if hashlib.sha256(raw).hexdigest() != release['manifest']:
        raise ValueError('Installed release manifest checksum mismatch')
    manifest = read_manifest(raw)
    if manifest['version'] != release['version']:
        raise ValueError('Installed release version mismatch')
    expected = manifest['files'].keys() | {MANIFEST}
    for name, entry in manifest['files'].items():
        try:
            path = source_file(folder, name)
        except FileNotFoundError:
            if name not in OPTIONAL:
                raise
            expected.discard(name)
            continue
        if path.stat().st_size != entry['size'] or digest_file(path) != entry['sha256']:
            raise ValueError('Installed release file checksum mismatch')
    # A new Python file can shadow a verified import even if it is not listed.
    found = set()
    for directory_name, dirs, files in os.walk(folder, onerror=walk_error):
        directory = Path(directory_name)
        for name in dirs:
            plain(directory / name, directory=True)
        for name in files:
            found.add((directory / name).relative_to(folder).as_posix())
    if found != expected:
        raise ValueError('Unexpected files in the installed release')


def walk_error(error):
    raise error


def main():
    parser = argparse.ArgumentParser(description='Build a local Windows release and print its SHA-256')
    parser.add_argument('version')
    parser.add_argument('output', type=Path)
    parser.add_argument('--source', type=Path, default=Path(__file__).resolve().parents[1])
    args = parser.parse_args()
    print(build(args.source, args.version, args.output))


if __name__ == '__main__':
    main()
