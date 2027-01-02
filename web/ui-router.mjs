// Addresses. Five places are always in view; 角色 and 设置 open the page that was read last. Old addresses keep working.
export const HER = [['persona', '形象和性格'], ['voice', '发言和作息'], ['memory', '记忆'], ['emoji', '表情包'], ['interests', '浏览和分享']];
export const SETTINGS = [['chats', '群聊和私聊'], ['groups', '群管理'], ['model', '模型'], ['usage', '用量'], ['phone', '手机访问'], ['system', '状态和更新']];
/** How the settings stand together in their list. */
export const GROUPS = [['聊天', ['chats', 'groups']], ['模型', ['model', 'usage']], ['这台电脑', ['phone', 'system']]];
export const PLACES = [['home', '首页', 'home'], ['chat', '聊天', 'chat'], ['her', '角色', 'face'], ['skills', '能力', 'tool'], ['settings', '设置', 'gear']];
export const ICONS = {chats: 'people', persona: 'face', voice: 'voice', memory: 'book', emoji: 'picture', interests: 'star', usage: 'gauge', model: 'chip', groups: 'shield', phone: 'phone', system: 'gear'};
const SKILLS = ['chat', 'known', 'more'];

const OLD = {
  'chat/private': 'private', memory: 'her/memory', grow: 'skills/more', browse: 'her/interests', emoji: 'her/emoji',
  persona: 'her/persona', supervision: 'settings/groups', connection: 'settings/model', library: 'her/interests',
  'library/emoji': 'her/emoji', 'settings/persona': 'her/persona', 'settings/moderation': 'settings/groups',
  'settings/service': 'settings/system', 'her/rhythm': 'her/voice', 'her/schedule': 'her/voice', 'her/skills': 'skills', workshop: 'skills', 'workshop/active': 'skills/known',
  'workshop/abilities': 'skills/known', 'workshop/history': 'skills/more', 'workshop/jobs': 'skills/known',
  'workshop/tools': 'skills/known', 'workshop/grants': 'skills/more', 'workshop/faults': 'skills/known',
  'workshop/self': 'skills/more', 'workshop/overlay': 'her/persona', 'workshop/quota': 'settings/usage',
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

/** On a wide window a bare section opens the page that was read last, or its first one; on a phone it is a list to choose from. */
export function settle(route, wide, room, last = {}) {
  if (route.part || !wide) return route;
  const first = {chat: room, her: HER[0][0], settings: SETTINGS[0][0], skills: 'chat'}[route.page];
  return last[route.page] ? resolve(last[route.page]) : first ? resolve(route.page + '/' + first) : route;
}
/** The address of a page about her or of a setting. */
export const pathOf = id => (HER.some(x => x[0] === id) ? 'her/' : 'settings/') + id;
export const title = route => ({home: '首页', chat: '聊天', private: '私聊', skills: {chat: '新对话', known: '她会的', more: '权限和记录'}[route.part] || '能力',
  her: Object.fromEntries(HER)[route.part] || '角色', settings: Object.fromEntries(SETTINGS)[route.part] || '设置'})[route.page];
