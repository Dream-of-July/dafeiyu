// Official releases: is there a newer one, what is in it, and one button that fetches, installs and restarts.
import {html, attr} from './ui-dom.mjs';
import {button, fold, group, row, said, text} from './ui-kit.mjs';

const BUSY = ['downloading', 'checking', 'installing'], LONG = 6 * 60000;
const size = n => n ? `${Math.max(1, Math.round(n / 1e6))} MB` : '';
/** 1.5.0 is spoken as 1.5, and 1.5.0-beta.1 as its first beta. */
export const short = v => String(v || '').replace(/^(\d+\.\d+)\.0(?=$|-)/, '$1').replace('-beta.', ' Beta ');
export const fresh = app => app.news?.available ? app.news : null;
export const updating = app => BUSY.includes(app.fetching?.phase) || app.fetching?.phase === 'lost';
const watching = app => updating(app) || app.fetching?.probation;

/** The service asks GitHub at most twice a day, however often the page does. */
export async function lookForUpdate(app, force = false) {
  if (app.newsRead && !force) return;
  app.newsRead = true;
  try { app.news = await app.api('update-check', force ? {force: true} : {}); } catch (e) { if (force) throw e; }
  app.draw();
}
/** Follow one that is under way, also after the page was opened again. */
export async function followUpdate(app) {
  if (app.following) return;
  app.following = true;
  let until = Date.now() + LONG;
  let last = app.fetching;
  try {
    do {
      const asked = app.fetching;
      if (asked !== last && asked?.phase === 'downloading') {
        last = asked;
        until = Date.now() + LONG;
      }
      try {
        const next = await app.api('update-state');
        if (app.fetching !== asked) continue;
        app.fetching = next;
        const changed = last && (app.fetching.phase !== last.phase || app.fetching.version !== last.version);
        const refresh = changed && (app.fetching.phase === 'done' || app.fetching.phase === 'failed' && last.probation);
        last = app.fetching;
        if (refresh) {
          app.draw();
          await lookForUpdate(app, true).catch(() => {});
        }
      } catch (e) {
        if (app.fetching !== asked) continue;
        if (e.status && (e.status < 500 || !watching(app))) break;
        app.fetching = {...app.fetching, phase: 'lost'};
      }
      app.draw();
      if (watching(app)) {
        const slow = Date.now() >= until || app.fetching.probation && !updating(app);
        await new Promise(done => setTimeout(done, slow ? 10000 : 1000));
      }
    } while (watching(app) && (app.fetching?.phase !== 'lost' || Date.now() < until || last?.phase === 'installing' || last?.probation));
  } finally { app.following = false; app.draw(); }
}

