// Draws the window, moves between pages and turns clicks and changes into actions.
import {watchKeyboard} from './ui-keyboard.mjs';
import {html, attr, hourOf, patch, typed as unsaved} from './ui-dom.mjs';
import {icon} from './ui-icons.mjs';
import {lost} from './ui-kit.mjs';
import {createApp} from './ui-store.mjs';
import {transport} from './ui-api.mjs';
import {resolve, settle, title} from './ui-router.mjs';
import {status} from './ui-status.mjs';
import {light, look, portrait, sea} from './ui-sea.mjs';
import {glass} from './ui-glass.mjs';
import {broken} from './ui-bubbles.mjs';
import {sticker} from './ui-stick.mjs';
import {sheets} from './ui-sheet.mjs';
import {nav, tabs} from './ui-nav.mjs';
import {readChanges, todos} from './ui-todos.mjs';
import {waitingFiles} from './ui-talk-files.mjs';

const $ = selector => document.querySelector(selector);
const wide = () => innerWidth >= 800;
/** Fields that save when you leave them. */
const TYPED = ':is(input:not([type=checkbox], [type=radio]), textarea):is([data-save], [data-change])';
/** Which file draws a route: ui-<name>.mjs */
const moduleOf = r => r.page === 'her' || r.page === 'settings' ? r.part || 'index' : r.page === 'chat' && !r.part ? 'index' : r.page;

