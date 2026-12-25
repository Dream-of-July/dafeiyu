"""Read the one explicit, private 1.0 QQ delivery binding.

Nothing here probes a service or infers a recipient. Only the first tuple
element from load() is suitable for display. The plan stays in memory.
"""
from __future__ import annotations

import errno
import json
from contextlib import contextmanager

from platforms import native
from . import autowire as private, bridge, owner as owner_info

MODELS = {'terra':'gpt-6.1-terra', 'claude':'claude-sonnet-5-5'}
MAX_ROOMS = 128
_CONFIG = 'live.json'
_LIMIT = 65536
_FIELDS = {'enabled','send','old_sender_stopped','bot','owner','rooms',
           'url','provider'}
_require = private._require


class _Private(dict):
    """Limit incidental logging of a configuration object in exceptions."""
    def __repr__(self):
        return '<private live binding>'

    __str__ = __repr__


@contextmanager
def _directory(home):
    with native.directory(home) as fd:
        info = native.directory_info(fd)
        _require(native.private_directory(home, mask=0o022, handle=fd))
        # Files such as SQLite WALs are created or removed frequently.
        # Ignore directory time changes while checking the directory identity.
        yield fd, (info.st_dev, info.st_ino)


def _stamp(fd, filename):
    info = native.private_stat(fd, filename, exact=0o600)
    return (info.st_dev, info.st_ino, info.st_ctime_ns, info.st_mtime_ns, info.st_size)


def exists_unchanged(home, plan):
    """Fast guard before model or QQ actions. Never reads files or Keychain."""
    return binding(home, plan) is True


def binding(home, plan):
    """True or False, or None when the question itself failed (no free descriptors, I/O error)."""
    try:
        expected, files = plan['_binding']
        if not files or files[0][0] != _CONFIG:
            return False
        with _directory(home) as (fd, directory):
            return directory == expected and all(
                name in (_CONFIG,'model.secret','snowluma.secret') and _stamp(fd,name)==stamp
                for name,stamp in files)
    except OSError as error:
        # Windows: another program has the file open (5, 32, 33), or memory ran out (8, 1450, 1455).
        return None if (error.errno in (errno.EMFILE, errno.ENFILE, errno.ENOMEM, errno.EIO, errno.EINTR)
                        or getattr(error, 'winerror', None) in (5, 8, 32, 33, 1450, 1455)) else False
    except (KeyError, IndexError, ValueError, TypeError):
        return False


def with_own_model(doc):
    """Windows stores the binding outside the releases, so it may name the model of another release."""
    provider = doc.get('provider')
    lane = provider.get('lane') if type(provider) is dict else None
    model = MODELS.get('terra' if lane == 'subscription' else lane) if type(lane) is str else None
    return dict(doc, provider=dict(provider, model=model)) if model else doc


def _validate(doc, *, native_provider=False):
    _require(_FIELDS <= doc.keys() <= _FIELDS | {'aliases','access','owner_name','owner_pronoun'})
    owner_info.validate(doc.get('owner_name', owner_info.DEFAULT_NAME),
                        doc.get('owner_pronoun', owner_info.DEFAULT_PRONOUN))
    _require(type(doc['send']) is bool and type(doc['old_sender_stopped']) is bool)
    bot, owner, rooms, url = (doc[k] for k in ('bot','owner','rooms','url'))
    _require(type(bot) is str and type(owner) is str and owner != bot)
    _require(type(rooms) is list and 1 <= len(rooms) <= MAX_ROOMS
             and all(type(r) is str for r in rooms) and len(set(rooms)) == len(rooms))
    bridge.validate(url, '', bot, rooms)
    bridge._account(owner)
    path = bridge.parse_url(url)[1].rstrip('/').lower()
    _require(path.split('/')[-1] not in ('event','api'))
    aliases = doc.get('aliases',{})
    _require(type(aliases) is dict and aliases.keys() <= set(rooms))
    for text in aliases.values():
        _require(type(text) is str and text.strip()==text and text.isprintable()
                 and 1 <= len(text) <= 48)
    provider = doc['provider']
    if native_provider and isinstance(provider, dict) and provider.get('lane') == 'subscription':
        _require(provider == {'lane':'subscription','model':MODELS['terra'],'consent':True})
        key = 'gateway.secret'
    elif isinstance(provider, dict) and provider.get('lane') == 'custom':
        from urllib.parse import urlsplit
        from . import api_profiles, public_reader

        _require(provider.keys() == {'lane','consent','model','base','style','key'}
                 and provider['consent'] is True and api_profiles.model_id(provider['model'])
                 and provider['style'] in ('chat','responses','messages'))
        base = api_profiles.base_url(provider['base'])
        url = urlsplit(base)
        _require(base == provider['base'] and url.scheme == 'https' and url.port is None
                 and public_reader.valid_host(url.hostname))
        if not native_provider:
            _require((base, provider['style'], provider['model']) ==
                     ('https://api.deepseek.com/v1', 'chat', 'deepseek-flash'))
        key = private._reference(provider['key'], 'model.secret')
    else:
        key = private._provider(provider)
    if provider['lane'] in MODELS:
        _require(provider['model'] == MODELS[provider['lane']])
    access = private._reference(doc['access'],'snowluma.secret') if 'access' in doc else None
    _require(key is None or key != access)
    return key, access


