// Who she is. It reads like a page about a person; every text opens in a sheet to change.
import {html, attr} from './ui-dom.mjs';
import {icon} from './ui-icons.mjs';
import {button, said, text, waiting} from './ui-kit.mjs';
import {status} from './ui-status.mjs';

const texts = ({owner_name: owner = '机主', defaults}) => ({
  persona: {title: '她的性格', path: 'settings.persona', max: 900, note: `她每次开口前都会先看这段。和你的关系另外写，这里不要提到${owner}。`, rows: 12,
    check: v => !v ? '性格不能空着，可以点「恢复默认」。' : v !== defaults?.persona && v.includes(owner) ? `和${owner}有关的，写到「和你的关系」里。` : ''},
  relationship: {title: '和你的关系', path: 'settings.relationship', max: 600, note: '私聊和群里只跟你说话时，她会参考这段。', rows: 6, tidy: v => v.replace(/\s*\n+\s*/g, ' '), check: v => v ? '' : '这段不能空着，可以点「恢复默认」。'},
  overlay: {title: '长期要求', max: 6000, note: '你定的规矩，每次说话前都会看，群里和私聊都算。她不会把原话说出去，写在里面的链接可以发。留空就是没有。', rows: 8, check: () => ''},
});
const value = (app, id) => id === 'overlay' ? app.ws?.overlay || '' : app.get(texts(app.S)[id].path) || '';
const original = (app, id) => id === 'overlay' ? app.ws?.overlay_default || '' : app.S.defaults?.[id] || '';

function editor(app, id) {
  const t = texts(app.S)[id], d = app.ui.draft, busy = app.note(id).busy, first = original(app, id);
  return html`<form data-submit="text-save"><h2>${t.title}</h2><p>${t.note}</p>
    <textarea class="area" name="text" rows="${t.rows}" data-input="text-type" aria-label="${t.title}"${attr('aria-invalid', d.error, 'true')} data-keep="${id}">${d.text}</textarea>
    <p class="count num ${d.text.length > t.max ? 'bad-text' : ''}">${d.text.length} / ${t.max}</p>
    ${d.error ? html`<p class="bad-text" role="alert">${d.error}</p>` : ''}
    <div class="foot">${id !== 'overlay' && first && first !== d.text ? html`<span class="said">${text('恢复默认', 'text-first')}</span>` : ''}<button type="button" class="btn" data-do="sheet-no">取消</button><button class="btn go"${attr('disabled', busy)}>保存</button></div></form>`;
}
function tasteEditor(app) {
  const d = app.ui.draft;
  return html`<form data-submit="taste-save"><h2>${d.at < 0 ? '加一条口味' : '改这条口味'}</h2><p>聊到这些，她会更有话说，也会按这个态度说。</p>
    <label class="field"><span>话题</span><input class="input" name="topic" value="${d.topic}" maxlength="20" placeholder="比如：动画电影" autocomplete="off"></label>
    <label class="field"><span>她怎么看</span><input class="input" name="stance" value="${d.stance}" maxlength="80" placeholder="比如：喜欢用画面讲故事" autocomplete="off"></label>
    ${d.error ? html`<p class="bad-text" style="margin-top:12px" role="alert">${d.error}</p>` : ''}
    <div class="foot">${d.at >= 0 ? html`<span class="said">${text('删掉这条', 'taste-drop', '', {cls: 'bad'})}</span>` : ''}<button type="button" class="btn" data-do="sheet-no">取消</button><button class="btn go">保存</button></div></form>`;
}

