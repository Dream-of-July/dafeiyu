// QQ permission snapshots and small tools through the new workbench. Plain Node, synthetic state only.
import assert from 'node:assert/strict';
import {setImmediate as settled} from 'node:timers/promises';
import {todoList, todos} from '../web/ui-todos.mjs';
import {ApiError, words} from '../web/ui-api.mjs';
import skills from '../web/ui-skills.mjs';
import voice from '../web/ui-voice.mjs';
import {createApp} from '../web/ui-store.mjs';

const failures = [];
let checks = 0;
async function check(name, work) {
  checks++;
  try { await work(); }
  catch (error) { failures.push(name + ' (' + error.message.split('\n')[0] + ')'); }
}
const has = (html, ...wanted) => { for (const text of wanted) assert(String(html).includes(text), 'missing: ' + text); };
const lacks = (html, ...banned) => { for (const text of banned) assert(!String(html).includes(text), 'must not appear: ' + text); };

const NOW = 1797774568;
const ROOM = 'fictional-room';
const request = {
  id: 'synthetic-qq-permission', title: '更新<示例>', action: 'set_group_name', notice: '会更改<群名>',
  scope: '示例<群>', scope_id: ROOM, params: {group: '$group', name: '名字<script>'}, at: NOW - 10, until: NOW + 120, write: true,
};
const route = {access: 'gated', granted: false, compiled: true, receipt: 'synthetic-proof', scope: '仅示例范围', notice: '<风险>'};
const adapter = {kind: 'adapter', action: 'read', title: '读取', key: 'read', id: 'synthetic-adapter', route, version: 1};
const driver = {...adapter, kind: 'driver', key: 'other', id: 'synthetic-driver', title: '另一范围'};
const protocol = {...driver, id: 'synthetic-protocol', kind: 'protocol', version: 2, candidate: true, route: {...route, once: true,
  targets: [{label: '示例甲', token: 'synthetic-target-a'}, {label: '示例<乙>', token: 'synthetic-target-b'}]}};
const pending = tools => ({enabled: true, tools, extension: {pending: tools.map(({action, id, kind}) => ({action, ...(kind === 'adapter' ? {} : {id})}))}});
const asking = (...requests) => ({qq: {requests}});
const el = (arg = '', extra = {}) => ({dataset: {arg}, ...extra});
const markup = app => todoList(app).join('');
const button = (html, action, arg) => String(html).match(/<button\b[^>]*>/g)?.find(tag =>
  tag.includes('data-do="' + action + '"') && (arg === undefined || tag.includes('data-arg="' + arg + '"')));
const disabled = tag => /\sdisabled(?:=|\s|>)/.test(tag || '');

function workbench(forge, ws = {available: true}, reply) {
  const calls = [], prompts = [];
  const app = createApp({now: () => NOW * 1000, api: async (name, body) => {
    calls.push([name, structuredClone(body)]);
    if (reply) return reply(name, body, app);
    if (name === 'ws-state' || name.startsWith('ws-')) return structuredClone(app.ws);
    return structuredClone(app.S);
  }});
  app.S = {now: NOW, settings: {}, controls: {lookup: 'adaptive'}, rooms: [{room: ROOM, alias: '示例<群>'}], ...(forge ? {forge} : {})};
  Object.assign(app, {ws, room: ROOM, route: {page: 'skills', part: 'active'}});
  app.confirm = async question => { prompts.push(question); return app.answer === true; };
  app.open = view => { app.sheet = view; };
  const view = (part = 'active') => {
    app.route.part = part;
    return String(skills.view(app).body);
  };
  const answer = (item, allow, {wide = false, target} = {}) => {
    if (wide) todos.wide(app, el(item.key, {checked: true}));
    const box = {querySelector: selector => selector === '[data-target]' && target !== undefined ? {value: String(target)} : null};
    return todos.answer(app, {...el(item.key), closest: () => box}, allow);
  };
  return {app, calls, prompts, answer, view};
}
const decision = ([name]) => !['state', 'ws-state'].includes(name);

