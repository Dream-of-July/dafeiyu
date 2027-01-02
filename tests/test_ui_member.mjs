// What the person editor sends, for people whose hobbies are easy to wipe by accident.
import test from 'node:test';
import assert from 'node:assert/strict';
import {memberActions as act} from '../web/ui-member-edit.mjs';
import {memberSide} from '../web/ui-member.mjs';
import memory from '../web/ui-memory.mjs';

const person = (into, over = {}) => ({id: 'x', name: '青柠', groups: [{room: '1'}],
  shared: {name: '', call: '', note: {value: ''}, into: {items: [], owned: false, held: false, draft: [], ...into}}, ...over});
function open(data) {
  const sent = [], app = {ui: {member: {data}}, notes: new Map(), note: () => ({}), close() { app.closed = true; }, draw() {},
    open(view) { app.sheet = String(view()); }, run: async (_, job) => { await job(); return true; },
    api: async (route, body) => { sent.push([route, body]); return route === 'persons' ? [] : data; }};
  return {app, sent};
}
const form = fields => ({elements: Object.fromEntries(Object.entries({name: '', call: '', ...fields}).map(([k, value]) => [k, {value}]))});

test('naming someone never sends an empty hobby list the owner did not empty', async () => {
  const {app, sent} = open(person({held: true}));
  await act['person-save'](app, form({name: '小青', into: '', note: ''}));
  assert.deepEqual(sent, [['person-card', {id: 'x', op: 'edit', card: {name: '小青'}}]]);
});
test('saving settles held hobbies, and emptying the list is still possible', async () => {
  for (const [typed, into] of [['烘焙，桌游', ['烘焙', '桌游']], ['', []]]) {
    const {app, sent} = open(person({held: true, draft: ['烘焙', '桌游']}));
    await act['person-save'](app, form({into: typed, note: ''}));
    assert.deepEqual(sent[0][1].card, {into});
  }
});
test('someone known only from private chat gets no fields that cannot be saved', async () => {
  const {app, sent} = open(person({}, {groups: []}));
  act['person-edit'](app);
  assert.ok(!/name="(?:into|note)"/.test(app.sheet) && /name="call"/.test(app.sheet));
  await act['person-save'](app, form({call: '青青'}));
  assert.deepEqual(sent[0][1].card, {call: '青青'});
});
test('trying again on the memory page reads the list instead of a dead id', async () => {
  const {app, sent} = open(person({}));
  Object.assign(app.ui, {side: 'person', people: {q: ''}});
  await memory.actions['member-again'](app);
  assert.equal(app.ui.side, null);
  assert.deepEqual(sent.map(x => x[0]), ['persons']);
});

