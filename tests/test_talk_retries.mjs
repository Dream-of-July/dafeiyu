import assert from 'node:assert/strict';
import {createApp} from '../web/ui-store.mjs';
import {talk, talkActions as act, tickTalk} from '../web/ui-talk.mjs';
import {follow} from '../web/ui-skill-work.mjs';
import usage from '../web/ui-usage.mjs';
import {createApi} from './fixtures/ui-preview.mjs';
import {readFileSync} from 'node:fs';

const cid = 'ab'.repeat(12), line = {route: 'openai', model: 'new'}, chat = {id: cid, state: 'ready', line: null, title: '测试', updated_at: 1};
const question = {n: 2, who: 'her', text: '', ask: true, questions: [{question: '哪个？', options: [{label: '甲'}, {label: '乙'}]}], steps: [], published: []};
const el = arg => ({dataset: {arg}});
const settle = () => new Promise(r => setTimeout(r, 0));
const tests = [];
const test = (name, run) => tests.push([name, run]);
function setup(rest = cid) {
  const calls = [], app = createApp({api: async (route, body) => { calls.push([route, structuredClone(body)]); return app.reply(route, body); }});
  Object.assign(app, {route: {page: 'skills', part: 'chat', rest}, ws: {available: true, chats: [chat]}, S: {forge: {}}, ui: {chat: {...chat}, items: [], queued: [], asked: true}, lines: [{line: null, label: '默认'}, {line, label: '新模型'}], go() {}, reply: () => ({})});
  app.workshop = () => {};
  return {app, calls};
}
const sent = calls => calls.filter(([r]) => r === 'ws-chat-send').map(([, b]) => b);

test('edit retains removed words during a lost response and restores only once confirmed', async () => {
  const {app} = setup();
  app.ui.queued = [{n: 3, text: '原话'}];
  app.drafts[cid] = '草稿';
  let tries = 0;
  app.reply = route => {
    if (route === 'ws-chat-queue') { if (++tries === 1) throw Error('断网'); return {ok: true, text: '原话'}; }
    if (route === 'ws-chat') return {chat, items: [], queued: [], more: false};
  };
  await act['talk-edit'](app, el('3'));
  assert.equal(app.drafts[cid], '草稿');
  assert.ok(Object.values(app.drafts).includes('原话'), 'restart protection also holds the unconfirmed edit');
  tickTalk(app); await settle(); await settle();
  assert.equal(app.drafts[cid], '原话\n草稿');
  tickTalk(app); await settle();
  assert.equal(app.drafts[cid], '原话\n草稿');
});

test('confirmed edit stays in draft even when the follow-up read fails', async () => {
  const {app} = setup();
  app.ui.queued = [{n: 3, text: '原话'}];
  app.reply = route => {
    if (route === 'ws-chat-queue') return {ok: true, text: '原话'};
    throw Error('断网');
  };
  await act['talk-edit'](app, el('3'));
  assert.equal(app.drafts[cid], '原话');
  assert.equal(app.ui.queued.length, 0);
  await act['talk-edit'](app, el('3'));
  assert.equal(app.drafts[cid], '原话');
});

test('same message retry has same id, new intentional send gets another', async () => {
  const {app, calls} = setup('');
  app.drafts[''] = '原话';
  let tries = 0;
  app.reply = () => { if (++tries === 1) throw Error('断网'); return {id: cid, n: 1}; };
  await act.talk(app);
  await act.talk(app);
  app.drafts[''] = '原话';
  await act.talk(app);
  const [a, b, c] = sent(calls);
  assert.ok(a.request_id);
  assert.equal(a.request_id, b.request_id);
  assert.notEqual(b.request_id, c.request_id);
});

test('implicit first line stays with the retry until edited or explicitly selected', async () => {
  const {app, calls} = setup('');
  app.drafts[''] = '改定时';
  app.reply = () => { throw Error('断网'); };
  await act.talk(app);
  app.ws.chats = [{...chat, line}];
  await act.talk(app);
  await act['talk-line'](app, {value: JSON.stringify(line)});
  await act.talk(app);
  app.drafts[''] = '改时间';
  await act.talk(app);
  const [a, b, c, d] = sent(calls);
  assert.deepEqual(b, a);
  assert.deepEqual(c.line, line);
  assert.notEqual(c.request_id, a.request_id);
  assert.notEqual(d.request_id, c.request_id);
});

test('reselecting the original line keeps the first request', async () => {
  const {app, calls} = setup('');
  app.drafts[''] = '原话';
  app.reply = () => { throw Error('断网'); };
  await act.talk(app);
  await act['talk-line'](app, {value: ''});
  await act.talk(app);
  assert.deepEqual(sent(calls)[1], sent(calls)[0]);
});

test('model change blocks typing submission and option selection until confirmed', async () => {
  const {app, calls} = setup();
  app.ui.chat.state = 'waiting'; app.ui.items = [question]; app.drafts[cid] = '原话';
  let reject;
  app.reply = route => route === 'ws-chat-line' ? new Promise((_, no) => reject = no) : {chat, items: [], queued: []};
  const changing = act['talk-line'](app, {value: JSON.stringify(line)});
  await act.talk(app); await act['talk-pick'](app, el('0.0'));
  assert.equal(sent(calls).length, 0);
  reject(Error('线路错误')); await changing;
  const html = String(talk(app).body);
  assert.ok(html.includes('线路错误'));
  assert.equal(app.ui.chat.line, null);
});

