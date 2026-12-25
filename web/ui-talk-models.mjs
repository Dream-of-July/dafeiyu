// Which model answers in a conversation about what she can do.
import {html, attr} from './ui-dom.mjs';

export const same = (a, b) => JSON.stringify(a) === JSON.stringify(b);

/** A service can offer dozens of models. Shown are the newest of each family, and always the one in use. */
export function newest(all, now) {
  const age = name => (name.replace(/-20\d\d-?\d\d-?\d\d$/, '').match(/\d+/g) || []).slice(0, 2).map(Number), top = {}, best = {};
  const later = (a, b) => (a[0] || 0) - (b[0] || 0) || (a[1] || 0) - (b[1] || 0), from = l => [l.line.route, l.line.profile || ''].join();
  const plain = all.filter(l => l.line && !/-20\d\d-?\d\d-?\d\d$/.test(l.line.model));
  for (const l of plain) {
    const v = age(l.line.model), kind = from(l) + l.line.model.replace(/-?[\d.]+/g, '');
    top[from(l)] = Math.max(top[from(l)] || 0, v[0] || 0);
    if (!best[kind] || later(v, age(best[kind].line.model)) > 0) best[kind] = l;
  }
  const keep = new Set(Object.values(best).filter(l => !age(l.line.model).length || age(l.line.model)[0] >= top[from(l)] - 1));
  return all.filter(l => !l.line || keep.has(l) || same(l.line, now));
}
/** The menu under the message field, by service and by how it is paid. */
export function menu(all, now) {
  const found = all.find(l => same(l.line, now)), groups = new Map();
  for (const l of newest(all, now)) if (l.line) {
    const name = l.provider + (l.paid ? '，按量计费' : l.line.route === 'subscription' ? '，订阅内' : '');
    groups.set(name, [...groups.get(name) || [], l]);
  }
  const option = l => html`<option value="${JSON.stringify(l.line)}"${attr('selected', same(l.line, now))}>${l.label}</option>`;
  return html`<label class="model"><span class="vh">模型</span><select class="pick" data-change="talk-line" aria-label="这段对话使用的模型">
    <option value=""${attr('selected', !now)}>和聊天相同</option>
    ${found || now === null ? '' : html`<option value="${JSON.stringify(now)}" selected>${now.model}（不可用）</option>`}
    ${[...groups].map(([name, some]) => html`<optgroup label="${name}">${some.map(option)}</optgroup>`)}</select></label>
    ${found?.line && found.paid ? html`<span class="sub cut">按量计费，内容会发送到 ${found.provider}</span>` : ''}`;
}
