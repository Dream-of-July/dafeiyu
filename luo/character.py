"""One published character per process, with a snapshot for each unfinished turn."""
from contextlib import contextmanager
from contextvars import ContextVar, copy_context
from copy import deepcopy
from functools import wraps
import json
import os
import re
import secrets
from pathlib import Path

from platforms import native
from platforms.base import atomic_write
from . import owner
from .character_data import BUILTINS, DEFAULT

FIELDS = frozenset(BUILTINS[DEFAULT])
SHARED = ('persona', 'relationship', 'tastes')
LIMIT = 20
FILE = 'characters.json'
LEGACY_NAME = BUILTINS[DEFAULT]['name']
_builders = []
_turn = ContextVar('character', default=None)
_builtin_names = {word for item in BUILTINS.values() for word in (item['name'], *item['calls'])}
_names = _builtin_names


def _saved_names(items):
    global _names
    _names = _builtin_names | {word for item in items.values() for word in (item['name'], *item['calls'])}


def shipped(key=DEFAULT):
    data = deepcopy(BUILTINS[key])
    data['relationship'] = data['relationship'].format(name=owner.name, p=owner.pronoun)
    return dict(data, id=key)


class Profile:
    def __init__(self, data):
        self.data = data
        self.views = {}
        self.pattern = re.escape(data['name'])
        calls = dict.fromkeys([data['name'], *data['calls']])
        self.original_calls = (data['id'] == DEFAULT and data['name'] == LEGACY_NAME
                               and data['calls'] == BUILTINS[DEFAULT]['calls'])
        self.calls = re.compile('|'.join(map(re.escape, calls)))


SHIPPED_PERSONAS = frozenset(item['persona'] for item in BUILTINS.values())
_active = Profile(shipped())


def snapshot():
    return _turn.get() or _active


def is_active():
    return snapshot() is _active


def current():
    return snapshot().data


def about_another(text):
    """Whether the words call her by a name that only another character has."""
    mine = snapshot().calls
    return any(len(word) > 1 and word in text and not mine.fullmatch(word) for word in tuple(_names))


def __getattr__(key):
    if key in ('id', 'name', 'pronoun'):
        return current()[key]
    raise AttributeError(key)


def render(template, **values):
    """One pass only. A name or example may itself look like a placeholder."""
    data = current()
    fields = dict(character=data['name'], pronoun=data['pronoun'])
    fields.update(values)
    return re.sub(r'\{(character|pronoun|manner|examples)\}', lambda m: fields[m[1]], template)


@contextmanager
def using(profile):
    token = _turn.set(profile)
    try:
        yield
    finally:
        _turn.reset(token)


def pinned(fn):
    @wraps(fn)
    def run(*args, **kwargs):
        with using(snapshot()):
            return fn(*args, **kwargs)
    return run


def cooperative(work):
    """Each next() runs in its own turn's context, even on a shared inbox thread."""
    context = copy_context()
    context.run(_turn.set, snapshot())
    while (delay := context.run(next, work, None)) is not None:
        yield delay


def worker(fn):
    context = copy_context()
    return lambda: context.run(fn)


def topic_words(topic):
    topic = topic.casefold()
    # A slash normally separates topics. The literal topic "a/" used to match itself.
    if topic == 'a/':
        return {topic}
    return {word for word in re.split(r'[、/，\s]+', topic) if len(word) >= 2}


def migrate_tastes(tastes):
    """Expand only pre-update tastes. Never infer names from a later edit."""
    groups = (
        ('ds', 'deepseek'), ('a/', 'anthropic', 'claude'), ('gpt', 'openai', 'oai'),
        ('绝区零', '绝绝', 'zzz'), ('轻音', '轻音少女', 'k-on'),
        ('番', '动画'), ('显卡', '老黄'), ('求职', 'offer', '面试'),
    )
    result = []
    for item in tastes:
        row = item.copy()
        if 'also' not in row:
            topic = row['topic'].casefold()
            words = topic_words(topic)
            names = []
            for group in groups:
                if words.intersection(group) or group[0] == 'a/' and re.search(r'(?<![a-z0-9_])a/', topic):
                    names.extend(word for word in group if word not in words)
            if names:
                row['also'] = names
        result.append(row)
    return result