await check('QQ review escapes its title, scope, parameters and notice and explains what changes', () => {
  const {app} = workbench(asking(request));
  const card = markup(app);
  has(card, '更新&lt;示例&gt;', '示例&lt;群&gt;', '会更改&lt;群名&gt;', '本群', '名字&lt;script&gt;', '将更改 QQ', '其他人可以看到', '可能无法撤销', '始终允许', '拒绝', '在所有群聊和私聊中允许');
  lacks(card, request.id, '<script>', 'data-check');
  assert(button(card, 'todo-yes') && !disabled(button(card, 'todo-yes')));
  assert(!/<details[^>]*\sopen\b/.test(card), 'technical details must start collapsed');
  assert(button(card.split('</details>')[1], 'todo-yes'), 'consent must be available without opening technical details');
  assert.equal(todos(workbench().app).length, 0);
});

await check('QQ review explains that the earlier request will not run immediately', () => {
  has(markup(workbench(asking(request)).app), '不会自动重新执行之前的操作');
});

await check('a read-only permission is scoped and never offers to widen all sessions', () => {
  const card = markup(workbench(asking({...request, write: false, params: {}, scope_id: 'all'})).app);
  has(card, '所有群聊和私聊', '仅读取信息', '不会更改内容');
  lacks(card, 'todo-wide', '将更改 QQ', '其他人可以看到');
});

await check('a QQ permission without parameters says so', () => {
  has(markup(workbench(asking({...request, write: false, params: {}})).app), '无其他参数');
});

await check('QQ answers keep the displayed id and only widen an allowed request', async () => {
  for (const [allow, wide, scope] of [[true, false], [true, true, 'all'], [false, true]]) {
    const {app, answer, calls} = workbench(asking(request));
    await answer(todos(app)[0], allow, {wide});
    assert.deepEqual(calls.filter(decision), [['forge-qq-confirm', {room: ROOM, id: request.id, allow, ...(scope ? {scope} : {})}]]);
    assert.equal(calls[0][0], 'forge-qq-confirm', 'send the answer before refreshing');
  }
});

await check('QQ answers reject snapshots that changed, vanished or expired', async () => {
  const changes = [{scope: '别的范围'}, {scope_id: 'all'}, {action: 'other'}, {params: {name: '变更'}}, {notice: '变更'},
    {title: '变更'}, {id: 'other'}, {write: false}, {until: NOW}, null];
  for (const change of changes) {
    for (const allow of [true, false]) {
      const {app, answer, calls} = workbench(asking(request));
      const [displayed] = todos(app);
      app.S.forge = change ? asking({...request, ...change}) : asking();
      await answer(displayed, allow);
      assert.equal(calls.length, 0, 'a stale snapshot sent a decision');
      assert.match(app.note(displayed.key).error, /已更改.*重新查看/);
    }
  }
  assert.equal(todos(workbench(asking({...request, until: NOW})).app).length, 0);
});

await check('a pending answer blocks another submit', async () => {
  let release;
  const held = new Promise(resolve => { release = resolve; });
  const {app, answer, calls} = workbench(asking(request), {}, (name, _, app) => name === 'forge-qq-confirm' ? held : name === 'state' ? app.S : app.ws);
  const [displayed] = todos(app);
  const first = answer(displayed, true);
  try {
    await answer(displayed, false);
    assert.deepEqual(calls, [['forge-qq-confirm', {room: ROOM, id: request.id, allow: true}]]);
    for (const action of ['todo-yes', 'todo-no']) assert(disabled(button(markup(app), action)), action + ' must be disabled while sending');
  } finally { release({}); await first; }
});

await check('the widen checkbox locks while its answer is pending', async () => {
  let release;
  const held = new Promise(resolve => { release = resolve; });
  const {app, answer} = workbench(asking(request), {}, (name, _, app) => name === 'forge-qq-confirm' ? held : name === 'state' ? app.S : app.ws);
  const first = answer(todos(app)[0], true);
  try {
    const scope = markup(app).match(/<input[^>]*data-change="todo-wide"[^>]*>/)?.[0];
    assert(disabled(scope), 'the scope checkbox remains editable after consent was sent');
  } finally { release({}); await first; }
});

