// Private chat and its daily limit, using the workbench's synthetic state.
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import privately from '../web/ui-private.mjs';
import {prepare} from '../web/ui-private-why.mjs';
import usage from '../web/ui-usage.mjs';
import {createApp} from '../web/ui-store.mjs';

const fixture = JSON.parse(readFileSync(new URL('fixtures/ui_state.json', import.meta.url), 'utf8'));
const {responses, ...state} = fixture;
const contact = {id: 'contact-demo', name: '示例<联系人>', last: state.now, sent: 0, received: 0};
const failures = [];
let checks = 0;
async function check(name, work) {
  checks++;
  try { await work(); } catch (error) { failures.push(name + ' (' + error.message.split('\n')[0] + ')'); }
}
const has = (html, ...parts) => parts.forEach(part => assert(String(html).includes(part), '缺少 ' + part));
const lacks = (html, ...parts) => parts.forEach(part => assert(!String(html).includes(part), '不应显示 ' + part));
const flush = () => new Promise(resolve => setImmediate(resolve));
const el = arg => ({dataset: {arg}});

async function openInbox(limitEnabled = true, contacts = [contact]) {
  const calls = [];
  const app = createApp({api: async (route, body = {}) => {
    calls.push([route, structuredClone(body)]);
    if (route === 'inbox') return {...responses.inbox, contacts, enabled: true, accepting: true, limit: 60, limitEnabled};
    if (route === 'private') return {contact, items: [], memories: []};
    if (route === 'private-switch') return {...app.dm.box, accepting: body.enabled};
    if (route === 'private-visit') return {...app.dm.box, contacts: [{...contact, visit: body.on}]};
    if (route === 'person-card') return {ai: {choice: body.value, is: body.value === 'yes', by: body.value === 'yes' ? 'you' : '', since: 0}};
    if (route === 'settings') return {};
    throw Error('意外的请求 ' + route);
  }});
  app.S = structuredClone(state);
  Object.assign(app.S.settings, {privateDailyLimit: limitEnabled, privatePerPersonDaily: 60});
  Object.assign(app, {room: 'room-demo', route: {page: 'private', part: ''}});
  privately.enter(app, app.route);
  await flush();
  return {app, calls};
}

await check('only the inbox is read until a contact is opened', async () => {
  for (const enabled of [true, false]) {
    const {app, calls} = await openInbox(enabled);
    const {list, body} = privately.view(app);
    has(list, '示例&lt;联系人&gt;');
    has(body, '选择联系人以查看聊天', '打开前不会读取聊天内容');
    lacks(list, '示例<联系人>', '刷新联系人', '旧版', '已授权联系人', '小满除外');
    assert.deepEqual(calls.splice(0), [['inbox', {}]]);
    app.route.part = contact.id;
    privately.enter(app, app.route);
    await flush();
    assert.deepEqual(calls, [['inbox', {}], ['private', {id: contact.id}]]);
  }
  const {app, calls} = await openInbox(true, []);
  has(privately.view(app).body, '暂无私聊');
  assert.deepEqual(calls, [['inbox', {}]]);
});

await check('whether they are another AI can be chosen from the chat', async () => {
  const {app, calls} = await openInbox();
  app.route.part = contact.id;
  privately.enter(app, app.route);
  await flush();
  app.ui.side = 'who';
  lacks(privately.view(app).side, 'AI 判定');
  app.ui.contact = {...contact, person: 'person-demo', ai: {choice: 'auto', is: false, by: '', since: 0}};
  has(privately.view(app).side, 'AI 判定', '自动', '不是 AI');
  calls.length = 0;
  await privately.actions['person-ai'](app, {value: 'yes'});
  assert.deepEqual(calls, [['person-card', {id: 'person-demo', op: 'ai', value: 'yes'}]]);
  has(privately.view(app).side, '每次只回一轮');
});

await check('slow private reads are visible and do not cross conversations', async () => {
  const other = {...contact, id: 'other-demo', name: '另一个联系人'};
  const {app} = await openInbox(true, [contact, other]), held = [];
  app.api = (route, {id} = {}) => route === 'inbox' ? Promise.resolve(app.dm.box)
    : new Promise(resolve => held.push({id, resolve}));
  const open = person => { app.route = {page: 'private', part: person.id}; app.ui = {}; privately.enter(app, app.route); };
  const answer = async (person, text) => {
    const at = held.findIndex(({id}) => id === person.id);
    assert.notEqual(at, -1);
    held.splice(at, 1)[0].resolve({contact: person, items: [{mid: 'm1', text, side: 'human', ts: 10, status: 'sent'}]});
    await flush();
  };

  open(contact);
  privately.tick(app, 1);
  privately.tick(app, 2);
  assert.equal(held.length, 1, 'polls do not replace an in-flight detail read');
  await answer(contact, '第一段内容');
  has(privately.view(app).body, '第一段内容');
  privately.tick(app, 3);
  open(other);
  await answer(contact, '过期内容');
  lacks(privately.view(app).body, '第一段内容', '过期内容');
  await answer(other, '另一段内容');
  has(privately.view(app).body, '另一段内容');
  lacks(privately.view(app).body, '过期内容');
});

