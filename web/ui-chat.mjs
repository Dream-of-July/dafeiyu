// One group: what was said, and on the side who is here and why she did or did not speak.
import {html, clock, num} from './ui-dom.mjs';
import {icon} from './ui-icons.mjs';
import {button, empty, glass, group, picture, said, search, sideBar, tech, text, waiting} from './ui-kit.mjs';
import {thread, typing, local, content, ending, marking} from './ui-bubbles.mjs';
import {why} from './ui-status.mjs';
import {named, reasons} from './ui-why.mjs';
import {mind} from './ui-mind.mjs';
import {face} from './ui-sea.mjs';
import {memberSide, openMember} from './ui-member.mjs';
import {memberActions} from './ui-member-edit.mjs';
import {freed} from './ui-groups.mjs';

const MODES = [['auto', '自然参与'], ['direct', '点名回复'], ['mute', '暂停']];
const MODE_NOTE = {auto: '由她自行决定何时发言。', direct: '仅在提到她或回复她时发言。', mute: '不读取新消息，也不发言。'};

function lineSide(app, c) {
  const line = c.lines.find(l => l.mid === app.ui.line);
  if (!line) return html`${sideBar('消息详情')}${empty('找不到此消息')}`;
  const mine = line.side === 'self', cause = line.cause || line.trigger, from = mine && c.lines.find(l => l.mid === cause);
  if (line.recalled || from?.recalled) return html`${sideBar(mine ? '回复依据' : '消息详情')}${empty(`${(line.recalled ? line : from).name || '群友'}撤回了一条消息`, '已撤回的消息及其记录不再显示。')}`;
  const look = c.looks?.findLast(l => l.mid === (mine ? cause : line.mid)), basis = reasons(named([...line.basis || [], ...look?.notes || []], app.S.settings?.name));
  const spoke = !mine && c.lines.some(l => l.side === 'self' && (l.cause || l.trigger) === line.mid);
  const head = mine ? '回复依据' : spoke ? '已阅读并回复' : look ? '已阅读，未发言' : '未针对此消息发言';
  return html`${sideBar(head)}
    ${mine && !line.mind ? group('回复内容', html`<div class="pad">${content(line)}</div>`) : ''}
    ${from ? group('回复的消息', html`<div class="pad"><b>${from.name}</b><p>${from.recalled ? '撤回了一条消息' : content(from)}</p></div>`) : ''}
    ${mind(app, line, {room: app.room}, c.lines)}
    <section class="group">${mine ? html`<header><h2>参考信息</h2></header>` : ''}<div class="card">${basis.length ? html`<ul class="points pad">${basis.map(b => html`<li>${b}</li>`)}</ul>` : html`<div class="pad">${line.kind === 'history' ? '这是导入的历史消息，没有详细记录。' : mine ? '没有更多记录。' : '她会定期阅读整段对话，不会逐条判断。'}</div>`}</div></section>
    ${line.status === 'failed' || line.status === 'unknown' ? group('', html`<div class="pad ${line.status === 'failed' ? 'bad-text' : 'warn-text'}">${line.status === 'failed' ? '发送失败：' + why(line.reason) : '未收到 QQ 回执，无法确认是否送达。为避免重复，未再次发送。'}</div>`) : ''}
    ${mine && line.kind !== 'history' ? html`<div class="card" style="margin-top:20px">${tech([['时间', clock(line.ts, app.zone, {month: 'numeric', day: 'numeric', hour: '2-digit', minute: '2-digit', second: '2-digit'})], ['用时', line.ms ? (line.ms / 1000).toFixed(1) + ' 秒' : ''], ['模型', line.model], ['话题', line.topic], ['动作', line.move], ['观点', line.point || line.stance], ['QQ 回执', line.out_id ? '已送达' : line.status === 'sent' ? '无记录' : '']])}</div>` : ''}`;
}

