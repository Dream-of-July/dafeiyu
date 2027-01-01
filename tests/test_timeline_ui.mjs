// What a message may show, in a group, in the panel beside it and in a private chat. Plain Node, synthetic data only.
import assert from 'node:assert/strict';
import {content, local, parts, photos, thread, typing, words} from '../web/ui-bubbles.mjs';
import {createApp} from '../web/ui-store.mjs';
import chat from '../web/ui-chat.mjs';
import privately from '../web/ui-private.mjs';
import {broken} from '../web/ui-bubbles.mjs';
import {named, plain, reasons} from '../web/ui-why.mjs';

const failures = [];
async function check(name, work) {
  try { await work(); } catch (error) { failures.push(`${name}\n  ${error.message.split('\n').slice(0, 12).join('\n  ')}`); }
}
const count = (text, pattern) => (String(text).match(pattern) || []).length;
const has = (text, ...wanted) => { for (const w of wanted) assert(String(text).includes(w), 'missing: ' + w); };
const lacks = (text, ...banned) => { for (const b of banned) assert(!String(text).includes(b), 'must not appear: ' + b); };

const NOW = 1700000010, ZONE = 'Asia/Shanghai';
const clip = '/clip/' + 'a'.repeat(64), card = 'https://www.bilibili.com/video/BV1xx411c7mD', photo = '/media/' + 'b'.repeat(64);
const line = {mid: 'm1', seq: 1, name: '甲', speaker: 'p1', side: 'human', ts: 1700000000, body: '@蓝莓 [视频] 一起看', parts: [
  {kind: 'at', label: '蓝莓'}, {kind: 'at', label: '@蓝莓'}, {kind: 'reply', label: '小明', detail: '<老消息>'},
  {kind: 'video', label: '视频', url: clip}, {kind: 'video', label: '视频', url: clip},
  {kind: 'card', label: '公开视频', link: card}, {kind: 'file', label: '资料.pdf', detail: '文件'},
  {kind: 'audio', label: '语音', url: clip}]};
const poke = {mid: 'n1', side: 'system', kind: 'notice', ts: line.ts, body: '', parts: [{kind: 'poke', label: '小蓝戳了戳小白'}]};
const recalled = {...line, mid: 'm2', recalled: true, basis: ['机密'], body: '撤回前内容', images: [photo], parts: [...line.parts, {kind: 'recall', label: '甲撤回了一条消息'}]};
const render = value => String(content(value, {pick: 'line'}));
const group = (...lines) => String(thread(lines, {now: NOW, zone: ZONE, pick: 'line', person: 'person'}));

await check('quotes, mentions, files and players', () => {
  const html = render(line);
  assert.equal(count(html, /@蓝莓/g), 1);
  assert.equal(count(html, /<video /g), 1);
  assert.equal(count(html, /<audio /g), 1);
  for (const player of html.match(/<(?:video|audio) [^>]*>/g)) {
    assert.match(player, / controls /);
    assert.match(player, / preload="none"/);
    assert(player.includes(`src="${clip}"`) && player.includes(`data-hold="${clip}"`), 'a redraw must not restart it');
  }
  lacks(html, 'autoplay', '[视频]', '〔非文字消息〕', '<老消息>');
  has(html, '资料.pdf', '&lt;老消息&gt;', '小明', '一起看', 'data-do="line"', 'data-arg="m1"');
  has(html, 'rel="noopener noreferrer"', 'referrerpolicy="no-referrer"', `href="${card}"`);
  lacks(html, `src="${card}"`);
  has(render({...line, body: '旧消息', parts: undefined}), '旧消息');
  assert.equal(words({side: 'human', body: ''}), '〔非文字消息〕');
  assert.deepEqual(parts(line).map(p => p.kind), ['at', 'reply', 'video', 'card', 'file', 'audio']);
  assert.deepEqual(parts({parts: 'text'}), []);
  assert.deepEqual(parts({parts: [null, 7, {}, {kind: 'constructor'}, {kind: '__proto__', label: 'x'}, {kind: 'script', label: 'x'}]}), []);
});

