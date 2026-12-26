// Everything she made, as one list: tools, the small programs around a reply, and the older small tools.
import {list, titleOf, time} from './ui-skill-logic.mjs';

const HOOKS = {before_turn: '说话前先看一眼。每次回复之前都会运行。', after_reply: '发出去之前再改一遍。每次回复写好后都会运行。'};
export const latest = t => Math.max(0, ...list(t.history).map(h => h.version));
/** The version before the one in use, or 0. */
export const before = t => Math.max(0, ...list(t.history).map(h => h.version).filter(v => v < t.version));

/** What is wrong with it right now: [words, tone] or ''. The names are those of the workshop, hook:<name> for a hook. */
function trouble(app, name) {
  const w = app.ws || {}, mine = x => x.tool === name, stuck = list(w.needs_human).some(mine);
  if (stuck) return ['修不好，等你决定', 'warn'];
  const fixing = list(w.repairs).some(mine) || list(w.incidents).some(x => mine(x) && !x.resolved);
  return !fixing ? '' : w.settings?.dev_enabled === false ? ['出过错，还没修', 'warn'] : ['正在修', 'go'];
}
/** id is stable, so an open sheet keeps following the same thing. */
export function abilities(app) {
  const w = app.ws || {}, all = list(app.S.forge?.tools), rows = [];
  const shop = (kind, t) => {
    const key = kind === 'hook' ? 'hook:' + t.name : t.name;
    if (kind === 'hook' && !latest(t) && !t.active) return; // Only a file so far, nothing that ever ran.
    rows.push({id: `${kind}-${t.name}`, kind, name: t.name, key, title: titleOf(app, key), about: (kind === 'hook' ? t.about || HOOKS[t.name] : t.description) || '', on: !!t.active && !t.error && !t.paused, at: time(t.at || list(t.history).at(-1)?.at), t,
      bad: t.active && !t.paused ? trouble(app, key) : '', off: t.paused ? '已暂停' : t.error ? '出了故障，暂不可用' : t.active ? '' : latest(t) ? '已停用' : '还没做好'});
  };
  for (const t of list(w.tools)) shop('tool', t);
  for (const t of list(w.hooks)) shop('hook', t);
  for (const t of all) {
    if (t.candidate) continue;
    const next = all.find(x => x.candidate && x.key === t.key), gated = t.route?.access === 'gated';
    rows.push({id: 'forge-' + (t.key || t.id), kind: 'forge', title: t.title || t.key, about: t.spec || t.description || '', on: !gated || t.route.granted, at: time(t.time), t, next, off: gated && !t.route.granted ? '等你批准' : ''});
  }
  // The first version of something waits for an answer and has nothing older behind it.
  for (const t of all) if (t.candidate && !all.some(x => !x.candidate && x.key === t.key)) rows.push({id: 'forge-' + (t.key || t.id), kind: 'forge', title: t.title || t.key, about: t.spec || '', on: false, at: time(t.time), t, next: t, off: '等你批准'});
  return rows.sort((a, b) => b.at - a.at || (a.title < b.title ? -1 : 1));
}
