import {html} from './ui-dom.mjs';
import {group, row, said, text} from './ui-kit.mjs';
import {sendControls} from './ui-settings-kit.mjs';
import {canonicalBase, wrong} from './ui-connection.mjs';

export const presets = app => app.S.directBinding.presets;
export const original = (app, d) => app.S.directBinding?.deepseek && !d.prior && d.base === presets(app)[1][1] && d.format === 'openai:chat';
export const kept = d => Boolean(d.prior?.configured && d.prior.base === canonicalBase(d.base, d.httpLan) && d.format.startsWith(d.prior.format + ':'));

export function directView(app, direct) {
  const S = app.S;
  const {active, model, deepseek} = S.directBinding;
  const list = [{id: '', name: deepseek ? 'DeepSeek · 初始配置' : '初始配置', model, configured: true}, ...S.apiProfiles];
  const current = list.find(p => p.id === active);
  return {body: html`<div class="page model">
    ${group('当前模型', row(S.session.model, said(app, 'direct'), {sub: current.name + (current.configured ? ' · ' + direct.head : ' · 请更新密钥')}))}
    ${group('服务商和模型', list.map(p => {
      const test = app.ui.tests?.[p.id];
      return row(p.name, html`<span class="acts">
        ${!app.phone && p.id ? html`${text('测试', 'profile-test', p.id, {disabled: app.note('test').busy})}${text('设置', 'profile', p.id)}` : ''}
        ${active === p.id ? html`<span class="ok-text">使用中</span>` : text('使用', 'direct-use', p.id, {disabled: !p.configured || app.note('direct').busy})}
      </span>`, {key: 'pay-' + p.id, sub: html`${p.model}${p.base ? ' · ' + new URL(p.base).host : ''}${!p.configured ? ' · 密钥失效' : ''}${test ? html`<br><span role="status" class="${test.tone}">${test.text}</span>` : ''}${said(app, 'pay-' + p.id)}`});
    }), {aside: app.phone ? '' : text('＋ 添加服务商', 'profile'), note: '添加后可先测试，再点“使用”。切换后群聊和私聊一起生效，无需重启。'})}
  </div>`};
}

export const directActions = {
  async 'direct-use'(app, el) {
      const id = el.dataset.arg, p = app.S.apiProfiles.find(x => x.id === id);
      if (id && !p?.configured) return;
      const model = p?.model || app.S.directBinding.model;
      if (await app.confirm({title: `切换到 ${model}？`, text: `后续聊天内容和图片将发送给${p ? new URL(p.base).host : '初始配置的服务商'}，按该服务商的规则计费。`, yes: '切换'}))
        await sendControls(app, 'direct', {apiProfile: id, route: id ? 'api' : 'auto'});
    },
  preset(app, el) {
    const d = app.ui.draft, i = Number(el.value), [name, base, format] = presets(app)[i];
    el.form.reset();
    el.form.elements.key.value = '';
    Object.assign(d, {preset: i, name: i ? name : '', base, format, typed: false, model: i === 1 && app.S.directBinding.deepseek ? app.S.directBinding.model : '', names: null, error: null});
    app.notes.delete('names');
    app.draw();
  },
  'select-model'(app, el) {
    if (el.value) el.form.elements.model.value = el.value;
    if (el.value) Object.assign(app.ui.draft, {model: el.value, ack: false, error: null});
    app.draw();
  },
  'direct-names'(app, el) {
    const d = app.ui.draft, key = el.form.elements.key.value.trim(), base = canonicalBase(d.base, d.httpLan);
    if (!base) return wrong(app, el.form, 'base', '请先填写接口地址。');
    const [format, style] = d.format.split(':');
    const reuse = !key && original(app, d);
    if (!key && !reuse && !kept(d)) return wrong(app, el.form, 'key', '请先填写密钥。');
    const params = !key && kept(d) ? {id: d.prior.id} : {draft: {base, format, style, key}, reuse};
    d.error = d.names = null;
    return app.run('names', async () => {
      const result = await app.api('profile-models', {...params, version: app.S.controlVersion});
      if (!result.models?.length) throw Error('没有可用模型，可手动填写。');
      if (app.ui.draft === d && canonicalBase(d.base, d.httpLan) === base && d.format === format + ':' + style && el.form?.elements.key.value.trim() === key) d.names = result.models;
    });
  },
};
