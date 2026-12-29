// The places the characters live in. Each has three layers from far to near and one thing on the horizon.
// Colours are in ui-scenes.css; the sea keeps its own in ui-sea.css.
import {html} from './ui-dom.mjs';

/** Round tops along the whole width: [width, height] of each, lying on y. */
const puffs = (y, tops) => { let x = 0, d = `M0 ${y}`; for (let i = 0; x < 1200; i++) { const [w, h] = tops[i % tops.length]; x += w; d += `a${w / 2} ${h} 0 0 1 ${w} 0`; } return d + `V130H0z`; };
/** Flat roofs: [width, top] of each. */
const roofs = tops => { let x = 0, d = 'M0 130'; for (let i = 0; x < 1200; i++) { const [w, y] = tops[i % tops.length]; x += w; d += `V${y}H${x}`; } return d + 'V130z'; };

/** Windows left open in the far town. */
const lights = Array.from({length: 46}, (_, i) => `M${(i * 179) % 1190 + 6} ${84 + (i * 7) % 24}v5h3v-5z`).join('');

export const SCENES = {
  sea: {
    accent: '#2360d4', sky: ['#3b83d0', '#a5d5f3'],
    far: 'M0 26c120-14 220-14 340-4s230 14 350 2 210-16 320-6 130 10 190 4v98H0z',
    mid: 'M0 34c90 12 190 16 300 6s190-22 310-12 180 22 300 14 190-20 290-12v90H0z',
    near: 'M0 52c140-20 250-18 380-4s240 18 370 4 250-20 450 0v68H0z',
    mark: '#sea-isles', under: html`<path d="M22 20c30-13 66-16 128-16s98 3 128 16"/><path d="M50 25c30-7 58-9 100-9s70 2 100 9"/><path d="M92 32c22-3 38-3 58-3s36 0 58 3"/>`,
  },
  nest: {
    accent: '#0f8f86', sky: ['#1f99a6', '#c2efea'],
    far: puffs(48, [[130, 26], [90, 40], [150, 30], [70, 20], [110, 44], [160, 28]]),
    mid: puffs(52, [[170, 34], [110, 48], [190, 30], [130, 42]]),
    near: puffs(58, [[230, 40], [150, 54], [260, 36], [180, 50]]),
    mark: '#nest-isles', under: '',
  },
  glasshouse: {
    accent: '#b4501c', sky: ['#d9813c', '#ffe3b4'],
    far: puffs(44, [[60, 20], [80, 30], [50, 16], [100, 26], [70, 34]]),
    mid: puffs(50, [[90, 18], [70, 28], [120, 22], [60, 32], [80, 16]]),
    near: 'M0 44c180-16 330-20 560-12s420 10 640-4v102H0z',
    mark: '#glass-house', under: '',
  },
  rooftop: {
    accent: '#7a4bc4', sky: ['#6b4dc0', '#eec4ea'],
    far: roofs([[34, 66], [26, 40], [40, 74], [22, 52], [30, 28], [18, 60], [44, 48], [26, 78], [30, 36], [20, 64], [38, 56]]) + lights,
    mid: roofs([[74, 70], [52, 48], [90, 80], [46, 60], [70, 40], [58, 76]]),
    near: 'M0 66L1200 40V130H0z',
    mark: '#roof-tower', under: '',
  },
};
export const sceneOf = id => Object.hasOwn(SCENES, id) ? id : 'sea';