function infoSide(app, c) {
  const n = c.notes || {}, active = c.moderation?.active || [], busy = app.note('mode');
  const people = c.members.filter(m => m.speaker !== 'self' && m.role !== '大肥鱼'), all = app.ui.everyone || people.length <= 12;
  return html`${sideBar('')}<div class="id">${picture(local(c.avatar), c.alias, 72)}<b>${c.alias}</b><small>${people.length} 位群友，今天发言 ${num(c.sent)} 次</small></div>
    <section class="group"><header><h2>参与方式</h2>${said(app, 'mode')}</header><div class="card">
      ${MODES.map(([v, label]) => html`<label class="row"><input class="radio" type="radio" name="mode" value="${v}" data-change="mode"${c.mode === v ? html` checked` : ''}${busy.busy ? html` disabled` : ''}><span class="main">${label}<small>${MODE_NOTE[v]}</small></span></label>`)}</div></section>
    ${active.length ? group('正在禁言', active.map(m => html`<div class="row"><span class="main">${m.name || '一位群友'}<small>${freed(app, m.until)}</small></span>${m.can_release ? button('解除', 'release', m.id) : ''}</div>`)) : ''}
    ${n.vibe || n.ongoing?.length || n.memes?.length ? group('对这个群的印象', html`<div class="pad">${n.vibe ? html`<p>${n.vibe}</p>` : ''}
      ${n.ongoing?.length ? html`<ul class="points">${n.ongoing.map(x => html`<li>${x}</li>`)}</ul>` : ''}</div>
      ${n.memes?.length ? html`<dl class="memes pad" style="border-top:1px solid var(--line)">${n.memes.map(m => html`<dt>${m.name}</dt><dd>${m.gloss}</dd>`)}</dl>` : ''}`) : ''}
    ${group('群友', html`<div class="faces">${(all ? people : people.slice(0, 11)).map(m => html`<button type="button" data-do="person" data-arg="${m.speaker}">${picture(local(m.avatar), m.name, 44)}<span class="cut">${m.name}</span></button>`)}${all ? '' : html`<button type="button" data-do="everyone"><span class="pic" style="--size:44px">+${people.length - 11}</span><span>全部</span></button>`}</div>`)}
    <div class="card" style="margin-top:20px"><button type="button" class="row" data-do="side" data-arg="find">${icon('search')}<span class="main">搜索聊天记录</span>${icon('go', 'go')}</button><a class="row" href="#her/memory">${icon('book')}<span class="main">日记</span>${icon('go', 'go')}</a></div>`;
}

function findSide(app, c) {
  const f = app.ui.find || {}, out = f.out, last = out && f.offset + 30 >= out.total;
  return html`${sideBar('搜索聊天记录', 'info')}<form data-submit="find">${search('搜索此群聊', 'find-type', f.q || '')}
    <select class="pick" style="margin-top:8px" name="who" aria-label="发送者" data-change="find-who"><option value="">所有人</option>${c.members.filter(m => m.speaker !== 'self').map(m => html`<option value="${m.speaker}"${f.who === m.speaker ? html` selected` : ''}>${m.name}</option>`)}</select><button class="vh">搜索</button></form>
    ${f.error ? html`<p class="pad bad-text">${f.error}</p>` : f.busy ? waiting('正在搜索…') : out ? html`<p class="pad sub">${out.total ? `找到 ${num(out.total)} 条` : '没有结果。请尝试其他关键词。'}</p>
      ${out.items.length ? html`<div class="card">${out.items.map(x => html`<div class="found"><small>${x.name}，${clock(x.ts, app.zone, {month: 'numeric', day: 'numeric', hour: '2-digit', minute: '2-digit'})}</small><p>${x.text || '〔非文字消息〕'}</p></div>`)}</div>` : ''}
      ${out.total > 30 ? html`<p class="pad" style="display:flex;gap:8px">${button('较新', 'find-page', f.offset - 30, {disabled: !f.offset})}${button('较早', 'find-page', f.offset + 30, {disabled: last})}</p>` : ''}` : html`<p class="pad sub">输入关键词后按回车键，可搜索最近 60 天的消息。</p>`}`;
}
async function find(app, offset = 0) {
  const f = app.ui.find ||= {}, turn = f.turn = (f.turn || 0) + 1;
  Object.assign(f, {busy: true, error: '', offset});
  app.draw();
  try {
    const out = await app.api('search-history', {room: app.room, speaker: f.who || '', q: f.q || '', offset});
    if (turn === f.turn) f.out = out;
  } catch (e) { if (turn === f.turn) f.error = e.message; }
  if (turn === f.turn) { f.busy = false; app.draw(); }
}

