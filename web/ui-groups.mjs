// 群管理: may she keep order, how far, who is muted now, what she did, and how she takes part in each group.
import {html, attr, clock, when} from './ui-dom.mjs';
import {button, empty, group, picture, said, stepper, text, toggle} from './ui-kit.mjs';
import {icon} from './ui-icons.mjs';
import {local} from './ui-bubbles.mjs';
import {face} from './ui-sea.mjs';

const MODES = [['auto', '自然参与'], ['direct', '点名回复'], ['mute', '暂停']];
const WHY = {工作台请求: '由你解除', 心情冷却: '已平复情绪', 本人道歉: '对方已道歉', 持续辱骂: '持续辱骂', 明显辱骂: '辱骂', 恶意刷屏: '刷屏', 骚扰: '骚扰', 群聊请求: '群友提出'};
const FIRST = 6;

/** The state only carries one group in full, so the others are read one by one and kept while the page is open. */
async function scan(app) {
  const ui = app.ui;
  if (ui.scanning || !app.S) return;
  const seen = ui.seen ||= {};
  ui.scanning = true;
  for (const r of app.S.rooms) {
    if (r.room === app.S.current?.room) continue;
    try { seen[r.room] = (await app.api('state', {room: r.room})).current?.moderation; } catch { seen[r.room] ||= null; }
    if (ui !== app.ui) return;
    app.draw();
  }
  ui.scanning = false;
}
/** 还有 3 分钟，21:51 自动解除 */
export const freed = (app, until) => `剩余 ${Math.max(1, Math.ceil((until - app.now) / 60))} 分钟，${clock(until, app.zone)} 自动解除`;
const orderIn = (app, room) => room === app.S.current?.room ? app.S.current.moderation : app.ui.seen?.[room];

/** What she may do in one group, or why nothing happens there. */
function standing(app, r, on) {
  const S = app.S, c = S.controls, m = orderIn(app, r.room);
  if (!on) return '';
  if (!S.connected) return ['未连接 QQ，暂时无法管理', ''];
  if (r.mode === 'mute') return ['已暂停，不管理此群聊', ''];
  if (!c.moderateMute && !c.moderateRecall && !c.moderateRelease) return ['未启用任何操作', ''];
  if (!m) return [m === null ? '无法获取她在此群聊的身份' : '正在检查管理员权限', ''];
  return {owner: ['她是群主，可以管理', 'ok-text'], admin: ['她是管理员，可以管理', 'ok-text'], member: ['她不是管理员，只能撤回自己的消息', 'warn']}[m.role] || ['尚未确认管理员权限，确认后才会管理他人', ''];
}

function warden(app, on) {
  const ready = !!app.S.current?.moderation, able = app.S.rooms.some(r => ['owner', 'admin'].includes(orderIn(app, r.room)?.role));
  const c = app.S.controls, does = [c.moderateMute && '禁言', c.moderateRelease && '解除禁言', c.moderateRecall && '撤回消息'].filter(Boolean);
  const doing = does.length ? `群友可以让她${does.join('、')}，她也会自行处理辱骂和刷屏。` : '未启用任何操作。';
  const line = !ready ? '无法获取群管理状态。' : !on ? '不会禁言成员，也不会撤回消息。' : app.S.paused ? '发言已暂停，恢复后才会管理群聊。' : able ? doing : '她在各群聊中都不是管理员，只能撤回自己的消息。';
  return html`<label class="warden ${on ? 'on' : ''}" data-key="warden">${face(72, on ? 'focus' : app.look)}<span class="main"><b>群管理</b><small>${line}</small><small>适用于所有群聊。</small>${said(app, 'govern')}</span>
    <input class="switch" type="checkbox" role="switch" data-change="govern" aria-label="群管理"${attr('checked', on)}${attr('disabled', !ready || app.note('govern').busy)}></label>`;
}

