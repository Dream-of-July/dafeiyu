// Real page modules and store, with synthetic state, recorded requests and no browser.
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {createApp} from '../web/ui-store.mjs';
import {ApiError, words} from '../web/ui-api.mjs';
import model from '../web/ui-model.mjs';
import {catalog} from '../web/ui-model-facts.mjs';
import {canonicalBase} from '../web/ui-connection.mjs';
import {PRESETS} from '../web/ui-presets.mjs';
import {customModel, shaped, thinking} from '../web/profile_gateway.mjs';
import voice from '../web/ui-voice.mjs';
import memory from '../web/ui-memory.mjs';
import emoji from '../web/ui-emoji.mjs';
import groups from '../web/ui-groups.mjs';
import usage from '../web/ui-usage.mjs';
import interests from '../web/ui-interests.mjs';
import chats from '../web/ui-chats.mjs';
import {advanced, advancedActions} from '../web/ui-advanced.mjs';
import {prepare} from '../web/ui-private-why.mjs';
import {grants} from '../web/ui-skill-grants.mjs';

const {responses, ...fixture} = JSON.parse(readFileSync(new URL('./fixtures/ui_state.json', import.meta.url)));
const ROOM = 'fixture-room', VERSION = 9, RAW = 'fixture upstream detail <raw>';
const [P1, P2, P3] = ['1', '2', '3'].map(digit => digit.repeat(32));
const rows = [
  {id: P1, name: '示例甲', format: 'openai', style: 'chat', base: 'https://alpha.example.test/v1', model: 'vendor/model-1', configured: true},
  {id: P2, name: '<示例乙>', format: 'anthropic', style: 'messages', base: 'https://relay.example.test/v1', model: 'relay:claude', configured: true},
  {id: P3, name: '待重填', format: 'openai', style: 'responses', base: 'https://gone.example.test/v1', model: 'vendor/lost', configured: false},
];
const sampleKey = () => ['fixture', 'only', 'value'].join('-');
const officialKey = provider => ['sk', provider === 'anthropic' ? 'ant' : 'proj', 'x'.repeat(24)].join('-');
const invalidModel = '<invalid-model>';
const clone = structuredClone;
const has = (html, ...words) => { for (const word of words) assert(String(html).includes(word), 'expected rendered wording'); };
const lacks = (html, ...words) => { for (const word of words) assert(!String(html).includes(word), 'unexpected rendered content'); };
const shown = (page, app) => String(page.view(app).body);
const element = (value = '', arg = '') => ({value, dataset: {arg}});
const turn = () => new Promise(resolve => setImmediate(resolve));
const failures = [];
let total = 0;
async function check(name, test) {
  total++;
  try { await test(); }
  catch (error) {
    const matches = [...String(error.stack).matchAll(/test_controls\.mjs:(\d+)/g)];
    const at = (matches.find(([, line]) => Number(line) > 100) || matches[0])?.[1];
    // Assertion values can contain fake passwords. Only print the case name and source line.
    failures.push(at ? name + '@' + at : name);
  }
}

function setup(controls = {}, state = {}) {
  const calls = [], asked = [];
  const initial = {
    ...clone(fixture),
    controls: {...fixture.controls, route: 'auto', retry: false, apiProfile: P1, ...controls},
    modelLink: {available: true, authorized: true, selected: 'subscription'},
    controlVersion: VERSION, providers: {openai: true, anthropic: false}, apiProfiles: clone(rows),
    current: {...clone(fixture.current), room: ROOM, moderation: {enabled: true, role: 'admin', active: [], recent: []}},
    rooms: [{room: ROOM, alias: '示例群', mode: 'auto'}],
    ...state,
  };
  let stored = clone(initial);
  const apply = (route, body) => {
    if (route === 'state') return clone(stored);
    if (route === 'model-options') return clone(responses['model-options']);
    if (route === 'controls') {
      Object.assign(stored.controls, body.controls);
      for (const name of Object.keys(body.credentials || {})) stored.providers[name] = true;
      return {saved: true, version: ++stored.controlVersion};
    }
    if (route === 'settings') {
      Object.assign(stored.settings, body.patch);
      return {};
    }
    if (route === 'api-profile') {
      if (body.op === 'remove') stored.apiProfiles = stored.apiProfiles.filter(p => p.id !== body.id);
      else {
        const {key, ...row} = body.profile;
        row.id ||= '4'.repeat(32);
        stored.apiProfiles = [...stored.apiProfiles.filter(p => p.id !== row.id), {...row, configured: true}];
      }
      return {saved: true, id: body.profile?.id || '4'.repeat(32), version: ++stored.controlVersion};
    }
    throw Error('unexpected synthetic route');
  };
  const app = createApp({api: async (route, body = {}) => {
    calls.push([route, clone(body)]);
    return (app.respond || apply)(route, body);
  }});
  Object.assign(app, {
    S: initial, room: ROOM, answer: true, look: 'calm',
    confirm: async question => { asked.push(question); return app.answer; },
    open(render, opts = {}) { app.sheet = {render, ...opts}; },
    close() { const sheet = app.sheet; app.sheet = null; sheet?.closed?.(); },
  });
  return {app, calls, asked, apply, stored: () => stored};
}

const selected = (html, binding, value) => assert.match(html, new RegExp('<input[^>]*value="' + value + '"[^>]*' + binding + '[^>]*checked'));
const order = (html, ...words) => assert.deepEqual([...html.matchAll(/data-key="line-\w+"><small>([^<]*)/g)].map(x => x[1]), words);
const act = (app, name, el) => model.actions[name](app, el);
const edit = (app, name, value) => act(app, 'draft', {name, value, checked: value});
const openProfile = (app, id = '') => act(app, 'profile', element('', id));
const sheet = app => String(app.sheet.render());
const profileForm = (key = '') => ({elements: {key: {value: key, focus() {}}}});
const stateRead = ['state', {room: ROOM}];
const profileWrite = (op, payload, version = VERSION) => ['api-profile', {version, op, ...payload}];
const controlsWrite = (controls, version = VERSION, credentials) => ['controls', {room: ROOM, version, controls, ...(credentials === undefined ? {} : {credentials, manual: true})}];

