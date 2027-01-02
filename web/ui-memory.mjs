// What she remembers: her diary for one group, the people she knows in all groups, and whether she keeps notes at all.
import {html, attr, clock} from './ui-dom.mjs';
import {button, empty, group, link, picture, said, search, sideBar, text, toggle, waiting} from './ui-kit.mjs';
import {local} from './ui-bubbles.mjs';
import {memberSide, openMember} from './ui-member.mjs';
import {memberActions} from './ui-member-edit.mjs';

const FIRST = 12, FIELDS = {note: '备注', with_her: '', now: '最近', into: '爱好', jokes: '梗'};
const list = v => Array.isArray(v) ? v : v ? [v] : [];

const noon = day => { const [y, m, d] = day.split('-').map(Number); return Date.UTC(y, m - 1, d, 12) / 1000; };
/** A diary day is a plain date. Gives its names for a tab and for the page, counted from her today. */
export function dated(day, today) {
  const [, m, d] = day.split('-').map(Number), near = ['今天', '昨天', '前天'][(noon(today) - noon(day)) / 86400];
  const week = clock(noon(day), 'UTC', {weekday: 'short'});
  return {d, m, week, near, tab: near || week};
}
/** Her today: the local date, or the page still open for a later one after a move west. */
export function diaryToday(days, now, zone) {
  const [y, m, d] = clock(now, zone, {year: 'numeric', month: 'numeric', day: 'numeric'}).match(/\d+/g);
  const local = `${y}-${m.padStart(2, '0')}-${d.padStart(2, '0')}`;
  return days.reduce((last, day) => day > last && noon(day) - noon(local) <= 2 * 86400 ? day : last, local);
}
function diary(app, c) {
  const n = c.notes || {}, days = [...(n.diary || [])].sort((a, b) => a.day < b.day ? -1 : 1);
  const day = days.find(x => x.day === app.ui.day) || days.at(-1), today = diaryToday(days.map(x => x.day), app.now, app.zone), at = day && dated(day.day, today);
  const part = (title, items) => items?.length ? html`<h3>${title}</h3><ul>${items.map(x => html`<li>${x}</li>`)}</ul>` : '';
  const blank = '暂无日记。群聊告一段落后，她会自动写下当天的日记。';
  return html`<section class="group" data-key="diary"><header><h2>日记</h2>${said(app, 'diary')}
      ${app.S.rooms.length > 1 ? html`<select class="pick" data-change="room" aria-label="选择群聊">${app.S.rooms.map(r => html`<option value="${r.room}"${attr('selected', r.room === c.room)}>${r.alias}</option>`)}</select>` : html`<small>${c.alias}</small>`}</header>
    <div class="book">
      ${days.length ? html`<div class="book-days" role="tablist" aria-label="日期">${days.map(x => { const t = dated(x.day, today); return html`<button type="button" role="tab" data-key="${x.day}" data-do="day" data-arg="${x.day}" aria-selected="${String(x === day)}"><small>${t.tab}</small><b class="num">${t.d}</b></button>`; })}</div>` : ''}
      ${day ? html`<div class="book-open" data-key="${c.room + day.day}">
        <section class="leaf"><header><b class="num">${at.d}</b><span>${at.m} 月<br>${at.near ? at.near + '，' : ''}${at.week}</span>${day.mood ? html`<em><small>心情</small>${day.mood}</em>` : ''}</header>${part('做过的事', day.did)}</section>
        <section class="leaf">${part('想法', day.views)}${part('约定', day.promises)}</section></div>`
    : html`<div class="book-open" data-key="blank"><section class="leaf"><p>${blank}</p></section><section class="leaf"></section></div>`}
    </div>
    <footer>每个群聊单独记录，这里显示最近 7 天。发言时会参考最近两天的内容。</footer>
    ${days.length ? html`<p class="people-more">${text('清空日记', 'diary-clear', '', {cls: 'bad'})}</p>` : ''}</section>`;
}

