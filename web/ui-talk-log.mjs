// A conversation about what she can do, drawn: the list of them, and what was said, done and finished in one.
import {html, attr, when} from './ui-dom.mjs';
import {icon} from './ui-icons.mjs';
import {button, fold, tech, waiting} from './ui-kit.mjs';
import {todoList, todos} from './ui-todos.mjs';
import {list} from './ui-skill-logic.mjs';

/** The open conversation, or '' before the first message. */
export const id = app => app.route.rest || '';
export const chats = app => list(app.ws?.chats);
export const unread = app => chats(app).filter(c => c.unread && c.id !== (app.route?.part === 'chat' ? id(app) : '')).length;

const STATE = {working: ['正在做', 'go'], waiting: ['等你回答', 'ask'], failed: ['没有完成', 'warn'], stopped: ['已停止', '']};
export function side(app) {
  const here = app.route.part, open = id(app), all = chats(app), w = app.ws, made = list(w?.tools).length + list(app.S.forge?.tools).filter(t => !t.candidate).length;
  const doing = list(w?.jobs).filter(j => ['queued', 'running'].includes(j.state)).length;
  const place = (hash, label, pic, value, on) => html`<a class="item" href="#${hash}"${attr('aria-current', on, 'true')}>${icon(pic)}<span class="main">${label}</span>${value ? html`<small class="num">${value}</small>` : ''}</a>`;
  return html`<div class="list-head">${here ? html`<h2>能力</h2>` : html`<h1>能力</h1>`}<a class="glass new" data-lens href="#skills/chat" aria-label="新对话" title="新对话">${icon('plus')}</a></div>
    <nav class="folks places" aria-label="能力">${place('skills/known', '她会的', 'star', made, here === 'known' || here === 'grants')}${place('skills/active', '后台任务', 'clock', doing, here === 'active' || here === 'history')}</nav>
    <h3 class="list-part">对话</h3>
    <div class="folks">${all.map(c => {
    const [word, tone] = STATE[c.state] || [];
    return html`<a class="item talk-item" href="#skills/chat/${c.id}" data-key="${c.id}"${attr('aria-current', here === 'chat' && c.id === open, 'true')}><span class="main"><span class="line"><b class="cut">${c.title}</b><time>${when(c.updated_at, app.now, app.zone)}</time></span>
      <small class="cut ${tone || ''}">${c.unread && here !== 'chat' || c.unread && c.id !== open ? html`<i class="dot"></i><span class="vh">有新消息。</span>` : ''}${word || (c.about ? `关于“${c.about.title}”` : '已回复')}</small></span></a>`;
  })}${!w ? app.wsError ? '' : waiting() : all.length ? '' : html`<p class="list-note">还没有对话。</p>`}</div>`;
}

/** Her words with the few marks a model likes to use: code, bold and lists stay readable, nothing else is interpreted. */
export function prose(words) {
  return String(words).trim().split(/```[^\n`]*\n?/).map((part, i) => i % 2 ? html`<pre>${part.replace(/\n$/, '')}</pre>`
    : part.trim().split(/\n{2,}/).filter(Boolean).map(x => html`<p>${x.replace(/^#{1,4} +/gm, '').replace(/^( *)[-*] /gm, '$1• ').split(/(`[^`\n]+`|\*\*[^*\n]+\*\*)/).map((s, k) => !(k % 2) ? s : s[0] === '`' ? html`<code>${s.slice(1, -1)}</code>` : html`<b>${s.slice(2, -2)}</b>`)}</p>`));
}

function way(app, item, key) {
  const steps = list(item.steps), told = steps.filter(s => s.thought);
  if (!steps.length) return '';
  return fold(`经过，${steps.length} 步`, html`${told.length ? html`<ol class="trail">${told.map(s => html`<li data-key="${s.n}"${attr('class', s.ok === false, 'warn')}>${s.thought}<time>${when(s.at, app.now, app.zone)}</time></li>`)}</ol>` : ''}
    ${tech([], html`<pre>${steps.map(s => [`${s.n} ${s.tool}`, typeof s.args === 'string' ? s.args : JSON.stringify(s.args), s.result].filter(Boolean).join('\n')).join('\n\n')}</pre>`)}`, {key: 'way-' + key});
}
function shipped(app, p, key) {
  const tool = p.kind === 'tool' && list(app.ws?.tools).some(t => t.name === p.name);
  return html`<div class="shipped" data-key="${key}">${icon('check')}<span class="main"><b>${p.title || p.name}</b><small>${p.kind === 'patch' ? '她自己的代码已更新' : '已可使用'}</small></span>${tool ? button('查看', 'ability', 'tool-' + p.name) : ''}</div>`;
}
export function message(app, x, last, chat) {
  if (x.who === 'note') return html`<p class="notice" data-key="${x.n}">${x.text}</p>`;
  if (x.who === 'you') return html`<div class="run mine" data-key="${x.n}"><div class="run-main"><div class="msg"><span class="bubble">${x.text}</span>${x.pending && chat.state === 'working' ? html`<small class="sub">做完这一步就会看到</small>` : x.pending && chat.state === 'waiting' ? html`<small class="sub">处理完权限请求后就会看到</small>` : ''}</div></div></div>`;
  const live = last && chat.state === 'working' && !x.text, key = live ? 'live' : x.n, wait = last && x.grant && chat.state === 'waiting';
  const doing = live ? list(x.steps).filter(s => s.thought).at(-1)?.thought || chat.activity || '正在想' : '';
  const cards = wait ? todoList(app).filter((_, i) => todos(app)[i].detail?.[0]?.[1] === x.grant) : [];
  if (!live && !x.text && !x.steps?.length) return '';
  return html`<article class="hers" data-key="${key}">
    ${live ? html`<p class="doing" role="status"><i class="spin"></i><span>${doing}</span></p>` : prose(x.text)}
    ${list(x.published).map((p, i) => shipped(app, p, 'p' + i))}
    ${way(app, x, key)}
    ${wait ? cards.length ? html`<div class="card">${cards}</div>` : html`<p class="sub">等待批准权限。<a href="#home">前往首页</a></p>` : ''}</article>`;
}
