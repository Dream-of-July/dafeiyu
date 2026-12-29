// The two ways around: the sidebar of a wide window and the tabs of a phone.
import {html, attr} from './ui-dom.mjs';
import {icon} from './ui-icons.mjs';
import {picture} from './ui-kit.mjs';
import {HER, ICONS, SETTINGS} from './ui-router.mjs';
import {status} from './ui-status.mjs';
import {hers, inUse} from './ui-sea.mjs';
import {unread} from './ui-talk-log.mjs';
import {todos} from './ui-todos.mjs';
import {fresh} from './ui-update.mjs';

export function nav(app) {
  const S = app.S, now = status(S), here = app.route, count = todos(app).length;
  const entry = (hash, label, pic, mark = '') => html`<a class="nav" href="#${hash}"${attr('aria-current', here.hash === hash || here.hash.startsWith(hash + '/') && hash !== 'chat', 'page')}>${pic}<span class="cut">${label}</span>${mark ? html`<em>${mark}</em>` : ''}</a>`;
  const rooms = [...S.rooms].sort((a, b) => a.room < b.room ? -1 : 1);
  return html`<a class="her" href="#home">${hers(44, app)}<span class="cut"><b>${inUse(S).name}</b><small class="cut ${now.tone}">${now.short}</small></span></a>
    <i class="nav-pill"></i>
    ${entry('home', '首页', icon('home'), count || '')}
    <span class="nav-head">聊天</span>
    ${rooms.map(r => entry('chat/' + r.room, r.alias, picture(r.avatar, r.alias, 20), r.mode === 'mute' ? icon('pause') : r.mode === 'direct' ? icon('at') : ''))}
    ${entry('private', '私聊', icon('person'))}
    <span class="nav-head">她</span>
    ${HER.map(([id, name]) => entry('her/' + id, name, icon(ICONS[id])))}
    ${entry('skills', '能力', icon('tool'), unread(app) || '')}
    <span class="nav-head">设置</span>
    ${SETTINGS.map(([id, name]) => entry('settings/' + id, name, icon(ICONS[id]), id === 'system' && fresh(app) ? html`<span class="vh">有新版本</span><i class="dot"></i>` : ''))}`;
}

export function tabs(app) {
  const count = todos(app).length, news = unread(app);
  return [['home', '首页', 'home'], ['chat', '聊天', 'chat'], ['her', '她', 'face'], ['skills', '能力', 'tool'], ['settings', '设置', 'gear']].map(([id, label, pic]) =>
    html`<a href="#${id}"${attr('aria-current', app.route.page === id || id === 'chat' && app.route.page === 'private', 'page')}>${icon(pic)}${label}${id === 'home' && count ? html`<em>${count}</em>` : id === 'skills' && news ? html`<em>${news}</em>` : ''}</a>`);
}
