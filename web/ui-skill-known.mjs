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
  for (const [kind, tools] of [['tool', w.tools], ['hook', app.mate ? [] : w.hooks]]) for (const t of list(tools)) {
    const last = list(t.history).at(-1);
    rows.push({id: `${kind}-${t.name}`, kind, name: t.name, title: t.title || t.name, about: t.description || (kind === 'hook' ? '每次说话前后自己跑一遍' : ''), on: !!t.active && !t.error, at: time(last?.at), t,
      off: t.error ? '坏了，现在用不了' : t.active ? '' : latest(t) ? '你关掉了' : '还没做好'});
  }
  for (const t of all) {
    if (t.candidate) continue;
    const next = all.find(x => x.candidate && x.key === t.key), gated = t.route?.access === 'gated';
    rows.push({id: 'forge-' + (t.key || t.id), kind: 'forge', title: t.title || t.key, about: t.spec || t.description || '', on: !gated || t.route.granted, at: time(t.time), t, next, off: gated && !t.route.granted ? '等你给权限' : ''});
  }
  // The first version of something waits for an answer and has nothing older behind it.
  for (const t of all) if (t.candidate && !all.some(x => !x.candidate && x.key === t.key)) rows.push({id: 'forge-' + (t.key || t.id), kind: 'forge', title: t.title || t.key, about: t.spec || '', on: false, at: time(t.time), t, next: t, off: '等你给权限'});
  return rows.sort((a, b) => b.at - a.at || (a.title < b.title ? -1 : 1));
}

function line(app, x) {
  const can = x.kind !== 'forge' && (x.t.active || latest(x.t)), next = x.next && x.next !== x.t ? '有新版本等你同意' : '';
  const facts = x.off || next || [x.at ? `${when(x.at, app.now, app.zone)}做好`.replace(/(\d)做/, '$1 做') : '', x.t.calls ? `用过 ${x.t.calls} 次` : ''].filter(Boolean).join('，');
  return html`<div class="ability ${x.on ? '' : 'resting'}" data-key="${x.id}"><button type="button" class="ability-open" data-do="ability" data-arg="${x.id}"><b>${x.title}</b><span>${x.about}</span><small class="${x.off && x.off !== '你关掉了' && x.off !== '还没做好' || next ? 'warn' : ''}">${facts}</small></button>
    ${said(app, x.id)}${can ? html`<input class="switch" type="checkbox" role="switch" data-change="ability-switch" data-arg="${x.id}" aria-label="用「${x.title}」"${attr('checked', x.t.active)}>` : ''}</div>`;
}

const shelf = (title, tiles, key) => html`<section class="group" data-key="${key}"><header><h2>${title}</h2><small>${tiles.length} 样</small></header><div class="shelf">${tiles}</div></section>`;

export function known(app) {
  const all = abilities(app), q = (app.ui.q || '').trim().toLowerCase(), hit = all.filter(x => !q || (x.title + x.about).toLowerCase().includes(q));
  const using = hit.filter(x => x.on), resting = hit.filter(x => !x.on), why = stopped(app), qq = (app.ws?.qq || app.S.forge?.qq)?.catalog;
  if (!app.ws && !app.wsError) return waiting();
  return html`${all.length > 5 || q ? search('找她会的', 'find', app.ui.q || '') : ''}
    ${why ? html`<p class="halt">${icon('warn')}<span>${why}</span><a href="${why.includes('让她自己学') ? '#her/memory' : why.includes('小工具」关着') ? '#skills' : app.S.paused && why.startsWith('她暂停') ? '#home' : '#skills/grants'}">去看看</a></p>` : ''}
    ${app.wsError ? html`<p class="halt">${icon('warn')}<span>没读全：${app.wsError}</span>${text('再试一次', 'ws-again')}</p>` : ''}
    ${using.length ? shelf('她自己做的', using.map(x => line(app, x)), 'using') : ''}
    ${resting.length ? shelf('现在不用的', resting.map(x => line(app, x)), 'resting') : ''}
    ${hit.length ? '' : q ? empty('没有找到', `她会的里面没有「${app.ui.q.trim()}」。`) : empty('她还没有自己做的工具', '告诉她你想让她会什么，做好的会放在这里。', html`<a class="btn" href="#skills">去教她</a>`)}
    ${!q && qq && (qq.free || qq.grant) ? group('', link('skills/grants', 'QQ 上的动作', `${qq.free + qq.grant} 种`, {sub: `${qq.free} 种能直接做，${qq.grant} 种要先问你`}), {key: 'qq'}) : ''}`;
}

