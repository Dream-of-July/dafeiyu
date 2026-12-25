// What she is learning and what she learned, in words. Pure: reads the state, touches no page.
import {clock, when} from './ui-dom.mjs';

export const list = x => Array.isArray(x) ? x : [];
/** Seconds, from a number or from a time the workshop wrote as text. */
export const time = v => typeof v === 'string' ? Date.parse(v) / 1000 || 0 : Number(v) || 0;
/** When the day's budget starts again, on her clock. */
export const midnight = app => clock(Math.ceil((app.now + 1) / 86400) * 86400, app.zone);
export const ACTIVE = ['queued', 'running', 'waiting_grant'];
const PATCH_OPEN = ['waiting_owner', 'ready', 'restarting'], PATCH_FAILED = ['tests_failed', 'check_failed', 'install_failed'];
const BUILDING = ['queued', 'building', 'testing'], CLOSED = ['kept', 'rolled_back'];

/** Five words are enough for where something stands. What else there is to say comes as a sentence. */
const DOING = ['在做', 'go'], YOURS = ['等你', 'ask'], GOOD = ['好了', 'ok'], FAILED = ['没做成', 'warn'], ENDED = ['已停止', ''], QUEUED = ['在排队', ''];
/** One update to herself: [word, tone, sentence] */
export const PATCH = {'': [...ENDED, '已保存，还没有安装。'], refused: [...FAILED, '这次更新不能用，没有安装。'], waiting_owner: [...YOURS, '批准后才会继续。'], rejected: [...ENDED, '你没有批准。'],
  tests_failed: [...FAILED, '测试没有通过，没有安装。'], check_failed: [...FAILED, '检查没有通过，没有安装。'], ready: [...DOING, '测试已通过，检查后自动安装。'], restarting: [...GOOD, '已安装，将在空闲时重新启动。'], kept: GOOD,
  rolled_back: [...FAILED, '安装后出现问题，已换回上一版。'], aborted: [...ENDED, '中途断了，没有安装。'], install_failed: [...FAILED, '安装失败。']};
/** What is happening to an update, or where it ended. */
export const stage = p => ({testing: [...DOING, '正在测试。'], checking: [...DOING, '正在检查。'], deploying: [...DOING, '正在安装。']})[p.busy] || PATCH[p.state || ''] || PATCH[''];
const MERGED = [['kept'], ['restarting'], ['ready'], ['waiting_owner'], PATCH_FAILED, ['rolled_back'], ['aborted', 'rejected', 'refused']];
const DEV = {queued: QUEUED, running: DOING, waiting_grant: YOURS, published: GOOD, done: GOOD, failed: FAILED, cancelled: ENDED};
const FORGE = {queued: QUEUED, building: DOING, testing: DOING, live: GOOD, prototype: [...FAILED, '只在模拟中通过，还不能用。'], failed: FAILED, rolled_back: [...ENDED, '已换回上一版。'], superseded: [...ENDED, '已被新版本替换。'], stopped: ENDED, blocked: FAILED};
const MEND = {waiting: [...QUEUED, '等待额度或空闲时间。'], queued: QUEUED, building: DOING, testing: [...DOING, '已修复，正在验证。'], failed: FAILED, fixed: GOOD, stopped: ENDED, permission: YOURS};
const WHAT = ['状态未知', ''];
/** What did not work stays in sight for a few days, then only in the record. */
const RECENT = 3 * 86400;

/** First sentence of a request, in her owner's words. */
export function short(goal) {
  const text = String(goal || '').trim(), broken = text.match(/^修复线上工具 (.+?)：/);
  if (broken) return `修复“${broken[1]}”`;
  if (text.startsWith('上次自我更新被自动回滚')) return '调查上次更新被撤回的原因';
  return text.split(/[\n。！？!?]/)[0].trim() || text || '未填写任务内容';
}