def _load(home, *, history, display, secret_reader=None):
    with _directory(home) as (fd, directory):
        try:
            files = [(_CONFIG,_stamp(fd,_CONFIG))]
        except FileNotFoundError:
            return 'missing', None
        data = private._private_file(fd,_CONFIG,_LIMIT)
        doc = json.loads(data.decode('utf8'),object_pairs_hook=private._unique)
        _require(type(doc) is dict and type(doc.get('enabled')) is bool)
        if not doc['enabled']:
            return 'disabled', None
        # Validate every grant and endpoint before reading either secret.
        key, access = _validate(doc, native_provider=secret_reader is not None)
        if display is not None:
            display.update(owner_name=doc.get('owner_name', owner_info.DEFAULT_NAME),
                           owner_pronoun=doc.get('owner_pronoun', owner_info.DEFAULT_PRONOUN))
        if not doc['send'] or not doc['old_sender_stopped']:
            return 'cutover_pending', None
        if history:
            # An offline importer only needs the approved account and rooms.
            # Do not read a token or prompt for Keychain access.
            plan = _Private(bot=doc['bot'], rooms=doc['rooms'],
                            _binding=(directory,tuple(files)))
            _require(exists_unchanged(home,plan))
            return 'ready', plan
        try:
            for ref in (key,access):
                if secret_reader is None and type(ref) is str:
                    files.append((ref,_stamp(fd,ref)))
        except (OSError, ValueError):
            raise private._Unavailable() from None
        p = doc['provider']
        read = private._secret if secret_reader is None else secret_reader
        session = _Private(lane=p['lane'], model=p['model'], key=read(fd,key))
        if session['lane'] in ('local','custom'):
            session['base'] = p['base'].rstrip('/')
        if session['lane']=='subscription':
            session.update(lane='local', base='http://127.0.0.1:18766/v1')
        if session['lane']=='custom':
            session['style'] = p['style']
        token = read(fd,access)
        _require(not token or token != session['key'])
        plan = _Private(bot=doc['bot'], owner=doc['owner'], rooms=doc['rooms'],
                        owner_name=doc.get('owner_name', owner_info.DEFAULT_NAME),
                        owner_pronoun=doc.get('owner_pronoun', owner_info.DEFAULT_PRONOUN),
                        aliases=doc.get('aliases',{}), url=doc['url'], access=token,
                        provider=session, _binding=(directory,tuple(files)))
    # Detect replacement during a slow Keychain lookup, including a rename
    # of the whole configuration directory.
    _require(exists_unchanged(home,plan))
    return 'ready', plan


def _read(home, *, history, display=None, secret_reader=None):
    try:
        return _load(home,history=history,display=display,secret_reader=secret_reader)
    except private._Unavailable:
        return 'secret_unavailable', None
    except (OSError, ValueError, TypeError, KeyError, RecursionError, OverflowError):
        return 'invalid', None


def load(home, *, display=None, secret_reader=None):
    """Return (state, plan or None). Ready means configured, not connected."""
    return _read(home,history=False,display=display,secret_reader=secret_reader)


def history_binding(home):
    """Return just the authorized import scope, with no usable send credentials."""
    return _read(home,history=True)
