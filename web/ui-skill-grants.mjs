// What she is allowed to do: looking things up, every QQ permission already given, and where each one counts.
import {html, attr, when} from './ui-dom.mjs';
import {button, group, picture, row, said, toggle} from './ui-kit.mjs';
import {icon} from './ui-icons.mjs';
import {decisions} from './ui-skill-jobs.mjs';
import {abilities, revokeTool} from './ui-skill-known.mjs';
import {list} from './ui-skill-logic.mjs';
import {forge, plain, reach, touches, ws} from './ui-skill-work.mjs';

const LOOKUP = [
  ['adaptive', '全部允许', '联网搜索、打开链接、查找聊天记录并使用工具。私聊中还可查找双方共同所在群聊的记录。'],
  ['local', '仅限本地', '查找聊天记录并使用工具。私聊中无法查看群聊内容。'],
  ['off', '关闭', '停用查询、链接、自制工具和 QQ 操作，也无法在聊天中要求学习新能力。'],
];
// The same three where she has no workshop, so no tools of her own.
const WITHOUT_TOOLS = {
  adaptive: '联网搜索、打开链接并查找聊天记录。私聊中还可查找双方共同所在群聊的记录。',
  local: '查找聊天记录。私聊中无法查看群聊内容。',
  off: '停用查询、链接和 QQ 操作。',
};
const RESULT = {confirmed: ['check', '已完成'], unknown: ['info', '结果未知'], denied: ['close', '未完成']};

function lookup(app) {
  const now = app.S.controls.lookup, f = app.S.forge || {}, on = f.autonomy?.search;
  const without = app.S.unavailable?.includes('工具工坊') && WITHOUT_TOOLS;
  return group(without ? '查询' : '查询与工具', html`${LOOKUP.map(([v, name, all]) => [v, name, without ? without[v] : all]).map(([v, name, what]) => html`<label class="row option" data-key="lookup-${v}"><input class="radio" type="radio" name="lookup" value="${v}" data-save="controls.lookup"${attr('checked', now === v)}><span class="main">${name}<small>${what}</small></span></label>`)}
    ${typeof on === 'boolean' ? row('联网搜索', html`${said(app, 'forge.search')}<input class="switch" type="checkbox" role="switch" data-change="search" aria-label="联网搜索"${attr('checked', on)}${attr('disabled', now !== 'adaptive')}>`,
      {tag: 'label', key: 'forge.search', cls: now === 'adaptive' ? '' : 'off', sub: now === 'adaptive' ? '仅发送搜索关键词，不包含聊天内容或姓名。也用于打开群友分享的链接。' : '选择“全部允许”后可用。'}) : ''}`,
  {key: 'lookup', aside: said(app, 'controls.lookup'), note: '私聊中可查找双方的聊天记录和共同所在的群聊。群聊中仅查找当前群聊，也可延续同一人在其他地方聊过的话题，但不引用原文。不会查找他人的私聊。更改后，正在生成的回复将取消。'});
}

/** Same permission, same place: shown once. Without both parts it could not be taken back, so it is not offered. */
export function granted(app) {
  const seen = new Set(), rooms = new Map((app.S.rooms || []).map(r => [r.room, r])), places = new Map();
  for (const g of list((app.ws?.qq || app.S.forge?.qq)?.grants)) {
    const id = JSON.stringify([g.action, g.scope]);
    if (!g.action || !g.scope || seen.has(id)) continue;
    seen.add(id);
    const room = rooms.get(String(g.scope)), name = g.scope === 'all' ? '所有群聊和私聊' : g.scope === 'private' ? '私聊' : room?.alias || (/[\u4e00-\u9fff]/.test(g.scope_label || '') && !/\d{5}/.test(g.scope_label) ? g.scope_label : '已退出的群聊');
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
  const tail = c?.total ? `QQ 操作中，${c.free} 种可直接执行，${c.grant} 种需要批准${c.sealed ? `，${c.sealed} 种不开放` : ''}。` : '';
  return html`${cards.length ? group('待处理', cards, {key: 'todos'}) : ''}
    ${lookup(app)}
    ${places.length || own.length ? html`<section class="group" data-key="given"><header><h2>已授予的权限</h2></header>
      ${places.map(p => html`<div class="card place-card" data-key="${p.scope}"><div class="place-head">${where(p)}<b class="cut">${p.name}</b></div>
        ${p.rows.map(g => row(g.title || g.action, html`${said(app, 'grant-' + g.id)}${button('撤销', 'revoke', g.id, {busy: app.note('grant-' + g.id).busy})}`, {key: g.id, sub: g.at ? `${when(g.at, app.now, app.zone)}授予`.replace(/(\d)授/, '$1 授') : ''}))}</div>`)}
      ${own.length ? html`<div class="card place-card" data-key="own"><div class="place-head"><span class="place">${icon('tool')}</span><b>自制工具</b></div>
        ${own.map(x => row(x.title, html`${said(app, x.id)}${button('撤销', 'revoke-tool', x.id, {busy: app.note(x.id).busy})}`, {key: x.id, sub: [reach(x.t), touches(x.t)].filter(Boolean).join('，')}))}</div>` : ''}
      ${tail ? html`<footer>${tail}</footer>` : ''}</section>`
    : group('已授予的权限', html`<div class="row"><span class="main quiet-line">暂无。执行需要批准的操作时，请求将显示在“待处理”中。</span></div>`, {key: 'given', note: tail})}
    ${used.length ? group('最近的 QQ 操作', used.map((r, i) => { const [pic, words] = RESULT[r.status] || RESULT.unknown; return html`<div class="row" data-key="${r.at}-${i}"><span class="work-mark ${r.status}">${icon(pic)}</span><span class="main">${r.title}<small>${words}${plain(r.note) ? `，${plain(r.note)}` : ''}</small></span><span class="value">${when(r.at, app.now, app.zone)}</span></div>`; }), {key: 'used'}) : ''}`;
}

export const grantActions = {
  search: (app, el) => forge(app, 'forge.search', 'forge-search', {enabled: el.checked}, '已保存'),
  async revoke(app, el) {
    const id = el.dataset.arg, p = granted(app).find(x => x.rows.some(g => g.id === id)), g = p?.rows.find(x => x.id === id);
    if (!g) return app.draw();
    const spot = p.scope === 'all' ? '在所有位置' : p.scope === 'private' ? '在私聊中' : `在“${p.name}”中`;
    if (!await app.confirm({title: `要撤销“${g.title || g.action}”的权限吗？`, text: `撤销后，${spot}执行此操作需要重新批准。`, yes: '撤销', bad: true})) return;
    const body = {action: g.action, scope: g.scope};
    // Without the small-tools part the workshop keeps the permissions itself.
    if (!app.S.forge?.qq) return ws(app, 'grant-' + id, 'ws-revoke', body);
    await forge(app, 'grant-' + id, 'forge-qq-revoke', body);
    app.workshop();
  },
  'revoke-tool': (app, el) => revokeTool(app, abilities(app).find(x => x.id === el.dataset.arg)),
};
