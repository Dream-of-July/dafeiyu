// Who she is: the characters to choose from, and everything about the chosen one. Every text opens in a sheet to change.
import {html, attr} from './ui-dom.mjs';
import {icon} from './ui-icons.mjs';
import {GONE, button, fold, said, spaced, text, unseen} from './ui-kit.mjs';
import {status} from './ui-status.mjs';
import * as owner from './ui-owner.mjs';
import {got, hold, intro, isOn, noteOf, put, read, sample, tiles, viewed} from './ui-cast.mjs';
import {account, news} from './ui-cast-qq.mjs';
import {learned, learnedActions} from './ui-learned.mjs';
import {editActions, ending, lines, nameRow, pictures, place as places, split} from './ui-cast-edit.mjs';

const texts = ({owner_name: name = '机主', defaults}) => ({
  persona: {title: '性格', max: 900, rows: 12,
    check: v => !v ? '请填写性格。' : v !== defaults?.persona && v.includes(name) ? `与${name}有关的内容，请写在“与主人的关系”中。` : ''},
  relationship: {title: '与主人的关系', max: 600, rows: 6, tidy: v => v.replace(/\s*\n+\s*/g, ' '), check: v => v ? '' : '请填写此项。'},
  manner: {title: '说话方式', max: 2000, rows: 10, tidy: v => v.replace(/\s*\n+\s*/g, '\n'), check: () => ''},
  overlay: {title: '长期要求', max: 6000, note: '她不会透露原文，但可以发送其中的链接。', rows: 8, check: () => ''},
});
const value = (app, id) => id === 'overlay' ? app.ws?.overlay || '' : got(app, id) || '';
const original = (app, id) => id === 'overlay' ? app.ws?.overlay_default || '' : viewed(app).id === 'dafeiyu' && app.S.defaults?.[id] || '';
const noteKey = (app, id) => id === 'overlay' ? id : noteOf(app, id);

function editor(app, id) {
  const t = texts(app.S)[id], d = app.ui.draft, key = noteKey(app, id), busy = app.note(key).busy, first = original(app, id);
  return html`<form data-submit="text-save"><h2>${t.title}</h2>${t.note ? html`<p>${t.note}</p>` : ''}
    <textarea class="area" name="text" rows="${t.rows}" data-input="text-type" aria-label="${t.title}"${attr('aria-invalid', d.error, 'true')} data-keep="${id}">${d.text}</textarea>
    <p class="count num ${d.text.length > t.max ? 'bad-text' : ''}">${d.text.length} / ${t.max}</p>
    ${d.error ? html`<p class="bad-text" role="alert">${d.error}</p>` : ''}
    <div class="foot">${id !== 'overlay' && first && first !== d.text ? html`<span class="said">${text('恢复默认', 'text-first')}</span>` : ''}${busy ? said(app, key) : ''}<button type="button" class="btn" data-do="sheet-no">取消</button><button class="btn go"${attr('disabled', busy)}>保存</button></div></form>`;
}
/** Where the opened entry is now. Another device may have changed the list meanwhile, so its number in it says nothing. */
const place = (app, d) => d.was ? got(app, 'tastes').findIndex(t => t.topic === d.was.topic && t.stance === d.was.stance && String(t.also || '') === String(d.was.also || '')) : got(app, 'tastes').length;
function tasteEditor(app) {
  const d = app.ui.draft, disabled = app.note(noteOf(app, 'tastes')).busy;
  return html`<form data-submit="taste-save"><h2>${d.was ? '编辑喜好' : '添加喜好'}</h2><p>谈到这些话题时，她会更积极，并表达相应的态度。</p>
    <label class="field"><span>话题</span><input class="input" name="topic" value="${d.topic}" maxlength="20" placeholder="例如：动漫" autocomplete="off"></label>
    <label class="field"><span>态度</span><input class="input" name="stance" value="${d.stance}" maxlength="80" placeholder="例如：喜欢用画面讲故事" autocomplete="off"></label>
    ${viewed(app).bare ? '' : html`<label class="field"><span>其他说法</span><input class="input" name="also" value="${d.also}" maxlength="440" placeholder="例如：动画、番剧" autocomplete="off"></label>`}
    ${d.error ? html`<p class="bad-text" style="margin-top:12px" role="alert">${d.error}</p>` : ''}
    <div class="foot">${d.was ? html`<span class="said">${text('删除', 'taste-drop', '', {cls: 'bad', disabled})}</span>` : ''}<button type="button" class="btn" data-do="sheet-no">取消</button><button class="btn go"${attr('disabled', disabled)}>保存</button></div></form>`;
}

const block = (title, key, body) => html`<section class="group" data-key="${key}"><header><h2>${title}</h2></header><div class="block clear" data-lens>${body}</div></section>`;
/** One line of a text, which opens to be read and changed. */
const entry = (app, id) => html`<button type="button" class="row" data-key="${id}" data-do="edit" data-arg="${id}"><span class="main">${texts(app.S)[id].title}<small class="cut">${value(app, id) || '未填写'}</small></span>${said(app, noteKey(app, id))}${icon('go', 'go')}</button>`;
/** Until the rules were read nobody may write new ones over them. */
function rules(app) {
  if (app.ws?.available === false) return '';
  if (typeof app.ws?.overlay === 'string') return entry(app, 'overlay');
  return html`<div class="row" data-key="overlay">${app.wsError ? html`<span class="main">无法载入长期要求<small>${app.wsError}</small></span>${button('重试', 'rules-again')}` : html`<span class="main">长期要求</span><i class="spin"></i>`}</div>`;
}
function likes(app) {
  const list = got(app, 'tastes') || [];
  return fold('喜好', html`${list.length ? list.map((t, i) => html`<button type="button" class="row" data-do="taste" data-arg="${i}"><span class="main">${t.topic}<small>${t.stance}</small></span>${icon('go', 'go')}</button>`) : html`<p class="sub">添加她喜欢或讨厌的事物，让她的表达更有主见。</p>`}
    ${list.length < 60 ? html`<div class="row">${button('添加', 'taste', -1)}</div>` : ''}`, {key: 'tastes', sub: list.length ? `${list.length} 项` : '未添加', aside: said(app, noteOf(app, 'tastes'))});
}