function rules(app, on) {
  const s = app.S.settings.moderation || {}, most = s.muteMaxMinutes;
  return html`<div class="rules ${on ? '' : 'resting'}" data-key="rules"${attr('inert', !on)}>
    ${group('允许的操作', html`
      ${toggle(app, 'controls.moderateMute', '禁言', {sub: '群友提出时执行。有人辱骂她且她真正生气时，也会自行禁言。'})}
      ${toggle(app, 'controls.moderateRecall', '撤回消息', {sub: '群友提出时执行。遇到辱骂、骚扰，或同一内容重复 3 次时，也会自行撤回。'})}
      ${toggle(app, 'controls.moderateRelease', '解除禁言', {sub: '群友提出时执行，包括其他管理员设置的禁言。对于她自行设置的禁言，对方道歉或她情绪平复后也会解除。'})}`, {key: 'may'})}
    ${group('限制', html`
      ${stepper(app, 'settings.moderation.muteMaxMinutes', '单次禁言上限', {min: 1, max: 10, value: most, unit: '分钟', sub: `群友未说明时长时，按此上限禁言。${most > 2 ? `她自行禁言时，首次为 2 分钟，同一天内再次违规时为 ${Math.min(5, most)} 分钟。` : ''}`})}
      ${stepper(app, 'settings.moderation.perPersonDaily', '每人每天操作上限', {min: 1, max: 20, unit: '次'})}
      ${stepper(app, 'settings.moderation.perHour', '每小时操作上限', {min: 1, max: 60, coarse: 10, unit: '次', sub: '所有群聊合计，包括解除禁言，不包括撤回她自己的消息。'})}`, {key: 'limits'})}
  </div>`;
}

const everywhere = (app, pick) => app.S.rooms.flatMap(r => (orderIn(app, r.room)?.[pick] || []).map(x => ({...x, room: r})));
function muted(app, on) {
  const list = everywhere(app, 'active').filter(x => x.until > app.now).sort((a, b) => a.until - b.until);
  if (!list.length) return on ? group('禁言中的成员', html`<div class="row"><span class="main quiet-line">无</span></div>`, {key: 'muted'}) : '';
  return group('禁言中的成员', list.map(m => {
    const key = 'free-' + m.id;
    return html`<div class="row" data-key="${m.id}">${picture('', m.name || '群', 34)}<span class="main">${m.name || '一位群友'}<small>${m.room.alias}，${freed(app, m.until)}</small></span>${said(app, key)}${on && m.can_release ? button('解除', 'free', m.id, {busy: app.note(key).busy}) : ''}</div>`;
  }), {key: 'muted', note: on ? list.some(m => !m.can_release) ? '没有“解除”按钮的禁言将在到期后自动解除。' : '' : '群管理已关闭，无法在此解除。禁言将在到期后自动解除。'});
}

function places(app, on) {
  return group('各群聊的参与方式', app.S.rooms.map(r => {
    const key = 'mode-' + r.room, [words, tone] = standing(app, r, on) || [];
    return html`<div class="row place-row" data-key="${r.room}">${picture(local(r.avatar), r.alias, 38)}<span class="main"><b class="cut">${r.alias}</b>${words ? html`<small class="${tone}">${words}</small>` : ''}${said(app, key)}</span>
      <span class="seg" role="radiogroup" aria-label="在“${r.alias}”中的参与方式">${MODES.map(([v, name]) => html`<label><input type="radio" name="${key}" value="${v}" data-change="mode" data-arg="${r.room}"${attr('checked', r.mode === v)}${attr('disabled', app.note(key).busy)}><span>${name}</span></label>`)}</span></div>`;
  }), {key: 'places', note: html`自然参与：由她自行决定何时发言。点名回复：仅在提到她或回复她时发言。暂停：不读取新消息，也不发言。`, aside: html`<a class="text" href="#settings/chats">选择群聊</a>`});
}

const length = s => [s >= 60 && Math.floor(s / 60) + ' 分钟', s % 60 && s % 60 + ' 秒'].filter(Boolean).join(' ');
const PAST = {mute: x => `禁言 ${x.seconds ? length(x.seconds) : ''}`.trim(), recall: () => '撤回一条消息', release: () => '解除禁言'};
const MARK = {sent: ['check', ''], unknown: ['info', '已提交，结果未知'], blocked: ['close', '未执行。可能是权限不足、已超时或已达操作上限']};
function lately(app, on) {
  const all = everywhere(app, 'recent').sort((a, b) => b.at - a.at), shown = app.ui.all ? all : all.slice(0, FIRST);
  if (!all.length) return on ? group('最近操作', html`<div class="row"><span class="main quiet-line">最近两天没有操作。</span></div>`, {key: 'lately'}) : '';
  return group('最近操作', html`${shown.map(x => {
    const [pic, note] = MARK[x.status] || MARK.unknown, why = WHY[x.reason] || (x.status === 'blocked' ? '' : x.reason);
    return html`<div class="row" data-key="${x.id}"><span class="work-mark ${x.status === 'sent' ? 'confirmed' : x.status}">${icon(pic)}</span><span class="main">${(PAST[x.action] || (() => '执行了操作'))(x)}${why ? html`<span class="because">${why}</span>` : ''}<small>${[x.room.alias, note].filter(Boolean).join('，')}</small></span><span class="value">${when(x.at, app.now, app.zone)}</span></div>`;
  })}${all.length > shown.length ? html`<div class="row">${text(`显示其余 ${all.length - shown.length} 条`, 'all')}</div>` : ''}`, {key: 'lately'});
}