await check('private replies can be paused without reading a conversation', async () => {
  const {app, calls} = await openInbox(true, []);
  has(privately.view(app).tools, '私聊设置');
  privately.actions.side(app, el('set'));
  const on = privately.view(app).side;
  has(on, '回复私聊');
  lacks(on, '不会主动联系他人', '主动私聊');  // An older server has no such switch.
  assert.match(String(on), /<input[^>]*data-change="switch"[^>]* checked/);
  assert.deepEqual(calls.splice(0), [['inbox', {}]]);
  await privately.actions.switch(app, {checked: false});
  const off = privately.view(app).side;
  has(off, '回复私聊', '重新打开后，不会补回关闭期间的消息');
  assert.doesNotMatch(String(off), /<input[^>]*data-change="switch"[^>]* checked/);
  await privately.actions.switch(app, {checked: true});
  assert.deepEqual(calls, [['private-switch', {enabled: false}], ['private-switch', {enabled: true}]]);
});

await check('she may write first only where the owner lets her', async () => {
  const {app, calls} = await openInbox(true, [{...contact, visit: true}]);
  app.S.controls.visit = false;
  privately.actions.side(app, el('set'));
  assert.match(String(privately.view(app).side), /data-save="controls\.visit"(?![^>]* checked)/);
  app.dm.box.accepting = false;
  assert.match(String(privately.view(app).side), /data-save="controls\.visit"[^>]* disabled/);
  app.dm.box.accepting = true;
  app.route.part = contact.id;
  app.ui = {side: 'who', contact: {...contact, visit: true}, lines: [], memories: []};
  lacks(privately.view(app).side, '主动私聊对方');
  app.S.controls.visit = true;
  assert.match(String(privately.view(app).side), /data-change="visit"[^>]* checked/);
  app.route.part = '';
  app.ui.side = 'set';
  lacks(privately.view(app).side, '接受谁的拜托');  // An older service does not know the setting.
  app.S.controls.errand = 'friends';
  assert.match(String(privately.view(app).side), /value="friends"[^>]*data-save="controls\.errand"[^>]* checked/);
  app.S.controls.visit = false;
  lacks(privately.view(app).side, '接受谁的拜托');
  app.S.controls.visit = true;
  app.ui.side = 'who';
  app.route.part = contact.id;
  calls.length = 0;
  await privately.actions.visit(app, {dataset: {arg: contact.id}, checked: false});
  assert.deepEqual(calls, [['private-visit', {id: contact.id, on: false}]]);
  assert.doesNotMatch(String(privately.view(app).side), /data-change="visit"[^>]* checked/);
});

await check('what she wrote first says why, and answers nobody', async () => {
  const {app} = await openInbox();
  const lines = prepare([{side: 'human', text: '早', ts: 1, status: 'sent', basis: []},
    {side: 'self', text: '面试咋样了', ts: 900, status: 'sent', basis: ['想起：周三<面试>', '已发 1 条', '已收到平台回执。']}], contact);
  assert.equal(lines[1].quiet, '想起：周三<面试>');
  app.route.part = contact.id;
  app.ui = {side: 'line', line: lines[1].mid, contact, lines, memories: []};
  const {side, body} = privately.view(app);
  has(side, '主动私聊', '想起的事', '周三&lt;面试&gt;');
  lacks(side, '回复依据', '回复的消息');
  has(body, '想起：周三&lt;面试&gt;');
});

await check('daily limit, all contacts, Beijing reset and shared budget', async () => {
  for (const enabled of [true, false]) {
    const {app, calls} = await openInbox(enabled);
    privately.actions.side(app, el('set'));
    const html = String(privately.view(app).side);
    has(html, '每个人每天', '限制回复次数');
    lacks(html, '小满除外', '刷新联系人', '旧版', '已授权联系人');
    const toggle = html.match(/<input[^>]*data-save="settings\.privateDailyLimit"[^>]*>/)?.[0];
    assert(toggle, '缺少开启条数限制的开关');
    assert.equal(/\schecked\b/.test(toggle), enabled);
    if (enabled) {
      has(html, '按北京时间每天零点重置');
      assert.match(html, /<option value="60"\s+selected(?:="")?>60 次<\/option>/);
    } else {
      has(html, '仍受每日总额度限制');
      lacks(html, 'data-save="settings.privatePerPersonDaily"', '60 次');
    }
    assert.deepEqual(calls, [['inbox', {}]]);
    has(usage.view(app).body, '由群聊、私聊和表情识别共用。任意一项达到上限后即停止。');
  }
});

