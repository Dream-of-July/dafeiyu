// What today's allowance is counted in: dollars where the price is known, tokens where it is not.
import {tokens} from './ui-settings-kit.mjs';

export const usd = n => n > 0 && n < .01 ? '不到 $0.01' : '$' + Number(n || 0).toFixed(2);
export const priced = u => u?.mode === 'usd';
export const tokenUse = u => u.unpriced_tokens ?? u.charged_tokens;
export const dollarUse = u => (u.usd ?? 0) + (u.usd_reserved ?? 0);
const part = (n, all) => all ? n / all : 0;

/** 0 to 1 and beyond. The service knows best, because one day can have both kinds. */
export const share = u => u.share ?? Math.max(part(u.calls, u.daily_calls), priced(u) ? part(dollarUse(u), u.daily_usd) : part(tokenUse(u), u.daily_tokens));
export const halted = u => u.daily_calls === 0 || (priced(u) ? u.daily_usd : u.daily_tokens) === 0;
export const drained = u => u.daily_calls >= 0 && (halted(u) || share(u) >= 1);
export const amount = u => priced(u) ? `已花 ${usd(u.usd)}，上限 ${usd(u.daily_usd)}` : `已用 ${tokens(tokenUse(u))}，上限 ${tokens(u.daily_tokens)}`;
/** Spent today, but at no known price. */
export const unpriced = u => priced(u) && u.unpriced_tokens > 0 ? u.unpriced_tokens : 0;
/** How much of the day's input came from the cache. Nothing when the model never reported any. */
export const hits = d => d.cached > 0 && d.cacheable > 0 ? `${Math.min(100, Math.round(d.cached / d.cacheable * 100))}%` : '';
