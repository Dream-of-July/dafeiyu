// Beside a conversation: its name, its model, and what today has cost.
import {html} from './ui-dom.mjs';
import {button, group, row, said, sideBar} from './ui-kit.mjs';
import {list} from './ui-skill-logic.mjs';
import {costs} from './ui-skill-budget.mjs';

export function details(app, chat) {
  const {about} = chat, made = about && list(app.ws?.[about.kind + 's']).some(t => t.name === about.name);
  return html`${sideBar('对话详情')}
    ${group('', html`${row('名称', html`<input class="input short" data-change="talk-name" value="${chat.title}" maxlength="40" aria-label="对话名称" autocomplete="off">`)}
      ${made ? row('相关能力', button(about.title, 'ability', `${about.kind}-${about.name}`)) : ''}${chat.model ? row('模型', html`<span class="value">${chat.model}</span>`) : ''}`)}
    ${said(app, 'talk-more')}
    <div class="card" style="margin-top:20px"><div class="pad">${button('删除对话', 'talk-delete', '', {cls: 'bad', disabled: chat.state === 'working'})}<p class="sub" style="margin-top:8px">${chat.state === 'working' ? '停止后才能删除。' : '已完成的能力不受影响。'}</p></div></div>`;
}
export const costSide = app => html`${sideBar('今天的花费')}${costs(app)}`;
