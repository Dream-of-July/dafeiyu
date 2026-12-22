// What she thinks with now and whether it works, then how to change it: line, ChatGPT sign-in, model, paid connections.
import {html, attr, when} from './ui-dom.mjs';
import {button, choose, empty, fold, group, row, said, tech, text} from './ui-kit.mjs';
import {flip, lead, pick, safe} from './ui-settings-kit.mjs';
import {COOLDOWNS, SIGNIN, catalog, choices, consequence, fits, paid, present, trouble} from './ui-model-facts.mjs';
import {change, officialActions} from './ui-connection.mjs';
import {profileActions, profiles} from './ui-profiles.mjs';

const WAYS = [['auto', '先用 ChatGPT 订阅', '订阅用不了的时候改用付费接口，那部分按用量收费。'], ['subscription', '只用 ChatGPT 订阅', '不会另外花钱。订阅用不了的时候她会停下来。'], ['api', '只用付费接口', '每次都按用量收费，不用订阅。']];

/** The two lines side by side. The lit one is answering now. */
function lines(S, now) {
  const c = S.controls, p = paid(S), m = S.modelLink, plan = c.route !== 'api', other = c.route !== 'subscription';
  const stop = (id, name, model, state) => html`<div class="stop${now.on === id ? ' on' : ''}${state === '不用' ? ' off' : ''}"><small>${state}</small><b class="cut">${name}</b><span class="cut">${model}</span></div>`;
  return html`<div class="lines">${stop('plan', 'ChatGPT 订阅', c.channelModel, now.on === 'plan' ? '正在用' : !plan ? '不用' : !m?.available ? '连不上' : m.authorized && !m.status ? '暂时用不了' : m.status === 'pending' ? '等你登录' : m.status ? '要重新登录' : '还没登录')}
    <i class="join${c.route === 'auto' && p.ready ? ' live' : ''}"></i>
    ${stop('paid', p.name, p.model, now.on === 'paid' ? '正在用' : !other ? '不用' : p.ready ? '备用' : '没有密钥')}</div>`;
}
function fix(app, now) {
  const busy = app.note(now.fix).busy;
  if (app.phone && ['key', 'authorize'].includes(now.fix)) return html`<span class="value">到 Mac 上处理</span>`;
  return !now.fix ? '' : html`${now.fix === 'restart' ? html`<a class="btn go" href="#settings/system">去重启</a>`
    : now.fix === 'key' ? button('填密钥', 'official', app.S.controls.apiProvider, {cls: 'go'})
    : now.fix === 'reconnect' ? button('重新连接', 'reconnect', '', {cls: 'go', busy}) : button('登录 ChatGPT', 'authorize', '', {cls: 'go', busy})}${said(app, now.fix)}`;
}

function way(app) {
  const S = app.S, c = S.controls;
  return group('用哪条线路', html`<div role="radiogroup" aria-label="用哪条线路">${WAYS.map(([id, label, sub]) => html`<label class="row" data-key="way-${id}"><input class="radio" type="radio" name="route" value="${id}" data-change="route"${attr('checked', c.route === id)}><span class="main">${label}<small>${sub}</small></span>${app.ui.way === id ? said(app, 'controls.route') : ''}</label>`)}</div>
    ${c.route === 'auto' ? html`${flip(app, 'controls.retry', '订阅出错时，当场换付费接口', c.retry, 'retry', {sub: c.retry ? '这一句不会丢，会用付费接口重想一遍。' : '现在是放弃那一句，下一句才换过去。'})}
      ${choose(app, 'controls.cooldown', '出错后多久再试订阅', COOLDOWNS, {kind: 'number'})}` : ''}`,
    {note: '换线路时，她正在想的那句会放弃。'});
}

function models(app, key, label, sub) {
  const list = app.catalog, value = app.S.controls[key];
  return pick(app, 'controls.' + key, label, [...choices(list, key, value), ['', '填一个别的…']], value, key, {sub});
}
function plan(app) {
  const S = app.S, m = S.modelLink, issue = m?.issue, status = SIGNIN[m?.status];
  if (!m) return '';
  if (m.status === 'node_missing') return group('ChatGPT 订阅', row('找不到 Node.js', '', {sub: '安装 Node.js 后再重新打开工作台。'}));
  const state = m.available === false ? '模型服务连上以后才能登录。' : status || (m.authorized ? '已经登录。' : '登录后她就能用订阅的额度。');
  const act = app.phone ? '' : m.authorized && !m.status ? text('重新登录', 'authorize', '', {disabled: app.note('authorize').busy}) : button('登录 ChatGPT', 'authorize', '', {disabled: m.available === false, busy: app.note('authorize').busy});
  return group('ChatGPT 订阅', html`${row('登录', html`${said(app, 'authorize')}${act}`, {sub: app.phone ? `${state}登录要在 Mac 上操作。` : state, key: 'signin'})}
    ${models(app, 'channelModel', '用哪个型号', '只管订阅这条线路。')}
    ${issue?.at ? row('上次出问题', '', {sub: `${when(issue.at, app.now, app.zone)}，${trouble(issue)}${issue.started ? '，话说到一半，没有重来' : ''}。`, key: 'issue'}) : ''}`);
}
function directory(app) {
  const list = app.catalog, note = app.note('catalog');
  if (note.busy) return html`<p class="aside" role="status"><i class="spin"></i> 正在读取有哪些型号…</p>`;
  if (note.error || list?.short) return html`<p class="aside" role="status">${note.error || '有的型号没读到，先留着现在选的。'} ${text('再读一次', 'catalog')}</p>`;
  return '';
}
function details(app) {
  const S = app.S, c = S.controls, m = S.modelLink || {}, last = m.last || {}, other = app.catalog?.other || [];
  return group('', html`${other.length ? fold(`不能用来聊天的型号有 ${other.length} 个`, html`<ul class="names">${other.map(([id, what]) => html`<li><span>${id}</span><small>${what}</small></li>`)}</ul>`, {key: 'other-models'}) : ''}
    ${tech([['线路', c.route], ['实际线路', m.selected], ['实际型号', m.activeModel], ['订阅状态', m.status || (m.authorized ? 'authorized' : 'none')], ['OpenAI 接口', c.apiStyle], ...(app.catalog?.counts || []), ['最近一次', last.at && `${last.route} ${last.model} HTTP ${last.http}`], ['原因', last.category || last.reason], ['上次订阅异常', m.issue && [m.issue.category, m.issue.stage, m.issue.http && 'HTTP ' + m.issue.http].filter(Boolean).join(' ')]])}`);
}

