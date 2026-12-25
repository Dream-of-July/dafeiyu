// 手机: let a phone on the same Wi-Fi open this workbench, and see which ones may. On the phone itself, only how to leave.
import {html, attr, when} from './ui-dom.mjs';
import {icon} from './ui-icons.mjs';
import {button, group, row, said, text, waiting, empty} from './ui-kit.mjs';
import {lead} from './ui-settings-kit.mjs';

const DESKTOP_ONLY = '请在电脑版工作台添加密钥、登录 ChatGPT 或批准代码更改。';
const FIREWALL = '如果手机无法打开工作台，请在“Windows 安全中心 → 防火墙和网络保护 → 允许应用通过防火墙”中为 Python 勾选“专用”。需要管理员权限，更新后可能需要重新勾选。';

/** Rows of 0 and 1 as one path. White tile and quiet zone in every appearance: cameras need them. */
export function drawn(rows) {
  const n = rows.length + 8, d = rows.flatMap((r, y) => [...r.matchAll(/1+/g)].map(m => `M${m.index + 4} ${y + 4}h${m[0].length}v1h-${m[0].length}z`)).join('');
  return html`<svg class="qr" viewBox="0 0 ${n} ${n}" role="img" aria-label="配对二维码" shape-rendering="crispEdges"><path fill="#fff" d="M0 0h${n}v${n}H0z"/><path d="${d}"/></svg>`;
}
/** 剩余 4 分 05 秒 */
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
  off: p => ['', '手机访问已关闭', p.desktop === 'Docker' ? '打开后，同一局域网内的手机可扫码访问工作台。' : '打开后，连接同一 Wi-Fi 的手机扫码即可使用工作台。'],
  open: p => { const n = p.phones.filter(x => !x.stale).length; return ['ok', n ? `${n} 台手机已配对` : '等待手机配对', n ? html`在手机浏览器打开 <b class="copy">${p.address}</b>` : '将手机连接到同一 Wi-Fi，然后扫码配对。']; },
  away: () => ['warn', 'Wi-Fi 已更改，访问已暂停', '当前 Wi-Fi 与打开手机访问时不同。如果信任此网络，请重新打开。'],
  offline: p => p.desktop === 'Docker' ? ['warn', '局域网地址不可用', '请检查容器网络和手机访问端口。'] : ['warn', `这台 ${p.desktop || 'Mac'} 未连接 Wi-Fi`, '重新连接原来的 Wi-Fi 后，手机访问将自动恢复。'],
  public: () => ['warn', '当前 Wi-Fi 是公用网络', '请先在 Windows 设置中将此 Wi-Fi 设为专用网络，手机访问将自动恢复。如果 Windows 询问防火墙权限，请允许专用网络。'],
  unknown: () => ['warn', '无法识别当前 Wi-Fi', '稍后将自动重试。'],
  busy: () => ['warn', '暂时无法打开', '所需端口被其他程序占用，稍后将自动重试。'],
};

function code(app, p) {
  const c = p.pairing, left = c && c.expires - Date.now() / 1000, note = app.note('phone-pair');
  if (app.ui.joined && !c) return group('连接手机', html`<div class="row joined"><span class="main"><b>${icon('check')} ${app.ui.joined} 已连接</b><small>以后在该手机上打开同一地址即可，无需再次扫码。</small></span>${button('连接其他手机', 'phone-pair', '', {busy: note.busy})}</div>`, {key: 'pair'});
  if (!c || left <= 0) return group('连接手机', row(c ? '配对码已过期' : '新的手机', html`${said(app, 'phone-pair')}${button(c ? '更新配对码' : '显示配对码', 'phone-pair', '', {cls: 'go', busy: note.busy})}`, {sub: '配对码 5 分钟内有效，仅可使用一次。'}), {key: 'pair'});
  return group('连接手机', html`<div class="pairing">
    ${c.qr.length ? drawn(c.qr) : ''}
    <div><ol><li>${p.desktop === 'Docker' ? '将手机连接到与服务器相同的局域网' : `将手机连接到与这台 ${p.desktop || 'Mac'} 相同的 Wi-Fi`}</li>${c.qr.length ? html`<li>用手机相机扫描二维码，然后打开链接</li>` : html`<li>在手机浏览器打开 <b class="copy">${p.address}</b></li><li>输入以下配对码</li>`}</ol>
      ${c.qr.length && !c.codeDead ? html`<p class="sub">无法扫码时，请在手机浏览器打开 <b class="copy">${p.address}</b> 并输入：</p>` : ''}
      ${c.codeDead ? html`<p class="sub bad-text">连续 5 次输入错误，数字配对码已失效。${c.qr.length ? '二维码仍可使用。' : ''}</p>` : html`<output class="digits num" aria-label="配对码 ${[...c.code].join(' ')}">${c.code.slice(0, 3)} ${c.code.slice(3)}</output>`}
      <p class="sub">剩余 <span class="num">${remaining(left)}</span> ${text('更新配对码', 'phone-pair', '', {disabled: note.busy})}${said(app, 'phone-pair')}</p></div></div>`, {key: 'pair'});
}