await check('pokes and recalls are notices without what was said', () => {
  for (const item of [poke, recalled]) {
    const html = group(item);
    has(html, 'class="notice"', item.parts.at(-1).label);
    assert.doesNotMatch(html, /bubble|who-pic|who-name|<img|<video|<audio|<a |<button|机密|撤回前内容|资料|小明|蓝莓/);
    assert.equal(words(item), '');
    assert.deepEqual(photos(item), []);
  }
  assert.equal(render(recalled), '');
  has(group({...recalled, parts: []}), '撤回了一条消息');
  has(group({...poke, parts: [{kind: 'recall', label: '甲 撤回了一条消息'}]}), '甲 撤回了一条消息');
  has(group({...poke, parts: [{kind: 'poke', label: '<b>甲</b>戳了戳乙'}]}), '&lt;b&gt;甲&lt;/b&gt;戳了戳乙');
});

await check('unsafe clip addresses', () => {
  for (const url of ['https://example.test/' + clip, '//host/clip/test', clip + '?x=1', clip + '#z', clip + '\n', '/clip/../data', '/api/state',
    'data:text/plain,secret', 'javascript:window.alert(0)', '/clip/' + 'b'.repeat(63), `${clip}" onerror="alert(1)`]) {
    for (const kind of ['video', 'audio']) {
      const html = render({...line, body: '[视频]', parts: [{kind, url}]});
      lacks(html, '<video', '<audio', url, 'onerror');
      has(html, '无法播放');
    }
  }
});

await check('unsafe card addresses', () => {
  for (const link of ['https://b23.tv@evil.invalid/test', 'https://b23.tv/abc?code=secret', 'https://b23.tv/video/BV1xx411c7mD', 'https://www.bilibili.com.evil/video/BV1xx411c7mD',
    'http://b23.tv/abc', '//b23.tv/abc', 'https://b23.tv/abc/../test', 'https://b23.tv/abc\n', 'javascript:alert(1)//https://b23.tv/abc']) {
    const html = render({...line, body: '[分享] ' + link, parts: [{kind: 'card', label: '<svg onload=alert(1)>', detail: 'https://site.example/key 12345678', link}]});
    lacks(html, 'href=', '<svg onload=', 'site.example', '12345678');
  }
  has(render({...line, body: '[分享]', parts: [{kind: 'card', link: 'https://b23.tv/abc'}]}), 'href="https://b23.tv/abc"');
  lacks(render({...line, body: '看这个', parts: [{kind: 'file', label: '表格', link: 'https://b23.tv/abc'}]}), 'href=');
});

await check('only pictures kept on this machine', () => {
  for (const src of ['/hidden', 'https://example.test/a.png', '//host/a.png', photo + '?x=1', '/media/../data', 'data:image/png;base64,AAAA', '/api/state', 7, null]) {
    assert.equal(local(src), '');
    lacks(render({...line, parts: [], images: [src]}), '<img');
    lacks(group({...line, parts: [], avatar: src}), '<img');
  }
  const html = render({...line, body: '[图片]', parts: [], images: [photo, '/media/' + 'c'.repeat(64)]});
  assert.equal(count(html, /<img /g), 2);
  assert.equal(count(html, /data-do="zoom"/g), 2);
  lacks(html, '[图片]');
  assert.deepEqual(photos({images: 'text'}), []);
});

