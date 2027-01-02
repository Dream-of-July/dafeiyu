// The list of paid connections, and the sheet for the ones the owner added herself.
import {html, attr} from './ui-dom.mjs';
import {said, text} from './ui-kit.mjs';
import {patient, safe} from './ui-settings-kit.mjs';
import {OFFICIAL, hostOf} from './ui-model-facts.mjs';
import {modelsOf, presetActions, vendorField} from './ui-presets.mjs';
import {canonicalBase, change, foot, help, openOfficial, openSheet, secret, wrong} from './ui-connection.mjs';

const PATHS = {chat: '/chat/completions', responses: '/responses', messages: '/messages'};
const FORMATS = [['openai:chat', '通用（适用于多数服务商）'], ['openai:responses', 'OpenAI Responses 接口'], ['anthropic:messages', 'Claude 接口']];

const using = (S, id) => S.controls.route !== 'subscription' && S.controls.apiProfile === id;
/** The rows of the 付费接口 card. One radio list, official and own ones alike. */
export function profiles(app) {
  const S = app.S, c = S.controls, tests = app.ui.tests || {};
  const line = (id, name, sub, on, acts) => html`<label class="row" data-key="pay-${id}"><input class="radio" type="radio" name="paid" value="${id}" data-change="pay"${attr('checked', on)}>
    <span class="main">${name}<small>${sub}</small>${tests[id] ? html`<small class="${tests[id].tone}" role="status">${tests[id].text}</small>` : ''}</span>${said(app, 'pay-' + id)}<span class="acts">${acts}</span></label>`;
  return html`<div role="radiogroup" aria-label="付费接口">
    ${Object.entries(OFFICIAL).map(([id, o]) => line(id, o.name, `${c[o.key]}，${S.providers ? S.providers[id] ? '密钥已保存' : '未添加密钥' : '密钥状态未知'}`, !c.apiProfile && c.apiProvider === id, app.phone ? '' : text('设置', 'official', id)))}
    ${(S.apiProfiles || []).map(p => line(p.id, p.name, `${p.model}，${hostOf(p.base)}${p.configured ? '' : '，密钥已失效'}`, c.apiProfile === p.id,
      app.phone ? '' : html`${text('测试', 'profile-test', p.id, {disabled: app.note('test').busy})}${text('设置', 'profile', p.id)}`))}</div>
    ${app.phone ? html`<div class="row"><span class="main"><small>请在电脑上设置密钥和其他服务商。</small></span></div>` : S.apiProfiles && S.providers ? html`<div class="row"><span class="main">${text('添加服务商', 'profile')}</span></div>` : html`<div class="row"><span class="main"><small>当前版本不支持添加服务商，请更新后再试。</small></span></div>`}`;
}