await check('settings panels have one owner per control', () => {
  const {app, calls} = setup({watch: true}, {hearing: []});
  const html = Object.fromEntries(Object.entries({model, voice, memory, emoji, groups, usage, chats, interests}).map(([name, page]) => [name, shown(page, app)]));
  html.tools = String(grants(app));
  const owners = {
    route: ['model', 'data-do="swap"'], backup: ['model', 'data-change="backup"'], retry: ['model', 'data-change="retry"'],
    cooldown: ['model'], channelModel: ['model', 'data-change="channelModel"'], lookup: ['tools'],
    stickers: ['emoji'], collect: ['emoji'], review: ['emoji'],
    background: ['memory'], moderateMute: ['groups'], moderateRecall: ['groups'], moderateRelease: ['groups'], shield: ['chats'],
    bili_card: ['interests'], share: ['interests', 'data-save="settings.share"'], watch: ['interests', 'data-change="watch"'], join: ['voice', 'data-change="join"'], mode: ['chats', 'data-change="mode"'],
  };
  for (const [name, [owner, tag = 'data-save="controls.' + name + '"']] of Object.entries(owners)) {
    assert.deepEqual(Object.keys(html).filter(page => html[page].includes(tag)), [owner]);
  }
  for (const provider of ['openai', 'anthropic']) {
    act(app, 'official', element('', provider));
    has(sheet(app), 'type="password"', 'name="model"');
    app.close();
  }
  has(html.model, '聊天内容', '按用量计费');
  has(html.usage, '由群聊、私聊和表情识别共用。');
  has(html.usage, 'Token 用量', '万 Token');
  assert.doesNotMatch(html.usage, /字数|万字/);
  has(html.tools, '可以查什么', '私聊中还可查找双方共同所在群聊的记录', '私聊中无法查看群聊内容');
  assert.deepEqual(calls, []);
});

await check('model state and profile names are escaped', () => {
  const {app} = setup({channelModel: '<示例型号>', apiModel: '"><示例型号>'}, {controlVersion: '<示例版本>'});
  const html = shown(model, app);
  has(html, '&lt;示例型号&gt;', '&lt;示例乙&gt;');
  lacks(html, '<示例型号>', '<示例乙>', '<示例版本>');
  act(app, 'official', element('', 'openai'));
  has(sheet(app), '&quot;&gt;&lt;示例型号&gt;');
  lacks(sheet(app), '"><示例型号>');
});

await check('model controls explain absent provider or profile data', () => {
  const {app} = setup({}, {providers: undefined, apiProfiles: undefined});
  const html = shown(model, app);
  has(html, '密钥状态未知', '当前版本不支持添加服务商');
  lacks(html, '>添加服务商<');
});

await check('route cancellation and two confirmations describe recipients and cost', async () => {
  const {app, calls, asked} = setup({route: 'subscription'});
  let html = shown(model, app);
  order(html, '首选，使用中', '未使用');
  lacks(html, 'data-change="retry"', 'data-save="controls.cooldown"');
  app.answer = false;
  await act(app, 'backup', {checked: true});
  assert.deepEqual(calls, []);
  has(shown(model, app), '首选不可用时停止回复');
  app.answer = true;
  await act(app, 'backup', {checked: true});
  html = shown(model, app);
  has(html, 'data-change="retry"', 'data-save="controls.cooldown"', '备用线路按用量计费');
  order(html, '首选，使用中', '备用');
  for (const message of asked) has(message.text, '群聊', '私聊', '图片', 'alpha.example.test', '按用量计费');
  assert.deepEqual(calls, [controlsWrite({route: 'auto', paidFirst: false}, VERSION, {}), stateRead]);
});

await check('the order of the lines is swapped with or without a line standing by', async () => {
  const {app, calls, asked} = setup();
  app.answer = false;
  await act(app, 'swap', element(''));
  assert.deepEqual(calls, []);
  app.answer = true;
  await act(app, 'swap', element(''));
  has(asked[1].title, '优先使用', '示例');
  has(asked[1].text, '优先发送给 alpha.example.test，并按用量计费', '不可用时发送给 OpenAI');
  let html = shown(model, app);
  assert(html.indexOf('data-key="line-paid"') < html.indexOf('data-key="line-plan"'), 'the line asked first stands on the left');
  has(html, '付费接口不可用，正在使用 ChatGPT 订阅', '稍后将自动重试');
  lacks(html, '备用线路按用量计费');
  app.S.modelLink = {...app.S.modelLink, paidIssue: {http: 402, at: 1}};
  has(shown(model, app), '账户余额不足', '首选，暂时不可用');
  app.S.modelLink.selected = 'api';
  has(shown(model, app), '首选，使用中');
  // Retrying on the subscription costs nothing, so it is not asked.
  asked.length = 0;
  await act(app, 'retry', {checked: true});
  await turn();
  assert.equal(asked.length, 0);
  calls.length = 0;
  await act(app, 'backup', {checked: false});
  await act(app, 'swap', element(''));
  assert.deepEqual(calls.filter(([route]) => route === 'controls').map(([, body]) => body.controls), [{route: 'api', paidFirst: true}, {route: 'subscription', paidFirst: false}]);
});

await check('API-only route refuses missing credentials', async () => {
  const {app, calls, asked} = setup({apiProfile: '', apiProvider: 'anthropic'});
  await act(app, 'swap', element(''));
  assert.deepEqual(calls, []);
  assert.deepEqual(asked, []);
  has(shown(model, app), '请先添加付费接口的密钥');
});

await check('a route or model the service refuses leaves the old one in place', async () => {
  // The service checks every value again. The page only has to say so and go back.
  for (const [action, el, key] of [['backup', {checked: false}, 'route'], ['channelModel', element('gpt-not-in-catalog'), 'channelModel']]) {
    const {app} = setup(), before = app.S.controls[key];
    app.respond = () => { throw new ApiError(words('请检查供应商、密钥格式和模型名。', 400), 400); };
    await act(app, action, el);
    assert.equal(app.S.controls[key], before);
    has(shown(model, app), '密钥或模型名称的格式不正确');
  }
});

