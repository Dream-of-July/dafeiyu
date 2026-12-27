// Her own stickers: a wall of pictures with what she wrote down about each, and beside it the one you picked.
import {html, attr, when} from './ui-dom.mjs';
import {button, empty, found, group, link, said, segments, sideBar, toggle, waiting} from './ui-kit.mjs';
import {local} from './ui-bubbles.mjs';
import {pick} from './ui-settings-kit.mjs';

const USE = [['off', '从不'], ['quiet', '较少'], ['normal', '适中'], ['lively', '不限']];
const USE_NOTE = {off: '在群聊中只发送文字。', quiet: '在同一群聊中，至少间隔 30 分钟且有 20 条新消息后，才会再次发送。', normal: '在同一群聊中，至少间隔 8 分钟且有 6 条新消息后，才会再次发送。', lively: '由她自行决定，不限制间隔。'};
const SHELVES = [['all', '全部', 'total'], ['approved', '使用中', 'approved'], ['pending', '未收藏', 'pending'], ['disabled', '停用', 'disabled']];
const NONE = {all: ['暂无表情', '她在群聊中存下的表情会显示在这里。'], approved: ['暂无可用表情', '她存下表情后即可使用。'], pending: ['没有未收藏的表情'], disabled: ['没有已停用的表情', '可在表情详情中停用。']};
const PAGE = 24;
const PACE = [[10, '10 张'], [30, '30 张'], [100, '100 张'], [300, '300 张'], [1000, '1,000 张'], [5000, '5,000 张']];
const SPACE = [[500, '500 MB'], [1000, '1 GB'], [2000, '2 GB'], [5000, '5 GB'], [10000, '10 GB'], [20000, '20 GB']];
const size = mb => mb < 1000 ? `${Math.round(mb)} MB` : `${+(mb / 1000).toFixed(1)} GB`;

const on = (item, shelf) => shelf === 'all' || item.state === shelf;
/** What stands under a picture. */
const caption = x => x.locked ? '不可用' : x.usable ? x.note || x.intent : x.state === 'disabled' ? '已停用' : x.auto_reviewable ? '待整理' : '未收藏';

async function load(app, more = false) {
  const u = app.ui, room = app.room, shelf = u.shelf || 'all', turn = u.turn = (u.turn || 0) + 1;
  if (u.room !== room) Object.assign(u, {room, stats: null, side: null, intents: []});
  if (!more) u.items = null;
  Object.assign(u, {loading: true, error: ''});
  app.draw();
  try {
    const out = await app.api('album', {room, state: shelf, offset: more ? u.items.filter(x => on(x, shelf)).length : 0});
    if (u.turn !== turn) return;
    const known = new Set((more ? u.items : []).map(x => x.id));
    Object.assign(u, {items: [...(more ? u.items : []), ...out.items.filter(x => !known.has(x.id))], stats: out.stats, total: out.total, intents: out.intents, guarded: out.protected, reviews: out.reviews});
  } catch (e) { if (u.turn === turn) u.error = e.message.includes('未接入') ? '表情库未启动。请重新启动后再试。' : e.message; }
  if (u.turn === turn) u.loading = false;
  app.draw();
}

/** Save what the owner decided about the picked sticker. It counts for this group only. */
async function review(app, state, intent, done, note) {
  const u = app.ui, room = u.room, item = u.items?.find(x => x.id === u.side);
  if (!item) return false;
  const ok = await app.run('sticker', async () => {
    let out;
    try { out = await app.api('review-sticker', {room, key: item.id, state, intent, ...(note === undefined ? {} : {note})}); }
    catch (e) { throw e.message === '请检查参数格式' ? Error('无法更改。此表情在该群聊中受限。') : e; }
    const at = u.items.indexOf(item);
    if (state === 'removed') { u.items = u.items.filter(x => x !== item); u.side = u.items[at]?.id || u.items.at(-1)?.id || null; }
    else u.items = u.items.map(x => x === item ? {...x, ...out} : x);
  }, done);
  if (ok) app.api('album', {room, state: u.shelf || 'all', offset: 0}).then(out => { if (u.room === room) { u.stats = out.stats; u.total = out.total; app.draw(); } }, () => {});
  return ok;
}

