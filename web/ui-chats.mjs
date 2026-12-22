// 和谁聊: every group and friend her QQ has, and which of them she talks to. Groups change together, after a restart. People change at once.
import {html, attr} from './ui-dom.mjs';
import {button, empty, group, picture, row, said, search, text, waiting} from './ui-kit.mjs';
import {icon} from './ui-icons.mjs';
import {local} from './ui-bubbles.mjs';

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
const gone = app => app.ui.away && Date.now() - app.ui.away < AWAY;

const matching = (list, q) => { const word = q.trim().toLocaleLowerCase(); return word ? list.filter(x => [x.name, x.nick, x.tail].some(v => String(v || '').toLocaleLowerCase().includes(word))) : list; };
const finder = (app, list, label) => list.length >= MANY || app.ui.q ? html`<div class="chats-find" data-key="find">${search(label, 'chats-find', app.ui.q || '')}</div>` : '';
const nobody = html`<div class="row"><span class="main quiet-line">没有找到这个名字。</span></div>`;

function groups(app) {
  const ui = app.ui, list = ui.groups.groups, on = picked(ui), hits = matching(list, ui.q || '');
  if (!list.length) return empty('她还没有加群', '先在 QQ 里把她的号拉进群，再回来刷新。', button('刷新', 'chats-again'));
  return html`${finder(app, list, '搜群名')}
    ${group(`在 ${on.size} 个群里聊`, hits.length ? hits.map(g => html`<label class="row" data-key="g-${g.id}">${picture(local(g.avatar), g.name, 38)}
      <span class="main"><span class="cut name">${g.name}</span><small class="${g.gone ? 'warn' : ''}">${g.gone ? '她已经不在这个群了' : g.members ? `${g.members} 人` : '人数没读到'}</small></span>
      <input class="switch" type="checkbox" role="switch" data-change="chats-group" data-arg="${g.id}" aria-label="在「${g.name}」里聊"${attr('checked', on.has(g.id))}></label>`) : nobody,
      {key: 'groups', aside: text('刷新', 'chats-again'), note: '没选的群，她不看也不说话。以前的记忆都留着，选回来就接着用。'})}`;
}

function friends(app) {
  const ui = app.ui, {friends: list, partial} = ui.friends, others = wanted(app, 'chats-others', ui.friends.others), hits = matching(list, ui.q || '');
  return html`${ui.friends.accepting === false ? html`<p class="halt" data-key="shut">${icon('pause')}<span>私聊总开关关着，现在谁都不回。</span><a class="text" href="#private">去打开</a></p>` : ''}
    ${group('', html`<label class="row" data-key="others"><span class="main">没单独选过的人也回<small>${others ? '新朋友来找她，她也会聊。' : '只回下面打开的人，新来的都不理。'}</small></span>${said(app, 'chats-others')}
      <input class="switch" type="checkbox" role="switch" data-change="chats-others" aria-label="没单独选过的人也回"${attr('checked', others)}></label>`, {key: 'rest'})}
    ${finder(app, list, '搜名字、昵称或尾号')}
    ${group('好友', hits.length ? hits.map(f => { const key = 'chats-' + f.id; return html`<label class="row" data-key="f-${f.id}">${picture(local(f.avatar), f.name, 38)}
      <span class="main"><span class="cut name">${f.name}</span><small class="cut">${f.owner ? '这是你自己，一直都回' : [f.nick, f.tail && `尾号 ${f.tail}`].filter(Boolean).join('，')}</small></span>${said(app, key)}
      <input class="switch" type="checkbox" role="switch" data-change="chats-friend" data-arg="${f.id}" aria-label="回 ${f.name} 的私聊"${attr('checked', wanted(app, key, f.on))}${attr('disabled', f.owner)}></label>`; }) : list.length ? nobody : html`<div class="row"><span class="main quiet-line">她还没有好友。</span></div>`,
      {key: 'friends', aside: text('刷新', 'chats-again'), note: partial ? 'QQ 没有给出好友名单，这里先列出找过她的人。' : '关掉以后马上生效，对方再发来的消息她不看也不存。'})}`;
}

export default {
  title: '和谁聊',
  unsaved: app => { const {added, removed} = changes(app.ui); return Boolean(added.length || removed.length); },
  enter: app => read(app, kindOf(app)),
  view(app) {
    const ui = app.ui, kind = kindOf(app), {added, removed} = changes(ui), failed = ui.failed?.[kind], busy = app.note('chats-save').busy;
    const body = gone(app) ? html`<div class="card">${empty('正在重启', '大约半分钟后回来，她就在选好的群里了。', html`<i class="spin"></i>`)}</div>`
      : ui[kind] ? kind === 'groups' ? groups(app) : friends(app)
        : failed ? group('', empty('名单没读到', failed, button('再试一次', 'chats-again'))) : waiting('正在问 QQ…');
    return {body: html`<div class="page chats">
        <div class="chats-kind" data-key="kind"><span class="seg" role="radiogroup" aria-label="看哪一种">${KINDS.map(([v, name]) => html`<label><input type="radio" name="chats-kind" value="${v}" data-change="chats-kind"${attr('checked', v === kind)}><span>${name}</span></label>`)}</span></div>
        ${ui[kind] && failed ? html`<p class="quiet bad-text" data-key="stale">刚才没刷新成：${failed}</p>` : ''}${body}</div>`,
      tools: !gone(app) && kind === 'groups' && (added.length || removed.length) ? html`${said(app, 'chats-save')}${button('取消', 'chats-undo', '', {disabled: busy})}${button('保存', 'chats-save', '', {cls: 'go', busy})}` : ''};
  },
  actions: {
    'chats-kind'(app, el) { app.ui.kind = el.value; app.ui.q = ''; app.draw(); return app.ui[el.value] || gone(app) ? undefined : read(app, el.value); },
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
      const ui = app.ui, {added, removed} = changes(ui), names = list => list.slice(0, 3).map(g => `「${g.name}」`).join('、') + (list.length > 3 ? `等 ${list.length} 个群` : '');
      if (!ui.pick.size) { app.notes.set('chats-save', {error: '至少留一个群'}); return app.draw(); }
      if (ui.groups.max && ui.pick.size > ui.groups.max) { app.notes.set('chats-save', {error: `最多选 ${ui.groups.max} 个群`}); return app.draw(); }
      if (!await app.confirm({title: '换成这些群？', text: `${added.length ? `加上${names(added)}。` : ''}${removed.length ? `不再去${names(removed)}。` : ''}${app.S.restart?.waiting ? '等着的新版本会一起换上。' : ''}她要重启一下，大约半分钟不说话，正在想的回复会放弃。`, yes: '保存并重启'})) return;
      const out = await app.run('chats-save', () => app.api('chat-groups', {chosen: [...ui.pick]}));
      if (!out || app.ui !== ui) return;
      ui.pick = null;
      if (out.restarting) {
        ui.away = Date.now(); ui.groups = ui.friends = null; // She names people anew after a restart.
        setTimeout(() => { if (app.ui === ui) read(app, kindOf(app)); app.refresh(); }, AWAY + 500);
      } else read(app, 'groups');
      app.draw();
    },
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
