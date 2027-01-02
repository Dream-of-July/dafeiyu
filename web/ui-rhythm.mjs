// Her day, drawn by ui-voice.mjs: the tide of a whole day, the times it is made of, staying up for a while, and whose clock she keeps.
import {html, attr, clock} from './ui-dom.mjs';
import {icon} from './ui-icons.mjs';
import {button, group, row, said, text, toggle} from './ui-kit.mjs';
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
const check = (rows, r) => !r.at ? '请输入时间，例如 08:30。' : !TIME.test(r.at) ? '请使用 08:30 这样的格式。'
  : rows.some(o => o !== r && holds(o) === r.at) ? `${r.at} 已有安排，请选择其他时间。` : '';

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
  const rows = app.ui.rows, last = r.saved && rows.filter(o => o.saved).length < 2, S = app.S, own = app.ui.mark === r.id, part = !r.wrong && !r.fresh && pieces(S.settings.schedule).find(p => p.at === r.at);
  const now = part && pieces(S.settings.schedule).some(p => p.at === r.at && minutes(time) >= p.from && minutes(time) < p.to);
  const names = Object.entries(S.phases || {});
  const trouble = r.wrong || r.failed && (app.note(PATH).error ? '无法保存，时间未更改。' + app.note(PATH).error : '无法保存。');
  return html`<div class="row slot ${now ? 'now' : ''}" data-key="${r.id}">
    <i class="tint" style="background:var(--${r.phase})"></i>
    <input class="input num" inputmode="numeric" data-change="slot-time" data-arg="${r.id}" value="${r.at}" placeholder="08:30" maxlength="8" aria-label="开始时间"${attr('aria-invalid', r.wrong, 'true')} autocomplete="off">
    <span class="main sub">${part ? html`${now ? html`<b>现在</b>` : ''}至 ${part.until}，${span(minutes(part.at), minutes(part.until))}` : r.fresh && !r.wrong ? '输入时间后添加' : ''}</span>
    ${own && !trouble ? said(app, PATH) : ''}
    <select class="pick" data-change="slot-phase" data-arg="${r.id}" aria-label="${r.at || '此时段'}的状态">${names.map(([id, name]) => html`<option value="${id}"${attr('selected', id === r.phase)}>${name}</option>`)}</select>
    <button type="button" class="drop" data-do="slot-drop" data-arg="${r.id}" aria-label="删除 ${r.at || '此时段'}" title="${last ? '至少保留一个时段' : '删除'}"${attr('disabled', last)}>${icon('close')}</button>
    ${trouble ? html`<p class="bad-text" role="alert">${trouble}${r.failed ? text('重试', 'slot-again', r.id) : ''}</p>` : ''}
  </div>`;
}

/** What she is doing and until when. */
function headline(app, time) {
  const S = app.S, late = S.onlineOverride?.until || 0, day = pieces(S.settings.schedule);
  const here = day.findIndex(p => minutes(time) >= p.from && minutes(time) < p.to);
  const next = [...day.slice(here + 1), ...day.slice(0, here)].find(p => p.phase !== day[here].phase);
  const name = p => S.phases?.[p?.phase] || '';
  if (late > app.now) return ['临时在线', `在线至 ${clock(late, app.zone)}，之后恢复作息。`];
  if (S.fatigue?.resting && S.schedulePhase !== 'sleep') return ['聊累了，歇会儿', `${clock(S.fatigue.until, app.zone)} 左右回来。`];
  if (!next) return [phaseText(S), '全天保持此状态。'];
  return S.schedulePhase === 'sleep' ? [phaseText(S), `${next.at} 醒来。`] : [phaseText(S), next.phase === 'sleep' ? `${next.at} 入睡。` : `至 ${next.at}，之后${name(next)}。`];
}

function awake(app, time) {
  const until = app.S.onlineOverride?.until || 0, busy = app.note('online').busy;
  if (until > app.now) return row(`在线至 ${clock(until, app.zone)}`, html`${said(app, 'online')}${button('立即结束', 'online', 0, {disabled: busy})}`, {sub: '结束后自动恢复作息。', key: 'online'});
  const starts = app.S.settings.schedule.map(([at]) => at).sort(), next = starts.find(at => at > time) || starts[0];
  return row('临时在线', html`${said(app, 'online')}<span class="acts">${[[1, '1 小时'], [3, '3 小时'], ['next', '到 ' + next]].map(([v, t]) => button(t, 'online', v, {disabled: busy}))}</span>`,
    {sub: `在此期间保持清醒${app.S.settings.share ? '，并可主动分享' : ''}。`, key: 'online', cls: 'online'});
}

