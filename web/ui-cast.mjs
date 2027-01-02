// The characters she can be: which one is in use, which one the page is about, and every change to one of them.
import {html, attr} from './ui-dom.mjs';
import {icon} from './ui-icons.mjs';
import {inUse, portrait} from './ui-sea.mjs';

/** Also part of the general settings. For the one in use they are read and saved there. */
const SHARED = new Set(['persona', 'relationship']);
const all = app => app.cast?.characters || [];

export async function read(app) {
  try { app.cast = await app.api('characters'); app.castError = ''; } catch (e) { app.castError = e.message; }
  app.draw();
}
/** The one the page is about: the one tapped last, otherwise the one in use. */
export const viewed = app => all(app).find(c => c.id === app.ui.who) || all(app).find(c => c.id === inUse(app.S).id) || {...inUse(app.S), builtin: true, bare: true};
/** A sheet stays with the one it was opened for, even when somebody else is put on from another device meanwhile. */
export const hold = app => { app.ui.who = viewed(app).id; };
/** What to call the one in use. Only the list of characters knows it. */
export const pronoun = app => all(app).find(c => c.id === inUse(app.S).id)?.pronoun || '她';
export const isOn = (app, c = viewed(app)) => c.id === inUse(app.S).id;
const direct = (app, field) => SHARED.has(field) && isOn(app);
export const got = (app, field) => direct(app, field) ? app.S.settings[field] : viewed(app)[field] ?? app.S.settings[field];
export const noteOf = (app, field) => direct(app, field) ? 'settings.' + field : `cast-${viewed(app).id}-${field}`;

export const change = (app, key, route, body, done = '已保存', options) => app.run(key, async () => {
  app.cast = await app.api(route, body, options);
  await app.refresh();
  return app.cast;
}, done);
export async function put(app, field, value) {
  const c = viewed(app);
  if (!direct(app, field)) return change(app, noteOf(app, field), 'character-save', {id: c.id, patch: {[field]: value}});
  const ok = await app.save('settings.' + field, value);
  if (ok) c[field] = value;
  return ok;
}

/** One line about her from her own description, which speaks to her as “你”. */
export function intro({persona, pronoun}) {
  const [first] = String(persona || '').split(/[。！？!?\n]/), parts = first.split('，');
  while (parts.length > 1 && parts.join('，').length > 22) parts.pop();
  return parts.join('，').replace(/^你/, pronoun).slice(0, 40) + '。';
}
/** How she talks, shown instead of described. */
export function sample(c) {
  const [one] = c.examples || [];
  return one ? html`<div class="cast-say" data-key="say-${c.id}"><small>${one.when}</small>${one.say.split(' / ').map(line => html`<span>${line}</span>`)}</div>` : '';
}
/** One card for each of them, and one to make another. */
export const tiles = (app, more = true) => html`<div class="cast" role="group" aria-label="形象">${all(app).map(c => html`<button type="button" class="cast-one" data-do="cast-look" data-arg="${c.id}" data-key="${c.id}" data-scene="${c.theme.scene}"${attr('aria-pressed', true, String(c.id === viewed(app).id))}>
    <img src="${portrait('her', '', c)}" alt=""><b class="cut">${c.name}</b>${isOn(app, c) ? html`<i>${icon('check')}<span class="vh">正在使用</span></i>` : ''}</button>`)}${
  more && all(app).length && all(app).filter(c => !c.builtin).length < app.cast.limit ? html`<button type="button" class="cast-one new" data-do="cast-new" data-key="new">${icon('plus')}<b>自定义</b></button>` : ''}</div>`;

export const castActions = {
  'cast-look': (app, el) => { app.ui.who = el.dataset.arg; app.draw(); el.scrollIntoView?.({block: 'nearest', inline: 'center', behavior: 'smooth'}); },
};
