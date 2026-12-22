// What she is learning: one place to ask for something new, what is under way, and what broke.
import {html, attr} from './ui-dom.mjs';
import {button, empty, fold, group, link, said, text, waiting} from './ui-kit.mjs';
import {face} from './ui-sea.mjs';
import {todoList, todos} from './ui-todos.mjs';
import {broken, list, midnight, works} from './ui-skill-logic.mjs';
import {forge, work, ws} from './ui-skill-work.mjs';
import {budget} from './ui-skill-budget.mjs';

/** The same cards as on the home page, without messages that did not go out: those belong to the chat. */
export function decisions(app, want = () => true) {
  const cards = todoList(app);
  return todos(app).flatMap((t, i) => !t.key.startsWith('lost-') && want(t.key) ? [cards[i]] : []);
}

/** Why something handed over now would not start soon, or nothing. */
function hold(app) {
  const w = app.ws, b = w.budget || {};
  if (w.settings?.dev_enabled === false) return html`她学新东西的开关关着，交给她的会先排着。${text('打开', 'dev-on')}`;
  if (w.worker && !w.worker.alive) return html`她学东西的那部分没在运行，会先排着。<a href="#settings/system">去维护看看</a>`;
  if (b.limit !== undefined && b.remaining <= 0) return `今天的额度用完了，${midnight(app)} 以后接着做。`;
  const ahead = list(w.jobs).filter(j => ['queued', 'running'].includes(j.state)).length;
  return ahead ? `前面还有 ${ahead} 件。` : '';
}
/** Why she cannot learn at all right now. The server's own words name its files, so they stay folded. */
const barred = reason => /QQ 接入|接入/.test(reason || '') ? '接好 QQ 以后，她才能学新东西。' : '她学东西的地方还没准备好，重启后再看看。';

function ask(app) {
  const w = app.ws, ready = w?.available, busy = app.note('teach').busy, now = list(w?.jobs).some(j => j.state === 'running');
  return html`<form class="teach" data-submit="teach" data-key="ask">
    ${face(72, now ? 'focus' : app.look)}
    <div class="teach-box"><textarea class="area" data-input="draft" aria-label="想让她学会什么" maxlength="4000" placeholder="想让她学会什么"${attr('disabled', w && !ready)}>${app.wish}</textarea>
      <div class="teach-foot"><span class="sub">${!w ? '' : ready ? hold(app) : barred(w.reason)}</span>${said(app, 'teach')}${said(app, 'dev-on')}<button class="btn go"${attr('disabled', !ready || busy || !app.wish.trim())}>${busy ? html`<i class="spin"></i>` : ''}交给她</button></div></div>
  </form>`;
}

export function learning(app) {
  const w = app.ws, cards = decisions(app), faults = broken(app);
  // An update that waits for an answer is already one of the cards above.
  const open = works(app).open.filter(x => x.kind !== 'patch' || !x.ready);
  const stuck = w?.available && w.updates?.available === false && list(w.updates.patches).length;
  return html`${ask(app)}
    ${stuck ? html`<p class="quiet" data-key="stuck">她改自己代码的那部分没有准备好，改好的只会存下来，不会装上。重启后再看看。</p>` : ''}
    ${cards.length ? group('要你决定', html`${cards.slice(0, 2)}${cards.length > 2 ? fold(`还有 ${cards.length - 2} 件`, cards.slice(2), {key: 'more-todos'}) : ''}`, {key: 'todos'}) : ''}
    ${!w && app.wsError ? group('', empty('没读到她在学什么', app.wsError, button('再试一次', 'ws-again')), {key: 'jobs'})
    : !w ? waiting()
      : open.length ? group('正在学', open.map(x => work(app, x)), {key: 'jobs'})
        : cards.length || faults.length ? '' : html`<p class="quiet" data-key="jobs">现在没有在学的东西。</p>`}
    ${faults.length ? group('用的时候坏了', faults.map(x => work(app, x)), {key: 'faults'}) : ''}
    ${w?.available ? budget(app) : ''}
    ${w && !w.available && list(app.S.rooms).length === 0 ? group('', link('settings/system', '看看 QQ 的状态'), {key: 'wire'}) : ''}`;
}

const find = (app, el) => { const all = works(app); return [...all.open, ...all.past, ...broken(app)].find(x => x.key === el.dataset.arg); };
/** Run one step on the row that was clicked, if it is still there. */
const on = act => (app, el) => { const x = find(app, el); return x ? act(app, x) : app.draw(); };

export const jobActions = {
  'ws-again': app => app.workshop(),
  // Kept while the owner looks at other pages. Cleared once it was handed over.
  draft(app, el) { const had = !!app.wish.trim(); app.wish = el.value; if (had !== !!app.wish.trim()) app.draw(); },
  async teach(app, form) {
    const goal = app.wish.trim();
    if (!goal) return;
    if (goal.length > 4000) { app.notes.set('teach', {error: '太长了，最多 4,000 个字。'}); return app.draw(); }
    const ok = await ws(app, 'teach', 'ws-submit', {goal}, app.ws.settings?.dev_enabled === false ? '先排着了' : '她收下了');
    if (!ok) return;
    app.wish = form.querySelector('textarea').value = '';
    app.draw();
  },
  'dev-on': app => ws(app, 'dev-on', 'ws-dev-config', {dev_enabled: true}, '打开了'),
  async work(app, el) {
    const open = app.ui.work ||= new Set(), key = el.dataset.arg;
    if (!open.delete(key)) open.add(key);
    app.draw();
  },
  steps(app, el) { app.ui.allSteps = el.dataset.arg; app.draw(); },
  now: on((app, x) => x.job ? ws(app, x.key, 'ws-retry', {id: x.job.id}, '马上开始') : forge(app, x.key, 'forge-now', {id: x.tool.id}, '马上开始')),
  stop: on(async (app, x) => {
    if (x.job) return ws(app, x.key, 'ws-cancel', {id: x.job.id}, '停下了');
    if (await app.confirm({title: `不做「${x.title}」了？`, text: '这一版会丢掉。以后还想要，得在聊天里再跟她说一次。', yes: '停下', bad: true})) return forge(app, x.key, 'forge-cancel', {id: x.tool.id}, '停下了');
  }),
  retry: on((app, x) => ws(app, x.key, 'ws-retry', {id: x.job.id}, '又排上了')),
  redo: on((app, x) => ws(app, x.key, 'ws-update-request', {patch_id: x.patches.find(p => ['', 'tests_failed', 'install_failed', 'aborted'].includes(p.state || '')).id}, '开始测试了')),
  drop: on((app, x) => x.act === 'incident' ? ws(app, x.key, 'ws-incident', {id: x.id}) : ws(app, x.key, 'ws-repair', {signature: x.id, op: 'resolve'})),
  mend: on((app, x) => forge(app, x.key, 'forge-mend', {id: x.tool.id}, '好了')),
  retest: on((app, x) => forge(app, x.key, 'forge-retest', {id: x.tool.id}, '好了')),
};
