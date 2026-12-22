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

export function watchKeyboard(win = window) {
  if (!win.matchMedia('(hover: none)').matches) return;
  let timer;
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