const block = (app, id, body, ready = true) => html`<section class="group" data-key="${id}"><header><h2>${texts(app.S)[id].title}</h2>${said(app, id === 'overlay' ? 'overlay' : texts(app.S)[id].path)}${ready ? html`<button type="button" class="btn" data-do="edit" data-arg="${id}">编辑</button>` : ''}</header><div class="block clear" data-lens>${body}</div></section>`;
const prose = words => html`<div class="prose">${words}</div>`;
/** Until the rules were read nobody may write new ones over them. */
function rules(app) {
  if (app.ws?.available === false) return '';
  const now = app.ws?.overlay;
  if (typeof now !== 'string') return block(app, 'overlay', app.wsError ? html`<div class="row"><span class="main">没读到之前写的要求<small>${app.wsError}</small></span>${button('再试一次', 'rules-again')}</div>` : waiting(), false);
  return block(app, 'overlay', now ? prose(now) : html`<div class="row"><span class="main">现在没有额外的要求。<small>有想让她一直记住的规矩，写在这里。</small></span></div>`);
}

export default {
  title: '性格',
  view(app) {
    const S = app.S, now = status(S), tastes = S.settings.tastes || [];
    return {flush: true, body: html`<div class="open">
      <section class="hero"><h2>大肥鱼</h2><p>${now.short}</p></section>
      ${block(app, 'persona', prose(value(app, 'persona')))}
      ${block(app, 'relationship', prose(value(app, 'relationship')))}
      <section class="group" data-key="tastes"><header><h2>她的口味</h2>${said(app, 'settings.tastes')}${tastes.length < 60 ? button('加一条', 'taste', -1) : ''}</header>
        <div class="block clear" data-lens>${tastes.length ? tastes.map((t, i) => html`<button type="button" class="row" data-do="taste" data-arg="${i}"><span class="main">${t.topic}<small>${t.stance}</small></span>${icon('go', 'go')}</button>`) : html`<div class="row"><span class="main">还没有写过口味。<small>写几条她喜欢和讨厌的，她说话会更有自己的想法。</small></span></div>`}</div></section>
      ${rules(app)}
    </div>`};
  },
  actions: {
    'rules-again': app => app.workshop(),
    edit: (app, el) => { const id = el.dataset.arg; app.ui.draft = {id, text: value(app, id), error: ''}; app.open(() => editor(app, id), {size: 'wide'}); },
    'text-type': (app, el) => { app.ui.draft.text = el.value; app.ui.draft.error = ''; app.draw(); },
    'text-first': app => { const d = app.ui.draft; d.text = original(app, d.id); document.querySelector('#sheet textarea').value = d.text; app.draw(); },
    'text-save': async app => {
      const d = app.ui.draft, t = texts(app.S)[d.id], next = (t.tidy || (v => v))(d.text.trim());
      d.error = next.length > t.max ? `最多 ${t.max} 个字，现在多了 ${next.length - t.max} 个。` : t.check(next);
      if (d.error) return app.draw();
      if (next === (d.id === 'overlay' ? app.ws?.overlay : app.get(t.path))) return app.close();
      const ok = d.id === 'overlay' ? await app.run('overlay', async () => { app.ws = {...app.ws, ...await app.api('ws-overlay', {text: next})}; }, '已保存') : await app.save(t.path, next);
      if (ok) return app.close();
      d.error = app.note(d.id === 'overlay' ? 'overlay' : t.path).error || '没有保存成功。';
      app.draw();
    },
    taste: (app, el) => { const at = Number(el.dataset.arg); app.ui.draft = {at, topic: '', stance: '', ...app.S.settings.tastes[at], error: ''}; app.open(() => tasteEditor(app)); },
    'taste-save': async (app, form) => {
      const d = app.ui.draft, list = [...app.S.settings.tastes], item = {topic: form.elements.topic.value.trim(), stance: form.elements.stance.value.trim()};
      Object.assign(d, item, {error: item.topic && item.stance ? '' : '两格都要写。'});
      if (d.error) return app.draw();
      if (d.at < 0) list.push(item); else list[d.at] = item;
      if (await app.save('settings.tastes', list)) app.close(); else { d.error = app.note('settings.tastes').error; app.draw(); }
    },
    'taste-drop': async app => {
      const d = app.ui.draft;
      if (await app.save('settings.tastes', app.S.settings.tastes.filter((_, i) => i !== d.at))) return app.close();
      d.error = app.note('settings.tastes').error;
      app.draw();
    },
  },
};
