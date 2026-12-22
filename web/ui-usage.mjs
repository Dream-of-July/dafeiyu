// How much of today is used, the last two weeks as a chart, and the limits that stop her.
import {html, attr, clock, num, when} from './ui-dom.mjs';
import {button, empty, group, link, tech, waiting} from './ui-kit.mjs';
import {lead, pick, wan, words} from './ui-settings-kit.mjs';

const QUIET = 92; // per cent; past this she speaks only when spoken to
const PARTS = [['chat', '聊天'], ['notes', '日记和印象'], ['other', '其他']];
const TIMES = [[0, '0，不让她说话'], [200, '200 次'], [500, '500 次'], [1000, '1,000 次'], [1500, '1,500 次'], [2000, '2,000 次']];
const amounts = (zero, list) => [[0, zero], ...list.map(n => [n * 1e4, `${num(n)} 万字`])];
const AMOUNTS = amounts('0，不让她说话', [50, 100, 200, 400, 600, 800]);

const part = (n, all) => all ? n / all * 100 : 100;
const resets = app => app.S.usage.resets_at || (Math.floor(app.now / 86400) + 1) * 86400;
const back = app => when(resets(app), app.now, app.zone);

function today(app) {
  const u = app.S.usage, off = !u.daily_calls || !u.daily_tokens;
  const share = Math.max(part(u.calls, u.daily_calls), part(u.charged_tokens, u.daily_tokens)), shown = Math.min(100, Math.round(share));
  const [tone, head, line] = off ? ['bad', '每日上限是 0，她现在不说话', '在下面调高，她就能接着聊。']
    : share >= 100 ? ['bad', '今天的额度用完了', `${back(app)} 恢复，之前她不会说话。`]
    : u.quiet ? ['warn', `今天用了 ${shown}%，快用完了`, `没人叫她时不再主动开口，叫她还会回。${back(app)} 恢复。`]
    : ['ok', `今天用了 ${shown}%`, `${share < 50 ? '还很够。' : '用掉一大半了，还不影响她说话。'}${back(app)} 重新开始算。`];
  return lead(tone, head, line, '', off ? '' : html`<div class="meter" role="meter" aria-label="今天的额度" aria-valuemin="0" aria-valuemax="100" aria-valuenow="${shown}"><i style="width:${shown}%"></i><b style="left:${QUIET}%"></b></div>
    <div class="meter-note"><span>想了 ${num(u.calls)} 次，最多 ${num(u.daily_calls)} 次</span><span>读写了 ${words(u.charged_tokens)}，最多 ${words(u.daily_tokens)}</span><span class="mark">过了竖线，她就不主动开口了</span></div>`);
}

/** The next round number that is easy to read on an axis. */
export function ceiling(max) {
  const unit = 10 ** Math.floor(Math.log10(max || 1));
  return [1, 2, 3, 4, 5, 6, 8, 10].map(n => n * unit).find(n => n >= max);
}
// A day here runs from reset to reset, so its middle gives the date she would call it.
const dayOf = d => Date.parse(d.day + 'T12:00:00Z') / 1000;

function history(app) {
  const h = app.history || {}, days = h.days || [], max = Math.max(0, ...days.map(d => d.tokens));
  if (!h.days) return h.error ? empty('没读到最近的用量', h.error, button('再试一次', 'history')) : waiting();
  if (!max) return empty('这两周还没有用量', '她聊起来以后，每天用了多少都会记在这里。');
  const limit = app.S.usage.daily_tokens, top = ceiling(limit > max * 1.6 ? max : Math.max(max, limit)), last = days.length - 1;
  const at = app.ui.peek ?? app.ui.day ?? last, d = days[at];
  const name = (x, i) => i === last ? '今天' : clock(dayOf(x), app.zone, {month: 'long', day: 'numeric'});
  const share = (n, all) => all ? `，占 ${Math.round(n / all * 100)}%` : '';
  return html`<div class="read"><div><b>${name(d, at)}</b><strong>${d.tokens ? words(d.tokens) : '没有用'}</strong>${d.calls ? html`<small>想了 ${num(d.calls)} 次</small>` : ''}</div>
      <ul>${PARTS.map(([id, label]) => html`<li class="${id}"><i></i>${label}<b class="num">${wan(d[id])}</b></li>`)}</ul></div>
    <div class="plot">
      ${(limit === top ? [.5] : [1, .5]).map(y => html`<i class="grid" style="bottom:${y * 100}%"><span>${wan(top * y)}</span></i>`)}
      ${limit && limit <= top ? html`<i class="grid cap" style="bottom:${limit / top * 100}%"><span>每天上限 ${wan(limit)}</span></i>` : ''}
      <div class="days" role="radiogroup" aria-label="选一天，看那天用了多少">${days.map((x, i) => html`<label class="day" data-key="${x.day}" data-at="${i}"${attr('data-on', i === at)}>
        <input type="radio" name="day" value="${i}" data-change="day"${attr('checked', i === (app.ui.day ?? last))} aria-label="${name(x, i)}，${x.tokens ? words(x.tokens) : '没有用'}">
        <span class="stack">${PARTS.map(([id]) => x[id] ? html`<i class="${id}" style="height:${x[id] / top * 100}%"></i>` : '')}</span>
        <em class="num${i === last ? ' now' : ''}">${i === last ? '今天' : clock(dayOf(x), app.zone, {day: 'numeric'}).replace(/\D/g, '')}</em></label>`)}</div>
    </div>
    <div class="vh"><table><caption>最近 ${days.length} 天每天用了多少</caption><thead><tr><th>哪天</th><th>次数</th><th>一共</th>${PARTS.map(([, label]) => html`<th>${label}</th>`)}</tr></thead>
      <tbody>${days.map((x, i) => html`<tr><th>${name(x, i)}</th><td>${num(x.calls)}</td><td>${num(x.tokens)}</td>${PARTS.map(([id]) => html`<td>${num(x[id])}${share(x[id], x.tokens)}</td>`)}</tr>`)}</tbody></table></div>`;
}

