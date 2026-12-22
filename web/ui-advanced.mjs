// 高级 on the upkeep page: how she takes part in a chat, how far one answer may go, work in the background, where things are kept.
import {html, num} from './ui-dom.mjs';
import {button, group, row, said, stepper, tech} from './ui-kit.mjs';
import {flip, later, pick, soon} from './ui-settings-kit.mjs';

const FRESH = [[30, '30 秒'], [60, '1 分钟'], [120, '2 分钟'], [180, '3 分钟'], [300, '5 分钟'], [600, '10 分钟'], [900, '15 分钟']];
/** name: label, unit, step, and the number past which nothing changes while 群友模式 is on. */
const TURN = [['tool_steps_per_turn', '最多用几次工具', '次', 1, 6], ['turn_seconds', '最多花多久', '秒', 10, 90], ['model_calls_per_turn', '最多想几轮', '轮', 1], ['calls_per_lookup', '一轮最多同时查几样', '样', 1]];
const SIZES = [['tool_call_chars', '交给工具的话最长多少', [[1000, '1,000 字'], [4000, '4,000 字'], [8000, '8,000 字'], [16000, '16,000 字']], n => `${num(n)} 字`],
  ['tool_results_bytes', '查到的东西最多看多少', [[16000, '约 5,000 字'], [48000, '约 16,000 字'], [96000, '约 32,000 字'], [200000, '约 66,000 字']], n => `约 ${num(Math.round(n / 3000) * 1000)} 字`]];

function limits(app) {
  const l = app.ws?.limits;
  if (!l) return '';
  if (!l.available || !l.ranges) return html`<p class="quiet" data-key="turn">一句话最多想多久、查多少，这些限制暂时不可用，重启后再看看。</p>`;
  const range = name => l.ranges.find(r => r.name === name), value = name => l.values?.[name] ?? range(name).default;
  const turn = TURN.filter(([name]) => range(name)).map(([name, label, unit, step, cap]) => {
    const r = range(name), top = app.mate && cap ? Math.min(cap, r.maximum) : r.maximum, key = 'limits.' + name;
    return stepper(app, key, label, {min: r.minimum, max: top, step, unit, value: soon(app, key, Math.min(top, value(name))), sub: app.mate && cap && value(name) >= cap ? `${cap} ${unit}到顶，再多不起作用。` : ''});
  });
  return html`${range('message_age_seconds') ? group('错过的消息', pick(app, 'limits.message_age_seconds', '过了多久就不回了', FRESH, value('message_age_seconds'), 'limit', {sub: '群聊和私聊都按这个来。', unusual: n => `${n} 秒`}), {key: 'fresh'}) : ''}
    ${turn.length ? group('说一句话之前', html`${turn}${SIZES.filter(([name]) => range(name)).map(([name, label, options, unusual]) => pick(app, 'limits.' + name, label, options, value(name), 'limit', {unusual}))}`, {key: 'turn', note: '她要查东西、用工具的时候，最多做到这些。下一句话起生效。'}) : ''}
    ${range('reply_chars') ? group('', pick(app, 'limits.reply_chars', app.mate ? '私聊里一句最多多长' : '一句最多多长', [[140, '140 字'], [280, '280 字'], [560, '560 字'], [1000, '1,000 字'], [2000, '2,000 字']], value('reply_chars'), 'limit', {unusual: n => `${num(n)} 字`}), {key: 'length'}) : ''}`;
}
function background(app) {
  const S = app.S, b = S.current?.backgroundStats;
  const replay = b && !app.mate ? row('重放人物背景', html`${said(app, 'bio')}${b.canStop ? button('停下', 'bio-stop') : button('开始', 'bio-run', '', {disabled: !b.canRun})}`, {sub: `${{working: '正在从旧聊天里整理。', complete: '整理完了。', stopped: '停着。', unavailable: '现在用不了。'}[b.state] || '空闲。'}已经记下 ${num(b.members)} 个人的 ${num(b.facts)} 件事。`, key: 'bio'}) : '';
  return group('后台', html`${flip(app, 'media', '整理表情和补看图片', !S.mediaPaused, 'media', {sub: '关掉后，新表情先收着不认，没读到的图也不再补看。聊天里照常看图。'})}${replay}`, {key: 'background'});
}
export const advanced = app => html`<details class="rare" data-keep data-key="rare"><summary><span>高级</span></summary>
  ${group('怎么聊天', flip(app, 'controls.mate', '群友模式', app.mate, 'mate', {sub: '先看完整段聊天，再决定插不插话、说几句。关掉就换回以前的聊天方式。'}), {key: 'mate'})}
  ${limits(app)}
  ${background(app)}
  ${group('', tech([['版本', app.S.version], ['运行的版本', app.S.restart?.probation?.release], ['上一版', app.S.restart?.previous], ['工作台', location.origin + '/'], ['数据', '~/Library/Application Support/ALuo/data-live/'], ['接入配置', '~/Library/Application Support/ALuo/data-live/live.json'], ['密钥', '钥匙串，或只有本人能读的单独文件']]))}
</details>`;

const saveLimit = (app, name, value) => app.api('ws-limits', {patch: {[name]: value}, open: []}).then(out => { app.ws = {...app.ws, limits: out.limits || app.ws.limits}; });

export const advancedActions = {
  async mate(app, el) {
    const on = el.checked;
    if (!await app.confirm(on ? {title: '打开群友模式？', text: '所有群和私聊马上换过来：她会先看完整段聊天，再决定要不要说话。', yes: '打开'}
      : {title: '关掉群友模式？', text: '所有群和私聊马上换回以前的聊天方式，她不再先看完整段再决定。「说话」里会多出几项只对以前的方式有用的设置。', yes: '关掉', bad: true})) return app.draw();
    app.save('controls.mate', on);
  },
  limit(app, el) {
    const key = el.closest('[data-key]').dataset.key, name = key.split('.')[1];
    app.run(key, () => saveLimit(app, name, Number(el.value)), '已保存');
  },
  step(app, el) { const key = el.dataset.arg; later(app, key, Number(el.dataset.to), value => saveLimit(app, key.split('.')[1], value)); },
  media: (app, el) => app.run('media', async () => { app.S = await app.api('media-pause', {room: app.room, paused: !el.checked}); }, el.checked ? '打开了' : '关掉了'),
  'bio-run': app => app.run('bio', async () => { app.S = await app.api('bio-run', {room: app.room}); }),
  'bio-stop': app => app.run('bio', async () => { app.S = await app.api('bio-stop', {room: app.room}); }),
};
