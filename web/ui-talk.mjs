// 对话: talking with her about what she should be able to do.
import {html, attr} from './ui-dom.mjs';
import {icon} from './ui-icons.mjs';
import {button, empty, glass, group, row, said, sideBar, text, waiting} from './ui-kit.mjs';
import {face} from './ui-sea.mjs';
import {barred, list, titleOf} from './ui-skill-logic.mjs';
import {chats, id, message, side} from './ui-talk-log.mjs';
import {menu, same} from './ui-talk-models.mjs';
import {costs, money} from './ui-skill-budget.mjs';
import {heard, mic, voiceActions} from './ui-talk-voice.mjs';
import {add, adder, clear, files, follow, ids, notice, reading, refused, remove, tell, tray} from './ui-talk-files.mjs';

const MOST = 20000;
const IDEAS = ['下雨的时候，提醒群里的人带伞', '帮大家记住谁答应过请客', '每天早上发一份动画更新表'];
/** What is typed for each conversation. It stays while other pages are looked at. */
const draft = app => app.drafts[id(app)] || '';

/** One read at a time for the open conversation. What was loaded above the newest part stays. */
async function read(app, before) {
  const ui = app.ui, cid = id(app);
  if (!cid || before && ui.older) return;
  if (!before && ui.reading) { ui.again = true; return; }
  ui[before ? 'older' : 'reading'] = true;
  try {
    do {
      ui.again = false;
      const out = await app.api('ws-chat', before ? {id: cid, before} : {id: cid}), had = ui.items || [];
      if (app.ui !== ui) return;
      const first = out.items[0]?.n ?? Infinity;
      if (before) Object.assign(ui, {items: [...out.items.filter(x => x.n < before), ...had], more: out.more});
      else {
        const older = had.filter(x => x.n < first);
        Object.assign(ui, {items: [...older, ...out.items], more: older.length ? ui.more : out.more, chat: out.chat, error: ''});
        const known = chats(app).find(c => c.id === cid);
        if (known) Object.assign(known, out.chat);
      }
    } while (ui.again && !before);
  } catch (e) { if (app.ui === ui) { ui.error = e.message; ui.gone = /找不到/.test(e.message); } } finally { ui[before ? 'older' : 'reading'] = false; }
  if (app.ui !== ui) return;
  app.draw();
  if (!before) pace(app, ui);
}
/** While she works the page follows more closely than the usual poll. */
function pace(app, ui) {
  clearTimeout(ui.timer);
  if (ui.chat?.state !== 'working' || typeof document === 'undefined') return;
  ui.timer = setTimeout(() => { if (app.ui === ui) document.hidden ? pace(app, ui) : read(app); }, 1500);
}
async function lines(app, refresh) {
  try { app.lines = (await app.api('ws-chat-lines', refresh ? {refresh: true} : {})).lines; app.draw(); } catch { /* the choice stays as it is */ }
}

/** Which model answers here. Before the first message it is the one used last. */
function chosen(app) {
  const {ui} = app;
  if (ui.line !== undefined) return ui.line;
  if (id(app)) return ui.chat?.line ?? null;
  const last = chats(app)[0]?.line ?? null;
  return !app.lines || app.lines.some(l => same(l.line, last)) ? last : null;
}
function composer(app, off) {
  const cid = id(app), busy = app.note('talk').busy, working = app.ui.chat?.state === 'working' && cid, words = draft(app), about = !cid && app.about, can = app.ws?.files?.available, some = files(app, cid);
  const line = list(app.lines).find(l => same(l.line, chosen(app))), blind = (app.ui.chat?.blind || line?.images === false) && [...some, ...list(app.ui.items).flatMap(x => list(x.files))].some(f => f.kind === 'image');
  return html`<form class="composer" data-submit="talk" data-key="composer-${cid || 'new'}">
    ${about ? html`<p class="about-chip"><span class="cut">关于“${about.title}”</span>${glass('close', '移除', 'talk-about-off')}</p>` : ''}
    ${tray(app, cid)}${notice(app, cid, line?.provider)}
    <div class="composer-box">${can ? adder(off) : ''}<textarea class="area" data-input="talk-draft" data-enter rows="1" maxlength="${MOST}" aria-label="给她的消息" placeholder="${cid ? '接着说' : '说说你想让她会什么'}"${attr('disabled', off)}>${words}</textarea>${mic(app, off)}
      ${working ? html`<button type="button" class="round stop" data-do="talk-stop" aria-label="停止" title="停止"${attr('disabled', app.note('talk-stop').busy)}><i></i></button>` : ''}
      <button class="round send" aria-label="发送" title="发送"${attr('disabled', off || busy || reading(app, cid) || refused(app, cid) || !words.trim() && !some.length)}>${busy ? html`<i class="spin"></i>` : icon('up')}</button></div>
    ${heard(app)}${blind ? html`<p class="sub file-note">这个模型看不了图片，只能读文字。可以在下方换一个模型。</p>` : ''}
    ${said(app, 'talk')}${said(app, 'talk-file')}${said(app, 'talk-stop')}${said(app, 'talk-line')}
    <div class="composer-foot">${menu(list(app.lines), chosen(app))}<span class="gap"></span>${app.ws?.spend ? text(money(app.ws.spend), 'talk-side', 'cost') : ''}</div></form>`;
}

