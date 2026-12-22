// Her day drawn as a tide: the livelier she is, the higher the water. The sky above shows the light at that hour.
import {html, attr} from './ui-dom.mjs';
import {face} from './ui-sea.mjs';

const LEVEL = {sleep: 38, late: 47, wake: 53, focus: 59, free: 67, chat: 75}; // percent of the height
const level = phase => LEVEL[phase] || 50;
export const minutes = at => Number(at.slice(0, 2)) * 60 + Number(at.slice(3));

/** Pieces that cover 0:00 to 24:00. The last phase of a day runs on past midnight. */
export function pieces(schedule) {
  const day = [...schedule].sort((a, b) => a[0] < b[0] ? -1 : 1);
  const out = day.map(([at, phase], i) => ({at, phase, from: minutes(at), to: i + 1 < day.length ? minutes(day[i + 1][0]) : 1440, until: day[(i + 1) % day.length][0]}));
  if (out[0].from > 0) out.unshift({...out.at(-1), from: 0, to: out[0].from});
  return out;
}

/** 7 小时, 4 小时半, 40 分钟 */
export function span(from, to) {
  const all = (to - from + 1440) % 1440 || 1440, h = Math.floor(all / 60), m = all % 60;
  return !h ? `${m} 分钟` : !m ? `${h} 小时` : m === 30 ? `${h} 小时半` : `${h} 小时 ${m} 分`;
}

const slope = (a, b) => Math.min(36, (a.to - a.from) / 2, (b.to - b.from) / 2);
function surface(parts) {
  return parts.reduce((d, part, i) => {
    const next = parts[i + 1];
    if (!next) return d + 'H1440';
    const w = slope(part, next), x = part.to, y = 100 - level(part.phase), y2 = 100 - level(next.phase);
    return d + `H${x - w}C${x} ${y} ${x} ${y2} ${x + w} ${y2}`;
  }, `M0 ${100 - level(parts[0].phase)}`);
}
function depth(parts, at) {
  const i = parts.findIndex(p => at < p.to), here = parts[i];
  for (const [a, b] of [[parts[i - 1], here], [here, parts[i + 1]]]) {
    if (!a || !b) continue;
    const w = slope(a, b), t = (at - a.to + w) / (2 * w);
    if (t > 0 && t < 1) return level(a.phase) + (level(b.phase) - level(a.phase)) * t * t * (3 - 2 * t);
  }
  return level(here.phase);
}

/** time is her clock as HH:MM; names maps a phase to its words. */
export function tide(app, time, names) {
  const parts = pieces(app.S.settings.schedule), at = minutes(time), line = surface(parts);
  const stops = parts.flatMap((p, i) => {
    const before = parts[i - 1] ? slope(parts[i - 1], p) : 0, after = parts[i + 1] ? slope(p, parts[i + 1]) : 0;
    return [p.from + before, p.to - after].map(x => html`<stop offset="${(x / 1440).toFixed(4)}" style="stop-color:var(--${p.phase})"/>`);
  });
  return html`<div class="tide" role="group" aria-label="她一天的安排">
    <svg viewBox="0 0 1440 100" preserveAspectRatio="none" aria-hidden="true">
      <defs><linearGradient id="tide-water">${stops}</linearGradient><linearGradient id="tide-deep" x2="0" y2="1"><stop offset=".2" stop-color="#fff" stop-opacity=".2"/><stop offset=".62" stop-color="#fff" stop-opacity="0"/><stop offset="1" stop-color="#050d2e" stop-opacity=".2"/></linearGradient></defs>
      <path class="tide-back" d="${line}V100H0Z" fill="url(#tide-water)"/>
      <path d="${line}V100H0Z" fill="url(#tide-water)"/><path d="${line}V100H0Z" fill="url(#tide-deep)"/>
      <path class="tide-line" d="${line}"/>
    </svg>
    ${parts.map(p => {
      const name = names[p.phase] || '没起名', here = at >= p.from && at < p.to;
      return html`<button type="button" class="tide-part" data-key="tide-${p.from}" data-do="slot-show" data-arg="${p.at}"${attr('aria-current', here, 'time')} style="left:${(p.from / 14.4).toFixed(3)}%;width:${((p.to - p.from) / 14.4).toFixed(3)}%" aria-label="${p.at} 到 ${p.until}，${name}" title="${p.at} 到 ${p.until}，${name}"><b${attr('class', name.length > 2, 'long')}>${name}</b><small>${span(minutes(p.at), minutes(p.until))}</small></button>`;
    })}
    <span class="tide-now" style="left:${(at / 14.4).toFixed(3)}%;bottom:${depth(parts, at).toFixed(1)}%">${face(38, app.look)}</span>
  </div>
  <div class="tide-hours num" aria-hidden="true">${[0, 3, 6, 9, 12, 15, 18, 21, 24].map(h => html`<span style="left:${h / .24}%">${h}</span>`)}</div>`;
}