await check('custom model validates before confirmation and preserves the entered name on refusal', async () => {
  const {app, calls, asked} = setup();
  await act(app, 'channelModel', element(''));
  await act(app, 'model-name', {model: {value: invalidModel}});
  assert.deepEqual(calls, []);
  assert.deepEqual(asked, []);
  has(sheet(app), '&lt;invalid-model&gt;', '请输入以 gpt- 开头');
  app.respond = () => { throw Error(RAW); };
  await act(app, 'model-name', {model: {value: 'gpt-fixture-custom'}});
  assert.equal(app.S.controls.channelModel, fixture.controls.channelModel);
  assert.equal(asked.length, 1);
  has(asked[0].title, 'gpt-fixture-custom');
  assert.deepEqual(calls, [controlsWrite({channelModel: 'gpt-fixture-custom'}, VERSION, {})]);
  lacks(shown(model, app), 'fixture upstream detail', '&lt;raw&gt;');
  assert(app.sheet, 'a refused model change must leave the draft available');
  has(sheet(app), 'gpt-fixture-custom');
});

await check('a model that is refused late does not write into the sheet opened since', async () => {
  const {app} = setup();
  app.close = only => { if (!only || only === app.sheet) app.sheet = null; };
  for (const refused of [true, false]) {
    let answer;
    app.respond = route => route === 'state' ? clone({...app.S}) : new Promise((yes, no) => { answer = refused ? () => no(Error(RAW)) : () => yes({saved: true, version: VERSION}); });
    await act(app, 'channelModel', element(''));
    const saving = act(app, 'model-name', {model: {value: 'gpt-fixture-custom'}});
    await turn();
    app.close();
    await act(app, 'channelModel', element(''));
    const next = app.sheet, before = sheet(app);
    answer();
    await saving;
    assert.equal(app.sheet, next);
    assert.equal(sheet(app), before);
  }
});

await check('how she takes part in a group is chosen once at a time', async () => {
  const {app, calls} = setup();
  const radios = () => [...shown(chats, app).matchAll(/<input[^>]*data-change="mode"[^>]*>/g)].map(([tag]) => tag);
  assert(radios().length === 3 && !radios().some(tag => tag.includes('disabled')));
  let answer;
  app.respond = route => route === 'mode' ? new Promise(yes => { answer = yes; }) : clone({...app.S});
  const saving = chats.actions.mode(app, element('direct', ROOM));
  await turn();
  assert(radios().every(tag => tag.includes('disabled')), 'a second choice would be shown and never saved');
  assert(radios()[1].includes('checked'));
  answer({});
  await saving;
  assert(!radios().some(tag => tag.includes('disabled')));
  assert.deepEqual(calls.filter(([route]) => route === 'mode'), [['mode', {room: ROOM, mode: 'direct'}]]);
});

await check('catalog reads once and filters the offered and informational model IDs', async () => {
  const {app, calls, apply} = setup();
  const listed = {
    subscription: [fixture.controls.channelModel, 'gpt-fixture', 'gpt-fixture', '<svg>', 'sk-fixture'],
    api: [fixture.controls.apiModel, 'gpt-4o'],
    confirmed: {subscription: 2, api: 2}, catalogued: {subscription: 2, api: 6}, baseListed: {subscription: false, api: true},
    apiOther: ['gpt-5-pro', 'gpt-5-codex', 'gpt-4o-audio-preview', 'gpt-4o', '<img>', 'sk-fixture', 'gpt-sk-fixture'],
  };
  app.respond = (route, body) => route === 'model-options' ? listed : apply(route, body);
  model.enter(app);
  await turn();
  let html = shown(model, app);
  model.enter(app);
  await turn();
  assert.deepEqual(calls, [['model-options', {}]]);
  assert.deepEqual(app.catalog.channelModel, ['gpt-fixture']);
  assert.deepEqual(app.catalog.apiModel, [...new Set([fixture.controls.apiModel, 'gpt-4o'])]);
  act(app, 'official', element('', 'openai'));
  has(sheet(app), 'value="gpt-4o"');
  lacks(sheet(app), 'gpt-5-pro', 'gpt-5-codex', 'gpt-4o-audio-preview');
  app.close();
  assert.equal((html.match(/value="gpt-fixture"/g) || []).length, 1);
  has(html, fixture.controls.channelModel + '（不在列表里）', '3 个模型不支持聊天', 'gpt-5-pro', '编程专用', '语音专用');
  lacks(html, '<svg>', '<img>', 'sk-fixture');
  app.respond = () => ({subscription: [], api: [], confirmed: {subscription: -1, api: -1}, apiOther: ['gpt-5-pro']});
  await act(app, 'catalog');
  html = shown(model, app);
  lacks(html, 'gpt-5-pro', '候选 1 个');
  has(html, '部分模型无法载入', '重新载入');
  app.respond = () => { throw Error(RAW); };
  await act(app, 'catalog');
  html = shown(model, app);
  has(html, '无法载入模型列表', '重新载入');
  lacks(html, RAW, '&lt;raw&gt;');
});

await check('catalog says which lane was not read and what the others offer', async () => {
  for (const [subscription, api, wanted] of [
    [-1, 0, ['部分模型无法载入', '无法载入', '共 6 个，0 个支持聊天']],
    [2, -1, ['部分模型无法载入', '共 3 个，2 个支持聊天', '无法载入']],
    [0, 4, ['共 3 个，0 个支持聊天', '共 6 个，4 个支持聊天']],
  ]) {
    const {app} = setup();
    app.respond = () => ({subscription: [], api: [], confirmed: {subscription, api}, catalogued: {subscription: 3, api: 6}});
    await act(app, 'catalog');
    has(shown(model, app), ...wanted);
  }
});

await check('duplicate model save blocked while first POST is pending', async () => {
  const {app, calls, apply} = setup();
  let release;
  app.respond = (route, body) => route === 'controls'
    ? new Promise(resolve => { release = () => resolve(apply(route, body)); })
    : apply(route, body);
  const first = act(app, 'swap', element(''));
  await turn();
  assert(app.note('controls.route').busy);
  has(shown(model, app), 'aria-label="交换首选和备用线路" title="交换" disabled');
  await act(app, 'swap', element(''));
  const pending = calls.length;
  release();
  await first;
  assert.equal(pending, 1);
  assert.deepEqual(calls, [controlsWrite({route: 'auto', paidFirst: true}, VERSION, {}), stateRead]);
});