const find = (app, id) => abilities(app).find(x => x.id === id);

/** Older versions of a workshop tool, newest first. */
const versions = (app, x) => html`<div class="versions">${[...list(x.t.history)].reverse().map(h => html`<div class="row" data-key="v${h.version}"><span class="main">${version(h.version)}<small>${when(time(h.at), app.now, app.zone)}</small></span>${h.active && x.t.active ? html`<span class="value">正在用</span>` : button('换成这一版', 'version', `${x.id}|${h.version}`, {disabled: app.note(x.id).busy})}</div>`)}</div>`;

function made(app, x) {
  const code = app.ui['code-' + x.t.path];
  return html`${x.t.dirty ? html`<p class="sub">她正在改它，改好前用的还是现在这一版。</p>` : ''}
    ${list(x.t.history).length ? versions(app, x) : html`<p class="sub">还没有能用的版本。</p>`}
    ${tech([['名字', x.name], ['文件', x.t.path], ['错误', x.t.error], ['参数', list(x.t.params).map(p => p.name || p).join('、')]], x.t.path ? code === undefined ? html`${text('看代码', 'code', x.t.path)}${said(app, 'code')}` : html`<pre>${code}</pre>` : '')}`;
}
function built(app, x) {
  const t = x.t, r = t.route || {}, on = app.S.forge?.enabled, granted = r.granted && r.access === 'gated', fresh = x.next === t, busy = app.note(x.id).busy, out = app.ui['try-' + x.id];
  const facts = [['用在哪', reach(t)], ['会碰什么', touches(t)], ['用过', t.calls ? `${t.calls} 次` : ''], ['现在是', t.version ? version(t.version) : '']];
  return html`<dl class="facts">${facts.filter(([, v]) => v).map(([k, v]) => html`<dt>${k}</dt><dd>${v}</dd>`)}</dl>
    ${t.kind === 'text' && on && !fresh ? html`<form class="try" data-submit="try" data-arg="${x.id}"><input class="input" name="text" maxlength="1024" placeholder="给它一段文字试试" aria-label="给它一段文字试试" autocomplete="off"><button class="btn">试一下</button></form>${said(app, 'try')}${out === undefined ? '' : html`<p class="try-out">${out || '它没有给出内容。'}</p>`}` : ''}
    ${x.next && !fresh ? html`<p class="sub">她做了${version(x.next.version)}，等你同意才会换上。</p>` : ''}
    ${fresh ? '' : html`<p class="sub">${granted ? '想让它停一阵，就收回权限，要用时她会再来问。' : t.previous ? '它不能暂停。不想用现在这一版，可以退回去。' : '它不能暂停，不想要了只能停掉。'}</p>`}
    <div class="work-acts">${said(app, x.id)}${granted ? button('收回权限', 'forge-revoke', x.id, {disabled: busy}) : ''}${x.next ? button('不要这个新版本', 'forge-back', x.id, {disabled: busy}) : button(t.previous ? `退回${version(t.previous)}` : '不要这个了', 'forge-back', x.id, {cls: t.previous ? '' : 'bad', disabled: busy})}</div>
    ${tech([['名字', t.key], ['类型', t.kind], ['动作', t.action], ['说明', t.note], ['权限说明', r.notice], ['通过检查', t.passed]])}`;
}
export const openAbility = (app, id) => app.open(() => {
  const x = find(app, id);
  return x ? html`<h2>${x.title}</h2><p class="lead">${x.about || '她没有写说明。'}</p>${x.kind === 'forge' ? '' : said(app, x.id)}${x.kind === 'forge' ? built(app, x) : made(app, x)}<div class="foot"><button type="button" class="btn" data-do="sheet-no">关上</button></div>`
    : html`<h2>它已经不在了</h2><p class="lead">可能刚被换掉或停用。</p><div class="foot"><button type="button" class="btn" data-do="sheet-no">关上</button></div>`;
}, {size: 'wide'});

