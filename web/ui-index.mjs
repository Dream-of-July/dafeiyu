// Where to go next on a phone: the groups, the pages about her, the settings. Each row says one thing that is true now.
import {html, clock, when} from './ui-dom.mjs';
import {icon} from './ui-icons.mjs';
import {empty, picture} from './ui-kit.mjs';
import {local} from './ui-bubbles.mjs';
import {ICONS, HER, SETTINGS} from './ui-router.mjs';
import {phaseText, status} from './ui-status.mjs';
import {face} from './ui-sea.mjs';
import {readInbox} from './ui-private.mjs';
import {fresh, short} from './ui-update.mjs';

const MODE = {mute: '已暂停', direct: '点名回复'};
const place = (hash, pic, label, line, end = '', tail = '') => html`<a class="row" href="#${hash}" data-key="${hash}">${pic}<span class="main"><span class="line"><b class="cut">${label}</b>${end}</span>${line ? html`<small class="cut">${line}</small>` : ''}</span>${tail}</a>`;

/** What each page would tell first. Written from the state, so an unknown fact stays out. */
const FACTS = {
  persona: S => String(S.settings.persona || '').split(/[，。！？,.!?\n]/).slice(0, 2).join('，'),
  voice: S => S.settings.join === 0 ? '仅在被叫到时回复' : S.settings.join <= 7 ? '较少主动发言' : S.settings.join >= 20 ? '经常主动发言' : '适度主动发言',
  rhythm: S => {
    if (S.onlineOverride?.until > S.now) return `临时在线至 ${clock(S.onlineOverride.until, S.settings.timezone)}`;
    const now = clock(S.now, S.settings.timezone), next = S.settings.schedule?.find(([at]) => at > now) || S.settings.schedule?.[0];
    return phaseText(S) + (next ? `，至 ${next[0]}` : '');
  },
  memory: S => {
    const last = S.current?.notes?.diary?.[0], day = last?.day.split('-').map(Number);
    return last ? `日记更新至 ${day[1]} 月 ${day[2]} 日${last.mood ? '，心情：' + last.mood : ''}` : '暂无日记';
  },
  emoji: S => S.controls.stickers === 'off' ? '不发送表情' : `已收集 ${S.stickers || 0} 张`,
  interests: S => S.settings.share ? '将感兴趣的内容分享到群聊' : '仅浏览，不分享',
  chats: S => S.rooms.length ? `${S.rooms.length} 个群聊` : '未选择群聊',
  usage: S => {
    const u = S.usage || {}, share = Math.max(u.daily_calls ? u.calls / u.daily_calls : 0, u.daily_tokens ? u.charged_tokens / u.daily_tokens : 0);
    return u.daily_calls === 0 || u.daily_tokens === 0 ? '每日额度为 0，已停止回复' : `今日已用 ${Math.min(100, Math.round(share * 100))}%`;
  },
  model: S => {
    const m = S.modelLink;
    if (!m) return S.session?.model || '';
    if (m.available === false) return '未连接';
    if (m.selected === 'blocked') return '未授权';
    return m.selected === 'subscription' ? 'ChatGPT 订阅' : S.apiProfiles?.find(p => p.id === S.controls.apiProfile)?.name || '付费接口';
  },
  groups: S => {
    const can = [['moderateMute', '禁言'], ['moderateRecall', '撤回'], ['moderateRelease', '解除禁言']].filter(([k]) => S.controls[k]).map(([, t]) => t);
    return S.current?.moderation?.enabled === false ? '已关闭' : can.length ? '可' + can.join('、') : '未启用任何操作';
  },
  phone: S => {
    const p = S.phones;
    return !p ? '' : !p.on ? '已关闭' : p.state !== 'open' ? '已打开，在当前 Wi-Fi 下不可用' : p.count ? `${p.count} 台手机已配对` : '已打开，等待配对';
  },
  system: S => S.restart?.probation?.running ? '已更新，正在检查运行情况' : S.version ? '版本 ' + S.version : '',
};

function rooms(app) {
  const {S} = app, list = [...S.rooms].sort((a, b) => b.latest - a.latest);
  return list.map(r => place('chat/' + r.room, picture(local(r.avatar), r.alias, 52), r.alias,
    r.mode === 'mute' ? '不读取新消息，也不发言' : r.preview ? (r.side === 'self' ? '大肥鱼：' : '') + r.preview : '暂无新消息',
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
      return {body: html`<div class="page dir">${S.rooms.length ? html`<div class="card">${rooms(app)}</div>` : empty(now.head, now.line, html`<a class="btn" href="#settings/system">打开“维护”</a>`)}
        <div class="card">${dms(app)}</div></div>`};
    }
    const pages = page === 'her' ? HER : SETTINGS;
    return {body: html`<div class="page dir">${page === 'her' ? html`<div class="id">${face(104, app.look)}<b>大肥鱼</b></div>` : ''}
      <div class="card">${pages.map(([id, name]) => place(page + '/' + id, icon(ICONS[id]), name, id === 'system' && fresh(app) ? `${short(app.news.version)} 可供更新` : FACTS[id](S), '', icon('go', 'go')))}</div></div>`};
  },
};
