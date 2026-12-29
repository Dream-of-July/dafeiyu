// The parts of a character that only this page changes: her names, how she talks, the place she lives in.
import {html, attr} from './ui-dom.mjs';
import {icon} from './ui-icons.mjs';
import {GONE, button, fold, said, spaced, text, unseen} from './ui-kit.mjs';
import {inUse} from './ui-sea.mjs';
import {SCENES} from './ui-scenes.mjs';
import {castActions, change, got, hold, isOn, noteOf, put, viewed} from './ui-cast.mjs';
import {pictureActions, pictures} from './ui-cast-file.mjs';
import {qqActions, toQQ} from './ui-cast-qq.mjs';
export {pictures};

const PLACES = [['sea', '海边'], ['nest', '云上小窝'], ['glasshouse', '玻璃花房'], ['rooftop', '星空屋顶']];
const others = c => c.calls.filter(x => x !== c.name);
/** 顿号, commas or lines: whatever someone puts between names. */
export const split = text => [...new Map(text.split(/[、,，;；\n]/).map(spaced).filter(Boolean).map(x => [x.toLowerCase(), x])).values()];
const foot = (busy, left = '') => html`<div class="foot">${left ? html`<span class="said">${left}</span>` : ''}<button type="button" class="btn" data-do="sheet-no">取消</button><button class="btn go"${attr('disabled', busy)}>保存</button></div>`;
const wrong = d => d.error ? html`<p class="bad-text" style="margin-top:12px" role="alert">${d.error}</p>` : '';
const input = (name, label, value, max, placeholder = '') => html`<label class="field"><span>${label}</span><input class="input" name="${name}" value="${value}" maxlength="${max}" placeholder="${placeholder}" autocomplete="off"></label>`;
/** Close the sheet it was pressed in, or say there why it was not saved. */
async function settle(app, d, field, value) {
  if (await put(app, field, value)) { if (app.ui.draft === d) app.close(); return; }
  d.error = app.note(noteOf(app, field)).error || '无法保存。';
  app.draw();
}

/** A copy never takes this over: someone who copies one to make another would get two origins. */
const origin = d => html`${input('origin', '代表的 AI', d.origin || '', 20, '例如：Claude')}<p class="sub" style="margin:6px 4px 0">只是角色设定，不会改变实际使用的模型。</p>`;
function names(app) {
  const d = app.ui.draft;
  return html`<form data-submit="cast-names"><h2>名字</h2>${input('name', '名字', d.name, 12)}${input('calls', '别人也这样叫她', d.calls, 160, '用顿号分开')}
    <label class="field"><span>人称</span><select class="pick" name="pronoun">${['她', '他', 'TA'].map(x => html`<option${attr('selected', d.pronoun === x)}>${x}</option>`)}</select></label>
    ${origin(d)}
    ${wrong(d)}${foot(app.note(noteOf(app, 'names')).busy)}</form>`;
}
function example(app) {
  const d = app.ui.draft;
  return html`<form data-submit="cast-line-save"><h2>${d.at < 0 ? '添加示例' : '编辑示例'}</h2>${input('when', '场景', d.when, 200, '例如：有人说饿了')}
    <label class="field"><span>她会说（每行一条消息）</span><textarea class="area" name="say" rows="3" maxlength="200" data-keep="say-${d.at}">${d.say}</textarea></label>
    ${wrong(d)}${foot(app.note(noteOf(app, 'examples')).busy, d.at < 0 ? '' : text('删除', 'cast-line-drop', '', {cls: 'bad'}))}</form>`;
}
function fresh(app) {
  const d = app.ui.draft;
  return html`<form data-submit="cast-create"><h2>自定义形象</h2>${input('name', '名字', d.name || '', 12)}${origin(d)}
    <label class="field"><span>复制自</span><select class="pick" name="from">${app.cast.characters.map(c => html`<option value="${c.id}"${attr('selected', c.id === d.from)}>${c.name}</option>`)}</select></label>
    ${wrong(d)}<div class="foot"><button type="button" class="btn" data-do="sheet-no">取消</button><button class="btn go"${attr('disabled', app.note('cast-create').busy)}>创建</button></div></form>`;
}

export const nameRow = app => {
  const c = viewed(app);
  return html`<section class="group" data-key="names"><header><h2>名字</h2>${said(app, noteOf(app, 'names'))}<button type="button" class="btn" data-do="cast-name">编辑</button></header>
    <div class="block clear" data-lens><div class="row"><span class="main">${c.name}<small>${[others(c).join('、'), c.pronoun, c.origin && '代表 ' + c.origin].filter(Boolean).join('，')}</small></span></div></div></section>`;
};
export const lines = app => {
  const list = got(app, 'examples');
  return html`<section class="group" data-key="examples"><header><h2>对话示例</h2>${said(app, noteOf(app, 'examples'))}${list.length < 80 ? button('添加', 'cast-line', -1) : ''}</header>
    <div class="block clear" data-lens>${list.length ? fold(`${list.length} 个示例`, list.map((x, i) => html`<button type="button" class="row" data-do="cast-line" data-arg="${i}"><span class="main">${x.say}<small>${x.when}</small></span>${icon('go', 'go')}</button>`), {key: 'lines-' + viewed(app).id}) : html`<div class="row"><span class="main">暂无示例。</span></div>`}</div></section>`;
};
export const place = app => {
  const {scene, accent} = viewed(app).theme, first = SCENES[scene]?.accent;
  return html`<section class="group" data-key="theme"><header><h2>主题</h2>${said(app, noteOf(app, 'theme'))}</header><div class="block clear" data-lens>
    <div class="scenes" role="radiogroup" aria-label="场景">${PLACES.map(([id, name]) => html`<label data-scene="${id}"><input type="radio" name="scene" value="${id}" data-change="cast-scene"${attr('checked', id === scene)}><i></i><span>${name}</span></label>`)}</div>
    <div class="row"><span class="main">颜色</span>${first && first !== accent.toLowerCase() ? text('恢复默认', 'cast-accent') : ''}<input class="tone" type="color" value="${accent}" data-change="cast-accent" aria-label="颜色"></div></div></section>`;
};
/** What cannot be taken back is left to the Mac. */
export const ending = app => {
  const c = viewed(app);
  if (app.phone || c.bare || !c.builtin && isOn(app)) return '';
  return html`<div class="end-act">${said(app, 'cast-end')}${button(c.builtin ? '恢复默认' : '删除此形象', c.builtin ? 'cast-first' : 'cast-drop', '', {cls: 'bad', busy: app.note('cast-end').busy})}</div>`;
};