def shared(data):
    """Only these fields may reach preferences, writers and pinned turns."""
    return dict(persona=data['persona'], relationship=data['relationship'],
                tastes=[dict(topic=t['topic'], stance=t['stance']) for t in data['tastes']])


def settings(app):
    # Limits, switches and other account settings remain live.
    if _turn.get() and hasattr(app, 'characters'):
        return dict(app.settings, name=current()['name'], **shared(current()))
    return app.settings


def on_configure(build):
    """Module attribute getter for prebuilt prompts. Late imports serve older turns too."""
    _builders.append(build)

    def get(key):
        profile = snapshot()
        if build not in profile.views:
            profile.views[build] = build()
        try:
            return profile.views[build][key]
        except KeyError:
            raise AttributeError(key) from None
    return get


def prepare(data):
    profile = Profile(data)
    with using(profile):
        for build in tuple(_builders):
            profile.views[build] = build()
    return profile


def configure(data=None):
    global _active
    _active = prepare(data or shipped())


@owner.on_configure
def _owner_changed():
    configure(_active.data)


def _require(condition):
    if not condition:
        raise ValueError('invalid character')


def _label(value, limit=12):
    return (type(value) is str and 1 <= len(value) <= limit and value.isprintable()
            and value == value.strip())


def validate(data, validate_settings):
    _require(type(data) is dict and set(data) == FIELDS | {'id'})
    _require(_label(data['name']) and data['pronoun'] in ('她', '他', 'TA'))
    _require(data['origin'] == '' or _label(data['origin'], 20))
    calls = data['calls']
    _require(type(calls) is list and len(calls) <= 12 and all(map(_label, calls)))
    manner = data['manner']
    _require(type(manner) is str and len(manner) <= 2000 and manner.replace('\n', '').isprintable()
             and '\n\n' not in manner and '【你平时大概是这样的' not in manner)
    examples = data['examples']
    _require(type(examples) is list and len(examples) <= 80)
    for item in examples:
        _require(type(item) is dict and set(item) == {'when', 'say'}
                 and all(_label(x, 200) for x in item.values()))
    theme = data['theme']
    _require(type(theme) is dict and set(theme) == {'scene', 'accent'}
             and type(theme['scene']) is str and re.fullmatch('[a-z0-9_-]{1,40}', theme['scene'])
             and type(theme['accent']) is str and re.fullmatch('#[0-9a-fA-F]{6}', theme['accent']))
    tastes = data['tastes']
    _require(type(tastes) is list and len(tastes) <= 60)
    for row in tastes:
        _require(type(row) is dict and {'topic', 'stance'} <= row.keys() <= {'topic', 'stance', 'also'})
    normalized = validate_settings(shared(data))
    for row, clean in zip(tastes, normalized['tastes']):
        if 'also' in row:
            names = row['also']
            _require(type(names) is list and len(names) <= 20)
            seen = {clean['topic'].casefold()}
            clean['also'] = []
            for name in names:
                _require(type(name) is str and name.isprintable())
                name = name.strip()
                _require(_label(name, 20) and name.casefold() not in seen)
                seen.add(name.casefold())
                clean['also'].append(name)
    data.update({k: normalized[k] for k in SHARED})
    return data


def _carry_names(previous, tastes):
    # Match unchanged rows first, then stance edits. Repeated topics are legal.
    remaining = list(previous)
    unmatched = list(tastes)
    for exact in (True, False):
        for row in unmatched.copy():
            for old in remaining:
                if old['topic'] != row['topic'] or exact and old['stance'] != row['stance']:
                    continue
                if 'also' in old:
                    row['also'] = old['also']
                remaining.remove(old)
                unmatched.remove(row)
                break


def _encode(active, items, pictures, qq='', before=None):
    changes, custom = {}, {}
    for key, item in items.items():
        if key in BUILTINS:
            original = shipped(key)
            changes[key] = {k: v for k, v in item.items() if v != original[k]}
        else:
            custom[key] = item
    doc = dict(v=2, active=active, changes=changes, custom=custom, pictures=pictures, **({'qq': qq} if qq else {}),
               **({'before': before} if before else {}))
    return json.dumps(doc, ensure_ascii=False, indent=1).encode()


