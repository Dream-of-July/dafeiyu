// What she is allowed to do: looking things up, every QQ permission already given, and where each one counts.
import {html, attr, when} from './ui-dom.mjs';
import {button, group, picture, row, said, toggle} from './ui-kit.mjs';
import {icon} from './ui-icons.mjs';
import {decisions} from './ui-skill-jobs.mjs';
import {abilities, revokeTool} from './ui-skill-known.mjs';
import {list} from './ui-skill-logic.mjs';
import {forge, plain, reach, touches, ws} from './ui-skill-work.mjs';

const LOOKUP = [
  ['adaptive', '都可以', '上网搜、打开链接、翻聊天记录、用她会的工具。私聊时也能翻你们都在的群。'],
  ['local', '不上网', '只翻聊天记录、用她会的工具。私聊时看不到群里说过什么。'],
  ['off', '全部关掉', '不查资料，也不打开链接。她自己做的工具、QQ 上的动作都停下，在聊天里叫她学新东西也不行。'],
];
const RESULT = {confirmed: ['check', '做完了'], unknown: ['info', '不知道做成没有'], denied: ['close', '没有做成']};

function lookup(app) {
  const now = app.S.controls.lookup, f = app.S.forge || {}, on = f.autonomy?.search;
  return group('允许她查资料和用工具', html`${LOOKUP.map(([v, name, what]) => html`<label class="row option" data-key="lookup-${v}"><input class="radio" type="radio" name="lookup" value="${v}" data-save="controls.lookup"${attr('checked', now === v)}><span class="main">${name}<small>${what}</small></span></label>`)}
    ${typeof on === 'boolean' ? row('上网查资料', html`${said(app, 'forge.search')}<input class="switch" type="checkbox" role="switch" data-change="search" aria-label="上网查资料"${attr('checked', on)}${attr('disabled', now !== 'adaptive')}>`,
      {tag: 'label', key: 'forge.search', cls: now === 'adaptive' ? '' : 'off', sub: now === 'adaptive' ? '只拿关键词去搜，不带聊天内容和名字。关掉后她不搜，别人发的链接也不打开。' : '上面选了「都可以」才用得上。'}) : ''}`,
  {key: 'lookup', aside: said(app, 'controls.lookup'), note: '私聊时能翻你们俩的聊天，还有两个人都在的群。群里只翻这个群，同一个人在别处聊过的话题也能接上，但不带原话。别人的私聊她不会翻。换一档会放下她正在想的那句。'});
}

/** Same permission, same place: shown once. Without both parts it could not be taken back, so it is not offered. */
export function granted(app) {
  const seen = new Set(), rooms = new Map((app.S.rooms || []).map(r => [r.room, r])), places = new Map();
  for (const g of list((app.ws?.qq || app.S.forge?.qq)?.grants)) {
    const id = JSON.stringify([g.action, g.scope]);
    if (!g.action || !g.scope || seen.has(id)) continue;
    seen.add(id);
    const room = rooms.get(String(g.scope)), name = g.scope === 'all' ? '每个群和私聊' : g.scope === 'private' ? '私聊' : room?.alias || (/[\u4e00-\u9fff]/.test(g.scope_label || '') && !/\d{5}/.test(g.scope_label) ? g.scope_label : '已经不在的群');
    const place = places.get(g.scope) || {scope: g.scope, name, room, rank: g.scope === 'all' ? 0 : g.scope === 'private' ? 2 : 1, rows: []};
    place.rows.push({...g, id});
    places.set(g.scope, place);
  }
  return [...places.values()].sort((a, b) => a.rank - b.rank || (a.name < b.name ? -1 : 1));
}
const where = p => p.room ? picture(p.room.avatar, p.name, 26) : html`<span class="place">${icon({all: 'people', private: 'person'}[p.scope] || 'chat')}</span>`;

export function grants(app) {
  const places = granted(app), cards = decisions(app, key => key.startsWith('qq-') || key.startsWith('tool-')), qq = app.ws?.qq || app.S.forge?.qq || {}, c = qq.catalog;
  const own = abilities(app).filter(x => x.kind === 'forge' && x.t.route?.granted && x.t.route.access === 'gated'), used = list(qq.receipts).slice(0, 8);
  const tail = c?.total ? `QQ 上还有 ${c.free} 种动作她能直接做，${c.grant} 种要先问你${c.sealed ? `，${c.sealed} 种一直不开放` : ''}。` : '';
  return html`${cards.length ? group('要你决定', cards, {key: 'todos'}) : ''}
    ${lookup(app)}
    ${places.length || own.length ? html`<section class="group" data-key="given"><header><h2>你给过的权限</h2></header>
      ${places.map(p => html`<div class="card place-card" data-key="${p.scope}"><div class="place-head">${where(p)}<b class="cut">${p.name}</b></div>
        ${p.rows.map(g => row(g.title || g.action, html`${said(app, 'grant-' + g.id)}${button('收回', 'revoke', g.id, {busy: app.note('grant-' + g.id).busy})}`, {key: g.id, sub: g.at ? `${when(g.at, app.now, app.zone)}给的`.replace(/(\d)给/, '$1 给') : ''}))}</div>`)}
      ${own.length ? html`<div class="card place-card" data-key="own"><div class="place-head"><span class="place">${icon('tool')}</span><b>她自己做的工具</b></div>
        ${own.map(x => row(x.title, html`${said(app, x.id)}${button('收回', 'revoke-tool', x.id, {busy: app.note(x.id).busy})}`, {key: x.id, sub: [reach(x.t), touches(x.t)].filter(Boolean).join('，')}))}</div>` : ''}
      ${tail ? html`<footer>${tail}</footer>` : ''}</section>`
    : group('你给过的权限', html`<div class="row"><span class="main quiet-line">还没有。她要做需要你点头的事时会来问。</span></div>`, {key: 'given', note: tail})}
    ${used.length ? group('最近在 QQ 上做过的', used.map((r, i) => { const [pic, words] = RESULT[r.status] || RESULT.unknown; return html`<div class="row" data-key="${r.at}-${i}"><span class="work-mark ${r.status}">${icon(pic)}</span><span class="main">${r.title}<small>${words}${plain(r.note) ? `，${plain(r.note)}` : ''}</small></span><span class="value">${when(r.at, app.now, app.zone)}</span></div>`; }), {key: 'used'}) : ''}`;
}

export const grantActions = {
  search: (app, el) => forge(app, 'forge.search', 'forge-search', {enabled: el.checked}, '已保存'),
  async revoke(app, el) {
    const id = el.dataset.arg, p = granted(app).find(x => x.rows.some(g => g.id === id)), g = p?.rows.find(x => x.id === id);
    if (!g) return app.draw();
    const spot = p.scope === 'all' ? '在哪都' : p.scope === 'private' ? '在私聊里' : `在「${p.name}」`;
    if (!await app.confirm({title: `收回「${g.title || g.action}」？`, text: `她以后${spot}不能直接这样做，想做得重新问你。`, yes: '收回', bad: true})) return;
    const body = {action: g.action, scope: g.scope};
    // Without the small-tools part the workshop keeps the permissions itself.
    if (!app.S.forge?.qq) return ws(app, 'grant-' + id, 'ws-revoke', body);
    await forge(app, 'grant-' + id, 'forge-qq-revoke', body);
    app.workshop();
  },
  'revoke-tool': (app, el) => revokeTool(app, abilities(app).find(x => x.id === el.dataset.arg)),
};