await check('a rendered QQ approval can be used only once even if the next read is stale', async () => {
  const {app, answer, calls} = workbench(asking(request));
  const [displayed] = todos(app);
  await answer(displayed, true);
  await answer(displayed, true);
  await answer(displayed, false);
  assert.equal(calls.filter(decision).length, 1, 'the same displayed QQ approval sent more than one request');
  assert.match(app.note(displayed.key).error || '', /过期|已更改/);
});

const incomplete = [{notice: ''}, {params: null}, {write: 1}, {scope: ''}, {action: ''}, {id: ''}];
await check('incomplete QQ approvals cannot be allowed and explain what is wrong', async () => {
  const wrong = [];
  for (const change of incomplete) {
    const {app, answer, calls} = workbench(asking({...request, ...change}));
    const [item] = todos(app);
    assert(disabled(button(markup(app), 'todo-yes')), 'incomplete permission must disable allow');
    has(markup(app), '信息不完整');
    await answer(item, true);
    assert.equal(calls.length, 0, 'incomplete permission sent an allow request');
    if (!/不完整/.test(app.note(item.key).error || '')) wrong.push(Object.keys(change)[0]);
  }
  assert.deepEqual(wrong, [], 'the attempted action must also identify missing fields: ' + wrong.join(', '));
});

await check('an incomplete QQ approval can still be refused, which gives nothing away', async () => {
  for (const change of incomplete) {
    const {app, answer, calls} = workbench(asking({...request, ...change}));
    await answer(todos(app)[0], false);
    assert.deepEqual(calls.filter(decision).map(([, body]) => body.allow), [false]);
  }
});

await check('duplicate QQ request ids cannot be allowed', async () => {
  const {app, answer, calls} = workbench(asking(request, {...request}));
  const [item] = todos(app);
  await answer(item, true);
  assert.equal(calls.length, 0);
  assert.match(app.note(item.key).error, /不完整/);
});

await check('workshop-only QQ approvals use the compatible ws-grant shape', async () => {
  const actual = [], expected = [];
  for (const [allow, wide] of [[true, true], [true, false], [false, false]]) {
    const {app, answer, calls} = workbench(null, {available: true, ...asking(request)});
    await answer(todos(app)[0], allow, {wide});
    actual.push(...calls.filter(decision));
    expected.push(['ws-grant', {request_id: request.id, allow, ...(wide ? {scope: 'all'} : {})}]);
  }
  assert.deepEqual(actual, expected, 'workshop-only decisions must call ws-grant with request_id');
});

await check('a permission past its own deadline is gone, and a late press sends nothing', async () => {
  const {app, answer, calls, view} = workbench(asking({...request, until: NOW + 1}));
  const [displayed] = todos(app);
  assert(button(view('grants'), 'todo-yes'));
  app.S.now = NOW + 1;
  await answer(displayed, true);
  assert.equal(calls.length, 0);
  assert(!button(view('grants'), 'todo-yes'));
});

await check('an upstream approval error stays out of rendered markup', async () => {
  const privateError = '上游出错 synthetic upstream detail <script>';
  const {app, answer} = workbench(asking(request), {}, () => { throw new ApiError(words(privateError, 502), 502); });
  await answer(todos(app)[0], true);
  lacks(markup(app), '上游出错', 'synthetic upstream detail', '<script>');
});

await check('tool approvals bind exact adapter, driver, receipt and selected group', async () => {
  const {app, answer, calls} = workbench(pending([adapter, driver, protocol]));
  const list = todos(app), cards = todoList(app).map(String);
  assert.equal(cards.length, 3);
  for (const card of cards) {
    has(card, '&lt;风险&gt;', '仅示例范围');
    lacks(card, route.receipt, adapter.id, driver.id, protocol.id, '<风险>', ...protocol.route.targets.map(t => t.token));
  }
  has(cards[2], '允许一次', '选择群聊', '示例&lt;乙&gt;', '10 分钟内有效', '将替换当前版本');
  assert.deepEqual(cards.map(card => !!button(card, 'todo-no')), [false, false, true]);
  for (const [i, pick] of [[0, undefined], [1, undefined], [2, 1]]) await answer(list[i], true, {target: pick});
  assert.deepEqual(calls.filter(decision), [
    ['forge-grant', {room: ROOM, action: 'read', enabled: true, receipt: route.receipt}],
    ['forge-grant', {room: ROOM, action: 'read', enabled: true, receipt: route.receipt, parent: driver.id}],
    ['forge-grant', {room: ROOM, action: 'read', enabled: true, receipt: route.receipt, parent: protocol.id, target: protocol.route.targets[1].token}],
  ]);
});