const NEEDS = [
  [/总开关关着/, () => '后台任务已暂停，继续后才会开始。'], [/今日自我迭代额度用完/, () => '今日额度已用完，明天继续。'],
  [/前面还有 (\d+) 个任务/, n => `前面还有 ${n} 项任务。`], [/等开发线程开工/, () => '即将开始。'],
  [/模型调用失败.*约 (\d+) 分钟/, n => `模型没有响应，约 ${n} 分钟后自动重试。`], [/用完了 (\d+) 步还没做完/, () => '做了很久还没做完，先停下了。'],
  [/没有按协议输出|模型线路连续/, () => '模型未返回有效结果，任务已停止。'], [/^没有修好/, () => '修改后，原问题仍然存在。'],
  [/修了 (\d+) 次/, n => `已尝试修复 ${n} 次但未成功，需要你查看。`], [/等待.{1,12}在工作台授权/u, () => '需要一项 QQ 权限，批准后继续。'], [/^已取消$/, () => ''],
];
export function needs(text) {
  const raw = String(text || '').trim(), hit = NEEDS.find(([rule]) => rule.test(raw));
  return hit ? hit[1](...raw.match(hit[0]).slice(1)) : raw;
}

/** Keep only the newest row of each kind of thing. */
function newest(rows, key, order) {
  const last = new Map();
  for (const row of rows) { const id = key(row), other = last.get(id); if (!other || order(row) > order(other)) last.set(id, row); }
  return last;
}

function jobs(app, add) {
  const ws = app.ws || {}, patches = list(ws.updates?.patches), all = list(ws.jobs);
  const same = j => JSON.stringify([j.incident?.tool || j.goal, j.kind]);
  const last = newest([...all].reverse(), same, j => time(j.created_at || j.updated_at));
  for (const j of all) {
    const mine = patches.filter(p => p.job === j.id), active = ACTIVE.includes(j.state), has = states => mine.some(p => states.includes(p.state || ''));
    const patch = MERGED.map(states => mine.find(p => states.includes(p.state))).find(Boolean) || mine[0];
    const [label, tone, more = ''] = mine.length && !active ? stage(patch) : DEV[j.state] || WHAT;
    const open = j.state !== 'published' && !has(CLOSED) && (active || has(PATCH_OPEN) || last.get(same(j)) === j && (j.state === 'failed' || has(PATCH_FAILED)) && time(j.updated_at) > app.now - RECENT);
    const wait = j.state === 'queued' && j.not_before > app.now;
    add({key: 'job-' + j.id, kind: 'job', open, at: time(j.updated_at), title: j.incident?.tool ? `修复“${titleOf(app, j.incident.tool)}”` : short(j.goal), full: j.goal, label, tone, job: j, patches: mine, ready: !active && mine.some(p => !p.busy && ['ready', 'waiting_owner'].includes(p.state)),
      line: wait ? `${when(j.not_before, app.now, app.zone)} 开始` : needs(j.needs) || (active ? '' : more || j.summary || ''), wait,
      stop: active});
  }
  for (const p of patches) {
    if (all.some(j => j.id === p.job)) continue;
    const [label, tone, more = ''] = stage(p), at = time(p.at || p.created_at);
    add({key: 'patch-' + p.id, kind: 'patch', open: !!p.busy || PATCH_OPEN.includes(p.state) || PATCH_FAILED.includes(p.state) && (!at || at > app.now - RECENT), ready: !p.busy && p.state === 'waiting_owner', at, title: p.reason || '更新自身代码', full: p.reason, label, tone, line: more, patches: [p]});
  }
  for (const h of list(ws.updates?.history)) {
    if (!CLOSED.includes(h.outcome) || patches.some(p => p.id === h.patch_id && p.state === h.outcome)) continue;
    const [label, tone, more = ''] = PATCH[h.outcome];
    add({key: 'past-' + h.patch_id, kind: 'patch', open: false, at: time(h.at), title: h.reason || '更新自身代码', label, tone, line: more, patches: [{id: h.patch_id, state: h.outcome}]});
  }
}

