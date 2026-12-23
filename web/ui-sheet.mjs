// Sheets, and the one question that may lie on top of a sheet without disturbing what was typed below.
import {html, patch} from './ui-dom.mjs';

export function sheets(app, box, ask) {
  let sheet = null, question = null, keys = false;
  addEventListener('keydown', () => { keys = true; }, true);
  addEventListener('pointerdown', () => { keys = false; }, true);
  const gone = el => { el.classList.remove('leaving'); el.close(); };
  const instant = CSS.supports('overlay', 'auto') || matchMedia('(prefers-reduced-motion: reduce)').matches;
  const hide = el => {
    if (!el.open || el.classList.contains('leaving')) return;
    if (instant) return el.close();
    el.classList.add('leaving');
    setTimeout(() => { if (el.classList.contains('leaving')) gone(el); }, 220);
  };
  const show = el => {
    if (el.classList.contains('leaving')) gone(el);
    el.showModal();
    // Safari does not focus a button that is clicked, so it takes every dialog for one opened from the keyboard and rings its first button.
    const at = document.activeElement;
    if (!keys && at?.matches('dialog :not(input, textarea):focus-visible')) { at.blur(); at.focus({focusVisible: false}); }
  };

  /** Open a sheet. view() is drawn again whenever the state changes. */
  app.open = (view, {size = '', closed} = {}) => {
    if (box.classList.contains('leaving')) gone(box);
    sheet = app.sheet = {view, closed};
    box.className = size;
    box.replaceChildren();
    patch(box, view());
    if (!box.open) show(box);
  };
  /** A save that ends late passes the sheet it was pressed in, so it never closes the one opened since. */
  app.close = only => { if (only && only !== sheet) return; const last = sheet; sheet = app.sheet = null; hide(box); last?.closed?.(); };

  const answer = yes => { const last = question; question = null; hide(ask); last?.(yes); };
  /** Ask once before something that cannot be undone. The button names the action. */
  app.confirm = ({title, text, yes, bad}) => new Promise(done => {
    answer(false);
    question = done;
    patch(ask, html`<form data-submit="sheet-yes"><h2>${title}</h2><p>${text}</p>
      <div class="foot"><button type="button" class="btn" data-do="sheet-no">取消</button><button class="btn ${bad ? 'bad' : 'go'}">${yes}</button></div></form>`);
    show(ask);
  });

  // Marking text may end outside the sheet. Only a press that also began there means "close".
  const beside = (el, e) => { const r = el.getBoundingClientRect(); return e.target === el && (e.clientY < r.top || e.clientY > r.bottom || e.clientX < r.left || e.clientX > r.right); };
  for (const [el, leave] of [[box, () => app.close()], [ask, () => answer(false)]]) {
    let began = false;
    el.addEventListener('pointerdown', e => { began = beside(el, e); });
    el.addEventListener('click', e => { if (began && beside(el, e)) leave(); began = false; });
    // Safari keeps Escape for a search field, even an empty one, and never tells the dialog.
    el.addEventListener('keydown', e => { if (e.key === 'Escape' && e.keyCode !== 229 && e.target.type === 'search' && !e.target.value) { e.preventDefault(); leave(); } });
    el.addEventListener('cancel', e => { if (e.target === el && !instant) { e.preventDefault(); leave(); } });
    el.addEventListener('close', () => { if (!el.open && (el === box ? sheet : question)) leave(); });
  }
  return {
    draw: () => { if (sheet) patch(box, sheet.view()); },
    leave: () => { answer(false); if (sheet) app.close(); },
    actions: {'sheet-no': () => question ? answer(false) : app.close(), 'sheet-yes': () => answer(true)},
  };
}