await check('a one-use tool requires a selected group and defaults to its only group', async () => {
  for (const target of [-1, '', undefined, 9]) {
    const {app, answer, calls} = workbench(pending([protocol]));
    await answer(todos(app)[0], true, {target});
    assert.match(app.note(todos(app)[0].key).error, /选择群聊/);
    assert.equal(calls.length, 0);
  }
  const one = {...protocol, route: {...protocol.route, targets: protocol.route.targets.slice(0, 1)}};
  const {app, answer, calls} = workbench(pending([one]));
  const card = markup(app);
  assert(!disabled(button(card, 'todo-yes')));
  lacks(card, 'data-target');
  await answer(todos(app)[0], true);
  assert.deepEqual(calls.filter(decision), [['forge-grant', {room: ROOM, action: one.action, enabled: true,
    receipt: route.receipt, parent: one.id, target: one.route.targets[0].token}]]);
});

await check('allow is disabled until a group is picked from several', () => {
  const card = markup(workbench(pending([protocol])).app);
  has(card, 'data-target', 'value="-1"');
  assert(disabled(button(card, 'todo-yes')), 'allow is enabled when the placeholder group is selected');
});

await check('the target picker locks while its decision is pending', async () => {
  let release;
  const held = new Promise(resolve => { release = resolve; });
  const {app, answer} = workbench(pending([protocol]), {}, (name, _, app) => name === 'forge-grant' ? held : name === 'state' ? app.S : app.ws);
  const first = answer(todos(app)[0], true, {target: 0});
  try {
    const target = markup(app).match(/<select[^>]*\bdata-target\b[^>]*>/)?.[0];
    assert(disabled(target), 'the selected group is still editable after consent was sent');
  } finally { release({}); await first; }
});

await check('a rendered one-use tool decision cannot be replayed', async () => {
  const {app, answer, calls} = workbench(pending([protocol]));
  const [item] = todos(app);
  await answer(item, true, {target: 1});
  await answer(item, true, {target: 0});
  assert.equal(calls.filter(decision).length, 1, 'the same approval sent one grant for each group');
  assert.match(app.note(item.key).error || '', /过期|已更改/);
});

await check('tool route changes invalidate the exact displayed decision', async () => {
  for (const changed of [{receipt: 'changed'}, {scope: '别的群'}, {notice: 'different'}, {targets: []}, {granted: true}]) {
    const {app, answer, calls} = workbench(pending([protocol]));
    const [displayed] = todos(app);
    app.S.forge = pending([{...protocol, route: {...protocol.route, ...changed}}]);
    await answer(displayed, true, {target: 0});
    assert.equal(calls.length, 0);
    assert.match(app.note(displayed.key).error, /已更改.*重新查看/);
  }
});

await check('incomplete or disabled tools cannot be approved', async () => {
  const wrong = [];
  const states = [
    ...[{receipt: ''}, {scope: ''}, {notice: ''}, {granted: true}, {compiled: false}, {access: 'open'}].map(change => pending([{...adapter, route: {...route, ...change}}])),
    {...pending([adapter]), enabled: false},
  ];
  for (const [i, forge] of states.entries()) {
    const {app, answer, calls} = workbench(forge);
    assert(disabled(button(markup(app), 'todo-yes')));
    has(markup(app), '信息不完整');
    const [item] = todos(app);
    await answer(item, true);
    assert.equal(calls.length, 0);
    if (!/不完整/.test(app.note(item.key).error || '')) wrong.push(i + 1);
  }
  assert.deepEqual(wrong, [], 'attempted tool approvals must report incomplete data in cases ' + wrong.join(', '));
});

