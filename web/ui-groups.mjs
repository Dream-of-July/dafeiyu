// 群管理: may she keep order, how far, who is muted now, what she did, and how she takes part in each group.
import {html, attr, clock, when} from './ui-dom.mjs';
import {button, empty, group, picture, said, stepper, text, toggle} from './ui-kit.mjs';
import {icon} from './ui-icons.mjs';
import {local} from './ui-bubbles.mjs';
import {face} from './ui-sea.mjs';

const MODES = [['auto', '自然参与'], ['direct', '点名回复'], ['mute', '暂停']];
const WHY = {工作台请求: '你解除的', 心情冷却: '她气消了', 本人道歉: '对方道歉了', 持续辱骂: '一直骂她', 明显辱骂: '骂人', 恶意刷屏: '刷屏', 骚扰: '骚扰别人'};
const FIRST = 6;

/** The state only carries one group in full, so the others are read one by one and kept while the page is open. */
async function scan(app) {
  const ui = app.ui, seen = ui.seen ||= {};
  if (ui.scanning) return;
  ui.scanning = true;
  for (const r of app.S.rooms) {
    if (r.room === app.S.current?.room) continue;
    try { seen[r.room] = (await app.api('state', {room: r.room})).current?.moderation; } catch { seen[r.room] ||= null; }
    if (ui !== app.ui) return;
    app.draw();
  }
  ui.scanning = false;
}
/** 还有 3 分钟，21:51 自己解开 */
export const freed = (app, until) => `还有 ${Math.max(1, Math.ceil((until - app.now) / 60))} 分钟，${clock(until, app.zone)} 自己解开`;
const orderIn = (app, room) => room === app.S.current?.room ? app.S.current.moderation : app.ui.seen?.[room];

/** What she may do in one group, or why nothing happens there. */
function standing(app, r, on) {
  const S = app.S, c = S.controls, m = orderIn(app, r.room);
  if (!on) return '';
  if (!S.connected) return ['QQ 没连上，她现在管不了', ''];
  if (r.mode === 'mute') return ['暂停着，这个群她不管', ''];
  if (!c.moderateMute && !c.moderateRecall && !c.moderateRelease) return ['上面三件事都关着，她什么也不会做', ''];
  if (!m) return [m === null ? '没读到她在这个群的身份' : '正在看她是不是管理员', ''];
  return {owner: ['群主是她，能管', 'ok-text'], admin: ['她是管理员，能管', 'ok-text'], member: ['她不是管理员，管不了', 'warn']}[m.role] || ['还不知道她是不是管理员，知道后才会管', ''];
}

function warden(app, on) {
  const ready = !!app.S.current?.moderation, able = app.S.rooms.some(r => ['owner', 'admin'].includes(orderIn(app, r.room)?.role));
  const c = app.S.controls, does = c.moderateMute && c.moderateRecall ? '骂她的人会被禁言，骂人、骚扰和刷屏的消息会被撤回。' : c.moderateMute ? '骂她的人会被禁言，消息她不撤。' : c.moderateRecall ? '骂人、骚扰和刷屏的消息会被撤回，她不禁言。'
    : c.moderateRelease ? '禁言和撤回都没打开，她现在只会提前解除禁言。' : '下面三件事都没打开，她现在什么也不做。';
  const line = !ready ? '还没读到管群的状态。' : !on ? '她不会禁言谁，也不会撤回别人的消息。' : app.S.paused ? '她暂停着，恢复发言后才会管。' : able ? does : '只有当上管理员的群，她才管得了。';
  return html`<label class="warden ${on ? 'on' : ''}" data-key="warden">${face(72, on ? 'focus' : app.look)}<span class="main"><b>让她管群</b><small>${line}</small><small>所有群一起开关。</small>${said(app, 'govern')}</span>
    <input class="switch" type="checkbox" role="switch" data-change="govern" aria-label="让她管群"${attr('checked', on)}${attr('disabled', !ready || app.note('govern').busy)}></label>`;
}

