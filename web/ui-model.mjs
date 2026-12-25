// What she thinks with now and whether it works, then how to change it: line, ChatGPT sign-in, model, paid connections.
import {html, attr, when} from './ui-dom.mjs';
import {button, choose, empty, fold, group, row, said, tech, text} from './ui-kit.mjs';
import {flip, lead, pick, safe} from './ui-settings-kit.mjs';
import {COOLDOWNS, SIGNIN, catalog, choices, consequence, directStatus, fits, paid, present, trouble} from './ui-model-facts.mjs';
import {change, officialActions} from './ui-connection.mjs';
import {directView, directActions} from './ui-direct.mjs';
import {profileActions, profiles} from './ui-profiles.mjs';

const WAYS = [['auto', '优先使用 ChatGPT 订阅', '订阅不可用时切换到付费接口，并按用量计费。'], ['subscription', '仅使用 ChatGPT 订阅', '不产生额外费用。订阅不可用时停止回复。'], ['api', '仅使用付费接口', '始终按用量计费，不使用订阅。']];

/** The two lines side by side. The lit one is answering now. */
function lines(S, now) {
  const c = S.controls, p = paid(S), m = S.modelLink, plan = c.route !== 'api', other = c.route !== 'subscription';
  const stop = (id, name, model, state) => html`<div class="stop${now.on === id ? ' on' : ''}${state === '未使用' ? ' off' : ''}"><small>${state}</small><b class="cut">${name}</b><span class="cut">${model}</span></div>`;
  return html`<div class="lines">${stop('plan', 'ChatGPT 订阅', c.channelModel, now.on === 'plan' ? '使用中' : !plan ? '未使用' : !m?.available ? '无法连接' : m.authorized && !m.status ? '暂时不可用' : m.status === 'pending' ? '等待登录' : m.status ? '需要重新登录' : '未登录')}
    <i class="join${c.route === 'auto' && p.ready ? ' live' : ''}"></i>
    ${stop('paid', p.name, p.model, now.on === 'paid' ? '使用中' : !other ? '未使用' : p.ready ? '备用' : '未添加密钥')}</div>`;
}
function fix(app, now) {
  const busy = app.note(now.fix).busy;
  if (app.phone && ['key', 'authorize'].includes(now.fix)) return html`<span class="value">请在电脑上处理</span>`;
  return !now.fix ? '' : html`${now.fix === 'restart' ? html`<a class="btn go" href="#settings/system">前往重新启动</a>`
    : now.fix === 'key' ? button('添加密钥', 'official', app.S.controls.apiProvider, {cls: 'go'})
    : now.fix === 'reconnect' ? button('重新连接', 'reconnect', '', {cls: 'go', busy}) : button('登录 ChatGPT', 'authorize', '', {cls: 'go', busy})}${said(app, now.fix)}`;
}

function way(app) {
  const S = app.S, c = S.controls;
  return group('模型线路', html`<div role="radiogroup" aria-label="模型线路">${WAYS.map(([id, label, sub]) => html`<label class="row" data-key="way-${id}"><input class="radio" type="radio" name="route" value="${id}" data-change="route"${attr('checked', c.route === id)}><span class="main">${label}<small>${sub}</small></span>${app.ui.way === id ? said(app, 'controls.route') : ''}</label>`)}</div>
    ${c.route === 'auto' ? html`${flip(app, 'controls.retry', '出错时立即切换到付费接口', c.retry, 'retry', {sub: c.retry ? '当前回复将通过付费接口重新生成。' : '当前回复将取消，从下一次回复开始切换。'})}
      ${choose(app, 'controls.cooldown', '重试订阅的间隔', COOLDOWNS, {kind: 'number'})}` : ''}`,
    {note: '更改线路时，正在生成的回复将取消。'});
}

