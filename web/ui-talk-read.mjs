// Reading the open conversation: the newest part, what is above it, and again while she works.
import {chats, id} from './ui-talk-log.mjs';

/** One read at a time for the open conversation. What was loaded above the newest part stays. */
export async function read(app, before) {
  const ui = app.ui, cid = id(app);
  if (!cid || before && ui.older) return;
  if (!before && ui.reading) { ui.again = true; return; }
  ui[before ? 'older' : 'reading'] = true;
  try {
    do {
      if (!before) ui.again = false;
      const out = await app.api('ws-chat', before ? {id: cid, before} : {id: cid}), had = ui.items || [];
      if (app.ui !== ui) return;
      const first = out.items[0]?.n ?? Infinity;
      if (before) Object.assign(ui, {items: [...out.items.filter(x => x.n < before), ...had], more: out.more, olderError: ''});
      else {
        const older = had.filter(x => x.n < first);
        Object.assign(ui, {items: [...older, ...out.items], more: older.length ? ui.more : out.more, chat: out.chat, queued: out.queued, error: ''});
        const last = out.items.findLast(x => x.who === 'her');
        if (ui.answering && (ui.answerFailed || out.chat.state !== 'waiting' || last?.n !== ui.answering)) {
          delete ui.answering;
          delete ui.answerFailed;
        }
        const known = chats(app).find(c => c.id === cid);
        if (known) Object.assign(known, out.chat);
      }
    } while (ui.again && !before);
  } catch (e) { if (app.ui === ui) {
    if (before) ui.olderError = e.message;
    else { ui.error = e.message; ui.gone = /找不到这段对话/.test(e.message); }
  } } finally { ui[before ? 'older' : 'reading'] = false; }
  if (app.ui !== ui) return;
  app.draw();
  if (!before) pace(app, ui);
}
/** While she works the page follows more closely than the usual poll. */
function pace(app, ui) {
  clearTimeout(ui.timer);
  if (ui.chat?.state !== 'working' || typeof document === 'undefined') return;
  ui.timer = setTimeout(() => { if (app.ui === ui) document.hidden ? pace(app, ui) : read(app); }, 1500);
}
