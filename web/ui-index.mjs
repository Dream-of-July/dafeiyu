// Where to go next on a phone: the groups, the pages about her, the settings. Each row says one thing that is true now.
import {html, clock, when} from './ui-dom.mjs';
import {icon} from './ui-icons.mjs';
import {empty, picture} from './ui-kit.mjs';
import {local} from './ui-bubbles.mjs';
import {ICONS, HER, SETTINGS} from './ui-router.mjs';
import {phaseText, status} from './ui-status.mjs';
import {face} from './ui-sea.mjs';
import {readInbox} from './ui-private.mjs';

const MODE = {mute: '已暂停', direct: '点名回复'};
const place = (hash, pic, label, line, end = '', tail = '') => html`<a class="row" href="#${hash}" data-key="${hash}">${pic}<span class="main"><span class="line"><b class="cut">${label}</b>${end}</span>${line ? html`<small class="cut">${line}</small>` : ''}</span>${tail}</a>`;

/** What each page would tell first. Written from the state, so an unknown fact stays out. */
const FACTS = {
  persona: S => String(S.settings.persona || '').split(/[，。！？,.!?\n]/).slice(0, 2).join('，'),
  voice: S => S.settings.join === 0 ? '没人叫她就不说话' : S.settings.join <= 7 ? '没人叫她时，偶尔才插一句' : S.settings.join >= 20 ? '没人叫她时，有话就说' : '没人叫她时，觉得值得才说',
  rhythm: S => {
    if (S.onlineOverride?.until > S.now) return `临时在线到 ${clock(S.onlineOverride.until, S.settings.timezone)}`;
    const now = clock(S.now, S.settings.timezone), next = S.settings.schedule?.find(([at]) => at > now) || S.settings.schedule?.[0];
    return phaseText(S) + (next ? `，到 ${next[0]}` : '');
  },
  memory: S => {
    const last = S.current?.notes?.diary?.[0], day = last?.day.split('-').map(Number);
    return last ? `日记写到 ${day[1]} 月 ${day[2]} 日${last.mood ? '，心情' + last.mood : ''}` : S.controls.mate ? '还没有写过日记' : '群友模式关着，没在写日记';
  },
  emoji: S => S.controls.stickers === 'off' ? '现在不发表情' : `收着 ${S.stickers || 0} 张`,
  interests: S => S.settings.share ? '刷到有意思的会分享到群里' : '只自己看，不往群里分享',
  chats: S => S.rooms.length ? `${S.rooms.length} 个群` : '还没有选群',
  usage: S => {
    const u = S.usage || {}, share = Math.max(u.daily_calls ? u.calls / u.daily_calls : 0, u.daily_tokens ? u.charged_tokens / u.daily_tokens : 0);
    return u.daily_calls === 0 || u.daily_tokens === 0 ? '每日额度是 0，她不会说话' : `今天用了 ${Math.min(100, Math.round(share * 100))}%`;
  },
  model: S => {
    const m = S.modelLink;
    if (!m) return S.session?.model || '';
    if (m.available === false) return '没连上';
    if (m.selected === 'blocked') return '还没授权';
    return m.selected === 'subscription' ? '用的是 ChatGPT 订阅' : S.apiProfiles?.find(p => p.id === S.controls.apiProfile)?.name || '按用量付费';
  },
  groups: S => {
    const can = [['moderateMute', '禁言'], ['moderateRecall', '撤回'], ['moderateRelease', '解除禁言']].filter(([k]) => S.controls[k]).map(([, t]) => t);
    return S.current?.moderation?.enabled === false ? '关着' : can.length ? '可以' + can.join('、') : '什么都不能做';
  },
  phone: S => {
    const p = S.phones;
    return !p ? '' : !p.on ? '关着' : p.state !== 'open' ? '打开着，现在这个 WiFi 用不了' : p.count ? `${p.count} 台手机可以用` : '打开着，等手机来连';
  },
  system: S => S.restart?.probation?.running ? '刚更新过，正在观察' : S.version ? '版本 ' + S.version : '',
};

function rooms(app) {
  const {S} = app, list = [...S.rooms].sort((a, b) => b.latest - a.latest);
  return list.map(r => place('chat/' + r.room, picture(local(r.avatar), r.alias, 52), r.alias,
    r.mode === 'mute' ? '她不说话，也不看新消息' : r.preview ? (r.side === 'self' ? '大肥鱼：' : '') + r.preview : '还没有新消息',
    html`${MODE[r.mode] ? html`<em>${MODE[r.mode]}</em>` : ''}<time>${when(r.latest, app.now, app.zone)}</time>`));
}
function dms(app) {
  const box = app.dm?.box, last = box?.contacts[0];
  const pics = box?.contacts.length ? html`<span class="pair">${box.contacts.slice(0, 2).map(c => picture(local(c.avatar), c.name, 34))}</span>` : html`<span class="pic" style="--size:52px">${icon('person')}</span>`;
  return place('private', pics, '私聊', !box ? '' : box.accepting === false ? '关着，谁来找她都不回' : last ? `最近是${/^[\u4e00-\u9fff]/.test(last.name) ? '' : ' '}${last.name}` : '还没有人私聊过她', last ? html`<time>${when(last.last, app.now, app.zone)}</time>` : '');
}

export default {
  enter(app, route) { if (route.page === 'chat') readInbox(app); },
  tick(app, beat) { if (app.route.page === 'chat' && beat % 3 === 0) readInbox(app); },
  view(app) {
    const {S} = app, {page} = app.route;
    if (page === 'chat') {
      const now = status(S);
      return {body: html`<div class="page dir">${S.rooms.length ? html`<div class="card">${rooms(app)}</div>` : empty(now.head, now.line, html`<a class="btn" href="#settings/system">到「维护」里看看</a>`)}
        <div class="card">${dms(app)}</div></div>`};
    }
    const pages = page === 'her' ? HER : SETTINGS;
    return {body: html`<div class="page dir">${page === 'her' ? html`<div class="id">${face(104, app.look)}<b>大肥鱼</b></div>` : ''}
      <div class="card">${pages.map(([id, name]) => place(page + '/' + id, icon(ICONS[id]), name, FACTS[id](S), '', icon('go', 'go')))}</div></div>`};
  },
};
