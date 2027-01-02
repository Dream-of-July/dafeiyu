// Private chats as a whole: whether she answers, whether she writes first, and how often a day. Who she answers is chosen below them.
import {html, attr, when} from './ui-dom.mjs';
import {button, choose, group, row, said, toggle} from './ui-kit.mjs';
import {visits} from './ui-private-visit.mjs';
import {timeName} from './ui-zones.mjs';

const LIMITS = [20, 40, 60, 100, 200, 500], KEPT = '回复私聊不受作息影响。聊天记录和图片保留 14 天。';

/** Why nothing is answered although the switch is on. */
export function hindered(app, box) {
  if (!box || box.enabled || !box.accepting) return '';
  return app.S.paused ? '发言已暂停，不会回复任何人。' : !app.S.connected ? 'QQ 连接已断开，无法接收私聊。' : '尚未就绪，暂时无法回复。';
}

export function privateSettings(app) {
  const {box} = app.dm || {};
  if (!box) return app.dm?.error ? group('', html`<div class="pad sub">无法载入私聊设置。${app.dm.error}</div>`, {key: 'dm'}) : '';
  const S = app.S, stuck = hindered(app, box), on = box.accepting === true, now = S.settings.privatePerPersonDaily, limits = [...LIMITS, ...(LIMITS.includes(now) ? [] : [now])].sort((a, b) => a - b);
  return html`${typeof box.accepting === 'boolean' ? group('', html`<label class="row"><span class="main">回复私聊${on ? '' : html`<small>重新打开后，不会补回关闭期间的消息。</small>`}</span>${said(app, 'dm-switch')}<input class="switch" type="checkbox" role="switch" data-change="switch" aria-label="回复私聊"${attr('checked', on)}${attr('disabled', app.note('dm-switch').busy)}></label>
      ${stuck ? row(html`<span class="warn">已打开，但暂时无法回复</span>`, S.paused ? html`${said(app, 'pause')}${button('恢复发言', 'pause')}` : '', {sub: stuck, key: 'stuck'}) : ''}`, {note: KEPT}) : group('', html`<div class="pad">私聊尚未连接。<span class="sub">连接 QQ 后可更改此设置。</span></div>`, {note: KEPT})}
    ${visits(app, on)}
    ${typeof S.settings.privateDailyLimit !== 'boolean' ? '' : group('每个人每天', html`${toggle(app, 'settings.privateDailyLimit', '限制回复次数')}
      ${S.settings.privateDailyLimit ? choose(app, 'settings.privatePerPersonDaily', '最多', limits.map(n => [n, n + ' 次']), {kind: 'number'}) : ''}`,
      {note: S.settings.privateDailyLimit ? `按${timeName(app.zone)}每天零点重置。${box.limitExtended ? `刚更改过时区，本次额度将在${when(box.limitResets, app.now, app.zone)} 重置。` : ''}` : '不限次数时，仍受每日总额度限制。'})}`;
}

export const dmSwitch = (app, el) => app.run('dm-switch', async () => { const dm = app.dm, on = el.checked; dm.turn = (dm.turn || 0) + 1; try { dm.box = await app.api('private-switch', {enabled: on}); } finally { dm.turn++; } }, el.checked ? '已打开' : '已关闭');
