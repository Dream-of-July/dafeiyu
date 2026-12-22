// The list of paid connections, and the sheet for the ones the owner added herself.
import {html, attr} from './ui-dom.mjs';
import {said, text} from './ui-kit.mjs';
import {patient, safe} from './ui-settings-kit.mjs';
import {OFFICIAL, hostOf} from './ui-model-facts.mjs';
import {canonicalBase, change, foot, help, openOfficial, openSheet, secret, wrong} from './ui-connection.mjs';

const PATHS = {chat: '/chat/completions', responses: '/responses', messages: '/messages'};
const FORMATS = [['openai:chat', '通用（多数服务商都行）'], ['openai:responses', 'OpenAI 新接口'], ['anthropic:messages', 'Claude 的接口']];

const using = (S, id) => S.controls.route !== 'subscription' && S.controls.apiProfile === id;
/** The rows of the 付费接口 card. One radio list, official and own ones alike. */
export function profiles(app) {
  const S = app.S, c = S.controls, tests = app.ui.tests || {};
  const line = (id, name, sub, on, acts) => html`<label class="row" data-key="pay-${id}"><input class="radio" type="radio" name="paid" value="${id}" data-change="pay"${attr('checked', on)}>
    <span class="main">${name}<small>${sub}</small>${tests[id] ? html`<small class="${tests[id].tone}" role="status">${tests[id].text}</small>` : ''}</span>${said(app, 'pay-' + id)}<span class="acts">${acts}</span></label>`;
  return html`<div role="radiogroup" aria-label="付费接口">
    ${Object.entries(OFFICIAL).map(([id, o]) => line(id, o.name, `${c[o.key]}，${S.providers ? S.providers[id] ? '密钥已保存' : '还没填密钥' : '看不到密钥状态'}`, !c.apiProfile && c.apiProvider === id, app.phone ? '' : text('设置', 'official', id)))}
    ${(S.apiProfiles || []).map(p => line(p.id, p.name, `${p.model}，${hostOf(p.base)}${p.configured ? '' : '，密钥失效了'}`, c.apiProfile === p.id,
      app.phone ? '' : html`${text('试一句', 'profile-test', p.id, {disabled: app.note('test').busy})}${text('设置', 'profile', p.id)}`))}</div>
    ${app.phone ? html`<div class="row"><span class="main"><small>密钥和别家的连接要在 Mac 上设置。</small></span></div>` : S.apiProfiles && S.providers ? html`<div class="row"><span class="main">${text('加一个别家的连接', 'profile')}</span></div>` : html`<div class="row"><span class="main"><small>她现在的版本还不能添加别家的连接，更新以后就可以。</small></span></div>`}`;
}

