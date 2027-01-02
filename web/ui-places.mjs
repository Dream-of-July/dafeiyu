// How she takes part in each group. 群信息 in a chat has the same choice for that one group.
import {html, attr} from './ui-dom.mjs';
import {group, picture, said, text} from './ui-kit.mjs';
import {local} from './ui-bubbles.mjs';

const MODES = [['auto', '自然参与'], ['direct', '点名回复'], ['mute', '暂停']];

export const places = app => group('参与方式', app.S.rooms.map(r => {
  const key = 'mode-' + r.room;
  return html`<div class="row place-row" data-key="${r.room}">${picture(local(r.avatar), r.alias, 38)}<span class="main"><b class="cut">${r.alias}</b>${said(app, key)}</span>
      <span class="seg" role="radiogroup" aria-label="在“${r.alias}”中的参与方式">${MODES.map(([v, name]) => html`<label><input type="radio" name="${key}" value="${v}" data-change="mode" data-arg="${r.room}"${attr('checked', r.mode === v)}${attr('disabled', app.note(key).busy)}><span>${name}</span></label>`)}</span></div>`;
}), {key: 'places', note: html`自然参与：由她自行决定何时发言。点名回复：仅在提到她或回复她时发言。暂停：不读取新消息，也不发言。`, aside: text('选择群聊', 'chats-choose')});

export const mode = (app, el) => app.run('mode-' + el.dataset.arg, async () => {
  const r = app.S.rooms.find(x => x.room === el.dataset.arg), old = r.mode;
  r.mode = el.value;
  try { await app.api('mode', {room: r.room, mode: el.value}); } catch (e) { r.mode = old; throw e; }
  await app.refresh();
}, '已保存');
