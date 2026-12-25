// What she does by herself in the background: what is under way, and what waits for an answer.
import {html} from './ui-dom.mjs';
import {group, link, said, text} from './ui-kit.mjs';
import {icon} from './ui-icons.mjs';
import {todoList, todos} from './ui-todos.mjs';
import {barred, list, works} from './ui-skill-logic.mjs';
import {forge, work, ws} from './ui-skill-work.mjs';
import {allOn} from './ui-skill-budget.mjs';

/** The same cards as on the home page, without messages that did not go out: those belong to the chat. */
export function decisions(app, want = () => true) {
  const cards = todoList(app);
  return todos(app).flatMap((t, i) => !t.key.startsWith('lost-') && want(t.key) ? [cards[i]] : []);
}

export function doing(app) {
  const w = app.ws, asks = todos(app).filter(t => !t.key.startsWith('lost-')).length;
  // An update that waits for an answer is one of the cards on the home page.
  const open = works(app).open.filter(x => x.kind !== 'patch' || !x.ready);
  const stuck = w?.available && w.updates?.available === false && list(w.updates.patches).length;
  return html`${w && !w.available ? html`<p class="quiet" data-key="barred">${barred(w)}</p>${list(app.S.rooms).length ? '' : group('', link('settings/system', '查看 QQ 状态'), {key: 'wire'})}` : ''}
    ${w?.available && w.settings?.dev_enabled === false && allOn(app) ? html`<p class="halt">${icon('pause')}<span>后台任务已暂停，她不会自己修东西。</span>${said(app, 'dev-on')}${text('继续', 'dev-on')}</p>` : ''}
    ${app.S.forge?.limit === 0 ? html`<p class="halt">${icon('pause')}<span>已设为不做新的小工具。</span>${said(app, 'small-on')}${text('恢复', 'small-on')}</p>` : ''}
    ${stuck ? html`<p class="quiet" data-key="stuck">代码更新功能尚未就绪，更改将保存但不会安装。请重新启动后再试。</p>` : ''}
    ${asks ? html`<p class="halt" data-key="asks">${icon('shield')}<span>有 ${asks} 件事等你决定。</span><a href="#home">前往首页</a></p>` : ''}
    ${open.length ? group('后台任务', open.map(x => work(app, x)), {key: 'jobs'}) : ''}`;
}

const find = (app, el) => { const all = works(app); return [...all.open, ...all.past].find(x => x.key === el.dataset.arg); };
/** Run one step on the row that was clicked, if it is still there. */
const on = act => (app, el) => { const x = find(app, el); return x ? act(app, x) : app.draw(); };

export const jobActions = {
  'ws-again': app => app.workshop(),
  'dev-on': app => ws(app, 'dev-on', 'ws-dev-config', {dev_enabled: true}, '已继续'),
  'small-on': app => forge(app, 'small-on', 'forge-config', {enabled: app.S.forge.enabled, limit: 20}, '已恢复'),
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
  /** Take it over: it stops in the background and goes on in a conversation. Nothing is sent before the owner says so. */
  'talk-job': on(async (app, x) => {
    if (x.stop && x.job && !await app.run(x.key, async () => { await app.api('ws-cancel', {id: x.job.id}); return true; })) return;
    const had = (app.drafts[''] || '').trim(), words = `接着做这件事：${(x.full || x.title).trim()}`;
    app.drafts[''] = had && had !== words ? `${had}\n\n${words}` : words;
    app.about = null;
    app.go('skills/chat');
  }),
};
