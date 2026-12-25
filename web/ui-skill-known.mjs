// What she can do: every tool she made, on or off, with older versions one tap away.
import {html, attr, when} from './ui-dom.mjs';
import {button, empty, group, link, said, search, tech, text, waiting} from './ui-kit.mjs';
import {icon} from './ui-icons.mjs';
import {list, stopped, time} from './ui-skill-logic.mjs';
import {forge, reach, touches, ws} from './ui-skill-work.mjs';

const latest = t => Math.max(0, ...list(t.history).map(h => h.version));
const version = v => `第 ${v} 版`;

/** Both kinds of tools as one list. id is stable, so an open sheet keeps following the same tool. */
export function abilities(app) {
  const w = app.ws || {}, f = app.S.forge || {}, all = list(f.tools), rows = [];
  for (const t of list(w.tools)) {
    const last = list(t.history).at(-1);
    rows.push({id: `tool-${t.name}`, kind: 'tool', name: t.name, title: t.title || t.name, about: t.description || '', on: !!t.active && !t.error, at: time(last?.at), t,
      off: t.error ? '出现故障，暂不可用' : t.active ? '' : latest(t) ? '已停用' : '尚未完成'});
  }
  for (const t of all) {
    if (t.candidate) continue;
    const next = all.find(x => x.candidate && x.key === t.key), gated = t.route?.access === 'gated';
    rows.push({id: 'forge-' + (t.key || t.id), kind: 'forge', title: t.title || t.key, about: t.spec || t.description || '', on: !gated || t.route.granted, at: time(t.time), t, next, off: gated && !t.route.granted ? '等待授权' : ''});
  }
  // The first version of something waits for an answer and has nothing older behind it.
  for (const t of all) if (t.candidate && !all.some(x => !x.candidate && x.key === t.key)) rows.push({id: 'forge-' + (t.key || t.id), kind: 'forge', title: t.title || t.key, about: t.spec || '', on: false, at: time(t.time), t, next: t, off: '等待授权'});
  return rows.sort((a, b) => b.at - a.at || (a.title < b.title ? -1 : 1));
}

function line(app, x) {
  const can = x.kind !== 'forge' && (x.t.active || latest(x.t)), next = x.next && x.next !== x.t ? '有新版本待批准' : '';
  const facts = x.off || next || [x.at ? `${when(x.at, app.now, app.zone)}完成`.replace(/(\d)完/, '$1 完') : '', x.t.calls ? `已使用 ${x.t.calls} 次` : ''].filter(Boolean).join('，');
  return html`<div class="ability ${x.on ? '' : 'resting'}" data-key="${x.id}"><button type="button" class="ability-open" data-do="ability" data-arg="${x.id}"><b>${x.title}</b><span>${x.about}</span><small class="${x.off && x.off !== '已停用' && x.off !== '尚未完成' || next ? 'warn' : ''}">${facts}</small></button>
    ${said(app, x.id)}${can ? html`<input class="switch" type="checkbox" role="switch" data-change="ability-switch" data-arg="${x.id}" aria-label="启用“${x.title}”"${attr('checked', x.t.active)}>` : ''}</div>`;
}

const shelf = (title, tiles, key) => html`<section class="group" data-key="${key}"><header><h2>${title}</h2><small>${tiles.length} 项</small></header><div class="shelf">${tiles}</div></section>`;

