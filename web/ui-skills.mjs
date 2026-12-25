// 能力: the conversations with her, what she can do, and everything needed less often. Each part lives in its own file.
import {html} from './ui-dom.mjs';
import {waiting} from './ui-kit.mjs';
import {follow} from './ui-skill-work.mjs';
import {budgetActions, costs, master} from './ui-skill-budget.mjs';
import {jobActions} from './ui-skill-jobs.mjs';
import {known, knownActions} from './ui-skill-known.mjs';
import {given, grantActions, grants, lookup} from './ui-skill-grants.mjs';
import {past, pastActions} from './ui-skill-history.mjs';
import {enterTalk, takeFiles, talk, talkActions, tickTalk} from './ui-talk.mjs';
import {side} from './ui-talk-log.mjs';

const more = app => !app.ws && !app.wsError ? waiting() : html`${master(app)}${given(app)}${lookup(app)}${app.ws?.spend ? costs(app, '今天的花费') : ''}${past(app)}`;
const PARTS = {known: ['她会的', known], more: ['更多', more]};
const barred = app => app.S.unavailable?.includes('工具工坊');

export default {
  title: '能力',
  enter(app) { app.workshop(); enterTalk(app); },
  tick: app => tickTalk(app),
  files: takeFiles,
  view(app) {
    if (barred(app)) return {title: '能力', body: html`<div class="page skills"><p class="quiet">${app.S.platform} 暂不支持工具工坊。</p>${grants(app)}</div>`};
    const here = app.route.part;
    if (here === 'chat') return talk(app);
    if (!PARTS[here]) return {title: '能力', list: side(app), bar: html`<i></i>`, body: ''};
    return {title: PARTS[here][0], list: side(app), deep: true, back: '#skills', body: html`<div class="page skills" data-key="${here}">${PARTS[here][1](app)}</div>`};
  },
  painted: app => { if (!barred(app) && app.route?.part !== 'chat') follow(app); },
  actions: {...jobActions, ...budgetActions, ...knownActions, ...grantActions, ...pastActions, ...talkActions},
};
