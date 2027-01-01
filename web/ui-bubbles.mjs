// A conversation, for groups and private chats alike. Everything in a line came from outside, so everything is escaped.
import {html, raw, attr, clock, daysAgo, sameDay} from './ui-dom.mjs';
import {icon} from './ui-icons.mjs';
import {picture} from './ui-kit.mjs';

const NAMES = {reply: '引用', at: '提及', video: '视频', audio: '语音', file: '文件', card: '分享', poke: '戳一戳', recall: '撤回了一条消息', image: '图片', other: '其他消息'};
/** Addresses that did not load. The window adds to it, 重试 takes them out. */
export const broken = new Set();
const LOCAL = /^\/(?:media\/[a-f0-9]{64}|demo-icon\/[0-9]\.svg)$/i, CLIP = /^\/clip\/[a-f0-9]{64}$/i;
const BILI = /^https:\/\/(?:www\.bilibili\.com\/video\/BV[0-9a-zA-Z]{10}|b23\.tv\/[a-zA-Z0-9_-]{1,36})\/?$/;
const MARKS = {视频: 'video', 短视频: 'video', 语音: 'audio', 音频: 'audio', 文件: 'file', 分享: 'card', 卡片: 'card', 链接: 'card', 回复: 'reply', 引用: 'reply', '引用消息，未展开': 'reply', '@': 'at', 提及: 'at'};
const clean = (s, max) => typeof s === 'string' ? s.replace(/[\u0000-\u001f\u007f\u202a-\u202e\u2066-\u2069]/g, ' ')
  .replace(/(?:https?:\/\/|www\.|file:\/\/|data:|[a-z]:[\\/])\S+|\[CQ:[^\]]*\]/gi, '').replace(/[0-9０-９]{5,}/g, '…').trim().slice(0, max) : '';

export const local = src => typeof src === 'string' && LOCAL.test(src) ? src : '';
export const photos = line => line.recalled ? [] : (Array.isArray(line.images) ? line.images : []).filter(local);

/** Known message parts only, without addresses, long numbers or duplicates. */
export function parts(line) {
  const out = [], seen = new Set();
  for (const p of Array.isArray(line.parts) ? line.parts.slice(0, 48) : []) {
    if (!p || !Object.hasOwn(NAMES, p.kind) || line.recalled && p.kind !== 'recall') continue;
    let label = clean(p.label, 96), detail = clean(p.detail, 360);
    if (p.kind === 'at') label = label.replace(/^[@＠]\s*/, '');
    if (['at', 'reply'].includes(p.kind) && (!label || label === '…')) label = '昵称未同步';
    const url = ['video', 'audio'].includes(p.kind) && typeof p.url === 'string' && CLIP.test(p.url) ? p.url : '';
    const link = p.kind === 'card' && typeof p.link === 'string' && BILI.test(p.link) ? p.link : '';
    const key = JSON.stringify([p.kind, url || link || label, url || link ? '' : detail]);
    if (seen.has(key)) continue;
    seen.add(key);
    out.push({kind: p.kind, label: label || NAMES[p.kind], detail: detail === label ? '' : detail, url, link});
  }
  return out;
}

/** The words of a message, without the markers that the parts already show. */
export function words(line, list = parts(line)) {
  if (line.recalled || line.side === 'system') return '';
  let text = String(line.body ?? line.text ?? '').trim();
  const pics = photos(line).length, has = new Set(list.map(p => p.kind));
  // How she files a sticker is her own note. The picture says it.
  if (line.side === 'self') text = text.replace(/^\[表情：.*$/gm, pics ? '' : '[表情]').trim();
  text = text.replace(/\]（表情包）/g, ']');  // A mark for the model. The picture says it.
  if (list.length) {
    text = text.replace(/[\[【〔]([^【〔\[\]】〕\n]{1,18})[\]】〕]/g, (all, name) => has.has(MARKS[name]) || name === '非文字消息' ? '' : all).replace(/\[CQ:[^\]]*\]/gi, '').trim();
    if (has.has('card')) text = text.replace(/https?:\/\/\S+/gi, '').trim();
    if (has.has('at')) text = text.replace(/[@＠][0-9０-９]{5,}/g, '').trim();
    for (const p of list) {
      if (p.kind === 'at') text = text.split('@' + p.label).join('').split('＠' + p.label).join('').trim();
      if (['file', 'video', 'audio', 'card'].includes(p.kind) && text === p.label) text = '';
    }
  }
  if (!pics && !list.length) return text || '〔非文字消息〕';
  return pics && /^(\s*[\[【〔](图片|图像|表情包|表情)[\]】〕]\s*)+$/.test(text) ? '' : text;
}

const again = src => html`<button type="button" class="text" data-do="reload" data-arg="${src}">重试</button>`;
const attachment = p => html`<span class="file" data-key="${p.url || p.label}">
  ${p.url && !broken.has(p.url) ? raw(`<${p.kind === 'video' ? 'video playsinline' : 'audio'} controls preload="none" data-hold="${p.url}" src="${p.url}"></${p.kind === 'video' ? 'video' : 'audio'}>`) : ''}
  <span class="file-line">${icon({video: 'play', audio: 'voice', card: 'link', image: 'picture'}[p.kind] || 'file')}<span><b>${p.label}</b>${['video', 'audio'].includes(p.kind) && (!p.url || broken.has(p.url)) ? html`<small>无法播放${p.url ? html` ${again(p.url)}` : ''}</small>` : ''}${p.detail ? html`<small>${p.detail}</small>` : ''}
  ${p.link ? html`<a href="${p.link}" target="_blank" rel="noopener noreferrer" referrerpolicy="no-referrer">在哔哩哔哩打开</a>` : ''}</span></span></span>`;

