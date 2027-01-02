// The workbench's jobs, decisions, repairs, quotas and maintenance. Plain Node, synthetic data only.
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {ApiError, words} from '../web/ui-api.mjs';
import {createApp} from '../web/ui-store.mjs';
import {works} from '../web/ui-skill-logic.mjs';
import {readChanges, todos, todoList} from '../web/ui-todos.mjs';
import persona from '../web/ui-persona.mjs';
import skills from '../web/ui-skills.mjs';
import {waitingFiles} from '../web/ui-talk-files.mjs';
import system from '../web/ui-system.mjs';
import usage from '../web/ui-usage.mjs';
import {auto} from '../web/ui-usage-auto.mjs';

const sample = JSON.parse(readFileSync(new URL('./fixtures/ui_state.json', import.meta.url), 'utf8'));
const injection = '<img src=x onerror=alert(1)>';
const now = 1797000000;
const repair = {signature: 's', tool: 'page_text', error: 'err ' + injection, attempts: 3,
  needs_human: '需要处理 ' + injection, last_error: 'last ' + injection, updated_at: now};
const fixture = {
  available: true, now, overlay: '准则 ' + injection, overlay_cap: 6000,
  jobs: [
    {id: 'j1', goal: '写工具 ' + injection, state: 'queued', step: 0, needs: '前面还有 1 个任务 ' + injection, updated_at: now},
    {id: 'j2', goal: '改群名', state: 'waiting_grant', step: 3, needs: '等待小满在工作台授权 set_group_name', updated_at: now},
    {id: 'j3', goal: '记笔记', state: 'done', step: 5, summary: '总结 ' + injection, updated_at: now, tokens: 1200, steps_total: 1,
      steps: [{n: 1, at: now, tool: 'write_file', thought: '想 ' + injection, args: JSON.stringify({path: injection}), result: '结果 ' + injection, ok: true, tokens: 40}]},
    {id: 'j4', goal: '调整流程', state: 'done', step: 2, summary: '调整后的总结 ' + injection, updated_at: now},
    {id: 'j5', goal: '调整提示', state: 'done', step: 2, updated_at: now},
  ],
  settings: {dev_enabled: true, dev_tokens: 2_000_000, dev_max_steps: 40},
  budget: {used: 500_000, limit: 2_000_000, remaining: 1_500_000, calls: 12},
  worker: {alive: true},
  tools: [{name: 'page_text', title: '正文 ' + injection, description: '描述 ' + injection, active: true, version: 2, dirty: true, path: 'tools/page_text.py',
    history: [{version: 1, at: '2026-12-19T10:00:00Z', active: false}, {version: 2, at: '2026-12-19T11:00:00Z', active: true}]}],
  hooks: [{name: 'before_turn', path: 'hooks/before_turn.py', active: false, version: 0, history: []}],
  incidents: [{id: 'i1', at: '2026-12-19T10:00:00Z', tool: 'page_text', version: 1, error: 'Trace ' + injection, args: JSON.stringify({url: injection})}],
  repairs: [repair],
  needs_human: [repair],
  qq: {
    catalog: {total: 227, free: 150, grant: 60, sealed: 17},
    requests: [{id: 'r1', action: 'set_group_name', title: '设置群名 ' + injection, scope: '示例群', scope_id: 'sample-room',
      params: {group_name: injection}, notice: '原因 ' + injection, write: true, at: now, asked: 2, until: 4102444800}],
    grants: [{action: 'set_group_kick', scope: 'all', at: now, title: '踢人 ' + injection, scope_label: '所有会话'}],
  },
  updates: {
    available: true,
    restart: {waiting: {patch_id: 'p2', release: '1.0-x', since: now, force_at: now + 900}, probation: null, busy: false, previous: '1.0-prev'},
    pending: [{id: 'p1', reason: '改回复 ' + injection, files: [{path: 'luo/qq_policy.py', protected: true, added: 2, removed: 1}],
      diff: '--- a/x\n+++ b/x\n+' + injection + '\n-old'}],
    history: [{patch_id: 'p0', outcome: 'rolled_back', reason: '健康检查 ' + injection, at: now}],
    patches: [
      {id: 'p1', job: 'j5', reason: '改回复 ' + injection, state: 'waiting_owner'},
      {id: 'p2', job: 'j4', reason: '小改', state: 'ready', test: {passed: 420, failed: 0}},
      {id: 'p3', reason: '坏的', state: 'tests_failed', state_reason: '失败 ' + injection},
      {id: 'p4"' + injection, job: 'j4', state: 'kept'},
    ],
  },
  limits: {
    available: true, values: {model_calls_per_turn: 8, reply_chars: 560},
    ranges: [
      {name: 'model_calls_per_turn', default: 8, minimum: 1, maximum: 16},
      {name: 'reply_chars', default: 560, minimum: 40, maximum: 2000},
    ],
  },
};

const failures = [];
let passed = 0;
async function check(name, work) {
  try {
    await work();
    passed++;
  } catch (e) {
    failures.push(name + ' (' + (e.message.split('\n')[0] || e.name) + ')');
  }
}

const contains = (html, ...words) => {
  for (const word of words) assert(html.includes(word), 'missing ' + word);
};
const omits = (html, ...words) => {
  for (const word of words) assert(!html.includes(word), 'unexpected ' + word);
};
const escape = s => s.replaceAll('&', '&amp;').replaceAll('<', '&lt;').replaceAll('>', '&gt;').replaceAll('"', '&quot;');
const escaped = escape(injection);
const noInjection = html => omits(html, '<img src=x', '<script>');
const el = (arg, value) => ({dataset: {arg}, value});
const render = (app, part = 'known') => {
  app.route = {page: 'skills', part};
  return String(skills.view(app).body);
};
const upkeep = app => String(system.view(app).body);
const cards = app => todoList(app).join('');
const row = (html, key) => html.match(/<article\b[^>]*>[\s\S]*?<\/article>/g)?.find(art => art.includes(`data-key="${key}"`)) || '';
const buttons = html => [...html.matchAll(/<button\b[^>]*>/g)].map(([tag]) => tag);
const args = (html, action) => buttons(html).filter(tag => tag.includes(`data-do="${action}"`)).map(tag => tag.match(/data-arg="([^"]*)"/)?.[1]);
const text = html => html.replace(/<[^>]*>/g, '');
const everyday = html => text(html.replace(/<details\b[^>]*>[\s\S]*?<\/details>/g, ''));

function setup(state = fixture) {
  const calls = [], prompts = [];
  const app = createApp({now: () => now * 1000, api: async (route, body) => {
    calls.push([route, structuredClone(body)]);
    return app.reply(route, body);
  }});
  Object.assign(app, {
    ws: structuredClone(state),
    S: {now, settings: {timezone: sample.settings.timezone}, controls: {lookup: 'adaptive'},
      rooms: [{room: 'sample-room', alias: '示例群'}], usage: {}, connected: true,
      modelLink: {available: true, selected: 'subscription'}, restart: structuredClone(state.updates?.restart)},
    room: 'sample-room',
    look: 'idle',
    answer: true,
    confirm: async question => {
      prompts.push(question);
      return app.answer;
    },
    open: view => { app.sheet = view; },
    close: () => { app.sheet = null; },
    reply: (route, body) => {
      if (route === 'state') return app.S;
      if (route === 'ws-dev-config') return {settings: {...app.ws.settings, ...Object.fromEntries(Object.entries(body).filter(([key]) => key !== 'open'))}};
      if (route === 'ws-limits') return {limits: {...app.ws.limits, values: {...app.ws.limits.values, ...body.patch}}};
      if (route === 'ws-overlay') return {overlay: body.text};
      return app.ws;
    },
  });
  return {app, calls, prompts};
}

// The advanced page renders the local workbench address, but does not contact it.
globalThis.location = {origin: 'http://127.0.0.1:18765'};

