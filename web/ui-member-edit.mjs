// Changing what she thinks of a person: everywhere, or in one group. Drawn by ui-member.mjs.
import {html, attr} from './ui-dom.mjs';
import {spaced, unseen} from './ui-kit.mjs';
import {openMember} from './ui-member.mjs';

const LISTS = {into: ['爱好', 3, 10], jokes: ['群内梗', 2, 16]};
const LINES = {with_her: ['和她的关系', 24], now: ['近况', 20], note: ['备注', 80]};
const words = value => value.split(/[,，、\n]/).map(spaced).filter(Boolean);
const oneLine = value => spaced(value.trim().replace(/\s*\n\s*/g, ' '));
/** Say it here: the service would blame the length. Names are cleaned by the service. */
const refused = (app, key, {name, call, ...card}) => {
  const error = unseen(Object.values(card).flat().join(''));
  if (error) { app.notes.set(key, {error}); app.draw(); }
  return error;
};

/** A change for the person everywhere. The answer is the whole person again. */
const change = (app, key, body, done) => {
  const m = app.ui.member;
  return app.run(key, async () => { m.data = await app.api('person-card', {id: m.data.id, ...body}); }, done);
};
/** A change in one group's own record. That answer covers the group only, so the person is read again. */
const changeIn = (app, key, route, room, body, done) => {
  const m = app.ui.member, {speaker} = m.data.groups.find(g => g.room === room);
  return app.run(key, async () => { await app.api(route, {room, speaker, ...body}); m.data = await app.api('person', {id: m.data.id}); }, done);
};

const listField = (name, [label, many, max], value) => html`<label class="field"><span>${label}</span><input class="input" name="${name}" value="${(value || []).join('，')}" placeholder="用逗号分隔，最多 ${many} 个，每个不超过 ${max} 个字" autocomplete="off"></label>`;
const lineField = (name, label, max, value, hint = '') => html`<label class="field"><span>${label}</span>${name === 'note' ? html`<textarea class="area" name="${name}" maxlength="${max}" placeholder="${hint}">${value || ''}</textarea>` : html`<input class="input" name="${name}" value="${value || ''}" maxlength="${max}" placeholder="${hint}" autocomplete="off">`}</label>`;
const foot = n => html`<div class="foot">${n.error ? html`<span class="said err" role="alert">${n.error}</span>` : ''}<button type="button" class="btn" data-do="sheet-no">取消</button><button class="btn go"${attr('disabled', n.busy)}>保存</button></div>`;
const HINT = '仅供她参考，不会在聊天中直接引用';

function personEditor(app) {
  const d = app.ui.member?.data, s = d?.shared;
  if (!s) return '';
  return html`<form data-submit="person-save"><h2>对 ${d.name} 的印象</h2><p>在所有群聊和私聊中使用。手动修改的内容不会被自动覆盖。</p>
    ${s.name || !s.nicknames ? lineField('name', '备注名', 24, s.name, '仅显示在工作台中，她看不到') : ''}
    ${s.nicknames ? lineField('nick', '平时叫 TA', 10, s.called, '例如：小青') : ''}
    ${d.no_call || s.nicknames ? '' : lineField('call', '称呼', 16, s.call, '她在聊天中如何称呼 TA')}
    ${d.groups.length ? html`${listField('into', LISTS.into, s.into.draft)}
    ${lineField('note', '备注', 80, s.note.value, HINT)}` : html`<p class="sub">爱好和备注要在 TA 加入的群聊中填写，目前没有这样的群聊。</p>`}${foot(app.note('person'))}</form>`;
}
function cardEditor(app, room) {
  const g = app.ui.member?.data?.groups.find(x => x.room === room), c = g?.card || {};
  if (!g) return '';
  return html`<form data-submit="card-save" data-arg="${room}"><h2>${g.name}在“${g.alias}”</h2><p>群内梗、关系和近况仅在此群聊中使用。</p>
    ${listField('jokes', LISTS.jokes, c.jokes)}
    ${lineField('with_her', LINES.with_her[0], LINES.with_her[1], c.with_her)}
    ${lineField('now', '近况（7 天后自动清除）', LINES.now[1], c.now)}
    ${listField('into', LISTS.into, c.into)}
    ${lineField('note', '备注', 80, c.note, HINT)}
    <p class="sub">删去爱好或清空备注后，其他聊天中的相同内容也会删除。</p>${foot(app.note('card-' + room))}</form>`;
}

