// What she did in one turn, in a few plain words, and how long it took.
import {html, attr} from './ui-dom.mjs';
import {fold, tech} from './ui-kit.mjs';
import {list} from './ui-skill-logic.mjs';

const FILE = s => s.args?.path || s.args?.name || s.n;
// Words for one step or several. With a second part the same things are counted once.
const WORDS = {
  read_file: [n => `读了 ${n} 个文件`, FILE], write_file: [n => `改了 ${n} 个文件`, FILE, 'write'], edit_file: [n => `改了 ${n} 个文件`, FILE, 'write'],
  list_files: ['看了现有的文件'], list_tools: ['看了现有的能力'], incidents: ['查了故障记录'],
  guide: ['查了自己的说明书'], map_harness: ['看了自己的代码', , 'code'], list_harness: ['看了自己的代码', , 'code'], search_harness: ['看了自己的代码', , 'code'], read_harness: ['看了自己的代码', , 'code'],
  run_python: ['运行了代码'], run_tests: ['运行了测试'], call_tool: ['试用了能力'], publish_tool: ['上线了能力', , 'publish'], publish_hook: ['上线了能力', , 'publish'], revert_tool: ['退回了上一版'], propose_patch: ['提交了代码改动'],
  web_search: ['搜索了网页'], web_fetch: [n => `读了 ${n} 个网页`, s => s.args?.url || s.n], snow_docs: ['查了 QQ 接口'], qq: ['调用了 QQ 接口'], people: ['查了群成员'],
  read_attachment: ['读了附件', , 'attachment'], search_attachment: ['读了附件', , 'attachment'], view_attachment: ['读了附件', , 'attachment'], open_attachment: ['读了附件', , 'attachment'],
  keep_file: ['保存了文件'], drop_file: ['移除了文件'], note: ['记了笔记'],
};
const QUIET = new Set(['reply', 'finish', 'ask', 'title', 'invalid']);

export function span(seconds) {
  const s = Math.max(1, Math.round(seconds)), m = Math.floor(s / 60);
  return s < 60 ? `${s} 秒` : m < 60 ? `${m} 分${s % 60 ? ` ${s % 60} 秒` : ''}` : `${Math.floor(m / 60)} 小时${m % 60 ? ` ${m % 60} 分` : ''}`;
}
/** Steps of the same kind in a row become one line. A failed step stays on a line of its own. */
export function deeds(steps) {
  const out = [];
  for (const s of steps) if (!QUIET.has(s.tool)) {
    const [words, of, kind = s.tool] = WORDS[s.tool] || ['处理了一步'], bad = s.ok === false, last = out.at(-1);
    if (last?.kind === kind && last.bad === bad) last.things.add(of ? of(s) : 0);
    else out.push({kind, bad, words, n: s.n, things: new Set([of ? of(s) : 0])});
  }
  return out.map(d => ({n: d.n, bad: d.bad, text: (typeof d.words === 'function' ? d.words(d.things.size) : d.words) + (d.bad ? '，没成功' : '')}));
}
const began = x => x.started ?? list(x.steps)[0]?.at;
/** How long she has been at it. Nothing in the first seconds. */
export const sofar = (app, x) => began(x) && app.now - began(x) >= 3 ? html` <time>${span(app.now - began(x))}</time>` : '';
export function way(x, key) {
  const steps = list(x.steps), done = deeds(steps);
  if (!done.length) return '';
  return fold(`用时 ${span(Math.max(x.at, steps.at(-1).at) - began(x))}`, html`<ol class="trail">${done.map(d => html`<li data-key="${d.n}"${attr('class', d.bad, 'warn')}>${d.text}</li>`)}</ol>
    ${tech([], html`<pre>${steps.map(s => [`${s.n} ${s.tool}`, s.thought, typeof s.args === 'string' ? s.args : JSON.stringify(s.args), s.result].filter(Boolean).join('\n')).join('\n\n')}</pre>`)}`, {key: 'way-' + key});
}
