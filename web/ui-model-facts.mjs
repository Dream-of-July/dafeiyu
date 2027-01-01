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

const KINDS = [[/healthcare/, '医疗专用'], [/codex|coding/, '编程专用'], [/-pro(?:-|$)/, '专业版，速度较慢且费用较高'], [/realtime|audio|whisper|transcribe|tts/, '语音专用'],
  [/image|dall-e|sora/, '图像或视频生成'], [/embedding/, '检索专用'], [/moderation/, '内容审核'], [/research|search|computer-use/, '搜索或操作电脑专用']];

/** The answer of model-options, cleaned: only names that can be picked, plus what the others are for. */
export function catalog(data, defaults = {}) {
  if (!Array.isArray(data?.subscription) || !Array.isArray(data?.api)) throw Error('catalog');
  const clean = (lane, key) => data.confirmed?.[lane] <= 0 ? [] : [...new Set(data[lane].filter(id => isModel(id) && (id !== defaults[key] || data.baseListed?.[lane] !== false)))];
  const lists = {channelModel: clean('subscription', 'channelModel'), apiModel: clean('api', 'apiModel'), claudeModel: (Array.isArray(data.anthropic) ? data.anthropic : []).filter(id => isModel(id) && /^claude-/.test(id))};
  const other = data.confirmed?.api >= 0 && Array.isArray(data.apiOther) ? data.apiOther.filter(id => isModel(id) && /^[a-z0-9][a-z0-9._-]{0,79}$/.test(id) && !/(?:^|-)(?:sk|secret|token|key)-/.test(id) && !lists.apiModel.includes(id)) : [];
  return {...lists, other: [...new Set(other)].map(id => [id, KINDS.find(([test]) => test.test(id))?.[1] || '暂不支持聊天']), short: data.confirmed?.subscription < 0 || data.confirmed?.api < 0,
    counts: [['订阅模型', 'subscription'], ['付费模型', 'api']].map(([name, lane]) => [name, data.confirmed?.[lane] < 0 ? '无法载入' : data.catalogued?.[lane] >= 0 && `共 ${data.catalogued[lane]} 个，${data.confirmed?.[lane]} 个支持聊天`]).filter(([, v]) => v)};
}
/** Choices for one pop-up. The one in use always stays, marked when the list does not know it. */
export function choices(list, key, current) {
  const known = list?.[key] || [];
  return [...new Set([current, ...known])].filter(Boolean).map(id => [id, known.length && !known.includes(id) ? id + '（不在列表里）' : id]);
}

export const hostOf = base => { try { return new URL(base).host; } catch { return base; } };
/** The paid line as it would be with these controls: name, model, who receives the text, whether it has a key. */
export function paid(S, controls = S.controls) {
  const p = (S.apiProfiles || []).find(x => x.id === controls.apiProfile);
  if (p) return {name: p.name, model: p.model, to: hostOf(p.base), ready: p.configured, profile: p};
  const o = OFFICIAL[controls.apiProvider] || OFFICIAL.openai;
  return {name: o.name, model: controls[o.key], to: `${o.to}（${o.host}）`, ready: S.providers?.[controls.apiProvider || 'openai'] === true};
}
/** Whether the paid line is asked first. */
export const paidLeads = c => c.route === 'api' || c.route === 'auto' && c.paidFirst === true;
/** Who reads the chat from now on, and who is paid. Said once before every change of line. */
export function consequence(S, controls = S.controls) {
  const p = paid(S, controls);
  return controls.route === 'api' ? `群聊和私聊的内容及图片将发送给 ${p.to}，并按用量计费。`
    : controls.route === 'subscription' ? '群聊和私聊的内容及图片仅发送给 OpenAI，使用 ChatGPT 订阅额度，不产生额外费用。订阅不可用时停止回复。'
    : controls.paidFirst ? `群聊和私聊的内容及图片优先发送给 ${p.to}，并按用量计费。不可用时发送给 OpenAI，使用 ChatGPT 订阅额度。`
    : `群聊和私聊的内容及图片优先发送给 OpenAI，使用 ChatGPT 订阅额度。订阅不可用时发送给 ${p.to}，并按用量计费。${p.ready ? '' : '添加密钥前不会发送。'}`;
}

