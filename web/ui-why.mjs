// What the service noted about one message in a group, said the way the owner would read it.
const SEEN = {翻群: '主动查看群聊', 接着聊: '继续当前对话', 有人叫她: '有人叫她', 有人提到她: '有人提到她', 醒后补看: '醒来后查看', 群里安静: '群聊安静了一段时间', 大家在刷同一句: '群友在复读同一句话'};
// Internal steps, and facts that the panel already shows in another place.
const SKIP = /^(整轮流程|writer|语气 · 未重写|检索策略|准备上文)|^(触发原话|未找到|没有可核对|未匹配|已发送，收到|已提供发言者|使用了本群学习)|没有留下记录/;

/** One note as a sentence, or nothing when it tells the owner nothing. */
export function plain(note) {
  let text = String(note ?? '').trim(), m;
  if (!text || SKIP.test(text)) return '';
  if (m = text.match(/^(.+?) · 看了(\d+)行 · ([\d.]+)秒(?: · (.+))?$/)) return `${SEEN[m[1]] || m[1]}，阅读了 ${m[2]} 条消息，用时 ${m[3]} 秒${m[4] ? '，' + m[4] : ''}。`;
  if (m = text.match(/^(.+?) · 自评(\d)分$/)) return `${m[1]}，自评 ${m[2]} 分。`;
  if (m = text.match(/^群聊主线 · \w+ · (.+)$/)) return `话题：${m[1]}。`;
  if (m = text.match(/^自主搜索 · .*?(\d+) 条来源/)) return `联网搜索，参考了 ${m[1]} 条结果。`;
  if (m = text.match(/^([^·]{2,12}) · (?:.+ · )?取到 (\d+) 条$/)) return `使用“${m[1]}”找到 ${m[2]} 条记录。`;
  text = text.replaceAll('大肥鱼', '她').replaceAll('本轮', '本次').replace(/ · /g, '，');
  return /[\u4e00-\u9fff]/.test(text) ? text + (/[。！？!?…]$/.test(text) ? '' : '。') : '';
}
/** The name she goes by now, which an owner can change, reads like the usual one. */
export const named = (notes, name) => notes.map(note => name?.length > 1 ? String(note ?? '').replaceAll(name, '大肥鱼') : note);
export const reasons = (...notes) => [...new Set(notes.flat().map(plain).filter(Boolean))];
