"""Speech services for voices QQ does not turn into text and for what the owner says to the workbench.

Off until the owner picks a saved connection. The same direct request works on every platform."""
from contextlib import closing, contextmanager
from decimal import Decimal, ROUND_HALF_UP
import http.client
import io
import re
import secrets
import sqlite3
import time
from typing import NamedTuple
import wave
from urllib.parse import urlsplit

from platforms import capabilities
from . import api_profiles, billing, controls, model


class _Service(NamedTuple):
    name: str
    path: str
    model: str
    price: int | None  # microdollars per minute
    seconds: int | None
    size: int | None
    video: bool


_MB = 1024**2
_SERVICES = {
    'api.openai.com': _Service('OpenAI', '/v1/audio/transcriptions', 'gpt-transcribe', 4500, None, 25*_MB, True),
    'api.siliconflow.cn': _Service('硅基流动', '/v1/audio/transcriptions', 'FunAudioLLM/SenseVoiceSmall',
                                   0, 3600, 50*_MB, True),
    'api.deepseek.com': _Service('DeepSeek', '/v1/tools/asr', '', 1934, 120, 8*_MB, False),
}
_CUSTOM = _Service('', '/audio/transcriptions', '', None, None, None, True)
# Another OpenAI-compatible service is only offered when the saved model is one for speech.
_SPEECH = re.compile(r'whisper|transcri|asr|sensevoice|paraformer', re.I)
SECONDS = 12


def _route(base, name, *, saved=True):
    host = urlsplit(base).hostname
    if service := _SERVICES.get(host):
        url, name = 'https://' + host + service.path, service.model
    elif saved and _SPEECH.search(name):
        url = base + _CUSTOM.path
    else:
        return None
    return dict(url=url, model=name)


def _setup(session):
    if session.get('lane') in ('terra', 'custom', 'local'):
        base = 'https://api.openai.com/v1' if session['lane'] == 'terra' else session.get('base') or ''
        return _route(base, session.get('model', ''), saved=False)


def _profile(row):
    if row['format'] == 'openai':
        return _route(row['base'], row['model'])


def address(settings, session=None):
    """The actual transcription endpoint, independent of credentials and display names."""
    chosen = settings['hearing']
    if chosen == 'openai':
        route = _route('https://api.openai.com/v1', '')
    elif chosen == 'setup':
        route = _setup(session or {})
    else:
        route = next((_profile(row) for row in settings['apiProfiles'] if row['id'] == chosen), None)
    return route['url'] if route else ''


def routes(app):
    """What can be chosen here, as {id: (name shown, route, key)}."""
    found, settings, session = {}, app.controls, getattr(app, 'session', {})
    if key := controls._credential(app.home, settings, 'openai'):
        found['openai'] = 'OpenAI', _route('https://api.openai.com/v1', ''), key
    for row in settings['apiProfiles']:
        route = _profile(row)
        if route and (key := api_profiles.profile_key(app.home, row)):
            found[row['id']] = row['name'], route, key
    # Without the local model service there is one connection, given when it was set up.
    if session.get('key') and (route := _setup(session)):
        found['setup'] = _SERVICES[urlsplit(route['url']).hostname].name, route, session['key']
    return found


def choices(app):
    rows = []
    for ident, (name, route, _) in routes(app).items():
        host = urlsplit(route['url']).hostname
        service = _SERVICES.get(host, _CUSTOM)
        rows.append(dict(id=ident, name=name, host=host, price=service.price, video=service.video))
    return rows


def takes_video(line) -> bool:
    return bool(line) and _SERVICES.get(urlsplit(line[1]['url']).hostname, _CUSTOM).video


def picked(app):
    chosen = getattr(app, 'controls', {}).get('hearing', '')
    return routes(app).get(chosen) if chosen else None


def ready(app):
    return None if getattr(app, 'manual', {}).get('mediaPaused') else picked(app)


def _audio_length(sound):
    if sound.startswith(b'RIFF'):
        try:
            with wave.open(io.BytesIO(sound)) as audio:
                return audio.getnframes() / audio.getframerate()
        except (wave.Error, EOFError, ValueError, ZeroDivisionError):
            return None
    if sound.startswith(b'OggS'):
        page = sound.rfind(b'OggS')
        if page+27 > len(sound):
            return None
        # QQ sends Opus. Its granule clock is always 48 kHz, including the pre-skip.
        granule = int.from_bytes(sound[page+6:page+14], 'little', signed=True)
        head = 27 + sound[26]
        if sound.startswith(b'OpusHead', head):
            skip = int.from_bytes(sound[head+10:head+12], 'little')
            return (granule - skip) / 48000
        if sound.startswith(b'\x01vorbis', head):
            rate = int.from_bytes(sound[head+12:head+16], 'little')
            if rate:
                return granule / rate


def _seconds(value):
    # Ignore corrupt provider counts that could overflow an integer microdollar receipt.
    return type(value) in (int, float) and 0 <= value <= 10**12


