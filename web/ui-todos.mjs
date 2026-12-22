// Everything that waits for the owner: permissions, updates to herself, repairs she gave up on, messages that did not go out.
import {html, attr, when} from './ui-dom.mjs';
import {button, tech, said, text} from './ui-kit.mjs';
import {why} from './ui-status.mjs';
import {short} from './ui-skill-logic.mjs';

const SCOPE = {$group: '本群', $actor: '当时说话的人', $self: '她自己', $message: '当时那条消息', $album: '当时的相册', $folder: '当时的文件夹', $reaction: '当时的表情回应', $face: '当时的表情', $post: '当时的动态', $voice: '当时的音色'};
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
    return {key: 'qq-' + stamp(r), at: r.at, title: `她想${/^[\u4e00-\u9fff]/.test(r.title || '') ? '' : ' '}${r.title}`, where: r.scope_id === 'all' ? '每个群和私聊' : room?.alias || r.scope,
      text: r.notice, yes: '一直允许', no: '不行', ready: complete(r) && !twice(r), widen: r.scope_id !== 'all',
      warn: (r.write ? '会改动 QQ 上的内容，别人看得到，可能撤不回来。' : '只读取信息，不会改动。') + `同意以后一直有效，${held.length > 1 ? `等着它的 ${held.length} 件事会马上接着做。` : held.length ? `等着它的「${short(held[0].goal).split('，')[0].slice(0, 24)}」会马上接着做。` : '但不会马上做刚才那件事。'}`,
      detail: [['动作', r.action], ['范围', r.scope], ...(params.length ? params : [['参数', '没有别的参数']])],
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
    return {key: 'tool-' + stamp([item, tool]), at: tool?.time, title: `新能力要上线：${tool?.title || item.title || item.action}`, where: route.scope || item.scope, text: route.notice || item.notice,
      yes: once ? '允许用一次' : '允许', no: tool?.candidate ? '不要这个版本' : '', ready,
      sure: {title: '不要这个新版本？', text: '这一版会丢掉，接着用现在这一版。', yes: '不要了', bad: true}, targets: list,
      warn: [once ? '只在选中的群里用一次，10 分钟内有效。' : '只在这个范围里生效。', tool?.candidate ? '会换掉现在的版本。' : '', tool?.kind === 'reader' ? '会把公开链接发给那个网站。' : ''].join(''),
      detail: [['动作', item.action], ['版本', tool?.version]],
      run: (allow, box) => {
        if (!allow) return ['forge-revert', {key: tool.key, version: tool.version}];
        const pick = box.querySelector('[data-target]'), target = list.length ? list[Number(pick?.value || (list.length === 1 ? 0 : -1))] : null;
        if (once && !target) throw Error('先选一个群。');
        return ['forge-grant', {action: item.action, enabled: true, receipt: route.receipt, ...(child ? {parent: tool.id} : {}), ...(target ? {target: target.token} : {})}];
      }};
  });
}
function updates(app) {
  const u = app.ws?.updates;
  if (!u?.available) return [];
  const list = new Map((u.pending || []).map(x => [x.id, x]));
  for (const p of u.patches || []) if (p.state === 'ready' && !list.has(p.id)) list.set(p.id, p);
  return [...list.values()].filter(x => !x.busy && !u.patches?.find(p => p.id === x.id)?.busy).map(x => {
    const full = u.patches?.find(p => p.id === x.id), ready = x.state === 'ready';
    return {key: 'patch-' + stamp([x.id, x.state, x.files, x.diff]), id: x.id, at: x.at || full?.at || full?.created_at, title: ready ? '她的更新测试通过了，可以装' : '她想改自己的代码', where: '',
      text: x.reason || full?.reason || '没有写原因', yes: ready ? '安装' : '同意，先跑测试', mac: app.phone, no: ready ? '' : '不行', ready: true,
      warn: ready ? '装好后会在她空闲时重启，约半分钟不能说话；出问题会自动退回。' : '测试通过后会自动安装，并在她空闲时重启。',
      detail: (x.files || []).map(f => [f.path, `+${f.added} −${f.removed}${f.protected ? '，受保护的文件' : ''}`]), diff: x.diff ? {diff: x.diff} : app.ui['diff-' + x.id],
      run: allow => ready ? ['ws-update-deploy', {patch_id: x.id}] : ['ws-update-approve', {patch_id: x.id, allow}]};
  });
}
function repairs(app) {
  const list = (app.ws?.needs_human || []).filter(r => r.signature).map(r => ({key: 'fix-' + stamp(r), at: r.updated_at, title: `「${app.ws.tools?.find?.(t => t.name === r.tool)?.title || r.tool}」她修不好`, where: '', text: r.needs_human || r.error || '试了几次都没成功。',
    yes: '再试一次', no: '不修了', ready: true, detail: [['错误', r.last_error || r.error], ['试过', r.attempts ? r.attempts + ' 次' : '']], run: again => ['ws-repair', {signature: r.signature, op: again ? 'retry' : 'resolve'}]}));
  return list;
}
function unsent(app) {
  const S = app.S, seen = new Set(), out = [];
  for (const d of [...(S.recent || []), ...(S.current?.deliveries || []).map(d => ({...d, room: S.current.room}))].sort((a, b) => b.ts - a.ts)) {
    if (seen.has(d.room) || !['sent', 'failed'].includes(d.status)) continue;
    seen.add(d.room);
    if (d.status !== 'failed' || d.ts <= S.now - 86400) continue;
    const room = S.rooms.find(r => r.room === d.room);
    if (room) out.push({key: 'lost-' + stamp([d.room, d.ts]), at: d.ts, title: '有一句话没发出去', where: room.alias, text: `${why(d.reason)}。她不会补发。`, yes: '知道了', no: '', ready: true, detail: [['原因代码', d.reason]], run: () => ['failures-seen', {room: d.room}]});
  }
  return out;
}