await check('immediate switches save only changed keys in order without confirmation', async () => {
  const {app, calls, asked} = setup();
  const targets = {background: false, recipes: false, casual: false, stickers: 'quiet', collect: false, review: false,
    moderateMute: false, moderateRecall: false, moderateRelease: false, shield: false, lookup: 'off'};
  Object.assign(app.S.controls, {background: true, recipes: true, casual: true, stickers: 'lively', collect: true,
    review: true, moderateMute: true, moderateRecall: true, moderateRelease: true, shield: true, lookup: 'adaptive'});
  const jobs = Object.entries(targets).map(([key, value]) => app.save('controls.' + key, value));
  assert.deepEqual(await Promise.all(jobs), jobs.map(() => true));
  assert.deepEqual(calls, Object.entries(targets).map(([key, value], i) => controlsWrite({[key]: value}, VERSION + i)));
  assert.deepEqual(asked, []);
  for (const [key, value] of Object.entries(targets)) assert.equal(app.S.controls[key], value);
  await app.save('controls.lookup', 'local');
  assert.equal(app.S.controls.lookup, 'local');
  assert.deepEqual(calls.slice(-1), [controlsWrite({lookup: 'local'}, VERSION + jobs.length)]);
});

await check('stale control versions reread before saving, then use the current version for the next write', async () => {
  const {app, calls, apply, stored} = setup({background: true, recipes: true});
  let first = true;
  app.respond = (route, body) => {
    if (route === 'controls' && first) {
      first = false;
      stored().controlVersion += 4;
      throw Error('设置已被更新，请刷新后再改。');
    }
    return apply(route, body);
  };
  assert.deepEqual(await Promise.all([app.save('controls.background', false), app.save('controls.recipes', false)]), [true, true]);
  assert.deepEqual(calls, [controlsWrite({background: false}), stateRead,
    controlsWrite({background: false}, VERSION + 4), controlsWrite({recipes: false}, VERSION + 5)]);
  assert.equal(app.S.controlVersion, VERSION + 6);
  assert.equal(app.S.controls.background, false);
  assert.equal(app.S.controls.recipes, false);
});

await check('lookup scope names the private and group privacy boundaries', () => {
  const {app} = setup({lookup: 'adaptive'});
  const html = String(grants(app));
  has(html, '共同所在的群聊', '仅查找当前群聊', '不引用原文', '不会查找他人的私聊');
});

await check('retry asks before sending the failed turn to a paid provider', async () => {
  const {app, calls, asked} = setup();
  app.answer = false;
  await act(app, 'retry', {checked: true});
  assert.deepEqual(calls, []);
  has(asked[0].text, 'alpha.example.test', '按用量计费');
  app.answer = true;
  await act(app, 'retry', {checked: true});
  await turn();
  assert.deepEqual(calls, [controlsWrite({retry: true})]);
});

await check('a recording is only sent out after the owner agrees, and the page names the service', async () => {
  const hearing = [{id: P1, name: '<示例甲>', host: 'alpha.example.test', price: 4500, video: true}], {app, calls, asked} = setup({hearing: ''}, {hearing});
  has(shown(model, app), '语音识别', '&lt;示例甲&gt;', '硅基流动…');
  app.answer = false;
  await act(app, 'hearing', element(P1));
  assert.deepEqual(calls, []);
  has(asked[0].text, 'alpha.example.test', '计费');
  app.answer = true;
  await act(app, 'hearing', element(P1));
  await turn();
  assert.deepEqual(calls, [controlsWrite({hearing: P1})]);
  await act(app, 'hearing', element(''));
  await turn();
  assert.equal(asked.length, 2, 'turning it off needs no question');
  has(shown(model, setup({hearing: ''}, {hearing: []}).app), 'OpenAI…', 'DeepSeek…');
  has(shown(model, setup({hearing: P2}, {hearing}).app), '所选服务已不可用');
});

await check('a speech service only asks for a key, which the chat models share, and DeepSeek says it cannot do videos', async () => {
  const deep = {id: P1, name: 'DeepSeek', host: 'api.deepseek.com', price: 1934, video: false};
  const {app, calls, asked, apply} = setup({hearing: P1, watch: false}, {hearing: [deep]});
  has(shown(model, app), 'DeepSeek 无法转视频', '硅基流动…');
  lacks(shown(model, app), '看完整视频');
  has(shown(interests, app), '看完整视频', '可能增加费用，计入每日上限');
  lacks(shown(interests, app), 'DeepSeek 无法转视频');
  app.S.controls.watch = true;
  has(shown(interests, app), 'DeepSeek 无法转视频', '#settings/model');
  app.phone = true;
  lacks(shown(model, app), '硅基流动…');
  app.phone = false;
  await act(app, 'hearing', element('api.siliconflow.cn'));
  has(sheet(app), '硅基流动', 'name="key"');
  lacks(sheet(app), 'name="base"', 'name="model"');
  await act(app, 'hearing-key', profileForm());
  assert.deepEqual(calls, []);
  await act(app, 'hearing-key', profileForm(sampleKey()));
  await turn();
  const made = '4'.repeat(32);
  assert.deepEqual(calls.filter(([route]) => route !== 'state'), [
    profileWrite('save', {profile: {id: '', name: '硅基流动', model: 'deepseek-ai/DeepSeek-V4.1-Flash', base: 'https://api.siliconflow.cn/v1', format: 'openai', style: 'chat', key: sampleKey()}}),
    controlsWrite({hearing: made}, VERSION + 1),
  ]);
  const free = setup({hearing: P2, watch: false}, {hearing: [{id: P2, name: '硅基流动', host: 'api.siliconflow.cn', price: 0, video: true}]});
  await interests.actions.watch(free.app, {checked: true});
  has(free.asked.at(-1).text, 'api.siliconflow.cn');
  lacks(free.asked.at(-1).text, '计费');
});

await check('a private message that met the daily limit says so', async () => {
  const [line, other] = prepare([{side: 'human', ts: 1, status: 'failed', text: 'a', basis: ['模型失败：budget']}, {side: 'human', ts: 900, status: 'failed', text: 'b', basis: ['模型失败：timeout']}], {name: '示例'});
  has(line.quiet, '今日用量已达上限');
  has(line.more, '用量');
  has(other.quiet, '回复失败');
});

