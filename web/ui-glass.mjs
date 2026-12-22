// Liquid glass. The rim of a pane bends what lies behind it, and its highlight follows the pointer.
// Chromium can bend a backdrop with an SVG filter; other browsers keep the frosted version from the style sheet.
const NS = 'http://www.w3.org/2000/svg';
const made = new Map();

/** Red and green say how far each pixel looks inward: strongest at the edge, none once past the rim. */
export function rimMap(w, h, r, rim) {
  const data = new Uint8ClampedArray(w * h * 4);
  for (let y = 0; y < h; y++) for (let x = 0; x < w; x++) {
    const px = x + .5 - w / 2, py = y + .5 - h / 2, qx = Math.abs(px) - (w / 2 - r), qy = Math.abs(py) - (h / 2 - r);
    const corner = qx > 0 && qy > 0, len = Math.hypot(qx, qy) || 1;
    const depth = r - (corner ? len : Math.max(qx, qy)), t = Math.min(1, Math.max(0, 1 - depth / rim)), pull = 1 - Math.sqrt(1 - t * t);
    const nx = corner ? qx / len : qx > qy ? 1 : 0, ny = corner ? qy / len : qx > qy ? 0 : 1, i = (y * w + x) * 4;
    data[i] = 128 - Math.sign(px) * nx * pull * 127;
    data[i + 1] = 128 - Math.sign(py) * ny * pull * 127;
    data[i + 2] = 128;
    data[i + 3] = 255;
  }
  return data;
}

function filterFor(w, h, r) {
  const id = `lens-${w}-${h}-${r}`;
  if (made.has(id)) return id;
  const canvas = document.createElement('canvas'), rim = Math.min(24, r, h / 2);
  canvas.width = w; canvas.height = h;
  canvas.getContext('2d').putImageData(new ImageData(rimMap(w, h, r, rim), w, h), 0, 0);
  const make = (name, attrs, parent) => { const el = document.createElementNS(NS, name); for (const k in attrs) el.setAttribute(k, attrs[k]); parent.append(el); return el; };
  const box = document.querySelector('#lenses') || make('svg', {id: 'lenses', width: 0, height: 0, style: 'position:absolute', 'aria-hidden': 'true'}, document.body);
  const filter = make('filter', {id, x: 0, y: 0, width: w, height: h, filterUnits: 'userSpaceOnUse', primitiveUnits: 'userSpaceOnUse', 'color-interpolation-filters': 'sRGB'}, box);
  make('feImage', {href: canvas.toDataURL(), x: 0, y: 0, width: w, height: h, preserveAspectRatio: 'none', result: 'rim'}, filter);
  make('feDisplacementMap', {in: 'SourceGraphic', in2: 'rim', scale: rim * 2.6, xChannelSelector: 'R', yChannelSelector: 'G'}, filter);
  made.set(id, filter);
  if (made.size > 40) { const [old, el] = made.entries().next().value; if (old !== id) { el.remove(); made.delete(old); } }
  return id;
}

export function glass() {
  const bends = navigator.userAgentData?.brands?.some(b => b.brand === 'Chromium') && !matchMedia('(prefers-reduced-transparency: reduce)').matches;
  const watched = new WeakSet();
  const sizes = new ResizeObserver(entries => {
    for (const {target} of entries) {
      const w = Math.round(target.offsetWidth), h = Math.round(target.offsetHeight);
      if (w < 20 || h < 20) continue;
      const r = Math.round(Math.min(parseFloat(getComputedStyle(target).borderTopLeftRadius) || 0, w / 2, h / 2));
      target.style.setProperty('--lens', `url(#${filterFor(w, h, r)})`);
    }
  });
  // The light moves in steps too small to see, at most once a frame, and only on the panes themselves.
  let light = '', due = 0;
  const shine = () => {
    due = 0;
    if (!light) return;
    const [x, y] = light.split(' ');
    for (const {style} of document.querySelectorAll('[data-lens], .clear, .rim')) if (style.getPropertyValue('--px') !== x || style.getPropertyValue('--py') !== y) { style.setProperty('--px', x); style.setProperty('--py', y); }
  };
  const step = part => String(Math.round(part * 40) / 40);
  if (!matchMedia('(prefers-reduced-motion: reduce)').matches) {
    addEventListener('pointermove', e => {
      const next = step(e.clientX / innerWidth) + ' ' + step(e.clientY / innerHeight);
      if (next !== light) { light = next; due ||= requestAnimationFrame(shine); }
    }, {passive: true});
  }
  document.documentElement.toggleAttribute('data-bends', !!bends);
  /** Call after drawing: gives new panes their lens. */
  return () => { shine(); if (bends) for (const el of document.querySelectorAll('[data-lens]')) if (!watched.has(el)) { watched.add(el); sizes.observe(el); } };
}