const name = t => JSON.stringify([t.title, t.kind]);
const later = (a, b) => a.version && b.version ? a.version - b.version : time(a.time) - time(b.time);
function builds(app, add) {
  const forge = app.S.forge || {}, all = list(forge.jobs), live = list(forge.tools).filter(t => !t.candidate), keys = new Map();
  // An old record may carry no key. Its title stands in, unless two abilities share that title.
  for (const t of [...all, ...live]) if (t.key) keys.set(name(t), keys.has(name(t)) && keys.get(name(t)) !== t.key ? null : t.key);
  const keyOf = t => t.key || keys.get(name(t)) || name(t);
  all.forEach((j, i) => {
    const key = keyOf(j), newer = live.some(t => keyOf(t) === key && later(t, j) > 0);
    const newestFail = j.status === 'failed' && !all.some((o, k) => keyOf(o) === key && (later(o, j) > 0 || later(o, j) === 0 && k < i)) && time(j.time) > app.now - RECENT;
    const [label, tone, more = ''] = FORGE[j.status] || WHAT;
    add({key: 'tool-' + j.id, kind: 'tool', open: !newer && (BUILDING.includes(j.status) || newestFail), at: time(j.time), title: j.title, full: j.spec, label, tone, line: more || j.note || '', tool: j,
      wait: j.status === 'queued' && j.waiting_until > app.now, stop: j.status === 'queued'});
  });
  const mends = list(forge.autonomy?.repairs), source = r => keyOf(all.find(j => j.version === Number(r.replacement || r.version)) || r);
  const last = newest(mends, source, r => time(r.at));
  mends.forEach((r, i) => {
    const key = source(r), newer = live.some(t => keyOf(t) === key && t.version > Number(r.replacement || r.version || 0));
    const [label, tone, more = ''] = MEND[r.status] || WHAT;
    add({key: `mend-${r.version || ''}-${time(r.at)}-${i}`, kind: 'mend', open: ['waiting', 'permission', ...BUILDING].includes(r.status) || r.status === 'failed' && !newer && last.get(key) === r && time(r.at) > app.now - RECENT,
      at: time(r.at), title: `修复“${r.title}”`, full: r.reason, label, tone, line: more || r.note || '', mend: r});
  });
}

/** Everything she works on or worked on: {open, past}, newest first. */
export function works(app) {
  const rows = [], weight = x => x.tone === 'go' ? 0 : x.tone === 'ask' ? 1 : x.tone === 'warn' ? 3 : 2;
  jobs(app, x => rows.push(x));
  builds(app, x => rows.push(x));
  return {open: rows.filter(x => x.open).sort((a, b) => weight(a) - weight(b) || b.at - a.at), past: rows.filter(x => !x.open).sort((a, b) => b.at - a.at)};
}

const HOOKS = {'hook:before_turn': '说话前的准备', 'hook:after_reply': '发出前的把关'};
const patchTitle = (app, id) => [...list(app.ws?.updates?.pending), ...list(app.ws?.updates?.patches)].find(p => p.id === id && p.reason)?.reason.slice(0, 60) || '对自身代码的更改';
export const titleOf = (app, id) => String(id).startsWith('patch:') ? patchTitle(app, id.slice(6)) : list(app.ws?.tools).find(t => t.name === id)?.title || HOOKS[id] || String(id || '').replace(/^hook:/, '');

/** Why she cannot learn at all right now, or ''. The server's own words name its files, so they are not shown. */
export const barred = w => !w || w.available ? '' : /接入/.test(w.reason || '') ? '连接 QQ 后才能学习新能力。' : '学习功能尚未就绪。请重新启动后再试。';

/** Why abilities do not work right now, or ''. */
export function stopped(app) {
  const f = app.S.forge || {}, r = f.reason || '';
  if (app.S.controls?.lookup === 'off' || r.includes('检索已关闭') || f.enabled === false && !r) return '全部能力已停用。';
  if (r.includes('学习已关闭')) return '“自动学习”已关闭，她做的能力和联网搜索已暂停。';
  return !r ? '' : app.S.paused ? '发言已暂停，恢复后才能使用这些能力。' : '未连接 QQ，这些能力暂不可用。';
}
