// How much of today is used, the last two weeks as a chart, and the limits that stop her.
import {html, attr, clock, num, when} from './ui-dom.mjs';
import {button, empty, group, link, row, tech, waiting} from './ui-kit.mjs';
import {lead, pick, tokens, wan} from './ui-settings-kit.mjs';
import {amount, dollarUse, halted, hits, priced, share as used, tokenUse, unpriced, usd} from './ui-spend.mjs';

const QUIET = 92; // per cent; past this she speaks only when spoken to
const PARTS = [['chat', '聊天'], ['notes', '日记和印象'], ['other', '其他']];
const TIMES = [[0, '0（停止回复）'], [200, '200 次'], [500, '500 次'], [1000, '1,000 次'], [1500, '1,500 次'], [2000, '2,000 次']];
const amounts = (zero, list) => [[0, zero], ...list.map(n => [n * 1e4, `${num(n)} 万 Token`])];
const AMOUNTS = amounts('0（停止回复）', [50, 100, 200, 400, 600, 800]);
const MONEY = [[0, '0（停止回复）'], ...[1, 2, 5, 10, 20, 50].map(n => [n, '$' + n])];

const resets = app => app.S.usage.resets_at || (Math.floor(app.now / 86400) + 1) * 86400;
const back = app => when(resets(app), app.now, app.zone);

function today(app) {
  const u = app.S.usage, off = halted(u);
  const share = used(u) * 100, shown = Math.min(100, Math.round(share));
  const [tone, head, line] = off ? ['bad', '每日上限为 0，已停止回复', '提高上限后恢复回复。']
    : share >= 100 ? ['bad', '今日额度已用完', `${back(app)} 恢复。在此之前不会回复。`]
    : u.quiet ? ['warn', `今日已用 ${shown}%，即将用完`, `已停止主动发言，提到她时仍会回复。${back(app)} 恢复。`]
    : ['ok', `今日已用 ${shown}%`, `${share < 50 ? '额度充足。' : '已使用一半以上，回复不受影响。'}${back(app)} 重置。`];
  return lead(tone, head, line, '', off ? '' : html`<div class="meter" role="meter" aria-label="今日额度" aria-valuemin="0" aria-valuemax="100" aria-valuenow="${shown}"><i style="width:${shown}%"></i><b style="left:${QUIET}%"></b></div>
    <div class="meter-note"><span>调用 ${num(u.calls)} 次，上限 ${num(u.daily_calls)} 次</span><span>${amount(u)}</span>${unpriced(u) ? html`<span>另有 ${tokens(unpriced(u))} 无法计价</span>` : ''}<span class="mark">超过竖线后停止主动发言</span></div>`);
}

/** The next round number that is easy to read on an axis. */
export function ceiling(max) {
  const unit = 10 ** Math.floor(Math.log10(max || 1));
  return [1, 2, 3, 4, 5, 6, 8, 10].map(n => n * unit).find(n => n >= max);
}
// A day here runs from reset to reset, so its middle gives the date she would call it.
const dayOf = d => Date.parse(d.day + 'T12:00:00Z') / 1000;

/** The same days in dollars. A day from before prices were kept has no amount, which is not the same as nothing spent. */
const inMoney = d => ({...d, tokens: d.usd || 0, chat: d.usd_chat || 0, notes: d.usd_notes || 0, other: d.usd_other || 0, unknown: d.usd == null && d.tokens > 0});
const known = app => app.history?.days?.some(d => d.usd > 0);
const money = app => known(app) && (app.ui.unit ? app.ui.unit === 'usd' : priced(app.S.usage));
const units = app => known(app) ? html`<span class="seg" role="radiogroup" aria-label="单位">${[['usd', '金额'], ['tokens', 'Token']].map(([v, text]) => html`<label><input type="radio" name="unit" value="${v}" data-change="unit"${attr('checked', (v === 'usd') === money(app))}><span>${text}</span></label>`)}</span>` : '';

