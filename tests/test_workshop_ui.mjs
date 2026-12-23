// The workbench's jobs, decisions, repairs, quotas and maintenance. Plain Node, synthetic data only.
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {ApiError, words} from '../web/ui-api.mjs';
import {createApp} from '../web/ui-store.mjs';
import {works} from '../web/ui-skill-logic.mjs';
import {readChanges, todos, todoList} from '../web/ui-todos.mjs';
import persona from '../web/ui-persona.mjs';
import skills from '../web/ui-skills.mjs';
import system from '../web/ui-system.mjs';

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
const render = (app, part = 'active') => {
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

await check('which jobs are open, their states, and their collapsed summaries', () => {
  const {app} = setup();
  const active = render(app), past = render(app, 'history');
  const queued = row(active, 'job-j1'), grant = row(active, 'job-j2');
  const finished = row(past, 'job-j3'), update = row(active, 'job-j5');
  contains(active, '描述需要的新能力', 'data-submit="teach"', '学习中');
  contains(queued, '写工具 ' + escaped, '排队中', '前面还有 1 项任务。', 'aria-expanded="false"');
  contains(grant, '改群名', '等待授权', '需要一项 QQ 权限');
  contains(finished, '记笔记', '已完成，无需安装', 'aria-expanded="false"');
  omits(active, '记笔记');
  omits(finished, 'write_file', 'data-do="diff"');
  contains(update, '调整提示', '等待批准');
  noInjection(active + past);
});

await check('opening job details keeps thoughts, results, queue details and technical IDs safe', async () => {
  const {app} = setup();
  for (const id of ['j1', 'j3', 'j4', 'j5']) await skills.actions.work(app, el('job-' + id));
  const active = render(app), past = render(app, 'history');
  const finished = row(past, 'job-j3'), changed = row(past, 'job-j4');
  contains(row(active, 'job-j1'), '前面还有 1 个任务 ' + escaped);
  contains(finished, 'aria-expanded="true"', '总结 ' + escaped, '想 ' + escaped, '结果 ' + escaped, 'write_file');
  omits(finished, 'data-do="diff"');
  contains(changed, '已安装', '调整后的总结 ' + escaped, '测试已通过，待安装', '已测试 420 项，全部通过。');
  assert.deepEqual(args(changed, 'diff'), ['p2', 'p4&quot;' + escaped]);
  assert(changed.indexOf('调整后的总结 ' + escaped) < changed.indexOf('查看更改'), 'a job summary precedes its patches');
  omits(everyday(changed), 'p2', 'p4');
  contains(past, '安装后出现问题，已恢复上一版本', '健康检查 ' + escaped);
  noInjection(active + past);
});

await check('cancel is offered only for active jobs', async () => {
  const {app} = setup();
  await skills.actions.work(app, el('job-j2'));
  assert.deepEqual(args(render(app) + render(app, 'history'), 'stop').sort(), ['job-j1', 'job-j2']);
});

await check('completed jobs may be retried even with a pending patch', async () => {
  const {app} = setup();
  for (const id of ['j3', 'j4', 'j5']) await skills.actions.work(app, el('job-' + id));
  assert.deepEqual(args(render(app) + render(app, 'history'), 'retry').sort(), ['job-j3', 'job-j4', 'job-j5'],
    'all three completed jobs can be retried');
});

await check('ability source, old versions, hooks and unsaved workspace changes', async () => {
  const {app, calls} = setup();
  const known = render(app, 'known');
  contains(known, '已掌握', '正文 ' + escaped, '描述 ' + escaped);
  omits(known, 'before_turn');
  noInjection(known);
  await skills.actions.ability(app, el('tool-page_text'));
  const sheet = () => String(app.sheet());
  contains(sheet(), '完成前仍使用当前版本', '第 1 版', '第 2 版', '使用此版本', '使用中', '查看代码');
  assert.deepEqual(args(sheet(), 'version'), ['tool-page_text|1']);
  app.reply = () => ({path: 'tools/page_text.py', text: 'print("' + injection + '")\n</pre><script>x</script>'});
  await skills.actions.code(app, el('tools/page_text.py'));
  assert.deepEqual(calls, [['ws-file', {path: 'tools/page_text.py'}]]);
  contains(sheet(), '<pre>', '&lt;/pre&gt;&lt;script&gt;');
  omits(sheet(), '<textarea', 'contenteditable');
  noInjection(sheet());
});

await check('QQ and update approvals show the scope, consequences and folded diffs', () => {
  const {app} = setup();
  const shown = cards(app);
  const qq = row(shown, todos(app).find(t => t.key.startsWith('qq-')).key);
  const pending = row(shown, todos(app).find(t => t.id === 'p1').key);
  const ready = row(shown, todos(app).find(t => t.id === 'p2').key);
  const granted = render(app, 'grants');
  contains(qq, '设置群名 ' + escaped, '原因 ' + escaped, '始终允许', '拒绝', '在所有群聊和私聊中允许', '将更改 QQ 上的内容');
  contains(pending, '改回复 ' + escaped, '受保护的文件', '技术细节', '+' + escaped, '批准并测试');
  contains(ready, '更新已通过测试，可以安装', '约 30 秒内无法回复');
  assert.deepEqual(args(ready, 'todo-yes').length, 1);
  contains(granted, '所有群聊和私聊', '踢人 ' + escaped, '撤销');
  assert.equal(args(granted, 'revoke').length, 1);
  omits(render(app, 'known'), 'data-do="todo-yes"');
  omits(render(app, 'history'), 'data-do="todo-yes"');
  noInjection(shown + granted);
});

await check('a standing QQ grant can be revoked', () => {
  const {app} = setup();
  const approval = cards(app);
  contains(approval, '始终允许', '在所有群聊和私聊中允许');
  contains(render(app, 'grants'), '撤销');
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
  assert.match(html, /<textarea\b[^>]*\bdisabled\b/);
  noInjection(html);
});

await check('unavailable update service disables patch decisions', () => {
  const {app} = setup({...fixture, updates: {available: false, patches: [{id: 'p1', reason: '示例'}]}});
  assert(!todos(app).some(t => t.key.startsWith('patch-')));
  omits(render(app) + render(app, 'history'), 'data-do="redo"');
});

await check('unavailable update service explains that changes can only be saved', async () => {
  const {app} = setup({...fixture, updates: {available: false, patches: [{id: 'p1', job: 'j5', reason: '示例'}]}});
  await skills.actions.work(app, el('job-j5'));
  const html = render(app) + render(app, 'history');
  assert.match(text(html), /尚未就绪.{0,80}将保存但不会安装/s, 'updates unavailable should explain saves without installation');
});

await check('only unsuperseded failed tool builds and ongoing work stay active', () => {
  const {app} = setup({available: true, updates: {available: true}});
  contains(render(app), '暂无进行中的任务。');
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
  assert.deepEqual(args(render(app, 'history'), 'work').sort(), past.map(x => x.key).sort());
});

await check('submitting a goal keeps the draft through failure and clears it after success', async () => {
  const {app, calls} = setup();
  const goal = '草稿 <b>', field = {value: goal};
  const form = {querySelector: () => field};
  skills.actions.draft(app, el('', ''));
  await skills.actions.teach(app, form);
  assert.deepEqual(calls, []);
  skills.actions.draft(app, el('', goal));
  contains(render(app), '草稿 &lt;b&gt;');
  render(app, 'history');
  contains(render(app), '草稿 &lt;b&gt;');
  app.reply = () => { throw Error('暂时无法提交，请重试。'); };
  try {
    await skills.actions.teach(app, form);
    assert.equal(field.value, goal);
    contains(render(app), '草稿 &lt;b&gt;', '暂时无法提交，请重试。');
    app.reply = () => app.ws;
    await skills.actions.teach(app, form);
    assert.equal(field.value, '');
    omits(render(app), '草稿 &lt;b&gt;');
    await skills.actions.teach(app, form);
    assert.deepEqual(calls, [
      ['ws-submit', {goal, open: []}], ['ws-submit', {goal, open: []}],
    ]);
  } finally {
    skills.actions.draft(app, el('', ''));
  }
});

await check('overlong goals are refused before submission', async () => {
  const {app, calls} = setup();
  const goal = '字'.repeat(4001), field = {value: goal};
  assert.match(render(app), /<textarea\b[^>]*maxlength="4000"/);
  skills.actions.draft(app, el('', goal));
  try {
    await skills.actions.teach(app, {querySelector: () => field});
    assert.equal(calls.length, 0, 'more than 4000 characters must not be posted');
  } finally {
    skills.actions.draft(app, el('', ''));
  }
});

await check('failed submissions never show private diagnostic text', async () => {
  const {app} = setup();
  const goal = '练习写测试', diagnostic = 'private upstream diagnostic at /internal/example';
  const field = {value: goal};
  skills.actions.draft(app, el('', goal));
  app.reply = () => { throw new ApiError(words('任务没有收下：' + diagnostic, 409), 409); };
  try {
    await skills.actions.teach(app, {querySelector: () => field});
    assert.equal(field.value, goal);
    omits(render(app), diagnostic);
  } finally {
    skills.actions.draft(app, el('', ''));
  }
});

await check('opening a job reads its steps and carries open into retry and cancel', async () => {
  const {app, calls} = setup();
  await skills.actions.work(app, el('job-j3'));
  await skills.painted(app);
  await skills.actions.retry(app, el('job-j3'));
  await skills.actions.stop(app, el('job-j1'));
  await skills.actions.work(app, el('job-j3'));
  await skills.painted(app);
  assert.deepEqual(calls, [
    ['ws-state', {open: ['j3']}],
    ['ws-retry', {id: 'j3', open: ['j3']}],
    ['ws-cancel', {id: 'j1', open: ['j3']}],
  ]);
  assert.deepEqual(args(render(app, 'history'), 'retry'), [], 'closing a job hides its retry again');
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
  ['install a tested update', 'p2', true, 'ws-update-deploy', {patch_id: 'p2'}],
  ['retry a repair', 's', true, 'ws-repair', {signature: 's', op: 'retry'}],
  ['resolve a repair', 's', false, 'ws-repair', {signature: 's', op: 'resolve'}],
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

await check('an update refused by the service keeps its reason and unrelated approvals', async () => {
  const {app, calls} = setup();
  const reason = '此请求已处理或已失效';
  app.reply = () => { throw Error(reason); };
  await decide(app, 'p1', true);
  const shown = cards(app);
  assert.deepEqual(calls.map(([route]) => route), ['ws-update-approve']);
  contains(shown, reason, '设置群名 ' + escaped);
});

await check('a failed update offers another test and sends exactly the patch ID', async () => {
  const {app, calls} = setup();
  const html = render(app);
  assert.deepEqual(args(row(html, 'patch-p3'), 'redo'), ['patch-p3']);
  await skills.actions.work(app, el('patch-p3'));
  contains(render(app), '测试未通过，未安装', '失败 ' + escaped);
  await skills.actions.redo(app, el('patch-p3'));
  assert.deepEqual(calls, [['ws-update-request', {patch_id: 'p3', open: []}]]);
});

await check('incidents and repairs have separate actions and diagnostics are escaped', async () => {
  const {app, calls, prompts} = setup();
  await skills.actions.work(app, el('fault-i1'));
  const html = render(app);
  contains(html, '工具故障', 'Trace ' + escaped, '修复失败', '重试', '停止修复');
  assert.deepEqual(args(row(html, 'fault-i1'), 'drop'), ['fault-i1']);
  noInjection(html);
  await skills.actions.drop(app, el('fault-i1'));
  assert.deepEqual(calls, [['ws-incident', {id: 'i1', open: []}]]);
  assert.equal(prompts.length, 0);
});

await check('restart and rollback are confined to maintenance and require confirmation', async () => {
  const {app, calls, prompts} = setup();
  omits(render(app) + render(app, 'history'), 'data-do="restart"', 'data-do="rollback"');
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

await check('the learning budget shows usage, size choices, and today-only bonus', async () => {
  const {app, calls} = setup();
  const html = render(app);
  contains(html, '学习额度', '今日已用 25%', '500,000', '2,000,000', '今日临时额度', '仅今天有效', '半天的额度');
  const bonus = html.match(/<select\b[^>]*data-change="dev-bonus"[^>]*>[\s\S]*?<\/select>/)?.[0] || '';
  contains(bonus, 'value="1000000"');
  await skills.actions['dev-bonus'](app, el('', '1000000'));
  assert.deepEqual(calls, [['ws-bonus', {tokens: 1_000_000, open: []}]]);
});

await check('the learning budget shows how many units remain', () => {
  const {app} = setup();
  contains(render(app), '1,500,000');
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

await check('daily amount, steps and per-round limits have bounded choices', () => {
  const {app} = setup();
  const daily = render(app).match(/<select\b[^>]*data-change="dev-daily"[^>]*>[\s\S]*?<\/select>/)?.[0] || '';
  const amounts = [...daily.matchAll(/<option value="([^"]*)"/g)].map(m => Number(m[1]));
  assert.deepEqual(amounts, [0, 1_000_000, 2_000_000, 4_000_000, 10_000_000, 20_000_000]);
  for (const [object, key, action, low, high, step, view] of [
    [app.ws.settings, 'dev_max_steps', 'dev.steps', 5, 200, 5, render],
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

await check('saving daily amount, step count and round limit sends only the chosen changes', async () => {
  const {app, calls} = setup();
  render(app);
  upkeep(app);
  assert.deepEqual(calls, []);
  await skills.actions['dev-daily'](app, el('', '4000000'));
  const step = (arg, to) => ({dataset: {arg, to: String(to)}});
  skills.actions.step(app, step('dev.steps', 60));
  system.actions.step(app, step('limits.model_calls_per_turn', 12));
  await new Promise(done => setTimeout(done, 500));
  assert.deepEqual(calls, [
    ['ws-dev-config', {dev_tokens: 4_000_000, open: []}],
    ['ws-dev-config', {dev_max_steps: 60, open: []}],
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
    assert.deepEqual(calls.map(c => c.body.patch), [{tastes: expected}], name);
    assert.deepEqual(app.S.settings.tastes, expected);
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