await check('paused listener is resting and only details explain republication', async () => {
  const hook = {name: 'watch', title: '图片提醒', version: 1, active: true, paused: true, history: [{version: 1, active: true}]};
  const {app} = setup({available: true, hooks: [hook]});
  const page = render(app);
  contains(page, '已暂停');
  omits(page, '正在使用', '重新发布', ' checked');
  skills.actions.ability(app, el('hook-watch'));
  contains(String(app.sheet()), '重新发布');
  omits(String(app.sheet()), '使用中');
  app.ws.hooks[0].active = false;
  app.reply = () => ({hooks: [hook], message: '已暂停'});
  await skills.actions['ability-switch'](app, {...el('hook-watch'), checked: true});
  contains(render(app), '已暂停');
  omits(render(app), '已启用');
});

await check('which jobs are open, their states, and their collapsed summaries', () => {
  const {app} = setup();
  const active = render(app), past = render(app, 'more');
  const queued = row(active, 'job-j1'), grant = row(active, 'job-j2');
  const finished = row(past, 'job-j3'), update = row(active, 'job-j5');
  contains(active, '后台任务');
  contains(past, '记录', '后台任务');
  contains(queued, '写工具 ' + escaped, '前面还有 1 项任务。', 'aria-expanded="false"');
  contains(grant, '改群名', '等你', '需要一项 QQ 权限');
  contains(finished, '记笔记', '好了', 'aria-expanded="false"');
  omits(active, '记笔记');
  omits(finished, 'write_file', 'data-do="diff"');
  contains(update, '调整提示', '等你', '批准后才会继续。');
  noInjection(active + past);
});

await check('opening job details keeps thoughts, results, queue details and technical IDs safe', async () => {
  const {app} = setup();
  for (const id of ['j1', 'j3', 'j4', 'j5']) await skills.actions.work(app, el('job-' + id));
  const active = render(app), past = render(app, 'more');
  const finished = row(past, 'job-j3'), changed = row(past, 'job-j4');
  contains(row(active, 'job-j1'), '前面还有 1 个任务 ' + escaped);
  contains(finished, 'aria-expanded="true"', '总结 ' + escaped, '想 ' + escaped, '结果 ' + escaped, 'write_file');
  omits(finished, 'data-do="diff"');
  contains(changed, '好了', '调整后的总结 ' + escaped, '测试已通过，检查后自动安装。', '420 项通过，0 项未通过');
  omits(everyday(changed), '420');
  assert.deepEqual(args(changed, 'diff'), ['p2', 'p4&quot;' + escaped]);
  assert(changed.indexOf('调整后的总结 ' + escaped) < changed.indexOf('查看更改'), 'a job summary precedes its patches');
  omits(everyday(changed), 'p2', 'p4');
  contains(past, '安装后出现问题，已换回上一版。', '健康检查 ' + escaped);
  noInjection(active + past);
});

await check('cancel is offered only for active jobs', async () => {
  const {app} = setup();
  await skills.actions.work(app, el('job-j2'));
  assert.deepEqual(args(render(app) + render(app, 'more'), 'stop').sort(), ['job-j1', 'job-j2']);
});

await check('taking a job over stops it, fills the field and sends nothing', async () => {
  const {app, calls} = setup(), gone = [];
  app.go = hash => gone.push(hash);
  for (const id of ['j1', 'j3']) await skills.actions.work(app, el('job-' + id));
  contains(row(render(app), 'job-j1'), '停下，跟她聊');
  assert.deepEqual(args(row(render(app, 'more'), 'job-j3'), 'talk-job'), ['job-j3']);
  await skills.actions['talk-job'](app, el('job-j3'));
  assert.equal(app.drafts[''], '接着做这件事：记笔记');
  assert.deepEqual(calls, [], 'a finished job is not touched');
  app.drafts[''] = '先写了半句';
  await skills.actions['talk-job'](app, el('job-j1'));
  assert.deepEqual(calls, [['ws-cancel', {id: 'j1'}]]);
  assert.equal(app.drafts[''], '先写了半句\n\n接着做这件事：写工具 ' + injection, 'words already typed stay');
  assert.deepEqual(gone, ['skills/chat', 'skills/chat']);
  app.reply = () => { throw Error('连不上'); };
  await skills.actions['talk-job'](app, el('job-j2'));
  assert.equal(gone.length, 2, 'a job that could not be stopped is not started twice');
});

await check('ability source, old versions, hooks and unsaved workspace changes', async () => {
  const {app, calls} = setup();
  const known = render(app, 'known');
  contains(known, '正在使用', '正文 ' + escaped, '描述 ' + escaped);
  omits(known, 'before_turn');
  contains(known, '修不好，等你决定');
  noInjection(known);
  await skills.actions.ability(app, el('tool-page_text'));
  const sheet = () => String(app.sheet());
  contains(sheet(), '换回上一版', '第 1 版', '第 2 版', '使用此版本', '使用中', '查看代码');
  assert.deepEqual(args(sheet(), 'version'), ['tool-page_text|1', 'tool-page_text|1']);
  omits(everyday(sheet()), '第 1 版', '查看代码');
  app.ws.needs_human = app.ws.repairs = app.ws.incidents = [];
  contains(sheet(), '完成前仍使用当前版本');
  app.reply = () => ({path: 'tools/page_text.py', text: 'print("' + injection + '")\n</pre><script>x</script>'});
  await skills.actions.code(app, el('tools/page_text.py'));
  assert.deepEqual(calls, [['ws-file', {path: 'tools/page_text.py'}]]);
  contains(sheet(), '<pre>', '&lt;/pre&gt;&lt;script&gt;');
  omits(sheet(), '<textarea', 'contenteditable');
  noInjection(sheet());
});

await check('a hook is listed like a tool, is switched off, and comes back as the version it was', async () => {
  const {app, calls, prompts} = setup();
  app.ws.hooks = [{name: 'after_reply', about: '说明 ' + injection, active: true, version: 2, path: 'hooks/after_reply.py', history: [{version: 1, at: '2026-12-19T10:00:00Z'}, {version: 2, at: '2026-12-19T11:00:00Z', active: true}]}];
  app.ws.repairs = app.ws.needs_human = [];
  app.ws.incidents = [{id: 'i2', at: '2026-12-19T10:00:00Z', tool: 'hook:after_reply', error: 'x'}];
  const known = render(app);
  contains(known, '发出前的把关', '说明 ' + escaped, '正在修');
  noInjection(known);
  await skills.actions['ability-switch'](app, {...el('hook-after_reply'), checked: false});
  assert.equal(prompts.length, 1);
  await skills.actions['ability-switch'](app, {...el('hook-after_reply'), checked: true});
  await skills.actions.version(app, el('hook-after_reply|1'));
  assert.deepEqual(calls, [['ws-revert', {kind: 'hook', name: 'after_reply', version: 0, open: []}], ['ws-enable', {kind: 'hook', name: 'after_reply', open: []}],
    ['ws-revert', {kind: 'hook', name: 'after_reply', version: 1, open: []}]]);
  app.ws.settings.dev_enabled = false;
  contains(render(app), '出过错，还没修', '后台任务已暂停');
});

await check('one switch stops everything, asks first, and turns it on again', async () => {
  const {app, calls, prompts} = setup();
  app.S.forge = {enabled: true};
  contains(render(app, 'more'), '使用能力', 'data-change="all-switch"');
  app.answer = false;
  await skills.actions['all-switch'](app, {checked: false});
  assert.deepEqual([calls.length, prompts.length], [0, 1]);
  app.answer = true;
  await skills.actions['all-switch'](app, {checked: false});
  await skills.actions['all-switch'](app, {checked: true});
  assert.deepEqual(calls.filter(([r]) => r === 'ws-all'), [['ws-all', {on: false}], ['ws-all', {on: true}]]);
  assert.equal(prompts.length, 2, 'turning it on needs no question');
  for (const off of [{forge: {enabled: false}}, {controls: {lookup: 'off'}}]) {
    const {app: other} = setup();
    Object.assign(other.S, off);
    contains(render(other), '全部能力已停用。', '#skills/more');
    assert.doesNotMatch(render(other, 'more').match(/<input[^>]*all-switch[^>]*>/)[0], /\schecked/);
  }
});

