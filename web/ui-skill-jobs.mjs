// What she does by herself in the background: what is under way, what waits for an answer, and what broke.
import {html} from './ui-dom.mjs';
import {button, empty, fold, group, link, said, text, waiting} from './ui-kit.mjs';
import {icon} from './ui-icons.mjs';
import {todoList, todos} from './ui-todos.mjs';
import {barred, broken, list, works} from './ui-skill-logic.mjs';
import {forge, work, ws} from './ui-skill-work.mjs';
import {budget} from './ui-skill-budget.mjs';

/** The same cards as on the home page, without messages that did not go out: those belong to the chat. */
export function decisions(app, want = () => true) {
  const cards = todoList(app);
  return todos(app).flatMap((t, i) => !t.key.startsWith('lost-') && want(t.key) ? [cards[i]] : []);
}

export function learning(app) {
  const w = app.ws, cards = decisions(app), faults = broken(app);
  // An update that waits for an answer is already one of the cards above.
  const open = works(app).open.filter(x => x.kind !== 'patch' || !x.ready);
  const stuck = w?.available && w.updates?.available === false && list(w.updates.patches).length;
  return html`${w && !w.available ? html`<p class="quiet" data-key="barred">${barred(w)}</p>` : ''}
    ${w?.available && w.settings?.dev_enabled === false && open.length ? html`<p class="halt">${icon('pause')}<span>“自动改进”已关闭，任务将排队等待。</span>${said(app, 'dev-on')}${text('打开', 'dev-on')}</p>` : ''}
    ${stuck ? html`<p class="quiet" data-key="stuck">代码更新功能尚未就绪，更改将保存但不会安装。请重新启动后再试。</p>` : ''}
    ${cards.length ? group('待处理', html`${cards.slice(0, 2)}${cards.length > 2 ? fold(`另外 ${cards.length - 2} 项`, cards.slice(2), {key: 'more-todos'}) : ''}`, {key: 'todos'}) : ''}
    ${!w && app.wsError ? group('', empty('无法载入任务', app.wsError, button('重试', 'ws-again')), {key: 'jobs'})
    : !w ? waiting()
      : open.length ? group('进行中', open.map(x => work(app, x)), {key: 'jobs'})
        : cards.length || faults.length ? '' : html`<p class="quiet" data-key="jobs">暂无进行中的任务。</p>`}
    ${faults.length ? group('工具故障', faults.map(x => work(app, x)), {key: 'faults'}) : ''}
    ${w?.available ? budget(app) : ''}
    ${w && !w.available && list(app.S.rooms).length === 0 ? group('', link('settings/system', '查看 QQ 状态'), {key: 'wire'}) : ''}`;
}

const find = (app, el) => { const all = works(app); return [...all.open, ...all.past, ...broken(app)].find(x => x.key === el.dataset.arg); };
/** Run one step on the row that was clicked, if it is still there. */
const on = act => (app, el) => { const x = find(app, el); return x ? act(app, x) : app.draw(); };

export const jobActions = {
  'ws-again': app => app.workshop(),
  'dev-on': app => ws(app, 'dev-on', 'ws-dev-config', {dev_enabled: true}, '已打开'),
  async work(app, el) {
    const open = app.ui.work ||= new Set(), key = el.dataset.arg;
    if (!open.delete(key)) open.add(key);
    app.draw();
  },
  steps(app, el) { app.ui.allSteps = el.dataset.arg; app.draw(); },
  now: on((app, x) => x.job ? ws(app, x.key, 'ws-retry', {id: x.job.id}, '即将开始') : forge(app, x.key, 'forge-now', {id: x.tool.id}, '即将开始')),
  stop: on(async (app, x) => {
    if (x.job) return ws(app, x.key, 'ws-cancel', {id: x.job.id}, '已停止');
    if (await app.confirm({title: `要停止“${x.title}”吗？`, text: '当前进度将丢弃。如需继续，请在聊天中重新提出。', yes: '停止', bad: true})) return forge(app, x.key, 'forge-cancel', {id: x.tool.id}, '已停止');
  }),
  retry: on((app, x) => ws(app, x.key, 'ws-retry', {id: x.job.id}, '已重新加入队列')),
  redo: on((app, x) => ws(app, x.key, 'ws-update-request', {patch_id: x.patches.find(p => ['', 'tests_failed', 'install_failed', 'aborted'].includes(p.state || '')).id}, '已开始测试')),
  drop: on((app, x) => x.act === 'incident' ? ws(app, x.key, 'ws-incident', {id: x.id}) : ws(app, x.key, 'ws-repair', {signature: x.id, op: 'resolve'})),
  mend: on((app, x) => forge(app, x.key, 'forge-mend', {id: x.tool.id}, '已完成')),
  retest: on((app, x) => forge(app, x.key, 'forge-retest', {id: x.tool.id}, '已完成')),
};