function devices(app, p) {
  if (!p.phones.length) return '';
  return group('已配对的手机', p.phones.map(x => row(x.name, html`${said(app, 'phone-' + x.id)}${text('移除', 'phone-remove', x.id, {cls: 'bad', disabled: app.note('phone-' + x.id).busy})}`,
    {key: 'phone-' + x.id, sub: `${at(app, x.seen)}使用，${at(app, x.added)}配对${x.stale ? `。需要重新扫码：${p.desktop || 'Mac'} 的地址已更改或长时间未使用` : ''}`.trim()})), {key: 'phones'});
}

function here(app, p) {
  return html`${lead('ok', '此手机已连接', `${p.name}，${at(app, p.added)}配对。`, html`${button('断开', 'phone-leave', '', {busy: app.note('phone-leave').busy})}${said(app, 'phone-leave')}`)}
    ${group('', row(`${p.desktop || 'Mac'} 的地址`, html`<span class="value copy">${p.address}</span>`), {note: `${p.desktop === 'Docker' ? '容器运行时可在同一局域网内访问。' : `连接同一 Wi-Fi 且 ${p.desktop || 'Mac'} 未睡眠时可用。`}${DESKTOP_ONLY}`})}`;
}

function mac(app, p) {
  const [tone, head, line] = (HEADS[p.state] || HEADS.busy)(p), busy = app.note('phone-on').busy;
  const act = html`<label class="tap"><input class="switch" type="checkbox" role="switch" data-change="phone-on" aria-label="手机访问"${attr('checked', p.on)}${attr('disabled', busy)}></label>${said(app, 'phone-on')}`;
  return html`${lead(tone, head, line, act, p.state === 'away' ? html`<p class="again">${button('在此 Wi-Fi 下打开', 'phone-here', '', {cls: 'go', busy})}</p>` : '')}
    ${p.state === 'open' ? code(app, p) : ''}
    ${p.state === 'open' && p.reached === false ? html`<p class="quiet" data-key="wall">${FIREWALL}</p>` : ''}
    ${devices(app, p)}
    <p class="quiet" data-key="care">连接未加密，请仅在可信的局域网内打开。${p.desktop === 'Docker' ? '容器停止后，手机访问将中断。' : `更换 Wi-Fi 后将自动暂停，${p.desktop || 'Mac'} 睡眠时不可用。`}${DESKTOP_ONLY}</p>`;
}

export default {
  title: '手机',
  enter: app => { if (!app.S?.unavailable?.includes('手机访问')) quietly(app); },
  tick: (app, beat) => { if (beat % 2 === 0 && !app.ui.watching && !app.S?.unavailable?.includes('手机访问')) quietly(app); },
  view(app) {
    if (app.S.unavailable?.includes('手机访问')) {
      return {body: html`<div class="page phone"><p class="quiet">${app.S.platform} 暂不支持手机访问。</p></div>`};
    }
    const p = app.ui.phone;
    return {body: html`<div class="page phone">${p ? p.viewer === 'phone' ? here(app, p) : mac(app, p)
      : app.ui.failed ? group('', empty('无法获取手机访问状态', app.ui.failed, button('重试', 'phone-again'))) : waiting()}</div>`};
  },
  actions: {
    'phone-again': app => { app.ui.failed = ''; app.draw(); quietly(app); },
    async 'phone-on'(app, el) {
      const on = el.checked, n = app.ui.phone.phones.filter(x => !x.stale).length;
      if (!on && n && app.ui.phone.state === 'open' && !await app.confirm({title: '要关闭手机访问吗？', text: `${n} 台手机将立即无法使用工作台。重新打开后无需再次配对。`, yes: '关闭', bad: true})) { el.checked = true; return app.draw(); }
      return turn(app, on);
    },
    'phone-here': app => turn(app, true),
    'phone-pair': pair,
    async 'phone-remove'(app, el) {
      const id = el.dataset.arg, x = app.ui.phone.phones.find(p => p.id === id);
      if (x && await app.confirm({title: `要移除“${x.name}”吗？`, text: '该手机将立即无法使用工作台，再次使用需要重新扫码。', yes: '移除', bad: true})) app.run('phone-' + id, () => read(app, 'phone-remove', {id}), ' ');
    },
    async 'phone-leave'(app) {
      if (await app.confirm({title: '要断开此手机吗？', text: `再次使用需要在电脑版工作台重新配对。`, yes: '断开', bad: true})) app.run('phone-leave', async () => { await app.api('phone-leave'); location.replace('/pair'); });
    },
  },
};
