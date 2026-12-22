// What she remembers: her diary for one group, the people she knows in all groups, and whether she keeps notes at all.
import {html, attr, clock, when} from './ui-dom.mjs';
import {button, empty, fold, group, link, picture, row, said, search, segments, sideBar, text, toggle, waiting} from './ui-kit.mjs';
import {local} from './ui-bubbles.mjs';
import {memberActions, memberSide, openMember} from './ui-member.mjs';

const CHINA = 'Asia/Shanghai', FIRST = 12, FIELDS = {note: '备注', with_her: '', now: '最近', into: '爱好', jokes: '梗'};
const LEARN = [['auto', '自动'], ['frozen', '保持现在这样'], ['off', '关掉']];
const list = v => Array.isArray(v) ? v : v ? [v] : [];

/** A diary day is a date in China. Gives its names for a tab and for the page. */
function dated(day, now) {
  const [y, m, d] = day.split('-').map(Number), noon = Date.UTC(y, m - 1, d, 4) / 1000;
  const name = ts => clock(ts, CHINA, {year: 'numeric', month: 'numeric', day: 'numeric'});
  const near = ['今天', '昨天', '前天'][[0, 1, 2].findIndex(n => name(now - n * 86400) === name(noon))];
  const week = clock(noon, CHINA, {weekday: 'short'});
  return {d, m, week, near, tab: near || week};
}
function diary(app, c) {
  const n = c.notes || {}, days = [...(n.diary || [])].sort((a, b) => a.day < b.day ? -1 : 1);
  const day = days.find(x => x.day === app.ui.day) || days.at(-1), at = day && dated(day.day, app.now);
  const part = (title, items) => items?.length ? html`<h3>${title}</h3><ul>${items.map(x => html`<li>${x}</li>`)}</ul>` : '';
  const blank = app.mate ? '还没有写。群里聊过一阵、安静下来的时候，她会记一页。' : '群友模式关着，她现在不写日记。';
  return html`<section class="group" data-key="diary"><header><h2>她的日记</h2>${said(app, 'diary')}
      ${app.S.rooms.length > 1 ? html`<select class="pick" data-change="room" aria-label="看哪个群的日记">${app.S.rooms.map(r => html`<option value="${r.room}"${attr('selected', r.room === c.room)}>${r.alias}</option>`)}</select>` : html`<small>${c.alias}</small>`}
      ${days.length ? text('清空', 'diary-clear', '', {cls: 'bad'}) : ''}</header>
    <div class="book">
      ${days.length ? html`<div class="book-days" role="tablist" aria-label="哪一天">${days.map(x => { const t = dated(x.day, app.now); return html`<button type="button" role="tab" data-key="${x.day}" data-do="day" data-arg="${x.day}" aria-selected="${String(x === day)}"><small>${t.tab}</small><b class="num">${t.d}</b></button>`; })}</div>` : ''}
      ${day ? html`<div class="book-open" data-key="${c.room + day.day}">
        <section class="leaf"><header><b class="num">${at.d}</b><span>${at.m} 月<br>${at.near ? at.near + '，' : ''}${at.week}</span>${day.mood ? html`<em><small>心情</small>${day.mood}</em>` : ''}</header>${part('做了', day.did)}</section>
        <section class="leaf">${part('想到', day.views)}${part('答应过', day.promises)}</section></div>`
    : html`<div class="book-open" data-key="blank"><section class="leaf"><p>${blank}</p></section><section class="leaf"></section></div>`}
    </div>
    <footer>${days.length && !app.mate ? '群友模式关着，日记停在这里。' : '每个群各写各的，这里留最近 7 天。她说话前会翻最近两天。'}</footer></section>`;
}