function history(app) {
  const paid = money(app), full = paid ? usd : tokens, brief = paid ? usd : wan;
  const h = app.history || {}, days = (h.days || []).map(d => paid ? inMoney(d) : d), max = Math.max(0, ...days.map(d => d.tokens));
  if (!h.days) return h.error ? empty('无法载入用量', h.error, button('重试', 'history')) : waiting();
  if (!max) return empty('最近两周没有用量', '开始聊天后，每日用量将显示在这里。');
  const limit = (paid ? app.S.usage.daily_usd : priced(app.S.usage) ? 0 : app.S.usage.daily_tokens) || 0, top = ceiling(limit > max * 1.6 ? max : Math.max(max, limit)), last = days.length - 1;
  const at = app.ui.peek ?? app.ui.day ?? last, d = days[at];
  const name = (x, i) => i === last ? '今天' : clock(dayOf(x), app.zone, {month: 'long', day: 'numeric'});
  const share = (n, all) => all ? `，占 ${Math.round(n / all * 100)}%` : '';
  const amountOf = x => x.tokens ? full(x.tokens) : x.unknown ? '没有金额记录' : '无用量';
  return html`<div class="read"><div><b>${name(d, at)}</b><strong>${amountOf(d)}</strong>${d.calls ? html`<small>调用 ${num(d.calls)} 次${hits(d) && `，缓存命中 ${hits(d)}`}</small>` : ''}${paid && d.unpriced ? html`<small>另有 ${tokens(d.unpriced)} 无法计价</small>` : ''}</div>
      <ul>${PARTS.map(([id, label]) => html`<li class="${id}"><i></i>${label}<b class="num">${brief(d[id])}</b></li>`)}</ul></div>
    <div class="plot">
      ${(limit === top ? [.5] : [1, .5]).map(y => html`<i class="grid" style="bottom:${y * 100}%"><span>${brief(top * y)}</span></i>`)}
      ${limit && limit <= top ? html`<i class="grid cap" style="bottom:${limit / top * 100}%"><span>每日上限 ${brief(limit)}</span></i>` : ''}
      <div class="days" role="radiogroup" aria-label="选择日期以查看用量">${days.map((x, i) => html`<label class="day" data-key="${x.day}" data-at="${i}"${attr('data-on', i === at)}>
        <input type="radio" name="day" value="${i}" data-change="day"${attr('checked', i === (app.ui.day ?? last))} aria-label="${name(x, i)}，${amountOf(x)}">
        <span class="stack">${PARTS.map(([id]) => x[id] ? html`<i class="${id}" style="height:${x[id] / top * 100}%"></i>` : '')}</span>
        <em class="num${i === last ? ' now' : ''}">${i === last ? '今天' : clock(dayOf(x), app.zone, {day: 'numeric'}).replace(/\D/g, '')}</em></label>`)}</div>
    </div>
    <div class="vh"><table><caption>最近 ${days.length} 天的每日用量</caption><thead><tr><th>日期</th><th>次数</th><th>合计</th>${PARTS.map(([, label]) => html`<th>${label}</th>`)}<th>缓存命中</th></tr></thead>
      <tbody>${days.map((x, i) => html`<tr><th>${name(x, i)}</th><td>${num(x.calls)}</td><td>${paid ? amountOf(x) : num(x.tokens)}</td>${PARTS.map(([id]) => html`<td>${paid ? usd(x[id]) : num(x[id])}${share(x[id], x.tokens)}</td>`)}<td>${hits(x) || '没有记录'}</td></tr>`)}</tbody></table></div>`;
}

/** Learning and diaries have their own share, changed on the skills page. */
function study(app) {
  const b = app.ws?.budget, auto = app.ws?.spend?.auto;
  if (!auto && !b?.limit) return '';
  const left = Math.max(0, Math.min(1, auto?.left ?? (b.remaining ?? b.limit - b.used) / b.limit));
  const used = Math.round((1 - left) * 100);
  return group('', link('skills', '学习与日记', left ? `已用 ${used}%` : '已用完', {sub: left ? '使用独立额度，不影响聊天。' : `今日已暂停，${back(app)} 恢复。`}), {key: 'study'});
}

function details(app) {
  const u = app.S.usage, ops = app.S.operations || [];
  return group('', tech([['模型调用', `${num(u.calls)} / ${num(u.daily_calls)}`], ['计入额度的 Token', u.mode === 'usd' ? num(u.charged_tokens) : `${num(tokenUse(u))} / ${num(u.daily_tokens)}`], ['其中估算的金额', u.estimated_usd ? usd(u.estimated_usd) : ''], ['模型报告的 Token', num(u.actual_tokens)],
    ['输入', num(u.prompt_tokens)], ['输出', num(u.completion_tokens)], ['其中读缓存', u.cached_tokens === undefined ? '' : num(u.cached_tokens)], ['正在占用', u.reserved_tokens ? num(u.reserved_tokens) : ''],
    ['没有报告用量的调用', num(u.calls - (u.metered_calls ?? u.calls))], ['失败', u.failures === undefined ? '' : num(u.failures)], ['图片', u.images === undefined ? '' : num(u.images)], ['联网搜索', u.search_calls === undefined ? '' : num(u.search_calls)]],
    ops.length ? html`<table class="ops"><caption>最近的调用</caption><tbody>${ops.map(o => html`<tr><td>${when(o.ts, app.now, app.zone)}</td><td>${o.task}</td><td>${o.outcome === 'ok' ? '成功' : o.outcome}</td><td class="num">${o.usd != null ? usd(o.usd) : o.charged === undefined ? '' : num(o.charged)}</td></tr>`)}</tbody></table>` : ''));
}

