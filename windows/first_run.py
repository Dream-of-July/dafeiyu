"""The page gets only public setup state. Only the supervisor opens the vault."""
import json
import os
import re
import secrets

from luo import api_profiles, bridge, controls, liveconfig
from platforms import native
from platforms.base import atomic_write
from .credentials import CredentialVault

_RECORD = 'first-run.json'
_RESERVED = {8000, 8003, 18765, 18766, 18767, 18768}


def _port(url, token):
    port, path = bridge.parse_url(url)
    bridge._token(token, optional=True)
    if (port in _RESERVED or path.rstrip('/').lower().endswith(('/api', '/event'))
            or token and token in path.lstrip('/')):
        raise ValueError()
    return port


class Manager:
    """One serialized instance per worker. Never accept a host or port on a dial request."""
    def __init__(self, installation, restart):
        self.app = installation
        self.restart = restart
        self.ticket = None

    def missing(self):
        return not os.path.lexists(self.app.root / 'binding.json')

    def record(self):
        return self.app.vault(create=True).get_document(_RECORD) or {}

    def pending(self):
        try:
            record = self.app.vault().get_document(_RECORD)
        except FileNotFoundError:
            return False
        return bool(record and self.app.binding() in (record.get('binding'), record.get('applied')))

    def address(self, ticket):
        if not self.ticket or ticket != self.ticket or not self.missing():
            raise ValueError()
        self.ticket = None
        doc = self.record()
        if doc['id'] != ticket:
            raise ValueError()
        return '127.0.0.1', _port(doc['url'], doc['token'])

    def command(self, action, value):
        from .supervisor import binding_routes

        if action == 'restart':
            self.restart()
            return True
        if self.missing():
            doc = self.record()
            vault = self.app.vault(create=True)
            if action == 'draft':
                url, token = value['url'], value['token']
                if not token and value.get('previous') == doc.get('id') and url == doc.get('url'):
                    token = doc['token']
                _port(url, token)
                ident = secrets.token_hex(24)
                vault.set_document(_RECORD, dict(id=ident, url=url, token=token))
                return dict(reference=ident)
            if action == 'reset':
                vault.delete(_RECORD)
                self.ticket = None
                return True
            if action == 'read' and value == doc['id']:
                _port(doc['url'], doc['token'])
                self.ticket = value
                return dict(url=doc['url'], token=doc['token'])
            if action != 'bind' or value['reference'] != doc['id']:
                raise ValueError()
            live = value['live']
            _port(doc['url'], doc['token'])
            if (live['url'] != doc['url'] or live.get('access') !=
                    ({'file': 'snowluma.secret'} if doc['token'] else None)):
                raise ValueError()
            live['provider'] = dict(lane='subscription', model=liveconfig.MODELS['terra'], consent=True)
            binding_routes(live)
            if doc['token']:
                vault.set('qq', doc['token'])
            # Both records may coexist until publication. A failed write remains retryable.
            vault.set_document(_RECORD, dict(doc, binding=live))
            if not self.missing():
                raise ValueError()
            self.app._store(live)
            self.ticket = None
            return True
        if not self.pending():
            raise ValueError()
        vault = self.app.vault()
        if action == 'finish':
            vault.delete(_RECORD)
            return True
        doc = self.record()
        live = doc['binding']
        if self.app.binding() != live or live['provider']['lane'] != 'subscription':
            raise ValueError()
        if action == 'stage':
            row = value['row']
            key = value['key']
            api_profiles.validate([row], row['id'])
            CredentialVault.validate(key)
            if not api_profiles.usable(key, row) or key == doc.get('token'):
                raise ValueError()
            provider = dict(lane='custom', consent=True, model=row['model'], style=row['style'],
                            base=row['base'], key={'file': 'model.secret'})
            binding_routes(dict(live, provider=provider))
            vault.set_document(_RECORD, dict(doc, choice=row['id'], provider=provider, key=key))
            return True
        if action == 'apply' and value == doc['choice']:
            updated = dict(live, provider=doc['provider'])
            binding_routes(updated)
            vault.set_document(_RECORD, dict(doc, applied=updated))
            vault.set('model', doc['key'])
            self.app._store(updated)
            self.restart()
            return True
        raise ValueError()