await check('discarding a candidate asks whether to keep the current version first', async () => {
  for (const confirmed of [false, true]) {
    const {app, answer, calls, prompts} = workbench(pending([protocol]));
    app.answer = confirmed;
    await answer(todos(app)[0], false);
    assert.deepEqual(calls.filter(decision), confirmed ? [['forge-revert', {room: ROOM, key: protocol.key, version: protocol.version}]] : [],
      'discard must send forge-revert only after confirmation');
    assert.match(prompts.map(q => q.title + q.text).join(' '), /保留当前版本|继续使用当前版本/);
  }
});

const grant = {action: 'mute', title: '全员<禁言>', scope: 'all', scope_label: '所有会话'};
const live = {...driver, route: {...route, granted: true}, previous: 1, version: 3};
const otherLive = {...adapter, route: live.route};
const inventory = {enabled: true, tools: [protocol, live, otherLive], qq: {
  grants: [grant, grant, {...grant, scope: ROOM, scope_label: '示例<群>'}],
  receipts: ['confirmed', 'unknown', 'denied'].map(status => ({...grant, status, note: '<回执说明>', at: NOW})),
}};
const wsTool = {name: live.key, title: '旧入口的同一能力', active: true, description: '<说明>'};

await check('versions of one installed tool share a row and its candidate is visible', () => {
  const {app, view} = workbench(inventory);
  const known = view('known');
  assert.equal(known.match(/data-do="ability" data-arg="forge-other"/g)?.length, 1);
  has(known, '另一范围', '有新版本待批准');
  skills.actions.ability(app, el('forge-other'));
  has(app.sheet(), '第 2 版', '批准后启用');
});

await check('a workshop tool and a small tool with one name stay two rows, each with its own controls', () => {
  // They are switched, given back and rolled back by different routes, so merging them would hide one.
  const known = workbench(inventory, {available: true, tools: [wsTool]}).view('known');
  for (const id of ['forge-other', 'tool-other']) assert(button(known, 'ability', id));
  has(known, '&lt;说明&gt;');
});

await check('QQ scopes remain separately revocable and outcomes keep their meanings', () => {
  const {view} = workbench(inventory, {available: true, tools: [wsTool]});
  const known = view('known'), permissions = view('grants');
  assert.equal(permissions.match(/data-do="revoke"/g)?.length, 2);
  assert.equal(permissions.match(/data-do="revoke-tool"/g)?.length, 2);
  has(known, '&lt;说明&gt;');
  has(permissions, '所有群聊和私聊', '示例&lt;群&gt;', '全员&lt;禁言&gt;', '已完成', '结果未知', '未完成');
  lacks(known + permissions, 'data-approval', 'synthetic-');
  has(workbench(inventory, {available: false}).view('known'), '她会的', '权限');
});

await check('QQ receipts show notes in words and keep protocol wording out', () => {
  const noted = note => workbench({...inventory, qq: {...inventory.qq, receipts: inventory.qq.receipts.map(r => ({...r, note}))}}).view('grants');
  has(noted('你没有<同意>'), '你没有&lt;同意&gt;');
  lacks(noted('回执未核实，不重试'), '回执');
});

await check('raw tool ids and receipt proofs remain out of the ability sheet', () => {
  const {app} = workbench(inventory);
  skills.actions.ability(app, el('forge-other'));
  lacks(app.sheet(), live.id, route.receipt, ...protocol.route.targets.map(t => t.token));
});

await check('revoking a scope or tool sends its exact route only after confirmation', async () => {
  const {app, calls, prompts} = workbench(inventory);
  const entries = [
    ['revoke', JSON.stringify([grant.action, grant.scope]), ['forge-qq-revoke', {room: ROOM, action: grant.action, scope: grant.scope}]],
    ['revoke-tool', 'forge-other', ['forge-grant', {room: ROOM, action: live.action, enabled: false, parent: live.id}]],
    ['revoke-tool', 'forge-read', ['forge-grant', {room: ROOM, action: otherLive.action, enabled: false}]],
  ];
  for (const [action, id] of entries) await skills.actions[action](app, el(id));
  assert.equal(calls.length, 0);
  assert.equal(prompts.length, entries.length);
  app.answer = true;
  for (const [action, id] of entries) await skills.actions[action](app, el(id));
  assert.deepEqual(calls.filter(decision), entries.map(([, , expected]) => expected));
});