async function load(app) {
  try { app.history = {days: (await app.api('usage-history', {days: 14})).days || []}; }
  catch (error) { app.history = {days: app.history?.days, error: error.message}; }
  app.draw();
}
/** Going to zero, or below what is already used, silences her at once: say so first. */
async function limit(app, name, el) {
  const value = Number(el.value), u = app.S.usage, calls = name === 'daily', used = calls ? u.calls : name === 'usd' ? dollarUse(u) : tokenUse(u);
  const active = calls || (name === 'usd') === priced(u);
  const show = n => calls ? `${num(n)} 次` : name === 'usd' ? usd(n) : tokens(n);
  if (active && value <= used && !await app.confirm(value ? {title: '要更改上限吗？', text: `今日已用 ${show(used)}，超过新的上限 ${show(value)}。更改后将立即停止回复，直到${back(app)}。`, yes: '更改', bad: true}
    : {title: '要停止所有回复吗？', text: '上限设为 0 后，群聊和私聊均不回复，直到提高上限。', yes: '设为 0', bad: true})) return app.draw();
  if (await app.save('settings.' + name, value)) app.refresh();
}

/** DeepSeek asks twice as much in Chinese office hours. */
function period(app) {
  const r = app.S.usage.rate, peak = r?.period === 'peak';
  if (!r?.period) return '';
  const until = r.until ? when(r.until, app.now, app.zone) : '';
  return row('当前价格', html`<span class="value">${peak ? '高峰价' : '低谷价'}</span>`, {sub: until && (peak ? `${until} 后降为一半。` : `${until} 后翻倍。`), key: 'rate'});
}
function limits(app) {
  const S = app.S, u = S.usage, paid = priced(u);
  const why = paid ? '金额按官方价格计算，以服务商账单为准。' : u.mode !== 'tokens' ? '' : S.modelLink?.selected === 'subscription' ? 'ChatGPT 订阅不按用量收费，因此按 Token 计算。' : '无法读取当前模型的价格，因此按 Token 计算。';
  return group('每日上限', html`${pick(app, 'settings.daily', '模型调用次数', TIMES, S.settings.daily, 'daily', {unusual: n => `${num(n)} 次`})}
        ${paid ? pick(app, 'settings.usd', '金额', MONEY, u.daily_usd, 'usd', {unusual: usd}) : ''}
        ${paid && !unpriced(u) ? '' : pick(app, 'settings.tokens', paid ? '无法计价的 Token' : 'Token 用量', AMOUNTS, S.settings.tokens, 'tokens', {unusual: tokens})}
        ${period(app)}`,
        {note: `由群聊、私聊和表情识别共用。${paid && unpriced(u) ? '调用次数或金额达到上限后即停止，“无法计价的 Token”只限制没有价格的模型。' : '任意一项达到上限后即停止。'}${why}`});
}

const wired = new WeakSet();
export default {
  title: '用量',
  enter: load,
  tick: (app, beat) => { if (beat % 14 === 0) load(app); },
  view: app => ({body: html`<div class="page usage">
      ${today(app)}
      ${group('最近两周', history(app), {cls: 'chart', key: 'history', aside: units(app), note: app.history?.days?.some(d => d.tokens) && `每日用量在 ${clock(resets(app), app.zone)} 重置。模型未报告用量时按估算计入。日记和印象使用“学习与日记”额度，不计入每日上限。`})}
      ${limits(app)}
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
    unit: (app, el) => { app.ui.unit = el.value; app.draw(); },
    daily: (app, el) => limit(app, 'daily', el),
    usd: (app, el) => limit(app, 'usd', el),
    tokens: (app, el) => limit(app, 'tokens', el),
  },
};