function rules(app, on) {
  const s = app.S.settings.moderation || {}, c = app.S.controls, most = Math.min(5, s.muteMaxMinutes); // She never goes beyond five minutes.
  return html`<div class="rules ${on ? '' : 'resting'}" data-key="rules"${attr('inert', !on)}>
    ${group('她能自己做什么', html`
      ${toggle(app, 'controls.moderateMute', '禁言当面骂她的人', {sub: '要她真的生气了才会。'})}
      ${toggle(app, 'controls.moderateRecall', '撤回骂人、骚扰和刷屏的消息', {sub: '同一句刷到 3 次才算刷屏。'})}
      ${toggle(app, 'controls.moderateRelease', '气消了就提前解除禁言', {sub: '对方道歉，或者她自己不气了。'})}`, {key: 'may'})}
    ${group('最多做到哪一步', html`
      ${stepper(app, 'settings.moderation.muteMaxMinutes', '一次最多禁言', {min: 1, max: 5, value: most, unit: '分钟', sub: most > 2 ? `第一次 2 分钟，一天里再犯才会到 ${most} 分钟。` : ''})}
      ${stepper(app, 'settings.moderation.perPersonDaily', '同一个人一天最多管', {min: 1, max: 2, unit: '次'})}
      ${stepper(app, 'settings.moderation.perHour', '一小时最多动手', {min: 1, max: 5, unit: '次', sub: '所有群加在一起，解除禁言也算一次。'})}`, {key: 'limits'})}
  </div>`;
}

const everywhere = (app, pick) => app.S.rooms.flatMap(r => (orderIn(app, r.room)?.[pick] || []).map(x => ({...x, room: r})));
function muted(app, on) {
  const list = everywhere(app, 'active').filter(x => x.until > app.now).sort((a, b) => a.until - b.until);
  if (!list.length) return on ? group('正在禁言的人', html`<div class="row"><span class="main quiet-line">现在没有。</span></div>`, {key: 'muted'}) : '';
  return group('正在禁言的人', list.map(m => {
    const key = 'free-' + m.id;
    return html`<div class="row" data-key="${m.id}">${picture('', m.name || '群', 34)}<span class="main">${m.name || '一位群友'}<small>${m.room.alias}，${freed(app, m.until)}</small></span>${said(app, key)}${on && m.can_release ? button('解除', 'free', m.id, {busy: app.note(key).busy}) : ''}</div>`;
  }), {key: 'muted', note: on ? list.some(m => !m.can_release) ? '没有按钮的，要等它自己解开。' : '' : '管群关着，在这里解不开，到时间会自己解开。'});
}

function places(app, on) {
  return group('她在每个群里', app.S.rooms.map(r => {
    const key = 'mode-' + r.room, [words, tone] = standing(app, r, on) || [];
    return html`<div class="row place-row" data-key="${r.room}">${picture(local(r.avatar), r.alias, 38)}<span class="main"><b class="cut">${r.alias}</b>${words ? html`<small class="${tone}">${words}</small>` : ''}${said(app, key)}</span>
      <span class="seg" role="radiogroup" aria-label="她在「${r.alias}」怎么说话">${MODES.map(([v, name]) => html`<label><input type="radio" name="${key}" value="${v}" data-change="mode" data-arg="${r.room}"${attr('checked', r.mode === v)}><span>${name}</span></label>`)}</span></div>`;
  }), {key: 'places', note: html`自然参与是她自己看着聊，想说才说。点名回复是叫到她或回复她才说。暂停是不说话，也不看新消息。`, aside: html`<a class="text" href="#settings/chats">选群</a>`});
}

