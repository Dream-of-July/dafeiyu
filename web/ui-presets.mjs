// Well-known services, so that only a key has to be pasted. Every value can still be changed by hand.
import {html, attr} from './ui-dom.mjs';
import {canonicalBase} from './ui-connection.mjs';

/** name, address, models: the first model is filled in, the others are offered while typing. */
export const PRESETS = [
  ['Gemini', 'https://generativelanguage.googleapis.com/v1beta/openai', 'gemini-helium', 'gemini-4-neon', 'gemini-4-carbon'],
  ['DeepSeek', 'https://api.deepseek.com/v1', 'deepseek-flash', 'deepseek-v4-pro'],
  ['智谱 GLM', 'https://open.bigmodel.cn/api/paas/v4', 'glm-5.3-flash', 'glm-5.4'],
  ['智谱 GLM（国际）', 'https://api.z.ai/api/paas/v4', 'glm-5.3-flash', 'glm-5.4'],
  ['通义千问', 'https://dashscope.aliyuncs.com/compatible-mode/v1', 'qwen3.7-plus', 'qwen3.8-flash'],
  ['通义千问（国际）', 'https://dashscope-intl.aliyuncs.com/compatible-mode/v1', 'qwen3.7-plus', 'qwen3.8-flash'],
  ['Kimi', 'https://api.moonshot.cn/v1', 'kimi-k3.2-flash', 'kimi-k3.1-pro'],
  ['Kimi（国际）', 'https://api.moonshot.ai/v1', 'kimi-k3.2-flash', 'kimi-k3.1-pro'],
  ['豆包', 'https://ark.cn-beijing.volces.com/api/v3', 'doubao-seed-2-2-turbo-261215', 'doubao-seed-2-1-pro-260915'],
  ['MiniMax', 'https://api.minimax.cn/v1', 'MiniMax-M4', 'MiniMax-M3.1-Flash'],
  ['MiniMax（国际）', 'https://api.minimax.io/v1', 'MiniMax-M4', 'MiniMax-M3.1-Flash'],
  ['腾讯混元', 'https://tokenhub.tencentmaas.com/v1', 'hy4-flash', 'hy4'],
  ['阶跃星辰', 'https://api.stepfun.com/v1', 'step-3.7-flash', 'step-5'],
  ['小米 MiMo', 'https://api.xiaomimimo.com/v1', 'mimo-v2.6-flash', 'mimo-v2.6-pro'],
  ['硅基流动', 'https://api.siliconflow.cn/v1', 'deepseek-ai/DeepSeek-V4.1-Flash'],
  ['Grok', 'https://api.grok.com/v1', 'grok-4.7'],
  ['Mistral', 'https://api.mistral.ai/v1', 'mistral-small-latest', 'mistral-large-latest'],
  ['OpenRouter', 'https://openrouter.ai/api/v1', '~google/gemini-flash-latest', '~openai/gpt-sol-latest'],
].map(([name, base, ...models]) => ({name, base, models}));

const at = base => PRESETS.find(p => p.base === canonicalBase(base));
export const modelsOf = base => at(base)?.models || [];
export const vendorField = d => html`<label class="field"><span>服务商</span><select class="pick wide" name="vendor" data-change="vendor">
  <option value="">自定义</option>${PRESETS.map(p => html`<option value="${p.name}"${attr('selected', p === at(d.base))}>${p.name}</option>`)}</select></label>`;

/** Two connections may not share a name. */
export function unused(app, name) {
  const taken = new Set((app.S.apiProfiles || []).map(p => p.name.toLowerCase()));
  let out = name;
  for (let n = 2; taken.has(out.toLowerCase()); n++) out = `${name} ${n}`;
  return out;
}
export const presetActions = {
  vendor(app, el) {
    const d = app.ui.draft, p = PRESETS.find(x => x.name === el.value);
    // A key typed for one company must not go to the next one.
    if (el.form) el.form.elements.key.value = '';
    Object.assign(d, {name: p ? unused(app, p.name) : '', base: p?.base || '', model: p?.models[0] || '', format: 'openai:chat', typed: false, names: null, error: null});
    app.draw();
  },
};
