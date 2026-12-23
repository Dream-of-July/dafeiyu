// Who she is. It reads like a page about a person; every text opens in a sheet to change.
import {html, attr} from './ui-dom.mjs';
import {icon} from './ui-icons.mjs';
import {GONE, button, said, spaced, text, unseen, waiting} from './ui-kit.mjs';
import {status} from './ui-status.mjs';
import * as owner from './ui-owner.mjs';

const texts = ({owner_name: name = '机主', defaults}) => ({
  persona: {title: '性格', path: 'settings.persona', max: 900, note: `每次发言前都会参考。与主人的关系请单独填写，此处不要提及${name}。`, rows: 12,
    check: v => !v ? '请填写性格，或选择“恢复默认”。' : v !== defaults?.persona && v.includes(name) ? `与${name}有关的内容，请写在“与主人的关系”中。` : ''},
  relationship: {title: '与主人的关系', path: 'settings.relationship', max: 600, note: '在私聊或群聊中单独与主人对话时参考。', rows: 6, tidy: v => v.replace(/\s*\n+\s*/g, ' '), check: v => v ? '' : '请填写此项，或选择“恢复默认”。'},
  overlay: {title: '长期要求', max: 6000, note: '适用于所有群聊和私聊，每次发言前都会参考。她不会透露原文，但可以发送其中的链接。', rows: 8, check: () => ''},
});
const value = (app, id) => id === 'overlay' ? app.ws?.overlay || '' : app.get(texts(app.S)[id].path) || '';
const original = (app, id) => id === 'overlay' ? app.ws?.overlay_default || '' : app.S.defaults?.[id] || '';

function editor(app, id) {
  const t = texts(app.S)[id], d = app.ui.draft, key = id === 'overlay' ? id : t.path, busy = app.note(key).busy, first = original(app, id);
  return html`<form data-submit="text-save"><h2>${t.title}</h2><p>${t.note}</p>
    <textarea class="area" name="text" rows="${t.rows}" data-input="text-type" aria-label="${t.title}"${attr('aria-invalid', d.error, 'true')} data-keep="${id}">${d.text}</textarea>
    <p class="count num ${d.text.length > t.max ? 'bad-text' : ''}">${d.text.length} / ${t.max}</p>
    ${d.error ? html`<p class="bad-text" role="alert">${d.error}</p>` : ''}
    <div class="foot">${id !== 'overlay' && first && first !== d.text ? html`<span class="said">${text('恢复默认', 'text-first')}</span>` : ''}${busy ? said(app, key) : ''}<button type="button" class="btn" data-do="sheet-no">取消</button><button class="btn go"${attr('disabled', busy)}>保存</button></div></form>`;
}
/** Where the opened entry is now. Another device may have changed the list meanwhile, so its number in it says nothing. */
const place = (app, d) => d.was ? app.S.settings.tastes.findIndex(t => t.topic === d.was.topic && t.stance === d.was.stance) : app.S.settings.tastes.length;
function tasteEditor(app) {
  const d = app.ui.draft, disabled = app.note('settings.tastes').busy;
  return html`<form data-submit="taste-save"><h2>${d.was ? '编辑喜好' : '添加喜好'}</h2><p>谈到这些话题时，她会更积极，并表达相应的态度。</p>
    <label class="field"><span>话题</span><input class="input" name="topic" value="${d.topic}" maxlength="20" placeholder="例如：动画电影" autocomplete="off"></label>
    <label class="field"><span>态度</span><input class="input" name="stance" value="${d.stance}" maxlength="80" placeholder="例如：喜欢用画面讲故事" autocomplete="off"></label>
    ${d.error ? html`<p class="bad-text" style="margin-top:12px" role="alert">${d.error}</p>` : ''}
    <div class="foot">${d.was ? html`<span class="said">${text('删除', 'taste-drop', '', {cls: 'bad', disabled})}</span>` : ''}<button type="button" class="btn" data-do="sheet-no">取消</button><button class="btn go"${attr('disabled', disabled)}>保存</button></div></form>`;
}

