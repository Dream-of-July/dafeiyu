// 群聊和私聊: every group and friend her QQ has, and which of them she talks to. Groups change together, after a restart. People change at once.
import {html, attr} from './ui-dom.mjs';
import {button, empty, group, picture, said, search, text, toggle, waiting} from './ui-kit.mjs';
import {icon} from './ui-icons.mjs';
import {local} from './ui-bubbles.mjs';
import {mode, places} from './ui-places.mjs';
import {readInbox} from './ui-private.mjs';
import {dmSwitch, privateSettings} from './ui-private-settings.mjs';

const AWAY = 45000, MANY = 8; // ms a restart takes at most; from this many names on there is a search field
const KINDS = [['groups', '群聊'], ['friends', '私聊']];

async function read(app, kind) {
  // Only the newest answer counts, and one asked for before a change here does not.
  const ui = app.ui, turn = (ui.turns ||= {})[kind] = (ui.turns[kind] || 0) + 1, mine = () => app.ui === ui && ui.turns[kind] === turn;
  ui.failed = {...ui.failed, [kind]: ''};
  app.draw();
  try {
    const out = await app.api('chat-choices', {kind});
    if (mine()) ui[kind] = out;
    if (mine() && kind === 'groups' && ui.pick) ui.pick = new Set(out.groups.map(g => g.id).filter(id => ui.pick.has(id)));
  } catch (e) { if (mine()) ui.failed = {...ui.failed, [kind]: e.message}; }
  if (mine()) app.draw();
}
const kindOf = app => app.ui.kind || (app.route?.rest === 'friends' ? 'friends' : 'groups');
/** The groups as ticked here. Nothing is saved before 保存. */
const picked = ui => ui.pick || new Set(ui.groups.groups.filter(g => g.on).map(g => g.id));
export function changes(ui) {
  if (!ui.groups || !ui.pick) return {added: [], removed: []};
  return {added: ui.groups.groups.filter(g => !g.on && ui.pick.has(g.id)), removed: ui.groups.groups.filter(g => g.on && !ui.pick.has(g.id))};
}
/** While a switch is being saved it shows what was asked for. It stays usable, or it would lose the keyboard. */
const wanted = (app, key, saved) => app.note(key).busy ? app.ui.want?.[key] ?? saved : saved;
/** With groups chosen, the page shows how she takes part in them, and the list of all groups opens from there. */
const choosing = app => app.ui.choosing ?? !app.S?.rooms?.length;
const gone = app => app.ui.away && Date.now() - app.ui.away < AWAY;

const matching = (list, q) => { const word = q.trim().toLocaleLowerCase(); return word ? list.filter(x => [x.name, x.nick, x.tail].some(v => String(v || '').toLocaleLowerCase().includes(word))) : list; };
const finder = (app, list, label) => list.length >= MANY || app.ui.q ? html`<div class="chats-find" data-key="find">${search(label, 'chats-find', app.ui.q || '')}</div>` : '';
const nobody = html`<div class="row"><span class="main quiet-line">没有结果。</span></div>`;

function groups(app) {
  const ui = app.ui, list = ui.groups.groups, on = picked(ui), hits = matching(list, ui.q || '');
  if (!list.length) return empty('未加入任何群聊', '请先在 QQ 中将她的账号加入群聊，然后刷新。', button('刷新', 'chats-again'));
  return html`${finder(app, list, '搜索群聊')}
    ${group(`已选择 ${on.size} 个群聊`, hits.length ? hits.map(g => html`<label class="row" data-key="g-${g.id}">${picture(local(g.avatar), g.name, 38)}
      <span class="main"><span class="cut name">${g.name}</span><small class="${g.gone ? 'warn' : ''}">${g.gone ? '已退出该群' : g.members ? `${g.members} 人` : '人数未知'}</small></span>
      <input class="switch" type="checkbox" role="switch" data-change="chats-group" data-arg="${g.id}" aria-label="参与“${g.name}”"${attr('checked', on.has(g.id))}></label>`) : nobody,
      {key: 'groups', aside: html`${text('刷新', 'chats-again')}${app.S.rooms?.length ? text('完成', 'chats-chosen') : ''}`, note: '她只在选中的群聊中阅读和发言。取消选择不会删除相关记忆。'})}`;
}