const revert = (app, x, v, done) => ws(app, x.id, 'ws-revert', {kind: x.kind, name: x.name, version: v}, done);
export const knownActions = {
  find(app, el) { app.ui.q = el.value; app.draw(); },
  ability: (app, el) => openAbility(app, el.dataset.arg),
  async 'ability-switch'(app, el) {
    const x = find(app, el.dataset.arg), on = el.checked;
    if (!x) return app.draw();
    if (!on && !await app.confirm({title: `不让她用「${x.title}」？`, text: '每个群和私聊里都会停用。做好的版本留着，随时能再打开。', yes: '停用', bad: true})) return app.draw();
    return revert(app, x, on ? latest(x.t) : 0, on ? `用上了${version(latest(x.t))}` : '停用了');
  },
  async version(app, el) {
    const [id, v] = el.dataset.arg.split('|'), x = find(app, id);
    if (x && await app.confirm({title: `换成${version(v)}？`, text: `「${x.title}」会马上换过去，每个群都用这一版。现在的版本留着，还能换回来。`, yes: '换过去'})) return revert(app, x, Number(v), '换好了');
  },
  code: (app, el) => app.run('code', async () => { const out = await app.api('ws-file', {path: el.dataset.arg}); app.ui['code-' + el.dataset.arg] = out.text + (out.clipped ? '\n（后面还有，没有显示）' : ''); }),
  try: (app, form) => app.run('try', async () => {
    const x = find(app, form.dataset.arg), words = form.querySelector('input').value;
    if (!words.trim()) throw Error('先写一段文字。');
    app.ui['try-' + x.id] = String((await app.api('forge-run', {key: x.t.key, version: x.t.version, text: words})).output ?? '');
  }),
  async 'forge-back'(app, el) {
    const x = find(app, el.dataset.arg);
    if (!x) return;
    const t = x.next || x.t, drop = !!x.next, last = !drop && !t.previous;
    const ok = await app.confirm(drop ? {title: '不要这个新版本？', text: `「${x.title}」的新版本会丢掉${x.next === x.t ? '。' : '，她接着用现在这一版。'}`, yes: '丢掉', bad: true}
      : last ? {title: `不要「${x.title}」了？`, text: '它没有更早的版本，停掉以后找不回来，想要得重新教她。', yes: '停掉', bad: true}
        : {title: `退回${version(t.previous)}？`, text: `每个会用到「${x.title}」的地方都会换过去，现在这一版不能再换回来。`, yes: '退回去', bad: true});
    if (ok && last) app.close(); // Nothing of it is left to look at.
    if (ok) return forge(app, x.id, 'forge-revert', {key: t.key, version: t.version}, drop ? '丢掉了' : last ? '停掉了' : '退回去了');
  },
  'forge-revoke': (app, el) => revokeTool(app, find(app, el.dataset.arg)),
};
/** Take back what a tool of hers was allowed to do. Asked for in the sheet and on the permissions page. */
export async function revokeTool(app, x) {
  if (!x) return;
  const t = x.t, ok = await app.confirm({title: '收回这个权限？', text: `「${x.title}」会停下来，她想再用得重新问你。`, yes: '收回', bad: true});
  if (ok) return forge(app, x.id, 'forge-grant', {action: t.action, enabled: false, ...(t.kind === 'adapter' ? {} : {parent: t.id})}, '收回了');
}