const block = (app, id, body, ready = true) => html`<section class="group" data-key="${id}"><header><h2>${texts(app.S)[id].title}</h2>${said(app, id === 'overlay' ? 'overlay' : texts(app.S)[id].path)}${ready ? html`<button type="button" class="btn" data-do="edit" data-arg="${id}">编辑</button>` : ''}</header><div class="block clear" data-lens>${body}</div></section>`;
const prose = words => html`<div class="prose">${words}</div>`;
/** Until the rules were read nobody may write new ones over them. */
function rules(app) {
  if (app.ws?.available === false) return '';
  const now = app.ws?.overlay;
  if (typeof now !== 'string') return block(app, 'overlay', app.wsError ? html`<div class="row"><span class="main">无法载入长期要求<small>${app.wsError}</small></span>${button('重试', 'rules-again')}</div>` : waiting(), false);
  return block(app, 'overlay', now ? prose(now) : html`<div class="row"><span class="main">暂无长期要求。<small>可添加需要她始终遵守的规则。</small></span></div>`);
}

export default {
  title: '性格',
  view(app) {
    const S = app.S, now = status(S), tastes = S.settings.tastes || [];
    return {flush: true, body: html`<div class="open">
      <section class="hero"><h2>大肥鱼</h2><p>${now.short}</p></section>
      ${block(app, 'persona', prose(value(app, 'persona')))}
      ${owner.block(app)}
      ${block(app, 'relationship', prose(value(app, 'relationship')))}
      <section class="group" data-key="tastes"><header><h2>喜好</h2>${said(app, 'settings.tastes')}${tastes.length < 60 ? button('添加', 'taste', -1) : ''}</header>
        <div class="block clear" data-lens>${tastes.length ? tastes.map((t, i) => html`<button type="button" class="row" data-do="taste" data-arg="${i}"><span class="main">${t.topic}<small>${t.stance}</small></span>${icon('go', 'go')}</button>`) : html`<div class="row"><span class="main">暂无喜好。<small>添加她喜欢或讨厌的事物，让她的表达更有主见。</small></span></div>`}</div></section>
      ${rules(app)}
    </div>`};
  },
  actions: {
    ...owner.actions,
    'rules-again': app => app.workshop(),
    edit: (app, el) => { const id = el.dataset.arg; app.ui.draft = {id, text: value(app, id), error: ''}; app.open(() => editor(app, id), {size: 'wide'}); },
    'text-type': (app, el) => { app.ui.draft.text = el.value; app.ui.draft.error = ''; app.draw(); },
    'text-first': app => { const d = app.ui.draft; d.text = original(app, d.id); document.querySelector('#sheet textarea').value = d.text; app.draw(); },
    'text-save': async app => {
      const d = app.ui.draft, t = texts(app.S)[d.id], key = d.id === 'overlay' ? d.id : t.path;
      if (app.note(key).busy) return;
      const next = (t.tidy || (v => v))(d.text.trim());
      d.error = next.length > t.max ? `不能超过 ${t.max} 个字，请删减 ${next.length - t.max} 个字。` : t.check(next);
      if (d.error) return app.draw();
      if (next === (d.id === 'overlay' ? app.ws?.overlay : app.get(t.path))) return app.close();
      const ok = d.id === 'overlay' ? await app.run('overlay', async () => { app.ws = {...app.ws, ...await app.api('ws-overlay', {text: next})}; }, '已保存') : await app.save(t.path, next);
      if (ok) { if (app.ui.draft === d) app.close(); return; }
      d.error = app.note(d.id === 'overlay' ? 'overlay' : t.path).error || '无法保存。';
      app.draw();
    },
    taste: (app, el) => { const was = app.S.settings.tastes[Number(el.dataset.arg)]; app.ui.draft = {was, topic: '', stance: '', ...was, error: ''}; app.open(() => tasteEditor(app)); },
    'taste-save': async (app, form) => {
      if (app.note('settings.tastes').busy) return;
      const d = app.ui.draft, list = [...app.S.settings.tastes], at = place(app, d), item = {topic: spaced(form.elements.topic.value), stance: spaced(form.elements.stance.value)};
      Object.assign(d, item, {error: item.topic && item.stance ? unseen(item.topic + item.stance) || (at < 0 ? GONE : '') : '请填写话题和态度。'});
      if (d.error) return app.draw();
      list[at] = item;
      if (await app.save('settings.tastes', list)) { if (app.ui.draft === d) app.close(); } else { d.error = app.note('settings.tastes').error; app.draw(); }
    },
    'taste-drop': async app => {
      if (app.note('settings.tastes').busy) return;
      const d = app.ui.draft, at = place(app, d);
      if (at < 0) { d.error = GONE; return app.draw(); }
      if (await app.save('settings.tastes', app.S.settings.tastes.filter((_, i) => i !== at))) { if (app.ui.draft === d) app.close(); return; }
      d.error = app.note('settings.tastes').error;
      app.draw();
    },
  },
};