await check('the subscription retry interval saves at once and offers only the listed times', async () => {
  const {app, calls} = setup({cooldown: 600});
  has(shown(model, app), 'data-save="controls.cooldown"', '重试首选的间隔', '30 分钟');
  await app.save('controls.cooldown', 1800);
  assert.deepEqual(calls, [controlsWrite({cooldown: 1800})]);
});

await check('immediate refusal keeps attempted value retryable and hides raw errors', async () => {
  const {app, calls, apply} = setup({background: true});
  const diagnostic = '工作台保存失败：' + RAW;
  app.respond = () => { throw new ApiError(words(diagnostic, 409), 409); };
  assert.equal(await app.save('controls.background', false), false);
  assert.equal(app.S.controls.background, true);
  assert.equal(app.note('controls.background').tried, false);
  const html = shown(memory, app);
  app.respond = apply;
  await app.save('controls.background', false);
  assert.deepEqual(calls, [controlsWrite({background: false}), controlsWrite({background: false})]);
  lacks(html, RAW, '&lt;raw&gt;', 'fixture upstream detail');
});

await check('missing controls do not draw writable settings', () => {
  const {app, calls} = setup({}, {controls: undefined});
  const html = shown(model, app);
  lacks(html, 'data-do="swap"', 'data-change="backup"', 'data-submit="official-save"');
  assert.deepEqual(calls, []);
});

await check('OAuth accepts only the OpenAI authorization origin and path', async () => {
  const {app, calls} = setup(), visits = [];
  const original = globalThis.location;
  globalThis.location = {assign: value => visits.push(value)};
  const good = 'https://auth.openai.com/api/accounts/authorize?client_id=fixture&state=fixture';
  try {
    for (const url of ['https://example.test/api/accounts/authorize', 'http://auth.openai.com/api/accounts/authorize',
      'https://auth.openai.com:8443/api/accounts/authorize', 'https://auth.openai.com.evil.test/api/accounts/authorize',
      'https://auth.openai.com/api/accounts/authorize/extra', 'https://auth.openai.com/api/accounts/authorizes', RAW]) {
      app.respond = () => ({url});
      await act(app, 'authorize');
      assert.deepEqual(visits, []);
      assert(app.note('authorize').error);
      lacks(shown(model, app), url, RAW, '&lt;raw&gt;');
    }
    app.respond = () => ({url: good});
    await act(app, 'authorize');
    assert.deepEqual(visits, [good]);
    assert.deepEqual(calls, Array.from({length: 8}, () => ['authorize', {}]));
  } finally {
    if (original === undefined) delete globalThis.location;
    else globalThis.location = original;
  }
});

await check('profile list and editor explain saved endpoints without credential echo', () => {
  const {app, calls} = setup();
  Object.assign(app.S.apiProfiles[0], {key: sampleKey(), slot: 'fixture-storage-slot'});
  const html = shown(model, app);
  has(html, 'OpenAI 官方', 'Claude 官方', '示例甲', '&lt;示例乙&gt;', '密钥已失效', '>添加服务商<');
  lacks(html, sampleKey(), 'fixture-storage-slot', '<示例乙>');
  openProfile(app, P1);
  has(sheet(app), 'https://alpha.example.test/v1/chat/completions', '将发送给 alpha.example.test', '正在使用或作为备用',
    '已保存，留空则保持不变', 'type="password"', 'name="ack"', '载入模型列表');
  lacks(sheet(app), sampleKey(), 'fixture-storage-slot');
  assert.doesNotMatch(sheet(app).match(/<input[^>]*name="key"[^>]*>/)?.[0] || '', /\bvalue=/);
  openProfile(app, P2);
  has(sheet(app), '&lt;示例乙&gt;', 'https://relay.example.test/v1/messages', 'Claude 接口');
  lacks(sheet(app), '<示例乙>', 'name="ack"');
  assert.deepEqual(calls, []);
});

await check('profile editor refuses writes while provider state is missing', async () => {
  const {app, calls} = setup({}, {providers: undefined});
  const html = shown(model, app);
  has(html, '密钥状态未知');
  lacks(html, '>添加服务商<');
  assert.deepEqual(calls, []);
});

await check('profile addition validates all fields and saves without selecting', async () => {
  const {app, calls, asked} = setup({route: 'subscription', apiProfile: ''});
  const form = profileForm();
  const save = () => act(app, 'profile-save', form);
  openProfile(app);
  has(sheet(app), '添加服务商', '仅保存设置');
  await save();
  has(sheet(app), '请输入名称');
  edit(app, 'name', '新连接');
  await save();
  has(sheet(app), '请输入以 https 开头的地址');
  edit(app, 'base', 'https://New.Example.test/v1/chat/completions/');
  await save();
  has(sheet(app), '请输入此服务商的密钥');
  form.elements.key.value = sampleKey();
  edit(app, 'key', form.elements.key.value);
  await save();
  has(sheet(app), '请输入服务商提供的模型名称');
  edit(app, 'model', 'vendor/new-1');
  has(sheet(app), 'https://new.example.test/v1/chat/completions');
  lacks(sheet(app), sampleKey());
  assert.deepEqual(calls, []);
  await save();
  assert.deepEqual(calls, [profileWrite('save', {profile: {id: '', name: '新连接', model: 'vendor/new-1',
    base: 'https://new.example.test/v1', format: 'openai', style: 'chat', key: sampleKey()}}), stateRead]);
  assert.deepEqual(asked, []);
  assert.equal(form.elements.key.value, '');
  assert.equal(app.sheet, null);
  assert.equal(app.S.controls.apiProfile, '');
  assert.equal(app.S.controls.route, 'subscription');
  assert.equal(app.S.apiProfiles.length, rows.length + 1);
  lacks(shown(model, app), sampleKey());
});

