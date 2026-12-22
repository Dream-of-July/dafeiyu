// Private chats: who has written to her on the left, one conversation on the right. A record is read only after it is opened.
import {html, attr, clock, when} from './ui-dom.mjs';
import {icon} from './ui-icons.mjs';
import {button, choose, empty, glass, group, link, picture, row, said, search, sideBar, tech, toggle, waiting} from './ui-kit.mjs';
import {content, ending, local, marking, thread, typing} from './ui-bubbles.mjs';
import {basis, prepare} from './ui-private-why.mjs';

const LIMITS = [20, 40, 60, 100, 200, 500];
const NOTED = {本人指定的称呼: 'TA 让她这么叫', 本人指定的语气: 'TA 想要的语气', 本人指定的回复节奏: 'TA 想要的节奏'};
const settings = pressed => glass('gear', '私聊设置', 'side', 'set', pressed);

/** Names and times only. Kept while the window is open so the list is there at once next time. */
export async function readInbox(app) {
  const dm = app.dm ||= {q: '', box: null, error: ''};
  try { dm.box = await app.api('inbox'); dm.error = ''; } catch (e) { dm.error = e.message; }
  app.draw();
  return dm;
}
async function readRecord(app) {
  const ui = app.ui, id = app.route.part, turn = ui.turn = (ui.turn || 0) + 1;
  const mine = () => app.ui === ui && ui.turn === turn;
  try {
    const out = await app.api('private', {id});
    if (mine()) Object.assign(ui, {contact: out.contact, memories: out.memories || [], lines: prepare(out.items || [], out.contact), error: ''});
  } catch (e) {
    // She gives everyone a new address after a restart, so an old one may lead nowhere.
    const {box} = await readInbox(app);
    if (mine()) Object.assign(ui, {error: e.message, gone: Boolean(box && !box.contacts.some(c => c.id === id))});
  }
  if (mine()) app.draw();
}

/** Why nothing is answered although the switch is on. */
function hindered(app, box) {
  if (!box || box.enabled || !box.accepting) return '';
  return app.S.paused ? '你暂停了她的发言，现在谁都不回。' : !app.S.connected ? 'QQ 断开了，现在收不到私聊。' : '她还没准备好，现在回不了。';
}

function people(app, box) {
  const {q} = app.dm, word = q.trim().toLocaleLowerCase(), hits = box.contacts.filter(c => c.name.toLocaleLowerCase().includes(word));
  const note = box.accepting === false ? '私聊关着，她谁都不回。' : hindered(app, box);
  return html`<div class="list-head"><a class="glass" data-lens href="#chat" aria-label="返回">${icon('back')}</a>${app.route.part ? html`<h2>私聊</h2>` : html`<h1>私聊</h1>`}${settings(app.ui.side === 'set')}</div>
    ${search('搜名字', 'find-person', q)}
    ${note ? html`<p class="list-note">${note}</p>` : ''}${app.dm.error ? html`<p class="list-note">刚才没刷新成，名单可能是旧的。</p>` : ''}
    <div class="folks">${hits.map(c => html`<a class="item" href="#private/${c.id}" data-key="${c.id}"${attr('aria-current', c.id === app.route.part, 'true')}>${picture(local(c.avatar), c.name, 44)}
      <span class="main"><span class="line"><b class="cut">${c.name}</b><time>${when(c.last, app.now, app.zone)}</time></span><small class="cut">${today(c) || c.mood}</small></span></a>`)}
      ${hits.length ? '' : html`<p class="list-note">没有叫这个名字的人。</p>`}</div>`;
}
const today = c => c.received || c.sent ? `今天 ${c.received} 条，${c.sent ? `回了 ${c.sent} 次` : '还没回'}` : '';

