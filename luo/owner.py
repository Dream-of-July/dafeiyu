"""Process-wide display settings. Only the account binding proves identity."""
import unicodedata

DEFAULT_NAME = '机主'
DEFAULT_PRONOUN = 'TA'
name, pronoun = DEFAULT_NAME, DEFAULT_PRONOUN
_builders = []


def validate(display, reference):
    from . import names
    if not (type(display) is str and 1 <= len(display) <= 12 and display.isprintable()
            and display == display.strip() and reference in ('她', '他', 'TA')):
        raise ValueError('invalid owner display')
    normalized = unicodedata.normalize('NFKC', display).casefold()
    if (any(unicodedata.category(c) in ('Ps', 'Pe', 'Pi', 'Pf') or c in "\"'<>:`" for c in normalized)
            or names.role_word(normalized)):
        raise ValueError('invalid owner name')


def on_configure(build):
    """Refresh prebuilt module constants at startup, including late imports."""
    _builders.append(build)
    build()
    return build


def configure(display=DEFAULT_NAME, reference=DEFAULT_PRONOUN):
    global name, pronoun
    validate(display, reference)
    name, pronoun = display, reference
    for build in _builders:
        build()


def verified():
    return f'这就是{name}本人（账号核实过），提到{pronoun}用「{pronoun}」。'
