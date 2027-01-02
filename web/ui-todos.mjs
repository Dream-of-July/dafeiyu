// Everything that waits for the owner: permissions, updates to herself, repairs she gave up on, messages that did not go out.
import {html, attr, when} from './ui-dom.mjs';
import {button, fold, tech, said, text} from './ui-kit.mjs';
import {why} from './ui-status.mjs';
import {short, titleOf} from './ui-skill-logic.mjs';

const SCOPE = {$group: '本群', $actor: '当时的发言者', $self: '她自己', $message: '当时那条消息', $album: '当时的相册', $folder: '当时的文件夹', $reaction: '当时的表情回应', $face: '当时的表情', $post: '当时的动态', $voice: '当时的音色'};
// The key changes with the content, so an answer can only reach the version that was on screen.
const stamp = value => { let h = 5381; for (const c of JSON.stringify(value)) h = (h * 33 ^ c.codePointAt(0)) >>> 0; return h.toString(36); };
const complete = r => ['id', 'action', 'title', 'scope', 'notice'].every(k => typeof r[k] === 'string' && r[k].trim()) && typeof r.write === 'boolean' && r.params && typeof r.params === 'object' && !Array.isArray(r.params);
const done = new WeakMap(); // An answer counts once, even when the next read still shows the old request.
const answered = app => done.get(app) || done.set(app, new Set()).get(app);
const targets = tool => tool?.kind === 'protocol' && tool.route?.once === true ? (tool.route.targets || []).filter(t => t?.label && t.token) : [];

