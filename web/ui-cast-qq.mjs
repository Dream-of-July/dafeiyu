// Her QQ account follows the character: the picture she has there, her nickname, and her name in every group.
import {html, attr} from './ui-dom.mjs';
import {button, said, text} from './ui-kit.mjs';
import {inUse, portrait} from './ui-sea.mjs';
import {SCENES} from './ui-scenes.mjs';
import {change, hold, isOn, noteOf, viewed} from './ui-cast.mjs';
import {choose, ready, square} from './ui-cast-file.mjs';

/** The picture for QQ: one of its own, the one that came with her, or her face on the colours of her place. */
function shown(c) {
  const own = c.pictures?.qq?.[''], shipped = !(c.uploaded?.her?.includes('') || c.uploaded?.face?.includes('')) && /^\/ui-(?:([a-z]+)-)?her\.webp$/.exec(portrait('her', '', c));
  return own ? {src: own, own} : shipped ? {src: `/ui-${shipped[1] ? shipped[1] + '-' : ''}qq.webp`} : {src: portrait('face', '', c), sky: SCENES[c.theme.scene].sky};
}
const active = app => app.cast?.characters.find(c => c.id === inUse(app.S).id);
const pause = ms => new Promise(done => setTimeout(done, ms));

/** picture: also change the picture there, to the one that came with her or to the given one; from: who she was until now. */
export async function toQQ(app, {picture = true, from, anyway} = {}) {
  const c = active(app), mine = app.qq = {phase: 'running', again: {picture, from}};
  app.draw();
  try {
    const body = {id: c.id, ...picture && {avatar: await square(picture.src ? picture : shown(c)), ...from && {from}, ...anyway && {anyway}}};
    if (app.qq !== mine) return;
    let now = await app.api('character-to-qq', body, {timeout: 30000});
    while (now.phase === 'running' && app.qq === mine) { await pause(1500); now = await app.api('character-qq-state'); }
    if (app.qq !== mine) return;
    Object.assign(mine, now);
    if (['done', 'unknown'].includes(now.avatar)) mine.again = {picture: false}; // Trying again is about the rest.
    if (picture) app.cast = await app.api('characters');
  } catch (e) { if (app.qq === mine) Object.assign(mine, {phase: 'done', error: e.message || '无法更新 QQ 资料。'}); }
  app.draw();
}

const AGAIN = ['重试', 'qq-again'];
function outcome({phase, avatar, nickname, cards = {}, error}) {
  if (phase === 'running') return ['正在更新 QQ 资料…'];
  if (avatar === 'kept') return ['无法保存 QQ 原来的头像，因此没有更换头像。', ['仍要更换', 'qq-anyway']];
  const those = want => [[avatar, '头像'], [nickname, '昵称']].filter(([how]) => how === want).map(([, name]) => name), left = those('failed'), unsure = those('unknown');
  if (cards.failed) left.push(`${cards.failed} 个群的群昵称`);
  if (unsure.length && !left.length) return [`QQ 没有确认${unsure.join('和')}是否已更新，请在 QQ 中查看。`];
  return left.length ? [`QQ 的${left.join('、')}未更新。`, AGAIN] : error ? [error, AGAIN] : ['QQ 资料已更新。'];
}
/** What became of the last change, next to the characters. */
export function news(app) {
  if (!app.qq || !isOn(app)) return '';
  const [words, again] = outcome(app.qq);
  return html`<p class="cast-note" role="status" data-key="qq-news">${words}${again ? text(...again) : ''}</p>`;
}
export function account(app) {
  const c = viewed(app), {src, sky, own} = shown(c), key = noteOf(app, 'qq');
  return html`<section class="group" data-key="qq"><header><h2>QQ 头像</h2>${said(app, key)}${button('更换', 'qq-pick', '', {busy: app.note(key).busy})}</header>
    <div class="block clear" data-lens><div class="row"><span class="qq-pic"${attr('data-scene', sky && c.theme.scene)}><img src="${src}" alt=""></span>
      <span class="main">${c.name}</span>${own ? text('移除', 'qq-drop') : ''}${isOn(app) ? button('同步到 QQ', 'qq-now', '', {busy: app.qq?.phase === 'running'}) : ''}</div>
      ${isOn(app) && app.cast?.before ? html`<div class="row"><span class="qq-pic"><img src="${app.cast.before}" alt=""></span><span class="main">原来的头像</span>${button('换回', 'qq-before', '', {busy: app.qq?.phase === 'running'})}</div>` : ''}</div></section>`;
}

const put = async (app, route, body, done) => { if (await change(app, noteOf(app, 'qq'), route, {id: viewed(app).id, kind: 'qq', state: '', ...body}, done, {timeout: 30000}) && isOn(app)) await toQQ(app); };
export const qqActions = {
  'qq-pick': app => { hold(app); choose(async file => {
    let data;
    if (await app.run(noteOf(app, 'qq'), async () => { data = await ready(file, 'qq'); return true; }, '')) await put(app, 'character-put-picture', {data}, '已保存');
  }); },
  'qq-drop': app => put(app, 'character-remove-picture', {}, '已移除'),
  'qq-now': app => toQQ(app),
  'qq-before': app => toQQ(app, {picture: {src: app.cast.before}}),
  'qq-anyway': app => toQQ(app, {...app.qq.again, anyway: true}),
  'qq-again': app => toQQ(app, app.qq.again),
};
