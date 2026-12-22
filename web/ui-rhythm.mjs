// Her day: the tide of a whole day, the times it is made of, staying up for a while, and whose clock she keeps.
import {html, attr, clock} from './ui-dom.mjs';
import {icon} from './ui-icons.mjs';
import {button, group, row, said, text} from './ui-kit.mjs';
import {phaseText} from './ui-status.mjs';
import {minutes, pieces, span, tide} from './ui-tide.mjs';
import {place, zoneActions} from './ui-zones.mjs';

const MOST = 16, TIME = /^([01]\d|2[0-3]):[0-5]\d$/;
const PATH = 'settings.schedule';
let made = 0;

/** 830, 8:30, 08：30 and 8 all mean a time. Anything else comes back as it was typed. */
export function readTime(typed) {
  const plain = typed.normalize('NFKC').trim(), found = /^(\d{1,2})\D?(\d{2})?$/.exec(plain);
  if (!found) return plain;
  const at = `${String(found[1] % 24).padStart(2, '0')}:${found[2] || '00'}`;
  return Number(found[1]) <= 24 && TIME.test(at) ? at : plain;
}

/** The rows on screen. They follow the saved schedule, except while one of them still needs a correction. */
function slots(app) {
  const u = app.ui, saved = app.S.settings.schedule || [], base = JSON.stringify(saved);
  if (!u.rows || u.base !== base && !u.busy && !u.rows.some(r => r.wrong || r.failed || r.fresh)) {
    u.base = base;
    u.rows = saved.map(([at, phase]) => ({id: 'slot-' + ++made, at, phase, saved: [at, phase]}));
  }
  return u.rows;
}
/** The time a row really holds: its own, or the saved one while what is typed cannot be used. */
const holds = r => r.wrong ? r.saved?.[0] : r.at;
const check = (rows, r) => !r.at ? '填一个时间，比如 08:30。' : !TIME.test(r.at) ? '看不懂这个时间，写成 08:30 这样。'
  : rows.some(o => o !== r && holds(o) === r.at) ? `${r.at} 已经有一段了，换个时间。` : '';

async function commit(app, r) {
  const u = app.ui, rows = u.rows;
  for (const one of [r, ...rows.filter(o => o !== r && o.wrong)].filter(o => rows.includes(o))) one.wrong = one.fresh && !one.at && one !== r ? '' : check(rows, one);
  const next = rows.map(o => o.wrong || !o.at ? o.saved : [o.at, o.phase]).filter(Boolean).sort((a, b) => a[0] < b[0] ? -1 : 1);
  if (JSON.stringify(next) === JSON.stringify(app.S.settings.schedule)) { for (const o of rows) o.failed = false; return app.draw(); }
  Object.assign(u, {busy: true, base: JSON.stringify(next), mark: rows.includes(r) ? r.id : 'all'});
  const ok = await app.save(PATH, next);
  u.busy = false;
  if (ok) for (const o of rows) { o.failed = false; if (!o.wrong && o.at) Object.assign(o, {saved: [o.at, o.phase], fresh: false}); }
  else if (rows.includes(r)) r.failed = true;
  else u.rows = null; // a removal that did not go through: show the row again
  rows.sort((a, b) => (holds(a) || '99') < (holds(b) || '99') ? -1 : 1);
  app.draw();
}

function slot(app, r, time) {
  const rows = app.ui.rows, S = app.S, own = app.ui.mark === r.id, part = !r.wrong && !r.fresh && pieces(S.settings.schedule).find(p => p.at === r.at);
  const now = part && pieces(S.settings.schedule).some(p => p.at === r.at && minutes(time) >= p.from && minutes(time) < p.to);
  const names = Object.entries(S.phases || {});
  const trouble = r.wrong || r.failed && (app.note(PATH).error ? '没有存上，时间还是原来的。' + app.note(PATH).error : '没有存上。');
  return html`<div class="row slot ${now ? 'now' : ''}" data-key="${r.id}">
    <i class="tint" style="background:var(--${r.phase})"></i>
    <input class="input num" inputmode="numeric" data-change="slot-time" data-arg="${r.id}" value="${r.at}" placeholder="08:30" maxlength="8" aria-label="几点开始"${attr('aria-invalid', r.wrong, 'true')} autocomplete="off">
    <span class="main sub">${part ? html`${now ? html`<b>现在</b>` : ''}到 ${part.until}，${span(minutes(part.at), minutes(part.until))}` : r.fresh && !r.wrong ? '填好时间就加上' : ''}</span>
    ${own && !trouble ? said(app, PATH) : ''}
    <select class="pick" data-change="slot-phase" data-arg="${r.id}" aria-label="${r.at || '这段'}做什么">${names.map(([id, name]) => html`<option value="${id}"${attr('selected', id === r.phase)}>${name}</option>`)}</select>
    <button type="button" class="drop" data-do="slot-drop" data-arg="${r.id}" aria-label="删掉 ${r.at || '这段'}" title="${rows.length > 1 ? '删掉' : '至少留一段'}"${attr('disabled', rows.length < 2)}>${icon('close')}</button>
    ${trouble ? html`<p class="bad-text" role="alert">${trouble}${r.failed ? text('再存一次', 'slot-again', r.id) : ''}</p>` : ''}
  </div>`;
}