function permissions(app) {
  const S = app.S, qq = S.forge?.qq || app.ws?.qq;
  const asked = qq?.requests || [], twice = r => asked.filter(x => x.id === r.id).length > 1;
  return asked.filter(r => r.until > app.now).map(r => {
    const room = S.rooms.find(x => x.room === String(r.scope_id));
    const held = (app.ws?.jobs || []).filter(j => j.state === 'waiting_grant' && j.grant_action === r.action); // These go on by themselves the moment she may.
    const params = Object.entries(r.params || {}).map(([k, v]) => [k, (Object.hasOwn(SCOPE, v) && SCOPE[v]) || (typeof v === 'string' ? v : JSON.stringify(v))]);
    return {key: 'qq-' + stamp(r), at: r.at, title: `请求权限：${r.title}`, where: r.scope_id === 'all' ? '所有群聊和私聊' : room?.alias || r.scope,
      text: r.notice, yes: '始终允许', no: '拒绝', ready: complete(r) && !twice(r), widen: r.scope_id !== 'all',
      warn: (r.write ? '将更改 QQ 上的内容，其他人可以看到，且可能无法撤销。' : '仅读取信息，不会更改内容。') + `批准后持续有效，${held.length > 1 ? `${held.length} 项等待中的任务将立即继续。` : held.length ? `等待中的“${short(held[0].goal).split('，')[0].slice(0, 24)}”将立即继续。` : '但不会自动重新执行之前的操作。'}`,
      detail: [['动作', r.action], ['范围', r.scope], ...(params.length ? params : [['参数', '无其他参数']])],
      run: allow => {
        const body = {allow, ...(allow && app.ui['wide-qq-' + stamp(r)] ? {scope: 'all'} : {})};
        // Without the small-tools part the workshop keeps the permissions itself.
        return S.forge?.qq ? ['forge-qq-confirm', {id: r.id, ...body}] : ['ws-grant', {request_id: r.id, ...body}];
      }};
  });
}
function tools(app) {
  const forge = app.S.forge || {};
  return (forge.extension?.pending || []).map(item => {
    const tool = forge.tools?.find(t => t.action === item.action && (item.id ? t.id === item.id : t.kind === 'adapter')), route = tool?.route || {};
    const list = targets(tool), child = ['driver', 'protocol', 'reader'].includes(tool?.kind), once = tool?.kind === 'protocol' && route.once === true;
    const ready = !!(tool && forge.enabled && item.action && route.notice && route.scope && route.access === 'gated' && route.compiled && !route.granted && route.receipt && (tool.kind === 'adapter' || child && tool.id && (!once || list.length)));
    return {key: 'tool-' + stamp([item, tool]), at: tool?.time, title: `新工具待批准：${tool?.title || item.title || item.action}`, where: route.scope || item.scope, text: route.notice || item.notice,
      yes: once ? '允许一次' : '允许', no: tool?.candidate ? '放弃此版本' : '', ready,
      sure: {title: '要放弃新版本吗？', text: '新版本将被删除，并继续使用当前版本。', yes: '放弃', bad: true}, targets: list,
      warn: [once ? '仅可在选中的群聊中使用一次，10 分钟内有效。' : '仅在此范围内生效。', tool?.candidate ? '将替换当前版本。' : '', tool?.kind === 'reader' ? '将向该网站发送公开链接。' : ''].join(''),
      detail: [['动作', item.action], ['版本', tool?.version]],
      run: (allow, box) => {
        if (!allow) return ['forge-revert', {key: tool.key, version: tool.version}];
        const pick = box.querySelector('[data-target]'), target = list.length ? list[Number(pick?.value || (list.length === 1 ? 0 : -1))] : null;
        if (once && !target) throw Error('请选择群聊。');
        return ['forge-grant', {action: item.action, enabled: true, receipt: route.receipt, ...(child ? {parent: tool.id} : {}), ...(target ? {target: target.token} : {})}];
      }};
  });
}
function updates(app) {
  const u = app.ws?.updates;
  if (!u?.available) return [];
  // One that passed its tests is checked and installed without a question.
  return (u.pending || []).filter(x => x.state !== 'ready' && !x.busy && !u.patches?.find(p => p.id === x.id)?.busy).map(x => {
    const full = u.patches?.find(p => p.id === x.id);
    return {key: 'patch-' + stamp([x.id, x.state, x.files, x.diff, x.digest]), id: x.id, at: x.at || full?.at || full?.created_at, title: '请求更新自身代码', where: '', about: 'patch:' + x.id,
      text: x.reason || full?.reason || '未说明原因', yes: '批准并测试', mac: app.phone, no: '拒绝', ready: true,
      warn: '通过测试和检查后将自动安装，并在空闲时重新启动。',
      detail: (x.files || []).map(f => [f.path, `+${f.added} −${f.removed}${f.protected ? '，受保护的文件' : ''}`]), diff: x.diff ? {diff: x.diff} : app.ui['diff-' + x.id],
      run: allow => ['ws-update-approve', {patch_id: x.id, allow, ...(allow && x.digest && {digest: x.digest})}]};
  });
}
function repairs(app) {
  return (app.ws?.needs_human || []).filter(r => r.signature).map(r => {
    const hook = String(r.tool).startsWith('hook:'), name = hook ? r.tool.slice(5) : r.tool, live = (app.ws[hook ? 'hooks' : 'tools'] || []).some(t => t.name === name && t.active);
    return {key: 'fix-' + stamp(r), at: r.updated_at, title: `“${titleOf(app, r.tool)}”修不好`, where: '', text: r.needs_human || r.error || '试了几次都没有成功。',
      yes: '再试一次', no: live ? '停用' : '不修了', about: r.tool, ready: true, detail: [['错误', r.last_error || r.error], ['尝试', r.attempts ? r.attempts + ' 次' : '']],
      run: again => ['ws-repair', {signature: r.signature, op: again ? 'retry' : 'resolve'}], first: again => again || !live ? null : ['ws-revert', {kind: hook ? 'hook' : 'tool', name, version: 0}]};
  });
}
function unsent(app) {
  const S = app.S, seen = new Set(), out = [];
  for (const d of [...(S.recent || []), ...(S.current?.deliveries || []).map(d => ({...d, room: S.current.room}))].sort((a, b) => b.ts - a.ts)) {
    if (seen.has(d.room) || !['sent', 'failed'].includes(d.status)) continue;
    seen.add(d.room);
    if (d.status !== 'failed' || d.ts <= S.now - 86400) continue;
    const room = S.rooms.find(r => r.room === d.room);
    if (room) out.push({key: 'lost-' + stamp([d.room, d.ts]), at: d.ts, title: '一条消息发送失败', where: room.alias, text: `${why(d.reason)}。不会自动重新发送。`, yes: '好', no: '', ready: true, detail: [['原因代码', d.reason]], run: () => ['failures-seen', {room: d.room}]});
  }
  return out;
}

export function todos(app) {
  if (!app.S || app.setup?.step) return []; // First things first.
  const workshop = !app.S.unavailable?.includes('工具工坊');
  const pending = app.S.unavailable?.includes('自我更新') ? [] : updates(app);
  return [...permissions(app), ...(workshop ? tools(app) : []), ...pending,
    ...(workshop ? repairs(app) : []), ...unsent(app)].filter(t => !answered(app).has(t.key));
}

