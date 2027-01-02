// The shared half of the workbench: markup, saving, addresses, status, decisions, requests and the files themselves.
// Plain Node with a stand-in service. No browser, network or QQ.
import assert from 'node:assert/strict';
import {cpSync, existsSync, mkdtempSync, readFileSync, readdirSync, rmSync} from 'node:fs';
import {tmpdir} from 'node:os';
import {join} from 'node:path';
import {pathToFileURL} from 'node:url';
import {esc, html, raw, attr, patch, clock, daysAgo, hourOf, when, sameDay, num} from '../web/ui-dom.mjs';
import {createApp} from '../web/ui-store.mjs';
import {HER, SETTINGS, resolve, settle, title} from '../web/ui-router.mjs';
import {status, phaseText, wakesAt, why} from '../web/ui-status.mjs';
import {todos, todoList} from '../web/ui-todos.mjs';
import {rimMap} from '../web/ui-glass.mjs';
import {found, lost, picture} from '../web/ui-kit.mjs';
import {transport, words, ApiError} from '../web/ui-api.mjs';
import {light, look, portrait} from '../web/ui-sea.mjs';
import {followUpdate, updateGroup} from '../web/ui-update.mjs';

const failures = [];
async function check(name, work) {
  try { await work(); } catch (error) { failures.push(`${name}\n  ${error.message.split('\n').slice(0, 14).join('\n  ')}`); }
}
const has = (text, ...wanted) => { for (const w of wanted) assert(String(text).includes(w), 'missing: ' + w); };
const lacks = (text, ...banned) => { for (const b of banned) assert(!String(text).includes(b), 'must not appear: ' + b); };
const ZONE = 'Asia/Shanghai', NOW = 1700000010; // 06:13:30 on 15 November in Shanghai, 22:13:30 on the 14th in London

// ---- ui-dom ----------------------------------------------------------------
await check('text and attributes are always escaped', () => {
  const evil = `<img src=x onerror="a('b')">&`;
  const safe = '&lt;img src=x onerror=&quot;a(&#39;b&#39;)&quot;&gt;&amp;';
  assert.equal(esc(evil), safe);
  assert.equal(String(html`<p title="${evil}">${evil}</p>`), `<p title="${safe}">${safe}</p>`);
  assert.equal(String(html`<i${attr('title', true, evil)}></i>`), `<i title="${safe}"></i>`);
  assert.equal(String(html`${{toString: () => evil}}${{text: evil}}`), safe + '[object Object]');
  assert.equal(String(html`${[evil, html`<b>${evil}</b>`]}`), `${safe}<b>${safe}</b>`);
  assert.equal(String(html`${String(html`<b>x</b>`)}`), '&lt;b&gt;x&lt;/b&gt;');
  assert.equal(String(html`${raw('<b>x</b>')}`), '<b>x</b>');
});

await check('empty values, lists and nested templates', () => {
  assert.equal(String(html`[${null}${undefined}${false}${true}${''}${[]}]`), '[]');
  assert.equal(String(html`${0},${NaN},${[1, [2, html`<i>${3}</i>`]]}`), '0,NaN,12<i>3</i>');
  assert.equal(String(html`<ul>${['a', 'b'].map(x => html`<li>${x}</li>`)}</ul>`), '<ul><li>a</li><li>b</li></ul>');
  assert.equal(String(html`<input${attr('disabled', false)}${attr('checked', true)}${attr('max', 5, 5)}${attr('open', 1, true)}>`), '<input checked="" max="5" open="">');
  assert.equal(num(1234567), '1,234,567');
  assert.equal(num(null), '0');
});

await check('every time follows the zone she keeps', () => {
  assert.equal(clock(NOW, ZONE), '06:13');
  assert.equal(clock(NOW, 'Europe/London'), '22:13');
  assert.equal(clock(Date.UTC(2023, 10, 14, 16) / 1000, ZONE), '00:00');
  assert.equal(hourOf(Date.UTC(2023, 10, 14, 16, 30) / 1000, ZONE), 0);
  assert.equal(hourOf(NOW, 'Europe/London'), 22);
  assert.match(clock(NOW, 'No/Such_Zone'), /^\d\d:\d\d$/);
  const ago = (seconds, zone = ZONE) => when(NOW - seconds, NOW, zone);
  assert.equal(when(0, NOW, ZONE), '');
  assert.deepEqual([0, 59, -60].map(s => ago(s)), ['刚刚', '刚刚', '刚刚']);
  assert.deepEqual([60, 3599].map(s => ago(s)), ['1 分钟前', '59 分钟前']);
  // Seven hours ago is yesterday evening in Shanghai and still today in London.
  assert.equal(ago(7 * 3600), '昨天 23:13');
  assert.equal(ago(7 * 3600, 'Europe/London'), '15:13');
  assert.equal(ago(3 * 86400), '11月12日 06:13');
  assert.equal(ago(-86400), '明天 06:13');
  assert.equal(sameDay(NOW, NOW - 7 * 3600, ZONE), false);
  assert.equal(sameDay(NOW, NOW - 7 * 3600, 'Europe/London'), true);
});