function details(app, chat) {
  const {about} = chat, made = about && list(app.ws?.[about.kind + 's']).some(t => t.name === about.name);
  return html`${sideBar('对话详情')}
    ${group('', html`${row('名称', html`<input class="input short" data-change="talk-name" value="${chat.title}" maxlength="40" aria-label="对话名称" autocomplete="off">`)}
      ${made ? row('相关能力', button(about.title, 'ability', `${about.kind}-${about.name}`)) : ''}${chat.model ? row('模型', html`<span class="value">${chat.model}</span>`) : ''}`)}
    ${said(app, 'talk-more')}
    <div class="card" style="margin-top:20px"><div class="pad">${button('删除对话', 'talk-delete', '', {cls: 'bad', disabled: chat.state === 'working'})}<p class="sub" style="margin-top:8px">${chat.state === 'working' ? '停止后才能删除。' : '已完成的能力不受影响。'}</p></div></div>`;
}
const costSide = app => html`${sideBar('今天的花费')}${costs(app)}`;

export function talk(app) {
  const {ui} = app, cid = id(app), chat = ui.chat, w = app.ws, stop = barred(w), part = ui.side === 'cost' && w?.spend ? costSide(app) : ui.side === 'chat' && chat ? details(app, chat) : '';
  if (w?.available && !ui.asked) { ui.asked = true; lines(app); }
  const base = {list: side(app), side: part, deep: true, back: '#skills', title: chat?.title || (cid ? '对话' : '新对话')};
  let body;
  if (!cid) {
    body = html`<div class="hello">${face(88, app.look)}<h2>想让我学会什么？</h2>${stop ? html`<p class="sub">${stop}</p>` : app.about ? '' : html`<div class="ideas">${IDEAS.map(x => html`<button type="button" class="btn" data-do="talk-idea" data-arg="${x}">${x}</button>`)}</div>`}</div>`;
  } else if (ui.gone) return {...base, body: empty('找不到这段对话', '可能已在别处删除。', html`<a class="btn" href="#skills/chat">新对话</a>`)};
  else if (!ui.items) return {...base, body: ui.error ? empty('无法载入', ui.error, button('重试', 'talk-again')) : waiting('正在载入…')};
  else body = html`${ui.more ? html`<p class="notice">${text('显示更早的内容', 'talk-older')}</p>` : ''}${ui.items.map((x, i) => message(app, x, i === ui.items.findLastIndex(y => y.who !== 'you' || !y.pending), chat))}`;
  const end = ui.items?.at(-1);
  return {...base, stick: end ? [end.n, end.text.length, end.steps?.length, chat.state].join() : '', tools: chat ? glass('info', '对话详情', 'talk-side', 'chat', ui.side === 'chat') : '',
    body: html`<div class="session"><div class="thread chat-log">${body}</div>${composer(app, !w?.available)}</div>`};
}

export const enterTalk = app => { follow(app); if (app.route.part === 'chat') read(app); };
/** Files dropped on the page or pasted into it. */
export const takeFiles = (app, picked) => { if (app.route.part === 'chat' && !app.ui.gone && app.ws?.available && app.ws.files?.available) add(app, id(app), picked); };
/** Between polls nothing is read again unless the list says that something moved. */
export function tickTalk(app) {
  const {ui} = app, now = chats(app).find(c => c.id === id(app));
  if (app.route.part === 'chat' && id(app) && !ui.gone && (!ui.chat || ui.error || now && (now.unread || now.updated_at !== ui.chat.updated_at || now.state !== ui.chat.state))) read(app);
}
/** Open the conversation in which this was made, or a new one that knows what it is about. */
export async function talkAbout(app, about) {
  const out = await app.run('talk-open', () => app.api('ws-chat-open', {about}));
  if (!out) return;
  app.close?.();
  app.about = out.id ? null : about;
  app.go('skills/chat' + (out.id ? '/' + out.id : ''));
}

