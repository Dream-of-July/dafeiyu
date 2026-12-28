// Shared by the settings pages: pop-ups that run an action, saves that wait until she has finished, error words that are safe to show.
import {html, attr, num} from './ui-dom.mjs';
import {row, said} from './ui-kit.mjs';

const BUSY = '模型正在使用', STALE = '设置已被更新';
const PLAIN = {[STALE]: '设置已在其他位置更改，现已重新载入。请重试。', '请先填写所选 API 的密钥': '请先添加密钥，然后再切换。',
  '配置密钥失效': '密钥已失效。请选择“设置”并重新输入。', '请检查供应商、密钥格式和模型名': '密钥或模型名称的格式不正确，请核对后重试。', '请先检查接入': '未连接 QQ。请连接后再更改。'};
const sleep = ms => new Promise(done => setTimeout(done, ms));

/** Pop-up that runs actions[action]. A current value that is not in the list is shown too. options: [[value, label], …] */
export function pick(app, key, label, options, value, action, {sub, unusual = String, disabled} = {}) {
  const known = value === undefined || options.some(([v]) => String(v) === String(value));
  const list = known ? options : [...options, [value, unusual(value)]].sort((a, b) => a[0] - b[0]);
  return row(label, html`${said(app, key)}<select class="pick" data-change="${action}" aria-label="${label}"${attr('disabled', disabled)}>
    ${list.map(([v, text]) => html`<option value="${v}"${attr('selected', String(v) === String(value))}>${text}</option>`)}</select>`, {sub, key});
}

/** Switch that runs actions[action] instead of saving by itself. */
export const flip = (app, key, label, on, action, {sub, disabled} = {}) => row(label,
  html`${said(app, key)}<input class="switch" type="checkbox" role="switch" data-change="${action}" aria-label="${label}"${attr('checked', on)}${attr('disabled', disabled)}>`,
  {sub, key, tag: 'label', cls: disabled ? 'off' : ''});

/** Only words written for a person reach the page. Anything a provider sent back stays out. */
export function safe(message, fallback = '无法保存。请重试。') {
  const text = String(message || '');
  const known = Object.keys(PLAIN).find(x => text.includes(x));
  if (known) return PLAIN[known];
  return /[\u4e00-\u9fff]/.test(text) && text.length < 120 && !/sk-|https?:|[<>]/i.test(text) ? text : fallback;
}

/** Run work again while she is still thinking, and once more when another window saved first.
    again: false leaves the second try to the owner, for forms that would write over what the other window saved. */
export async function patient(app, key, work, {secret = '', again = true} = {}) {
  for (let waited = 0, reread = false; ;) {
    try { return await work(); }
    catch (error) {
      const text = String(error.message);
      if (text.includes(STALE) && !reread) {
        reread = true;
        app.S.controlVersion = (await app.api('state', {room: app.room})).controlVersion;
        if (!again) throw Error(PLAIN[STALE]);
      } else if (text.includes(BUSY) && waited < 20) {
        waited++;
        app.notes.set(key, {busy: true, wait: '将在当前回复完成后保存'});
        app.draw();
        await sleep(1000);
      } else throw Error(safe(secret && text.includes(secret) ? '' : text, '无法保存。请检查地址、模型和密钥。'));
    }
  }
}

/** Save several model settings in one request, with new keys when there are any. Keys are sent and forgotten. */
export const sendControls = (app, key, controls, credentials = {}) => app.run(key, async () => {
  const out = await patient(app, key, () => app.api('controls', {room: app.room, version: app.S.controlVersion, controls, credentials, manual: true}));
  app.S.controlVersion = out.version;
  await app.refresh();
}, '已保存');

const timers = new Map();
/** For steppers: show the number at once, send only the last one. send(value) returns a promise. */
export function later(app, key, value, send) {
  const soon = app.ui.soon ||= {};
  soon[key] = value;
  app.draw();
  clearTimeout(timers.get(key));
  timers.set(key, setTimeout(async () => {
    if (app.note(key).busy) return later(app, key, value, send);
    await app.run(key, () => send(value), '已保存');
    if (soon[key] === value) delete soon[key];
    app.draw();
  }, 450));
}
export const soon = (app, key, value) => app.ui.soon?.[key] ?? value;

/** Large headline card at the top of a settings page. tone: ok, warn, bad */
export const lead = (tone, head, line, act = '', figure = '') => html`<section class="lead card ${tone}" data-key="lead">
  <div class="lead-top"><div><h2>${head}</h2><p>${line}</p></div>${act ? html`<div class="lead-act">${act}</div>` : ''}</div>${figure}</section>`;
/** 2911000 as 291 万, small numbers in full */
export const wan = n => n < 10000 ? num(n) : `${n >= 1e6 ? Math.round(n / 1e4) : Math.round(n / 1e3) / 10} 万`;
/** The same with its unit: 291 万 Token, 1,500 Token */
export const tokens = n => `${wan(n)} Token`;
