// 主人: whose orders she takes and what she calls them. She knows them by the account alone, and only the Mac may change it.
import {html, attr} from './ui-dom.mjs';
import {button, empty, picture, said, search, text, waiting} from './ui-kit.mjs';
import {local} from './ui-bubbles.mjs';
import {icon} from './ui-icons.mjs';

const AWAY = 45000; // ms a restart takes at most

const back = app => { const a = app.ownerAway; return !a || Date.now() - a.at > AWAY || !a.same && app.S.owner_name === a.name && app.S.owner_pronoun === a.pronoun && app.S.owner?.tail === a.tail; };
/** The sheet swaps its whole content, so the keyboard has to follow. Drawing is queued first. */
const focus = what => queueMicrotask(() => document.querySelector('#sheet ' + what)?.focus());
/** The owner's row. Replacing them stays on the computer. */
export function row(app) {
  const S = app.S, o = S.owner;
  if (!o) return '';
  const inside = html`${picture(local(o.avatar), S.owner_name, 42)}<span class="main">${S.owner_name}<small>${o.tail ? `QQ 尾号 ${o.tail}，` : ''}仅凭 QQ 号识别，与昵称无关。${app.phone ? '请在电脑上更改。' : ''}</small></span>${said(app, 'owner')}`;
  return back(app) ? app.phone ? html`<div class="row" data-key="owner">${inside}</div>` : html`<button type="button" class="row" data-key="owner" data-do="owner">${inside}${icon('go', 'go')}</button>`
    : html`<div class="row" data-key="owner"><i class="spin"></i><span class="main">正在重新启动<small>约需 30 秒${app.ownerAway.same ? '，不一致的记录已修正' : '，完成后更改生效'}。</small></span></div>`;
}
function ownerEditor(app) {
  const d = app.ui.draft, S = app.S, busy = app.note('owner').busy, now = d.pick || {name: S.owner_name, avatar: S.owner?.avatar, tail: S.owner?.tail};
  if (d.picking) {
    const word = d.q.trim().toLocaleLowerCase(), hits = (d.friends || []).filter(f => !word || [f.name, f.nick, f.tail].some(v => String(v || '').toLocaleLowerCase().includes(word)));
    return html`<div class="owner-pick" data-key="pick"><h2 tabindex="-1">选择主人</h2><p>${d.partial ? html`无法获取 QQ 好友列表，当前仅显示与她私聊过的人。${text('重试', 'owner-pick')}` : '从她的 QQ 好友中选择。如果列表中没有，请先用该账号添加她为好友。'}</p>
      ${d.friends ? html`${search('搜索备注、昵称或尾号', 'owner-find', d.q)}<div class="owner-list">${hits.length ? hits.map(f => html`<button type="button" class="row" data-key="${f.id}" data-do="owner-take" data-arg="${f.id}">${picture(local(f.avatar), f.name, 38)}<span class="main"><span class="cut">${f.name}</span><small class="cut">${[f.owner && '当前主人', f.nick, f.tail && `尾号 ${f.tail}`].filter(Boolean).join('，')}</small></span></button>`) : html`<p class="quiet">没有结果。</p>`}</div>`
        : d.failed ? empty('无法载入列表', d.failed, button('重试', 'owner-pick')) : waiting('正在载入…')}
      <div class="foot"><button type="button" class="btn" data-do="owner-back">返回</button></div></div>`;
  }
  return html`<form data-submit="owner-save" data-key="edit"><h2>主人</h2><p>主人拥有更多权限，并通过 QQ 号识别。</p>
    <div class="row">${picture(local(now.avatar), now.name, 42)}<span class="main"><span class="cut">${now.name}</span><small>${now.tail ? `QQ 尾号 ${now.tail}` : ''}</small></span>${text('更换主人', 'owner-pick')}</div>
    <label class="field"><span>称呼</span><input class="input" name="name" value="${d.name}" maxlength="12" data-input="owner-type" autocomplete="off"></label>
    <div class="row"><span class="main">代词</span><span class="seg" role="radiogroup" aria-label="代词">${['她', '他', 'TA'].map(v => html`<label><input type="radio" name="pronoun" value="${v}" data-change="owner-pronoun"${attr('checked', v === d.pronoun)}><span>${v}</span></label>`)}</span></div>
    ${d.error ? html`<p class="bad-text" role="alert">${d.error}</p>` : ''}
    <div class="foot"><button type="button" class="btn" data-do="sheet-no">取消</button><button class="btn go"${attr('disabled', busy)}>${busy ? html`<i class="spin"></i>` : ''}保存</button></div></form>`;
}

