// Dollars where the price is known, tokens where it is not, and never one mistaken for the other.
import assert from 'node:assert/strict';
import usage from '../web/ui-usage.mjs';
import {amount, drained, halted, share, usd} from '../web/ui-spend.mjs';

const now = Date.UTC(2026, 11, 29, 3) / 1000;
const old = {calls: 10, daily_calls: 100, charged_tokens: 400, daily_tokens: 1000};
const paid = {...old, mode: 'usd', usd: 2.5, daily_usd: 10, unpriced_tokens: 0, share: .25};
const day = (n, more) => ({day: `2026-12-2${n}`, calls: 1, tokens: 900000, chat: 900000, notes: 0, other: 0, ...more});
const make = (u, days, link) => {
  const app = {S: {usage: u, settings: {daily: 100, tokens: 1000}, modelLink: link}, now, zone: 'Asia/Shanghai', ui: {}, history: {days}, note: () => ({}), draw() {}, refresh() {},
    saved: [], asked: [], confirm: async q => { app.asked.push(q); return false; }, save: async (...x) => { app.saved.push(x); return true; }};
  return app;
};
const page = app => String(usage.view(app).body);
const has = (text, ...parts) => parts.forEach(p => assert(text.includes(p), p));

assert.deepEqual([usd(0), usd(.004), usd(1.234)], ['$0.00', '不到 $0.01', '$1.23']);
// A service from before this version sends no mode and no share.
assert.equal(share(old), .4); assert.equal(halted(old), false); assert.equal(drained({}), false);
assert(drained({...old, charged_tokens: 1000})); assert(halted({...old, daily_tokens: 0}));
// A token limit of zero does not stop a priced model, and a dollar limit of zero does not stop an unpriced one.
assert(!halted({...paid, daily_tokens: 0})); assert(halted({...paid, daily_usd: 0})); assert(!halted({...old, mode: 'tokens', daily_usd: 0}));
assert(drained({...paid, share: 1}));
assert.equal(share({...paid, share: undefined, usd_reserved: .5, charged_tokens: 2000, unpriced_tokens: 1000}), .3);
const tokenDay = {...old, mode: 'tokens', charged_tokens: 2000, unpriced_tokens: 200, usd: 10, daily_usd: 10};
assert.equal(share(tokenDay), .2);
assert.equal(amount(tokenDay), amount({...old, charged_tokens: 200}));
has(amount(paid), '已花 $2.50', '上限 $10.00'); has(amount(old), 'Token');

const mixed = [day(7, {usd: null}), day(8, {usd: 1.5, usd_chat: 1.5, usd_notes: 0, usd_other: 0, unpriced: 42000}), day(9, {usd: 2.5, usd_chat: 2.5, usd_notes: 0, usd_other: 0, unpriced: 0})];
let app = make(paid, mixed), text = page(app);
has(text, '今日已用 25%', '已花 $2.50，上限 $10.00', '没有金额记录', 'settings.usd');
assert(!text.includes('settings.tokens'), 'the token limit is hidden while every call has a price');
app.ui.day = 1; has(page(app), '$1.50', '4.2 万 Token 无法计价');
usage.actions.unit(app, {value: 'tokens'}); has(page(app), '90 万 Token');
has(page(make({...paid, unpriced_tokens: 42000}, mixed)), '4.2 万 Token 无法计价', '无法计价的 Token');

// The share read back from the cache, only on days when the model reported some.
app = make(paid, [day(7, {cached: null, cacheable: null}), day(8, {cached: 0, cacheable: 500}), day(9, {cached: 660, cacheable: 1000})]);
has(page(app), '缓存命中 66%'); app.ui.day = 1; assert(!page(app).includes('缓存命中 ')); app.ui.day = 0; assert(!page(app).includes('缓存命中 '));

// Tokens again, with the reason.
text = page(make({...old, mode: 'tokens'}, [day(9)], {selected: 'subscription'}));
has(text, '订阅不按用量收费', 'Token 用量'); assert(!text.includes('$'));
has(page(make({...old, mode: 'tokens'}, [day(9)], {selected: 'api'})), '无法读取当前模型的价格');
text = page(make(old, [day(9)])); assert(!text.includes('无法读取') && !text.includes('$'));

has(page(make({...paid, rate: {model: 'deepseek-flash', period: 'peak', until: now + 3600}}, mixed)), '高峰价', '后降为一半');
has(page(make({...paid, rate: {model: 'deepseek-flash', period: 'off', until: now + 3600}}, mixed)), '低谷价', '后翻倍');
assert(!page(make({...paid, rate: null}, mixed)).includes('当前价格'));

app = make(paid, mixed);
await usage.actions.usd(app, {value: '2'}); has(app.asked[0].text, '已用 $2.50', '新的上限 $2.00'); assert.equal(app.saved.length, 0);
await usage.actions.usd(app, {value: '20'}); assert.deepEqual(app.saved, [['settings.usd', 20]]);
app = make(tokenDay, mixed);
await usage.actions.tokens(app, {value: '500'});
assert.deepEqual(app.saved, [['settings.tokens', 500]]);
app = make({...paid, unpriced_tokens: 1000}, mixed);
await usage.actions.tokens(app, {value: '0'});
assert.deepEqual(app.saved, [['settings.tokens', 0]]);
app = make({...paid, usd_reserved: 1}, mixed);
await usage.actions.usd(app, {value: '3'});
assert.equal(app.asked.length, 1);
console.log('Spending checks passed.');