await check('QQ and update approvals show the scope, consequences and folded diffs', () => {
  const {app} = setup();
  const shown = cards(app);
  const qq = row(shown, todos(app).find(t => t.key.startsWith('qq-')).key);
  const pending = row(shown, todos(app).find(t => t.id === 'p1').key);
  assert(!todos(app).some(t => t.id === 'p2'), 'a tested update installs itself');
  const granted = render(app, 'more');
  contains(qq, '设置群名 ' + escaped, '原因 ' + escaped, '始终允许', '拒绝', '在所有群聊和私聊中允许', '将更改 QQ 上的内容');
  contains(pending, '改回复 ' + escaped, '受保护的文件', '技术细节', '+' + escaped, '批准并测试');
  contains(granted, '所有群聊和私聊', '踢人 ' + escaped, '撤销');
  assert.equal(args(granted, 'revoke').length, 1);
  omits(render(app, 'known'), 'data-do="todo-yes"');
  omits(granted, 'data-do="todo-yes"');
  contains(render(app), '件事等你决定');
  noInjection(shown + granted);
});

await check('a standing QQ grant can be revoked', () => {
  const {app} = setup();
  const approval = cards(app);
  contains(approval, '始终允许', '在所有群聊和私聊中允许');
  contains(render(app, 'more'), '撤销');
});

await check('an approval says whether anything happens at once', () => {
  const {app} = setup();
  assert.match(cards(app), /不会自动重新执行之前的操作/, 'allowing does not repeat a call from a chat');
  const job = app.ws.jobs.find(j => j.id === 'j2');
  job.grant_action = 'set_group_name';
  const card = cards(app);
  omits(card, '不会自动重新执行之前的操作');
  contains(card, '等待中的“改群名”将立即继续');
  job.grant_action = 'set_group_ban';
  contains(cards(app), '不会自动重新执行之前的操作');
});

await check('the unavailable workshop explains why without injecting its reason', () => {
  const {app} = setup({available: false, reason: '还没有完成 QQ 接入 ' + injection});
  const html = render(app);
  contains(html, '连接 QQ 后才能学习新能力。');
  noInjection(html);
  const page = chat(app);
  contains(page, '连接 QQ 后才能学习新能力。');
  assert.match(page, /<textarea\b[^>]*\bdisabled\b/);
  noInjection(page);
});

await check('unavailable update service disables patch decisions', () => {
  const {app} = setup({...fixture, updates: {available: false, patches: [{id: 'p1', reason: '示例'}]}});
  assert(!todos(app).some(t => t.key.startsWith('patch-')));
  contains(render(app), '不会安装');
});

await check('unavailable update service explains that changes can only be saved', async () => {
  const {app} = setup({...fixture, updates: {available: false, patches: [{id: 'p1', job: 'j5', reason: '示例'}]}});
  await skills.actions.work(app, el('job-j5'));
  const html = render(app);
  assert.match(text(html), /尚未就绪.{0,80}将保存但不会安装/s, 'updates unavailable should explain saves without installation');
});

await check('only unsuperseded failed tool builds and ongoing work stay active', () => {
  const {app} = setup({available: true, updates: {available: true}});
  omits(render(app), 'data-key="jobs"');
  const attempt = (id, key, status, version, kind = 'tool', title = '同名工具') => ({id, key, kind, title, status, version, time: now - version});
  app.S.forge = {
    tools: [attempt('installed', 'notes', 'live', 6), {...attempt('candidate', 'draft', 'live', 5), candidate: true},
      attempt('mixed-installed', 'mixed', 'live', 6, 'tool', '混合版本')],
    jobs: [
      attempt('old-failed', 'notes', 'failed', 2), attempt('old-blocked', 'notes', 'blocked', 3), attempt('old-stopped', 'notes', 'stopped', 4),
      attempt('retry-failed', 'draft', 'failed', 3), attempt('latest-failed', 'draft', 'failed', 4),
      attempt('other-kind', undefined, 'failed', 2, 'protocol'), attempt('fallback-old', undefined, 'failed', 2),
      attempt('same-title', undefined, 'live', 6), attempt('mixed-old', undefined, 'failed', 2, 'tool', '混合版本'),
      attempt('latest-stopped', 'stop', 'stopped', 4), attempt('before-stop', 'stop', 'failed', 3),
      attempt('in-progress', 'next', 'building', 7),
    ],
  };
  const {open, past} = works(app);
  const wanted = ['in-progress', 'latest-failed', 'other-kind'];
  assert.deepEqual(open.map(x => x.tool.id).sort(), wanted);
  assert.deepEqual(past.map(x => x.tool.id).sort(), app.S.forge.jobs.map(x => x.id).filter(id => !wanted.includes(id)).sort());
  assert.deepEqual(args(render(app), 'work').sort(), wanted.map(id => 'tool-' + id));
  assert.deepEqual(args(render(app, 'more'), 'work').sort(), past.map(x => x.key).sort());
});

/** The conversation page. Without an id it is a new one. */
const CHAT = 'ab'.repeat(12);
function chat(app, id = '') {
  app.route = {page: 'skills', part: 'chat', rest: id};
  const {list, side, body} = skills.view(app);
  return [list, side, body].join('');
}
const said = (n, who, words, more) => ({n, at: now, who, text: words, via: '', steps: [], published: [], ask: false, grant: '', pending: false, ...more});
const about = {id: CHAT, title: '标题 ' + injection, state: 'ready', activity: '', updated_at: now, unread: true, line: null, model: 'sample', about: null};

await check('a first message keeps the draft through failure, opens the chat and clears it after success', async () => {
  const {app, calls} = setup(), gone = [], goal = '草稿 <b>', field = {value: goal}, form = {querySelector: () => field};
  app.go = hash => gone.push(hash);
  chat(app);
  calls.length = 0;
  await skills.actions.talk(app, form);
  assert.deepEqual(calls, [], 'an empty message is not sent');
  skills.actions['talk-draft'](app, el('', goal));
  render(app, 'history');
  contains(chat(app), '草稿 &lt;b&gt;');
  app.reply = () => { throw Error('暂时无法提交，请重试。'); };
  await skills.actions.talk(app, form);
  assert.equal(field.value, goal);
  contains(chat(app), '草稿 &lt;b&gt;', '暂时无法提交，请重试。');
  app.reply = route => route === 'ws-chat-send' ? {id: CHAT, n: 1} : app.ws;
  await skills.actions.talk(app, form);
  assert.equal(field.value, '');
  omits(chat(app), '草稿 &lt;b&gt;');
  assert.deepEqual(gone, ['skills/chat/' + CHAT]);
  const both = calls.filter(([route]) => route === 'ws-chat-send').map(([, body]) => body);
  assert.deepEqual(both.map(({request_id, ...rest}) => rest), [{text: goal, line: null}, {text: goal, line: null}]);
  assert(both.every(x => /^[0-9a-f]{32}$/.test(x.request_id)) && both[0].request_id === both[1].request_id, 'trying again is the same message');
});

await check('overlong and unanswered messages', async () => {
  const {app, calls} = setup(), long = '字'.repeat(20001);
  assert.match(chat(app), /<textarea\b[^>]*maxlength="20000"/);
  calls.length = 0;
  skills.actions['talk-draft'](app, el('', long));
  await skills.actions.talk(app, {querySelector: () => ({value: long})});
  assert.equal(calls.length, 0, 'more than 20000 characters must not be posted');
  const diagnostic = 'private upstream diagnostic at /internal/example';
  skills.actions['talk-draft'](app, el('', '练习写测试'));
  app.reply = () => { throw new ApiError(words('任务没有收下：' + diagnostic, 409), 409); };
  await skills.actions.talk(app, {querySelector: () => ({value: '练习写测试'})});
  omits(chat(app), diagnostic);
});