const type = (app, words) => { const had = Boolean(draft(app).trim()); app.drafts[id(app)] = words; if (had !== Boolean(words.trim())) app.draw(); };
export const talkActions = {...voiceActions,
  'talk-draft'(app, el) {
    // Older Safari does not grow a field with its text.
    if (el.style && !globalThis.CSS?.supports?.('field-sizing', 'content')) { el.style.height = 'auto'; el.style.height = el.scrollHeight + 'px'; }
    type(app, el.value);
  },
  'talk-files'(app, el) { const picked = [...el.files]; el.value = ''; if (picked.length) return add(app, id(app), picked); },
  'talk-file-off': (app, el) => remove(app, id(app), el.dataset.arg),
  'talk-idea'(app, el) {
    app.drafts[''] = el.dataset.arg;
    const area = globalThis.document?.querySelector('.composer textarea');
    if (area) { area.value = area.defaultValue = el.dataset.arg; area.focus(); } // drawing keeps what was typed there
    app.draw();
  },
  'talk-about-off': app => { app.about = null; app.draw(); },
  async talk(app, form) {
    const cid = id(app), words = draft(app).trim(), {ui} = app, going = ids(app, cid);
    if (!words && !going.length || reading(app, cid) || refused(app, cid)) return;
    if (words.length > MOST) { app.notes.set('talk', {error: '不能超过 20,000 个字。'}); return app.draw(); }
    const out = await app.run('talk', () => app.api('ws-chat-send', {...(cid ? {id: cid, text: words} : {text: words, line: chosen(app), ...(app.about ? {about: app.about} : {})}), ...(going.length ? {files: going} : {})}));
    if (!out) return;
    if (going.length) { clear(app, cid, going); tell(); }
    // Words typed while it was on its way belong to the next message.
    if ((app.drafts[cid] || '').trim() === words) { delete app.drafts[cid]; const area = form?.querySelector('textarea'); if (area) area.value = ''; }
    if (!cid) app.about = null;
    if (app.ui !== ui) return;
    app.workshop();
    if (cid) return read(app);
    app.go('skills/chat/' + out.id);
  },
  'talk-stop': app => app.run('talk-stop', async () => { await app.api('ws-chat-stop', {id: id(app)}); await read(app); }),
  async 'talk-line'(app, el) {
    const line = el.value ? JSON.parse(el.value) : null, {ui} = app;
    ui.line = line;
    if (!id(app)) return app.draw();
    const ok = await app.run('talk-line', () => app.api('ws-chat-line', {id: id(app), line}), '已更改');
    ui.line = undefined;
    if (ok && ui.chat) ui.chat.line = line;
    app.draw();
  },
  'talk-side': (app, el) => { app.ui.side = app.ui.side === el.dataset.arg ? null : el.dataset.arg; app.draw(); },
  'talk-older': app => read(app, app.ui.items[0].n),
  'talk-again': app => { app.ui.error = ''; app.draw(); read(app); },
  'talk-name': (app, el) => { const title = el.value.trim(); if (title && title !== app.ui.chat.title) return app.run('talk-more', async () => { await app.api('ws-chat-rename', {id: id(app), title}); await read(app); app.workshop(); }, '已保存'); },
  async 'talk-delete'(app) {
    const cid = id(app);
    if (!await app.confirm({title: '要删除这段对话吗？', text: '聊天记录将被删除，无法恢复。已完成的能力不受影响。', yes: '删除', bad: true})) return;
    if (!await app.run('talk-more', () => app.api('ws-chat-delete', {id: cid}))) return;
    delete app.drafts[cid];
    if (app.ws) app.ws.chats = chats(app).filter(c => c.id !== cid);
    app.go('skills');
  },
  /** From a tool that broke, from the page of one, or from a change to her own code. */
  'talk-about'(app, el) {
    const key = el.dataset.arg, [, kind = 'tool', name] = key.match(/^(?:(hook|patch):)?(.+)$/);
    return talkAbout(app, {kind, name, title: titleOf(app, key)});
  },
};