test('option includes question id and stays locked until new contents', async () => {
  const {app, calls} = setup();
  app.ui.chat.state = 'waiting'; app.ui.items = [question];
  let resolve;
  app.reply = route => route === 'ws-chat-send' ? new Promise(ok => resolve = ok) : {chat: {...chat, state: 'waiting'}, items: [question], queued: []};
  const pending = act['talk-pick'](app, el('0.0'));
  await act['talk-pick'](app, el('0.1'));
  assert.equal(sent(calls).length, 1);
  assert.equal(sent(calls)[0].question_n, question.n);
  assert.ok(sent(calls)[0].request_id);
  resolve({id: cid, n: 3}); await pending;
  await act['talk-pick'](app, el('0.1'));
  assert.equal(sent(calls).length, 1);
});

test('a later about association survives the earlier response', async () => {
  const {app} = setup('');
  app.about = {name: 'one', title: '甲'}; app.drafts[''] = '原话';
  let resolve;
  app.reply = () => new Promise(ok => resolve = ok);
  const pending = act.talk(app);
  app.about = {name: 'two', title: '乙'}; app.drafts[''] = '下一条'; app.ui = {};
  resolve({id: cid}); await pending;
  assert.equal(app.about.name, 'two');
  assert.equal(app.drafts[''], '下一条');
});

test('usage counts only auto and uses remaining for legacy state', () => {
  const {app} = setup();
  app.S = {usage: {calls: 1, daily_calls: 10, charged_tokens: 1, daily_tokens: 100}, settings: {daily: 200, tokens: 500000}};
  app.ws.budget = {used: 300, limit: 100, remaining: 80};
  app.ws.spend = {auto: {left: .9, cap_tokens: 100, cap_usd: 2}};
  assert.match(String(usage.view(app).body), /学习与日记[\s\S]*?已用 10%/);
  delete app.ws.spend;
  assert.match(String(usage.view(app).body), /学习与日记[\s\S]*?已用 20%/);
});

test('model catalog retries on poll, not paint', async () => {
  const {app, calls} = setup('');
  app.lines = null; app.ui.asked = false;
  let tries = 0;
  app.reply = () => { if (++tries === 1) throw Error('断网'); return {lines: [{line: null, label: '默认'}]}; };
  talk(app); await settle(); talk(app); talk(app);
  assert.equal(calls.length, 1);
  tickTalk(app); await settle();
  assert.equal(calls.length, 2);
  assert.ok(app.lines);
});

test('a missing chat is checked once, then checked again after reappearing', async () => {
  const {app, calls} = setup();
  app.ws.chats = [];
  app.reply = () => ({chat, items: [], queued: []});
  tickTalk(app); await settle(); tickTalk(app); await settle();
  assert.equal(calls.filter(([r]) => r === 'ws-chat').length, 1);
  app.ws.chats = [chat]; tickTalk(app);
  app.ws.chats = []; app.reply = () => { throw Error('找不到这段对话'); };
  tickTalk(app); await settle();
  assert.match(String(talk(app).body), /找不到这段对话/);
});

test('failed job step fetch retries', async () => {
  const {app, calls} = setup();
  app.ws.jobs = [{id: 'j', state: 'running', step: 1}];
  let tries = 0;
  app.reply = () => { if (++tries === 1) throw Error('断网'); return {jobs: [{id: 'j', steps: [{n: 1}]}]}; };
  await follow(app); await follow(app);
  assert.equal(calls.length, 2);
  assert.deepEqual(app.ui.logs.j, [{n: 1}]);
});

test('older content errors appear next to the retryable button', async () => {
  const {app} = setup();
  app.ui.items = [{n: 3, who: 'you', text: '最近', steps: [], published: []}]; app.ui.more = true;
  app.reply = () => { throw Error('读取失败'); };
  await act['talk-older'](app);
  assert.match(String(talk(app).body), /显示更早的内容[\s\S]*?读取失败/);
  app.reply = () => ({chat, items: [], more: false});
  await act['talk-older'](app);
  assert.doesNotMatch(String(talk(app).body), /读取失败/);
});

test('preview queue route can remove a queued message', async () => {
  globalThis.window = {};
  const api = createApi(JSON.parse(readFileSync(new URL('./fixtures/ui_state.json', import.meta.url), 'utf8')));
  const state = await api('ws-state', {});
  const id = state.chats[0].id;
  const page = await api('ws-chat', {id});
  assert.ok(page.queued.length);
  assert.ok((await api('ws-chat-queue', {id, n: page.queued[0].n, op: 'remove'})).ok);
});

let failed = 0;
for (const [name, run] of tests) {
  try { await run(); console.log('PASS', name); } catch (e) { failed++; console.error('FAIL', name, e.message); }
}
console.log(`${tests.length - failed} passed, ${failed} failed`);
process.exitCode = Number(Boolean(failed));