export const actions = {
  owner: app => { if (!app.note('owner').busy) app.notes.delete('owner'); app.ui.draft = {name: app.S.owner_name, pronoun: app.S.owner_pronoun, pick: null, picking: false, friends: null, failed: '', q: '', error: ''}; app.open(() => ownerEditor(app)); },
  'owner-type': (app, el) => { app.ui.draft.name = el.value; app.ui.draft.error = ''; app.draw(); },
  'owner-pronoun': (app, el) => { app.ui.draft.pronoun = el.value; app.draw(); },
  'owner-find': (app, el) => { app.ui.draft.q = el.value; app.draw(); },
  'owner-back': app => { app.ui.draft.picking = false; app.draw(); focus('[data-do=owner-pick]'); },
  async 'owner-pick'(app) {
    const d = app.ui.draft;
    Object.assign(d, {picking: true, friends: null, failed: '', q: ''});
    app.draw();
    focus('.owner-pick h2');
    try { const out = await app.api('chat-choices', {kind: 'friends'}); Object.assign(d, {friends: out.friends, partial: out.partial}); } catch (e) { d.failed = e.message; }
    if (app.ui.draft === d) app.draw();
  },
  'owner-take'(app, el) {
    const d = app.ui.draft, f = d.friends.find(x => x.id === el.dataset.arg), other = !f.owner;
    // Somebody else is not called by the old name.
    Object.assign(d, {pick: other ? f : null, again: !other, picking: false, error: '', name: !other ? app.S.owner_name : [...f.name].length <= 12 ? f.name : ''});
    if (other) d.pronoun = 'TA'; else d.pronoun = app.S.owner_pronoun;
    app.draw();
    focus('[data-do=owner-pick]');
  },
  'owner-save': async app => {
    const d = app.ui.draft, S = app.S, name = d.name.trim(), other = d.pick;
    d.error = name ? '' : '请填写称呼。';
    if (d.error) return app.draw();
    // The same owner picked again may repair records that disagree. Only the service can tell.
    const same = !other && name === S.owner_name && d.pronoun === S.owner_pronoun;
    if (same && !d.again) return app.close();
    const stale = (other || name !== S.owner_name) && S.settings.relationship !== S.defaults?.relationship && S.settings.relationship.includes(S.owner_name);
    if (!await app.confirm({title: other ? `要将“${other.name}”设为主人吗？` : same ? '要重新核对主人信息吗？' : '要更改称呼吗？', yes: same ? '核对' : '保存并重新启动', bad: Boolean(other),
      text: `${other ? `将改由 QQ 尾号 ${other.tail || '（号码过短，未显示）'} 的账号担任主人，当前主人将变为普通好友。` : ''}${stale ? `“与主人的关系”中仍包含“${S.owner_name}”，请在更换后修改。` : ''}${S.restart?.waiting && !same ? '待安装的更新将一并安装。' : ''}${same ? '仅在发现不一致时修正记录并重新启动。' : '需要重新启动，约 30 秒内无法回复，正在生成的回复将取消。'}`})) return;
    const ui = app.ui, out = await app.run('owner', () => app.api('chat-owner', {name, pronoun: d.pronoun, ...other && {id: other.id}}));
    // Kept beside the page: she is just as gone when the owner looks elsewhere meanwhile.
    if (out?.restarting) { app.ownerAway = {at: Date.now(), same, name, pronoun: d.pronoun, tail: other ? other.tail : S.owner?.tail}; setTimeout(() => app.refresh(), AWAY + 500); }
    if (app.ui !== ui || ui.draft !== d) return app.draw();
    if (!out) { d.error = app.note('owner').error || '无法保存。'; return app.draw(); }
    app.close();
    app.draw();
    if (same && !out.restarting) return app.run('owner', async () => {}, '核对完成，信息一致');
  },
};