function friends(app) {
  const ui = app.ui, {friends: list, partial} = ui.friends, others = wanted(app, 'chats-others', ui.friends.others), hits = matching(list, ui.q || '');
  return html`${(app.dm?.box || ui.friends).accepting === false ? html`<p class="halt" data-key="shut">${icon('pause')}<span>私聊回复已关闭。打开后，以下选择才会生效。</span></p>` : ''}
    ${group('', html`<label class="row" data-key="others"><span class="main">回复其他人<small>${others ? '未单独设置的人和新好友也会收到回复。' : '仅回复下方已打开的人。'}</small></span>${said(app, 'chats-others')}
      <input class="switch" type="checkbox" role="switch" data-change="chats-others" aria-label="回复其他人"${attr('checked', others)}></label>`, {key: 'rest'})}
    ${finder(app, list, '搜索备注、昵称或尾号')}
    ${group('好友', hits.length ? hits.map(f => { const key = 'chats-' + f.id; return html`<label class="row" data-key="f-${f.id}">${picture(local(f.avatar), f.name, 38)}
      <span class="main"><span class="cut name">${f.name}</span><small class="cut">${f.owner ? '主人，始终回复' : [f.nick, f.tail && `尾号 ${f.tail}`].filter(Boolean).join('，')}</small></span>${said(app, key)}
      <input class="switch" type="checkbox" role="switch" data-change="chats-friend" data-arg="${f.id}" aria-label="回复 ${f.name} 的私聊"${attr('checked', wanted(app, key, f.on))}${attr('disabled', f.owner)}></label>`; }) : list.length ? nobody : html`<div class="row"><span class="main quiet-line">暂无好友。</span></div>`,
      {key: 'friends', aside: text('刷新', 'chats-again'), note: partial ? '无法获取 QQ 好友列表，当前仅显示与她私聊过的人。' : '关闭后，不会读取或保存对方的新消息。'})}`;
}

/** Counts in groups and private chats alike, the owner's own messages included. */
const shield = app => group('', toggle(app, 'controls.shield', '忽略命令和代码', {sub: '忽略 #sl、/help 等机器人命令，以及伪装成系统消息的代码。'}),
  {key: 'shield'});

