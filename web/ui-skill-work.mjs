// One thing she works on: its state in words, what she is thinking, and what can be done about it. Used while it runs and in the record.
import {html, attr, when} from './ui-dom.mjs';
import {button, said, tech, text} from './ui-kit.mjs';
import {icon} from './ui-icons.mjs';
import {list, stage} from './ui-skill-logic.mjs';
import {changes} from './ui-todos.mjs';

const ENGINE = /SnowLuma|SDK|回执|接口|字段|语法|协议|契约|串联|incident|patch|[A-Za-z_]{12,}/;
/** Notes written for a developer stay in the folded details. */
export const plain = note => ENGINE.test(note || '') ? '' : String(note || '');
/** Where one of her small tools counts, and what it may touch. */
export function reach(t) {
  const s = String(t.route?.scope || t.scope || ''), names = s.match(/（([^（）]+)）$/)?.[1];
  return names || (s.includes('出现该域名') ? '有人分享此网站的链接时' : {全部会话: '所有群聊和私聊', 原会话: '提出要求的聊天'}[s] || s.replace('逐版本 · ', ''));
}
export function touches(t) {
  const s = String(t.route?.notice || '');
  if (s.startsWith('访问当前消息中')) return `打开 ${t.action} 的网页。该网站可获知你的网络地址和访问的页面。`;
  if (s.startsWith('沿用公开来源')) return '仅读取当前提到的 B 站视频信息。';
  return t.kind === 'text' || s.startsWith('本地解析') ? '仅处理收到的文本，不访问网络或 QQ。' : plain(s);
}

/** Ids whose steps the page wants: opened ones first, then what is running. The server takes five. */
export const watched = app => {
  const jobs = list(app.ws?.jobs), open = app.ui.work || new Set();
  return [...jobs.filter(j => open.has('job-' + j.id)), ...jobs.filter(j => j.state === 'running' && !open.has('job-' + j.id))].slice(0, 5).map(j => j.id);
};
/** Take in a workshop answer. Steps only come for the ids asked for, so they are kept apart. */
export function absorb(app, {message, ...out}) {
  app.ws = {...app.ws, ...out};
  app.wsError = '';
  const logs = app.ui.logs ||= {};
  for (const j of list(out.jobs)) if (j.steps?.length) logs[j.id] = j.steps;
  app.draw();
}
export const ws = (app, key, route, body, done) => app.run(key, async () => absorb(app, await app.api(route, {...body, open: watched(app)})), done);
export const forge = (app, key, route, body, done) => app.run(key, async () => { app.S = await app.api(route, {room: app.room, ...body}); }, done);

/** Read steps again whenever one of the watched jobs moved on. Called after every paint. */
export async function follow(app) {
  const jobs = list(app.ws?.jobs), ids = watched(app), at = ids.map(id => { const j = jobs.find(x => x.id === id); return [id, j.steps_total ?? j.step, j.state].join(); }).join(' ');
  const page = app.ui;
  if (at !== page.following) {
    page.following = at;
    if (ids.length) try { absorb(app, await app.api('ws-state', {open: ids})); } catch { if (page.following === at) delete page.following; }
  }
  const ui = app.ui, seen = ui.details ||= {};
  for (const j of list(app.S.forge?.jobs)) {
    const mark = [j.status, j.note].join();
    if (!ui.work?.has('tool-' + j.id) || seen[j.id]?.mark === mark) continue;
    seen[j.id] = {...seen[j.id], mark, error: ''};
    app.api('forge-detail', {id: j.id}).then(out => { seen[j.id] = {mark, ...out}; }, e => { seen[j.id] = {mark, error: e.message}; }).then(app.draw);
  }
}

const mark = x => x.tone === 'go' ? html`<i class="spin"></i>` : icon({ask: 'shield', warn: 'warn', ok: 'check'}[x.tone] || (x.open ? 'clock' : x.label === '已停止' ? 'close' : 'check'));
const steps = (app, j) => app.ui.logs?.[j.id] || list(j.steps);
const thought = s => s.thought || (/[\u4e00-\u9fff]/.test(s.tool || '') ? s.tool : '');
const log = rows => rows.length ? html`<pre>${rows.map(s => [`${s.n ?? ''} ${s.tool || ''}`.trim(), s.args, s.result].filter(Boolean).join('\n')).join('\n\n')}</pre>` : '';

const take = x => button(x.stop && x.job ? '停下，跟她聊' : '跟她聊', 'talk-job', x.key);
/** The one button worth having without opening the row. */
const first = (app, x) => x.ready ? '' : x.open && x.stop ? button('停止', 'stop', x.key, {busy: app.note(x.key).busy}) : x.open && x.tone === 'warn' ? take(x) : '';