/** Learning and diaries have their own share, changed on the skills page. */
function study(app) {
  const b = app.ws?.budget;
  if (!b?.limit) return '';
  const left = Math.max(0, b.limit - b.used), used = Math.min(100, Math.round(b.used / b.limit * 100));
  return group('', link('skills', '学新本事和写日记', left ? `用了 ${used}%` : '用完了', {sub: left ? '另有一份额度，不占聊天的。' : `今天先停下，${back(app)} 接着来。`}), {key: 'study'});
}

function details(app) {
  const u = app.S.usage, ops = app.S.operations || [];
  return group('', tech([['模型调用', `${num(u.calls)} / ${num(u.daily_calls)}`], ['计入额度的 Token', `${num(u.charged_tokens)} / ${num(u.daily_tokens)}`], ['模型报告的 Token', num(u.actual_tokens)],
    ['输入', num(u.prompt_tokens)], ['输出', num(u.completion_tokens)], ['其中读缓存', u.cached_tokens === undefined ? '' : num(u.cached_tokens)], ['正在占用', u.reserved_tokens ? num(u.reserved_tokens) : ''],
    ['没有报告用量的调用', num(u.calls - (u.metered_calls ?? u.calls))], ['失败', u.failures === undefined ? '' : num(u.failures)], ['图片', u.images === undefined ? '' : num(u.images)], ['联网搜索', u.search_calls === undefined ? '' : num(u.search_calls)]],
    ops.length ? html`<table class="ops"><caption>最近的调用</caption><tbody>${ops.map(o => html`<tr><td>${when(o.ts, app.now, app.zone)}</td><td>${o.task}</td><td>${o.outcome === 'ok' ? '成功' : o.outcome}</td><td class="num">${o.charged === undefined ? '' : num(o.charged)}</td></tr>`)}</tbody></table>` : ''));
}

async function load(app) {
  try { app.history = {days: (await app.api('usage-history', {days: 14})).days || []}; }
  catch (error) { app.history = {days: app.history?.days, error: error.message}; }
  app.draw();
}
/** Going to zero, or below what is already used, silences her at once: say so first. */
async function limit(app, name, el) {
  const value = Number(el.value), u = app.S.usage, calls = name === 'daily', used = calls ? u.calls : u.charged_tokens, show = n => calls ? `${num(n)} 次` : words(n);
  if (value <= used && !await app.confirm(value ? {title: '她会马上停下来', text: `今天已经用了 ${show(used)}，改成 ${show(value)}就等于用完了，她要到${back(app)} 才会再说话。`, yes: '改成这个', bad: true}
    : {title: '让她停止说话？', text: '设成 0 以后，群里和私聊她都不说话，直到你调回来。', yes: '设成 0', bad: true})) return app.draw();
  if (await app.save('settings.' + name, value)) app.refresh();
}

const wired = new WeakSet();
export default {
  title: '用量',
  enter: load,
  tick: (app, beat) => { if (beat % 14 === 0) load(app); },
  view: app => ({body: html`<div class="page usage">
      ${today(app)}
      ${group('最近两周', history(app), {cls: 'chart', key: 'history', note: app.history?.days?.some(d => d.tokens) && `一天从 ${clock(resets(app), app.zone)} 算到第二天 ${clock(resets(app), app.zone)}。字数是估算的。日记和印象用的是「学东西」的额度，不算在每天上限里。`})}
      ${group('每天的上限', html`${pick(app, 'settings.daily', '一天最多想几次', TIMES, app.S.settings.daily, 'daily', {sub: '每看一次群、每回一句，都要想一到几次。', unusual: n => `${num(n)} 次`})}
        ${pick(app, 'settings.tokens', '一天最多读写多少', AMOUNTS, app.S.settings.tokens, 'tokens', {sub: '聊天记录越长，每次读得越多。', unusual: words})}`,
        {note: '群聊、私聊和认表情共用。哪一项先到，都算用完。'})}
      ${study(app)}
      ${details(app)}
    </div>`}),
  painted(app, el) {
    const box = el.querySelector('.days');
    if (!box || wired.has(box)) return;
    wired.add(box);
    const peek = at => { if (app.ui.peek !== at) { app.ui.peek = at; app.draw(); } };
    box.addEventListener('pointerover', e => { const day = e.pointerType !== 'touch' && e.target.closest('.day'); if (day) peek(Number(day.dataset.at)); });
    box.addEventListener('pointerleave', () => peek(undefined));
  },
  actions: {
    history: load,
    day: (app, el) => { app.ui.day = Number(el.value); app.ui.peek = undefined; app.draw(); },
    daily: (app, el) => limit(app, 'daily', el),
    tokens: (app, el) => limit(app, 'tokens', el),
  },
};