const textOf = x => x.text;
/** The line that says most about a person, or the one that was searched for. */
function gist(p, q) {
  p = {...p, into: [...p.into, ...p.into_local.map(textOf)], jokes: p.jokes.map(textOf), with_her: p.with_her.map(textOf), now: list(p.now && textOf(p.now)), note: list(p.note)};
  const word = q.toLocaleLowerCase(), filled = Object.keys(FIELDS).filter(k => p[k].length);
  const hit = word && filled.find(k => p[k].some(x => x.toLocaleLowerCase().includes(word)));
  const key = hit || ['with_her', 'now', 'into', 'jokes', 'note'].find(k => filled.includes(k));
  return key ? (FIELDS[key] ? FIELDS[key] + '：' : '') + p[key].join('、') : '暂无记录';
}
function known(app) {
  const p = app.ui.people || {}, m = app.ui.member, all = p.list || [], q = p.asked || '', several = app.S.rooms.length > 1;
  const shown = app.ui.everyone || all.length <= FIRST + 2 ? all : all.slice(0, FIRST);
  const cell = x => {
    const where = [...x.rooms.map(r => r.alias), x.private ? '私聊' : ''].filter(Boolean).join('、');
    return html`<button type="button" class="item" data-key="${x.id}" data-do="person" data-arg="${x.id}"${attr('aria-current', m?.id === x.id && app.ui.side, 'true')}>${picture(local(x.avatar), x.name, 46)}
      <span class="main"><span class="line"><b class="cut">${x.name || '群友'}</b>${x.affection == null ? '' : html`<time class="num">好感度 ${x.affection}</time>`}</span><small class="cut">${x.match ? `${x.match.where}：${x.match.text}` : gist(x, q)}</small>${several || x.private || !x.use ? html`<small class="cut">${x.use ? where : '未在聊天中使用'}</small>` : ''}</span></button>`;
  };
  const body = !p.list ? p.error ? empty('无法载入', p.error, button('重试', 'people-again')) : waiting()
    : all.length ? html`<div class="people">${shown.map(cell)}</div>${shown.length < all.length ? html`<p class="people-more">${button(`显示其余 ${all.length - shown.length} 人`, 'everyone')}</p>` : ''}`
    : q ? empty('没有结果', `没有与“${q}”匹配的人。`) : empty('暂无记录', '在群聊中互动后，她会自动记录对每个人的印象。');
  return group('认识的人', body, {key: 'people', cls: 'known', aside: html`${p.busy && p.list ? html`<i class="spin"></i>` : ''}${p.list && p.error ? html`<span class="said err">${p.error}</span>` : ''}${all.length || q ? search('搜索名字或印象', 'people-type', p.q || '') : ''}`,
    note: `${all.length >= 200 ? '仅显示最近更新的 200 人，可通过搜索查找其他人。' : ''}已停用印象的人可通过搜索找到。`});
}

function keeping(app) {
  const S = app.S, auto = S.settings.auto, on = S.controls.background, b = app.ws?.budget, spent = b && b.remaining <= 0;
  return group('学习与记忆', html`
    ${toggle(app, 'settings.auto', '自动学习', {sub: auto ? '自动记录群友、写日记、整理旧表情，并自行制作工具。' : '已停止记录群友、写日记、整理旧表情、自行制作工具和主动私聊。'})}
    ${toggle(app, 'controls.background', '记录群友和日记', {disabled: !auto, sub: !auto ? '需要先打开“自动学习”。' : on ? '在群聊空闲时整理。' : '已暂停更新。聊天时仍会参考已有记录。'})}
    ${auto && on && spent ? link('settings/usage', html`<span class="warn">今日记录已暂停</span>`, '', {sub: `“自动改进”的额度已用完，${S.usage.resets_at ? clock(S.usage.resets_at, app.zone) : '明天'} 后继续。`}) : ''}`);
}

async function readPeople(app) {
  const ui = app.ui, p = ui.people ||= {q: ''}, turn = p.turn = (p.turn || 0) + 1, asked = (p.q || '').trim().slice(0, 20);
  p.busy = true;
  app.draw();
  try {
    const out = await app.api('persons', {q: asked});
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
    const S = app.S, called = room => S.rooms.find(r => r.room === room)?.alias, c = S.current && {...S.current, alias: called(S.current.room)};
    return {side: app.ui.side && app.ui.member ? html`${sideBar('')}${memberSide(app)}` : '',
      body: html`<div class="page mem">${c ? html`${diary(app, c)}${known(app)}` : empty('暂无群聊', '加入群聊后，她会开始认识群友并写日记。')}${keeping(app)}</div>`};
  },
  actions: {
    ...memberActions,
    // Ids last for one run of the service, so trying the same one again after a restart cannot work.
    'member-again': app => { app.ui.side = null; app.ui.member = null; readPeople(app); },
    day: (app, el) => { app.ui.day = el.dataset.arg; app.draw(); },
    room: (app, el) => { app.room = el.value; app.ui.day = ''; app.run('diary', () => app.refresh()); },
    'diary-clear': async app => {
      const {room} = app.S.current, alias = app.S.rooms.find(r => r.room === room)?.alias;
      if (await app.confirm({title: `要清空“${alias}”的日记吗？`, text: '以前每一天的日记都会删除，聊天记录和对群友的印象不受影响。此操作无法撤销。', yes: '清空日记', bad: true}))
        app.run('diary', async () => { app.S = await app.api('diary-clear', {room}); }, '已清空');
    },
    person: (app, el) => { app.ui.side = 'person'; openMember(app, {id: el.dataset.arg}); },
    everyone: app => { app.ui.everyone = true; app.draw(); },
    'people-again': readPeople,
    'people-type': (app, el) => { app.ui.people.q = el.value; clearTimeout(timer); timer = setTimeout(() => app.ui.people && readPeople(app), 300); },
  },
};