class Store:
    """All mutations are serialized by Studio's settings mutex."""
    def __init__(self, home, settings, validate_settings):
        self.path = Path(home) / FILE
        self.validate_settings = validate_settings
        self.note = ''
        self.active = DEFAULT
        self.items = {k: shipped(k) for k in BUILTINS}
        self.pictures = {}
        self.qq = ''  # The account whose picture was changed from here before.
        self.before = {}  # What each account wore until then. Nothing on the page removes it.
        migrate = False
        try:
            if self.path.is_symlink():
                raise ValueError()
            with os.fdopen(native.open_file(self.path), 'rb') as stream:
                doc = json.load(stream)
            self._load(doc)
            migrate = doc['v'] == 1
        except FileNotFoundError:
            self.items[DEFAULT].update({k: settings[k] for k in SHARED})
            self.note = 'initialized'
            migrate = True
        except (ValueError, OSError, TypeError, KeyError, RecursionError):
            self.note = 'damaged'
            try:
                self.path.rename(self.path.with_name(FILE+'.damaged-'+secrets.token_hex(8)))
            except OSError:
                self.note = 'unavailable'
        if migrate:
            for item in self.items.values():
                item['tastes'] = migrate_tastes(item['tastes'])
        self.saved = _encode(self.active, self.items, self.pictures, self.qq, self.before)
        if migrate or self.note == 'damaged':
            try:
                atomic_write(native, self.path, self.saved)
            except OSError:
                self.note = 'unavailable'
        _saved_names(self.items)
        configure(self.items[self.active])

    def _load(self, doc):
        from . import character_pictures as pictures
        _require(type(doc) is dict and doc['v'] in (1, 2))
        changes, custom = doc['changes'], doc['custom']
        _require(type(changes) is dict and changes.keys() <= BUILTINS.keys()
                 and type(custom) is dict and len(custom) <= LIMIT)
        items = deepcopy(self.items)
        for key, patch in changes.items():
            _require(type(patch) is dict and patch.keys() <= FIELDS)
            items[key].update(patch)
        for key, item in custom.items():
            _require(re.fullmatch('[0-9a-f]{32}', key) and item['id'] == key)
            items[key] = {'origin': '', **item}
        _require(doc['active'] in items)
        for item in items.values():
            validate(item, self.validate_settings)
        pictures.validate_index(doc['pictures'], custom)
        _encode(doc['active'], items, doc['pictures'])  # Reject lone surrogate escapes before publishing.
        qq = doc.get('qq', '')
        _require(type(qq) is str and re.fullmatch('[0-9]{0,20}', qq))
        before = doc.get('before', {})
        _require(type(before) is dict and all(re.fullmatch('[0-9]{1,20}', bot) for bot in before))
        pictures.validate_index({DEFAULT: {pictures.QQ: token} for token in before.values()}, {})
        self.active, self.items, self.pictures, self.qq, self.before = doc['active'], items, doc['pictures'], qq, before

    def kept_pictures(self, index=None):
        """Every picture still in use, also those that belong to no character."""
        from . import character_pictures as pictures
        return {**(self.pictures if index is None else index),
                **{'before-'+bot: {pictures.QQ: token} for bot, token in self.before.items()}}

    def view(self, bot=''):
        from . import character_pictures as pictures
        before = self.before.get(bot)
        return dict(active=self.active, limit=LIMIT, health=self.note,
                    before=pictures.PREFIX+before if before else '',
                    characters=[dict(deepcopy(item), builtin=k in BUILTINS,
                                     **pictures.view(self.path.parent, k, self.pictures.get(k, {})))
                                for k, item in self.items.items()])

    def worn(self):
        """What every page needs of the one in use: her name, her pictures and the look of the place."""
        from . import character_pictures as pictures
        item = self.items[self.active]
        shown = pictures.view(self.path.parent, self.active, self.pictures.get(self.active, {}))
        return dict(id=self.active, name=item['name'], theme=dict(item['theme']), pictures=shown['pictures'])

    def commit(self, active, items, pictures, save_settings):
        global _active
        _require(self.note != 'unavailable' and not self.path.is_symlink())
        data = _encode(active, items, pictures, self.qq, self.before)
        changed = active != self.active or items[active] != self.items[self.active]
        profile = prepare(items[active]) if changed else None
        atomic_write(native, self.path, data)
        try:
            save_settings(items[active])
        except Exception:
            atomic_write(native, self.path, self.saved)
            raise
        self.active, self.items, self.pictures, self.saved = active, items, pictures, data
        _saved_names(items)
        if profile:
            _active = profile

    def edit_settings(self, settings, save):
        items = self.items.copy()
        fields = shared(settings)
        _carry_names(items[self.active]['tastes'], fields['tastes'])
        items[self.active] = dict(items[self.active], **fields)
        self.commit(self.active, items, self.pictures, lambda _: save())

    def changed_qq(self, bot):
        """From now on the picture on this account is one of ours, and not worth keeping."""
        if self.qq != bot:
            before, self.qq = self.qq, bot
            try:
                self.commit(self.active, self.items, self.pictures, lambda _: None)
            except Exception:
                self.qq = before
                raise

    def remember_qq(self, key, data, bot):
        """Keep what the account wore, and let the character it went with wear it again."""
        from . import character_pictures as pictures
        if bot in self.before:
            return
        pictures.check_picture(data)
        kept, images, before = {}, deepcopy(self.pictures), self.before
        pictures.store(self.path.parent, kept, pictures.QQ, data)
        if key in self.items:
            images.setdefault(key, {}).setdefault(pictures.QQ, kept[pictures.QQ])
        self.before = {**before, bot: kept[pictures.QQ]}
        try:
            self.commit(self.active, self.items, images, lambda _: None)
        except Exception:
            self.before = before
            pictures.cleanup(self.path.parent, {'': kept}, self.kept_pictures())
            raise

    def action(self, route, payload, save, bot=''):
        from . import character_pictures as pictures
        if route == 'characters':
            _require(not payload)
            return self.view(bot)
        active, items, images = self.active, self.items.copy(), deepcopy(self.pictures)
        key = payload.get('id')
        _require(type(key) is str and key in items)
        created = None
        if route in ('character-create', 'character-save'):
            _require(payload.keys() <= {'id', 'patch'})
            patch = payload.get('patch', {})
            _require(type(patch) is dict and patch.keys() <= FIELDS)
            item = deepcopy(items[key])
            if route == 'character-create':
                _require(len(items) - len(BUILTINS) < LIMIT)
                created = secrets.token_hex(16)
                images[created] = images.get(key, {}).copy()
                if key in BUILTINS:
                    images[created][pictures.BASE] = key
                key = item['id'] = created
                item['origin'] = ''  # A copy made to become someone else must not keep the first one's.
            item.update(deepcopy(patch))
            items[key] = validate(item, self.validate_settings)
        elif route in ('character-put-picture', 'character-remove-picture'):
            _require(key not in BUILTINS or payload.get('kind') == 'qq')
            pictures.edit(self.path.parent, images.setdefault(key, {}), payload,
                          put=route == 'character-put-picture')
        else:
            _require(set(payload) == {'id'})
            if route == 'character-activate':
                active = key
            elif route == 'character-delete':
                _require(key not in BUILTINS and key != active)
                del items[key]
                images.pop(key, None)
            elif route == 'character-restore':
                _require(key in BUILTINS)
                items[key] = shipped(key)
                images.pop(key, None)
            else:
                raise ValueError()
        previous = self.pictures
        try:
            def apply(item):
                if route == 'character-delete':
                    from . import self_voice
                    self_voice.forget(self.path.parent, key)
                elif active != self.active or item != self.items[self.active]:
                    save(item)
            self.commit(active, items, images, apply)
        finally:
            pictures.cleanup(self.path.parent, images, self.kept_pictures())
        pictures.cleanup(self.path.parent, previous, self.kept_pictures(images))
        result = self.view(bot)
        if created:
            result['created'] = created
        return result
