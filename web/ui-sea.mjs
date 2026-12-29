// The sea she stands in: its light follows the hour, and she follows her own state.
import {html} from './ui-dom.mjs';
import {drained} from './ui-spend.mjs';
import {SCENES, sceneOf} from './ui-scenes.mjs';
import {ACCENTS, tones} from './ui-tones.mjs';

const STARS = [[6, 18], [13, 42], [21, 12], [28, 31], [34, 55], [41, 16], [47, 38], [55, 9], [61, 27], [67, 48], [74, 14], [82, 33], [88, 11], [94, 44], [17, 64], [52, 62], [78, 60]];
const wave = (kind, name) => html`<svg class="sea-wave ${name}" viewBox="0 0 1200 120" preserveAspectRatio="none"><path d="${SCENES[kind][name]}"/></svg>`;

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
  if (drained(u)) return 'drained';
  if (S.rooms?.some(r => r.phase === 'thinking' || r.phase === 'sending')) return 'think';
  if (S.schedulePhase === 'sleep') return 'asleep';
  if (S.fatigue?.resting) return 'rest';
  return FEELING[S.feeling?.kind] || (S.feeling?.mood === 'low' ? 'blue' : PHASE[S.schedulePhase] || '');
}
/** Shown until the service has said who she is. */
const FIRST = {id: 'dafeiyu', name: '大肥鱼', theme: {scene: 'sea', accent: SCENES.sea.accent}};
export const inUse = S => S?.character || FIRST;
let her = FIRST;
export const worn = () => her;
export const portrait = (kind, name, who = her) => who.pictures?.[kind]?.[name] || `/ui-${kind}${name && '-' + name}.webp`;
/** From here on every picture is of this character, and the page has the colours of the place she lives in. */
export function dress(who, root = document.documentElement) {
  her = who;
  root.dataset.scene = sceneOf(who.theme?.scene);
  const own = tones(who.theme);
  for (const name of ACCENTS) root.style.setProperty(name, own[name] || ''); // An empty value removes it.
}

/** mood: awake, asleep or paused; name: which picture of her; kind: the place she lives in */
export const sea = (hour, mood, name = '', kind = sceneOf(her.theme?.scene)) => html`<div class="sea" data-scene="${kind}" data-light="${light(hour)}" data-mood="${mood}" aria-hidden="true">
  <svg class="sea-stars" viewBox="0 0 100 70" preserveAspectRatio="xMidYMid slice">${STARS.map(([x, y], i) => html`<circle cx="${x}" cy="${y}" r="${i % 3 ? 0.13 : 0.2}"/>`)}</svg>
  <i class="sea-orb"></i>
  <svg class="sea-isles"><use href="${SCENES[kind].mark}"/></svg>
  ${wave(kind, 'far')}
  <i class="sea-glint"></i>
  <div class="sea-her"><img data-key="her-${her.id}-${name}" src="${portrait('her', name)}" alt=""></div>
  ${wave(kind, 'mid')}
  <svg class="sea-ripple" viewBox="0 0 300 40">${SCENES[kind].under}</svg>
  ${wave(kind, 'near')}
</div>`;

/** Her round picture. */
export const face = (size, name = '', who = her) => html`<span class="pic herself" style="--size:${size}px"><img src="${portrait('face', name, who)}" alt=""></span>`;
/** The one in use, also while the page tries on another. */
export const hers = (size, app) => face(size, her.id === inUse(app.S).id ? app.look : look(app.S), inUse(app.S));
