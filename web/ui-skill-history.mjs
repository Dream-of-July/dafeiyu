// The record of what she did in the background and on QQ. Folded, because it is only looked up now and then.
import {html, when} from './ui-dom.mjs';
import {button, fold} from './ui-kit.mjs';
import {icon} from './ui-icons.mjs';
import {list, works} from './ui-skill-logic.mjs';
import {plain, work} from './ui-skill-work.mjs';

const PAGE = 20;
const RESULT = {confirmed: ['check', '已完成'], unknown: ['info', '结果未知'], denied: ['close', '未完成']};

export function past(app) {
  const all = works(app).past, shown = all.slice(0, app.ui.more || PAGE), used = list((app.ws?.qq || app.S.forge?.qq)?.receipts).slice(0, 20);
  if (!all.length && !used.length) return '';
  return html`<section class="group" data-key="record"><header><h2>记录</h2></header><div class="card">
    ${all.length ? fold('后台任务', html`${shown.map(x => work(app, x))}${all.length > shown.length ? html`<p class="older">${button(`显示其余 ${Math.min(PAGE, all.length - shown.length)} 条`, 'older')}</p>` : ''}`, {key: 'past', aside: `${all.length} 条`}) : ''}
    ${used.length ? fold('QQ 操作', used.map((r, i) => { const [pic, words] = RESULT[r.status] || RESULT.unknown; return html`<div class="row" data-key="${r.at}-${i}"><span class="work-mark ${r.status}">${icon(pic)}</span><span class="main">${r.title}<small>${words}${plain(r.note) ? `，${plain(r.note)}` : ''}</small></span><span class="value">${when(r.at, app.now, app.zone)}</span></div>`; }), {key: 'used', aside: `${used.length} 条`}) : ''}</div></section>`;
}
export const pastActions = {older(app) { app.ui.more = (app.ui.more || PAGE) + PAGE; app.draw(); }};