class Setup:
    def __init__(self, client, *, pending=True):
        self.pending = pending
        self.client = client
        self.reference = None
        self.choice = None
        self.port = None

    def call(self, action, value=None):
        return self.client.manage('setup', action, value)

    def save_connection(self, fd, draft, data, guard):
        guard()
        saved = self.call('draft', dict(json.loads(data), previous=self.reference))
        atomic_write(native, draft, json.dumps(saved).encode(), parent=fd, before_replace=guard)

    def read_draft(self, doc):
        if set(doc) != {'reference'}:
            raise ValueError()
        self.reference = doc['reference']
        result = self.call('read', self.reference)
        self.port = _port(result['url'], result['token'])
        return result

    def connect(self, port, timeout):
        if port != self.port:
            raise ValueError()
        sock = self.client.connect('probe', self.reference)
        sock.settimeout(timeout)
        return sock

    def reset(self):
        self.call('reset')
        self.reference = None

    def finish(self):
        self.call('finish')
        self.choice = None
        self.pending = False

    def restart(self):
        self.call('restart')

    allow_port = restart

    def publish(self, home, fd, files, guard):
        from luo.chats import _read

        previous = _read(fd, 'setup.json', 65536)
        if previous != {'reference': self.reference}:
            raise ValueError()
        saved = None
        if 'controls.json' in files:
            try:
                saved = liveconfig.private._private_file(fd, 'controls.json', 8388608)
            except FileNotFoundError:
                pass
        atomic_write(native, 'setup.json', files['setup.json'], parent=fd, before_replace=guard)
        changed = False
        try:
            guard(check_draft=False)
            if 'controls.json' in files:
                atomic_write(native, 'controls.json', files['controls.json'], parent=fd)
                changed = True
            guard(check_draft=False)
            self.call('bind', dict(reference=self.reference, live=json.loads(files['live.json'])))
        except Exception:
            atomic_write(native, 'setup.json', json.dumps(previous).encode(), parent=fd)
            if changed:
                if saved is None:
                    native.unlink('controls.json', parent=fd)
                else:
                    atomic_write(native, 'controls.json', saved, parent=fd)
            raise

    def version(self, app):
        # A second tab cannot confirm a provider that replaced the one it displayed.
        if self.choice:
            return controls.version([app.controls, self.choice[0]['id']])
        return controls.version(app.controls)

    def model(self, app, payload, *, own_service):
        """The web form saves a key first, then asks for consent to use that exact route."""
        from luo.studio import check
        with app.setup._operation(model=True), app.mutex:
            check(payload['version'] == self.version(app))
            if own_service:
                check(payload['op'] == 'save')
                check(type(payload.get('profile')) is dict)
                row = payload['profile'].copy()
                key = row.pop('key')
                check(row['id'] == '')
                official = ''
            else:
                patch = payload['controls']
                keys = payload.get('credentials') or {}
                check(type(patch) is dict and type(keys) is dict)
                if not keys:
                    check(self.choice and patch.get('route') == 'api'
                          and patch.get('apiProfile', '') == ('' if self.choice[1] else self.choice[0]['id'])
                          and not set(patch) - {'route', 'apiProfile'})
                    self.call('apply', self.choice[0]['id'])
                    return dict(saved=True, version=controls.version(app.controls))
                check(len(keys) == 1 and not set(patch) - {
                    'apiProvider', 'apiProfile', 'apiStyle', 'apiModel', 'claudeModel'})
                base = app.controls.copy()
                if self.choice and self.choice[1]:
                    old, lane = self.choice
                    base.update(apiProvider=lane, apiProfile='')
                    if lane == 'openai':
                        base.update(apiStyle=old['style'], apiModel=old['model'])
                    else:
                        base.update(claudeModel=old['model'])
                data = controls.validate(base | patch)
                official = data['apiProvider']
                key = keys[official]
                claude = official == 'anthropic'
                check(re.fullmatch(r'sk-[a-zA-Z0-9_.-]{15,1010}', key)
                      and claude == key.startswith('sk-ant-'))
                row = dict(name=official, format=official, style='messages' if claude else data['apiStyle'],
                           base='https://api.anthropic.com/v1' if claude else 'https://api.openai.com/v1',
                           model=data['claudeModel' if claude else 'apiModel'])
            row.update(id=secrets.token_hex(16), slot=secrets.token_hex(16))
            self.call('stage', dict(row=row, key=key))
            self.choice = row, official
            return dict(saved=True, id=row['id'], version=self.version(app))

    def public(self, app, state):
        if self.choice:
            row, official = self.choice
            state['controlVersion'] = self.version(app)
            if official:
                state['providers'][official] = True
                state['controls'].update(apiProvider=official, apiProfile='')
                if official == 'openai':
                    state['controls'].update(apiModel=row['model'], apiStyle=row['style'])
                else:
                    state['controls'].update(claudeModel=row['model'])
            else:
                state['apiProfiles'].append(dict({k: row[k] for k in api_profiles.FIELDS}, configured=True))
        if self.pending and app.session['lane'] == 'custom' and not app.links:
            state['modelLink'] = dict(available=True, selected='api', activeModel=app.session['model'])
        return state
