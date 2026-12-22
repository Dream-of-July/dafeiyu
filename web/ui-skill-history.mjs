// The record: what she learned, updates she made to herself, and what did not work out, day by day.
import {html, clock, sameDay} from './ui-dom.mjs';
import {button, empty, group, waiting} from './ui-kit.mjs';
import {works} from './ui-skill-logic.mjs';
import {work} from './ui-skill-work.mjs';

const PAGE = 20;
const day = (app, ts) => !ts ? '更早' : sameDay(ts, app.now, app.zone) ? '今天' : sameDay(ts, app.now - 86400, app.zone) ? '昨天' : clock(ts, app.zone, {month: 'long', day: 'numeric', weekday: 'short'}).replace('日', '日 ');

export function past(app) {
  if (!app.ws) return app.wsError ? empty('没读出来', app.wsError, button('再试一次', 'ws-again')) : waiting();
  const all = works(app).past, shown = all.slice(0, app.ui.more || PAGE), days = [];
  for (const x of shown) { const name = day(app, x.at); if (days.at(-1)?.name !== name) days.push({name, rows: []}); days.at(-1).rows.push(x); }
  if (!all.length) return empty('还没有记录', '她学会的、改过的、没做成的，都会按天记在这里。');
  return html`${days.map(d => group(d.name, d.rows.map(x => work(app, x, true)), {key: d.name}))}
    ${all.length > shown.length ? html`<p class="older">${button(`再看 ${Math.min(PAGE, all.length - shown.length)} 条`, 'older')}</p>` : ''}`;
}
export const pastActions = {older(app) { app.ui.more = (app.ui.more || PAGE) + PAGE; app.draw(); }};
