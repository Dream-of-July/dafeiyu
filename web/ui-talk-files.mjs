// Files for a conversation: adding, how far each one is, and what was sent.
import {html, attr} from './ui-dom.mjs';
import {icon} from './ui-icons.mjs';
import {found} from './ui-kit.mjs';
import {list} from './ui-skill-logic.mjs';

const MOST = 10, MB = 1024 * 1024;
const KINDS = {pdf: 'PDF', word: '文稿', sheet: '表格', slides: '幻灯片', text: '文本', image: '图片', video: '视频', audio: '录音', archive: '压缩包', web: '网页', mail: '邮件', book: '电子书'};
const BUSY = new Set(['sending', 'converting']);
let made = 0;

/** What is waiting to be sent, for each conversation. It stays while other pages are looked at. */
export const files = (app, cid) => (app.files ||= {})[cid] || [];
export const reading = (app, cid) => files(app, cid).some(f => BUSY.has(f.state));
export const refused = (app, cid) => files(app, cid).some(f => f.state === 'failed');
export const ids = (app, cid) => files(app, cid).filter(f => f.state === 'ready').map(f => f.id);
export const waitingFiles = app => Object.values(app.files || {}).some(l => l.length);
const size = n => n < MB ? Math.max(1, Math.round(n / 1024)) + ' KB' : (n / MB).toFixed(1).replace(/\.0$/, '') + ' MB';

/** The small picture of a waiting file, or of one that went with a conversation. */
const small = (f, cid = '') => found(f.thumb || cid && f.kind === 'image' ? `/api/ws-upload-thumb/${cid && cid + '/'}${f.id}` : '');
function face(f, cid) {
  const src = small(f, cid);
  return html`<span class="file-pic">${src ? html`<img src="${src}" alt="" data-fallback>` : icon(f.kind === 'image' ? 'picture' : f.kind === 'audio' ? 'voice' : 'file')}</span>`;
}
const state = f => f.state === 'sending' ? `正在上传 ${Math.floor((f.part || 0) * 100)}%` : f.state === 'converting' ? '正在读取' : f.state === 'failed' ? f.message : f.summary || [KINDS[f.kind], size(f.size)].filter(Boolean).join('，');

/** Above the message field. */
export function tray(app, cid) {
  const all = files(app, cid);
  if (!all.length) return '';
  return html`<ul class="files" aria-label="要发送的文件">${all.map(f => html`<li class="file-chip ${f.state}" data-key="${f.key}">${BUSY.has(f.state) ? html`<span class="file-pic"><i class="spin"></i></span>` : face(f)}
    <span class="main"><b class="cut">${f.name}</b><small${attr('role', f.state === 'failed', 'alert')}>${state(f)}</small>${list(f.notes).map(n => html`<small>${n}</small>`)}</span>
    <button type="button" class="file-off" data-do="talk-file-off" data-arg="${f.key}" aria-label="移除 ${f.name}" title="移除">${icon('close')}</button></li>`)}</ul>`;
}
export const adder = (off) => html`<label class="round add" title="添加文件"><span class="vh">添加文件</span><input type="file" multiple data-change="talk-files"${attr('disabled', off)}>${icon('plus')}</label>`;
/** In what was said. */
export const sent = (all, cid) => list(all).length ? html`<ul class="files sent" aria-label="文件">${list(all).map(f => html`<li class="file-chip" data-key="${f.id}">${face(f, cid)}<span class="main"><b class="cut">${f.name}</b><small>${f.summary || [KINDS[f.kind], size(f.size)].filter(Boolean).join('，')}</small></span></li>`)}</ul>` : '';

/** Said until the first file has been sent: where it is read and who receives it. */
const KEY = 'dfy.filesTold';
export const told = () => { try { return Boolean(localStorage.getItem(KEY)); } catch { return false; } };
export const tell = () => { try { localStorage.setItem(KEY, '1'); } catch { /* it is said again next time */ } };
export const notice = (app, cid, provider) => refused(app, cid) ? html`<p class="sub file-note">移除没有读成的文件后，就可以发送。</p>` : !files(app, cid).length || told() ? '' : html`<p class="sub file-note">文件内容将发送到 ${provider || '你选择的模型服务'}。${app.phone ? '上传时没有加密，请使用信任的 Wi-Fi。' : ''}</p>`;

export function add(app, cid, picked) {
  const all = (app.files ||= {})[cid] ||= [], room = MOST - all.length, take = [...picked].slice(0, Math.max(0, room));
  app.notes.delete('talk-file');
  if (picked.length > room) app.notes.set('talk-file', {error: `一次最多添加 ${MOST} 个文件。`});
  for (const file of take) {
    const video = /^video\//.test(file.type), most = video ? 48 : 32, item = {key: 'f' + ++made, name: file.name || '粘贴的图片.png', size: file.size, state: 'sending', part: 0};
    all.push(item);
    if (!file.size) Object.assign(item, {state: 'failed', message: '这是一个空文件。'});
    else if (file.size > most * MB) Object.assign(item, {state: 'failed', message: `文件太大，${video ? '视频' : '单个文件'}最大 ${most} MB。`});
    else item.file = file;
  }
  app.draw();
  return next(app);
}
/** One upload after another: two large files at once only make both slow. */
async function next(app) {
  if (app.uploading) return;
  const item = Object.values(app.files).flat().find(f => f.file);
  if (!item) return;
  app.uploading = true;
  const {file} = item, stop = item.stop = new AbortController();
  delete item.file;
  try {
    const out = await app.api.upload(file, item.name, {signal: stop.signal, progress: part => { item.part = part; app.draw(); }});
    Object.assign(item, {id: out.id, state: out.state || 'converting'});
    if (item.gone) drop(app, item);
  } catch (e) { Object.assign(item, {state: 'failed', message: e.message}); } finally { app.uploading = false; delete item.stop; }
  app.draw();
  follow(app);
  return next(app);
}
const drop = (app, item) => { if (item.id) Promise.resolve(app.api('ws-upload-drop', {id: item.id})).catch(() => {}); };

/** Asks how far the reading is, until nothing is being read. */
export function follow(app) {
  clearTimeout(app.filesTimer);
  const busy = Object.values(app.files || {}).flat().filter(f => f.state === 'converting' && f.id);
  if (!busy.length) return;
  app.filesTimer = setTimeout(async () => {
    try {
      const {items: now} = await app.api('ws-upload-state', {ids: busy.map(f => f.id)});
      for (const f of busy) Object.assign(f, now.find(x => x.id === f.id) || {state: 'failed', message: '文件已过期，请重新添加。'}, {name: f.name});
      app.draw();
    } catch { /* asked again */ }
    follow(app);
  }, 700);
}

export function remove(app, cid, key) {
  const item = files(app, cid).find(f => f.key === key);
  if (!item) return;
  app.files[cid] = files(app, cid).filter(f => f !== item);
  app.notes.delete('talk-file');
  cancel(app, item);
  app.draw();
}
function cancel(app, item) {
  item.gone = true;
  item.stop?.abort();
  drop(app, item);
}
export function discard(app, cid) {
  const all = files(app, cid);
  delete app.files[cid];
  for (const item of all) cancel(app, item);
  follow(app);
}
/** What went with a message is no longer waiting. What was added meanwhile stays. */
export function clear(app, cid, gone) {
  app.files[cid] = files(app, cid).filter(f => !gone.includes(f.id));
  if (!app.files[cid].length) delete app.files[cid];
}
