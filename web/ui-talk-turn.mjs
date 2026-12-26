// While she works or waits: her questions with their choices, and messages she has not seen yet.
import {html, attr} from './ui-dom.mjs';
import {icon} from './ui-icons.mjs';
import {button, said, text} from './ui-kit.mjs';
import {list} from './ui-skill-logic.mjs';
import {id} from './ui-talk-log.mjs';
import {read} from './ui-talk-read.mjs';

/** The questions that wait for an answer now, or none. */
export function asked(app) {
  const last = list(app.ui.items).findLast(x => x.who === 'her');
  return app.ui.chat?.state === 'waiting' && last?.ask ? list(last.questions) : [];
}
const quick = questions => questions.length === 1 && !questions[0].multiple;
const picks = (app, n) => { if (app.ui.picks?.n !== n) app.ui.picks = {n, of: {}}; return app.ui.picks.of; };

export function questions(app, x, open) {
  const all = list(x.questions);
  if (!all.length) return '';
  if (!open) return html`${all.map(q => html`<p>${q.question}</p>`)}`;
  const of = picks(app, x.n), busy = app.note('talk-answer').busy;
  return html`<div class="asks">${all.map((q, i) => html`<div class="ask" role="group" aria-label="${q.question}" data-key="q${i}"><b>${q.question}</b>
    ${list(q.options).map((o, k) => { const on = (of[i] || []).includes(k); return html`<button type="button" class="opt" data-do="talk-pick" data-arg="${i}.${k}"${quick(all) ? '' : html` aria-pressed="${String(on)}"`}${attr('disabled', busy)}><span class="main">${o.label}${o.detail ? html`<small>${o.detail}</small>` : ''}</span>${on ? icon('check') : ''}</button>`; })}</div>`)}
    ${quick(all) ? '' : button('发送', 'talk-answer', '', {cls: 'go', disabled: all.some((_, i) => !of[i]?.length), busy})}${said(app, 'talk-answer')}</div>`;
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
  await app.run('talk-answer', async () => { await app.api('ws-chat-send', {id: id(app), text: words}); await read(app); });
}
export const turnActions = {
  'talk-now': (app, el) => turn(app, el, 'now'),
  'talk-later': (app, el) => turn(app, el, 'later'),
  'talk-undo': (app, el) => turn(app, el, 'remove'),
  async 'talk-edit'(app, el) {
    const cid = id(app), out = await turn(app, el, 'remove');
    if (!out) return;
    app.drafts[cid] = [out.text, app.drafts[cid]].filter(x => x?.trim()).join('\n');
    const area = globalThis.document?.querySelector('.composer textarea');
    if (area && id(app) === cid) { area.value = app.drafts[cid]; area.focus(); }
    app.draw();
  },
  'talk-pick'(app, el) {
    const all = asked(app), [i, k] = el.dataset.arg.split('.').map(Number), q = all[i];
    if (!q?.options[k]) return;
    if (quick(all)) return answer(app, q.options[k].label);
    const of = picks(app, app.ui.items.findLast(x => x.who === 'her').n), had = of[i] || [];
    of[i] = !q.multiple ? [k] : had.includes(k) ? had.filter(x => x !== k) : [...had, k].sort((a, b) => a - b);
    app.draw();
  },
  'talk-answer'(app) {
    const all = asked(app), of = all.length ? picks(app, app.ui.items.findLast(x => x.who === 'her').n) : {};
    if (!all.length || all.some((_, i) => !of[i]?.length)) return;
    const said = all.map((q, i) => of[i].map(k => q.options[k].label).join('、'));
    return answer(app, all.length === 1 ? said[0] : all.map((q, i) => `${q.question}\n${said[i]}`).join('\n\n'));
  },
};
