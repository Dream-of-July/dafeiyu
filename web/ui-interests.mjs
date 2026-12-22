// What she has been reading, where she looks, the feeds the owner added, and whether she may search by herself.
import {html, attr, clock} from './ui-dom.mjs';
import {icon} from './ui-icons.mjs';
import {button, empty, group, link, row, said, text, waiting} from './ui-kit.mjs';

const FEW = 4, MOST = 16, SOURCES = 'settings.sources';
const FAILED = ['failed', 'error'];
const SAYS = {idle: '还没去看', 正在读取: '正在看…', empty: '这次没有内容', unchanged: '没有新内容', failed: '这次没读到，过会儿再去', error: '这次没读到，过会儿再去', 仅公开笔记链接: '列表读不到，群友发来的笔记她能看'};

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

/** Why a feed address cannot be used, or ''. Same limits as the server. */
export function feedTrouble(url, tags, others) {
  if (!url) return '还没有填地址。';
  if (!/^https:\/\//i.test(url)) return '地址要以 https:// 开头。';
  if (/[?#]/.test(url)) return '地址里不能有 ? 或 #，去掉后面那段再试。';
  let u;
  try { u = new URL(url); } catch { return '这个地址打不开，检查一下有没有少字。'; }
  if (url.length > 800 || !/^https:\/\/[A-Za-z0-9.:%_~+/!$&()*=,@;-]+$/.test(url) || u.username || u.port || !/^([a-z0-9][a-z0-9-]{0,62}\.)+[a-z][a-z0-9-]{1,62}$/.test(u.hostname) || /\.(localhost|local|internal)$/.test(u.hostname)) return '这不像一个公开网站的地址。';
  if (others.some(o => { try { return new URL(o).href === u.href; } catch { return false; } })) return '这个地址已经加过了。';
  if (tags.length > 10) return `标签最多 10 个，现在有 ${tags.length} 个。`;
  return tags.some(t => t.length > 24) ? '每个标签最多 24 个字。' : '';
}

const plain = message => message.includes('授权') ? '她现在没有接好 QQ，接好以后再来看。' : message;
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
  if (!feed) return u.error ? empty('没读到她看过的东西', u.error, button('再试一次', 'read')) : waiting('正在看她读了什么…');
  const by = new Map();
  for (const item of feed.items || []) by.set(item.source || '别处', [...(by.get(item.source || '别处') || []), item]);
  if (!by.size) return feed.refreshing && feed.channels?.some(c => c.enabled) ? waiting('她正在外面看，过一会儿就有。')
    : empty('她还没有看到什么', feed.channels?.length ? '打开下面任意一个地方，她每小时会去看一次。' : '接上 QQ 以后，她每小时会出去看一次。');
  return html`<div class="card paper">${[...by].map(([source, items]) => {
    const all = u.open?.includes(source), rest = items.length - FEW;
    return html`<article data-key="paper-${source}"><h3>${source}</h3><ul>${(all ? items : items.slice(0, FEW)).map((item, i) => headline(item, !i))}</ul>${rest > 0 && !all ? text(`还有 ${rest} 条`, 'more', source) : ''}</article>`;
  })}</div>`;
}

function places(app) {
  const u = app.ui, list = u.feed?.channels || [];
  if (!list.length) return '';
  const failed = list.some(c => c.enabled && FAILED.includes(c.status)) && !u.feed.refreshing;
  return group('她去哪里看', list.map(c => {
    const words = !c.enabled ? '关着' : c.count ? `看到 ${c.count} 条` : SAYS[c.status] || (/^[\u4e00-\u9fff]{1,12}$/.test(c.status) ? c.status : '等着去看');
    return html`<label class="row" data-key="place-${c.id}"><span class="main">${c.name}<small class="${c.enabled && FAILED.includes(c.status) ? 'warn' : ''}">${words}</small></span>${said(app, 'place-' + c.id)}<input class="switch" type="checkbox" role="switch" data-change="place" data-arg="${c.id}" aria-label="${c.name}"${attr('checked', c.enabled)}></label>`;
  }), {key: 'places', aside: failed ? text('没读到的再试一次', 'refresh') : '', note: '关掉一个，从那里看到的都会清掉，她正要说的那句也会作废。再打开就重新去看。'});
}

const host = url => { try { return new URL(url).hostname.replace(/^www\./, ''); } catch { return url; } };
function feeds(app) {
  const list = app.S.settings.sources || [], last = app.S.feed;
  return group('你给她加的订阅', html`${list.map((s, i) => html`<button type="button" class="row" data-key="feed-${s.url}" data-do="feed" data-arg="${i}"><span class="main">${host(s.url)}<small class="cut">${s.tags?.length ? s.tags.join('、') : s.url}</small>${last?.state === 'failed' && last.host && host('https://' + last.host) === host(s.url) ? html`<small class="warn">上次没读到，晚点再去。</small>` : ''}</span>${icon('go', 'go')}</button>`)}
    ${list.length ? '' : html`<div class="row"><span class="main sub">还没有。有喜欢的博客或网站，可以把它的订阅地址给她。</span></div>`}`,
    {key: 'feeds', aside: html`${app.note(SOURCES).error ? '' : said(app, SOURCES)}${list.length < MOST ? text('加一个', 'feed', -1) : ''}`, note: list.length ? `每两小时轮着看一个${list.length >= MOST ? `，最多 ${MOST} 个` : ''}。` : ''});
}
function feedSheet(app) {
  const d = app.ui.draft, busy = app.note(SOURCES).busy;
  const wrong = at => d.error && d.error.includes('标签') === (at === 'tags') ? html`<small class="bad-text" role="alert">${d.error}</small>` : '';
  return html`<form data-submit="feed-save" novalidate><h2>${d.at < 0 ? '加一个订阅' : '改这个订阅'}</h2><p>网站的订阅地址，她会定时去看有没有新文章。</p>
    <label class="field"><span>地址</span><input class="input" name="url" type="url" inputmode="url" value="${d.url}" placeholder="https://" maxlength="800"${attr('aria-invalid', d.error && !d.error.includes('标签'), 'true')} autocomplete="off" spellcheck="false">${wrong('url')}</label>
    <label class="field"><span>和什么有关</span><input class="input" name="tags" value="${d.tags}" placeholder="比如：动画，独立游戏。可以不填" autocomplete="off">${wrong('tags')}</label>
    <div class="foot">${d.at >= 0 ? html`<span class="said">${text('不再订阅', 'feed-drop', '', {cls: 'bad'})}</span>` : ''}<button type="button" class="btn" data-do="sheet-no">取消</button><button class="btn go"${attr('disabled', busy)}>${d.at < 0 ? '加上' : '保存'}</button></div></form>`;
}
async function keep(app, list) {
  if (await app.save(SOURCES, list)) return app.close();
  const why = app.note(SOURCES).error || '';
  app.ui.draft.error = why.includes('公开源') ? '她用不了这个地址。要公开网站的 https 地址。' : why || '没有保存成功。';
  app.draw();
}

export default {
  title: '兴趣',
  enter: app => read(app, 'browse-refresh'),
  tick: (app, beat) => { if (app.ui.feed?.refreshing || beat % 7 === 0) read(app); },
  view(app) {
    const S = app.S, feed = app.ui.feed, can = S.forge?.autonomy?.search, tools = S.controls.lookup === 'adaptive', s = S.settings;
    return {body: html`<div class="page">
      <section class="group" data-key="paper"><header><h2>她最近看到的</h2>${feed?.refreshing ? html`<small><i class="spin"></i> 正在看新的</small>` : feed?.updated ? html`<small>${clock(feed.updated, app.zone)} 看过</small>` : ''}</header>${paper(app)}</section>
      ${places(app)}
      ${feeds(app)}
      ${group('看完以后', html`${link('her/voice', '分享到群里', s.share ? `每个群一天最多 ${s.shareDaily} 条` : '关着')}
        ${link('her/persona', '她喜欢和讨厌什么', s.tastes?.length ? `${s.tastes.length} 条` : '还没写')}
        ${typeof can === 'boolean' ? link('skills/grants', '上网查资料', can && tools ? '开着' : '关着') : ''}`)}
    </div>`};
  },
  actions: {
    read: app => read(app), refresh: app => read(app, 'browse-refresh'),
    more: (app, el) => { app.ui.open = [...(app.ui.open || []), el.dataset.arg]; app.draw(); },
    async place(app, el) {
      const u = app.ui, id = el.dataset.arg, enabled = el.checked, set = value => { u.feed = {...u.feed, channels: u.feed.channels.map(c => c.id === id ? {...c, enabled: value} : c)}; };
      set(enabled);
      const ok = await app.run('place-' + id, async () => { try { u.feed = await app.api('browse-toggle', {id, enabled}); } catch (e) { throw Error(plain(e.message)); } }, enabled ? '已打开' : '已关掉');
      if (!ok) { set(!enabled); app.draw(); }
    },
    feed: (app, el) => {
      const at = Number(el.dataset.arg), s = app.S.settings.sources[at];
      app.notes.delete(SOURCES);
      app.ui.draft = {at, url: s?.url || '', tags: (s?.tags || []).join('，'), error: ''};
      app.open(() => feedSheet(app), {closed: () => { if (app.note(SOURCES).error) app.notes.delete(SOURCES); }});
    },
    'feed-save': (app, form) => {
      const d = app.ui.draft, list = [...(app.S.settings.sources || [])], url = form.elements.url.value.trim(), tags = [...new Set(form.elements.tags.value.split(/[,，、\s]+/).filter(Boolean))];
      Object.assign(d, {url, tags: form.elements.tags.value, error: feedTrouble(url, tags, list.filter((_, i) => i !== d.at).map(s => s.url))});
      if (d.error) return app.draw();
      if (d.at < 0) list.push({url, tags}); else list[d.at] = {url, tags};
      return keep(app, list);
    },
    'feed-drop': app => keep(app, app.S.settings.sources.filter((_, i) => i !== app.ui.draft.at)),
  },
};
