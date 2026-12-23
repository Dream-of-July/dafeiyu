// The pieces every page is built from. They only return markup; ui-main.mjs handles what happens.
//   data-do="name" data-arg="x"   click runs actions.name(app, element, event)
//   data-save="settings.share"    changing the control saves that value at once
//   data-change="name"            changing the control runs an action instead
import {html, attr} from './ui-dom.mjs';
import {icon} from './ui-icons.mjs';

/** Card of rows with an optional title, side note and footnote. */
export const group = (title, rows, {note, aside, key, cls = ''} = {}) => html`<section class="group ${cls}"${attr('data-key', key, key)}>
  ${title || aside ? html`<header>${title ? html`<h2>${title}</h2>` : ''}${aside}</header>` : ''}
  <div class="card">${rows}</div>
  ${note ? html`<footer>${note}</footer>` : ''}
</section>`;

/** Progress, success or error of the change with this key. */
export function said(app, key) {
  const n = app.note(key), id = attr('data-key', true, 'said-' + key);
  if (n.error) return html`<span class="said err"${id} role="alert">${n.error}</span>`;
  if (n.wait) return html`<span class="said"${id} role="status">${n.wait}</span>`;
  if (n.busy) return html`<span class="said"${id} role="status"><i class="spin"></i><span class="vh">正在保存</span></span>`;
  return n.done && n.done !== ' ' ? html`<span class="said"${id} role="status">${icon('check')} ${n.done}</span>` : '';
}

export const row = (label, control = '', {sub, key, cls = '', tag = 'div'} = {}) => html`<${tag === 'label' ? 'label' : 'div'} class="row ${cls}"${attr('data-key', key, key)}>
  <span class="main">${label}${sub ? html`<small>${sub}</small>` : ''}</span>${control}</${tag === 'label' ? 'label' : 'div'}>`;

/** Switch that saves `path` at once. The whole row is the target. */
export const toggle = (app, path, label, {sub, disabled, on} = {}) => row(label,
  html`${said(app, path)}<input class="switch" type="checkbox" role="switch" data-save="${path}" aria-label="${label}"${attr('checked', on ?? app.get(path))}${attr('disabled', disabled)}>`,
  {sub, key: path, tag: 'label', cls: disabled ? 'off' : ''});

/** Pop-up that saves `path` at once. options: [[value, label], …] */
export const choose = (app, path, label, options, {sub, disabled, kind, value = app.get(path)} = {}) => row(label,
  html`${said(app, path)}<select class="pick" data-save="${path}"${attr('data-kind', kind, kind)} aria-label="${label}"${attr('disabled', disabled)}>
    ${options.map(([v, text]) => html`<option value="${v}"${attr('selected', String(v) === String(value))}>${text}</option>`)}</select>`, {sub, key: path});

/** Two to five equal choices in one track; saves at once. */
export const segments = (app, path, label, options, {sub, value = app.get(path), change} = {}) => row(label,
  html`${said(app, path)}<span class="seg" role="radiogroup" aria-label="${label}">${options.map(([v, text]) => html`<label><input type="radio" name="${path}" value="${v}"${change ? attr('data-change', true, change) : attr('data-save', true, path)}${attr('checked', String(v) === String(value))}><span>${text}</span></label>`)}</span>`, {sub, key: path});

/** Whole number with − and +. The limits are the server's own. */
export function stepper(app, path, label, {min, max, step = 1, coarse = Infinity, unit = '', sub, value = app.get(path)} = {}) {
  const up = value >= coarse ? 5 : step, down = value > coarse ? 5 : step; // From coarse on, one press moves by five.
  const button = (to, sign, name) => html`<button type="button" data-do="step" data-arg="${path}" data-to="${to}" aria-label="${label}${name}"${attr('disabled', to < min || to > max)}>${sign}</button>`;
  return row(label, html`${said(app, path)}<span class="step"><output class="num">${value} ${unit}</output><span>${button(value - down, '−', '减少')}${button(value + up, '+', '增加')}</span></span>`, {sub, key: path});
}