export function todos(app) {
  return app.S ? [...permissions(app), ...tools(app), ...updates(app), ...repairs(app), ...unsent(app)].filter(t => !answered(app).has(t.key)) : [];
}

/** What an update changes, all of it: the owner says yes to every line. Drawn once, because it can be long. */
export const changes = (app, id, found = app.ui['diff-' + id]) => found ? html`<pre class="diff" data-hold="${id}">${found.diff.split('\n').map(l => html`<span class="${l[0] === '+' ? 'add' : l[0] === '-' ? 'del' : ''}">${l}\n</span>`)}${found.clipped ? '后面还有，太长了没有显示。' : ''}</pre>`
  : html`${text('看改了什么', 'diff', id, {disabled: app.note('diff-' + id).busy})}${said(app, 'diff-' + id)}`;
export const readChanges = (app, el) => app.run('diff-' + el.dataset.arg, async () => {
  const {diff, clipped} = await app.api('ws-patch', {id: el.dataset.arg});
  app.ui['diff-' + el.dataset.arg] = {diff: diff || '没有改动内容', clipped};
});

/** The list on the home page. */
export const todoList = app => todos(app).map(t => {
  const busy = app.note(t.key).busy, choosing = t.targets?.length > 1, picked = app.ui['pick-' + t.key] ?? '-1';
  return html`<article class="todo" data-key="${t.key}">
    <div class="todo-main"><h3>${t.title}</h3><p class="where">${[t.where, when(t.at, app.now, app.zone)].filter(Boolean).join('，')}</p><p>${t.text}</p>${t.warn ? html`<p class="sub">${t.warn}</p>` : ''}
      ${t.widen ? html`<label class="todo-wide"><input type="checkbox" class="check" data-change="todo-wide" data-arg="${t.key}"${attr('checked', app.ui['wide-' + t.key])}${attr('disabled', busy)}> 以后每个群和私聊都允许</label>` : ''}
      ${choosing ? html`<select class="pick" data-target data-change="todo-pick" data-arg="${t.key}" aria-label="在哪个群用"${attr('disabled', busy)}><option value="-1">选一个群</option>${t.targets.map((g, i) => html`<option value="${i}"${attr('selected', picked === String(i))}>${g.label}</option>`)}</select>` : ''}
      ${tech(t.detail, t.id ? changes(app, t.id, t.diff) : '')}
    </div>
    <div class="todo-acts">${said(app, t.key)}${t.no ? button(t.no, 'todo-no', t.key, {disabled: busy}) : ''}${t.mac ? html`<span class="sub">要在 Mac 上同意</span>` : button(t.yes, 'todo-yes', t.key, {cls: t.key.startsWith('lost') ? '' : 'go', disabled: !t.ready || choosing && picked === '-1', busy})}</div>
    ${t.ready ? '' : html`<p class="sub">申请的信息不完整，不能同意。</p>`}
  </article>`;
});

todos.pick = (app, el) => { app.ui['pick-' + el.dataset.arg] = el.value; app.draw(); };
todos.wide = (app, el) => { app.ui['wide-' + el.dataset.arg] = el.checked; app.draw(); };
todos.answer = async (app, el, allow) => {
  const item = todos(app).find(t => t.key === el.dataset.arg), box = el.closest('.todo');
  if (item?.sure && !allow && !await app.confirm(item.sure)) return;
  return app.run(el.dataset.arg, async () => {
    if (!item || answered(app).has(item.key)) throw Error('这条刚刚变了，请重新看一下。');
    if (allow && !item.ready) throw Error('这条申请的信息不完整，不能同意。');
    const [route, body] = item.run(allow, box);
    const out = await app.api(route, route.startsWith('ws-') ? body : {room: app.room, ...body});
    if (/^(qq|tool)-/.test(item.key)) answered(app).add(item.key);
    if (route.startsWith('ws-')) app.ws = {...app.ws, ...out};
    await Promise.all([app.refresh(), app.workshop()]);
  }, allow ? '好了' : '已拒绝');
};
