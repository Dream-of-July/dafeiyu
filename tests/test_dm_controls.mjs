// Private chat and its daily limit, using the workbench's synthetic state.
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import privately from '../web/ui-private.mjs';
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
    has(body, '选一个人看聊天', '点开之前，不会读取里面的内容');
    lacks(list, '示例<联系人>', '刷新联系人', '旧版', '已授权联系人', '小满除外');
    assert.deepEqual(calls.splice(0), [['inbox', {}]]);
    app.route.part = contact.id;
    privately.enter(app, app.route);
    await flush();
    assert.deepEqual(calls, [['inbox', {}], ['private', {id: contact.id}]]);
  }
  const {app, calls} = await openInbox(true, []);
  has(privately.view(app).body, '还没有人私聊过她');
  assert.deepEqual(calls, [['inbox', {}]]);
});

await check('private replies can be paused without reading a conversation', async () => {
  const {app, calls} = await openInbox(true, []);
  has(privately.view(app).tools, '私聊设置');
  privately.actions.side(app, el('set'));
  const on = privately.view(app).side;
  has(on, '回私聊', '有人来找她才会回，她不会自己去找人');
  assert.match(String(on), /<input[^>]*data-change="switch"[^>]* checked/);
  assert.deepEqual(calls.splice(0), [['inbox', {}]]);
  await privately.actions.switch(app, {checked: false});
  const off = privately.view(app).side;
  has(off, '谁来找她都不回', '重新打开后也不会补回');
  assert.doesNotMatch(String(off), /<input[^>]*data-change="switch"[^>]* checked/);
  await privately.actions.switch(app, {checked: true});
  assert.deepEqual(calls, [['private-switch', {enabled: false}], ['private-switch', {enabled: true}]]);
});

await check('daily limit, all contacts, Beijing reset and shared budget', async () => {
  for (const enabled of [true, false]) {
    const {app, calls} = await openInbox(enabled);
    privately.actions.side(app, el('set'));
    const html = String(privately.view(app).side);
    has(html, '每个人每天', '限制回多少次');
    lacks(html, '小满除外', '刷新联系人', '旧版', '已授权联系人');
    const toggle = html.match(/<input[^>]*data-save="settings\.privateDailyLimit"[^>]*>/)?.[0];
    assert(toggle, '缺少开启条数限制的开关');
    assert.equal(/\schecked\b/.test(toggle), enabled);
    if (enabled) {
      has(html, '北京时间零点重新算');
      assert.match(html, /<option value="60"\s+selected(?:="")?>60 次<\/option>/);
    } else {
      has(html, '只受她每天的总额度限制');
      lacks(html, 'data-save="settings.privatePerPersonDaily"', '60 次');
    }
    assert.deepEqual(calls, [['inbox', {}]]);
    has(usage.view(app).body, '群聊、私聊和认表情共用。哪一项先到，都算用完。');
  }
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
    has([list, body, side].join(''), '图片看过就不留');
  }
});

if (failures.length) {
  console.error(`Private chat: ${checks - failures.length}/${checks} passed | ${failures.join(' | ')}`);
  process.exit(1);
}
console.log(`Private chat: ${checks} checks passed (inbox, reply switch, independent limits and privacy).`);
process.exit(0);
