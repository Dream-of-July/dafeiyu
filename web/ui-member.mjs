// One person, whatever group they are in: what every chat uses, what stays in one group, and what they asked for in private.
import {html, attr, when} from './ui-dom.mjs';
import {icon} from './ui-icons.mjs';
import {button, empty, fold, group, link, picture, row, said, text, waiting} from './ui-kit.mjs';

const ROLE = {owner: '群主', admin: '管理员', 群主: '群主', 管理员: '管理员'};
const ASKED = {address: '希望的称呼', style: '希望的语气', pacing: '希望的回复节奏'};
const pic = src => typeof src === 'string' && /^\/(?:media\/[a-f0-9]{64}|demo-icon\/[0-9]\.svg)$/i.test(src) ? src : '';
const can = (d, op) => (d?.can || []).includes(op);

/** Read one person, by id from the list or by group and speaker from a chat. Only the last one asked for is shown. */
export async function openMember(app, who) {
  const m = app.ui.member = {...who, data: null, error: ''};
  app.draw();
  try { m.data = await app.api('person', who); } catch (e) { m.error = e.message; }
  if (app.ui.member === m) app.draw();
}
const from = list => list?.length ? html`<small>${list.join('、')}</small>` : '';
const cross = (label, action, data) => html`<button type="button" class="text" data-do="${action}"${Object.entries(data).map(([k, v]) => attr('data-' + k, true, v))} aria-label="${label}">${icon('close')}</button>`;
const chips = (label, items, action, data, sub = '') => html`<div class="row"><span class="main"><small>${label}</small><span class="chips">${items.map(x => html`<span class="chip">${x}<button type="button" data-do="${action}"${Object.entries(data).map(([k, v]) => attr('data-' + k, true, v))} data-value="${x}" aria-label="删除“${x}”">${icon('close')}</button></span>`)}</span>${sub}</span></div>`;

/** What people call this person. She knows them by these names, besides the card in each group. */
function nicknames(app, d) {
  const {nicknames: list, called} = d.shared, n = app.note('person-name');
  if (!list) return '';
  const more = app.ui.member.naming ? html`<form class="chip chip-new" data-submit="name-add"><input name="nick" maxlength="10" placeholder="新昵称" aria-label="新昵称" autocomplete="off" autofocus${attr('disabled', n.busy)}><button${attr('disabled', n.busy)}>添加</button></form>`
    : html`<button type="button" class="chip chip-add" data-do="name-new">${icon('plus')}添加</button>`;
  return html`<div class="row"><span class="main"><small>昵称</small><span class="chips">${list.map(x => html`<span class="chip${x === called ? ' on' : ''}"><button type="button" class="name" data-do="name-use" data-value="${x}" aria-pressed="${String(x === called)}" aria-label="平时叫 TA“${x}”">${x}</button><button type="button" data-do="name-drop" data-value="${x}" aria-label="删除“${x}”">${icon('close')}</button></span>`)}${more}</span>
    ${n.error ? html`<small class="warn" role="alert">${n.error}</small>` : ''}${called ? html`<small>她平时叫 TA“${called}”。${list.length ? '也会看情况用其他昵称。点按可更改。' : ''}</small>` : ''}</span></div>`;
}

function everywhere(app, d) {
  const s = d.shared, a = s.affinity || {}, items = s.into.items, sources = [...new Set(items.flatMap(x => x.from || []))];
  return group('印象', html`
    ${s.call && !s.nicknames ? row('称呼', html`<span class="value">${s.call}</span>`) : ''}
    ${nicknames(app, d)}
    ${items.length ? chips('爱好', items.map(x => x.text), 'person-drop', {arg: 'into'}, d.groups.length > 1 ? from(sources) : '') : ''}
    ${s.note.sources.map(n => html`<div class="row"><span class="main"><small>备注</small>${n.text}${d.groups.length > 1 ? from(n.from) : ''}</span>${cross('删除备注', 'person-drop', {arg: 'note', value: n.text})}</div>`)}
    ${s.call || items.length || s.note.sources.length || s.into.held ? '' : html`<div class="pad sub">暂无记录。互动增多后会自动记录。</div>`}
    ${s.into.held ? html`<div class="pad sub">曾删除过 TA 的爱好，因此各群聊的爱好暂未合并。${can(d, 'edit') ? '选择“编辑”并保存一次，即可在所有聊天中使用。' : ''}</div>` : ''}
    <div class="row"><span class="main">好感度<small>${a.score == null ? '互动较少。' : '在任一群聊中经常互动都会提高，长期不互动会逐渐降低。'}</small></span><span class="value num">${a.score == null ? '暂无' : `${a.score} / 100`}</span></div>
    ${can(d, 'hide') ? html`<label class="row"><span class="main">聊天时参考<small>${d.use ? '包括所有群聊和私聊。' : '当前未使用，也不会更新。'}</small></span>${said(app, 'person-use')}<input class="switch" type="checkbox" role="switch" data-change="person-use" aria-label="聊天时参考"${attr('checked', d.use)}></label>` : ''}`,
  {aside: html`${said(app, 'person')}${can(d, 'edit') ? text('编辑', 'person-edit') : ''}`, key: 'shared', note: d.in_chats ? '在所有群聊和私聊中使用。健康、感情、工作等内容仅保留在原群聊中。' : ''});
}