export default {
  title: '形象和性格',
  enter: read,
  /** Somebody else is tried on: the page takes her look, and nothing changes in the chats. */
  her: app => isOn(app) ? null : viewed(app),
  view(app) {
    const S = app.S, c = viewed(app), on = isOn(app, c), full = !c.bare;
    return {flush: true, body: html`<div class="open">
      <section class="hero"><h2>${c.name}</h2><p>${on ? status(S).short : intro(c)}</p></section>
      ${full ? tiles(app) : app.castError ? html`<p class="cast-note">无法载入其他形象。${text('重试', 'cast-again')}</p>` : ''}
      ${on ? '' : html`<section data-key="try"><div class="hero-act">${button('切换为' + c.name, 'cast-on', '', {cls: 'go big', busy: app.note('cast-on').busy})}${said(app, 'cast-on')}</div><p class="cast-note">QQ 的头像、昵称和群昵称会一起更换。</p>${sample(c)}</section>`}
      ${news(app)}
      ${full ? block('形象', 'looks', html`${nameRow(app)}${account(app)}${places(app)}${pictures(app)}`) : ''}
      ${block('性格和说话', 'character', html`${entry(app, 'persona')}${full ? html`${entry(app, 'manner')}${on ? learned(app) : ''}${lines(app)}` : ''}${likes(app)}${on ? rules(app) : ''}`)}
      ${block('主人', 'orders', html`${on ? owner.row(app) : ''}${entry(app, 'relationship')}`)}
      ${ending(app)}
    </div>`};
  },
  actions: {
    ...owner.actions, ...editActions, ...learnedActions,
    'cast-again': read,
    'rules-again': app => app.workshop(),
    edit: (app, el) => { hold(app); const id = el.dataset.arg; app.ui.draft = {id, text: value(app, id), error: ''}; app.open(() => editor(app, id), {size: 'wide'}); },
    'text-type': (app, el) => { app.ui.draft.text = el.value; app.ui.draft.error = ''; app.draw(); },
    'text-first': app => { const d = app.ui.draft; d.text = original(app, d.id); document.querySelector('#sheet textarea').value = d.text; app.draw(); },
    'text-save': async app => {
      const d = app.ui.draft, t = texts(app.S)[d.id], key = noteKey(app, d.id);
      if (app.note(key).busy) return;
      const next = (t.tidy || (v => v))(d.text.trim());
      d.error = next.length > t.max ? `不能超过 ${t.max} 个字，请删减 ${next.length - t.max} 个字。` : t.check(next);
      if (d.error) return app.draw();
      if (next === (d.id === 'overlay' ? app.ws?.overlay : got(app, d.id))) return app.close();
      const ok = d.id === 'overlay' ? await app.run('overlay', async () => { app.ws = {...app.ws, ...await app.api('ws-overlay', {text: next})}; }, '已保存') : await put(app, d.id, next);
      if (ok) { if (app.ui.draft === d) app.close(); return; }
      d.error = app.note(key).error || '无法保存。';
      app.draw();
    },
    taste: (app, el) => { hold(app); const was = got(app, 'tastes')[Number(el.dataset.arg)]; app.ui.draft = {was, topic: '', stance: '', ...was, also: (was?.also || []).join('、'), error: ''}; app.open(() => tasteEditor(app)); },
    'taste-save': async (app, form) => {
      if (app.note(noteOf(app, 'tastes')).busy) return;
      const d = app.ui.draft, list = [...got(app, 'tastes')], at = place(app, d), item = {topic: spaced(form.elements.topic.value), stance: spaced(form.elements.stance.value)}, also = split(form.elements.also?.value || '').filter(x => x !== item.topic);
      if (form.elements.also) item.also = also;
      Object.assign(d, item, {also: also.join('、'), error: item.topic && item.stance ? unseen(item.topic + item.stance + also.join('')) || (also.length > 20 || also.some(x => x.length > 20) ? '其他说法最多 20 个，每个不超过 20 个字。' : '') || (at < 0 ? GONE : '') : '请填写话题和态度。'});
      if (d.error) return app.draw();
      list[at] = item;
      if (await put(app, 'tastes', list)) { if (app.ui.draft === d) app.close(); } else { d.error = app.note(noteOf(app, 'tastes')).error; app.draw(); }
    },
    'taste-drop': async app => {
      if (app.note(noteOf(app, 'tastes')).busy) return;
      const d = app.ui.draft, at = place(app, d);
      if (at < 0) { d.error = GONE; return app.draw(); }
      if (await put(app, 'tastes', got(app, 'tastes').filter((_, i) => i !== at))) { if (app.ui.draft === d) app.close(); return; }
      d.error = app.note(noteOf(app, 'tastes')).error;
      app.draw();
    },
  },
};
