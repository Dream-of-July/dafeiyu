// iOS can leave the whole page shifted up by a keyboard that is already gone: the tabs then hang in
// the middle and the title is off the screen. A scroll of one pixel makes it measure again.
const FIELD = 'input:not([type=checkbox], [type=radio], [type=range], [type=file]), textarea';

function busy(win) {
  const {document, visualViewport: seen} = win, field = document.activeElement;
  return document.hidden || field?.matches?.(FIELD) || field?.isContentEditable || document.querySelector?.('dialog[open]') ||
    win.navigator?.virtualKeyboard?.boundingRect?.height > 0 || Math.abs((seen?.scale ?? 1) - 1) > .01;
}

export function straighten(win = window, touching = () => false) {
  if (touching() || busy(win)) return false;
  const {document, visualViewport: seen} = win, root = document.scrollingElement || document.documentElement;
  const x = win.scrollX, y = win.scrollY;
  // Never clamp rubber-band travel with scrollTo. A visible part past the end with no finger down is the fault itself.
  const end = root ? root.scrollHeight - root.clientHeight : Infinity;
  if (end <= 0 || y < 0 || y > end + 1 || seen?.offsetTop < 0 || seen?.pageTop < 0) return false;
  win.scrollTo(x, y >= 1 ? y - 1 : Math.min(end, y + 1));
  const nudged = win.scrollY;
  win.requestAnimationFrame(() => {
    // A new gesture or navigation owns the scroll position now.
    if (!touching() && !busy(win) && win.scrollX === x && win.scrollY === nudged) win.scrollTo(x, y);
  });
  return true;
}

/** Safari slides its keyboard over the page without telling the layout, so a sheet at the bottom has to be lifted. */
export function lift({document, visualViewport: seen}) {
  const root = document.documentElement, hidden = seen.scale > 1.01 ? 0 : Math.round(root.clientHeight - seen.offsetTop - seen.height), open = hidden > 80;
  root.style.setProperty('--keys', open ? hidden + 'px' : '0px');
  root.style.setProperty('--seen', open ? Math.round(seen.height) + 'px' : '100dvh');
  return open;
}

export function watchKeyboard(win = window) {
  if (!win.matchMedia('(hover: none)').matches) return;
  let timer, up = false;
  const seen = win.visualViewport, field = () => win.document.activeElement;
  const fit = () => { const open = lift(win); if (open && !up && field()?.matches?.('dialog :is(input, textarea)')) win.requestAnimationFrame(() => field()?.scrollIntoView({block: 'nearest'})); up = open; };
  // Keep the status-bar and post-blur refreshes, but let all movement postpone them too.
  let down = false, refresh = false, tried;
  const phone = win.matchMedia('(max-width: 799px)');
  const settled = () => {
    if (down || !phone.matches || busy(win)) return;
    const requested = refresh;
    refresh = false;
    const height = win.document.documentElement.clientHeight;
    // A small height difference can just be Safari's toolbar. A pan can hide the
    // entire gap measured by lift(), so check the top and the full height separately.
    const shifted = seen && (seen.offsetTop > 1 || height - seen.height > 80);
    if (!shifted) tried = undefined;
    if (!requested && !shifted) return;
    // Our own scroll events also arrive here. Retry only on a different settled reading.
    const state = shifted ? [win.scrollY, height, seen.offsetTop, seen.height].map(Math.round).join('/') : undefined;
    if (shifted && state === tried) return;
    if (straighten(win, () => down)) tried = state;
  };
  const wait = () => {
    win.clearTimeout(timer);
    if (!down) timer = win.setTimeout(settled, 400);
  };
  const soon = () => { refresh = true; wait(); };
  for (const change of ['resize', 'scroll']) {
    seen?.addEventListener(change, () => { fit(); wait(); });
    win.addEventListener(change, wait);
  }
  for (const change of ['touchstart', 'touchend', 'touchcancel']) {
    win.document.addEventListener(change, e => {
      down = e.touches.length > 0;
      wait();
    }, {capture: true, passive: true});
  }
  win.document.addEventListener('close', wait, true);
  win.document.addEventListener('focusout', e => { if (e.target.matches?.(FIELD)) soon(); });
  win.addEventListener('pageshow', soon);
  win.document.addEventListener('visibilitychange', wait);
  // Safari picks the status bar's colour again only when something moves.
  const app = win.document.getElementById('app');
  let sky = app.classList.contains('flush');
  new win.MutationObserver(() => { if (sky !== app.classList.contains('flush')) { sky = !sky; soon(); } }).observe(app, {attributeFilter: ['class']});
  soon();
}