function lineSide(app, contact, lines) {
  const at = lines.findIndex(l => l.mid === app.ui.line), line = lines[at];
  if (!line) return html`${sideBar('这条消息')}${empty('这条消息已经不在记录里', '私聊只留最近 14 天。')}`;
  const mine = line.side === 'self', points = basis(line);
  let from = [];
  if (mine) for (let i = at - 1; i >= 0 && from.length < 3; i--) { if (lines[i].side === 'self') { if (from.length) break; } else if (lines[i].side === 'human') from.unshift(lines[i]); }
  const reply = !mine && ['sent', 'unknown'].includes(line.status) && lines.slice(at).find(l => l.side === 'self');
  const shown = list => html`<div class="pad said-lines">${list.map(l => l.recalled ? html`<p class="sub">撤回了一条消息</p>` : content(l))}</div>`;
  return html`${sideBar(mine ? '她为什么这么说' : line.head || '这条消息')}
    ${from.length ? group('接的是', shown(from)) : ''}
    ${!mine && line.more ? html`<p class="aside-text">${line.more}</p>` : ''}
    ${points.length ? group(mine ? '她看到了什么' : '当时', html`<ul class="points pad">${points.map(p => html`<li>${p}</li>`)}</ul>`) : mine ? group('她看到了什么', html`<div class="pad">这句没有留下更多记录。</div>`) : ''}
    ${reply ? group('她回的是', shown([reply])) : ''}
    <div class="card" style="margin-top:20px">${tech([['时间', clock(line.ts, app.zone, {month: 'numeric', day: 'numeric', hour: '2-digit', minute: '2-digit', second: '2-digit'})], ['状态', line.status], ['记录', (line.basis || []).join('\n')]])}</div>`;
}

function personSide(app, contact) {
  const {privateDailyLimit: capped, privatePerPersonDaily: cap} = app.S.settings, notes = (app.ui.memories || []).filter(m => m.title !== '相处方式');
  return html`${sideBar('')}<div class="id">${picture(local(contact.avatar), contact.name, 72)}<b>${contact.name}</b><small>${contact.is_july ? '这是你自己' : `最近一次 ${when(contact.last, app.now, app.zone)}`}</small></div>
    ${group('', html`${contact.is_july ? '' : row('好感度', html`<span class="value">${contact.mood || '还没有记录'}</span>`)}
      ${row('今天发来', html`<span class="value num">${contact.received} 条</span>`)}
      ${row('她今天回了', html`<span class="value num">${contact.sent} 次${capped && cap ? `，最多 ${cap} 次` : ''}</span>`)}`)}
    ${group('她记得的', notes.length ? notes.map(m => row(NOTED[m.title] || m.title, html`<span class="value">${m.text}</span>`, {sub: when(m.ts, app.now, app.zone)})) : html`<div class="pad sub">还没有。TA 说「以后叫我什么」这样的话，她会记住。</div>`,
      {note: '这里只有私聊里说好的事。她在群里对人的印象，在「记忆」里。'})}`;
}

function settingsSide(app, box) {
  const S = app.S, stuck = hindered(app, box), on = box.accepting === true, now = S.settings.privatePerPersonDaily, limits = [...LIMITS, ...(LIMITS.includes(now) ? [] : [now])].sort((a, b) => a - b);
  return html`${sideBar('私聊设置')}
    ${typeof box.accepting === 'boolean' ? group('', html`<label class="row"><span class="main">回私聊<small>${on ? '有人来找她才会回，她不会自己去找人。' : '谁来找她都不回，重新打开后也不会补回。'}</small></span>${said(app, 'dm-switch')}<input class="switch" type="checkbox" role="switch" data-change="switch" aria-label="回私聊"${attr('checked', on)}${attr('disabled', app.note('dm-switch').busy)}></label>
      ${link('settings/chats/friends', '选谁能找她', !box.choices ? '' : !box.choices.others ? '只回选中的人' : box.choices.off ? `关了 ${box.choices.off} 人` : '都可以')}
      ${stuck ? row(html`<span class="warn">开着，但现在不会回</span>`, S.paused ? html`${said(app, 'pause')}${button('恢复发言', 'pause')}` : '', {sub: stuck, key: 'stuck'}) : ''}`) : group('', html`<div class="pad">私聊还没有接上。<span class="sub">接入 QQ 后，才能在这里打开或关掉。</span></div>`)}
    ${typeof S.settings.privateDailyLimit !== 'boolean' ? '' : group('每个人每天', html`${toggle(app, 'settings.privateDailyLimit', '限制回多少次')}
      ${S.settings.privateDailyLimit ? choose(app, 'settings.privatePerPersonDaily', '最多', limits.map(n => [n, n + ' 次']), {kind: 'number'}) : ''}`,
      {note: S.settings.privateDailyLimit ? '北京时间零点重新算。' : '不限次数时，只受她每天的总额度限制。'})}
    <p class="aside-text sub">她睡着时群里不说话，私聊照常回。聊天记录只留最近 14 天，图片看过就不留。</p>`;
}