await check('a well-known service fills in everything but the key', async () => {
  const {app, calls} = setup();
  openProfile(app);
  const form = profileForm('typed-for-another'), pick = value => act(app, 'vendor', {name: 'vendor', value, form});
  assert.equal(new Set(PRESETS.map(p => p.name)).size, PRESETS.length);
  for (const p of PRESETS) {
    form.elements.key.value = 'typed-for-another';
    pick(p.name);
    assert.equal(form.elements.key.value, '', 'a key never follows to another company');
    assert.equal(canonicalBase(p.base), p.base);
    has(sheet(app), `value="${p.name}" selected`, `value="${p.models[0]}"`, '将发送给 ' + new URL(p.base).hostname);
  }
  // What the gateway sends along for each of them, held to the same list as the direct line.
  const cases = JSON.parse(readFileSync(new URL('./fixtures/thinking_models.json', import.meta.url)));
  for (const p of PRESETS) for (const name of p.models) assert(cases.some(([base, id]) => base === p.base && id === name), name);
  for (const [base, name, extra] of cases) {
    const p = {base, model: name, style: 'chat'}, mimo = base.includes('xiaomimimo');
    assert.deepEqual(thinking(p), extra);
    assert(customModel(name));
    assert.deepEqual(shaped(p, {model: name, max_tokens: 9}), mimo ? {model: name, max_completion_tokens: 9} : {model: name, max_tokens: 9});
  }
  edit(app, 'base', 'https://other.example.test/v1');
  lacks(sheet(app).split('name="format"')[0], ' selected');
  pick('');
  assert.deepEqual([app.ui.draft.name, app.ui.draft.base, app.ui.draft.model], ['', '', '']);
  app.S.apiProfiles.push({...rows[0], id: '5'.repeat(32), name: 'gemini'});
  pick('Gemini');
  assert.equal(app.ui.draft.name, 'Gemini 2');
  form.elements.key.value = sampleKey();
  await act(app, 'profile-save', form);
  const {name, base, models: [model]} = PRESETS[0];
  assert.deepEqual(calls[0], profileWrite('save', {profile: {id: '', name: name + ' 2', model, base, format: 'openai', style: 'chat', key: sampleKey()}}));
  openProfile(app, P2);
  lacks(sheet(app), 'name="vendor"');
});

await check('profile editor requires new credentials when changing endpoint or format', async () => {
  for (const [field, value] of [['base', 'https://other.example.test/v1'], ['format', 'anthropic:messages']]) {
    const {app, calls} = setup();
    openProfile(app, P1);
    edit(app, field, value);
    edit(app, 'ack', true);
    await act(app, 'profile-save', profileForm());
    assert.deepEqual(calls, []);
    has(sheet(app), '重新输入密钥');
    lacks(sheet(app), '已保存，留空则保持不变');
  }
  assert.equal(canonicalBase('https://New.Example.test/v1/chat/completions/'), 'https://new.example.test/v1');
  assert.equal(canonicalBase('http://localhost:19090/v1/responses'), 'http://127.0.0.1:19090/v1');
  for (const base of ['http://example.test/v1', 'https://example.test/v1?foo=bar', 'https://example.test/v1#part',
    'https://user@example.test/v1', 'http://127.0.0.1:18765/v1']) assert.equal(canonicalBase(base), '');
});

await check('inactive profile edit opens with a blank key and cannot move the saved address without a new key', async () => {
  const {app, calls} = setup();
  openProfile(app, P2);
  has(sheet(app), rows[1].base, rows[1].model, '已保存，留空则保持不变');
  assert.doesNotMatch(sheet(app).match(/<input[^>]*name="key"[^>]*>/)?.[0] || '', /\bvalue=/);
  edit(app, 'base', 'https://moved.example.test/v1');
  await act(app, 'profile-save', profileForm());
  has(sheet(app), '重新输入密钥');
  assert.deepEqual(calls, []);
  assert.equal(app.S.controls.apiProfile, P1);
  app.close();
  openProfile(app, P2);
  has(sheet(app), rows[1].base, rows[1].model);
});

await check('editing active profile clears the acknowledgment on every edit', async () => {
  const {app, calls} = setup();
  openProfile(app, P1);
  edit(app, 'model', 'vendor/model-9');
  await act(app, 'profile-save', profileForm());
  has(sheet(app), '请核对地址并勾选确认');
  assert.deepEqual(calls, []);
  for (const [field, value] of [['name', '示例甲'], ['base', rows[0].base], ['model', 'vendor/model-8'], ['format', 'openai:chat'], ['key', sampleKey()]]) {
    edit(app, 'ack', true);
    edit(app, field, value);
    assert.equal(app.ui.draft.ack, false);
  }
  edit(app, 'ack', true);
  await act(app, 'profile-save', profileForm());
  assert.deepEqual(calls, [profileWrite('save', {profile: {id: P1, name: '示例甲', model: 'vendor/model-8',
    base: rows[0].base, format: 'openai', style: 'chat', key: ''}}), stateRead]);
  assert.equal(app.S.controls.apiProfile, P1);
  assert.equal(app.sheet, null);
});

await check('active profile refusal hides raw errors and preserves every entered field', async () => {
  const {app, calls} = setup();
  const form = profileForm(sampleKey());
  openProfile(app, P1);
  edit(app, 'name', '编辑中的连接');
  edit(app, 'base', 'https://moved.example.test/v1');
  edit(app, 'format', 'openai:responses');
  edit(app, 'model', 'vendor/model-8');
  edit(app, 'key', form.elements.key.value);
  edit(app, 'ack', true);
  app.respond = () => { throw Error('上游拒绝 ' + sampleKey()); };
  await act(app, 'profile-save', form);
  has(sheet(app), '无法保存。请检查地址、模型和密钥', '编辑中的连接', 'https://moved.example.test/v1/responses', 'vendor/model-8');
  lacks(sheet(app), sampleKey(), '上游拒绝');
  assert.equal(form.elements.key.value, sampleKey());
  assert.equal(app.ui.draft.format, 'openai:responses');
  assert.equal(calls.length, 1);
  assert.equal(app.S.controls.apiProfile, P1);
});