await check('a conversation shows every kind of line, stays safe and keeps what was loaded above', async () => {
  const {app, calls} = setup();
  app.ws.chats = [{...about}];
  const items = [said(5, 'you', '问 ' + injection), said(9, 'her', '答 ' + injection + '\n\n- **重点** 和 `代码`\n```js\n<b>x</b>\n```', {steps: [{n: 1, at: now, tool: 'run_tests', thought: '想 ' + injection, args: {a: injection}, result: '结果 ' + injection, ok: true}], published: [{kind: 'tool', name: 'page_text', title: '名 ' + injection, version: 2}]}),
    said(10, 'note', '已整理较早的对话'), said(11, 'you', '等等', {pending: true}), said(12, 'her', '', {steps: [{n: 1, at: now, tool: 'read_file', thought: '正在看代码', args: {}, result: 'ok', ok: true}]})];
  app.reply = (route, body) => route !== 'ws-chat' ? app.ws : body.before ? {chat: about, items: [said(2, 'you', '很早的话')], more: false} : {chat: {...about, state: 'working', unread: false}, items, more: true};
  chat(app, CHAT);
  skills.enter(app);
  await new Promise(done => setTimeout(done, 20));
  const page = chat(app, CHAT);
  contains(page, '<b>重点</b>', '<code>代码</code>', '<pre>&lt;b&gt;x&lt;/b&gt;', '用时 1 秒', '运行了测试', '已可使用', '已整理较早的对话', '做完这一步就会看到', '正在看代码', 'data-do="talk-stop"', '显示更早的内容');
  noInjection(page);
  await Promise.all([skills.actions['talk-older'](app), skills.actions['talk-older'](app)]);
  assert.equal(chat(app, CHAT).split('很早的话').length, 2, 'two presses load it once');
  await skills.actions['talk-again'](app);
  await new Promise(done => setTimeout(done, 20));
  const longer = chat(app, CHAT);
  contains(longer, '很早的话', '等等');
  omits(longer, '显示更早的内容');
  assert(longer.indexOf('很早的话') < longer.indexOf('等等'));
  clearTimeout(app.ui.timer);
  calls.length = 0;
  await skills.actions['talk-stop'](app);
  assert.deepEqual(calls[0], ['ws-chat-stop', {id: CHAT}]);
});

await check('her questions are answered with one press, or together when there are several', async () => {
  const {app, calls} = setup(), sent = () => calls.filter(([r]) => r === 'ws-chat-send').map(([, body]) => body.text);
  const one = [{question: '哪个群 ' + injection, options: [{label: '甲 ' + injection, detail: '说明 ' + injection}, {label: '乙'}]}];
  let state = 'waiting', questions = one;
  app.reply = route => route === 'ws-chat' ? {chat: {...about, state}, items: [said(1, 'you', '做一个'), said(2, 'her', '', {ask: true, questions}), ...state === 'waiting' ? [] : [said(3, 'you', '乙')]], queued: [], more: false} : app.ws;
  chat(app, CHAT); skills.enter(app); await new Promise(done => setTimeout(done, 20));
  contains(chat(app, CHAT), 'data-arg="0.1"', '选一个，或直接说', '说明 '); noInjection(chat(app, CHAT));
  await skills.actions['talk-pick'](app, el('0.7')); assert.deepEqual(sent(), []);
  state = 'ready';
  await skills.actions['talk-pick'](app, el('0.1')); assert.deepEqual(sent(), ['乙']);
  omits(chat(app, CHAT), 'data-do="talk-pick"'); contains(chat(app, CHAT), '哪个群'); // answered: the question stays, the buttons go
  await skills.actions['talk-pick'](app, el('0.0')); assert.equal(sent().length, 1);
  state = 'waiting'; questions = [{question: '哪里？', options: [{label: 'A'}, {label: 'B'}]}, {question: '怎么做？', multiple: true, options: [{label: 'C'}, {label: 'D'}, {label: 'E'}]}];
  await skills.actions['talk-again'](app); await new Promise(done => setTimeout(done, 20));
  await skills.actions['talk-pick'](app, el('0.0')); await skills.actions['talk-pick'](app, el('0.1'));
  await skills.actions['talk-answer'](app); assert.equal(sent().length, 1, 'nothing goes out half answered');
  for (const x of ['1.2', '1.0', '1.1', '1.1']) await skills.actions['talk-pick'](app, el(x));
  assert.equal(chat(app, CHAT).split('aria-pressed="true"').length, 4);
  await skills.actions['talk-answer'](app); assert.equal(sent()[1], '哪里？\nB\n\n怎么做？\nC、E');
});
await check('a message she has not seen can wait, go first, be edited or be taken back', async () => {
  const {app, calls} = setup();
  let fails = false;
  app.reply = (route, body) => { if (route === 'ws-chat-queue') { if (fails) throw new Error('她已经看到这条了。'); return {ok: true, text: '原话 ' + injection}; }
    return route === 'ws-chat' ? {chat: {...about, state: 'working'}, items: [said(1, 'you', '做一个'), said(5, 'you', '改一下', {pending: true})], queued: [{n: 7, at: now, text: '以后 ' + injection, via: 'mac'}, {n: 8, at: now, text: '', via: 'mac', files: [{id: 'x', name: '表.csv'}]}], more: false} : app.ws; };
  chat(app, CHAT); skills.enter(app); await new Promise(done => setTimeout(done, 20));
  const page = chat(app, CHAT); contains(page, '排队中', '以后 ', '表.csv', '等做完再看', '现在就看'); noInjection(page);
  assert.equal(page.split('data-do="talk-edit"').length, 3, 'a message with files is taken back, not edited');
  for (const [act, n] of [['now', 7], ['later', 5], ['undo', 8]]) await skills.actions['talk-' + act](app, el(String(n)));
  assert.deepEqual(calls.filter(([r]) => r === 'ws-chat-queue').map(([, b]) => [b.id, b.n, b.op]), [[CHAT, 7, 'now'], [CHAT, 5, 'later'], [CHAT, 8, 'remove']]);
  app.drafts[CHAT] = '正在写'; await skills.actions['talk-edit'](app, el('7')); assert.equal(app.drafts[CHAT], '原话 ' + injection + '\n正在写');
  fails = true; await skills.actions['talk-edit'](app, el('7')); contains(chat(app, CHAT), '她已经看到这条了');
  clearTimeout(app.ui.timer);
});
await check('steps are told in plain words, counted once, and a failure is not hidden', async () => {
  const {deeds, span} = await import('../web/ui-talk-steps.mjs'), step = (n, tool, args, ok = true) => ({n, at: now, tool, args, ok});
  assert.deepEqual(deeds([step(1, 'read_file', {path: 'a'}), step(2, 'read_file', {path: 'a'}), step(3, 'read_file', {path: 'b'}), step(4, 'read_harness', {}), step(5, 'map_harness', {}), step(6, 'run_tests', {}, false), step(7, 'run_tests', {}), step(8, 'made_up', {}), step(9, 'reply', {})]).map(d => d.text),
    ['读了 2 个文件', '看了自己的代码', '运行了测试，没成功', '运行了测试', '处理了一步']);
  assert.deepEqual([0, 59, 60, 80, 3600, 3840].map(span), ['1 秒', '59 秒', '1 分', '1 分 20 秒', '1 小时', '1 小时 4 分']);
});
await check('deleting a chat asks first, and a tool leads to the chat it was made in', async () => {
  const {app, calls} = setup(), gone = [];
  app.go = hash => gone.push(hash);
  app.ws.chats = [{...about}];
  chat(app, CHAT);
  app.answer = false;
  await skills.actions['talk-delete'](app);
  assert.deepEqual(calls.filter(([r]) => r === 'ws-chat-delete'), []);
  app.answer = true;
  await skills.actions['talk-delete'](app);
  assert.deepEqual(calls.filter(([r]) => r === 'ws-chat-delete'), [['ws-chat-delete', {id: CHAT}]]);
  app.reply = () => ({id: CHAT});
  await skills.actions['talk-about'](app, el('page_text'));
  assert.equal(app.about, null);
  app.reply = () => ({id: ''});
  await skills.actions['talk-about'](app, el('page_text'));
  assert.equal(app.about.name, 'page_text');
  assert.deepEqual(gone, ['skills', 'skills/chat/' + CHAT, 'skills/chat']);
  app.ws.updates = {...app.ws.updates, pending: [{id: 'p77', reason: '示例更改'}]};
  await skills.actions['talk-about'](app, el('patch:p77'));
  assert.deepEqual(app.about, {kind: 'patch', name: 'p77', title: '示例更改'});
});

