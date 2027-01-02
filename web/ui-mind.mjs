// How one reply came about, step by step. Read only when a message is opened, and never sent to the chat.
import {html} from './ui-dom.mjs';
import {icon} from './ui-icons.mjs';
import {content} from './ui-bubbles.mjs';
import {fold, group, waiting} from './ui-kit.mjs';

const kept = new WeakMap(), TITLE = '当时怎么想的';
const link = p => html`<a href="${p.url}" target="_blank" rel="noopener noreferrer" referrerpolicy="no-referrer">${p.title || p.url}</a>`;
const site = p => { try { return new URL(p.url).hostname.replace(/^www\./, ''); } catch { return ''; } };
const row = (sign, title, body = '') => html`<li>${icon(sign)}<div><b>${title}</b>${body}</div></li>`;
const chained = (x, key) => x.chain ? fold('原始思考', html`<div class="prose">${x.chain}</div>`, {key}) : '';

/** One kept step as a row. An older record has a single thought and no steps. */
function shown(x, key) {
  const pages = (x.pages || []).filter(p => /^https?:\/\//.test(p.url || ''));
  if (x.kind === 'need') return row('tool', '决定先查一下', html`<p>${x.text}</p>`);
  if (x.kind === 'search') return row('search', html`搜索“${x.query || '未记录'}”`, html`${x.ok ? '' : html`<p class="sub">没有结果</p>`}${x.text ? html`<p>${x.text}</p>` : ''}
    ${pages.length ? fold(`${pages.length} 个网页`, html`<ul class="pages">${pages.map(p => html`<li>${link(p)}<small>${site(p)}</small></li>`)}</ul>`, {key}) : ''}`);
  if (x.kind === 'page') return row('file', x.ok ? '打开网页' : '网页没打开', html`${pages.map(p => html`<p>${link(p)}<small>${site(p)}</small></p>`)}${x.text ? html`<p class="sub">${x.text}</p>` : ''}`);
  if (x.kind === 'tool') return row('tool', x.title, html`<p class="sub">${!x.ok ? '没查成' : x.count === undefined ? '已完成' : x.count ? `找到 ${x.count} 条` : '没有找到'}</p>`);
  if (x.kind === 'found') return row(x.ok ? 'book' : 'warn', x.ok ? '得到的结果' : '没查成', x.text ? html`<p>${x.text}</p>` : '');
  if (x.kind !== 'think') return '';
  return html`${x.see || x.chain ? row('bubble', x.lines ? `看了 ${x.lines} 条消息` : '思考', html`${x.see ? html`<p>${x.see}</p>` : ''}${chained(x, key)}`) : ''}
    ${x.ideas?.length ? row('face', '想过的说法', html`<ul class="points">${x.ideas.map(i => html`<li>${i}</li>`)}</ul>`) : ''}`;
}

/** place: {room} for a group, {contact} for a private chat. lines: the chat, to show what she sent in the end */
export function mind(app, line, place, lines = []) {
  if (!line.mind) return '';
  if (!kept.has(app)) kept.set(app, new Map());
  const all = kept.get(app), key = JSON.stringify([place, line.mind]);
  if (!all.has(key)) {
    if (all.size > 40) all.clear();
    all.set(key, {});
    app.api('mind', {...place, id: line.mind}).then(data => all.set(key, {data: data || {}}), () => all.set(key, {error: true})).then(() => app.draw());
  }
  const {data, error} = all.get(key);
  if (error) return group(TITLE, html`<div class="pad sub">暂时无法读取。</div>`);
  if (!data) return waiting();
  const steps = data.steps || (data.see || data.ideas?.length || data.chain ? [{kind: 'think', ...data}] : []);
  const said = lines.filter(l => l.side === 'self' && l.mind === line.mind && !l.recalled && l.status !== 'failed');
  return steps.length ? group(TITLE, html`<ol class="steps">${steps.map((x, i) => shown(x, `step-${line.mind}-${i}`))}
    ${said.length ? row('chat', '最后的回复', html`<div class="said-lines">${said.map(content)}</div>`) : ''}</ol>`) : '';
}