/** Which line is the last, for a page that stays on it. */
export const ending = lines => { const last = lines?.at(-1); return String(last?.mid || last?.ts || 'empty'); };
/** Someone is marking words in this bubble, not pressing it. Words marked elsewhere do not count: Safari keeps them through a click. */
export const marking = el => { const marked = getSelection(); return Boolean(marked?.toString() && marked.containsNode(el, true)); };

/** What one message says. pick: action that opens its details. A bubble is not a <button>, whose words cannot be marked. */
export function content(line, {pick = '', chosen = false} = {}) {
  const list = parts(line), text = words(line, list), at = list.filter(p => p.kind === 'at'), rest = list.filter(p => !['at', 'reply', 'poke', 'recall'].includes(p.kind));
  const quote = list.filter(p => p.kind === 'reply').map(p => html`<span class="quote"><b>${p.label}</b> ${p.detail || '原消息不可用'}</span>`);
  // A private answer is kept whole, a line for each message that QQ showed.
  const said = line.apart ? text.split('\n').map(s => s.trim()).filter(Boolean) : at.length || text ? [text] : [];
  const bubble = said.map((s, i) => html`<div class="bubble"${pick ? html` role="button" tabindex="0" data-do="${pick}"` : ''} data-arg="${line.mid ?? ''}"${attr('aria-pressed', chosen, 'true')} dir="auto">${i ? '' : at.map(p => html`<b class="at">@${p.label}</b> `)}${s}</div>`);
  const pics = photos(line).map((src, i) => broken.has(src) ? html`<span class="file" data-key="${src}"><span class="file-line">${icon('picture')}<span><b>图片</b><small>无法显示 ${again(src)}</small></span></span></span>` : html`<button type="button" class="photo" data-do="zoom" data-arg="${src}" aria-label="查看第 ${i + 1} 张图片"><img src="${src}" alt="图片" loading="lazy" decoding="async"></button>`);
  // A picture or a file has its own click, so its details open from a small button beside it.
  const info = !bubble.length && pick && line.mid && (pics.length || rest.length) ? html`<button type="button" class="msg-info" data-do="${pick}" data-arg="${line.mid}"${attr('aria-pressed', chosen, 'true')} aria-label="查看消息详情">${icon('info')}</button>` : '';
  return html`${quote}${bubble}${pics.length ? html`<span class="photos">${pics}</span>` : ''}${rest.map(attachment)}${info}`;
}

const notice = line => {
  const p = parts(line), n = p.find(x => ['recall', 'poke'].includes(x.kind)) || line.side === 'system' && p[0];
  return line.recalled || line.side === 'system' || n ? n?.label || (line.recalled ? NAMES.recall : NAMES.other) : '';
};
const STATE = {failed: ['发送失败', 'bad'], unknown: ['未收到回执', 'warn'], sending: ['正在发送', '']};

function stamp(ts, now, zone) {
  const day = ['今天', '昨天'][daysAgo(ts, now, zone)] || clock(ts, zone, {month: 'long', day: 'numeric', weekday: 'short'});
  return html`<b>${day}</b> ${clock(ts, zone)}`;
}

/** The whole conversation. after(line) may add a quiet note under a message. */
export function thread(lines, {now, zone, pick, chosen = '', after = () => '', person = ''} = {}) {
  const out = [];
  let run = null, before = 0;
  const close = () => {
    if (!run) return;
    const {line, mine, items, key} = run;
    out.push(html`<div class="run ${mine ? 'mine' : ''}" data-key="run-${key}">
      ${mine ? '' : html`<span class="who-pic">${line.speaker && person ? html`<button type="button" data-do="${person}" data-arg="${line.speaker}" aria-label="查看${line.name || '此人'}的资料">${picture(local(line.avatar), line.name, 28)}</button>` : picture(local(line.avatar), line.name, 28)}</span>`}
      <div class="run-main">${mine || run.plain ? '' : html`<span class="who-name">${line.name || '群友'}</span>`}${items}</div></div>`);
    run = null;
  };
  for (const [i, line] of lines.entries()) {
    const key = line.mid ?? line.seq ?? i, note = notice(line);
    if (!before || line.ts - before > 900 || !sameDay(line.ts, before, zone)) { close(); out.push(html`<div class="stamp" data-key="t-${key}">${stamp(line.ts, now, zone)}</div>`); }
    if (note) { close(); out.push(html`<div class="notice" data-key="n-${key}">${note}</div>`); before = line.ts; continue; }
    const mine = line.side === 'self', who = mine ? 'self' : line.speaker || line.name || 'other';
    if (!run || run.who !== who || line.ts - before > 300) { close(); run = {who, mine, line, key, items: [], plain: !pick && !line.speaker}; }
    const [label, tone] = mine && STATE[line.status] || [], extra = after(line);
    run.items.push(html`<div class="msg" id="m-${key}" data-key="m-${key}" title="${clock(line.ts, zone)}">${content(line, {pick, chosen: chosen === line.mid})}${label ? html`<span class="state ${tone}">${label}</span>` : ''}</div>${extra}`);
    before = line.ts;
  }
  close();
  return html`${out}`;
}
export const typing = () => html`<div class="run mine" data-key="typing"><div class="run-main"><span class="bubble dots" aria-label="正在输入"><i></i><i></i><i></i></span></div></div>`;
