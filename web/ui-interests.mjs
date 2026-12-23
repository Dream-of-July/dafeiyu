// What she has been reading, where she looks, the feeds the owner added, and whether she may search by herself.
import {html, attr, clock} from './ui-dom.mjs';
import {icon} from './ui-icons.mjs';
import {GONE, button, empty, group, link, row, said, text, waiting} from './ui-kit.mjs';

const FEW = 4, MOST = 16, SOURCES = 'settings.sources';
const FAILED = ['failed', 'error'];
const SAYS = {idle: '尚未读取', 正在读取: '正在读取…', empty: '暂无内容', unchanged: '没有新内容', failed: '读取失败，稍后重试', error: '读取失败，稍后重试', 仅公开笔记链接: '无法读取列表，但可查看群友分享的笔记'};

/** Only plain public https addresses become links. Addresses that carry a key or a login do not. */
export function publicURL(raw) {
  if (typeof raw !== 'string' || !/^https:\/\/[^\s/\\]/i.test(raw) || /[\x00-\x20\\]/.test(raw)) return '';
  try {
    const url = new URL(raw);
    if (url.protocol !== 'https:' || url.username || url.password) return '';
    for (const key of url.searchParams.keys()) if (/^(token|access_token|authorization|api[-_]?key|auth|secret|password|session|signature)$/i.test(key)) return '';
    return url.href;
  } catch { return ''; }
}