await check('an older small tool leads to a chat that asks for the same thing as a new ability', async () => {
  const {app, calls} = setup(), gone = [];
  app.go = hash => gone.push(hash);
  app.close = () => {};
  app.S.forge = {tools: [{key: 'old-one', id: 1, title: '示例工具', spec: '示例作用', kind: 'text', time: 1}]};
  await skills.actions['talk-remake'](app, el('forge-old-one'));
  assert.match(app.drafts[''], /示例工具.*重做.*示例作用/s);
  assert.deepEqual([gone, calls.length], [['skills/chat'], 0]); // nothing is sent until the owner does
});

await check('what she hears becomes words in the message field, and nothing is sent by itself', async () => {
  const {wav} = await import('../web/ui-talk-voice.mjs'), loud = new Float32Array(48000).fill(.5), put = (name, value) => { const old = Object.getOwnPropertyDescriptor(globalThis, name); Object.defineProperty(globalThis, name, {value, configurable: true, writable: true}); return () => old ? Object.defineProperty(globalThis, name, old) : delete globalThis[name]; };
  const file = wav([loud, loud], 48000), head = new DataView(file.bytes);
  assert.deepEqual([file.seconds, head.getUint32(24, true), head.getUint32(40, true), file.bytes.byteLength], [2, 16000, 64000, 64044]);
  assert.equal(head.getInt16(44, true), 16384);
  const {app, calls} = setup();
  omits(chat(app), 'data-do="voice"');
  let port, stopped = 0, refuse = null; const sent = [];
  class Context { sampleRate = 48000; destination = {}; audioWorklet = {addModule: async () => {}}; async resume() {} async close() {} createMediaStreamSource() { return {connect: x => x}; } }
  class Node { constructor() { this.port = port = {}; } connect(x) { return x; } }
  const undo = [put('isSecureContext', true), put('AudioContext', Context), put('AudioWorkletNode', Node), put('navigator', {mediaDevices: {getUserMedia: async () => { if (refuse) throw refuse; return {getTracks: () => [{stop() { stopped++; }}]}; }}})];
  try {
    app.phone = true;
    omits(chat(app), 'data-do="voice"'); // a phone's page is never allowed to record
    app.phone = false;
    await skills.actions.voice(app);
    contains(chat(app), '请先选择语音识别服务', '#settings/model');
    app.S.hearing = [{id: 'h1', name: 'P ' + injection, host: 'x'}]; app.S.controls = {...app.S.controls, hearing: 'h1'};
    app.api.upload = async (blob, name, {to}) => { sent.push([blob.size, to]); if (sent.length === 1) throw Error('x'); return {text: '帮我记账'}; };
    const listen = async () => { await skills.actions.voice(app); contains(chat(app), '0:00', '取消', 'aria-label="说完了"'); noInjection(chat(app)); };
    await listen(); port.onmessage({data: new Float32Array(48000)});
    await skills.actions.voice(app);
    contains(chat(app), '没有听到声音'); assert.deepEqual([sent.length, stopped], [0, 1]);
    app.drafts[''] = '先说一句，';
    await listen(); port.onmessage({data: loud});
    await skills.actions.voice(app);
    contains(chat(app), '录音没有发出去', '重试');
    calls.length = 0;
    await skills.actions['voice-again'](app);
    assert.deepEqual([sent[1], app.drafts[''], app.voice, stopped], [[32044, 'ws-hear'], '先说一句，帮我记账', null, 2]);
    assert.deepEqual(calls, []);
    await listen(); skills.actions['voice-off'](app);
    assert.deepEqual([app.voice, stopped, sent.length], [null, 3, 2]);
    refuse = Object.assign(Error('no'), {name: 'NotAllowedError'});
    await skills.actions.voice(app);
    contains(chat(app), '没有麦克风权限');
  } finally { undo.forEach(f => f()); if (app.voice) clearInterval(app.voice.timer); }
});

await check('files wait beside the message, show how far they are and go with it once they can be read', async () => {
  const {app, calls} = setup(), gone = [], pick = (...names) => ({files: names.map(name => ({name, size: 2048, type: ''})), value: 'x'});
  app.go = hash => gone.push(hash);
  omits(chat(app), 'type="file"'); // a service that cannot read files offers no way to add one
  app.ws.files = {available: true};
  contains(chat(app), 'type="file"');
  const finish = [], answers = {};
  app.api.upload = (file, name, {progress}) => new Promise((done, fail) => { progress(.5); finish.push({name, done, fail}); });
  const reply = app.reply;
  app.reply = (route, body) => route === 'ws-upload-state' ? {items: body.ids.map(id => answers[id]).filter(Boolean)} : route === 'ws-upload-drop' ? {ok: true} : route === 'ws-chat-send' ? {id: CHAT, n: 1} : reply(route, body);
  const input = pick('表 ' + injection, '加密.pdf');
  const adding = skills.actions['talk-files'](app, input);
  assert.equal(input.value, '', 'the same file can be picked again');
  contains(chat(app), '正在上传 50%', '文件内容将发送到');
  noInjection(chat(app));
  assert.equal(finish.length, 1, 'one at a time');
  calls.length = 0;
  await skills.actions.talk(app, null);
  assert.deepEqual(calls, [], 'nothing is sent while a file is on its way');
  finish[0].done({id: 'u1', state: 'converting'});
  await new Promise(done => setTimeout(done, 5));
  finish[1].done({id: 'u2', state: 'converting'});
  await adding;
  contains(chat(app), '正在读取');
  answers.u1 = {id: 'u1', name: '别的名字', state: 'ready', kind: 'sheet', summary: '3 张表 ' + injection, notes: ['注 ' + injection]};
  answers.u2 = {id: 'u2', state: 'failed', message: '这个 PDF 有密码，去掉密码再传。'};
  await new Promise(done => setTimeout(done, 800));
  contains(chat(app), '3 张表', '这个 PDF 有密码', '移除没有读成的文件后');
  noInjection(chat(app));
  await skills.actions.talk(app, null);
  assert.equal(calls.filter(([r]) => r === 'ws-chat-send').length, 0, 'a file that was not read is never left out in silence');
  const bad = app.files[''].find(f => f.id === 'u2');
  skills.actions['talk-file-off'](app, el(bad.key));
  assert.deepEqual(calls.at(-1), ['ws-upload-drop', {id: 'u2'}]);
  await skills.actions.talk(app, null);
  const {request_id, ...rest} = calls.find(([r]) => r === 'ws-chat-send')[1];
  assert.deepEqual(rest, {text: '', line: null, files: ['u1']});
  assert.match(request_id, /^[0-9a-f]{32}$/);
  assert.deepEqual(gone, ['skills/chat/' + CHAT]);
  omits(chat(app), 'file-chip');
});

await check('deleting a conversation drops unsent files and cancels its upload', async () => {
  const {app, calls} = setup(), done = [];
  app.go = () => {};
  app.ws.chats = [{...about}];
  app.ws.files = {available: true};
  chat(app, CHAT);
  app.drafts[CHAT] = 'draft';
  app.files = {[CHAT]: [{key: 'ready', id: 'u1', state: 'ready'}, {key: 'converting', id: 'u2', state: 'converting'}],
    other: [{key: 'other', id: 'u3', state: 'ready'}]};
  app.api.upload = (file, name, {signal}) => new Promise(resolve => done.push({signal, resolve, name}));
  const file = name => ({name, size: 100, type: 'text/plain'});
  const adding = skills.actions['talk-files'](app, {files: [file('inflight'), file('queued')]});
  try {
    app.answer = false;
    await skills.actions['talk-delete'](app);
    assert.equal(done[0].signal.aborted, false);
    assert.equal(app.files[CHAT].length, 4);
    app.answer = true;
    await skills.actions['talk-delete'](app);
    assert.equal(app.drafts[CHAT], undefined);
    assert.equal(app.files[CHAT], undefined);
    assert.equal(done[0].signal.aborted, true);
    assert.deepEqual(app.files.other, [{key: 'other', id: 'u3', state: 'ready'}]);
    done[0].resolve({id: 'late', state: 'converting'});
    await adding;
    assert.equal(done.length, 1, 'a queued upload for the deleted chat never starts');
    assert.deepEqual(calls.filter(([r]) => r === 'ws-upload-drop').map(([, body]) => body.id).sort(), ['late', 'u1', 'u2']);
    delete app.files.other;
    assert.equal(waitingFiles(app), false);
  } finally {
    clearTimeout(app.filesTimer);
  }
});

