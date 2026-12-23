// Choosing the city whose clock she lives by. City names come from the browser, common ones from the list below.
import {html, attr, clock} from './ui-dom.mjs';
import {said, search} from './ui-kit.mjs';

const CITY = {'Asia/Shanghai': '上海', 'Asia/Hong_Kong': '香港', 'Asia/Taipei': '台北', 'Asia/Tokyo': '东京', 'Asia/Seoul': '首尔', 'Asia/Singapore': '新加坡',
  'Europe/London': '伦敦', 'Europe/Paris': '巴黎', 'Europe/Berlin': '柏林', 'America/New_York': '纽约', 'America/Los_Angeles': '洛杉矶', 'Australia/Sydney': '悉尼',
  'Asia/Macau': '澳门', 'Asia/Bangkok': '曼谷', 'Asia/Kuala_Lumpur': '吉隆坡', 'Asia/Jakarta': '雅加达', 'Asia/Manila': '马尼拉', 'Asia/Ho_Chi_Minh': '胡志明市', 'Asia/Saigon': '胡志明市',
  'Asia/Dubai': '迪拜', 'Asia/Kolkata': '新德里', 'Asia/Calcutta': '新德里', 'Europe/Rome': '罗马', 'Europe/Madrid': '马德里', 'Europe/Amsterdam': '阿姆斯特丹', 'Europe/Brussels': '布鲁塞尔',
  'Europe/Zurich': '苏黎世', 'Europe/Vienna': '维也纳', 'Europe/Stockholm': '斯德哥尔摩', 'Europe/Oslo': '奥斯陆', 'Europe/Copenhagen': '哥本哈根', 'Europe/Helsinki': '赫尔辛基', 'Europe/Prague': '布拉格',
  'Europe/Dublin': '都柏林', 'Europe/Athens': '雅典', 'Europe/Istanbul': '伊斯坦布尔', 'Africa/Cairo': '开罗', 'Pacific/Auckland': '奥克兰', UTC: '世界标准时间'};
const COMMON = Object.keys(CITY).slice(0, 12);
const PLAIN = ['Asia/Hong_Kong', 'Asia/Macau', 'Asia/Taipei', 'Asia/Singapore'];
// Countries with several clocks: the browser names their zones after a city only, so the country is looked up here.
const WIDE = ['US', 'CA', 'AU', 'BR', 'RU', 'MX', 'AR', 'CL', 'ES', 'PT', 'ID', 'KZ', 'UA', 'NZ', 'MN', 'MY'];
const names = new Map(), lands = new Map();

function landOf(zone) {
  if (!lands.size) {
    lands.set('', '');
    try {
      const say = new Intl.DisplayNames('zh-CN', {type: 'region'});
      for (const id of WIDE) { const l = new Intl.Locale('und-' + id); for (const z of l.getTimeZones?.() || l.timeZones || []) lands.set(z, say.of(id)); }
    } catch { /* older browsers show the city alone */ }
  }
  return lands.get(zone) || '';
}

/** {city, land} in Chinese. land is empty when it says nothing more than the city. */
export function place(zone) {
  if (!names.has(zone)) {
    let land = '';
    try { land = new Intl.DateTimeFormat('zh-CN', {timeZone: zone, timeZoneName: 'shortGeneric'}).formatToParts(new Date()).find(p => p.type === 'timeZoneName').value; } catch { /* a name this browser does not know */ }
    land = /[\u4e00-\u9fff]/.test(land) ? land.replace(/时间$/, '').replace(/特别行政区$/, '') : '';
    const city = CITY[zone] || land || zone.split('/').at(-1).replaceAll('_', ' ');
    names.set(zone, {city, land: PLAIN.includes(zone) ? '' : landOf(zone) || (land === city ? '' : land)});
  }
  return names.get(zone);
}

/** What her clock is called, as she says it herself: 北京时间, 伦敦时间. */
export function timeName(zone) {
  if (zone === 'Asia/Shanghai') return '北京时间';
  if (zone === 'UTC') return CITY.UTC;
  const {city} = place(zone);
  return city + (/[a-z]$/i.test(city) ? ' ' : '') + '时间';
}

/** Common cities first; a search looks through every name the server accepts. */
function matches(app) {
  const all = app.S.zones || [], q = (app.ui.city || '').trim().toLowerCase().replace(/\s+/g, ' ');
  if (!q) return [...new Set([app.zone, ...COMMON.filter(z => all.includes(z))])];
  let real;
  try { real = new Set([...Intl.supportedValuesOf('timeZone'), 'UTC']); } catch { real = new Set(all); }
  const hit = z => { const {city, land} = place(z); return `${city} ${land} ${z.replaceAll('_', ' ')}`.toLowerCase().includes(q); };
  const found = all.filter(z => (real.has(z) || CITY[z]) && hit(z));
  return (found.length ? found : all.filter(hit)).sort((a, b) => (b in CITY) - (a in CITY)).slice(0, 40);
}

export function zoneSheet(app) {
  const list = matches(app), busy = app.note('settings.timezone').busy;
  return html`<h2>时区</h2>${search('搜索城市或国家', 'city-find', app.ui.city || '')}
    <div class="cities">${list.map(zone => {
      const {city, land} = place(zone);
      return html`<button type="button" class="item" data-key="${zone}" data-do="city-pick" data-arg="${zone}"${attr('aria-current', zone === app.zone, 'true')}${attr('disabled', busy)}><span class="main"><b>${city}</b><small>${land ? land + '，' : ''}${zone}</small></span><time class="num">${clock(app.now, zone)}</time></button>`;
    })}${list.length ? '' : html`<div class="empty"><b>没有结果</b>请尝试其他城市名或英文名称。</div>`}</div>
    <div class="foot">${said(app, 'settings.timezone')}<button type="button" class="btn" data-do="sheet-no">关闭</button></div>`;
}

export const zoneActions = {
  city: app => { app.ui.city = ''; app.notes.delete('settings.timezone'); app.open(() => zoneSheet(app)); },
  'city-find': (app, el) => { app.ui.city = el.value; app.draw(); },
  'city-pick': async (app, el) => { const {sheet} = app; if (await app.save('settings.timezone', el.dataset.arg)) app.close(sheet); },
};