export default {
  title: '群聊和私聊',
  unsaved: app => { const {added, removed} = changes(app.ui); return Boolean(added.length || removed.length); },
  enter(app) {
    if (kindOf(app) === 'friends') readInbox(app);
    else if (!choosing(app)) return;
    return read(app, kindOf(app));
  },
  tick(app, beat) { if (kindOf(app) === 'friends' && beat % 3 === 0) readInbox(app); },
  view(app) {
    const ui = app.ui, kind = kindOf(app), {added, removed} = changes(ui), failed = ui.failed?.[kind], busy = app.note('chats-save').busy;
    const body = gone(app) ? html`<div class="card">${empty('正在重新启动', '约需 30 秒。完成后，新的群聊选择将生效。', html`<i class="spin"></i>`)}</div>`
      : kind === 'groups' && !choosing(app) ? places(app)
      : ui[kind] ? kind === 'groups' ? groups(app) : friends(app)
        : failed ? group('', empty('无法载入列表', failed, button('重试', 'chats-again'))) : waiting('正在载入…');
    return {back: app.route?.rest === 'friends' ? '#private' : '', body: html`<div class="page chats">
        <div class="chats-kind" data-key="kind"><span class="seg" role="radiogroup" aria-label="类别">${KINDS.map(([v, name]) => html`<label><input type="radio" name="chats-kind" value="${v}" data-change="chats-kind"${attr('checked', v === kind)}><span>${name}</span></label>`)}</span></div>
        ${ui[kind] && failed ? html`<p class="quiet bad-text" data-key="stale">无法刷新：${failed}</p>` : ''}${kind === 'friends' ? privateSettings(app) : ''}${body}${gone(app) ? '' : shield(app)}</div>`,
      tools: !gone(app) && kind === 'groups' && (added.length || removed.length) ? html`${said(app, 'chats-save')}${button('取消', 'chats-undo', '', {disabled: busy})}${button('保存', 'chats-save', '', {cls: 'go', busy})}` : ''};
  },
  actions: {
    'chats-kind'(app, el) { app.ui.kind = el.value; app.ui.q = ''; app.draw(); if (el.value === 'friends') readInbox(app); else if (!choosing(app)) return; return app.ui[el.value] || gone(app) ? undefined : read(app, el.value); },
    'chats-choose': app => { app.ui.choosing = true; app.draw(); return app.ui.groups ? undefined : read(app, 'groups'); },
    'chats-chosen': app => { app.ui.choosing = false; app.draw(); },
    'chats-find': (app, el) => { app.ui.q = el.value; app.draw(); },
    'chats-again': app => read(app, kindOf(app)),
    'chats-undo': app => { app.ui.pick = null; app.notes.delete('chats-save'); app.draw(); },
    'chats-group'(app, el) {
      const pick = new Set(picked(app.ui));
      if (el.checked) pick.add(el.dataset.arg); else pick.delete(el.dataset.arg);
      app.ui.pick = pick;
      app.notes.delete('chats-save');
      app.draw();
    },
    async 'chats-save'(app) {
      const ui = app.ui, {added, removed} = changes(ui), names = list => list.slice(0, 3).map(g => `“${g.name}”`).join('、') + (list.length > 3 ? `等 ${list.length} 个群聊` : '');
      if (!ui.pick.size) { app.notes.set('chats-save', {error: '至少选择一个群聊'}); return app.draw(); }
      if (ui.groups.max && ui.pick.size > ui.groups.max) { app.notes.set('chats-save', {error: `最多选择 ${ui.groups.max} 个群聊`}); return app.draw(); }
      if (!await app.confirm({title: '要更改参与的群聊吗？', text: `${added.length ? `新增${names(added)}。` : ''}${removed.length ? `移除${names(removed)}。` : ''}${app.S.restart?.waiting ? '待安装的更新将一并安装。' : ''}需要重新启动，约 30 秒内无法回复，正在生成的回复将取消。`, yes: '保存并重新启动'})) return;
      const out = await app.run('chats-save', () => app.api('chat-groups', {chosen: [...ui.pick]}));
      if (!out || app.ui !== ui) return;
      ui.pick = ui.choosing = null;
      if (out.restarting) {
        ui.away = Date.now(); ui.groups = ui.friends = null; // She names people anew after a restart.
        setTimeout(() => { if (app.ui === ui) read(app, kindOf(app)); app.refresh(); }, AWAY + 500);
      } else read(app, 'groups');
      app.draw();
    },
    mode, switch: dmSwitch,
    'chats-friend': (app, el) => choose(app, 'chats-' + el.dataset.arg, {id: el.dataset.arg, on: el.checked}),
    'chats-others': (app, el) => choose(app, 'chats-others', {others: el.checked}),
  },
};
async function choose(app, key, body) {
  const ui = app.ui;
  if (app.note(key).busy) return app.draw();
  (ui.want ||= {})[key] = body.on ?? body.others;
  await app.run(key, async () => {
    // One after the other, so that the last answer is also the newest.
    const out = await (ui.last = (ui.last || Promise.resolve()).catch(() => {}).then(() => app.api('chat-friend', body)));
    ui.turns = {...ui.turns, friends: (ui.turns?.friends || 0) + 1};
    // Everybody stays in place while switching, whatever order the service answers in.
    const place = new Map(ui.friends.friends.map((f, i) => [f.id, i]));
    out.friends.sort((a, b) => (place.get(a.id) ?? 1e6) - (place.get(b.id) ?? 1e6));
    ui.friends = {...out, partial: ui.friends.partial};
  }, '已保存');
  app.draw(); // After an error the switch goes back to what is saved.
}