/** Talking wears her out. How far along she is, and whether it counts at all. */
export function tired(app) {
  const {fatigue: f, controls} = app.S;
  if (typeof controls.fatigue !== 'boolean') return '';
  return group('', html`${toggle(app, 'controls.fatigue', '疲劳值', {sub: '聊得越久越高，发言频率越高则涨得越慢。满了她会去歇约 20 分钟，期间只回复你和急事，其他消息等她回来再看。'})}
    ${controls.fatigue && f?.on ? html`<div class="row col" data-key="tired"><span class="main tired"><span>${f.resting ? '正在恢复' : '现在'}</span><b class="num">${f.value}</b>${said(app, 'fatigue')}${f.resting || f.value >= 70 ? button('重置', 'fatigue', '', {disabled: app.note('fatigue').busy}) : ''}</span>
      <div class="bar-track ${f.resting || f.value >= 70 ? 'warn' : ''}" role="progressbar" aria-label="疲劳值" aria-valuemin="0" aria-valuemax="100" aria-valuenow="${f.value}"><i style="width:${f.value}%"></i></div></div>` : ''}`, {key: 'fatigue'});
}

/** Now, what today looks like, and staying up for a while. */
export const today = app => {
  const time = clock(app.now, app.zone), [head, line] = headline(app, time);
  return html`<section class="group" data-key="today"><div class="card today">
        <div class="today-head"><h2>${head}</h2><time class="num">${time}</time><p>${line}</p><span>${place(app.zone).city}</span></div>
        ${tide(app, time, app.S.phases || {})}
        ${awake(app, time)}
      </div></section>`;
};
export const agenda = app => {
  const S = app.S, rows = slots(app), time = clock(app.now, app.zone);
  return group('每日安排', html`${rows.map(r => slot(app, r, time))}
        <div class="row" data-key="slot-more">${button('添加时段', 'slot-add', '', {disabled: rows.length >= MOST})}<span class="main sub">${rows.length >= MOST ? `最多 ${MOST} 个时段。` : ''}</span></div>`,
      {key: 'slots', aside: html`${app.ui.mark === 'all' ? said(app, PATH) : ''}${JSON.stringify(S.settings.schedule) !== JSON.stringify(S.defaults?.schedule) ? text('恢复默认', 'slot-first') : ''}`,
        note: html`睡眠时不在群聊中发言，醒来后约 15 分钟内回复期间提到她的消息。私聊不受作息影响。`});
};
export const clockOf = app => {
  const {city, land} = place(app.zone);
  return group('时区', html`<button type="button" class="row" data-do="city"><span class="main">${city}<small>${land ? land + '，' : ''}${app.zone}</small></span>${said(app, 'settings.timezone')}<span class="value num">${clock(app.now, app.zone)}</span>${icon('go', 'go')}</button>`,
        {key: 'zone'});
};
/** A new time of day is typed right away. */
export function focusSlot(app, el) {
  const want = app.ui.focus;
  if (!want) return;
  app.ui.focus = '';
  el.querySelector(`[data-key="${want}"] input`)?.focus();
}
export const rhythmActions = {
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
    if (!r || r.saved && app.ui.rows.filter(o => o.saved).length < 2) return;
    app.ui.rows = app.ui.rows.filter(x => x !== r);
    return r.saved ? commit(app, r) : app.draw();
  },
  'slot-show': (app, el) => {
    const r = app.ui.rows.find(x => x.at === el.dataset.arg), at = r && document.querySelector(`[data-key="${r.id}"]`);
    at?.scrollIntoView({block: 'center', behavior: 'smooth'});
    at?.animate({background: ['var(--fill-press)', 'transparent']}, {duration: 1400, easing: 'ease-out'});
  },
  fatigue: app => app.run('fatigue', async () => { app.S = await app.api('fatigue-reset', {room: app.room}); app.draw(); }),
  'slot-first': async app => {
    if (!await app.confirm({title: '要恢复默认作息吗？', text: `将恢复为默认的 ${app.S.defaults.schedule.length} 个时段，当前安排会被替换。`, yes: '恢复默认'})) return;
    app.ui.mark = 'all';
    if (await app.save(PATH, structuredClone(app.S.defaults.schedule))) { app.ui.rows = null; app.draw(); }
  },
  online: (app, el) => {
    const v = el.dataset.arg, u = app.ui;
    return app.run('online', async () => { app.S = await app.api('online-override', {room: app.room, hours: v === 'next' ? v : Number(v)}); if (app.ui === u) app.draw(); }, v === '0' ? '已结束' : '');
  },
};
