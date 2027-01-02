// Where everything in the workbench lives, on synthetic data and without a browser.
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {createApp} from '../web/ui-store.mjs';
import {HER, SETTINGS, resolve} from '../web/ui-router.mjs';
import {createApi} from './fixtures/ui-preview.mjs';

const read = name => JSON.parse(readFileSync(new URL(`./fixtures/${name}.json`, import.meta.url), 'utf8')), ROOM = '100200301';
/** A connected evening, as in scripts/ui_preview.py --scenario live. */
const fixture = () => {
  const data = read('ui_state'), more = read('ui_live');
  for (const [key, value] of Object.entries(more.state)) data[key] = value && typeof value === 'object' && !Array.isArray(value) ? {...data[key], ...value} : value;
  return Object.assign(data, {paused: false, responses: {...data.responses, ...more.responses}});
};
const has = (text, ...words) => { for (const word of words) assert(String(text).includes(word), 'missing: ' + word); };
const lacks = (text, ...words) => { for (const word of words) assert(!String(text).includes(word), 'still there: ' + word); };
/** One page the way ui-main.mjs would draw it. change(data) edits the synthetic state first. */
async function open(hash, change = () => {}) {
  const data = fixture();
  change(data);
  const route = resolve(hash), service = createApi(data), calls = [];
  const app = createApp({api: (to, body) => { calls.push([to, body]); return service(to, body); }});
  Object.assign(app, {look: '', open(view, more = {}) { app.sheet = {view, ...more}; }, close() { app.sheet = null; }, go() {}, confirm: async () => true});
  await app.refresh();
  app.room = app.S.current?.room;
  app.route = route;
  const name = route.page === 'her' || route.page === 'settings' ? route.part || 'index' : route.page, page = (await import(`../web/ui-${name}.mjs`)).default;
  page.enter?.(app, route);
  await app.workshop();
  await new Promise(done => setTimeout(done, 500));
  const text = () => { const {title, sub, tools, bar, list, body, side} = page.view(app); return [title, sub, tools, bar, list, body, side].map(x => x ?? '').join(' '); };
  return {app, page, calls, text};
}

globalThis.window = {};
globalThis.location = {origin: 'http://127.0.0.1:18765'};
const checks = [];
const check = (name, test) => checks.push([name, test]);

