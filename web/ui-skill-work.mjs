// One thing she works on: its state in words, what she is thinking, and what can be done about it. Used while it runs and in the record.
import {html, attr, clock, when} from './ui-dom.mjs';
import {button, said, tech, text} from './ui-kit.mjs';
import {icon} from './ui-icons.mjs';
import {list, stage} from './ui-skill-logic.mjs';
import {changes} from './ui-todos.mjs';

const REDO = ['', 'tests_failed', 'install_failed', 'aborted'];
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
  if (at !== app.ui.following) {
    app.ui.following = at;
    if (ids.length) try { absorb(app, await app.api('ws-state', {open: ids})); } catch { /* the next poll tries again */ }
  }
  const ui = app.ui, seen = ui.details ||= {};
  for (const j of list(app.S.forge?.jobs)) {
    const mark = [j.status, j.note].join();
    if (!ui.work?.has('tool-' + j.id) || seen[j.id]?.mark === mark) continue;
    seen[j.id] = {...seen[j.id], mark, error: ''};
    app.api('forge-detail', {id: j.id}).then(out => { seen[j.id] = {mark, ...out}; }, e => { seen[j.id] = {mark, error: e.message}; }).then(app.draw);
  }
}

const mark = x => x.tone === 'go' ? html`<i class="spin"></i>` : icon({ask: 'shield', warn: 'warn', ok: 'check'}[x.tone] || (x.open ? 'clock' : /恢复上一版本/.test(x.label) ? 'back' : /停止|中断|未批准/.test(x.label) ? 'close' : 'check'));
const steps = (app, j) => app.ui.logs?.[j.id] || list(j.steps);
const thought = s => s.thought || (/[\u4e00-\u9fff]/.test(s.tool || '') ? s.tool : '');
const log = rows => rows.length ? html`<pre>${rows.map(s => [`${s.n ?? ''} ${s.tool || ''}`.trim(), s.args, s.result].filter(Boolean).join('\n')).join('\n\n')}</pre>` : '';

/** The one button worth having without opening the row. */
function first(app, x) {
  const busy = app.note(x.key).busy, patch = list(x.patches).find(p => redo(app, p));
  if (x.act) return button(x.act === 'incident' ? '忽略' : '停止修复', 'drop', x.key, {busy});
  if (x.ready) return ''; // It waits for an answer at the top of the page.
  if (x.wait) return button('立即开始', 'now', x.key, {busy});
  if (x.open && x.stop && x.tone !== 'ask') return button('停止', 'stop', x.key, {busy});
  if (x.open && patch) return button('重新测试', 'redo', x.key, {busy});
  if (x.open && x.retry) return button('重试', 'retry', x.key, {busy});
  return '';
}
const redo = (app, p) => !app.phone && app.ws?.updates?.available && !p.busy && REDO.includes(p.state || '') ? p : null;

function patchPart(app, x, p) {
  const tests = p.busy ? null : p.test;
  return html`<div class="work-patch" data-key="${p.id}">
    ${x.kind === 'job' ? html`<p><b>已更新自身代码</b>，${stage(p)[0]}。</p>` : ''}
    ${x.kind === 'job' && p.reason ? html`<p>${p.reason}</p>` : ''}
    ${tests && (tests.passed || tests.failed) ? html`<p class="sub">已测试 ${(tests.passed || 0) + (tests.failed || 0)} 项，${tests.failed ? tests.failed + ' 项未通过' : '全部通过'}。</p>` : ''}
    ${tech([['编号', p.id], ['状态', p.state], ['说明', p.state_reason], ['备注', p.note], ...list(p.files).map(f => [f.path || f, f.path ? `+${f.added} −${f.removed}` : ''])], changes(app, p.id))}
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
  const j = x.tool, d = app.ui.details?.[j.id] || {}, on = app.S.forge?.enabled, retest = on && j.status === 'failed' && j.source === '工作台' && j.scope === '全部会话' && d.code && d.tests?.length;
  return html`${longer(x) ? html`<p class="prose">${x.full}</p>` : ''}${d.error ? html`<p class="said err">${d.error}</p>` : ''}
    ${d.tests?.length ? html`<p class="sub">完成后需通过 ${d.tests.length} 项测试才能启用。</p>` : ''}
    ${on && d.mend ? button('移除多余引号并重试', 'mend', x.key) : ''}${retest && !d.mend ? button('直接重试', 'retest', x.key) : ''}
    ${tech([['编号', j.id], ['状态', j.status], ['版本', j.version], ['说明', j.note], ['来源', j.source]], html`${d.logs?.length ? html`<pre>${d.logs.map(l => `${when(l.time, app.now, app.zone)}  ${l.note}`).join('\n')}</pre>` : ''}${d.tests?.length ? html`<pre>${d.tests.map(t => `${t.input}\n= ${t.expected}`).join('\n\n')}</pre>` : ''}${d.code ? html`<pre>${d.code}</pre>` : ''}`)}`;
}
function body(app, x) {
  if (x.job) return jobBody(app, x);
  if (x.tool && x.kind === 'tool') return toolBody(app, x);
  if (x.mend) return html`${x.full ? html`<p class="prose">${x.full}</p>` : ''}${x.mend.replayed ? html`<p class="sub">已重新验证原问题，运行正常。</p>` : ''}${tech([['状态', x.mend.status], ['原版本', x.mend.version], ['修复版本', x.mend.replacement], ['说明', x.mend.note], ['验证', x.mend.checks]])}`;
  return x.patches ? x.patches.map(p => patchPart(app, x, p)) : html`${tech(x.detail || [])}${x.act && x.tool?.tool ? html`${said(app, 'talk-open')}${button('跟她聊', 'talk-about', x.tool.tool)}` : ''}`;
}
/** Buttons that only show once the row is open. */
const rest = (app, x) => html`${x.stop && (x.wait || x.tone === 'ask') ? button('停止', 'stop', x.key) : ''}${(!x.open || x.ready) && x.retry ? button(x.job.state === 'failed' ? '重试' : '重新执行', 'retry', x.key) : ''}${!x.open && list(x.patches).some(p => redo(app, p)) ? button('测试并安装', 'redo', x.key) : ''}`;

/** timed: under a day's heading only the hour is worth repeating. */
export function work(app, x, timed) {
  const open = !!app.ui.work?.has(x.key), j = x.job, running = j?.state === 'running', said1 = j && running ? steps(app, j).filter(thought).at(-1) : null;
  const state = running && j.step ? `进行中，第 ${j.step} 步` : x.label, line = open && j?.summary === x.line ? '' : plain(x.line), more = open ? rest(app, x) : '';
  return html`<article class="work ${x.tone || ''}" data-key="${x.key}">
    <div class="work-top"><button type="button" class="work-head" data-do="work" data-arg="${x.key}" aria-expanded="${String(open)}">
        <span class="work-mark">${mark(x)}</span><span class="main"><b>${x.title}</b><small>${state ? html`<em>${state}</em>` : ''}${line ? html`<span>${line}</span>` : ''}</small></span><time>${timed && x.at ? clock(x.at, app.zone) : when(x.at, app.now, app.zone)}</time></button>${first(app, x)}</div>
    ${said1 && !open ? html`<p class="work-now" data-key="now">${thought(said1)}</p>` : ''}
    ${said(app, x.key)}
    ${open ? html`<div class="work-body">${body(app, x)}${String(more) ? html`<div class="work-acts">${more}</div>` : ''}</div>` : ''}
  </article>`;
}
