// How much she talks: joining in, sharing, poking.
import {html, attr, clock, when} from './ui-dom.mjs';
import {button, fold, group, link, row, said, segments, stepper, text, toggle} from './ui-kit.mjs';

const JOIN = [[0, '从不'], [4, '较少'], [12, '适中'], [28, '较多']];
const JOIN_NOTE = {0: '仅在提到她或回复她时发言。适用于所有群聊。', 4: '约每 15 至 25 分钟阅读一次群聊，仅在非常感兴趣时发言。', 12: '约每 5 至 10 分钟阅读一次群聊，在合适时发言。', 28: '每隔几分钟阅读一次群聊，更积极地参与。'};
const level = n => n === 0 ? 0 : n <= 7 ? 4 : n >= 20 ? 28 : 12;
const POKES = [['off', '关闭'], ['asked', '仅在被要求时'], ['group', '仅限群聊'], ['auto', '自动']];

function sharing(app) {
  const S = app.S, on = S.settings.share, wait = S.current?.cooldowns?.find(c => c.kind === 'share' && c.until > app.now);
  return group('分享', html`
    ${toggle(app, 'settings.share', '主动分享到群聊', {sub: '群聊安静时，偶尔分享感兴趣的内容。'})}
    ${on ? stepper(app, 'settings.shareDaily', '每个群聊每天最多', {min: 1, max: 20, unit: '条'}) : ''}
    ${on && wait ? row('分享已暂停', html`${said(app, 'share-now')}${button('立即恢复', 'share-now')}`, {sub: `${S.current.alias}刚刚分享过，将在 ${clock(wait.until, app.zone)} 后恢复。`, key: 'wait'}) : ''}
    ${toggle(app, 'controls.bili_card', '以卡片形式发送 B 站视频')}
    ${link('her/interests', '内容来源')}`);
}

/** What she picked from her own chats. The page names no source, only the situation and her words. */
function learned(app) {
  const own = app.S.selfVoice, busy = app.note('self-voice').busy;
  if (!own) return '';
  const act = (label, op, arg = '') => text(label, 'self-voice', `${op}|${arg}`, {disabled: busy});
  const empty = !own.note && !own.add.length;
  return group('说话方式', html`
    ${empty ? row(own.at ? '目前沿用原有的说话示例' : '尚未开始整理') : ''}
    ${own.note ? row(own.note, act('移除', 'note'), {sub: '最近的心得', key: 'note'}) : ''}
    ${own.add.length ? fold(`从聊天中选出的 ${own.add.length} 个示例`, html`${own.add.map(line => row(line.split(' → ').slice(1).join(' → '), act('移除', 'remove', line), {sub: line.split(' → ')[0], key: line}))}`, {key: 'own-lines'}) : ''}
    ${own.undo || !empty || own.dropped ? row(own.at ? `上次整理：${when(own.at, app.now, app.zone)}` : '', html`${said(app, 'self-voice')}${own.undo ? act('撤销上次整理', 'undo') : ''}${act('恢复默认', 'reset')}`, {key: 'own-acts'}) : ''}`,
  {key: 'self-voice', note: '每天自动回顾一次聊天，选出符合她性格的发言作为示例，并替换不合适的示例。更改性格后会重新整理。'});
}

export default {
  title: '发言',
  view(app) {
    const S = app.S, now = level(S.settings.join);
    return {body: html`<div class="page">
      ${group('主动发言', html`${segments(app, 'settings.join', '频率', JOIN, {value: now, change: 'join', sub: JOIN_NOTE[now]})}
        ${link('chat', '为单个群聊设置', '', {sub: '在群聊信息中，将参与方式设为“点名回复”或“暂停”。'})}`)}
      ${sharing(app)}
      ${S.forge?.extension ? group('戳一戳', choosePoke(app)) : ''}
      ${learned(app)}
    </div>`};
  },
  actions: {
    join: (app, el) => app.save('settings.join', Number(el.value)),
    'share-now': app => app.run('share-now', async () => { await app.api('cooldown-clear', {room: app.room}); await app.refresh(); }, '已提交'),
    async 'self-voice'(app, el) {
      const [op, ...rest] = el.dataset.arg.split('|');
      if (op === 'reset' && !await app.confirm({title: '要恢复默认的说话方式吗？', text: '她选出的示例和心得将被清除，且无法撤销。下次整理时会重新开始。', yes: '恢复默认', bad: true})) return;
      return app.run('self-voice', async () => { await app.api('self-voice', {op, text: rest.join('|')}); await app.refresh(); }, '已更新');
    },
    poke: (app, el) => app.run('poke', async () => { app.S = await app.api('forge-poke-mode', {room: app.room, mode: el.value}); }, '已保存'),
  },
};
const choosePoke = app => row('允许戳一戳', html`${said(app, 'poke')}<select class="pick" data-change="poke" aria-label="允许戳一戳">${POKES.map(([v, t]) => html`<option value="${v}"${attr('selected', app.S.forge.extension.mode === v)}>${t}</option>`)}</select>`, {sub: '不会戳已明确拒绝的人。'});