export function known(app) {
  const all = abilities(app), q = (app.ui.q || '').trim().toLowerCase(), hit = all.filter(x => !q || (x.title + x.about).toLowerCase().includes(q));
  const using = hit.filter(x => x.on), resting = hit.filter(x => !x.on), why = stopped(app), qq = (app.ws?.qq || app.S.forge?.qq)?.catalog;
  if (!app.ws && !app.wsError) return waiting();
  return html`${all.length > 5 || q ? search('搜索工具', 'find', app.ui.q || '') : ''}
    ${why ? html`<p class="halt">${icon('warn')}<span>${why}</span><a href="${why.includes('自动学习') ? '#her/memory' : why.includes('制作和使用工具') ? '#skills/active' : app.S.paused && why.startsWith('发言已暂停') ? '#home' : '#skills/grants'}">前往查看</a></p>` : ''}
    ${app.wsError ? html`<p class="halt">${icon('warn')}<span>部分内容无法载入：${app.wsError}</span>${text('重试', 'ws-again')}</p>` : ''}
    ${using.length ? shelf('自制工具', using.map(x => line(app, x)), 'using') : ''}
    ${resting.length ? shelf('未启用', resting.map(x => line(app, x)), 'resting') : ''}
    ${hit.length ? '' : q ? empty('没有结果', `没有与“${app.ui.q.trim()}”匹配的工具。`) : empty('暂无自制工具', '告诉她你想要什么，做好的工具会显示在这里。', html`<a class="btn" href="#skills/chat">跟她聊</a>`)}
    ${!q && qq && (qq.free || qq.grant) ? group('', link('skills/grants', 'QQ 操作', `${qq.free + qq.grant} 种`, {sub: `${qq.free} 种可直接执行，${qq.grant} 种需要批准`}), {key: 'qq'}) : ''}`;
}

const find = (app, id) => abilities(app).find(x => x.id === id);

/** Older versions of a workshop tool, newest first. */
const versions = (app, x) => html`<div class="versions">${[...list(x.t.history)].reverse().map(h => html`<div class="row" data-key="v${h.version}"><span class="main">${version(h.version)}<small>${when(time(h.at), app.now, app.zone)}</small></span>${h.active && x.t.active ? html`<span class="value">使用中</span>` : button('使用此版本', 'version', `${x.id}|${h.version}`, {disabled: app.note(x.id).busy})}</div>`)}</div>`;

function made(app, x) {
  const code = app.ui['code-' + x.t.path];
  return html`${x.t.dirty ? html`<p class="sub">正在更新。完成前仍使用当前版本。</p>` : ''}
    ${list(x.t.history).length ? versions(app, x) : html`<p class="sub">暂无可用版本。</p>`}
    ${tech([['名称', x.name], ['文件', x.t.path], ['错误', x.t.error], ['参数', list(x.t.params).map(p => p.name || p).join('、')]], x.t.path ? code === undefined ? html`${text('查看代码', 'code', x.t.path)}${said(app, 'code')}` : html`<pre>${code}</pre>` : '')}`;
}
function built(app, x) {
  const t = x.t, r = t.route || {}, on = app.S.forge?.enabled, granted = r.granted && r.access === 'gated', fresh = x.next === t, busy = app.note(x.id).busy, out = app.ui['try-' + x.id];
  const facts = [['适用范围', reach(t)], ['访问内容', touches(t)], ['使用次数', t.calls ? `${t.calls} 次` : ''], ['当前版本', t.version ? version(t.version) : '']];
  return html`<dl class="facts">${facts.filter(([, v]) => v).map(([k, v]) => html`<dt>${k}</dt><dd>${v}</dd>`)}</dl>
    ${t.kind === 'text' && on && !fresh ? html`<form class="try" data-submit="try" data-arg="${x.id}"><input class="input" name="text" maxlength="1024" placeholder="输入测试文本" aria-label="输入测试文本" autocomplete="off"><button class="btn">测试</button></form>${said(app, 'try')}${out === undefined ? '' : html`<p class="try-out">${out || '没有输出。'}</p>`}` : ''}
    ${x.next && !fresh ? html`<p class="sub">${version(x.next.version)}已完成，批准后启用。</p>` : ''}
    ${fresh ? '' : html`<p class="sub">${granted ? '撤销权限即可停用，再次使用时会请求批准。' : t.previous ? '此工具无法暂停，但可恢复到上一版本。' : '此工具无法暂停，只能移除。'}</p>`}
    <div class="work-acts">${said(app, x.id)}${granted ? button('撤销权限', 'forge-revoke', x.id, {disabled: busy}) : ''}${x.next ? button('放弃新版本', 'forge-back', x.id, {disabled: busy}) : button(t.previous ? `恢复到${version(t.previous)}` : '移除', 'forge-back', x.id, {cls: t.previous ? '' : 'bad', disabled: busy})}</div>
    ${tech([['名称', t.key], ['类型', t.kind], ['动作', t.action], ['说明', t.note], ['权限说明', r.notice], ['已通过检查', t.passed]])}`;
}
export const openAbility = (app, id) => app.open(() => {
  const x = find(app, id);
  return x ? html`<h2>${x.title}</h2><p class="lead">${x.about || '暂无说明。'}</p>${x.kind === 'forge' ? '' : said(app, x.id)}${x.kind === 'forge' ? built(app, x) : made(app, x)}<div class="foot">${x.kind === 'tool' ? html`${said(app, 'talk-open')}${button('跟她聊', 'talk-about', x.name)}` : ''}<button type="button" class="btn" data-do="sheet-no">关闭</button></div>`
    : html`<h2>找不到此工具</h2><p class="lead">可能已被替换或停用。</p><div class="foot"><button type="button" class="btn" data-do="sheet-no">关闭</button></div>`;
}, {size: 'wide'});

