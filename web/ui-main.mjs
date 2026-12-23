// Draws the window, moves between pages and turns clicks and changes into actions.
import {watchKeyboard} from './ui-keyboard.mjs';
import {html, attr, hourOf, patch, typed as unsaved} from './ui-dom.mjs';
import {icon} from './ui-icons.mjs';
import {lost, picture} from './ui-kit.mjs';
import {createApp} from './ui-store.mjs';
import {transport} from './ui-api.mjs';
import {HER, ICONS, SETTINGS, resolve, settle, title} from './ui-router.mjs';
import {status} from './ui-status.mjs';
import {face, light, look, portrait, sea} from './ui-sea.mjs';
import {glass} from './ui-glass.mjs';
import {broken} from './ui-bubbles.mjs';
import {sticker} from './ui-stick.mjs';
import {sheets} from './ui-sheet.mjs';
import {readChanges, todos} from './ui-todos.mjs';

const $ = selector => document.querySelector(selector);
const wide = () => innerWidth >= 800;
/** Fields that save when you leave them. */
const TYPED = ':is(input:not([type=checkbox], [type=radio]), textarea):is([data-save], [data-change])';
/** Which file draws a route: ui-<name>.mjs */
const moduleOf = r => r.page === 'her' || r.page === 'settings' ? r.part || 'index' : r.page === 'chat' && !r.part ? 'index' : r.page;

export function nav(app) {
  const S = app.S, now = status(S), here = app.route, count = todos(app).length;
  const entry = (hash, label, pic, mark = '') => html`<a class="nav" href="#${hash}"${attr('aria-current', here.hash === hash || here.hash.startsWith(hash + '/') && hash !== 'chat', 'page')}>${pic}<span class="cut">${label}</span>${mark ? html`<em>${mark}</em>` : ''}</a>`;
  const rooms = [...S.rooms].sort((a, b) => a.room < b.room ? -1 : 1);
  return html`<a class="her" href="#home">${face(44, app.look)}<span class="cut"><b>大肥鱼</b><small class="cut ${now.tone}">${now.short}</small></span></a>
    <i class="nav-pill"></i>
    ${entry('home', '首页', icon('home'), count || '')}
    <span class="nav-head">聊天</span>
    ${rooms.map(r => entry('chat/' + r.room, r.alias, picture(r.avatar, r.alias, 20), r.mode === 'mute' ? icon('pause') : r.mode === 'direct' ? icon('at') : ''))}
    ${entry('private', '私聊', icon('person'))}
    <span class="nav-head">她</span>
    ${HER.map(([id, name]) => entry('her/' + id, name, icon(ICONS[id])))}
    ${entry('skills', '能力', icon('tool'))}
    <span class="nav-head">设置</span>
    ${SETTINGS.map(([id, name]) => entry('settings/' + id, name, icon(ICONS[id])))}`;
}

function tabs(app) {
  const count = todos(app).length;
  return [['home', '首页', 'home'], ['chat', '聊天', 'chat'], ['her', '她', 'face'], ['skills', '能力', 'tool'], ['settings', '设置', 'gear']].map(([id, label, pic]) =>
    html`<a href="#${id}"${attr('aria-current', app.route.page === id || id === 'chat' && app.route.page === 'private', 'page')}>${icon(pic)}${label}${id === 'home' && count ? html`<em>${count}</em>` : ''}</a>`);
}

export async function start() {
  const preview = Boolean(window.localView);
  // Words that are not saved yet: an open sheet, a wish for her, a field someone is typing in.
  const held = () => Boolean(app.wish.trim() || page?.unsaved?.(app) || document.querySelector('dialog[open]') || [...document.querySelectorAll('#app input')].some(unsaved));
  const phone = preview ? window.localView.viewer === 'phone' : $('meta[name=viewer]').content === 'phone';
  const api = preview ? (await import('/ui-preview.mjs')).createApi(window.localView) : transport($('meta[name=token]').content, {held, phone});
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
    const name = view.title ?? title(app.route), deep = !wide() && (app.route.part && app.route.page !== 'skills' || view.deep);
    patch($('#bar'), html`${deep ? html`<a class="glass" data-lens href="${view.back || back()}" aria-label="返回">${icon('back')}</a>` : ''}
      ${view.bar ? html`${view.list && !view.deep ? '' : html`<h1 class="vh">${name}</h1>`}${view.bar}` : html`<div class="cut"><h1 class="cut">${view.flush ? html`<span class="vh">${name}</span>` : name}</h1>${view.sub ? html`<div class="sub cut">${view.sub}</div>` : ''}</div>`}<span class="gap"></span>${view.tools}`);
    const availability = S.windowsUnavailable?.length ? 'Windows 暂不支持：' + S.windowsUnavailable.join('、') : '';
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
    if (e.key === 'Escape' && el.matches?.(TYPED)) { el.value = el.defaultValue; el.blur(); e.preventDefault(); }
    else if (e.key === 'Enter' && el.matches?.(TYPED) && el.tagName === 'INPUT') el.blur();
    else if (e.key === 'Escape' && app.ui.side && !$('dialog[open]')) shared['side-close']();
    else if (['Enter', ' '].includes(e.key) && el.matches?.('[role=button]')) { e.preventDefault(); el.click(); }
  });

  async function travel() {
    const route = settle(resolve(location.hash.slice(1) || 'home'), wide(), app.room);
    if (location.hash !== '#' + route.hash) history.replaceState(null, '', '#' + route.hash);
    const moved = app.route?.hash !== route.hash;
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
