// Private messages in words: what became of each one, and what she went by when she answered.
import {why} from './ui-status.mjs';

/** status: [quiet line under the message, heading beside it, tone] */
const STATES = {
  thinking: ['她在看', '她正在看这条'], sending: ['她正在回', '她正在回这条'], sent: ['', '她看了，回了'],
  unknown: ['回了，QQ 没说对方收到没有', '回了，但不确定对方收到没有', 'warn'],
  silent: ['看了，没接话', '她看了，没接话'], joined: ['和后面那条一起回了', '她和后面那条一起回了'],
  skipped: ['中途停了，没回', '她还没回就停了'], limit: ['今天回满了，没回', '今天给 TA 回满了', 'warn'],
  failed: ['想回，没回成', '她想回，没回成', 'bad'], stopped: ['TA 让她别回了', 'TA 让她别回了'],
  unsupported: ['这条她读不了，没回', '这条她读不了', 'warn'], resumed: ['TA 说可以再聊了', 'TA 说可以再聊了'],
  queued: ['在排队', '还在排队'], history: ['', '从旧版带过来的'],
};
const MORE = {
  sent: '回的话在下面。', unknown: '怕重复，她没有再发一次。', joined: 'TA 连着发了几条，她看完一起回的。', skipped: '可能是重启、暂停，或者私聊刚好关了。她不会补回。',
  limit: '每人每天有上限，可以在私聊设置里改。', stopped: 'TA 说「可以继续回复我了」，她才会再回。', resumed: '从下一条开始，她照常回。',
  unsupported: '可能是文件、语音，或者没下载下来的图。', thinking: '通常几秒到半分钟。', sending: '已经交给 QQ 了。', history: '当时没有留下记录。',
};
const PLAIN = {
  '已应声，等待查询结果': '先应了一声，再去查的。', 工具暂时不可用: '想查，当时查不了。', 沿用此人刚才在同一私聊发送的图片: '看着 TA 刚才发的图说的。',
  已核对双方私聊中的引用内容: '看了 TA 引用的那句。', 本次引用无法在双方记录中唯一核对: 'TA 引用的那句找不到了。',
};
const REDO = {note: '说了不该说的', repeat: '和刚说过的重复', long: '太长', link: '链接不对', unsupported: '说了没试过的理由', empty: '没说出结果'};
const DONE = {失败: '没成功', 暂时无法核验: '没法核对', 已核对: '核对过了'};
// Lines that only repeat the state, which is already the heading.
const REPEATS = /^(已核对发送者身份|已提交发送|已收到平台回执|没有确认送达|已遵守停止回复|已停止或本次授权|这次没有接话|今天已达到|处理失败|消息内容无法完整|对方已明确恢复|本轮跳过|已发 [01] 条)/;

function line(text) {
  if (PLAIN[text]) return PLAIN[text];
  let m;
  if (REPEATS.test(text)) return '';
  if (m = text.match(/^使用 (\d+) 行，模型 (\d+) 毫秒$/)) return `看了前面 ${m[1]} 条，想了 ${(m[2] / 1000).toFixed(1)} 秒。`;
  if (m = text.match(/^已发 (\d+) 条$/)) return `分 ${m[1]} 句发的。`;
  if (m = text.match(/^刚才用了(.+?)(，没查成)?$/)) return m[2] ? `用「${m[1]}」去查，没查成。` : `先用「${m[1]}」查了一下。`;
  if (m = text.match(/^模型失败：(.+)$/)) return `有一次没想出来：${why(m[1])}。`;
  if (m = text.match(/^回复无效：(.+)$/)) return `写过一版没用上：${REDO[m[1]] || '写得不对'}。`;
  if (/^后续消息中止：/.test(text)) return '后面还有话，没发完。';
  if (m = text.match(/^(\d+) 张图片读取失败/)) return `有 ${m[1]} 张图没读出来。`;
  if (m = text.match(/^本机等待 (\d+) 毫秒/)) return `隔了 ${(m[1] / 1000).toFixed(1)} 秒才发。`;
  if (m = text.match(/^(.{1,16}) · (.+)$/)) return `${m[1]}${DONE[m[2]] ? '，' + DONE[m[2]] : ''}。`;
  return /[\u4e00-\u9fff]/.test(text) ? text : '';
}
/** The kept lines in words. The tool named first is listed once more by the server, so that repeat is left out. */
export function basis(item) {
  const list = (item.basis || []).filter(x => typeof x === 'string'), used = list.map(x => x.match(/^刚才用了(.+?)(，没查成)?$/)?.[1]).find(Boolean);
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
    const lost = !x.recalled && !x.images?.length && /\[图片\]/.test(text), body = text.replace(/\s*\[图片\]\s*/g, ' ').trim();
    return {...x, mid: n ? id + '-' + n : id, body: lost ? body : text, lost,
      parts: lost ? [...(x.parts || []), {kind: 'image', label: '图片', detail: '私聊里的图不留底'}] : x.parts,
      ...(x.side === 'human' ? {speaker: 'them', name: contact.name, avatar: contact.avatar} : {})};
  });
  return lines.map((x, i) => {
    const [quiet, head, tone] = x.side === 'human' ? STATES[joined(lines, i) ? 'joined' : x.status] || [] : [];
    return {...x, quiet, head, tone, more: MORE[joined(lines, i) ? 'joined' : x.status] || ''};
  });
}
