// What 角色 and 设置 hold, as a list: a page of its own on a phone, the second column of a wide window. Each row says one thing that is true now.
import {html, attr, clock} from './ui-dom.mjs';
import {icon} from './ui-icons.mjs';
import {present} from './ui-model-facts.mjs';
import {GROUPS, HER, ICONS, SETTINGS, title} from './ui-router.mjs';
import {phaseText} from './ui-status.mjs';
import {halted, share} from './ui-spend.mjs';
import {fresh, short} from './ui-update.mjs';

/** What each page would tell first. Written from the state, so an unknown fact stays out. */
const FACTS = {
  persona: S => String(S.settings.persona || '').split(/[，。！？,.!?\n]/).slice(0, 2).join('，'),
  voice: S => {
    const often = S.settings.join === 0 ? '仅点名回复' : S.settings.join <= 7 ? '较少发言' : S.settings.join >= 20 ? '较多发言' : '适中发言';
    if (S.onlineOverride?.until > S.now) return `${often}，临时在线至 ${clock(S.onlineOverride.until, S.settings.timezone)}`;
    const now = clock(S.now, S.settings.timezone), next = S.settings.schedule?.find(([at]) => at > now) || S.settings.schedule?.[0];
    return `${often}，${phaseText(S)}${next ? `，至 ${next[0]}` : ''}`;
  },
  memory: S => {
    const last = S.current?.notes?.diary?.[0], day = last?.day.split('-').map(Number);
    return last ? `日记更新至 ${day[1]} 月 ${day[2]} 日${last.mood ? '，心情：' + last.mood : ''}` : '暂无日记';
  },
  emoji: S => S.controls.stickers === 'off' ? '不发送表情' : `已收集 ${S.stickers || 0} 张`,
  interests: S => S.settings.share ? '将感兴趣的内容分享到群聊' : '仅浏览，不分享',
  chats: S => S.rooms.length ? `${S.rooms.length} 个群聊` : '未选择群聊',
  usage: S => {
    const u = S.usage || {};
    return halted(u) ? '每日额度为 0，已停止回复' : `今日已用 ${Math.min(100, Math.round(share(u) * 100))}%`;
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
  system: (S, app) => {
    if (fresh(app)) return `${short(app.news.version)} 可供更新`;
    if (S.restart?.probation?.running) return '已更新，正在检查运行情况';
    const bad = [!S.connected || S.wiring && S.wiring !== 'ready', S.modelLink && present(app).tone === 'bad', ...[S.alarm].flat()].filter(Boolean).length;
    return bad ? `${bad} 项异常` : '运行正常';
  },
};
export const fact = (app, id) => FACTS[id](app.S, app);
/** [[heading, [[id, name], …]], …] */
export const parts = page => page === 'her' ? [['', HER]] : GROUPS.map(([name, ids]) => [name, ids.map(id => SETTINGS.find(x => x[0] === id))]);

/** The second column. */
export function column(app) {
  const {page, part} = app.route;
  return html`<div class="list-head"><h2>${title({page, part: ''})}</h2></div><nav class="sections" aria-label="${title({page, part: ''})}">${parts(page).map(([name, pages]) => html`${name ? html`<h3 class="list-part">${name}</h3>` : ''}
    <div class="folks">${pages.map(([id, label]) => html`<a class="item" href="#${page}/${id}" data-key="${id}"${attr('aria-current', id === part, 'true')}>${icon(ICONS[id])}<span class="main"><b class="cut">${label}</b><small class="cut">${fact(app, id)}</small></span>${id === 'system' && fresh(app) ? html`<i class="dot"></i>` : ''}</a>`)}</div>`)}</nav>`;
}