/** One group's own card: the page shows it, and `fields` is what the owner typed over it. */
const LISTS = ['into', 'jokes'];
const inGroup = card => person({}, {groups: [{room: '1', speaker: 's', card}]});
const cardForm = (card, fields = {}) => ({dataset: {arg: '1'}, elements: Object.fromEntries(['jokes', 'with_her', 'now', 'into', 'note'].map(k => [k, {value: fields[k] ?? (LISTS.includes(k) ? (card[k] || []).join('，') : card[k] || '')}]))});
test('changing one field leaves everything else as it was, commas included', async () => {
  const card = {into: ['喝酒,下棋', '看海、拍照'], jokes: ['来，干杯'], with_her: '好友', now: '备\u3000考', note: '旧'};
  let {app, sent} = open(inGroup(card));
  await act['card-save'](app, cardForm(card, {note: '新'}));
  assert.deepEqual(sent[0], ['card', {room: '1', speaker: 's', op: 'edit', card: {note: '新'}}]);
  ({app, sent} = open(inGroup(card)));
  await act['card-save'](app, cardForm(card));
  assert.deepEqual([sent, app.closed], [[], true]);
  ({app, sent} = open(inGroup(card)));
  await act['card-save'](app, cardForm(card, {into: '喝酒，下棋'}));
  assert.deepEqual(sent[0][1].card, {into: ['喝酒', '下棋']}, 'a list that was typed over is split as before');

  for (const [held, expected] of [[false, {name: '小青'}], [true, {name: '小青', into: ['喝酒,下棋']}]]) {
    ({app, sent} = open(person({held, draft: ['喝酒,下棋']})));
    await act['person-save'](app, form({name: '小青', into: '喝酒,下棋', note: ''}));
    assert.deepEqual(sent[0][1].card, expected);
  }
});
test('a full-width space is saved as a plain one, and what cannot be saved is named here', async () => {
  for (const [route, save, typed] of [['person-card', 'person-save', fields => form({into: '', note: '', ...fields})], ['card', 'card-save', fields => cardForm({}, fields)]]) {
    const data = {...person({}), groups: [{room: '1', speaker: 's', card: {}}]};
    let {app, sent} = open(data);
    await act[save](app, typed({into: '看\u3000海，\u3000拍照\u3000', note: '第一行\n第二\u00a0行'}));
    assert.equal(sent[0][0], route);
    assert.deepEqual(sent[0][1].card, {into: ['看 海', '拍照'], note: '第一行 第二 行'});
    for (const fields of [{into: '👨\u200d👩\u200d👧'}, {note: '看\u200b海'}]) {
      ({app, sent} = open(data));
      await act[save](app, typed(fields));
      assert.deepEqual([sent, app.closed], [[], undefined]);
      assert.match([...app.notes.values()][0].error, /特殊字符或表情/);
    }
  }
});
test('a save that ends late closes only its own sheet', async () => {
  for (const [save, typed] of [['person-save', form({name: '小青', into: '', note: ''})], ['card-save', cardForm({}, {note: '新'})]]) {
    const {app} = open(inGroup({})), closed = [];
    app.close = only => closed.push(only);
    app.sheet = 'the one it was pressed in';
    app.api = async () => { app.sheet = 'the next one'; return app.ui.member.data; };
    await act[save](app, typed);
    assert.deepEqual(closed, ['the one it was pressed in']);
  }
});
test('the form of a person also changes the name she uses', async () => {
  const data = person({}), {app, sent} = open(data);
  Object.assign(data.shared, {nicknames: ['小青', '阿桃'], called: '小青'});
  act['person-edit'](app);
  assert.match(app.sheet, /name="nick" value="小青"/);
  for (const nick of ['小青', '', '阿桃', '松果']) await act['person-save'](app, form({nick, into: '', note: ''}));
  assert.deepEqual(sent.map(x => x[1]), [{id: 'x', op: 'name-use', value: '阿桃'}, {id: 'x', op: 'name-add', value: '松果'}, {id: 'x', op: 'name-use', value: '松果'}]);
});

test('nicknames are added and removed one at a time', async () => {
  const {app, sent} = open(person({}));
  app.confirm = async () => true;
  act['name-new'](app);
  assert.equal(app.ui.member.naming, true);
  await act['name-add'](app, {elements: {nick: {value: ' 松果 '}}});
  assert.equal(app.ui.member.naming, false);
  await act['name-drop'](app, {dataset: {value: '阿桃'}});
  assert.deepEqual(sent.map(x => x[1]), [{id: 'x', op: 'name-add', value: '松果'}, {id: 'x', op: 'name-drop', value: '阿桃'}]);
});

test('the mark for another AI is offered for everyone but the owner, and says what it does', async () => {
  const base = person({}, {can: ['ai'], in_chats: true, private: null, groups: []});
  base.shared.note.sources = [];
  const side = (ai, over = {}) => { const {app} = open({...base, ai, ...over}); app.route = {page: 'her'}; return String(memberSide(app)); };
  assert.match(side({choice: 'auto', is: false, by: '', since: 0}), /value="auto" selected/);
  assert.ok(!side({choice: 'auto', is: false, by: '', since: 0}).includes('每次只回一轮'));
  assert.match(side({choice: 'auto', is: true, by: 'her', since: 1}), /她认为是 AI。每次只回一轮/);
  assert.match(side({choice: 'yes', is: true, by: 'you', since: 1}), /<small>每次只回一轮/);
  assert.match(side({choice: 'auto', is: true, by: 'qq', since: 1}), /标为机器人，她不会回复/);
  assert.ok(!side(undefined, {can: []}).includes('AI 判定'), 'the owner');
  const {app, sent} = open(base);
  await act['person-ai'](app, {value: 'no'});
  assert.deepEqual(sent[0], ['person-card', {id: 'x', op: 'ai', value: 'no'}]);
});