export default {
  title: '群管理',
  enter: scan,
  tick(app, beat) { if (beat % 6 === 0 || !app.ui.seen) scan(app); },
  view(app) {
    const S = app.S, on = !!S.current?.moderation?.enabled;
    if (!S.rooms.length) return {body: html`<div class="page">${S.connected ? empty('暂无群聊', '请先将她的账号加入 QQ 群，再选择要参与的群聊。', html`<a class="btn" href="#settings/chats">选择群聊</a>`) : empty('暂无群聊', '未连接 QQ，无法获取群聊列表。', html`<a class="btn" href="#settings/system">查看 QQ 状态</a>`)}</div>`};
    return {body: html`<div class="page keeping">
      ${S.paused ? html`<p class="halt">${icon('pause')}<span>发言已暂停，所有群聊均不回复，也不执行群管理。</span>${said(app, 'pause')}${text('恢复发言', 'pause')}</p>` : ''}
      ${warden(app, on)}
      ${muted(app, on)}
      ${on || !S.current?.moderation ? '' : html`<p class="quiet" data-key="off">打开群管理后，可更改以下设置。</p>`}
      ${rules(app, on)}
      ${lately(app, on)}
      ${places(app, on)}
    </div>`};
  },
  actions: {
    all(app) { app.ui.all = true; app.draw(); },
    async govern(app, el) {
      const enabled = el.checked;
      const ok = await app.confirm(enabled ? {title: '要打开群管理吗？', text: '适用于所有群聊。她需要是管理员，才能禁言成员或撤回他人的消息。正在生成的回复将取消。', yes: '打开'}
        : {title: '要关闭群管理吗？', text: '适用于所有群聊。正在生成的回复将取消。现有禁言将在到期后自动解除，且无法在此提前解除。', yes: '关闭', bad: true});
      if (!ok) return app.draw();
      await app.run('govern', async () => {
        try { app.S = await app.api('govern', {room: app.S.current.room, enabled}); }
        catch (e) { throw Error(/检查参数/.test(e.message) ? '群管理规则文件缺失或已被修改。请在“维护”中重新启动后再试。' : e.message); }
      }, enabled ? '已打开' : '已关闭');
      scan(app);
    },
    mode: (app, el) => app.run('mode-' + el.dataset.arg, async () => {
      const r = app.S.rooms.find(x => x.room === el.dataset.arg), old = r.mode;
      r.mode = el.value;
      try { await app.api('mode', {room: r.room, mode: el.value}); } catch (e) { r.mode = old; throw e; }
      await app.refresh();
    }, '已保存').then(() => scan(app)),
    async free(app, el) {
      const m = everywhere(app, 'active').find(x => x.id === el.dataset.arg);
      if (!m) return app.draw();
      if (!await app.confirm({title: `要解除${m.name ? `对${m.name}` : '此人'}的禁言吗？`, text: `对方可立即在“${m.room.alias}”中发言，群成员可以看到。`, yes: '解除禁言'})) return;
      await app.run('free-' + m.id, async () => {
        await app.api('release-mute', {room: m.room.room, id: m.id});
        // QQ answers a moment later, so look again before calling it done.
        await new Promise(done => setTimeout(done, 1500));
        await Promise.all([app.refresh(), scan(app)]);
      });
      const key = 'free-' + m.id;
      if (!app.note(key).error && everywhere(app, 'active').some(x => x.id === m.id)) { app.notes.set(key, {wait: '已提交，等待 QQ 确认'}); app.draw(); }
    },
  },
};
