// One honest answer to "is she all right?", used everywhere. The worst problem comes first.
import {clock, num} from './ui-dom.mjs';
import {drained, halted} from './ui-spend.mjs';

const WIRE = {
  missing: ['未连接 QQ', '连接 QQ 后，她才能接收群消息。'], disabled: ['QQ 接入已关闭', '请在本机配置中打开，然后重新启动。'],
  invalid: ['QQ 接入配置有误', '无法接收消息。请检查本机配置。'], secret_unavailable: ['无法读取 QQ 凭证', '无法接收消息。请检查本机配置。'],
  cutover_pending: ['等待确认旧机器人已停止', '没有旧机器人，或已将它停止时：先双击 Stop.command，再双击 Setup.command，问到旧机器人时输入 y，最后双击 Open.command。'], changed: ['QQ 配置已更改', '重新启动后生效。'],
};
const NET = {
  starting: '正在连接 QQ。', verifying: '正在验证 QQ 账号。', reconnecting: '正在重新连接。恢复后将继续接收消息。',
  unreachable: '连不上 SnowLuma。请打开它并登录 QQ，之后会自动连接。',
  unauthorized: '未通过 QQ 验证。请检查 SnowLuma。', invalid_handshake: '与 SnowLuma 的协议不匹配。',
  identity_mismatch: '当前登录的 QQ 号与设置不符。', identity_unverified: '尚未验证当前登录的 QQ 号。',
  overflow: '待处理的消息较多，正在处理。', consumer_error: '处理消息时出错。', stopped: '无法接收消息。请打开 SnowLuma 并登录 QQ，然后重新启动。',
};
const ALARM = {album: '表情库未启动', workshop: '“能力”未启动'};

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

/** Returns {mood, tone, head, line, also[], short, ways[]}. ways: the pages where it can be looked at or changed. tone: ok, warn, bad. mood: awake, asleep, paused. */
export function status(S) {
  const found = [], add = (tone, head, line, go) => found.push({tone, head, line, short: head, go});
  const u = S.usage || {}, link = S.modelLink, zone = S.settings?.timezone;
  const reset = u.resets_at ? clock(u.resets_at, zone) : '明天';
  if (S.paused) add('warn', '已暂停发言', '群聊和私聊均不回复。恢复后只处理新消息。');
  if (S.wiring && S.wiring !== 'ready') add('bad', ...(WIRE[S.wiring] || ['未连接 QQ', '无法接收消息。']), 'system');
  else if (!S.connected) add('bad', 'QQ 连接已断开', NET[S.connection] || '无法接收消息。', 'system');
  else if (S.connection === 'clock_wrong') add('bad', '电脑时间不准', '收到的消息被当作旧消息，不会回复。请在系统设置中校准时间。', 'system');
  if (link?.status === 'node_missing' && link.selected === 'api') add('warn', '正在使用付费接口', '未找到 Node.js，ChatGPT 订阅不可用。', 'model');
  else if (link?.status === 'node_missing') add('bad', 'ChatGPT 订阅不可用', link.message, 'model');
  else if (link && link.available === false) add('bad', '模型未连接', '可以接收消息，但无法生成回复。请在“模型”中检查。', 'model');
  else if (link?.selected === 'blocked') add('bad', '模型未授权', '可以接收消息，但无法生成回复。请在“模型”中登录或更换线路。', 'model');
  if (halted(u)) add('bad', '每日额度为 0', '已停止所有回复。可在“用量”中调高额度。', 'usage');
  else if (drained(u)) add('bad', '今日额度已用完', `${reset} 恢复。在此之前不会回复。`, 'usage');
  else if (u.quiet) add('warn', '今日额度即将用完', `已停止主动发言，${reset} 恢复。`);
  if (S.connected && !S.paused && S.rooms?.some(r => r.error)) add('warn', '部分群消息处理失败', '可能遗漏了几条消息。');
  for (const name of [S.alarm].flat().filter(x => ALARM[x])) add('warn', ALARM[name], '其他功能不受影响。可重新启动后再试。', 'system');
  const asleep = S.schedulePhase === 'sleep';
  const mood = S.paused ? 'paused' : asleep ? 'asleep' : 'awake';
  if (found.length) return {...found[0], mood, also: found.slice(1).map(x => x.head), ways: [...new Set(found.map(x => x.go).filter(Boolean))]};
  const said = (S.rooms || []).reduce((n, r) => n + Number(r.sent || 0), 0), read = (S.rooms || []).reduce((n, r) => n + Number(r.received || 0), 0);
  if (!S.rooms?.length) return {tone: 'warn', mood, head: '暂无群聊', line: '加入群聊后，动态将显示在这里。', short: '暂无群聊', also: []};
  if (asleep) return {tone: 'ok', mood, head: '她睡着了', line: `群聊中暂不发言，私聊照常回复。${wakesAt(S) ? wakesAt(S) + ' 起床。' : ''}`, short: '睡着了', also: [], ways: ['voice']};
  if (S.fatigue?.resting) return {tone: 'ok', mood, head: '聊累了，歇会儿', line: `${clock(S.fatigue.until, zone)} 左右回来。期间只回复你和急事，其他消息等她回来再看。`, short: '在休息', also: [], ways: ['voice']};
  if (S.enabled === 0) return {tone: 'warn', mood, head: '所有群聊均已暂停', line: '私聊照常回复。', short: '所有群聊均已暂停', also: [], ways: ['chats']};
  return {tone: 'ok', mood, head: phaseText(S), line: `${feels(S) && feels(S) + '。'}今天阅读了 ${num(read)} 条消息，发言 ${num(said)} 次。`, short: phaseText(S), also: []};
}

const REASONS = {
  transport: '未连接 QQ', disconnected: 'QQ 连接中断', send_failed: 'QQ 发送失败', timeout: '模型响应超时', budget: '今日额度已用完',
  interrupted: '因重新启动而中断', stale: '消息已过期', expired: '消息已过期', invalid_output: '模型返回的内容无效', receipt_unknown: '未收到 QQ 回执，为避免重复未再发送',
  revoked: '设置已更改', unreadable: '无法读取消息内容', unauthorized: '模型未授权', images_too_large: '图片过大', invalid_image: '无法打开图片',
};
export const why = code => REASONS[code] || (/[\u4e00-\u9fff]/.test(code || '') ? code : '未记录原因');
