// One person: what she thinks of them and remembers about them. Used beside a chat and on the memory page.
import {html, attr, clock, when} from './ui-dom.mjs';
import {icon} from './ui-icons.mjs';
import {button, empty, fold, group, picture, said, text, waiting} from './ui-kit.mjs';

const LISTS = {into: ['爱好', 3, 10], jokes: ['你们群里的梗', 2, 16]};
const LINES = {with_her: ['和她的关系', 24], now: ['最近在忙', 20], note: ['你写的备注', 80]};
const STYLES = [['auto', '自然'], ['plain', '直说，不调侃'], ['playful', '熟了可以打趣']];
const ROLE = {owner: '群主', admin: '管理员', 群主: '群主', 管理员: '管理员'};
const pic = src => typeof src === 'string' && /^\/(?:media\/[a-f0-9]{64}|demo-icon\/[0-9]\.svg)$/i.test(src) ? src : '';

/** Read one person. Only the last one asked for is shown. */
export async function openMember(app, room, speaker) {
  const m = app.ui.member = {room, speaker, data: null, error: ''};
  app.draw();
  try { m.data = await app.api('member', {room, speaker}); } catch (e) { m.error = e.message; }
  if (app.ui.member === m) app.draw();
}
async function change(app, key, route, body, done) {
  const m = app.ui.member;
  return app.run(key, async () => {
    const out = await app.api(route, {room: m.room, speaker: m.speaker, ...body});
    if (app.ui.member === m) m.data = {...m.data, ...out};
  }, done);
}

function impression(app, c) {
  const lines = [];
  for (const [field, [label]] of Object.entries(LISTS)) if (c[field]?.length) lines.push(html`<div class="row"><span class="main"><small>${label}</small><span class="chips">${c[field].map(x => html`<span class="chip">${x}<button type="button" data-do="card-drop" data-arg="${field}" data-value="${x}" aria-label="删掉「${x}」">${icon('close')}</button></span>`)}</span></span></div>`);
  for (const [field, [label]] of Object.entries(LINES)) if (c[field]) lines.push(html`<div class="row"><span class="main"><small>${label}</small>${c[field]}</span><button type="button" class="text" data-do="card-drop" data-arg="${field}" data-value="${c[field]}" aria-label="删掉${label}">${icon('close')}</button></div>`);
  return lines;
}

/** Everything about the person in app.ui.member. */
export function memberSide(app) {
  const m = app.ui.member, d = m?.data;
  if (m?.error) return empty('没读出来', m.error, button('再试一次', 'member-again'));
  if (!d) return waiting();
  const c = d.card, a = d.affinity || {}, bio = [...(d.biography?.background || []), ...(d.biography?.recent || [])], prefs = d.preferences || {};
  const seen = c && impression(app, c);
  return html`<div class="id">${picture(pic(d.avatar), d.name, 72)}<b>${d.name || '群友'}</b><small>${[d.is_july ? '你自己' : ROLE[d.role], a.label].filter(Boolean).join('，')}</small></div>
    ${group('她的印象', html`${seen?.length ? seen : html`<div class="pad sub">${c ? '还没记下什么。' : '还不熟，聊多了会自己记下来。'}</div>`}
      ${c ? html`<label class="row"><span class="main">聊天时参考这些印象<small>${c.hidden ? '现在没有在用，也不会更新。' : `${when(c.updated, app.now, app.zone)}更新`}</small></span>${said(app, 'card-use')}<input class="switch" type="checkbox" role="switch" data-change="card-use" aria-label="聊天时参考这些印象"${attr('checked', !c.hidden)}></label>` : ''}`,
      {aside: html`${said(app, 'card')}${text('编辑', 'card-edit')}`, key: 'card'})}
    ${group('熟不熟', html`<div class="row"><span class="main">好感度<small>${a.score == null ? '还没怎么说过话。' : '在这个群里常来往会涨，很久不说话会慢慢降。'}</small></span><span class="value num">${a.score == null ? '还没有' : `${a.score} / 100`}</span></div>
      ${app.mate ? '' : html`<label class="row"><span class="main">怎么相处</span>${said(app, 'prefs')}<select class="pick" data-change="member-style" aria-label="怎么相处">${STYLES.map(([v, t]) => html`<option value="${v}"${attr('selected', (prefs.style || 'auto') === v)}>${t}</option>`)}</select></label>
      <label class="row"><span class="main">怎么称呼</span><input class="input tiny" style="width:120px" data-change="member-address" value="${prefs.address || ''}" maxlength="16" placeholder="按群名片" aria-label="怎么称呼" autocomplete="off"></label>`}`)}
    ${d.topics?.length ? group('可以接着聊的', d.topics.map(t => html`<div class="row"><span class="main">${t.label}<small>${when(t.ts, app.now, app.zone)}提起过</small></span></div>`)) : ''}
    <div class="card" style="margin-top:20px">
      ${app.route.page === 'chat' ? html`<button type="button" class="row" data-do="member-said">${icon('search')}<span class="main">TA 说过的话</span>${icon('go', 'go')}</button>` : ''}
      ${bio.length || !app.mate ? fold('以前记下的背景', html`${bio.map(x => html`<div class="found"><p><b>${x.title}</b> ${x.text}</p><small>${when(x.ts, app.now, app.zone)}</small> ${text('删掉', 'bio-forget', x.id, {cls: 'bad'})}</div>`)}
        <p class="sub">${app.mate ? '旧版用的，群友模式只看上面的印象。' : ''}</p>${said(app, 'bio')}`, {key: 'bio'}) : ''}
    </div>`;
}