export async function start() {
  const preview = Boolean(window.localView);
  // Words that are not saved yet: an open sheet, a message for her, a field someone is typing in.
  const held = () => Boolean(Object.values(app.drafts).some(x => x.trim()) || waitingFiles(app) || page?.unsaved?.(app) || document.querySelector('dialog[open]') || [...document.querySelectorAll('#app input')].some(unsaved));
  const phone = preview ? window.localView.viewer === 'phone' : $('meta[name=viewer]').content === 'phone';
  const api = preview ? (await import('./ui-home.mjs')).previewApi((await import('/ui-preview.mjs')).createApi(window.localView)) : transport($('meta[name=token]').content, {held, phone});
  const app = createApp({api, phone}), pages = new Map(), sheet = sheets(app, $('#sheet'), $('#ask'));
  let page = null, posing, queued = false, fresh = true, missing = '';
  const lenses = glass();
  window.addEventListener('blur', () => document.documentElement.classList.add('inactive'));
  window.addEventListener('focus', () => document.documentElement.classList.remove('inactive'));

  const stick = sticker(() => wide() ? $('#main') : document.scrollingElement, $('#body'));
  const back = () => app.route.page === 'private' ? '#private' : '#' + app.route.page;

  // A new picture of her is fetched first, so she never blinks out while it loads.
  function pose(S) {
    const next = look(S);
    if (next === posing) return;
    if (posing === undefined) app.look = next;
    posing = next;
    Promise.all(['her', 'face'].map(kind => Object.assign(new Image(), {src: portrait(kind, next)}).decode()))
      .then(() => { if (posing === next) { app.look = next; app.draw(); } }, () => {});
  }

  function paint() {
    queued = false;
    const box = $('#app'), S = app.S;
    if (!S) {
      if (app.error) patch($('#body'), html`<div class="boot"><b>无法连接大肥鱼</b><span>${app.error}</span><button type="button" class="btn" data-do="again">重试</button></div>`);
      return;
    }
    pose(S);
    const view = page ? page.view(app) : {body: html`<div class="boot">${missing ? html`<b>无法打开此页面</b><button type="button" class="btn" data-do="reopen">重新载入</button>` : html`<i class="spin"></i>`}</div>`};
    stick.measure();
    box.className = [view.list && 'has-list', view.side && 'has-side', view.flush && 'flush', view.deep && 'deep'].filter(Boolean).join(' ');
    $('#scene').className = view.flush ? 'near' : '';
    document.documentElement.dataset.light = light(hourOf(app.now, app.zone));
    patch($('#scene'), sea(hourOf(app.now, app.zone), status(S).mood, app.look));
    patch($('#nav'), nav(app));
    patch($('#tabs'), html`${tabs(app)}`);
    const name = view.title ?? title(app.route), deep = !wide() && (app.route.part || view.deep);
    patch($('#bar'), html`${deep ? html`<a class="glass" data-lens href="${view.back || back()}" aria-label="返回">${icon('back')}</a>` : ''}
      ${view.bar ? html`${view.list && !view.deep ? '' : html`<h1 class="vh">${name}</h1>`}${view.bar}` : html`<div class="cut"><h1 class="cut">${view.flush ? html`<span class="vh">${name}</span>` : name}</h1>${view.sub ? html`<div class="sub cut">${view.sub}</div>` : ''}</div>`}<span class="gap"></span>${view.tools}`);
    const availability = S.unavailable?.length ? `${S.platform} 暂不支持：` + S.unavailable.join('、') : '';
    const notice = app.error || availability;
    $('#alert').hidden = !notice;
    patch($('#alert'), html`${icon('warn')}<span>${notice}</span>`);
    $('#list').hidden = !view.list;
    patch($('#list'), html`${view.list}`);
    $('#side').hidden = !view.side;
    patch($('#side'), html`${view.side}`);
    patch($('#body'), html`${view.body}`);
    stick.land(view.stick, fresh);
    if (fresh && page && matchMedia('(prefers-reduced-motion: no-preference)').matches) $('#body').animate({opacity: [0, 1]}, {duration: 200, easing: 'ease-out'});
    fresh = false;
    sheet.draw();
    document.title = (todos(app).length ? `(${todos(app).length}) ` : '') + name + ' · 大肥鱼' + (preview ? ' · 合成预览' : '');
    page?.painted?.(app, $('#body'));
    lenses();
  }
  app.draw = () => { if (!queued) { queued = true; queueMicrotask(paint); } };
  app.go = hash => { if (location.hash !== '#' + hash) location.hash = hash; else travel(); };

  $('#zoom').addEventListener('click', () => $('#zoom').close());

  const shared = {
    again: () => app.refresh(),
    reopen: async () => { await app.refresh(); if (!app.error) location.reload(); },
    step: (_, el) => app.save(el.dataset.arg, Number(el.dataset.to)),
    ...sheet.actions,
    'side-close': () => { app.ui.side = null; app.draw(); },
    pause: () => app.run('pause', async () => { app.S = await api('pause', {room: app.room, paused: !app.S.paused}); }),
    reload: (_, el) => { broken.delete(el.dataset.arg); app.draw(); },
    zoom: (_, el) => { patch($('#zoom'), html`<img src="${el.dataset.arg}" alt="${el.getAttribute('aria-label') || '图片'}">`); $('#zoom').showModal(); },
    'todo-yes': (_, el) => todos.answer(app, el, true), 'todo-no': (_, el) => todos.answer(app, el, false), 'todo-wide': (_, el) => todos.wide(app, el), diff: (_, el) => readChanges(app, el), 'todo-pick': (_, el) => todos.pick(app, el),
    'talk-about': async (_, el) => (await import('./ui-talk.mjs')).talkActions['talk-about'](app, el),
  };
  const act = (name, el, event) => (page?.actions?.[name] || shared[name])?.(app, el, event);

  document.addEventListener('click', e => {
    const el = e.target.closest('[data-do]');
    if (el && !el.disabled) act(el.dataset.do, el, e);
  });
  document.addEventListener('change', e => {
    const el = e.target.closest('[data-save], [data-change]');
    if (!el) return;
    if (el.dataset.change) return void act(el.dataset.change, el, e);
    let value = el.type === 'checkbox' ? el.checked : el.value;
    if (typeof value === 'string' && el.type !== 'radio' && el.tagName !== 'SELECT') value = value.trim();
    if (el.dataset.kind === 'number') {
      if (!/^-?\d+$/.test(value)) return void app.draw();
      value = Number(value);
    }
    app.save(el.dataset.save, value);
  });
  // Pinyin on its way to becoming characters is not a search yet.
  const typed = e => { const el = e.target.closest('[data-input]'); if (el && !e.isComposing) act(el.dataset.input, el, e); };
  document.addEventListener('input', typed);
  document.addEventListener('compositionend', typed);
  document.addEventListener('submit', e => { e.preventDefault(); const form = e.target.closest('[data-submit]'); if (form) act(form.dataset.submit, form, e); });
  document.addEventListener('error', e => { 
    const el = e.target;
    if (el.matches?.('img[data-fallback]')) { lost.add(el.getAttribute('src')); el.remove(); }
    else if (el.matches?.('.photo img, .file video, .file audio')) { broken.add(el.getAttribute('src')); app.draw(); }
  }, true);
  document.addEventListener('keydown', e => {
    const el = e.target;
    if (e.isComposing || e.keyCode === 229) return; // Safari sends the Enter that picks a word after the composition has ended.
    // With a keyboard Enter sends; on a phone it starts a new line, as everywhere else there.
    if (e.key === 'Enter' && !e.shiftKey && el.matches?.('textarea[data-enter]') && matchMedia('(hover: hover)').matches) { e.preventDefault(); if (!el.form.querySelector('.send')?.disabled) el.form.requestSubmit(); return; }
    if (e.key === 'Escape' && el.matches?.(TYPED)) { el.value = el.defaultValue; el.blur(); e.preventDefault(); }
    else if (e.key === 'Enter' && el.matches?.(TYPED) && el.tagName === 'INPUT') el.blur();
    else if (e.key === 'Escape' && app.ui.side && !$('dialog[open]')) shared['side-close']();
    else if (['Enter', ' '].includes(e.key) && el.matches?.('[role=button]')) { e.preventDefault(); el.click(); }
  });

  // A file dropped beside the field would replace this page in the browser.
  const carried = e => [...e.dataTransfer?.types || []].includes('Files');
  document.addEventListener('dragover', e => { if (carried(e)) { e.preventDefault(); document.documentElement.classList.add('dropping'); } });
  document.addEventListener('dragleave', e => { if (!e.relatedTarget) document.documentElement.classList.remove('dropping'); });
  document.addEventListener('drop', e => { document.documentElement.classList.remove('dropping'); if (carried(e)) { e.preventDefault(); page?.files?.(app, [...e.dataTransfer.files]); } });
  // Office puts a picture beside copied words. The words are what was meant.
  document.addEventListener('paste', e => { const picked = [...e.clipboardData?.files || []]; if (picked.length && page?.files && !e.clipboardData.getData('text/plain')) { e.preventDefault(); page.files(app, picked); } });

  let first = true; // The page she opens on is entered too.
  async function travel() {
    const route = settle(resolve(location.hash.slice(1) || 'home'), wide(), app.room);
    if (location.hash !== '#' + route.hash) history.replaceState(null, '', '#' + route.hash);
    const moved = first || app.route?.hash !== route.hash;
    first = false;
    if (moved) { app.ui = {}; fresh = true; lost.clear(); sheet.leave(); }
    app.route = route;
    if (route.page === 'chat' && route.part && route.part !== app.room) { app.room = route.part; if (app.S) app.refresh(); }
    const name = moduleOf(route);
    page = pages.get(name) || null;
    missing = '';
    app.draw();
    if (!page) {
      try { pages.set(name, (await import(`./ui-${name}.mjs`)).default); } catch (error) { console.error(error); if (moduleOf(app.route) === name) missing = name; }
      if (moduleOf(app.route) !== name) return;
      page = pages.get(name) || null;
      fresh = true;
    }
    if (moved) page?.enter?.(app, route);
    app.draw();
  }
  window.addEventListener('hashchange', travel);
  watchKeyboard();
  let was = wide();
  window.addEventListener('resize', () => { if (was !== wide()) { was = wide(); travel(); } });

  app.route = resolve('home');
  await app.refresh();
  app.workshop();
  await travel();
  if (preview) { window.app = app; return; }
  let beat = 0;
  setInterval(() => {
    if (document.hidden) return;
    app.refresh();
    if (++beat % 3 === 0 || app.route.page === 'skills' || app.route.page === 'home') app.workshop();
    page?.tick?.(app, beat);
  }, 4500);
  let asking = false;
  setInterval(async () => {
    if (document.hidden || asking || !app.S?.forge?.qq) return;
    asking = true;
    try {
      const {qq} = await api('forge-qq');
      if (qq && JSON.stringify(qq) !== JSON.stringify(app.S.forge.qq)) { app.S.forge.qq = qq; if (app.ws) app.ws.qq = qq; app.draw(); }
    } catch { /* the state poll reports a lost connection */ } finally { asking = false; }
  }, 1500);
  document.addEventListener('visibilitychange', () => { if (!document.hidden) app.refresh(); });
}