export const memberActions = {
  'member-again': app => { const {id, room, speaker} = app.ui.member; openMember(app, id ? {id} : {room, speaker}); },
  'person-edit': app => { app.notes.delete('person'); app.open(() => personEditor(app)); },
  'person-save': async (app, form) => {
    const s = app.ui.member.data.shared, old = {name: s.name, call: s.call, note: s.note.value}, card = {};
    for (const k of Object.keys(old)) if (form.elements[k] && form.elements[k].value !== (old[k] || '')) { const next = oneLine(form.elements[k].value); if (next !== (old[k] || '')) card[k] = next; }
    const into = form.elements.into && form.elements.into.value !== (s.into.draft || []).join('，') ? words(form.elements.into.value) : s.into.draft;
    // Saving also settles hobbies that were held back, even when the list itself is right. An empty list
    // is only sent when the owner emptied it: it would clear this person's hobbies in every group.
    if (s.into.held && into.length || JSON.stringify(into) !== JSON.stringify(s.into.draft)) card.into = into;
    const {sheet} = app;
    if (refused(app, 'person', card)) return;
    if (Object.keys(card).length && !await change(app, 'person', {op: 'edit', card}, '已保存')) return;
    // The name she uses is one of the nicknames, so a new one joins them first.
    const nick = form.elements.nick ? oneLine(form.elements.nick.value) : '', names = app.ui.member.data.shared;
    if (nick && nick !== names.called) {
      if (refused(app, 'person', {nick})) return;
      if (!names.nicknames.includes(nick) && !await change(app, 'person', {op: 'name-add', value: nick}, '已保存')) return;
      if (app.ui.member.data.shared.called !== nick && !await change(app, 'person', {op: 'name-use', value: nick}, '已保存')) return;
    }
    app.close(sheet);
  },
  'person-drop': async (app, el) => {
    const {arg: field, value} = el.dataset;
    if (await app.confirm({title: `要删除“${value}”吗？`, text: '她将在所有群聊和私聊中忘记此内容，以后也不会重新记录。', yes: '删除', bad: true})) change(app, 'person', {op: 'drop', field, value}, '已删除');
  },
  'name-new': app => { app.notes.delete('person-name'); app.ui.member.naming = true; app.draw(); globalThis.document?.querySelector('.chip-new input')?.focus(); },
  'name-add': async (app, form) => {
    const m = app.ui.member, value = oneLine(form.elements.nick.value);
    if (!value) { app.notes.delete('person-name'); m.naming = false; return app.draw(); }
    if (refused(app, 'person-name', {value})) return;
    if (await change(app, 'person-name', {op: 'name-add', value}, '已添加')) { m.naming = false; app.draw(); }
  },
  'name-use': (app, el) => { if (el.getAttribute('aria-pressed') !== 'true') change(app, 'person-name', {op: 'name-use', value: el.dataset.value}, '已保存'); },
  'name-drop': async (app, el) => {
    const {value} = el.dataset;
    if (await app.confirm({title: `要删除昵称“${value}”吗？`, text: '她不会再用这个名字称呼或辨认 TA，也不会自己加回来。可以随时重新添加。', yes: '删除', bad: true})) change(app, 'person-name', {op: 'name-drop', value}, '已删除');
  },
  'person-use': (app, el) => change(app, 'person-use', {op: el.checked ? 'show' : 'hide'}, '已保存'),
  'person-ai': (app, el) => change(app, 'person-ai', {op: 'ai', value: el.value}, '已保存'),
  'person-forget': async app => {
    const {name} = app.ui.member.data;
    if (await app.confirm({title: `要清除对“${name}”的全部印象吗？`, text: '好感度、印象和私聊内容将从所有群聊和私聊中清除，群聊记录会保留。此操作无法撤销。', yes: '清除', bad: true})) change(app, 'person-forget', {op: 'forget'}, '已清除');
  },
  'card-edit': (app, el) => { const {arg: room} = el.dataset; app.notes.delete('card-' + room); app.open(() => cardEditor(app, room)); },
  'card-save': async (app, form) => {
    const {arg: room} = form.dataset, old = app.ui.member.data.groups.find(g => g.room === room)?.card || {}, card = {};
    for (const k of Object.keys(LISTS)) { if (form.elements[k].value === (old[k] || []).join('，')) continue; const next = words(form.elements[k].value); if (JSON.stringify(next) !== JSON.stringify(old[k] || [])) card[k] = next; }
    for (const k of Object.keys(LINES)) { if (form.elements[k].value === (old[k] || '')) continue; const next = oneLine(form.elements[k].value); if (next !== (old[k] || '')) card[k] = next; }
    const {sheet} = app;
    if (refused(app, 'card-' + room, card)) return;
    if (!Object.keys(card).length || await changeIn(app, 'card-' + room, 'card', room, {op: 'edit', card}, '已保存')) app.close(sheet);
  },
  'card-drop': async (app, el) => {
    const {arg: field, value, room} = el.dataset, wide = field === 'into' || field === 'note';
    if (await app.confirm({title: `要删除“${value}”吗？`, text: wide ? '她将在所有群聊和私聊中忘记此内容，以后也不会重新记录。' : '她将忘记此内容，以后也不会重新记录。', yes: '删除', bad: true})) changeIn(app, 'card-' + room, 'card', room, {op: 'drop', field, value}, '已删除');
  },
  'bio-forget': async (app, el) => { if (await app.confirm({title: '要删除此记录吗？', text: '此操作无法撤销。', yes: '删除', bad: true})) changeIn(app, 'bio-' + el.dataset.room, 'forget', el.dataset.room, {id: el.dataset.arg}, '已删除'); },
};