export default {
  enter(app, route) {
    if (route.rest) { app.ui.jump = route.rest; app.ui.line = route.rest; }
  },
  painted(app) {
    if (!app.ui.jump || app.S.current?.room !== app.route.part) return;
    const el = document.getElementById('m-' + app.ui.jump);
    app.ui.jump = '';
    el?.scrollIntoView({block: 'center'});
    el?.classList.add('here');
  },
  view(app) {
    const c = app.S.current, side = app.ui.side;
    if (!c || c.room !== app.route.part) return {title: '聊天', body: app.S.rooms.some(r => r.room === app.route.part) ? waiting() : empty('找不到此群聊', '她可能已退出该群，或不再有访问权限。')};
    const looks = new Map((c.looks || []).filter(l => !l.said).map(l => [l.mid, l]));
    const quiet = line => looks.has(line.mid) ? html`<button type="button" class="look" data-do="line" data-arg="${line.mid}">${face(14)}已阅读，未发言</button>` : '';
    if (app.ui.jump && !c.lines.some(l => l.mid === app.ui.jump)) app.ui.jump = ''; // Too old to be in the record: open at the end.
    return {title: c.alias, stick: !app.ui.jump && ending(c.lines), back: '#chat',
      bar: html`<button type="button" class="glass who" data-lens data-do="side" data-arg="info" aria-expanded="${String(side === 'info')}">${picture(local(c.avatar), c.alias, 26)}<b class="cut">${c.alias}</b>${icon('go')}</button>`,
      tools: html`${glass('search', '搜索聊天记录', 'side', 'find', side === 'find')}${glass('info', '此群聊', 'side', 'info', side === 'info')}`,
      body: html`${c.mode === 'mute' ? html`<div class="chat-top" data-key="paused"><p class="halt">${icon('pause')}<span>已暂停</span>${said(app, 'mode')}${text('恢复', 'resume', '', {disabled: app.note('mode').busy})}</p></div>` : ''}<div class="thread">${c.lines.length ? thread(c.lines, {now: app.now, zone: app.zone, pick: 'line', chosen: side === 'line' ? app.ui.line : '', after: quiet, person: 'person'}) : empty('暂无消息', '新消息将显示在这里。')}
        ${['thinking', 'sending'].includes(c.phase) ? typing() : ''}</div>`,
      side: side === 'line' ? lineSide(app, c) : side === 'info' ? infoSide(app, c) : side === 'find' ? findSide(app, c) : side === 'person' ? html`${sideBar('', 'info')}${memberSide(app)}` : ''};
  },
  actions: {
    ...memberActions,
    side: (app, el) => { app.ui.side = app.ui.side === el.dataset.arg ? null : el.dataset.arg; app.draw(); },
    line: (app, el) => { if (marking(el)) return; const same = app.ui.side === 'line' && app.ui.line === el.dataset.arg; Object.assign(app.ui, {side: same ? null : 'line', line: el.dataset.arg}); app.draw(); },
    person: (app, el) => { app.ui.side = 'person'; openMember(app, {room: app.room, speaker: el.dataset.arg}); },
    'member-said': (app, el) => { const who = el.dataset.arg; Object.assign(app.ui, {side: 'find', find: {who, q: ''}}); find(app); },
    everyone: app => { app.ui.everyone = true; app.draw(); },
    mode: (app, el) => app.run('mode', async () => { app.S = await app.api('mode', {room: app.room, mode: el.value}); }, '已保存'),
    resume: app => app.run('mode', async () => { app.S = await app.api('mode', {room: app.room, mode: 'auto'}); }, '已恢复'),
    release: async (app, el) => {
      const m = app.S.current.moderation.active.find(x => x.id === el.dataset.arg);
      if (m && await app.confirm({title: `要解除对${m.name}的禁言吗？`, text: '立即生效，群成员可以看到。', yes: '解除禁言'})) app.run('mode', async () => { app.S = await app.api('release-mute', {room: app.room, id: m.id}); }, '已解除禁言');
    },
    'find-type': (app, el) => { (app.ui.find ||= {}).q = el.value; },
    'find-who': (app, el) => { (app.ui.find ||= {}).who = el.value; find(app); },
    find: app => find(app), 'find-page': (app, el) => find(app, Number(el.dataset.arg)),
  },
};
