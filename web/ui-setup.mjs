// The first visit. Five steps on the home page, one question each: who she is, her QQ, her owner, the groups, and a model. The rest of the workbench waits until then.
import {html, attr} from './ui-dom.mjs';
import {button, said, text} from './ui-kit.mjs';
import {OFFICIAL} from './ui-model-facts.mjs';
import {openOfficial, officialActions, change} from './ui-connection.mjs';
import {profileActions} from './ui-profiles.mjs';
import model from './ui-model.mjs';
import {people, peopleActions, probe, stage} from './ui-setup-people.mjs';
import {toQQ} from './ui-cast-qq.mjs';
import {castActions, change as alter, isOn, read, sample, tiles, viewed} from './ui-cast.mjs';

const AWAY = 60000; // ms a restart takes at most
const GUIDE = 'https://github.com/Dream-of-July/dafeiyu/blob/main/docs/CONFIG.md#接-qq';
const LOCAL = 'ws://127.0.0.1:3001/';
const away = app => app.leaving && Date.now() - app.leaving < AWAY;
export const waiting = app => Boolean(app.setup?.step) || Boolean(away(app));

/** Only a workbench without settings asks, and one that was just given them. */
export async function readSetup(app, force = false) {
  if (app.phone || app.setupReading || app.setup === null && !force || app.setup && !force) return;
  app.setupReading = true;
  try {
    const [now] = await Promise.all([app.api('setup-state'), app.cast || read(app)]);
    if (away(app) && now.run === app.leavingRun) return; // Still the one that is about to stop.
    Object.assign(app, {setup: now.setup, leaving: 0, serving: now.run});
    // After the restart the address may be used, and the saved password is still there.
    if (app.setup && (app.setup.step === 'people' || app.setup.step === 'qq' && app.setup.saved_token && !app.setup.error)) probe(app);
  } catch (e) { if (!force) app.setup = null; } finally { app.setupReading = false; app.draw(); }
}
function qq(app) {
  const s = app.setup, n = app.note('setup-qq');
  return stage(1, '连接 QQ', html`打开 SnowLuma，登录小号。<a class="guide" href="${GUIDE}" target="_blank" rel="noopener">查看步骤</a>`, html`
    <form class="block clear" data-lens data-submit="setup-connect" data-key="qq">
      <label class="field"><span>口令</span><input class="input" type="password" name="token" maxlength="4096" placeholder="${s.saved_token ? '已保存，留空则保持不变' : '未设置则留空'}" autocomplete="off"></label>
      <details class="fold" data-keep data-key="address"${attr('open', Boolean(s.url) && s.url !== LOCAL)}><summary><span class="main">更改地址</span></summary><div><label class="field"><span>地址</span><input class="input" name="url" value="${s.url || LOCAL}" maxlength="200" autocomplete="off" autocapitalize="off" spellcheck="false"></label></div></details>
      ${n.error || s.error?.message ? html`<p class="bad-text" role="alert">${n.error || s.error.message}</p>` : ''}
      <div class="foot"><button class="btn go big"${attr('disabled', n.busy)}>${n.busy ? html`<i class="spin"></i>` : ''}${n.busy ? '正在连接' : '连接'}</button></div>
    </form>`);
}

/** Asked once, before anything was typed. Without an answer from the service the visit simply goes on. */
export const picking = app => app.setup?.step === 'qq' && !app.picked && !app.setup.saved_token && !app.setup.error && Boolean(app.cast);
const pick = app => stage(0, '选择她的形象', '连接后，QQ 的头像、昵称和群昵称会一起更换。', html`${tiles(app, false)}${sample(viewed(app))}
  <div class="hero-act">${button('继续', 'setup-pick', '', {cls: 'go big', busy: app.note('setup-pick').busy})}${said(app, 'setup-pick')}</div>`);

