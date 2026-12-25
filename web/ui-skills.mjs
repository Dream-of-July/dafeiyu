// 能力: the conversations with her, what she can do, what she may do, and what runs in the background. Each part lives in its own file.
import {html, attr} from './ui-dom.mjs';
import {follow} from './ui-skill-work.mjs';
import {budgetActions} from './ui-skill-budget.mjs';
import {jobActions, learning} from './ui-skill-jobs.mjs';
import {known, knownActions} from './ui-skill-known.mjs';
import {grantActions, grants} from './ui-skill-grants.mjs';
import {past, pastActions} from './ui-skill-history.mjs';
import {enterTalk, talk, talkActions, tickTalk} from './ui-talk.mjs';
import {side} from './ui-talk-log.mjs';

/** Two places, each with a second page that is needed less often. */
const PARTS = {known: ['她会的', known], grants: ['权限', grants], active: ['后台任务', learning], history: ['记录', past]};
const PAIRS = [['known', 'grants'], ['active', 'history']];
const tabs = here => html`<nav class="tabs-in" aria-label="分类">${PAIRS.find(p => p.includes(here)).map(id => html`<a href="#skills/${id}"${attr('aria-current', id === here, 'page')}>${PARTS[id][0]}</a>`)}</nav>`;
const barred = app => app.S.unavailable?.includes('工具工坊');

export default {
  title: '能力',
  enter(app) { app.workshop(); enterTalk(app); },
  tick: app => tickTalk(app),
  view(app) {
    if (barred(app)) return {title: '能力', body: html`<div class="page skills"><p class="quiet">${app.S.platform} 暂不支持工具工坊。</p>${grants(app)}</div>`};
    const here = app.route.part;
    if (here === 'chat') return talk(app);
    if (!PARTS[here]) return {title: '能力', list: side(app), bar: html`<i></i>`, body: ''};
    return {title: PARTS[here][0], list: side(app), deep: true, back: '#skills', body: html`<div class="page skills" data-key="${here}">${tabs(here)}${PARTS[here][1](app)}</div>`};
  },
  painted: app => { if (!barred(app) && app.route?.part !== 'chat') follow(app); },
  actions: {...jobActions, ...budgetActions, ...knownActions, ...grantActions, ...pastActions, ...talkActions},
};