function wall(app) {
  const u = app.ui, S = app.S, shelf = u.shelf || 'all', items = u.items, left = items ? u.total - items.filter(x => on(x, shelf)).length : 0;
  const rooms = S.rooms || [];
  if (!rooms.length) return group('表情库', empty('暂无群聊', '加入群聊后，收集的表情将显示在这里。'));
  const pick = rooms.length > 1 ? html`<select class="pick" data-change="room" aria-label="选择群聊">${rooms.map(r => html`<option value="${r.room}"${attr('selected', r.room === app.room)}>${r.alias}</option>`)}</select>` : html`<small>${rooms[0].alias}</small>`;
  const shelves = u.stats ? html`<div class="seg shelves" role="radiogroup" aria-label="筛选">${SHELVES.map(([id, name, n]) => html`<label><input type="radio" name="shelf" value="${id}" data-change="shelf"${attr('checked', id === shelf)}><span>${name} <small class="num">${u.stats[n]}</small></span></label>`)}</div>` : '';
  const body = u.error && !items ? empty('无法载入表情库', u.error, button('重试', 'reload')) : !items ? waiting('正在载入…')
    : !items.length ? empty(...NONE[shelf]) : html`<div class="stickers">${items.map(x => html`<button type="button" class="sticker ${x.usable ? '' : 'idle'}" data-key="${x.id}" data-do="pick" data-arg="${x.id}"${attr('aria-pressed', u.side === x.id, 'true')} aria-label="${caption(x)}">
        <span class="art">${found(local(x.url)) ? html`<img src="${local(x.url)}" alt="" loading="lazy" decoding="async" data-fallback>` : ''}</span><b class="cut">${caption(x)}</b></button>`)}</div>`;
  return html`<section class="group" data-key="wall"><header><h2>表情库</h2>${pick}</header>${shelves}${body}
    ${items && left > 0 ? html`<p class="more">${button(`显示其余 ${Math.min(PAGE, left)} 张`, 'more', '', {busy: u.loading})}${u.error ? html`<span class="said err" role="alert">${u.error}</span>` : ''}</p>` : ''}
    ${u.stats?.total ? html`<footer>${u.stats.learned ? `来自群聊 ${u.stats.learned} 张` : ''}${u.stats.learned && u.stats.legacy ? '，' : ''}${u.stats.legacy ? `导入 ${u.stats.legacy} 张` : ''}。${u.guarded ? '此群聊已设限制，收藏的表情仅在这里使用。' : ''}</footer>` : ''}</section>`;
}

const got = at => at + (/\d$/.test(at) ? ' ' : '') + '收集';
function details(app) {
  const u = app.ui, x = u.items?.find(i => i.id === u.side), busy = app.note('sticker').busy;
  if (!x) return null;
  const line = x.locked ? x.reason || '无法在此群聊中使用。' : x.usable ? '' : x.state === 'disabled' ? '已停用，不会发送。'
    : x.auto_reviewable ? '等待她整理。' : '她没有收藏，不会发送。';
  return html`${sideBar(x.usable && x.note ? '表情' : caption(x))}
    <div class="big-art">${found(local(x.url)) ? html`<img data-key="art-${x.id}" src="${local(x.url)}" alt="表情详情" data-fallback>` : ''}</div>
    ${line || x.still ? html`<p class="about">${line}${x.still ? '原图为动态图片，发送时使用其中一帧。' : ''}</p>` : ''}
    ${x.usable && !x.locked ? html`<label class="field remark"><span>备注</span><input class="input" data-key="note-${x.id}" data-change="note" value="${x.note || ''}" maxlength="40" placeholder="${x.intent}" autocomplete="off"${attr('disabled', busy)}></label>` : ''}
    <p class="said-line">${said(app, 'sticker')}</p>
    <div class="side-acts">${x.restorable && !x.locked ? button('重新启用', 'back-in-use', '', {cls: 'go', disabled: busy}) : ''}${x.state !== 'disabled' ? button('停用', 'retire', '', {disabled: busy}) : ''}${button('从此群聊移除', 'remove', '', {cls: 'bad', disabled: busy})}</div>
    <p class="about sub">${x.source === 'legacy' ? '导入的表情' : got(when(x.created, app.now, app.zone))}，更改仅影响此群聊。</p>`;
}

