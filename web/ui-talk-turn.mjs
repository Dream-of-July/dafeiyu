// While she works or waits: her questions with their choices, and messages she has not seen yet.
import {html, attr} from './ui-dom.mjs';
import {icon} from './ui-icons.mjs';
import {button, said, text} from './ui-kit.mjs';
import {list} from './ui-skill-logic.mjs';
import {id} from './ui-talk-log.mjs';
import {read} from './ui-talk-read.mjs';
import {send} from './ui-talk-send.mjs';

/** The questions that wait for an answer now, or none. */
export function asked(app) {
  const last = list(app.ui.items).findLast(x => x.who === 'her');
  return app.ui.chat?.state === 'waiting' && last?.ask ? list(last.questions) : [];
}
const answerBlocked = app => app.note('talk-line').busy || app.note('talk-answer').busy || app.ui.answering;
const quick = questions => questions.length === 1 && !questions[0].multiple;
const picks = (app, n) => { if (app.ui.picks?.n !== n) app.ui.picks = {n, of: {}}; return app.ui.picks.of; };

export function questions(app, x, open) {
  const all = list(x.questions);
  if (!all.length) return '';
  if (!open) return html`${all.map(q => html`<p>${q.question}</p>`)}`;
  const of = picks(app, x.n), busy = answerBlocked(app);
  return html`<div class="asks">${all.map((q, i) => html`<div class="ask" role="group" aria-label="${q.question}" data-key="q${i}"><b>${q.question}</b>
    ${list(q.options).map((o, k) => { const on = (of[i] || []).includes(k); return html`<button type="button" class="opt" data-do="talk-pick" data-arg="${i}.${k}" data-question="${x.n}"${quick(all) ? '' : html` aria-pressed="${String(on)}"`}${attr('disabled', busy)}><span class="main">${o.label}${o.detail ? html`<small>${o.detail}</small>` : ''}</span>${on ? icon('check') : ''}</button>`; })}</div>`)}
    ${quick(all) ? '' : button('发送', 'talk-answer', x.n, {cls: 'go', disabled: busy || all.some((_, i) => !of[i]?.length), busy: app.note('talk-answer').busy})}${said(app, 'talk-answer')}</div>`;
}

const acts = (app, x, swap) => html`<span class="turn-acts">${text(...swap, x.n, {disabled: app.note('talk-turn').busy})}${list(x.files).length ? '' : text('编辑', 'talk-edit', x.n)}${text('撤回', 'talk-undo', x.n)}</span>`;
/** Under a message that she reads after the step she is on. */
export const unseen = (app, x) => html`<small class="sub">做完这一步就会看到</small>${acts(app, x, ['等做完再看', 'talk-later'])}`;
/** Above the message field: what she gets to when this is finished. */
export function queue(app) {
  const all = list(app.ui.chat && app.ui.queued);
  return html`${all.length ? html`<section class="queue" aria-label="排队中"><h3>排队中</h3><ol>${all.map(x => html`<li data-key="w${x.n}"><span class="cut">${x.text || list(x.files).map(f => f.name).join('、')}</span>${acts(app, x, ['现在就看', 'talk-now'])}</li>`)}</ol></section>` : ''}${said(app, 'talk-turn')}`;
}

const turn = (app, el, op) => app.run('talk-turn', async () => {
  try { return await app.api('ws-chat-queue', {id: id(app), n: Number(el.dataset.arg), op}); } finally { await read(app); }
});
async function answer(app, words) {
  const {ui} = app, cid = id(app), n = ui.items.findLast(x => x.who === 'her').n;
  ui.answering = n;
  await app.run('talk-answer', async () => {
    try { await send(app, 'answer:' + cid, {id: cid, text: words, question_n: n}); }
    catch (e) { ui.answerFailed = true; throw e; }
    finally { if (app.ui === ui) await read(app); }
  });
}

// Keep the source separate from the draft until its withdrawal is confirmed.
async function edit(app, entry) {
  if (app.note('talk-turn').busy) return;
  const {cid, n, key} = entry, ui = app.ui;
  await app.run('talk-turn', async () => {
    try {
      const out = await app.api('ws-chat-queue', {id: cid, n, op: 'remove'});
      if (!entry.done) {
        entry.done = true;
        app.drafts[cid] = [out.text ?? app.drafts[key], app.drafts[cid]].filter(x => x?.trim()).join('\n');
        delete app.drafts[key];
        if (app.route.part === 'chat' && id(app) === cid) {
          const current = app.ui;
          current.queued = list(current.queued).filter(x => x.n !== n);
          current.items = list(current.items).filter(x => x.n !== n);
          const area = globalThis.document?.querySelector('.composer textarea');
          if (area) { area.value = app.drafts[cid]; area.focus(); }
        }
        app.draw();
      }
    } catch (e) {
      if (/她已经看到|找不到这段对话/.test(e.message)) {
        delete app.drafts[key];
        app.talkEdits.delete(entry);
      }
      throw e;
    } finally { if (app.ui === ui || app.route.part === 'chat' && id(app) === cid) await read(app); }
  });
}

export function retryEdit(app) {
  const entry = [...app.talkEdits || []].find(x => x.cid === id(app) && !x.done);
  if (entry) return edit(app, entry);
}
export const turnActions = {
  'talk-now': (app, el) => turn(app, el, 'now'),
  'talk-later': (app, el) => turn(app, el, 'later'),
  'talk-undo': (app, el) => turn(app, el, 'remove'),
  'talk-edit'(app, el) {
    if (app.note('talk-turn').busy) return;
    const cid = id(app), n = Number(el.dataset.arg), saved = app.talkEdits ||= new Set();
    let entry = [...saved].find(x => x.cid === cid && x.n === n);
    if (!entry) {
      const row = [...list(app.ui.queued), ...list(app.ui.items)].find(x => x.n === n);
      if (!row) return;
      // A separate slot also keeps the existing reload protection active.
      const key = `withdraw:${cid}:${n}`;
      app.drafts[key] = row.text;
      entry = {cid, n, key};
      saved.add(entry);
    }
    return edit(app, entry);
  },
  'talk-pick'(app, el) {
    if (answerBlocked(app) || el.dataset.question && Number(el.dataset.question) !== app.ui.items.findLast(x => x.who === 'her')?.n) return;
    const all = asked(app), [i, k] = el.dataset.arg.split('.').map(Number), q = all[i];
    if (!q?.options[k]) return;
    if (quick(all)) return answer(app, q.options[k].label);
    const of = picks(app, app.ui.items.findLast(x => x.who === 'her').n), had = of[i] || [];
    of[i] = !q.multiple ? [k] : had.includes(k) ? had.filter(x => x !== k) : [...had, k].sort((a, b) => a - b);
    app.draw();
  },
  'talk-answer'(app, el) {
    if (answerBlocked(app) || el?.dataset.arg && Number(el.dataset.arg) !== app.ui.items.findLast(x => x.who === 'her')?.n) return;
    const all = asked(app), of = all.length ? picks(app, app.ui.items.findLast(x => x.who === 'her').n) : {};
    if (!all.length || all.some((_, i) => !of[i]?.length)) return;
    const said = all.map((q, i) => of[i].map(k => q.options[k].label).join('、'));
    return answer(app, all.length === 1 ? said[0] : all.map((q, i) => `${q.question}\n${said[i]}`).join('\n\n'));
  },
};