/** The service stores an address in its plain form: a small host name, and / for no path. */
const same = (a, b) => { try { return new URL(a).href === new URL(b).href; } catch { return a === b; } };
/** Why a feed address cannot be used, or ''. Same limits as the server. */
export function feedTrouble(url, tags, others) {
  if (!url) return '请输入地址。';
  if (!/^https:\/\//i.test(url)) return '地址需以 https:// 开头。';
  if (/[?#]/.test(url)) return '请移除地址中的 ? 或 # 及其后的内容。';
  let u;
  try { u = new URL(url); } catch { return '无法打开此地址，请检查是否完整。'; }
  if (url.length > 800 || !/^https:\/\/[A-Za-z0-9.:%_~+/!$&()*=,@;-]+$/.test(url) || u.username || u.port || !/^([a-z0-9][a-z0-9-]{0,62}\.)+[a-z][a-z0-9-]{1,62}$/.test(u.hostname) || /\.(localhost|local|internal)$/.test(u.hostname)) return '请输入公开网站的地址。';
  if (others.some(o => same(o, url))) return '此地址已添加。';
  if (tags.length > 10) return `最多添加 10 个标签，当前有 ${tags.length} 个。`;
  return tags.some(t => t.length > 24) ? '每个标签不能超过 24 个字。' : '';
}

const plain = message => message.includes('授权') ? '未连接 QQ。请连接后再试。' : message;
async function read(app, route = 'browse') {
  const u = app.ui;
  if (u.reading) return;
  u.reading = true;
  try { u.feed = await app.api(route); u.error = ''; } catch (e) { u.error = plain(e.message); }
  u.reading = false;
  if (app.ui === u) app.draw();
}

function headline(item, first) {
  const href = publicURL(item.url), name = item.title || '没有标题';
  const title = html`<span>${name}</span>${href ? icon('go') : ''}`;
  return html`<li class="${first ? 'first' : ''}">${href ? html`<a href="${href}" target="_blank" rel="noopener noreferrer" referrerpolicy="no-referrer">${title}</a>` : html`<p>${title}</p>`}${first && item.summary ? html`<small>${item.summary}</small>` : ''}</li>`;
}

/** Laid out like a newspaper: one column block for each place she has been to. */
function paper(app) {
  const u = app.ui, feed = u.feed;
  if (!feed) return u.error ? empty('无法载入浏览记录', u.error, button('重试', 'read')) : waiting('正在载入…');
  const by = new Map();
  for (const item of feed.items || []) by.set(item.source || '其他来源', [...(by.get(item.source || '其他来源') || []), item]);
  if (!by.size) return feed.refreshing && feed.channels?.some(c => c.enabled) ? waiting('正在读取新内容，请稍候。')
    : empty('暂无浏览记录', feed.channels?.length ? '打开任意来源后，每小时更新一次。' : '连接 QQ 后，每小时更新一次。');
  return html`<div class="card paper">${[...by].map(([source, items]) => {
    const all = u.open?.includes(source), rest = items.length - FEW;
    return html`<article data-key="paper-${source}"><h3>${source}</h3><ul>${(all ? items : items.slice(0, FEW)).map((item, i) => headline(item, !i))}</ul>${rest > 0 && !all ? text(`显示其余 ${rest} 条`, 'more', source) : ''}</article>`;
  })}</div>`;
}

function places(app) {
  const u = app.ui, list = u.feed?.channels || [];
  if (!list.length) return '';
  const failed = list.some(c => c.enabled && FAILED.includes(c.status)) && !u.feed.refreshing;
  return group('内容来源', list.map(c => {
    const words = !c.enabled ? '已关闭' : c.count ? `${c.count} 条内容` : SAYS[c.status] || (/^[\u4e00-\u9fff]{1,12}$/.test(c.status) ? c.status : '等待读取');
    return html`<label class="row" data-key="place-${c.id}"><span class="main">${c.name}<small class="${c.enabled && FAILED.includes(c.status) ? 'warn' : ''}">${words}</small></span>${said(app, 'place-' + c.id)}<input class="switch" type="checkbox" role="switch" data-change="place" data-arg="${c.id}" aria-label="${c.name}"${attr('checked', c.enabled)}></label>`;
  }), {key: 'places', aside: failed ? text('重试失败的来源', 'refresh') : '', note: '关闭来源会清除从该来源获取的内容，并取消正在准备的分享。'});
}

const host = url => { try { return new URL(url).hostname.replace(/^www\./, ''); } catch { return url; } };
function feeds(app) {
  const list = app.S.settings.sources || [], last = app.S.feed;
  return group('订阅', html`${list.map((s, i) => html`<button type="button" class="row" data-key="feed-${s.url}" data-do="feed" data-arg="${i}"><span class="main">${host(s.url)}<small class="cut">${s.tags?.length ? s.tags.join('、') : s.url}</small>${last?.state === 'failed' && last.host && host('https://' + last.host) === host(s.url) ? html`<small class="warn">上次读取失败，稍后重试。</small>` : ''}</span>${icon('go', 'go')}</button>`)}
    ${list.length ? '' : html`<div class="row"><span class="main sub">暂无订阅。可添加博客或网站的 RSS 地址。</span></div>`}`,
    {key: 'feeds', aside: html`${app.sheet && app.note(SOURCES).error ? '' : said(app, SOURCES)}${list.length < MOST ? text('添加订阅', 'feed', -1) : ''}`, note: list.length ? `每个订阅约每两小时更新一次${list.length >= MOST ? `，最多 ${MOST} 个` : ''}。` : ''});
}
/** Where the opened feed is now. Another device may have changed the list meanwhile, so its number in it says nothing. */
const place = (app, d) => (app.S.settings.sources || []).findIndex(s => same(s.url, d.was));
function feedSheet(app) {
  const d = app.ui.draft, busy = app.note(SOURCES).busy;
  const wrong = at => d.error && d.error.includes('标签') === (at === 'tags') ? html`<small class="bad-text" role="alert">${d.error}</small>` : '';
  return html`<form data-submit="feed-save" novalidate><h2>${d.was ? '编辑订阅' : '添加订阅'}</h2><p>输入网站的 RSS 地址，新文章会定期更新。</p>
    <label class="field"><span>地址</span><input class="input" name="url" type="url" inputmode="url" value="${d.url}" placeholder="https://" maxlength="800"${attr('aria-invalid', d.error && !d.error.includes('标签'), 'true')} autocomplete="off" spellcheck="false">${wrong('url')}</label>
    <label class="field"><span>标签</span><input class="input" name="tags" value="${d.tags}" placeholder="例如：动画，独立游戏（可选）" autocomplete="off">${wrong('tags')}</label>
    <div class="foot">${d.was ? html`<span class="said">${text('取消订阅', 'feed-drop', '', {cls: 'bad', disabled: busy})}</span>` : ''}<button type="button" class="btn" data-do="sheet-no">取消</button><button class="btn go"${attr('disabled', busy)}>${d.was ? '保存' : '添加'}</button></div></form>`;
}
async function keep(app, list) {
  const d = app.ui.draft;
  if (await app.save(SOURCES, list)) { if (app.ui.draft === d) app.close(); return; }
  const why = app.note(SOURCES).error || '';
  d.error = why.includes('公开源') ? '无法使用此地址。请输入公开网站的 https 地址。' : why || '无法保存。';
  app.notes.set(SOURCES, {error: d.error}); // The list says it when this sheet was closed meanwhile.
  app.draw();
}

export default {
  title: '兴趣',
  enter: app => read(app, 'browse-refresh'),
  tick: (app, beat) => { if (app.ui.feed?.refreshing || beat % 7 === 0) read(app); },
  view(app) {
    const S = app.S, feed = app.ui.feed, can = S.forge?.autonomy?.search, tools = S.controls.lookup === 'adaptive', s = S.settings;
    return {body: html`<div class="page">
      <section class="group" data-key="paper"><header><h2>最近浏览</h2>${feed?.refreshing ? html`<small><i class="spin"></i> 正在更新</small>` : feed?.updated ? html`<small>${clock(feed.updated, app.zone)} 更新</small>` : ''}</header>${paper(app)}</section>
      ${places(app)}
      ${feeds(app)}
      ${group('相关设置', html`${link('her/voice', '分享到群聊', s.share ? `每个群聊每天最多 ${s.shareDaily} 条` : '已关闭')}
        ${link('her/persona', '喜好', s.tastes?.length ? `${s.tastes.length} 条` : '未添加')}
        ${typeof can === 'boolean' ? link('skills/grants', '联网搜索', can && tools ? '已打开' : '已关闭') : ''}`)}
    </div>`};
  },
  actions: {
    read: app => read(app), refresh: app => read(app, 'browse-refresh'),
    more: (app, el) => { app.ui.open = [...(app.ui.open || []), el.dataset.arg]; app.draw(); },
    async place(app, el) {
      const u = app.ui, id = el.dataset.arg, enabled = el.checked, set = value => { u.feed = {...u.feed, channels: u.feed.channels.map(c => c.id === id ? {...c, enabled: value} : c)}; };
      set(enabled);
      const ok = await app.run('place-' + id, async () => { try { u.feed = await app.api('browse-toggle', {id, enabled}); } catch (e) { throw Error(plain(e.message)); } }, enabled ? '已打开' : '已关闭');
      if (!ok) { set(!enabled); app.draw(); }
    },
    feed: (app, el) => {
      const s = app.S.settings.sources?.[Number(el.dataset.arg)];
      app.notes.delete(SOURCES);
      const d = app.ui.draft = {was: s?.url, url: s?.url || '', tags: (s?.tags || []).join('，'), error: ''};
      app.open(() => feedSheet(app), {closed: () => { if (d.error && app.note(SOURCES).error) app.notes.delete(SOURCES); }});
    },
    'feed-save': (app, form) => {
      if (app.note(SOURCES).busy) return;
      const d = app.ui.draft, list = [...(app.S.settings.sources || [])], at = d.was ? place(app, d) : list.length, url = form.elements.url.value.trim(), tags = [...new Set(form.elements.tags.value.split(/[,，、\s]+/).filter(Boolean))];
      Object.assign(d, {url, tags: form.elements.tags.value, error: at < 0 ? GONE : feedTrouble(url, tags, list.filter((_, i) => i !== at).map(s => s.url))});
      if (d.error) return app.draw();
      list[at] = {url, tags};
      return keep(app, list);
    },
    'feed-drop': app => {
      if (app.note(SOURCES).busy) return;
      const at = place(app, app.ui.draft);
      if (at < 0) { app.ui.draft.error = GONE; return app.draw(); }
      return keep(app, app.S.settings.sources.filter((_, i) => i !== at));
    },
  },
};