/** Every setting and every thing to look at, with the one page that holds it. */
const HOMES = {
  home: ['data-do="pause"', '待处理', '最近发言', '今日额度已用', '可供更新'],
  'settings/chats': ['参与方式', 'data-change="mode"', 'data-do="chats-choose"', 'data-save="controls.shield"'],
  'settings/chats/friends': ['data-change="switch"', 'data-save="controls.visit"', 'data-save="controls.errand"', 'data-save="settings.privateDailyLimit"', 'data-save="settings.privatePerPersonDaily"', 'data-change="chats-others"', 'data-change="chats-friend"'],
  'settings/groups': ['data-change="govern"', 'data-save="controls.moderateMute"', 'data-save="controls.moderateRecall"', 'data-save="controls.moderateRelease"', 'settings.moderation.muteMaxMinutes', 'settings.moderation.perPersonDaily', 'settings.moderation.perHour', '禁言中的成员', '最近操作', '各群聊的权限'],
  'settings/model': ['data-do="swap"', 'data-do="authorize"', 'data-change="channelModel"', '付费接口', 'data-do="profile"', 'data-change="backup"', 'data-change="retry"', 'data-save="controls.cooldown"', 'data-change="hearing"'],
  'settings/usage': ['今日已用', '最近两周', 'data-change="daily"', 'data-change="tokens"', '跟你聊', '自动改进', 'data-change="spend-cap"', 'data-do="spend-more"', '技术细节'],
  'settings/system': ['运行状态', '软件更新', 'data-do="restart"', 'data-do="rollback"', '自我更新记录', '过期消息', '单次回复限制', '单条私聊长度上限', 'data-change="media"'],
  'her/persona': ['data-do="cast-look"', 'data-do="cast-new"', 'data-do="cast-name"', 'data-do="qq-pick"', 'data-do="qq-now"', 'data-change="cast-scene"', 'data-change="cast-accent"', 'data-do="cast-first"', 'data-arg="persona"', 'data-arg="manner"', 'data-do="cast-line"', 'data-do="taste"', 'data-arg="overlay"', 'data-do="owner"', 'data-arg="relationship"', '从聊天中学到的', 'note|', 'remove|', 'undo|', 'reset|'],
  'her/voice': ['data-change="join"', '仅点名回复', '#settings/chats', 'data-change="poke"', '临时在线', '疲劳值', 'data-do="slot-add"', 'data-do="city"'],
  'her/memory': ['日记', 'data-do="diary-clear"', '认识的人', 'data-save="settings.auto"', 'data-save="controls.background"'],
  'her/emoji': ['data-save="controls.stickers"', 'data-change="shelf"', 'data-do="pick"', 'data-save="controls.collect"', 'data-save="controls.review"', '每天整理', '占用空间上限'],
  'her/interests': ['data-save="settings.share"', 'settings.shareDaily', 'data-save="controls.bili_card"', 'data-do="share-now"', '最近浏览', 'data-change="place"', 'data-do="feed"', '联网搜索', 'data-change="watch"', '可能增加费用'],
  'skills/more': ['权限和记录', 'data-change="all-switch"', '可以查什么', '已授予的权限'],
  'skills/known': ['他会的'],
};
const busy = d => {
  const {now} = d;
  d.cast = [{id: 'demo', builtin: true, name: '示例', calls: ['示例'], pronoun: '他', origin: '', persona: '爱笑', manner: '短句', relationship: '朋友', examples: [{when: '有人说饿', say: '去吃'}], tastes: [{topic: '动漫', stance: '喜欢', also: []}], theme: {scene: 'sea', accent: '#2f6fe0'}, pictures: {}, uploaded: {}}];
  d.character = {id: 'demo', name: '示例', theme: d.cast[0].theme, pictures: {}};
  Object.assign(d.settings, {share: true, auto: true, privateDailyLimit: true, privatePerPersonDaily: 60});
  Object.assign(d.controls, {visit: true, errand: 'owner', watch: false, hearing: '', route: 'auto'});
  Object.assign(d, {fatigue: {on: true, value: 40, resting: false}, news: {version: '9.9.9'}, hearing: [], selfVoice: {at: now - 60, note: '少说一点', add: ['有人说饿 → 去吃'], undo: true, dropped: 0}});
  d.current.cooldowns = [{kind: 'share', until: now + 600}];
};
/** Every address that was ever in the sidebar, in the documents or in a saved bookmark, and where it leads now. */
const ADDRESSES = {
  home: 'home', chat: 'chat', private: 'private', her: 'her', skills: 'skills', settings: 'settings',
  'her/persona': 'her/persona', 'her/voice': 'her/voice', 'her/rhythm': 'her/voice', 'her/schedule': 'her/voice', 'her/memory': 'her/memory', 'her/emoji': 'her/emoji', 'her/interests': 'her/interests', 'her/skills': 'skills',
  'settings/usage': 'settings/usage', 'settings/model': 'settings/model', 'settings/chats': 'settings/chats', 'settings/chats/friends': 'settings/chats/friends', 'settings/groups': 'settings/groups', 'settings/phone': 'settings/phone', 'settings/system': 'settings/system',
  'skills/chat': 'skills/chat', 'skills/known': 'skills/known', 'skills/more': 'skills/more', 'skills/active': 'skills/known', 'skills/grants': 'skills/more', 'skills/history': 'skills/more',
  'chat/private': 'private', memory: 'her/memory', grow: 'skills/more', browse: 'her/interests', emoji: 'her/emoji', persona: 'her/persona', supervision: 'settings/groups', connection: 'settings/model', library: 'her/interests', 'library/emoji': 'her/emoji',
  'settings/persona': 'her/persona', 'settings/moderation': 'settings/groups', 'settings/service': 'settings/system', workshop: 'skills', 'workshop/active': 'skills/known', 'workshop/abilities': 'skills/known', 'workshop/history': 'skills/more', 'workshop/jobs': 'skills/known',
  'workshop/tools': 'skills/known', 'workshop/grants': 'skills/more', 'workshop/faults': 'skills/known', 'workshop/self': 'skills/more', 'workshop/overlay': 'her/persona', 'workshop/quota': 'settings/usage',
};
check('every old address opens the page that holds its contents now', () => {
  for (const [from, to] of Object.entries(ADDRESSES)) assert.equal(resolve(from).hash, to, from);
});

