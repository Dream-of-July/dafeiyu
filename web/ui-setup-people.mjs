// The second step of the first visit: whom she belongs to and which groups she joins.
import {html, attr} from './ui-dom.mjs';
import {button, empty, picture, search, text} from './ui-kit.mjs';

const STEPS = ['选择形象', '连接 QQ', '选择主人和群聊', '连接模型'];
const blank = () => ({owner: '', typed: '', byHand: false, name: '', pronoun: 'TA', groups: new Set(), sole: false, q: {}, error: ''});

const rail = at => html`<ol class="steps" aria-label="设置步骤">${STEPS.map((name, i) => html`<li class="${i < at ? 'past' : i === at ? 'here' : ''}"${attr('aria-current', i === at, 'step')}><i></i>${name}</li>`)}</ol>`;
export const stage = (at, head, line, body) => ({flush: true, title: '开始使用', body: html`<div class="open setup" data-key="setup-${at}">${rail(at)}<section class="hero"><h2>${head}</h2><p>${line}</p></section>${body}</div>`});

export async function probe(app) {
  const found = await app.run('setup-qq', () => app.api('setup-probe'));
  if (!found) return;
  app.found = found;
  app.choice ||= blank();
  app.setup = {...app.setup, step: 'people', bot: found.bot};
  app.draw();
}

const matching = (list, q = '') => { const word = q.trim().toLocaleLowerCase(); return word ? list.filter(x => [x.name, x.tail, x.id].some(v => String(v || '').toLocaleLowerCase().includes(word))) : list; };
const finder = (app, list, kind, label) => list.length > 7 ? search(label, 'setup-find-' + kind, app.choice.q[kind] || '') : '';
const none = html`<p class="quiet">没有结果。</p>`;
export function people(app) {
  const f = app.found, c = app.choice, n = app.note('setup-save');
  if (!f) { const p = app.note('setup-qq'); return stage(2, '选择主人和群聊', '', html`<div class="block clear" data-lens>${p.error ? empty('无法载入列表', p.error, html`${button('重试', 'setup-again')} ${text('更改连接', 'setup-reset')}`) : html`<div class="empty"><i class="spin"></i> 正在读取好友和群聊…</div>`}</div>`); }
  const friends = matching(f.friends, c.q.owner), groups = matching(f.groups, c.q.groups);
  return stage(2, '选择主人和群聊', html`已连接“${f.bot.name || f.bot.id}”。${text('不是她？', 'setup-reset')}`, html`
    <section class="group" data-key="owner"><header><h2>主人</h2>${text(c.byHand ? '从好友中选择' : '输入 QQ 号', 'setup-hand')}</header><div class="block clear" data-lens>
      ${c.byHand ? html`<label class="field"><span>主人的 QQ 号</span><input class="input" name="typed" inputmode="numeric" value="${c.typed}" maxlength="20" data-input="setup-typed" autocomplete="off"></label>`
        : f.friends.length ? html`${finder(app, f.friends, 'owner', '搜索备注、昵称或尾号')}<div class="choices" role="radiogroup" aria-label="主人">${friends.length ? friends.map(x => html`<label class="row" data-key="f-${x.id}">${picture('', x.name, 34)}<span class="main"><span class="cut">${x.name}</span><small>${x.tail ? `尾号 ${x.tail}` : ''}</small></span><input class="radio" type="radio" name="owner" value="${x.id}" data-change="setup-owner" aria-label="${x.name}"${attr('checked', c.owner === x.id)}></label>`) : none}</div>`
          : html`<p class="quiet">她还没有好友。请先用你的 QQ 添加她，或直接输入 QQ 号。</p>`}
      <div class="row"><span class="main">称呼</span><input class="input short" name="name" value="${c.name}" maxlength="12" data-input="setup-name" aria-label="称呼" autocomplete="off"></div>
      <div class="row"><span class="main">代词</span><span class="seg" role="radiogroup" aria-label="代词">${['她', '他', 'TA'].map(v => html`<label><input type="radio" name="pronoun" value="${v}" data-change="setup-pronoun"${attr('checked', v === c.pronoun)}><span>${v}</span></label>`)}</span></div>
    </div></section>
    <section class="group" data-key="groups"><header><h2>群聊${c.groups.size ? `，已选 ${c.groups.size} 个` : ''}</h2></header><div class="block clear" data-lens>
      ${f.groups.length ? html`${finder(app, f.groups, 'groups', '搜索群聊')}<div class="choices">${groups.length ? groups.map(g => html`<label class="row" data-key="g-${g.id}">${picture('', g.name, 34)}<span class="main"><span class="cut">${g.name}</span><small>${g.members ? `${g.members} 人` : ''}</small></span><input class="check" type="checkbox" data-change="setup-group" data-arg="${g.id}" aria-label="${g.name}"${attr('checked', c.groups.has(g.id))}></label>`) : none}</div>`
        : html`<p class="quiet">她还没有加入群聊。请先拉她进群，然后重新读取。</p>${text('重新读取', 'setup-again')}`}
    </div></section>
    <label class="ack"><input class="check" type="checkbox" data-change="setup-sole"${attr('checked', c.sole)}><span>这个 QQ 上没有其他机器人在运行<small>同时运行会重复回复。</small></span></label>
    ${c.error || n.error ? html`<p class="bad-text" role="alert">${c.error || n.error}</p>` : ''}
    <div class="hero-act">${button('继续', 'setup-save', '', {cls: 'go big', busy: n.busy})}</div>`);
}

export const peopleActions = {
  'setup-again': app => probe(app),
  'setup-hand': app => { app.choice.byHand = !app.choice.byHand; app.choice.error = ''; app.draw(); },
  'setup-typed': (app, el) => { app.choice.typed = el.value; app.choice.error = ''; },
  'setup-name': (app, el) => { app.choice.name = el.value; app.choice.named = true; app.choice.error = ''; },
  'setup-pronoun': (app, el) => { app.choice.pronoun = el.value; app.draw(); },
  'setup-find-owner': (app, el) => { app.choice.q.owner = el.value; app.draw(); },
  'setup-find-groups': (app, el) => { app.choice.q.groups = el.value; app.draw(); },
  'setup-owner'(app, el) {
    const c = app.choice, name = app.found.friends.find(x => x.id === el.value)?.name || '';
    c.owner = el.value; c.error = '';
    if (!c.named || !c.name.trim()) { c.name = [...name].length <= 12 ? name : ''; c.named = false; }
    app.draw();
  },
  'setup-group'(app, el) { app.choice.groups[el.checked ? 'add' : 'delete'](el.dataset.arg); app.choice.error = ''; app.draw(); },
  'setup-sole': (app, el) => { app.choice.sole = el.checked; app.choice.error = ''; app.draw(); },
  async 'setup-save'(app) {
    const c = app.choice, owner = c.byHand ? c.typed.trim() : c.owner, name = c.name.trim();
    c.error = !owner ? '请选择主人。' : c.byHand && !/^[1-9]\d{4,19}$/.test(owner) ? '请输入正确的 QQ 号。' : !name ? '请填写称呼。' : !c.groups.size ? '请至少选择一个群聊。' : !c.sole ? '请确认没有其他机器人在使用这个 QQ。' : '';
    if (c.error) return app.draw();
    if (await app.run('setup-save', () => app.api('setup-save', {owner, name, pronoun: c.pronoun, groups: [...c.groups], sole: true}))) { Object.assign(app, {found: null, choice: null}); return true; }
  },
};