await check('too large, too many and empty files are refused here, and what was sent keeps its files', async () => {
  const {app} = setup();
  app.ws.files = {available: true};
  app.api.upload = () => new Promise(() => {});
  chat(app);
  const MB = 1024 * 1024, file = (size, type = '') => ({name: 'a', size, type});
  skills.actions['talk-files'](app, {files: [file(33 * MB), file(40 * MB, 'video/mp4'), file(49 * MB, 'video/mp4'), file(0), ...Array(8).fill(file(9))]});
  assert.deepEqual(app.files[''].map(f => f.state === 'failed'), [true, false, true, true, ...Array(6).fill(false)]);
  contains(chat(app), '最大 32 MB', '最大 48 MB', '空文件', '最多添加 10 个');
  app.ws.chats = [{...about, blind: true}];
  app.reply = route => route === 'ws-chat' ? {chat: {...about, blind: true}, items: [said(1, 'you', '', {files: [{id: 'x', name: '图 ' + injection, kind: 'image', size: 9, summary: ''}]})], more: false} : app.ws;
  chat(app, CHAT);
  skills.enter(app);
  await new Promise(done => setTimeout(done, 20));
  const page = chat(app, CHAT);
  contains(page, 'files sent', `/api/ws-upload-thumb/${CHAT}/x`, '这个模型看不了图片');
  omits(page, 'class="bubble"');
  noInjection(page);
});

await check('the list of models keeps the newest of each family, everything in the subscription, both lines of one model and the one in use', async () => {
  const {newest} = await import('../web/ui-talk-models.mjs'), at = (route, model, profile) => ({line: {route, model, ...profile && {profile}}, label: model});
  const all = [{line: null, label: '正在用的'}, ...['gpt-6.1-terra', 'gpt-5.6-terra', 'gpt-6-sol'].map(m => at('subscription', m)), ...['gpt-6.1-terra', 'gpt-5.6-terra', 'gpt-6.3-astra', 'gpt-6.2-astra', 'gpt-5.5', 'gpt-5.5-2026-04-23', 'gpt-4o', 'gpt-4.1-mini'].map(m => at('openai', m)),
    ...['claude-sonnet-5-5', 'claude-sonnet-5-6', 'claude-haiku-5-5', 'claude-haiku-4-5-20251001', 'claude-opus-4-8', 'claude-opus-5-6', 'claude-opus-5'].map(m => at('anthropic', m)), ...['deepseek-flash', 'deepseek-v4-pro'].map(m => at('profile', m, 'p'))];
  const names = now => newest(all, now).map(l => l.line ? l.line.route[0] + ' ' + l.label : '');
  assert.deepEqual(names(null), ['', 's gpt-6.1-terra', 's gpt-5.6-terra', 's gpt-6-sol', 'o gpt-6.1-terra', 'o gpt-6.3-astra', 'o gpt-5.5', 'a claude-sonnet-5-6', 'a claude-haiku-5-5', 'a claude-opus-5-6', 'p deepseek-flash', 'p deepseek-v4-pro']);
  assert(names({route: 'openai', model: 'gpt-4o'}).includes('o gpt-4o'));
});

await check('the model of a new chat follows the last one, and a paid line says who receives the words', async () => {
  const {app, calls} = setup(), line = {route: 'anthropic', model: 'sample-paid'};
  app.lines = [{line: null, label: 'usual-model', paid: false, to: ''}, {line, label: '付费模型', paid: true, provider: 'Anthropic', to: '内容会发给Anthropic'}];
  app.ws.chats = [{...about, line}];
  app.reply = () => ({lines: app.lines});
  contains(chat(app), '按量计费，内容会发送到 Anthropic');
  await skills.actions['talk-line'](app, el('', ''));
  omits(chat(app), '内容会发送到');
  assert.deepEqual(calls.filter(([r]) => r !== 'ws-chat-lines'), []);
  app.ui = {};
  app.lines = app.lines.slice(0, 1);
  omits(chat(app), 'sample-paid');
  app.reply = () => { throw Error('请选择已配置的模型线路'); };
  app.ui = {};
  chat(app, CHAT);
  app.ui.chat = app.ws.chats[0];
  await skills.actions['talk-line'](app, el('', ''));
  assert.equal(app.ui.line, undefined, 'a refused choice goes back');
});

await check('a conversation that follows her chat shows the name of that model, once', async () => {
  const {menu} = await import('../web/ui-talk-models.mjs'), at = (route, model) => ({line: {route, model}, label: model, provider: 'P', paid: route !== 'subscription'});
  const a = at('anthropic', 'claude-sonnet-5-6'), b = at('subscription', 'gpt-6-sol'), usual = {line: null, same: a.line, label: a.label};
  const page = now => String(menu([usual, a, b], now));
  contains(page(null), '<option value="" selected="">claude-sonnet-5-6</option>');
  assert.equal(page(null).split('claude-sonnet-5-6').length, 2);
  assert(!page(b.line).includes('value="" selected'));
  contains(page(b.line), 'selected="">gpt-6-sol</option>');
  contains(page(a.line), '<option value="" selected="">claude-sonnet-5-6</option>');
  contains(String(menu([{...usual, label: 'local-one', same: {route: 'local', model: 'local-one'}}, b], null)), '<option value="" selected="">local-one</option>');
  contains(String(menu([], null)), '正在载入');
});

await check('opening a job reads its steps and carries open into cancel', async () => {
  const {app, calls} = setup();
  await skills.actions.work(app, el('job-j3'));
  await skills.painted(app);
  await skills.actions.stop(app, el('job-j1'));
  assert.deepEqual(calls, [
    ['ws-state', {open: ['j3']}],
    ['ws-cancel', {id: 'j1', open: ['j3']}],
  ]);
});

await check('what did not work is in sight for three days, then only in the record', () => {
  const {app} = setup();
  const job = {id: 'j9', goal: '旧任务', state: 'failed', needs: '用完了 40 步还没做完', updated_at: now - 86400};
  app.ws.jobs.push(job);
  contains(row(render(app), 'job-j9'), '没做成', '做了很久还没做完', '跟她聊');
  job.updated_at = now - 4 * 86400;
  omits(render(app), '旧任务');
  contains(render(app, 'more'), '旧任务');
});

await check('patch diff reads are escaped and read-only', async () => {
  const {app, calls} = setup();
  await skills.actions.work(app, el('job-j5'));
  app.reply = () => ({id: 'p1', diff: '+<script>bad</script>\n-旧内容'});
  await readChanges(app, el('p1'));
  const html = render(app);
  assert.deepEqual(calls, [['ws-patch', {id: 'p1'}]]);
  contains(html, '+&lt;script&gt;bad&lt;/script&gt;', '-旧内容');
  omits(row(html, 'job-j5'), '<textarea', 'contenteditable');
  noInjection(html);
});

await check('rollback of a tool version and revocation of a QQ grant ask first', async () => {
  const {app, calls, prompts} = setup();
  const grant = JSON.stringify(['set_group_kick', 'all']);
  app.answer = false;
  await skills.actions.version(app, el('tool-page_text|1'));
  await skills.actions.revoke(app, el(grant));
  assert.equal(prompts.length, 2);
  assert.deepEqual(calls, []);
  app.answer = true;
  await skills.actions.version(app, el('tool-page_text|1'));
  await skills.actions.revoke(app, el(grant));
  assert.deepEqual(calls, [
    ['ws-revert', {kind: 'tool', name: 'page_text', version: 1, open: []}],
    ['ws-revoke', {action: 'set_group_kick', scope: 'all', open: []}],
  ]);
});

