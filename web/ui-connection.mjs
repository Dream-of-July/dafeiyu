// Pieces both kinds of paid connection use, and the sheet for the two official ones.
// Keys go straight from the field into one request: they are never drawn, kept or logged.
import {html, attr} from './ui-dom.mjs';
import {fold, said} from './ui-kit.mjs';
import {sendControls} from './ui-settings-kit.mjs';
import {OFFICIAL, choices, consequence, fits, keyFits} from './ui-model-facts.mjs';

const PORTS = ['18765', '18766', '18767'];

/** The address as the service stores it, or '' when it is not one she may use. */
export function canonicalBase(raw) {
  const url = String(raw || '').trim();
  if (!/^https?:\/\//i.test(url) || /[\s%?#\\]/.test(url) || /(?:^|\/)\.{1,2}(?:\/|$)/.test(url) || /sk-[a-z0-9_-]{8,}/i.test(url)) return '';
  try {
    const u = new URL(url);
    if (u.username || u.password || !u.hostname) return '';
    if (u.hostname === 'localhost') u.hostname = '127.0.0.1';
    const local = ['127.0.0.1', '[::1]'].includes(u.hostname);
    if (local ? !u.port || PORTS.includes(u.port) : u.protocol !== 'https:') return '';
    const path = u.pathname.replace(/\/+$/, '').replace(/\/(chat\/completions|messages|responses|models)$/, '').replace(/\/+$/, '');
    return u.origin + (path || '/v1');
  } catch { return ''; }
}

/** Ask once, naming who will read the chat, then save. Cancel puts the old choice back. */
export async function change(app, key, title, patch, yes = '换过去') {
  const S = app.S, idle = S.controls.route === 'subscription' ? 'apiProvider apiProfile' : S.controls.route === 'api' ? 'channelModel' : '';
  const later = !patch.route && Object.keys(patch).every(k => idle.includes(k)) ? '现在用不到它，先记下来。' : '';
  if (!await app.confirm({title, text: later + consequence(S, {...S.controls, ...patch}), yes})) { app.draw(); return false; }
  return sendControls(app, key, patch);
}

export const help = (d, name) => d.error?.at === name ? html`<small class="bad-text" role="alert">${d.error.text}</small>` : '';
export const secret = (d, placeholder) => html`<label class="field"><span>密钥</span><input class="input" type="password" name="key" data-input="draft" maxlength="4096" placeholder="${placeholder}" autocomplete="off" autocapitalize="off" spellcheck="false"${attr('aria-invalid', d.error?.at === 'key', 'true')}>${help(d, 'key')}</label>`;
/** The end of a sheet. A refusal gets its own line, because it can be long. */
export function foot(app, key, extra = '') {
  const n = app.note(key);
  return html`${n.error ? html`<p class="refused" role="alert">${n.error}</p>` : ''}<div class="foot">${extra}${n.error ? '' : said(app, key)}<button type="button" class="btn" data-do="sheet-no">取消</button><button class="btn go"${attr('disabled', n.busy)}>保存</button></div>`;
}

export const openSheet = (app, view, draft, key) => { app.notes.delete(key); app.ui.draft = draft; app.open(() => view(app), {closed: () => { app.ui.draft = null; app.draw(); }}); };
export const wrong = (app, form, at, text) => { app.ui.draft.error = {at, text}; app.draw(); form.elements[at === 'model' && form.other ? 'other' : at]?.focus(); };

function officialSheet(app) {
  const d = app.ui.draft, o = OFFICIAL[d.provider], S = app.S, ready = S.providers?.[d.provider], live = d.use || !S.controls.apiProfile && S.controls.apiProvider === d.provider && S.controls.route !== 'subscription';
  return html`<form data-submit="official-save"><h2>${o.name}</h2>
    <p>${d.use ? '保存后就选用它。' : live ? '她正在用它或拿它当备用，保存后马上生效。' : '保存只是记下来，不会换掉现在用的。'}用到它的时候，聊天内容和图片会发给 ${o.to}（${o.host}），按用量收费。</p>
    <label class="field"><span>型号</span><select class="pick wide" name="model" data-change="draft">${[...choices(app.catalog, o.key, d.model), ['', '填一个别的…']].map(([v, t]) => html`<option value="${v}"${attr('selected', v === (d.other ? '' : d.model))}>${t}</option>`)}</select></label>
    ${d.other ? html`<label class="field"><span>型号名</span><input class="input" name="other" maxlength="80" autocomplete="off" autocapitalize="off" spellcheck="false">${help(d, 'model')}</label>` : ''}
    ${secret(d, ready ? '已保存，留空就不改' : `粘贴密钥，${o.hint}`)}
    ${d.provider === 'openai' ? fold('接口方式', html`<select class="pick wide" name="style" data-change="draft" aria-label="接口方式">${[['chat', 'Chat Completions'], ['responses', 'Responses']].map(([v, t]) => html`<option value="${v}"${attr('selected', v === d.style)}>${t}</option>`)}</select>`, {key: 'style', sub: '一般不用改'}) : ''}
    ${foot(app, 'pay-' + d.provider)}</form>`;
}
export const openOfficial = (app, provider, use = false) => openSheet(app, officialSheet, {provider, use, model: app.S.controls[OFFICIAL[provider].key], style: app.S.controls.apiStyle}, 'pay-' + provider);

export const officialActions = {
  official: (app, el) => openOfficial(app, el.dataset.arg),
  draft(app, el) {
    const d = app.ui.draft;
    if (!d) return;
    if (el.name === 'key') { if (d.typed !== Boolean(el.value)) d.typed = Boolean(el.value); }
    else if (el.name === 'ack') d.ack = el.checked;
    else if (d.provider && el.name === 'model') { d.other = !el.value; d.model = el.value || d.model; }
    else d[el.name] = el.value;
    if (el.name !== 'ack') d.ack = false;
    if (el.name === 'base' || el.name === 'format') d.names = null;
    d.error = null;
    app.draw();
  },
  async 'official-save'(app, form) {
    const d = app.ui.draft, o = OFFICIAL[d.provider], c = app.S.controls, key = form.elements.key.value.trim(), model = d.other ? form.other.value.trim() : d.model, note = 'pay-' + d.provider;
    if (!fits(o.key, model)) return wrong(app, form, 'model', '照官方写的填，不要多空格。');
    if (key ? !keyFits(d.provider, key) : !app.S.providers?.[d.provider]) return wrong(app, form, 'key', key ? `格式不对，${o.to} 的密钥是 ${o.hint}的。` : '先粘贴密钥。');
    const wanted = {[o.key]: model, ...(d.provider === 'openai' ? {apiStyle: d.style} : {}), ...(d.use ? {apiProvider: d.provider, apiProfile: ''} : {})};
    const patch = Object.fromEntries(Object.entries(wanted).filter(([k, v]) => c[k] !== v));
    if (!key && !Object.keys(patch).length) return app.close();
    if (!await sendControls(app, note, patch, key ? {[d.provider]: key} : {})) return;
    form.elements.key.value = '';
    if (app.ui.draft === d) app.close();
    return true;
  },
};
