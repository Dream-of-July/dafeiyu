// 高级 on the upkeep page: how far one answer may go, work in the background, where things are kept.
import {html, num} from './ui-dom.mjs';
import {group, stepper, tech} from './ui-kit.mjs';
import {flip, later, pick, soon} from './ui-settings-kit.mjs';

const FRESH = [[30, '30 秒'], [60, '1 分钟'], [120, '2 分钟'], [180, '3 分钟'], [300, '5 分钟'], [600, '10 分钟'], [900, '15 分钟']];
/** name: label, unit, step, and the number past which nothing changes. */
const TURN = [['tool_steps_per_turn', '工具使用次数上限', '次', 1, 6], ['turn_seconds', '最长处理时间', '秒', 10, 90], ['model_calls_per_turn', '模型调用次数上限', '次', 1], ['calls_per_lookup', '同时查询数上限', '项', 1]];
const SIZES = [['tool_call_chars', '工具输入长度上限', [[1000, '1,000 字'], [4000, '4,000 字'], [8000, '8,000 字'], [16000, '16,000 字']], n => `${num(n)} 字`],
  ['tool_results_bytes', '查询结果长度上限', [[16000, '约 5,000 字'], [48000, '约 16,000 字'], [96000, '约 32,000 字'], [200000, '约 66,000 字']], n => `约 ${num(Math.round(n / 3000) * 1000)} 字`]];

function limits(app) {
  const l = app.ws?.limits;
  if (!l) return '';
  if (!l.available || !l.ranges) return html`<p class="quiet" data-key="turn">处理限制暂时不可用。请重新启动后再试。</p>`;
  const range = name => l.ranges.find(r => r.name === name), value = name => l.values?.[name] ?? range(name).default;
  const turn = TURN.filter(([name]) => range(name)).map(([name, label, unit, step, cap]) => {
    const r = range(name), top = cap ? Math.min(cap, r.maximum) : r.maximum, key = 'limits.' + name;
    return stepper(app, key, label, {min: r.minimum, max: top, step, unit, value: soon(app, key, Math.min(top, value(name))), sub: cap && value(name) >= cap ? `${cap} ${unit}为当前上限。` : ''});
  });
  return html`${range('message_age_seconds') ? group('过期消息', pick(app, 'limits.message_age_seconds', '停止回复早于此时间的消息', FRESH, value('message_age_seconds'), 'limit', {sub: '适用于群聊和私聊。私聊最短为 10 分钟。', unusual: n => `${n} 秒`}), {key: 'fresh'}) : ''}
    ${turn.length ? group('单次回复限制', html`${turn}${SIZES.filter(([name]) => range(name)).map(([name, label, options, unusual]) => pick(app, 'limits.' + name, label, options, value(name), 'limit', {unusual}))}`, {key: 'turn', note: '限制单次回复中查询和使用工具的范围，从下一次回复开始生效。'}) : ''}
    ${range('reply_chars') ? group('', pick(app, 'limits.reply_chars', '单条私聊长度上限', [[140, '140 字'], [280, '280 字'], [560, '560 字'], [1000, '1,000 字'], [2000, '2,000 字']], value('reply_chars'), 'limit', {unusual: n => `${num(n)} 字`}), {key: 'length'}) : ''}`;
}
function background(app) {
  const S = app.S;
  return group('后台', html`${flip(app, 'media', '处理表情和图片', !S.mediaPaused, 'media', {sub: '在后台识别新表情，并重新读取未能载入的图片。'})}`, {key: 'background'});
}
const FILES = {
  Windows: [['数据', '%LOCALAPPDATA%\\Dafeiyu\\data-live\\'], ['接入配置', '%LOCALAPPDATA%\\Dafeiyu\\data-live\\live.json'], ['密钥', '已加密，仅限当前 Windows 用户读取']],
  'Docker 版': [['数据', '容器内 /data/data-live/'], ['接入配置', '容器内 /data/data-live/live.json'], ['密钥', '仅限容器内的主程序读取']],
};
const files = app => FILES[app.S.platform]
  || [['数据', '~/Library/Application Support/ALuo/data-live/'], ['接入配置', '~/Library/Application Support/ALuo/data-live/live.json'], ['密钥', '钥匙串，或仅限本人读取的单独文件']];
const serial = release => release?.replace(/^1\.0-/, '');  // Every release has this prefix. It is not the version.
export const advanced = app => html`<details class="rare" data-keep data-key="rare"><summary><span>高级</span></summary>
  ${limits(app)}
  ${background(app)}
  ${group('', tech([['版本', app.S.version], ['安装编号', serial(app.S.restart?.probation?.release)], ['上一版的编号', serial(app.S.restart?.previous)], ['工作台', location.origin + '/'], ...files(app)]))}
</details>`;

const saveLimit = (app, name, value) => app.api('ws-limits', {patch: {[name]: value}, open: []}).then(out => { app.ws = {...app.ws, limits: out.limits || app.ws.limits}; });

export const advancedActions = {
  limit(app, el) {
    const key = el.closest('[data-key]').dataset.key, name = key.split('.')[1];
    app.run(key, () => saveLimit(app, name, Number(el.value)), '已保存');
  },
  step(app, el) { const key = el.dataset.arg; later(app, key, Number(el.dataset.to), value => saveLimit(app, key.split('.')[1], value)); },
  media: (app, el) => app.run('media', async () => { app.S = await app.api('media-pause', {room: app.room, paused: !el.checked}); }, el.checked ? '已打开' : '已关闭'),
};
