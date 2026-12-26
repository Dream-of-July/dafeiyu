// What she can do: everything she made, on or off, with the version before one tap away.
import {html, attr, when} from './ui-dom.mjs';
import {button, empty, group, said, search, tech, text, waiting} from './ui-kit.mjs';
import {icon} from './ui-icons.mjs';
import {list, stopped, time} from './ui-skill-logic.mjs';
import {abilities, before, latest} from './ui-skill-list.mjs';
import {forge, reach, touches, ws} from './ui-skill-work.mjs';
import {doing} from './ui-skill-jobs.mjs';

const version = v => `第 ${v} 版`;

const feedback = (app, x) => x.t.paused && app.note(x.id).done ? '' : said(app, x.id);
function line(app, x) {
  const can = x.kind !== 'forge' && (x.t.active || latest(x.t)), next = x.next && x.next !== x.t ? '有新版本等你批准' : '';
  const [bad, tone] = x.bad || [], facts = bad || x.off || next || (x.at ? `${when(x.at, app.now, app.zone)}完成`.replace(/(\d)完/, '$1 完') : '');
  return html`<div class="ability ${x.on ? '' : 'resting'}" data-key="${x.id}"><button type="button" class="ability-open" data-do="ability" data-arg="${x.id}"><b>${x.title}</b><span>${x.about}</span><small class="${tone || (x.off && x.off !== '已停用' && x.off !== '还没做好' || next ? 'warn' : '')}">${facts}</small></button>
    ${feedback(app, x)}${can ? html`<input class="switch" type="checkbox" role="switch" data-change="ability-switch" data-arg="${x.id}" aria-label="启用“${x.title}”"${attr('checked', x.t.active && !x.t.paused)}>` : ''}</div>`;
}
const shelf = (title, tiles, key) => html`<section class="group" data-key="${key}"><header><h2>${title}</h2><small>${tiles.length} 项</small></header><div class="shelf">${tiles}</div></section>`;

export function known(app) {
  const all = abilities(app), q = (app.ui.q || '').trim().toLowerCase(), hit = all.filter(x => !q || (x.title + x.about).toLowerCase().includes(q));
  const using = hit.filter(x => x.on), resting = hit.filter(x => !x.on), why = stopped(app);
  if (!app.ws && !app.wsError) return waiting();
  return html`${why ? html`<p class="halt">${icon('warn')}<span>${why}</span><a href="${why.includes('自动学习') ? '#her/memory' : why.startsWith('全部能力') ? '#skills/more' : '#home'}">前往查看</a></p>` : ''}
    ${app.wsError ? html`<p class="halt">${icon('warn')}<span>部分内容无法载入：${app.wsError}</span>${text('重试', 'ws-again')}</p>` : ''}
    ${doing(app)}
    ${all.length > 5 || q ? search('搜索她会的', 'find', app.ui.q || '') : ''}
    ${using.length ? shelf('正在使用', using.map(x => line(app, x)), 'using') : ''}
    ${resting.length ? shelf('未启用', resting.map(x => line(app, x)), 'resting') : ''}
    ${hit.length ? '' : q ? empty('没有结果', `没有与“${app.ui.q.trim()}”匹配的能力。`) : empty('还没有做过新能力', '告诉她你想要什么，做好后会显示在这里。', html`<a class="btn" href="#skills/chat">跟她聊</a>`)}`;
}

const find = (app, id) => abilities(app).find(x => x.id === id);

/** Every version of a workshop tool, newest first. */
const versions = (app, x) => html`<div class="versions">${[...list(x.t.history)].reverse().map(h => html`<div class="row" data-key="v${h.version}"><span class="main">${version(h.version)}<small>${when(time(h.at), app.now, app.zone)}</small></span>${h.active && x.t.active ? html`<span class="value">${h.paused || x.t.paused ? '已暂停' : '使用中'}</span>` : button('使用此版本', 'version', `${x.id}|${h.version}`, {disabled: app.note(x.id).busy})}</div>`)}</div>`;

