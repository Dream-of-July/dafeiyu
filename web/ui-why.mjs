// What the service noted about one message in a group, said the way the owner would read it.
const SEEN = {翻群: '她自己翻群时看到的', 接着聊: '顺着刚才的话往下看的', 有人叫她: '有人叫她', 有人提到她: '有人提到她', 醒后补看: '睡醒后补看的', 群里安静: '群里安静了一阵', 大家在刷同一句: '大家在刷同一句'};
// Internal steps, and facts that the panel already shows in another place.
const SKIP = /^(整轮流程|writer|语气 · 未重写|检索策略|准备上文)|^(触发原话|未找到|没有可核对|未匹配|已发送，收到|已提供发言者|使用了本群学习)|没有留下记录/;

/** One note as a sentence, or nothing when it tells the owner nothing. */
export function plain(note) {
  let text = String(note ?? '').trim(), m;
  if (!text || SKIP.test(text)) return '';
  if (m = text.match(/^(.+?) · 看了(\d+)行 · ([\d.]+)秒(?: · (.+))?$/)) return `${SEEN[m[1]] || m[1]}，看了前面 ${m[2]} 条，想了 ${m[3]} 秒${m[4] ? '，' + m[4] : ''}。`;
  if (m = text.match(/^(.+?) · 自评(\d)分$/)) return `${m[1]}，自己打了 ${m[2]} 分。`;
  if (m = text.match(/^群聊主线 · \w+ · (.+)$/)) return `接的话题：${m[1]}。`;
  if (m = text.match(/^自主搜索 · .*?(\d+) 条来源/)) return `上网搜了，看了 ${m[1]} 条结果。`;
  if (m = text.match(/^([^·]{2,12}) · (?:.+ · )?取到 (\d+) 条$/)) return `先用「${m[1]}」翻到 ${m[2]} 条。`;
  text = text.replaceAll('大肥鱼', '她').replaceAll('本轮', '这轮').replace(/ · /g, '，');
  return /[\u4e00-\u9fff]/.test(text) ? text + (/[。！？!?…]$/.test(text) ? '' : '。') : '';
}
export const reasons = (...notes) => [...new Set(notes.flat().map(plain).filter(Boolean))];