/** The line that says most about a person, or the one that was searched for. */
function gist(p, q) {
  const word = q.toLocaleLowerCase(), filled = Object.keys(FIELDS).filter(k => list(p[k]).length);
  const hit = word && filled.find(k => list(p[k]).some(x => x.toLocaleLowerCase().includes(word)));
  const key = hit || ['with_her', 'now', 'into', 'jokes', 'note'].find(k => filled.includes(k));
  return key ? (FIELDS[key] ? FIELDS[key] + '：' : '') + list(p[key]).join('、') : '还没记下什么';
}
function known(app) {
  const p = app.ui.people || {}, m = app.ui.member, all = p.list || [], q = p.asked || '', rooms = new Map(app.S.rooms.map(r => [r.room, r.alias]));
  const shown = app.ui.everyone || all.length <= FIRST + 2 ? all : all.slice(0, FIRST);
  const cell = x => {
    const open = m && x.speaker && m.room === x.room && m.speaker === x.speaker, now = open && m.data?.card ? {...x, ...m.data.card} : x;
    return html`<button type="button" class="item" data-key="${x.room}-${x.speaker || x.name}" data-do="person" data-room="${x.room}" data-arg="${x.speaker}"${attr('disabled', !x.speaker)}${attr('aria-current', open && app.ui.side, 'true')}>${picture(local(x.avatar), x.name, 46)}
      <span class="main"><span class="line"><b class="cut">${x.name || '群友'}</b>${x.affection == null ? '' : html`<time class="num">好感度 ${x.affection}</time>`}</span><small class="cut">${gist(now, q)}</small>${rooms.size > 1 ? html`<small class="cut from">${rooms.get(x.room) || ''}</small>` : ''}</span></button>`;
  };
  const body = !p.list ? p.error ? empty('没读出来', p.error, button('再试一次', 'people-again')) : waiting()
    : all.length ? html`<div class="people">${shown.map(cell)}</div>${shown.length < all.length ? html`<p class="people-more">${button(`再看 ${all.length - shown.length} 个人`, 'everyone')}</p>` : ''}`
    : q ? empty('没有找到', `没有哪个人的名字或印象里有「${q}」。`) : empty('她还不认识谁', app.mate ? '在群里聊多了，她会自己记下对每个人的印象。' : '群友模式关着，她不会记新的人。');
  return group('她认识的人', body, {key: 'people', cls: 'known', aside: html`${p.busy && p.list ? html`<i class="spin"></i>` : ''}${p.list && p.error ? html`<span class="said err">${p.error}</span>` : ''}${all.length || q ? search('搜名字或印象', 'people-type', p.q || '') : ''}`,
    note: `${all.length >= 200 ? '只显示最近更新的 200 个，搜名字能找到其他人。' : ''}还不熟的，和停用了印象的人不在这里，到群里点头像能看到。`});
}

function keeping(app) {
  const S = app.S, auto = S.settings.auto, on = S.controls.background, b = app.ws?.budget, spent = b && b.remaining <= 0;
  return group('要不要记', html`
    ${toggle(app, 'settings.auto', '让她自己学', {sub: app.mate ? '总开关。关掉后不记人也不写日记，新表情不再自动认，她也不再自己做工具。' : '按群里的反馈调整说法，也管认新表情和自己做工具。'})}
    ${app.mate ? toggle(app, 'controls.background', '记住群友，写日记', {disabled: !auto, sub: !auto ? '上面关着，现在不会记。' : on ? '群里安静下来的时候整理。' : '不再更新。已经记下的，聊天时还会参考。'})
      : toggle(app, 'controls.background', '记住群友的近况', {sub: '记下大家说过的事，回复时参考。'})}
    ${app.mate && auto && on && spent ? link('settings/usage', html`<span class="warn">今天先不记了</span>`, '', {sub: `「学新本事和写日记」的额度用完了，${S.usage.resets_at ? clock(S.usage.resets_at, app.zone) : '明天'} 之后接着记。`}) : ''}`,
    {note: app.mate ? '用的是「学新本事和写日记」的额度，用完当天就停。' : ''});
}

