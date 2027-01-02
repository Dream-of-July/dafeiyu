// The whole workbench in a real browser, on synthetic data. Run it before every release: node tests/check_ui_routes.mjs
// Needs Playwright and Chrome (PLAYWRIGHT_MODULE, CHROMIUM_PATH). OUT=<folder> keeps pictures, ONLY=layout|actions|first runs one part.
import assert from 'node:assert/strict';
import {spawn} from 'node:child_process';
import {createRequire} from 'node:module';
import {createInterface} from 'node:readline';
import {existsSync} from 'node:fs';
import {homedir} from 'node:os';
import {join} from 'node:path';
import {HER, SETTINGS, title, resolve, settle} from '../web/ui-router.mjs';

const require = createRequire(import.meta.url);
const bundled = join(homedir(), '.cache/codex-runtimes/codex-primary-runtime/dependencies/node/node_modules/playwright');
const {chromium} = require(process.env.PLAYWRIGHT_MODULE || (existsSync(bundled) ? bundled : 'playwright'));
const chrome = '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome';
const half = process.env.ONLY || '';
const browser = await chromium.launch({executablePath: process.env.CHROMIUM_PATH || (existsSync(chrome) ? chrome : undefined),
  args: ['--disable-background-networking', '--disable-component-update', '--no-first-run', '--disable-sync']});
const running = [], failures = [];
const fail = (where, what) => { failures.push(where + ': ' + what); };

async function serve(scenario) {
  const child = spawn(process.env.PYTHON || 'python3.12', ['-B', 'scripts/ui_preview.py', '--port', '0', '--scenario', scenario], {cwd: new URL('../', import.meta.url), stdio: ['ignore', 'pipe', 'inherit']});
  running.push(child);
  return (await createInterface({input: child.stdout})[Symbol.asyncIterator]().next()).value.trim().split(/\s+/).at(-1);
}
async function open(base, options = {}) {
  const context = await browser.newContext({serviceWorkers: 'block', reducedMotion: 'reduce', ...options}), page = await context.newPage();
  const errors = [];
  page.setDefaultTimeout(5000);
  page.on('pageerror', e => errors.push(e.message));
  page.on('console', m => { if (m.type() === 'error') errors.push(m.text()); });
  await page.route('**/*', r => {
    const url = r.request().url();
    if (url.startsWith(base) && !url.startsWith(base + 'api/') || url.startsWith('data:')) return r.continue();
    errors.push('unexpected request ' + url);
    return r.abort();
  });
  return {page, errors, context};
}
async function visit(page, base, hash) {
  if (!page.url().startsWith(base)) { await page.goto(base + '#' + hash); await page.waitForSelector('#nav a', {state: 'attached'}); } else await page.evaluate(h => { location.hash = h; }, hash);
  await page.waitForFunction(() => document.querySelector('#body') && !document.querySelector('#body .boot:has(.spin)'));
  // Pages fill in as answers arrive, so wait until nothing has moved for a while.
  await page.evaluate(async () => {
    const shape = () => [...document.querySelectorAll('#app *')].reduce((sum, e) => sum + e.offsetTop * 3 + e.offsetHeight, 0) + ':' + document.querySelectorAll('.spin').length;
    for (let last = '', same = 0, n = 0; same < 3 && n < 60; n++) { await new Promise(r => setTimeout(r, 60)); const now = shape(); same = now === last ? same + 1 : 0; last = now; }
  });
}

/** Text against the pixels that are really behind it: glass and pictures have no background colour to read. */
async function lowContrast(page) {
  // What is still fading in is not there yet, and on a busy Mac that takes longer.
  await page.waitForFunction(() => !document.getAnimations().some(a => a.playState === 'running' && a.timeline === document.timeline && a.effect.getComputedTiming().endTime !== Infinity));
  const texts = await page.evaluate(() => {
    const out = [], seen = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT), top = new Map();
    for (let n; n = seen.nextNode();) {
      const el = n.parentElement;
      if (!n.data.trim() || el.closest('svg, .pic:has(img), .pic:has(svg), :disabled, [aria-disabled=true], .vh, script, style, [hidden]')) continue;
      const css = getComputedStyle(el);
      if (css.visibility === 'hidden' || !el.checkVisibility({opacityProperty: true, visibilityProperty: true})) continue;
      const range = document.createRange(); range.selectNodeContents(n);
      const r = [...range.getClientRects()].find(r => r.width > 3 && r.height > 3);
      if (!r || r.top < 0 || r.left < 0 || r.bottom > innerHeight || r.right > innerWidth) continue;
      // Only what is really in view: not half under an edge or another surface.
      const shown = y => { const hit = document.elementFromPoint(r.left + r.width / 2, y); return hit && (el.contains(hit) || css.pointerEvents === 'none' && hit.contains(el)); };
      if (![r.top + 2, r.top + r.height / 2, r.bottom - 2].every(shown)) continue;
      let alpha = 1; for (let p = el; p; p = p.parentElement) alpha *= Number(getComputedStyle(p).opacity);
      const size = parseFloat(css.fontSize), big = size >= 24 || size >= 18.6 && Number(css.fontWeight) >= 700;
      out.push({x: r.left, y: r.top, w: r.width, h: r.height, color: css.color, alpha, need: big ? 3 : 4.5, text: n.data.trim().slice(0, 18), name: el.className && typeof el.className === 'string' ? el.className : el.tagName.toLowerCase()});
    }
    return out;
  });
  const hide = await page.addStyleTag({content: '*, *::placeholder { color: transparent !important; -webkit-text-fill-color: transparent !important; text-shadow: none !important; transition: none !important; caret-color: transparent !important; }'});
  const shot = (await page.screenshot({scale: 'css'})).toString('base64');
  await hide.evaluate(el => el.remove());
  return page.evaluate(async ({texts, shot}) => {
    const img = new Image(); img.src = 'data:image/png;base64,' + shot; await img.decode();
    const ctx = new OffscreenCanvas(img.width, img.height).getContext('2d', {willReadFrequently: true}); ctx.drawImage(img, 0, 0);
    const dot = new OffscreenCanvas(1, 1).getContext('2d', {willReadFrequently: true});
    const light = ([r, g, b]) => [r, g, b].map(v => (v /= 255) <= .04045 ? v / 12.92 : ((v + .055) / 1.055) ** 2.4).reduce((s, v, i) => s + v * [.2126, .7152, .0722][i], 0);
    const bad = [];
    for (const t of texts) {
      dot.clearRect(0, 0, 1, 1); dot.fillStyle = t.color; dot.fillRect(0, 0, 1, 1);
      const [r, g, b, a] = dot.getImageData(0, 0, 1, 1).data, alpha = a / 255 * t.alpha, ratios = [];
      for (let i = 0; i < 24; i++) {
        const back = ctx.getImageData(Math.min(img.width - 1, t.x + t.w * ((i % 8) + .5) / 8), Math.min(img.height - 1, t.y + t.h * (Math.floor(i / 8) + .5) / 3), 1, 1).data;
        const one = light([r, g, b].map((v, k) => v * alpha + back[k] * (1 - alpha))), two = light(back);
        ratios.push((Math.max(one, two) + .05) / (Math.min(one, two) + .05));
      }
      const low = ratios.sort((x, y) => x - y)[4];
      if (low < t.need) bad.push(`${t.text} [${t.name}] ${low.toFixed(1)}`);
    }
    return [...new Set(bad)];
  }, {texts, shot});
}

