// What her abilities cost, beside the chats and never added to them. Repairs, improvements and the diary have a share of their own.
import {when} from './ui-dom.mjs';
import {group, row} from './ui-kit.mjs';
import {budgetActions, costs} from './ui-skill-budget.mjs';

const back = app => when(app.S.usage.resets_at || (Math.floor(app.now / 86400) + 1) * 86400, app.now, app.zone);

export function auto(app) {
  const spend = app.ws?.spend, b = app.ws?.budget;
  if (spend?.talk) return costs(app, '能力的花费');
  // An older service only knows how much is left.
  if (!spend?.auto && !b?.limit) return '';
  const left = Math.max(0, Math.min(1, spend?.auto?.left ?? (b.remaining ?? b.limit - b.used) / b.limit));
  return group('', row('自动改进', left ? `已用 ${Math.round((1 - left) * 100)}%` : '已用完', {sub: left ? '使用独立额度，不影响聊天。' : `今日已暂停，${back(app)} 恢复。`, key: 'auto'}), {key: 'study'});
}
export const autoActions = {'spend-cap': budgetActions['spend-cap'], 'spend-more': budgetActions['spend-more']};
