"""Worker versions and manager-owned probation. Patched trees are never bootstrap sources."""
import json
import time

from platforms import native
from . import package, workspace
from .credentials import atomic_write, plain


def name(ref):
    return 'patch-' + ref['manifest'][:24] if 'patch' in ref else ref['version']


def official(app):
    path = app.root/'official.json'
    try:
        plain(path, directory=False)
    except FileNotFoundError:
        return None
    ref = json.loads(path.read_bytes())
    if ref.keys() != {'version', 'manifest'} or not package.DIGEST.fullmatch(ref['manifest']):
        raise ValueError('invalid official reference')
    package.version_parts(ref['version'])
    return ref


def helpers(app, worker):
    """A rollback changes the worker, never the source of manager-side helpers."""
    ref = official(app)
    if ref is None:
        if worker.name.startswith('patch-'):
            raise PermissionError('no official helper release')
        return worker
    return worker if worker == app.releases/ref['version'] else app._release(ref)


def marker(app, state):
    active = state['active']
    if not active or 'patch' not in active or not app._on_trial(state):
        return None
    return dict(patch_id=active['patch'], from_release=name(state['previous']), to_release=name(active),
                probation_seconds=600, health_seconds=60, ready_seconds=120, at=active['at'])


def unhealthy(app, ref):
    try:
        raw = workspace.read(app.root/'data-live', ('selfupdate-unhealthy.json',), 4096)
        report = json.loads(raw)
        return report.get('patch_id') == ref['patch'] and report.get('at', 0) >= ref['at']
    except (OSError, TypeError, ValueError, AttributeError):
        return False


def report(app, state, outcome):
    ref = state['active']
    result = dict(patch_id=ref['patch'], outcome=outcome, at=time.time(),
                  from_release=name(state['previous']), to_release=name(ref))
    home = app.root/'data-live'
    with native.directory(home):
        atomic_write(home/'selfupdate-result.json', json.dumps(result).encode())