await check('a profile version conflict requires a new submit before sending another write', async () => {
  const {app, calls, apply, stored} = setup();
  openProfile(app, P1);
  edit(app, 'model', 'vendor/edited');
  edit(app, 'ack', true);
  stored().controlVersion++;
  app.respond = (route, body) => {
    if (route === 'api-profile' && body.version !== stored().controlVersion) throw Error('设置已被更新，请刷新后再改。');
    return apply(route, body);
  };
  await act(app, 'profile-save', profileForm());
  const profile = {id: P1, name: rows[0].name, model: 'vendor/edited', base: rows[0].base, format: 'openai', style: 'chat', key: ''};
  assert.deepEqual(calls.filter(([route]) => route === 'api-profile'), [profileWrite('save', {profile})]);
  assert.equal(stored().apiProfiles[0].model, rows[0].model);
  has(sheet(app), 'vendor/edited', '设置');
});

await check('profile version conflict explains the refusal and preserves the entered draft', async () => {
  const {app, calls} = setup();
  openProfile(app, P1);
  edit(app, 'model', 'vendor/edited');
  edit(app, 'ack', true);
  app.respond = route => {
    if (route === 'state') return {...app.S, controlVersion: VERSION + 1};
    throw Error('设置已被更新，请刷新后再改。');
  };
  await act(app, 'profile-save', profileForm());
  const profile = {id: P1, name: rows[0].name, model: 'vendor/edited', base: rows[0].base, format: 'openai', style: 'chat', key: ''};
  assert.deepEqual(calls[0], profileWrite('save', {profile}));
  has(sheet(app), 'vendor/edited');
  assert.match(sheet(app), /设置已在其他位置更改，现已重新载入。请重试|设置已被更新，请刷新后再改/);
  assert.equal(app.S.apiProfiles.find(row => row.id === P1).model, rows[0].model);
});

await check('profile copy starts independently with an empty password and keeps the selected profile', async () => {
  const {app, calls} = setup();
  openProfile(app, P2);
  await act(app, 'profile-copy');
  has(sheet(app), '复制服务商', '&lt;示例乙&gt; 副本', rows[1].base, rows[1].model);
  lacks(sheet(app), 'name="ack"', '已保存，留空则保持不变', sampleKey());
  assert.doesNotMatch(sheet(app).match(/<input[^>]*name="key"[^>]*>/)?.[0] || '', /\bvalue=/);
  await act(app, 'profile-save', profileForm());
  assert.deepEqual(calls, []);
  await act(app, 'profile-save', profileForm(sampleKey()));
  assert.deepEqual(calls, [profileWrite('save', {profile: {id: '', name: rows[1].name + ' 副本',
    model: rows[1].model, base: rows[1].base, format: rows[1].format, style: rows[1].style, key: sampleKey()}}), stateRead]);
  assert.equal(app.S.controls.apiProfile, P1);
  assert.equal(app.S.apiProfiles.length, rows.length + 1);
});

await check('profile switching and removal require separate confirmations', async () => {
  const {app, calls, asked} = setup();
  openProfile(app, P1);
  await act(app, 'profile-remove');
  has(sheet(app), '正在使用此服务商。请先切换到其他服务商，再删除');
  assert.deepEqual(calls, []);
  assert.deepEqual(asked, []);
  app.close();

  app.answer = false;
  await act(app, 'pay', element(P2));
  assert.deepEqual(calls, []);
  selected(shown(model, app), 'data-change="pay"', P1);
  has(asked[0].text, 'relay.example.test');
  app.answer = true;
  await act(app, 'pay', element(P2));
  assert.deepEqual(calls.splice(0), [controlsWrite({apiProfile: P2}, VERSION, {}), stateRead]);
  selected(shown(model, app), 'data-change="pay"', P2);
  assert.deepEqual(app.S.apiProfiles, rows);
  await act(app, 'pay', element(P3));
  assert.deepEqual(calls, []);
  has(sheet(app), '密钥已失效。请重新输入后再选用');

  app.answer = false;
  openProfile(app, P1);
  await act(app, 'profile-remove');
  assert.deepEqual(calls, []);
  has(asked.at(-1).title, '删除', '示例甲');
  app.answer = true;
  await act(app, 'profile-remove');
  await turn();
  assert.deepEqual(calls, [profileWrite('remove', {id: P1}, VERSION + 1), stateRead]);
  lacks(shown(model, app), rows[0].name);
  assert.deepEqual(app.S.apiProfiles.map(row => row.id), [P2, P3]);
  assert.equal(app.S.controls.apiProfile, P2);
});

await check('profile testing asks about cost, sends one request and never switches', async () => {
  const {app, calls, asked} = setup();
  const test = id => act(app, 'profile-test', element('', id));
  app.answer = false;
  await test(P2);
  assert.deepEqual(calls, []);
  has(asked[0].text, 'relay.example.test', '按用量计费', '不会发送聊天内容', '不会更改当前设置');
  app.answer = true;
  let release;
  app.respond = () => new Promise(resolve => { release = resolve; });
  const first = test(P2);
  await turn();
  has(shown(model, app), '正在等待响应');
  assert(app.note('test').busy);
  await test(P2);
  const pending = calls.length;
  release({ok: true, latency: 230.4, reply: '<示例回复>'});
  await first;
  assert.equal(pending, 1);
  assert.deepEqual(calls, [['profile-test', {id: P2, version: VERSION}]]);
  has(shown(model, app), '测试成功', '&lt;示例回复&gt;', '0.2 秒');
  lacks(shown(model, app), '<示例回复>');
  assert.equal(app.S.controls.apiProfile, P1);
  assert(!app.note('test').busy);

  app.respond = () => ({ok: false, message: '密钥无效或没有权限（HTTP 401），请编辑这套配置。'});
  await test(P2);
  has(shown(model, app), '测试失败：密钥无效', 'HTTP 401');
  app.respond = () => { throw Error('本机模型服务没有响应，请先在连接页检查连接。'); };
  await test(P2);
  has(shown(model, app), '无法测试：本机模型服务没有响应');
  app.respond = () => { throw Error(RAW); };
  await test(P2);
  has(shown(model, app), '无法测试：没有响应');
  lacks(shown(model, app), 'fixture upstream detail');
  const before = calls.length;
  await test(P3);
  assert.equal(calls.length, before);
  has(shown(model, app), '密钥已失效。请选择“设置”并重新输入');
});