/** What belongs to one group. Hobbies and notes appear here only when they are not used everywhere. */
function inGroup(app, d, g) {
  const c = g.card || {}, key = 'card-' + g.room, shared = new Set(d.shared.into.items.map(x => x.text)), notes = new Set(d.shared.note.sources.map(x => x.text));
  const bio = [...(g.biography?.background || []), ...(g.biography?.recent || [])], own = (c.into || []).filter(x => !shared.has(x));
  const line = (field, label) => c[field] && !(field === 'note' && notes.has(c.note)) ? html`<div class="row"><span class="main"><small>${label}</small>${c[field]}</span>${cross(`删除${label}`, 'card-drop', {arg: field, room: g.room, value: c[field]})}</div>` : '';
  const rows = [own.length ? chips('仅此群聊的爱好', own, 'card-drop', {arg: 'into', room: g.room}) : '', c.jokes?.length ? chips('群内梗', c.jokes, 'card-drop', {arg: 'jokes', room: g.room}) : '',
    line('with_her', '和她的关系'), line('now', '近况'), line('note', '仅此群聊的备注'),
    g.topics?.length ? html`<div class="row"><span class="main"><small>可以继续的话题</small>${g.topics.map(t => t.label).join('、')}</span></div>` : '',
    app.route.page === 'chat' && g.room === app.room ? html`<button type="button" class="row" data-do="member-said" data-arg="${g.speaker}">${icon('search')}<span class="main">查看 TA 的消息</span>${icon('go', 'go')}</button>` : '',
    bio.length ? fold('早期记录', html`${bio.map(x => html`<div class="found"><p><b>${x.title}</b> ${x.text}</p><small>${when(x.ts, app.now, app.zone)}</small> ${cross('删除此记录', 'bio-forget', {arg: x.id, room: g.room})}</div>`)}
      <p class="sub">聊天时不再参考这些内容。</p>${said(app, 'bio-' + g.room)}`, {key: 'bio-' + g.room}) : ''].filter(x => x !== '');
  return group(g.alias, html`${row('群名片', html`<span class="value">${g.name}${ROLE[g.role] ? `，${ROLE[g.role]}` : ''}</span>`)}${rows}`,
    {key, cls: 'in-group', aside: html`${said(app, key)}${text('编辑', 'card-edit', g.room)}`});
}

function inPrivate(app, d) {
  const p = d.private;
  return p ? group('私聊', html`${p.items.map(x => row(ASKED[x.kind] || '约定', html`<span class="value">${x.text}</span>`, {sub: when(x.ts, app.now, app.zone)}))}
    ${link('private/' + p.id, '查看私聊', '', {sub: p.last ? `最近联系：${when(p.last, app.now, app.zone)}` : ''})}`, {key: 'private'}) : '';
}

/** Another AI on an ordinary account. She decides herself; what is chosen here always wins. */
const ONCE = '每次只回一轮，避免一直互相回复。', BY = {you: ONCE, her: '她认为是 AI。' + ONCE, qq: 'QQ 已将此账号标为机器人，她不会回复。'};
export function otherAI(app, d) {
  const {choice, is, by} = d.ai;
  return group('', row('AI 判定', html`${said(app, 'person-ai')}<select class="pick" data-change="person-ai" aria-label="AI 判定"${attr('disabled', app.note('person-ai').busy)}>
    ${[['auto', '自动'], ['yes', '是 AI'], ['no', '不是 AI']].map(([v, name]) => html`<option value="${v}"${attr('selected', v === choice)}>${name}</option>`)}</select>`,
    {sub: is ? BY[by] : ''}), {key: 'ai'});
}

/** Everything about the person in app.ui.member. */
export function memberSide(app) {
  const m = app.ui.member, d = m?.data;
  if (m?.error) return empty('无法载入', m.error, button('重试', 'member-again'));
  if (!d) return waiting();
  // In a chat, the group being read comes first.
  const groups = app.route.page === 'chat' ? [...d.groups].sort((a, b) => (b.room === app.room) - (a.room === app.room)) : d.groups;
  return html`<div class="id">${picture(pic(d.avatar), d.name, 72)}<b>${d.name || '群友'}</b><small>${[d.is_owner ? '主人' : '', d.shared.affinity?.label].filter(Boolean).join('，')}</small></div>
    ${everywhere(app, d)}
    ${d.ai && can(d, 'ai') ? otherAI(app, d) : ''}
    ${groups.map(g => inGroup(app, d, g))}
    ${inPrivate(app, d)}
    ${can(d, 'forget') ? html`<p class="end-act">${said(app, 'person-forget')}${text('清除对 TA 的全部印象', 'person-forget', '', {cls: 'bad'})}</p>` : ''}`;
}