function conversation(app) {
  const {ui} = app;
  if (!ui.lines) return ui.error ? ui.gone ? empty('要从列表里重新点开', '她重启过，以前的入口不能用了。', html`<a class="btn" href="#private">回到列表</a>`) : empty('没读出来', ui.error, button('再试一次', 'again-record')) : waiting('正在读取聊天…');
  const last = ui.lines.at(-1), busy = last?.side === 'human' && ['thinking', 'sending'].includes(last.status);
  const quiet = l => l.quiet ? html`<button type="button" class="look ${l.tone || ''}" data-do="line" data-arg="${l.mid}">${l.quiet}</button>` : '';
  return html`<div class="thread dm">${ui.lines.length ? thread(ui.lines, {now: app.now, zone: app.zone, pick: 'line', chosen: ui.side === 'line' ? ui.line : '', after: quiet, person: 'who'}) : empty('最近 14 天没有聊天', '更早的不会留着。')}${busy ? typing() : ''}</div>`;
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
    if (!box) return {deep: true, back: '#chat', body: dm.error ? empty('没读出来', dm.error, button('再试一次', 'again-inbox')) : waiting('正在读取…')};
    const contact = ui.contact || box.contacts.find(c => c.id === id);
    const side = ui.side === 'set' ? settingsSide(app, box) : ui.side === 'line' && ui.lines ? lineSide(app, contact, ui.lines) : ui.side === 'who' && contact ? personSide(app, contact) : '';
    if (!box.contacts.length) return {deep: true, back: '#chat', tools: settings(ui.side === 'set'), side, body: empty('还没有人私聊过她', box.accepting === false ? '私聊现在关着，要先在设置里打开。' : hindered(app, box) || '有人来找她说话，就会出现在这里。')};
    const list = people(app, box);
    if (!id) return {list, side, bar: html`<i></i>`, body: html`<div class="boot">${icon('bubble', 'big')}<span>选一个人看聊天。<br>点开之前，不会读取里面的内容。</span></div>`};
    return {title: contact?.name || '私聊', list, side, deep: true, stick: ending(ui.lines), back: '#private', body: conversation(app),
      bar: contact ? html`<button type="button" class="glass who" data-lens data-do="side" data-arg="who" aria-expanded="${String(ui.side === 'who')}">${picture(local(contact.avatar), contact.name, 26)}<b class="cut">${contact.name}</b>${icon('go')}</button>` : '',
      tools: contact && ui.lines ? glass('info', '这个人', 'side', 'who', ui.side === 'who') : ''};
  },
  actions: {
    side: (app, el) => { app.ui.side = app.ui.side === el.dataset.arg ? null : el.dataset.arg; app.draw(); },
    who: app => { app.ui.side = 'who'; app.draw(); },
    line: (app, el) => { if (marking(el)) return; const same = app.ui.side === 'line' && app.ui.line === el.dataset.arg; Object.assign(app.ui, {side: same ? null : 'line', line: el.dataset.arg}); app.draw(); },
    'find-person': (app, el) => { app.dm.q = el.value; app.draw(); },
    'again-record': app => { app.ui.error = ''; app.draw(); readRecord(app); },
    'again-inbox': app => { app.dm.error = ''; app.draw(); readInbox(app); },
    switch: (app, el) => app.run('dm-switch', async () => { app.dm.box = await app.api('private-switch', {enabled: el.checked}); }, el.checked ? '已打开' : '已关掉'),
  },
};
