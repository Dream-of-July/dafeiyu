// Private chats: who has written to her on the left, one conversation on the right. A record is read only after it is opened.
import {html, attr, clock, when} from './ui-dom.mjs';
import {icon} from './ui-icons.mjs';
import {button, empty, glass, group, picture, row, search, sideBar, tech, waiting} from './ui-kit.mjs';
import {content, ending, local, marking, thread, typing} from './ui-bubbles.mjs';
import {basis, prepare} from './ui-private-why.mjs';
import {about, judge, visit} from './ui-private-visit.mjs';
import {hindered} from './ui-private-settings.mjs';
import {mind} from './ui-mind.mjs';

const NOTED = {本人指定的称呼: '对方指定的称呼', 本人指定的语气: '对方指定的语气', 本人指定的回复节奏: '对方指定的回复节奏'};
const settings = html`<a class="glass" data-lens href="#settings/chats/friends" aria-label="私聊设置">${icon('gear')}</a>`;

/** Names and times only. Kept while the window is open so the list is there at once next time. */
export async function readInbox(app) {
  const dm = app.dm ||= {q: '', box: null, error: ''};
  const turn = dm.turn;
  try { const box = await app.api('inbox'); if (dm.turn === turn) dm.box = box; dm.error = ''; } catch (e) { dm.error = e.message; }
  app.draw();
  return dm;
}
async function readRecord(app) {
  const ui = app.ui, id = app.route.part;
  if (ui.reading) return;
  ui.reading = true;
  const mine = () => app.ui === ui && app.route.part === id;
  try {
    const out = await app.api('private', {id});
    if (mine()) Object.assign(ui, {contact: out.contact, memories: out.memories || [], lines: prepare(out.items || [], out.contact), error: ''});
  } catch (e) {
    // She gives everyone a new address after a restart, so an old one may lead nowhere.
    if (!mine()) return;
    const {box} = await readInbox(app);
    if (mine()) Object.assign(ui, {error: e.message, gone: Boolean(box && !box.contacts.some(c => c.id === id))});
  } finally { ui.reading = false; }
  if (mine()) app.draw();
}

function people(app, box) {
  const {q} = app.dm, word = q.trim().toLocaleLowerCase(), hits = box.contacts.filter(c => c.name.toLocaleLowerCase().includes(word));
  const note = box.accepting === false ? '私聊回复已关闭。' : hindered(app, box);
  return html`<div class="list-head"><a class="glass" data-lens href="#chat" aria-label="返回">${icon('back')}</a>${app.route.part ? html`<h2>私聊</h2>` : html`<h1>私聊</h1>`}${settings}</div>
    ${search('搜索名字', 'find-person', q)}
    ${note ? html`<p class="list-note">${note}</p>` : ''}${app.dm.error ? html`<p class="list-note">无法刷新，列表可能不是最新。</p>` : ''}
    <div class="folks">${hits.map(c => html`<a class="item" href="#private/${c.id}" data-key="${c.id}"${attr('aria-current', c.id === app.route.part, 'true')}>${picture(local(c.avatar), c.name, 44)}
      <span class="main"><span class="line"><b class="cut">${c.name}</b><time>${when(c.last, app.now, app.zone)}</time></span><small class="cut">${today(c) || c.mood}</small></span></a>`)}
      ${hits.length ? '' : html`<p class="list-note">没有结果。</p>`}</div>`;
}
const today = c => c.received || c.sent ? `今天收到 ${c.received} 条，${c.sent ? `回复 ${c.sent} 次` : '未回复'}` : '';

function lineSide(app, contact, lines) {
  const at = lines.findIndex(l => l.mid === app.ui.line), line = lines[at];
  if (!line) return html`${sideBar('消息详情')}${empty('找不到此消息', '私聊记录仅保留 14 天。')}`;
  const mine = line.side === 'self', points = basis(line);
  let from = [];
  if (mine && !line.about) for (let i = at - 1; i >= 0 && from.length < 3; i--) { if (lines[i].side === 'self') { if (from.length) break; } else if (lines[i].side === 'human') from.unshift(lines[i]); }
  const reply = !mine && ['sent', 'unknown'].includes(line.status) && lines.slice(at).find(l => l.side === 'self');
  const shown = list => html`<div class="pad said-lines">${list.map(l => l.recalled ? html`<p class="sub">撤回了一条消息</p>` : content(l))}</div>`;
  return html`${sideBar(line.about ? '主动私聊' : mine ? '回复依据' : line.head || '消息详情')}
    ${line.about ? group('想起的事', html`<div class="pad">${line.about}</div>`) : ''}
    ${from.length ? group('回复的消息', shown(from)) : ''}
    ${mind(app, line, {contact: contact.id}, lines)}
    ${!mine && line.more ? html`<p class="aside-text">${line.more}</p>` : ''}
    ${points.length ? group(mine ? '参考信息' : '当时', html`<ul class="points pad">${points.map(p => html`<li>${p}</li>`)}</ul>`) : mine ? group('参考信息', html`<div class="pad">没有更多记录。</div>`) : ''}
    ${reply ? group('回复内容', shown([reply])) : ''}
    <div class="card" style="margin-top:20px">${tech([['时间', clock(line.ts, app.zone, {month: 'numeric', day: 'numeric', hour: '2-digit', minute: '2-digit', second: '2-digit'})], ['状态', line.status], ['记录', (line.basis || []).join('\n')]])}</div>`;
}