function models(app, key, label, sub) {
  const list = app.catalog, value = app.S.controls[key];
  return pick(app, 'controls.' + key, label, [...choices(list, key, value), ['', '其他…']], value, key, {sub});
}
function plan(app) {
  const S = app.S, m = S.modelLink, issue = m?.issue, status = SIGNIN[m?.status];
  if (!m) return '';
  if (m.status === 'node_missing') return group('ChatGPT 订阅', row('未找到 Node.js', '', {sub: '请安装 Node.js，然后重新打开工作台。'}));
  const state = m.available === false ? '连接模型服务后才能登录。' : status || (m.authorized ? '已登录。' : '登录后即可使用订阅额度。');
  const act = app.phone ? '' : m.authorized && !m.status ? text('重新登录', 'authorize', '', {disabled: app.note('authorize').busy}) : button('登录 ChatGPT', 'authorize', '', {disabled: m.available === false, busy: app.note('authorize').busy});
  return group('ChatGPT 订阅', html`${row('登录', html`${said(app, 'authorize')}${act}`, {sub: app.phone ? `${state}请在电脑上登录。` : state, key: 'signin'})}
    ${m.subscriptionOnly ? row('模型', m.activeModel || S.session.model) : models(app, 'channelModel', '模型', '仅用于 ChatGPT 订阅。')}
    ${issue?.at ? row('最近的错误', '', {sub: `${when(issue.at, app.now, app.zone)}，${trouble(issue)}${issue.started ? '，回复中断且未重试' : ''}。`, key: 'issue'}) : ''}`);
}
function directory(app) {
  const list = app.catalog, note = app.note('catalog');
  if (note.busy) return html`<p class="aside" role="status"><i class="spin"></i> 正在载入模型列表…</p>`;
  if (note.error || list?.short) return html`<p class="aside" role="status">${note.error || '部分模型无法载入，当前选择未更改。'} ${text('重新载入', 'catalog')}</p>`;
  return '';
}
function details(app) {
  const S = app.S, c = S.controls, m = S.modelLink || {}, last = m.last || {}, other = app.catalog?.other || [];
  return group('', html`${other.length ? fold(`${other.length} 个模型不支持聊天`, html`<ul class="names">${other.map(([id, what]) => html`<li><span>${id}</span><small>${what}</small></li>`)}</ul>`, {key: 'other-models'}) : ''}
    ${tech([['线路', c.route], ['实际线路', m.selected], ['实际模型', m.activeModel], ['订阅状态', m.status || (m.authorized ? 'authorized' : 'none')], ['OpenAI 接口', c.apiStyle], ...(app.catalog?.counts || []), ['最近一次', last.at && `${last.route} ${last.model} HTTP ${last.http}`], ['原因', last.category || last.reason], ['上次订阅异常', m.issue && [m.issue.category, m.issue.stage, m.issue.http && 'HTTP ' + m.issue.http].filter(Boolean).join(' ')]])}`);
}

async function load(app) {
  await app.run('catalog', async () => {
    try { app.catalog = catalog(await app.api('model-options'), app.S.controlDefaults); } catch { throw Error('无法载入模型列表，当前选择未更改。'); }
  });
}
function setModel(app, el, key) {
  return el.value ? change(app, 'controls.' + key, `要切换到 ${el.value} 吗？`, {[key]: el.value}) : askModel(app, key, app.S.controls[key]);
}
function askModel(app, key, value) {
  app.ui.name = {key, value, error: ''};
  app.open(() => html`<form data-submit="model-name"><h2>输入模型名称</h2><p>请输入 OpenAI 提供的完整名称。名称不正确时将无法生成回复。</p>
    <label class="field"><span>模型</span><input class="input" name="model" value="${app.ui.name.value}" maxlength="80" autocomplete="off" autocapitalize="off" spellcheck="false" autofocus></label>
    <div class="foot">${app.ui.name.error ? html`<span class="said err" role="alert">${app.ui.name.error}</span>` : ''}<button type="button" class="btn" data-do="sheet-no">取消</button><button class="btn go">下一步</button></div></form>`, {closed: () => app.draw()});
}

const SETUP = {
  Windows: '要更换线路，请先停止工作台，再运行 Manage-Dafeiyu.cmd setup。',
  Docker: '要更换线路，请在装有 Docker 的电脑上重新运行设置，步骤见 docs/DOCKER.md。',
};

