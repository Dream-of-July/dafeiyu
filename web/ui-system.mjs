// Upkeep: is every part running, is an update being watched, restart and go back. Rare switches wait behind 高级.
import {html, attr, clock, when} from './ui-dom.mjs';
import {button, fold, group, link, row, said} from './ui-kit.mjs';
import {lead} from './ui-settings-kit.mjs';
import {present} from './ui-model-facts.mjs';
import {status} from './ui-status.mjs';
import {advanced, advancedActions} from './ui-advanced.mjs';
import {followUpdate, lookForUpdate, updateActions, updateGroup, updating} from './ui-update.mjs';

const AWAY = 45000; // ms; a restart takes about half a minute
const ENDED = {kept: '更新成功', rolled_back: '出现问题，已恢复上一版本', aborted: '更新失败'};

/** Where the update is: waits for a quiet moment, is being watched, or nothing is going on. */
function version(app) {
  if (updating(app)) return {tone: 'ok', head: '正在更新', line: '请勿关闭这台电脑。', busy: true};
  const r = app.S.restart, w = r?.waiting, p = r?.probation, time = ts => when(ts, app.now, app.zone), away = app.ui.away;
  if (away && Date.now() - away.at < AWAY) return {tone: 'warn', head: away.back ? '正在恢复上一版本' : '正在重新启动', line: `约需 ${away.long ? '1 分钟' : '30 秒'}，完成后此页面将自动重新连接。`, busy: true};
  if (w) return {tone: 'ok', head: '新版本已准备就绪', line: `将在空闲时安装，最晚 ${time(w.force_at)}。`, step: 0, does: 'restart', act: button('立即安装', 'restart', '', {cls: 'go', busy: app.note('restart').busy})};
  if (p?.running) {
    const end = (p.restarted_at || p.installed_at) + p.seconds, left = end - app.now;
    return {tone: 'ok', head: '新版本已安装，正在检查', line: left > 0 ? `检查将于 ${clock(end, app.zone)} 结束。如果出现问题，将自动恢复上一版本。` : '检查即将完成。', step: 2,
      part: Math.max(0, Math.min(1, 1 - left / p.seconds)), does: 'rollback', act: button('恢复上一版本', 'rollback', '', {busy: app.note('rollback').busy})};
  }
  if (p) return {tone: 'ok', head: '新版本已准备就绪', line: '重新启动后安装。', step: 0, does: 'restart', act: button('重新启动并安装', 'restart', '', {cls: 'go', busy: app.note('restart').busy})};
  const bad = parts(app).filter(x => x.bad).length;
  return bad ? {tone: 'warn', head: bad > 1 ? `${bad} 项异常` : '1 项异常', line: '请查看下方标记的项目。'} : {tone: 'ok', head: '运行正常', line: last(app)};
}
/** Finished changes that she made to herself, the latest first. Official versions are not among them. */
const ended = app => [...app.ws?.updates?.history || []].sort((a, b) => b.at - a.at);
function last(app) {
  const h = ended(app)[0];
  const at = h && when(h.at, app.now, app.zone);
  return h ? `上次自我更新：${at}，${ENDED[h.outcome] || '已处理'}。` : '还没有自我更新过。';
}
const track = v => v.step === undefined ? '' : html`<ol class="track" style="--part:${v.part ?? 0}">${['安装', '重新启动', '检查', '完成'].map((name, i) => html`<li class="${i < v.step ? 'past' : i === v.step ? 'here' : ''}"${attr('aria-current', i === v.step, 'step')}><i></i>${name}</li>`)}</ol>`;

/** Every part she needs, in words. */
function parts(app) {
  const S = app.S, wired = (S.wiring || 'ready') === 'ready' && S.connected, model = present(app), alarm = [S.alarm].flat();
  const qq = wired ? null : status({...S, paused: false, modelLink: null, usage: {}, alarm: null});
  return [{name: 'QQ', text: wired ? '已连接' : qq.head.replace(/^QQ /, ''), sub: wired ? '' : /^QQ 连接已/.test(qq.line) ? '无法接收消息，正在自动重新连接。如果持续无法连接，请在 SnowLuma 中检查 QQ 是否在线。' : qq.line, bad: !wired},
    {name: '模型', text: model.tone === 'bad' ? model.head.replace(/^模型/, '') : model.tone === 'warn' ? '可用，但存在问题' : '正常', to: 'settings/model', bad: model.tone === 'bad'},
    {name: '表情库', text: alarm.includes('album') ? '未启动' : '正常', sub: alarm.includes('album') ? '请重新启动后再试。' : '', bad: alarm.includes('album')},
    {name: '能力', text: S.unavailable?.includes('工具工坊') ? '暂不支持' : alarm.includes('workshop') ? '未启动' : '正常', sub: alarm.includes('workshop') ? '请重新启动后再试。' : '', bad: alarm.includes('workshop')}];
}
const health = app => parts(app).map(x => x.to ? link(x.to, x.name, html`<span class="${x.bad ? 'bad-text' : ''}">${x.text}</span>`) : row(x.name, html`<span class="value ${x.bad ? 'bad-text' : ''}">${x.text}</span>`, {sub: x.sub, key: 'part-' + x.name}));

