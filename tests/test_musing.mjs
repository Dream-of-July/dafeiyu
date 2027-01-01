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
for (const part of ['她怎么看', '想过的几句', '思维链', '&lt;b&gt;看', '第一行\n第二行']) assert.ok(shown.includes(part), part);
mind(app, {mind: 9}, {contact: 'a'});
await new Promise(r => setTimeout(r));
assert.match(String(mind(app, {mind: 9}, {contact: 'a'})), /暂时无法读取/);
assert.deepEqual([asked, drawn], [[['mind', {room: '1', id: 3}], ['mind', {contact: 'a', id: 9}]], 2]);
console.log('ok test_musing');
