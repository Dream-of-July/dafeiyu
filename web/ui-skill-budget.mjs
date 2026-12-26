// What she costs, and the one switch for everything she can do.
import {html, num} from './ui-dom.mjs';
import {button, group, row, said} from './ui-kit.mjs';
import {flip, pick} from './ui-settings-kit.mjs';
import {midnight} from './ui-skill-logic.mjs';
import {absorb} from './ui-skill-work.mjs';

const usd = n => n > 0 && n < .01 ? '不到 $0.01' : '$' + n.toFixed(2);
const tokens = n => n >= 10000 ? `${num(Math.round(n / 10000))} 万 token` : `${num(n)} token`;
/** One line under the message field. */
export function money(s) {
  const sum = s.subscription ? s.talk.usd + s.auto.usd :
    (s.talk.paid_usd ?? s.talk.usd) + (s.auto.paid_usd ?? s.auto.usd);
  const loose = s.talk.unpriced + s.auto.unpriced;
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

/** One switch for everything she made and does by herself. Anything still running counts as on, so it can be turned off. */
export const allOn = app => app.S.controls?.lookup !== 'off' && app.S.forge?.enabled !== false;
export const master = app => group('', flip(app, 'all', '使用能力', allOn(app), 'all-switch', {sub: '包括她做的工具、联网搜索、QQ 操作和后台任务。'}), {key: 'all'});

export const budgetActions = {
  'spend-cap': (app, el) => app.run('spend.cap', async () => { await app.api('ws-spend-cap', {usd: Number(el.value)}); await app.workshop(); }, '已保存'),
  'spend-more': app => app.run('spend.more', async () => { await app.api('ws-spend-more', {}); await app.workshop(); }, '已增加'),
  async 'all-switch'(app, el) {
    const on = el.checked;
    if (!on && !await app.confirm({title: '要停用全部能力吗？', text: '她做的工具、联网搜索和 QQ 操作都会停止，正在做的也会停下。群聊和私聊照常。', yes: '全部停用', bad: true})) return app.draw();
    return app.run('all', async () => { absorb(app, await app.api('ws-all', {on})); await app.refresh(); if (on && app.S.controls?.lookup === 'off') await app.save('controls.lookup', 'adaptive'); }, on ? '已启用' : '已全部停用');
  },
};
