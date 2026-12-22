// Her stickers: a wall of pictures with what each one says, and beside it the one you picked.
import {html, attr, when} from './ui-dom.mjs';
import {button, empty, found, group, link, said, segments, sideBar, toggle, waiting} from './ui-kit.mjs';
import {local} from './ui-bubbles.mjs';

const USE = [['off', '不发'], ['quiet', '偶尔'], ['normal', '自然'], ['lively', '不限']];
const MATE_NOTE = {off: '她在群里只发文字。', quiet: '同一个群里，隔半小时，群友又说满 20 条，才会发下一张。', normal: '同一个群里，隔 8 分钟，群友又说满 6 条，才会发下一张。', lively: '没有间隔，她觉得合适就发。'};
const OLD_NOTE = {off: '她在群里只发文字。', quiet: '只在很搭的时候发，同一个群至少隔 10 分钟。', normal: '搭得上时发一部分，同一个群至少隔 10 分钟。', lively: '搭得上就发，同一个群至少隔 10 分钟。'};
const SHELVES = [['all', '全部', 'total'], ['approved', '在用', 'approved'], ['pending', '先收着', 'pending'], ['disabled', '停用', 'disabled']];
const NONE = {all: ['这个群还没有表情', '群友发表情包时，她会自己收。'], approved: ['还没有能用的', '她认出情绪以后才会用。'], pending: ['没有收着的', '收到的都认过了。'], disabled: ['没有停用的', '点开一张可以停用。']};
const PAGE = 24;

const on = (item, shelf) => shelf === 'all' || item.state === shelf;
/** What stands under a picture. */
const caption = x => x.locked ? '不能用' : x.usable ? x.intent : x.state === 'disabled' ? '停用了' : x.auto_reviewable ? '等她认' : '没认出来';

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
    Object.assign(u, {items: [...(more ? u.items : []), ...out.items.filter(x => !known.has(x.id))], stats: out.stats, total: out.total, intents: out.intents, guarded: out.protected});
  } catch (e) { if (u.turn === turn) u.error = e.message.includes('未接入') ? '表情库没有启动，重启她以后再看。' : e.message; }
  if (u.turn === turn) u.loading = false;
  app.draw();
}