function personSide(app, contact) {
  const {privateDailyLimit: capped, privatePerPersonDaily: cap} = app.S.settings, notes = (app.ui.memories || []).filter(m => m.title !== '相处方式');
  // After a change of zone the running allowance is longer than today, so it gets a row of its own.
  const apart = capped && cap && app.dm?.box?.limitExtended;
  return html`${sideBar('')}<div class="id">${picture(local(contact.avatar), contact.name, 72)}<b>${contact.name}</b><small>${contact.is_july ? '主人' : `最近联系：${when(contact.last, app.now, app.zone)}`}</small></div>
    ${group('', html`${contact.is_july ? '' : row('好感度', html`<span class="value">${contact.mood || '暂无'}</span>`)}
      ${row('今日收到', html`<span class="value num">${contact.received} 条</span>`)}
      ${row('今日回复', html`<span class="value num">${contact.sent} 次${capped && cap && !apart ? `，最多 ${cap} 次` : ''}</span>`)}
      ${apart ? row('本次额度', html`<span class="value num">已用 ${contact.used} 次，最多 ${cap} 次</span>`) : ''}`)}
    ${about(app, contact)}
    ${group('对方的偏好', notes.length ? notes.map(m => row(NOTED[m.title] || m.title, html`<span class="value">${m.text}</span>`, {sub: when(m.ts, app.now, app.zone)})) : html`<div class="pad sub">暂无</div>`)}`;
}

function conversation(app) {
  const {ui} = app;
  if (!ui.lines) return ui.error ? ui.gone ? empty('请从列表重新打开', '重新启动后，原链接已失效。', html`<a class="btn" href="#private">返回列表</a>`) : empty('无法载入', ui.error, button('重试', 'again-record')) : waiting('正在载入…');
  const last = ui.lines.at(-1), busy = last?.side === 'human' && ['thinking', 'sending'].includes(last.status);
  const quiet = l => l.quiet ? html`<button type="button" class="look ${l.tone || ''}" data-do="line" data-arg="${l.mid}">${l.quiet}</button>` : '';
  return html`<div class="thread dm">${ui.lines.length ? thread(ui.lines, {now: app.now, zone: app.zone, pick: 'line', chosen: ui.side === 'line' ? ui.line : '', after: quiet, person: 'who'}) : empty('最近 14 天没有消息', '更早的记录已清除。')}${busy ? typing() : ''}</div>`;
}

export default {
  title: '私聊',
  enter(app, route) {
    readInbox(app);
    if (route.part) readRecord(app);
  },
  tick(app, beat) {
    if (app.route.part && !app.ui.gone) readRecord(app);
    if (!app.route.part || beat % 2 === 0) readInbox(app);
  },
  view(app) {
    const dm = app.dm || {}, {box} = dm, {ui} = app, id = app.route.part;
    if (!box) return {deep: true, back: '#chat', body: dm.error ? empty('无法载入', dm.error, button('重试', 'again-inbox')) : waiting('正在载入…')};
    const contact = ui.contact || box.contacts.find(c => c.id === id);
    const side = ui.side === 'line' && ui.lines ? lineSide(app, contact, ui.lines) : ui.side === 'who' && contact ? personSide(app, contact) : '';
    if (!box.contacts.length) return {deep: true, back: '#chat', tools: settings, side, body: empty('暂无私聊', box.accepting === false ? '私聊回复已关闭。可在私聊设置中打开。' : hindered(app, box) || '收到的私聊将显示在这里。')};
    const list = people(app, box);
    if (!id) return {list, side, bar: html`<i></i>`, body: html`<div class="boot">${icon('bubble', 'big')}<span>选择联系人以查看聊天。<br>打开前不会读取聊天内容。</span></div>`};
    return {title: contact?.name || '私聊', list, side, deep: true, stick: ending(ui.lines), back: '#private', body: conversation(app),
      bar: contact ? html`<button type="button" class="glass who" data-lens data-do="side" data-arg="who" aria-expanded="${String(ui.side === 'who')}">${picture(local(contact.avatar), contact.name, 26)}<b class="cut">${contact.name}</b>${icon('go')}</button>` : '',
      tools: contact && ui.lines ? glass('info', '联系人详情', 'side', 'who', ui.side === 'who') : ''};
  },
  actions: {
    side: (app, el) => { app.ui.side = app.ui.side === el.dataset.arg ? null : el.dataset.arg; app.draw(); },
    who: app => { app.ui.side = 'who'; app.draw(); },
    line: (app, el) => { if (marking(el)) return; const same = app.ui.side === 'line' && app.ui.line === el.dataset.arg; Object.assign(app.ui, {side: same ? null : 'line', line: el.dataset.arg}); app.draw(); },
    'find-person': (app, el) => { app.dm.q = el.value; app.draw(); },
    'again-record': app => { app.ui.error = ''; app.draw(); readRecord(app); },
    'again-inbox': app => { app.dm.error = ''; app.draw(); readInbox(app); },
    visit, 'person-ai': judge,
  },
};
