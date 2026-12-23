// Escaped HTML, in-place updates and formatting. No page logic here, and nothing touches the DOM on import.
const MAP = {'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'};
export const esc = value => String(value ?? '').replace(/[&<>"']/g, c => MAP[c]);

class Safe {
  constructor(text) { this.text = text; }
  toString() { return this.text; }
}
/** Only for markup written in this code base. Never pass text that came from a chat. */
export const raw = text => new Safe(text);

const piece = v => v instanceof Safe ? v.text : Array.isArray(v) ? v.map(piece).join('')
  : v === null || v === undefined || v === false || v === true ? '' : esc(v);

/** html`<b>${text}</b>` escapes every value; nested html`` results and arrays of them pass through. */
export function html(strings, ...values) {
  let out = strings[0];
  values.forEach((v, i) => { out += piece(v) + strings[i + 1]; });
  return new Safe(out);
}

/** ${attr('disabled', cond)} prints the attribute only when wanted. */
export const attr = (name, on, value = '') => on ? raw(` ${name}="${esc(value === true ? '' : value)}"`) : '';

const FIELD = /^(INPUT|TEXTAREA|SELECT)$/;
/** Does the field hold words that were not taken over yet? */
export const typed = el => el.type !== 'checkbox' && el.type !== 'radio' && el.tagName !== 'SELECT' && el.value !== el.defaultValue;

function sync(from, to) {
  const field = FIELD.test(from.tagName), keep = field && typed(from); // asked first: a new value attribute is a new default
  for (const {name} of [...from.attributes]) if (!to.hasAttribute(name) && !(name === 'style' && from.dataset.lens !== undefined) && !(name === 'open' && from.dataset.keep !== undefined)) from.removeAttribute(name);
  for (const {name, value} of to.attributes) if (from.getAttribute(name) !== value && !(name === 'open' && from.dataset.keep !== undefined)) from.setAttribute(name, value);
  if (!field) return;
  if (from.tagName === 'TEXTAREA' && from.value === to.defaultValue && from.defaultValue !== to.defaultValue) { from.defaultValue = to.defaultValue; return; }
  if (from === from.ownerDocument.activeElement && from.type !== 'checkbox' && from.type !== 'radio' || keep) return;
  if (from.type === 'checkbox' || from.type === 'radio') { if (from.checked !== to.checked) from.checked = to.checked; }
  else if (from.tagName === 'TEXTAREA') { if (from.defaultValue !== to.defaultValue) from.defaultValue = from.value = to.defaultValue; }
  else if (from.tagName !== 'SELECT' && from.value !== to.value) from.value = to.value;
}

const keyOf = node => node.nodeType === 1 ? node.getAttribute('data-key') || node.id || '' : '';

function children(from, to) {
  // What is no longer wanted goes first, so nothing that stays has to move and lose the focus.
  const keyed = new Map(), wanted = new Set([...to.childNodes].map(keyOf));
  for (const n of [...from.childNodes]) if (keyOf(n)) wanted.has(keyOf(n)) ? keyed.set(keyOf(n), n) : n.remove();
  let at = from.firstChild;
  for (const want of [...to.childNodes]) {
    const key = keyOf(want);
    let have = key ? keyed.get(key) : at;
    if (!key) while (have && keyOf(have)) have = have.nextSibling;
    if (have && have.nodeType === want.nodeType && have.nodeName === want.nodeName) {
      if (have !== at) from.insertBefore(have, at); else at = at.nextSibling;
      if (want.nodeType === 1) morph(have, want); else if (have.data !== want.data) have.data = want.data;
      if (key) keyed.delete(key);
    } else from.insertBefore(want, at);
  }
  while (at) { const next = at.nextSibling; at.remove(); at = next; }
}

function morph(from, to) {
  if (from.dataset?.hold !== undefined && to.dataset?.hold === from.dataset.hold) return; // playing media, open editors
  sync(from, to);
  if (from.tagName === 'TEXTAREA') return;
  children(from, to);
  if (from.tagName === 'SELECT' && from.value !== to.value) from.value = to.value;
}

/** Bring root's content to the given markup without losing focus, typed text, scroll or open disclosures. */
export function patch(root, markup) {
  const next = root.ownerDocument.createElement('template');
  next.innerHTML = String(markup);
  children(root, next.content);
}

/** Every time on screen goes through here, in the time zone she keeps. */
export const clock = (ts, zone, options = {hour: '2-digit', minute: '2-digit'}) => clockwork(zone, options).format(new Date(ts * 1000));
/** Making one takes far longer than using it, and a long chat asks for hundreds. */
const made = new Map();
function clockwork(zone, options) {
  const key = zone + JSON.stringify(options), make = more => new Intl.DateTimeFormat('zh-CN', {hourCycle: 'h23', ...more, ...options});
  if (!made.has(key)) try { made.set(key, make({timeZone: zone})); } catch { made.set(key, make()); }
  return made.get(key);
}
export const hourOf = (ts, zone) => Number(clock(ts, zone, {hour: 'numeric'}).replace(/\D/g, '')) % 24;
const dayOf = (ts, zone) => clock(ts, zone, {year: 'numeric', month: 'numeric', day: 'numeric'});

/** How many calendar days ts lies before now on that zone's clock. A day there may last 23 or 25 hours. */
export function daysAgo(ts, now, zone) {
  const date = t => { const [y, m, d] = dayOf(t, zone).match(/\d+/g).map(Number); return Date.UTC(y, m - 1, d); };
  return (date(now) - date(ts)) / 86400000;
}

/** 刚刚, 5 分钟前, 14:03, 昨天 14:03, 12月20日 14:03 */
export function when(ts, now, zone) {
  if (!ts) return '';
  const gap = now - ts;
  if (gap >= -60 && gap < 60) return '刚刚';
  if (gap > 0 && gap < 3600) return Math.floor(gap / 60) + ' 分钟前';
  const time = clock(ts, zone), ago = daysAgo(ts, now, zone);
  if (!ago) return time;
  if (ago === 1) return '昨天 ' + time;
  if (ago === -1) return '明天 ' + time;
  return clock(ts, zone, {month: 'long', day: 'numeric'}) + ' ' + time;
}
export const sameDay = (a, b, zone) => dayOf(a, zone) === dayOf(b, zone);
export const num = n => Number(n || 0).toLocaleString('zh-CN');
