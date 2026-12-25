// Which service turns speech into text, for voices QQ could not convert and for the microphone beside a message to her.
import {html} from './ui-dom.mjs';
import {group, row} from './ui-kit.mjs';
import {pick} from './ui-settings-kit.mjs';

export function hearing(app) {
  const list = app.S.hearing, value = app.S.controls?.hearing;
  if (!list || value === undefined) return '';
  return group('语音转文字', list.length || value ? pick(app, 'controls.hearing', '识别服务', [['', '不使用'], ...list.map(s => [s.id, `使用 ${s.name}`])], value, 'hearing', {unusual: () => '所选服务已不可用'})
    : row('识别服务', html`<span class="value">未添加</span>`, {sub: '添加 OpenAI 或 DeepSeek 的密钥后，可用其识别语音。'}),
    {note: '用于 QQ 无法转换的语音，以及能力对话中的语音输入。录音将发送给所选服务，并按时长计费。'});
}

export const hearingActions = {
  async hearing(app, el) {
    const to = app.S.hearing.find(s => s.id === el.value);
    if (to && !await app.confirm({title: `要使用 ${to.name} 识别语音吗？`, text: `QQ 无法转换的群聊和私聊语音，以及你在能力对话中录下的语音，将发送到 ${to.host}，并由服务商按时长计费。`, yes: '使用'})) return app.draw();
    app.save('controls.hearing', el.value);
  },
};
