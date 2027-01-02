// The words she picked from her own chats. The page names no source, only the situation and what she said.
import {html, when} from './ui-dom.mjs';
import {fold, row, said, text} from './ui-kit.mjs';

export function learned(app) {
  const own = app.S.selfVoice, busy = app.note('self-voice').busy;
  if (!own) return '';
  const act = (label, op, arg = '') => text(label, 'self-voice', `${op}|${arg}`, {disabled: busy});
  const empty = !own.note && !own.add.length;
  return fold('从聊天中学到的', html`
    ${empty ? row(own.at ? '目前沿用原有的说话示例' : '尚未开始整理') : ''}
    ${own.note ? row(own.note, act('移除', 'note'), {sub: '最近的心得', key: 'note'}) : ''}
    ${own.add.length ? fold(`从聊天中选出的 ${own.add.length} 个示例`, html`${own.add.map(line => row(line.split(' → ').slice(1).join(' → '), act('移除', 'remove', line), {sub: line.split(' → ')[0], key: line}))}`, {key: 'own-lines'}) : ''}
    ${own.undo || !empty || own.dropped ? row(own.at ? `上次整理：${when(own.at, app.now, app.zone)}` : '', html`${said(app, 'self-voice')}${own.undo ? act('撤销上次整理', 'undo') : ''}${act('恢复默认', 'reset')}`, {key: 'own-acts'}) : ''}`,
  {key: 'self-voice', sub: '每天根据聊天自动更新。'});
}

export const learnedActions = {
  async 'self-voice'(app, el) {
    const [op, ...rest] = el.dataset.arg.split('|');
    if (op === 'reset' && !await app.confirm({title: '要恢复默认的说话方式吗？', text: '她选出的示例和心得将被清除，且无法撤销。下次整理时会重新开始。', yes: '恢复默认', bad: true})) return;
    return app.run('self-voice', async () => { await app.api('self-voice', {op, text: rest.join('|')}); await app.refresh(); }, '已更新');
  },
};
