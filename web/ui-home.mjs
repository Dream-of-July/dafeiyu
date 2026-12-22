// Home: how she is right now, what needs a decision, and what she said last.
import {html, num, when} from './ui-dom.mjs';
import {fold, picture, said} from './ui-kit.mjs';
import {icon} from './ui-icons.mjs';
import {status} from './ui-status.mjs';
import {SETTINGS} from './ui-router.mjs';
import {words as spokenWords} from './ui-bubbles.mjs';
import {todoList} from './ui-todos.mjs';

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

/** Other groups come one by one, and again only when something was said there. */
async function peek(app) {
  app.peeks ||= new Map();
  for (const r of app.S.rooms) {
    const version = [r.latest, r.sent].join();
    if (r.room === app.S.current?.room || app.peeks.get(r.room)?.version === version) continue;
    try { app.peeks.set(r.room, {version, lines: (await app.api('state', {room: r.room})).current?.lines || []}); } catch { return; }
    app.draw();
  }
}
const recent = app => app.S.rooms.flatMap(r => spoken(r, r.room === app.S.current?.room ? app.S.current.lines : app.peeks?.get(r.room)?.lines || [])).sort((a, b) => b.ts - a.ts).slice(0, 6);

const words = l => !l ? '' : l.recalled ? '撤回了一条消息' : spokenWords(l) || (l.images?.length ? '发了一张图' : l?.parts?.[0]?.label || '');
const talk = (app, t) => html`<a class="talk" href="#chat/${t.room.room}/${t.lines[0].mid}" data-key="${t.lines[0].mid}">
  ${t.from ? html`<span class="talk-from">${picture(t.from.avatar, t.from.name, 24)}<span class="cut"><b>${t.from.name}</b> ${words(t.from)}</span></span>` : ''}
  <span class="talk-her">${t.lines.map(l => html`<span>${words(l)}</span>`)}</span>
  <small>${t.room.alias}，${when(t.ts, app.now, app.zone)}</small></a>`;

export default {
  title: '首页',
  enter: peek,
  tick: peek,
  view(app) {
    const S = app.S, now = status(S), list = todoList(app), turns = recent(app), u = S.usage;
    const share = Math.max(u.daily_calls ? u.calls / u.daily_calls : 0, u.daily_tokens ? u.charged_tokens / u.daily_tokens : 0);
    const more = now.also.length ? html`<p class="hero-also">${icon('warn')}${now.also.join('，')}</p>` : '';
    const pause = html`<button type="button" class="${S.paused ? 'btn go big' : 'clear'}" data-lens data-do="pause">${S.paused ? '恢复发言' : '暂停发言'}</button>`;
    const ways = (now.ways || []).map(id => html`<a class="clear" data-lens href="#settings/${id}">去「${SETTINGS.find(x => x[0] === id)[1]}」</a>`);
    return {flush: true, body: html`<div class="open">
        <section class="hero"><h2>${now.head}</h2><p>${now.line}</p>${more}<div class="hero-act">${pause}${ways}${said(app, 'pause')}</div></section>
        ${list.length ? html`<section class="group"><header><h2>要你决定</h2></header><div class="block clear">${list.slice(0, 3)}${list.length > 3 ? fold(`还有 ${list.length - 3} 件`, list.slice(3), {key: 'more-todos'}) : ''}</div></section>` : ''}
        <section class="group"><header><h2>她刚说的</h2></header><div class="block clear">${turns.length ? turns.map(t => talk(app, t)) : html`<div class="row"><span class="main">她今天还没说话。</span></div>`}</div></section>
        <section class="group"><div class="block clear"><a class="row" href="#settings/usage"><span class="main">${list.length ? '' : '没有要你决定的事。'}今天用了额度的 ${num(Math.min(100, Math.round(share * 100)))}%</span>${icon('go', 'go')}</a></div></section>
      </div>`};
  },
};