for (const platform of ['Windows', 'Docker']) await check(platform + ' has no workshop, but permissions are asked for, given and taken back', async () => {
  const {app, answer, calls, view} = workbench({...inventory, tools: [], autonomy: {search: true}, qq: {...inventory.qq, requests: [request]}}, null);
  Object.assign(app.S, {platform, unavailable: ['工具工坊', '自我更新']});
  const page = view();
  has(page, platform + ' 暂不支持工具工坊', '请求权限：更新&lt;示例&gt;', '已授予的权限', '所有群聊和私聊');
  assert.equal(page.match(/data-do="revoke"/g)?.length, 2);
  // Looking things up is not part of the workshop, so it can still be limited or turned off.
  assert.equal(page.match(/type="radio" name="lookup"/g)?.length, 3);
  assert.equal(page.match(/role="switch"/g)?.length, 1);
  has(page, 'data-change="search"');
  lacks(page, '自制工具', '使用工具', '学习新能力');
  await skills.actions.search(app, el('', {checked: false}));
  assert.deepEqual(calls.splice(0), [['forge-search', {room: ROOM, enabled: false}]]);
  await answer(todos(app)[0], true);
  app.answer = true;
  await skills.actions.revoke(app, el(JSON.stringify([grant.action, ROOM])));
  assert.deepEqual(calls.filter(decision), [['forge-qq-confirm', {room: ROOM, id: request.id, allow: true}],
    ['forge-qq-revoke', {room: ROOM, action: grant.action, scope: ROOM}]]);
  assert(!calls.some(([name]) => name.startsWith('ws-')), 'there is no workshop to ask');
});

await check('rolling a tool back asks first and pins its version', async () => {
  const {app, calls, prompts} = workbench({...inventory, tools: [live]});
  await skills.actions['forge-back'](app, el('forge-other'));
  assert.equal(calls.length, 0);
  assert.match(prompts[0].title, /恢复到第 1 版/);
  app.answer = true;
  await skills.actions['forge-back'](app, el('forge-other'));
  assert.deepEqual(calls, [['forge-revert', {room: ROOM, key: live.key, version: live.version}]]);
});

const job = {id: 'synthetic-build', key: 'example-tool', title: '<任务>', source: '工作台', scope: '全部会话', kind: 'tool', time: NOW, status: 'failed'};
const detail = {code: '<program>', tests: [{input: '<in>', expected: 'ok'}], logs: [{note: '<log>'}]};
function build(jobChanges, detailChanges, enabled = true) {
  const setup = workbench({enabled, jobs: [{...job, ...jobChanges}]}, {available: true},
    (name, _, app) => name === 'forge-detail' ? {...detail, ...detailChanges} : app.S);
  const {app} = setup;
  const key = 'tool-' + job.id;
  return {...setup, key, async open() {
    await skills.actions.work(app, el(key));
    skills.painted(app);
    await settled();
    return setup.view();
  }};
}

await check('build detail is read only when opened and escapes model output', async () => {
  const item = build();
  lacks(item.view(), '&lt;program&gt;', '&lt;in&gt;', '&lt;log&gt;');
  skills.painted(item.app);
  await settled();
  assert.deepEqual(item.calls, []);
  const html = await item.open();
  assert.deepEqual(item.calls, [['forge-detail', {id: job.id}]]);
  has(html, '&lt;program&gt;', '&lt;in&gt;', '&lt;log&gt;');
  lacks(html, '<program>', '<in>', '<log>');
  assert(button(html, 'retest', item.key));
  skills.painted(item.app);
  await settled();
  assert.deepEqual(item.calls, [['forge-detail', {id: job.id}]], 'the unchanged detail is not read every paint');
});