/** What the older way of talking learned. Only while group mode is off. */
function older(app, c) {
  const l = c.learning, auto = app.S.settings.auto, then = (title, sub, ts) => row(title, html`<span class="value">${when(ts, app.now, app.zone)}</span>`, {sub});
  const kept = [...(c.digest || []).map(x => then(x.title, x.text, x.ts)), ...(c.views || []).map(x => then(x.stance, x.point, x.ts)), ...(c.clues || []).map(x => then(x.topic, x.detail, x.updated))];
  return html`<section class="group" data-key="older"><header><h2>旧的学习方式</h2></header><div class="card">
    ${l ? fold(`在「${c.alias || '这个群'}」学说话`, html`${auto ? segments(app, 'learn', '跟着群里的反馈改说法', LEARN, {value: l.mode, change: 'learn', sub: '关掉会清掉现在学到的习惯。'}) : html`<p class="sub">「让她自己学」关着，所以现在不学。</p>`}
      ${auto && l.canRollback ? row('撤销最近这次调整', html`${said(app, 'rollback')}${button('撤销', 'rollback')}`, {sub: '只影响这个群。', key: 'rollback'}) : ''}
      ${l.changes?.length ? l.changes.slice(0, 5).map(x => then(x.summary, '', x.stamp)) : ''}`, {key: 'learn'}) : ''}
    ${toggle(app, 'controls.recipes', '自己整理查资料的步骤')}
    ${kept.length ? fold('她在这个群留下的想法', kept, {key: 'kept'}) : ''}</div>
    <footer>群友模式关着，所以用的是这套。</footer></section>`;
}

async function readPeople(app) {
  const ui = app.ui, p = ui.people ||= {q: ''}, turn = p.turn = (p.turn || 0) + 1, asked = (p.q || '').trim().slice(0, 20);
  p.busy = true;
  app.draw();
  try {
    const out = await app.api('people', {q: asked});
    if (turn === p.turn) Object.assign(p, {list: out, asked, error: ''});
  } catch (e) { if (turn === p.turn) p.error = e.message; }
  if (turn === p.turn) { p.busy = false; if (app.ui === ui) app.draw(); }
}
let timer = 0;

export default {
  title: '记忆',
  enter: readPeople,
  tick(app, beat) { if (beat % 6 === 0 && !app.ui.people?.busy) readPeople(app); },
  view(app) {
    const S = app.S, called = room => S.rooms.find(r => r.room === room)?.alias, c = S.current && {...S.current, alias: called(S.current.room)}, alias = called(app.ui.member?.room);
    return {side: app.ui.side && app.ui.member ? html`${sideBar(alias)}${memberSide(app)}` : '',
      body: html`<div class="page mem">${c ? html`${diary(app, c)}${known(app)}` : empty('还没有群', '接入 QQ 群后，她会开始认识大家、写日记。')}${keeping(app)}${c && !app.mate ? older(app, c) : ''}</div>`};
  },
  actions: {
    ...memberActions,
    day: (app, el) => { app.ui.day = el.dataset.arg; app.draw(); },
    room: (app, el) => { app.room = el.value; app.ui.day = ''; app.run('diary', () => app.refresh()); },
    'diary-clear': async app => {
      const {room} = app.S.current, alias = app.S.rooms.find(r => r.room === room)?.alias;
      if (await app.confirm({title: `清空她在「${alias}」的日记？`, text: '只删她自己写的日记，聊天记录和她对群友的印象都还在。清空后找不回来。', yes: '清空日记', bad: true}))
        app.run('diary', async () => { app.S = await app.api('diary-clear', {room}); }, '已清空');
    },
    person: (app, el) => { app.ui.side = 'person'; openMember(app, el.dataset.room, el.dataset.arg); },
    everyone: app => { app.ui.everyone = true; app.draw(); },
    'people-again': readPeople,
    'people-type': (app, el) => { app.ui.people.q = el.value; clearTimeout(timer); timer = setTimeout(() => app.ui.people && readPeople(app), 300); },
    learn: async (app, el) => {
      const {room} = app.S.current, mode = el.value;
      if (mode === 'off' && !await app.confirm({title: '关掉这个群的学习？', text: '现在学到的习惯会一起清掉，重新打开后从头学。', yes: '关掉并清掉', bad: true})) return app.draw();
      app.run('learn', async () => { app.S = await app.api('learn', {room, mode}); setTimeout(app.refresh, 700); }, '已提交');
    },
    rollback: async app => {
      if (await app.confirm({title: '撤销最近这次调整？', text: '只影响这个群。撤销后 48 小时内不再调整，之前学到的资料还留着。', yes: '撤销调整', bad: true}))
        app.run('rollback', async () => { app.S = await app.api('learn', {room: app.S.current.room, mode: 'rollback'}); setTimeout(app.refresh, 700); }, '已提交');
    },
  },
};