const revert = (app, x, v, done) => ws(app, x.id, 'ws-revert', {kind: x.kind, name: x.name, version: v}, done);
export const knownActions = {
  find(app, el) { app.ui.q = el.value; app.draw(); },
  ability: (app, el) => openAbility(app, el.dataset.arg),
  async 'ability-switch'(app, el) {
    const x = find(app, el.dataset.arg), on = el.checked;
    if (!x) return app.draw();
    if (!on && !await app.confirm({title: `要停用“${x.title}”吗？`, text: '将在所有群聊和私聊中停用。可随时重新启用。', yes: '停用', bad: true})) return app.draw();
    return revert(app, x, on ? latest(x.t) : 0, on ? `已启用${version(latest(x.t))}` : '已停用');
  },
  async version(app, el) {
    const [id, v] = el.dataset.arg.split('|'), x = find(app, id);
    if (x && await app.confirm({title: `要使用${version(v)}吗？`, text: `“${x.title}”将立即在所有群聊中使用此版本。可随时切换回当前版本。`, yes: '使用'})) return revert(app, x, Number(v), '已切换');
  },
  code: (app, el) => app.run('code', async () => { const out = await app.api('ws-file', {path: el.dataset.arg}); app.ui['code-' + el.dataset.arg] = out.text + (out.clipped ? '\n（内容过长，仅显示部分）' : ''); }),
  try: (app, form) => app.run('try', async () => {
    const x = find(app, form.dataset.arg), words = form.querySelector('input').value;
    if (!words.trim()) throw Error('请输入文本。');
    app.ui['try-' + x.id] = String((await app.api('forge-run', {key: x.t.key, version: x.t.version, text: words})).output ?? '');
  }),
  async 'forge-back'(app, el) {
    const x = find(app, el.dataset.arg);
    if (!x) return;
    const t = x.next || x.t, drop = !!x.next, last = !drop && !t.previous;
    const ok = await app.confirm(drop ? {title: '要放弃新版本吗？', text: `“${x.title}”的新版本将被删除${x.next === x.t ? '。' : '，并继续使用当前版本。'}`, yes: '放弃', bad: true}
      : last ? {title: `要移除“${x.title}”吗？`, text: '此工具没有更早的版本。移除后无法恢复，需要重新制作。', yes: '移除', bad: true}
        : {title: `要恢复到${version(t.previous)}吗？`, text: `所有使用“${x.title}”的位置都将更改。当前版本将无法恢复。`, yes: '恢复', bad: true});
    if (ok && last) app.close(); // Nothing of it is left to look at.
    if (ok) return forge(app, x.id, 'forge-revert', {key: t.key, version: t.version}, drop ? '已放弃' : last ? '已移除' : '已恢复');
  },
  'forge-revoke': (app, el) => revokeTool(app, find(app, el.dataset.arg)),
};
/** Take back what a tool of hers was allowed to do. Asked for in the sheet and on the permissions page. */
export async function revokeTool(app, x) {
  if (!x) return;
  const t = x.t, ok = await app.confirm({title: '要撤销此权限吗？', text: `“${x.title}”将停用，再次使用需要重新批准。`, yes: '撤销', bad: true});
  if (ok) return forge(app, x.id, 'forge-grant', {action: t.action, enabled: false, ...(t.kind === 'adapter' ? {} : {parent: t.id})}, '已撤销');
}
