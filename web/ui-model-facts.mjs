// What the model page knows, in words: where text goes, what a key opens, what went wrong. No markup and no requests.
import {when} from './ui-dom.mjs';

export const OFFICIAL = {
  openai: {name: 'OpenAI 官方', to: 'OpenAI', host: 'api.openai.com', key: 'apiModel', hint: 'sk- 开头'},
  anthropic: {name: 'Claude 官方', to: 'Anthropic', host: 'api.anthropic.com', key: 'claudeModel', hint: 'sk-ant- 开头'},
};
export const COOLDOWNS = [[60, '1 分钟'], [300, '5 分钟'], [600, '10 分钟'], [1800, '30 分钟'], [3600, '1 小时']];
/** Same rules as the local service, so a slip is caught before anything is sent. */
const SHAPE = {
  channelModel: /^gpt-[a-z0-9][a-z0-9.-]{0,75}$/, apiModel: /^(?:gpt-|o\d)[a-z0-9.-]{0,75}$/, claudeModel: /^claude-[a-z0-9][a-z0-9.-]{1,69}$/,
};
export const fits = (key, id) => SHAPE[key].test(id);
export const keyFits = (provider, key) => /^sk-[a-zA-Z0-9_.-]{15,1010}$/.test(key) && key.startsWith('sk-ant-') === (provider === 'anthropic');
const isModel = id => typeof id === 'string' && /^[a-zA-Z0-9][a-zA-Z0-9_.:/-]{0,127}$/.test(id) && !id.includes('://') && !/^sk-/i.test(id);

const KINDS = [[/healthcare/, '医疗专用'], [/codex|coding/, '写代码专用'], [/-pro(?:-|$)/, '专业版，很慢很贵'], [/realtime|audio|whisper|transcribe|tts/, '语音专用'],
  [/image|dall-e|sora/, '画图或做视频'], [/embedding/, '检索专用'], [/moderation/, '内容审核'], [/research|search|computer-use/, '搜索或操作电脑专用']];

/** The answer of model-options, cleaned: only names that can be picked, plus what the others are for. */
export function catalog(data, defaults = {}) {
  if (!Array.isArray(data?.subscription) || !Array.isArray(data?.api)) throw Error('catalog');
  const clean = (lane, key) => data.confirmed?.[lane] <= 0 ? [] : [...new Set(data[lane].filter(id => isModel(id) && (id !== defaults[key] || data.baseListed?.[lane] !== false)))];
  const lists = {channelModel: clean('subscription', 'channelModel'), apiModel: clean('api', 'apiModel'), claudeModel: (Array.isArray(data.anthropic) ? data.anthropic : []).filter(id => isModel(id) && /^claude-/.test(id))};
  const other = data.confirmed?.api >= 0 && Array.isArray(data.apiOther) ? data.apiOther.filter(id => isModel(id) && /^[a-z0-9][a-z0-9._-]{0,79}$/.test(id) && !/(?:^|-)(?:sk|secret|token|key)-/.test(id) && !lists.apiModel.includes(id)) : [];
  return {...lists, other: [...new Set(other)].map(id => [id, KINDS.find(([test]) => test.test(id))?.[1] || '还不能用来聊天']), short: data.confirmed?.subscription < 0 || data.confirmed?.api < 0,
    counts: [['订阅的型号', 'subscription'], ['付费的型号', 'api']].map(([name, lane]) => [name, data.confirmed?.[lane] < 0 ? '没读到' : data.catalogued?.[lane] >= 0 && `一共 ${data.catalogued[lane]} 个，能聊天的 ${data.confirmed?.[lane]} 个`]).filter(([, v]) => v)};
}
/** Choices for one pop-up. The one in use always stays, marked when the list does not know it. */
export function choices(list, key, current) {
  const known = list?.[key] || [];
  return [...new Set([current, ...known])].filter(Boolean).map(id => [id, known.length && !known.includes(id) ? id + '（不在列表里）' : id]);
}

export const profileOf = S => (S.apiProfiles || []).find(p => p.id === S.controls.apiProfile);
export const hostOf = base => { try { return new URL(base).host; } catch { return base; } };
/** The paid line as it would be with these controls: name, model, who receives the text, whether it has a key. */
export function paid(S, controls = S.controls) {
  const p = (S.apiProfiles || []).find(x => x.id === controls.apiProfile);
  if (p) return {name: p.name, model: p.model, to: hostOf(p.base), ready: p.configured, profile: p};
  const o = OFFICIAL[controls.apiProvider] || OFFICIAL.openai;
  return {name: o.name, model: controls[o.key], to: `${o.to}（${o.host}）`, ready: S.providers?.[controls.apiProvider || 'openai'] === true};
}
/** Who reads the chat from now on, and who is paid. Said once before every change of line. */
export function consequence(S, controls = S.controls) {
  const p = paid(S, controls);
  return controls.route === 'api' ? `群聊、私聊的内容和图片都发给 ${p.to}，每次按用量收费。`
    : controls.route === 'subscription' ? '群聊、私聊的内容和图片只发给 OpenAI，用 ChatGPT 订阅的额度，不另外收费。订阅用不了的时候她会停下来。'
    : `群聊、私聊的内容和图片先发给 OpenAI，用 ChatGPT 订阅的额度。订阅用不了时改发给 ${p.to}，那部分按用量收费。${p.ready ? '' : '现在还没有密钥，填好以前不会发过去。'}`;
}

