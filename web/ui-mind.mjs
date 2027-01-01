// What she thought before one reply. Read only when a message is opened, and never sent to the chat.
import {html} from './ui-dom.mjs';
import {fold, group, waiting} from './ui-kit.mjs';

const kept = new WeakMap();
/** place: {room} for a group, {contact} for a private chat */
export function mind(app, line, place) {
  if (!line.mind) return '';
  if (!kept.has(app)) kept.set(app, new Map());
  const all = kept.get(app), key = JSON.stringify([place, line.mind]);
  if (!all.has(key)) {
    if (all.size > 40) all.clear();
    all.set(key, {});
    app.api('mind', {...place, id: line.mind}).then(data => all.set(key, {data: data || {}}), () => all.set(key, {error: true})).then(() => app.draw());
  }
  const {data, error} = all.get(key);
  if (error) return group('她怎么看', html`<div class="pad sub">暂时无法读取。</div>`);
  if (!data) return waiting();
  const {see, ideas = [], chain} = data;
  return html`${see ? group('她怎么看', html`<div class="pad prose">${see}</div>`) : ''}
    ${ideas.length ? group('想过的几句', html`<ul class="points pad">${ideas.map(x => html`<li>${x}</li>`)}</ul>`) : ''}
    ${chain ? group('', fold('思维链', html`<div class="prose">${chain}</div>`, {key: 'chain-' + line.mind})) : ''}`;
}