function upkeep(app, v) {
  const r = app.S.restart, history = ended(app).slice(0, 8);
  if (app.S.unavailable?.includes('自我更新')) {
    return group('重新启动与版本', html`<div class="row"><span class="main"><small>${app.S.platform === 'Windows' ? 'Windows 暂不支持自我更新。要重新启动或恢复上一版本，请使用管理命令。' : 'Docker 版暂不支持自我更新。要重新启动或恢复上一版本，请在装有 Docker 的电脑上操作，步骤见 docs/DOCKER.md。'}</small></span></div>`);
  }
  if (!r) return group('重新启动与版本', html`<div class="row"><span class="main"><small>当前版本不支持在此重新启动，请在这台 Mac 上操作。</small></span></div>`);
  return group('重新启动与版本', html`${v.does === 'restart' ? '' : row('重新启动', html`${said(app, 'restart')}${button('重新启动', 'restart', '', {disabled: v.busy || r.probation?.running, busy: app.note('restart').busy})}`, {sub: '约 30 秒内无法接收或回复消息。', key: 'restart'})}
    ${v.does === 'rollback' ? '' : r.previous ? row('恢复上一版本', html`${said(app, 'rollback')}${button('恢复', 'rollback', '', {disabled: v.busy, busy: app.note('rollback').busy})}`, {sub: '约 1 分钟内无法回复，此页面将短暂断开。', key: 'rollback'})
      : row('恢复上一版本', '', {sub: '没有可恢复的版本。', key: 'rollback'})}
    ${history.length ? fold('自我更新记录', history.map(h => html`<div class="row"><span class="main">${h.reason || '更新'}<small>${when(h.at, app.now, app.zone)}</small></span><span class="value">${ENDED[h.outcome] || h.outcome}</span></div>`), {key: 'updates'}) : ''}`);
}

/** She is gone for a while: ask first, then say when she is back. */
async function leave(app, key, route, question, state) {
  if (!await app.confirm(question)) return;
  const busy = await app.run(key, async () => { app.ws = {...app.ws, ...await app.api(route, {open: []})}; });
  if (!busy) return;
  app.ui.away = {at: Date.now(), ...state};
  app.draw();
  setTimeout(() => app.refresh(), AWAY + 500);
}
export default {
  title: '维护',
  enter(app) { lookForUpdate(app); followUpdate(app); },
  view(app) {
    const v = version(app);
    return {body: html`<div class="page system">
      ${lead(v.tone, v.head, v.line, v.busy ? html`<i class="spin"></i>` : v.act && html`${v.act}${said(app, v.does)}`, track(v))}
      ${updateGroup(app)}
      ${group('运行状态', health(app))}
      ${upkeep(app, v)}
      ${advanced(app)}
    </div>`};
  },
  actions: {
    restart: app => leave(app, 'restart', 'ws-restart', {title: app.S.restart?.waiting ? '要立即安装新版本吗？' : '要重新启动吗？', yes: app.S.restart?.waiting ? '安装' : '重新启动', bad: true,
      text: `${app.S.restart?.busy ? '正在生成的回复将取消。' : ''}约 30 秒内无法回复，此页面将短暂断开。${app.S.restart?.waiting ? '安装后将检查 10 分钟，如果出现问题会自动恢复。' : ''}`}, {}),
    rollback(app) {
      const watched = app.S.restart?.probation?.running;
      return leave(app, 'rollback', 'ws-rollback', {title: '要恢复上一版本吗？', yes: '恢复', bad: true,
        text: `${app.S.restart?.busy ? '正在生成的回复将取消。' : ''}约 ${watched ? '30 秒内无法回复' : '1 分钟内无法回复，此页面将短暂断开'}。本次更新将被撤销，记忆和设置不受影响。${app.phone ? '如果上一版本不支持手机访问，请在 Mac 上操作。' : ''}`}, {back: true, long: !watched});
    },
    ...advancedActions, ...updateActions,
  },
};
