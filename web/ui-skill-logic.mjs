// What she is learning and what she learned, in words. Pure: reads the state, touches no page.
import {clock, when} from './ui-dom.mjs';

export const list = x => Array.isArray(x) ? x : [];
/** Seconds, from a number or from a time the workshop wrote as text. */
export const time = v => typeof v === 'string' ? Date.parse(v) / 1000 || 0 : Number(v) || 0;
/** When the day's budget starts again, on her clock. */
export const midnight = app => clock(Math.ceil((app.now + 1) / 86400) * 86400, app.zone);
export const ACTIVE = ['queued', 'running', 'waiting_grant'];
const PATCH_OPEN = ['waiting_owner', 'ready', 'restarting'], PATCH_FAILED = ['tests_failed', 'install_failed'];
const BUILDING = ['queued', 'building', 'testing'], CLOSED = ['kept', 'rolled_back'];

/** State of one update to herself: [words, tone] */
export const PATCH = {'': ['改好了，还没测试', ''], refused: ['用不了，没有装', 'warn'], waiting_owner: ['等你同意', 'ask'], rejected: ['你没同意', ''],
  tests_failed: ['测试没过，没有装上', 'warn'], ready: ['测试过了，等你装', 'ask'], restarting: ['装好了，等她空下来重启', 'go'], kept: ['装好了', 'ok'],
  rolled_back: ['装上后出了问题，已经退回', 'warn'], aborted: ['中途停了，没有装', ''], install_failed: ['没装上', 'warn']};
/** What is happening to an update, or where it ended. */
export const stage = p => ({testing: ['正在测试', 'go'], deploying: ['正在装', 'go']})[p.busy] || PATCH[p.state || ''] || PATCH[''];
const MERGED = [['kept'], ['restarting'], ['ready'], ['waiting_owner'], PATCH_FAILED, ['rolled_back'], ['aborted', 'rejected', 'refused']];
const DEV = {queued: ['排着队', ''], running: ['正在做', 'go'], waiting_grant: ['等你给权限', 'ask'], published: ['学会了', 'ok'], done: ['做完了，没有要装的改动', ''], failed: ['没做成', 'warn'], cancelled: ['停下了', '']};
const FORGE = {queued: ['排着队', ''], building: ['正在做', 'go'], testing: ['正在试好不好用', 'go'], live: ['学会了', 'ok'], prototype: ['只模拟过，还不能用', ''], failed: ['没做成', 'warn'],
  rolled_back: ['退回了上一版', ''], superseded: ['后来换了新版本', ''], stopped: ['停下了', ''], blocked: ['这件事她做不了', 'warn']};
const MEND = {waiting: ['等额度，或者等她空下来', ''], queued: ['排着队', ''], building: ['正在修', 'go'], testing: ['修好了，正在再试一遍', 'go'], failed: ['没修好', 'warn'], fixed: ['修好了', 'ok'], stopped: ['停下了', ''], permission: ['等你给权限', 'ask']};

/** First sentence of a request, in her owner's words. */
export function short(goal) {
  const text = String(goal || '').trim(), broken = text.match(/^修复线上工具 (.+?)：/);
  if (broken) return `修好「${broken[1]}」`;
  if (text.startsWith('上次自我更新被自动回滚')) return '查清上次更新为什么被退回';
  return text.split(/[\n。！？!?]/)[0].trim() || text || '没有写要做什么';
}

