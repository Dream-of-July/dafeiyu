// The sea she stands in: its light follows the hour, and she follows her own state.
import {html} from './ui-dom.mjs';

const STARS = [[6, 18], [13, 42], [21, 12], [28, 31], [34, 55], [41, 16], [47, 38], [55, 9], [61, 27], [67, 48], [74, 14], [82, 33], [88, 11], [94, 44], [17, 64], [52, 62], [78, 60]];
const WAVES = {
  far: 'M0 26c120-14 220-14 340-4s230 14 350 2 210-16 320-6 130 10 190 4v98H0z',
  mid: 'M0 34c90 12 190 16 300 6s190-22 310-12 180 22 300 14 190-20 290-12v90H0z',
  near: 'M0 52c140-20 250-18 380-4s240 18 370 4 250-20 450 0v68H0z',
};
const wave = name => html`<svg class="sea-wave ${name}" viewBox="0 0 1200 120" preserveAspectRatio="none"><path d="${WAVES[name]}"/></svg>`;

/** dawn, day, dusk or night, from the hour in the zone she keeps */
export function light(hour) {
  if (hour >= 5 && hour < 8) return 'dawn';
  if (hour >= 8 && hour < 17) return 'day';
  if (hour >= 17 && hour < 20) return 'dusk';
  return 'night';
}

const FEELING = {angry: 'angry', upset: 'pout', amused: 'laugh', happy: 'laugh', touched: 'gentle', serious: 'focus'};
const PHASE = {wake: 'wake', focus: 'focus', free: 'rest', late: 'drowsy'};

/** Which picture of her is true right now: what stops her, then what she is doing, how she feels, and the hour. '' is her everyday self. */
export function look(S) {
  const u = S.usage || {}, link = S.modelLink;
  if (S.paused) return 'hush';
  if (!S.connected || link && (link.available === false || link.selected === 'blocked')) return 'lost';
  if (u.daily_calls >= 0 && (u.calls >= u.daily_calls || u.charged_tokens >= u.daily_tokens)) return 'drained';
  if (S.rooms?.some(r => r.phase === 'thinking' || r.phase === 'sending')) return 'think';
  if (S.schedulePhase === 'sleep') return 'asleep';
  return FEELING[S.feeling?.kind] || (S.feeling?.mood === 'low' ? 'blue' : PHASE[S.schedulePhase] || '');
}
export const portrait = (kind, name) => `/ui-${kind}${name && '-' + name}.webp`;

/** mood: awake, asleep or paused; name: which picture of her */
export const sea = (hour, mood, name = '') => html`<div class="sea" data-light="${light(hour)}" data-mood="${mood}" aria-hidden="true">
  <svg class="sea-stars" viewBox="0 0 100 70" preserveAspectRatio="xMidYMid slice">${STARS.map(([x, y], i) => html`<circle cx="${x}" cy="${y}" r="${i % 3 ? 0.13 : 0.2}"/>`)}</svg>
  <i class="sea-orb"></i>
  <svg class="sea-isles"><use href="#sea-isles"/></svg>
  ${wave('far')}
  <i class="sea-glint"></i>
  <div class="sea-her"><img data-key="her-${name}" src="${portrait('her', name)}" alt=""></div>
  ${wave('mid')}
  <svg class="sea-ripple" viewBox="0 0 300 40"><path d="M22 20c30-13 66-16 128-16s98 3 128 16"/><path d="M50 25c30-7 58-9 100-9s70 2 100 9"/><path d="M92 32c22-3 38-3 58-3s36 0 58 3"/></svg>
  ${wave('near')}
</div>`;

/** Her round picture. */
export const face = (size, name = '') => html`<span class="pic herself" style="--size:${size}px"><img src="${portrait('face', name)}" alt=""></span>`;
