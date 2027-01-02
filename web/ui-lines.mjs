// 模型线路: the left line answers first, the right one stands by. Drag a card across, or press the button between them.
import {html, attr} from './ui-dom.mjs';
import {button, choose, fold, group, said} from './ui-kit.mjs';
import {flip} from './ui-settings-kit.mjs';
import {icon} from './ui-icons.mjs';
import {COOLDOWNS, paid, paidLeads} from './ui-model-facts.mjs';
import {change} from './ui-connection.mjs';

/** The saved order and whether the second line may step in, as the settings that mean it. */
const stored = (first, backup) => ({route: backup ? 'auto' : first ? 'api' : 'subscription', paidFirst: first});

function card(app, id, now, second) {
  const S = app.S, c = S.controls, p = paid(S), m = S.modelLink, off = second && c.route !== 'auto';
  const state = now.on === id ? '使用中' : off ? '' : id === 'paid' ? (!p.ready ? '未添加密钥' : m?.paidIssue ? '暂时不可用' : '')
    : !m?.available ? '无法连接' : m.status === 'pending' ? '等待登录' : m.status ? '需要重新登录' : !m.authorized ? '未登录' : m.subscription === false ? '暂时不可用' : '';
  const place = off ? '未使用' : second ? '备用' : '首选';
  return html`<div class="stop${now.on === id ? ' on' : ''}${off ? ' off' : ''}" data-key="line-${id}"><small>${place}${state && '，' + state}</small><b class="cut">${id === 'paid' ? p.name : 'ChatGPT 订阅'}</b><span class="cut">${id === 'paid' ? p.model : c.channelModel}</span></div>`;
}

export function lines(app, now) {
  const c = app.S.controls, note = app.note('controls.route'), order = paidLeads(c) ? ['paid', 'plan'] : ['plan', 'paid'];
  return html`<div class="lines" role="group" aria-label="线路顺序">${card(app, order[0], now, false)}
    <button type="button" class="swap${c.route === 'auto' ? ' live' : ''}" data-do="swap" aria-label="交换首选和备用线路" title="交换"${attr('disabled', note.busy)}>${icon('swap')}</button>
    ${card(app, order[1], now, true)}</div>${note.error || note.wait ? said(app, 'controls.route') : ''}`;
}

export function rules(app) {
  const c = app.S.controls, p = paid(app.S), first = paidLeads(c), auto = c.route === 'auto', spare = first ? 'ChatGPT 订阅' : p.name;
  return group('备用', html`${flip(app, 'controls.backup', '首选不可用时使用备用', auto, 'backup', {sub: !auto ? '已关闭。首选不可用时停止回复。' : first ? '' : '备用线路按用量计费。'})}
    ${auto ? fold('切换方式', html`${flip(app, 'controls.retry', '出错时立即切换', c.retry, 'retry', {sub: c.retry ? `当前回复将由 ${spare} 重新生成。` : '当前回复将取消，从下一次回复开始切换。'})}
      ${choose(app, 'controls.cooldown', '重试首选的间隔', COOLDOWNS, {kind: 'number'})}`, {key: 'when'}) : ''}`, {note: '更改线路时，正在生成的回复将取消。'});
}

async function save(app, key, first, backup, title, yes) {
  if ((first || backup) && !paid(app.S).ready) { app.notes.set(key, {error: '请先添加付费接口的密钥。'}); return app.draw(); }
  return change(app, key, title, stored(first, backup), yes);
}
const swap = app => {
  const c = app.S.controls, first = !paidLeads(c), name = first ? paid(app.S).name : 'ChatGPT 订阅';
  return save(app, 'controls.route', first, c.route === 'auto', c.route === 'auto' ? `要优先使用 ${name} 吗？` : `要仅使用 ${name} 吗？`);
};

export const lineActions = {
  swap,
  backup(app, el) {
    const first = paidLeads(app.S.controls), spare = first ? 'ChatGPT 订阅' : paid(app.S).name;
    return save(app, 'controls.backup', first, el.checked, el.checked ? `要把 ${spare} 设为备用吗？` : '要关闭备用线路吗？', el.checked ? '打开' : '关闭');
  },
};

/** Follow the finger. Animations, not styles, move the cards: a redraw in the middle of a drag must not put them back. */
export function draggable(app, root) {
  const box = root?.querySelector('.lines');
  if (!box) return;
  box.onpointerdown = down => {
    const held = down.target.closest('.stop');
    if (!held || down.button || app.note('controls.route').busy) return;
    const other = [...box.querySelectorAll('.stop')].find(x => x !== held);
    const way = Math.sign(other.offsetLeft - held.offsetLeft), far = Math.abs(other.offsetLeft - held.offsetLeft), calm = matchMedia('(prefers-reduced-motion: reduce)').matches;
    let moved = 0, started = false, crossed = false;
    const place = (el, x, time = 0) => {
      const from = getComputedStyle(el).translate;
      el.getAnimations().filter(a => a.id === 'line').forEach(a => a.cancel());
      return el.animate({translate: [from === 'none' ? '0px' : from, `${x}px`]}, {id: 'line', duration: calm ? 0 : time, easing: 'cubic-bezier(.2, .8, .2, 1)', fill: 'forwards'});
    };
    const move = e => {
      if (e.pointerId !== down.pointerId) return;
      const dx = (e.clientX - down.clientX) * way;
      if (!started) {
        if (Math.abs(dx) < 6) return;
        started = true; held.setPointerCapture(down.pointerId); held.classList.add('held');
      }
      moved = Math.max(0, Math.min(far, dx));
      place(held, moved * way);
      if (moved > far / 2 !== crossed) { crossed = !crossed; place(other, crossed ? -far * way : 0, 220); }
    };
    const clear = () => [held, other].forEach(el => { el.getAnimations().filter(a => a.id === 'line').forEach(a => a.cancel()); el.classList.remove('held'); });
    const back = () => Promise.all([place(held, 0, 220).finished, place(other, 0, 220).finished]).then(clear, () => {});
    const end = async e => {
      if (e.pointerId !== down.pointerId) return;
      box.ownerDocument.removeEventListener('pointermove', move);
      for (const type of ['pointerup', 'pointercancel']) box.ownerDocument.removeEventListener(type, end);
      if (!started) return;
      if (e.type === 'pointercancel' || !crossed) return back();
      place(held, far * way, 160);
      if (await swap(app)) clear(); else back();
    };
    box.ownerDocument.addEventListener('pointermove', move);
    for (const type of ['pointerup', 'pointercancel']) box.ownerDocument.addEventListener(type, end);
  };
}
