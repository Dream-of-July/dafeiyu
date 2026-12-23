// What the person editor sends, for people whose hobbies are easy to wipe by accident.
import test from 'node:test';
import assert from 'node:assert/strict';
import {memberActions as act} from '../web/ui-member-edit.mjs';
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
