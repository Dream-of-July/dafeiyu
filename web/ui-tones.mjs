// One colour that somebody picked, turned into every accent the page needs. White words have to stay readable on it.
import {SCENES, sceneOf} from './ui-scenes.mjs';

const parts = hex => [1, 3, 5].map(i => parseInt(hex.slice(i, i + 2), 16));
const mix = (hex, to, share) => '#' + parts(hex).map((v, i) => Math.round(v + (parts(to)[i] - v) * share).toString(16).padStart(2, '0')).join('');
const light = hex => { const [r, g, b] = parts(hex).map(v => { v /= 255; return v <= .04045 ? v / 12.92 : ((v + .055) / 1.055) ** 2.4; }); return .2126 * r + .7152 * g + .0722 * b; };
export const contrast = (a, b) => { const [low, high] = [light(a), light(b)].sort((x, y) => x - y); return (high + .05) / (low + .05); };
/** The colour itself where it is strong enough against `on`, otherwise the nearest one towards `to` that is. */
function until(hex, to, on, ratio) {
  for (let share = 0; share < 1; share += .04) { const c = mix(hex, to, share); if (contrast(c, on) >= ratio) return c; }
  return to;
}

export const ACCENTS = ['--accent', '--accent-hi', '--link', '--ring', '--go', '--halo1', '--halo2'];
/** Custom properties for a theme, or none when the accent is the one its place comes with. */
export function tones({scene, accent} = {}) {
  if (!/^#[0-9a-f]{6}$/i.test(accent || '') || accent.toLowerCase() === SCENES[sceneOf(scene)].accent) return {};
  const dark = (ratio, from = accent) => until(from, '#000000', '#ffffff', ratio), strong = dark(5.2);
  return {'--accent': strong, '--accent-hi': dark(4.6, mix(strong, '#ffffff', .12)), '--link': `light-dark(${dark(6)}, ${until(accent, '#ffffff', '#1c2740', 7)})`,
    '--ring': `color-mix(in srgb, ${strong} 55%, transparent)`, '--go': dark(7), '--halo1': mix(accent, '#ffffff', .84), '--halo2': mix(accent, '#ffffff', .5)};
}