await check('a change of zone lengthens one allowance and says so', async () => {
  const {app} = await openInbox(true, [{...contact, received: 4, sent: 1, used: 58}]), now = Date.parse('2026-12-24T02:00:00Z') / 1000;
  app.S.now = now;
  app.S.settings.timezone = 'Europe/London';
  Object.defineProperty(app, 'now', {configurable: true, get: () => now});
  const settings = () => { app.ui.side = 'set'; return String(privately.view(app).side); };
  has(settings(), '按伦敦时间每天零点重置。');
  lacks(settings(), '刚更改过时区');
  Object.assign(app.dm.box, {limitResets: Date.parse('2026-12-25T00:00:00Z') / 1000, limitExtended: true});
  has(settings(), '按伦敦时间每天零点重置。刚更改过时区，本次额度将在明天 00:00 重置。');
  Object.assign(app, {route: {page: 'private', part: contact.id}});
  Object.assign(app.ui, {side: 'who', contact: app.dm.box.contacts[0], lines: []});
  const person = String(privately.view(app).side);
  has(person, '本次额度', '已用 58 次，最多 60 次');
  lacks(person, '1 次，最多');
});

await check('daily limit values save independently of the reply switch', async () => {
  const {app, calls} = await openInbox();
  app.S.settings.privatePerPersonDaily = 9;
  privately.actions.side(app, el('set'));
  assert.match(String(privately.view(app).side), /<option value="9"\s+selected(?:="")?>9 次<\/option>/);
  // data-save controls use the shared store. Check the binding and the resulting request.
  has(privately.view(app).side, 'data-save="settings.privatePerPersonDaily"', 'data-kind="number"');
  has(privately.view(app).side, 'data-save="settings.privateDailyLimit"');
  await app.save('settings.privatePerPersonDaily', 40);
  await app.save('settings.privateDailyLimit', false);
  assert.deepEqual(calls, [
    ['inbox', {}],
    ['settings', {room: 'room-demo', patch: {privatePerPersonDaily: 40}}],
    ['settings', {room: 'room-demo', patch: {privateDailyLimit: false}}],
  ]);
  assert.equal(app.dm.box.accepting, true);
});

await check('older servers omit the unsupported daily-limit control', async () => {
  const {app} = await openInbox();
  delete app.S.settings.privateDailyLimit;
  privately.actions.side(app, el('set'));
  lacks(privately.view(app).side, 'data-save="settings.privateDailyLimit"', '每个人每天');
});

await check('private image retention notice is available before opening anyone', async () => {
  for (const contacts of [[contact], []]) {
    const {app} = await openInbox(true, contacts);
    privately.actions.side(app, el('set'));
    const {list, body, side} = privately.view(app);
    has([list, body, side].join(''), '聊天记录和图片保留 14 天。');
  }
});

await check('a list read before the switch was pressed does not turn it back', async () => {
  const {app} = await openInbox(true), held = [];
  const box = accepting => ({...app.dm.box, accepting});
  app.api = route => new Promise(yes => held.push([route, yes]));
  privately.tick(app, 3);
  await flush();
  assert.deepEqual(held.map(([route]) => route).filter(route => route === 'inbox'), ['inbox']);
  const saving = privately.actions.switch(app, {checked: false});
  await flush();
  const answer = (name, value) => { const at = held.findIndex(([route]) => route === name); held.splice(at, 1)[0][1](value); return flush(); };
  await answer('private-switch', box(false));
  await saving;
  await answer('inbox', box(true));
  assert.equal(app.dm.box.accepting, false, 'the older answer came last');

  // The list is read while the switch is still on its way.
  const again = privately.actions.switch(app, {checked: true});
  await flush();
  privately.tick(app, 6);
  await flush();
  await answer('private-switch', box(true));
  await again;
  await answer('inbox', box(false));
  assert.equal(app.dm.box.accepting, true);
});

if (failures.length) {
  console.error(`Private chat: ${checks - failures.length}/${checks} passed | ${failures.join(' | ')}`);
  process.exit(1);
}
console.log(`Private chat: ${checks} checks passed (inbox, reply switch, independent limits and privacy).`);
process.exit(0);