/** Just enough of a page for patch(): elements, text, attributes and form values. Chrome gives the same answers to the checks below. */
function fakeDocument() {
  const doc = {activeElement: null, createElement: name => element(name)};
  function link(node, parent) { node.parentNode?.childNodes.splice(node.parentNode.childNodes.indexOf(node), 1); node.parentNode = parent; }
  const base = node => Object.defineProperties(Object.assign(node, {ownerDocument: doc, parentNode: null, remove: () => link(node, null)}), {
    nextSibling: {get: () => node.parentNode?.childNodes[node.parentNode.childNodes.indexOf(node) + 1] || null}});
  const text = data => base({nodeType: 3, nodeName: '#text', data, childNodes: []});
  function element(name) {
    const attrs = new Map(), node = base({nodeType: 1, nodeName: name.toUpperCase(), tagName: name.toUpperCase(), childNodes: []});
    const inner = () => node.childNodes.map(n => n.data ?? n.textContent).join('');
    let typed, ticked;
    Object.assign(node, {hasAttribute: k => attrs.has(k), getAttribute: k => attrs.get(k) ?? null, setAttribute: (k, v) => void attrs.set(k, String(v)), removeAttribute: k => void attrs.delete(k),
      insertBefore: (child, at) => { link(child, node); node.childNodes.splice(at ? node.childNodes.indexOf(at) : node.childNodes.length, 0, child); return child; }});
    Object.defineProperties(node, {
      attributes: {get: () => [...attrs].map(([k, value]) => ({name: k, value}))}, id: {get: () => attrs.get('id') || ''}, type: {get: () => attrs.get('type') || ''},
      firstChild: {get: () => node.childNodes[0] || null}, textContent: {get: inner},
      dataset: {get: () => Object.fromEntries([...attrs].filter(([k]) => k.startsWith('data-')).map(([k, v]) => [k.slice(5), v]))},
      checked: {get: () => ticked ?? attrs.has('checked'), set: v => { ticked = v; }},
      defaultValue: {get: () => name === 'textarea' ? inner() : attrs.get('value') || '', set: v => { node.childNodes.splice(0, Infinity, text(v)); }},
      value: {get: () => typed ?? (name === 'select' ? (node.childNodes.find(o => o.hasAttribute?.('selected')) || node.childNodes[0])?.getAttribute('value') : node.defaultValue), set: v => { typed = v; }},
      innerHTML: {set: markup => { (node.content = element('fragment')).childNodes.push(...parse(markup, node.content)); }},
    });
    return node;
  }
  function parse(markup, root) {
    const stack = [root = root || element('fragment')], unescape = s => s.replace(/&quot;/g, '"').replace(/&lt;/g, '<').replace(/&gt;/g, '>').replace(/&#39;/g, "'").replace(/&amp;/g, '&');
    for (const [, end, name, rest, words] of String(markup).matchAll(/<(\/?)([a-z][\w-]*)([^>]*)>|([^<]+)/g)) {
      if (end) { stack.pop(); continue; }
      const node = words === undefined ? element(name) : text(unescape(words));
      for (const [, k, v = ''] of (rest || '').matchAll(/([\w-]+)(?:="([^"]*)")?/g)) node.setAttribute(k, unescape(v));
      stack.at(-1).insertBefore(node, null);
      if (name && !/^(input|img|br)$/.test(name)) stack.push(node);
    }
    return root.childNodes.splice(0).map(n => { n.parentNode = root; return n; });
  }
  return {doc, page: markup => { const root = element('main'); patch(root, markup); return root; }};
}
const find = (root, test) => root.childNodes.flatMap(n => [...(test(n) ? [n] : []), ...find(n, test)]);
const tag = (root, name) => find(root, n => n.tagName === name.toUpperCase())[0];

await check('a redraw changes only what changed', () => {
  const {doc, page} = fakeDocument();
  const list = names => html`<ul>${names.map(n => html`<li data-key="${n}">${n}</li>`)}</ul><p>${names.length}</p>`;
  const root = page(list(['a', 'b', 'c'])), [a, b, c] = tag(root, 'ul').childNodes, p = tag(root, 'p');
  patch(root, list(['c', 'new', 'a']));
  assert.deepEqual(tag(root, 'ul').childNodes.map(n => n.textContent), ['c', 'new', 'a']);
  assert(tag(root, 'ul').childNodes[0] === c && tag(root, 'ul').childNodes[2] === a && b.parentNode === null && tag(root, 'p') === p);
  assert.equal(p.textContent, '3');
  patch(root, list(['a', 'a', 'c']));
  assert.deepEqual(tag(root, 'ul').childNodes.map(n => n.textContent), ['a', 'a', 'c'], 'two rows with the same key are both shown');

  const form = (value, more = '') => html`<input value="${value}">${more}`;
  const box = page(form('old')), input = tag(box, 'input');
  patch(box, form('newer'));
  assert.equal(input.value, 'newer', 'an untouched field follows the state');
  input.value = 'half written';
  patch(box, form('from the server', html`<b>later</b>`));
  assert.equal(input.value, 'half written', 'typed text survives');
  doc.activeElement = input;
  patch(box, form('newest'));
  assert.equal(input.value, 'half written', 'and nothing moves under the cursor');
  doc.activeElement = null;
  const taken = page(form('one')), line = tag(taken, 'input');
  line.value = 'changed';
  patch(taken, form('changed'));
  patch(taken, form('two'));
  assert.equal(line.value, 'two', 'once taken over, the field follows the state again');

  // A word beside a control comes and goes; the control itself stays where it is.
  const beside = word => html`<div>${word ? html`<span data-key="said-x">${word}</span>` : ''}<span><button>+</button></span></div>`;
  const pair = page(beside('')), plus = tag(pair, 'button');
  for (const word of ['saving', 'saved', '']) {
    patch(pair, beside(word));
    assert.equal(tag(pair, 'button'), plus, 'the button was replaced');
    assert.equal(pair.textContent, word + '+');
  }

  const area = page(html`<textarea>one</textarea>`), field = tag(area, 'textarea');
  field.value = 'two';
  patch(area, html`<textarea>one</textarea>`);
  assert.equal(field.value, 'two');
  patch(area, html`<textarea>two</textarea>`);
  assert.equal(field.defaultValue, 'two', 'saved text no longer counts as unsaved');
  patch(area, html`<textarea>three</textarea>`);
  assert.equal(field.value, 'three');

  const toggles = on => html`<input type="checkbox"${attr('checked', on)}><select><option value="a"${attr('selected', on)}>A</option><option value="b"${attr('selected', !on)}>B</option></select>`;
  const set = page(toggles(false)), [tick, menu] = [tag(set, 'input'), tag(set, 'select')];
  tick.checked = true; menu.value = 'a';
  patch(set, toggles(false));
  assert.deepEqual([tick.checked, menu.value], [false, 'b'], 'a refused change goes back');
});

await check('a redraw keeps open details and playing media', () => {
  const {page} = fakeDocument();
  const view = (clip, note) => html`<details data-keep><summary>${note}</summary></details><video data-hold="${clip}" src="${clip}"></video>`;
  const root = page(view('/clip/1', 'one')), fold = tag(root, 'details'), video = tag(root, 'video');
  fold.setAttribute('open', '');
  video.setAttribute('style', 'playing');
  patch(root, view('/clip/1', 'two'));
  assert(tag(root, 'details') === fold && fold.hasAttribute('open') && fold.textContent === 'two');
  assert(tag(root, 'video') === video && video.getAttribute('style') === 'playing');
  patch(root, view('/clip/2', 'two'));
  assert.equal(tag(root, 'video').getAttribute('src'), '/clip/2');
});

// ---- ui-store --------------------------------------------------------------
const timers = [], realTimeout = globalThis.setTimeout;
const settled = () => new Promise(r => realTimeout(r, 0));
/** App with a stand-in service. reply(route, body, nth call) answers or throws. */
function store(reply = () => ({}), state = {}) {
  const calls = [], naps = [];
  const app = createApp({now: () => NOW * 1000, sleep: async ms => { naps.push(ms); },
    api: async (route, body) => { calls.push([route, structuredClone(body)]); return reply(route, body, calls.length); }});
  app.S = {now: NOW, controlVersion: 1, rooms: [], settings: {timezone: ZONE, join: 12, share: false, moderation: {perHour: 4, perPerson: 2}}, controls: {review: true, stickers: 'normal'}, ...state};
  app.room = '100';
  return {app, calls, naps};
}
/** A service whose answers wait until told: held.shift()(value) or held.shift().fail(error) */
function gate() {
  const held = [];
  return {held, reply: route => new Promise((yes, no) => held.push(Object.assign(value => { yes(value); return settled(); }, {route, fail: error => { no(error); return settled(); }})))};
}

globalThis.setTimeout = (fn, ms) => { timers.push({fn, ms}); return 0; };

await check('one change sends one key and says so', async () => {
  const {app, calls} = store(route => route === 'controls' ? {saved: true, version: 8} : {});
  const waiting = app.save('settings.join', 28);
  assert.equal(app.S.settings.join, 28, 'shown at once');
  assert.equal(app.note('settings.join').busy, true);
  assert.equal(await waiting, true);
  assert.equal(app.note('settings.join').done, '已保存');
  assert.equal(await app.save('settings.join', 28), true);
  await app.save('settings.moderation.perHour', 5);
  await app.save('controls.stickers', 'quiet');
  await app.save('controls.review', false);
  assert.deepEqual(calls, [
    ['settings', {room: '100', patch: {join: 28}}], ['settings', {room: '100', patch: {moderation: {perHour: 5}}}],
    ['controls', {room: '100', version: 1, controls: {stickers: 'quiet'}}], ['controls', {room: '100', version: 8, controls: {review: false}}],
  ]);
  assert.deepEqual(app.S.settings.moderation, {perHour: 5, perPerson: 2});
  assert.equal(app.S.controls.review, false);
  assert.equal(app.zone, ZONE);
  assert.equal(app.saving, 0);
  assert(timers.length >= 4);
  for (const t of timers.splice(0)) t.fn();
  assert.deepEqual(app.note('settings.join'), {});
});

await check('quick changes are saved one after another, in order', async () => {
  const {held, reply} = gate(), {app, calls} = store(reply);
  const first = app.save('controls.stickers', 'quiet'), second = app.save('settings.share', true), third = app.save('controls.stickers', 'lively');
  await settled();
  assert.equal(calls.length, 1);
  await held.shift()({version: 2});
  assert.equal(calls.length, 2);
  await held.shift()({});
  await held.shift()({version: 3});
  assert.deepEqual(await Promise.all([first, second, third]), [true, true, true]);
  assert.deepEqual(calls.map(([route, b]) => [route, b.version, b.controls || b.patch]), [['controls', 1, {stickers: 'quiet'}], ['settings', undefined, {share: true}], ['controls', 2, {stickers: 'lively'}]]);
  assert.equal(app.S.controls.stickers, 'lively');
});

await check('a refused change goes back and its reason stays', async () => {
  timers.length = 0;
  const {app, calls} = store(() => { throw new ApiError('这个数太大了', 400); });
  assert.equal(await app.save('settings.join', 99), false);
  assert.equal(app.S.settings.join, 12);
  assert.deepEqual(app.note('settings.join'), {error: '这个数太大了', tried: 99});
  assert.equal(timers.length, 0, 'an error does not vanish by itself');
  assert.equal(app.saving, 0);
  assert.equal(calls.length, 1);
  const other = store((route, body) => { if (body.patch.join) throw Error('不行'); return {}; });
  assert.deepEqual(await Promise.all([other.app.save('settings.join', 28), other.app.save('settings.share', true)]), [false, true], 'the next change still goes out');
  assert.equal(other.app.S.settings.share, true);
});

await check('a refused change never shows a value the service does not have', async () => {
  // The service refuses 5 and accepts 6: the page must end on 6, not on what was there before 5.
  const last = store((route, body) => { if (body.patch.join === 5) throw Error('不行'); return {}; });
  await Promise.all([last.app.save('settings.join', 5), last.app.save('settings.join', 6)]);
  assert.equal(last.app.S.settings.join, 6, 'refused 5, accepted 6, but the page shows ' + last.app.S.settings.join);
  // Both refused: back to the value that was really saved.
  const none = store(() => { throw Error('不行'); });
  await Promise.all([none.app.save('settings.join', 5), none.app.save('settings.join', 6)]);
  assert.equal(none.app.S.settings.join, 12, 'both refused, but the page shows ' + none.app.S.settings.join);
  // Two limits of the same group: refusing one keeps the other.
  const pair = store((route, body) => { if (body.patch.moderation.perHour) throw Error('不行'); return {}; });
  await Promise.all([pair.app.save('settings.moderation.perHour', 9), pair.app.save('settings.moderation.perPerson', 3)]);
  assert.deepEqual(pair.app.S.settings.moderation, {perHour: 4, perPerson: 3}, 'refusing one limit undid the other');
});

await check('busy: wait for her to finish, then give up honestly', async () => {
  const BUSY = '模型正在使用，稍后再保存。';
  let app, seen;
  const soon = store((route, body, n) => { if (n > 1) seen = app.note('settings.join').wait; if (n < 4) throw new ApiError(BUSY, 409); return {}; });
  app = soon.app;
  assert.equal(await app.save('settings.join', 28), true);
  assert.deepEqual(soon.naps, [1000, 1000, 1000]);
  assert.equal(soon.calls.length, 4);
  assert.equal(seen, '将在当前回复完成后保存');
  assert.equal(app.S.settings.join, 28);
  const never = store(() => { throw new ApiError(BUSY, 409); });
  assert.equal(await never.app.save('settings.join', 28), false);
  assert.equal(never.naps.reduce((a, b) => a + b), 20000);
  assert.equal(never.app.S.settings.join, 12);
  assert.equal(never.app.note('settings.join').error, BUSY);
});

await check('changed elsewhere: try again with the new version', async () => {
  const conflict = new ApiError('设置已被更新，请刷新后再改。', 409);
  const {app, calls, naps} = store((route, body) => { if (route === 'state') return {controlVersion: 9}; if (body.version !== 9) throw conflict; return {version: 10}; });
  assert.equal(await app.save('controls.stickers', 'quiet'), true);
  assert.deepEqual(calls, [['controls', {room: '100', version: 1, controls: {stickers: 'quiet'}}], ['state', {room: '100'}], ['controls', {room: '100', version: 9, controls: {stickers: 'quiet'}}]]);
  assert.equal(app.S.controlVersion, 10);
  assert.deepEqual(naps, []);
  const stuck = store(route => { if (route === 'state') return {controlVersion: 9}; throw conflict; });
  assert.equal(await stuck.app.save('controls.stickers', 'quiet'), false);
  assert(stuck.calls.length < 8, 'it does not try forever');
  assert.equal(stuck.app.S.controls.stickers, 'normal');
  assert.match(stuck.app.note('controls.stickers').error, /设置已被更新/);
});

await check('one action at a time, with its result beside it', async () => {
  const {app} = store();
  let runs = 0, finish;
  const work = () => { runs++; return new Promise(r => { finish = r; }); };
  const first = app.run('pause', work, '好了');
  const again = app.run('pause', work);
  await settled();
  assert.equal(runs, 1);
  assert.equal(await again, undefined);
  assert.equal(app.note('pause').busy, true);
  finish({ok: 1});
  assert.deepEqual(await first, {ok: 1});
  assert.equal(app.note('pause').done, '好了');
  assert.equal(await app.run('pause', async () => {}), true);
  assert.equal(await app.run('pause', async () => { throw Error('失败'); }), undefined);
  assert.deepEqual(app.note('pause'), {error: '失败'});
  assert.equal(await app.run('pause', async () => 5), 5, 'it can be tried again');
});

await check('reading the state: shared, never old, never over an unsaved change', async () => {
  const {held, reply} = gate(), {app, calls} = store(reply);
  let draws = 0;
  app.draw = () => { draws++; };
  const all = [app.refresh(), app.refresh(), app.refresh()];
  assert.equal(calls.length, 1);
  await held.shift()({now: 1, current: {room: '100'}});
  assert.equal(calls.length, 2, 'later calls get one newer answer');
  await held.shift()({now: 2, current: {room: '100'}});
  await Promise.all(all);
  assert.equal(app.S.now, 2);
  assert.equal(calls.length, 2);
  assert(draws >= 1);

  const moving = app.refresh();
  app.room = '200';
  await held.shift()({now: 3, current: {room: '100'}});
  assert.equal(app.S.now, 2, 'an answer about the group she left is dropped');
  assert.deepEqual(calls.at(-1), ['state', {room: '200'}]);
  await held.shift()({now: 4, current: {room: '200'}});
  await moving;
  assert.deepEqual([app.S.now, app.room], [4, '200']);

  app.S.settings = {join: 12};
  const poll = app.refresh(), save = app.save('settings.join', 28);
  await settled();
  await held.shift()({now: 5, settings: {join: 12}});
  await poll;
  assert.equal(app.S.settings.join, 28, 'a poll does not flip a switch back while it is being saved');
  await held.shift()({});
  await save;

  // Asked for before the save, answered after it: that answer is old, so the state is read once more.
  const slow = app.refresh(), quick = app.save('settings.join', 4);
  await settled();
  const [older, taken] = held.splice(0);
  await taken({});
  await quick;
  await older({now: 6, settings: {join: 28}});
  assert.equal(app.S.settings.join, 4);
  await held.shift()({now: 7, settings: {join: 4}});
  await slow;
  assert.deepEqual([app.S.now, app.S.settings.join], [7, 4]);
  app.S.settings.join = 28;

  const down = app.refresh();
  await held.shift().fail(new ApiError('无法连接工作台，可能正在重新启动。'));
  await down;
  assert.equal(app.error, '无法连接工作台，可能正在重新启动。');
  assert.equal(app.S.settings.join, 28, 'the last state stays on screen');
  const gone = app.refresh();
  await held.shift().fail(new ApiError('这个群不可用', 409));
  assert.deepEqual(calls.at(-1), ['state', {room: ''}], 'a group that is gone is not asked for again');
  await held.shift()({now: 6, current: {room: '300'}});
  await gone;
  assert.deepEqual([app.error, app.room], ['', '300']);
});

await check('the open group takes its name and picture from the list of groups', async () => {
  // The service leaves them out of the open group itself.
  const {app} = store(() => ({}), {rooms: [{room: '100', alias: '示例群', avatar: '/demo-icon/1.svg', mode: 'direct', sent: 9}], current: {room: '100', sent: 2, lines: []}});
  app.S = {...app.S};
  assert.deepEqual([app.S.current.alias, app.S.current.avatar, app.S.current.mode, app.S.current.sent], ['示例群', '/demo-icon/1.svg', 'direct', 2]);
});

await check('skills keep the last answer when a read fails', async () => {
  let fail = false;
  const {app, calls} = store(() => { if (fail) throw Error('无法载入'); return {jobs: []}; });
  await app.workshop();
  fail = true;
  await app.workshop('job-1');
  assert.deepEqual([app.ws, app.wsError], [{jobs: []}, '无法载入']);
  assert.deepEqual(calls, [['ws-state', {}], ['ws-state', {open: 'job-1'}]]);
});

await check('an old answer about skills never replaces a newer one', async () => {
  const {held, reply} = gate(), {app, calls} = store(reply);
  const reading = app.workshop();
  app.ws = {jobs: [], note: 'written meanwhile'};
  await held.shift()({jobs: ['old'], note: 'asked for earlier'});
  assert.deepEqual(app.ws, {jobs: [], note: 'written meanwhile'});
  assert.equal(calls.length, 2, 'it is asked for again');
  await held.shift()({jobs: ['new']});
  await reading;
  assert.deepEqual(app.ws, {jobs: ['new']});
});

// ---- ui-api ----------------------------------------------------------------
await check('poll replies preserve the full value and refresh the server clock', async () => {
  const real = globalThis.fetch, revision = 'a'.repeat(64), next = 'b'.repeat(64);
  const api = transport('token-1');
  const reply = (value, version) => ({ok: true, status: 200, headers: new Headers(version ? {'X-ALuo-Revision': version} : {}), json: async () => value});
  let answer, sent;
  globalThis.fetch = async (url, options) => { sent = options; return answer; };
  try {
    answer = reply({now: 10, current: {lines: ['one']}}, revision);
    const original = await api('state', {room: ''});
    assert.equal(sent.headers['X-ALuo-Revision'], '0');
    original.current.lines.push('local edit');
    answer = reply({unchanged: true, now: 11}, revision);
    assert.deepEqual(await api('state', {room: '1'}), {now: 11, current: {lines: ['one']}});
    assert.equal(sent.headers['X-ALuo-Revision'], revision);
    answer = reply({now: 11, current: {lines: ['two']}}, next);
    assert.deepEqual(await api('state', {room: '2'}), {now: 11, current: {lines: ['two']}});
    assert.equal(sent.headers['X-ALuo-Revision'], revision);
    answer = reply([{'id': '1'}], revision);
    await api('persons', {q: 'a'});
    answer = reply({unchanged: true}, revision);
    assert.deepEqual(await api('persons', {q: 'a'}), [{id: '1'}]);
    answer = reply([], next);
    assert.deepEqual(await api('persons', {q: 'a'}), []);
    assert.equal(sent.headers['X-ALuo-Revision'], revision);
    answer = reply({now: 12, current: {}}, null); // a legacy server
    assert.deepEqual(await api('state', {room: '2'}), {now: 12, current: {}});
    await api('state', {room: '2'});
    assert.equal(sent.headers['X-ALuo-Revision'], '0');
  } finally { globalThis.fetch = real; }
});

await check('requests carry the token, stay on this machine and fail in Chinese', async () => {
  const sent = [], real = globalThis.fetch;
  let answer;
  const respond = (status, body) => () => ({ok: status < 400, status, json: async () => { if (body === undefined) throw SyntaxError('Unexpected token <'); return body; }});
  globalThis.fetch = async (url, options) => { sent.push([url, options]); return answer(url, options); };
  try {
    const api = transport('token-1');
    answer = respond(200, {fine: true});
    assert.deepEqual(await api('settings', {room: '1', patch: {join: 4}}), {fine: true});
    const [url, options] = sent.pop();
    assert.equal(url, '/api/settings');
    assert.equal(options.method, 'POST');
    assert.equal(options.cache, 'no-store');
    assert.equal(options.headers['X-ALuo'], 'token-1');
    assert.equal(options.headers['Content-Type'], 'application/json');
    assert.deepEqual(JSON.parse(options.body), {room: '1', patch: {join: 4}});
    assert(options.signal instanceof AbortSignal);
    await api('state');
    assert.equal(sent.pop()[1].body, '{}');
    for (const route of ['https://evil.invalid/x', '//evil.invalid/x', '../../evil', '\\\\evil.invalid']) {
      await api(route);
      assert.equal(new URL(sent.at(-1)[0], 'http://127.0.0.1:18765').origin, 'http://127.0.0.1:18765');
    }
    const refusal = async (status, body) => { answer = respond(status, body); try { await api('mode'); } catch (e) { assert(e instanceof ApiError); return e; } throw Error('should have failed'); };
    assert.equal((await refusal(409, {error: '模型正在使用，稍后再保存。'})).message, '模型正在使用，稍后再保存。');
    assert.equal((await refusal(409, {error: 'budget'})).message, '今日额度已用完。');
    assert.equal((await refusal(409, {error: 'budget'})).status, 409);
    for (const [status, body] of [[500, {error: 'Traceback: sqlite3.OperationalError /Users/x'}], [502, undefined], [400, {error: 'KeyError'}], [400, {}], [200, undefined], [404, {error: {code: 1}}]]) {
      const {message} = await refusal(status, body);
      assert.match(message, /^[\u4e00-\u9fff，。！]+$/, message);
    }
    const breaks = name => async () => { throw Object.assign(Error('raw ' + name), {name}); };
    answer = breaks('TimeoutError');
    await assert.rejects(api('state'), {message: '请求超时。请重试。'});
    answer = breaks('TypeError');
    await assert.rejects(api('state'), {message: '无法连接工作台，可能正在重新启动。'});
    // In Safari a request that ran out of time fails with an AbortError.
    const alive = realTimeout(() => {}, 5000);
    answer = () => new Promise((_, no) => sent.at(-1)[1].signal.addEventListener('abort', () => no(Object.assign(Error('raw'), {name: 'AbortError'}))));
    await assert.rejects(api('state', {}, {timeout: 5}), {message: '请求超时。请重试。'});
    // Drawing the pairing code may take the Mac 20 seconds. The page has to wait longer than that.
    const wait = AbortSignal.timeout, limits = [];
    AbortSignal.timeout = ms => { limits.push(ms); return wait.call(AbortSignal, 1); };
    try { await assert.rejects(api('phone-pair')); } finally { AbortSignal.timeout = wait; }
    assert(limits[0] > 20000, `gave up after ${limits[0]} ms`);
    clearTimeout(alive);
    assert.equal(words('timeout', 409), '模型响应超时。请重试。');

    const memory = new Map();
    let reloads = 0;
    globalThis.sessionStorage = {getItem: k => memory.get(k) ?? null, setItem: (k, v) => void memory.set(k, v)};
    globalThis.location = {reload: () => { reloads++; }};
    for (let i = 0; i < 3; i++) await refusal(403, {error: '请重新打开工作台'});
    assert.equal(reloads, 1, 'a restart reloads the page once, not in a loop');
    memory.clear();
    await refusal(403, {error: '这个来源不可用'});
    assert.equal(reloads, 1);

    // Someone is writing: take the new token along and reload only when that is done.
    let writing = true;
    const busy = transport('old', {held: () => writing});
    sent.length = 0;
    answer = (url, options) => {
      if (url === '/') return {ok: true, text: async () => '<meta name="token" content="new">'};
      return respond(...options.headers['X-ALuo'] === 'new' ? [200, {fine: true}] : [403, {error: '请重新打开工作台'}])();
    };
    assert.deepEqual(await busy('settings', {patch: {persona: '写了很久'}}), {fine: true});
    assert.deepEqual(sent.map(([url]) => url), ['/api/settings', '/', '/api/settings']);
    assert.equal(JSON.parse(sent.at(-1)[1].body).patch.persona, '写了很久');
    assert.equal(reloads, 1, 'nothing reloads while something is unsaved');
    // Several requests are on their way when the token changes. Each of them goes out again with the new one.
    const several = transport('old', {held: () => writing});
    assert.deepEqual(await Promise.all(['state', 'ws-state', 'forge-qq'].map(route => several(route))), Array(3).fill({fine: true}));
    assert.equal(reloads, 1);
    writing = false;
    await busy('state');
    assert.equal(reloads, 2, 'afterwards the page catches up');
    // The first setup restarts her twice in a row: the page goes on instead of waiting for its next reload.
    assert.deepEqual(await transport('old', {held: () => writing})('setup-state'), {fine: true});
    assert.equal(reloads, 2);
  } finally {
    globalThis.fetch = real;
    delete globalThis.sessionStorage;
    delete globalThis.location;
  }
});
globalThis.setTimeout = realTimeout;

// ---- ui-router -------------------------------------------------------------
await check('every address, old ones included', () => {
  const now = ['home', 'chat', 'chat/100200301', 'chat/100200301/m-1.2:3', 'private', 'private/a1b2', 'skills', 'skills/chat', 'skills/chat/' + 'a1'.repeat(12), 'skills/known', 'skills/more', 'her', 'settings',
    ...HER.map(([id]) => 'her/' + id), ...SETTINGS.map(([id]) => 'settings/' + id)];
  for (const hash of now) assert.equal(resolve(hash).hash, hash);
  const old = {
    connection: 'settings/model', supervision: 'settings/groups', persona: 'her/persona', memory: 'her/memory', emoji: 'her/emoji', browse: 'her/interests', library: 'her/interests',
    'library/emoji': 'her/emoji', grow: 'skills/more', 'chat/private': 'private', 'her/rhythm': 'her/voice', 'her/schedule': 'her/voice', 'settings/persona': 'her/persona', 'settings/moderation': 'settings/groups',
    'settings/service': 'settings/system', workshop: 'skills', 'workshop/active': 'skills/known', 'workshop/abilities': 'skills/known', 'workshop/tools': 'skills/known', 'workshop/history': 'skills/more',
    'workshop/self': 'skills/more', 'workshop/jobs': 'skills/known', 'workshop/faults': 'skills/known', 'workshop/grants': 'skills/more', 'workshop/overlay': 'her/persona', 'workshop/quota': 'settings/usage',
    'skills/active': 'skills/known', 'skills/grants': 'skills/more', 'skills/history': 'skills/more',
  };
  for (const [from, to] of Object.entries(old)) {
    const route = resolve(from);
    assert.equal(route.hash, to, from);
    assert.deepEqual([route.page, route.part], [to.split('/')[0], to.split('/')[1] || '']);
    for (const wide of [true, false]) assert.equal(settle(route, wide, '1').hash, to === 'her' ? 'her/persona' : to === 'skills' && wide ? 'skills/chat' : to);
  }
  assert.deepEqual(resolve('chat/100/m1'), {page: 'chat', part: '100', rest: 'm1', hash: 'chat/100/m1'});
});

await check('unknown and hostile addresses open the first page', () => {
  for (const hash of ['', '/', 'nothing', '__proto__', 'constructor', 'toString', 'hasOwnProperty', '__proto__/x', 'constructor/prototype', '%5F%5Fproto%5F%5F', '%', '%E0%A4%A', 'her/__proto__', 'her/constructor',
    'her/<script>', 'settings/toString', 'settings/usage/more', 'skills/x', 'skills/chat/x', 'skills/known/' + 'a1'.repeat(12), 'home/x', 'chat/abc', 'chat/' + '1'.repeat(21), 'chat/1/<img>', 'chat/1/a b', 'private/<img src=x>', 'private/a/b', 'javascript:alert(1)', 'https://evil.invalid']) {
    const route = resolve(hash);
    assert.deepEqual(route, {page: 'home', part: '', rest: '', hash: 'home'}, hash);
    assert.equal(title(route), '首页');
  }
});

await check('wide windows open the first page, phones show the list', () => {
  const at = (hash, wide, room = '100') => settle(resolve(hash), wide, room).hash;
  assert.deepEqual(['her', 'settings', 'chat', 'home', 'private', 'skills'].map(h => at(h, true)), ['her/persona', 'settings/chats', 'chat/100', 'home', 'private', 'skills/chat']);
  assert.deepEqual(['her', 'settings', 'chat', 'skills'].map(h => at(h, false)), ['her', 'settings', 'chat', 'skills']);
  assert.equal(at('chat', true, ''), 'chat');
  const last = {her: 'her/memory', settings: 'settings/usage'};
  assert.deepEqual(['her', 'settings', 'her/voice'].map(h => settle(resolve(h), true, '', last).hash), ['her/memory', 'settings/usage', 'her/voice'], 'back to the page read last');
  assert.equal(settle(resolve('her'), false, '', last).hash, 'her', 'a phone keeps its list');
  assert.equal(at('her/voice', true), 'her/voice');
  assert.deepEqual([...HER, ...SETTINGS].map(([id, name]) => [title(resolve((HER.some(x => x[0] === id) ? 'her/' : 'settings/') + id)), name]).filter(([a, b]) => a !== b), []);
  assert.deepEqual(['her', 'settings', 'chat', 'private', 'skills'].map(h => title(resolve(h))), ['角色', '设置', '聊天', '私聊', '能力']);
});

// ---- ui-status -------------------------------------------------------------
const calm = (more = {}) => ({now: NOW, connected: true, paused: false, wiring: 'ready', connection: 'connected', enabled: 2, schedulePhase: 'chat', phases: {chat: '闲聊', sleep: '睡觉'},
  settings: {timezone: ZONE, schedule: [['00:00', 'sleep'], ['08:00', 'wake'], ['19:00', 'chat']]}, rooms: [{room: '1', sent: 2, received: 1500}, {room: '2', sent: 1, received: 7}],
  usage: {calls: 5, daily_calls: 600, charged_tokens: 10, daily_tokens: 1000, quiet: false, resets_at: NOW + 3600}, modelLink: {available: true, selected: 'ready'}, ...more});

await check('the worst problem is said first and the others are not hidden', () => {
  assert.deepEqual(status(calm()), {tone: 'ok', mood: 'awake', head: '正在闲聊', line: '今天阅读了 1,507 条消息，发言 3 次。', short: '正在闲聊', also: []});
  const worst = {paused: true, connected: false, connection: 'reconnecting', modelLink: {available: false}, usage: {...calm().usage, calls: 600}, schedulePhase: 'sleep'};
  const heads = ['已暂停发言', 'QQ 连接已断开', '模型未连接', '今日额度已用完'];
  assert.deepEqual([status(calm(worst)).head, ...status(calm(worst)).also], heads);
  const order = ['paused', 'connected', 'modelLink', 'usage'];
  order.forEach((key, i) => {
    const left = Object.fromEntries(Object.entries(worst).filter(([k]) => order.indexOf(k) >= i || !order.includes(k)));
    assert.equal(status(calm(left)).head, heads[i]);
    assert.equal(status(calm(left)).mood, i ? 'asleep' : 'paused');
  });
  assert.equal(status(calm(worst)).tone, 'warn');
  assert.equal(status(calm({connected: false, connection: 'identity_mismatch'})).line, '当前登录的 QQ 号与设置不符。');
  assert.equal(status(calm({connected: false, wiring: 'missing'})).head, '未连接 QQ');
  assert.deepEqual([status(calm({connection: 'clock_wrong'})).head, status(calm({connection: 'clock_wrong'})).tone], ['电脑时间不准', 'bad']);
  assert.equal(status(calm({modelLink: {available: true, selected: 'blocked'}})).head, '模型未授权');
  assert.deepEqual(status(calm({rooms: [{room: '1', error: 'x'}]})).head, '部分群消息处理失败');
  assert.equal(status(calm({alarm: ['album', 'constructor']})).head, '表情库未启动');
});

await check('quota, sleep and quiet groups', () => {
  const usage = more => status(calm({usage: {...calm().usage, ...more}}));
  for (const over of [{calls: 600}, {charged_tokens: 1000}, {calls: 700, quiet: true}]) assert.equal(usage(over).head, '今日额度已用完');
  has(usage({calls: 600}).line, '07:13');
  assert.equal(usage({quiet: true}).head, '今日额度即将用完');
  assert.equal(usage({quiet: true}).tone, 'warn');
  assert.equal(usage({daily_calls: 0}).head, '每日额度为 0');
  assert.equal(status(calm({usage: undefined})).tone, 'ok');
  const night = status(calm({schedulePhase: 'sleep', now: Date.UTC(2023, 10, 14, 18) / 1000}));
  assert.deepEqual([night.head, night.mood, night.tone], ['她睡着了', 'asleep', 'ok']);
  has(night.line, '08:00 起床', '私聊照常回');
  assert.equal(wakesAt(calm({now: Date.UTC(2023, 10, 14, 15) / 1000, settings: {timezone: ZONE, schedule: [['00:00', 'chat'], ['07:30', 'wake'], ['22:00', 'sleep']]}})), '00:00');
  assert.equal(wakesAt({settings: {}}), '');
  assert.equal(wakesAt(calm({settings: {timezone: ZONE, schedule: [['00:00', 'sleep']]}})), '');
  const resting = {fatigue: {on: true, value: 81, resting: true, until: Date.UTC(2023, 10, 14, 14) / 1000}}, rest = status(calm(resting));
  assert.deepEqual([rest.head, rest.tone, rest.mood], ['聊累了，歇会儿', 'ok', 'awake']);
  has(rest.line, '22:00 左右回来');
  assert.equal(look(calm(resting)), 'rest');
  assert.equal(status(calm({...resting, schedulePhase: 'sleep'})).head, '她睡着了');
  assert.equal(look(calm({...resting, schedulePhase: 'sleep'})), 'asleep');
  assert.equal(status(calm({...resting, connected: false})).tone, 'bad');
  const none = status(calm({enabled: 0}));
  assert.deepEqual([none.head, none.tone], ['所有群聊均已暂停', 'warn']);
  assert.equal(status(calm({enabled: 0, paused: true})).head, '已暂停发言');
  assert.equal(status(calm({rooms: []})).head, '暂无群聊');
  assert.deepEqual([phaseText({schedulePhase: 'sleep'}), phaseText({schedulePhase: 'wake'}), phaseText({})], ['睡着了', '刚醒', '醒着']);
  assert.deepEqual([why('transport'), why('对方撤回了'), why('raw_code_9'), why()], ['未连接 QQ', '对方撤回了', '未记录原因', '未记录原因']);
});

await check('she looks the way she is', () => {
  const at = more => look(calm(more));
  assert.equal(at(), '');
  const angry = {feeling: {kind: 'angry', mood: 'low'}}, asleep = {schedulePhase: 'sleep'}, paused = {paused: true};
  const [stopped, sleeping, cross] = [at(paused), at(asleep), at(angry)];
  assert.equal(new Set(['', stopped, sleeping, cross]).size, 4, 'each of these has its own picture');
  assert.equal(at({...paused, connected: false, ...asleep, ...angry}), stopped);
  assert.equal(at({...asleep, ...angry}), sleeping);
  for (const trouble of [{connected: false}, {modelLink: {available: false}}, {usage: {...calm().usage, calls: 600}}]) assert(!['', cross, sleeping].includes(at({...trouble, ...angry, ...asleep})));
  assert.equal(portrait('her', ''), '/ui-her.webp');
  assert.deepEqual([4, 5, 8, 17, 20, 0].map(light), ['night', 'dawn', 'day', 'dusk', 'night', 'night']);
});

// ---- ui-todos --------------------------------------------------------------
const request = {id: 'fixture-request', title: '更新<示例>', action: 'set_group_card', scope: '示例<群>', scope_id: '100', notice: '会更改<群名>', write: true, params: {group: '$group', name: '名字<script>'}, at: NOW - 60, until: NOW + 600};
const route = {access: 'gated', granted: false, compiled: true, receipt: 'fixture-proof', scope: '仅示例范围', notice: '<风险>'};
const adapter = {kind: 'adapter', action: 'read', title: '读取', key: 'read', id: 'a', route, version: 1};
const driver = {...adapter, kind: 'driver', key: 'other', id: 'b', title: '另一范围'};
const protocol = {...driver, id: 'c', kind: 'protocol', version: 2, candidate: true, route: {...route, once: true, targets: [{label: '示例甲', token: 'fixture-a'}, {label: '示例乙', token: 'fixture-b'}]}};
const pending = tools => ({enabled: true, tools, extension: {pending: tools.map(({action, id, kind}) => ({action, ...(kind === 'adapter' ? {} : {id})}))}});
function deciding(state = {}, ws = null, reply = () => ({})) {
  const made = store(reply, {rooms: [{room: '100', alias: '示例群'}], ...state});
  made.app.ws = ws;
  made.app.route = resolve('home');
  made.app.refresh = made.app.workshop = async () => {};
  /** Presses a button on the card as it was drawn. wide: the tick box; target: the chosen group. */
  made.press = (key, allow, {wide = false, target} = {}) => {
    if (wide) todos.wide(made.app, {dataset: {arg: key}, checked: true});
    const box = {querySelector: s => s === '[data-target]' && target !== undefined ? {value: String(target)} : null};
    return todos.answer(made.app, {dataset: {arg: key}, closest: () => box}, allow);
  };
  return made;
}
const asking = (...requests) => ({forge: {qq: {requests}}});

await check('a permission is answered with its own id, and widened only when asked', async () => {
  const {app, calls, press} = deciding(asking(request));
  const [item] = todos(app), card = String(todoList(app));
  has(card, '更新&lt;示例&gt;', '示例群', '会更改&lt;群名&gt;', '本群', '名字&lt;script&gt;', '其他人可以看到', 'data-change="todo-wide"', '始终允许', '拒绝');
  lacks(card, request.id, '<script>', ' disabled');
  await press(item.key, true);
  await press(item.key, true); // The next read may still show it. One answer is enough.
  for (const [allow, how] of [[true, {wide: true}], [false, {wide: true}]]) {
    const next = deciding(asking(request));
    await next.press(item.key, allow, how);
    calls.push(...next.calls);
  }
  assert.deepEqual(calls, [['forge-qq-confirm', {room: '100', id: request.id, allow: true}], ['forge-qq-confirm', {room: '100', id: request.id, allow: true, scope: 'all'}], ['forge-qq-confirm', {room: '100', id: request.id, allow: false}]]);
  const everywhere = String(todoList(deciding(asking({...request, write: false, scope_id: 'all', params: {}})).app));
  has(everywhere, '所有群聊和私聊', '仅读取信息');
  lacks(everywhere, 'todo-wide', '其他人可以看到');
  assert.equal(todos(deciding(asking({...request, until: NOW})).app).length, 0, 'an expired request is gone');
  assert.equal(todos(deciding().app).length, 0);
});

await check('what she asks for is shown as it is', () => {
  // Even when it happens to be a word the language knows.
  has(todoList(deciding(asking({...request, params: {name: 'constructor', card: 'toString', more: {a: 1}}})).app), '<dd>constructor</dd>', '<dd>toString</dd>', '<dd>{&quot;a&quot;:1}</dd>');
});

await check('a withdrawn request is gone at once', () => {
  // The state is read more often than the skills, so the state decides.
  assert.equal(todos(deciding(asking(), {qq: {requests: [request]}}).app).length, 0, 'a withdrawn request is still shown');
});

await check('an incomplete request cannot be allowed, only refused', async () => {
  for (const bad of [{notice: ''}, {notice: ' '}, {notice: undefined}, {params: null}, {params: []}, {write: 1}, {write: undefined}, {scope: ''}, {action: ''}, {title: ''}, {title: 5}, {id: ''}]) {
    const {app, calls, press} = deciding(asking({...request, ...bad})), [item] = todos(app), name = JSON.stringify(bad);
    assert(!item.ready, name);
    assert.match(String(todoList(app)), /data-do="todo-yes"[^>]* disabled/, name);
    has(todoList(app), '信息不完整');
    await press(item.key, true);
    assert.equal(calls.length, 0, name);
    assert.match(app.note(item.key).error, /不完整/);
    await press(item.key, false);
    assert.equal(calls[0][1].allow, false);
  }
});

await check('an answer reaches only the request that was on screen', async () => {
  const key = r => todos(deciding(asking(r)).app)[0]?.key;
  assert.equal(key(request), key(structuredClone(request)));
  for (const change of [{scope: '别的范围'}, {scope_id: 'all'}, {action: 'other'}, {params: {name: '变更'}}, {notice: '变更'}, {title: '变更'}, {id: 'other'}, {write: false}]) {
    const next = {...request, ...change};
    assert.notEqual(key(next), key(request), JSON.stringify(change));
    for (const allow of [true, false]) {
      const {app, calls, press} = deciding(asking(next));
      await press(key(request), allow);
      assert.equal(calls.length, 0);
      assert.match(app.note(key(request)).error, /已更改/);
    }
  }
  const {held, reply} = gate(), {app, calls, press} = deciding(asking(request), null, reply);
  const first = press(key(request), true), again = press(key(request), false);
  await settled();
  assert.equal(calls.length, 1, 'a second press waits for the first');
  assert.equal((String(todoList(app)).match(/ disabled/g) || []).length, 3, 'both buttons and the tick box wait');
  await held.shift()({});
  await Promise.all([first, again]);
});

await check('new abilities: exact version, scope and one group at a time', async () => {
  const {app, calls, press} = deciding({forge: pending([adapter, driver, protocol])});
  const list = todos(app), card = String(todoList(app));
  assert.equal(list.length, 3);
  has(card, '&lt;风险&gt;', '示例乙', '10 分钟内有效', '将替换当前版本', '允许一次');
  lacks(card, 'fixture-', '<风险>');
  assert.deepEqual(list.map(t => Boolean(t.no)), [false, false, true]);
  await press(list[0].key, true);
  await press(list[1].key, true);
  assert.deepEqual(calls.splice(0).map(c => c[1]), [{room: '100', action: 'read', enabled: true, receipt: 'fixture-proof'}, {room: '100', action: 'read', enabled: true, receipt: 'fixture-proof', parent: 'b'}]);
  await press(list[2].key, true, {target: -1});
  assert.equal(calls.length, 0);
  assert.match(app.note(list[2].key).error, /请选择群聊/);
  await press(list[2].key, true, {target: 1});
  const other = deciding({forge: pending([adapter, driver, protocol])});
  other.app.confirm = async () => false;
  await other.press(list[2].key, false);
  assert.equal(other.calls.length, 0, 'a new version is only thrown away after a yes');
  other.app.confirm = async () => true;
  await other.press(list[2].key, false);
  calls.push(...other.calls);
  assert.deepEqual(calls.splice(0), [['forge-grant', {room: '100', action: 'read', enabled: true, receipt: 'fixture-proof', parent: 'c', target: 'fixture-b'}], ['forge-revert', {room: '100', key: 'other', version: 2}]]);

  const single = deciding({forge: pending([{...protocol, route: {...protocol.route, targets: protocol.route.targets.slice(0, 1)}}])});
  await single.press(todos(single.app)[0].key, true);
  assert.equal(single.calls[0][1].target, 'fixture-a');
  for (const change of [{receipt: 'changed'}, {scope: '别的群'}, {notice: 'different'}, {targets: []}, {granted: true}]) {
    const fresh = deciding({forge: pending([adapter, driver, {...protocol, route: {...protocol.route, ...change}}])});
    await fresh.press(list[2].key, true, {target: 0});
    assert.equal(fresh.calls.length, 0, JSON.stringify(change));
  }
  for (const bad of [{receipt: ''}, {scope: ''}, {notice: ''}, {granted: true}, {compiled: false}, {access: 'open'}]) {
    const {app: a, calls: c, press: p} = deciding({forge: pending([{...adapter, route: {...route, ...bad}}])}), [item] = todos(a);
    assert(!item.ready, JSON.stringify(bad));
    await p(item.key, true);
    assert.equal(c.length, 0);
  }
  assert.equal(todos(deciding({forge: {...pending([adapter]), enabled: false}}).app)[0].ready, false);
  assert.equal(todos(deciding({forge: pending([{...protocol, route: {...protocol.route, targets: []}}])}).app)[0].ready, false);
});

await check('approval carries the digest of the displayed patch', async () => {
  const patch = {id: 'p1', digest: 'a'.repeat(64), diff: '+hello'};
  const {app, calls, press} = deciding({}, {updates: {available: true, pending: [patch]}});
  await press(todos(app)[0].key, true);
  assert.equal(calls[0][1].digest, patch.digest);
});

await check('updates to herself and repairs she gave up on', async () => {
  const patchOf = more => ({id: 'patch-1', reason: '调整<日期>', at: NOW - 60, files: [{path: 'web/app.js', added: 1, removed: 2, protected: true}], ...more});
  const ws = {updates: {available: true, pending: [patchOf()], patches: [{id: 'patch-1', state: 'waiting_owner'}, {id: 'patch-2', state: 'ready', reason: '已修复'}, {id: 'patch-3', state: 'ready', busy: true}]},
    needs_human: [{signature: 'sig-1', tool: '日历<导入>', needs_human: '请核对日期。', attempts: 3, updated_at: NOW - 60}, {tool: '没有编号'}]};
  const {app, calls, press} = deciding({}, ws, () => ({})), list = todos(app), card = String(todoList(app));
  assert.deepEqual(list.map(t => t.yes), ['批准并测试', '再试一次'], 'a tested update installs itself');
  has(card, '调整&lt;日期&gt;', '日历&lt;导入&gt;', '受保护的文件');
  for (const [i, allow] of [[0, true], [0, false], [1, true], [1, false]]) await press(list[i].key, allow);
  assert.deepEqual(calls.map(([r, {room, ...body}]) => [r, body]), [['ws-update-approve', {patch_id: 'patch-1', allow: true}], ['ws-update-approve', {patch_id: 'patch-1', allow: false}],
    ['ws-repair', {signature: 'sig-1', op: 'retry'}], ['ws-repair', {signature: 'sig-1', op: 'resolve'}]]);
  const changed = deciding({}, {...ws, updates: {...ws.updates, pending: [patchOf({files: []})]}});
  assert.notEqual(todos(changed.app)[0].key, list[0].key);
  assert.equal(todos(deciding({}, {updates: {available: false, pending: [patchOf()]}}).app).length, 0);
});

await check('messages that did not go out', async () => {
  const failed = {room: '100', ts: NOW - 100, status: 'failed', reason: 'transport'};
  const items = (...recent) => todos(deciding({recent}).app);
  const {app, calls, press} = deciding({recent: [failed, {...failed, ts: NOW - 200}]}), list = todos(app);
  assert.equal(list.length, 1, 'one line per group');
  has(todoList(app), '一条消息发送失败', '示例群', '未连接 QQ', '好');
  assert.equal(list[0].no, '');
  await press(list[0].key, true);
  assert.deepEqual(calls, [['failures-seen', {room: '100'}]]);
  assert.equal(items(failed, {...failed, ts: NOW - 50, status: 'sent'}).length, 0, 'a later success settles it');
  assert.equal(items(failed, {...failed, ts: NOW - 50, status: 'unknown'}).length, 1);
  assert.equal(items({...failed, status: 'unknown'}).length, 0);
  assert.equal(items({...failed, ts: NOW - 86400}).length, 0);
  assert.equal(items({...failed, room: 'elsewhere'}).length, 0);
  assert.equal(todos(deciding({current: {room: '100', deliveries: [{...failed, room: undefined}]}}).app).length, 1);
  assert.deepEqual(todos({S: null}), []);
});

// ---- ui-kit ----------------------------------------------------------------
await check('a face that did not load is not asked for again', () => {
  const src = '/media/' + 'a'.repeat(64);
  assert(String(picture(src, '小艾')).includes(src));
  lost.add(src);
  try { assert(!String(picture(src, '小艾')).includes('<img')); assert.equal(found(src), ''); } finally { lost.clear(); }
});

// ---- ui-glass --------------------------------------------------------------
await check('the rim of a pane bends inward, the middle stays still', () => {
  const [w, h, r, rim] = [60, 40, 12, 8], map = rimMap(w, h, r, rim), at = (x, y) => [...map.slice((y * w + x) * 4, (y * w + x) * 4 + 4)];
  assert.equal(map.length, w * h * 4);
  assert.deepEqual(at(30, 20), [128, 128, 128, 255]);
  const [left, right, top, bottom] = [at(0, 20), at(59, 20), at(30, 0), at(30, 39)];
  assert(left[0] > 190 && left[1] === 128, 'the left edge looks to the right');
  assert(right[0] < 65 && right[1] === 128);
  assert(top[1] > 190 && top[0] === 128);
  assert(bottom[1] < 65 && bottom[0] === 128);
  for (let x = 1; x < rim + 2; x++) assert(at(x, 20)[0] <= at(x - 1, 20)[0], 'weaker towards the middle');
  assert.deepEqual(at(rim, 20), [128, 128, 128, 255]);
  const corner = at(4, 4);
  assert(corner[0] > 128 && corner[0] === corner[1]);
  assert(map.every((value, i) => i % 4 !== 3 || value === 255));
});

// ---- 手机 -------------------------------------------------------------------
await check('a phone never sends a key, and goes back to pairing once it was removed', async () => {
  const real = globalThis.fetch, went = [];
  let sent = 0, status = 200;
  globalThis.fetch = async () => { sent++; return {ok: status < 400, status, json: async () => status < 400 ? {fine: true} : {error: '请重新配对'}}; };
  globalThis.location = {replace: to => went.push(to)};
  try {
    const phone = transport('t', {phone: true}), mac = transport('t');
    for (const [route, body] of [['authorize'], ['api-profile', {op: 'save'}], ['profile-models', {id: 'x'}], ['profile-test', {id: 'x'}], ['controls', {controls: {}, credentials: {openai: 'made-up-key'}}]]) {
      await assert.rejects(phone(route, body), {message: '请在电脑上完成此操作', status: 403});
      assert.equal(sent, 0, route + ' left the phone');
      await mac(route, body);
      assert.equal(sent, 1);
      sent = 0;
    }
    assert.deepEqual(await phone('controls', {controls: {retry: true}, credentials: {}}), {fine: true});
    status = 401;
    await assert.rejects(mac('state'));
    assert.deepEqual(went, []);
    await assert.rejects(phone('state'));
    assert.deepEqual(went, ['/pair']);
    globalThis.fetch = async () => ({ok: false, status, json: async () => ({error: '登录已过期，请重新登录。'})});
    await assert.rejects(transport('t', {held: () => true})('state'), {message: '登录已过期，请重新登录。'});
    assert.deepEqual(went, ['/pair'], 'unsaved text was thrown away');
    await assert.rejects(mac('state'));
    assert.deepEqual(went, ['/pair', '/']);
  } finally { globalThis.fetch = real; delete globalThis.location; }
});
await check('the code is drawn dark on white with room around it', async () => {
  const {drawn, remaining} = await import(new URL('../web/ui-phone.mjs', import.meta.url));
  const svg = String(drawn(['101', '010', '111']));
  has(svg, 'viewBox="0 0 11 11"', '<path fill="#fff" d="M0 0h11v11H0z"/>', '<path d="M4 4h1v1h-1zM6 4h1v1h-1zM5 5h1v1h-1zM4 6h3v1h-3z"/>');
  assert.deepEqual([300, 65.2, 59.4, 0.2, -3].map(remaining), ['5 分 00 秒', '1 分 06 秒', '1 分 00 秒', '1 秒', '0 秒']);
});
await check('群聊和私聊: groups wait for 保存, people change at once', async () => {
  const {default: page, changes} = await import(new URL('../web/ui-chats.mjs', import.meta.url));
  const answers = {groups: {max: 3, groups: [{id: '1', name: '甲<群>', members: 9, on: true}, {id: '2', name: '乙群', members: 0, on: true, gone: true}, {id: '3', name: '丙群', members: 5, on: false}]},
    friends: {others: true, partial: false, friends: [{id: 'a', name: '我', on: true, owner: true, tail: '0001'}, {id: 'b', name: '<b>坏</b>', nick: '原名', on: true, tail: '1234'}, {id: 'c', name: '丁', on: false, tail: '5678'}]}};
  const sent = [];
  let broken = '';
  const {app} = store(async (route, body) => {
    sent.push([route, body]);
    if (broken) throw Error(broken);
    if (route === 'chat-choices') return structuredClone(answers[body.kind]);
    if (route === 'chat-groups') return {restarting: true};
    if (route === 'chat-friend') { const out = structuredClone(answers.friends); if ('others' in body) out.others = body.others; else out.friends.find(f => f.id === body.id).on = body.on; return {...out, friends: out.friends.reverse()}; }
  }, calm());
  const body = () => String(page.view(app).body), tools = () => String(page.view(app).tools);
  app.ui = {}; app.confirm = async () => true;
  await page.enter(app);
  has(body(), '参与方式', 'data-do="chats-choose"');
  await page.actions['chats-choose'](app);
  has(body(), '已选择 2 个群聊', '甲&lt;群&gt;', '已退出该群');
  assert.equal(tools(), '', 'nothing to save yet');
  const flip = (name, arg, checked) => page.actions[name](app, {checked, dataset: {arg}});
  flip('chats-group', '3', true); flip('chats-group', '2', false);
  assert.deepEqual([changes(app.ui).added, changes(app.ui).removed].map(l => l.map(g => g.id)), [['3'], ['2']]);
  assert.equal(sent.length, 1, 'ticking saves nothing');
  has(tools(), 'chats-save');
  app.confirm = async () => false;
  await page.actions['chats-save'](app);
  assert.equal(sent.length, 1, '取消 saves nothing');
  app.confirm = async () => true;
  broken = '名单过期了，请重新打开再选';
  await page.actions['chats-save'](app);
  has(tools(), broken); assert(app.ui.pick.has('3'), 'the choice is still there after an error');
  broken = '';
  const later = globalThis.setTimeout; globalThis.setTimeout = (f, ms) => ms > 40000 ? 0 : later(f, ms);
  try { await page.actions['chats-save'](app); } finally { globalThis.setTimeout = later; }
  assert.deepEqual(sent.at(-1), ['chat-groups', {chosen: ['1', '3']}]);
  has(body(), '正在重新启动'); assert.equal(tools(), '');
  // The last group cannot go.
  app.ui = {}; await page.enter(app); await page.actions['chats-choose'](app); flip('chats-group', '1', false); flip('chats-group', '2', false);
  const before = sent.length;
  await page.actions['chats-save'](app);
  has(tools(), '至少选择一个群聊'); assert.equal(sent.length, before);

  app.ui = {}; await page.actions['chats-kind'](app, {value: 'friends'});
  has(body(), '主人', '&lt;b&gt;坏&lt;/b&gt;', '原名，尾号 1234');
  await flip('chats-friend', 'b', false);
  assert.deepEqual(sent.at(-1), ['chat-friend', {id: 'b', on: false}]);
  assert.deepEqual(app.ui.friends.friends.map(f => [f.id, f.on]), [['a', true], ['b', false], ['c', false]], 'nobody jumps');
  await flip('chats-others', undefined, false);
  has(body(), '仅回复下方已打开的人');
  // While one is being saved it shows the new state and keeps the keyboard; a second press waits.
  const slow = flip('chats-friend', 'c', true), row = () => body().split('data-arg="c"')[1].split('>')[0], asked = sent.length;
  has(row(), 'checked'); assert(!row().includes('disabled'));
  await flip('chats-friend', 'c', false);
  await slow;
  assert(asked <= sent.length); assert.deepEqual(sent.at(-1), ['chat-friend', {id: 'c', on: true}]);
  app.dm = null; answers.friends.accepting = false; await page.actions['chats-again'](app);
  has(body(), '私聊回复已关闭');
  // A search that is still on keeps its field, however short the list became.
  page.actions['chats-find'](app, {value: '没有联系人详情'});
  has(body(), 'chats-find', '没有结果');
  app.ui = {}; app.route = {rest: 'friends'}; await page.enter(app);
  has(body(), '主人'); app.route = {rest: ''};
  // A group that left the list leaves the choice too.
  app.ui = {}; await page.enter(app); await page.actions['chats-choose'](app); flip('chats-group', '3', true);
  page.actions['chats-chosen'](app); has(body(), '参与方式'); has(tools(), 'chats-save');
  assert(page.unsaved(app), 'the choice waits for 保存 beside the other list too');
  const all = answers.groups.groups; answers.groups.groups = all.slice(0, 2); await page.actions['chats-again'](app);
  assert.deepEqual([...app.ui.pick], ['1', '2']); assert(!page.unsaved(app)); answers.groups.groups = all;
  // An older answer never replaces a newer one.
  app.ui = {choosing: true}; const first = page.enter(app); answers.groups.groups = all.slice(0, 1); await page.enter(app); await first;
  assert.equal(app.ui.groups.groups.length, 1); answers.groups.groups = all;
  broken = '未连接 QQ，无法载入列表';
  app.ui = {choosing: true}; await page.enter(app);
  has(body(), '无法载入列表', broken, '重试');
});
await check('手机: every state has its own words, and a phone sees only itself', async () => {
  const {default: page} = await import(new URL('../web/ui-phone.mjs', import.meta.url));
  const show = (phone, more = {}) => { const {app} = store(undefined, calm()); app.ui = {phone, ...more}; return String(page.view(app).body); };
  const base = {viewer: 'mac', on: true, state: 'open', address: 'http://192.168.0.2:18768', limit: 10, phones: [], pairing: null};
  const one = {id: 'a1', name: '安卓<手机>', added: NOW - 86400, seen: NOW - 60, stale: false};
  has(show({...base, on: false, state: 'off', address: ''}), '手机访问已关闭');
  assert(!show({...base, on: false, state: 'off'}).includes('phone-pair'), 'no code while it is off');
  has(show(base), '等待手机配对', '显示配对码');
  has(show({...base, phones: [one, {...one, id: 'a2', stale: true}]}), '1 台手机已配对', 'http://192.168.0.2:18768', '安卓&lt;手机&gt;', '要重新扫码', 'data-arg="a2"');
  has(show({...base, state: 'away', address: ''}), 'Wi-Fi 已更改', '在此 Wi-Fi 下打开');
  has(show({...base, state: 'offline', address: ''}), '未连接 Wi-Fi');
  has(show({...base, state: 'busy', address: ''}), '暂时无法打开');
  const windows = {...base, desktop: 'Windows'};
  has(show({...windows, state: 'public', address: ''}), '当前 Wi-Fi 是公用网络', '设为专用网络', '防火墙');
  has(show({...windows, state: 'unknown', address: ''}), '无法识别当前 Wi-Fi');
  has(show({...windows, reached: false}), '等待手机配对', '允许应用通过防火墙', '管理员权限');
  assert(!show({...windows, reached: true}).includes('防火墙'), 'a phone came in, so the firewall lets it');
  assert(!show(base).includes('防火墙'), 'nothing about Windows on a Mac');
  const pairing = {expires: Date.now() / 1000 + 200, url: 'http://192.168.0.2:18768/pair#long-secret', code: '204816', codeDead: false, qr: ['10', '01']};
  const open = show({...base, pairing});
  has(open, 'class="qr"', '204 816', 'http://192.168.0.2:18768');
  assert(!open.includes('long-secret'), 'the secret is only in the picture');
  assert(!show({...base, pairing: {...pairing, codeDead: true}}).includes('204 816'));
  has(show({...base, pairing: {...pairing, qr: []}}), '204 816', '输入以下配对码');
  has(show({...base, pairing: {...pairing, expires: Date.now() / 1000 - 1}}), '配对码已过期', '更新配对码');
  const here = show({viewer: 'phone', name: 'iPhone', added: NOW - 7200, address: base.address});
  has(here, '此手机已连接', '断开');
  assert(!/phone-remove|phone-pair|phone-on/.test(here));

  // What is said about a phone goes when the phone goes, whoever removed it.
  const {app} = store(() => ({...base}));
  app.ui = {phone: {...base, phones: [one]}, joined: 'iPhone'};
  app.notes.set('phone-pair', {error: '最多配对 10 台，请先移除一台'});
  page.enter(app);
  await settled();
  assert.equal(app.ui.joined, '');
  assert.equal(app.notes.has('phone-pair'), false);
  // Coming back to a code still on screen starts its countdown again, once.
  const again = store(() => ({...base, pairing: {...pairing, expires: Date.now() / 1000 + 200}})).app;
  again.ui = {};
  const counting = [], before = globalThis.setTimeout;
  try {
    globalThis.setTimeout = (fn, ms, ...more) => ms === 1000 ? counting.push(fn) : before(fn, ms, ...more);
    page.enter(again);
    await settled();
    page.tick(again, 2);
    await settled();
  } finally { globalThis.setTimeout = before; }
  assert.equal(counting.length, 1);
  // Nobody is connected while the Mac is on another Wi-Fi, so switching off warns about nobody.
  let asked = 0;
  const off = store(() => ({...base, on: false, state: 'off', phones: [one]})).app;
  Object.assign(off, {ui: {phone: {...base, state: 'away', phones: [one]}}, confirm: async () => { asked++; return true; }});
  await page.actions['phone-on'](off, {checked: false});
  assert.equal(asked, 0);
});
await check('on a phone, keys and her own code are left to the Mac', async () => {
  const {default: model} = await import(new URL('../web/ui-model.mjs', import.meta.url));
  const {works} = await import(new URL('../web/ui-skill-logic.mjs', import.meta.url)), {work} = await import(new URL('../web/ui-skill-work.mjs', import.meta.url));
  const ws = {updates: {available: true, pending: [{id: 'patch-1', state: 'waiting_owner', reason: '已修复', files: []}, {id: 'patch-2', state: 'waiting_owner', reason: '已修复', files: []}], patches: []}};
  for (const phone of [false, true]) {
    const {app} = store(undefined, calm({modelLink: {available: true, authorized: false, selected: 'blocked'}, providers: {}, apiProfiles: [{id: 'own', name: '自己的', base: 'https://api.example.com/v1', format: 'openai', style: 'chat', model: 'demo', configured: false}]}));
    Object.assign(app, {phone, ws});
    app.S.controls = {...app.S.controls, route: 'auto', channelModel: 'gpt-demo', apiModel: 'gpt-demo', apiProvider: 'openai', apiProfile: '', apiProfiles: []};
    const text = String(model.view(app).body), cards = todoList(app).join('');
    for (const step of ['authorize', 'official', 'profile', 'profile-test']) assert.equal(text.includes(`data-do="${step}"`), !phone, `${step} ${phone}`);
    assert.equal((cards.match(/data-do="todo-yes"/g) || []).length, phone ? 0 : 2);
    assert.equal((cards.match(/请在电脑上批准/g) || []).length, phone ? 2 : 0);
    has(cards, 'data-do="todo-no"');
    let opened = 0;
    Object.assign(app, {open: () => { opened++; }, confirm: async () => false});
    await model.actions.pay(app, {value: 'own'});
    assert.equal(opened, phone ? 0 : 1, 'no key form on a phone');
    for (const state of ['', 'aborted', 'tests_failed']) {
      app.ws = {jobs: [{id: 'j1', state: 'done', goal: '修一下', updated_at: NOW, created_at: NOW, steps: []}], updates: {available: true, pending: [], patches: [{id: 'p1', job: 'j1', state, reason: '已修复', files: [], at: NOW}]}};
      const {open, past} = works(app), row = [...open, ...past][0];
      app.ui = {work: new Set([row.key])};
      assert(!/data-do="(?:redo|todo-yes)"/.test(String(work(app, row))), `${state} ${phone}: nothing is installed from a row`);
    }
  }
});

// ---- the files -------------------------------------------------------------
const WEB = new URL('../web/', import.meta.url), read = name => readFileSync(new URL(name, WEB), 'utf8');
const modules = readdirSync(WEB).filter(n => /^ui-.*\.mjs$/.test(n)), served = ['index.html', 'app.js', 'style.css', 'sea.svg', ...readdirSync(WEB).filter(n => /^ui-.*\.(mjs|css)$/.test(n))];
/** What ui-main.mjs loads for each address. */
const pages = ['home', 'chat', 'private', 'skills', 'index', ...HER.map(([id]) => id), ...SETTINGS.map(([id]) => id)];

await check('the glass keeps to what Safari can draw', () => {
  // WebKit drops the whole blur when one filter names two of them, so the bending version is for browsers that can bend.
  for (const name of readdirSync(WEB).filter(n => n.endsWith('.css'))) {
    const css = read(name).replace(/\/\*[\s\S]*?\*\//g, '');
    for (const [, where, body] of css.matchAll(/([^{}]*)\{([^{}]*)\}/g)) for (const [, filter] of body.matchAll(/backdrop-filter:([^;]*)/g))
      if ((filter.match(/blur\(/g) || []).length > 1 || filter.includes('--lens')) assert(where.includes('[data-bends]'), `${name}: ${where.trim()} {${filter}}`);
  }
});
await check('every module loads without a page', async () => {
  assert.equal(typeof document, 'undefined');
  for (const name of modules) {
    assert.match(name, /^ui-[a-z0-9-]+\.mjs$/, 'the service only sends names like this');
    await import(new URL(name, WEB)).catch(error => { throw Error(`${name}: ${error.message}`); });
  }
  const {start} = await import(new URL('ui-main.mjs', WEB)), {nav} = await import(new URL('ui-nav.mjs', WEB));
  assert.equal(typeof start, 'function');
  const app = store(undefined, {...calm(), rooms: [{room: '2', alias: '<乙>', mode: 'mute'}, {room: '1', alias: '甲', mode: 'auto'}], ...asking(request)}).app;
  app.route = resolve('chat/2');
  const menu = String(nav(app));
  assert.equal((menu.match(/aria-current="page"/g) || []).length, 1);
  assert(menu.indexOf('甲') < menu.indexOf('&lt;乙&gt;'), 'groups keep their order');
  has(menu, '<em>1</em>', 'href="#home"', 'href="#chat"', 'href="#her"', 'href="#skills"', 'href="#settings"', 'href="#private"');
});

await check('every page exists', async () => {
  for (const page of pages) {
    const name = `ui-${page}.mjs`;
    assert(modules.includes(name), name + ' is missing');
    const {default: view} = await import(new URL(name, WEB));
    assert.equal(typeof view?.view, 'function', name + ' has no view');
    for (const [action, run] of Object.entries(view.actions || {})) assert.equal(typeof run, 'function', `${name} ${action}`);
  }
});

await check('every page draws full, busy, empty and failing data', async () => {
  const {createApi} = await import(new URL('./fixtures/ui-preview.mjs', import.meta.url));
  const fixture = name => JSON.parse(readFileSync(new URL(`./fixtures/${name}.json`, import.meta.url), 'utf8'));
  const full = () => fixture('ui_state'), live = () => {
    const data = full(), more = fixture('ui_live');
    for (const [key, value] of Object.entries(more.state)) data[key] = value && typeof value === 'object' && !Array.isArray(value) ? {...data[key], ...value} : value;
    return Object.assign(data, {responses: {...data.responses, ...more.responses}});
  };
  const empty = () => { const data = full(); return Object.assign(data, {rooms: [], recent: [], current: null, groups: 0, enabled: 0, responses: {...data.responses, inbox: {...data.responses.inbox, contacts: []}}}); };
  const wrong = [];
  async function draw(page, label, data, broken) {
    const service = createApi(data), {default: view} = await import(new URL(`ui-${page}.mjs`, WEB));
    const app = createApp({api: (route, body) => broken && route !== 'state' ? Promise.reject(Error('无法载入')) : service(route, body)});
    const section = HER.some(([id]) => id === page) ? 'her/' : SETTINGS.some(([id]) => id === page) ? 'settings/' : '';
    Object.assign(app, {look: '', open() {}, close() {}, go() {}, confirm: async () => false});
    await app.refresh();
    app.route = settle(resolve(page === 'index' ? 'her' : section + page), page !== 'index', app.room);
    const look = when => {
      const {title: name = '', sub = '', tools = '', bar = '', list = '', body, side = ''} = view.view(app), text = [name, sub, tools, bar, list, body, side].join(' ');
      assert(String(body ?? ''), 'nothing in the page');
      const odd = text.match(/.{0,60}(?:\bundefined\b|\[object |\bNaN\b|\bnull\b|\[native code\]|Invalid Date).{0,40}/);
      if (odd) throw Error(`${when}: ${odd[0]}`);
    };
    look('while loading');
    view.enter?.(app, app.route);
    await app.workshop();
    await new Promise(r => setTimeout(r, 700));
    look('when read');
  }
  globalThis.window = {};
  globalThis.location = {origin: 'http://127.0.0.1:18765'};
  try {
    const jobs = pages.filter(p => modules.includes(`ui-${p}.mjs`)).flatMap(p => [[p, 'full', full()], [p, 'busy', live()], [p, 'empty', empty()], [p, 'failing', live(), true]]);
    await Promise.all(jobs.map(([page, label, data, broken]) => draw(page, label, data, broken).catch(error => wrong.push(`ui-${page}.mjs, ${label}: ${error.stack.split('\n').slice(0, 2).join(' ')}`))));
  } finally { delete globalThis.window; delete globalThis.location; }
  assert(!wrong.length, wrong.join('\n'));
});

// ---- pages that wait for an answer -----------------------------------------
const el = arg => ({dataset: {arg: String(arg)}});
/** A page's own app with a stand-in for its sheet. The service answers when told to. */
function waiting(state) {
  const {held, reply} = gate(), {app, calls} = store(reply, state);
  app.open = (view, {closed} = {}) => { app.sheet = {view, closed}; };
  app.close = only => { if (only && only !== app.sheet) return; const last = app.sheet; app.sheet = null; last?.closed?.(); };
  return {app, calls, held, sheet: () => app.sheet ? String(app.sheet.view()) : ''};
}
const load = async name => (await import(new URL(`ui-${name}.mjs`, WEB))).default;

await check('a feed is added or removed once, and the right one', async () => {
  const {actions, view} = await load('interests'), feed = host => ({url: `https://${host}.example.com/rss`, tags: []}), [a, b, c] = ['a', 'b', 'c'].map(feed);
  const form = ({url}) => ({elements: {url: {value: url}, tags: {value: ''}}});
  const open = (at, now = [a, b, c]) => {
    const all = waiting({settings: {timezone: ZONE, sources: [a, b, c]}, controls: {}});
    actions.feed(all.app, el(at));
    all.app.S.settings.sources = now;
    return all;
  };
  for (const [at, name, given, expected] of [[-1, 'feed-save', form(feed('d')), [a, b, c, feed('d')]], [1, 'feed-drop', undefined, [a, c]]]) {
    const {app, calls, held, sheet} = open(at), first = actions[name](app, given);
    await settled();
    assert.equal((sheet().match(/<button[^>]* disabled/g) || []).length, at < 0 ? 1 : 2, name + ' can be pressed again');
    actions[name](app, given);
    await settled();
    lacks(sheet(), 'role="alert"');
    await held.shift()({});
    await first;
    await settled();
    assert.deepEqual(calls.map(([, body]) => body.patch), [{sources: expected}], name);
    assert.equal(app.sheet, null);
  }
  // Another device changed the list while the sheet was open.
  for (const [now, name, given, expected] of [[[b, c], 'feed-drop', undefined, [c]], [[b, c], 'feed-save', form(feed('e')), [feed('e'), c]], [[a, c], 'feed-drop'], [[a, c], 'feed-save', form(feed('e'))]]) {
    const {app, calls, sheet} = open(1, now);
    actions[name](app, given);
    await settled();
    assert.deepEqual(calls.map(([, body]) => body.patch.sources), expected ? [expected] : [], name);
    if (!expected) has(sheet(), '此项已更改，请重新打开。');
  }
  const {app, held} = open(0), late = actions['feed-save'](app, form(feed('d')));
  await settled();
  app.close();
  actions.feed(app, el(1));
  const next = app.sheet;
  await held.shift()({});
  await late;
  assert.equal(app.sheet, next, 'a save that ends late closed the next sheet');
  has(view(app).body, '每个订阅约每两小时更新一次');
});

await check('a feed is found again when the service stored its address in another form', async () => {
  const {actions} = await load('interests'), {app, calls, sheet} = waiting({settings: {timezone: ZONE, sources: [{url: 'https://Blog.Example.com', tags: []}]}, controls: {}});
  actions.feed(app, el(0));
  app.S.settings.sources = [{url: 'https://a.example.com/', tags: []}, {url: 'https://blog.example.com/', tags: []}]; // what the next poll brings
  actions['feed-drop'](app);
  await settled();
  lacks(sheet(), 'role="alert"');
  assert.deepEqual(calls.map(([, body]) => body.patch), [{sources: [{url: 'https://a.example.com/', tags: []}]}]);
});

await check('a feed that is refused after its sheet was closed is still reported, beside the list and not in another sheet', async () => {
  const {actions, view} = await load('interests'), form = {elements: {url: {value: 'https://b.example.com/rss'}, tags: {value: ''}}}, words = '无法使用此地址';
  const list = app => String(view(app).body);
  for (const next of [false, true]) {
    const {app, held, sheet} = waiting({settings: {timezone: ZONE, sources: [{url: 'https://a.example.com/rss', tags: []}]}, controls: {}});
    actions.feed(app, el(0));
    const late = actions['feed-save'](app, form);
    await settled();
    app.close();
    if (next) actions.feed(app, el(0));
    await held.shift().fail(Error('请检查作息时间和公开源。源地址须为不含查询参数的 HTTPS 网址。'));
    await late;
    if (next) { lacks(sheet(), words); lacks(list(app), words); app.close(); }
    has(list(app), words);
  }
  // While its own sheet is open the sheet says it, and closing that sheet settles it.
  const {app, held, sheet} = waiting({settings: {timezone: ZONE, sources: []}, controls: {}});
  actions.feed(app, el(-1));
  const saving = actions['feed-save'](app, form);
  await settled();
  await held.shift().fail(Error('请检查作息时间和公开源。源地址须为不含查询参数的 HTTPS 网址。'));
  await saving;
  has(sheet(), words);
  lacks(list(app), words);
  app.close();
  lacks(list(app), words);
});

await check('a zone that is saved late closes only its own sheet', async () => {
  const {actions} = await load('voice'), {app, held} = waiting({zones: [ZONE, 'Europe/London']});
  actions.city(app);
  const saving = actions['city-pick'](app, el('Europe/London'));
  await settled();
  const next = app.sheet = {view: () => 'next'};
  await held.shift()({});
  await saving;
  assert.equal(app.sheet, next);
});

await check('the only saved time of her day cannot be removed beside a new, empty one', async () => {
  const {actions, view} = await load('voice'), {app, calls} = waiting({phases: {free: '休息', sleep: '睡眠'}, schedulePhase: 'free', settings: {timezone: ZONE, schedule: [['08:00', 'free']]}, defaults: {schedule: [['08:00', 'free']]}});
  const drops = () => [...String(view(app).body).matchAll(/<button[^>]*data-do="slot-drop"[^>]*>/g)].map(([tag]) => tag);
  drops();
  actions['slot-add'](app);
  const [saved, fresh] = drops();
  assert(/ disabled/.test(saved) && saved.includes('至少保留一个时段') && !/ disabled/.test(fresh), saved + fresh);
  const [first, second] = app.ui.rows.map(r => r.id);
  actions['slot-drop'](app, el(first));
  await settled();
  assert.deepEqual([calls, app.ui.rows.map(r => r.id)], [[], [first, second]]);
  actions['slot-drop'](app, el(second));
  assert.deepEqual([calls, app.ui.rows.map(r => r.id)], [[], [first]]);
});

await check('the frozen preview uses the same recent turns', async () => {
  const {previewApi, spoken} = await import(new URL('ui-home.mjs', WEB));
  const lines = [{mid: 'trigger', side: 'human', body: '你好', ts: 1}, {mid: 'out', side: 'self', body: '回应', cause: 'trigger', ts: 2}];
  const service = Object.assign(async (route, body) => {
    if (route === 'state') return {current: {lines}};
    return body;
  }, {upload: () => {}});
  const api = previewApi(service);
  assert.deepEqual(await api('home-peek', {room: '2'}), {turns: spoken('2', lines)});
  assert.deepEqual(await api('private', {id: '1'}), {id: '1'});
  assert.equal(api.upload, service.upload);
});

await check('the home page reads a group again when its last message changed or a minute has passed', async () => {
  const home = await load('home'), asked = [];
  const {app} = store((route, {room}) => { assert.equal(route, 'home-peek'); asked.push(room); return {turns: []}; }, {rooms: [{room: '100', latest: 5, sent: 1}, {room: '2', latest: 5, sent: 1, preview: '你好'}], current: {room: '100', lines: []}});
  const peeks = async () => { await home.tick(app); return asked.splice(0); };
  assert.deepEqual([await peeks(), await peeks()], [['2'], []]);
  app.S.rooms[1].preview = '撤回了一条消息';
  assert.deepEqual([await peeks(), await peeks()], [['2'], []]);
  app.S.now += 61;
  assert.deepEqual([await peeks(), await peeks()], [['2'], []]);
});

await check('every page opens before the state was read', async () => {
  const wrong = [];
  globalThis.window = {};
  globalThis.location = {origin: 'http://127.0.0.1:18765'};
  try {
    for (const page of pages) {
      const {app} = store(() => { throw Error('无法连接工作台，可能正在重新启动。'); }), view = await load(page);
      app.S = null;
      app.route = resolve('home');
      try { await view.enter?.(app, app.route); for (const beat of [1, 2, 3, 6, 7]) await view.tick?.(app, beat); } catch (error) { wrong.push(`ui-${page}.mjs: ${error.message}`); }
    }
  } finally { delete globalThis.window; delete globalThis.location; }
  assert(!wrong.length, wrong.join('\n'));
});

// ---- the window itself -----------------------------------------------------
/** Just enough of a browser for ui-main.mjs and the sheets. undo() takes it away again. */
function browser(serve = () => ({}), hash = '') {
  const {doc} = fakeDocument(), page = {}, view = {}, every = [], before = new Map(), box = {};
  const plain = doc.createElement, on = where => (name, work) => void (where[name] ||= []).push(work);
  const dress = el => {
    const names = new Set(), own = {};
    return Object.assign(el, {style: {setProperty() {}, getPropertyValue: () => ''}, classList: {add: c => names.add(c), remove: c => names.delete(c), contains: c => names.has(c)}, addEventListener: on(own), own,
      toggleAttribute() {}, animate() {}, scrollHeight: 0, clientHeight: 0, scrollTop: 0, querySelector: () => null, querySelectorAll: () => [], matches: () => false, open: false,
      showModal() { el.open = true; }, close() { el.open = false; }, replaceChildren() { el.childNodes.splice(0); }});
  };
  for (const id of ['app', 'sheet', 'ask', 'main', 'body', 'scene', 'nav', 'tabs', 'bar', 'alert', 'list', 'side', 'zoom']) box[id] = dress(plain('div'));
  Object.defineProperty(box.body, 'parentElement', {value: box.main});
  Object.assign(doc, {documentElement: dress(plain('html')), body: box.main, scrollingElement: box.main, hidden: false, title: '', addEventListener: on(page), getElementById: id => box[id] || null, querySelectorAll: () => [],
    querySelector: s => s === 'meta[name=viewer]' ? {content: 'mac'} : s === 'meta[name=token]' ? {content: 'T'} : /^#\w+$/.test(s) ? box[s.slice(1)] : null});
  let reloads = 0;
  const put = {document: doc, window: globalThis, innerWidth: 1200, location: {hash, origin: '', reload: () => { reloads++; }, replace() {}}, history: {replaceState: (_, __, to) => { globalThis.location.hash = to; }}, matchMedia: () => ({matches: false}), CSS: {supports: () => true},
    ResizeObserver: class { observe() {} }, Image: class { decode() { return Promise.resolve(); } }, sessionStorage: {getItem: () => null, setItem() {}}, addEventListener: on(view), requestAnimationFrame: work => realTimeout(work, 0), setInterval: (work, ms) => { every.push({work, ms}); },
    fetch: async (url, {body}) => { const out = await serve(url.replace('/api/', ''), JSON.parse(body)); return {ok: true, status: 200, json: async () => out}; }};
  for (const [name, value] of Object.entries(put)) { before.set(name, Object.getOwnPropertyDescriptor(globalThis, name)); Object.defineProperty(globalThis, name, {value, configurable: true, writable: true}); }
  const rest = () => new Promise(r => realTimeout(r, 30));
  return {box, rest, reloads: () => reloads, text: id => box[id].textContent.replace(/\s+/g, ' ').trim(),
    go: async to => { globalThis.location.hash = '#' + to; for (const work of view.hashchange) work(); await rest(); },
    poll: async () => { for (const {work, ms} of every) if (ms === 4500) work(); await rest(); },
    press: async name => { const button = find(box.body, n => n.dataset?.do === name)[0]; for (const work of page.click) work({target: {closest: () => button}}); await rest(); },
    undo: () => { for (const [name, was] of before) if (was) Object.defineProperty(globalThis, name, was); else delete globalThis[name]; }};
}

await check('a sheet is closed by its own save, not by one that belongs to an earlier sheet', async () => {
  const {box, undo} = browser();
  try {
    const app = {}, {sheets} = await import(new URL('ui-sheet.mjs', WEB));
    let closed = 0;
    sheets(app, box.sheet, box.ask);
    app.open(() => html`<p>one</p>`, {closed: () => { closed++; }});
    const one = app.sheet;
    app.close();
    app.open(() => html`<p>two</p>`);
    app.close(one);
    assert.deepEqual([box.sheet.open, box.sheet.textContent, closed], [true, 'two', 1]);
    app.close(app.sheet);
    assert.deepEqual([box.sheet.open, app.sheet], [false, null]);
  } finally { undo(); }
});

await check('a page that did not load says so and can be loaded again, and a page opened too early catches up', async () => {
  // A copy without one page, as after a gap in the Wi-Fi. The pages keep their real names and imports.
  const copy = mkdtempSync(join(tmpdir(), 'aluo-web-'));
  let away = true;
  const rooms = ['1', '2'].map(room => ({room, alias: '群' + room, mode: 'auto', avatar: '', latest: 1, sent: 0, received: 0}));
  const states = JSON.parse(readFileSync(new URL('./fixtures/ui_state.json', import.meta.url), 'utf8'));
  const page = browser((route, {room}) => {
    if (away) throw TypeError('Load failed');
    return route === 'state' ? {...states, connected: true, rooms, current: {...states.current, room: room || '1', lines: [], moderation: {enabled: true, role: 'admin', active: [], recent: []}}} : {available: false};
  }, '#settings/groups');
  const {error} = console;
  try {
    cpSync(WEB, copy, {recursive: true});
    rmSync(join(copy, 'ui-voice.mjs'));
    console.error = () => {};
    const {start} = await import(pathToFileURL(join(copy, 'ui-main.mjs')));
    await start();
    has(page.text('body'), '无法连接大肥鱼');
    away = false;
    await page.poll();
    await page.poll();
    lacks(page.text('body'), '正在检查管理员权限');
    assert.equal(page.text('body').split('她是管理员，可以管理').length, 3, 'the other groups are read without leaving the page: ' + page.text('body').slice(-300));

    await page.go('her/voice');
    has(page.text('body'), '无法打开此页面', '重新载入');
    away = true;
    await page.press('reopen');
    assert.equal(page.reloads(), 0, 'no reload into an empty window');
    away = false;
    await page.press('reopen');
    assert.equal(page.reloads(), 1);
    await page.go('settings/system');
    lacks(page.text('body'), '无法打开此页面');
  } finally { console.error = error; page.undo(); rmSync(copy, {recursive: true, force: true}); }
});

await check('calendar days follow the chosen zone', async () => {
  const at = text => Date.parse(text) / 1000, London = 'Europe/London';
  // The clocks go back on 25 October 2026 and forward on 29 March: those days have 25 and 23 hours.
  assert.equal(when(at('2026-10-24T20:00:00Z'), at('2026-10-25T23:30:00Z'), London), '昨天 21:00');
  assert.equal(when(at('2026-10-24T23:30:00Z'), at('2026-10-25T23:30:00Z'), London), '00:30');
  assert.equal(when(at('2026-03-28T23:30:00Z'), at('2026-03-29T23:10:00Z'), London), '3月28日 23:30');
  assert.equal(when(at('2026-03-29T22:30:00Z'), at('2026-03-29T23:40:00Z'), London), '昨天 23:30');
  assert.equal(when(at('2026-10-26T00:00:00Z'), at('2026-10-24T23:10:00Z'), London), '明天 00:00');
  assert.equal(daysAgo(at('2026-12-31T12:00:00Z'), at('2027-01-01T12:00:00Z'), London), 1);

  const {timeName} = await import(new URL('ui-zones.mjs', WEB)), {dated, diaryToday} = await import(new URL('ui-memory.mjs', WEB));
  assert.equal(timeName('Asia/Shanghai'), '北京时间');
  assert.equal(timeName(London), '伦敦时间');
  assert.equal(timeName('UTC'), '世界标准时间');

  // Shanghai's 24th was already open when the clock moved west, where it is still the 23rd.
  const now = at('2026-12-24T00:30:00Z'), days = ['2026-12-22', '2026-12-23', '2026-12-24'];
  for (const [zone, pages, today] of [['America/New_York', days, '2026-12-24'], ['America/New_York', days.slice(0, 2), '2026-12-23'],
    ['Asia/Tokyo', days, '2026-12-24'], ['Asia/Shanghai', [], '2026-12-24'], ['Asia/Shanghai', ['2027-12-24'], '2026-12-24']]) assert.equal(diaryToday(pages, now, zone), today);
  assert.deepEqual(days.map(d => dated(d, '2026-12-24').near), ['前天', '昨天', '今天']);
  assert.deepEqual(days.map(d => dated(d, '2027-01-04').tab), ['周二', '周三', '周四']);
  assert.doesNotMatch(read('ui-rhythm.mjs'), /始终为北京时间/);
});

await check('small files, real imports, no outside addresses', () => {
  // The SVG name, the sign-in page she may be sent to, and the examples in the form for her own model address.
  const allowed = new Set(['http://www.w3.org/2000/svg', 'https://auth.openai.com', 'https://api.example.com/v1', 'https://github.com/Dream-of-July/dafeiyu/blob/main/docs/CONFIG.md#接-qq', 'http://127.0.0.1:端口']);
  // The model services offered by name: written into a form, never opened by the page.
  const services = new Set(JSON.parse(readFileSync(new URL('./fixtures/thinking_models.json', import.meta.url))).map(([base]) => base));
  const file = path => assert(existsSync(new URL('.' + path, new URL('../web/', import.meta.url))), path + ' does not exist');
  for (const name of served) {
    const text = read(name);
    if (name.endsWith('.mjs')) assert(Buffer.byteLength(text) <= 12 * 1024, `${name} is ${Buffer.byteLength(text)} bytes, more than 12 KB`);
    for (const [, path] of text.matchAll(/(?:from|import)\s*\(?\s*['"`]\.?(\/[\w.-]+)['"`]/g)) if (path !== '/ui-preview.mjs') file(path);
    for (const [path] of text.matchAll(/\/ui-[\w-]+\.(?:webp|css|mjs)/g)) if (path !== '/ui-preview.mjs') file(path);
    for (const [address] of text.matchAll(/https?:\/\/[^\s"'`<>)，。]+/g)) assert(allowed.has(address) || name === 'ui-presets.mjs' && services.has(address), `${name} mentions ${address}`);
    // Only these may put markup on the page without escaping it.
    if (!['app.js', 'ui-dom.mjs'].includes(name)) assert.doesNotMatch(text, /\.(?:innerHTML|outerHTML)\s*=|insertAdjacentHTML|document\.write/, name);
    if (!['ui-dom.mjs', 'ui-icons.mjs', 'ui-bubbles.mjs'].includes(name)) assert.doesNotMatch(text, /\braw\(/, name);
  }
  const page = read('index.html'), assets = [...page.matchAll(/(?:src|href)="([^"]*)"/g)].map(m => m[1]);
  assert(assets.includes('/app.js') && assets.includes('/style.css'));
  for (const path of assets) { assert.match(path, /^\/[\w.-]+$/); file(path); }
  has(page, '<meta name="token" content="__CSRF__">', '<meta name="viewer" content="__VIEWER__">', '<!--SEA-->', '</head>', '<title>');
  assert.doesNotMatch(page, /<script(?![^>]* src=)|\son\w+=/, 'the service refuses inline scripts');
  has(read('app.js'), '/ui-main.mjs');
  // The page a phone sees before it is let in. The service hands an unknown phone these files and no others.
  // The same page meets phones of a Mac and of a Windows PC, before it can know which.
  for (const name of ['pair.html', 'ui-pair.mjs']) lacks(read(name), 'Mac');
  const door = read('pair.html'), few = [...door.matchAll(/(?:src|href)="([^"]*)"/g)].map(m => m[1]);
  assert.deepEqual([...new Set(few)].sort(), ['/ui-face.webp', '/ui-icon.png', '/ui-pair.css', '/ui-pair.mjs']);
  for (const html of [page, door]) has(html, '<link rel="apple-touch-icon" href="/ui-icon.png">', 'name="apple-mobile-web-app-title" content="大肥鱼"');
  few.forEach(file);
  assert.doesNotMatch(door, /<script(?![^>]* src=)|\son\w+=/);
  assert.doesNotMatch(read('ui-pair.mjs'), /^\s*import\b|\bimport\s*\(/m);
  for (const name of served.filter(n => /^ui-.*\.css$/.test(n))) assert([...assets, ...few].includes('/' + name), name + ' is not loaded');
});

await check('the page is put straight once the keyboard is gone', async () => {
  const {straighten} = await import('../web/ui-keyboard.mjs');
  const fake = (over = {}) => { const moves = []; return {moves, scrollX: 0, scrollY: 300, document: {activeElement: null}, visualViewport: {scale: 1}, scrollTo: (x, y) => moves.push(y), requestAnimationFrame: f => f(), ...over}; };
  const page = fake(); assert(straighten(page)); assert.deepEqual(page.moves, [299, 300], 'moves, and ends where it was');
  const top = fake({scrollY: 0}); straighten(top); assert.deepEqual(top.moves, [1, 0]);
  const typing = fake({document: {activeElement: {matches: () => true}}}); assert(!straighten(typing)); assert.deepEqual(typing.moves, [], 'never while someone types');
  const zoomed = fake({visualViewport: {scale: 2}}); straighten(zoomed); assert.deepEqual(zoomed.moves, [], 'never while zoomed in');
});

function phoneWindow(touch = true) {
  let now = 0;
  const timers = new Map(), frames = [], moves = [];
  function events(props) {
    const handlers = {};
    return Object.assign(props, {
      addEventListener(name, fn) { (handlers[name] ||= []).push(fn); },
      emit(name, event = {}) { for (const fn of handlers[name] || []) fn(event); }
    });
  }
  const root = {clientHeight: 760, scrollHeight: 1760, style: {setProperty() {}}};
  const document = events({documentElement: root, scrollingElement: root, getElementById: () => ({classList: {contains: () => false}}),
    querySelector: () => document.modal || null});
  const seen = events({scale: 1, height: 760, offsetTop: 0, pageTop: 300});
  const win = events({document, visualViewport: seen, scrollX: 0, scrollY: 300, moves,
    matchMedia: () => ({matches: touch}), MutationObserver: class { observe() {} },
    setTimeout(fn, delay) { const timer = {fn}; timers.set(timer, now + delay); return timer; },
    clearTimeout(timer) { timers.delete(timer); },
    requestAnimationFrame(fn) { frames.push(fn); },
    scrollTo(x, y) { moves.push(y); win.scrollY = y; seen.pageTop = y + seen.offsetTop; win.emit('scroll'); seen.emit('scroll'); },
    advance(ms = 500) {
      now += ms;
      for (const [timer, due] of [...timers]) if (due <= now && timers.delete(timer)) timer.fn();
    },
    paint() { for (const frame of frames.splice(0)) frame(); },
    tick(ms) { win.advance(ms); win.paint(); }
  });
  return win;
}

await check('a shift during a scroll waits for fingers and momentum, then repairs once', async () => {
  const {watchKeyboard} = await import('../web/ui-keyboard.mjs');
  const win = phoneWindow(), seen = win.visualViewport;
  watchKeyboard(win);
  win.tick(); win.moves.length = 0; // initial status bar refresh
  win.document.emit('touchstart', {touches: [{}, {}]});
  Object.assign(seen, {offsetTop: 250, pageTop: 550, height: 510});
  win.emit('scroll'); win.tick();
  win.document.emit('touchend', {touches: [{}]}); win.tick();
  win.document.emit('touchend', {touches: []});
  for (let i = 0; i < 5; i++) {
    win.tick(200); win.scrollY += 10; seen.pageTop += 10; win.emit('scroll');
  }
  win.tick(250); seen.emit('scroll'); win.tick(250);
  assert.deepEqual(win.moves, [], 'still moving');
  win.tick();
  assert.deepEqual(win.moves, [349, 350]);
  win.tick(); seen.emit('resize'); win.emit('scroll'); win.tick(); win.tick();
  assert.deepEqual(win.moves, [349, 350], 'ignore our own scroll and repeated unchanged readings');
  Object.assign(seen, {offsetTop: 0, pageTop: 350, height: 760}); seen.emit('resize'); win.tick();
  seen.height = 440; seen.emit('resize'); win.tick();
  assert.deepEqual(win.moves, [349, 350, 349, 350], 'a later short viewport alone also counts');
});

await check('a window scroll alone reveals a stuck offset, including on a one-pixel page', async () => {
  const {watchKeyboard} = await import('../web/ui-keyboard.mjs');
  const win = phoneWindow();
  win.scrollY = win.visualViewport.pageTop = 0;
  win.document.documentElement.scrollHeight = 761;
  watchKeyboard(win); win.tick(); win.moves.length = 0;
  Object.assign(win.visualViewport, {offsetTop: 180, pageTop: 180, height: 580});
  win.emit('scroll'); win.tick(); win.tick();
  assert.deepEqual(win.moves, [1, 0]);
});

await check('a page shifted past its own end is put back: a short page, and the end of a long one', async () => {
  const {watchKeyboard} = await import('../web/ui-keyboard.mjs');
  for (const [long, y] of [[761, 0], [1760, 1000]]) {
    const win = phoneWindow();
    win.scrollY = win.visualViewport.pageTop = y; win.document.documentElement.scrollHeight = long;
    watchKeyboard(win); win.tick(); win.moves.length = 0;
    Object.assign(win.visualViewport, {offsetTop: 300, pageTop: y + 300}); // the full height is back, the offset stayed
    win.visualViewport.emit('scroll'); win.tick(); win.tick();
    assert.deepEqual(win.moves, y ? [y - 1, y] : [1, 0], long + ' px');
  }
});

await check('an offset alone is enough, and the return frame never undoes a new scroll', async () => {
  const {watchKeyboard} = await import('../web/ui-keyboard.mjs');
  const win = phoneWindow();
  watchKeyboard(win); win.tick(); win.moves.length = 0;
  Object.assign(win.visualViewport, {offsetTop: 180, pageTop: 480});
  win.visualViewport.emit('scroll'); win.advance();
  assert.deepEqual(win.moves, [299]);
  win.scrollY = 600; win.visualViewport.pageTop = 780; win.emit('scroll'); win.paint();
  assert.deepEqual(win.moves, [299]);
  assert.equal(win.scrollY, 600);
});

await check('a sheet still lifts, and a pending blur refresh waits through touch and modal dismissal', async () => {
  const {watchKeyboard} = await import('../web/ui-keyboard.mjs');
  const win = phoneWindow(), doc = win.document, props = {};
  let focused = 0;
  doc.documentElement.style.setProperty = (k, v) => { props[k] = v; };
  doc.modal = {};
  doc.activeElement = {matches: () => true, scrollIntoView: () => focused++};
  watchKeyboard(win);
  win.visualViewport.height = 440; win.visualViewport.emit('resize'); win.tick();
  assert.equal(focused, 1);
  assert.deepEqual(props, {'--keys': '320px', '--seen': '440px'});
  doc.emit('focusout', {target: doc.activeElement}); doc.activeElement = null;
  win.visualViewport.height = 760; win.visualViewport.emit('resize');
  win.tick();
  assert.deepEqual(props, {'--keys': '0px', '--seen': '100dvh'});
  assert.deepEqual(win.moves, [], 'still modal');
  doc.emit('touchstart', {touches: [{}]});
  doc.modal = null; doc.emit('close'); win.tick();
  assert.deepEqual(win.moves, [], 'still touching');
  doc.emit('touchcancel', {touches: []}); win.tick();
  assert.deepEqual(win.moves, [299, 300]);
});

await check('the scroll repair leaves normal movement, keyboards, zoom, dialogs and bounce alone', async () => {
  const {watchKeyboard} = await import('../web/ui-keyboard.mjs');
  for (const [name, change] of Object.entries({
    'ordinary scroll': w => { w.visualViewport.height = 760; },
    'toolbar': w => { w.visualViewport.height = 710; },
    'settled before timeout': w => { w.emit('scroll'); w.tick(200); w.visualViewport.height = 760; },
    'finger down': w => w.document.emit('touchstart', {touches: [{}]}),
    'keyboard opening': w => { w.emit('scroll'); w.tick(200); w.document.activeElement = {matches: s => !s.startsWith('dialog')}; },
    'editable': w => { w.document.activeElement = {isContentEditable: true}; },
    'keyboard open': w => { w.navigator = {virtualKeyboard: {boundingRect: {height: 320}}}; },
    'zoom in': w => { w.visualViewport.scale = 2; },
    'zoom out': w => { w.visualViewport.scale = .8; },
    'top bounce': w => { w.scrollY = -20; },
    'bottom bounce': w => { w.scrollY = 1020; },
    'visual top bounce': w => { w.visualViewport.pageTop = -20; },
    'negative offset': w => { w.visualViewport.offsetTop = -10; },
    'modal': w => { w.document.modal = {}; },
    'hidden': w => { w.document.hidden = true; },
    'desktop': () => {}
  })) {
    const win = phoneWindow(name !== 'desktop');
    watchKeyboard(win); win.tick(); win.moves.length = 0;
    win.visualViewport.height = 440; change(win);
    win.emit('scroll'); win.visualViewport.emit('resize'); win.tick(); win.tick();
    assert.deepEqual(win.moves, [], name);
  }
});

await check('a sheet is lifted above the keyboard and comes down with it', async () => {
  const {lift} = await import('../web/ui-keyboard.mjs'), kept = {};
  const page = visualViewport => ({visualViewport, document: {documentElement: {clientHeight: 760, style: {setProperty: (k, v) => { kept[k] = v; }}}}});
  assert(lift(page({scale: 1, offsetTop: 40, height: 380}))); assert.deepEqual(kept, {'--keys': '340px', '--seen': '380px'});
  assert(!lift(page({scale: 1, offsetTop: 0, height: 760}))); assert.deepEqual(kept, {'--keys': '0px', '--seen': '100dvh'});
  assert(!lift(page({scale: 2, offsetTop: 0, height: 380})), 'zooming in is no keyboard');
});

await check('her QQ follows the character chosen at the start, also when it connects later', async () => {
  const {setupActions, setupTick} = await import('../web/ui-setup.mjs'), sent = [];
  globalThis.Image = class { decode() { return Promise.resolve(); } naturalWidth = 1; naturalHeight = 1; };
  globalThis.document ||= {}; const make = document.createElement;
  document.createElement = () => ({getContext: () => ({createLinearGradient: () => ({addColorStop() {}}), fillRect() {}, drawImage() {}}), toDataURL: () => ',AAAA'});
  const one = {id: 'dragon', name: '囤囤龙', theme: {scene: 'nest'}, pictures: {her: {'': '/ui-dragon-her.webp'}}, uploaded: {}};
  const app = {picked: true, S: {connected: false, character: one}, cast: {characters: [one]}, ui: {}, draw() {}, refresh: async () => {}, run: (_, f) => f(), api: async (route, body) => { if (route === 'character-to-qq') sent.push(body); return route === 'characters' ? {characters: [one]} : {phase: 'done', avatar: 'done'}; }};
  try {
    await setupActions['setup-finish'](app); assert.deepEqual(sent, []);
    app.S.connected = true; setupTick(app); setupTick(app);
    await new Promise(done => setTimeout(done, 20));
    assert.deepEqual(sent, [{id: 'dragon', avatar: 'AAAA'}], 'once');
  } finally { document.createElement = make; }
});

await check('she has a picture for every state', () => {
  const states = [{}, {paused: true}, {connected: false}, {usage: {calls: 1, daily_calls: 1}}, {schedulePhase: 'sleep'}, {feeling: {kind: '', mood: 'low'}}, {rooms: [{phase: 'thinking'}]},
    ...['wake', 'focus', 'free', 'late', 'chat'].map(schedulePhase => ({schedulePhase})), ...['angry', 'upset', 'amused', 'happy', 'touched', 'serious'].map(kind => ({feeling: {kind}}))];
  const missing = new Set();
  for (const s of states) for (const kind of ['her', 'face']) { const path = portrait(kind, look(calm(s))); if (!existsSync(new URL('.' + path, WEB))) missing.add(path); }
  assert(!missing.size, 'missing: ' + [...missing].join(' '));
});

await check('a sticker put aside can come back, unless the shop or QQ took it away', async () => {
  const page = await load('emoji'), S = {controls: {collect: true, review: true}, settings: {auto: true}};
  const acts = more => {
    const x = {id: 's1', state: 'disabled', locked: false, usable: false, note: '', intent: '开心', created: 1, from: [], url: '', ...more};
    return String(page.view({S, get: k => k.split('.').reduce((a, b) => a?.[b], S), ui: {side: 's1', items: [x], places: [], stats: {total: 1}, total: 1}, now: 2, zone: 'Asia/Shanghai', note: () => ({})}).side);
  };
  assert(acts({}).includes('重新启用'));
  assert(acts({intent: '', note: '小猫挥手'}).includes('重新启用'));
  for (const more of [{locked: true}, {intent: ''}, {state: 'approved', usable: true}]) assert(!acts(more).includes('重新启用'));
});
await check('the picture chooser stays in the page until a picture is chosen', async () => {
  const {choose} = await import(new URL('ui-cast-file.mjs', WEB)), kept = globalThis.document, page = [], got = [];
  globalThis.document = {body: {append: x => page.push(x)}, createElement: () => ({files: [], click() { this.open = page.includes(this); }, remove() { if (page.includes(this)) page.splice(page.indexOf(this), 1); }})};
  try {
    choose(x => got.push(x));
    const [first] = page;
    assert(first.open, 'Safari on a phone drops an input that is in no page');
    choose(x => got.push(x)); // The first one was closed without choosing.
    assert.equal(page.length, 1);
    const [second] = page;
    assert.notEqual(second, first);
    second.files = ['picture'];
    second.onchange();
    assert.deepEqual([got, page], [['picture'], []]);
  } finally { globalThis.document = kept; }
});
await check('a small picture is not called too big', async () => {
  const {ready} = await import(new URL('ui-cast-file.mjs', WEB));
  const kept = [globalThis.createImageBitmap, globalThis.document, globalThis.FileReader], sizes = [];
  globalThis.createImageBitmap = async () => ({width: 48, height: 40});
  globalThis.document = {createElement: () => ({getContext: () => ({drawImage() {}}), toBlob(done) { sizes.push([this.width, this.height]); done({size: 9}); }})};
  globalThis.FileReader = class { readAsDataURL() { this.result = 'data:,AA'; this.onload(); } };
  try {
    assert.equal(await ready({}, 'face'), 'AA');
    assert.deepEqual(sizes, [[48, 40]]);
    await assert.rejects(ready({}, 'qq'), /图片过小/);
  } finally { [globalThis.createImageBitmap, globalThis.document, globalThis.FileReader] = kept; }
});
await check('an official installation is followed beyond six minutes', async () => {
  const date = Date.now, timer = globalThis.setTimeout;
  let elapsed = 0, calls = 0;
  const waits = [], version = '2.0.0';
  const app = {fetching: {phase: 'installing', version}, draw() {}, api: async route => {
    if (route === 'update-check') return {available: false, current: version};
    calls++;
    return {phase: elapsed < 390000 ? 'installing' : 'done', version};
  }};
  Date.now = () => elapsed;
  globalThis.setTimeout = (done, ms) => { elapsed += ms; waits.push(ms); done(); };
  try { await followUpdate(app); } finally { Date.now = date; globalThis.setTimeout = timer; }
  assert.equal(app.fetching.phase, 'done');
  assert(waits.some(ms => ms > 1000), 'after six minutes, poll more slowly');
  assert(calls < 390, 'the slower interval reduces requests');
});

await check('an official update that was done can still be rolled back', async () => {
  const date = Date.now, timer = globalThis.setTimeout;
  const version = '2.0.0', reason = '新版未能启动，已恢复原版本。';
  let elapsed = 0;
  const shown = [];
  const app = {S: {version: '1.5.0'}, fetching: {phase: 'installing', version},
    news: {available: true, current: '1.5.0', version}, note: () => ({}),
    draw() { shown.push(String(updateGroup(app))); },
    api: async route => {
      if (route === 'update-check') return elapsed < 300000
        ? {available: false, current: version} : {available: true, current: '1.5.0', version};
      if (elapsed >= 300000 && elapsed < 370000) throw new ApiError('正在重新启动', 503);
      return elapsed < 300000 ? {phase: 'done', version, probation: true}
        : {phase: 'failed', version, reason};
    }};
  Date.now = () => elapsed;
  globalThis.setTimeout = (done, ms) => { elapsed += ms; done(); };
  try { await followUpdate(app); } finally { Date.now = date; globalThis.setTimeout = timer; }
  assert(shown.some(markup => markup.includes('更新已完成。')));
  assert(shown.some(markup => markup.includes('正在重新启动，完成后自动重新连接')));
  assert.equal(app.fetching.phase, 'failed');
  const final = String(updateGroup(app));
  assert.equal(final.split(reason).length - 1, 1);
  lacks(final, '更新已完成。');
  app.news = {available: false, error: '无法检查更新', current: '1.5.0'};
  app.fetching = undefined; // A new page after the old worker has restarted.
  await followUpdate(app);
  assert.equal(String(updateGroup(app)).split(reason).length - 1, 1);
});

await check('a failed update is told beside its own version only', async () => {
  const {updateGroup} = await import(new URL('ui-update.mjs', WEB));
  const shown = news => String(updateGroup({S: {version: '2.3.0'}, fetching: {phase: 'failed', version: '2.4.0', reason: '新版未能启动'}, news, note: () => ({}), ui: {}}));
  const next = version => ({available: true, current: '2.3.0', version, size: 9e6});
  assert(shown(next('2.4.0')).includes('新版未能启动'));
  assert(!shown(next('2.5.0')).includes('新版未能启动'));
  assert(shown({available: false, current: '2.5.0'}).includes('已是最新版本'));
  assert(shown({available: false, current: '2.3.0', error: '无法连接 GitHub'}).includes('新版未能启动'));
});

await check('beta releases are a switch, shown only where they can be installed', async () => {
  const {updateGroup, updateActions} = await import(new URL('ui-update.mjs', WEB));
  const app = {S: {version: '2.3.0', controls: {beta: false}}, news: {available: false, current: '2.3.0', channels: true}, note: () => ({}), ui: {}, draw() {}};
  assert(/data-change="beta"(?![^>]*checked)/.test(String(updateGroup(app))));
  app.news.channels = false;
  lacks(String(updateGroup(app)), '接收测试版');
  app.news = undefined;
  lacks(String(updateGroup(app)), '接收测试版');
  const asked = [];
  Object.assign(app, {save: async (path, value) => { asked.push([path, value]); app.S.controls.beta = value; return true; },
    api: async (route, body) => { asked.push([route, body]); return {available: true, current: '2.3.0', version: '2.3.1', size: 9e6, beta: true, channels: true}; }});
  await updateActions.beta(app, {checked: true});
  assert.deepEqual(asked, [['controls.beta', true], ['update-check', {force: true}]]);
  const shown = String(updateGroup(app));
  assert(shown.includes('测试版，当前版本 2.3'));
  assert(/data-change="beta"[^>]* checked/.test(shown));
  Object.assign(app.news, {version: '2.4.0-beta.2', current: '2.3.0-beta.1'});
  const next = String(updateGroup(app));
  assert(next.includes('大肥鱼 2.4 Beta 2') && next.includes('当前版本 2.3 Beta 1') && next.includes('data-arg="2.4.0-beta.2"'));
  lacks(next, '测试版，');
  app.save = async () => false;
  await updateActions.beta(app, {checked: false});
  assert.equal(asked.length, 2, 'a choice that was not saved asks nothing');
});

if (failures.length) {
  console.error(`${failures.length} workbench checks failed:\n- ${failures.join('\n- ')}`);
  process.exit(1);
}
console.log(`Workbench core passed: escaping, redraws, saving, requests, addresses, status, decisions, glass and ${modules.length} modules.`);
process.exit(0);