export const editActions = {
  ...castActions, ...qqActions, ...pictureActions,
  async 'cast-on'(app) {
    const from = inUse(app.S).id;
    if (await change(app, 'cast-on', 'character-activate', {id: viewed(app).id}, '')) await toQQ(app, {from});
  },
  'cast-new': app => { app.ui.draft = {from: viewed(app).id, error: ''}; app.open(() => fresh(app)); },
  async 'cast-create'(app, form) {
    const d = app.ui.draft, name = spaced(form.elements.name.value);
    Object.assign(d, {name, from: form.elements.from.value, origin: spaced(form.elements.origin.value)});
    d.error = name ? unseen(name + d.origin) : '请填写名字。';
    if (d.error) return app.draw();
    const out = await change(app, 'cast-create', 'character-create', {id: d.from, patch: {name, calls: [name], origin: d.origin}}, '');
    if (out) { app.ui.who = out.created; if (app.ui.draft === d) app.close(); return app.draw(); }
    d.error = app.note('cast-create').error;
    app.draw();
  },
  'cast-name': app => { hold(app); const c = viewed(app); app.ui.draft = {name: c.name, calls: others(c).join('、'), pronoun: c.pronoun, origin: c.origin, error: ''}; app.open(() => names(app)); },
  async 'cast-names'(app, form) {
    const d = app.ui.draft, name = spaced(form.elements.name.value), calls = split(name + '、' + form.elements.calls.value);
    Object.assign(d, {name, calls: calls.slice(1).join('、'), pronoun: form.elements.pronoun.value, origin: spaced(form.elements.origin.value)});
    d.error = !name ? '请填写名字。' : calls.some(x => x.length > 12) ? '每个称呼最多 12 个字。' : calls.length > 12 ? '最多 11 个别的称呼。' : unseen(calls.join('') + d.origin);
    if (d.error) return app.draw();
    const key = noteOf(app, 'names'), renamed = name !== viewed(app).name;
    if (await change(app, key, 'character-save', {id: viewed(app).id, patch: {name, calls, pronoun: d.pronoun, origin: d.origin}})) { if (app.ui.draft === d) app.close(); if (renamed && isOn(app)) await toQQ(app, {picture: false}); return; }
    d.error = app.note(key).error;
    app.draw();
  },
  'cast-line': (app, el) => { hold(app); const at = Number(el.dataset.arg), was = got(app, 'examples')[at]; app.ui.draft = {at, was, when: was?.when || '', say: (was?.say || '').replaceAll(' / ', '\n'), error: ''}; app.open(() => example(app)); },
  async 'cast-line-save'(app, form) {
    const d = app.ui.draft, list = [...got(app, 'examples')], when = spaced(form.elements.when.value), say = form.elements.say.value.split('\n').map(spaced).filter(Boolean).join(' / ');
    Object.assign(d, {when, say: say.replaceAll(' / ', '\n')});
    d.error = !when || !say ? '请填写场景和她会说的话。' : say.length > 200 ? '她会说的话最多 200 个字。' : unseen(when + say) || (d.was && list[d.at] !== d.was ? GONE : '');
    if (d.error) return app.draw();
    list.splice(d.at < 0 ? list.length : d.at, d.at < 0 ? 0 : 1, {when, say});
    return settle(app, d, 'examples', list);
  },
  async 'cast-line-drop'(app) {
    const d = app.ui.draft, list = got(app, 'examples');
    if (list[d.at] !== d.was) { d.error = GONE; return app.draw(); }
    return settle(app, d, 'examples', list.filter(x => x !== d.was));
  },
  'cast-scene': (app, el) => { const {theme} = viewed(app), kept = theme.accent.toLowerCase() !== SCENES[theme.scene]?.accent; return put(app, 'theme', {scene: el.value, accent: kept ? theme.accent : SCENES[el.value].accent}); },
  'cast-accent': (app, el) => { const {scene} = viewed(app).theme; return put(app, 'theme', {scene, accent: el.type === 'color' ? el.value : SCENES[scene].accent}); },
  async 'cast-first'(app) {
    const c = viewed(app);
    if (await app.confirm({title: `要恢复${c.name}的默认设置吗？`, text: `对名字、性格、说话方式和主题的更改${c.pictures?.qq?.[''] ? '，以及单独设置的 QQ 头像，' : ''}将被清除，且无法撤销。`, yes: '恢复默认', bad: true})) await change(app, 'cast-end', 'character-restore', {id: c.id}, '已恢复');
  },
  async 'cast-drop'(app) {
    const c = viewed(app);
    if (!await app.confirm({title: `要删除${c.name}吗？`, text: '形象的设置和图片将被删除，且无法恢复。', yes: '删除', bad: true})) return;
    if (await change(app, 'cast-end', 'character-delete', {id: c.id}, '')) { app.ui.who = ''; app.draw(); }
  },
};
