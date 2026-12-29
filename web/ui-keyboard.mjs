// iOS can leave the whole page shifted up by a keyboard that is already gone: the tabs then hang in
// the middle and the title is off the screen. A scroll of one pixel makes it measure again.
const FIELD = 'input:not([type=checkbox], [type=radio], [type=range], [type=file]), textarea';

export function straighten(win = window) {
  const {document, visualViewport} = win;
  if (document.activeElement?.matches?.(FIELD) || visualViewport?.scale > 1.01) return false;
  const x = win.scrollX, y = win.scrollY;
  win.scrollTo(x, y ? y - 1 : 1);
  win.requestAnimationFrame(() => win.scrollTo(x, y));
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
  for (const change of ['resize', 'scroll']) seen?.addEventListener(change, fit);
  const soon = () => { win.clearTimeout(timer); timer = win.setTimeout(() => straighten(win), 400); }; // after the keyboard has slid away
  win.document.addEventListener('focusout', e => { if (e.target.matches?.(FIELD)) soon(); });
  win.addEventListener('pageshow', soon);
  win.document.addEventListener('visibilitychange', () => { if (!win.document.hidden && win.visualViewport?.offsetTop > 1) soon(); });
  // Safari picks the status bar's colour again only when something moves.
  const app = win.document.getElementById('app');
  let sky = app.classList.contains('flush');
  new win.MutationObserver(() => { if (sky !== app.classList.contains('flush')) { sky = !sky; soon(); } }).observe(app, {attributeFilter: ['class']});
  soon();
}
