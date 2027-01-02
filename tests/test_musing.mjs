// The gateway reads a model's thoughts exactly as luo/musing.py does.
import assert from 'node:assert/strict';
import fs from 'node:fs';
import {chatReply, claudeMusing, musing, streamMusing} from '../web/profile_gateway.mjs';
import {mind} from '../web/ui-mind.mjs';

const read = {chat: musing, claude: claudeMusing, responses: streamMusing};
for (const [kind, value, wanted] of JSON.parse(fs.readFileSync(new URL('./fixtures/musings.json', import.meta.url), 'utf8')))
  assert.equal(read[kind](value), wanted, JSON.stringify(value));
assert.equal(musing({reasoning_content: '长'.repeat(20000)}).length, 12000);
const usage = {prompt_tokens: 1, completion_tokens: 1, total_tokens: 2};
const reply = message => chatReply({choices: [{finish_reason: 'stop', message: {role: 'assistant', ...message}}], usage}).choices[0].message;
assert.deepEqual(reply({content: '{}', reasoning_content: '想'}), {role: 'assistant', content: '{}', reasoning_content: '想'});
assert.deepEqual(reply({content: '{}'}), {role: 'assistant', content: '{}'});

const key = 'synthetic-vendor-key';
const parts = [{text: key.slice(0, 10)}, {text: key.slice(10)}];
const blocks = parts.map(p => ({type: 'thinking', thinking: p.text}));
assert.equal(musing({reasoning_details: parts}, key), '');
assert.equal(claudeMusing(blocks, key), '');
assert.equal(streamMusing([{type: 'reasoning', summary: parts}], key), '');
const literal = '{"say":["<think>literal</think>"]}';
assert.deepEqual(reply({content: literal}), {role: 'assistant', content: literal});

const asked = []; let drawn = 0;
const app = {draw: () => drawn++, api: async (route, body) => { asked.push([route, body]); if (body.id === 9) throw Error('x'); return {see: '<b>看</b>', ideas: ['一', '二'], chain: '第一行\n第二行'}; }};
assert.equal(mind(app, {}, {room: '1'}), '');
assert.match(String(mind(app, {mind: 3}, {room: '1'})), /正在读取/);
await new Promise(r => setTimeout(r));
const shown = String(mind(app, {mind: 3}, {room: '1'}));
for (const part of ['想过的说法', '原始思考', '当时怎么想的', '&lt;b&gt;看', '第一行\n第二行']) assert.ok(shown.includes(part), part);
mind(app, {mind: 9}, {contact: 'a'});
await new Promise(r => setTimeout(r));
assert.match(String(mind(app, {mind: 9}, {contact: 'a'})), /暂时无法读取/);
assert.deepEqual([asked, drawn], [[['mind', {room: '1', id: 3}], ['mind', {contact: 'a', id: 9}]], 2]);

// Every step in order, with the pages she opened and the lines she sent in the end.
const steps = [{kind: 'think', lines: 12, see: '问发售时间', ideas: [], chain: ''}, {kind: 'need', text: '发售时间'},
  {kind: 'search', ok: true, query: '拼图 发售', text: '三月', pages: [{title: '官网', url: 'https://www.example.com/a'}, {title: '坏', url: 'javascript:alert(1)'}]},
  {kind: 'page', ok: true, pages: [{title: '公告', url: 'https://example.org/b'}], text: '节选'}, {kind: 'tool', title: '查找发言', ok: true, count: 3},
  {kind: 'tool', title: '核对会话', ok: false}, {kind: 'found', ok: true, text: '三月十二日'}, {kind: 'think', lines: 14, see: '有答案了', ideas: ['三月'], chain: ''}];
const look = {draw() {}, api: async () => ({steps})}, lines = [{side: 'self', mind: 5, text: '三月十二'}, {side: 'self', mind: 5, text: '没发出去', status: 'failed'}, {side: 'self', mind: 6, text: '别的回复'}];
mind(look, {mind: 5}, {room: '1'}, lines);
await new Promise(r => setTimeout(r));
const trail = String(mind(look, {mind: 5}, {room: '1'}, lines));
let from = 0;
for (const part of ['看了 12 条消息', '决定先查一下', '搜索“拼图 发售”', '1 个网页', 'href="https://www.example.com/a"', 'example.com', '打开网页', '公告', '查找发言', '找到 3 条', '核对会话', '没查成', '得到的结果', '三月十二日', '看了 14 条消息', '想过的说法', '最后的回复', '三月十二']) {
  const at = trail.indexOf(part, from); assert.ok(at >= 0, part); from = at;
}
for (const part of ['javascript:', '没发出去', '别的回复']) assert.ok(!trail.includes(part), part);
console.log('ok test_musing');
