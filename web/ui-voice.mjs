// How much she talks: joining in, sharing, poking. The old reply settings appear only while group mode is off.
import {html, attr, clock} from './ui-dom.mjs';
import {button, choose, field, group, link, row, said, segments, stepper, text, toggle} from './ui-kit.mjs';

const JOIN = [[0, '不主动'], [4, '少说点'], [12, '自然'], [28, '话多点']];
const JOIN_NOTE = {0: '每个群都一样，叫到她或回复她才说话。', 4: '她大约一刻钟到二十五分钟看一次群，很想说才开口。', 12: '她大约五到十分钟看一次群，觉得值得说才开口。', 28: '她几分钟就看一次群，有话就说。'};
const level = n => n === 0 ? 0 : n <= 7 ? 4 : n >= 20 ? 28 : 12;
const POKES = [['off', '不戳'], ['asked', '叫她戳才戳'], ['group', '只在群里'], ['auto', '想戳就戳']];

function sharing(app) {
  const S = app.S, on = S.settings.share, wait = S.current?.cooldowns?.find(c => c.kind === 'share' && c.until > app.now);
  return group('主动分享', html`
    ${toggle(app, 'settings.share', '把刷到的东西分享到群里', {sub: '群里没人说话时，偶尔丢一条她感兴趣的。'})}
    ${on ? stepper(app, 'settings.shareDaily', '每个群一天最多', {min: 1, max: 20, unit: '条'}) : ''}
    ${on && wait ? row('现在先不分享', html`${said(app, 'share-now')}${button('现在就可以', 'share-now')}`, {sub: `${S.current.alias}里刚分享过，${clock(wait.until, app.zone)} 之后再看。`, key: 'wait'}) : ''}
    ${toggle(app, 'controls.bili_card', '发 B 站视频时用小卡片', {sub: '关掉就只发链接。'})}
    ${link('her/interests', '她从哪里刷到这些')}`);
}

const lines = app => app.S.settings.voiceLines || [];
/** Nine settings of the older way of talking. */
const older = app => html`${group('旧的说话方式', html`
    ${row('一条消息大概多长', html`${said(app, 'settings.replyLength')}<select class="pick" data-change="length" aria-label="一条消息大概多长">${[['auto', '自动'], [15, '很短'], [30, '一般'], [60, '长一点']].map(([v, t]) => html`<option value="${v}"${attr('selected', String(v) === String(app.S.settings.replyLength))}>${t}</option>`)}${['auto', 15, 30, 60].includes(app.S.settings.replyLength) ? '' : html`<option selected value="${app.S.settings.replyLength}">${app.S.settings.replyLength} 字左右</option>`}</select>`)}
    ${toggle(app, 'controls.casual', '句尾不加句号')}
    ${toggle(app, 'controls.threads', '分清同时聊的几件事')}
    ${toggle(app, 'controls.tone', '发出前自查有没有 AI 味')}
    ${toggle(app, 'controls.oldvoice', '用旧版说话规则')}
    ${toggle(app, 'controls.writer', '单独写一遍要说的话', {sub: '更像她平时的口气，每句多用一次模型。'})}
    ${toggle(app, 'settings.curiosity', '感兴趣时接着问')}
    ${choose(app, 'settings.followSeconds', '冷场多久就不再接', [[90, '1 分半'], [180, '3 分钟'], [360, '6 分钟'], [900, '15 分钟'], [1800, '半小时'], ...([90, 180, 360, 900, 1800].includes(app.S.settings.followSeconds) ? [] : [[app.S.settings.followSeconds, app.S.settings.followSeconds + ' 秒']])], {kind: 'number'})}`,
    {note: '群友模式关着，所以用的是这套。到「维护」里可以打开群友模式。'})}
  ${group('说法样本', html`${lines(app).map((l, i) => html`<div class="row" data-key="line-${i}"><input class="input" data-change="line" data-arg="${i}" value="${l}" maxlength="40" aria-label="第 ${i + 1} 句" autocomplete="off">${text('删掉', 'line-drop', i, {cls: 'bad'})}</div>`)}
    ${lines(app).length < 80 ? html`<form class="row" data-submit="line-add"><input class="input" name="line" maxlength="40" placeholder="加一句她会说的话" aria-label="加一句她会说的话" autocomplete="off"><button class="btn">加上</button></form>` : ''}`,
    {aside: said(app, 'settings.voiceLines'), note: '她会参考这些句子的口气，不会照抄。'})}`;

export default {
  title: '说话',
  view(app) {
    const S = app.S, now = level(S.settings.join);
    return {body: html`<div class="page">
      ${group('插话', html`${segments(app, 'settings.join', '没人叫她时', JOIN, {value: now, change: 'join', sub: JOIN_NOTE[now]})}
        ${link('chat', '只想让她在某个群少说话', '', {sub: '到那个群里，点群名改成「点名回复」或「暂停」。'})}`)}
      ${sharing(app)}
      ${S.forge?.extension ? group('戳一戳', choosePoke(app)) : ''}
      ${app.mate ? '' : older(app)}
    </div>`};
  },
  actions: {
    join: (app, el) => app.save('settings.join', Number(el.value)),
    length: (app, el) => app.save('settings.replyLength', el.value === 'auto' ? 'auto' : Number(el.value)),
    'share-now': app => app.run('share-now', async () => { await app.api('cooldown-clear', {room: app.room}); await app.refresh(); }, '已提交'),
    poke: (app, el) => app.run('poke', async () => { app.S = await app.api('forge-poke-mode', {room: app.room, mode: el.value}); }, '已保存'),
    line: (app, el) => { const next = [...lines(app)], v = el.value.trim(); if (v) next[Number(el.dataset.arg)] = v; else next.splice(Number(el.dataset.arg), 1); app.save('settings.voiceLines', next); },
    'line-drop': (app, el) => app.save('settings.voiceLines', lines(app).filter((_, i) => i !== Number(el.dataset.arg))),
    'line-add': async (app, form) => { const v = form.elements.line.value.trim(); if (v && await app.save('settings.voiceLines', [...lines(app), v])) form.reset(); },
  },
};
const choosePoke = app => row('她能不能戳人', html`${said(app, 'poke')}<select class="pick" data-change="poke" aria-label="她能不能戳人">${POKES.map(([v, t]) => html`<option value="${v}"${attr('selected', app.S.forge.extension.mode === v)}>${t}</option>`)}</select>`, {sub: '有人说过别戳，她就不会戳。'});