/** What she is doing and until when. */
function headline(app, time) {
  const S = app.S, late = S.onlineOverride?.until || 0, day = pieces(S.settings.schedule);
  const here = day.findIndex(p => minutes(time) >= p.from && minutes(time) < p.to);
  const next = [...day.slice(here + 1), ...day.slice(0, here)].find(p => p.phase !== day[here].phase);
  const name = p => S.phases?.[p?.phase] || '';
  if (late > app.now) return ['暂时在线', `到 ${clock(late, app.zone)} 都不睡，然后按作息来。`];
  if (!next) return [phaseText(S), '一整天都是这样。'];
  return S.schedulePhase === 'sleep' ? [phaseText(S), `${next.at} 醒。`] : [phaseText(S), next.phase === 'sleep' ? `${next.at} 去睡觉。` : `到 ${next.at}，然后${name(next)}。`];
}

function awake(app, time) {
  const until = app.S.onlineOverride?.until || 0, busy = app.note('online').busy;
  if (until > app.now) return row(`在线到 ${clock(until, app.zone)}`, html`${said(app, 'online')}${button('现在结束', 'online', 0, {disabled: busy})}`, {sub: '到点她自己回到作息里。', key: 'online'});
  const starts = app.S.settings.schedule.map(([at]) => at).sort(), next = starts.find(at => at > time) || starts[0];
  return row('让她暂时在线', html`${said(app, 'online')}<span class="acts">${[[1, '1 小时'], [3, '3 小时'], ['next', '到 ' + next]].map(([v, t]) => button(t, 'online', v, {disabled: busy}))}</span>`,
    {sub: `这段时间她不睡${app.S.settings.share ? '，也会主动分享' : ''}。`, key: 'online', cls: 'online'});
}

export default {
  title: '作息',
  view(app) {
    const S = app.S;
    if (!S.settings.schedule?.length) return {body: html`<div class="page"></div>`};
    const rows = slots(app), time = clock(app.now, app.zone), {city, land} = place(app.zone), [head, line] = headline(app, time);
    const changed = JSON.stringify(S.settings.schedule) !== JSON.stringify(S.defaults?.schedule);
    return {body: html`<div class="page">
      <section class="group" data-key="today"><div class="card today">
        <div class="today-head"><h2>${head}</h2><time class="num">${time}</time><p>${line}</p><span>${city}</span></div>
        ${tide(app, time, S.phases || {})}
        ${awake(app, time)}
      </div></section>
      ${group('一天怎么过', html`${rows.map(r => slot(app, r, time))}
        <div class="row" data-key="slot-more">${button('加一段', 'slot-add', '', {disabled: rows.length >= MOST})}<span class="main sub">${rows.length >= MOST ? `最多 ${MOST} 段。` : ''}</span></div>`,
      {key: 'slots', aside: html`${app.ui.mark === 'all' ? said(app, PATH) : ''}${changed ? text('恢复默认', 'slot-first') : ''}`,
        note: html`她睡着时在群里不说话${app.mate ? '，有人叫她，醒来一刻钟内会补上' : ''}。休息和闲聊的时候才会主动分享。私聊不看作息，什么时候都会回。`})}
      ${group('按哪里的时间', html`<button type="button" class="row" data-do="city"><span class="main">${city}<small>${land ? land + '，' : ''}${app.zone}</small></span>${said(app, 'settings.timezone')}<span class="value num">${time}</span>${icon('go', 'go')}</button>`,
        {key: 'zone', note: app.mate ? '作息和工作台里的时间都跟着它。她在聊天里说几点，一直按北京时间。' : '作息和工作台里的时间都跟着它。'})}
    </div>`};
  },
  painted(app, el) {
    const want = app.ui.focus;
    if (!want) return;
    app.ui.focus = '';
    el.querySelector(`[data-key="${want}"] input`)?.focus();
  },
  actions: {
    ...zoneActions,
    'slot-time': (app, el) => {
      const r = app.ui.rows.find(x => x.id === el.dataset.arg);
      if (!r) return;
      el.value = r.at = readTime(el.value);
      return commit(app, r);
    },
    'slot-phase': (app, el) => { const r = app.ui.rows.find(x => x.id === el.dataset.arg); if (r) { r.phase = el.value; if (r.fresh && !r.at) app.draw(); else commit(app, r); } },
    'slot-again': (app, el) => { const r = app.ui.rows.find(x => x.id === el.dataset.arg); if (r) commit(app, r); },
    'slot-add': app => {
      const r = {id: 'slot-' + ++made, at: '', phase: app.S.phases?.free ? 'free' : Object.keys(app.S.phases || {})[0], saved: null, fresh: true};
      app.ui.rows.push(r);
      app.ui.focus = r.id;
      app.draw();
    },
    'slot-drop': (app, el) => {
      const r = app.ui.rows.find(x => x.id === el.dataset.arg);
      if (!r || app.ui.rows.length < 2) return;
      app.ui.rows = app.ui.rows.filter(x => x !== r);
      return r.saved ? commit(app, r) : app.draw();
    },
    'slot-show': (app, el) => {
      const r = app.ui.rows.find(x => x.at === el.dataset.arg), at = r && document.querySelector(`[data-key="${r.id}"]`);
      at?.scrollIntoView({block: 'center', behavior: 'smooth'});
      at?.animate({background: ['var(--fill-press)', 'transparent']}, {duration: 1400, easing: 'ease-out'});
    },
    'slot-first': async app => {
      if (!await app.confirm({title: '恢复原来的作息？', text: `换回最初的 ${app.S.defaults.schedule.length} 段，你改过的时间不会留下。`, yes: '恢复默认'})) return;
      app.ui.mark = 'all';
      if (await app.save(PATH, structuredClone(app.S.defaults.schedule))) { app.ui.rows = null; app.draw(); }
    },
    online: (app, el) => {
      const v = el.dataset.arg, u = app.ui;
      return app.run('online', async () => { app.S = await app.api('online-override', {room: app.room, hours: v === 'next' ? v : Number(v)}); if (app.ui === u) app.draw(); }, v === '0' ? '已结束' : '');
    },
  },
};