/** One-line text that saves when you leave it. Esc puts the old text back. */
export const field = (app, path, label, {sub, max, placeholder = '', cls = 'short', kind, value = app.get(path)} = {}) => row(label,
  html`${said(app, path)}<input class="input ${cls}" data-save="${path}"${attr('data-kind', kind, kind)} value="${value ?? ''}" aria-label="${label}"${attr('maxlength', max, max)} placeholder="${placeholder}" autocomplete="off">`, {sub, key: path});

/** Spaces of any width become plain ones: a Chinese keyboard types wide ones, and the service takes only those it can print. */
export const spaced = text => text.replace(/\p{Zs}/gu, ' ').trim();
/** Said when an entry that is open here was changed or removed on another device. */
export const GONE = '此项已更改，请重新打开。';
/** Why the service would refuse these words although nothing wrong can be seen in them, or ''. */
export const unseen = text => /[\p{C}\p{Zl}\p{Zp}]/u.test(text) ? '包含无法保存的特殊字符或表情，请删除后重试。' : '';

export const button = (text, action, arg = '', {cls = '', disabled, busy} = {}) => html`<button type="button" class="btn ${cls}" data-do="${action}" data-arg="${arg}"${attr('disabled', disabled || busy)}>${busy ? html`<i class="spin"></i>` : ''}${text}</button>`;
export const text = (label, action, arg = '', {cls = '', disabled} = {}) => html`<button type="button" class="text ${cls}" data-do="${action}" data-arg="${arg}"${attr('disabled', disabled)}>${label}</button>`;
export const glass = (name, label, action, arg = '', pressed) => html`<button type="button" class="glass" data-lens data-do="${action}" data-arg="${arg}" aria-label="${label}" title="${label}"${pressed === undefined ? '' : attr('aria-pressed', true, String(pressed))}>${icon(name)}</button>`;

export const sideBar = (title, back = '') => html`<div class="side-bar">${back ? glass('back', '返回', 'side', back) : ''}<h2 class="cut">${title}</h2>${glass('close', '关闭', 'side-close')}</div>`;
export const search = (label, action, value = '') => html`<label class="find">${icon('search')}<input class="input" type="search" data-input="${action}" value="${value}" placeholder="${label}" aria-label="${label}" autocomplete="off"></label>`;
/** Faces and stickers that did not load. Asked for again on the next page, not on every redraw. */
export const lost = new Set();
export const found = src => src && !lost.has(src) ? src : '';
export const picture = (src, name, size = 28) => html`<span class="pic" style="--size:${size}px" aria-hidden="true">${[...String(name || '?')][0]}${found(src) ? html`<img src="${src}" alt="" loading="lazy" data-fallback>` : ''}</span>`;
export const empty = (title, line = '', action = '') => html`<div class="empty"><b>${title}</b>${line}${action ? html`<p style="margin-top:12px">${action}</p>` : ''}</div>`;
export const link = (hash, label, value = '', {pic = '', sub} = {}) => html`<a class="row" href="#${hash}">${pic}<span class="main">${label}${sub ? html`<small>${sub}</small>` : ''}</span><span class="value">${value}</span>${icon('go', 'go')}</a>`;
export const fold = (title, body, {key, aside = '', sub} = {}) => html`<details class="fold" data-keep${attr('data-key', key, key)}><summary><span class="main" style="flex:1;min-width:0">${title}${sub ? html`<small class="sub">${sub}</small>` : ''}</span>${aside}</summary><div>${body}</div></details>`;
/** Details only a developer needs, always folded. rows: [[name, value], …] */
export const tech = (rows, extra = '') => html`<details class="fold tech" data-keep><summary><span style="flex:1">技术细节</span></summary><div><dl>${rows.filter(([, v]) => v !== undefined && v !== null && v !== '').map(([k, v]) => html`<dt>${k}</dt><dd>${v}</dd>`)}</dl>${extra}</div></details>`;
export const waiting = (line = '正在读取…') => html`<div class="empty"><i class="spin"></i> ${line}</div>`;