/** What an update changes, all of it: the owner says yes to every line. Drawn once, because it can be long. */
export const changes = (app, id, found = app.ui['diff-' + id]) => found ? html`<pre class="diff" data-hold="${id}">${found.diff.split('\n').map(l => html`<span class="${l[0] === '+' ? 'add' : l[0] === '-' ? 'del' : ''}">${l}\n</span>`)}${found.clipped ? '内容过长，仅显示部分。' : ''}</pre>`
  : html`${text('查看更改', 'diff', id, {disabled: app.note('diff-' + id).busy})}${said(app, 'diff-' + id)}`;
export const readChanges = (app, el) => app.run('diff-' + el.dataset.arg, async () => {
  const {diff, clipped} = await app.api('ws-patch', {id: el.dataset.arg});
  app.ui['diff-' + el.dataset.arg] = {diff: diff || '没有更改内容', clipped};
});

const where = (app, t) => [t.where, when(t.at, app.now, app.zone)].filter(Boolean).join('，');
/** Everything there is to know before an answer, as it stands in a conversation. */
export const todoList = app => todos(app).map(t => card(app, t));
/** One line each on the home page. Nothing can be answered before it was opened. */
export const todoRows = app => todos(app).map(t => fold(t.title, card(app, t, true), {key: 'open-' + t.key, sub: where(app, t)}));
function card(app, t, opened) {
  const busy = app.note(t.key).busy, choosing = t.targets?.length > 1, picked = app.ui['pick-' + t.key] ?? '-1';
  return html`<article class="todo" data-key="${t.key}">
    <div class="todo-main">${opened ? '' : html`<h3>${t.title}</h3><p class="where">${where(app, t)}</p>`}<p>${t.text}</p>${t.warn ? html`<p class="sub">${t.warn}</p>` : ''}
      ${t.widen ? html`<label class="todo-wide"><input type="checkbox" class="check" data-change="todo-wide" data-arg="${t.key}"${attr('checked', app.ui['wide-' + t.key])}${attr('disabled', busy)}> 在所有群聊和私聊中允许</label>` : ''}
      ${choosing ? html`<select class="pick" data-target data-change="todo-pick" data-arg="${t.key}" aria-label="选择群聊"${attr('disabled', busy)}><option value="-1">选择群聊</option>${t.targets.map((g, i) => html`<option value="${i}"${attr('selected', picked === String(i))}>${g.label}</option>`)}</select>` : ''}
      ${tech(t.detail, t.id ? changes(app, t.id, t.diff) : '')}
    </div>
    <div class="todo-acts">${said(app, t.key)}${t.about ? button('跟她聊', 'talk-about', t.about, {disabled: busy}) : ''}${t.no ? button(t.no, 'todo-no', t.key, {disabled: busy}) : ''}${t.mac ? html`<span class="sub">请在电脑上批准</span>` : button(t.yes, 'todo-yes', t.key, {cls: t.key.startsWith('lost') ? '' : 'go', disabled: !t.ready || choosing && picked === '-1', busy})}</div>
    ${t.ready ? '' : html`<p class="sub">请求信息不完整，无法批准。</p>`}
  </article>`;
}

todos.pick = (app, el) => { app.ui['pick-' + el.dataset.arg] = el.value; app.draw(); };
todos.wide = (app, el) => { app.ui['wide-' + el.dataset.arg] = el.checked; app.draw(); };
todos.answer = async (app, el, allow) => {
  const item = todos(app).find(t => t.key === el.dataset.arg), box = el.closest('.todo');
  if (item?.sure && !allow && !await app.confirm(item.sure)) return;
  return app.run(el.dataset.arg, async () => {
    if (!item || answered(app).has(item.key)) throw Error('请求内容已更改，请重新查看。');
    if (allow && !item.ready) throw Error('请求信息不完整，无法批准。');
    const before = item.first?.(allow);
    if (before) await app.api(...before); // Off first: a repair that is only closed would leave the broken one running.
    const [route, body] = item.run(allow, box);
    const out = await app.api(route, route.startsWith('ws-') ? body : {room: app.room, ...body});
    if (/^(qq|tool)-/.test(item.key)) answered(app).add(item.key);
    if (route.startsWith('ws-')) app.ws = {...app.ws, ...out};
    await Promise.all([app.refresh(), app.workshop()]);
  }, allow ? '已完成' : '已拒绝');
};