const PAST = {mute: x => `禁言 ${x.seconds ? Math.round(x.seconds / 60) + ' 分钟' : ''}`.trim(), recall: () => '撤回一条消息', release: () => '解除禁言'};
const MARK = {sent: ['check', ''], unknown: ['info', '发出去了，不知道成了没有'], blocked: ['close', '没有动手，可能是没有权限、太晚了，或者次数用完了']};
function lately(app, on) {
  const all = everywhere(app, 'recent').sort((a, b) => b.at - a.at), shown = app.ui.all ? all : all.slice(0, FIRST);
  if (!all.length) return on ? group('最近动手', html`<div class="row"><span class="main quiet-line">这两天她没有管过谁。</span></div>`, {key: 'lately'}) : '';
  return group('最近动手', html`${shown.map(x => {
    const [pic, note] = MARK[x.status] || MARK.unknown, why = WHY[x.reason] || (x.status === 'blocked' ? '' : x.reason);
    return html`<div class="row" data-key="${x.id}"><span class="work-mark ${x.status === 'sent' ? 'confirmed' : x.status}">${icon(pic)}</span><span class="main">${(PAST[x.action] || (() => '管了一下'))(x)}${why ? html`<span class="because">${why}</span>` : ''}<small>${[x.room.alias, note].filter(Boolean).join('，')}</small></span><span class="value">${when(x.at, app.now, app.zone)}</span></div>`;
  })}${all.length > shown.length ? html`<div class="row">${text(`再看 ${all.length - shown.length} 条`, 'all')}</div>` : ''}`, {key: 'lately'});
}

export default {
  title: '群管理',
  enter: scan,
  tick(app, beat) { if (beat % 6 === 0) scan(app); },
  view(app) {
    const S = app.S, on = !!S.current?.moderation?.enabled;
    if (!S.rooms.length) return {body: html`<div class="page">${S.connected ? empty('还没有群', '先把她的 QQ 号拉进群，再选她去哪些群聊。', html`<a class="btn" href="#settings/chats">去选群</a>`) : empty('还没有群', 'QQ 没连上，她看不到有哪些群。', html`<a class="btn" href="#settings/system">看看 QQ 的状态</a>`)}</div>`};
    return {body: html`<div class="page keeping">
      ${S.paused ? html`<p class="halt">${icon('pause')}<span>她暂停着，每个群都不说话，也不管群。</span>${said(app, 'pause')}${text('恢复发言', 'pause')}</p>` : ''}
      ${warden(app, on)}
      ${muted(app, on)}
      ${on || !S.current?.moderation ? '' : html`<p class="quiet" data-key="off">打开以后，下面两组才管用。现在改不了，之前的设置都留着。</p>`}
      ${rules(app, on)}
      ${lately(app, on)}
      ${places(app, on)}
    </div>`};
  },
  actions: {
    all(app) { app.ui.all = true; app.draw(); },
    async govern(app, el) {
      const enabled = el.checked;
      const ok = await app.confirm(enabled ? {title: '让她管群？', text: '所有群一起生效，她只在当上管理员的群里动手。她正在想的回复会放下。', yes: '让她管'}
        : {title: '不让她管群了？', text: '所有群一起停，她正在想的回复会放下。已经禁言的人到时间自己解开，在这里也解不开。', yes: '停掉', bad: true});
      if (!ok) return app.draw();
      await app.run('govern', async () => {
        try { app.S = await app.api('govern', {room: app.S.current.room, enabled}); }
        catch (e) { throw Error(/检查参数/.test(e.message) ? '管群的规则文件不见了，或者被改过，所以开关不了。到「维护」里重启她一次再试。' : e.message); }
      }, enabled ? '打开了' : '停掉了');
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
      if (!await app.confirm({title: `解除${m.name ? `对${m.name}` : '这个人'}的禁言？`, text: `对方在「${m.room.alias}」马上能说话，群里看得到。`, yes: '解除禁言'})) return;
      await app.run('free-' + m.id, async () => {
        await app.api('release-mute', {room: m.room.room, id: m.id});
        // QQ answers a moment later, so look again before calling it done.
        await new Promise(done => setTimeout(done, 1500));
        await Promise.all([app.refresh(), scan(app)]);
      });
      const key = 'free-' + m.id;
      if (!app.note(key).error && everywhere(app, 'active').some(x => x.id === m.id)) { app.notes.set(key, {wait: '已经提交，等 QQ 确认'}); app.draw(); }
    },
  },
};