function patchPart(app, x, p) {
  const t = p.busy ? {} : p.test || {};
  return html`<div class="work-patch" data-key="${p.id}">
    ${x.kind === 'job' ? html`<p>她改了自己的代码。${stage(p)[2] || ''}</p>${p.reason ? html`<p>${p.reason}</p>` : ''}` : ''}
    ${tech([['编号', p.id], ['状态', p.state], ['说明', p.state_reason], ['备注', p.note], ['测试', t.passed || t.failed ? `${t.passed || 0} 项通过，${t.failed || 0} 项未通过` : ''], ...list(p.files).map(f => [f.path || f, f.path ? `+${f.added} −${f.removed}` : ''])], changes(app, p.id))}
  </div>`;
}
const longer = x => (x.full || '').trim().length > x.title.length + 1;
function jobBody(app, x) {
  const j = x.job, rows = steps(app, j), told = rows.filter(thought), few = app.ui.allSteps === j.id ? told : told.slice(-6);
  return html`${longer(x) ? html`<p class="prose">${x.full}</p>` : ''}${j.summary && j.summary !== x.full ? html`<p class="prose work-sum">${j.summary}</p>` : ''}
    ${told.length > few.length ? text(`显示之前的 ${told.length - few.length} 步`, 'steps', j.id) : ''}
    ${few.length ? html`<ol class="trail">${few.map(s => html`<li data-key="${s.n}"${attr('class', s.ok === false, 'warn')}>${thought(s)}<time>${when(s.at, app.now, app.zone)}</time></li>`)}</ol>` : ''}
    ${x.patches.map(p => patchPart(app, x, p))}
    ${tech([['编号', j.id], ['状态', j.state], ['说明', j.needs], ['步数', j.steps_total ?? j.step], ['用量', j.tokens]], log(rows))}`;
}
function toolBody(app, x) {
  const j = x.tool, d = app.ui.details?.[j.id] || {};
  return html`${longer(x) ? html`<p class="prose">${x.full}</p>` : ''}${d.error ? html`<p class="said err">${d.error}</p>` : ''}
    ${tech([['编号', j.id], ['状态', j.status], ['版本', j.version], ['说明', j.note], ['来源', j.source]], html`${d.logs?.length ? html`<pre>${d.logs.map(l => `${when(l.time, app.now, app.zone)}  ${l.note}`).join('\n')}</pre>` : ''}${d.tests?.length ? html`<pre>${d.tests.map(t => `${t.input}\n= ${t.expected}`).join('\n\n')}</pre>` : ''}${d.code ? html`<pre>${d.code}</pre>` : ''}`)}`;
}
function body(app, x) {
  if (x.job) return jobBody(app, x);
  if (x.tool && x.kind === 'tool') return toolBody(app, x);
  if (x.mend) return html`${x.full ? html`<p class="prose">${x.full}</p>` : ''}${x.mend.replayed ? html`<p class="sub">已重新验证原问题，运行正常。</p>` : ''}${tech([['状态', x.mend.status], ['原版本', x.mend.version], ['修复版本', x.mend.replacement], ['说明', x.mend.note], ['验证', x.mend.checks]])}`;
  return list(x.patches).map(p => patchPart(app, x, p));
}
/** Buttons that only show once the row is open. */
const rest = (app, x) => html`${x.wait ? button('立即开始', 'now', x.key) : ''}${x.ready && x.stop ? button('停止', 'stop', x.key) : ''}${x.open && x.tone === 'warn' || x.ready || x.mend ? '' : take(x)}`;

export function work(app, x) {
  const open = !!app.ui.work?.has(x.key), j = x.job, running = j?.state === 'running', said1 = j && running ? steps(app, j).filter(thought).at(-1) : null;
  const line = open && j?.summary === x.line ? '' : plain(x.line), state = x.label === '在排队' && line ? '' : x.label, more = open ? rest(app, x) : '';
  return html`<article class="work ${x.tone || ''}" data-key="${x.key}">
    <div class="work-top"><button type="button" class="work-head" data-do="work" data-arg="${x.key}" aria-expanded="${String(open)}">
        <span class="work-mark">${mark(x)}</span><span class="main"><b>${x.title}</b><small>${state ? html`<em>${state}</em>` : ''}${line ? html`<span>${line}</span>` : ''}</small></span><time>${when(x.at, app.now, app.zone)}</time></button>${first(app, x)}</div>
    ${said1 && !open ? html`<p class="work-now" data-key="now">${thought(said1)}</p>` : ''}
    ${said(app, x.key)}
    ${open ? html`<div class="work-body">${body(app, x)}${String(more) ? html`<div class="work-acts">${more}</div>` : ''}</div>` : ''}
  </article>`;
}
