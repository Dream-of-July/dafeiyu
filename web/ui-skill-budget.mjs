// How much she may spend on learning. Everyday words outside, the raw numbers only in the folded details.
import {html, num} from './ui-dom.mjs';
import {button, fold, group, link, row, said, stepper, tech} from './ui-kit.mjs';
import {flip, later, pick, soon} from './ui-settings-kit.mjs';
import {midnight} from './ui-skill-logic.mjs';
import {forge, ws} from './ui-skill-work.mjs';

const usd = n => n > 0 && n < .01 ? '不到 $0.01' : '$' + n.toFixed(2);
const tokens = n => n >= 10000 ? `${num(Math.round(n / 10000))} 万 token` : `${num(n)} token`;
/** One line under the message field. */
export function money(s) {
  const sum = s.talk.usd + s.auto.usd, loose = s.talk.unpriced + s.auto.unpriced;
  return s.subscription ? `订阅内，今天约合 ${usd(sum)}` : !sum && loose ? `今天用了 ${tokens(loose)}` : `今天花了 ${usd(sum)}`;
}
const CAPS = [0, 1, 2, 5, 10, 20, 50, 100];
/** Talking with her has no limit. What she does by herself has one. */
export function costs(app, title = '') {
  const s = app.ws.spend, {auto, talk} = s, used = auto.cap_usd || auto.cap_tokens ? Math.round((1 - auto.left) * 100) : 100, base = s.cap ?? auto.cap_usd;
  const loose = part => part.unpriced ? `另有 ${tokens(part.unpriced)} 查不到价格` : '';
  return html`${group(title, html`${row('跟你聊', html`<span class="value num">${usd(talk.usd)}</span>`, {sub: loose(talk) || '不设上限', key: 'talk'})}
      ${row('自动改进', html`<span class="value num">${usd(auto.usd)} / ${usd(auto.cap_usd)}</span>`, {sub: loose(auto) || '她自己修复和改进时使用', key: 'auto'})}
      <div class="spend"><div class="bar-track ${used >= 90 ? 'warn' : ''}"><i style="width:${used}%"></i></div>${auto.left > 0 || !base ? '' : html`<p class="sub">今天的额度已用完，${midnight(app)} 后继续。你仍然可以跟她聊。</p>${said(app, 'spend.more')}${button('今天再给一份', 'spend-more')}`}</div>
      ${pick(app, 'spend.cap', '自动改进每天最多', CAPS.map(n => [n, n ? '$' + n : '不使用']), base, 'spend-cap', {unusual: n => '$' + n})}`,
  {note: s.subscription ? '使用订阅时不会另外扣费，金额按服务商的价格折算。' : '金额是按服务商价格估算的，以账单为准。'})}`;
}

function dev(app) {
  const {settings: s = {}} = app.ws;
  return html`${flip(app, 'dev.on', '自动改进', s.dev_enabled !== false, 'dev-switch', {sub: '在后台修复出错的工具，并完成群里提出的要求。'})}
    ${stepper(app, 'dev.steps', '单个任务的步骤上限', {min: 5, max: 200, step: 5, unit: '步', sub: '达到上限后任务将暂停，可再次尝试。', value: soon(app, 'dev.steps', s.dev_max_steps ?? 40)})}`;
}

/** Today's extra tries for small tools. Only offered once the daily ones are used up. */
function extra(app, f) {
  const studio = f.extension?.studio, cap = [20, 100].includes(studio?.maxCeiling) ? studio.maxCeiling : 10, had = studio?.bonus || 0, to = Math.min(cap, f.used + 5);
  const can = studio && f.enabled && !f.reason && f.limit > 0 && f.used >= f.limit + had && f.used < cap;
  if (!can && !had) return '';
  return row(had ? `今日已增加 ${had} 次` : '今日次数已用完', html`${said(app, 'forge.bonus')}<span class="acts">${had ? button('撤销', 'forge-bonus', 0) : ''}${can ? button(`增加 ${to - f.used} 次`, 'forge-bonus', to, {cls: 'go'}) : ''}</span>`, {key: 'forge.bonus', sub: '仅适用于从工作台提交的任务，仅今天有效。'});
}
function tools(app) {
  const f = app.S.forge;
  if (!f || typeof f.enabled !== 'boolean' || !Number.isInteger(f.limit)) return '';
  return html`<h3 class="spend-part">工具</h3>
    ${flip(app, 'forge.on', '制作和使用工具', f.enabled, 'forge-switch', {sub: '包括自制工具、联网搜索和 QQ 操作。'})}
    ${stepper(app, 'forge.limit', '每日尝试次数上限', {min: 0, max: 100, unit: '次', sub: `今日已尝试 ${f.used} 次。${f.limit ? '' : '设为 0 时不制作新工具，已有工具仍可使用。'}`, value: soon(app, 'forge.limit', f.limit)})}
    ${extra(app, f)}`;
}

export const budget = app => html`${app.ws.spend ? costs(app, '今天的花费') : ''}<section class="group" data-key="budget"><div class="card">${fold('更多设置', html`${dev(app)}${tools(app)}${link('settings/system', '单次回复的查询限制', '', {sub: '可在“维护”的“高级”中更改。'})}
  ${tech([['今日已用', num(app.ws.budget?.used)], ['模型调用', app.ws.budget?.calls]])}`, {key: 'budget'})}</div></section>`;

export const budgetActions = {
  /** Every stepper on this page. The rest of the app saves settings itself. */
  step(app, el) {
    const key = el.dataset.arg, value = Number(el.dataset.to);
    const send = {'dev.steps': async v => { const {message, ...out} = await app.api('ws-dev-config', {dev_max_steps: v, open: []}); app.ws = {...app.ws, ...out}; },
      'forge.limit': async v => { app.S = await app.api('forge-config', {room: app.room, enabled: app.S.forge.enabled, limit: v}); }}[key];
    return send ? later(app, key, value, send) : app.save(key, value);
  },
  'dev-switch': (app, el) => ws(app, 'dev.on', 'ws-dev-config', {dev_enabled: el.checked}, el.checked ? '已打开' : '已关闭'),
  'spend-cap': (app, el) => app.run('spend.cap', async () => { await app.api('ws-spend-cap', {usd: Number(el.value)}); await app.workshop(); }, '已保存'),
  'spend-more': app => app.run('spend.more', async () => { await app.api('ws-spend-more', {}); await app.workshop(); }, '已增加'),
  async 'forge-switch'(app, el) {
    const enabled = el.checked;
    if (!enabled && !await app.confirm({title: '要关闭“制作和使用工具”吗？', text: '自制工具、联网搜索和 QQ 操作将停止，进行中的任务将取消。', yes: '关闭', bad: true})) return app.draw();
    return forge(app, 'forge.on', 'forge-config', {enabled, limit: app.S.forge.limit}, enabled ? '已打开' : '已关闭');
  },
  'forge-bonus': (app, el) => forge(app, 'forge.bonus', 'forge-bonus', {ceiling: Number(el.dataset.arg)}, Number(el.dataset.arg) ? '已增加' : '已撤销'),
};