await check('closing a build hides detail that arrives after the close', async () => {
  let release;
  const {app, calls, view} = workbench({enabled: true, jobs: [job]}, {available: true}, () => new Promise(resolve => { release = resolve; }));
  const row = el('tool-' + job.id);
  await skills.actions.work(app, row);
  skills.painted(app);
  await skills.actions.work(app, row);
  release(detail);
  await settled();
  assert.deepEqual(calls, [['forge-detail', {id: job.id}]]);
  lacks(view(), '&lt;program&gt;', '&lt;in&gt;', '&lt;log&gt;');
});

await check('build details offer retest only for eligible work, or mend instead', async () => {
  for (const changes of [{source: '群聊'}, {scope: '原会话'}]) {
    assert(!button(await build(changes).open(), 'retest'));
  }
  const amend = await build({}, {mend: true}).open();
  assert(button(amend, 'mend') && !button(amend, 'retest'));
  const stopped = await build({}, {mend: true}, false).open();
  assert(!button(stopped, 'mend') && !button(stopped, 'retest'));
});

await check('cancel, run now, retest and mend pin the selected build id', async () => {
  const {app, calls, prompts, key} = build({status: 'queued', waiting_until: NOW + 50});
  await skills.actions.stop(app, el(key));
  assert.equal(calls.length, 0);
  assert.equal(prompts.length, 1);
  app.answer = true;
  await skills.actions.stop(app, el(key));
  await skills.actions.now(app, el(key));
  app.S.forge.jobs[0].status = 'failed';
  await skills.actions.retest(app, el(key));
  await skills.actions.mend(app, el(key));
  assert.deepEqual(calls, ['forge-cancel', 'forge-now', 'forge-retest', 'forge-mend'].map(name => [name, {room: ROOM, id: job.id}]));
});

await check('queued builds show cancellation and only show run now before the start time', async () => {
  const item = build({status: 'queued', waiting_until: NOW + 50});
  const queued = await item.open();
  assert(button(queued, 'stop', item.key));
  assert(button(queued, 'now', item.key));
  item.app.S.now += 50;
  const onTime = item.view();
  assert(button(onTime, 'stop', item.key));
  assert(!button(onTime, 'now', item.key));
});

const repairStates = ['waiting', 'queued', 'building', 'testing', 'failed', 'fixed', 'stopped', 'permission', 'other'];
function repairs() {
  const rows = repairStates.map((status, i) => ({status, key: 'repair-' + i, reason: '<故障>', note: '<结论>',
    title: '示例' + i + '<标题>', version: 3, replacement: 4, checks: 2, replayed: true, at: NOW - i}));
  return workbench({...asking(request), autonomy: {repairs: rows, search: false}});
}
await check('repair statuses, versions and results are represented with escaped details', async () => {
  const {app, view} = repairs();
  for (let i = 0; i < repairStates.length; i++) await skills.actions.work(app, el(`mend-3-${NOW - i}-${i}`));
  const html = view() + view('history');
  has(html, '等待额度或空闲时间', '排队中', '正在修复', '已修复，正在验证', '修复失败', '已修复', '已停止', '等待授权', '状态未知',
    '&lt;标题&gt;', '&lt;故障&gt;', '&lt;结论&gt;', '原版本</dt><dd>3', '修复版本</dt><dd>4',
    '验证</dt><dd>2', '已重新验证原问题，运行正常');
  lacks(html, '<故障>', '<结论>', '<标题>', 'data-change="search"');
});

await check('a failed automatic repair is listed where she learns, since there is nothing to decide', () => {
  const {app} = repairs();
  assert.equal(todos(app).length, 1);
  has(skills.view(app).body, '示例4&lt;标题&gt;', '修复失败');
});