const kept = d => Boolean(d.prior?.configured && d.prior.base === canonicalBase(d.base) && d.format.startsWith(d.prior.format + ':'));
function profileSheet(app) {
  const d = app.ui.draft, live = d.prior && using(app.S, d.prior.id), base = canonicalBase(d.base), reuse = kept(d);
  const input = (name, label, more = {}, under = '') => html`<label class="field"><span>${label}</span><input class="input" name="${name}" value="${d[name]}" data-input="draft" maxlength="${more.max}" placeholder="${more.hint}" autocomplete="off" autocapitalize="off" spellcheck="false"${attr('list', more.list, more.list)}${attr('aria-invalid', d.error?.at === name, 'true')}>${help(d, name)}${under}</label>`;
  return html`<form data-submit="profile-save"><h2>${d.prior ? d.prior.name : d.copy ? '复制成新的连接' : '加一个别家的连接'}</h2>
    <p>${live ? '她正在用它或拿它当备用。保存后，聊天内容和图片会发到这里填的地址，由对方收费。' : '保存只是记下来，选用它以后才会把聊天内容和图片发过去，由对方收费。'}</p>
    ${input('name', '名字', {max: 48, hint: '例如 日常聊天'})}
    ${input('base', '地址', {max: 512, hint: 'https://api.example.com/v1'}, base && !d.error ? html`<small>会发给 ${hostOf(base)}</small>` : '')}
    ${secret(d, reuse ? '已保存，留空就不改' : '粘贴服务商给的密钥')}
    ${input('model', '型号', {max: 160, hint: '照服务商写的填', list: 'profile-names'})}<datalist id="profile-names">${(d.names || []).map(id => html`<option value="${id}"></option>`)}</datalist>
    ${reuse && !d.typed ? html`<div class="under">${text(d.names ? `读到 ${d.names.length} 个型号，点上面的框可以选` : '看看有哪些型号', 'profile-names', '', {disabled: app.note('names').busy || d.names})}${said(app, 'names')}</div>` : ''}
    <label class="field"><span>接口</span><select class="pick wide" name="format" data-change="draft">${FORMATS.map(([v, t]) => html`<option value="${v}"${attr('selected', v === d.format)}>${t}</option>`)}</select></label>
    ${base ? html`<details class="fold tech" data-keep><summary><span style="flex:1">完整地址</span></summary><div>${base + PATHS[d.format.split(':')[1]]}</div></details>` : ''}
    ${live ? html`<label class="ack"><input class="check" type="checkbox" name="ack" data-change="draft"${attr('checked', d.ack)}><span>我核对过了，以后就发到这个地址${help(d, 'ack')}</span></label>` : ''}
    ${foot(app, 'profile', d.prior ? html`<span class="left">${text('复制一份', 'profile-copy')}${text('删除', 'profile-remove', '', {cls: 'bad'})}</span>` : '')}</form>`;
}
const openProfile = (app, prior, error) => openSheet(app, profileSheet, {prior, error, name: prior?.name || '', base: prior?.base || '', model: prior?.model || '', format: prior ? `${prior.format}:${prior.style}` : 'openai:chat'}, 'profile');
export const profileActions = {
  profile: (app, el) => openProfile(app, app.S.apiProfiles.find(p => p.id === el.dataset.arg)),
  async pay(app, el) {
    const id = el.value, S = app.S, own = S.apiProfiles?.find(p => p.id === id);
    if (app.phone && !(own ? own.configured : S.providers?.[id])) { app.notes.set('pay-' + id, {error: '先在 Mac 上填好密钥。'}); return app.draw(); }
    if (own && !own.configured) { app.draw(); return openProfile(app, own, {at: 'key', text: '密钥失效了，重新填一次再选用。'}); }
    if (!own && !S.providers?.[id]) { app.draw(); return openOfficial(app, id, true); }
    await change(app, 'pay-' + id, `付费接口换成${own ? own.name : ' ' + OFFICIAL[id].name}？`, own ? {apiProfile: id} : {apiProvider: id, apiProfile: ''});
  },
  async 'profile-save'(app, form) {
    const d = app.ui.draft, key = form.elements.key.value.trim(), [format, style] = d.format.split(':'), base = canonicalBase(d.base), name = d.name.trim(), model = d.model.trim();
    if (!name) return wrong(app, form, 'name', '起个名字，好认。');
    if (!base) return wrong(app, form, 'base', '要用 https 开头的地址，不要带密钥、问号或井号。这台 Mac 上的服务可以填 http://127.0.0.1:端口。');
    if (!kept(d) && !key) return wrong(app, form, 'key', d.prior ? '换了地址或接口，要重新填一次密钥。' : '新连接要填自己的密钥。');
    if (!model || /^sk-/i.test(model)) return wrong(app, form, 'model', '照服务商写的型号填，这里不要填密钥。');
    if (d.prior && using(app.S, d.prior.id) && !d.ack) return wrong(app, form, 'ack', '先核对地址，再打勾。');
    const profile = {id: d.prior?.id || '', name, model, base, format, style, key};
    const done = await app.run('profile', async () => {
      const out = await patient(app, 'profile', () => app.api('api-profile', {version: app.S.controlVersion, op: 'save', profile}), {secret: key, again: false});
      form.elements.key.value = '';
      app.S.controlVersion = out.version;
      await app.refresh();
      return out;
    });
    if (!done) return;
    if (app.ui.draft === d) app.close();
    app.run('pay-' + done.id, async () => {}, '已保存');
  },
  'profile-copy'(app) {
    const d = app.ui.draft;
    openSheet(app, profileSheet, {copy: true, name: d.prior.name.slice(0, 44) + ' 副本', base: d.base, model: d.model, format: d.format, error: {at: 'key', text: '新的一份要填自己的密钥。'}}, 'profile');
  },
  async 'profile-remove'(app) {
    const {prior} = app.ui.draft;
    if (app.S.controls.apiProfile === prior.id) { app.notes.set('profile', {error: '正选着它，先换到别的再删。'}); return app.draw(); }
    if (!await app.confirm({title: `删除 ${prior.name}？`, text: '地址和密钥会从这台 Mac 上删掉，找不回来。别的连接不受影响。', yes: '删除', bad: true})) return;
    app.close();
    app.run('pay-' + prior.id, async () => {
      const out = await patient(app, 'pay-' + prior.id, () => app.api('api-profile', {version: app.S.controlVersion, op: 'remove', id: prior.id}));
      app.S.controlVersion = out.version;
      await app.refresh();
    });
  },
  'profile-names': app => app.run('names', async () => {
    const d = app.ui.draft;
    try {
      const {models} = await app.api('profile-models', {id: d.prior.id, version: app.S.controlVersion});
      if (!models?.length) throw Error();
      d.names = models;
    } catch { throw Error('没有读到，直接填就行。'); }
  }),
  async 'profile-test'(app, el) {
    const p = app.S.apiProfiles.find(x => x.id === el.dataset.arg), tests = app.ui.tests ||= {};
    if (app.note('test').busy) return;
    const tell = (text, tone = '') => { tests[p.id] = {text, tone}; app.draw(); };
    if (!p.configured) return tell('密钥失效了，点「设置」重新填一次。', 'bad-text');
    if (!await app.confirm({title: `让 ${p.name} 回一句试试？`, text: `会向 ${hostOf(p.base)} 发一句很短的话，由对方按用量收费。不会发聊天内容，也不会换掉现在用的。`, yes: '发一句'})) return;
    tell('正在等它回话…');
    await app.run('test', async () => {
      try {
        const r = await app.api('profile-test', {id: p.id, version: app.S.controlVersion});
        if (r?.ok === true && typeof r.reply === 'string') tell(`能用。它回了「${r.reply.slice(0, 40)}」，用了 ${(Number(r.latency || 0) / 1000).toFixed(1)} 秒。`, 'ok-text');
        else tell('没有通过：' + safe(r?.message, '没有收到能用的回答，请核对地址、密钥和型号。'), 'bad-text');
      } catch (error) { tell('没有试成：' + safe(error.message, '没有收到回应，请稍后再试。'), 'bad-text'); }
    });
  },
};