async function load(app) {
  await app.run('catalog', async () => {
    try { app.catalog = catalog(await app.api('model-options'), app.S.controlDefaults); } catch { throw Error('暂时读不到有哪些型号，先留着现在选的。'); }
  });
}
function setModel(app, el, key) {
  return el.value ? change(app, 'controls.' + key, `换成 ${el.value}？`, {[key]: el.value}) : askModel(app, key, app.S.controls[key]);
}
function askModel(app, key, value) {
  app.ui.name = {key, value, error: ''};
  app.open(() => html`<form data-submit="model-name"><h2>填一个型号</h2><p>名字要和 OpenAI 写的一模一样。填错了她会想不出话，可以再换回来。</p>
    <label class="field"><span>型号</span><input class="input" name="model" value="${app.ui.name.value}" maxlength="80" autocomplete="off" autocapitalize="off" spellcheck="false" autofocus></label>
    <div class="foot">${app.ui.name.error ? html`<span class="said err" role="alert">${app.ui.name.error}</span>` : ''}<button type="button" class="btn" data-do="sheet-no">取消</button><button class="btn go">下一步</button></div></form>`, {closed: () => app.draw()});
}

export default {
  title: '模型',
  enter: app => { if (!app.catalog && app.S?.modelLink?.available && app.S.modelLink.status !== 'node_missing') load(app); },
  view(app) {
    const S = app.S;
    if (!S.modelLink && ['local', 'terra', 'claude'].includes(S.session?.lane)) {
      return {body: html`<div class="page model">${group('直连 API', row('已配置的模型', S.session.model, {sub: '要更换线路，请先停止工作台，再运行 Setup.command。'}))}</div>`};
    }
    if (!S.controls) return {body: html`<div class="page model">${empty('读不到模型设置', '重启她以后再看。', html`<a class="btn" href="#settings/system">去维护</a>`)}</div>`};
    const now = present(app);
    return {body: html`<div class="page model">
      ${lead(now.tone, now.head, now.line, fix(app, now), lines(S, now))}
      ${way(app)}
      ${plan(app)}
      ${group('付费接口', profiles(app), {note: S.controls.route === 'subscription' ? '现在只用订阅，这里选好的先放着。' : '选中的那个会收到聊天内容。密钥只存在这台 Mac 上，填好以后不会再显示。'})}
      ${directory(app)}
      ${details(app)}
    </div>`};
  },
  actions: {
    catalog: load,
    async route(app, el) {
      const S = app.S, route = el.value;
      app.ui.way = route;
      if (route === 'api' && !paid(S).ready) { app.notes.set('controls.route', {error: '先在下面填好付费接口的密钥。'}); return app.draw(); }
      await change(app, 'controls.route', {auto: '先用订阅，不行再付费？', subscription: '只用 ChatGPT 订阅？', api: '只用付费接口？'}[route], {route});
    },
    async retry(app, el) {
      if (el.checked && !await app.confirm({title: '出错时当场换付费接口？', text: `订阅出错的那一句会马上重想一遍，发给 ${paid(app.S).to}，按用量收费。`, yes: '打开'})) return app.draw();
      app.save('controls.retry', el.checked);
    },
    channelModel: (app, el) => setModel(app, el, 'channelModel'),
    async 'model-name'(app, form) {
      const {key} = app.ui.name, value = form.model.value.trim();
      if (!fits(key, value)) { Object.assign(app.ui.name, {value, error: '这不像一个能用的型号，ChatGPT 订阅的型号以 gpt- 开头。'}); return app.draw(); }
      if (value === app.S.controls[key]) return app.close();
      const ok = await change(app, 'controls.' + key, `换成 ${value}？`, {[key]: value});
      if (ok) return app.close();
      Object.assign(app.ui.name, {value, error: ok === false ? '' : app.note('controls.' + key).error || '没有保存成功，请再试一次。'});
      app.draw();
    },
    reconnect: app => app.run('reconnect', async () => {
      app.S = await app.api('reconnect', {room: app.room});
      if (app.S.modelLink?.available === false) throw Error('还是没连上，重启她试试。');
      load(app);
    }, '已连上'),
    authorize: app => app.run('authorize', async () => {
      let url;
      try { url = new URL((await app.api('authorize')).url); } catch (error) { throw Error(safe(error.message, '没有拿到登录地址，请再试一次。')); }
      // The browser leaves this page here, so nothing but OpenAI's own sign-in address is accepted.
      if (url.origin !== 'https://auth.openai.com' || url.pathname !== '/api/accounts/authorize') throw Error('授权地址无效');
      location.assign(url.href);
    }, '正在打开登录页'),
    ...officialActions, ...profileActions,
    // A new key may open more models.
    'official-save': async (app, form) => { if (await officialActions['official-save'](app, form)) load(app); },
  },
};
