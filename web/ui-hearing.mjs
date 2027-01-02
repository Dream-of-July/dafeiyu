// Which service turns speech into text: for voices QQ could not convert, the microphone, and videos without captions.
// Three well-known ones, so that only a key has to be pasted. The key is shared with the chat models above.
import {html} from './ui-dom.mjs';
import {group, link} from './ui-kit.mjs';
import {patient, pick, sendControls} from './ui-settings-kit.mjs';
import {OFFICIAL, keyFits} from './ui-model-facts.mjs';
import {PRESETS, unused} from './ui-presets.mjs';
import {foot, openSheet, secret, wrong} from './ui-connection.mjs';

const KNOWN = [['OpenAI', 'api.openai.com'], ['DeepSeek', 'api.deepseek.com'], ['硅基流动', 'api.siliconflow.cn']];
export const chosen = app => app.S.hearing.find(s => s.id === app.S.controls.hearing);
export const mute = s => s?.video === false;
export const fee = s => s.price === 0 ? '' : '，并由服务商按时长计费';

export function hearing(app) {
  const S = app.S, list = S.hearing, value = S.controls?.hearing;
  if (!list || value === undefined) return '';
  // Without the local model service there is one connection, and keys are only typed on the computer.
  const more = app.phone || !S.apiProfiles || !S.providers ? [] : KNOWN.filter(([, host]) => !list.some(s => s.host === host));
  const options = [['', '不使用'], ...list.map(s => [s.id, s.name]), ...more.map(([name, host]) => [host, `${name}…`])];
  return group('语音识别', html`${pick(app, 'controls.hearing', '服务', options, value, 'hearing', {unusual: () => '所选服务已不可用', sub: mute(chosen(app)) ? 'DeepSeek 无法转视频，只能转两分钟以内的语音。' : ''})}
    ${S.mediaPaused ? link('settings/system', '图片处理已关闭', '前往打开', {sub: '打开后才会识别语音和视频。'}) : ''}`);
}

function keySheet(app) {
  const d = app.ui.draft;
  return html`<form data-submit="hearing-key"><h2>${d.name}</h2>
    <p>语音将发送到 ${d.host}，费用由服务商收取。</p>
    ${secret(d, '粘贴服务商提供的密钥')}
    ${foot(app, 'controls.hearing')}</form>`;
}

export const hearingActions = {
  async hearing(app, el) {
    const fresh = KNOWN.find(([, host]) => host === el.value), to = app.S.hearing.find(s => s.id === el.value);
    if (fresh) { app.draw(); return openSheet(app, keySheet, {name: fresh[0], host: fresh[1]}, 'controls.hearing'); }
    if (to && !await app.confirm({title: `要使用 ${to.name} 识别语音吗？`, text: `QQ 无法转换的群聊和私聊语音、你在能力对话中录下的语音${app.S.controls.watch && !mute(to) ? '，以及视频的声音' : ''}，将发送到 ${to.host}${fee(to)}。${mute(to) ? `${to.name} 无法转视频。` : ''}`, yes: '使用'})) return app.draw();
    app.save('controls.hearing', el.value);
  },
  async 'hearing-key'(app, form) {
    const d = app.ui.draft, key = form.elements.key.value.trim(), official = d.host === OFFICIAL.openai.host, p = PRESETS.find(x => new URL(x.base).hostname === d.host);
    if (official ? !keyFits('openai', key) : !key) return wrong(app, form, 'key', key ? `密钥格式不正确。OpenAI 的密钥以 ${OFFICIAL.openai.hint}。` : '请粘贴密钥。');
    const done = official ? await sendControls(app, 'controls.hearing', {hearing: 'openai'}, {openai: key}) : await app.run('controls.hearing', async () => {
      const profile = {id: '', name: unused(app, p.name), model: p.models[0], base: p.base, format: 'openai', style: 'chat', key};
      const out = await patient(app, 'controls.hearing', () => app.api('api-profile', {version: app.S.controlVersion, op: 'save', profile}), {secret: key, again: false});
      app.S.controlVersion = out.version;
      await app.refresh();
      return out;
    });
    if (!done) return;
    form.elements.key.value = '';
    if (app.ui.draft === d) app.close();
    if (!official) app.save('controls.hearing', done.id);
  },
};
