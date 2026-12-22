// One honest answer to "is she all right?", used everywhere. The worst problem comes first.
import {clock, num} from './ui-dom.mjs';

const WIRE = {
  missing: ['还没接上 QQ', '接入 QQ 后，她才能看到群消息。'], disabled: ['QQ 接入关着', '在本机配置里打开后重启。'],
  invalid: ['QQ 接入配置有误', '她收不到消息，需要检查本机配置。'], secret_unavailable: ['QQ 凭证读不到', '她收不到消息，需要检查本机配置。'],
  cutover_pending: ['等旧版停止发言', '旧版停下后，她才会开始说话。'], changed: ['QQ 配置变了', '重启她之后生效。'],
};
const NET = {
  starting: '正在连接 QQ。', verifying: '正在核对 QQ 账号。', reconnecting: '正在重新连接，恢复后会接着看群。',
  unauthorized: 'QQ 那边没有通过验证，需要检查 SnowLuma。', invalid_handshake: '和 SnowLuma 的协议对不上。',
  identity_mismatch: '登录的不是她的 QQ 号。', identity_unverified: '还没核实登录的是不是她的 QQ 号。',
  overflow: '积压的消息太多，正在处理。', consumer_error: '处理消息时出错了。', stopped: 'QQ 连接已断开。',
};
const ALARM = {album: '表情库没有启动', workshop: '「能力」没有启动'};

export function phaseText(S) {
  const phase = S.schedulePhase, name = S.phases?.[phase];
  return phase === 'sleep' ? '睡着了' : phase === 'wake' ? '刚醒' : name ? '正在' + name : '醒着';
}

const FEEL = {angry: '有人惹她生气了', upset: '她有点不高兴', amused: '她刚被逗乐了', happy: '她心情不错', touched: '她这会儿很好说话', serious: '她刚跟人较真了'};
/** How she feels right now in a few words, or nothing worth saying. */
export const feels = S => FEEL[S.feeling?.kind] || (S.feeling?.mood === 'low' ? '她心情有点低' : '');

/** Next schedule entry that ends the current sleep, as HH:MM. */
export function wakesAt(S) {
  const list = S.settings?.schedule || [];
  if (!list.length) return '';
  const now = clock(S.now, S.settings.timezone);
  const from = list.findIndex(([at]) => at > now), start = from < 0 ? 0 : from;
  for (let i = 0; i < list.length; i++) {
    const [at, phase] = list[(start + i) % list.length];
    if (phase !== 'sleep') return at;
  }
  return '';
}

/** Returns {mood, tone, head, line, also[], short, ways[]}. ways: the settings pages where a problem can be looked at. tone: ok, warn, bad. mood: awake, asleep, paused. */
export function status(S) {
  const found = [], add = (tone, head, line, go) => found.push({tone, head, line, short: head, go});
  const u = S.usage || {}, link = S.modelLink, zone = S.settings?.timezone;
  const reset = u.resets_at ? clock(u.resets_at, zone) : '明天';
  if (S.paused) add('warn', '已暂停发言', '群里和私聊她都不回，恢复后只看新消息。');
  if (S.wiring && S.wiring !== 'ready') add('bad', ...(WIRE[S.wiring] || ['还没接上 QQ', '她收不到消息。']), 'system');
  else if (!S.connected) add('bad', 'QQ 断开了', NET[S.connection] || '她收不到消息。', 'system');
  if (link?.status === 'node_missing' && link.selected === 'api') add('warn', '正在用付费接口', '找不到 Node.js，ChatGPT 订阅不可用。', 'model');
  else if (link?.status === 'node_missing') add('bad', 'ChatGPT 订阅不可用', link.message, 'model');
  else if (link && link.available === false) add('bad', '模型没连上', '她看得到消息，但想不出话。到「模型」里检查。', 'model');
  else if (link?.selected === 'blocked') add('bad', '模型还没授权', '她看得到消息，但想不出话。到「模型」里登录或换线路。', 'model');
  if (u.daily_calls === 0 || u.daily_tokens === 0) add('bad', '每日额度设成了 0', '她不会说话，到「用量」里调高。', 'usage');
  else if (u.daily_calls && (u.calls >= u.daily_calls || u.charged_tokens >= u.daily_tokens)) add('bad', '今天的额度用完了', `${reset} 恢复，之前她不会说话。`, 'usage');
  else if (u.quiet) add('warn', '今天的额度快用完了', `没人叫她时不再主动开口，${reset} 恢复。`);
  if (S.connected && !S.paused && S.rooms?.some(r => r.error)) add('warn', '有个群的消息没处理好', '她可能漏看了几条。');
  for (const name of [S.alarm].flat().filter(x => ALARM[x])) add('warn', ALARM[name], '其他功能不受影响，重启她可以再试。', 'system');
  const asleep = S.schedulePhase === 'sleep';
  const mood = S.paused ? 'paused' : asleep ? 'asleep' : 'awake';
  if (found.length) return {...found[0], mood, also: found.slice(1).map(x => x.head), ways: [...new Set(found.map(x => x.go).filter(Boolean))]};
  const said = (S.rooms || []).reduce((n, r) => n + Number(r.sent || 0), 0), read = (S.rooms || []).reduce((n, r) => n + Number(r.received || 0), 0);
  if (!S.rooms?.length) return {tone: 'warn', mood, head: '还没有群', line: '接入 QQ 群后，这里会显示她的动静。', short: '还没有群', also: []};
  if (asleep) return {tone: 'ok', mood, head: '她睡着了', line: `群里先不说话，私聊照常回。${wakesAt(S) ? wakesAt(S) + ' 起床。' : ''}`, short: '睡着了', also: []};
  if (S.enabled === 0) return {tone: 'warn', mood, head: '每个群都暂停了', line: '私聊照常回。到群里可以恢复。', short: '每个群都暂停了', also: []};
  return {tone: 'ok', mood, head: phaseText(S), line: `${feels(S) && feels(S) + '。'}今天看了 ${num(read)} 条消息，说了 ${num(said)} 句。`, short: phaseText(S), also: []};
}

const REASONS = {
  transport: '没连上 QQ', disconnected: 'QQ 连接断了', send_failed: 'QQ 没有发出去', timeout: '模型没有及时回应', budget: '今天的额度用完了',
  interrupted: '她被重启打断了', stale: '消息放太久了', expired: '消息放太久了', invalid_output: '模型给的内容读不懂', receipt_unknown: 'QQ 没有回执，怕重复就没再发',
  revoked: '中途改了设置', unreadable: '消息内容读不了', unauthorized: '模型没有授权', images_too_large: '图片太大', invalid_image: '图片打不开',
};
export const why = code => REASONS[code] || (/[\u4e00-\u9fff]/.test(code || '') ? code : '没有记录到原因');