def _reported(result):
    if isinstance(result, dict):
        if _seconds(result.get('duration_ms')):
            return result['duration_ms'] / 1000
        if _seconds(result.get('duration')):
            return result['duration']
        usage = result.get('usage')
        if isinstance(usage, dict) and _seconds(usage.get('seconds')):
            return usage['seconds']


def _cost(price, length):
    rate = _SERVICES['api.openai.com'].price if price is None else price
    return int((Decimal(str(length)) * rate / 60).to_integral_value(rounding=ROUND_HALF_UP))


def _connection(app, url, seconds):
    runtime = capabilities.runtime(app)
    if runtime is not None:
        connection = http.client.HTTPSConnection(url.hostname, port=url.port, timeout=seconds)
        connection._create_connection = runtime.model
    else:
        connection = api_profiles._profile_connection(url, seconds)
        if connection is None:
            client = http.client.HTTPSConnection if url.scheme == 'https' else http.client.HTTPConnection
            connection = client(url.hostname, port=url.port, timeout=seconds)
            connection._create_connection = model._dial

    # Only a failure before the HTTP upload is certain to be free. A later
    # transport error can mean that the service received the entire recording.
    connect = connection.connect
    def open_socket():
        try:
            connect()
        except OSError as exc:
            code = 'timeout' if isinstance(exc, TimeoutError) else 'transport'
            raise model.ModelError(code, unsent=True) from None
    connection.connect = open_socket
    return connection


@contextmanager
def _meter(app):
    db = app.meter
    try:
        db.execute('SELECT 1')
    except sqlite3.ProgrammingError as exc:
        # Some hosts bind the original connection to the UI thread.
        if 'same thread' not in str(exc) or not (app.home/'meter.sqlite').is_file():
            raise
        from .studio import _conn
        with closing(_conn(app.home/'meter.sqlite')) as worker:
            worker.isolation_level = None
            yield worker
    else:
        yield db


def transcribe(app, line, sound, seconds=SECONDS, kind='ogg', *, length=None, task='语音转写'):
    _, route, key = line
    url = urlsplit(route['url'])
    service = _SERVICES.get(url.hostname, _CUSTOM)
    if service.size and len(sound) > service.size:
        raise model.ModelError('too_long', unsent=True)
    if not _seconds(length) or not length:
        length = _audio_length(sound)
    guessed = not _seconds(length) or not length
    if guessed:
        length = max(1, len(sound) / 1000)  # assume low-bitrate speech (8 kb/s)
    if service.seconds and length > service.seconds:
        raise model.ModelError('too_long', unsent=True)
    if kind == 'm4a' and not service.video:
        raise model.ModelError('unsupported_model', unsent=True)
    mark = 'luo' + secrets.token_hex(16)
    parts = []
    if route['model']:
        parts.append(f'--{mark}\r\nContent-Disposition: form-data; name="model"\r\n\r\n{route["model"]}\r\n'.encode())
    parts += [f'--{mark}\r\nContent-Disposition: form-data; name="file"; filename="voice.{kind}"\r\n'
              f'Content-Type: audio/{kind}\r\n\r\n'.encode(), sound, f'\r\n--{mark}--\r\n'.encode()]
    connection = _connection(app, url, seconds)
    endpoint = url.scheme, url.hostname, url.port, url.path
    auth = {'Authorization': 'Bearer ' + key, 'Content-Type': 'multipart/form-data; boundary=' + mark}
    body = b''.join(parts)
    settings = app.settings
    with _meter(app) as db:
        meter = model.Model(db, env=dict(LUO_DAILY_CALLS=settings['daily'], LUO_DAILY_TOKENS=settings['tokens']))
        meter.daily_usd = settings.get('usd', meter.daily_usd)
        now = int(time.time())
        day = model._day(now)
        meter._reserve_usage(day, 0, _cost(service.price, length))
        meter._mark_sent()
        outcome, reported, refused, interrupted = 'bad_response', None, False, False
        try:
            result = model._post(endpoint, '', body, seconds, limit=2*_MB, connection=connection, auth=auth)
            reported = _reported(result)
            text = result.get('text') if isinstance(result, dict) else None
            if not isinstance(text, str) or key in text:
                raise model.ModelError('bad_response')
            outcome = 'ok'
            return text
        except model.ModelError as exc:
            outcome = exc.code
            refused = exc.unsent or outcome in model._REFUSED
            raise
        except (KeyboardInterrupt, SystemExit, GeneratorExit):
            interrupted = True
            raise
        finally:
            if not interrupted:
                micros = _cost(service.price, reported) if reported is not None else meter.hold
                if refused:
                    micros = 0
                estimated = bool(micros and (service.price is None or reported is None and (guessed or outcome != 'ok')))
                source = billing.Line('openai' if url.hostname == 'api.openai.com' else 'profile', route['model'])
                bill = billing.Bill(source, micros, estimated=estimated)
                with billing.atomic(db):
                    meter._settle_usage(day, bill, int(outcome != 'ok'))
                    model.record_op(db, now, 'speech', task, outcome, 0, 0, 0, bill=bill)
                if db.isolation_level is not None:
                    db.commit()