function editor(app) {
  const c = app.ui.member?.data?.card || {}, n = app.note('card');
  return html`<form data-submit="card-save"><h2>她对${app.ui.member?.data?.name || ' TA '}的印象</h2><p>改过的地方她不会再自动改掉。</p>
    ${Object.entries(LISTS).map(([k, [label, many, max]]) => html`<label class="field"><span>${label}</span><input class="input" name="${k}" value="${(c[k] || []).join('，')}" placeholder="用逗号隔开，最多 ${many} 个，每个 ${max} 字内" autocomplete="off"></label>`)}
    ${Object.entries(LINES).map(([k, [label, max]]) => html`<label class="field"><span>${label}${k === 'now' ? '（7 天后自动忘掉）' : ''}</span>${k === 'note' ? html`<textarea class="area" name="${k}" maxlength="${max}" placeholder="只有她看得到，不会原话说出去">${c[k] || ''}</textarea>` : html`<input class="input" name="${k}" value="${c[k] || ''}" maxlength="${max}" autocomplete="off">`}</label>`)}
    <div class="foot">${n.error ? html`<span class="said err" role="alert">${n.error}</span>` : ''}<button type="button" class="btn" data-do="sheet-no">取消</button><button class="btn go"${attr('disabled', n.busy)}>保存</button></div></form>`;
}

export const memberActions = {
  'member-again': app => openMember(app, app.ui.member.room, app.ui.member.speaker),
  'card-edit': app => { app.notes.delete('card'); app.open(() => editor(app)); },
  'card-save': async (app, form) => {
    const old = app.ui.member?.data?.card || {}, card = {};
    for (const k of Object.keys(LISTS)) {
      const next = form.elements[k].value.split(/[,，、\n]/).map(x => x.trim()).filter(Boolean);
      if (JSON.stringify(next) !== JSON.stringify(old[k] || [])) card[k] = next;
    }
    for (const k of Object.keys(LINES)) { const next = form.elements[k].value.trim().replace(/\s*\n\s*/g, ' '); if (next !== (old[k] || '')) card[k] = next; }
    if (!Object.keys(card).length || await change(app, 'card', 'card', {op: 'edit', card}, '已保存')) app.close();
  },
  'card-drop': async (app, el) => {
    const {arg: field, value} = el.dataset;
    if (await app.confirm({title: `删掉「${value}」？`, text: '她会忘掉这一条，以后也不会再记回来。', yes: '删掉', bad: true})) change(app, 'card', 'card', {op: 'drop', field, value}, '已删掉');
  },
  'card-use': (app, el) => change(app, 'card-use', 'card', {op: el.checked ? 'show' : 'hide'}, '已保存'),
  'bio-forget': async (app, el) => { if (await app.confirm({title: '删掉这条背景？', text: '删掉后不能恢复。', yes: '删掉', bad: true})) change(app, 'bio', 'forget', {id: el.dataset.arg}, '已删掉'); },
  'member-style': (app, el) => change(app, 'prefs', 'member-prefs', {style: el.value, address: app.ui.member.data.preferences?.address || ''}, '已保存'),
  'member-address': (app, el) => change(app, 'prefs', 'member-prefs', {address: el.value.trim(), style: app.ui.member.data.preferences?.style || 'auto'}, '已保存'),
};
