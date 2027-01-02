// Where to go next on a phone: the groups, the pages about her, the settings. Each row says one thing that is true now.
import {html, when} from './ui-dom.mjs';
import {icon} from './ui-icons.mjs';
import {empty, group, picture} from './ui-kit.mjs';
import {local} from './ui-bubbles.mjs';
import {ICONS} from './ui-router.mjs';
import {status} from './ui-status.mjs';
import {hers, inUse} from './ui-sea.mjs';
import {readInbox} from './ui-private.mjs';
import {fact, parts} from './ui-sections.mjs';

const MODE = {mute: '已暂停', direct: '点名回复'};
const place = (hash, pic, label, line, end = '', tail = '') => html`<a class="row" href="#${hash}" data-key="${hash}">${pic}<span class="main"><span class="line"><b class="cut">${label}</b>${end}</span>${line ? html`<small class="cut">${line}</small>` : ''}</span>${tail}</a>`;

function rooms(app) {
  const {S} = app, list = [...S.rooms].sort((a, b) => b.latest - a.latest);
  return list.map(r => place('chat/' + r.room, picture(local(r.avatar), r.alias, 52), r.alias,
    r.mode === 'mute' ? '不读取新消息，也不发言' : r.preview ? (r.side === 'self' ? inUse(S).name + '：' : '') + r.preview : '暂无新消息',
    html`${MODE[r.mode] ? html`<em>${MODE[r.mode]}</em>` : ''}<time>${when(r.latest, app.now, app.zone)}</time>`));
}
function dms(app) {
  const box = app.dm?.box, last = box?.contacts[0];
  const pics = box?.contacts.length ? html`<span class="pair">${box.contacts.slice(0, 2).map(c => picture(local(c.avatar), c.name, 34))}</span>` : html`<span class="pic" style="--size:52px">${icon('person')}</span>`;
  return place('private', pics, '私聊', !box ? '' : box.accepting === false ? '已关闭，不回复任何私聊' : last ? `最近联系：${last.name}` : '暂无私聊', last ? html`<time>${when(last.last, app.now, app.zone)}</time>` : '');
}

export default {
  enter(app, route) { if (route.page === 'chat') readInbox(app); },
  tick(app, beat) { if (app.route.page === 'chat' && beat % 3 === 0) readInbox(app); },
  view(app) {
    const {S} = app, {page} = app.route;
    if (page === 'chat') {
      const now = status(S);
      return {body: html`<div class="page dir">${S.rooms.length ? html`<div class="card">${rooms(app)}</div>` : empty(now.head, now.line, html`<a class="btn" href="#settings/system">查看运行状态</a>`)}
        <div class="card">${dms(app)}</div></div>`};
    }
    return {body: html`<div class="page dir">${page === 'her' ? html`<div class="id">${hers(104, app)}<b>${inUse(S).name}</b></div>` : ''}
      ${parts(page).map(([name, pages]) => group(name, pages.map(([id, label]) => place(page + '/' + id, icon(ICONS[id]), label, fact(app, id), '', icon('go', 'go')))))}</div>`};
  },
};
