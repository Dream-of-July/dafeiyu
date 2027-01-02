// Home: how she is right now, what needs a decision, and what she said last.
import {html, num, when} from './ui-dom.mjs';
import {fold, picture, said} from './ui-kit.mjs';
import {icon} from './ui-icons.mjs';
import {status} from './ui-status.mjs';
import {SETTINGS, pathOf} from './ui-router.mjs';
import {broken, photos, words as spokenWords} from './ui-bubbles.mjs';
import {todoRows} from './ui-todos.mjs';
import {firstWord, picking, readSetup, setupActions, setupTick, setupView, waiting} from './ui-setup.mjs';
import {viewed} from './ui-cast.mjs';
import {fresh, lookForUpdate, short} from './ui-update.mjs';
import {share} from './ui-spend.mjs';

/** Her latest lines in one group, each with the message that made her speak. */
export function spoken(room, lines) {
  const byId = new Map(lines.map(l => [l.mid, l])), turns = [];
  for (const l of lines) {
    if (l.side !== 'self' || l.kind === 'history' || l.recalled || !l.body && !l.images?.length) continue;
    const cause = l.cause || l.trigger || '', last = turns.at(-1);
    if (last && last.cause === cause && cause && l.ts - last.ts < 120) { last.lines.push(l); last.ts = l.ts; continue; }
    turns.push({room, cause, ts: l.ts, lines: [l], from: byId.get(cause)});
  }
  return turns;
}

/** The frozen synthetic preview service still supplies full snapshots. */
export function previewApi(api) {
  return Object.assign(async (route, body) => {
    if (route !== 'home-peek') return api(route, body);
    const state = await api('state', body);
    return {turns: spoken(body.room, state.current?.lines || []).sort((a, b) => b.ts - a.ts).slice(0, 6)};
  }, api);
}

/** Other groups come one by one, and again only when something was said there. */
async function peek(app) {
  if (!app.S) return;
  app.peeks ||= new Map();
  for (const r of app.S.rooms) {
    const version = [r.latest, r.sent, r.preview].join(), had = app.peeks.get(r.room);
    if (r.room === app.S.current?.room || had?.version === version && app.now - had.at < 60) continue;
    try { app.peeks.set(r.room, {version, at: app.now, turns: (await app.api('home-peek', {room: r.room})).turns || []}); } catch { return; }
    app.draw();
  }
}
const recent = app => app.S.rooms.flatMap(r => r.room === app.S.current?.room ? spoken(r, app.S.current.lines) : (app.peeks?.get(r.room)?.turns || []).map(t => ({...t, room: r}))).sort((a, b) => b.ts - a.ts).slice(0, 6);

const words = l => !l ? '' : l.recalled ? '撤回了一条消息' : spokenWords(l) || (l.images?.length ? '发送了一张图片' : l?.parts?.[0]?.label || '');
/** One of her messages: the pictures themselves, and her words if there are any. */
const hers = l => {
  const pics = photos(l).filter(src => !broken.has(src)), text = pics.length ? spokenWords(l) : words(l);
  return html`${pics.map(src => html`<span class="photo" data-key="${src}"><img src="${src}" alt="图片" loading="lazy" decoding="async"></span>`)}${text ? html`<span>${text}</span>` : ''}`;
};
const talk = (app, t) => html`<a class="talk" href="#chat/${t.room.room}/${t.lines[0].mid}" data-key="${t.lines[0].mid}">
  ${t.from ? html`<span class="talk-from">${picture(t.from.avatar, t.from.name, 24)}<span class="cut"><b>${t.from.name}</b> ${words(t.from)}</span></span>` : ''}
  <span class="talk-her">${t.lines.map(hers)}</span>
  <small>${t.room.alias}，${when(t.ts, app.now, app.zone)}</small></a>`;

const WAY = {voice: '查看作息', chats: '恢复群聊'};

export default {
  title: '首页',
  enter(app) { readSetup(app); lookForUpdate(app); return peek(app); },
  tick(app) { setupTick(app); return peek(app); },
  her: app => picking(app) ? viewed(app) : null,
  actions: setupActions,
  unsaved: app => waiting(app) && Boolean(app.choice?.groups.size),
  view(app) {
    if (waiting(app)) { const [first] = recent(app); return setupView(app, first && talk(app, first)); }
    if (app.S.wiring === 'missing' && app.setup === undefined && !app.phone) return {flush: true, alone: true, body: html`<div class="boot"><i class="spin"></i></div>`};
    const S = app.S, now = status(S), list = todoRows(app), turns = recent(app), u = S.usage;
    const more = now.also.length ? html`<p class="hero-also">${icon('warn')}${now.also.join('，')}</p>` : '';
    const pause = html`<button type="button" class="${S.paused ? 'btn go big' : 'clear'}" data-lens data-do="pause">${S.paused ? '恢复发言' : '暂停发言'}</button>`;
    const ways = (now.ways || []).map(id => html`<a class="clear" data-lens href="#${pathOf(id)}">${WAY[id] || `打开“${SETTINGS.find(x => x[0] === id)[1]}”`}</a>`);
    return {flush: true, body: html`<div class="open">
        <section class="hero"><h2>${now.head}</h2><p>${now.line}</p>${more}<div class="hero-act">${pause}${ways}${said(app, 'pause')}</div></section>
        ${list.length ? html`<section class="group"><header><h2>待处理</h2></header><div class="block clear">${list.slice(0, 3)}${list.length > 3 ? fold(`另外 ${list.length - 3} 项`, list.slice(3), {key: 'more-todos'}) : ''}</div></section>` : ''}
        <section class="group"><header><h2>最近发言</h2></header><div class="block clear">${turns.length ? turns.map(t => talk(app, t)) : html`<div class="row"><span class="main">${app.begun && now.tone === 'ok' && !now.ways && firstWord(app) || '今天暂无发言。'}</span></div>`}</div></section>
        <section class="group"><div class="block clear">${fresh(app) ? html`<a class="row" href="#settings/system" data-key="update"><span class="main">大肥鱼 ${short(app.news.version)} 可供更新</span>${icon('go', 'go')}</a>` : ''}<a class="row" href="#settings/usage" data-key="usage"><span class="main">今日额度已用 ${num(Math.min(100, Math.round(share(u) * 100)))}%</span>${icon('go', 'go')}</a></div></section>
      </div>`};
  },
};
