// Makes a picture from someone's computer small enough for her page. Drawing it anew also leaves out where it was taken.
import {html, attr} from './ui-dom.mjs';
import {icon} from './ui-icons.mjs';
import {fold, said} from './ui-kit.mjs';
import {portrait} from './ui-sea.mjs';
import {change, noteOf, viewed} from './ui-cast.mjs';

const MOST = 2 * 1024 * 1024;

let asked;
/** Ask for a picture from this device. Safari on a phone forgets an input that is in no page while the photos are open, and then nothing happens. */
export function choose(then) {
  asked?.remove();
  const pick = asked = Object.assign(document.createElement('input'), {type: 'file', accept: 'image/*', hidden: true});
  pick.onchange = () => { pick.remove(); if (pick.files[0]) then(pick.files[0]); };
  document.body.append(pick);
  pick.click();
}
/** A square JPEG for QQ, which shows no transparency: the sky of her place comes behind her. */
export async function square({src, sky}, side = 640) {
  const picture = new Image(), canvas = Object.assign(document.createElement('canvas'), {width: side, height: side}), pen = canvas.getContext('2d'), back = pen.createLinearGradient(0, 0, 0, side);
  picture.src = src;
  try { await picture.decode(); } catch { throw new Error('无法载入头像。'); }
  (sky || ['#ffffff', '#ffffff']).forEach((tone, i) => back.addColorStop(i, tone));
  pen.fillStyle = back;
  pen.fillRect(0, 0, side, side);
  const scale = Math.max(side / picture.naturalWidth, side / picture.naturalHeight), [w, h] = [picture.naturalWidth * scale, picture.naturalHeight * scale];
  pen.drawImage(picture, (side - w) / 2, (side - h) / 2, w, h);
  return canvas.toDataURL('image/jpeg', .92).split(',')[1];
}

/** The file as Base64: WebP, or PNG from a browser that cannot write WebP. */
export async function ready(file, kind) {
  let picture;
  try { picture = await createImageBitmap(file); } catch { throw new Error('无法打开此图片。请换一张。'); }
  const side = Math.max(picture.width, picture.height);
  if (kind === 'qq' && Math.min(picture.width, picture.height) < 256) throw new Error('图片过小。请换一张。');
  for (let scale = Math.min(1, ({face: 384, qq: 640}[kind] || 1280) / side); scale * side >= Math.min(64, side); scale *= .8) {
    const canvas = Object.assign(document.createElement('canvas'), {width: Math.max(1, Math.round(picture.width * scale)), height: Math.max(1, Math.round(picture.height * scale))});
    canvas.getContext('2d').drawImage(picture, 0, 0, canvas.width, canvas.height);
    const out = await new Promise(done => canvas.toBlob(done, 'image/webp', .9));
    if (out && out.size <= MOST) return new Promise((done, fail) => { const r = new FileReader(); r.onload = () => done(r.result.split(',')[1]); r.onerror = () => fail(new Error('无法打开此图片。请换一张。')); r.readAsDataURL(out); });
  }
  throw new Error('图片过大。请换一张。');
}

const STATES = [['', '日常'], ['wake', '刚醒'], ['focus', '专注'], ['rest', '休息'], ['drowsy', '困了'], ['asleep', '睡着'], ['think', '思考'], ['laugh', '被逗乐'], ['gentle', '温柔'], ['pout', '不高兴'], ['angry', '生气'], ['blue', '低落'], ['hush', '暂停发言'], ['lost', '断开连接'], ['drained', '额度用完']];
export function pictures(app) {
  const c = viewed(app), kind = app.ui.kind || 'her', mine = c.uploaded?.[kind] || [];
  if (c.builtin) return '';
  return fold('图片', html`<div class="row"><span class="seg" role="radiogroup" aria-label="图片类型">${[['her', '立绘'], ['face', '头像']].map(([v, name]) => html`<label><input type="radio" name="kind" value="${v}" data-change="cast-kind"${attr('checked', v === kind)}><span>${name}</span></label>`)}</span></div>
    <div class="shots ${kind}">${STATES.map(([id, name]) => html`<div class="${mine.includes(id) ? 'own' : ''}" data-key="${kind}-${id || 'day'}"><button type="button" data-do="cast-shot" data-arg="${id}" aria-label="更换${name}"><img src="${portrait(kind, id, c)}" alt=""><span>${name}</span></button>${
      mine.includes(id) ? html`<button type="button" class="off" data-do="cast-unshot" data-arg="${id}" aria-label="移除${name}">${icon('close')}</button>` : ''}</div>`)}</div>
    <p class="sub">请使用透明背景的图片。</p>`, {key: 'pictures', aside: said(app, noteOf(app, 'pictures'))});
}
export const pictureActions = {
  'cast-kind': (app, el) => { app.ui.kind = el.value; app.draw(); },
  'cast-shot': (app, el) => {
    const state = el.dataset.arg, kind = app.ui.kind || 'her', {id} = viewed(app), key = noteOf(app, 'pictures');
    choose(file => app.run(key, async () => { app.cast = await app.api('character-put-picture', {id, kind, state, data: await ready(file, kind)}, {timeout: 30000}); await app.refresh(); }, '已保存'));
  },
  'cast-unshot': (app, el) => change(app, noteOf(app, 'pictures'), 'character-remove-picture', {id: viewed(app).id, kind: app.ui.kind || 'her', state: el.dataset.arg}, '已移除'),
};