function collecting(app) {
  const S = app.S, u = app.ui, stats = u.stats, waits = stats?.auto_reviewable, idle = !S.controls.collect || !S.controls.review;
  return group('收藏', html`${toggle(app, 'controls.collect', '收藏群聊中的表情')}
    ${toggle(app, 'controls.review', '整理旧表情', {disabled: !S.controls.collect, sub: S.controls.collect ? `她不想要的会直接删除，无法恢复。${waits ? `还有 ${waits} 张。` : ''}` : '需要先打开“收藏群聊中的表情”。'})}
    ${u.reviews >= 0 ? pick(app, 'limits.sticker_reviews_per_day', '每天整理', u.reviews ? PACE : [[0, '不整理'], ...PACE], u.reviews, 'limit', {disabled: idle, sub: '计入每日额度。', unusual: n => `${n} 张`}) : ''}
    ${stats?.space ? pick(app, 'limits.sticker_space_mb', '占用空间上限', SPACE, stats.space / 1e6, 'limit', {sub: `已用 ${size(stats.bytes / 1e6)}。用满后自动删除较少使用的表情。`, unusual: size}) : ''}
    ${S.mediaPaused ? link('settings/system', '表情处理已暂停', '前往恢复', {sub: '暂不收藏或发送新表情。'}) : ''}
    ${S.settings.auto === false && S.controls.review ? link('her/memory', '自动学习已关闭', '前往打开', {sub: '打开“记忆”中的“自动学习”后，才会整理旧表情。'}) : ''}`, {key: 'collecting'});
}

export default {
  title: '表情',
  enter: app => { if (app.room) load(app); },
  view(app) {
    const now = app.S.controls.stickers;
    return {side: details(app), body: html`<div class="page wide">
      ${group('', segments(app, 'controls.stickers', '发送频率', USE, {sub: USE_NOTE[now]}), {key: 'use', note: '私聊中不发送表情。'})}
      ${wall(app)}
      ${collecting(app)}
    </div>`};
  },
  painted(app) { if (app.room && app.ui.room !== app.room) load(app); },
  actions: {
    room: async (app, el) => { app.room = el.value; app.ui.shelf = 'all'; await app.refresh(); },
    shelf: (app, el) => { app.ui.shelf = el.value; app.ui.side = null; load(app); },
    reload: app => load(app),
    more: app => load(app, true),
    limit: async (app, el) => {
      const key = el.closest('[data-key]').dataset.key, value = Number(el.value), used = (app.ui.stats?.bytes || 0) / 1e6;
      if (key.endsWith('_mb') && value < used && !await app.confirm({title: `要将上限改为 ${size(value)} 吗？`, text: `目前已用 ${size(used)}。超出部分将从较少使用的表情开始删除，无法恢复。`, yes: '更改', bad: true})) return app.draw();
      if (await app.run(key, () => app.api('ws-limits', {patch: {[key.split('.')[1]]: value}, open: []}), '已保存')) load(app); else app.draw();
    },
    pick: (app, el) => { app.notes.delete('sticker'); app.ui.side = app.ui.side === el.dataset.arg ? null : el.dataset.arg; app.draw(); },
    note: (app, el) => review(app, 'approved', app.ui.items.find(x => x.id === app.ui.side)?.intent || '', '已保存', el.value.trim()).then(ok => { if (!ok) app.draw(); }),
    retire: app => review(app, 'disabled', '', '已停用'),
    'back-in-use': app => review(app, 'approved', app.ui.items.find(x => x.id === app.ui.side)?.intent || '', '已启用'),
    remove: async app => {
      if (await app.confirm({title: '要从此群聊移除这个表情吗？', text: '移除后不会再在此群聊中发送或收集。其他群聊不受影响。此操作无法撤销。', yes: '移除', bad: true})) review(app, 'removed', '', '已移除');
    },
  },
};