/** Where to say the first word. */
export const firstWord = app => { const room = app.S.rooms.find(r => r.enabled !== false) || app.S.rooms[0]; return room ? `去“${room.alias}”@ 一下。` : ''; };
function brain(app, heard) {
  const S = app.S, m = S.modelLink, ready = m && m.available !== false && m.selected && m.selected !== 'blocked', busy = app.note('authorize').busy;
  if (ready) return stage(4, '一切就绪', S.connected ? firstWord(app) : '正在连接 QQ。', html`${heard ? html`<div class="block clear">${heard}</div>` : ''}<div class="hero-act">${button('完成', 'setup-finish', '', {cls: 'go big', busy: app.note('setup-finish').busy})}${said(app, 'setup-finish')}</div>`);
  const way = (name, line, act) => html`<div class="row"><span class="main">${name}<small>${line}</small></span>${act}</div>`;
  return stage(4, '连接模型', '选择一种。之后可以随时更改。', html`<div class="block clear" data-lens>
      ${way('ChatGPT 订阅', m?.status === 'node_missing' ? '需要先安装 Node.js。' : '使用已有的订阅额度，不额外收费。', html`${said(app, 'authorize')}${button('登录', 'authorize', '', {cls: 'go', busy, disabled: !m || m.available === false || m.status === 'node_missing'})}`)}
      ${Object.entries(OFFICIAL).map(([id, o]) => way(o.name, '需要 API 密钥，按用量计费。', button('添加密钥', 'setup-key', id)))}
      ${way('其他服务商', 'Gemini、DeepSeek、智谱 GLM 等，按用量计费。', button('添加', 'setup-other'))}
    </div>${said(app, 'controls.route')}
    <p class="cast-note">${text('稍后再说', 'setup-finish', '', {disabled: app.note('setup-finish').busy})} 连接模型前不会回复。</p>`);
}

/** `heard` is her first real message today, when there is one. */
export function setupView(app, heard) {
  if (away(app)) return stage(app.leavingFrom, '正在重新启动', '约需 30 秒，完成后自动继续。', html`<div class="hero-act"><i class="spin"></i></div>`);
  if (app.setup.step === 'elsewhere') return stage(1, '尚未设置', app.setup.platform === 'Windows' ? '请先停止工作台，再运行 Manage-Dafeiyu.cmd setup。' : '请在装有 Docker 的电脑上运行设置，步骤见 docs/DOCKER.md。', '');
  if (picking(app)) return pick(app);
  return app.setup.step === 'model' ? brain(app, heard) : app.setup.step === 'people' ? people(app) : qq(app);
}
function leave(app, step) { Object.assign(app, {leaving: Date.now(), leavingRun: app.serving, leavingFrom: step}); app.draw(); }
/** Her QQ follows the character chosen here, as soon as she is connected. */
const dressQQ = app => { if (app.due && app.S?.connected && app.cast) { app.due = false; toQQ(app); } };
/** Asked while she is away. */
export const setupTick = app => { if (app.leaving) readSetup(app, true); dressQQ(app); };
/** Paid only: without this she would wait for a subscription that nobody signed in to. */
const useKey = (app, patch) => change(app, 'controls.route', '要使用这个接口吗？', {...patch, route: 'api'}, '使用');

const showAddress = form => { const box = form.querySelector?.('details'); if (box) box.open = true; };

export const setupActions = {
  'cast-look': castActions['cast-look'],
  async 'setup-pick'(app) { if (isOn(app) || await alter(app, 'setup-pick', 'character-activate', {id: viewed(app).id}, '')) { app.picked = true; app.draw(); } },
  async 'setup-connect'(app, form) {
    const url = form.elements.url.value.trim(), token = form.elements.token.value;
    if (!/^ws:\/\/(127\.0\.0\.1|localhost):\d+/i.test(url)) { app.notes.set('setup-qq', {error: '请输入以 ws://127.0.0.1: 开头的地址。'}); showAddress(form); return app.draw(); }
    app.setup = {...app.setup, error: null};
    const out = await app.run('setup-qq', () => app.api('setup-connect', {url, token}));
    if (!out) { if (!app.note('setup-qq').error?.includes('口令')) showAddress(form); return; }
    form.elements.token.value = '';
    app.setup = {...app.setup, url, saved_token: Boolean(token) || app.setup.saved_token};
    if (out.restarting) return leave(app, 1);
    return probe(app);
  },
  ...peopleActions,
  async 'setup-reset'(app) { if (await app.run('setup-reset', () => app.api('setup-reset'))) { Object.assign(app, {found: null, choice: null}); app.notes.delete('setup-qq'); await readSetup(app, true); } },
  async 'setup-save'(app) { if (await peopleActions['setup-save'](app)) leave(app, 3); },
  'setup-finish': async app => { if (await app.run('setup-finish', () => app.api('setup-finish'))) { app.setup = null; app.begun = true; await app.refresh(); app.due = app.picked; dressQQ(app); } },
  'setup-key': (app, el) => openOfficial(app, el.dataset.arg, true),
  'setup-other': app => profileActions.profile(app, {dataset: {}}),
  authorize: (app, el) => model.actions.authorize(app, el),
  ...officialActions, ...profileActions,
  async 'official-save'(app, form) { const {provider} = app.ui.draft; if (await officialActions['official-save'](app, form)) await useKey(app, {}); return provider; },
  async 'profile-save'(app, form) { const id = await profileActions['profile-save'](app, form); if (id) await useKey(app, {apiProfile: id}); },
};
