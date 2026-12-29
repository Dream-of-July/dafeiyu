// Writing first: one switch for everybody, and one for each person. And whether that person is another AI.
import {html, attr} from './ui-dom.mjs';
import {group, said, toggle} from './ui-kit.mjs';
import {otherAI} from './ui-member.mjs';

export const visits = (app, on) => typeof app.S.controls.visit !== 'boolean' ? '' : group('', toggle(app, 'controls.visit', '主动私聊',
  {disabled: !on, sub: '记着跟对方有关的事时才会去，每天最多找 2 个人。对方没有回复，就不再主动找。'}));

const visiting = (app, contact) => group('', html`<label class="row"><span class="main">主动私聊对方</span>${said(app, 'dm-visit')}<input class="switch" type="checkbox" role="switch" data-change="visit" data-arg="${contact.id}" aria-label="主动私聊对方"${attr('checked', contact.visit)}${attr('disabled', app.note('dm-visit').busy)}></label>`);

export const about = (app, contact) => html`${app.S.controls.visit && typeof contact.visit === 'boolean' ? visiting(app, contact) : ''}${contact.ai ? otherAI(app, contact) : ''}`;

/** The same choice as on the person's own page. */
export const judge = (app, el) => app.run('person-ai', async () => {
  const {contact} = app.ui;
  contact.ai = (await app.api('person-card', {id: contact.person, op: 'ai', value: el.value})).ai;
}, '已保存');

export const visit = (app, el) => app.run('dm-visit', async () => {
  const {dm, ui: {contact}} = app, id = el.dataset.arg, on = el.checked;
  dm.turn = (dm.turn || 0) + 1;
  try { dm.box = await app.api('private-visit', {id, on}); if (contact?.id === id) contact.visit = on; } finally { dm.turn++; }
}, el.checked ? '已打开' : '已关闭');