/** Save what the owner decided about the picked sticker. It counts for this group only. */
async function review(app, state, intent, done) {
  const u = app.ui, room = u.room, item = u.items?.find(x => x.id === u.side);
  if (!item) return false;
  const ok = await app.run('sticker', async () => {
    let out;
    try { out = await app.api('review-sticker', {room, key: item.id, state, intent}); }
    catch (e) { throw e.message === '请检查参数格式' ? Error('没有改成，这张在这个群有限制。') : e; }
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
  if (!rooms.length) return group('她的图库', empty('还没有群', '接上 QQ 群以后，她收的表情会挂在这里。'));
  const pick = rooms.length > 1 ? html`<select class="pick" data-change="room" aria-label="看哪个群的图库">${rooms.map(r => html`<option value="${r.room}"${attr('selected', r.room === app.room)}>${r.alias}</option>`)}</select>` : html`<small>${rooms[0].alias}</small>`;
  const shelves = u.stats ? html`<div class="seg shelves" role="radiogroup" aria-label="看哪些">${SHELVES.map(([id, name, n]) => html`<label><input type="radio" name="shelf" value="${id}" data-change="shelf"${attr('checked', id === shelf)}><span>${name} <small class="num">${u.stats[n]}</small></span></label>`)}</div>` : '';
  const body = u.error && !items ? empty('没读到她的图库', u.error, button('再试一次', 'reload')) : !items ? waiting('正在翻她的图库…')
    : !items.length ? empty(...NONE[shelf]) : html`<div class="stickers">${items.map(x => html`<button type="button" class="sticker ${x.usable ? '' : 'idle'}" data-key="${x.id}" data-do="pick" data-arg="${x.id}"${attr('aria-pressed', u.side === x.id, 'true')} aria-label="${caption(x)}">
        <span class="art">${found(local(x.url)) ? html`<img src="${local(x.url)}" alt="" loading="lazy" decoding="async" data-fallback>` : ''}</span><b class="cut">${caption(x)}</b></button>`)}</div>`;
  return html`<section class="group" data-key="wall"><header><h2>她的图库</h2>${pick}</header>${shelves}${body}
    ${items && left > 0 ? html`<p class="more">${button(`再看 ${Math.min(PAGE, left)} 张`, 'more', '', {busy: u.loading})}${u.error ? html`<span class="said err" role="alert">${u.error}</span>` : ''}</p>` : ''}
    ${u.stats?.total ? html`<footer>${u.stats.learned ? `在群里收了 ${u.stats.learned} 张` : ''}${u.stats.learned && u.stats.legacy ? '，' : ''}${u.stats.legacy ? `原来就有 ${u.stats.legacy} 张` : ''}。${u.guarded ? '这个群以前定过限制，收到的只在这里用。' : ''}</footer>` : ''}</section>`;
}

const got = at => at + (/\d$/.test(at) ? ' ' : '') + '收的';
function details(app) {
  const u = app.ui, x = u.items?.find(i => i.id === u.side), busy = app.note('sticker').busy;
  if (!x) return null;
  const line = x.locked ? x.reason || '这个群不能用这张。' : x.usable ? `想表达「${x.intent}」的时候，她会挑这张。` : x.state === 'disabled' ? '她不会发这张。'
    : x.auto_reviewable ? '还没轮到。她认出情绪以后才会用。' : '她没看出是什么情绪，只收着，不会发。';
  return html`${sideBar(caption(x))}
    <div class="big-art">${found(local(x.url)) ? html`<img data-key="art-${x.id}" src="${local(x.url)}" alt="这张表情" data-fallback>` : ''}</div>
    <p class="about">${line}${x.still ? '原图会动，她发的是其中一帧。' : ''}</p>
    ${x.usable && !x.locked ? html`<fieldset class="moods"${attr('disabled', busy)}><legend>它在说</legend>${u.intents.map(m => html`<label><input type="radio" name="mood" value="${m}" data-change="mood"${attr('checked', m === x.intent)}><span>${m}</span></label>`)}</fieldset>` : ''}
    <p class="said-line">${said(app, 'sticker')}</p>
    <div class="side-acts">${x.restorable && !x.locked ? button('重新用起来', 'back-in-use', '', {cls: 'go', disabled: busy}) : ''}${x.state !== 'disabled' ? button('停用', 'retire', '', {disabled: busy}) : ''}${button('移出这个群', 'remove', '', {cls: 'bad', disabled: busy})}</div>
    <p class="about sub">${x.source === 'legacy' ? '原来就有的' : got(when(x.created, app.now, app.zone))}，改动只影响这个群。</p>`;
}

function collecting(app) {
  const S = app.S, waits = app.ui.stats?.auto_reviewable, most = Math.min(10, Math.floor((S.settings.daily || 0) / 8));
  return group('收新表情', html`${toggle(app, 'controls.collect', '自己收群友发的表情', {sub: '收进那个群的图库，只在那个群用。'})}
    ${toggle(app, 'controls.review', '自己认是什么情绪', {disabled: !S.controls.collect, sub: S.controls.collect ? `${most ? `空闲的时候认，一天最多 ${most} 张。` : '每日额度太小，现在不认。'}${waits ? `还有 ${waits} 张在等。` : ''}` : '先打开上面那项。'})}
    ${S.mediaPaused ? link('settings/system', '表情处理暂停着', '去恢复', {sub: '新收的先不认，也就不会用。'}) : ''}
    ${S.settings.auto === false && S.controls.review ? link('her/memory', '她现在不学新东西', '去打开', {sub: '「记忆」里关着，所以不认新表情。'}) : ''}`, {key: 'collecting'});
}

export default {
  title: '表情',
  enter: app => { if (app.room) load(app); },
  view(app) {
    const now = app.S.controls.stickers;
    return {side: details(app), body: html`<div class="page wide">
      ${group('', segments(app, 'controls.stickers', '多久发一张', USE, {sub: (app.mate ? MATE_NOTE : OLD_NOTE)[now]}), {key: 'use', note: '私聊里她不发表情。'})}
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
    pick: (app, el) => { app.notes.delete('sticker'); app.ui.side = app.ui.side === el.dataset.arg ? null : el.dataset.arg; app.draw(); },
    mood: (app, el) => review(app, 'approved', el.value, '已保存').then(ok => { if (!ok) app.draw(); }),
    retire: app => review(app, 'disabled', '', '已停用'),
    'back-in-use': app => review(app, 'approved', app.ui.items.find(x => x.id === app.ui.side)?.intent || '', '又能用了'),
    remove: async app => {
      if (await app.confirm({title: '把这张移出这个群？', text: '她在这个群不会再发，以后再看到也不会收。别的群不受影响。移出后不能恢复。', yes: '移出', bad: true})) review(app, 'removed', '', '已移出');
    },
  },
};