function made(app, x) {
  const {t} = x, code = app.ui['code-' + t.path], old = t.active ? before(t) : 0;
  return html`${t.paused ? html`<p class="sub">重新发布新版本后即可恢复。</p>` : x.bad ? html`<p class="sub">${x.bad[0]}。</p>` : t.dirty && t.active ? html`<p class="sub">正在更新。完成前仍使用当前版本。</p>` : ''}
    ${old ? html`<div class="work-acts">${button('换回上一版', 'version', `${x.id}|${old}`, {disabled: app.note(x.id).busy})}</div>` : ''}
    ${tech([['名称', x.name], ['文件', t.path], ['错误', t.error], ['参数', list(t.params).map(p => p.name || p).join('、')]], html`${list(t.history).length ? versions(app, x) : ''}${t.path ? code === undefined ? html`${text('查看代码', 'code', t.path)}${said(app, 'code')}` : html`<pre>${code}</pre>` : ''}`)}`;
}
function built(app, x) {
  const t = x.t, r = t.route || {}, granted = r.granted && r.access === 'gated', fresh = x.next === t, busy = app.note(x.id).busy;
  const facts = [['适用范围', reach(t)], ['访问内容', touches(t)]];
  return html`<dl class="facts">${facts.filter(([, v]) => v).map(([k, v]) => html`<dt>${k}</dt><dd>${v}</dd>`)}</dl>
    ${x.next && !fresh ? html`<p class="sub">新版本已完成，批准后启用。</p>` : ''}
    ${fresh ? '' : html`<p class="sub">${granted ? '撤销权限即可停用，再次使用时会请求批准。' : t.previous ? '此工具无法单独停用，但可以换回上一版。' : '此工具无法单独停用，只能移除。'}</p>`}
    <div class="work-acts">${said(app, x.id)}${granted ? button('撤销权限', 'forge-revoke', x.id, {disabled: busy}) : ''}${x.next ? button('放弃新版本', 'forge-back', x.id, {disabled: busy}) : button(t.previous ? '换回上一版' : '移除', 'forge-back', x.id, {cls: t.previous ? '' : 'bad', disabled: busy})}</div>
    ${tech([['名称', t.key], ['类型', t.kind], ['动作', t.action], ['版本', t.version], ['说明', t.note], ['权限说明', r.notice], ['已通过检查', t.passed]])}`;
}
export const openAbility = (app, id) => app.open(() => {
  const x = find(app, id), close = html`<button type="button" class="btn" data-do="sheet-no">关闭</button>`;
  return x ? html`<h2>${x.title}</h2><p class="lead">${x.about || '暂无说明。'}</p>${x.kind === 'forge' ? built(app, x) : html`${feedback(app, x)}${made(app, x)}`}<div class="foot">${x.kind === 'forge' ? button('跟她聊', 'talk-remake', x.id) : html`${said(app, 'talk-open')}${button('跟她聊', 'talk-about', x.key)}`}${close}</div>`
    : html`<h2>找不到这项能力</h2><p class="lead">可能已被替换或移除。</p><div class="foot">${close}</div>`;
}, {size: 'wide'});

export const knownActions = {
  find(app, el) { app.ui.q = el.value; app.draw(); },
  ability: (app, el) => openAbility(app, el.dataset.arg),
  async 'ability-switch'(app, el) {
    const x = find(app, el.dataset.arg), on = el.checked;
    if (!x) return app.draw();
    if (on && x.t.paused && x.t.active) { app.draw(); return openAbility(app, x.id); }
    if (on) return ws(app, x.id, 'ws-enable', {kind: x.kind, name: x.name}, '已启用');
    if (!await app.confirm({title: `要停用“${x.title}”吗？`, text: '将在所有群聊和私聊中停用。重新启用时会恢复现在这一版。', yes: '停用', bad: true})) return app.draw();
    return ws(app, x.id, 'ws-revert', {kind: x.kind, name: x.name, version: 0}, '已停用');
  },
  async version(app, el) {
    const [id, v] = el.dataset.arg.split('|'), x = find(app, id);
    if (x && await app.confirm({title: `要换到${version(v)}吗？`, text: `“${x.title}”将立即在所有聊天中使用这一版。之后仍可换回来。`, yes: '换到这一版'})) return ws(app, x.id, 'ws-revert', {kind: x.kind, name: x.name, version: Number(v)}, '已切换');
  },
  /** The older small tools cannot be changed in place, so she makes them again as an ability that has a switch. */
  'talk-remake'(app, el) {
    const x = find(app, el.dataset.arg);
    if (!x) return;
    const had = (app.drafts[''] || '').trim(), words = `请把旧工具“${x.title}”照原样重做成新能力。${x.about ? `它的作用：${x.about.trim()}` : ''}\n想改的地方：`;
    app.drafts[''] = had && had !== words.trim() ? `${had}\n\n${words}` : words;
    app.about = null;
    app.close();
    app.go('skills/chat');
  },
  code: (app, el) => app.run('code', async () => { const out = await app.api('ws-file', {path: el.dataset.arg}); app.ui['code-' + el.dataset.arg] = out.text + (out.clipped ? '\n（内容过长，仅显示部分）' : ''); }),
  async 'forge-back'(app, el) {
    const x = find(app, el.dataset.arg);
    if (!x) return;
    const t = x.next || x.t, drop = !!x.next, last = !drop && !t.previous;
    const ok = await app.confirm(drop ? {title: '要放弃新版本吗？', text: `“${x.title}”的新版本将被删除${x.next === x.t ? '。' : '，并继续使用当前版本。'}`, yes: '放弃', bad: true}
      : last ? {title: `要移除“${x.title}”吗？`, text: '此工具没有更早的版本。移除后无法恢复，需要重新制作。', yes: '移除', bad: true}
        : {title: '要换回上一版吗？', text: `所有使用“${x.title}”的位置都将更改。当前版本将无法恢复。`, yes: '换回', bad: true});
    if (ok && last) app.close(); // Nothing of it is left to look at.
    if (ok) return forge(app, x.id, 'forge-revert', {key: t.key, version: t.version}, drop ? '已放弃' : last ? '已移除' : '已换回');
  },
  'forge-revoke': (app, el) => revokeTool(app, find(app, el.dataset.arg)),
};
/** Take back what a tool of hers was allowed to do. Asked for in the sheet and among the permissions. */
export async function revokeTool(app, x) {
  if (!x) return;
  const t = x.t, ok = await app.confirm({title: '要撤销此权限吗？', text: `“${x.title}”将停用，再次使用需要重新批准。`, yes: '撤销', bad: true});
  if (ok) return forge(app, x.id, 'forge-grant', {action: t.action, enabled: false, ...(t.kind === 'adapter' ? {} : {parent: t.id})}, '已撤销');
}