async function decide(app, id, allow) {
  const item = todos(app).find(t => t.id === id || t.key.startsWith('fix-') && id === 's');
  assert(item, 'missing pending decision for ' + id);
  return todos.answer(app, {dataset: {arg: item.key}, closest: () => ({querySelector: () => null})}, allow);
}
for (const [name, id, allow, route, payload] of [
  ['approve an update', 'p1', true, 'ws-update-approve', {patch_id: 'p1', allow: true}],
  ['deny an update', 'p1', false, 'ws-update-approve', {patch_id: 'p1', allow: false}],
  ['retry a repair', 's', true, 'ws-repair', {signature: 's', op: 'retry'}],
]) {
  await check(name + ' with the current open jobs', async () => {
    const {app, calls, prompts} = setup();
    await skills.actions.work(app, el('job-j3'));
    await decide(app, id, allow);
    assert.deepEqual(calls.map(([name]) => name), [route, 'state', 'ws-state'], 'decision, then refresh both views');
    assert.equal(prompts.length, 0, 'the visible approval button is the decision');
    assert.deepEqual(calls[0], [route, payload]);
    assert(app.ui.work.has('job-j3'), 'the opened job stays open');
  });
}

await check('a repair she gave up on can be tried again, switched off or talked about', async () => {
  const {app, calls} = setup();
  const card = row(cards(app), todos(app).find(t => t.key.startsWith('fix-')).key);
  contains(card, '修不好', '再试一次', '停用', '跟她聊', '需要处理 ' + escaped);
  noInjection(card);
  await decide(app, 's', false);
  assert.deepEqual(calls.slice(0, 2), [['ws-revert', {kind: 'tool', name: 'page_text', version: 0}], ['ws-repair', {signature: 's', op: 'resolve'}]], 'off before the repair is closed');
  const resting = setup();
  resting.app.ws.tools[0].active = false;
  await decide(resting.app, 's', false);
  assert.equal(resting.calls[0][0], 'ws-repair', 'nothing to switch off');
});

await check('an update refused by the service keeps its reason and unrelated approvals', async () => {
  const {app, calls} = setup();
  const reason = '此请求已处理或已失效';
  app.reply = () => { throw Error(reason); };
  await decide(app, 'p1', true);
  const shown = cards(app);
  assert.deepEqual(calls.map(([route]) => route), ['ws-update-approve']);
  contains(shown, reason, '设置群名 ' + escaped);
});

await check('an update that failed its tests or the check says so and leads to a conversation', async () => {
  const {app} = setup();
  await skills.actions.work(app, el('patch-p3'));
  contains(render(app), '没做成', '测试没有通过，没有安装。', '失败 ' + escaped);
  assert.deepEqual(args(row(render(app), 'patch-p3'), 'talk-job'), ['patch-p3']);
  app.ws.updates.patches.find(p => p.id === 'p3').state = 'check_failed';
  contains(render(app), '检查没有通过，没有安装。');
});

await check('what broke is a mark on the ability, without a list and without the raw error', () => {
  const {app} = setup();
  app.ws.needs_human = [];
  const html = render(app);
  contains(html, '正在修');
  omits(html, '工具故障', 'Trace');
  noInjection(html);
});

await check('restart and rollback are confined to maintenance and require confirmation', async () => {
  const {app, calls, prompts} = setup();
  omits(render(app) + render(app, 'more'), 'data-do="restart"', 'data-do="rollback"');
  contains(upkeep(app), '新版本已准备就绪', '立即安装', '最晚', '恢复上一版本');
  assert.equal(args(upkeep(app), 'restart').length, 1);
  assert.equal(args(upkeep(app), 'rollback').length, 1);
  app.answer = false;
  await system.actions.restart(app);
  await system.actions.rollback(app);
  assert.deepEqual(calls, []);
  assert.equal(prompts.length, 2);
  for (const {text} of prompts) assert(text.length > 20);
  app.answer = true;
  await system.actions.restart(app);
  await system.actions.rollback(app);
  assert.deepEqual(calls, [['ws-restart', {open: []}], ['ws-rollback', {open: []}]]);
});

await check('maintenance distinguishes observation, busy replies and idle restart', async () => {
  const {app, calls, prompts} = setup();
  app.S.restart = {waiting: null, probation: {patch_id: 'p2', running: true, restarted_at: now, seconds: 600}, busy: true};
  const probation = upkeep(app);
  contains(probation, '新版本已安装，正在检查', '将自动恢复上一版本', 'data-do="restart"');
  omits(probation, '立即安装');
  assert.match(probation, /<button[^>]*data-do="restart"[^>]*\sdisabled/);
  app.answer = false;
  await system.actions.restart(app);
  contains(prompts[0].text, '正在生成的回复将取消');
  assert.deepEqual(calls, []);
  app.S.restart = {waiting: null, probation: null, busy: false};
  contains(upkeep(app), '运行正常', 'data-do="restart"');
  assert.doesNotMatch(upkeep(app), /<button[^>]*data-do="restart"[^>]*\sdisabled/);
  omits(upkeep(app), '正在观察', '立即安装');
});

await check('maintenance explains how to restart when the service has no restart control', () => {
  const {app} = setup();
  app.S.restart = null;
  contains(upkeep(app), '请在这台 Mac 上操作');
});

const spend = {day: '2026-12-19', cap: 2, talk: {usd: .42, tokens: 1, unpriced: 0}, auto: {usd: .8, tokens: 1, unpriced: 0, cap_usd: 2, cap_tokens: 2_000_000, left: .6}, subscription: false};
await check('spending: talking is not limited, working by herself is, and more is only offered once it is used up', async () => {
  const {app, calls} = setup();
  app.ws.spend = structuredClone(spend);
  contains(String(auto(app)), '跟你聊', '$0.42', '不设上限', '$0.80 / $2.00', 'width:40%', '以账单为准');
  omits(String(auto(app)), 'data-do="spend-more"');
  contains(chat(app), '今天花了 $1.22');
  Object.assign(app.ws.spend.auto, {usd: 2.1, left: 0});
  contains(String(auto(app)), '你仍然可以跟她聊', 'data-do="spend-more"');
  await usage.actions['spend-more'](app, el());
  await usage.actions['spend-cap'](app, el('', '5'));
  assert.deepEqual(calls.filter(([r]) => r.startsWith('ws-spend')), [['ws-spend-more', {}], ['ws-spend-cap', {usd: 5}]]);
  app.ws.spend = {...spend, subscription: true};
  contains(chat(app), '订阅内，今天约合 $1.22');
  app.ws.spend = {...spend, talk: {usd: 0, tokens: 30000, unpriced: 30000}, auto: {...spend.auto, usd: 0}};
  contains(chat(app), '今天用了 3 万 Token');
});

await check('mixed spending only says the paid portion was spent', () => {
  const {app} = setup();
  app.ws.spend = {...spend, talk: {...spend.talk, paid_usd: .12, subscription_usd: .3},
    auto: {...spend.auto, paid_usd: .3, subscription_usd: .5}};
  contains(chat(app), '今天花了 $0.42');
  omits(chat(app), '今天花了 $1.22');
});

await check('unavailable round limits say why the settings are absent', () => {
  const {app} = setup({...fixture, limits: {available: false}});
  const html = upkeep(app);
  omits(html, 'limits.model_calls_per_turn', 'limits.reply_chars');
  assert.match(text(html), /(?:上限|限制).{0,20}(?:没有接上|未就绪|暂时不可用)/, 'an unavailable limits service is explained');
});

await check('the long-term rules editor escapes the draft, validates length and posts the changed text only', async () => {
  const {app, calls} = setup();
  const html = String(persona.view(app).body);
  contains(html, '长期要求', '准则 ' + escaped);
  noInjection(html);
  persona.actions.edit(app, el('overlay'));
  contains(String(app.sheet()), '准则 ' + escaped, '/ 6000');
  assert.deepEqual(calls, []);
  persona.actions['text-type'](app, el('', '字'.repeat(6001)));
  await persona.actions['text-save'](app);
  assert.deepEqual(calls, []);
  contains(String(app.sheet()), '不能超过 6000 个字');
  persona.actions['text-type'](app, el('', '新准则 <i>'));
  await persona.actions['text-save'](app);
  assert.equal(app.sheet, null);
  assert.deepEqual(calls, [['ws-overlay', {text: '新准则 <i>'}]]);
});

await check('saving the original long-term rules is a no-op', async () => {
  const {app, calls} = setup();
  persona.actions.edit(app, el('overlay'));
  await persona.actions['text-save'](app);
  assert.equal(calls.length, 0, 'an unchanged overlay requires no save');
});

