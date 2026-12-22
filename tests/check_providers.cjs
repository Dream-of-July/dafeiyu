'use strict';
// Exercise the real settings writer against disposable settings and synthetic credentials.
const assert = require('node:assert/strict');
const {spawnSync} = require('node:child_process');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');

const project = path.join(__dirname, '..');
const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'dfy-provider-test-'));
const python = String.raw`
import json, sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path.cwd()))

def offline(event, args):
    if event.startswith('socket.') or event in ('subprocess.Popen', 'os.system'):
        raise RuntimeError('offline only')

sys.addaudithook(offline)
from luo import controls

home = Path(sys.argv[1])
app = SimpleNamespace(plan=True, home=home, controls=controls.load(home))
anthropic = 'sk-ant-' + 'Q' * 36
openai = 'sk-proj-' + 'H' * 36

def save(changes, credentials):
    current = app.controls
    before = controls.version(current)
    controls.save(app, {**controls.visible(current), **changes}, before, credentials, manual=True)
    stored = controls.load(home)
    assert stored == app.controls, 'settings did not survive reload'
    assert controls.version(stored) != before, 'settings version did not advance'
    public = json.dumps(controls.visible(stored))
    persisted = (home / 'controls.json').read_text()
    assert 'sk-' not in json.dumps(stored), 'credential prefix echoed by the writer'
    assert all(value not in public and value not in persisted for value in (anthropic, openai)), 'credential echoed'
    return stored

initial = controls.load(home)
try:
    save(dict(route='api', apiProvider='anthropic'), {})
except LookupError:
    assert controls.load(home) == app.controls == initial, 'refusal modified settings'
else:
    raise AssertionError('API route accepted without a configured key')

stored = save(dict(route='api', apiProvider='anthropic', claudeModel='claude-test-1'), {'anthropic': anthropic})
assert (stored['route'], stored['apiProvider'], stored['claudeModel']) == ('api', 'anthropic', 'claude-test-1'), 'Claude-only configuration'
assert controls.configured(home, stored) == dict(openai=False, anthropic=True), 'Claude-only credentials'

stored = save(dict(apiProvider='openai', apiStyle='responses', apiModel='gpt-5-mini'), {'openai': openai})
assert (stored['route'], stored['apiProvider'], stored['apiStyle'], stored['apiModel']) == ('api', 'openai', 'responses', 'gpt-5-mini'), 'OpenAI Responses configuration'

stored = save(dict(route='auto', apiProvider='anthropic'), {})
assert (stored['route'], stored['apiProvider'], stored['claudeModel']) == ('auto', 'anthropic', 'claude-test-1'), 'Claude fallback configuration'
assert (stored['apiStyle'], stored['apiModel']) == ('responses', 'gpt-5-mini'), 'OpenAI settings changed on fallback switch'
assert controls.configured(home, stored) == dict(openai=True, anthropic=True), 'provider credentials lost'
`;

try {
  const result = spawnSync(process.env.PYTHON_BIN || 'python3.12', ['-I', '-B', '-c', python, dir], {
    cwd: project, timeout: 9000, encoding: 'utf8',
    env: {PATH: process.env.PATH, HOME: dir, TMPDIR: dir, LANG: 'en_US.UTF-8'},
  });
  assert(!result.error, result.error?.code || 'could not start the settings writer');
  const reason = result.stderr.match(/^AssertionError: ([a-zA-Z -]+)$/m)?.[1];
  assert.equal(result.status, 0, reason || 'disposable provider settings check failed');
  console.log('PASS disposable provider settings: missing key refusal, Claude, OpenAI Responses and fallback.');
} finally {
  fs.rmSync(dir, {recursive: true, force: true});
}