export default {
  title: '模型',
  enter: app => { if (!app.catalog && app.S?.modelLink?.available && app.S.modelLink.status !== 'node_missing') load(app); },
  view(app) {
    const S = app.S;
    const direct = directStatus(S);
    if (direct) {
      if (S.directBinding) return directView(app, direct);
      const changeLine = S.phones?.desktop === 'Docker'
        ? '要更换线路，请在项目目录运行 docker compose exec dafeiyu python3 docker/setup.py setup，然后重启容器。若挂载了 /config/live.json，请直接修改挂载的配置后重启。'
        : SETUP[S.platform] || '要更换线路，请先停止工作台，再运行 Setup.command。';
      return {body: html`<div class="page model">${group('直连 API', row('已配置的模型', S.session.model, {sub: direct.line}), {note: changeLine})}</div>`};
    }
    if (!S.controls) return {body: html`<div class="page model">${empty('无法载入模型设置', '请重新启动后再试。', html`<a class="btn" href="#settings/system">打开“维护”</a>`)}</div>`};
    if (S.modelLink?.subscriptionOnly) return {body: html`<div class="page model">${plan(app)}${details(app)}</div>`};
    const now = present(app);
    return {body: html`<div class="page model">
      ${lead(now.tone, now.head, now.line, fix(app, now), lines(S, now))}
      ${way(app)}
      ${plan(app)}
      ${group('付费接口', profiles(app), {note: S.controls.route === 'subscription' ? '当前仅使用订阅，此处的选择暂不生效。' : '聊天内容将发送给选中的服务。密钥仅存储在这台电脑上，保存后不再显示。'})}
      ${directory(app)}
      ${details(app)}
    </div>`};
  },
  actions: {
    catalog: load,
    ...directActions,
    async route(app, el) {
      const S = app.S, route = el.value;
      app.ui.way = route;
      if (route === 'api' && !paid(S).ready) { app.notes.set('controls.route', {error: '请先添加付费接口的密钥。'}); return app.draw(); }
      await change(app, 'controls.route', {auto: '要优先使用 ChatGPT 订阅吗？', subscription: '要仅使用 ChatGPT 订阅吗？', api: '要仅使用付费接口吗？'}[route], {route});
    },
    async retry(app, el) {
      if (el.checked && !await app.confirm({title: '要在出错时立即切换到付费接口吗？', text: `订阅出错时，当前回复将发送给 ${paid(app.S).to} 重新生成，并按用量计费。`, yes: '打开'})) return app.draw();
      app.save('controls.retry', el.checked);
    },
    channelModel: (app, el) => setModel(app, el, 'channelModel'),
    async 'model-name'(app, form) {
      const {sheet, ui: {name}} = app, {key} = name, value = form.model.value.trim();
      if (!fits(key, value)) { Object.assign(name, {value, error: '请输入以 gpt- 开头的模型名称。'}); return app.draw(); }
      if (value === app.S.controls[key]) return app.close();
      const ok = await change(app, 'controls.' + key, `要切换到 ${value} 吗？`, {[key]: value});
      if (ok) return app.close(sheet);
      Object.assign(name, {value, error: ok === false ? '' : app.note('controls.' + key).error || '无法保存。请重试。'});
      app.draw();
    },
    reconnect: app => app.run('reconnect', async () => {
      app.S = await app.api('reconnect', {room: app.room});
      if (app.S.modelLink?.available === false) throw Error('仍无法连接。请尝试重新启动。');
      load(app);
    }, '已连上'),
    authorize: app => app.run('authorize', async () => {
      let url;
      try { url = new URL((await app.api('authorize')).url); } catch (error) { throw Error(safe(error.message, '无法获取登录地址。请重试。')); }
      // The browser leaves this page here, so nothing but OpenAI's own sign-in address is accepted.
      if (url.origin !== 'https://auth.openai.com' || url.pathname !== '/api/accounts/authorize') throw Error('授权地址无效');
      location.assign(url.href);
    }, '正在打开登录页'),
    ...officialActions, ...profileActions,
    // A new key may open more models.
    'official-save': async (app, form) => { if (await officialActions['official-save'](app, form)) load(app); },
  },
};