/** GitHub's notes as plain lines. Nothing in them becomes markup. */
export const lines = notes => String(notes || '').replace(/\r/g, '').split('\n').filter(l => !/^\s*(<|!\[|\|)/.test(l)).map(l => ({head: /^#+\s/.test(l), item: /^\s*[-*]\s/.test(l), text: l.replace(/^#+\s+|^\s*[-*]\s+/, '').replace(/!?\[([^\]]*)\]\([^)]*\)/g, '$1').replace(/[*`]/g, '').trim()})).filter(l => l.text);
const notes = n => lines(n.notes).map(l => l.head ? html`<h3>${l.text}</h3>` : html`<p class="${l.item ? 'item' : ''}">${l.text}</p>`);
const page = n => n?.url ? html`<a class="text" href="${n.url}" target="_blank" rel="noopener">在 GitHub 上查看</a>` : '';
const HOW = {Windows: '请下载新的 Windows 安装包，然后双击其中的 Upgrade-Dafeiyu.cmd。', Docker: '先备份数据，再在装有 Docker 的电脑上运行下面的命令。'};

function progress(app) {
  const f = app.fetching, part = f.phase === 'downloading' && f.total ? Math.min(1, f.received / f.total) : f.phase === 'downloading' ? 0 : 1, percent = Math.round(part * 100);
  const line = {downloading: `正在下载，${percent}%`, checking: '正在检查', installing: '正在安装，约 1 分钟内无法回复', lost: '正在重新启动，完成后自动重新连接'}[f.phase];
  return html`<div class="row col" data-key="progress"><span class="main">正在更新到 ${short(f.version)}<small role="status">${line}</small></span><div class="bar-track" role="progressbar" aria-label="更新进度" aria-valuemin="0" aria-valuemax="100"${attr('aria-valuenow', true, String(percent))}><i style="width:${percent}%"></i></div></div>`;
}
/** Small versions come out first for whoever asks for them. Only where this copy can install them itself. */
const early = app => !app.news?.channels || typeof app.S.controls?.beta !== 'boolean' ? '' : html`<label class="row" data-key="beta"><span class="main">接收测试版<small>更早用上新功能，可能不稳定。</small></span>${said(app, 'controls.beta')}<input class="switch" type="checkbox" role="switch" data-change="beta" aria-label="接收测试版"${attr('checked', app.S.controls.beta)}></label>`;

export function updateGroup(app) {
  const n = app.news, f = app.fetching, S = app.S, now = short(n?.current || S.version);
  if (updating(app)) return group('软件更新', progress(app), {key: 'update'});
  const again = html`${said(app, 'update-check')}${text('检查更新', 'update-check', '', {disabled: app.note('update-check').busy})}`;
  // An old failure says nothing about another version. Without an answer from GitHub, the last attempt is all there is.
  const failed = f?.phase === 'failed' && (n?.available ? f.version === n.version : !n || n.error);
  const failure = failed ? html`<span class="bad-text">${f.reason || '更新失败。'}</span>` : '';
  if (f?.phase === 'done' && (!n?.available || n.version === f.version)) return group('软件更新', html`${row(`大肥鱼 ${short(f.version)}`, '', {sub: '更新已完成。', key: 'now'})}${early(app)}`, {key: 'update', aside: again});
  if (!n?.available) return group('软件更新', html`${row(`大肥鱼 ${now}`, '', {sub: failure || (n?.error ? n.error : n ? '已是最新版本。' : ''), key: 'now'})}${early(app)}`, {key: 'update', aside: again});
  return group('软件更新', html`${row(`大肥鱼 ${short(n.version)}`, html`${said(app, 'update-start')}${n.installable === false ? page(n) : button(failed ? '重试' : '更新', 'update-start', n.version, {cls: 'go', busy: app.note('update-start').busy, disabled: S.restart?.probation?.running})}`,
    {sub: failure || [n.beta && !n.version.includes('-beta') ? '测试版' : '', `当前版本 ${now}`, n.installable === false ? '' : size(n.size)].filter(Boolean).join('，'), key: 'new'})}
    ${n.installable === false ? html`<div class="row"><span class="main"><small>${HOW[S.platform] || '请从 GitHub 下载新版本，然后双击其中的 Install.command。'}</small>${n.command ? html`<code class="copy">${n.command}</code>` : ''}</span></div>` : ''}
    ${n.notes ? fold('更新内容', html`<div class="notes">${notes(n)}</div>${n.installable === false ? '' : page(n)}`, {key: 'notes'}) : ''}${early(app)}`, {key: 'update', aside: again});
}

export const updateActions = {
  async beta(app, el) { if (await app.save('controls.beta', el.checked)) return lookForUpdate(app, true).catch(() => {}); },
  'update-check': app => app.run('update-check', async () => { await lookForUpdate(app, true); if (app.news?.error) throw Error(app.news.error); }),
  async 'update-start'(app, el) {
    const n = app.news, version = el.dataset.arg;
    if (!await app.confirm({title: `要更新到 ${short(version)} 吗？`, yes: '更新', text: `${n.modified ? '她自己改过的代码将被官方版本替换。' : ''}安装时约 1 分钟内无法回复，正在生成的回复将取消。如果新版本无法启动，将自动恢复当前版本。`})) return;
    if (await app.run('update-start', async () => {
      const result = await app.api('update-start', {version});
      if (result?.phase === 'failed') throw Error(result.reason || '更新失败。');
      return result;
    })) { app.fetching = {phase: 'downloading', version, received: 0, total: n.size}; followUpdate(app); }
  },
};
