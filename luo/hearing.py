"""A second pair of ears: a paid speech service for the voices QQ does not turn into text.

Off until the owner picks a saved connection. The same direct request works on every platform."""
import re
import secrets
from urllib.parse import urlsplit

from . import api_profiles, controls, model

# Another OpenAI-compatible service is only offered when the saved model is one for speech.
_SPEECH = re.compile(r'whisper|transcri|asr|sensevoice|paraformer', re.I)
SECONDS = 12


def _route(base, name, *, saved=True):
    host = urlsplit(base).hostname
    if host == 'api.deepseek.com':
        url, name = 'https://api.deepseek.com/v1/tools/asr', ''
    elif host == 'api.openai.com':
        url, name = 'https://api.openai.com/v1/audio/transcriptions', 'gpt-transcribe'
    elif saved and _SPEECH.search(name):
        url = base + '/audio/transcriptions'
    else:
        return None
    return dict(url=url, model=name)


def routes(app):
    """What can be chosen here, as {id: (name shown, route, key)}."""
    found, settings, session = {}, app.controls, getattr(app, 'session', {})
    if key := controls._credential(app.home, settings, 'openai'):
        found['openai'] = 'OpenAI', _route('https://api.openai.com/v1', ''), key
    for row in settings['apiProfiles']:
        route = _route(row['base'], row['model']) if row['format'] == 'openai' else None
        if route and (key := api_profiles.profile_key(app.home, row)):
            found[row['id']] = row['name'], route, key
    # Without the local model service there is one connection, given when it was set up.
    base = 'https://api.openai.com/v1' if session.get('lane') == 'terra' else session.get('base') or ''
    if session.get('key') and session.get('lane') in ('terra', 'custom', 'local'):
        if route := _route(base, session.get('model', ''), saved=False):
            found['setup'] = 'DeepSeek' if 'deepseek' in route['url'] else 'OpenAI', route, session['key']
    return found


def choices(app):
    return [dict(id=ident, name=name, host=urlsplit(route['url']).hostname)
            for ident, (name, route, _) in routes(app).items()]


def ready(app):
    chosen = getattr(app, 'controls', {}).get('hearing', '')
    if not chosen or getattr(app, 'manual', {}).get('mediaPaused'):
        return None
    return routes(app).get(chosen)


def transcribe(app, line, sound, seconds=SECONDS):
    _, route, key = line
    url = urlsplit(route['url'])
    mark = 'luo' + secrets.token_hex(16)
    parts = []
    if route['model']:
        parts.append(f'--{mark}\r\nContent-Disposition: form-data; name="model"\r\n\r\n{route["model"]}\r\n'.encode())
    parts += [f'--{mark}\r\nContent-Disposition: form-data; name="file"; filename="voice.ogg"\r\n'
              'Content-Type: audio/ogg\r\n\r\n'.encode(), sound, f'\r\n--{mark}--\r\n'.encode()]
    runtime = getattr(app, 'native_runtime', None)
    if runtime is not None:
        import http.client
        connection = http.client.HTTPSConnection(url.hostname, port=url.port, timeout=seconds)
        connection._create_connection = runtime.model
    else:
        connection = api_profiles._profile_connection(url, seconds)
    result = model._post((url.scheme, url.hostname, url.port, url.path), '', b''.join(parts), seconds, connection=connection,
                         auth={'Authorization': 'Bearer ' + key, 'Content-Type': 'multipart/form-data; boundary=' + mark})
    text = result.get('text') if isinstance(result, dict) else None
    if not isinstance(text, str) or key in text:
        raise model.ModelError('bad_response')
    return text