await check('the per-round limit has bounded choices', () => {
  const {app} = setup();
  for (const [object, key, action, low, high, step, view] of [
    [app.ws.limits.values, 'model_calls_per_turn', 'limits.model_calls_per_turn', 1, 16, 1, upkeep],
  ]) {
    for (const [value, disabled, enabled] of [[low, low - step, low + step], [high, high + step, high - step]]) {
      object[key] = value;
      const stepButtons = buttons(view(app)).filter(tag => tag.includes(`data-arg="${action}"`));
      assert.equal(stepButtons.length, 2);
      assert.match(stepButtons.find(tag => tag.includes(`data-to="${disabled}"`)) || '', /\bdisabled\b/);
      assert.doesNotMatch(stepButtons.find(tag => tag.includes(`data-to="${enabled}"`)) || 'disabled', /\bdisabled\b/);
    }
  }
});

await check('saving the round limit sends only the chosen change', async () => {
  const {app, calls} = setup();
  render(app);
  upkeep(app);
  assert.deepEqual(calls, []);
  const step = (arg, to) => ({dataset: {arg, to: String(to)}});
  system.actions.step(app, step('limits.model_calls_per_turn', 12));
  await new Promise(done => setTimeout(done, 500));
  assert.deepEqual(calls, [
    ['ws-limits', {patch: {model_calls_per_turn: 12}, open: []}],
  ]);
});

/** The page about her, with a service that answers when it is told to. */
function character(tastes = []) {
  const calls = [], app = createApp({now: () => now * 1000, api: (route, body) => new Promise((yes, no) => calls.push({route, body: structuredClone(body), yes, no}))});
  Object.assign(app, {S: structuredClone(sample), ws: {available: true, overlay: '旧要求', overlay_default: '旧要求'}, room: 'sample-room'});
  Object.assign(app.S.settings, {persona: '旧性格', tastes: structuredClone(tastes)});
  app.open = view => { app.sheet = {view}; };
  app.close = only => { if (!only || only === app.sheet) app.sheet = null; };
  app.refresh = async () => {};
  return {app, calls, sheet: () => app.sheet ? String(app.sheet.view()) : '', act: (name, arg) => persona.actions[name](app, arg)};
}
const taste = (topic, stance) => ({elements: {topic: {value: topic}, stance: {value: stance}}});
const settle = () => new Promise(resolve => setImmediate(resolve));
const saves = html => buttons(html).filter(tag => tag.includes('class="btn go"'));

await check('a text about her is saved once, says so meanwhile, and stays open when it is refused', async () => {
  for (const [id, route, sent] of [['overlay', 'ws-overlay', {text: '新的要求'}], ['persona', 'settings', {room: 'sample-room', patch: {persona: '新的要求'}}]]) {
    const {app, calls, sheet, act} = character();
    act('edit', el(id));
    app.ui.draft.text = '新的要求';
    assert(!saves(sheet())[0].includes('disabled'), id);
    const first = act('text-save');
    await settle();
    assert(saves(sheet())[0].includes('disabled'), id + ' can be pressed again');
    contains(sheet(), '正在保存');
    act('text-save');
    await settle();
    assert.deepEqual(calls.map(c => [c.route, c.body]), [[route, sent]], id);
    assert(app.sheet, id + ' closed before the answer came');
    calls[0].no(Error('暂时不可用'));
    await first;
    contains(sheet(), '暂时不可用', '新的要求');
    omits(sheet(), '正在保存');
    const second = act('text-save');
    await settle();
    calls[1].yes({overlay: '新的要求'});
    await second;
    assert.equal(app.sheet, null);
  }
});

await check('a like or dislike is added or removed once however often the button is pressed', async () => {
  const list = [{topic: '甲', stance: '一'}, {topic: '乙', stance: '二'}, {topic: '丙', stance: '三'}];
  for (const [open, name, form, expected] of [['-1', 'taste-save', taste('丁', '四'), [...list, {topic: '丁', stance: '四'}]], ['1', 'taste-drop', undefined, [list[0], list[2]]]]) {
    const {app, calls, sheet, act} = character(list);
    act('taste', el(open));
    const first = act(name, form);
    await settle();
    assert(saves(sheet())[0].includes('disabled') && (open === '-1' || buttons(sheet()).find(tag => tag.includes('taste-drop')).includes('disabled')), name);
    act(name, form);
    await settle();
    omits(sheet(), 'role="alert"');
    calls[0].yes({});
    await first;
    await settle();
    assert.deepEqual(calls.map(c => [c.route, c.body.patch]), [['character-save', {tastes: expected}]], name);
  }
});

await check('a like is saved with plain spaces, and an emoji that cannot be stored is named', async () => {
  const {calls, sheet, act} = character();
  act('taste', el('-1'));
  await act('taste-save', taste('全家福', '喜欢\u{1F468}\u200d\u{1F469}\u200d\u{1F467}'));
  assert.deepEqual(calls, []);
  contains(sheet(), '特殊字符或表情');
  act('taste-save', taste('动画\u3000电影 ', '喜欢\u00a0画面'));
  await settle();
  assert.deepEqual(calls[0].body.patch, {tastes: [{topic: '动画 电影', stance: '喜欢 画面'}]});
});

await check('a list changed on another device never loses the wrong entry', async () => {
  const [a, b, c] = ['甲', '乙', '丙'].map(topic => ({topic, stance: '喜欢'}));
  const gone = async (now, name, form) => {
    const {app, calls, sheet, act} = character([a, b, c]);
    act('taste', el('1'));
    app.S.settings.tastes = now; // what the next poll brings
    act(name, form);
    await settle();
    return {sent: calls[0]?.body.patch.tastes, sheet: sheet()};
  };
  assert.deepEqual((await gone([b, c], 'taste-drop')).sent, [c]);
  assert.deepEqual((await gone([b, c], 'taste-save', taste('乙', '讨厌'))).sent, [{topic: '乙', stance: '讨厌'}, c]);
  for (const [name, form] of [['taste-drop'], ['taste-save', taste('乙', '讨厌')]]) {
    const {sent, sheet} = await gone([a, c], name, form);
    assert.equal(sent, undefined, name);
    contains(sheet, '此项已更改，请重新打开。');
  }
});

await check('of two likes that differ only in their other names the right one goes', async () => {
  const twins = [{topic: '茶', stance: '爱', also: ['绿茶']}, {topic: '茶', stance: '爱', also: ['红茶']}], {calls, act} = character(twins);
  act('taste', el('1'));
  act('taste-drop');
  await settle();
  assert.deepEqual(calls[0].body.patch.tastes, [twins[0]]);
});

await check('a text stays with the one it was opened for when somebody else is put on meanwhile', async () => {
  const {app, calls, act} = character(), [a, b] = ['dragon', 'lady'].map(id => ({id, name: id, persona: '旧性格', tastes: []}));
  app.cast = {characters: [a, b]};
  app.S.character = a;
  act('edit', el('persona'));
  app.ui.draft.text = '新的要求';
  app.S.character = b; // what the next poll brings
  act('text-save');
  await settle();
  assert.deepEqual([calls[0].route, calls[0].body], ['character-save', {id: 'dragon', patch: {persona: '新的要求'}}]);
});

await check('a save that ends late leaves the sheet opened since', async () => {
  const {app, calls, act} = character([{topic: '甲', stance: '一'}]);
  for (const [first, name, form] of [['persona', 'text-save'], ['overlay', 'text-save'], ['0', 'taste-save', taste('甲', '二')], ['0', 'taste-drop']]) {
    act(form || name === 'taste-drop' ? 'taste' : 'edit', el(first));
    if (name === 'text-save') app.ui.draft.text = '新的要求';
    const saving = act(name, form);
    await settle();
    app.close();
    act('edit', el('relationship'));
    const next = app.sheet;
    calls.at(-1).yes({overlay: '新的要求'});
    await saving;
    assert.equal(app.sheet, next, first + ' ' + name);
  }
});

if (failures.length) {
  console.error(`Workshop checks: ${passed} passed, ${failures.length} failed — ${failures.join('; ')}`);
  process.exit(1);
}
console.log(`Workshop checks: ${passed} passed (jobs, decisions, permissions, recovery, restart, budgets and exact action payloads).`);
process.exit(0);
