// Addresses. Every page is one click away in the sidebar; old addresses keep working.
export const HER = [['persona', '性格'], ['voice', '发言'], ['rhythm', '作息'], ['memory', '记忆'], ['emoji', '表情'], ['interests', '兴趣']];
export const SETTINGS = [['usage', '用量'], ['model', '模型'], ['chats', '聊天对象'], ['groups', '群管理'], ['phone', '手机'], ['system', '维护']];
export const ICONS = {chats: 'people', persona: 'face', voice: 'voice', rhythm: 'clock', memory: 'book', emoji: 'picture', interests: 'star', usage: 'gauge', model: 'chip', groups: 'shield', phone: 'phone', system: 'gear'};
const SKILLS = ['chat', 'known', 'more'];

const OLD = {
  'chat/private': 'private', memory: 'her/memory', grow: 'skills/more', browse: 'her/interests', emoji: 'her/emoji',
  persona: 'her/persona', supervision: 'settings/groups', connection: 'settings/model', library: 'her/interests',
  'library/emoji': 'her/emoji', 'settings/persona': 'her/persona', 'settings/moderation': 'settings/groups',
  'settings/service': 'settings/system', 'her/schedule': 'her/rhythm', workshop: 'skills', 'workshop/active': 'skills/known',
  'workshop/abilities': 'skills/known', 'workshop/history': 'skills/more', 'workshop/jobs': 'skills/known',
  'workshop/tools': 'skills/known', 'workshop/grants': 'skills/more', 'workshop/faults': 'skills/known',
  'workshop/self': 'skills/more', 'workshop/overlay': 'her/persona', 'workshop/quota': 'skills/more',
  'skills/active': 'skills/known', 'skills/grants': 'skills/more', 'skills/history': 'skills/more',
};

/** hash (without #) to {page, part, rest, hash}. page: home chat private her skills settings */
export function resolve(hash) {
  const text = Object.hasOwn(OLD, hash) ? OLD[hash] : hash;
  const [page, part = '', ...more] = text.split('/').map(x => { try { return decodeURIComponent(x); } catch { return ''; } });
  const rest = more.join('/');
  const ok = {
    home: !part, chat: /^\d{0,20}$/.test(part) && !/[^\w.:-]/.test(rest), private: !/[^\w.:-]/.test(part) && !rest,
    her: !part || HER.some(([id]) => id === part), skills: !part || SKILLS.includes(part) && (!rest || part === 'chat' && /^[a-f0-9]{24}$/.test(rest)),
    settings: !part || SETTINGS.some(([id]) => id === part) && (!rest || part === 'chats' && rest === 'friends'),
  };
  return Object.hasOwn(ok, page) && ok[page] ? {page, part, rest, hash: text} : {page: 'home', part: '', rest: '', hash: 'home'};
}

/** On a wide window a bare section opens its first page; on a phone it is a list to choose from. */
export function settle(route, wide, room) {
  if (route.part || !wide) return route;
  const first = {chat: room, her: HER[0][0], settings: SETTINGS[0][0], skills: 'chat'}[route.page];
  return first ? resolve(route.page + '/' + first) : route;
}
export const title = route => ({home: '首页', chat: '聊天', private: '私聊', skills: {chat: '新对话', known: '她会的', more: '更多'}[route.part] || '能力',
  her: Object.fromEntries(HER)[route.part] || '她', settings: Object.fromEntries(SETTINGS)[route.part] || '设置'})[route.page];
