// 手机: let a phone on the same Wi-Fi open this workbench, and see which ones may. On the phone itself, only how to leave.
import {html, attr, when} from './ui-dom.mjs';
import {icon} from './ui-icons.mjs';
import {button, group, row, said, text, waiting, empty} from './ui-kit.mjs';
import {lead} from './ui-settings-kit.mjs';

const MAC_ONLY = '填密钥、登录 ChatGPT、同意她改自己的代码，这几样只能在 Mac 上做。';

/** Rows of 0 and 1 as one path. White tile and quiet zone in every appearance: cameras need them. */
export function drawn(rows) {
  const n = rows.length + 8, d = rows.flatMap((r, y) => [...r.matchAll(/1+/g)].map(m => `M${m.index + 4} ${y + 4}h${m[0].length}v1h-${m[0].length}z`)).join('');
  return html`<svg class="qr" viewBox="0 0 ${n} ${n}" role="img" aria-label="配对用的二维码" shape-rendering="crispEdges"><path fill="#fff" d="M0 0h${n}v${n}H0z"/><path d="${d}"/></svg>`;
}
/** 还有 4 分 05 秒 */
export function remaining(seconds) {
  const s = Math.max(0, Math.ceil(seconds)), m = Math.floor(s / 60);
  return m ? `${m} 分 ${String(s % 60).padStart(2, '0')} 秒` : `${s} 秒`;
}

/** 刚刚, or 19:49 with room before the word that follows */
const at = (app, ts) => { const t = when(ts, app.now, app.zone); return /\d$/.test(t) ? ` ${t} ` : t; };

/** Ask again; keep what is shown when the answer does not come. */
async function read(app, route = 'phone-state', body = {}) {
  const ui = app.ui, before = ui.phone, out = await app.api(route, body);
  if (ui !== app.ui) return;
  if (before?.pairing && !out.pairing && out.phones?.length > before.phones.length) ui.joined = out.phones[0].name;
  if (out.phones?.length < before?.phones?.length) { ui.joined = ''; app.notes.delete('phone-pair'); }
  ui.phone = out;
  ui.clock = Date.now() / 1000;
  ui.failed = '';
  app.draw();
  if (out.pairing) watch(app);
}
const quietly = (app, ui = app.ui) => read(app).catch(e => { if (ui === app.ui && !ui.phone) { ui.failed = e.message; app.draw(); } });

/** While a code is on screen, count down every second and look every other one whether a phone came in. */
function watch(app) {
  const ui = app.ui;
  if (ui.watching) return;
  ui.watching = true;
  let n = 0;
  const step = () => {
    if (ui !== app.ui) return;
    if (!ui.phone?.pairing) { ui.watching = false; return; }
    app.draw();
    if (++n % 2 === 0 && !document.hidden) quietly(app);
    setTimeout(step, 1000);
  };
  step();
}
const pair = app => { app.ui.joined = ''; return app.run('phone-pair', async () => { await read(app, 'phone-pair'); }, ' '); };
const turn = (app, on) => app.run('phone-on', async () => {
  await read(app, 'phone-switch', {on});
  if (on && app.ui.phone?.state === 'open' && !app.ui.phone.phones.some(p => !p.stale)) await pair(app);
}, ' ');

const HEADS = {
  off: () => ['', '手机访问关着', '打开以后，同一个 WiFi 下的手机扫一下码，就能用这个工作台。'],
  open: p => { const n = p.phones.filter(x => !x.stale).length; return ['ok', n ? `${n} 台手机可以用` : '等手机来连', n ? html`在手机浏览器打开 <b class="copy">${p.address}</b>` : '手机连上同一个 WiFi，扫码配对一次就能用。']; },
  away: () => ['warn', '换了 WiFi，先关上了', '这台 Mac 现在连的不是上次打开时的 WiFi。这里也信得过，就再打开。'],
  offline: () => ['warn', '这台 Mac 没连上 WiFi', '连回原来的 WiFi 以后，手机会自己恢复。'],
  busy: () => ['warn', '暂时没能打开', '要用的端口正被别的程序占着，过一会儿会自己再试。'],
};

