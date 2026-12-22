// How much she may spend on learning. Everyday words outside, the raw numbers only in the folded details.
import {html, num} from './ui-dom.mjs';
import {button, fold, link, row, said, stepper, tech} from './ui-kit.mjs';
import {flip, later, pick, soon} from './ui-settings-kit.mjs';
import {midnight} from './ui-skill-logic.mjs';
import {forge, ws} from './ui-skill-work.mjs';

const USUAL = 2000000, MOST = 20000000;
const share = n => `平常的 ${n / USUAL < .1 ? Math.round(n / USUAL * 1000) / 10 : Math.round(n / USUAL * 100)}%`;
/** Offered amounts. Anything else set before is shown as a share of the usual one. */
const DAILY = [[0, '不给'], [USUAL / 2, '平常的一半'], [USUAL, '平常的量'], [USUAL * 2, '平常的 2 倍'], [USUAL * 5, '平常的 5 倍'], [MOST, '平常的 10 倍']];

function dev(app) {
  const {settings: s = {}, budget: b = {}} = app.ws, daily = s.dev_tokens ?? USUAL, base = daily || USUAL, used = b.limit ? Math.min(100, Math.round(b.used / b.limit * 100)) : 0;
  const more = [[0, '不加'], [Math.round(base / 2), '半天的量'], [base, '一天的量'], [base * 2, '两天的量']].filter(([v]) => v <= MOST);
  return html`<div class="spend" data-key="spend"><div class="bar-track ${used >= 90 ? 'warn' : ''}"><i style="width:${used}%"></i></div>
      <p class="sub">${b.limit ? `今天用了 ${used}%，${midnight(app)} 重新算。` : '今天没有给额度，她学不了新东西。'}写日记和记住群友也用这一份。</p></div>
    ${flip(app, 'dev.on', '允许她学新东西', s.dev_enabled !== false, 'dev-switch', {sub: '关掉后，交给她的事会排着，已经会的照常用。'})}
    ${pick(app, 'dev.daily', '每天给多少', DAILY, daily, 'dev-daily', {unusual: share})}
    ${pick(app, 'dev.bonus', '今天再多给一点', more, b.bonus || 0, 'dev-bonus', {sub: '只管今天。', unusual: share})}
    ${stepper(app, 'dev.steps', '一件事最多做几步', {min: 5, max: 200, step: 5, unit: '步', sub: '到了还没做完就先停下，可以接着再试。', value: soon(app, 'dev.steps', s.dev_max_steps ?? 40)})}`;
}

/** Today's extra tries for small tools. Only offered once the daily ones are used up. */
function extra(app, f) {
  const studio = f.extension?.studio, cap = [20, 100].includes(studio?.maxCeiling) ? studio.maxCeiling : 10, had = studio?.bonus || 0, to = Math.min(cap, f.used + 5);
  const can = studio && f.enabled && !f.reason && f.limit > 0 && f.used >= f.limit + had && f.used < cap;
  if (!can && !had) return '';
  return row(had ? `今天多给了 ${had} 次` : '今天的次数用完了', html`${said(app, 'forge.bonus')}<span class="acts">${had ? button('撤掉', 'forge-bonus', 0) : ''}${can ? button(`再给 ${to - f.used} 次`, 'forge-bonus', to, {cls: 'go'}) : ''}</span>`, {key: 'forge.bonus', sub: '只算你在这里让她做的，只管今天。'});
}
function tools(app) {
  const f = app.S.forge;
  if (!f || typeof f.enabled !== 'boolean' || !Number.isInteger(f.limit)) return '';
  return html`<h3 class="spend-part">小工具</h3>
    ${flip(app, 'forge.on', '让她做和用小工具', f.enabled, 'forge-switch', {sub: '关掉后，小工具、上网搜资料和 QQ 上的动作都会停。'})}
    ${stepper(app, 'forge.limit', '每天为小工具最多试几次', {min: 0, max: 100, unit: '次', sub: `今天试了 ${f.used} 次。${f.limit ? '' : '0 次就是不做新的，做好的照常用。'}`, value: soon(app, 'forge.limit', f.limit)})}
    ${extra(app, f)}`;
}

export const budget = app => html`<section class="group" data-key="budget"><div class="card">${fold('学东西用多少额度', html`${dev(app)}${tools(app)}${link('settings/system', '回一句话时最多查多少', '', {sub: '在「维护」的高级里改。'})}
  ${tech([['今天已用', num(app.ws.budget?.used)], ['今天上限', num(app.ws.budget?.limit)], ['还剩', num(app.ws.budget?.remaining)], ['临时加的', num(app.ws.budget?.bonus)], ['问过模型', app.ws.budget?.calls]])}`, {key: 'budget'})}</div></section>`;

export const budgetActions = {
  /** Every stepper on this page. The rest of the app saves settings itself. */
  step(app, el) {
    const key = el.dataset.arg, value = Number(el.dataset.to);
    const send = {'dev.steps': async v => { const {message, ...out} = await app.api('ws-dev-config', {dev_max_steps: v, open: []}); app.ws = {...app.ws, ...out}; },
      'forge.limit': async v => { app.S = await app.api('forge-config', {room: app.room, enabled: app.S.forge.enabled, limit: v}); }}[key];
    return send ? later(app, key, value, send) : app.save(key, value);
  },
  'dev-switch': (app, el) => ws(app, 'dev.on', 'ws-dev-config', {dev_enabled: el.checked}, el.checked ? '打开了' : '关掉了'),
  'dev-daily': (app, el) => ws(app, 'dev.daily', 'ws-dev-config', {dev_tokens: Number(el.value)}, '已保存'),
  'dev-bonus': (app, el) => ws(app, 'dev.bonus', 'ws-bonus', {tokens: Number(el.value)}, Number(el.value) ? '加上了' : '撤掉了'),
  async 'forge-switch'(app, el) {
    const enabled = el.checked;
    if (!enabled && !await app.confirm({title: '不让她做和用小工具？', text: '小工具、上网搜资料和 QQ 上的动作都会停，正在做的会取消。', yes: '关掉', bad: true})) return app.draw();
    return forge(app, 'forge.on', 'forge-config', {enabled, limit: app.S.forge.limit}, enabled ? '打开了' : '关掉了');
  },
  'forge-bonus': (app, el) => forge(app, 'forge.bonus', 'forge-bonus', {ceiling: Number(el.dataset.arg)}, Number(el.dataset.arg) ? '加上了' : '撤掉了'),
};