const NEEDS = [
  [/总开关关着/, () => '「允许她学新东西」关着，打开后才会做。'], [/今日自我迭代额度用完/, () => '今天的额度用完了，明天接着做。'],
  [/前面还有 (\d+) 个任务/, n => `前面还有 ${n} 件。`], [/等开发线程开工/, () => '马上开始。'],
  [/模型调用失败.*约 (\d+) 分钟/, n => `模型没回应，约 ${n} 分钟后自己再试。`], [/用完了 (\d+) 步还没做完/, n => `做了 ${n} 步还没做完，先停下了。可以多给几步，再试一次。`],
  [/没有按协议输出|模型线路连续/, () => '模型一直没给出能用的结果，先停下了。'], [/^没有修好/, () => '改过以后，原来出错的那次还是不行。'],
  [/修了 (\d+) 次/, n => `修了 ${n} 次还是不行，要你看一下。`], [/等待.{1,12}在工作台授权/u, () => '她要用一项 QQ 权限，你同意后接着做。'], [/^已取消$/, () => ''],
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
    const [label, tone] = mine.length && !active ? stage(patch) : DEV[j.state] || ['状态不明', ''];
    const open = j.state !== 'published' && !has(CLOSED) && (active || has(PATCH_OPEN) || last.get(same(j)) === j && (j.state === 'failed' || has(PATCH_FAILED)));
    const wait = j.state === 'queued' && j.not_before > app.now;
    add({key: 'job-' + j.id, kind: 'job', open, at: time(j.updated_at), title: short(j.goal), full: j.goal, label, tone, job: j, patches: mine, ready: !active && mine.some(p => !p.busy && ['ready', 'waiting_owner'].includes(p.state)),
      line: wait ? `${when(j.not_before, app.now, app.zone)} 开始` : needs(j.needs) || (active ? '' : j.summary || ''), wait,
      stop: active, retry: ['failed', 'cancelled', 'done'].includes(j.state)});
  }
  for (const p of patches) {
    if (all.some(j => j.id === p.job)) continue;
    const [label, tone] = stage(p);
    add({key: 'patch-' + p.id, kind: 'patch', open: !!p.busy || [...PATCH_OPEN, ...PATCH_FAILED].includes(p.state), ready: !p.busy && ['ready', 'waiting_owner'].includes(p.state), at: time(p.at || p.created_at), title: p.reason || '改了自己的代码', label, tone, line: '', patches: [p]});
  }
  for (const h of list(ws.updates?.history)) {
    if (!CLOSED.includes(h.outcome) || patches.some(p => p.id === h.patch_id && p.state === h.outcome)) continue;
    const [label, tone] = PATCH[h.outcome];
    add({key: 'past-' + h.patch_id, kind: 'patch', open: false, at: time(h.at), title: h.reason || '改了自己的代码', label, tone, line: '', patches: [{id: h.patch_id, state: h.outcome}]});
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
    const newestFail = j.status === 'failed' && !all.some((o, k) => keyOf(o) === key && (later(o, j) > 0 || later(o, j) === 0 && k < i));
    const [label, tone] = FORGE[j.status] || ['状态不明', ''];
    add({key: 'tool-' + j.id, kind: 'tool', open: !newer && (BUILDING.includes(j.status) || newestFail), at: time(j.time), title: j.title, full: j.spec, label, tone, line: j.note || '', tool: j,
      wait: j.status === 'queued' && j.waiting_until > app.now, stop: j.status === 'queued'});
  });
  const mends = list(forge.autonomy?.repairs), source = r => keyOf(all.find(j => j.version === Number(r.replacement || r.version)) || r);
  const last = newest(mends, source, r => time(r.at));
  mends.forEach((r, i) => {
    const key = source(r), newer = live.some(t => keyOf(t) === key && t.version > Number(r.replacement || r.version || 0));
    const [label, tone] = MEND[r.status] || ['状态不明', ''];
    add({key: `mend-${r.version || ''}-${time(r.at)}-${i}`, kind: 'mend', open: ['waiting', 'permission', ...BUILDING].includes(r.status) || r.status === 'failed' && !newer && last.get(key) === r,
      at: time(r.at), title: `修好「${r.title}」`, full: r.reason, label, tone, line: r.note || '', mend: r});
  });
}

/** Everything she works on or worked on: {open, past}, newest first. */
export function works(app) {
  const rows = [], weight = x => x.tone === 'go' ? 0 : x.tone === 'ask' ? 1 : x.tone === 'warn' ? 3 : 2;
  jobs(app, x => rows.push(x));
  builds(app, x => rows.push(x));
  return {open: rows.filter(x => x.open).sort((a, b) => weight(a) - weight(b) || b.at - a.at), past: rows.filter(x => !x.open).sort((a, b) => b.at - a.at)};
}

/** Things that broke while she used them, and what she is still mending herself. Those she gave up on are decisions, not listed here.
    A repair takes its incidents along when it ends, so those are not listed twice. */
export function broken(app) {
  const ws = app.ws || {}, covered = new Set(list(ws.repairs).flatMap(r => list(r.incidents))), given = r => r.needs_human || list(ws.needs_human).some(x => x.signature === r.signature);
  return [...list(ws.incidents).filter(x => !x.resolved && !covered.has(x.id)).map(x => ({key: 'fault-' + x.id, id: x.id, at: time(x.at), title: titleOf(app, x.tool), label: '', tone: 'warn', line: '用的时候出了错。', act: 'incident', tool: x, detail: [['错误', x.error], ['当时的输入', x.args], ['版本', x.version]]})),
    ...list(ws.repairs).filter(r => !given(r)).map(r => ({key: 'fix-' + r.signature, id: r.signature, at: time(r.updated_at), title: titleOf(app, r.tool), line: r.attempts ? `她在自己修，修了 ${r.attempts} 次。` : '她在自己修。', label: '', tone: 'go', act: 'repair', detail: [['错误', r.last_error || r.error]]}))].sort((a, b) => b.at - a.at);
}
export const titleOf = (app, id) => list(app.ws?.tools).find(t => t.name === id)?.title || id;

/** Why abilities do not work right now, or ''. */
export function stopped(app) {
  const f = app.S.forge || {}, r = f.reason || '';
  if (app.S.controls?.lookup === 'off' || r.includes('检索已关闭')) return '「查资料和用工具」全部关着，下面这些她现在都用不上。';
  if (r.includes('学习已关闭')) return '「让她自己学」关着，小工具和上网搜资料先停着。';
  if (r) return app.S.paused ? '她暂停着，小工具要等恢复发言后才用得上。' : '她还没接上 QQ，小工具先用不上。';
  return f.enabled === false ? '「做和用小工具」关着，小工具和上网搜资料先停着。' : '';
}