await check('official provider setup validates, clears keys and records exact provider changes', async () => {
  const {app, calls, apply} = setup({apiProfile: '', apiProvider: 'openai', route: 'api', apiStyle: 'chat'});
  app.respond = (route, body) => route === 'model-options'
    ? {subscription: ['gpt-fixture'], api: ['gpt-5-mini'], anthropic: ['claude-fixture']}
    : apply(route, body);
  await act(app, 'pay', element('anthropic'));
  const form = profileForm();
  edit(app, 'model', 'claude-fixture');
  await act(app, 'official-save', form);
  assert.deepEqual(calls, []);
  has(sheet(app), '请粘贴密钥');
  form.elements.key.value = officialKey('openai');
  await act(app, 'official-save', form);
  assert.deepEqual(calls, []);
  has(sheet(app), '格式不正确');
  form.elements.key.value = officialKey('anthropic');
  edit(app, 'key', form.elements.key.value);
  lacks(sheet(app), form.elements.key.value);
  await act(app, 'official-save', form);
  await turn();
  assert.deepEqual(calls.splice(0), [
    controlsWrite({claudeModel: 'claude-fixture', apiProvider: 'anthropic'}, VERSION, {anthropic: officialKey('anthropic')}),
    stateRead, ['model-options', {}],
  ]);
  assert.equal(form.elements.key.value, '');
  assert.equal(app.sheet, null);
  assert.equal(app.S.controls.route, 'api');
  assert.equal(app.S.controls.apiProvider, 'anthropic');
  lacks(shown(model, app), officialKey('anthropic'));

  act(app, 'official', element('', 'openai'));
  edit(app, 'style', 'responses');
  edit(app, 'model', 'gpt-5-mini');
  form.elements.key.value = officialKey('openai');
  await act(app, 'official-save', form);
  await turn();
  assert.deepEqual(calls.splice(0), [
    controlsWrite({apiModel: 'gpt-5-mini', apiStyle: 'responses'}, VERSION + 1, {openai: officialKey('openai')}),
    stateRead, ['model-options', {}],
  ]);
  assert.equal(form.elements.key.value, '');
  assert.equal(app.S.controls.apiProvider, 'anthropic');
  await act(app, 'pay', element('openai'));
  await act(app, 'backup', {checked: true});
  await act(app, 'pay', element('anthropic'));
  assert.deepEqual(calls, [
    controlsWrite({apiProvider: 'openai', apiProfile: ''}, VERSION + 2, {}), stateRead,
    controlsWrite({route: 'auto', paidFirst: true}, VERSION + 3, {}), stateRead,
    controlsWrite({apiProvider: 'anthropic', apiProfile: ''}, VERSION + 4, {}), stateRead,
  ]);
  assert.deepEqual(app.S.providers, {openai: true, anthropic: true});
  assert.equal(app.S.controls.apiProvider, 'anthropic');
  assert.equal(app.S.controls.route, 'auto');
  lacks(shown(model, app), officialKey('openai'), officialKey('anthropic'));
});

await check('the official sheet says who receives the chat and that saving counts at once', async () => {
  // The sheet is the question: it names the recipient and has its own cancel.
  const {app, calls} = setup({apiProfile: '', apiProvider: 'openai', apiStyle: 'chat', route: 'auto'});
  act(app, 'official', element('', 'openai'));
  has(sheet(app), '保存后立即生效', 'api.openai.com', '按用量计费', 'data-do="sheet-no"');
  edit(app, 'model', 'gpt-fixture-replacement');
  edit(app, 'style', 'responses');
  assert.deepEqual(calls, []);
  lacks(sheet(app), officialKey('openai'));
});

await check('advanced reply limit has an exact route and usage limits confirm before silencing', async () => {
  const {app, calls, asked, apply} = setup();
  app.ws = clone(responses['ws-state']);
  app.ws.limits.ranges.push({name: 'message_age_seconds', default: 180, minimum: 30, maximum: 900});
  app.respond = (route, body) => route === 'ws-limits' ? {limits: app.ws.limits} : apply(route, body);
  const original = globalThis.location;
  globalThis.location = {origin: 'http://127.0.0.1:19090'};
  try {
    has(advanced(app), '单条私聊长度上限', '适用于群聊和私聊。私聊最短为 10 分钟。', '~/Library/Application Support/ALuo/data-live/live.json', '钥匙串');
    Object.assign(app.S, {platform: 'Windows', unavailable: ['自我更新']});
    has(advanced(app), '%LOCALAPPDATA%\\Dafeiyu\\data-live\\live.json', '当前 Windows 用户');
    lacks(advanced(app), 'Library', '钥匙串');
    app.S.platform = 'Docker';
    has(advanced(app), '/data/data-live/live.json');
    lacks(advanced(app), 'Library', 'LOCALAPPDATA');
    delete app.S.platform;
    delete app.S.unavailable;
  }
  finally {
    if (original === undefined) delete globalThis.location;
    else globalThis.location = original;
  }
  await advancedActions.limit(app, {value: '280', closest: () => ({dataset: {key: 'limits.reply_chars'}})});
  await turn();
  assert.deepEqual(calls.splice(0), [['ws-limits', {patch: {reply_chars: 280}, open: []}]]);
  app.answer = false;
  await usage.actions.daily(app, element('0'));
  assert.deepEqual(calls, []);
  has(asked[0].text, '群聊和私聊均不回复');
  app.answer = true;
  await usage.actions.daily(app, element('0'));
  await turn();
  assert.deepEqual(calls, [['settings', {room: ROOM, patch: {daily: 0}}], stateRead]);
});

const passed = total - failures.length;
console.log('Controls ' + passed + '/' + total + ' passed' + (failures.length ? ' | FAILED: ' + failures.join(', ') : '.'));
process.exit(failures.length ? 1 : 0);

{ // A line without a gateway has nothing to report. Only a missing gateway is a fault.
  const {present} = await import('../web/ui-model-facts.mjs');
  const at = lane => present({S: {modelLink: null, session: {lane, model: 'home-model'}, controls: {route: 'api', apiProvider: 'openai'}, providers: {}}, now: 0});
  for (const lane of ['local', 'terra', 'claude', 'custom']) assert.deepEqual([at(lane).tone, at(lane).head], ['ok', '正在使用 home-model']);
  assert.equal(at('plan').tone, 'bad');
}