const TROUBLE = {
  subscription_sharing_usage_limit_exceeded: '订阅的额度用完了', subscription_sharing_usage_unavailable: '查不到订阅还剩多少额度', subscription_sharing_user_unavailable: 'ChatGPT 账号暂时用不了',
  subscription_sharing_user_not_eligible: '这个 ChatGPT 账号不能这样用', subscription_sharing_unsupported_capability: '订阅不支持这张图或这个型号', subscription_sharing_invalid_user: '登录失效了，重新登录试试',
  subscription_sharing_route_not_supported: '订阅还不支持这种用法', chatpass_v2_scope_not_authorized: '登录时给的权限不够，重新登录试试', chatpass_v2_invalid_authorization_context: '登录失效了，重新登录试试',
  server_error: 'OpenAI 那边出错了', model_overloaded: '用的人太多，模型忙不过来', content_policy_violation: '内容没通过审核', rate_limit_exceeded: '短时间用得太多，被限流了',
};
export const trouble = x => TROUBLE[x.category] || {401: '登录或密钥失效了', 402: '账户里没钱了', 403: '没有权限用这个型号', 404: '没有这个型号', 429: '短时间用得太多，被限流了'}[x.http]
  || (x.http >= 500 ? '对方的服务出错了' : x.reason === 'transport' ? '没连上对方' : x.stage === 'incomplete' ? '话没说完就断了' : '没有收到能用的回答');
export const SIGNIN = {pending: '在浏览器里登录完，这里会自己更新', expired: '登录过期了，重新登录一次', denied: '上次没有点同意，再登录一次', unsupported: '这个订阅用不了她需要的型号', failed: '上次登录没有完成，再试一次'};

/** Which line answers right now and whether it works. fix: what the owner can do about it. */
export function present(app) {
  const S = app.S, m = S.modelLink, c = S.controls, p = paid(S), last = m?.last;
  const ago = last?.at ? when(last.at, app.now, app.zone) : '', good = last?.http === 200 && last.parsed !== false && !last.category;
  const recent = !last?.at ? '还没有想过事情。' : good ? `最近一次想事情是${ago === '刚刚' ? '' : ' '}${ago}，一切正常。` : `最近一次没有想成：${trouble(last)}（${ago}）。`;
  if (!m) return {tone: 'bad', head: '看不到模型的状态', line: '这台 Mac 上的模型服务没有启动，重启她可以再试。', fix: 'restart'};
  if (m.status === 'node_missing' && m.selected === 'api') return {tone: 'warn', head: `正在用 ${p.name}`, line: '找不到 Node.js，ChatGPT 订阅不可用。', on: 'paid'};
  if (m.status === 'node_missing') return {tone: 'bad', head: 'ChatGPT 订阅不可用', line: m.message};
  if (m.available === false) return {tone: 'bad', head: '模型没连上', line: '她看得到消息，但想不出话。', fix: 'reconnect'};
  if (m.selected === 'subscription') return {tone: good || !last?.at ? 'ok' : 'warn', head: '正在用 ChatGPT 订阅', line: recent, on: 'plan'};
  if (m.selected === 'api') return c.route === 'auto' ? {tone: 'warn', head: '订阅用不了，正在用付费接口', line: `${SIGNIN[m.status] || (m.authorized ? '隔一会儿会再试订阅' : '还没有登录 ChatGPT')}。${recent}`, on: 'paid', fix: m.authorized && !m.status ? '' : 'authorize'}
    : {tone: good || !last?.at ? 'ok' : 'warn', head: `正在用 ${p.name}`, line: recent, on: 'paid'};
  if (c.route === 'api') return {tone: 'bad', head: '她现在想不出话', line: `${p.name}还没有能用的密钥。`, fix: 'key'};
  const why = SIGNIN[m.status] || (m.authorized ? `订阅刚出过错${m.issue ? '（' + trouble(m.issue) + '）' : ''}，隔一会儿会自己再试` : '还没有登录 ChatGPT');
  return {tone: 'bad', head: '她现在想不出话', line: why + (c.route === 'auto' && !p.ready ? '，付费接口也没有密钥。' : '。'), fix: 'authorize'};
}
