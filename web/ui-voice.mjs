// How much she talks and when: joining in, poking, how tired she gets, and the day she keeps.
import {html, attr} from './ui-dom.mjs';
import {group, link, row, said, segments} from './ui-kit.mjs';
import {agenda, clockOf, focusSlot, rhythmActions, tired, today} from './ui-rhythm.mjs';

const JOIN = [[0, '仅点名回复'], [4, '较少'], [12, '适中'], [28, '较多']];
const JOIN_NOTE = {0: '仅在提到她或回复她时发言。适用于所有群聊。', 4: '约每 15 至 25 分钟阅读一次群聊，仅在非常感兴趣时发言。', 12: '约每 5 至 10 分钟阅读一次群聊，在合适时发言。', 28: '每隔几分钟阅读一次群聊，更积极地参与。'};
const level = n => n === 0 ? 0 : n <= 7 ? 4 : n >= 20 ? 28 : 12;
const POKES = [['off', '关闭'], ['asked', '仅在被要求时'], ['group', '仅限群聊'], ['auto', '自动']];

export default {
  title: '发言和作息',
  view(app) {
    const S = app.S, now = level(S.settings.join), day = S.settings.schedule?.length;
    return {body: html`<div class="page">
      ${day ? today(app) : ''}
      ${group('主动发言', html`${segments(app, 'settings.join', '频率', JOIN, {value: now, change: 'join', sub: JOIN_NOTE[now]})}
        ${link('settings/chats', '为单个群聊设置', '')}
        ${S.forge?.extension ? choosePoke(app) : ''}`)}
      ${day ? tired(app) : ''}
      ${day ? html`${agenda(app)}${clockOf(app)}` : ''}
    </div>`};
  },
  painted: focusSlot,
  actions: {
    ...rhythmActions,
    join: (app, el) => app.save('settings.join', Number(el.value)),
    poke: (app, el) => app.run('poke', async () => { app.S = await app.api('forge-poke-mode', {room: app.room, mode: el.value}); }, '已保存'),
  },
};
const choosePoke = app => row('允许戳一戳', html`${said(app, 'poke')}<select class="pick" data-change="poke" aria-label="允许戳一戳">${POKES.map(([v, t]) => html`<option value="${v}"${attr('selected', app.S.forge.extension.mode === v)}>${t}</option>`)}</select>`);
