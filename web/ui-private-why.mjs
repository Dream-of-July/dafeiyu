// Private messages in words: what became of each one, and what she went by when she answered.
import {why} from './ui-status.mjs';

/** status: [quiet line under the message, heading beside it, tone] */
const STATES = {
  thinking: ['正在阅读', '正在阅读此消息'], sending: ['正在回复', '正在回复此消息'], sent: ['', '已阅读并回复'],
  unknown: ['已回复，送达状态未知', '已回复，但无法确认是否送达', 'warn'],
  silent: ['已阅读，未回复', '已阅读，未回复'], joined: ['已合并回复', '已与后续消息一并回复'],
  skipped: ['已中断，未回复', '回复前已中断'], limit: ['今日已达上限，未回复', '今日回复已达上限', 'warn'],
  failed: ['回复失败', '回复失败', 'bad'], budget: ['今日用量已达上限，未回复', '今日用量已达上限', 'warn'], stopped: ['对方要求停止回复', '对方要求停止回复'],
  unsupported: ['无法读取，未回复', '无法读取此消息', 'warn'], resumed: ['对方允许恢复回复', '对方允许恢复回复'],
  queued: ['排队中', '正在排队'], history: ['', '导入的历史消息'],
};
const MORE = {
  sent: '回复内容显示在下方。', unknown: '为避免重复，未再次发送。', joined: '对方连续发送了多条消息，已一并回复。', skipped: '可能是由于重新启动、暂停或关闭了私聊。此消息不会补回。',
  limit: '可在私聊设置中更改每人每天的上限。', stopped: '对方发送“可以继续回复我了”后恢复回复。', resumed: '从下一条消息开始正常回复。',
  budget: '群聊和私聊均已暂停回复。可在“用量”中提高上限，或等待每日重置。',
  unsupported: '可能是文件、语音或未能下载的图片。', thinking: '通常需要几秒到 30 秒。', sending: '已提交给 QQ。', history: '没有详细记录。',
};
const PLAIN = {
  '已应声，等待查询结果': '先确认收到，再进行查询。', 工具暂时不可用: '查询工具暂时不可用。', 沿用此人刚才在同一私聊发送的图片: '参考了对方刚才发送的图片。',
  已核对双方私聊中的引用内容: '参考了对方引用的消息。', 本次引用无法在双方记录中唯一核对: '找不到对方引用的消息。',
};
const REDO = {note: '包含不当内容', repeat: '与之前的回复重复', long: '内容过长', link: '链接无效', unsupported: '原因未经验证', empty: '未说明结果'};
const DONE = {失败: '失败', 暂时无法核验: '无法核实', 已核对: '已核实'};
// Lines that only repeat the state, which is already the heading.
const REPEATS = /^(已核对发送者身份|已提交发送|已收到平台回执|没有确认送达|已遵守停止回复|已停止或本次授权|这次没有接话|今天已达到|处理失败|消息内容无法完整|对方已明确恢复|本轮跳过|已发 [01] 条)/;

function line(text) {
  if (PLAIN[text]) return PLAIN[text];
  let m;
  if (REPEATS.test(text)) return '';
  if (m = text.match(/^使用 (\d+) 行，模型 (\d+) 毫秒$/)) return `阅读了 ${m[1]} 条消息，用时 ${(m[2] / 1000).toFixed(1)} 秒。`;
  if (m = text.match(/^已发 (\d+) 条$/)) return `分 ${m[1]} 条发送。`;
  if (m = text.match(/^刚才用了(.+?)(，没查成)?$/)) return m[2] ? `使用“${m[1]}”查询失败。` : `使用“${m[1]}”进行了查询。`;
  if (m = text.match(/^模型失败：(.+)$/)) return `模型请求失败：${why(m[1])}。`;
  if (m = text.match(/^回复无效：(.+)$/)) return `有一版回复未采用：${REDO[m[1]] || '内容无效'}。`;
  if (/^后续消息中止：/.test(text)) return '后续消息未发送完。';
  if (m = text.match(/^(\d+) 张图片读取失败/)) return `有 ${m[1]} 张图片无法读取。`;
  if (m = text.match(/^本机等待 (\d+) 毫秒/)) return `等待 ${(m[1] / 1000).toFixed(1)} 秒后发送。`;
  if (m = text.match(/^(.{1,16}) · (.+)$/)) return `${m[1]}${DONE[m[2]] ? '，' + DONE[m[2]] : ''}。`;
  return /[\u4e00-\u9fff]/.test(text) ? text : '';
}
// What she had on her mind when she wrote first. Nobody asked, so there is no message it answers.
const ABOUT = '想起：';
const about = x => x.side === 'self' && x.basis?.find?.(s => typeof s === 'string' && s.startsWith(ABOUT))?.slice(ABOUT.length) || '';
/** The kept lines in words. The tool named first is listed once more by the server, so that repeat is left out. */
export function basis(item) {
  const list = (item.basis || []).filter(x => typeof x === 'string' && !x.startsWith(ABOUT)), used = list.map(x => x.match(/^刚才用了(.+?)(，没查成)?$/)?.[1]).find(Boolean);
  return [...new Set(list.filter(x => !used || !x.startsWith(used + ' · ')).map(line).filter(Boolean))];
}

/** Several messages in a row are answered together; the server marks the earlier ones as silent. */
function joined(lines, i) {
  if (lines[i].status !== 'silent' || basis(lines[i]).length || (lines[i].basis || []).length > 1) return false;
  for (let n = i + 1; n < lines.length && lines[n].side === 'human' && lines[n].ts - lines[n - 1].ts < 300; n++) if (lines[n].status !== 'silent') return ['sent', 'unknown', 'sending', 'thinking'].includes(lines[n].status);
  return false;
}

/** The messages as the conversation needs them: a stable id each, and the state in words. */
export function prepare(items, contact) {
  const seen = new Map();
  const lines = items.map(x => {
    const id = x.mid || (x.side === 'self' ? 'h' : 'p') + x.ts, n = seen.get(id) || 0, text = String(x.body ?? x.text ?? '');
    seen.set(id, n + 1);
    const lost = !x.recalled && /\[图片\]/.test(text), body = text.replace(/\s*\[图片\]\s*/g, ' ').trim();
    return {...x, apart: x.side === 'self', mid: n ? id + '-' + n : id, body: lost ? body : text, lost,
      parts: lost ? [...(x.parts || []), {kind: 'image', label: '图片', detail: '无法显示'}] : x.parts,
      ...(x.side === 'human' ? {speaker: 'them', name: contact.name, avatar: contact.avatar} : {})};
  });
  return lines.map((x, i) => {
    const state = joined(lines, i) ? 'joined' : x.status === 'failed' && x.basis?.includes('模型失败：budget') ? 'budget' : x.status;
    const [quiet, head, tone] = x.side === 'human' ? STATES[state] || [] : [about(x) && ABOUT + about(x)];
    return {...x, about: about(x), quiet, head, tone, more: MORE[state] || ''};
  });
}