const kept = d => Boolean(d.prior?.configured && d.prior.base === canonicalBase(d.base) && d.format.startsWith(d.prior.format + ':'));
function profileSheet(app) {
  const d = app.ui.draft, live = d.prior && using(app.S, d.prior.id), base = canonicalBase(d.base), reuse = kept(d);
  const input = (name, label, more = {}, under = '') => html`<label class="field"><span>${label}</span><input class="input" name="${name}" value="${d[name]}" data-input="draft" maxlength="${more.max}" placeholder="${more.hint}" autocomplete="off" autocapitalize="off" spellcheck="false"${attr('list', more.list, more.list)}${attr('aria-invalid', d.error?.at === name, 'true')}>${help(d, name)}${under}</label>`;
  return html`<form data-submit="profile-save"><h2>${d.prior ? d.prior.name : d.copy ? '复制服务商' : '添加服务商'}</h2>
    <p>${live ? '此服务商正在使用或作为备用。保存后，聊天内容和图片将发送到此地址，费用由服务商收取。' : '仅保存设置。选用后，聊天内容和图片才会发送到此地址，费用由服务商收取。'}</p>
    ${d.prior || d.copy ? '' : vendorField(d)}
    ${input('name', '名称', {max: 48, hint: '例如：日常聊天'})}
    ${input('base', '地址', {max: 512, hint: 'https://api.example.com/v1'}, base && !d.error ? html`<small>将发送给 ${hostOf(base)}</small>` : '')}
    ${secret(d, reuse ? '已保存，留空则保持不变' : '粘贴服务商提供的密钥')}
    ${input('model', '模型', {max: 160, hint: '服务商提供的模型名称', list: 'profile-names'})}<datalist id="profile-names">${(d.names || modelsOf(d.base)).map(id => html`<option value="${id}"></option>`)}</datalist>
    ${reuse && !d.typed ? html`<div class="under">${text(d.names ? `已找到 ${d.names.length} 个模型，可在上方选择` : '载入模型列表', 'profile-names', '', {disabled: app.note('names').busy || d.names})}${said(app, 'names')}</div>` : ''}
    <label class="field"><span>接口</span><select class="pick wide" name="format" data-change="draft">${FORMATS.map(([v, t]) => html`<option value="${v}"${attr('selected', v === d.format)}>${t}</option>`)}</select></label>
    ${base ? html`<details class="fold tech" data-keep><summary><span style="flex:1">完整地址</span></summary><div>${base + PATHS[d.format.split(':')[1]]}</div></details>` : ''}
    ${live ? html`<label class="ack"><input class="check" type="checkbox" name="ack" data-change="draft"${attr('checked', d.ack)}><span>我已核对，确认发送到此地址${help(d, 'ack')}</span></label>` : ''}
    ${foot(app, 'profile', d.prior ? html`<span class="left">${text('复制', 'profile-copy')}${text('删除', 'profile-remove', '', {cls: 'bad'})}</span>` : '')}</form>`;
}
const openProfile = (app, prior, error) => openSheet(app, profileSheet, {prior, error, name: prior?.name || '', base: prior?.base || '', model: prior?.model || '', format: prior ? `${prior.format}:${prior.style}` : 'openai:chat'}, 'profile');
export const profileActions = {
  ...presetActions,
  profile: (app, el) => openProfile(app, app.S.apiProfiles.find(p => p.id === el.dataset.arg)),
  async pay(app, el) {
    const id = el.value, S = app.S, own = S.apiProfiles?.find(p => p.id === id);
    if (app.phone && !(own ? own.configured : S.providers?.[id])) { app.notes.set('pay-' + id, {error: '请先在电脑上添加密钥。'}); return app.draw(); }
    if (own && !own.configured) { app.draw(); return openProfile(app, own, {at: 'key', text: '密钥已失效。请重新输入后再选用。'}); }
    if (!own && !S.providers?.[id]) { app.draw(); return openOfficial(app, id, true); }
    await change(app, 'pay-' + id, `要将付费接口切换到${own ? own.name : ' ' + OFFICIAL[id].name}吗？`, own ? {apiProfile: id} : {apiProvider: id, apiProfile: ''});
  },
  async 'profile-save'(app, form) {
    const d = app.ui.draft, key = form.elements.key.value.trim(), [format, style] = d.format.split(':'), base = canonicalBase(d.base), name = d.name.trim(), model = d.model.trim();
    if (!name) return wrong(app, form, 'name', '请输入名称。');
    if (!base) return wrong(app, form, 'base', '请输入以 https 开头的地址，不要包含密钥、问号或井号。本机服务可使用 http://127.0.0.1:端口。');
    if (!kept(d) && !key) return wrong(app, form, 'key', d.prior ? '更改地址或接口后，需要重新输入密钥。' : '请输入此服务商的密钥。');
    if (!model || /^sk-/i.test(model)) return wrong(app, form, 'model', '请输入服务商提供的模型名称，不要在此输入密钥。');
    if (d.prior && using(app.S, d.prior.id) && !d.ack) return wrong(app, form, 'ack', '请核对地址并勾选确认。');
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
    return done.id;
  },
  'profile-copy'(app) {
    const d = app.ui.draft;
    openSheet(app, profileSheet, {copy: true, name: d.prior.name.slice(0, 44) + ' 副本', base: d.base, model: d.model, format: d.format, error: {at: 'key', text: '请为副本输入密钥。'}}, 'profile');
  },
  async 'profile-remove'(app) {
    const {prior} = app.ui.draft;
    if (app.S.controls.apiProfile === prior.id) { app.notes.set('profile', {error: '正在使用此服务商。请先切换到其他服务商，再删除。'}); return app.draw(); }
    if (!await app.confirm({title: `要删除“${prior.name}”吗？`, text: '地址和密钥将从这台电脑上删除。此操作无法撤销。', yes: '删除', bad: true})) return;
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
    } catch { throw Error('无法载入列表，可直接输入名称。'); }
  }),
  async 'profile-test'(app, el) {
    const p = app.S.apiProfiles.find(x => x.id === el.dataset.arg), tests = app.ui.tests ||= {};
    if (app.note('test').busy) return;
    const tell = (text, tone = '') => { tests[p.id] = {text, tone}; app.draw(); };
    if (!p.configured) return tell('密钥已失效。请选择“设置”并重新输入。', 'bad-text');
    if (!await app.confirm({title: `要测试“${p.name}”吗？`, text: `将向 ${hostOf(p.base)} 发送一条简短的测试消息，并由服务商按用量计费。不会发送聊天内容，也不会更改当前设置。`, yes: '发送'})) return;
    tell('正在等待响应…');
    await app.run('test', async () => {
      try {
        const r = await app.api('profile-test', {id: p.id, version: app.S.controlVersion});
        if (r?.ok === true && typeof r.reply === 'string') tell(`测试成功。响应内容：“${r.reply.slice(0, 40)}”，用时 ${(Number(r.latency || 0) / 1000).toFixed(1)} 秒。`, 'ok-text');
        else tell('测试失败：' + safe(r?.message, '未收到有效响应。请核对地址、密钥和模型。'), 'bad-text');
      } catch (error) { tell('无法测试：' + safe(error.message, '没有响应，请稍后重试。'), 'bad-text'); }
    });
  },
};