check('everything that moved has one home', async () => {
  const seen = {}, lost = [];
  for (const hash of Object.keys(HOMES)) {
    const {app, text} = await open(hash, busy);
    app.ws.spend = {cap: 2, talk: {usd: .1, tokens: 1, unpriced: 0}, auto: {usd: 2, tokens: 1, unpriced: 0, cap_usd: 2, cap_tokens: 1, left: 0}, subscription: false};
    Object.assign(app.S.usage, {mode: 'usd', usd: 1, daily_usd: 5, unpriced_tokens: 500});
    seen[hash] = text();
  }
  for (const [hash, parts] of Object.entries(HOMES)) for (const part of parts) if (!seen[hash].includes(part)) lost.push(`${hash}: ${part}`);
  for (const [hash, parts] of Object.entries(HOMES)) for (const part of parts) if (/^data-(save|change)=/.test(part))
    for (const [other, text] of Object.entries(seen)) if (other !== hash && !other.startsWith(hash + '/') && text.includes(part)) lost.push(`${part} is also on ${other}`);
  assert.deepEqual(lost, []);
});

check('what waits for an answer is one line until it is opened', async () => {
  const text = (await open('home')).text();
  has(text, '<details class="fold"', 'data-do="todo-yes"');
  assert(text.indexOf('<details class="fold"') < text.indexOf('data-do="todo-yes"'));
  assert.equal(text.match(/class="todo"/g).length, text.match(/data-key="open-/g).length);
});

check('the first visit asks one thing at a time, and ends in the chosen group', async () => {
  const {setupActions: act} = await import('../web/ui-setup.mjs');
  const {app, page, calls} = await open('home', d => { d.connected = true; d.current.lines = []; d.recent = []; for (const r of d.rooms) Object.assign(r, {sent: 0, preview: ''}); });
  const screen = () => String(page.view(app).body), head = () => screen().match(/<h2>([^<]*)/)[1];
  Object.assign(app, {picked: true, peeks: new Map(), found: {bot: {id: '1', name: '小号'}, friends: [{id: 'f1', name: '星河'}], groups: [{id: 'g1', name: '散步'}]}});
  app.setup = {step: 'qq'};
  assert(page.view(app).alone, 'nothing else is offered');
  assert.equal(head(), '连接 QQ'); has(screen(), '登录小号', 'name="token"', '<details class="fold"');
  assert(screen().indexOf('<details') < screen().indexOf('name="url"'), 'the address is put away');
  app.setup = {step: 'people'};
  app.choice = {owner: '', typed: '', byHand: false, name: '', pronoun: 'TA', groups: new Set(), sole: false, at: 'owner', q: {}, error: ''};
  assert.equal(head(), '选择主人'); lacks(screen(), 'setup-group', 'setup-sole');
  act['setup-next'](app); has(screen(), '请选择主人。');
  act['setup-owner'](app, {value: 'f1'}); act['setup-next'](app);
  assert.equal(head(), '选择群聊'); lacks(screen(), 'setup-owner"', 'name="pronoun"');
  act['setup-back'](app); assert.equal(head(), '选择主人'); has(screen(), 'value="星河"'); act['setup-next'](app);
  await act['setup-save'](app); has(screen(), '请至少选择一个群聊。');
  act['setup-group'](app, {checked: true, dataset: {arg: 'g1'}}); await act['setup-save'](app); has(screen(), '请确认没有其他机器人');
  assert(!calls.some(([route]) => route === 'setup-save'));
  app.setup = {step: 'model'}; app.S.modelLink = null;
  assert.equal(head(), '连接模型'); has(screen(), '稍后再说', '连接模型前不会回复');
  app.S.modelLink = {available: true, selected: 'api'};
  assert.equal(head(), '一切就绪'); has(screen(), `去“${app.S.rooms[0].alias}”@ 一下。`); lacks(screen(), 'class="talk"');
  app.peeks.set(app.S.rooms.find(r => r.room !== app.S.current.room).room, {turns: [{ts: app.now, lines: [{mid: '5', text: '来啦', side: 'self'}]}]});
  has(screen(), 'class="talk"', '来啦');
});

check('a paused group says so in the chat and goes on with one press', async () => {
  const quiet = await open('chat/' + ROOM, d => { d.current.mode = d.rooms[0].mode = 'mute'; });
  has(quiet.text(), '已暂停', 'data-do="resume"');
  quiet.calls.length = 0;
  await quiet.page.actions.resume(quiet.app);
  assert.deepEqual(quiet.calls[0], ['mode', {room: ROOM, mode: 'auto'}]);
  lacks((await open('chat/' + ROOM)).text(), 'data-do="resume"');
});

check('a switch that stops something else is named where that happens', async () => {
  const off = d => { d.settings.auto = false; d.controls.visit = true; };
  has((await open('settings/chats/friends', off)).text(), '自动学习已关闭', '#her/memory');
  has((await open('her/memory', off)).text(), '已停止记录群友、写日记、整理旧表情、自行制作工具和主动私聊。');
  has((await open('settings/system')).text(), '处理表情和图片', '也不识别语音和视频');
});

check('five places are always in view, on a computer and on a phone', async () => {
  const {nav, tabs} = await import('../web/ui-nav.mjs'), {column} = await import('../web/ui-sections.mjs'), names = ['首页', '聊天', '角色', '能力', '设置'];
  for (const hash of ['home', 'chat', 'chat/' + ROOM, 'private', 'her/memory', 'skills/more', 'settings/usage']) {
    const {app} = await open(hash), menu = String(nav(app)), bottom = String(tabs(app));
    assert.deepEqual([...menu.matchAll(/<a class="nav" href="#([^"]*)"/g)].map(x => x[1]), ['home', 'chat', 'her', 'skills', 'settings', ...app.S.rooms.map(r => 'chat/' + r.room), 'private'], hash);
    for (const text of [menu, bottom]) { has(text, ...names); assert.equal(text.match(/aria-current="page"/g).length, 1, hash); }
  }
  for (const [hash, pages] of [['her/memory', HER], ['settings/usage', SETTINGS]]) {
    const list = String(column((await open(hash)).app)), page = hash.split('/')[0];
    assert.deepEqual([...list.matchAll(/href="#([^"]*)"/g)].map(x => x[1]), pages.map(([id]) => page + '/' + id));
    assert.equal(list.match(/aria-current="true"/g).length, 1);
    lacks(list, 'undefined', 'NaN');
  }
});

check('every state with a reason also has a way on', async () => {
  for (const [change, to] of [[d => { d.schedulePhase = 'sleep'; }, '#her/voice'], [d => { d.fatigue = {on: true, value: 90, resting: true, until: d.now + 900}; }, '#her/voice'], [d => { d.enabled = 0; }, '#settings/chats']])
    has((await open('home', change)).text(), `data-lens href="${to}"`);
});

let passed = 0;
for (const [name, test] of checks) {
  try { await test(); passed++; } catch (error) { console.error(`${name}: ${error.message}\n${String(error.stack).split('\n').slice(1, 4).join('\n')}`); }
}
console.log(`Structure: ${passed} of ${checks.length} checks passed.`);
process.exit(passed === checks.length ? 0 : 1);