function code(app, p) {
  const c = p.pairing, left = c && c.expires - Date.now() / 1000, note = app.note('phone-pair');
  if (app.ui.joined && !c) return group('连一台手机', html`<div class="row joined"><span class="main"><b>${icon('check')} ${app.ui.joined} 连上了</b><small>以后在那台手机上打开同一个地址就行，不用再扫。</small></span>${button('再连一台', 'phone-pair', '', {busy: note.busy})}</div>`, {key: 'pair'});
  if (!c || left <= 0) return group('连一台手机', row(c ? '这个码过期了' : '新的手机', html`${said(app, 'phone-pair')}${button(c ? '换一个码' : '显示配对码', 'phone-pair', '', {cls: 'go', busy: note.busy})}`, {sub: '每个码 5 分钟内有效，只能用一次。'}), {key: 'pair'});
  return group('连一台手机', html`<div class="pairing">
    ${c.qr.length ? drawn(c.qr) : ''}
    <div><ol><li>手机连上和这台 Mac 同一个 WiFi</li>${c.qr.length ? html`<li>用手机相机扫这个码，点开跳出来的网址</li>` : html`<li>在手机浏览器打开 <b class="copy">${p.address}</b></li><li>输入下面的配对码</li>`}</ol>
      ${c.qr.length && !c.codeDead ? html`<p class="sub">扫不了就在浏览器打开 <b class="copy">${p.address}</b>，输入：</p>` : ''}
      ${c.codeDead ? html`<p class="sub bad-text">有人连着输错了 5 次，这个数字码作废了。${c.qr.length ? '二维码还能用。' : ''}</p>` : html`<output class="digits num" aria-label="配对码 ${[...c.code].join(' ')}">${c.code.slice(0, 3)} ${c.code.slice(3)}</output>`}
      <p class="sub">还有 <span class="num">${remaining(left)}</span> ${text('换一个码', 'phone-pair', '', {disabled: note.busy})}${said(app, 'phone-pair')}</p></div></div>`, {key: 'pair'});
}

function devices(app, p) {
  if (!p.phones.length) return '';
  return group('连过的手机', p.phones.map(x => row(x.name, html`${said(app, 'phone-' + x.id)}${text('移除', 'phone-remove', x.id, {cls: 'bad', disabled: app.note('phone-' + x.id).busy})}`,
    {key: 'phone-' + x.id, sub: `${at(app, x.seen)}用过，${at(app, x.added)}配对${x.stale ? '。要重新扫码：Mac 的地址变了，或者太久没用' : ''}`.trim()})), {key: 'phones'});
}

function here(app, p) {
  return html`${lead('ok', '这台手机连着', `${p.name}，${at(app, p.added)}配对的。`, html`${button('断开', 'phone-leave', '', {busy: app.note('phone-leave').busy})}${said(app, 'phone-leave')}`)}
    ${group('', row('Mac 的地址', html`<span class="value copy">${p.address}</span>`), {note: `连着同一个 WiFi、Mac 醒着的时候打得开。${MAC_ONLY}`})}`;
}

function mac(app, p) {
  const [tone, head, line] = (HEADS[p.state] || HEADS.busy)(p), busy = app.note('phone-on').busy;
  const act = html`<label class="tap"><input class="switch" type="checkbox" role="switch" data-change="phone-on" aria-label="让手机访问"${attr('checked', p.on)}${attr('disabled', busy)}></label>${said(app, 'phone-on')}`;
  return html`${lead(tone, head, line, act, p.state === 'away' ? html`<p class="again">${button('在这个 WiFi 打开', 'phone-here', '', {cls: 'go', busy})}</p>` : '')}
    ${p.state === 'open' ? code(app, p) : ''}
    ${devices(app, p)}
    <p class="quiet" data-key="care">只在家里这类信得过的 WiFi 打开：同一个 WiFi 里的连接没有加密。换了 WiFi 会自己关上，Mac 睡着的时候手机也连不上。${MAC_ONLY}</p>`;
}

export default {
  title: '手机',
  enter: app => quietly(app),
  tick: (app, beat) => { if (beat % 2 === 0 && !app.ui.watching) quietly(app); },
  view(app) {
    const p = app.ui.phone;
    return {body: html`<div class="page phone">${p ? p.viewer === 'phone' ? here(app, p) : mac(app, p)
      : app.ui.failed ? group('', empty('没读到手机访问的状态', app.ui.failed, button('再试一次', 'phone-again'))) : waiting()}</div>`};
  },
  actions: {
    'phone-again': app => { app.ui.failed = ''; app.draw(); quietly(app); },
    async 'phone-on'(app, el) {
      const on = el.checked, n = app.ui.phone.phones.filter(x => !x.stale).length;
      if (!on && n && app.ui.phone.state === 'open' && !await app.confirm({title: '关掉手机访问？', text: `${n} 台手机马上就打不开工作台了。以后再打开，它们不用重新配对。`, yes: '关掉', bad: true})) { el.checked = true; return app.draw(); }
      return turn(app, on);
    },
    'phone-here': app => turn(app, true),
    'phone-pair': pair,
    async 'phone-remove'(app, el) {
      const id = el.dataset.arg, x = app.ui.phone.phones.find(p => p.id === id);
      if (x && await app.confirm({title: `移除这台 ${x.name}？`, text: '它马上就打不开工作台了，要用得重新扫码。', yes: '移除', bad: true})) app.run('phone-' + id, () => read(app, 'phone-remove', {id}), ' ');
    },
    async 'phone-leave'(app) {
      if (await app.confirm({title: '断开这台手机？', text: '再用要到 Mac 上重新配对。', yes: '断开', bad: true})) app.run('phone-leave', async () => { await app.api('phone-leave'); location.replace('/pair'); });
    },
  },
};
