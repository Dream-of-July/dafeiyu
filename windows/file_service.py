"""Manager-only byte service. It never accepts a source or destination path from Studio."""
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import threading
import time

from platforms import native
from .sandbox import AppContainer
from .supervisor import grant_read

_LIMIT = 256 << 20
_SERIAL = threading.Lock()


def _request(action, data, index, name):
    if (action not in ('convert', 'member', 'render') or type(data) is not bytes
            or not 0 < len(data) <= _LIMIT or type(index) is not int or not 0 <= index <= 9999
            or action == 'render' and index == 0 or action == 'convert' and index != 0
            or type(name) is not str or len(name) > 1024 or name.lower().endswith(('.secret', '.dpapi'))):
        raise ValueError()
    suffix = Path(name).suffix.lower()
    return suffix if re.fullmatch(r'\.[a-z0-9]{1,19}', suffix) else ''


def _collect(raw, work):
    """Open only numbered, single-link output files after the job has closed."""
    from luo.file_formats import ERRORS

    if len(raw) > 4 << 20:
        raise ValueError()
    manifest = json.loads(raw)
    if manifest.get('ok') is not True:
        code = manifest['code']
        return dict(ok=False, code=code, message=ERRORS[code]), {}
    parts = manifest['parts']
    if (set(manifest) != {'ok', 'parts', 'kind', 'summary', 'notes'}
            or type(manifest['kind']) is not str or type(manifest['summary']) is not str
            or type(manifest['notes']) is not list or any(type(note) is not str for note in manifest['notes'])
            or type(parts) is not list or len(parts) > 9999):
        raise ValueError()
    files = {}
    remaining = _LIMIT
    with native.directory(work) as parent:
        for number, part in enumerate(parts, 1):
            name = part['text']
            if (set(part) != {'label', 'text', 'chars', 'images', 'render'}
                    or type(part['label']) is not str or type(part['chars']) is not int
                    or part['images'] != [] or part['render'] is not False
                    or name is not None and name != f'{number:04d}.txt'):
                raise ValueError()
            if name is None:
                continue
            with os.fdopen(native.open_file(name, parent=parent), 'rb') as stream:
                info = os.fstat(stream.fileno())
                if info.st_nlink != 1 or info.st_size > min(16 << 20, remaining):
                    raise ValueError()
                data = stream.read(info.st_size+1)
            if len(data) != info.st_size or len(data.decode('utf8')) != part['chars']:
                raise ValueError()
            remaining -= len(data)
            files[name] = data
    return manifest, files


def _pdf(raw, page):
    from luo import qq

    count = int.from_bytes(raw[:4], 'big')
    if not 0 < count <= 9999 or page > count:
        raise ValueError()
    if page:
        jpeg = raw[4:]
        if not jpeg.startswith(b'\xff\xd8\xff') or len(jpeg) > 16 << 20:
            raise ValueError()
        qq._image_uri(dict(file_id='page'), '', lambda *_: jpeg, limit=16 << 20)
        name = f'{page:04d}-1.jpg'
        return dict(ok=True, images=[name]), {name: jpeg}
    if len(raw) != 4:
        raise ValueError()
    parts = [dict(label=f'第 {n} 页', text=None, chars=0, images=[], render=True) for n in range(1,count+1)]
    return dict(ok=True, kind='pdf', parts=parts, notes=[], summary=f'共 {count} 页'), {}


def python_runtime(release, code):
    # Copy only trusted code into a disposable read-only tree. No lasting per-job ACE on the release.
    runtime = release/'runtime'
    for name in ('Lib', 'DLLs'):
        shutil.copytree(runtime/name, code/name)
    for file in [runtime/'python.exe', *runtime.glob('*.dll')]:
        shutil.copyfile(file, code/file.name)
    (code/'platforms').mkdir()
    for name in ('__init__.py', 'base.py', 'windows.py'):
        shutil.copyfile(release/'platforms'/name, code/'platforms'/name)


def _runtime(release, code):
    python_runtime(release, code)
    shutil.copyfile(release/'luo/file_formats.py', code/'file_formats.py')
    shutil.copyfile(release/'windows/file_worker.py', code/'file_worker.py')


def _wait(wait, end, cancelled):
    while not cancelled():
        left = end - time.monotonic()
        if left <= 0:
            break
        try:
            if wait(min(.1, left)):
                raise ValueError()
            return
        except subprocess.TimeoutExpired:
            pass
    raise TimeoutError()


class Files:
    def __init__(self, release):
        self.release = Path(release)

    def request(self, action, data, name='', index=0, *, cancelled=lambda: False):
        """Return (manifest or render reply, numbered output bytes). No web route while Studio is closed."""
        from luo.file_formats import ERRORS

        try:
            suffix = _request(action, data, index, name)
            if cancelled() or not _SERIAL.acquire(False):
                raise TimeoutError()
            try:
                return self._run(action, data, suffix, index, cancelled)
            finally:
                _SERIAL.release()
        except TimeoutError:
            code = 'timeout'
        except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError, subprocess.SubprocessError):
            code = 'failed'
        return dict(ok=False, code=code, message=ERRORS[code], images=[]), {}

    def _run(self, action, data, suffix, index, cancelled):
        end = time.monotonic()+120
        pdf = data[:4096].lstrip().startswith(b'%PDF-')
        if action == 'render' and not pdf or pdf and action == 'member':
            raise ValueError()
        with tempfile.TemporaryDirectory() as tmp, AppContainer() as container:
            base = Path(tmp).resolve()
            code, work = base/'code', base/'work'
            code.mkdir()
            sid = container.sid_string()
            native.private_mkdir(work, app_sid=sid)
            if pdf:
                executable = code/'pdf.exe'
                shutil.copyfile(self.release/'runtime/media/pdf.exe', executable)
                args = [str(index)]
            else:
                _runtime(self.release, code)
                executable = code/'python.exe'
                args = ['-I', '-S', '-B', '-X', 'utf8', str(code/'file_worker.py'), action, str(index), suffix]
            grant_read(code, sid)
            (work/'input').write_bytes(data)
            if time.monotonic() >= end or cancelled():
                raise TimeoutError()
            with (open(os.devnull, 'rb') as stdin, tempfile.TemporaryFile() as output,
                  open(os.devnull, 'wb') as errors, native.directory(work), native.directory(code)):
                with container.start(executable, args, directory=work, service=True, memory=512,
                                     stdio=(stdin, output, errors)) as (_, wait):
                    _wait(wait, end, cancelled)
                output.seek(0)
                if pdf:
                    return _pdf(output.read((16 << 20)+5), index)
                return _collect(output.read((4 << 20)+1), work)