const ROUTES = ['home', 'chat/90000', 'private', ...HER.map(([id]) => 'her/' + id), 'skills', 'skills/chat', 'skills/chat/' + '1'.padStart(24, '0'), 'skills/known', 'skills/more', ...SETTINGS.map(([id]) => 'settings/' + id)];
const SIZES = [[1440, 900], [1024, 720], [768, 1024], [390, 844]];

async function layout() {
  const base = await serve('full');
  for (const [width, height] of SIZES) await Promise.all(['light', 'dark'].map(async scheme => {
    const {page, errors, context} = await open(base, {viewport: {width, height}, colorScheme: scheme, hasTouch: width < 800, isMobile: width < 800});
    for (const route of width < 800 ? [...ROUTES, 'chat', 'her', 'settings'] : ROUTES) {
      const where = `${route} ${width} ${scheme}`;
      try {
        await visit(page, base, route);
        const seen = await page.evaluate(() => {
          const ids = [...document.querySelectorAll('[id]')].map(e => e.id), vis = e => e.checkVisibility() && e.getClientRects().length;
          return {
            headings: [...document.querySelectorAll('h1')].filter(vis).map(e => e.textContent.trim()), wide: Math.max(document.documentElement.scrollWidth - innerWidth, ...[...document.querySelectorAll('#main, #list, #side')].filter(vis).map(e => e.scrollWidth - e.clientWidth)),
            thread: !!document.querySelector('.thread'), twice: ids.filter((id, i) => ids.indexOf(id) !== i), current: [...document.querySelectorAll('#nav [aria-current], #tabs [aria-current]')].filter(vis).length,
            nameless: [...document.querySelectorAll('#app button, #app a[href], #app input, #app select, #app textarea, #tabs a')].filter(vis).filter(e => !(e.getAttribute('aria-label') || e.textContent.trim() || e.title || e.closest('label')?.textContent.trim() || e.labels?.length)).map(e => e.outerHTML.slice(0, 90)),
            small: innerWidth > 799 ? [] : [...document.querySelectorAll('#app button, #app a[href], #app select, #tabs a, #app input:not([type=radio])')].filter(vis).filter(e => {
              const r = e.getBoundingClientRect(), around = getComputedStyle(e, '::after'), grow = around.position === 'absolute' && around.content !== 'none' ? Math.max(0, -parseFloat(around.top) - parseFloat(around.bottom)) || 0 : 0;
              const row = e.closest('label'); return !e.closest('.thread') && Math.max(r.height + grow, row ? row.getBoundingClientRect().height : 0) < 43.5;
            }).map(e => `${(e.className || e.tagName).toString().slice(0, 30)} "${(e.getAttribute('aria-label') || e.textContent).trim().slice(0, 14)}" ${Math.round(e.getBoundingClientRect().height)}`),
            squeezed: [...document.querySelectorAll('#body .row > .main')].filter(vis).filter(e => e.textContent.trim().length > 3 && e.clientWidth < 40 && parseFloat(getComputedStyle(e).fontSize)).map(e => e.textContent.trim().slice(0, 14)),
            leaks: (document.body.innerText.match(/undefined|\[object |NaN|null\b|Invalid Date/g) || []),
          };
        });
        if (seen.headings.length !== 1) fail(where, 'headings ' + JSON.stringify(seen.headings));
        else if (!['chat', 'home'].includes(route.split('/')[0]) && !/^skills\/chat\/./.test(route) && seen.headings[0] !== title(settle(resolve(route), width >= 800))) fail(where, 'heading ' + seen.headings[0]);
        if (seen.wide > 1) fail(where, `scrolls sideways by ${seen.wide}`);
        if (seen.twice.length) fail(where, 'same id twice ' + seen.twice);
        if (seen.current < 1 && !(width < 800 && seen.thread)) fail(where, 'nothing marked as current');
        if (seen.nameless.length) fail(where, 'no name ' + seen.nameless.join(' '));
        if (seen.small.length) fail(where, 'small targets ' + [...new Set(seen.small)].join('; '));
        if (seen.squeezed.length) fail(where, 'no room for words ' + seen.squeezed.join('; '));
        if (seen.leaks.length) fail(where, 'raw values ' + seen.leaks);
        const dim = await lowContrast(page);
        if (dim.length) fail(where, 'contrast ' + dim.join('; '));
        if (process.env.OUT) await page.screenshot({path: join(process.env.OUT, `${route.replaceAll('/', '-')}-${width}-${scheme}.png`)});
      } catch (e) { fail(where, e.message.split('\n')[0]); }
      for (const e of errors.splice(0)) fail(where, e);
    }
    await context.close();
  }));
  // The sky changes with her clock, and so does what is written on it.
  await Promise.all([['live', [0, 4, 8, 10, 12, 16, 20]], ['asleep', [0]], ['quiet', [0]], ['many', [0]], ['empty', [0]], ['setup', [0]], ['update', [0]]].map(async ([scenario, hours]) => {
    const at = scenario === 'full' ? base : await serve(scenario);
    for (const [width, height] of [[1440, 900], [390, 844]]) {
      const {page, errors, context} = await open(at, {viewport: {width, height}, hasTouch: width < 800, isMobile: width < 800});
      await visit(page, at, 'home');
      for (const h of hours) {
        await page.evaluate(h => { window.day0 ??= app.S.now; localView.now = window.day0 + h * 3600; return app.refresh(); }, h);
        for (const route of ['home', 'her/persona']) {
          await visit(page, at, route);
          const dim = await lowContrast(page);
          if (dim.length) fail(`${scenario} +${h}h ${route} ${width}`, 'contrast ' + dim.join('; '));
        }
      }
      if (scenario !== 'live') for (const route of ROUTES.filter(r => !['empty', 'setup'].includes(scenario) || !r.startsWith('chat/'))) {
        await visit(page, at, route).catch(e => fail(`${scenario} ${route} ${width}`, e.message.split('\n')[0]));
        const wide = await page.evaluate(() => document.documentElement.scrollWidth - innerWidth);
        if (wide > 1) fail(`${scenario} ${route} ${width}`, `scrolls sideways by ${wide}`);
      }
      for (const e of errors.splice(0)) fail(`${scenario} ${width}`, e);
      await context.close();
    }
  }));
}

/** From a workbench without settings to a finished one, and one official update. */
async function first() {
  const at = await serve('setup'), {page, errors, context} = await open(at, {viewport: {width: 1280, height: 860}});
  const head = text => page.waitForFunction(t => document.querySelector('.hero h2')?.textContent === t, text);
  const sent = route => page.evaluate(r => window.sent.filter(x => x[0] === r).map(x => x[1]), route);
  const dim = async where => { const seen = await lowContrast(page); if (seen.length) fail(where, 'contrast ' + seen.join('; ')); };
  try {
    await visit(page, at, 'home');
    await head('选择她的形象');
    await page.click('.cast-one[data-arg=dragon]');
    await dim('setup who');
    await page.click('[data-do=setup-pick]'); await head('连接 QQ');
    assert.deepEqual(await sent('character-activate'), [{id: 'dragon'}]);
    assert.deepEqual(await sent('character-to-qq'), [], 'no QQ account is connected yet');
    await dim('setup 1');
    await page.getByText('更改地址').click();
    await page.fill('[name=url]', 'ws://192.168.1.2:3001/'); await page.click('.setup form .go');
    await page.getByText('请输入以 ws://127.0.0.1: 开头的地址。').waitFor();
    assert.deepEqual(await sent('setup-connect'), []);
    await page.fill('[name=url]', 'ws://127.0.0.1:3001/'); await page.fill('.setup [name=token]', 'wrong'); await page.click('.setup form .go');
    await page.getByText('口令不正确。').waitFor();
    await page.fill('.setup [name=token]', 'secret-word'); await page.click('.setup form .go');
    await head('选择主人');
    assert(!(await page.content()).includes('secret-word') && !await page.evaluate(() => JSON.stringify([app.setup, app.found, app.choice]).includes('secret-word')), 'the password stays in no state');
    assert(!await page.locator('#nav, #tabs').locator('visible=true').count(), 'nothing but the setup is offered');
    await page.click('[data-do=setup-next]'); await page.getByText('请选择主人。').waitFor();
    await page.fill('[data-input=setup-find-owner]', '星河'); await page.getByRole('radio', {name: '星河'}).check();
    assert.equal(await page.inputValue('[name=name]'), '星河');
    await dim('setup 2');
    await page.click('[data-do=setup-next]'); await head('选择群聊');
    await page.click('[data-do=setup-save]'); await page.getByText('请至少选择一个群聊。').waitFor();
    await page.getByRole('checkbox', {name: '周末散步社'}).check();
    await page.click('[data-do=setup-save]'); await page.getByText('请确认没有其他机器人在使用这个 QQ。').waitFor();
    await page.locator('[data-change=setup-sole]').check();
    await dim('setup 3');
    await page.click('[data-do=setup-save]'); await head('正在重新启动');
    assert.deepEqual(await sent('setup-save'), [{owner: 'friend-2', name: '星河', pronoun: 'TA', groups: ['80002'], sole: true}]);
    const ask = () => page.evaluate(async () => { (await import('/ui-setup.mjs')).setupTick(app); }); // The preview has no timers.
    await ask(); await page.waitForTimeout(300); await head('正在重新启动'); // The old process still answers.
    await page.waitForTimeout(1500); await ask(); await head('连接模型');
    await dim('setup 4');
    await page.getByRole('button', {name: '稍后再说'}).click(); await head('未连接 QQ');
  } catch (e) { fail('first setup', e.message.split('\n').slice(0, 4).join(' ')); }
  for (const e of errors) fail('first setup', e);
  await context.close();

  const news = await serve('update'), next = await open(news, {viewport: {width: 1280, height: 860}}), p = next.page;
  try {
    await visit(p, news, 'home');
    await p.evaluate(() => { app.S.restart.probation = null; localView.restart.probation = null; app.draw(); });
    await p.getByText('大肥鱼 9.1 可供更新').click();
    await p.click('[data-do=update-start]'); await p.getByText('要更新到 9.1 吗？').waitFor(); await p.click('#ask .go');
    await p.locator('[role=progressbar]').waitFor();
    await p.getByText('更新已完成。').waitFor({timeout: 12000});
    assert.deepEqual(await p.evaluate(() => window.sent.filter(x => x[0] === 'update-start').map(x => x[1])), [{version: '9.1.0'}]);
    assert.equal(await p.locator('[data-do=update-start]').count(), 0);
  } catch (e) { fail('update', e.message.split('\n').slice(0, 4).join(' ')); }
  for (const e of next.errors) fail('update', e);
  await next.context.close();
}

/** Real clicks and typing: what reaches the service, and what the page says when it refuses. */
async function actions() {
  const base = await serve('full');
  const {page, errors, context} = await open(base, {viewport: {width: 1280, height: 860}});
  const sent = async () => (await page.evaluate(() => { const out = window.sent || []; window.sent = []; return out; })).filter(([route]) => !['state', 'ws-state', 'forge-qq', 'inbox', 'private', 'person', 'persons', 'browse', 'album', 'model-options'].includes(route));
  const idle = () => page.waitForFunction(() => ![...app.notes.values()].some(n => n.busy) && !app.saving);
  const step = async (name, route, work) => {
    try { await visit(page, base, 'home'); await visit(page, base, route); await sent(); await work(); } catch (e) { fail(name, e.message.split('\n').slice(0, 6).join(' ')); await page.keyboard.press('Escape'); }
    for (const e of errors.splice(0)) fail(name, e);
  };
  const sheet = page.locator('#sheet'), ask = page.locator('#ask'), one = async () => { await idle(); const all = await sent(); assert.equal(all.length, 1, JSON.stringify(all)); return all[0]; };
  const nothing = async () => { await idle(); assert.deepEqual(await sent(), []); };

  await step('allow everywhere', 'home', async () => {
    const card = page.locator('.todo', {has: page.locator('[data-change="todo-wide"]')}).first(), before = await page.locator('.todo').count();
    assert(!await card.isVisible(), 'one line until it is opened');
    await page.locator('details.fold', {has: card}).locator('> summary').first().click();
    await card.locator('[data-change="todo-wide"]').check();
    await page.evaluate(() => app.refresh());
    assert(await card.locator('[data-change="todo-wide"]').isChecked(), 'the tick is still there after the page was drawn again');
    await card.getByRole('button', {name: '始终允许'}).click();
    const [route, body] = await one();
    assert.equal(route, 'forge-qq-confirm'); assert.equal(body.allow, true); assert.equal(body.scope, 'all');
    await page.waitForFunction(n => document.querySelectorAll('.todo').length === n - 1, before);
  });
  await step('refuse an update', 'home', async () => {
    const card = page.locator('.todo[data-key^="patch-"]').first();
    await page.locator('details.fold', {has: page.locator('.todo[data-key^="patch-"]')}).locator('> summary').first().click();
    await card.getByRole('button', {name: '拒绝'}).click();
    const [route, body] = await one();
    assert.equal(route, 'ws-update-approve'); assert.equal(body.allow, false);
  });
  await step('pause and resume', 'home', async () => {
    const now = await page.evaluate(() => app.S.paused);
    for (const paused of [!now, now]) {
      await page.locator('#body [data-do="pause"]').first().click();
      assert.equal((await one())[1].paused, paused);
      assert.equal(await page.evaluate(() => app.S.paused), paused);
    }
  });
  await step('a refused switch goes back', 'her/interests', async () => {
    const box = page.locator('[data-save="settings.share"]'), was = await box.isChecked();
    await page.evaluate(() => { window.failNext = '现在还不能改这一项。'; });
    await box.click();
    await idle();
    assert.equal(await box.isChecked(), was);
    await page.getByText('现在还不能改这一项。').waitFor();
    await sent();
    await box.click();
    assert.deepEqual((await one())[1].patch, {share: !was});
    assert.equal(await box.isChecked(), !was);
  });
  await step('try a character on, then become her', 'her/persona', async () => {
    await page.evaluate(() => { localView.connected = app.S.connected = true; app.draw(); });
    const title = page.locator('.hero h2'), news = page.locator('[data-key=qq-news]');
    for (const [id, name, place] of [['dragon', '囤囤龙', 'nest'], ['kitten', '呆呆喵', 'rooftop'], ['lady', '大小姐', 'glasshouse']]) {
      await page.click(`.cast-one[data-arg=${id}]`);
      await page.waitForFunction(p => document.documentElement.dataset.scene === p, place); // Her pictures are fetched first.
      assert.equal(await title.textContent(), name);
      await page.waitForTimeout(500);
      const seen = await lowContrast(page); assert(!seen.length, `${name}: ${seen.join('; ')}`);
    }
    await nothing(); // Only a look: the chats still have the one before.
    assert.equal(await page.evaluate(() => app.S.character.id), 'dafeiyu');
    await page.getByRole('button', {name: '切换为大小姐'}).click();
    await news.getByText('QQ 资料已更新。').waitFor();
    const [first, second] = (await sent()).filter(([r]) => !/^character(s|-qq-state)$/.test(r));
    assert.deepEqual(first, ['character-activate', {id: 'lady'}]);
    assert.deepEqual([second[0], second[1].from, second[1].avatar.slice(0, 4)], ['character-to-qq', 'dafeiyu', '/9j/']);
    await page.locator('[data-do=cast-name]').click();
    await sheet.locator('[name=name]').fill('小姐姐');
    await sheet.getByRole('button', {name: '保存'}).click();
    await page.waitForFunction(() => window.sent.some(([r]) => r === 'character-to-qq'));
    await news.getByText('QQ 资料已更新。').waitFor();
    assert.deepEqual((await sent()).find(([r]) => r === 'character-to-qq')[1], {id: 'lady'}, 'a new name leaves her picture on QQ alone');
    await page.evaluate(() => { localView.connected = false; return app.api('character-restore', {id: 'lady'}).then(() => app.api('character-activate', {id: 'dafeiyu'})).then(() => app.refresh()); });
  });
  await step('a character of one\'s own', 'her/persona', async () => {
    await page.click('.cast-one.new');
    await sheet.getByRole('button', {name: '创建'}).click();
    await sheet.getByRole('alert').getByText('请填写名字。').waitFor();
    await sheet.locator('[name=name]').fill('小团子');
    await sheet.getByRole('button', {name: '创建'}).click();
    await page.locator('.hero h2').getByText('小团子').waitFor();
    await sent();
    const file = async (button, answer) => { const [ask] = await Promise.all([page.waitForEvent('filechooser'), page.locator(button).click()]); await ask.setFiles(new URL('../web/ui-icon.png', import.meta.url).pathname); await page.waitForFunction(r => window.sent.some(x => x[0] === r), answer); await idle(); return sent(); };
    await page.locator('summary', {hasText: /^图片/}).click();
    const [[, shot]] = await file('.shots [data-do=cast-shot][data-arg=laugh]', 'character-put-picture');
    assert.deepEqual([shot.kind, shot.state, shot.data.length > 100], ['her', 'laugh', true]);
    await page.locator('summary', {hasText: 'QQ 头像'}).click();
    const saved = await file('[data-do=qq-pick]', 'character-put-picture');
    assert.deepEqual(saved.map(([r, b]) => [r, b.kind, b.state]), [['character-put-picture', 'qq', '']], 'QQ hears nothing about one that is not in use');
    await page.locator('summary', {hasText: '主题'}).click();
    await page.locator('input.tone').evaluate(el => { el.value = '#ffee00'; el.dispatchEvent(new Event('change', {bubbles: true})); });
    await idle();
    assert.equal((await one())[1].patch.theme.accent, '#ffee00');
    const seen = await lowContrast(page); assert(!seen.length, seen.join('; ')); // A pale colour is darkened behind white words.
    await page.locator('[data-do=cast-drop]').click();
    await ask.locator('.bad, .go').last().click();
    await page.waitForFunction(() => !app.cast.characters.some(c => c.name === '小团子'));
  });
  await step('edit her personality', 'her/persona', async () => {
    await page.locator('[data-do="edit"]').first().click();
    const area = sheet.locator('textarea'), first = await area.inputValue();
    await area.fill('');
    await sheet.getByRole('button', {name: '保存'}).click();
    await sheet.getByRole('alert').waitFor();
    await nothing();
    await area.fill('爱笑，说话直接。');
    await sheet.getByRole('button', {name: '保存'}).click();
    assert.deepEqual((await one())[1].patch, {persona: '爱笑，说话直接。'});
    await page.waitForFunction(() => !document.querySelector('#sheet').open);
    await page.locator('[data-do="edit"]').first().click();
    await sheet.getByRole('button', {name: '恢复默认'}).click();
    assert.notEqual(await area.inputValue(), '爱笑，说话直接。');
    assert(first.length > 0);
    await page.keyboard.press('Escape');
    await nothing();
  });
  await step('one person across groups and private chat', 'her/memory', async () => {
    const side = page.locator('#side'), card = page.locator('.people .item', {hasText: '木棉'}), section = name => side.locator('.group', {has: page.getByRole('heading', {name, exact: true})});
    assert.equal(await card.count(), 1, 'two groups and a private chat are one row');
    assert.equal(await page.locator('.people .item', {hasText: '小葵'}).count(), 2, 'a shared nickname is still two people');
    await card.click();
    await side.getByText('周末也要早起的木棉花').first().waitFor();
    const {id} = await page.evaluate(() => app.ui.member);
    await section('印象').getByRole('button', {name: '删除“跑步”'}).click();
    await ask.getByRole('button', {name: '取消'}).click();
    await nothing();
    await section('印象').getByRole('button', {name: '删除“跑步”'}).click();
    await ask.getByRole('button', {name: '删除'}).click();
    assert.deepEqual(await one(), ['person-card', {id, op: 'drop', field: 'into', value: '跑步'}]);
    await side.getByRole('button', {name: '删除“跑步”'}).waitFor({state: 'detached'});
    await section('印象').getByRole('button', {name: '添加'}).click();
    await side.getByLabel('新昵称').fill('阿棉');
    await side.getByLabel('新昵称').press('Enter');
    assert.deepEqual(await one(), ['person-card', {id, op: 'name-add', value: '阿棉'}]);
    await side.getByRole('button', {name: '平时叫 TA“阿棉”'}).click();
    assert.deepEqual(await one(), ['person-card', {id, op: 'name-use', value: '阿棉'}]);
    await section('印象').getByRole('button', {name: '编辑'}).click();
    assert.equal(await sheet.getByLabel('称呼').count(), 0, 'names are kept in one place');
    await sheet.getByRole('button', {name: '取消'}).click();
    await section('周末散步社').getByRole('button', {name: '编辑'}).click();
    await sheet.getByLabel('和她的关系').fill('一起散步');
    await sheet.getByRole('button', {name: '保存'}).click();
    const [route, body] = await one();
    assert.equal(route, 'card'); assert.equal(body.op, 'edit'); assert.deepEqual(body.card, {with_her: '一起散步'}); assert.equal(body.id, undefined);
    await section('周末散步社').getByText('一起散步').waitFor();
    assert.equal(await section('海边放映室').getByText('一起散步').count(), 0, 'one group only');
    await side.getByLabel('AI 判定').selectOption('yes');
    assert.deepEqual(await one(), ['person-card', {id, op: 'ai', value: 'yes'}]);
    await side.getByText('每次只回一轮，避免一直互相回复。', {exact: true}).waitFor();
    await side.getByRole('switch', {name: '聊天时参考'}).click();
    assert.deepEqual(await one(), ['person-card', {id, op: 'hide'}]);
    await side.getByRole('button', {name: '清除对 TA 的全部印象'}).click();
    await ask.getByRole('button', {name: '清除'}).click();
    assert.deepEqual(await one(), ['person-card', {id, op: 'forget'}]);
    await section('印象').getByText('暂无记录').waitFor();
    await page.locator('.known input[type=search]').fill('南风');
    await page.locator('.people .item', {hasText: '未在聊天中使用'}).waitFor();
  });
  await step('let a phone in, then show it out', 'settings/phone', async () => {
    const power = page.getByRole('switch', {name: '手机访问'}), shown = page.locator('.phone .qr');
    await power.click();
    await shown.waitFor();
    await idle();
    assert.deepEqual((await sent()).filter(([route]) => route !== 'phone-state'), [['phone-switch', {on: true}], ['phone-pair', {}]]);
    const first = await page.locator('.phone .pairing .sub .num').innerText();
    await page.locator('.phone .joined').waitFor({timeout: 20000});
    assert.notEqual(first, '', 'it says how long the code lasts');
    assert.equal(await shown.count(), 0, 'a used code goes away');
    await sent();
    await page.getByRole('button', {name: '移除'}).click();
    await ask.getByRole('button', {name: '取消'}).click();
    assert.equal(await page.locator('[data-do="phone-remove"]').count(), 1);
    await power.click();
    await ask.getByRole('button', {name: '取消'}).click();
    assert(await power.isChecked(), 'still on after 取消');
    await page.getByRole('button', {name: '移除'}).click();
    await ask.getByRole('button', {name: '移除'}).click();
    await page.locator('[data-do="phone-remove"]').waitFor({state: 'detached'});
    await power.click();
    await page.getByText('手机访问已关闭').waitFor();
    assert.deepEqual((await sent()).filter(([route]) => route !== 'phone-state'), [['phone-remove', {id: 'p0'}], ['phone-switch', {on: false}]]);
  });
  await step('choose groups together and people one by one', 'settings/chats', async () => {
    const save = page.getByRole('button', {name: '保存', exact: true}), run = page.getByRole('switch', {name: '参与“夜跑小分队”'});
    await page.getByRole('button', {name: '选择群聊'}).click();
    await page.getByText('未连接 QQ。请连接后重试。').waitFor();
    await page.evaluate(() => { window.localView.connected = true; });
    await page.getByRole('button', {name: '重试'}).click();
    const calls = async () => (await sent()).filter(([route]) => route === 'chat-groups' || route === 'chat-friend');
    await run.click();
    await save.click();
    await ask.getByRole('button', {name: '取消'}).click();
    assert.deepEqual(await calls(), [], 'nothing is saved before a yes');
    await page.getByRole('radio', {name: '私聊'}).check({force: true});
    const melon = page.getByRole('switch', {name: '回复 蓝莓大王 的私聊'});
    await melon.focus();
    await page.keyboard.press('Space');
    await page.locator('.chats .said').filter({hasText: '已保存'}).waitFor();
    assert(!await melon.isChecked());
    assert(await melon.evaluate(el => el === document.activeElement), 'the keyboard stays on the switch');
    assert(await page.getByRole('switch', {name: '回复 小满 的私聊'}).isDisabled(), 'the owner always gets an answer');
    assert.deepEqual(await calls(), [['chat-friend', {id: 'f1', on: false}]]);
    await page.getByRole('radio', {name: '群聊'}).check({force: true});
    assert(await run.isChecked(), 'the choice waits while looking at people');
    await save.click();
    await ask.getByRole('button', {name: '保存并重新启动'}).click();
    await page.getByText('正在重新启动').waitFor();
    const [[route, {chosen}]] = await calls();
    assert.equal(route, 'chat-groups'); assert(chosen.includes('90101'));
    await page.evaluate(() => { window.localView.connected = false; });
  });
  await step('change the owner only after a yes', 'her/persona', async () => {
    await page.evaluate(() => { window.localView.connected = true; });
    const calls = async () => (await sent()).filter(([route]) => route === 'chat-owner');
    await page.locator('[data-do=owner]').click();
    await page.getByRole('button', {name: '更换主人'}).click();
    assert(await page.locator('#sheet .owner-pick h2').evaluate(el => el === document.activeElement), 'the keyboard follows');
    await page.getByRole('searchbox', {name: '搜索备注、昵称或尾号'}).fill('蓝莓');
    await page.locator('#sheet .owner-list').getByRole('button').click();
    assert.equal(await page.getByLabel('称呼').inputValue(), '蓝莓大王');
    await page.getByRole('radio', {name: '他', exact: true}).check({force: true});
    await page.locator('#sheet').getByRole('button', {name: '保存'}).click();
    await ask.getByRole('button', {name: '取消'}).click();
    assert.deepEqual(await calls(), [], 'nothing is saved before a yes');
    await page.locator('#sheet').getByRole('button', {name: '保存'}).click();
    await ask.getByRole('button', {name: '保存并重新启动'}).click();
    await page.locator('#sheet').waitFor({state: 'hidden'});
    assert.deepEqual(await calls(), [['chat-owner', {name: '蓝莓大王', pronoun: '他', id: 'f1'}]]);
    await page.evaluate(() => { window.localView.connected = false; });
  });
  await step('check the same owner again', 'her/persona', async () => {
    await page.evaluate(() => { window.localView.connected = true; app.ownerAway = null; app.draw(); });
    await page.locator('[data-do=owner]').click();
    await page.getByRole('button', {name: '更换主人'}).click();
    await page.locator('#sheet .owner-list button').filter({hasText: '当前主人'}).click();
    await page.locator('#sheet').getByRole('button', {name: '保存'}).click();
    await ask.getByRole('button', {name: '核对'}).click();
    await page.locator('#sheet').waitFor({state: 'hidden'});
    await page.locator('[data-key=owner]').getByText('正在重新启动').waitFor();
    await page.evaluate(() => { window.localView.connected = false; app.ownerAway = null; app.draw(); });
  });
  await step('change the line only after a yes', 'settings/model', async () => {
    const now = await page.evaluate(() => { app.S.apiProfiles = [{id: 'demo-own', name: '示例连接', base: 'https://api.example.com/v1', format: 'openai', style: 'chat', model: 'demo', configured: true}]; app.S.controls.apiProfile = 'demo-own'; app.draw(); return {route: app.S.controls.route, paidFirst: app.S.controls.paidFirst === true}; });
    const swap = page.getByRole('button', {name: '交换首选和备用线路'}), order = () => page.locator('.lines .stop').evaluateAll(all => all.map(x => x.dataset.key)), was = await order();
    await swap.click();
    await ask.getByRole('button', {name: '取消'}).click();
    await nothing();
    assert.deepEqual(await order(), was);
    await swap.click();
    await ask.locator('.go').click();
    const [route, body] = await one();
    assert.equal(route, 'controls'); assert.deepEqual(body.controls, now.route === 'auto' ? {route: 'auto', paidFirst: !now.paidFirst} : {route: now.route === 'api' ? 'subscription' : 'api', paidFirst: now.route !== 'api'});
  });
  await step('marking text past the edge keeps the sheet', 'her/persona', async () => {
    await page.locator('[data-do="edit"]').first().click();
    const area = sheet.locator('textarea'), box = await area.boundingBox(), edge = await sheet.boundingBox();
    await area.fill('写到一半的话');
    await page.mouse.move(box.x + 60, box.y + 18);
    await page.mouse.down();
    await page.mouse.move(edge.x - 40, box.y + 18, {steps: 4});
    await page.mouse.up();
    assert.equal(await area.inputValue(), '写到一半的话');
    assert(await sheet.isVisible());
    await page.mouse.click(edge.x - 40, box.y + 18);
    await page.waitForFunction(() => !document.querySelector('#sheet').open);
    await nothing();
  });
  await step('a question leaves the form under it alone', 'settings/model', async () => {
    const id = 'demo-own';
    await page.evaluate(id => { app.S.apiProfiles = [{id, name: '示例连接', base: 'https://api.example.com/v1', format: 'openai', style: 'chat', model: 'demo', configured: true}]; app.S.controls.apiProfile = ''; app.draw(); }, id);
    await page.locator(`[data-do="profile"][data-arg="${id}"]`).click();
    await sheet.locator('[name=model]').fill('typed-model');
    await sheet.locator('[name=key]').fill('typed-key');
    await sheet.getByRole('button', {name: '删除'}).click();
    await ask.getByRole('button', {name: '取消'}).click();
    assert.deepEqual([await sheet.locator('[name=model]').inputValue(), await sheet.locator('[name=key]').inputValue()], ['typed-model', 'typed-key']);
    await nothing();
    await sheet.getByRole('button', {name: '删除'}).click();
    await ask.getByRole('button', {name: '删除'}).click();
    const [route, body] = await one();
    assert.deepEqual([route, body.op, body.id], ['api-profile', 'remove', id]);
    assert(!await sheet.isVisible());
  });
  await step('Escape gives up a half typed time', 'her/rhythm', async () => {
    const at = page.locator('#body input[data-change="slot-time"]').first(), was = await at.inputValue();
    await at.fill('2');
    await at.press('Escape');
    assert.equal(await at.inputValue(), was);
    await page.locator('#bar').click({position: {x: 300, y: 20}});
    await nothing();
  });
  await step('the Enter that picks a word is not the end of the line', 'her/rhythm', async () => {
    const at = page.locator('#body input[data-change="slot-time"]').first(), was = await at.inputValue();
    await at.fill('6:45');
    // Safari ends the composition first and then sends this key, so only the old key code tells.
    assert(await at.evaluate(el => { el.dispatchEvent(new KeyboardEvent('keydown', {key: 'Enter', keyCode: 229, bubbles: true})); return document.activeElement === el; }));
    await nothing();
    await at.press('Enter');
    const patch = (await one())[1].patch;
    assert.notEqual(was, '06:45');
    assert(JSON.stringify(patch).includes('06:45'), JSON.stringify(patch));
  });
  await step('the keyboard keeps its place', 'settings/groups', async () => {
    const less = page.locator('[data-do="step"][data-arg="settings.moderation.muteMaxMinutes"]').first();
    await less.focus();
    for (const minutes of [9, 8]) {
      await page.keyboard.press('Space');
      assert.deepEqual((await one())[1].patch, {moderation: {muteMaxMinutes: minutes}});
      assert.equal(await page.evaluate(() => document.activeElement.dataset.arg), 'settings.moderation.muteMaxMinutes');
    }
    await visit(page, base, 'her/voice');
    await page.locator('input[name="settings.join"]:checked').focus();
    for (let i = 0; i < 2; i++) {
      await page.keyboard.press('ArrowRight');
      await one();
      assert.equal(await page.evaluate(() => document.activeElement.name), 'settings.join');
    }
  });
  await step('rules that were not read cannot be written over', 'her/persona', async () => {
    const edit = page.locator('[data-do="edit"][data-arg="overlay"]');
    await edit.waitFor();
    await page.evaluate(() => { app.ws = null; app.wsError = '无法连接工作台，可能正在重新启动。'; app.draw(); });
    assert.equal(await edit.count(), 0);
    assert.equal(await page.getByText('暂无长期要求').count(), 0);
    await page.locator('[data-do="rules-again"]').click();
    await edit.waitFor();
  });
  await step('an old message in the address opens the chat at its end', ROUTES.find(r => r.startsWith('chat/')) + '/long-gone', async () => {
    await page.waitForFunction(() => { const m = document.querySelector('#main'); return m.scrollHeight > m.clientHeight && m.scrollHeight - m.scrollTop - m.clientHeight < 3; });
  });
  const chat = ROUTES.find(r => r.startsWith('chat/')), gap = () => page.evaluate(() => { const m = document.querySelector('#main'); return Math.round(m.scrollHeight - m.scrollTop - m.clientHeight); });
  await step('a chat stays on the newest message, or where someone reads', chat, async () => {
    // Safari tells about the scroll it makes when a picture arrives before the page has heard of the new height.
    const grow = height => page.evaluate(async height => {
      document.querySelector('#body').style.minHeight = height + 'px'; document.dispatchEvent(new Event('scroll'));
      await new Promise(done => setTimeout(done, 100));
    }, height);
    const back = by => page.evaluate(async by => { document.querySelector('#main').scrollTop -= by; await new Promise(done => setTimeout(done, 100)); }, by);
    await grow(1700);
    assert((await gap()) < 3, 'followed a picture');
    await page.setViewportSize({width: 1280, height: 600});
    await page.waitForTimeout(100);
    assert((await gap()) < 3, 'a lower window keeps the end in view');
    await back(60);
    await page.evaluate(async () => { app.draw(); await new Promise(done => setTimeout(done, 100)); });
    assert.equal(await gap(), 60, 'nothing new, so it stays');
    await grow(1800);
    assert((await gap()) < 3, 'something new, and the end was still in view');
    // A full record loses its oldest line for the new one, so the page does not get taller.
    await back(30);
    await page.evaluate(async () => { const c = app.S.current; c.lines = [...c.lines.slice(1), {...c.lines.at(-1), mid: 'brand-new'}]; app.draw(); await new Promise(done => setTimeout(done, 100)); });
    assert((await gap()) < 3, 'a new line in a full record');
    await back(300);
    await grow(1900);
    assert.equal(await page.evaluate(() => { const m = document.querySelector('#main'); return m.scrollHeight - m.scrollTop - m.clientHeight >= 300; }), true, 'someone is reading back');
    await page.evaluate(() => { document.querySelector('#body').style.minHeight = ''; });
    await page.setViewportSize({width: 1280, height: 860});
  });
  await step('a line picked on the home page stays in view while pictures load', 'home', async () => {
    await page.reload(); // The first chat after loading comes after an empty page.
    await page.waitForFunction(() => window.app?.S);
    const [before, after] = await page.evaluate(async chat => {
      const c = app.S.current, line = c.lines.find(l => l.text) || c.lines[0], body = document.querySelector('#body'), main = document.querySelector('#main');
      const frame = () => new Promise(requestAnimationFrame), rest = () => new Promise(done => setTimeout(done, 100));
      c.lines = Array.from({length: 40}, (_, i) => ({...line, mid: 'old-' + i, ts: line.ts - (40 - i) * 60}));
      app.refresh = async () => {}; // Keep these lines: opening a chat reads it again.
      location.hash = chat + '/old-5';
      while (!document.getElementById('m-old-5') || app.ui.jump !== '') await frame();
      const first = main.scrollTop;
      // The pictures come before the page has looked again at where it stands.
      for (let i = 0; i < 2; i++) { body.style.minHeight = body.offsetHeight + 300 + 'px'; await rest(); }
      app.draw(); await rest();
      return [first, main.scrollTop];
    }, chat);
    assert(before > 0);
    assert.equal(after, before, 'where the page stands');
    await page.reload();
  });
  await step('words in a bubble can be marked, and a press still opens it', chat, async () => {
    const bubble = page.locator('.bubble[data-do]'), first = bubble.last(), other = bubble.nth(await bubble.count() - 2), box = await first.boundingBox();
    await page.mouse.move(box.x + 14, box.y + box.height / 2);
    await page.mouse.down(); await page.mouse.move(box.x + box.width - 14, box.y + box.height / 2, {steps: 4}); await page.mouse.up();
    assert(await page.evaluate(() => getSelection().toString().length > 1));
    assert.equal(await page.evaluate(() => app.ui.side ?? null), null);
    // Safari keeps the mark when something else is pressed.
    await other.evaluate(el => el.click());
    assert.equal(await page.evaluate(() => app.ui.line), await other.getAttribute('data-arg'));
    await page.evaluate(() => getSelection().removeAllRanges());
    await first.focus(); await page.keyboard.press('Enter');
    assert.equal(await page.evaluate(() => app.ui.line), await first.getAttribute('data-arg'));
    await page.keyboard.press(' ');
    assert.equal(await page.evaluate(() => app.ui.side), null);
  });
  await step('talk with her', 'skills/chat', async () => {
    await page.locator('.composer textarea').fill('先写了半句');
    const idea = page.locator('.ideas button').first(), words = await idea.textContent();
    await idea.click();
    assert.equal(await page.locator('.composer textarea').inputValue(), words, 'the field shows what will be sent');
    await page.locator('.composer textarea').fill('');
    const area = page.locator('.composer textarea'), go = page.locator('.composer .send');
    assert(await go.isDisabled());
    await area.fill('学会看天气');
    await area.press('Shift+Enter');
    assert.equal(await area.inputValue(), '学会看天气\n');
    await area.press('Enter');
    await page.waitForFunction(() => /^#skills\/chat\/\w{24}$/.test(location.hash) && document.querySelector('.mine .bubble'));
    assert.equal(await area.inputValue(), '');
    await page.waitForFunction(() => document.querySelector('.hers p')?.textContent === '好，记下了。');
    await page.locator('.composer [data-do="talk-side"]').click();
    await page.locator('#side').getByText('自动改进每天最多').waitFor();
  });
  await step('take a permission back', 'skills/more', async () => {
    const before = await page.locator('[data-do="revoke"]').count();
    await page.locator('[data-do="revoke"]').first().click();
    await ask.getByRole('button', {name: '撤销'}).click();
    assert.equal((await one())[0], 'forge-qq-revoke');
    await page.waitForFunction(n => document.querySelectorAll('[data-do="revoke"]').length === n - 1, before);
  });
  await context.close();

  // She is never behind the cards: beside them in a wide window, above them in a narrow one.
  // The second column takes room from her page, so there she moves above the words a little sooner.
  for (const [width, height] of [[1440, 900], [1280, 800], [1100, 760], [1000, 720], [900, 900], [820, 1180], [390, 844]]) {
    const {page, context, errors} = await open(base, {viewport: {width, height}});
    for (const route of ['home', 'her/persona']) {
      await visit(page, base, route);
      const [her, words, back] = await page.evaluate(() => ['.sea-her', '.open .hero', '#bar a[aria-label="返回"]'].map(s => { const r = document.querySelector(s)?.getBoundingClientRect(); return r && {left: r.left, right: r.right, top: r.top, bottom: r.bottom, tall: r.height}; }));
      const beside = width >= (route === 'home' ? 1000 : 1240), clear = beside ? her.left >= words.right - 1 && her.right <= width : her.bottom <= words.top + 24 && her.top >= -4;
      if (!clear || her.tall < 200) fail(`${route} ${width}`, 'she is covered or too small ' + JSON.stringify([her, words]));
      if (width < 800 && route !== 'home' && !(back?.left < 40)) fail(`${route} ${width}`, 'the way back is not at the top left');
    }
    for (const e of errors.splice(0)) fail(`her ${width}`, e);
    await context.close();
  }

  // On a phone a chat has the whole screen: no tabs, a way back, and the last message in view.
  const phone = await open(base, {viewport: {width: 390, height: 844}, hasTouch: true, isMobile: true});
  try {
    await visit(phone.page, base, 'home');
    await visit(phone.page, base, ROUTES.find(r => r.startsWith('chat/')));
    // It opens on the newest message, coming from another page too.
    const gap = await phone.page.evaluate(() => {
      const last = [...document.querySelector('.thread').children].filter(e => e.getClientRects().length).at(-1).getBoundingClientRect();
      const back = document.querySelector('#bar [aria-label=返回]')?.getBoundingClientRect();
      return document.querySelector('#tabs').checkVisibility() || !(back?.top >= 0 && back.height >= 43.5) ? -999 : innerHeight - last.bottom;
    });
    if (gap < 0) fail('phone chat', `the last message is ${-Math.round(gap)} px below the screen, or the tabs or the way back are wrong`);
    await visit(phone.page, base, 'home');
    if (await phone.page.evaluate(() => [...document.querySelectorAll('#bar .vh')].some(e => parseFloat(getComputedStyle(e).fontSize) > 0))) fail('phone home', 'the hidden title shows through the title bar');
    for (const e of phone.errors) fail('phone chat', e);
  } catch (e) { fail('phone chat', e.message.split('\n')[0]); }
  await phone.context.close();
}

if (!half || half === 'layout') await layout();
if (!half || half === 'actions') await actions();
if (!half || half === 'first') await first();
for (const child of running) child.kill();
await browser.close();
if (failures.length) { console.log(`${failures.length} workbench problems:\n- ` + failures.join('\n- ')); process.exit(1); }
console.log(`Workbench in Chrome passed: ${ROUTES.length} pages at ${SIZES.length} sizes in light and dark, every time of day, contrast, touch sizes, names, and real clicks through every kind of change.`);