const TROUBLE = {
  subscription_sharing_usage_limit_exceeded: '订阅额度已用完', subscription_sharing_usage_unavailable: '无法获取订阅的剩余额度', subscription_sharing_user_unavailable: 'ChatGPT 账号暂时不可用',
  subscription_sharing_user_not_eligible: '此 ChatGPT 账号不支持该用途', subscription_sharing_unsupported_capability: '订阅不支持此图片或模型', subscription_sharing_invalid_user: '登录已失效，请重新登录',
  subscription_sharing_route_not_supported: '订阅暂不支持此用途', chatpass_v2_scope_not_authorized: '登录权限不足，请重新登录', chatpass_v2_invalid_authorization_context: '登录已失效，请重新登录',
  server_error: 'OpenAI 服务出错', model_overloaded: '模型繁忙', content_policy_violation: '内容未通过审核', rate_limit_exceeded: '请求过于频繁，已被限流',
};
export const trouble = x => TROUBLE[x.category] || {401: '登录或密钥已失效', 402: '账户余额不足', 403: '无权使用此模型', 404: '模型不存在', 429: '请求过于频繁，已被限流'}[x.http]
  || (x.http >= 500 ? '服务商出错' : x.reason === 'transport' ? '无法连接服务商' : x.stage === 'incomplete' ? '响应中断' : '未收到有效响应');
export const SIGNIN = {pending: '请在浏览器中完成登录，此处将自动更新', expired: '登录已过期，请重新登录', denied: '上次登录未获授权，请重新登录', unsupported: '当前订阅不包含所需的模型', failed: '上次登录未完成，请重试'};

/** Lines the workbench talks to by itself. They have no gateway that could report how they are. */
export const direct = S => !S.modelLink && ['local', 'terra', 'claude', 'custom'].includes(S.session?.lane);

/** Which line answers right now and whether it works. fix: what the owner can do about it. */
export function present(app) {
  const S = app.S, m = S.modelLink, c = S.controls, p = paid(S), last = m?.last;
  const ago = last?.at ? when(last.at, app.now, app.zone) : '', good = last?.http === 200 && last.parsed !== false && !last.category;
  const recent = !last?.at ? '暂无调用记录。' : good ? `最近调用：${ago}，运行正常。` : `最近调用失败：${trouble(last)}（${ago}）。`;
  if (direct(S)) return {tone: 'ok', head: `正在使用 ${S.session.model}`, line: ''};
  if (!m) return {tone: 'bad', head: '无法获取模型状态', line: '模型服务未启动。请重新启动后再试。', fix: 'restart'};
  if (m.status === 'node_missing' && m.selected === 'api') return {tone: 'warn', head: `正在使用 ${p.name}`, line: '未找到 Node.js，ChatGPT 订阅不可用。', on: 'paid'};
  if (m.status === 'node_missing') return {tone: 'bad', head: 'ChatGPT 订阅不可用', line: m.message};
  if (m.available === false) return {tone: 'bad', head: '模型未连接', line: '可以接收消息，但无法生成回复。', fix: 'reconnect'};
  if (m.selected === 'subscription' && paidLeads(c)) return {tone: 'warn', head: '付费接口不可用，正在使用 ChatGPT 订阅', line: p.ready ? `${p.name}：${m.paidIssue ? trouble(m.paidIssue) : '暂时不可用'}。稍后将自动重试。` : `${p.name} 缺少有效密钥。`, on: 'plan', fix: p.ready ? '' : 'key'};
  if (m.selected === 'subscription') return {tone: good || !last?.at ? 'ok' : 'warn', head: '正在使用 ChatGPT 订阅', line: recent, on: 'plan'};
  if (m.selected === 'api') return c.route === 'auto' && !c.paidFirst ? {tone: 'warn', head: '订阅不可用，正在使用付费接口', line: `${SIGNIN[m.status] || (m.authorized ? '稍后将重试订阅' : '未登录 ChatGPT')}。${recent}`, on: 'paid', fix: m.authorized && !m.status ? '' : 'authorize'}
    : {tone: good || !last?.at ? 'ok' : 'warn', head: `正在使用 ${p.name}`, line: recent, on: 'paid'};
  if (c.route === 'api') return {tone: 'bad', head: '无法生成回复', line: `${p.name} 缺少有效密钥。`, fix: 'key'};
  const why = SIGNIN[m.status] || (m.authorized ? `订阅出错${m.issue ? '（' + trouble(m.issue) + '）' : ''}，稍后将自动重试` : '未登录 ChatGPT');
  return {tone: 'bad', head: '无法生成回复', line: why + (c.route === 'auto' && !p.ready ? '，且付费接口未添加密钥。' : '。'), fix: 'authorize'};
}