await check('public search is scoped to permissions, reflects its switch and posts the requested state', async () => {
  const port = {autonomy: {search: false}};
  const {app, view, calls} = workbench(port);
  const search = () => view('grants').match(/<input[^>]*data-change="search"[^>]*>/)?.[0];
  assert(search() && !/\schecked\b/.test(search()));
  has(view('grants'), '仅发送搜索关键词，不包含聊天内容或姓名', '也用于打开群友分享的链接');
  lacks(view(), 'data-change="search"');
  app.S.forge.autonomy.search = true;
  assert.match(search(), /\schecked\b/);
  app.S.controls.lookup = 'local';
  assert(disabled(search()));
  app.S.controls.lookup = 'adaptive';
  await skills.actions.search(app, el('', {checked: false}));
  assert.deepEqual(calls, [['forge-search', {room: ROOM, enabled: false}]]);
  for (const forge of [{}, {autonomy: {}}]) lacks(workbench(forge).view('grants'), 'data-change="search"');
});

const budget = {enabled: true, limit: 4, used: 4, extension: {mode: 'off', studio: {bonus: 0, maxCeiling: 100}}};
const budgetState = (used, maxCeiling, bonus = 0) => ({...budget, used, extension: {...budget.extension, studio: {bonus, maxCeiling}}});

await check('extra tool attempts are offered only after the daily quota is exhausted', () => {
  const ready = workbench(budget).view();
  assert(button(ready, 'forge-bonus', '9'));
  for (const change of [{used: 3}, {limit: 0}, {enabled: false}, {reason: '未就绪'}]) {
    assert(!button(workbench({...budget, ...change}).view(), 'forge-bonus'));
  }
});

await check('bonus caps and removal use the exact ceiling', async () => {
  for (const cap of [10, 20, 100]) {
    const {app, view, calls} = workbench(budgetState(cap - 1, cap));
    assert(button(view(), 'forge-bonus', String(cap)));
    assert(!button(view(), 'forge-bonus', String(cap + 1)));
    await skills.actions['forge-bonus'](app, el(String(cap)));
    assert.deepEqual(calls, [['forge-bonus', {room: ROOM, ceiling: cap}]]);
  }
  const {app, view, calls} = workbench(budgetState(10, 100, 6));
  assert(button(view(), 'forge-bonus', '0'));
  await skills.actions['forge-bonus'](app, el('0'));
  assert.deepEqual(calls, [['forge-bonus', {room: ROOM, ceiling: 0}]]);
});

// The budget stepper debounces the API write. Drive the queued callback without a wall-clock delay.
async function step(app, value) {
  const timeout = globalThis.setTimeout;
  let save;
  globalThis.setTimeout = (fn, ms, ...args) => {
    if (ms !== 450) return timeout(fn, ms, ...args);
    save = fn;
  };
  try { skills.actions.step(app, {dataset: {arg: 'forge.limit', to: String(value)}}); }
  finally { globalThis.setTimeout = timeout; }
  await save?.();
}

await check('tool limit exposes 0 through 100 and saves exact values', async () => {
  for (const edge of [0, 100]) {
    const {view} = workbench({...budget, limit: edge});
    const stepTag = view().match(/<button[^>]*data-arg="forge.limit"[^>]*>/g).find(tag => tag.includes('data-to="' + (edge === 0 ? -1 : 101) + '"'));
    assert(disabled(stepTag), 'the rendered limit cannot step past ' + edge);
  }
  const {app, calls} = workbench(budget);
  await step(app, 0);
  assert.deepEqual(calls, [['forge-config', {room: ROOM, enabled: true, limit: 0}]]);
});

await check('a tool limit the service refuses is explained and the old one comes back', async () => {
  const {app} = workbench(budget, {available: true}, () => { throw new ApiError('次数超出范围', 400); });
  await step(app, 101);
  has(skills.view(app).body, '次数超出范围');
  assert.equal(app.S.forge.limit, budget.limit);
});

await check('poke mode reads and saves the choice from the voice page', async () => {
  const {app, calls} = workbench(budget);
  const html = voice.view(app).body;
  has(html, '戳一戳', 'data-change="poke"', 'value="off" selected', '仅限群聊');
  await voice.actions.poke(app, el('', {value: 'group'}));
  assert.deepEqual(calls, [['forge-poke-mode', {room: ROOM, mode: 'group'}]]);
});

console.log(failures.length ? `Forge: ${checks - failures.length}/${checks} passed; failures: ${failures.join(' | ')}` : `Forge: ${checks} checks passed.`);
process.exitCode = failures.length ? 1 : 0;