await check('escaping, long numbers and CQ codes', () => {
  const hostile = `"><img src=x onerror=alert(1)>'&`;
  const html = group({...line, mid: hostile, name: hostile, speaker: hostile, body: hostile,
    parts: ['at', 'reply', 'file', 'card', 'video', 'other'].map(kind => ({kind, label: hostile + kind, detail: hostile}))});
  lacks(html, '<img', hostile);
  has(html, '&quot;&gt;&lt;img src=x onerror=alert(1)&gt;&#39;&amp;');
  const hidden = render({...line, body: '[CQ:reply,id=987654321] @987654321', parts: [{kind: 'reply', label: '987654321'}, {kind: 'at', label: '987654321'}]});
  lacks(hidden, '987654321', 'CQ:');
  has(hidden, '昵称未同步');
  for (const label of ['QQ 12345678', '[CQ:at,qq=1]', 'https://site.example/k', 'file:///Users/a', 'C:\\secret\\a.txt', '甲\u202e乙\u0000']) {
    assert.doesNotMatch(render({...line, body: '', parts: [{kind: 'file', label, detail: label}]}), /12345678|CQ:|site\.example|Users|secret|[\u0000\u202e]/);
  }
});

await check('a conversation: one face per run, one time per pause, honest delivery', () => {
  const say = (mid, ts, more) => ({mid, ts, name: '甲', speaker: 'p1', side: 'human', body: mid, ...more});
  const self = {side: 'self', speaker: 'self', name: '大肥鱼'};
  const html = group(say('a', NOW - 90000), say('b', NOW - 89990), say('c', NOW - 3000), say('d', NOW - 2990, {name: '乙', speaker: 'p2'}),
    say('e', NOW - 2980, {...self, status: 'failed'}), say('f', NOW - 2970, {...self, status: 'unknown'}), say('g', NOW - 2960, {...self, status: 'sent'}), say('h', NOW - 2950, {status: 'failed'}));
  assert.equal(count(html, /class="who-pic"/g), 4);
  assert.equal(count(html, /class="run mine"/g), 1);
  assert.equal(count(html, /class="stamp"/g), 2);
  has(html, '<b>昨天</b>', '<b>今天</b>');
  assert.equal(count(html, /发送失败/g), 1);
  assert.equal(count(html, /class="state/g), 2);
  const keys = [...html.matchAll(/data-key="([^"]*)"/g)].map(m => m[1]);
  assert.equal(new Set(keys).size, keys.length);
  assert.equal(count(html, /data-do="person" data-arg="p1"/g), 3);
  has(typing(), 'data-key="typing"', '正在输入');
});

await check('private chats: same rules, and nobody is read before being opened', async () => {
  // The service sends private messages without an id, name or speaker, and the words under another key.
  const bare = ({mid, seq, name, speaker, body, ...rest}) => ({...rest, text: body});
  const items = [bare(line), poke, bare(recalled), {side: 'self', ts: NOW, text: '好呀', images: [], status: 'sent', basis: []}];
  const reads = [], contact = {id: 'opaque', name: '测试<联系人>', last: NOW, sent: 1, received: 2};
  const app = createApp({now: () => NOW * 1000, api: async (route, body) => {
    reads.push([route, structuredClone(body ?? {})]);
    if (route === 'inbox') return {contacts: [contact], accepting: true, enabled: true, limit: 60, limitEnabled: true};
    if (route === 'private') return {contact, items, memories: []};
    throw Error('unexpected request ' + route);
  }});
  app.S = {now: NOW, connected: true, settings: {timezone: ZONE}, rooms: [], controls: {}};
  const open = async part => {
    Object.assign(app, {ui: {}, route: {page: 'private', part, rest: '', hash: part ? 'private/' + part : 'private'}});
    privately.enter(app, app.route);
    await new Promise(done => setTimeout(done, 0));
    return privately.view(app);
  };
  has((await open('')).list, '测试&lt;联系人&gt;');
  assert.deepEqual(reads.splice(0), [['inbox', {}]]);
  const html = String((await open('opaque')).body);
  assert.deepEqual(reads.filter(([route]) => route === 'private'), [['private', {id: 'opaque'}]]);
  has(html, 'class="quote"', 'class="at"', '<video ', '<audio ', '戳了戳', '撤回了', '一起看', '好呀');
  lacks(html, '机密', '撤回前内容', '[视频]', '<老消息>', 'undefined', 'aria-pressed="true"', 'autoplay');
  assert.equal(count(html, /<video /g), 1);
});

const calls = [], asked = [];
function openChat(current, ui = {}) {
  const app = createApp({now: () => NOW * 1000, api: async (route, body) => { calls.push([route, structuredClone(body)]); return app.reply?.(route, body) ?? {}; }});
  app.S = {now: NOW, settings: {timezone: ZONE}, rooms: [{room: '100', alias: '示例群'}], controls: {},
    current: {room: '100', alias: '示例<群>', mode: 'auto', sent: 3, phase: 'idle', members: [], lines: [], looks: [], ...current}};
  Object.assign(app, {room: '100', route: {page: 'chat', part: '100', rest: ''}, ui});
  app.confirm = async question => { asked.push(question); return app.answer === true; };
  return app;
}
const side = (lines, mid, current = {}) => String(chat.view(openChat({lines, ...current}, {side: 'line', line: mid})).side);
const hers = {mid: 'h1', side: 'self', speaker: 'self', name: '大肥鱼', ts: NOW, body: '叫「橘子汽水」吧', status: 'sent', cause: 'm1', ms: 4348, model: 'gpt-demo', out_id: 'h1',
  basis: ['对方提到了她。', '群聊主线 · t3 · <事件>'], parts: []};

await check('why she said it: what she answered, what she saw, details in her time zone', () => {
  const html = side([line, hers], 'h1');
  has(html, '回复依据', '甲', 'class="quote"', clip, '一起看', '对方提到了她。', '4.3 秒', 'gpt-demo', '06:13:30', '话题：', '&lt;事件&gt;');
  lacks(html, '<事件>', 't3', 'aria-pressed');
  has(side([line, {...hers, cause: undefined, trigger: 'm1'}], 'h1'), '一起看');
  has(side([line, {...hers, basis: [], kind: 'history'}], 'h1'), '导入的历史消息');
  has(side([line, {...hers, status: 'failed', reason: 'transport'}], 'h1'), '发送失败', '未连接 QQ');
  has(side([line, {...hers, status: 'unknown'}], 'h1'), '无法确认是否送达');
  has(side([line], 'gone'), '找不到此消息');
});

await check('why she stayed quiet', () => {
  const looks = [{mid: 'm1', ts: NOW, said: false, notes: ['翻群 · 看了24行 · 3.1秒 · 没说']}];
  has(side([line], 'm1', {looks}), '已阅读，未发言', '主动查看群聊', '阅读了 24 条消息', '3.1 秒');
  has(side([line, hers], 'm1', {looks: [{...looks[0], said: true}]}), '已阅读并回复');
  has(side([line], 'm1'), '未针对此消息发言');
  assert.equal(count(chat.view(openChat({lines: [line, hers], looks})).body, /已阅读，未发言/g), 1);
  lacks(chat.view(openChat({lines: [line], looks: [{...looks[0], said: true}]})).body, '已阅读');
  has(chat.view(openChat({lines: [line], phase: 'thinking'})).body, '正在输入');
});

await check('notes read as sentences, internal steps stay out', () => {
  const told = {
    '翻群 · 看了45行 · 6.0秒 · 说了': '主动查看群聊，阅读了 45 条消息，用时 6.0 秒，说了。', '忍住没说 · 自评1分': '忍住没说，自评 1 分。',
    '群聊主线 · t12 · 讨论放映计划': '话题：讨论放映计划。', '回看对话 · 示例群 · 近 6 小时 · 取到 30 条': '使用“回看对话”找到 30 条记录。',
    '自主搜索 · demo · 5 条来源 · 812ms': '联网搜索，参考了 5 条结果。', '群友直接点名、提及或引用了大肥鱼': '群友直接点名、提及或引用了她。',
    '未回复 · 本轮选择不接话': '未回复，本次选择不接话。', '在约周末的拼图局。': '在约周末的拼图局。',
  };
  for (const [note, words] of Object.entries(told)) assert.equal(plain(note), words);
  for (const note of ['整轮流程 · draft · 调用模型', 'writer · 未运行 · burst_peer', '语气 · 未重写 · 无', '检索策略 · 已预查回看对话', '触发原话「一起看」', '没有可核对的回复摘要。', '已发送，收到 QQ 消息回执。', 'burst_peer', '', null]) assert.equal(plain(note), '', note);
  assert.deepEqual(reasons(named(['群友直接点名、提及或引用了绿色大肥鱼', '小满的回应方式为回答'], '绿色大肥鱼')), ['群友直接点名、提及或引用了她。', '小满的回应方式为回答。']);
  assert.deepEqual(reasons(named(['小满的回应方式为回答'], '小满')), ['她的回应方式为回答。']);
  assert.deepEqual(named(['原样'], undefined), ['原样']);
  assert.deepEqual(reasons(['在约周末的拼图局。'], ['在约周末的拼图局。', 'writer · 未运行']), ['在约周末的拼图局。']);
});

await check('each message of a private answer has its own bubble, and a sticker has no words', () => {
  const answer = {mid: 'a1', side: 'self', ts: NOW, apart: true, body: '行 八点\n\n别赖\n[表情：合成小猫催人]', images: [photo]};
  const shown = String(content(answer, {pick: 'line', chosen: true})), bubbles = [...shown.matchAll(/<div class="bubble"[^>]*>([^<]*)<\/div>/g)];
  assert.deepEqual(bubbles.map(m => m[1]), ['行 八点', '别赖']);
  assert.equal((shown.match(/data-do="line" data-arg="a1" aria-pressed="true"/g) || []).length, 2);
  has(shown, `src="${photo}"`);
  lacks(shown, '合成小猫', 'msg-info');
  has(String(content({...answer, body: '[表情：合成小猫催人]'}, {pick: 'line'})), 'msg-info');
  // One message typed on two lines stays one message.
  assert.equal((String(content({mid: 'h1', side: 'human', ts: NOW, body: '第一行\n第二行', images: []})).match(/class="bubble"/g) || []).length, 1);
  assert.equal(words({side: 'human', body: '[原图1]（表情包）', images: []}), '[原图1]');
  assert.equal(words({side: 'human', body: '（表情包）', images: []}), '（表情包）', 'what a person typed stays');
});

await check('a sticker is its picture, never the note she files it under', async () => {
  const note = '[表情：合成小猫发懵，看不懂时发]', sent = {mid: 's1', seq: 9, side: 'self', ts: NOW, body: note, images: [photo]};
  const html = group(sent);
  has(html, `src="${photo}"`);
  lacks(html, '合成小猫', 'class="bubble"');
  assert.equal(words({...sent, body: '看这里\n' + note}), '看这里');
  assert.equal(words({...sent, images: []}), '[表情]');
  assert.equal(words({...sent, side: 'human', images: []}), note, 'what a person typed stays');
  const home = (await import('../web/ui-home.mjs')).default, room = {room: '10', alias: '合成群'};
  const page = lines => String(home.view({now: NOW, zone: ZONE, note: () => ({}), notes: new Map(), ui: {}, S: {rooms: [room], current: {room: '10', lines}, usage: {}, controls: {}, wiring: 'ready', connected: true, limits: {}, moods: {}, responses: {}}}).body);
  const shown = page([{...sent, body: '看这里', images: [], mid: 's0', cause: 'q'}, {...sent, cause: 'q'}]);
  has(shown, `<img src="${photo}"`, '<span>看这里</span>');
  lacks(shown, '合成小猫', '发送了一张图片');
  try { broken.add(photo); has(page([sent]), '发送了一张图片'); lacks(page([sent]), '合成小猫', '<img src="/media/'); } finally { broken.clear(); }
});

await check('a message without words still opens, and what did not load says so', () => {
  const only = {...line, body: '[图片]', parts: [], images: [photo]}, clipOnly = {...line, body: '', parts: [{kind: 'video', label: '视频', url: clip}]};
  for (const x of [only, clipOnly]) has(render(x), 'class="msg-info" data-do="line" data-arg="m1"');
  lacks(render(line), 'msg-info');
  lacks(String(content(only)), 'msg-info');
  try {
    broken.add(photo).add(clip);
    has(render(only), '无法显示', `data-do="reload" data-arg="${photo}"`);
    lacks(render(only), '<img');
    has(render(clipOnly), '无法播放', `data-do="reload" data-arg="${clip}"`);
    lacks(render(clipOnly), '<video');
  } finally { broken.clear(); }
  has(render(clipOnly), '<video');
});

await check('the panel never brings back a recalled message', () => {
  // Her own record of a reply quotes the message it answered, so that has to go too.
  const answered = side([recalled, {...hers, cause: 'm2', basis: ['触发原话「撤回前内容」'], topic: '机密', point: '机密', stance: '机密'}], 'h1');
  has(answered, '撤回了一条消息');
  for (const html of [answered, side([recalled], 'm2'), side([{...hers, recalled: true, body: '撤回前内容', basis: ['机密']}], 'h1')]) {
    lacks(html, '机密', '撤回前内容', clip, '资料', '<img');
  }
});

await check('actions in a group send exactly what was chosen', async () => {
  globalThis.getSelection = () => '';
  const app = openChat({lines: [line, hers], members: [{speaker: 'p1', name: '甲<b>', role: '群主'}], moderation: {active: [{id: 'mute-1', name: '乙', until: NOW + 60, can_release: true}]}});
  const el = (arg, value) => ({dataset: {arg}, value});
  chat.actions.line(app, el('m1'));
  assert.deepEqual([app.ui.side, app.ui.line], ['line', 'm1']);
  assert.match(String(chat.view(app).body), /data-arg="m1" aria-pressed="true"/);
  chat.actions.line(app, el('m1'));
  assert.equal(app.ui.side, null);
  chat.actions.side(app, el('info'));
  const info = String(chat.view(app).side);
  has(info, '示例&lt;群&gt;', '甲&lt;b&gt;', '乙', 'data-arg="mute-1"');
  assert.match(info, /value="auto" data-change="mode" checked/);
  assert.equal(calls.length, 0);

  app.reply = () => app.S;
  await chat.actions.mode(app, el('', 'direct'));
  assert.deepEqual(calls.splice(0), [['mode', {room: '100', mode: 'direct'}]]);
  await chat.actions.release(app, el('mute-1'));
  assert.equal(asked.length, 1);
  assert.equal(calls.length, 0);
  app.answer = true;
  await chat.actions.release(app, el('mute-1'));
  await chat.actions.release(app, el('someone-else'));
  assert.deepEqual(calls.splice(0), [['release-mute', {room: '100', id: 'mute-1'}]]);

  app.reply = () => ({total: 1, items: [{name: '甲', ts: NOW, text: '<找到>'}]});
  chat.actions['find-type'](app, el('', '放映'));
  app.ui.side = 'find';
  await chat.actions.find(app);
  assert.deepEqual(calls.splice(0), [['search-history', {room: '100', speaker: '', q: '放映', offset: 0}]]);
  has(chat.view(app).side, '&lt;找到&gt;', '找到 1 条');
  app.reply = () => { throw Error('暂时查不了'); };
  await chat.actions.find(app);
  has(chat.view(app).side, '暂时查不了');
});

await check('a group that is gone or still loading', () => {
  const app = openChat({room: '200'});
  has(chat.view(app).body, '正在读取');
  app.route.part = '300';
  has(chat.view(app).body, '找不到此群聊');
  app.S.current = null;
  has(chat.view(app).body, '找不到此群聊');
});

if (failures.length) {
  console.error(`${failures.length} timeline checks failed:\n- ${failures.join('\n- ')}`);
  process.exit(1);
}
console.log('Group, message detail and private timelines passed: quote, mention, poke, recall, file, audio/video, links, privacy, unsafe inputs and actions.');
process.exit(0);
